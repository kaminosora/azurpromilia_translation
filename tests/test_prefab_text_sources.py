import hashlib
import io
import struct
import unittest
from zipfile import ZipFile

import prefab_text_sources as sources


def header(names, padded_record=False):
    # A synthetic Unity v22 metadata prefix with one MonoBehaviour type.
    nodes = bytearray()
    labels = bytearray()
    common = {"Array": 49, "char": 81, "data": 106, "int": 222, "MonoBehaviour": 263,
              "size": 795, "string": 840}

    def offset(name):
        if name in common:
            return (1 << 31) + common[name]
        result = len(labels)
        labels.extend(name.encode() + b"\0")
        return result

    def add(level, kind, name, size, flags=0, align=False):
        nodes.extend(sources._NODE.pack(1, level, flags, offset(kind), offset(name), size,
                                        0, 0x4000 if align else 0, 0))

    add(0, "MonoBehaviour", "Base", -1)
    if padded_record:
        add(1, "Style", "someOtherField", 6)
        add(2, "bool", "enabled", 1, align=True)
        add(2, "bool", "glow", 1, align=True)
        add(2, "int", "color", 4)
    else:
        add(1, "PPtr", "someOtherField", 12)
    for name in names:
        add(1, "string", name, -1)
        add(2, "Array", "Array", -1, 1, True)
        add(3, "int", "size", 4)
        add(3, "char", "data", 1)
    tree = b"2022.3\0" + struct.pack("<iBI", 19, 1, 1)
    tree += struct.pack("<i", 114) + bytes(35) + struct.pack("<II", len(nodes) // 32, len(labels))
    tree += nodes + labels + bytes(4)
    result = bytearray(48)
    struct.pack_into(">I", result, 8, 22)
    struct.pack_into(">I", result, 20, len(tree))
    return bytes(result) + tree


def obj(*values):
    out = bytearray(12)
    for s in values:
        b = s.encode()
        out.extend(struct.pack("<I", len(b)) + b + bytes(-len(b) % 4))
    return bytes(out)


class PrefabTextSourcesTests(unittest.TestCase):
    def setUp(self):
        self.zh = "本周剩余次数："
        self.key = hashlib.md5(self.zh.encode()).hexdigest()[:8].upper()

    def scan(self, tree, objects, wanted=None):
        data = io.BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("11/types", tree)
            for index, raw in enumerate(objects):
                archive.writestr(f"11/0.{index}", raw)
        with ZipFile(data) as archive:
            return sources._verified_sources(archive, {11: {"asset": "UI/Pages/counter.prefab"}},
                                             wanted or {self.key})

    def test_reads_named_fields_at_variable_offsets_and_exact_suffix(self):
        key = self.key + "+1"
        trees = header(["m_StaticTextKey", "unrelated", "m_text", "m_WordsKey"])
        res = self.scan(trees, [obj(key, "other", self.zh, ""), obj(key, "a longer value", self.zh, "")], {key})
        self.assertEqual(res, {key: {"text": self.zh, "asset": "UI/Pages/counter.prefab", "object": "0"}})

    def test_conflicts_dynamic_fields_untyped_or_malformed_records_are_skipped(self):
        trees = header(["m_text", "m_StaticTextKey", "m_WordsKey"])
        good = obj(self.zh, self.key, "")
        self.assertFalse(self.scan(trees, [good, obj("另一种内容", self.key, "")]))
        self.assertFalse(self.scan(trees, [obj(self.zh, self.key, "row_override")]))
        self.assertFalse(self.scan(header(["m_text", "unrelated", "m_WordsKey"]), [good]))
        self.assertFalse(self.scan(header(["m_text", "m_text", "m_StaticTextKey"]), [good]))
        self.assertFalse(self.scan(trees, [good[:-3], good + b"unexpected"]))
        self.assertFalse(self.scan(bytes(100), [good]))

    def test_unrelated_field_cannot_supply_binding(self):
        trees = header(["m_text", "unrelated", "m_StaticTextKey"])
        self.assertFalse(self.scan(trees, [obj(self.zh, self.key, "")]))

    def test_alignment_inside_fixed_size_component_struct(self):
        trees = header(["m_text", "m_StaticTextKey"], padded_record=True)
        rows = self.scan(trees, [obj(self.zh, self.key)])
        self.assertEqual(rows[self.key]["text"], self.zh)
