"""Locate the two PC clients and persist the desktop window's preferences."""

import json
import os
from pathlib import Path

from translate import DEFAULTS, PROJECT, atomic_write, data_dir, exclusive


SETTINGS_FILE = PROJECT / "local-state" / "desktop-paths.json"
LAUNCHER = "AZUPRO_JP_Gamelauncher"
FIELDS = ("jp", "cn", "launcher")
MODE_NAMES = {"cautious": "谨慎", "relaxed": "宽松"}
PACK_POLICY_NAMES = {"auto": "自动验证", "conservative": "故障时保留原版"}
SOURCE_NAMES = {"local": "本地国服", "pack": "已导入资源包"}
LABELS = {"jp": "日服游戏", "cn": "国服游戏", "launcher": "日服启动器"}
NEEDS_BOTH = {"plan", "apply", "finish-update", "inventory", "details", "play"}
NEEDS_JP = {"status", "restore", "prepare-update", "recover-update", "check-online", "guarded-start"}


def _values(settings):
    return {key: settings.get(key, "").strip() if isinstance(settings.get(key), str) else "" for key in FIELDS}


def mode_report_path(cache, mode, pack_policy="auto"):
    label = PACK_POLICY_NAMES[pack_policy]
    suffix = f"·{label}" if pack_policy != "auto" else ""
    return cache / f"{MODE_NAMES[mode]}模式{suffix}明细.html"


def load_settings():
    try:
        settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        settings = {}
    if not isinstance(settings, dict) or settings.get("schema") != 1:
        settings = {}
    mode = settings.get("mode", "cautious")
    policy = settings.get("pack_policy", "auto")
    source = settings.get("source", "local")
    return {**_values(settings), "mode": mode if isinstance(mode, str) and mode in MODE_NAMES else "cautious",
            "pack_policy": policy if isinstance(policy, str) and policy in PACK_POLICY_NAMES else "auto",
            "source": source if isinstance(source, str) and source in SOURCE_NAMES else "local"}


def _absolute(value):
    path = Path(os.path.expandvars(str(value).strip().strip('"'))).expanduser()
    if not path.is_absolute():
        raise ValueError("请选择绝对路径")
    return path.resolve()


def _launcher_at(location):
    path = _absolute(location)
    filename = LAUNCHER + ".exe"
    candidates = (path, path / filename, path / LAUNCHER / filename)
    for candidate in candidates:
        if candidate.name.casefold() == filename.casefold() and candidate.is_file():
            return candidate.resolve()
    raise ValueError(f"未找到日服官方启动器 {filename}：{path}")


def resolve_launcher(jp, launcher=None):
    if launcher:
        return _launcher_at(launcher)
    installation = data_dir(_absolute(jp), "JP", recoverable_jp=True).parent
    return _launcher_at(installation.parent / LAUNCHER)


def _resolve(key, location, *, recoverable_jp=True):
    if key == "launcher":
        return _launcher_at(location)
    return data_dir(_absolute(location), key.upper(), recoverable_jp=recoverable_jp)


def _registry_locations():
    if os.name != "nt":
        return
    import winreg

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    # The two official Windows installers register these uninstall keys.
    installed = (("cn", "AzurPromilia_35_C000", "InstallLocation"),
                 ("launcher", "bbbc3006-6fe5-52d1-8f2c-e554c31fefef", "DisplayIcon"))
    for name, subkey, field in installed:
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, uninstall + "\\" + subkey, 0, winreg.KEY_QUERY_VALUE | view) as key:
                        value, _ = winreg.QueryValueEx(key, field)
                except OSError:
                    continue
                if isinstance(value, str) and value.strip():
                    if field == "DisplayIcon":
                        icon, comma, index = value.rpartition(",")
                        if comma and index.strip().lstrip("-").isdigit():
                            value = icon
                    yield name, Path(os.path.expandvars(value.strip().strip('"')))


def _common_bases():
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        value = os.environ.get(env)
        if value:
            yield Path(value) / "Programs" if env == "LOCALAPPDATA" else Path(value)
    if os.name == "nt":
        from ctypes import windll

        drives = windll.kernel32.GetLogicalDrives()
        for number in range(26):
            if not drives & (1 << number):
                continue
            root = Path(chr(ord("A") + number) + ":\\")
            if windll.kernel32.GetDriveTypeW(str(root)) == 3:  # Fixed disks only.
                yield from (root, root / "Games", root / "Program Files", root / "Program Files (x86)")


