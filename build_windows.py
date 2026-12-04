"""Build the self-contained x64 Windows ZIP from a Git commit and pinned runtime inputs."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

import game_fonts
import graphics_atlas_fit
import local_catalog


PROJECT = Path(__file__).resolve().parent
PROGRAM = "azurpromilia-translation.zip"
BUILDER_FILES = {"build_windows.py", "windows_reader.py", "windows_launcher.cs"}
POWERSHELL_URL = "https://github.com/PowerShell/PowerShell/releases/download/v7.6.9/PowerShell-7.6.9-win-x64.zip"
PS_HASH = "ce7484804c0f0ad4dda10c958e71acdaf7eebfb22505c1b480f89e0e9f1da94d"


def checked_download(path, url, expected):
    if path.is_file() and local_catalog.digest(path) == expected:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temp = Path(output.name)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "AzurPromiliaTranslationBuild"})
        with urllib.request.urlopen(request, timeout=90) as response, temp.open("wb") as stream:
            shutil.copyfileobj(response, stream, 1024**2)
        if local_catalog.digest(temp) != expected:
            raise ValueError(f"运行库下载校验失败：{path.name}")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def info(name, compression=zipfile.ZIP_DEFLATED):
    entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    entry.compress_type = compression
    entry._compresslevel = 9
    return entry


def copy(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)


def bundle_python(destination):
    home = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 13) or sys.maxsize < 2**32 or sys.platform != "win32":
        raise ValueError("构建需要 Windows x64 CPython 3.13（含 Tcl/Tk）")
    destination.mkdir(parents=True)
    for name in ("python.exe", "pythonw.exe", "python313.dll", "python3.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        copy(home / name, destination / name)
    native = ("_bz2", "_ctypes", "_decimal", "_elementtree", "_hashlib", "_lzma", "_queue", "_socket",
              "_ssl", "_tkinter", "_uuid", "pyexpat", "select", "unicodedata")
    for name in [n + ".pyd" for n in native] + ["libcrypto-3.dll", "libssl-3.dll", "libffi-8.dll",
                                                 "tcl86t.dll", "tk86t.dll", "zlib1.dll"]:
        copy(home / "DLLs" / name, destination / name)
    skip = {"test", "tests", "site-packages", "idlelib", "ensurepip", "turtledemo", "venv", "pydoc_data",
            "__phello__", "_pyrepl"}
    with zipfile.ZipFile(destination / "python313.zip", "w") as library:
        for folder, children, names in os.walk(home / "Lib"):
            children[:] = sorted(set(children) - skip - {"__pycache__"})
            for name in sorted(n for n in names if n.endswith(".py")):
                file = Path(folder) / name
                rel = file.relative_to(home / "Lib")
                library.writestr(info(rel.as_posix()), file.read_bytes())
    for name in ("tcl8", "tcl8.6", "tk8.6"):
        shutil.copytree(home / "tcl" / name, destination / "tcl" / name,
                        ignore=shutil.ignore_patterns("demos", "tzdata"))
    (destination / "python313._pth").write_text(
        "python313.zip\n.\npackages\npackages/" + game_fonts._WHEEL + "\n../../.\n", encoding="ascii")


def bundle_packages(root, downloads):
    packages = root / "runtime/python/packages"
    fonts = checked_download(downloads / game_fonts._WHEEL, game_fonts._URL, game_fonts._SHA)
    copy(fonts, packages / fonts.name)
    with zipfile.ZipFile(fonts) as archive:
        for name in archive.namelist():
            if Path(name).name.startswith("LICENSE"):
                (root / "licenses" / ("fontTools-" + Path(name).name + ".txt")).write_bytes(archive.read(name))
    wheel_name = "pillow-11.3.0-cp313-cp313-win_amd64.whl"
    wheel = PROJECT / "local/pillow" / wheel_name
    expected = graphics_atlas_fit.WHEELS["cp313"][0]
    if not wheel.is_file() or local_catalog.digest(wheel) != expected:
        import json
        with urllib.request.urlopen("https://pypi.org/pypi/pillow/11.3.0/json", timeout=60) as response:
            url = next(x["url"] for x in json.load(response)["urls"] if x["filename"] == wheel_name)
        wheel = checked_download(downloads / wheel_name, url, expected)
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if name.startswith("PIL/") and (name.endswith(".py") or name.startswith("PIL/_imaging.cp313-")):
                dest = packages / name
            elif name.endswith("/licenses/LICENSE"):
                dest = root / "licenses/Pillow-LICENSE.txt"
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read(name))
    copy(local_catalog._library(), root / "local/catalog-reader/AzurPromiliaJP2TC.dll")


def git(*arguments):
    return subprocess.check_output(["git", *arguments], cwd=PROJECT)


def build(commit, destination, downloads):
    from windows_reader import bundle
    commit = git("rev-parse", "--verify", "--end-of-options", commit + "^{commit}").decode().strip()
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="portable-", dir=destination) as temp:
        root = Path(temp) / "program"
        root.mkdir()
        for name in git("ls-tree", "--name-only", "-z", commit).decode().split("\0"):
            if name in BUILDER_FILES or (name != "README.md" and Path(name).suffix not in {".py", ".ps1", ".cmd"}):
                continue
            raw = git("show", commit + ":" + name)
            if name.endswith(".cmd"):
                raw = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            (root / name).write_bytes(raw)
        (root / "licenses").mkdir()
        (root / "licenses/AzurPromiliaJP2TC.txt").write_bytes(git("show", commit + ":licenses/AzurPromiliaJP2TC.txt"))
        (root / "program-commit.txt").write_text(commit + "\n", encoding="ascii")
        launcher = Path(temp) / "Launcher.cs"
        launcher.write_bytes(b"\xef\xbb\xbf" + git("show", commit + ":windows_launcher.cs"))
        csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/win32manifest:" +
                        str(_manifest(Path(temp))), "/out:" + str(root / "汉化助手.exe"), str(launcher),
                        "/reference:System.Windows.Forms.dll"], check=True)
        bundle_python(root / "runtime/python")
        bundle_packages(root, downloads)
        powershell = checked_download(downloads / "powershell.zip", POWERSHELL_URL, PS_HASH)
        bundle(powershell, root / "runtime/pwsh")
        archive = Path(temp) / PROGRAM
        with zipfile.ZipFile(archive, "w") as out:
            for file in sorted(root.rglob("*")):
                if file.is_file():
                    out.writestr(info(file.relative_to(root).as_posix()), file.read_bytes())
        os.replace(archive, destination / PROGRAM)
    return destination / PROGRAM


def _manifest(folder):
    path = folder / "app.manifest"
    path.write_text('<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">'
                    '<trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>'
                    '<requestedExecutionLevel level="asInvoker" uiAccess="false"/>'
                    '</requestedPrivileges></security></trustInfo></assembly>', encoding="utf-8")
    return path


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--commit", default="HEAD")
    cli.add_argument("--output", type=Path, default=PROJECT / "local-data/windows-build/program")
    cli.add_argument("--downloads", type=Path, default=PROJECT / "local-data/windows-build/downloads")
    args = cli.parse_args()
    result = build(args.commit, args.output.resolve(), args.downloads.resolve())
    print(result, result.stat().st_size, local_catalog.digest(result))
