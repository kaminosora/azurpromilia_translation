"""Recover known old patch bytes only with positive evidence from current Japanese catalogs."""

import json
from pathlib import Path
import zlib

import local_catalog
from native_install import RESOURCE, copy_atomically, digest, local_path, require, target_digest
from translate import closed_game, crc64xz
from version_preflight import catalog_hashes, ensure_no_target_downloads, target_partials


PACK_RECORDS = r"""
$outputMap = @{}
foreach ($group in $p.groups) {
    $mf = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($group.catalog)
    if ($mf.PackageName -cne $group.package) { throw 'Wrong recovery catalog package' }
    foreach ($pack in $mf.Packs) {
        if (!$group.targets.ContainsKey($pack.Name)) { continue }
        $target = $group.targets[$pack.Name]
        if ($outputMap.ContainsKey($target)) {
            $outputMap[$target] = $null
        } else {
            $outputMap[$target] = @{size = $pack.Size; crc = [uint32]$pack.Crc}
        }
    }
}
ConvertTo-Json -InputObject $outputMap -Compress
"""


def snapshot(jp):
    hashes = catalog_hashes(jp, "JP")
    hashes["../manifest.json"] = digest(local_path(jp.parent, "manifest.json"))
    return hashes


def pack_records(groups):
    return local_catalog.reader_command(PACK_RECORDS, {"groups": list(groups.values())}, offline=True)


def current_proofs(jp, names, hashes, *, errors=None):
    """Map physical destinations to the size/checksum for exactly this layer and filename."""
    proofs = {}
    groups = {}
    launcher = json.loads(local_path(jp.parent, "manifest.json").read_bytes())
    require(launcher.get("name") == "AZUPRO_JP", "启动器清单不属于日服")
    for name in names:
        if name == "resources.assets":
            path = f"/{jp.name}/{name}".casefold()
            rows = [row for row in launcher["files"] if row["path"].replace("\\", "/").casefold() == path]
            if len(rows) == 1:
                proofs[name] = ("crc64", int(rows[0]["size"]), int(rows[0]["hash"]))
            continue
        match = RESOURCE.fullmatch(name)
        package = match["cache"] or match["builtin"]
        folder = (f".res/{package}/ManifestFiles" if match["cache"] else f"StreamingAssets/.res/{package}")
        catalogs = [n for n in hashes if n.endswith(".bytes") and n.rsplit("/", 1)[0] == folder]
        if len(catalogs) == 1:
            group = groups.setdefault(catalogs[0], {"catalog": str(local_path(jp, catalogs[0])),
                                                    "package": package, "targets": {}})
            group["targets"][Path(name).name] = name
    if groups:
        try:
            records = pack_records(groups)
        except (ValueError, OSError) as exc:
            if errors is None:
                raise
            for group in groups.values():
                for name in group["targets"].values():
                    errors[name] = str(exc)
            records = {}
        for name, record in records.items():
            if record:
                proofs[name] = ("crc32", int(record["size"]), int(record["crc"]))
    return proofs


def matches_backup(path, item, proof):
    algorithm, size, expected = proof
    if not path.is_file() or path.stat().st_size != size or digest(path) != item["original_sha256"]:
        return False
    if algorithm == "crc64":
        return crc64xz(path.read_bytes()) == expected
    crc = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            crc = zlib.crc32(block, crc)
    return crc == expected


def recover(install):
    """Caller holds install.lock. Keep the old receipt for status and crash-safe retries."""
    result = {"action": "targeted_recovery", "files": 0, "restored": [], "still_patched": [], "missing": [], "skipped": []}
    receipt = install.load()
    if not receipt or install.same_version(receipt):
        return result
    files = install.inspect_files(receipt, backups=False)
    result["still_patched"] = [f["path"] for f in files if f["status"] in ("patched", "previous_patch")]
    result["missing"] = [f["path"] for f in files if f["status"] == "missing"]
    candidates = {f["path"]: f["sha256"] for f in files if f["status"] in ("patched", "previous_patch", "missing")}
    if not candidates:
        return result
    errors = {}
    try:
        evidence = snapshot(install.jp)
        proofs = current_proofs(install.jp, candidates, evidence, errors=errors)
    except (ValueError, OSError, KeyError) as exc:
        if result["still_patched"]:
            raise
        # Only absent destinations remain. Let the official client complete its own update.
        result["skipped"] = [{"path": name, "reason": f"当前官方清单尚未核实：{exc}"} for name in candidates]
        return result
    approved = {}
    for item in receipt["entries"]:
        name = item["path"]
        if name not in candidates:
            continue
        if candidates[name] is None and target_partials(install.jp, [name]):
            reason = "此文件有未完成的官方下载"
        elif name not in proofs:
            reason = errors.get(name, "当前同层官方清单无唯一同名记录")
        elif not matches_backup(install.backup(item), item, proofs[name]):
            reason = "本机备份缺失，或与收据及当前官方大小、校验值不符"
        else:
            approved[name] = item
            continue
        result["skipped"].append({"path": name, "reason": reason})
    if approved:
        closed_game()
        ensure_no_target_downloads(install.jp, approved)
        for name, item in approved.items():
            def guard():
                require(snapshot(install.jp) == evidence, "定点还原期间官方清单已变化，已停止写入")
                require(target_digest(install.jp, name) == candidates[name],
                        f"定点还原期间目标已变化，已保留现有文件：{name}")
                closed_game()
                ensure_no_target_downloads(install.jp, [name])
            copy_atomically(install.backup(item), install.jp / name, item["original_sha256"], guard,
                            create_only=candidates[name] is None)
            result["restored"].append(name)
        ensure_no_target_downloads(install.jp, approved)
        require(snapshot(install.jp) == evidence, "定点还原结束时官方清单已变化，请重新检查安装状态")
        for name, item in approved.items():
            require(target_digest(install.jp, name) == item["original_sha256"],
                    f"定点还原结束时文件已再次变化：{name}")
        result["files"] = len(result["restored"])
        files = install.inspect_files(receipt, backups=False)
        result["still_patched"] = [f["path"] for f in files if f["status"] in ("patched", "previous_patch")]
        result["missing"] = [f["path"] for f in files if f["status"] == "missing"]
    return result
