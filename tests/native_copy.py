"""Run the actual Windows launchers on a private copy of every file in a finished plan."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
import native_install
from translate import DEFAULTS, Installation, TARGET, atomic_write, data_dir


def check(ok, message):
    if not ok:
        raise ValueError(message)


def launch(name, jp, state, stage=None):
    args = [str(PROJECT / name), "--jp", str(jp), "--state", str(state)]
    if stage:
        args += ["--stage", str(stage)]
    # Batch wrappers forward %*. Keep path boundaries through both cmd parses.
    for value in args:
        check(not any(ch in value for ch in '%"\r\n'), "测试路径含 cmd 不能直接转发的字符")
    command = '"' + " ".join('"' + value + '"' for value in args) + '"'
    cmd = '"' + os.environ["ComSpec"] + '" /d /v:off /s /c ' + command
    result = subprocess.run(cmd, executable=os.environ["ComSpec"], cwd=PROJECT,
                            env={**os.environ, "AZP_NO_PAUSE": "1", "PYTHONUTF8": "1"},
                            capture_output=True, encoding="utf-8", errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError(f"{name} 返回 {result.returncode}\n{result.stdout}\n{result.stderr}")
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


def exercise(stage, live, source_state, output=None):
    check(os.name == "nt", "此验收需要 Windows 原生 cmd.exe")
    stage = Path(stage).resolve()
    live = data_dir(Path(live), "JP")
    if output:
        output = Path(output).resolve()
        check(output.suffix.lower() == ".json" and not output.is_relative_to(live.parent) and not output.is_relative_to(stage),
              "验收报告须为游戏和补丁暂存目录以外的 .json 文件")
    plan_path = stage / "plan.json"
    stage_id = native_install.digest(plan_path)
    plan = json.loads(plan_path.read_bytes())
    entries = native_install.checked_entries(plan)
    declared = native_install.checked_manifests(plan.get("manifests", {}))
    identity = native_install.identity(live, entries, declared)
    native_install.check_plan_version(identity, declared)
    report = {"plan_sha256": stage_id, "versions": plan.get("versions"), "files": {}, "commands": {}}
    with tempfile.TemporaryDirectory(prefix="azp-native-copy-") as work:
        workspace = Path(work).resolve()
        check(not workspace.is_relative_to(live.parent), "临时目录不得位于正式客户端中")
        jp = workspace / "Game copy" / live.name
        jp.mkdir(parents=True)
        state = workspace / "Local state"
        for e in entries:
            name = e["path"]
            original, live_hash, origin = source_for(live, source_state, e)
            source = native_install.local_path(stage, "files/" + name)
            check(native_install.digest(source) == e["patched_sha256"], f"暂存文件与计划不符：{name}")
            dest = jp / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, dest)
            check(not dest.samefile(original), f"副本与原件物理文件相同：{name}")
            report["files"][name] = {"source": origin, "live_sha256": live_hash,
                                     "original_sha256": e["original_sha256"], "patched_sha256": e["patched_sha256"],
                                     "original_bytes": dest.stat().st_size, "patched_bytes": source.stat().st_size}
        if not (jp / TARGET).exists():
            shutil.copyfile(live / TARGET, jp / TARGET)
        for name in sorted(set(identity["revisions"]) | identity["hashes"].keys()):
            dest = metadata_file(jp, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(metadata_file(live, name), dest)
        check(native_install.identity(jp, entries, declared) == identity, "临时安装的真实版本身份与正式安装不同")

        def hashes(checkpoint, field):
            for e in entries:
                name = e["path"]
                observed = native_install.digest(jp / name)
                check(observed == e[field], f"{checkpoint} 的 SHA-256 不匹配：{name}")
                report["files"][name][checkpoint] = observed

        def status(field):
            output = launch("检查安装状态.cmd", jp.parent, state)
            for e in entries:
                expected = "汉化" if e[field] == e["patched_sha256"] else "原版"
                check(f"{expected}  {e['path']}" in output.splitlines(), f"状态命令未正确识别 {e['path']}")
            return command_result(output, "文件状态：")

        print(f"临时安装已复制 {len(entries)} 个原件并核对清单。", flush=True)
        preview = launch("检查汉化范围.cmd", jp.parent, state, stage)
        check("预览完成" in preview, "范围检查命令未完成")
        hashes("before_sha256", "original_sha256")
        actions = report["commands"]
        actions["apply"] = command_result(launch("一键替换.cmd", jp.parent, state, stage), "安装结果：")
        check(actions["apply"]["action"] == "applied", "首次安装未写入预期资源")
        hashes("applied_sha256", "patched_sha256")
        actions["status_patched"] = status("patched_sha256")
        print("首次安装的逐文件 SHA-256 与安装状态均已核对。", flush=True)
        mtimes = {e["path"]: (jp / e["path"]).stat().st_mtime_ns for e in entries}
        actions["reapply"] = command_result(launch("一键替换.cmd", jp.parent, state, stage), "安装结果：")
        check(actions["reapply"]["action"] == "already_applied" and actions["reapply"]["files"] == 0,
              "重复安装未识别已有的完整补丁")
        hashes("reapplied_sha256", "patched_sha256")
        check(mtimes == {n: (jp / n).stat().st_mtime_ns for n in mtimes}, "重复应用改写了已匹配的目标")
        actions["restore"] = command_result(launch("一键还原.cmd", jp.parent, state), "还原结果：")
        check(actions["restore"]["action"] == "restored", "还原命令没有恢复已安装的资源")
        hashes("restored_sha256", "original_sha256")
        actions["status_original"] = status("original_sha256")
        check(native_install.identity(jp, entries, declared) == identity, "临时副本的清单发生变化")
    check(native_install.digest(plan_path) == stage_id, "验收期间补丁计划发生变化")
    for name, row in report["files"].items():
        check(native_install.digest(native_install.local_path(live, name)) == row["live_sha256"], f"验收期间正式日服文件发生变化：{name}")
    if output:
        atomic_write(output, json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8"))
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="在临时日服副本上验证整套双击脚本、SHA-256 和还原。")
    cli.add_argument("stage_dir", nargs="?", type=Path)
    cli.add_argument("--stage", type=Path)
    cli.add_argument("--jp", type=Path, default=DEFAULTS["JP"])
    cli.add_argument("--source-state", type=Path, default=PROJECT / "local-state", help="正式安装已打补丁时，只读核对的原版备份")
    cli.add_argument("--report", type=Path, help="可选的逐文件 JSON 验收报告")
    args = cli.parse_args()
    if bool(args.stage) == bool(args.stage_dir):
        cli.error("请用位置参数或 --stage 指定一个构建目录")
    result = exercise(args.stage or args.stage_dir, args.jp, args.source_state, args.report)
    print(json.dumps({"files": len(result["files"]), "commands": result["commands"], "report": str(args.report or "")},
                     ensure_ascii=False, indent=2))
