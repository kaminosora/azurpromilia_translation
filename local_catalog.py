"""Read installed language catalogs through the pinned upstream .NET format library."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

from version_preflight import selected_manifest as _manifest


ROOT = Path(__file__).resolve().parent
RELEASE = "v1.2-TC3293973"
ZIP_NAME = "AzurPromiliaJP2TC-v1.2-ToolOnly.zip"
URL = f"https://github.com/idiotbaka/AzurPromiliaJP2TC/releases/download/{RELEASE}/{ZIP_NAME}"
ARCHIVE_HASH = "e5b3bf88da2746830884a3ee24c046602f5e283ba1e818843c0aef99a16bca92"
DLL_HASH = "afd3070783213c220280f0dceaf97b32923e75834e09fc8abee2bc78728a6072"
DLL_MEMBER = "AzurPromiliaJP2TC-v1.2/AzurPromiliaJP2TC.dll"
CACHE = ROOT / "local" / "catalog-reader"


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def _library(*, offline=False):
    CACHE.mkdir(parents=True, exist_ok=True)
    dll = CACHE / "AzurPromiliaJP2TC.dll"
    if dll.is_file() and digest(dll) == DLL_HASH:
        return dll
    archive = CACHE / ZIP_NAME
    with tempfile.TemporaryDirectory(dir=CACHE) as work:
        staged = Path(work)
        if not archive.is_file() or digest(archive) != ARCHIVE_HASH:
            if offline:
                raise ValueError("本机缺少可校验的缓存资源格式库，无法离线核对包清单")
            request = urllib.request.Request(URL, headers={"User-Agent": "AzurPromiliaTranslation/1"})
            with urllib.request.urlopen(request, timeout=45) as response:
                data = response.read(160129)
            if hashlib.sha256(data).hexdigest() != ARCHIVE_HASH:
                raise ValueError("上游格式库下载文件的 SHA-256 不匹配")
            (staged / ZIP_NAME).write_bytes(data)
            os.replace(staged / ZIP_NAME, archive)
        with zipfile.ZipFile(archive) as z:
            data = z.read(DLL_MEMBER)
        if hashlib.sha256(data).hexdigest() != DLL_HASH:
            raise ValueError("上游格式库程序集的 SHA-256 不匹配")
        (staged / dll.name).write_bytes(data)
        os.replace(staged / dll.name, dll)
    return dll


def reader_command(script, params, *, offline=False):
    """Run an internal PowerShell snippet with the public assembly loaded and $p arguments."""
    bundled = ROOT / "runtime" / "pwsh" / "pwsh.exe"
    pwsh = str(bundled) if bundled.is_file() else shutil.which("pwsh")
    if not pwsh:
        candidates = (Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "PowerShell/7/pwsh.exe",
                      Path.home() / "AppData/Local/Microsoft/WindowsApps/pwsh.exe")
        pwsh = next((str(path) for path in candidates if path.is_file()), None)
    if not pwsh:
        raise ValueError("资源格式库需要 PowerShell 7.4 或更新版本（pwsh.exe）")
    env = os.environ.copy()
    env["AZP_READER_DLL"] = str(_library(offline=offline))
    env["AZP_READER_ARGS"] = json.dumps(params, ensure_ascii=True, default=str)
    prefix = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
if ([Environment]::Version.Major -lt 8) { throw 'PowerShell 7.4 or newer is required' }
[void][Reflection.Assembly]::LoadFrom($env:AZP_READER_DLL)
$p = ConvertFrom-Json -AsHashtable $env:AZP_READER_ARGS
"""
    encoded = base64.b64encode((prefix + script).encode("utf-16le")).decode("ascii")
    proc = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", encoded],
                          capture_output=True, encoding="utf-8", errors="replace", env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ValueError("读取或重建资源时发生错误：" + (proc.stderr.strip() or proc.stdout.strip()))
    return json.loads(proc.stdout)


