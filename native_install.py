"""Install a versioned local resource plan and restore its verified original files."""

import argparse
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

from translate import DEFAULTS, PROJECT, atomic_write, closed_game, data_dir, exclusive
from version_preflight import download_snapshot, ensure_no_target_downloads, file_stamp, selected_manifest


PKG = r"[a-z0-9_]+_package"
BUNDLE = r"[A-Za-z0-9_-]+\.r"
RESOURCE = re.compile(rf"(?:StreamingAssets/\.res/(?P<builtin>{PKG})/{BUNDLE}|\.res/(?P<cache>{PKG})/BundleFiles/{BUNDLE}|resources\.assets)")
MANIFEST = re.compile(rf"(?:StreamingAssets/\.res/{PKG}|\.res/{PKG}/ManifestFiles)/[A-Za-z0-9_.-]+\.(?:bytes|hash|version|json)")
SHA256 = re.compile(r"[0-9a-f]{64}")
CLIENT_METADATA = {"../manifest.json", "../UnityPlayer.dll"}

class CatalogChanged(ValueError):
    """The local revision marker and its published catalog no longer agree."""


def require(ok, message):
    if not ok:
        raise ValueError(message)


def checked_mode(mode):
    from gameplay import MODES
    require(mode in MODES, "补丁缺少有效文本模式，请用当前工具重新生成后替换。原有备份可继续还原。")
    return mode


def check_texture_stage(stage, plan):
    if not any("texture" in str(row.get("kind", "")).split("+") for row in plan["entries"]):
        return
    try:
        report = json.loads(local_path(stage, "report.json").read_bytes())
        images = report["texture_selection"]["images"]
        require(isinstance(images, list), "图片明细格式错误")
        for image in images:
            for layer in image["layers"].values():
                if layer.get("optional_type_tree_omitted"):
                    raise ValueError(f"旧补丁省略了图片的 Unity 类型信息：{image['path']}。"
                                     "请用当前助手重新生成补丁。原有还原备份可继续使用。")
    except (FileNotFoundError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError("无法从补丁的图片明细核实 Unity 类型信息，请重新生成补丁。") from exc


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def local_path(root, name):
    # Windows directory junctions and file links can otherwise move an allowed path.
    path = root
    for part in name.split("/"):
        path /= part
        info = path.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 1024,
                f"目录或文件包含链接：{path}")
    return path


def target_digest(root, name):
    try:
        return digest(local_path(root, name))
    except FileNotFoundError:
        return None


def checked_entries(plan):
    require(isinstance(plan, dict) and plan.get("schema") == 1, "无法识别补丁计划版本")
    entries = plan.get("entries")
    require(isinstance(entries, list) and entries, "补丁清单为空")
    seen = set()
    parsed = []
    for row in entries:
        require(isinstance(row, dict), "补丁条目格式无效")
        name = str(row.get("path", "")).replace("\\", "/")
        require(RESOURCE.fullmatch(name) and name.lower() not in seen, f"资源路径不合法或重复：{name}")
        seen.add(name.lower())
        item = {"path": name}
        for field in ("original_sha256", "patched_sha256"):
            value = row.get(field)
            require(isinstance(value, str) and SHA256.fullmatch(value), f"{name} 的 {field} 无效")
            item[field] = value
        parsed.append(item)
    return parsed


def checked_manifests(mapping):
    require(isinstance(mapping, dict), "清单身份必须为路径至 SHA-256 的映射")
    result = {}
    seen = set()
    for raw, h in mapping.items():
        name = raw.replace("\\", "/")
        require((name in CLIENT_METADATA or MANIFEST.fullmatch(name)) and name.lower() not in seen,
                f"无效或重复的版本清单路径：{name}")
        require(isinstance(h, str) and SHA256.fullmatch(h), f"版本清单摘要无效：{name}")
        seen.add(name.lower())
        result[name] = h
    return result


