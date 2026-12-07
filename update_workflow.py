"""Keep update preparation and patch installation in order across separate runs."""

import json

from native_install import NativeInstallation, require
from translate import Installation, atomic_write, closed_game, exclusive
from update_diagnostics import describe_changed, describe_recovery, describe_text_downloads, preparation_log
from version_preflight import target_partials


def pending_update(install):
    path = install.state / "update.json"
    if not path.exists():
        return None
    data = json.loads(path.read_bytes())
    require(isinstance(data, dict) and data.get("schema") == 1 and
            data.get("installation") == install.location and data.get("phase") in ("preparing", "ready"),
            "本地更新准备记录异常。请先检查安装状态与备份目录。")
    return data["phase"]


def mark(install, phase):
    marker = {"schema": 1, "installation": install.location, "phase": phase}
    atomic_write(install.state / "update.json", json.dumps(marker).encode())


def print_missing(result):
    missing = result.get("missing", [])
    if missing:
        print(f"旧记录中仍有 {len(missing)} 个路径缺件，由官方更新器按当前版本核对是否需要下载：")
        reasons = {row["path"]: row["reason"] for row in result.get("targeted_recovery", {}).get("skipped", [])}
        for name in missing:
            print(f"  {name}" + (f"（{reasons[name]}）" if name in reasons else ""))


def print_download_handoff(result):
    print(f"本次从本地还原 {result['files']} 个无下载冲突的文件。以下分片已交给日服官方续传：")
    for path in result["pending_downloads"]:
        print(f"  {path}")
    if result["missing"]:
        print("以下原件仍缺失，正在等待官方续传：")
        for name in result["missing"]:
            print(f"  {name}")
    print("请从日服官方启动器进入游戏，让资源检查和下载完成，再退出游戏和托盘启动器。")


def describe_catalog_cleanup(result, emit=print):
    for old, current in result.get("catalog_cleanup", {}).items():
        emit(f"历史清单已成对清理　{old}（.bytes / .hash）。当前清单 {current} 的内容与官方校验及安装收据一致。")


def ensure_install_allowed(install, finish_update):
    phase = pending_update(install)
    if phase == "preparing":
        raise ValueError("上次更新前准备未完成。请重新执行「仅准备官方更新」，按提示完成还原或官方修复。")
    if phase == "ready" and not finish_update:
        raise ValueError("此安装已进入更新准备状态。完成官方更新并退出游戏和启动器后，请使用「替换并启动游玩」或「更新后仅替换」。")
    install.check_download_completion(install.load())


def finish_if_pending(install, finish_update):
    if finish_update:
        (install.state / "update.json").unlink(missing_ok=True)


def restore_recorded(install, state):
    result = install.restore()
    if result["action"] == "no_backup":
        legacy = Installation(install.jp, state)
        if legacy.read_receipt():
            result = legacy.restore()
    return result


def restore(jp, state):
    install = NativeInstallation(jp, state)
    with exclusive(install.lock):
        return restore_recorded(install, state)


def prepare_update(jp, state, *, recover=False):
    install = NativeInstallation(jp, state)
    with preparation_log(install) as emit, exclusive(install.lock):
        return prepare_locked(install, state, recover=recover, emit=emit)


def prepare_locked(install, state, *, recover, emit=print):
    closed_game()
    pending_update(install)
    mark(install, "preparing")
    result = restore_recorded(install, state)
    describe_catalog_cleanup(result, emit)
    if result.get("action") == "version_changed":
        describe_changed(install, result, emit)
    if recover and result.get("action") == "version_changed" and (result.get("still_patched") or result.get("missing")):
        from targeted_recovery import recover as recover_current_files
        recovery = recover_current_files(install)
        describe_recovery(recovery, emit)
        result = install.restore()
        result["targeted_recovery"] = recovery
    if result.get("still_patched"):
        next_step = ("请查看上面的逐项原因。保留原版备份与下载分片。若提示官方续传，请从原日服启动器完成下载。"
                     if recover else "请执行「意外热更后恢复」核验本机备份。")
        raise ValueError("以下文件仍与已登记的汉化摘要一致。" + next_step + "处理后重试「还原并启动查更」。\n"
                         + "\n".join(result["still_patched"]))
    if result["action"] == "version_changed":
        emit(f"还原后复核：已无登记的汉化文件残留。旧收据路径仍缺 {len(result.get('missing', []))} 个。")
        describe_text_downloads(install, emit)
    elif result["action"] == "no_backup":
        emit("此安装没有助手登记的补丁。")
    else:
        emit(f"本次还原 {result.get('files', 0)} 个文件。")
    for part in result.get("pending_downloads", []):
        emit(f"  等待官方续传　{part}")
    for name in result.get("missing", []):
        emit(f"  交由官方按当前版本检查的缺件　{name}")
    closed_game()
    mark(install, "ready")
    emit("可以进入官方更新。请在日服游戏内完成资源检查和所需下载，再退出游戏及托盘启动器并重新汉化。")
    return result


