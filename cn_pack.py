"""Export and atomically activate a versioned, data-only Chinese resource pack."""

from contextlib import contextmanager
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
        if "chunks_sha256" in row:
            hashes = row["chunks_sha256"]
            _require(isinstance(hashes, list) and len(hashes) == len(blocks)
                     and all(isinstance(h, str) and HASH.fullmatch(h) for h in hashes),
                     "资源文件片段 SHA-256 无效")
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


class MissingParts(FileNotFoundError):
    def __init__(self, index, parts):
        self.parts = sorted(set(parts))
        names = "、".join(index["parts"][i]["name"] for i in self.parts)
        super().__init__("缺少可用的资源包分卷，请先导入基础版本、下载缺少的分卷或选择完整下载：" + names)


def _index(value):
    return _checked_index(_json(value)) if isinstance(value, dict) else read_index(value)


def _length(row, number):
    return min(CHUNK, row["size"] - number * CHUNK)


def _copy_chunk(source, number, length, consume):
    source.seek(number * CHUNK)
    while length:
        data = source.read(min(BLOCK, length))
        _require(data, "国服资源片段长度不足")
        consume(data)
        length -= len(data)


def _file_hashes(path, size, *, chunk_hashes, with_crc=False):
    full, hashes, crc = hashlib.sha256(), [], 0
    with path.open("rb") as source:
        for offset in range(0, size, CHUNK):
            fragment = hashlib.sha256() if chunk_hashes else None
            remaining = min(CHUNK, size - offset)
            while remaining:
                data = source.read(min(BLOCK, remaining))
                _require(data, f"国服资源长度不符：{path.name}")
                full.update(data)
                if fragment is not None:
                    fragment.update(data)
                if with_crc:
                    crc = zlib.crc32(data, crc)
                remaining -= len(data)
            if fragment is not None:
                hashes.append(fragment.hexdigest())
        _require(not source.read(1), f"国服资源长度不符：{path.name}")
    return full.hexdigest(), hashes, crc


def _scan_sources(root, sources):
    files, stamps = [], {}
    for name, expected in sorted(sources.items()):
        _require(_allowed(name), f"导出器拒绝非资源路径：{name}")
        path = local_path(root, name)
        stamp = stamps[name] = _stamp(path)
        size = stamp[0]
        _require(size > 0 and expected.get("size", size) == size, f"资源文件大小不符：{name}")
        sha, hashes, crc = _file_hashes(path, size, chunk_hashes=size > CHUNK, with_crc="crc" in expected)
        _require(expected.get("sha256", sha) == sha and expected.get("crc", crc) == crc,
                 f"文件内容与国服清单不符：{name}")
        row = {"path": name, "size": size, "sha256": sha, "parts": []}
        if hashes:
            row["chunks_sha256"] = hashes
        files.append(row)
    return files, stamps


def _chunk_hash(row, number):
    if row["size"] <= CHUNK:
        return row["sha256"]
    hashes = row.get("chunks_sha256")
    return hashes[number] if hashes else None