_DECODE = r"""
function Load-Manifest($name) {
    $manifest = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($p[$name])
    if ($manifest.PackageName -ne $name) { throw "Unexpected manifest package: $name" }
    return $manifest
}
function Pack-Path($mf, $pack) {
    $path = [AzurPromiliaJP2TC.Core.YooManifest]::ResolvePackFilePath(
        $p.data, $mf.PackageName, $pack.Name, $p.layer -eq 'active')
    if ($p.verify_only -and (!$path -or ![IO.File]::Exists($path))) {
        throw "当前日服清单所需的原件尚未下载：$($mf.PackageName)/$($pack.Name)"
    }
    if (!$path -or [IO.Path]::GetFileName($path) -ne $pack.Name) { throw "Resource missing: $($pack.Name)" }
    $errorsFound = $mf.VerifyPackFile($path)
    if ($p.verify_only -and $errorsFound.Count -gt 0) {
        throw "当前日服清单所需的原件未通过完整性校验：$path"
    }
    if ($errorsFound.Count -gt 0) { throw "Resource mismatches manifest: $path" }
    return $path
}
$base = Load-Manifest 'raw_base_package'
$stream = Load-Manifest 'raw_streaming_package'
$assets = @($base.Assets | Where-Object PathKey -eq 1)
if ($assets.Count -ne 1) { throw 'String pool locator is missing or ambiguous' }
$pack = $base.Packs[$base.Bundles[$assets[0].BundleIndex].PackId]
$poolPath = Pack-Path $base $pack
if (!$p.verify_only) { $poolHash = (Get-FileHash -LiteralPath $poolPath -Algorithm SHA256).Hash.ToLowerInvariant() }
$poolBytes = [AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($poolPath)
$pool = [AzurPromiliaJP2TC.Core.VStringPool]::new($poolBytes)
if ($pool.GetString(1) -ine 'Assets/ResourcesAssets/Config/VString/vstring.bytes') { throw 'Unrecognized string pool asset' }
$location = $stream.FindAssetByPath($pool, 'Assets/ResourcesAssets/Config/NewTableMMap/table_data.bytes')
if (!$location) { throw 'Language table not found in streaming manifest' }
if ($p.allow_missing_table -and $p.layer -eq 'builtin') {
    $builtinTable = Join-Path $p.data "StreamingAssets/.res/raw_streaming_package/$($location.Item2.Name)"
    if (![IO.File]::Exists($builtinTable)) {
        [IO.File]::WriteAllBytes((Join-Path $p.out 'pool.bin'), $poolBytes)
        @{pool=$poolPath; table=$builtinTable; pool_version=$base.Version; table_version=$stream.Version;
          pool_count=$pool.Count; pool_sha=$poolHash; missing_table=$true} | ConvertTo-Json -Compress
        return
    }
}
$tablePath = Pack-Path $stream $location.Item2
if ($p.verify_only) {
    @{pool=@{path=$poolPath; size=$pack.Size; crc=[uint32]$pack.Crc};
      table=@{path=$tablePath; size=$location.Item2.Size; crc=[uint32]$location.Item2.Crc}} | ConvertTo-Json -Compress
    return
}
$tableHash = (Get-FileHash -LiteralPath $tablePath -Algorithm SHA256).Hash.ToLowerInvariant()
$tableBytes = [AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($tablePath)
$index = [AzurPromiliaJP2TC.Core.LanguageTableCodec]::ReadIndex($tableBytes)
if (!$index.LangTables.ContainsKey($p.locale)) { throw "Missing locale: $($p.locale)" }
[IO.File]::WriteAllBytes((Join-Path $p.out 'pool.bin'), $poolBytes)
[IO.File]::WriteAllBytes((Join-Path $p.out 'table.bin'), $tableBytes)
@{pool=$poolPath; table=$tablePath; pool_version=$base.Version; table_version=$stream.Version;
  table_count=$index.LangTables[$p.locale].Count; pool_count=$pool.Count;
  table_sha=$tableHash; pool_sha=$poolHash} | ConvertTo-Json -Compress
"""


def language_rollover_records(data_dir, manifests):
    """Locate both required active packs if a recorded language catalog has changed."""
    data_dir = Path(data_dir)
    packages = ("raw_base_package", "raw_streaming_package")
    previous = {}
    for package in packages:
        for folder in (f".res/{package}/ManifestFiles", f"StreamingAssets/.res/{package}"):
            stems = {name.rsplit(".", 1)[0] for name in manifests if name.rpartition("/")[0] == folder
                     and name.endswith((".hash", ".bytes")) and name.rsplit(".", 1)[0].rsplit("_", 1)[-1].isdigit()}
            if stems:
                previous[package] = max(stems, key=lambda stem: int(stem.rsplit("_", 1)[1]))
                break
    # A full gameplay-text plan consumes these catalogs together. Receipts for
    # isolated native assets retain their per-entry checks in native_install.
    if len(previous) != len(packages):
        return {}
    sources = {package: _manifest(data_dir, package, "active") for package in previous}
    changed = False
    for package, (path, checksum) in sources.items():
        before = previous[package]
        name = path.relative_to(data_dir).as_posix()
        if name != before + ".bytes":
            changed = True
        elif name in manifests:
            changed |= checksum != manifests[name]
        else:
            changed |= digest(path.with_suffix(".hash")) != manifests[before + ".hash"]
    if not changed:
        return {}
    params = {package: path for package, (path, _) in sources.items()}
    result = reader_command("try {\n" + _DECODE + "\n} catch { @{error=$_.Exception.Message} | ConvertTo-Json -Compress }",
                            params | {"data": data_dir, "layer": "active", "verify_only": True}, offline=True)
    if result.get("error"):
        raise ValueError(result["error"])
    if any(_manifest(data_dir, package, "active") != value for package, value in sources.items()):
        raise ValueError("核验当前文本原件期间官方清单又发生变化")
    required = {}
    for key in ("pool", "table"):
        record = result[key]
        name = Path(record["path"]).resolve().relative_to(data_dir).as_posix()
        required[name] = ("crc32", int(record["size"]), int(record["crc"]))
    return required


