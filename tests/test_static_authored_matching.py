import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from static_ui import SegmentCapacityError, _pack_static_text, _source_key, _static_choices


class AuthoredMatchingTests(unittest.TestCase):
    def test_only_exact_authored_keys_in_missing_safe_rows_supplement_official_text(self):
        pairs = [("前往训练", "訓練へ"), ("本周剩余次数：", "今週の残り回数："),
                 ("还剩{0}次", "残り{1}回"), ("购买80元", "100円で購入"),
                 ("来源拼错", "未翻訳"), ("かな字幕", "字幕"), ("已有来源", "既存の文言")]
        rows = {_source_key(cn): jp for cn, jp in pairs}
        rows[_source_key("前往训练") + "+1"] = "訓練へ"
        by_key = {_source_key(cn): {"text": cn, "asset": "UI/Pages/A.prefab"} for cn, _ in pairs}
        by_key[_source_key("来源拼错")]["text"] = "其他来源"
        requested = []

        def lookup(keys):
            requested.append(keys)
            return by_key

        values, stats = _static_choices(rows, {_source_key("已有来源"): "官方同键"}, {}, prefab_lookup=lookup)
        used = {_source_key("前往训练"), _source_key("本周剩余次数：")}
        self.assertEqual(set(stats["prefab_sources"]), used)
        self.assertEqual(len(requested), 1)
        self.assertNotIn(_source_key("已有来源"), requested[0])
        self.assertEqual(values[_source_key("前往训练") + "+1"], "訓練へ")
        for cn, jp in pairs:
            expected = cn if _source_key(cn) in used else ("官方同键" if cn == "已有来源" else jp)
            self.assertEqual(values[_source_key(cn)], expected)

    def test_size_failure_restores_prior_selection_before_repacking(self):
        def translate(jp, cn, chars, **options):
            self.assertEqual(jp, b"original")
            if options.get("prefab_lookup"):
                chars.add("新")
                return b"too long", {"prefab_sources": {"ABC": "ui.prefab"}, "duplicate_keys": ["DEF+1"]}
            self.assertFalse(options["use_duplicates"])
            chars.add("旧")
            return b"prior", {"changed": 1}

        with TemporaryDirectory() as temp:
            node = Path(temp) / "node"
            node.write_bytes(b"original")
            chars = set()
            with patch("static_ui._translate_static", side_effect=translate), \
                 patch("static_ui._repack", side_effect=[SegmentCapacityError(), b"fits"]):
                packed, stats = _pack_static_text(node.parent, [], node, b"", 8, chars, prefab_lookup=lambda _: {})
            self.assertEqual(node.read_bytes(), b"prior")
            self.assertEqual((packed, chars), (b"fits", {"旧"}))
            self.assertEqual(stats["additional_keys_over_capacity"], ["ABC", "DEF+1"])
