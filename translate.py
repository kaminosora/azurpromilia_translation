"""Apply and restore the supported Japanese client text assets on Windows."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from startup import build_startup
from ui_assets import build_ui_patch


PROJECT = Path(__file__).resolve().parent
DEFAULTS = {
    "JP": Path("D:/Program Files/YostarGames/AZUPRO_JP"),
    "CN": Path("D:/Program Files/AzurPromilia/AzurPromilia_Game"),
    "TW": Path("D:/Program Files/AzurPromilia_TC/AzurPromilia_TC_game"),
}
DATA_NAMES = {"JP": "AzurPromiliaJP_Data", "CN": "AzurPromilia_Data", "TW": "AzurPromilia_Data"}
GAME_NAMES = {"JP": "AZUPRO_JP", "CN": "AzurPromilia_Game", "TW": "AzurPromilia_TC_game"}
TARGET = "resources.assets"
MASK64 = (1 << 64) - 1


def data_dir(folder, region):
    folder = folder.expanduser().resolve()
    expected = DATA_NAMES[region]
    candidates = (folder, folder / expected, folder / GAME_NAMES[region] / expected)
    for candidate in candidates:
        if candidate.name.lower() == expected.lower() and (candidate / TARGET).is_file():
            return candidate.resolve()
    raise ValueError(f"{region} 安装路径中未找到 {expected}/{TARGET}：{folder}")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def crc64xz(data):
    # Yostar launcher manifest uses decimal CRC-64/XZ for the installed file.
    table = []
    for byte in range(256):
        value = byte
        for _ in range(8):
            value = (value >> 1) ^ (0xC96C5795D7870F42 if value & 1 else 0)
        table.append(value)
    value = MASK64
    for byte in data:
        value = table[(value ^ byte) & 255] ^ (value >> 8)
    return value ^ MASK64


def manifest_info(jp):
    manifest = json.loads((jp.parent / "manifest.json").read_bytes())
    if manifest.get("name") != "AZUPRO_JP":
        raise ValueError("未识别出日服启动器清单")
    name = f"/{jp.name}/{TARGET}".lower()
    entries = [e for e in manifest["files"] if e["path"].replace("\\", "/").lower() == name]
    if len(entries) != 1:
        raise ValueError("日服清单中的 resources.assets 记录缺失或不唯一")
    entry = entries[0]
    return {"size": int(entry["size"]), "crc64": str(int(entry["hash"]))}


def ensure_official(data, info):
    if len(data) != info["size"] or str(crc64xz(data)) != info["crc64"]:
        raise ValueError("日服资源与当前启动器清单不同。请先还原其他补丁，或用日服启动器修复文件。")


def atomic_write(path, data, before_replace=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".azp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if sha(Path(temporary).read_bytes()) != sha(data):
            raise OSError(f"临时文件写入校验失败：{path.name}")
        if before_replace:
            before_replace()
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def exclusive(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "operation.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError("另一个替换或还原任务正在处理这个安装") from exc
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # Closing the descriptor releases the OS lock, including after a crash.


def closed_game():
    if os.name != "nt":
        return
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    cmd = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                          "Get-Process -ErrorAction Stop | Select-Object -ExpandProperty ProcessName"],
                         check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    running = {line.strip().lower() for line in cmd.stdout.decode("mbcs", "replace").splitlines()}
    if not running:
        raise ValueError("未能读取 Windows 进程列表，已停止写入")
    blocked = running & {"azurpromiliajp", "azupro_jp_gamelauncher"}
    if blocked:
        raise ValueError("请完全退出日服游戏和托盘中的日服启动器后重试：" + "、".join(sorted(blocked)))


class Installation:
    def __init__(self, jp, state):
        self.jp = jp
        self.target = jp / TARGET
        if self.target.resolve().parent != jp:
            raise ValueError("日服资源指向安装目录以外")
        location = os.path.normcase(str(jp))
        location_id = sha(location.encode())[:24]
        self.directory = state.expanduser().resolve() / location_id
        self.lock_directory = Path(tempfile.gettempdir()) / "azurpromilia-translation-locks" / location_id
        if self.directory.is_relative_to(jp.parent):
            raise ValueError("备份目录必须放在日服游戏目录外")
        self.receipt = self.directory / "receipt.json"

    def read_receipt(self):
        if not self.receipt.exists():
            return None
        entry = json.loads(self.receipt.read_bytes())
        if (entry.get("schema") != 1 or entry.get("installation") != os.path.normcase(str(self.jp))
                or any(not re.fullmatch(r"[a-f0-9]{64}", str(entry.get(k))) for k in ("original", "patched"))):
            raise ValueError("本地备份记录损坏或属于其他安装")
        return entry

    def original(self, receipt):
        data = (self.directory / (receipt["original"] + ".original")).read_bytes()
        if sha(data) != receipt["original"]:
            raise ValueError("备份文件未通过 SHA-256 校验，已停止写入")
        return data

    def baseline(self, current, digest, receipt, info):
        if receipt and digest in {receipt["patched"], receipt.get("previous_patched")}:
            if info != receipt["manifest"]:
                raise ValueError("启动器已更新资源清单，但文件仍是旧补丁。请先用日服启动器完成更新或修复。")
            original = self.original(receipt)
        else:
            original = current
        ensure_official(original, info)
        return original

    def update_target(self, expected, data, info):
        def validate_destination():
            if manifest_info(self.jp) != info or sha(self.target.read_bytes()) != expected:
                raise ValueError("日服文件或启动器清单在操作期间更改，请在更新结束后重试")
            closed_game()
        atomic_write(self.target, data, before_replace=validate_destination)
        if sha(self.target.read_bytes()) != sha(data):
            raise OSError("替换后的日服文件回读校验失败，请保留备份并执行还原")

    def translate(self, cn, apply):
        if cn == self.jp:
            raise ValueError("国服来源与日服目标相同")
        info = manifest_info(self.jp)
        current = self.target.read_bytes()
        digest = sha(current)
        active = self.read_receipt()
        base = self.baseline(current, digest, active, info)
        donor = (cn / TARGET).read_bytes()
        patched, startup = build_startup(base, donor)
        patched, sdk = build_ui_patch(patched, donor)
        result = {"startup": startup, "sdk": sdk, "original_sha256": sha(base), "patched_sha256": sha(patched)}
        if not apply:
            return result | {"action": "plan"}
        if digest == result["patched_sha256"]:
            return result | {"action": "already_applied" if active and active["patched"] == digest else "unchanged"}
        closed_game()
        backup = self.directory / (result["original_sha256"] + ".original")
        if not backup.exists():
            atomic_write(backup, base)
        entry = {"schema": 1, "installation": os.path.normcase(str(self.jp)), "manifest": info,
                 "original": result["original_sha256"], "patched": result["patched_sha256"]}
        self.original(entry)
        # A recoverable receipt must exist before the game file changes. If this
        # replaces an active older patch, keep that receipt until the swap succeeds.
        if active and digest in {active["patched"], active.get("previous_patched")}:
            entry["previous_patched"] = digest
        atomic_write(self.receipt, json.dumps(entry, indent=2).encode())
        self.update_target(digest, patched, info)
        return result | {"action": "applied", "backup": str(backup)}

    def restore(self):
        receipt = self.read_receipt()
        if not receipt:
            return {"action": "no_backup"}
        info = manifest_info(self.jp)
        current = self.target.read_bytes()
        digest = sha(current)
        if digest == receipt["original"] or info != receipt["manifest"]:
            # Never restore old bytes over an official client update.
            ensure_official(current, info)
            return {"action": "official"}
        if digest not in {receipt["patched"], receipt.get("previous_patched")}:
            ensure_official(current, info)
            return {"action": "official"}
        original = self.original(receipt)
        ensure_official(original, info)
        self.update_target(digest, original, info)
        return {"action": "restored", "original_sha256": sha(original)}


def show(result):
    if "startup" in result:
        s, u = result["startup"], result["sdk"]
        print(f"启动与更新表：共 {s['rows']} 条，国服 {s['from_cn']} 条，日服自带简中 {s['from_jp_chs']} 条，"
              f"相对原版修改 {s['changed']} 条，未匹配 {len(s['untranslated'])} 条。")
        print(f"账号 SDK 字典：共 {u['rows']} 条，相对原版修改 {u['changed']} 条，原文相同 {u['identical']} 条，"
              f"日文空值 {u['empty_jp']} 条，缺译 {len(u['missing_chs'])} 条，格式不匹配 {len(u['token_mismatch'])} 条。")
        print("当前范围为上述内置资源。资源包中的剧情、任务、物品与热更 UI 文本尚未安装汉化。")
    descriptions = {"plan": "预览完成，未写入游戏。", "applied": "替换完成，回读校验通过。",
                    "restored": "还原完成，SHA-256 与备份的原版一致。", "official": "当前文件已是启动器清单中的原版。",
                    "no_backup": "此安装尚无本工具的备份记录。", "already_applied": "当前已经是本次生成的汉化版本。",
                    "unchanged": "所有支持的字段已匹配，无需写入。"}
    print(descriptions[result["action"]])
    if "backup" in result:
        print(f"原版备份：{result['backup']}")


def main(argv=None):
    cli = argparse.ArgumentParser(description="从本机国服构建日服简中内置文字补丁，可还原。")
    cli.add_argument("action", choices=("plan", "apply", "restore", "inventory"))
    for region in DEFAULTS:
        cli.add_argument("--" + region.lower(), type=Path, default=DEFAULTS[region], help=f"{region} 游戏安装路径")
    cli.add_argument("--state", type=Path, default=PROJECT / "local-state", help="本地备份和操作记录目录")
    args = cli.parse_args(argv)
    jp = data_dir(args.jp, "JP")
    install = Installation(jp, args.state)
    if args.action == "inventory":
        from inventory import inventory
        roots = {"JP": jp, "CN": data_dir(args.cn, "CN")}
        if args.tw.exists():
            roots["TW"] = data_dir(args.tw, "TW")
        print(json.dumps(inventory(roots), ensure_ascii=False, indent=2))
    elif args.action == "plan":
        show(install.translate(data_dir(args.cn, "CN"), False))
    else:
        with exclusive(install.lock_directory):
            result = install.restore() if args.action == "restore" else install.translate(data_dir(args.cn, "CN"), True)
        show(result)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"操作未完成：{error}", file=sys.stderr)
        sys.exit(1)