def prepare(data_dir: Path, region: str, layer: str, out_dir: Path, *, allow_missing_table=False):
    """Extract table.bin, pool.bin and manifest.json from a verified client layer."""
    data_dir, output = Path(data_dir).resolve(), Path(out_dir).resolve()
    locales = {"CN": "chs", "JP": "jp"}
    if region not in locales or layer not in {"active", "builtin"}:
        raise ValueError("region 仅支持 JP/CN，layer 仅支持 active/builtin")
    if not data_dir.name.lower().endswith("_data") or output.is_relative_to(data_dir.parent):
        raise ValueError("必须提供客户端 *_Data 目录，并将导出目录放在客户端之外")
    output.mkdir(parents=True, exist_ok=True)
    manifests = {k: _manifest(data_dir, k, layer) for k in ("raw_base_package", "raw_streaming_package")}
    info = {"region": region, "locale": locales[region], "layer": layer}
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        params = {k: path for k, (path, _) in manifests.items()}
        result = reader_command(_DECODE, params | {"data": data_dir, "layer": layer, "allow_missing_table": allow_missing_table,
                                                   "locale": locales[region], "out": stage})
        for name, package in (("table", "raw_streaming_package"), ("pool", "raw_base_package")):
            path = Path(result[name]).resolve()
            relative = path.relative_to(data_dir)
            manifest_path, manifest_sha = manifests[package]
            if layer == "builtin" and relative.parts[0] != "StreamingAssets":
                raise ValueError(f"内置层缺少 {package} 原始资源，未采用热更替代")
            if digest(manifest_path) != manifest_sha:
                raise ValueError("资源清单在导出期间变化，请重试")
            info[name] = {"path": relative.as_posix(), "manifest_path": manifest_path.relative_to(data_dir).as_posix(),
                          "manifest_sha256": manifest_sha, "version": result[name + "_version"]}
            if name == "table" and result.get("missing_table"):
                info[name]["missing"] = True
                continue
            if digest(path) != result[name + "_sha"]:
                raise ValueError(f"{name} 原件在导出期间变化，请重试")
            info[name].update(sha256=result[name + "_sha"], plain_sha256=digest(stage / (name + ".bin")),
                              count=result[name + "_count"])
        (stage / "manifest.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
        for name in ("table.bin", "pool.bin", "manifest.json"):
            if name == "table.bin" and result.get("missing_table"):
                (output / name).unlink(missing_ok=True)
            else:
                os.replace(stage / name, output / name)
    return info


_ENCODE = r"""
Add-Type -TypeDefinition @'
public static class CatalogWrite {
    public static byte[] FromPlain(byte[] plain, byte[] header) {
        return AzurPromiliaJP2TC.Core.MmapCodec.Encode(plain, header);
    }
}
'@ -ReferencedAssemblies $env:AZP_READER_DLL -CompilerOptions '/nowarn:1701'
$header = [byte[]]::new(4120)
$f = [IO.File]::OpenRead($p.original)
try { $f.ReadExactly($header, 0, $header.Length) } finally { $f.Dispose() }
$plain = [IO.File]::ReadAllBytes($p.plain)
$output = [CatalogWrite]::FromPlain($plain, $header)
[IO.File]::WriteAllBytes($p.output, $output)
$verified = [AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($p.output)
if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($verified)) -ne
    [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($plain))) { throw 'Rebuild round trip failed' }
@{size=$output.Length} | ConvertTo-Json -Compress
"""


def encode(original: Path, plain: Path, output: Path):
    """Produce a new MMap container and independently verify its plaintext."""
    original, plain, output = (Path(p).resolve() for p in (original, plain, output))
    if output in (original, plain) or output.parent == original.parent:
        raise ValueError("封装输出必须独立于输入，且必须写入工作目录")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        intermediate = Path(tmp) / "encoded.r"
        result = reader_command(_ENCODE, {"original": original, "plain": plain, "output": intermediate})
        os.replace(intermediate, output)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="从客户端的活动或内置资源导出可核对的语言表与字符串池。")
    cli.add_argument("--data-dir", required=True, type=Path)
    cli.add_argument("--region", required=True, choices=["JP", "CN"])
    cli.add_argument("--layer", required=True, choices=["active", "builtin"])
    cli.add_argument("--out-dir", required=True, type=Path)
    cli.add_argument("--allow-missing-table", action="store_true", help="内置层缺少主表时单独导出对应字符串池")
    args = cli.parse_args()
    print(json.dumps(prepare(args.data_dir, args.region, args.layer, args.out_dir,
                             allow_missing_table=args.allow_missing_table), ensure_ascii=False, indent=2))
