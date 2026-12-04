"""Stage the headless reader's self-contained PowerShell runtime from its pinned ZIP."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from zipfile import ZipFile


POWERSHELL_SHA256 = "ce7484804c0f0ad4dda10c958e71acdaf7eebfb22505c1b480f89e0e9f1da94d"
MODULES = ("Microsoft.PowerShell.Management", "Microsoft.PowerShell.Utility")

# The headless reader needs file, registry, crypto and configuration services.
# Some of their managed libraries ship in the WindowsDesktop framework pack.
WINDOWS_SERVICES = {
    "Microsoft.Win32.Registry.AccessControl.dll", "System.CodeDom.dll",
    "System.Configuration.ConfigurationManager.dll", "System.Diagnostics.EventLog.dll",
    "System.DirectoryServices.dll", "System.Drawing.Common.dll", "System.Drawing.dll",
    "System.IO.Packaging.dll", "System.Security.Cryptography.Pkcs.dll",
    "System.Security.Cryptography.ProtectedData.dll", "System.Security.Cryptography.Xml.dll",
    "System.Security.Permissions.dll", "System.Windows.Extensions.dll", "WindowsBase.dll",
}


def _reader_files(archive):
    deps = json.loads(archive.read("pwsh.deps.json"))
    target = deps["targets"][deps["runtimeTarget"]["name"]]
    packages = {name.partition("/")[0]: entry for name, entry in target.items()}
    files = WINDOWS_SERVICES | {
        "pwsh.exe", "pwsh.dll", "pwsh.deps.json", "pwsh.runtimeconfig.json", "powershell.config.json",
        "LICENSE.txt", "ThirdPartyNotices.txt",
    }
    # Include the .NET runtime and every declared dependency of the cmdlets that
    # run our scripts. Utility brings Roslyn; Add-Type also needs the ref/ DLLs.
    pending = {"runtimepack.Microsoft.NETCore.App.Runtime.win-x64", "Microsoft.PowerShell.ConsoleHost",
               "Microsoft.PowerShell.Commands.Management", "Microsoft.PowerShell.Commands.Utility"}
    visited = set()
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        entry = packages[name]
        pending.update(entry.get("dependencies", {}))
        for section in ("runtime", "native"):
            files.update(PurePosixPath(key).name for key in entry.get(section, {}))

    files.update("Modules/" + module + "/" + module + ".psd1" for module in MODULES)
    files.add("ref/System.Runtime.dll")
    prefixes = ("ref/", *(f"Modules/{module}/" for module in MODULES))
    files.update(item.filename for item in archive.infolist()
                 if not item.is_dir() and item.filename.startswith(prefixes))
    return sorted(files)


def bundle(powershell_zip: Path, destination: Path):
    """Extract the pinned reader into a fresh or empty runtime/pwsh directory."""
    destination = Path(destination)
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError(f"PowerShell 构建目标需要为空：{destination}")
    with Path(powershell_zip).open("rb") as src:
        sha = hashlib.sha256()
        for block in iter(lambda: src.read(1024 * 1024), b""):
            sha.update(block)
        if sha.hexdigest() != POWERSHELL_SHA256:
            raise ValueError("PowerShell 7.6.9 win-x64 官方 ZIP 的 SHA-256 不匹配")
        src.seek(0)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(src) as archive, tempfile.TemporaryDirectory(dir=destination.parent) as temp:
            stage = Path(temp) / "pwsh"
            for name in _reader_files(archive):
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as reader, target.open("xb") as writer:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
            if destination.is_dir():
                destination.rmdir()
            stage.rename(destination)
    return destination
