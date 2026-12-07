"""Hand off to the installed official launcher after preparing the local resources."""

import json
import subprocess

from native_install import NativeInstallation
from paths_config import resolve_launcher
from translate import closed_game, exclusive
from update_diagnostics import preparation_log
from update_workflow import prepare_locked, print_download_handoff


def open_launcher(exe):
    closed_game()
    subprocess.Popen([str(exe)], cwd=exe.parent, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def launch_after_install(exe):
    try:
        open_launcher(exe)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"汉化已通过校验，打开日服启动器失败。可从平时的日服入口游玩。原因：{exc}") from exc


def run(jp, state, *, launch, launcher=None):
    if not launch:
        from official_update import inspect_updates, format_report
        from public_notices import update_notices
        try:
            notices = update_notices()
        except (OSError, ValueError) as exc:
            print(f"官网公告读取失败：{exc}")
        else:
            if notices:
                print("日服官网近七天的维护或更新公告：")
                for item in notices:
                    print(f"  {item['date']}  {item['title']}  {item['url']}")
            else:
                print("日服官网近七天未刊登标题匹配的维护或更新公告。部分游戏内热更不刊登公告。")
        print(format_report(inspect_updates(jp)), flush=True)
        print("要核对现在的服务器版本，点击「还原并启动查更」，再从官方启动器进入游戏完成资源检查。")
        return
    install = NativeInstallation(jp, state)
    with preparation_log(install) as emit, exclusive(install.lock):
        exe = resolve_launcher(jp, launcher)
        closed_game()
        result = prepare_locked(install, state, recover=True, emit=emit)
        if result["action"] == "official_download_pending":
            print("更新准备结果：" + json.dumps(result, ensure_ascii=False))
            print_download_handoff(result)
        open_launcher(exe)
        emit("已打开日服官方启动器。进入游戏让它完成资源检查和所需的增量下载。\n"
             "完成后退出游戏和托盘启动器，回到工具窗口，点击「替换并启动游玩」。")
