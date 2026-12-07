"""Human-readable evidence for a single official-update handoff."""

from contextlib import contextmanager
from datetime import datetime
import subprocess

from official_update import HOT_PACKAGES, hotfix_lines, latest_hotfix_session
from version_preflight import selected_manifest


@contextmanager
def preparation_log(install):
    folder = install.state / "logs"
    stream = None
    try:
        if folder.resolve() != folder:
            raise OSError("记录目录含有目录链接")
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        path = folder / (now.strftime("prepare-%Y%m%d-%H%M%S-%f") + ".txt")
        stream = path.open("x", encoding="utf-8")
    except OSError as exc:
        print(f"无法保存本次查更记录，仍可在窗口复制：{exc}", flush=True)

    def emit(message):
        nonlocal stream
        print(message, flush=True)
        if stream is not None:
            try:
                stream.write(message + "\n")
                stream.flush()
            except OSError as exc:
                try:
                    stream.close()
                except OSError:
                    pass
                stream = None
                print(f"写入查更记录失败，后续记录仍显示在窗口：{exc}", flush=True)

    try:
        if stream is not None:
            emit(f"查更记录文件：{path}")
            emit(f"开始时间 {now:%Y-%m-%d %H:%M:%S}　日服目录 {install.jp}")
        yield emit
    except Exception as exc:
        emit(f"查更交接中止：{exc}")
        raise
    finally:
        if stream is not None:
            try:
                stream.close()
            except OSError as exc:
                print(f"关闭查更记录时出错：{exc}", flush=True)


def describe_changed(install, result, emit):
    receipt = install.load() or {}
    revision = (receipt.get("versions") or {}).get("active", {}).get("JP")
    emit(f"日服清单身份与汉化时不同。汉化收据中的日服热更版本为 {revision or '未登记'}。")
    revisions = []
    for package in HOT_PACKAGES:
        try:
            catalog, _ = selected_manifest(install.jp, package, "active")
            revisions.append(f"{package} {catalog.stem.rsplit('_', 1)[1]}")
        except (ValueError, OSError) as exc:
            revisions.append(f"{package} 无法核验（{exc}）")
    emit("当前磁盘上的官方清单：" + "，".join(revisions))
    for line in hotfix_lines(latest_hotfix_session(install.jp)):
        emit(line)
    patched = result.get("still_patched", [])
    missing = result.get("missing", [])
    unknown = result.get("updated_or_unknown", [])
    original = len(receipt.get("entries", [])) - len(patched) - len(missing) - len(unknown)
    emit(f"还原前逐文件 SHA-256 核对：登记汉化 {len(patched)}，缺失 {len(missing)}，"
         f"其他内容 {len(unknown)}" + (f"，登记原版 {original}" if receipt else "") + "。")
    if patched:
        emit("“登记汉化”表示磁盘文件仍在，内容逐字节匹配助手记录的补丁摘要。清单变更本身不表示文件损坏。")
    for name in unknown:
        emit(f"  保留现状　{name}（内容与登记摘要不同，可能已由官方更新）")


def describe_recovery(detail, emit):
    retired = set(detail.get("restored_retired", ()))
    count = detail["files"]
    emit(f"本次从本机原版备份还原 {count} 个文件，其中按当前清单还原 {count - len(retired)} 个，"
         f"在旧缓存原路径撤销汉化 {len(retired)} 个。")
    for name in detail.get("restored", []):
        if name in retired:
            emit(f"  旧缓存原路径撤销　{name}（磁盘补丁与收据匹配，已回读原版 SHA-256）")
            emit(f"    已核验当前同层清单不再使用该文件名：{detail['retired_catalogs'][name]}")
        else:
            emit(f"  当前清单核验还原　{name}")
    for row in detail.get("skipped", []):
        emit(f"  保留现状　{row['path']}（{row['reason']}）")


def describe_text_downloads(install, emit):
    from targeted_recovery import verify_language_rollover
    receipt = install.load()
    if receipt:
        try:
            verify_language_rollover(install.jp, receipt["manifests"])
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            emit(f"官方更新仍需核对的新版文本资源：{exc}")
