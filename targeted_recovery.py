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
    if ($null -eq $mf.Packs) { throw 'Recovery catalog has no pack table' }
    $names = [Collections.Generic.Dictionary[string,string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($entry in $group.targets.GetEnumerator()) {
        $names.Add($entry.Key, $entry.Value)
        $outputMap[$entry.Value] = @{absent = $true}
    }
    foreach ($pack in $mf.Packs) {
        if (!$names.ContainsKey($pack.Name)) { continue }
        $target = $names[$pack.Name]
        if ($outputMap[$target] -and $outputMap[$target].ContainsKey('absent')) {
            $outputMap[$target] = @{size = $pack.Size; crc = [uint32]$pack.Crc}
        } else {
            $outputMap[$target] = $null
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


def current_proofs(jp, names, hashes, *, errors=None, absent_catalogs=None):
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
        for catalog, group in groups.items():
            for name in group["targets"].values():
                record = records.get(name)
                if record == {"absent": True}:
                    if absent_catalogs is not None:
                        absent_catalogs[name] = catalog
                elif record:
                    proofs[name] = ("crc32", int(record["size"]), int(record["crc"]))
    return proofs


def matches_official_file(path, proof):
    algorithm, size, expected = proof
    if not path.is_file() or path.stat().st_size != size:
        return False
    if algorithm == "crc64":
        return crc64xz(path.read_bytes()) == expected
    crc = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            crc = zlib.crc32(block, crc)
    return crc == expected


def matches_backup(path, item, proof):
    return matches_official_file(path, proof) and digest(path) == item["original_sha256"]


def changed_catalog(catalog, hashes, identity):
    """Retirement needs a newer same-family revision, or republished bytes at that revision."""
    family, revision = catalog[:-len(".bytes")].rsplit("_", 1)
    previous = []
    for name in identity.get("revisions", []):
        stem = name.rsplit(".", 1)[0]
        old_family, _, old_revision = stem.rpartition("_")
        if old_family == family and old_revision.isdigit():
            previous.append(int(old_revision))
    if not previous:
        return False
    if int(revision) != max(previous):
        return int(revision) > max(previous)
    for path in (catalog, catalog[:-len(".bytes")] + ".hash"):
        old_digest = identity.get("hashes", {}).get(path)
        if old_digest and path in hashes and hashes[path] != old_digest:
            return True
    return False


def check_current_downloads(install, receipt):
    """Independently check finished downloads or retirement in the current authoritative layer."""
    names = receipt["download_targets"]
    guidance = "请从日服官方客户端完成资源检查，退出游戏和托盘启动器后执行「意外热更后恢复」再重试。"
    try:
        evidence = snapshot(install.jp)
        absent_catalogs = {}
        proofs = current_proofs(install.jp, names, evidence, absent_catalogs=absent_catalogs)
        for name in names:
            if name in absent_catalogs and changed_catalog(absent_catalogs[name], evidence, receipt["identity"]):
                continue
            require(name in proofs, f"当前同层官方清单无法确认续传资源或其退役状态：{name}")
            require(matches_official_file(local_path(install.jp, name), proofs[name]),
                    f"续传文件未通过新版官方大小或校验值核验：{name}")
        require(snapshot(install.jp) == evidence, "核验下载完成状态期间官方清单发生变化")
        ensure_no_target_downloads(install.jp, receipt["entries"])
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError(f"尚未核实新版的官方续传结果。{exc}。{guidance}") from exc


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