def print_hot_versions(label, versions):
    active = versions.get("active") if isinstance(versions, dict) else None
    if isinstance(active, dict) and active.get("CN") and active.get("JP"):
        print(f"{label}：国服热更 {active['CN']}，日服热更 {active['JP']}。")


def show_status(jp, state):
    install = NativeInstallation(jp, state)
    with exclusive(install.lock):
        pending = pending_update(install)
        status = install.inspect()
        legacy_exists = status["phase"] == "no_backup" and bool(Installation(install.jp, state).read_receipt())
    print("更新准备状态：" + {None: "未启用", "preparing": "准备中，请重新执行「仅准备官方更新」",
                        "ready": "已进入更新期，官方更新完成并退出客户端后使用「替换并启动游玩」"}[pending])
    phase = status["phase"]
    if phase == "no_backup":
        print("检测到早期启动文字备份，可用「还原日服原件」。" if legacy_exists else "当前日服安装还没有游戏内汉化的操作记录。")
        return
    phases = {"applying": "替换中断，可按同一计划重试或执行「还原日服原件」", "installed": "已完成替换",
              "awaiting_download": "无下载冲突的原件已还原，等待日服官方续传",
              "restoring": "还原中断，请先重新执行「还原日服原件」", "restored": "已完成还原"}
    print("最近操作：" + phases[phase])
    print_hot_versions("上次登记的补丁使用的资源", status.get("versions"))
    if phase in ("installed", "applying", "restoring"):
        from coverage_report import mode_label
        print("安装记录的文本模式：" + mode_label(status.get("mode")))
        from paths_config import PACK_POLICY_NAMES
        print("安装记录的资源包处理：" + PACK_POLICY_NAMES.get(status.get("pack_policy"), "早期版本未记录"))
    print("版本清单：" + ("符合操作记录" if status["same_version"] else "已变化或不完整，定点还原需核验当前清单"))
    describe_catalog_cleanup(status)
    labels = {"patched": "汉化", "original": "原版", "previous_patch": "上一份汉化", "missing": "缺失",
              "unknown": "不同版本或其他修改"}
    for row in status["files"]:
        print(f"{labels[row['status']]}  {row['path']}")
        if row["backup"] != "verified":
            print(f"  原版备份{'缺失' if row['backup'] == 'missing' else '摘要异常'}")
    print("文件状态：" + json.dumps({labels[k]: v for k, v in status["counts"].items()}, ensure_ascii=False))
    partials = target_partials(jp, status["files"])
    if partials:
        print("以下目标仍有未完成下载，请在官方客户端完成热更：\n" + "\n".join(partials))
    elif not status["same_version"]:
        if any(row["status"] in ("patched", "previous_patch", "missing") for row in status["files"]):
            print("清单变化后仍有已登记文件缺失或处于旧补丁状态。可执行「意外热更后恢复」，按当前官方清单核验本机备份。")
        else:
            print("未检测到匹配旧补丁摘要的文件。请确认两服更新已完成，再使用「替换并启动游玩」或「更新后仅替换」核对新版原件。")
    elif status["counts"].get("unknown"):
        print("有文件内容与登记摘要不符。请先在官方客户端完成资源检查。")
    elif status["counts"].get("missing"):
        print("当前版本有已登记文件缺失。「还原日服原件」或「还原并启动查更」可用校验通过的本地原版备份补回。")
    elif status["counts"].get("patched") and status["counts"].get("original"):
        print("同一版本出现原版与补丁混合。可先用「仅准备官方更新」将登记文件恢复为同一套原件。")
