"""Read the official JP client's last local update result without starting the client."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import re

from version_preflight import selected_manifest


HOT_PACKAGES = ("default_package", "raw_base_package", "raw_streaming_package", "raw_nostreaming_package")
LOG_NAME = re.compile(r"MJLog_([0-9]{4}_[0-9]{4}_[0-9]{4}_[0-9]{2})\.log")
VECTOR = rb"([0-9]{1,12}(?:\.[0-9]{1,12}){4})"
PREFIX = rb"\[([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]{1,6})?\]\[[0-9]+\]\[Important\]-\[Login\]-"
ASSET_RESULT = re.compile(
    PREFIX + rb"\[Version Info\]Asset\s+server:\[" + VECTOR
    + rb"\]\s+client:\[" + VECTOR + rb"\]\s*"
)
INITIALIZE_TARGET = re.compile(
    PREFIX + re.escape("[FsmRequestVersionClient] 进入 FsmInitializePackage, assetVersion:".encode("utf-8"))
    + VECTOR + rb"\s*"
)

FSM_TRANSITION = re.compile(
    rb"\[([0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?)\]\[[0-9]+\]\[Important\]-\[None\]-"
    rb"Lens\.Gameplay\.Managers\.(Fsm[A-Za-z]+) --> Lens\.Gameplay\.Managers\.(Fsm[A-Za-z]+)\s*"
)
HOTFIX_STAGES = {
    (b"FsmUpdatePackageVersion", b"FsmUpdatePackageManifest"): "catalog_start",
    (b"FsmUpdatePackageManifest", b"FsmPreDownloadImportFiles"): "catalog_done",
    (b"FsmPreDownloadImportFiles", b"FsmCreatePackageDownloader"): "downloader",
    (b"FsmCreatePackageDownloader", b"FsmDownloadPackageFiles"): "downloading",
    (b"FsmCreatePackageDownloader", b"FsmDownloadPackageOver"): "download_over",
    (b"FsmDownloadPackageFiles", b"FsmDownloadPackageOver"): "download_over",
}
STAGE_LABELS = {"catalog_start": "开始更新资源清单", "catalog_done": "结束清单更新阶段",
                "downloader": "创建资源下载器", "downloading": "进入资源文件下载阶段",
                "download_over": "进入下载收尾阶段"}


def latest_hotfix_session(jp):
    """Only surface recognized transitions from the latest log, without account data."""
    folder = Path(jp).parent / "PersistentDataPath/Log"
    try:
        path = max((p for p in folder.glob("MJLog_*.log") if LOG_NAME.fullmatch(p.name)), default=None)
        if path is None:
            return None
        events = []
        with path.open("rb") as stream:
            for number, line in enumerate(stream, 1):
                if b" --> " not in line:
                    continue
                match = FSM_TRANSITION.fullmatch(line)
                if not match:
                    continue
                stage = HOTFIX_STAGES.get((match[2], match[3]))
                if stage == "catalog_start":
                    events = []
                elif not events or not stage:
                    continue
                events.append((stage, match[1].decode("ascii"), number))
        return {"file": path.name, "events": events}
    except OSError:
        return None


def hotfix_lines(session):
    if not session or not session["events"]:
        return ["最近一次游戏日志未提供可识别的热更阶段。"]
    lines = [f"最近一次日服会话 {session['file']}（游戏记录的本地时间）"]
    for stage, clock, number in session["events"]:
        lines.append(f"  {clock}  {STAGE_LABELS[stage]}（第 {number} 行）")
    last = session["events"][-1][0]
    if last in ("catalog_start", "catalog_done", "downloader"):
        lines.append("这次会话未记录进入资源文件下载或下载收尾阶段。是否点击取消，日志无法判定。")
    elif last == "downloading":
        lines.append("这次会话已进入资源下载，但日志未记录下载收尾。")
    return lines


def _session_records(path, started):
    with path.open("rb") as stream:
        for line in stream:
            if b"[Version Info]" in line:
                source, match = "login", ASSET_RESULT.fullmatch(line)
            elif b"[FsmRequestVersionClient]" in line and b"FsmInitializePackage" in line:
                source, match = "initialization", INITIALIZE_TARGET.fullmatch(line)
            else:
                continue
            try:
                if not match:
                    raise ValueError
                clock = datetime.strptime(match[1].decode("ascii"), "%H:%M:%S").time()
            except ValueError:
                yield None
                continue
            observed = datetime.combine(started.date(), clock)
            if observed < started:
                observed += timedelta(days=1)
            yield {"source": source, "observed_at_local": observed.isoformat(sep=" "),
                   "server": [int(x) for x in match[2].split(b".")],
                   "client": [int(x) for x in match[3].split(b".")] if source == "login" else None}


def _official_history(folder):
    candidates = []
    for path in folder.glob("MJLog_*.log"):
        match = LOG_NAME.fullmatch(path.name)
        if match:
            try:
                candidates.append((datetime.strptime(match[1], "%Y_%m%d_%H%M_%S"), path))
            except ValueError:
                continue
    last, previous, change = None, None, None
    issue = "no_official_result"
    for started, path in sorted(candidates)[-16:]:
        if last:
            issue = "newer_unconfirmed_session"
        try:
            for record in _session_records(path, started):
                if record is None:
                    last, previous, issue = None, None, "unknown_log_format"
                    continue
                last, issue = record, None
                # The initialization target can precede the actual download. Only a
                # paired, matching server/client record confirms the installed revision.
                client = record["client"]
                if client is None:
                    continue
                if client != record["server"] or len(set(client[1:])) != 1:
                    continue
                if (previous and previous["client"][0] == client[0] and previous["client"][1] < client[1]
                        and previous["observed_at_local"] <= record["observed_at_local"]):
                    change = {"from": previous["client"][1], "to": client[1],
                              "observed_at_local": record["observed_at_local"]}
                previous = record
        except OSError:
            last, previous, issue = None, None, "unreadable_log"
    return last, issue, change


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
        last, issue, change = _official_history(jp.parent / "PersistentDataPath/Log")
    except OSError:
        last, issue, change = None, "unreadable_log", None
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
            "last_installed_change": change,
            "client_versions": versions, "local_packages": packages, "pending_packages": [],
            "hotfix_session": latest_hotfix_session(jp)}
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
    if (server[0] != packages["static_package"] or len(set(server[1:])) != 1
            or (client is not None and (client[0] != server[0] or len(set(client[1:])) != 1))):
        info["reason"] = "unmapped_release"
        return info
    target = server[1]
    if any(packages[package] > target or (client is not None and packages[package] < client[1])
           for package in HOT_PACKAGES):
        info["reason"] = "different_local_release"
        return info
    pending = [package for package in HOT_PACKAGES if packages[package] < target]
    if pending:
        info.update(status="update_detected", reason="observed_pending", pending_packages=pending)
    else:
        info["reason"] = "last_result_already_installed"
    return info


REASONS = {
    "unknown_log_format": "最新的游戏版本记录无法按已知格式读取。",
    "no_official_result": "未找到可识别的官方版本记录。",
    "newer_unconfirmed_session": "较新的游戏会话没有可识别的版本记录。",
    "unreadable_log": "无法读取官方版本记录。",
    "client_version_inconsistent": "启动器配置和整包清单的游戏版本缺失或不一致。",
    "incomplete_catalog": "至少一个本地资源包缺少可验证的清单。",
    "unmapped_release": "版本槽位已发生分化，无法确定与本地包的对应关系。",
    "different_local_release": "本机资源版本已改变，超出上次官方记录可验证的范围。",
    "last_result_already_installed": "本机清单已达到上次游戏日志记录的资源版本。",
    "observed_pending": "以下资源包的本地清单仍低于上次游戏日志记录的目标版本。",
}


def format_report(info):
    lines = []
    change = info.get("last_installed_change")
    if change:
        lines.append(f"游戏日志记录的客户端资源版本变化：{change['from']} → {change['to']}。"
                     f"本机游戏日志于 {change['observed_at_local']} 确认了新修订。")
    if info["pending_packages"]:
        lines.append("待更新包：" + "、".join(info["pending_packages"]))
    if info["last_official_check"]:
        last = info["last_official_check"]
        server = ".".join(map(str, last["server"]))
        if last["client"] is None:
            lines.append(f"上次游戏资源初始化（本机时间）{last['observed_at_local']}，目标 {server}。")
        else:
            client = ".".join(map(str, last["client"]))
            lines.append(f"上次游戏版本记录（本机时间）{last['observed_at_local']}，当时服务器 {server}，客户端 {client}。")
    lines.append("本机整包：" + "，".join(f"{name} {value or '未知'}" for name, value in info["client_versions"].items()))
    lines.append("本机各包：" + "，".join(f"{name} {value if value is not None else '未知'}"
                                          for name, value in info["local_packages"].items()))
    if info.get("hotfix_session"):
        lines.extend(hotfix_lines(info["hotfix_session"]))
    if info["reason"] == "last_result_already_installed":
        lines.append("清单记录新版应有的文件和校验值。仅凭清单版本，无法确认资源文件已下载齐全。")
    lines.append(("已发现待更新的游戏内资源。" if info["status"] == "update_detected" else "本次启动是否还有热更：未知。")
                 + REASONS[info["reason"]] + " 当前服务器目标需由日服游戏内资源检查确认。")
    return "\n".join(lines)
