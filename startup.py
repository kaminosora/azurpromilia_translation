"""Translate the standalone Unity TextAsset used by the game's startup screens."""

import codecs
import csv
import io
import re
import struct
from dataclasses import dataclass
from text_format import signature


FIELD = re.compile(r'(?:"(?:[^"]|"")*"|[^",\r\n]*)(?=,|\r\n|\r|\n|\Z)')


@dataclass(frozen=True)
class _Asset:
    record: int
    data_base: int
    start: int
    size: int
    payload_at: int
    length: int


def serialized_objects(data: bytes):
    """Read a little-endian v22 Unity SerializedFile, with or without type trees."""
    if len(data) < 64 or struct.unpack_from(">I", data, 8)[0] != 22 or data[16] != 0:
        raise ValueError("不支持的 Unity SerializedFile 版本或字节序")
    metadata_size, file_size, data_base = struct.unpack_from(">IQQ", data, 20)
    limit = 48 + metadata_size
    if file_size != len(data) or not 64 <= limit <= data_base <= file_size:
        raise ValueError("Unity 文件头的长度或元数据范围无效")
    engine_end = data.find(b"\0", 48, min(limit, 180))
    if engine_end < 0 or engine_end + 10 > limit or data[engine_end + 5] not in (0, 1):
        raise ValueError("不支持的 Unity 类型树布局")
    count = struct.unpack_from("<i", data, engine_end + 6)[0]
    pos = engine_end + 10
    if not 0 < count <= (limit - pos) // 23:
        raise ValueError("Unity 类型表长度无效")
    classes = []
    for _ in range(count):
        if pos + 23 > limit:
            raise ValueError("Unity 类型记录不完整")
        class_id = struct.unpack_from("<i", data, pos)[0]
        classes.append(class_id)
        pos += 23 + (16 if class_id == 114 else 0)
        if data[engine_end + 5]:
            if pos + 8 > limit:
                raise ValueError("Unity 类型树不完整")
            nodes, strings = struct.unpack_from("<II", data, pos)
            pos += 8 + 32 * nodes + strings
            if pos + 4 > limit:
                raise ValueError("Unity 类型树超出范围")
            pos += 4 + 4 * struct.unpack_from("<I", data, pos)[0]
    if pos + 4 > limit:
        raise ValueError("Unity 对象表不完整")
    objects = struct.unpack_from("<i", data, pos)[0]
    pos = (pos + 7) & ~3
    if not 0 < objects <= (limit - pos) // 24:
        raise ValueError("Unity 对象表长度无效")
    entries = []
    ranges = []
    for record in range(pos, pos + 24 * objects, 24):
        relative, size, type_index = struct.unpack_from("<QIi", data, record + 8)
        start = data_base + relative
        if not 0 <= type_index < count or start + size > file_size:
            raise ValueError("Unity 对象指向无效位置或类型")
        if size:
            ranges.append((start, start + size))
        entries.append((classes[type_index], record, start, size))
    ranges.sort()
    if any(left[1] > right[0] for left, right in zip(ranges, ranges[1:])):
        raise ValueError("Unity 对象数据范围发生重叠")
    return data_base, entries


def find_text_asset(data: bytes, name: str) -> _Asset:
    encoded_name = name.encode("utf-8")
    prefix_size = 8 + ((len(encoded_name) + 3) & ~3)
    matches = []
    data_base, objects = serialized_objects(data)
    for class_id, record, start, size in objects:
        if class_id != 49 or size < prefix_size:
            continue
        if struct.unpack_from("<I", data, start)[0] != len(encoded_name):
            continue
        if data[start + 4:start + 4 + len(encoded_name)] != encoded_name:
            continue
        payload_at = start + prefix_size
        length = struct.unpack_from("<I", data, payload_at - 4)[0]
        if ((length + 3) & ~3) + prefix_size != size:
            raise ValueError(f"{name} 的 TextAsset 对象结构已变化")
        matches.append(_Asset(record, data_base, start, size, payload_at, length))
    if len(matches) != 1:
        raise ValueError(f"没有找到唯一的 {name} TextAsset")
    return matches[0]


