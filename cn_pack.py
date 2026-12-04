"""Export and atomically activate a versioned, data-only Chinese resource pack."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import struct
import tempfile
import uuid
import zipfile
import zlib

from cn_pack_catalog import select_files
from local_catalog import digest, prepare
from native_install import local_path
from translate import DATA_NAMES, TARGET, atomic_write, data_dir, exclusive
from version_preflight import PACKAGES, catalog_hashes, selected_manifest


INDEX_NAME = "cn-resources.json"
MAX_INDEX = 4 * 1024**2
MAX_PART = 1800 * 1024**2
MAX_TOTAL = 24 * 1024**3
CHUNK = 128 * 1024**2
VOLUME_TARGET = 160 * 1024**2
BLOCK = 1024**2
HASH = re.compile(r"[a-f0-9]{64}")
GENERATION = re.compile(r"[a-f0-9]{64}(?:-[a-f0-9]{32})?")
_PKG = "(?:" + "|".join(PACKAGES) + ")"
_MEMBER = r"[A-Za-z0-9_-]+\.r"
_META = r"[A-Za-z0-9_-]+_" + _PKG + r"_[0-9]+\.(?:bytes|hash|version)"
_ALLOWED = re.compile(r"resources\.assets|StreamingAssets/\.res/" + _PKG + "/(?:" + _MEMBER + "|" + _META
                      + r")|\.res/" + _PKG + "/(?:BundleFiles/" + _MEMBER + "|ManifestFiles/" + _META + ")")
_ANY_ACTIVE = object()


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _allowed(name):
    return (isinstance(name, str) and len(name) <= 240 and _ALLOWED.fullmatch(name)
            and not (os.path.isreserved(name) if hasattr(os.path, "isreserved")
                     else PureWindowsPath(name).is_reserved()))


def _read(path, limit):
    with Path(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit, f"资源包元数据过大：{path}")
    return raw


def _json(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _checked_index(raw):
    obj = json.loads(raw)
    _require(isinstance(obj, dict) and type(obj.get("schema")) is int and obj["schema"] == 1
             and obj.get("region") == "CN", "资源包格式或地区不受支持，请更新汉化助手")
    _require(isinstance(obj.get("version"), str) and re.fullmatch(r"[0-9]{1,16}", obj["version"]),
             "资源包版本号无效")
    parts, files = obj.get("parts"), obj.get("files")
    _require(isinstance(parts, list) and 0 < len(parts) <= 4096
             and isinstance(files, list) and 0 < len(files) <= 32768, "资源包分卷或文件数量无效")
    part_names = set()
    for p in parts:
        _require(isinstance(p, dict) and isinstance(p.get("sha256"), str) and HASH.fullmatch(p["sha256"])
                 and p.get("name") == f"cn-resources-{p['sha256']}.zip" and p["name"] not in part_names
                 and type(p.get("size")) is int and 0 < p["size"] <= MAX_PART, "分卷文件名、大小或 SHA-256 无效")
        part_names.add(p["name"])
    seen, referenced, total = set(), set(), 0
    for row in files:
        _require(isinstance(row, dict) and _allowed(row.get("path")), "目录含非国服资源路径")
        name, size, blocks = row["path"].casefold(), row.get("size"), row.get("parts")
        _require(name not in seen and type(size) is int and 0 < size <= MAX_TOTAL
                 and isinstance(row.get("sha256"), str) and HASH.fullmatch(row["sha256"])
                 and isinstance(blocks, list) and len(blocks) == (size + CHUNK - 1) // CHUNK
                 and all(type(i) is int and 0 <= i < len(parts) for i in blocks)
                 and blocks == sorted(blocks), "资源文件记录重复或长度、分卷编号无效")
        seen.add(name)
        referenced.update(blocks)
        total += size
    _require(TARGET in seen and total <= MAX_TOTAL and sum(p["size"] for p in parts) <= MAX_TOTAL
             and len(referenced) == len(parts), "资源包缺少启动文字、包含未引用分卷或超过容量限制")
    return obj


def read_index(path):
    return _checked_index(_read(path, MAX_INDEX))


def _stamp(path):
    st = path.stat()
    return st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino


def _member(row, number):
    return f"{number:04d}/{row['path']}"


def _write_parts(root, sources, work):
    parts, files, stamps = [], [], {}
    volume_bytes = 0
    with ExitStack() as archives:
        archive = None

        def finish():
            archives.close()
            current = work / "volume.tmp"
            actual = digest(current)
            name = f"cn-resources-{actual}.zip"
            size = current.stat().st_size
            _require(size <= MAX_PART, "压缩分卷超出支持的容量")
            current.rename(work / name)
            parts.append({"name": name, "size": size, "sha256": actual})

        for name, expected in sorted(sources.items()):
            _require(_allowed(name), f"导出器拒绝非资源路径：{name}")
            path = local_path(root, name)
            stamp = stamps[name] = _stamp(path)
            size = stamp[0]
            _require(size > 0 and expected.get("size", size) == size, f"资源文件大小不符：{name}")
            row = {"path": name, "size": size, "parts": []}
            h, crc = hashlib.sha256(), 0
            with path.open("rb") as src:
                for pos in range(0, size, CHUNK):
                    length = min(CHUNK, size - pos)
                    if archive is not None and volume_bytes + length > VOLUME_TARGET:
                        finish()
                        archive = None
                    if archive is None:
                        archive = archives.enter_context(zipfile.ZipFile(work / "volume.tmp", "w"))
                        volume_bytes = 0
                    row["parts"].append(len(parts))
                    info = zipfile.ZipInfo(_member(row, pos // CHUNK))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info._compresslevel = 1
                    info.create_system = 3
                    info.external_attr = 0o100644 << 16
                    with archive.open(info, "w") as out:
                        remaining = length
                        while remaining:
                            data = src.read(min(BLOCK, remaining))
                            _require(data, f"国服文件在导出时缩短：{name}")
                            out.write(data)
                            h.update(data)
                            crc = zlib.crc32(data, crc)
                            remaining -= len(data)
                    volume_bytes += length
                _require(not src.read(1), f"国服文件在导出时增长：{name}")
            row["sha256"] = h.hexdigest()
            _require(expected.get("sha256", row["sha256"]) == row["sha256"]
                     and expected.get("crc", crc) == crc, f"文件内容与国服清单不符：{name}")
            files.append(row)
        if archive is not None:
            finish()
    _require(all(_stamp(local_path(root, k)) == v for k, v in stamps.items()),
             "国服文件在导出时发生变化，请等待热更完成后重试")
    return parts, files


def export_pack(cn, destination):
    """Publish content-addressed parts first and replace the selected directory's index last."""
    root = data_dir(Path(cn), "CN")
    destination = Path(destination).resolve()
    _require(not destination.is_relative_to(root.parent), "请将国服资源包导出到客户端目录之外")
    root, version, sources, manifests = select_files(root)
    destination.mkdir(parents=True, exist_ok=True)
    print(f"正在打包国服 {version} 的 {len(sources)} 个文件…", flush=True)
    with tempfile.TemporaryDirectory(prefix=".azp-export-", dir=destination) as temp:
        work = Path(temp)
        parts, files = _write_parts(root, sources, work)
        index = _json({"schema": 1, "region": "CN", "version": version, "parts": parts, "files": files})
        _require(len(index) <= MAX_INDEX, "资源包索引超出容量限制")
        _checked_index(index)
        _require(manifests == catalog_hashes(root, "CN"), "国服清单在导出时发生变化，请重试")
        for p in parts:
            os.replace(work / p["name"], destination / p["name"])
        result = destination / INDEX_NAME
        atomic_write(result, index)
    return result