def _locations():
    for key, value in _registry_locations():
        yield key, value
        if key == "launcher":
            yield "jp", value.parent.parent / "AZUPRO_JP"
    for key in ("jp", "cn"):
        yield key, DEFAULTS[key.upper()]
    for base in dict.fromkeys(_common_bases()):
        yield "jp", base / "YostarGames"
        yield "jp", base / "AZUPRO_JP"
        yield "cn", base / "AzurPromilia"
        yield "cn", base / "AzurPromilia_Game"
        yield "launcher", base / "YostarGames" / LAUNCHER
        yield "launcher", base / LAUNCHER


def detect_settings(current, *, include_cn=True):
    result = dict.fromkeys(FIELDS, "")
    wanted = FIELDS if include_cn else ("jp", "launcher")

    def try_path(key, value):
        if key in wanted and value and not result[key]:
            try:
                result[key] = str(_resolve(key, value))
            except (OSError, ValueError, RuntimeError):
                pass

    for key, value in _values(current).items():
        try_path(key, value)
    if result["launcher"]:
        try_path("jp", Path(result["launcher"]).parent.parent / "AZUPRO_JP")
    if result["jp"]:
        try_path("launcher", Path(result["jp"]).parent.parent / LAUNCHER)
    if not all(result[key] for key in wanted):
        for key, value in _locations():
            try_path(key, value)
            if key == "jp" and result["jp"]:
                try_path("launcher", Path(result["jp"]).parent.parent / LAUNCHER)
            if all(result[field] for field in wanted):
                break
    if not include_cn:
        result["cn"] = _values(current)["cn"]
    return result


def _save(changes):
    with exclusive(SETTINGS_FILE.parent):
        saved = {**load_settings(), **changes}
        raw = json.dumps({"schema": 1, **saved}, ensure_ascii=False, indent=2).encode("utf-8")
        atomic_write(SETTINGS_FILE, raw)
    return saved


def save_mode(mode):
    if mode not in MODE_NAMES:
        raise ValueError("请选择谨慎或宽松文本模式")
    return _save({"mode": mode})


def save_pack_policy(policy):
    if policy not in PACK_POLICY_NAMES:
        raise ValueError("请选择资源包处理策略")
    return _save({"pack_policy": policy})


def save_source(source):
    if source not in SOURCE_NAMES:
        raise ValueError("请选择本地国服或已导入资源包")
    return _save({"source": source})


def save_settings(settings):
    result = _values(settings)
    saved = load_settings()
    for key, value in result.items():
        if value:
            if key == "cn" and saved["source"] == "pack" and value == saved["cn"]:
                continue
            result[key] = str(_resolve(key, value))
    return _save(result)


def action_paths(action, source):
    if action in ("import-pack", "download-pack", "compare-pack"):
        return ()
    if action == "export-pack":
        return ("cn",)
    if action not in NEEDS_BOTH | NEEDS_JP:
        raise ValueError(f"未知操作：{action}")
    keys = ["jp"]
    if action in NEEDS_BOTH and source == "local":
        keys.append("cn")
    if action in ("play", "guarded-start"):
        keys.append("launcher")
    return tuple(keys)


def validate_settings(settings, action):
    result = dict.fromkeys(FIELDS, "")
    source = settings.get("source", "local")
    if source not in SOURCE_NAMES:
        raise ValueError("未知国服资源来源")
    keys = action_paths(action, source)
    if action == "details":
        from coverage_details import cached_details_match
        mode, policy = settings.get("mode", "cautious"), settings.get("pack_policy", "auto")
        if cached_details_match(mode_report_path(PROJECT / "local-data", mode, policy), mode, policy):
            return result
    values = _values(settings)
    for key in keys:
        if key == "launcher":
            result[key] = str(resolve_launcher(result["jp"], values["launcher"]))
            continue
        result[key] = values[key]
        if not result[key]:
            raise ValueError(f"请先在路径设置中选择{LABELS[key]}安装目录。")
        result[key] = str(_resolve(key, result[key], recoverable_jp=action in NEEDS_JP))
    return result
