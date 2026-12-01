"""Hand off to the installed official launcher after preparing the local resources."""

import subprocess

from native_install import NativeInstallation, require
from translate import closed_game, exclusive
from update_workflow import prepare_locked


def launcher_path(jp):
    name = "AZUPRO_JP_Gamelauncher"
    path = jp.parent.parent / name / (name + ".exe")
    require(path.is_file(), "未在日服游戏旁找到 Yostar 启动器。可先执行「更新前准备」，再打开平时的日服启动器。")
    return path


def run(jp, state, *, launch):
    from official_update import inspect_updates, format_report
    from public_notices import update_notices

    info = inspect_updates(jp)
    print(format_report(info), flush=True)
    try:
        notices = update_notices()
    except (OSError, ValueError) as exc:
        print(f"日服官网公告暂时无法核对：{exc}。仍可进行本地更新准备。")
    else:
        if notices:
            print("近七天日服官网发布的维护或更新公告：")
            for item in notices:
                print(f"  {item['date']}  {item['title']}  {item['url']}")
        else:
            print("日服官网近七天的公告标题未提及维护或版本更新。静默热更仍可能发生。")
    if not launch:
        print("此检查只读。要让官方客户端在原版资源上检查更新，可使用「检查更新并启动日服」。")
        return
    exe = launcher_path(jp)
    install = NativeInstallation(jp, state)
    with exclusive(install.lock):
        closed_game()
        result = prepare_locked(install, state, recover=True)
        repaired = result.get("targeted_recovery", {}).get("files", 0)
        if result["action"] == "version_changed":
            print(f"已按新版清单从本机备份恢复 {repaired} 个文件，已核对没有已知旧补丁残留。")
        elif result["action"] == "no_backup":
            print("此路径没有本工具的补丁记录。")
        else:
            print(f"已确认本工具登记的目标为原版，本次从本地还原 {result.get('files', 0)} 个文件。")
        closed_game()
        subprocess.Popen([str(exe)], cwd=exe.parent)
    print("已打开日服官方启动器。进入游戏让它完成资源检查和所需的增量下载。\n"
          "完成后退出游戏和启动器，执行「更新后替换」，再从平时的日服入口进入中文游戏。")
