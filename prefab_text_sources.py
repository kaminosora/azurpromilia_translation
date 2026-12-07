"""Find source Chinese embedded in explicitly bound JP UI text components."""

from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import struct
import tempfile
from zipfile import ZipFile
import zlib

from local_catalog import reader_command
from version_preflight import selected_manifest


_SCRIPT = Path(__file__).with_suffix(".ps1")
_KEY = re.compile(r"[A-F0-9]{8}(?:\+[1-9][0-9]*)?")
_CHINESE = re.compile(r"[\u3400-\u9fff]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_NODE = struct.Struct("<HBBIIiiiQ")
# Unity 2022 SerializedFile's common string table. Other type names are not
# needed to traverse the fixed-size records of an unknown field.
_COMMON = {49: "Array", 81: "char", 106: "data", 222: "int", 263: "MonoBehaviour",
           795: "size", 840: "string"}
_FIELDS = {"m_text", "m_StaticTextKey", "m_WordsKey"}


@dataclass
class _Node:
    type: str
    name: str
    size: int
    flags: int
    aligned: bool
    children: list = field(default_factory=list)


def _tree(block, names):
    @lru_cache(maxsize=None)
    def label(offset):
        if offset & 0x80000000:
            return _COMMON.get(offset & 0x7fffffff, "")
        return names[offset:names.index(b"\0", offset)].decode("utf-8")

    stack = []
    root = None
    for _, level, flags, typ, name, size, _, meta, _ in _NODE.iter_unpack(block):
        if level > len(stack) or level == 0 and root is not None or level > 48:
            raise ValueError("未知类型树层级")
        node = _Node(label(typ), label(name), size, flags, bool(meta & 0x4000))
        del stack[level:]
        if stack:
            stack[-1].children.append(node)
        else:
            root = node
        stack.append(node)
    if root is None or root.type != "MonoBehaviour":
        return None
    fields = [node.name for node in root.children if node.name in _FIELDS]
    if not {"m_text", "m_StaticTextKey"} <= set(fields) or len(fields) != len(set(fields)):
        return None
    if any(n.type != "string" for n in root.children if n.name in _FIELDS):
        return None
    return root


def _types(header):
    """Use only little-endian v22 type trees carried by the actual node."""
    if len(header) < 64 or struct.unpack_from(">I", header, 8)[0] != 22 or header[16] != 0:
        return {}
    if struct.unpack_from(">I", header, 20)[0] + 48 != len(header):
        return {}
    engine = header.index(b"\0", 48, min(180, len(header)))
    if header[engine + 5] != 1:
        return {}
    count = struct.unpack_from("<I", header, engine + 6)[0]
    pos = engine + 10
    types = {}
    for index in range(count):
        class_id = struct.unpack_from("<i", header, pos)[0]
        pos += 23 + (16 if class_id == 114 else 0)
        nodes, strings = struct.unpack_from("<II", header, pos)
        pos += 8
        split = pos + nodes * _NODE.size
        end = split + strings
        if end + 4 > len(header):
            raise ValueError("类型树越界")
        if class_id == 114 and b"m_StaticTextKey\0" in header[split:end]:
            tree = _tree(header[pos:split], header[split:end])
            if tree:
                types[index] = tree
        pos = end + 4 + 4 * struct.unpack_from("<I", header, end)[0]
    return types


def _read_fields(root, data):
    fields = {}

    def read(node, pos, top=False):
        if node.flags & ~1:
            raise ValueError("未知的类型树标记")
        children = node.children
        if node.type == "string":
            if (len(children) != 1 or not children[0].flags == 1 or
                    [(c.type, c.name, c.size) for c in children[0].children] != [("int", "size", 4), ("char", "data", 1)]):
                raise ValueError("未知的 Unity 字符串结构")
            size = struct.unpack_from("<I", data, pos)[0]
            start = pos + 4
            pos = start + size
            if pos > len(data):
                raise ValueError("字符串越界")
            if top and node.name in _FIELDS:
                fields[node.name] = data[start:pos].decode("utf-8")
            if children[0].aligned:
                pos = (pos + 3) & ~3
        elif node.flags == 1:
            if node.type != "Array" or len(children) != 2 or children[0].type != "int" or children[0].size != 4:
                raise ValueError("未知的 Unity 数组结构")
            count = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            if count > min(len(data), 65536):
                raise ValueError("数组计数异常")
            item = children[1]
            if item.size > 0 and not item.aligned and not item.children:
                pos += item.size * count
            else:
                for _ in range(count):
                    pos = read(item, pos)
        elif children:
            # A struct's stated size excludes the padding of its members.
            for child in children:
                pos = read(child, pos)
        elif node.size >= 0:
            pos += node.size
        else:
            raise ValueError("变长字段缺少类型描述")
        if node.aligned:
            pos = (pos + 3) & ~3
        if pos > len(data):
            raise ValueError("对象字段越界")
        return pos

    pos = 0
    for node in root.children:
        pos = read(node, pos, top=True)
    if pos != len(data):
        raise ValueError("控件尾部包含未解释的数据")
    return fields


def _verified_sources(archive, segments, wanted):
    choices = {}
    rejected = set()
    tree_prefix, trees = None, {}
    for entry in archive.infolist():
        prefix, label = entry.filename.split("/")
        if label == "types":
            tree_prefix = prefix
            try:
                trees = _types(archive.read(entry))
            except (ValueError, IndexError, struct.error):
                trees = {}
            continue
        type_id, object_id = label.split(".")
        tree = trees.get(int(type_id)) if tree_prefix == prefix else None
        if tree is None:
            continue
        try:
            fields = _read_fields(tree, archive.read(entry))
        except (ValueError, IndexError, struct.error):
            continue
        key, value = fields["m_StaticTextKey"], fields["m_text"]
        if key not in wanted or fields.get("m_WordsKey") or not value or key in rejected:
            continue
        if (hashlib.md5(value.encode("utf-8")).hexdigest()[:8].upper() != key.split("+")[0]
                or not _CHINESE.search(value) or _KANA.search(value)
                or key in choices and choices[key]["text"] != value):
            rejected.add(key)
            choices.pop(key, None)
            continue
        choices.setdefault(key, {"text": value, "asset": segments[int(prefix)]["asset"], "object": object_id})
    return choices


def _pack_path(jp, package, layer, name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+\.r", name):
        return None
    direct = jp / "StreamingAssets/.res" / package / name
    if layer == "active":
        cached = jp / ".res" / package / "BundleFiles" / name
        if cached.is_file():
            return cached
    return direct if direct.is_file() else None


def read_prefab_sources(jp, layer, wanted_keys, original_path):
    """Return unique same-layer source text keyed by exact static UI key.

    'asset' is one manifest path pointing at the segment; a shared segment
    can contain multiple prefabs. Nothing is written to the client.
    """
    wanted = {key for key in wanted_keys if _KEY.fullmatch(key)}
    if not wanted:
        return {}
    if layer not in ("active", "builtin"):
        raise ValueError("未知的日服资源层")
    jp = Path(jp)
    script = _SCRIPT.read_text("utf-8")
    def query(action, **params):
        return reader_command(script, {"action": action, **params}, offline=True)

    pool_catalog = selected_manifest(jp, "raw_base_package", layer)
    ui_catalog = selected_manifest(jp, "default_package", layer)
    pool = query("pool", manifest=pool_catalog[0])
    path = _pack_path(jp, "raw_base_package", layer, pool["name"])
    if not path:
        return {}
    try:
        pool_file = original_path(path)
        with Path(pool_file).open("rb") as stream:
            crc = size = 0
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                crc = zlib.crc32(chunk, crc)
        if size != pool["size"] or crc != pool["crc"]:
            return {}
    except FileNotFoundError:
        return {}
    catalog = query("catalog", manifest=ui_catalog[0], pool=pool_file)
    packs = defaultdict(list)
    segments = {}
    for row in catalog["segments"]:
        packs[row["name"]].append(row)
        segments[row["id"]] = row
    jobs = []
    for name, rows in packs.items():
        path = _pack_path(jp, "default_package", layer, name)
        if path is None:
            continue
        try:
            source = original_path(path)
            if Path(source).is_file():
                jobs.append({"path": str(source), "size": rows[0]["size"], "crc": rows[0]["crc"], "segments": rows})
        except FileNotFoundError:
            continue
    with tempfile.TemporaryDirectory(prefix="azp-prefab-labels-") as directory:
        job_file = Path(directory) / "inputs.json"
        job_file.write_text(json.dumps({"keysWanted": sorted(wanted), "packs": jobs}, ensure_ascii=True), encoding="utf-8")
        out = Path(directory) / "objects.zip"
        query("scan", jobs=job_file, output=out)
        with ZipFile(out) as archive:
            result = _verified_sources(archive, segments, wanted)
    if (pool_catalog != selected_manifest(jp, "raw_base_package", layer)
            or ui_catalog != selected_manifest(jp, "default_package", layer)):
        raise ValueError("扫描界面控件期间日服官方清单发生变化")
    return result
