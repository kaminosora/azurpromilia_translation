"""Run the unified Windows entry point on a private copy of every file in a finished plan."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
import native_install
import full_translation
from coverage_report import mode_label
from translate import DEFAULTS, Installation, TARGET, atomic_write, data_dir


def check(ok, message):
    if not ok:
        raise ValueError(message)


def launch(action, jp, state, stage=None, *, mode=None, expect_error=None):
    args = [str(PROJECT / "汉化助手.cmd"), action, "--jp", str(jp), "--state", str(state)]
    if stage:
        args += ["--stage", str(stage)]
    if mode:
        args += ["--mode", mode]
    # The entry point forwards %*. Keep path boundaries through cmd parsing.
    for value in args:
        check(not any(ch in value for ch in '%"\r\n'), "测试路径含 cmd 不能直接转发的字符")
    command = '"' + " ".join('"' + value + '"' for value in args) + '"'
    cmd = '"' + os.environ["ComSpec"] + '" /d /v:off /s /c ' + command
    result = subprocess.run(cmd, executable=os.environ["ComSpec"], cwd=PROJECT,
                            env={**os.environ, "PYTHONUTF8": "1"},
                            capture_output=True, encoding="utf-8", errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if expect_error:
        check(bool(result.returncode) and expect_error in result.stderr + result.stdout,
              f"{action} 未按预期阻止操作：{result.returncode}，{result.stderr}")
    elif result.returncode:
        raise RuntimeError(f"{action} 返回 {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def command_result(output, prefix):
    lines = [line[len(prefix):] for line in output.splitlines() if line.startswith(prefix)]
    check(len(lines) == 1, f"启动脚本未输出唯一结果 {prefix!r}")
    return json.loads(lines[0])


def source_for(live, state_root, entry):
    name, expected = entry["path"], entry["original_sha256"]
    current = native_install.local_path(live, name)
    live_digest = native_install.digest(current)
    if live_digest == expected:
        return current, live_digest, "installed_original"
    native = native_install.NativeInstallation(live, state_root)
    candidates = [native.backup(entry)]
    if name == TARGET:
        candidates.append(Installation(live, state_root).directory / (expected + ".original"))
    for backup in candidates:
        if backup.is_file() and native_install.digest(backup) == expected:
            return backup, live_digest, "verified_backup"
    raise ValueError(f"正式日服原件与计划不同，且无匹配的原版备份：{name}")


def metadata_file(jp, name):
    if name == "../manifest.json":
        return jp.parent / "manifest.json"
    return jp / name


def simulate_unexpected_update(jp, state, stage, entries):
    """Simulate a new launcher manifest that still references the same pack contents on this private copy."""
    launch("apply", jp.parent, state, stage)
    manifest = jp.parent / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["version"] = str(data["version"]) + ".987654"
    manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    downloaded = entries[0]
    target = jp / downloaded["path"]
    shutil.copyfile(native_install.NativeInstallation(jp, state).backup(downloaded), target)
    original_time = target.stat().st_mtime_ns
    output = launch("recover-update", jp.parent, state)
    result = command_result(output, "更新准备结果：")
    recovered = result["targeted_recovery"]
    check(result["action"] == "version_changed" and not result["still_patched"], "模拟意外热更后仍有旧补丁")
    check(set(recovered["restored"]) == {e["path"] for e in entries} - {downloaded["path"]},
          "定点恢复的目标与模拟更新后留下的补丁不同")
    check(target.stat().st_mtime_ns == original_time, "定点恢复改写了模拟中已由官方更新完成的文件")
    return {"restored": recovered["files"], "already_original": downloaded["path"], "remaining": result["still_patched"]}


def exercise(stage, live, source_state, output=None, *, simulate_hotfix=False, switch_stage=None):
    check(os.name == "nt", "此验收需要 Windows 原生 cmd.exe")
    stage = Path(stage).resolve()
    if switch_stage:
        switch_stage = Path(switch_stage).resolve()
    live = data_dir(Path(live), "JP")
    if output:
        output = Path(output).resolve()
        check(output.suffix.lower() == ".json" and not output.is_relative_to(live.parent) and not output.is_relative_to(stage)
              and not (switch_stage and output.is_relative_to(switch_stage)),
              "验收报告须为游戏和补丁暂存目录以外的 .json 文件")
    plan_path = stage / "plan.json"
    stage_id = native_install.digest(plan_path)
    plan = json.loads(plan_path.read_bytes())
    entries = native_install.checked_entries(plan)
    declared = native_install.checked_manifests(plan.get("manifests", {}))
    first = {e["path"]: e for e in entries}
    targets = dict(first)
    if switch_stage:
        switch_path = switch_stage / "plan.json"
        switch_id = native_install.digest(switch_path)
        other = json.loads(switch_path.read_bytes())
        check({plan.get("mode"), other.get("mode")} == {"cautious", "relaxed"}, "切换验收需要谨慎、宽松各一份计划")
        check(declared == native_install.checked_manifests(other.get("manifests", {})) and
              plan["versions"] == other["versions"], "切换验收需要两份游戏版本和清单相同的计划")
        second = {e["path"]: e for e in native_install.checked_entries(other)}
        for name, e in second.items():
            target = targets.setdefault(name, e)
            check(target["original_sha256"] == e["original_sha256"], f"两份计划的日服原件不同：{name}")
            source = native_install.local_path(switch_stage, "files/" + name)
            check(native_install.digest(source) == e["patched_sha256"], f"切换计划的暂存文件与摘要不符：{name}")
    identity = native_install.identity(live, targets.values(), declared)
    native_install.check_plan_version(identity, declared)
    report = {"plan_sha256": stage_id, "mode": plan.get("mode"), "versions": plan.get("versions"), "files": {}, "commands": {}}
    if switch_stage:
        report.update(switch_plan_sha256=switch_id, switch_mode=other["mode"])
    with tempfile.TemporaryDirectory(prefix="azp-native-copy-") as work:
        workspace = Path(work).resolve()
        check(not workspace.is_relative_to(live.parent), "临时目录不得位于正式客户端中")
        jp = workspace / "Game copy" / live.name
        jp.mkdir(parents=True)
        state = workspace / "Local state"
        for name, e in targets.items():
            original, live_hash, origin = source_for(live, source_state, e)
            source = original
            if name in first:
                source = native_install.local_path(stage, "files/" + name)
                check(native_install.digest(source) == e["patched_sha256"], f"暂存文件与计划不符：{name}")
            dest = jp / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, dest)
            check(not dest.samefile(original), f"副本与原件物理文件相同：{name}")
            report["files"][name] = {"source": origin, "live_sha256": live_hash,
                                     "original_sha256": e["original_sha256"],
                                     "patched_sha256": first[name]["patched_sha256"] if name in first else e["original_sha256"],
                                     "original_bytes": dest.stat().st_size, "patched_bytes": source.stat().st_size}
            if switch_stage:
                report["files"][name]["switch_sha256"] = (second[name]["patched_sha256"] if name in second
                                                          else e["original_sha256"])
        if not (jp / TARGET).exists():
            shutil.copyfile(live / TARGET, jp / TARGET)
        catalogs = {name[:-5] + ".bytes" for name in declared if name.endswith(".hash")}
        for name in sorted(set(identity["revisions"]) | identity["hashes"].keys() | catalogs):
            dest = metadata_file(jp, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(metadata_file(live, name), dest)
        check(native_install.identity(jp, targets.values(), declared) == identity, "临时安装的真实版本身份与正式安装不同")

        def hashes(checkpoint, field):
            for name, row in report["files"].items():
                observed = native_install.digest(jp / name)
                check(observed == row[field], f"{checkpoint} 的 SHA-256 不匹配：{name}")
                row[checkpoint] = observed

        def status(field):
            output = launch("status", jp.parent, state)
            for e in entries:
                expected = "汉化" if e[field] == e["patched_sha256"] else "原版"
                check(f"{expected}  {e['path']}" in output.splitlines(), f"状态命令未正确识别 {e['path']}")
            return command_result(output, "文件状态：")

        print(f"临时安装已复制 {len(targets)} 个原件并核对清单。", flush=True)
        preview = launch("plan", jp.parent, state, stage)
        check("预览完成" in preview, "范围检查命令未完成")
        hashes("before_sha256", "original_sha256")
        actions = report["commands"]
        actions["apply"] = command_result(launch("apply", jp.parent, state, stage), "安装结果：")
        check(actions["apply"]["action"] == "applied", "首次安装未写入预期资源")
        hashes("applied_sha256", "patched_sha256")
        actions["status_patched"] = status("patched_sha256")
        print("首次安装的逐文件 SHA-256 与安装状态均已核对。", flush=True)
        mtimes = {e["path"]: (jp / e["path"]).stat().st_mtime_ns for e in entries}
        actions["reapply"] = command_result(launch("apply", jp.parent, state, stage), "安装结果：")
        check(actions["reapply"]["action"] == "already_applied" and actions["reapply"]["files"] == 0,
              "重复安装未识别已有的完整补丁")
        hashes("reapplied_sha256", "patched_sha256")
        check(mtimes == {n: (jp / n).stat().st_mtime_ns for n in mtimes}, "重复应用改写了已匹配的目标")
        if switch_stage:
            install = native_install.NativeInstallation(jp, state)
            receipt_sha = native_install.digest(install.receipt)
            launch("apply", jp.parent, state, switch_stage, mode=plan["mode"], expect_error="与所选模式不符")
            hashes("rejected_mode_sha256", "patched_sha256")
            check(receipt_sha == native_install.digest(install.receipt), "错误模式改写了安装记录")
            actions["mode_mismatch"] = "rejected"
            differing = sum(row["patched_sha256"] != row["switch_sha256"] for row in report["files"].values())
            for step, selected, mode, field in (("switch_mode", switch_stage, other["mode"], "switch_sha256"),
                                                ("switch_back", stage, plan["mode"], "patched_sha256")):
                result = command_result(launch("apply", jp.parent, state, selected, mode=mode), "安装结果：")
                check(result["files"] == differing, "切换模式时写入文件数量与两份计划的差异不符")
                hashes(step + "_sha256", field)
                receipt = install.load()
                check(receipt["phase"] == "installed" and receipt["mode"] == mode, "安装记录没有切换到指定模式")
                check({e["path"] for e in receipt["entries"]} == set(targets), "切换记录的目标与两份计划的并集不符")
                for e in receipt["entries"]:
                    name = e["path"]
                    check(e["patched_sha256"] == report["files"][name][field] and
                          e["original_sha256"] == targets[name]["original_sha256"] and
                          native_install.digest(install.backup(e)) == e["original_sha256"], f"切换模式时备份或记录不符：{name}")
                status_text = launch("status", jp.parent, state)
                check("安装记录的文本模式：" + mode_label(mode) in status_text.splitlines(), "状态命令没有显示已安装模式")
                actions[step] = {"mode": mode, **result, "verified_backups": len(targets)}
            print("两种模式已在同一副本上来回切换，文件和原版备份已逐个核对。", flush=True)
        started = time.monotonic()
        actions["prepare_update"] = command_result(launch("prepare-update", jp.parent, state), "更新准备结果：")
        report["prepare_update_seconds"] = round(time.monotonic() - started, 2)
        check(actions["prepare_update"]["action"] == "restored", "更新前准备未恢复原件")
        hashes("prepared_update_sha256", "original_sha256")
        launch("apply", jp.parent, state, stage, expect_error="更新后仅替换")
        hashes("blocked_apply_sha256", "original_sha256")
        actions["finish_update"] = command_result(launch("finish-update", jp.parent, state, stage), "安装结果：")
        check(actions["finish_update"]["action"] == "applied", "更新期结束时未恢复汉化")
        hashes("after_update_sha256", "patched_sha256")
        # Run the desktop's second step on the private copy. Replace just the
        # external launcher handoff so the test can never start the real game.
        fake_launcher = workspace / "模拟启动器" / "AZUPRO_JP_Gamelauncher.exe"
        fake_launcher.parent.mkdir()
        fake_launcher.touch()
        def on_launch(exe):
            check(exe == fake_launcher, "启动器未使用当前选择")
            hashes("before_play_sha256", "patched_sha256")
        with patch("launch_preflight.open_launcher", side_effect=on_launch) as handoff, redirect_stdout(StringIO()):
            full_translation.main(["play", "--jp", str(jp), "--state", str(state), "--stage", str(stage),
                                   "--launcher", str(fake_launcher)])
            handoff.assert_called_once()
        actions["play"] = "verified_before_launcher_handoff"
        actions["restore"] = command_result(launch("restore", jp.parent, state), "还原结果：")
        check(actions["restore"]["action"] == "restored", "还原命令没有恢复已安装的资源")
        hashes("restored_sha256", "original_sha256")
        actions["status_original"] = status("original_sha256")
        check(native_install.identity(jp, targets.values(), declared) == identity, "临时副本的清单发生变化")
        if simulate_hotfix:
            actions["unexpected_update"] = simulate_unexpected_update(jp, state, stage, entries)
            hashes("after_unexpected_update_sha256", "original_sha256")
    check(native_install.digest(plan_path) == stage_id, "验收期间补丁计划发生变化")
    if switch_stage:
        check(native_install.digest(switch_path) == switch_id, "验收期间切换计划发生变化")
    for name, row in report["files"].items():
        check(native_install.digest(native_install.local_path(live, name)) == row["live_sha256"], f"验收期间正式日服文件发生变化：{name}")
    if output:
        atomic_write(output, json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8"))
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="在临时日服副本上验证整套双击脚本、SHA-256 和还原。")
    cli.add_argument("stage_dir", nargs="?", type=Path)
    cli.add_argument("--stage", type=Path)
    cli.add_argument("--switch-stage", type=Path, help="可选的另一模式同版本计划，在当前副本上来回切换并验证原件备份")
    cli.add_argument("--jp", type=Path, default=DEFAULTS["JP"])
    cli.add_argument("--source-state", type=Path, default=PROJECT / "local-state", help="正式安装已打补丁时，只读核对的原版备份")
    cli.add_argument("--report", type=Path, help="可选的逐文件 JSON 验收报告")
    cli.add_argument("--simulate-hotfix", action="store_true", help="在副本模拟清单跨版及官方已还原一项，再验证定点恢复")
    args = cli.parse_args()
    if bool(args.stage) == bool(args.stage_dir):
        cli.error("请用位置参数或 --stage 指定一个构建目录")
    result = exercise(args.stage or args.stage_dir, args.jp, args.source_state, args.report,
                      simulate_hotfix=args.simulate_hotfix, switch_stage=args.switch_stage)
    print(json.dumps({"files": len(result["files"]), "commands": result["commands"], "report": str(args.report or "")},
                     ensure_ascii=False, indent=2))
