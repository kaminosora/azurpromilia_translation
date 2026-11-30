import hashlib
import struct
import unittest

import static_ui


def serialized_table(rows):
    string = static_ui._aligned_string
    obj = (bytes(28) + string("ast_staticTextKeyConfig") + string("chs") + struct.pack("<I", len(rows))
           + b"".join(string(k) + string(v) for k, v in rows))
    meta = bytearray(b"2022.3.62f3\0" + struct.pack("<IBI", 19, 0, 1))
    meta.extend(struct.pack("<iBh", 114, 0, -1) + bytes(32))
    meta.extend(struct.pack("<I", 1))
    meta.extend(bytes(-len(meta) % 4))
    meta.extend(struct.pack("<qQIi", 123, 0, len(obj), 0))
    offset = (48 + len(meta) + 15) & ~15
    header = bytes(8) + struct.pack(">I", 22) + bytes(8)
    header += struct.pack(">IQQQ", len(meta), offset + len(obj), offset, 0)
    return (header + meta).ljust(offset, b"\0") + obj


class StaticTableTest(unittest.TestCase):
    def test_key_matching_formatting_and_embedded_sources(self):
        chinese = "元素·一"
        key = hashlib.md5(chinese.encode()).hexdigest()[:8].upper()
        jp = serialized_table([("A", "<color=#ff0000>{0}</color>"), ("B", "消費 {0}"),
                               (key, r"jp元素\xB7一"), ("00000000", "jp候補"), ("C", "")])
        cn = serialized_table([("A", "<color=ff0000>颜色 {0}</color>"), ("B", "消耗 {1}")])
        tw = serialized_table([("B", "道具 {0}")])
        font_chars = set()
        result, stats = static_ui._translate_static(jp, cn, tw, font_chars)
        self.assertEqual(list(static_ui._static_table(result)[-1].items()), [
            ("A", "<color=#ff0000>颜色 {0}</color>"), ("B", "道具 {0}"),
            (key, chinese), ("00000000", "jp候補"), ("C", "")])
        self.assertEqual(stats["from_cn"], 1)
        self.assertEqual(stats["from_tw"], 1)
        self.assertEqual(stats["from_jp_embedded"], 1)
        self.assertEqual(stats["empty_jp"], 1)
        self.assertEqual(stats["untranslated"], ["00000000"])
        self.assertTrue({"色", "素", "候", "道"} <= font_chars)

    def test_retain_source_format_on_color_mismatch(self):
        jp = serialized_table([("A", "<color=#ff0000>表示</color>")])
        cn = serialized_table([("A", "<color=00ff00>显示</color>")])
        result, stats = static_ui._translate_static(jp, cn, None)
        self.assertEqual(result, jp)
        self.assertEqual(stats["untranslated"], ["A"])

    def test_stale_debug_copy_and_regional_services(self):
        jp = serialized_table([("food", "果実"), ("cost", "600円"), ("service", "Yostar アカウント")])
        cn = serialized_table([("food", "水果111111111"), ("cost", "30元"), ("service", "微信账号")])
        tw = serialized_table([("food", "水果")])
        result, stats = static_ui._translate_static(jp, cn, tw)
        self.assertEqual(static_ui._static_table(result)[-1], {"food": "水果", "cost": "600円", "service": "Yostar アカウント"})
        self.assertEqual(stats["untranslated"], ["cost", "service"])