def _matches(base, files):
    """Map each reusable target fragment to a source file at the same fragment offset."""
    whole, chunks, result = {}, {}, {}
    for row in base["files"]:
        whole.setdefault((row["size"], row["sha256"]), row)
        for i in range(len(row["parts"])):
            sha = _chunk_hash(row, i)
            if sha:
                chunks.setdefault((i, _length(row, i), sha), row)
    for row in files:
        source = whole.get((row["size"], row["sha256"]))
        for number in range((row["size"] + CHUNK - 1) // CHUNK):
            other = source or chunks.get((number, _length(row, number), _chunk_hash(row, number)))
            if other:
                result[row["path"], number] = other
    return result


def _groups(files, base):
    groups, used = [], set()
    by_path = {r["path"]: r for r in files}
    if base:
        for members in _expected_members(base):
            group = []
            for old, i, _ in members.values():
                row = by_path.get(old["path"])
                if row and row["sha256"] == old["sha256"] and row["size"] == old["size"]:
                    group.append((row, i))
                    used.add(row["path"])
            if group:
                groups.append(group)
    matches = _matches(base, files) if base else {}
    group, length, previous_kind = [], 0, None
    for row in files:
        if row["path"] in used:
            continue
        for i in range((row["size"] + CHUNK - 1) // CHUNK):
            n = _length(row, i)
            # Separate locally recoverable content from new bytes. Keep each revised file
            # isolated so its later replacements cannot force neighbors into another ZIP.
            kind = (row["path"], (row["path"], i) in matches) if base else None
            if group and (length + n > VOLUME_TARGET or kind != previous_kind):
                groups.append(group)
                group, length = [], 0
            group.append((row, i))
            length += n
            previous_kind = kind
    if group:
        groups.append(group)
    return groups


def _archive(path, rows):
    with zipfile.ZipFile(path, "w") as archive:
        for row, number, source in rows:
            info = zipfile.ZipInfo(_member(row, number))
            info.compress_type = zipfile.ZIP_DEFLATED
            info._compresslevel = 1
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            with source.open("rb") as inp, archive.open(info, "w") as out:
                _copy_chunk(inp, number, _length(row, number), out.write)


def materialize_part(index, partno, rows, destination):
    """Rebuild a deterministic volume from checked file fragments; only publish an exact match."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix=".azp-volume-", dir=destination.parent) as temp:
            test = Path(temp) / "volume.zip"
            _archive(test, rows)
            part = index["parts"][partno]
            if test.stat().st_size != part["size"] or digest(test) != part["sha256"]:
                return False
            os.replace(test, destination)
        return True
    except (OSError, ValueError):
        return False


def _original_volume(base, part, group, path):
    # A different compression implementation can produce different ZIP bytes for the
    # same files. Preserve the historical volume identity in both complete and sparse exports.
    _require(not isinstance(base, dict) and (Path(base).parent / part["name"]).is_file(),
             "原分卷使用了不同的压缩编码，请将基础完整包的分卷放在旧索引旁，再完整导出")
    shutil.copyfile(local_path(Path(base).parent, part["name"]), path)
    wanted = {_member(r, i): (r, i, _length(r, i)) for r, i in group}
    with _checked_archive(path, part, wanted) as archive:
        for name, (row, number, _) in wanted.items():
            with archive.open(name) as src:
                fragment = hashlib.sha256()
                for block in iter(lambda: src.read(BLOCK), b""):
                    fragment.update(block)
            _require(fragment.hexdigest() == _chunk_hash(row, number), "旧分卷的解压内容与当前国服不一致")


def _reused_volumes(index, matches):
    result = {}
    for n, group in enumerate(_expected_members(index)):
        if all((row["path"], i) in matches for row, i, _ in group.values()):
            result[n] = [(row, i, matches[row["path"], i]) for row, i, _ in group.values()]
    return result


def compare_packs(base_index, target_index):
    base, target = _index(base_index), _index(target_index)
    reused = _reused_volumes(target, _matches(base, target["files"]))
    previous = {r["path"]: r["sha256"] for r in base["files"]}
    current = {r["path"]: r["sha256"] for r in target["files"]}
    full = sum(p["size"] for p in target["parts"])
    saved = sum(target["parts"][i]["size"] for i in reused)
    return {"full_bytes": full, "download_bytes": full - saved, "reused_bytes": saved,
            "parts": len(target["parts"]), "download_parts": len(target["parts"]) - len(reused),
            "reused_parts": len(reused), "added_files": len(current.keys() - previous.keys()),
            "changed_files": sum(previous[p] != current[p] for p in previous.keys() & current.keys()),
            "removed_files": len(previous.keys() - current.keys())}


def export_pack(cn, destination, *, base=None, delta_only=None):
    """Write a complete target index, optionally shipping only volumes a baseline lacks."""
    root = data_dir(Path(cn), "CN")
    destination = Path(destination).resolve()
    _require(not destination.is_relative_to(root.parent), "请将国服资源包导出到客户端目录之外")
    baseline = _index(base) if base is not None else None
    sparse = baseline is not None if delta_only is None else delta_only
    _require(not sparse or baseline, "导出增量需要指定基础资源包索引")
    root, version, sources, manifests = select_files(root)
    destination.mkdir(parents=True, exist_ok=True)
    print(f"正在校验并打包国服 {version} 的 {len(sources)} 个文件…", flush=True)
    with tempfile.TemporaryDirectory(prefix=".azp-export-", dir=destination) as temp:
        work = Path(temp)
        files, stamps = _scan_sources(root, sources)
        groups = _groups(files, baseline)
        matches = _matches(baseline, files) if sparse else {}
        # An unchanged baseline group has the same ZIP metadata, member names, ordering
        # and contents. Its identity is known without recompressing the original bytes.
        signatures = {}
        if baseline:
            for part, members in zip(baseline["parts"], _expected_members(baseline)):
                signature = tuple((r["path"], i, r["sha256"]) for r, i, _ in members.values())
                signatures[signature] = part
        parts, send = [], []
        for n, group in enumerate(groups):
            for row, number in group:
                _require(len(row["parts"]) == number, "导出分卷顺序不正确")
                row["parts"].append(n)
            signature = tuple((r["path"], i, r["sha256"]) for r, i in group)
            known = signatures.get(signature)
            required = not sparse or any((r["path"], i) not in matches for r, i in group)
            if known and not required:
                parts.append(known)
                continue
            path = work / "volume.tmp"
            _archive(path, ((r, i, local_path(root, r["path"])) for r, i in group))
            sha = digest(path)
            if known and known["sha256"] != sha:
                _original_volume(base, known, group, path)
                sha = known["sha256"]
            name = f"cn-resources-{sha}.zip"
            size = path.stat().st_size
            _require(size <= MAX_PART, "压缩分卷超出支持的容量")
            parts.append({"name": name, "size": size, "sha256": sha})
            if required:
                path.rename(work / name)
                send.append(name)
            else:
                path.unlink()
        obj = {"schema": 1, "region": "CN", "version": version, "parts": parts, "files": files}
        unchanged = baseline and baseline.get("version") == version and parts == baseline["parts"] and (
            [{k: r[k] for k in ("path", "size", "parts", "sha256")} for r in files]
            == [{k: r[k] for k in ("path", "size", "parts", "sha256")} for r in baseline["files"]])
        if unchanged:
            raw = _json(baseline) if isinstance(base, dict) else _read(base, MAX_INDEX)
            _require(_checked_index(raw) == baseline, "基础索引在导出期间已改变")
        else:
            raw = _json(obj)
        _require(len(raw) <= MAX_INDEX, "资源包索引超出容量限制")
        _checked_index(raw)
        _require(manifests == catalog_hashes(root, "CN")
                 and all(_stamp(local_path(root, k)) == v for k, v in stamps.items()),
                 "国服文件或清单在导出时发生变化，请等待热更完成后重试")
        for name in send:
            os.replace(work / name, destination / name)
        result = destination / INDEX_NAME
        atomic_write(result, raw)
    return result


def _expected_members(index):
    volumes = [{} for _ in index["parts"]]
    for row in index["files"]:
        for number, volume in enumerate(row["parts"]):
            length = min(CHUNK, row["size"] - number * CHUNK)
            volumes[volume][_member(row, number)] = (row, number, length)
    return volumes


def _available(active, index, requested):
    if not active or not requested:
        return {}
    _, root, old = active
    matches = _reused_volumes(index, _matches(old, index["files"]))
    verified = {}
    whole, chunks = {}, {}
    for n, rows in matches.items():
        if n not in requested:
            continue
        candidates = []
        for row, i, source in rows:
            try:
                path = local_path(root, source["path"])
                if path.stat().st_size != source["size"]:
                    break
                sha = _chunk_hash(row, i)
                if sha and row["size"] > CHUNK:
                    key = (path, i, _length(row, i))
                    if key not in chunks:
                        hasher = hashlib.sha256()
                        with path.open("rb") as reader:
                            _copy_chunk(reader, i, key[2], hasher.update)
                        chunks[key] = hasher.hexdigest()
                    if chunks[key] != sha:
                        break
                else:
                    if path not in whole:
                        whole[path] = digest(path)
                    if whole[path] != source["sha256"]:
                        break
            except (OSError, ValueError):
                break
            candidates.append((row, i, path))
        else:
            verified[n] = candidates
    return verified


def reusable_parts(store, index):
    target = _index(index)
    try:
        active = _current(Path(store).resolve())
    except (OSError, ValueError):
        active = None
    return (active[1] if active else None), _available(active, target, set(range(len(target["parts"]))))


@contextmanager
def _checked_archive(path, part, wanted):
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
            yield archive


def _extract(index, folder, root, active):
    missing = {i for i, p in enumerate(index["parts"]) if not (folder / p["name"]).exists()}
    available = _available(active, index, missing)
    if missing - available.keys():
        raise MissingParts(index, missing - available.keys())
    for n, (part, wanted) in enumerate(zip(index["parts"], _expected_members(index))):
        if n in available:
            for row, number, old in available[n]:
                target = root / row["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                with old.open("rb") as inp, target.open("ab" if number else "xb") as out:
                    _require(out.tell() == number * CHUNK, "分卷写入顺序不正确")
                    _copy_chunk(inp, number, _length(row, number), out.write)
            continue
        path = local_path(folder, part["name"])
        with _checked_archive(path, part, wanted) as archive:
            for name, (row, number, length) in wanted.items():
                target = root / row["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as inp, target.open("ab" if number else "xb") as out:
                    _require(out.tell() == number * CHUNK, "分卷写入顺序不正确")
                    shutil.copyfileobj(inp, out, BLOCK)
                    _require(out.tell() == number * CHUNK + length, "分卷解压长度不正确")


def _verify(root, index):
    for row in index["files"]:
        p = local_path(root, row["path"])
        error = f"国服资源 SHA-256 不符：{row['path']}"
        _require(p.stat().st_size == row["size"], error)
        if "chunks_sha256" in row:
            sha, hashes, _ = _file_hashes(p, row["size"], chunk_hashes=True)
            _require(hashes == row["chunks_sha256"], f"{error}（分块校验失败）")
        else:
            sha = digest(p)
        _require(sha == row["sha256"], error)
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
                _extract(index, source.parent, root, old)
            except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
                raise ValueError("国服资源压缩数据无效，请重新取得完整分卷") from exc
            _verify(root, index)
            _check_language_tables(root)
            (staged / INDEX_NAME).write_bytes(raw)
            staged.rename(versions / generation)
        atomic_write(store / "active.json", _json({"generation": generation}))
        return versions / generation / DATA_NAMES["CN"]