def _expected_members(index):
    volumes = [{} for _ in index["parts"]]
    for row in index["files"]:
        for number, volume in enumerate(row["parts"]):
            length = min(CHUNK, row["size"] - number * CHUNK)
            volumes[volume][_member(row, number)] = (row, number, length)
    return volumes


def _extract(index, folder, root):
    for part, wanted in zip(index["parts"], _expected_members(index)):
        path = local_path(folder, part["name"])
        _require(path.stat().st_size == part["size"], f"资源包分卷大小不符：{part['name']}")
        # Check and unpack the same open file. Bound the central directory before zipfile parses it.
        with path.open("rb") as src:
            h = hashlib.sha256()
            for chunk in iter(lambda: src.read(BLOCK), b""):
                h.update(chunk)
            _require(h.hexdigest() == part["sha256"], f"资源包分卷 SHA-256 不符：{part['name']}")
            _require(part["size"] >= 22, "分卷 ZIP 文件尾不完整")
            src.seek(-22, 2)
            marker, disk, first, count_disk, count, size, offset, comment = struct.unpack("<4s4H2IH", src.read(22))
            _require(marker == b"PK\x05\x06" and disk == first == comment == 0 and count_disk == count == len(wanted)
                     and size <= 512 * count and offset + size == part["size"] - 22, "分卷 ZIP 目录结构与索引不符")
            with zipfile.ZipFile(src) as archive:
                names = archive.namelist()
                _require(len(names) == len(wanted) and set(names) == wanted.keys(), "分卷含未知或重复资源条目")
                for name, (row, number, length) in wanted.items():
                    info = archive.getinfo(name)
                    _require(info.file_size == length and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                             and not info.flag_bits & 1 and not stat.S_ISLNK(info.external_attr >> 16),
                             "分卷含非法长度、加密或链接条目")
                    target = root / row["path"]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as inp, target.open("ab" if number else "xb") as out:
                        _require(out.tell() == number * CHUNK, "分卷写入顺序不正确")
                        shutil.copyfileobj(inp, out, BLOCK)
                        _require(out.tell() == number * CHUNK + length, "分卷解压长度不正确")


