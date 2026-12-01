"""Read the official JP client's last local update result without starting the client."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import re

from version_preflight import selected_manifest


HOT_PACKAGES = ("default_package", "raw_base_package", "raw_streaming_package", "raw_nostreaming_package")
LOG_NAME = re.compile(r"MJLog_([0-9]{4}_[0-9]{4}_[0-9]{4}_[0-9]{2})\.log")
VECTOR = rb"([0-9]{1,12}(?:\.[0-9]{1,12}){4})"
ASSET_RESULT = re.compile(
    rb"\[([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]{1,6})?\]\[[0-9]+\]"
    rb"\[Important\]-\[Login\]-\[Version Info\]Asset\s+server:\[" + VECTOR
    + rb"\]\s+client:\[" + VECTOR + rb"\]\s*"
)


def _last_official_check(folder):
    candidates = []
    for path in folder.glob("MJLog_*.log"):
        match = LOG_NAME.fullmatch(path.name)
        if match:
            try:
                candidates.append((datetime.strptime(match[1], "%Y_%m%d_%H%M_%S"), path))
            except ValueError:
                continue
    later_session = False
    for started, path in sorted(candidates, reverse=True):
        found, malformed = None, False
        with path.open("rb") as stream:
            for line in stream:
                if b"[Version Info]" not in line:
                    continue
                # Only this documented-in-log message records the server and client asset
                # revisions together. Discard the entire line if its layout has changed.
                record = ASSET_RESULT.fullmatch(line)
                if record is None:
                    found, malformed = None, True
                    continue
                try:
                    clock = datetime.strptime(record[1].decode("ascii"), "%H:%M:%S").time()
                except ValueError:
                    found, malformed = None, True
                    continue
                observed = datetime.combine(started.date(), clock)
                if observed < started:
                    observed += timedelta(days=1)
                found = {
                    "observed_at_local": observed.isoformat(sep=" "),
                    "server": [int(x) for x in record[2].split(b".")],
                    "client": [int(x) for x in record[3].split(b".")],
                }
                malformed = False
        if malformed:
            return None, "unknown_log_format"
        if found is not None:
            return found, "newer_unconfirmed_session" if later_session else None
        later_session = True
    return None, "no_official_result"


def _launcher_version(path, tag):
    try:
        with path.open(encoding="utf-8-sig") as stream:
            info = json.load(stream)
        if isinstance(info, dict) and info.get(tag) == "AZUPRO_JP":
            value = info.get("version")
            if isinstance(value, str) and re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8}){1,3}", value):
                return value
    except (OSError, ValueError):
        pass
    return None


def inspect_updates(jp):
    """Return historical official asset versions and today's verified on-disk versions.

    jp is the installed AzurPromiliaJP_Data directory. An equal comparison stays
    unknown because the recorded result represents the time of the official check.
    """
    jp = Path(jp)
    try:
        last, issue = _last_official_check(jp.parent / "PersistentDataPath/Log")
    except OSError:
        last, issue = None, "unreadable_log"
    versions = {
        "game-launcher-config.json": _launcher_version(jp.parent / "game-launcher-config.json", "tag"),
        "manifest.json": _launcher_version(jp.parent / "manifest.json", "name"),
    }
    packages = {}
    for package in ("static_package", *HOT_PACKAGES):
        try:
            path, _ = selected_manifest(jp, package, "active")
            packages[package] = int(path.stem.rsplit("_", 1)[1])
        except (OSError, ValueError):
            packages[package] = None
    info = {"status": "unknown", "reason": issue, "last_official_check": last,
            "client_versions": versions, "local_packages": packages, "pending_packages": []}
    if issue:
        return info
    if None in versions.values() or len(set(versions.values())) != 1:
        info["reason"] = "client_version_inconsistent"
        return info
    if None in packages.values():
        info["reason"] = "incomplete_catalog"
        return info
    server, client = last["server"], last["client"]
    # Local JP observations tie slot 0 to the built-in release and the other
    # four to a common hotfix revision. The log does not label individual slots.
    # Never infer an ordering between the hotfix packages from equal numbers.
    if not (server[0] == client[0] == packages["static_package"]
            and len(set(server[1:])) == len(set(client[1:])) == 1):
        info["reason"] = "unmapped_release"
        return info
    previous, target = client[1], server[1]
    if any(not previous <= packages[package] <= target for package in HOT_PACKAGES):
        info["reason"] = "different_local_release"
        return info
    pending = [package for package in HOT_PACKAGES if packages[package] < target]
    if pending:
        info.update(status="update_detected", reason="observed_pending", pending_packages=pending)
    else:
        info["reason"] = "last_result_already_installed"
    return info


REASONS = {
    "unknown_log_format": "最新官方版本记录的格式已变化。",
    "no_official_result": "未找到可识别的官方版本记录。",
    "newer_unconfirmed_session": "较新的游戏会话没有可识别的版本记录。",
    "unreadable_log": "无法读取官方版本记录。",
    "client_version_inconsistent": "启动器配置和整包清单的游戏版本缺失或不一致。",
    "incomplete_catalog": "至少一个本地资源包缺少可验证的清单。",
    "unmapped_release": "版本槽位已发生分化，无法确定与本地包的对应关系。",
    "different_local_release": "本机资源版本已改变，超出上次官方记录可验证的范围。",
    "last_result_already_installed": "本机清单已达到上次公布的版本。",
    "observed_pending": "上次官方检查已返回较新版本，以下包的本地清单仍低于该版本。",
}


def format_report(info):
    first = ("已发现上次官方检查公布的待更新资源" if info["status"] == "update_detected"
             else "启动前尚未确认本次游戏内热更")
    lines = [first, REASONS[info["reason"]]]
    if info["pending_packages"]:
        lines.append("待更新包：" + "、".join(info["pending_packages"]))
    if info["last_official_check"]:
        last = info["last_official_check"]
        server = ".".join(map(str, last["server"]))
        client = ".".join(map(str, last["client"]))
        lines.append(f"上次官方检查（本机时间）{last['observed_at_local']}，当时服务器 {server}，客户端 {client}。")
    lines.append("本机整包：" + "，".join(f"{name} {value or '未知'}" for name, value in info["client_versions"].items()))
    lines.append("本机各包：" + "，".join(f"{name} {value if value is not None else '未知'}"
                                          for name, value in info["local_packages"].items()))
    lines.append("官方服务器可能在上次检查后发布热更，实时结果以官方客户端为准。")
    return "\n".join(lines)
