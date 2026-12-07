"""Check final UnityFS edits against the current JP catalog and original type metadata."""

import hashlib
import json
import lzma
from pathlib import Path
import re
import struct
import tempfile
import zlib

from local_catalog import reader_command
from native_install import local_path
from startup import serialized_objects
from version_preflight import file_stamp, selected_manifest


PACK = re.compile(r"(?:\.res/default_package/BundleFiles/|StreamingAssets/\.res/default_package/)[A-Za-z0-9_-]+\.r")
SCRIPT = Path(__file__).with_suffix(".ps1")
MAX_PLAIN = 256 * 1024 * 1024
# Unity classes modified by this tool's default_package builders. New builders
# must explicitly account for any new class, in addition to their own payload checks.
LOCALIZED_CLASSES = {28, 49, 114, 128, 213, 687078895}


def _need(ok, reason):
    if not ok:
        raise ValueError(reason)


def _prefix(data):
    _need(data.startswith(b"UnityFS\0" + struct.pack(">I", 8)), "资源段不是受支持的 UnityFS v8")
    return data[:data.index(0, data.index(0, 12, 160) + 1, 256) + 1]


def _readable_candidate(data, original):
    """Validate the writer's complete standard container; transcode raw LZMA for the pinned reader."""
    header = _prefix(data)
    _need(header == _prefix(original), "UnityFS 格式或引擎版本字符串改变")
    size, packed, unpacked, flags = struct.unpack_from(">QIII", data, len(header))
    meta = (len(header) + 35) & ~15
    end = meta + packed
    start = (end + 15) & ~15
    _need(flags == 0x240 and packed == unpacked and packed >= 34 and start < size <= len(data)
          and not any(data[size:]), "UnityFS 头、目录或资源段末尾填充无效")
    count = struct.unpack_from(">I", data, meta + 16)[0]
    position = meta + 20
    _need(0 < count <= (end - position) // 10, "UnityFS 压缩块表越界")
    blocks = list(struct.iter_unpack(">IIH", data[position:position + count * 10]))
    position += count * 10
    plain_size = sum(n for n, _, _ in blocks)
    _need(0 < plain_size <= MAX_PLAIN and start + sum(n for _, n, _ in blocks) == size and
          all(n and stored and codec in (0, 1, 2, 3) and (codec or n == stored) for n, stored, codec in blocks),
          "UnityFS 数据块大小或压缩类型无法核验")
    nodes = struct.unpack_from(">I", data, position)[0]
    position += 4
    used = 0
    _need(0 < nodes <= (end - position) // 21, "UnityFS 节点目录越界")
    for _ in range(nodes):
        off, length, _flags = struct.unpack_from(">QQI", data, position)
        _need(off == used and off + length <= plain_size, "UnityFS 节点范围不连续或重叠")
        used += length
        position = data.index(0, position + 20, end) + 1
    _need(position == end and used == plain_size, "UnityFS 节点目录长度不一致")
    content_digest = data[meta:meta + 16].hex()
    if all(codec != 1 for _, _, codec in blocks):
        return data[:size], content_digest
    _need(len(blocks) == 1 and size - start >= 6, "无法核验非单块的 Unity LZMA 数据")
    prop = data[start]
    dictionary = int.from_bytes(data[start + 1:start + 5], "little")
    _need(4096 <= dictionary <= 64 << 20 and prop < 225, "Unity LZMA 参数无效")
    filters = [dict(id=lzma.FILTER_LZMA1, dict_size=dictionary, lc=prop % 9, lp=(prop // 9) % 5, pb=prop // 45)]
    decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=filters)
    plain = decoder.decompress(data[start + 5:size], max_length=plain_size + 1)
    _need(len(plain) == plain_size and decoder.eof and not decoder.unused_data and
          hashlib.md5(plain).hexdigest() == content_digest, "Unity LZMA 解压长度或内容摘要不符")
    raw = bytearray(data[:start]) + plain
    struct.pack_into(">Q", raw, len(header), len(raw))
    struct.pack_into(">IIH", raw, meta + 20, plain_size, plain_size, 0)
    return raw, content_digest


def _object_comparison(original, candidate):
    """Allow changes to object payload locations and lengths, preserving all type and reference metadata."""
    base, old = serialized_objects(original)
    new_base, new = serialized_objects(candidate)
    old_end, new_end = original.index(0, 48, base), candidate.index(0, 48, new_base)
    _need(original[48:old_end] == candidate[48:new_end], "序列化文件声明的 Unity 引擎版本改变")
    _need(original[old_end + 5] == candidate[new_end + 5], "序列化类型树标记改变，未保留日服原件的类型信息")
    _need(base == new_base and len(old) == len(new), "序列化类型树、数据起点或对象数量改变")
    before, after = bytearray(original[:base]), bytearray(candidate[:base])
    before[24:32] = after[24:32]  # serialized file length
    changed = 0
    for (old_type, record, start, size), (new_type, other, new_start, new_size) in zip(old, new):
        _need((old_type, record) == (new_type, other), "对象类型或记录位置改变")
        before[record + 8:record + 20] = after[record + 8:record + 20]
        different = original[start:start + size] != candidate[new_start:new_start + new_size]
        if different and old_type not in LOCALIZED_CLASSES:
            raise ValueError(f"资源段中与汉化无关的对象被修改（Unity 类型 {old_type}）")
        changed += int(different)
    _need(before == after, "Unity 引擎、平台、类型树、对象标识或外部依赖元数据改变")
    return len(old), changed


def _catalogs(jp, entries, script, directory):
    groups = {}
    used = {}
    other_files = {}

    def manifest_for(layer):
        if layer not in used:
            used[layer] = selected_manifest(jp, "default_package", layer)
        return used[layer]

    for name in entries:
        layer = "active" if name.startswith(".res/") else "builtin"
        manifest, _ = manifest_for(layer)
        basename = Path(name).name
        groups.setdefault(manifest, []).append({"name": basename, "path": name})
        peer = "builtin" if layer == "active" else "active"
        other = jp / ("StreamingAssets/.res/default_package" if peer == "builtin" else
                      ".res/default_package/BundleFiles") / basename
        other_files[other] = other.is_file()
        if not other_files[other]:
            peer_manifest, _ = manifest_for(peer)
            if peer_manifest != manifest:
                groups.setdefault(peer_manifest, []).append({"name": basename, "path": "peer/" + name,
                                                            "optional": True})
    jobfile = directory / "catalogs.json"
    jobfile.write_text(json.dumps([{"manifest": str(m), "entries": values} for m, values in groups.items()]),
                       encoding="utf-8")
    return reader_command(script, {"action": "catalog", "jobs": str(jobfile)}, offline=True), used, other_files


def _scan_segments(name, old, new, catalog, expected, result, directory, jobs):
    _need(len(old) == catalog["size"] and zlib.crc32(old) == catalog["crc"], f"原件不符合当前官方清单：{name}")
    layout = catalog["segments"]
    _need(layout, f"官方清单缺少资源段：{name}")
    result["segments_total"] = len(layout)
    end = 0
    if len(new) != len(old):
        result["errors"].append("文件总长度改变")
    for slot in layout:
        off, size = slot["offset"], slot["size"]
        _need(end <= off and size > 0 and off + size <= len(old), f"官方资源段重叠或越界：{name}")
        if old[end:off] != new[end:off]:
            result["errors"].append(f"官方段以外的数据改变（{end} 至 {off}）")
        end = off + size
        segment = old[off:end]
        _need(zlib.crc32(segment) == slot["crc"], f"日服原件的资源段与官方清单 CRC 不同：{name} @ {off}")
        candidate = new[off:end]
        if segment == candidate:
            result["unchanged_segments"] += 1
            continue
        detail = {"offset": off, "size": size}
        result["changed_segments"].append(detail)
        try:
            _need(expected is None or (off, size) in expected, "改动不在生成器登记的资源段内")
            converted, content_hash = _readable_candidate(candidate, segment)
        except (ValueError, struct.error, lzma.LZMAError) as exc:
            result["errors"].append(f"段 {off}：{exc}")
            continue
        number = len(jobs)
        for label, data in (("orig", segment), ("new", converted)):
            (directory / f"{number}-{label}").write_bytes(data)
        jobs.append((name, detail, content_hash))
    if old[end:] != new[end:]:
        result["errors"].append("最后一个官方资源段之后的数据改变")


def _check_shared(path, baseline, primary, peer, result):
    """A single physical file may be selected by both layers; only changed ranges must agree."""
    if primary == peer:
        return
    if (primary["size"], primary["crc"]) != (peer["size"], peer["crc"]):
        result["errors"].append("两层共用同一物理文件，但官方清单对该文件的大小或 CRC 不一致")
        return
    end = 0
    spans = set()
    for slot in peer["segments"]:
        off, size = slot["offset"], slot["size"]
        end_next = off + size
        _need(end <= off and size > 0 and end_next <= len(baseline) and
              zlib.crc32(baseline[off:end_next]) == slot["crc"], f"共享物理原件与另一层官方清单的资源段不符：{path}")
        spans.add((off, size))
        end = end_next
    if any((s["offset"], s["size"]) not in spans for s in result["changed_segments"]):
        result["errors"].append("两层共用同一物理文件，但已修改资源段在另一层的边界不同")


def _compare_nodes(directory, index, original, candidate, digest):
    for response in (original, candidate):
        if "error" in response:
            raise ValueError("资源段未能完整解压：" + response["error"])
    before, after = original["nodes"], candidate["nodes"]
    layout = lambda items: [(x["name"], x["flags"]) for x in items]
    _need(layout(before) == layout(after) and any(n["flags"] & 4 for n in before),
          "UnityFS 节点名、顺序、标记或序列化节点改变")
    _need(candidate["content"].lower() == digest, "解包后的全部节点内容与 UnityFS 内部摘要不符")
    objects = changed = 0
    for n, (left, right) in enumerate(zip(before, after)):
        if left["flags"] & 4:
            a = (directory / f"{index}-orig.{n}").read_bytes()
            b = (directory / f"{index}-new.{n}").read_bytes()
            total, modified = _object_comparison(a, b)
            objects += total
            changed += modified
        elif left["sha"] != right["sha"] and not left["name"].endswith(".resS"):
            raise ValueError("序列化对象和纹理流之外的节点被修改")
    return {"nodes": len(before), "objects": objects, "changed_objects": changed}


def audit_packs(jp, staged_files, entries, *, original_path=None, expected_segments=None):
    """Examine actual bytes. Bad output is local to its pack; unreadable or changing inputs abort the audit."""
    jp, staged_files = Path(jp), Path(staged_files)
    source = original_path or (lambda path: path)
    entries = {row["path"]: row for row in entries if PACK.fullmatch(row["path"])}
    if not entries:
        return {}
    script = SCRIPT.read_text(encoding="utf-8")
    results, stamps = {}, {}
    with tempfile.TemporaryDirectory(prefix="azp-pack-audit-") as tmp:
        directory = Path(tmp)
        catalogs, used, other_files = _catalogs(jp, entries, script, directory)
        jobs = []
        for name, row in entries.items():
            paths = (Path(source(local_path(jp, name))), local_path(staged_files, name))
            for path in paths:
                stamps[path] = file_stamp(path)
            old, new = (path.read_bytes() for path in paths)
            old_hash, new_hash = (hashlib.sha256(data).hexdigest() for data in (old, new))
            _need(old_hash == row["original_sha256"] and new_hash == row["patched_sha256"],
                  f"日服原件或暂存文件与登记摘要不一致：{name}")
            manifest, digest = used["active" if name.startswith(".res/") else "builtin"]
            result = results[name] = {"original_sha256": old_hash, "patched_sha256": new_hash,
                                      "catalog": manifest.name, "catalog_sha256": digest,
                                      "changed_segments": [], "unchanged_segments": 0, "errors": []}
            expected = None if expected_segments is None else {tuple(s) for s in expected_segments.get(name, ())}
            _scan_segments(name, old, new, catalogs[name], expected, result, directory, jobs)
            peer = catalogs.get("peer/" + name)
            if peer is not None:
                other_manifest, other_digest = used["builtin" if name.startswith(".res/") else "active"]
                result.update(shared_catalog=other_manifest.name, shared_catalog_sha256=other_digest)
                _check_shared(name, old, catalogs[name], peer, result)
        if jobs:
            requests = [{"id": f"{i}-{label}", "path": str(directory / f"{i}-{label}")}
                        for i in range(len(jobs)) for label in ("orig", "new")]
            jobfile = directory / "jobs.json"
            jobfile.write_text(json.dumps(requests), encoding="utf-8")
            decoded = reader_command(script, {"action": "decode", "jobs": str(jobfile)}, offline=True)
            for i, (name, detail, checksum) in enumerate(jobs):
                try:
                    detail.update(_compare_nodes(directory, i, decoded[f"{i}-orig"], decoded[f"{i}-new"], checksum))
                except (ValueError, struct.error) as exc:
                    results[name]["errors"].append(f"段 {detail['offset']}：{exc}")
    _need(all(file_stamp(path) == stamp for path, stamp in stamps.items()), "核验期间日服原件或暂存文件发生变化")
    _need(all(path.is_file() == present for path, present in other_files.items()), "核验期间资源包的本地所在层发生变化")
    _need(all(selected_manifest(jp, "default_package", layer) == prior for layer, prior in used.items()),
          "核验期间日服官方资源清单发生变化")
    for result in results.values():
        result["valid"] = not result["errors"]
    return results
