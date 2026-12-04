"""Connect desktop controls to the same CLI used for offline installation tests."""

from pathlib import Path
import sys

from paths_config import NEEDS_BOTH, detect_settings, load_settings, save_mode, save_settings, save_source, validate_settings
from translate import PROJECT


def pack_version():
    from cn_pack import active_info
    info = active_info(PROJECT / "local-data" / "cn-packs")
    return info["version"] if info else None


def command(action, settings):
    paths = validate_settings(settings, action)
    python = Path(sys.executable)
    if python.name.casefold() == "pythonw.exe" and python.with_name("python.exe").is_file():
        python = python.with_name("python.exe")
    argv = [str(python), "-X", "utf8", "-u", "-B", str(PROJECT / "full_translation.py"), action]
    for name in ("jp", "cn", "launcher"):
        if paths.get(name):
            argv.extend(["--" + name, str(paths[name])])
    if action in ("plan", "details", "apply", "finish-update", "play"):
        argv.extend(["--mode", settings.get("mode", "cautious")])
    if action in NEEDS_BOTH:
        argv.extend(["--source", settings.get("source", "local")])
    if action in ("import-pack", "export-pack"):
        key = "pack" if action == "import-pack" else "output"
        path = Path(settings.get(key, ""))
        if not path.is_absolute():
            raise ValueError("请选择资源包索引文件。" if key == "pack" else "请选择导出文件夹。")
        argv.extend(["--" + key, str(path)])
    return argv


if __name__ == "__main__":
    try:
        from desktop_ui import main
        main()
    except Exception as exc:
        from ctypes import windll
        windll.user32.MessageBoxW(None, f"窗口启动失败：{exc}", "蓝色星原 · 日服汉化助手", 0x10)
        sys.exit(1)