def revision_paths(jp, packages):
    for pkg in sorted(packages):
        for folder in (jp / "StreamingAssets/.res" / pkg, jp / ".res" / pkg / "ManifestFiles"):
            for path in sorted(folder.glob(f"*_{pkg}_*")):
                if path.suffix in (".hash", ".version", ".bytes") and path.is_file():
                    if not re.fullmatch(rf".+_{pkg}_[0-9]+", path.stem):
                        raise CatalogChanged(f"无法识别资源版本标识：{path}")
                    yield path.relative_to(jp).as_posix()


def verify_catalog(jp, stem):
    try:
        catalog = local_path(jp, stem + ".bytes")
        marker = local_path(jp, stem + ".hash").read_bytes().strip().lower()
    except FileNotFoundError as exc:
        raise CatalogChanged(f"本机资源清单缺少配对的 .bytes 或 .hash，请先完成更新：{stem}") from exc
    fingerprint = hashlib.md5()
    with catalog.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            fingerprint.update(block)
    if fingerprint.hexdigest().encode("ascii") != marker:
        raise CatalogChanged(f"资源清单内容与 .hash 不一致，可能正在热更：{stem}")
    try:
        version = local_path(jp, stem + ".version").read_bytes().strip()
    except FileNotFoundError:
        return
    if version != stem.rsplit("_", 1)[1].encode("ascii"):
        raise CatalogChanged(f"资源清单的 .version 内容与本机版本号不一致：{stem}")


def identity(jp, entries, expected):
    names = set(expected)
    if (jp.parent / "manifest.json").is_file():
        names.add("../manifest.json")
    # A new hotfix can leave the previous manifest in place. Record the full
    # set of active revision identifiers for every package this plan changes.
    packages = {name for e in entries for name in RESOURCE.fullmatch(e["path"]).groups() if name}
    revisions = list(revision_paths(jp, packages))
    for rel in revisions:
        if not rel.endswith(".bytes") or not (jp / rel).with_suffix(".hash").is_file():
            names.add(rel)
    # A declared catalog can influence the plan even without a write to that package.
    # Keep the serialized identity shape compatible with older recovery receipts.
    declared_packages = {part for name in expected for part in name.split("/") if re.fullmatch(PKG, part)}
    check_latest(revision_paths(jp, declared_packages - packages), expected)
    stems = {name.rsplit(".", 1)[0] for name in expected if re.search(r"_[0-9]+\.(bytes|hash|version)$", name)}
    for stem in sorted(stems):
        require(stem + ".hash" in expected or stem + ".bytes" in expected,
                f"暂存计划缺少该版本清单的内容摘要：{stem}")
        verify_catalog(jp, stem)
    actual = {}
    for name in sorted(names):
        path = local_path(jp.parent, name[3:]) if name in CLIENT_METADATA else local_path(jp, name)
        actual[name] = digest(path)
    return {"hashes": actual, "revisions": revisions}


def check_latest(installed_paths, declared):
    # A launcher may add revision N+1 but keep N and its valid digest. Compare
    # revision numbers independently for bundled and cached manifests.
    def latest(paths):
        revisions = {}
        for path in paths:
            match = re.fullmatch(r"(.+/[^/]+)_([0-9]+)\.(?:hash|version|bytes)", path)
            if match:
                family, value = match.groups()
                revisions[family] = max(int(value), revisions.get(family, -1))
        return revisions

    installed = latest(installed_paths)
    planned = latest(declared)
    for family, value in installed.items():
        if planned.get(family) != value:
            raise CatalogChanged("本机资源版本与暂存计划不同，请完成更新后重新生成补丁")


def check_plan_version(actual, declared):
    require(all(actual["hashes"][k] == v for k, v in declared.items()), "补丁对应的客户端清单已经更新")
    check_latest(actual["revisions"], declared)