def _verify(root, index):
    for row in index["files"]:
        p = local_path(root, row["path"])
        _require(p.stat().st_size == row["size"] and digest(p) == row["sha256"], f"国服资源 SHA-256 不符：{row['path']}")
    expected = {row["path"] for row in index["files"]}
    for directory, dirs, files in os.walk(root):
        base = Path(directory)
        for d in dirs:
            local_path(root, (base / d).relative_to(root).as_posix())
        _require(all((base / f).relative_to(root).as_posix() in expected for f in files), "已导入目录含索引外的文件")
    data_dir(root, "CN")
    catalog_hashes(root, "CN")
    mf, _ = selected_manifest(root, "raw_streaming_package", "active")
    _require(mf.stem.rsplit("_", 1)[-1] == index["version"], "导入清单中的热更版本与资源包声明不符")


def _check_language_tables(root):
    # The index of a manually shared pack is not a signature. Check the essential
    # donor tables against the embedded catalogs before replacing a working import.
    with tempfile.TemporaryDirectory(prefix="azp-import-check-") as temp:
        for layer in ("active", "builtin"):
            prepare(root, "CN", layer, Path(temp) / layer, allow_missing_table=layer == "builtin")


def _current(store):
    pointer = store / "active.json"
    if not pointer.exists():
        return None
    data = json.loads(_read(local_path(store, "active.json"), 4096))
    _require(isinstance(data, dict) and isinstance(data.get("generation"), str) and GENERATION.fullmatch(data["generation"]),
             "当前国服资源包指针损坏，请重新导入")
    key = data["generation"]
    location = local_path(store, "versions/" + key)
    raw = _read(local_path(location, INDEX_NAME), MAX_INDEX)
    _require(hashlib.sha256(raw).hexdigest() == key[:64], "已导入资源包的索引不完整，请重新导入")
    return key, local_path(location, DATA_NAMES["CN"]), _checked_index(raw)


def active_info(store):
    active = _current(Path(store).resolve())
    return {"id": active[0][:64], "version": active[2]["version"]} if active else None


def active_root(store, *, verify=False):
    active = _current(Path(store).resolve())
    _require(active, "尚未导入国服资源包，请先导入或在线下载")
    _, root, index = active
    if verify:
        _verify(root, index)
    return root


def import_pack(index_path, store, *, expected_active=_ANY_ACTIVE):
    """Activate only a fully verified generation. Concurrent builds can keep using the old tree."""
    source, store = Path(index_path).resolve(), Path(store).resolve()
    raw = _read(source, MAX_INDEX)
    index = _checked_index(raw)
    key = hashlib.sha256(raw).hexdigest()
    versions = store / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    local_path(store, "versions")
    lock = store / "locks" / "import"
    with exclusive(lock):
        try:
            old = _current(store)
        except (OSError, ValueError):
            old = None  # A damaged current pointer can be replaced by a verified import.
        else:
            current = old[0][:64] if old else None
            _require(expected_active is _ANY_ACTIVE or current in (expected_active, key),
                     "下载期间已切换国服资源包，已保留新选择。请重新检查更新。")
        try:
            if old and old[0][:64] == key:
                _verify(old[1], index)
                return old[1]
        except (OSError, ValueError):
            pass  # A damaged current import can be repaired from the supplied pack.
        generation = key
        if (versions / key).exists():
            try:
                location = local_path(store, "versions/" + key)
                _require(_read(local_path(location, INDEX_NAME), MAX_INDEX) == raw, "旧索引损坏")
                root = local_path(location, DATA_NAMES["CN"])
                _verify(root, index)
                atomic_write(store / "active.json", _json({"generation": key}))
                return root
            except (OSError, ValueError):
                generation = key + "-" + uuid.uuid4().hex
        needed = sum(row["size"] for row in index["files"])
        _require(shutil.disk_usage(versions).free >= needed, f"导入国服资源需要至少 {needed:,} 字节可用空间")
        print(f"正在验证并导入国服 {index['version']} 的 {len(index['parts'])} 个分卷…", flush=True)
        with tempfile.TemporaryDirectory(prefix=".import-", dir=versions) as temp:
            staged = Path(temp) / "version"
            root = staged / DATA_NAMES["CN"]
            root.mkdir(parents=True)
            try:
                _extract(index, source.parent, root)
            except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
                raise ValueError("国服资源压缩数据无效，请重新取得完整分卷") from exc
            _verify(root, index)
            _check_language_tables(root)
            (staged / INDEX_NAME).write_bytes(raw)
            staged.rename(versions / generation)
        atomic_write(store / "active.json", _json({"generation": generation}))
        return versions / generation / DATA_NAMES["CN"]
