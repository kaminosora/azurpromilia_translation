"""Install a versioned local resource plan and restore its verified original files."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from translate import DEFAULTS, PROJECT, atomic_write, closed_game, data_dir, exclusive


PKG = r"[a-z0-9_]+_package"
BUNDLE = r"[A-Za-z0-9_-]+\.r"
RESOURCE = re.compile(rf"(?:StreamingAssets/\.res/(?P<builtin>{PKG})/{BUNDLE}|\.res/(?P<cache>{PKG})/BundleFiles/{BUNDLE}|resources\.assets)")
MANIFEST = re.compile(rf"(?:StreamingAssets/\.res/{PKG}|\.res/{PKG}/ManifestFiles)/[A-Za-z0-9_.-]+\.(?:bytes|hash|version|json)")
SHA256 = re.compile(r"[0-9a-f]{64}")
CLIENT_METADATA = {"../manifest.json", "../UnityPlayer.dll"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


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


def identity(jp, entries, expected):
    names = set(expected)
    if (jp.parent / "manifest.json").is_file():
        names.add("../manifest.json")
    # A new hotfix can leave the previous manifest in place. Record the full
    # set of active revision identifiers for every package this plan changes.
    packages = {name for e in entries for name in RESOURCE.fullmatch(e["path"]).groups() if name}
    revisions = []
    for pkg in sorted(packages):
        for folder in (jp / "StreamingAssets/.res" / pkg, jp / ".res" / pkg / "ManifestFiles"):
            for file in sorted(folder.glob("0release_*")):
                if file.suffix not in (".hash", ".version", ".bytes") or not file.is_file():
                    continue
                rel = file.relative_to(jp).as_posix()
                revisions.append(rel)
                if file.suffix != ".bytes" or not file.with_suffix(".hash").is_file():
                    names.add(rel)
    actual = {}
    for name in sorted(names):
        path = local_path(jp.parent, name[3:]) if name in CLIENT_METADATA else local_path(jp, name)
        actual[name] = digest(path)
    return {"hashes": actual, "revisions": revisions}


def check_plan_version(actual, declared):
    require(all(actual["hashes"][k] == v for k, v in declared.items()), "补丁对应的客户端清单已经更新")
    # A launcher may add revision N+1 but keep N and its valid digest. Compare
    # revision numbers independently for bundled and cached manifests.
    def latest(paths):
        revisions = {}
        for path in paths:
            match = re.fullmatch(r"(.+/0release_[A-Za-z0-9_]+)_([0-9]+)\.(?:hash|version|bytes)", path)
            if match:
                family, value = match.groups()
                revisions[family] = max(int(value), revisions.get(family, -1))
        return revisions

    installed = latest(actual["revisions"])
    for family, value in latest(declared).items():
        require(installed.get(family, value) <= value, "本机已有比暂存计划更新的资源版本，请重新生成补丁")


def copy_atomically(source, destination, expected, guard=None):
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
        os.replace(temp, destination)
        require(digest(destination) == expected, f"替换后回读失败：{destination}")
    finally:
        temp.unlink(missing_ok=True)


class NativeInstallation:
    def __init__(self, jp, state):
        self.jp = data_dir(Path(jp), "JP")
        self.location = os.path.normcase(str(self.jp))
        location_id = hashlib.sha256(self.location.encode()).hexdigest()[:24]
        self.state = Path(state).resolve() / location_id / "native"
        require(not self.state.is_relative_to(self.jp.parent), "备份目录须位于游戏目录之外")
        require(self.state.resolve() == self.state and (self.state / "original").resolve() == self.state / "original",
                "备份目录包含目录链接")
        self.lock = Path(tempfile.gettempdir()) / "azurpromilia-translation-locks" / location_id
        self.receipt = self.state / "receipt.json"

    def backup(self, item):
        return self.state / "original" / item["original_sha256"]

    def journal(self, receipt):
        atomic_write(self.receipt, json.dumps(receipt, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def load(self):
        if not self.receipt.exists():
            return None
        r = json.loads(self.receipt.read_bytes())
        require(r.get("installation") == self.location and r.get("phase") in ("applying", "installed", "restoring", "restored"),
                "原生补丁备份记录损坏或属于其他安装")
        r["entries"] = checked_entries(r)
        r["manifests"] = checked_manifests(r["manifests"])
        require(isinstance(r["identity"], dict), "原生补丁缺少版本身份")
        previous = r.get("previous", {})
        require(isinstance(previous, dict) and set(previous) <= {e["path"] for e in r["entries"]} and
                all(isinstance(v, str) and SHA256.fullmatch(v) for v in previous.values()), "中断恢复记录无效")
        return r

    def same_version(self, receipt):
        try:
            return identity(self.jp, receipt["entries"], receipt["manifests"]) == receipt["identity"]
        except FileNotFoundError:
            return False

    def commit_files(self, receipt, sources, field):
        for item in receipt["entries"]:
            name = item["path"]
            target = local_path(self.jp, name)
            before = digest(target)
            allowed = {item["original_sha256"], item["patched_sha256"], receipt["previous"].get(name)}
            require(before in allowed, f"资源已被更新或被其他工具修改：{name}")
            if before == item[field]:
                continue

            def verify():
                closed_game()
                require(self.same_version(receipt), "提交期间版本清单发生变化，操作已停止")
                require(digest(local_path(self.jp, name)) == before, f"提交期间目标发生变化：{name}")

            copy_atomically(sources[name], target, item[field], verify)
        require(self.same_version(receipt), "操作期间游戏已更新，请检查客户端状态")

    def restore(self):
        r = self.load()
        if not r:
            return {"action": "no_backup", "files": 0}
        if not self.same_version(r):
            remaining, changed, absent = [], [], []
            for item in r["entries"]:
                name = item["path"]
                try:
                    current = digest(local_path(self.jp, name))
                except FileNotFoundError:
                    absent.append(name)
                    continue
                if current == item["original_sha256"]:
                    continue
                if current in (item["patched_sha256"], r["previous"].get(name)):
                    remaining.append(name)
                else:
                    changed.append(name)
            return {"action": "version_changed", "files": 0, "still_patched": remaining,
                    "updated_or_unknown": changed, "missing": absent,
                    "message": "资源清单已变更，已保留新版文件。检测到残留时，请在日服启动器中修复游戏文件。"}
        sources = {}
        changes = 0
        for item in r["entries"]:
            name = item["path"]
            current = digest(local_path(self.jp, name))
            sources[name] = self.backup(item)
            require(current in (item["patched_sha256"], item["original_sha256"], r["previous"].get(name)),
                    f"当前文件与本工具记录不同，未还原任何资源：{name}")
            if current != item["original_sha256"]:
                changes += 1
                require(digest(sources[name]) == item["original_sha256"], f"原版备份校验失败：{name}")
        if changes:
            closed_game()
            r["phase"] = "restoring"
            self.journal(r)
            self.commit_files(r, sources, "original_sha256")
        r.update(phase="restored", previous={})
        self.journal(r)
        return {"action": "restored" if changes else "official", "files": changes}

    def apply(self, stage):
        stage = Path(stage).resolve()
        require(not stage.is_relative_to(self.jp.parent), "补丁暂存目录须位于游戏目录之外")
        plan = json.loads(local_path(stage, "plan.json").read_bytes())
        entries = checked_entries(plan)
        declared = checked_manifests(plan.get("manifests", {}))
        version = identity(self.jp, entries, declared)
        check_plan_version(version, declared)
        old = self.load()
        old_entries = {}
        previous = {}
        if old and old["phase"] != "restored" and self.same_version(old):
            old_entries = {item["path"]: item for item in old["entries"]}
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
        for item in entries:
            name = item["path"]
            current[name] = digest(local_path(self.jp, name))
            prior = old_entries.get(name)
            if current[name] != item["original_sha256"]:
                require(prior and prior["original_sha256"] == item["original_sha256"] and
                        current[name] in (prior["patched_sha256"], previous.get(name)),
                        f"目标与补丁所需原版或已知安装状态不同，未写入游戏：{name}")
                previous[name] = current[name]
            else:
                previous.pop(name, None)
        changes = sum(current[i["path"]] != i["patched_sha256"] for i in entries)
        if changes:
            closed_game()
        for item in entries:
            name = item["path"]
            backup = self.backup(item)
            if not backup.exists():
                require(current[name] == item["original_sha256"], f"缺少原版备份：{name}")
                copy_atomically(local_path(self.jp, name), backup, item["original_sha256"])
            else:
                require(digest(backup) == item["original_sha256"], f"原版备份损坏：{name}")
        r = {"schema": 1, "installation": self.location, "phase": "applying", "entries": entries,
             "previous": previous, "manifests": declared, "identity": version, "versions": plan.get("versions")}
        require(self.same_version(r), "备份期间游戏发生更新，未写入游戏")
        self.journal(r)
        try:
            self.commit_files(r, sources, "patched_sha256")
        except (ValueError, OSError) as exc:
            try:
                restored = self.restore()
            except (OSError, ValueError) as recovery:
                raise ValueError(f"安装中止，备份记录已保留；请重试还原。原因：{exc}；还原结果：{recovery}") from exc
            raise ValueError(f"安装中止。还原结果 {restored['action']}，原版备份已保留。原因：{exc}") from exc
        r.update(phase="installed", previous={})
        self.journal(r)
        return {"action": "applied" if changes else "already_applied", "files": changes, "entries": len(entries)}


def apply(jp, stage, state):
    install = NativeInstallation(jp, state)
    with exclusive(install.lock):
        return install.apply(stage)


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
    args = cli.parse_args()
    try:
        response = apply(args.jp, args.stage, args.state) if args.action == "apply" else restore(args.jp, args.state)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f"操作未完成：{error}")
    print(json.dumps(response, ensure_ascii=False, indent=2))