def verified_catalog_cleanup(jp, previous, current, declared):
    """Recognize cleanup of complete, unused older catalogs after identity verified current pairs."""
    if set(previous) != {"revisions", "hashes"}:
        return {}
    old_revisions, current_revisions = previous["revisions"], current["revisions"]
    if (not isinstance(old_revisions, list) or not isinstance(previous["hashes"], dict) or
            not all(isinstance(name, str) and MANIFEST.fullmatch(name) for name in old_revisions)):
        return {}
    removed = set(old_revisions) - set(current_revisions)
    if not removed or removed.intersection(declared) or [n for n in old_revisions if n not in removed] != current_revisions:
        return {}
    old_hashes = {name: value for name, value in previous["hashes"].items() if name not in removed}
    if old_hashes != current["hashes"] or any(old_hashes.get(name) != value for name, value in declared.items()):
        return {}
    suffixes = (".bytes", ".hash", ".version")
    retired = {name.rsplit(".", 1)[0] for name in removed}
    if any(not name.endswith(suffixes) for name in removed):
        return {}
    replacements = {}
    for stem in sorted(retired):
        if not {stem + ".bytes", stem + ".hash"} <= removed or any(os.path.lexists(jp / (stem + ext)) for ext in suffixes):
            return {}
        family, _, revision = stem.rpartition("_")
        if not revision.isascii() or not revision.isdecimal():
            return {}
        candidates = {}
        for name in current_revisions:
            selected = name.rsplit(".", 1)[0]
            other_family, _, other_revision = selected.rpartition("_")
            if other_family == family and other_revision.isascii() and other_revision.isdecimal():
                candidates.setdefault(int(other_revision), set()).add(selected)
        latest = max(candidates, default=-1)
        if latest <= int(revision) or len(candidates[latest]) != 1:
            return {}
        selected, = candidates[latest]
        pair = {selected + ".bytes", selected + ".hash"}
        # identity() verifies each declared pair by reading its bytes and comparing
        # to its official MD5, then checking the receipt's version-file digests.
        if not pair.issubset(current_revisions) or not pair.intersection(declared):
            return {}
        replacements[stem] = selected
    return replacements


def copy_atomically(source, destination, expected, guard=None, *, create_only=False):
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, tempname = tempfile.mkstemp(prefix=".azp-native-", suffix=".tmp", dir=destination.parent)
    temp = Path(tempname)
    try:
        with os.fdopen(handle, "wb") as output, source.open("rb") as inp:
            for chunk in iter(lambda: inp.read(1024 * 1024), b""):
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        require(digest(temp) == expected, f"复制期间内容变化或写入失败：{source}")
        if guard:
            guard()
        if create_only:
            # Preserve an official download that appears even after the final guard.
            try:
                if os.name == "nt":
                    os.rename(temp, destination)  # Windows rename refuses an existing destination.
                else:
                    os.link(temp, destination)
            except FileExistsError as exc:
                raise ValueError(f"补回前目标已出现，请重新检查安装状态：{destination}") from exc
        else:
            os.replace(temp, destination)
        require(digest(destination) == expected, f"替换后回读失败：{destination}")
    finally:
        temp.unlink(missing_ok=True)


