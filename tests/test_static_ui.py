import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

import static_ui
from gameplay import record_translation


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
    def test_plus_numbered_controls_share_only_proven_static_source(self):
        key = static_ui._source_key("前往")
        target = {key: "向かう", key+"+1": "向かう", key+"_1": "向かう"}
        donor = {key: "前往"}
        values, stats = static_ui._static_choices(target, donor, {})
        self.assertEqual((values[key+"+1"], stats["from_duplicate_key"]), ("前往", 1))
        self.assertEqual(values[key+"_1"], "向かう")
        for rows, cn in ((target | {key+"+2": "移動"}, donor), (target, {key: "出发"}),
                         (target, donor | {key+"+2": "不同上下文"})):
            self.assertEqual(static_ui._static_choices(rows, cn, {})[0][key+"+1"], "向かう")
        # A directly localized, context-specific override always wins.
        self.assertEqual(static_ui._static_choices(target, donor | {key+"+1": "打开"}, {})[0][key+"+1"], "打开")

    def test_key_matching_formatting_and_embedded_sources(self):
        chinese = "元素·一"
        key = hashlib.md5(chinese.encode()).hexdigest()[:8].upper()
        jp = serialized_table([("A", "<color=#ff0000>{0}</color>"), ("B", "消費 {0}"),
                               (key, r"jp元素\xB7一"), ("00000000", "jp候補"), ("C", "")])
        cn = serialized_table([("A", "<color=ff0000>颜色 {0}</color>"), ("B", "消耗 {1}")])
        font_chars = set()
        result, stats = static_ui._translate_static(jp, cn, font_chars)
        self.assertEqual(list(static_ui._static_table(result)[-1].items()), [
            ("A", "<color=#ff0000>颜色 {0}</color>"), ("B", "消費 {0}"),
            (key, chinese), ("00000000", "jp候補"), ("C", "")])
        self.assertEqual(stats["from_cn"], 1)
        self.assertEqual(stats["from_jp_embedded"], 1)
        self.assertEqual(stats["empty_jp"], 1)
        self.assertEqual(stats["untranslated"], ["B", "00000000"])
        self.assertTrue({"色", "素", "候", "費"} <= font_chars)

    def test_retain_source_format_on_color_mismatch(self):
        jp = serialized_table([("A", "<color=#ff0000>表示</color>")])
        cn = serialized_table([("A", "<color=00ff00>显示</color>")])
        result, stats = static_ui._translate_static(jp, cn)
        self.assertEqual(result, jp)
        self.assertEqual(stats["untranslated"], ["A"])

    def test_gameplay_fallback_requires_unique_translation_exact_key_and_compatible_values(self):
        def key(text):
            return hashlib.md5(text.encode()).hexdigest()[:8].upper()

        paired = {}
        for original, value in (("戻る", "返回"), ("戻る", "返回"), ("戻る", None),
                                ("移動", "移动"), ("移動", "前往"), ("移動", "移动"),
                                ("前へ", "上一步"), ("5秒", "10秒"), ("合計 {0}", "总计"),
                                ("価格", "价格10元"), ("開始", "开始"), ("他", "其他")):
            record_translation(paired, original, value)
        self.assertIsNone(paired["移動"])
        rows = [(key("返回"), "戻る"), (key("返回") + "+2", "戻る"), (key("移动"), "移動"),
                ("12345678", "前へ"), (key("10秒"), "5秒"), (key("总计"), "合計 {0}"),
                (key("价格10元"), "価格"), (key("开始"), "開始"), (key("其他"), "他")]
        jp = serialized_table(rows)
        cn = serialized_table([(key("开始"), "开启"), (key("其他"), "格式错误 {0}")])
        made, stats = static_ui._translate_static(jp, cn, table_translations=paired)
        expected = dict(rows)
        expected[key("返回")] = "返回"
        expected[key("开始")] = "开启"
        self.assertEqual(static_ui._static_table(made)[-1], expected)
        self.assertEqual(stats["from_cn_gameplay"], 1)
        self.assertEqual(stats["from_cn"], 1)

    def test_stale_debug_copy_and_regional_services(self):
        jp = serialized_table([("food", "果実"), ("cost", "600円"), ("service", "Yostar アカウント")])
        cn = serialized_table([("food", "水果111111111"), ("cost", "30元"), ("service", "微信账号")])
        result, stats = static_ui._translate_static(jp, cn)
        self.assertEqual(static_ui._static_table(result)[-1], {"food": "果実", "cost": "600円", "service": "Yostar アカウント"})
        self.assertEqual(stats["untranslated"], ["food", "cost", "service"])

    def test_peer_layer_uses_verified_static_key_and_checks_local_format_and_protections(self):
        cases = [("开始", "試練に入る"), ("确认", "決定 {0}"), ("国服", "Yostar アカウント"),
                 ("升级", "強化"), ("退出", "戻る"), ("冒险", "任務")]
        keys = [static_ui._source_key(text) for text, _ in cases]
        rows = {k: row[1] for k, row in zip(keys, cases)}
        peer = {k: row[0] for k, row in zip(keys, cases)}
        peer[keys[3]] = "不同字符串"
        values, stats = static_ui._static_choices(rows, {keys[5]: "任务 {0}"}, {"戻る": None}, peer)
        self.assertEqual(values, rows | {keys[0]: "开始"})
        self.assertEqual(stats["from_verified_layer"], 1)

    def test_retained_comparison_reads_only_and_distinguishes_bad_layout_from_bad_crc(self):
        chinese = "进入试炼"
        key = static_ui._source_key(chinese)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def sample(name, raw):
                path = root / name
                path.write_bytes(raw)
                return {"path": path, "size": len(raw), "crc": zlib.crc32(raw),
                        "offset": 0, "slot": len(raw), "slot_crc": zlib.crc32(raw)}
            jp = sample("jp.r", serialized_table([(key, "試練開始"), ("other", "価格")]))
            cn = sample("cn.r", serialized_table([("other", "30元")]))
            def unpack(raw, directory):
                node = directory / "asset"
                node.write_bytes(raw)
                return [], node
            pairs = {"試練開始": chinese}
            with patch.object(static_ui, "_unpack_segment", side_effect=unpack):
                info, candidates = static_ui._inspect_static_sources(jp, cn, root / "inspect", Path, pairs)
            self.assertEqual(info["available_text"], [{"key": key, "jp": "試練開始", "cn": chinese}])
            self.assertEqual(candidates, {key: chinese})
            self.assertEqual(zlib.crc32(jp["path"].read_bytes()), jp["crc"])
            with patch.object(static_ui, "_unpack_segment", side_effect=ValueError("unsupported layout")):
                info, candidates = static_ui._inspect_static_sources(jp, cn, root / "unknown", Path, pairs)
                self.assertIn("unsupported layout", info["available_text_warning"])
                self.assertFalse(candidates)
            with self.assertRaisesRegex(ValueError, "清单"):
                static_ui._inspect_static_sources(jp | {"slot_crc": jp["slot_crc"] ^ 1}, cn, root / "bad", Path, pairs)

    def test_peer_evidence_requires_separate_physical_byte_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            p, q = (Path(tmp) / name for name in ("one.r", "two.r"))
            p.write_bytes(bytes(8))
            q.write_bytes(bytes(8))
            source = {"path": p, "offset": 0, "slot": 4}
            self.assertTrue(static_ui._separate_static_segments(source, source | {"path": q}, Path))
            self.assertFalse(static_ui._separate_static_segments(source, source | {"path": q}, lambda _: p))
            self.assertFalse(static_ui._separate_static_segments(source, source | {"offset": 2}, Path))
            self.assertTrue(static_ui._separate_static_segments(source, source | {"offset": 4}, Path))

    def test_unguarded_update_can_resolve_builtin_label_from_active_but_not_in_reverse(self):
        key = static_ui._source_key("进入试炼")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jp, cn = root / "jp/data", root / "cn/data"
            pools = {}
            for data in (jp, cn):
                data.mkdir(parents=True)
                for layer, jp_label in (("active", "試練開始"), ("builtin", "試練に入る")):
                    entries = {}
                    for kind in (("static", "startup") if layer == "builtin" else ("static",)):
                        raw = serialized_table([(key, jp_label)] if data == jp else [("unused", "未使用")])
                        chunk = (struct.pack("<I", len(raw)) + raw).ljust(1024, b"\0")
                        path = data / f"{layer}-{kind}.r"
                        path.write_bytes(chunk)
                        entries[kind] = {"path": path, "offset": 0, "slot": len(chunk), "size": len(chunk),
                                         "crc": zlib.crc32(chunk), "slot_crc": zlib.crc32(chunk), "version": "1"}
                    pools[data, layer] = entries
            def unpack(chunk, folder):
                node = folder / "node"
                node.write_bytes(chunk[4:4 + struct.unpack_from("<I", chunk)[0]])
                return [], node
            def repack(folder, _nodes, _size):
                raw = (folder / "node").read_bytes()
                return struct.pack("<I", len(raw)) + raw
            with patch.object(static_ui, "_locations", side_effect=lambda data, _, layer, __: pools[data, layer]), \
                 patch.object(static_ui, "_unpack_segment", side_effect=unpack), \
                 patch.object(static_ui, "_repack", side_effect=repack), \
                 patch.object(static_ui, "build_startup", side_effect=lambda data, *_: (data, {})):
                result = static_ui.build_static_ui(jp, cn, root / "stage", table_translations={"試練開始": "进入试炼"})
            counts = {item["layer"]: item["stats"]["from_verified_layer"] for item in result if item["kind"] == "static"}
            self.assertEqual(counts, {"builtin": 1, "active": 0})