def _table(data: bytes, asset: _Asset):
    raw = data[asset.payload_at:asset.payload_at + asset.length]
    text = raw.decode("utf-8-sig")
    stream = io.StringIO(text, newline="")
    reader = csv.reader(stream, strict=True)
    header = next(reader, [])
    if len(header) != len(set(header)) or not {"key", "chs", "jp"}.issubset(header):
        raise ValueError("启动文字 CSV 表头无效")
    key_column = header.index("key")
    rows = {}
    try:
        while stream.tell() < len(text):
            start = stream.tell()
            row = next(reader)
            if len(row) != len(header) or not row[key_column] or row[key_column] in rows:
                raise ValueError("启动文字 CSV 的列数或文本键无效")
            rows[row[key_column]] = (row, start)
    except csv.Error as error:
        raise ValueError("启动文字 CSV 引号或分隔符无效") from error
    if not rows:
        raise ValueError("启动文字 CSV 为空")
    return header, rows, text, raw.startswith(codecs.BOM_UTF8)


def _cell_span(text, row_start, column):
    pos = row_start
    for index in range(column + 1):
        field = FIELD.match(text, pos)
        if field is None:
            break
        if index == column:
            return field.span()
        pos = field.end()
        if text[pos:pos + 1] != ",":
            break
        pos += 1
    raise ValueError("无法定位启动文字 CSV 字段")


def replace_text_asset(data: bytes, asset: _Asset, payload: bytes) -> bytes:
    prefix = data[asset.start:asset.payload_at - 4]
    obj = prefix + struct.pack("<I", len(payload)) + payload + bytes(-len(payload) % 4)
    result = bytearray(data)
    if len(obj) <= asset.size:
        result[asset.start:asset.start + asset.size] = obj.ljust(asset.size, b"\0")
    else:
        # Object references use a path ID. The offset can move when a new table grows.
        result[asset.start:asset.start + asset.size] = bytes(asset.size)
        result.extend(bytes(-len(result) % 8))
        struct.pack_into("<Q", result, asset.record + 8, len(result) - asset.data_base)
        result.extend(obj)
        struct.pack_into(">Q", result, 24, len(result))
    struct.pack_into("<I", result, asset.record + 16, len(obj))
    return bytes(result)


def build_startup(jp: bytes, cn: bytes, name: str = "builtInLangString") -> tuple[bytes, dict]:
    """Return patched JP resources.assets bytes and key counts. No disk I/O."""
    target = find_text_asset(jp, name)
    header, rows, text, bom = _table(jp, target)
    donor_header, donor_rows, _, _ = _table(cn, find_text_asset(cn, name))
    dest, fallback, source = header.index("jp"), header.index("chs"), donor_header.index("chs")
    stats = {"rows": len(rows), "from_cn": 0, "from_jp_chs": 0, "changed": 0, "untranslated": []}
    fragments = []
    cursor = 0
    expected = {}
    for key, (row, row_start) in rows.items():
        donor = donor_rows.get(key)
        candidates = (("from_cn", donor[0][source] if donor else ""), ("from_jp_chs", row[fallback]))
        original = row[dest]
        markers = signature(original)
        for origin, value in candidates:
            if value.strip() and signature(value) == markers:
                stats[origin] += 1
                expected[key] = value
                break
        else:
            stats["untranslated"].append(key)
            continue
        if value == original:
            continue
        start, end = _cell_span(text, row_start, dest)
        if text[start:end].startswith('"') or any(ch in value for ch in ',\r\n"'):
            value = '"' + value.replace('"', '""') + '"'
        fragments.extend((text[cursor:start], value))
        cursor = end
        stats["changed"] += 1
    if not stats["changed"]:
        return jp, stats
    fragments.append(text[cursor:])
    payload = "".join(fragments).encode("utf-8-sig" if bom else "utf-8")
    result = replace_text_asset(jp, target, payload)
    check_header, check_rows, _, _ = _table(result, find_text_asset(result, name))
    if header != check_header or list(rows) != list(check_rows):
        raise ValueError("写回验证失败，启动文字的表头或键发生变化")
    for key, (before, _) in rows.items():
        after = check_rows[key][0]
        if after != before[:dest] + [expected.get(key, before[dest])] + before[dest + 1:]:
            raise ValueError(f"写回验证失败，文本键 {key} 的字段不符合预期")
    return result, stats