class NativeInstallation:
    def __init__(self, jp, state):
        self.jp = data_dir(Path(jp), "JP", recoverable_jp=True)
        self.location = os.path.normcase(str(self.jp))
        location_id = hashlib.sha256(self.location.encode()).hexdigest()[:24]
        self.state = Path(state).resolve() / location_id / "native"
        require(not self.state.is_relative_to(self.jp.parent), "备份目录须位于游戏目录之外")
        require(all(p.resolve() == p for p in (self.state, self.state / "original", self.state / "history")),
                "备份目录包含目录链接")
        self.lock = Path(tempfile.gettempdir()) / "azurpromilia-translation-locks" / location_id
        self.receipt = self.state / "receipt.json"

    def backup(self, item):
        return self.state / "original" / item["original_sha256"]

    def journal(self, receipt):
        atomic_write(self.receipt, json.dumps(receipt, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def archive(self, receipt):
        data = json.dumps(receipt, ensure_ascii=False, sort_keys=True).encode("utf-8")
        archive = self.state / "history" / (hashlib.sha256(data).hexdigest() + ".json")
        atomic_write(archive, data)

    def load(self):
        if not self.receipt.exists():
            return None
        r = json.loads(self.receipt.read_bytes())
        require(r.get("installation") == self.location and r.get("phase") in
                ("applying", "installed", "restoring", "awaiting_download", "restored"),
                "原生补丁备份记录损坏或属于其他安装")
        r["entries"] = checked_entries(r)
        r["manifests"] = checked_manifests(r["manifests"])
        require(isinstance(r["identity"], dict), "原生补丁缺少版本身份")
        previous = r.get("previous", {})
        require(isinstance(previous, dict) and set(previous) <= {e["path"] for e in r["entries"]} and
                all(isinstance(v, str) and SHA256.fullmatch(v) for v in previous.values()), "中断恢复记录无效")
        r["previous"] = previous
        waiting = r.get("download_targets", [])
        require(isinstance(waiting, list) and all(isinstance(name, str) for name in waiting) and
                set(waiting) <= {item["path"] for item in r["entries"]} and
                (r["phase"] != "awaiting_download" or waiting), "原版下载交接记录无效")
        unpatched = r.get("unpatched_text_sources", {})
        require(isinstance(unpatched, dict) and all(isinstance(name, str) and RESOURCE.fullmatch(name)
                and isinstance(value, str) and SHA256.fullmatch(value) for name, value in unpatched.items())
                and not set(unpatched).intersection(item["path"] for item in r["entries"]),
                "补丁计划以外的文本原件核验记录无效")
        return r

    def version_match(self, receipt):
        try:
            declared = receipt["manifests"]
            current = identity(self.jp, receipt["entries"], declared)
            if current == receipt["identity"]:
                return True, {}
            cleanup = verified_catalog_cleanup(self.jp, receipt["identity"], current, declared)
            return bool(cleanup), cleanup
        except (FileNotFoundError, CatalogChanged):
            return False, {}

    def same_version(self, receipt):
        return self.version_match(receipt)[0]

    def inspect_files(self, receipt, *, backups):
        files = []
        for item in receipt["entries"]:
            name = item["path"]
            current = target_digest(self.jp, name)
            if current is None:
                status = "missing"
            elif current == item["original_sha256"]:
                status = "original"
            elif current == item["patched_sha256"]:
                status = "patched"
            elif current == receipt["previous"].get(name):
                status = "previous_patch"
            else:
                status = "unknown"
            row = {"path": name, "status": status, "sha256": current}
            if backups:
                try:
                    h = digest(self.backup(item))
                    row["backup"] = "verified" if h == item["original_sha256"] else "damaged"
                except FileNotFoundError:
                    row["backup"] = "missing"
            files.append(row)
        return files

    def inspect(self):
        receipt = self.load()
        if not receipt:
            return {"phase": "no_backup", "same_version": None, "files": [], "counts": {}}
        files = self.inspect_files(receipt, backups=True)
        counts = {}
        for item in files:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        same, cleanup = self.version_match(receipt)
        return {"phase": receipt["phase"], "mode": receipt.get("mode"), "same_version": same, "catalog_cleanup": cleanup,
                "pack_policy": receipt.get("pack_policy"), "versions": receipt.get("versions"),
                "files": files, "counts": counts}

    def check_old_version(self, old, planned_originals):
        residual = [row["path"] for row in self.inspect_files(old, backups=False)
                    if row["status"] in ("patched", "previous_patch") and
                    row["sha256"] != planned_originals.get(row["path"])]
        require(not residual, "旧版本仍有补丁文件，请先运行「意外热更后恢复」核对本机备份，再生成或安装新版。"
                "已保留旧操作记录，受影响路径：" + "、".join(residual))

    def check_download_completion(self, receipt):
        stamps = {}
        if receipt:
            ensure_no_target_downloads(self.jp, receipt["entries"])
            from targeted_recovery import verify_language_rollover
            try:
                stamps = verify_language_rollover(self.jp, receipt["manifests"])
                if not stamps:
                    # A reduced plan can omit either required source. Preserve its official
                    # baseline across a crash/rollback until a newer catalog replaces it.
                    for name, expected in receipt.get("unpatched_text_sources", {}).items():
                        path = local_path(self.jp, name)
                        before = file_stamp(path)
                        require(digest(path) == expected and file_stamp(path) == before,
                                f"计划以外的日服文本原件已变化：{name}")
                        stamps[name] = before
                    ensure_no_target_downloads(self.jp, stamps)
            except (OSError, ValueError) as exc:
                raise ValueError(f"安装前尚未核实当前日服清单的主文本表和字符串池。{exc}。"
                                 "请从日服官方启动器进入游戏完成热更，退出游戏和托盘启动器后再替换。") from exc
            waiting = receipt.get("download_targets", [])
            if waiting:
                if not self.same_version(receipt):
                    from targeted_recovery import check_current_downloads
                    check_current_downloads(self, receipt)
                    return stamps
                originals = {item["path"]: item["original_sha256"] for item in receipt["entries"]}
                for name in waiting:
                    current = target_digest(self.jp, name)
                    require(current == originals[name],
                            f"此前交给官方续传的原件尚未到位：{name}。请先执行「意外热更后恢复」，"
                            "并通过日服官方客户端完成资源更新，再退出游戏和启动器。")
        return stamps

    def commit_files(self, receipt, sources, field, *, missing=(), deferred=None, check_downloads=None):
        deferred = deferred or {}
        check_downloads = check_downloads or partial(ensure_no_target_downloads, self.jp, receipt["entries"])
        for item in receipt["entries"]:
            name = item["path"]
            if name in deferred:
                continue
            before = target_digest(self.jp, name)
            allowed = {item["original_sha256"], item["patched_sha256"], receipt["previous"].get(name)}
            if name in missing:
                require(item[field] == item["original_sha256"], f"缺失文件只能从已核验的日服原件补回：{name}")
                require(before is None or before == item[field], f"待补回的文件已出现，请重新检查：{name}")
            else:
                require(before is not None and before in allowed, f"资源已被移除、更新或被其他工具修改：{name}")
            if before == item[field]:
                continue

            def verify():
                require(self.same_version(receipt), "提交期间版本清单发生变化，操作已停止")
                require(target_digest(self.jp, name) == before, f"提交期间目标发生变化：{name}")
                closed_game()
                check_downloads()

            copy_atomically(sources[name], self.jp / name, item[field], verify, create_only=before is None)
        self.verify_result(receipt, field, deferred=deferred, check_downloads=check_downloads)

    def verify_result(self, receipt, field, *, deferred=None, check_downloads=None):
        deferred = deferred or {}
        check_downloads = check_downloads or partial(ensure_no_target_downloads, self.jp, receipt["entries"])
        check_downloads()
        for item in receipt["entries"]:
            name = item["path"]
            require(target_digest(self.jp, name) == deferred.get(name, item[field]),
                    f"整批提交后复核发现文件又被更改：{name}")
        require(self.same_version(receipt), "操作期间游戏已更新，请检查客户端状态")
        check_downloads()

    def restore(self):
        r = self.load()
        if not r:
            return {"action": "no_backup", "files": 0}
        if r["phase"] == "installed":
            from pack_incidents import read_incidents
            try:
                read_incidents(self.jp, self.state)
            except (ValueError, OSError) as exc:
                print(f"本机加载故障记录暂不可用，继续核对原件备份：{exc}", flush=True)
        same, cleanup = self.version_match(r)
        if not same:
            files = self.inspect_files(r, backups=False)
            remaining = [f["path"] for f in files if f["status"] in ("patched", "previous_patch")]
            changed = [f["path"] for f in files if f["status"] == "unknown"]
            absent = [f["path"] for f in files if f["status"] == "missing"]
            return {"action": "version_changed", "files": 0, "still_patched": remaining,
                    "updated_or_unknown": changed, "missing": absent,
                    "message": "资源清单已变更。若仍有旧补丁，可使用「意外热更后恢复」按新版清单核对本机备份。"}
        sources = {}
        evidence = {"catalog_cleanup": cleanup} if cleanup else {}
        pending = []
        missing = set()
        downloads = download_snapshot(self.jp, r["entries"])
        deferred = {}
        backup_stamps = {}
        for item in r["entries"]:
            name = item["path"]
            current = target_digest(self.jp, name)
            sources[name] = self.backup(item)
            if current is None:
                missing.add(name)
            else:
                require(current in (item["patched_sha256"], item["original_sha256"], r["previous"].get(name)),
                        f"当前文件与本工具记录不同，未还原任何资源：{name}")
            if downloads or current != item["original_sha256"]:
                source = sources[name]
                require(source.is_file(), f"还原需要的原版备份缺失或校验失败：{name}")
                if downloads:
                    backup_stamps[source] = file_stamp(source)
                require(digest(source) == item["original_sha256"],
                        f"还原需要的原版备份缺失或校验失败：{name}")
            if name in downloads:
                require(current is None or current == item["original_sha256"],
                        f"未完成的热更下载与仍在使用的补丁冲突：{name}。请保留分片和原件备份，"
                        "从日服官方启动器续传，完成后退出游戏及托盘启动器，再执行「意外热更后恢复」。")
                deferred[name] = current
            elif current != item["original_sha256"]:
                pending.append(name)

        def check_downloads():
            if downloads:
                require(all(path.is_file() and file_stamp(path) == stamp for path, stamp in backup_stamps.items()),
                        "还原期间原版备份发生变化，已停止写入。请核对原件备份后重试。")
                require(download_snapshot(self.jp, r["entries"]) == downloads,
                        "还原期间下载分片发生变化，已停止写入。请退出游戏及托盘启动器，重新准备官方更新。")
            else:
                ensure_no_target_downloads(self.jp, r["entries"])

        if pending or downloads:
            closed_game()
            require(self.same_version(r), "还原预检期间版本清单发生变化，已停止写入")
            check_downloads()
            r["phase"] = "restoring"
            if downloads:
                r["download_targets"] = sorted(deferred)
            self.journal(r)
            self.commit_files(r, sources, "original_sha256", missing=missing, deferred=deferred,
                              check_downloads=check_downloads)
        else:
            self.verify_result(r, "original_sha256")
        if downloads:
            closed_game()
            check_downloads()
            r.update(phase="awaiting_download", previous={})
            self.journal(r)
            return {"action": "official_download_pending", "files": len(pending), **evidence,
                    "pending_downloads": sorted({path for parts in downloads.values() for path in parts}),
                    "missing": sorted(missing.intersection(deferred))}
        r.update(phase="restored", previous={})
        r.pop("download_targets", None)
        self.journal(r)
        return {"action": "restored" if pending else "official", "files": len(pending), **evidence}

    def apply(self, stage, *, pack_policy=None):
        from pack_policy import assess, checked_policy, checked_stage_segments
        from pack_incidents import read_incidents, receipt_checksums, retained_originals
        stage = Path(stage).resolve()
        require(not stage.is_relative_to(self.jp.parent), "补丁暂存目录须位于游戏目录之外")
        plan = json.loads(local_path(stage, "plan.json").read_bytes())
        entries = checked_entries(plan)
        policy = checked_policy(plan.get("pack_policy", "auto"))
        require(pack_policy is None or pack_policy == policy, "暂存计划与选中的资源包策略不同，请重新生成。")
        require(plan.get("source_regions") == ["CN", "JP"],
                "此补丁未登记国服和日服双端来源，请使用当前工具重新生成，再执行替换。")
        mode = checked_mode(plan.get("mode"))
        check_texture_stage(stage, plan)
        declared = checked_manifests(plan.get("manifests", {}))
        require(declared, "暂存计划缺少客户端版本清单")
        planned_originals = {e["path"]: e["original_sha256"] for e in entries}
        plan_id = hashlib.sha256(json.dumps([entries, declared, plan.get("versions"), mode],
                                            sort_keys=True).encode("utf-8")).hexdigest()
        version = identity(self.jp, entries, declared)
        check_plan_version(version, declared)
        old = self.load()
        required_sources = self.check_download_completion(old)
        if required_sources:
            for package in ("raw_base_package", "raw_streaming_package"):
                path, checksum = selected_manifest(self.jp, package, "active")
                name = path.relative_to(self.jp).as_posix()
                require(declared.get(name) == checksum or
                        declared.get(name.removesuffix(".bytes") + ".hash") == digest(path.with_suffix(".hash")),
                        f"安装计划缺少当前日服文本清单的摘要，请重新生成补丁：{name}")
        old_entries = {}
        previous = {}
        previous_version = old is not None and not self.same_version(old)
        if previous_version:
            self.check_old_version(old, planned_originals)
        elif old and old["phase"] in ("restored", "awaiting_download"):
            # A same-version target may have disappeared after an earlier restore.
            # Its recorded original and the rechecked catalog still own this path.
            old_entries = {item["path"]: item for item in old["entries"] if item["path"] not in planned_originals
                           and target_digest(self.jp, item["path"]) is None}
        elif old:
            require(old["phase"] != "restoring", "上次还原尚未完成，请先重新执行「还原日服原件」，再安装补丁")
            old_entries = {item["path"]: item for item in old["entries"]}
            if old["phase"] == "applying":
                # Receipts from earlier versions do not yet name the plan. Their
                # only extra rows can be same-version files the update retires.
                matching = old.get("plan_id") == plan_id if "plan_id" in old else (
                    old["manifests"] == declared and old.get("versions") == plan.get("versions") and
                    all(old_entries.get(e["path"]) == e for e in entries) and
                    all(k in planned_originals or v["original_sha256"] == v["patched_sha256"]
                        for k, v in old_entries.items()))
                require(matching, "上次安装尚未完成，请重试原安装计划或先执行「还原日服原件」，再切换补丁")
            previous.update(old["previous"])
        sources = {}
        # Return files dropped by a new plan to their original state as part of the same transaction.
        new_names = {x["path"] for x in entries}
        for item in entries:
            name = item["path"]
            sources[name] = local_path(stage, "files/" + name)
            require(digest(sources[name]) == item["patched_sha256"], f"暂存文件摘要不符：{name}")
        for name, item in old_entries.items():
            if name not in new_names:
                entries.append(dict(item, patched_sha256=item["original_sha256"]))
                sources[name] = self.backup(item)
        if len(entries) != len(new_names):
            version = identity(self.jp, entries, declared)
            check_plan_version(version, declared)
        current = {}
        missing = set()
        for item in entries:
            name = item["path"]
            current[name] = target_digest(self.jp, name)
            if current[name] is None:
                require(name not in new_names, f"应用补丁需要的日服文件缺失，请先还原原件或完成官方下载：{name}")
                # A retired target comes only from this installation's same-version
                # receipt, and its source below is the verified original backup.
                missing.add(name)
                previous.pop(name, None)
                continue
            prior = old_entries.get(name)
            if current[name] != item["original_sha256"]:
                require(prior and prior["original_sha256"] == item["original_sha256"] and
                        current[name] in (prior["patched_sha256"], previous.get(name)),
                        f"目标与补丁所需原版或已知安装状态不同，未写入游戏：{name}")
                previous[name] = current[name]
            else:
                previous.pop(name, None)
        pending = [i["path"] for i in entries if current[i["path"]] != i["patched_sha256"]]
        if pending:
            closed_game()
        incidents = read_incidents(self.jp, self.state)
        proposed = [item for item in entries if item["path"] in new_names]
        originals = {item["path"]: (local_path(self.jp, item["path"]) if current[item["path"]] == item["original_sha256"]
                                    else self.backup(item)) for item in proposed}
        original_by_name = {name.casefold(): source for name, source in originals.items()}
        def original_file(path):
            return original_by_name.get(Path(path).relative_to(self.jp).as_posix().casefold(), path)
        retained = retained_originals(self.jp, incidents, original_path=original_file) if policy == "conservative" else {}
        held_by_name = {name.casefold(): reason for name, reason in retained.items()}
        spans = checked_stage_segments(stage, plan, proposed)
        _, rejected = assess(self.jp, stage / "files", proposed, incidents, original_path=original_file,
                             expected_segments=spans)
        rejected.update({i["path"]: held_by_name[i["path"].casefold()] for i in proposed
                         if i["path"].casefold() in held_by_name and i["patched_sha256"] != i["original_sha256"]})
        if rejected:
            raise ValueError("暂存补丁未通过当前安装的资源核验，请用当前助手重新生成。\n" +
                             "\n".join(f"{name}　{reason}" for name, reason in rejected.items()))
        # A newer stage can drop a target that the old receipt still hands to the downloader.
        watched = {item["path"] for item in entries}
        if old:
            watched.update(item["path"] for item in old["entries"])
        watched.update(required_sources)

        def check_downloads():
            ensure_no_target_downloads(self.jp, watched)
            for name, stamp in required_sources.items():
                if name not in planned_originals:
                    try:
                        current_stamp = file_stamp(local_path(self.jp, name))
                    except FileNotFoundError:
                        current_stamp = None
                    require(current_stamp == stamp,
                            f"提交期间新版文本原件已变化：{name}。请在官方客户端完成热更后重试。")
        check_downloads()
        for item in entries:
            name = item["path"]
            backup = self.backup(item)
            if not backup.exists():
                require(current[name] == item["original_sha256"], f"缺少原版备份：{name}")
                copy_atomically(local_path(self.jp, name), backup, item["original_sha256"])
            else:
                require(digest(backup) == item["original_sha256"], f"原版备份损坏：{name}")
        checksums = receipt_checksums(proposed, originals.__getitem__, sources.__getitem__)
        r = {"schema": 1, "installation": self.location, "phase": "applying", "entries": entries, "plan_id": plan_id, "mode": mode,
             "pack_policy": policy, "pack_checksums": checksums,
             "previous": previous, "manifests": declared, "identity": version, "versions": plan.get("versions")}
        unpatched = {name: digest(local_path(self.jp, name)) for name in required_sources if name not in new_names
                     and name not in old_entries}
        if unpatched:
            r["unpatched_text_sources"] = unpatched
        require(self.same_version(r), "备份期间游戏发生更新，未写入游戏")
        self.check_download_completion(old)
        check_downloads()
        if previous_version:
            self.check_old_version(old, planned_originals)
            self.archive(old)
        self.journal(r)
        try:
            self.commit_files(r, sources, "patched_sha256", missing=missing, check_downloads=check_downloads)
        except (ValueError, OSError) as exc:
            try:
                restored = self.restore()
            except (OSError, ValueError) as recovery:
                raise ValueError(f"安装中止，备份记录已保留；请重试还原。原因：{exc}；还原结果：{recovery}") from exc
            raise ValueError(f"安装中止。还原结果 {restored['action']}，原版备份已保留。原因：{exc}") from exc
        applied_at = old.get("applied_at") if old and old["phase"] == "installed" and not pending else None
        r.update(phase="installed", previous={}, applied_at=applied_at or time.time())
        self.journal(r)
        return {"action": "applied" if pending else "already_applied", "files": len(pending), "entries": len(entries)}


def apply(jp, stage, state, *, finish_update=False, after_install=None, pack_policy=None):
    from update_workflow import ensure_install_allowed, finish_if_pending

    install = NativeInstallation(jp, state)
    with exclusive(install.lock):
        ensure_install_allowed(install, finish_update)
        result = install.apply(stage, pack_policy=pack_policy)
        finish_if_pending(install, finish_update)
        if after_install is not None:
            after_install()
        return result


def restore(jp, state):
    install = NativeInstallation(jp, state)
    with exclusive(install.lock):
        return install.restore()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="安装或还原本机生成的日服补丁。还原只需要备份目录。")
    cli.add_argument("action", choices=("apply", "restore"))
    cli.add_argument("--jp", type=Path, default=DEFAULTS["JP"])
    cli.add_argument("--stage", type=Path, default=PROJECT / "local-data" / "staged")
    cli.add_argument("--state", type=Path, default=PROJECT / "local-state")
    cli.add_argument("--pack-policy", choices=("auto", "conservative"))
    args = cli.parse_args()
    try:
        response = apply(args.jp, args.stage, args.state, pack_policy=args.pack_policy) if args.action == "apply" else restore(args.jp, args.state)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f"操作未完成：{error}")
    print(json.dumps(response, ensure_ascii=False, indent=2))
