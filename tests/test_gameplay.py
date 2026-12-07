"""Regression cases for cross-region language matching."""

import json
from pathlib import Path
import struct
import tempfile
import unittest

from gameplay import IndexedPool, build, classify, classify_row
from gametables import PHYSICAL_BASE, read_index, read_rows


class LanguageMatchingTests(unittest.TestCase):
    def test_numbers_common_to_both_regions(self):
        for jp, cn in (("8,000pt", "8000分"), ("2倍", "双倍"), ("1回の攻撃", "单次攻击"),
                       ("1秒ごとに20%", "每秒20%"), ("3段攻撃", "三段攻击")):
            with self.subTest(jp=jp):
                self.assertEqual(classify(jp, cn), "translated")
        for jp, cn in (("4秒", "5秒"), ("8,000", "8001"), ("1,2", "12")):
            with self.subTest(jp=jp):
                self.assertEqual(classify(jp, cn), "number_mismatch")

    def test_service_prices_and_runtime_tokens(self):
        self.assertEqual(classify("Yostar IDと連携", "关注微信"), "regional_service")
        self.assertEqual(classify("購入価格は160円", "购买价格为6元"), "regional_price")
        self.assertEqual(classify("残り{0}回", "剩余{1}次"), "format_mismatch")
        self.assertEqual(classify("https://jp.example/game", "https://cn.example/game"), "format_mismatch")
        self.assertEqual(classify("未実装.xlsx", "开发中"), "jp_not_implemented")

    def test_dialogue_variants(self):
        self.assertEqual(classify("おかえり、{playerName}！", "欢迎回来！", True), "translated")
        self.assertEqual(classify("結果{0}", "结果{1}", True), "format_mismatch")
        self.assertEqual(classify("残り{0}回", "剩余{0}次", True), "translated")

    def test_currency_signs_and_element_placeholders(self):
        for amount in ("100JPY", "6CNY", "USD 1.99", "100 JPY", "$ 1.99", "售价{0}元", "人民币", "日元"):
            with self.subTest(amount=amount):
                self.assertEqual(classify("価格", amount), "regional_price")
        self.assertEqual(classify("{0}属性", "{0}元素"), "translated")
        self.assertEqual(classify("毎日の属性", "每日元素"), "translated")

    def test_shop_amounts_and_names_in_both_store_tables(self):
        for table in ("mall_recharge_diamond", "mall_web"):
            for left, right in (("100星虹", "60星虹"), ("特典+10%", "福利-10%"),
                                ("期間{0}日", "期限{0}小时"), ("特典100個", "特典100%"),
                                ("100個と200個", "200个和100个"), ("特典{0}", "福利{1}")):
                with self.subTest(table=table, purpose="benefit", jp=left):
                    self.assertEqual(classify_row(table, left, right), "protected_shop")
            for left, right in (("プレミアム漫遊記", "豪华版游记"), ("第2章", "第二章"),
                                ("期間30日", "有效期30天"), ("商品A01", "商品名A01")):
                with self.subTest(table=table, purpose="label", jp=left):
                    self.assertEqual(classify_row(table, left, right), "translated")
        self.assertEqual(classify_row("skill_level", "100星虹", "60星虹"), "number_mismatch")


def write_fixture(directory, locale, rows, *, shared_buff=False):
    """Write one ordinary language table and a native pool with room for additions."""
    directory.mkdir()
    def string(value):
        raw = value.encode("utf-8")
        return struct.pack("<I", len(raw)) + raw

    name = "words"
    index = struct.pack("<2I", 0, 1) + string(locale) + struct.pack("<I", 1) + string(name)
    table = b"LRGB1001" + struct.pack(">6I", 2, len(rows) + 3, 0, 0, 0, 0) + struct.pack("<3I", 0, 12, 0)
    table += b"".join(struct.pack("<qI", row_id, i) for i, (row_id, _) in enumerate(rows))
    shared = b""
    if shared_buff:
        types = b"\x16\x03int\x16\x06string"
        names = b"\x16\x02id\x16\x08buffName"
        body = b"LRGB1001" + struct.pack(">6I", 2, 4, 0, 0, len(types), len(names))
        body += bytes(4) + types + names + struct.pack("<5I", 8, 4, 10, 10, 0)
        shared = struct.pack("<I", len(body)) + body
        prefix = struct.pack("<I", 1) + string("buff_displaycontent")
        shared_offset = len(prefix) + 4 + len(index[4:]) + 8 + len(table)
        index = prefix + struct.pack("<I", PHYSICAL_BASE + shared_offset) + index[4:]
    (directory / "table.bin").write_bytes(index + struct.pack("<2I", PHYSICAL_BASE + len(index) + 4, len(table)) + table + shared)

    capacity, section = 3, 2048
    buckets = 24 + capacity * 4
    offsets = section + 20
    payload = offsets + 4 * len(rows)
    pool = bytearray(payload)
    struct.pack_into("<6I", pool, 0, section, PHYSICAL_BASE, PHYSICAL_BASE + 24,
                     PHYSICAL_BASE + buckets, capacity, len(rows))
    struct.pack_into("<I", pool, 24, PHYSICAL_BASE + buckets)
    struct.pack_into("<I", pool, buckets, len(rows))
    for i, (_, value) in enumerate(rows):
        struct.pack_into("<QI", pool, buckets + 4 + i * 12, capacity * i, i)
        struct.pack_into("<I", pool, offsets + i * 4, PHYSICAL_BASE + len(pool))
        pool.extend(string(value))
    struct.pack_into("<5I", pool, section, len(pool) - section, PHYSICAL_BASE + section,
                     PHYSICAL_BASE + offsets, PHYSICAL_BASE + payload, len(rows))
    (directory / "pool.bin").write_bytes(pool)


class BuildModeTests(unittest.TestCase):
    def test_retained_table_and_pool_keep_every_byte_and_report_suppressed_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jp, cn = root / "jp", root / "cn"
            write_fixture(jp, "jp", [(1, "報酬"), (2, "4秒"), (3, "日服のみ")], shared_buff=True)
            write_fixture(cn, "chs", [(1, "奖励"), (2, "5秒")], shared_buff=True)
            normal = build(jp, cn, root / "normal", mode="relaxed")
            self.assertEqual(normal["shared_fields_changed"], {"buff_displaycontent": 1})
            self.assertEqual(normal["counts"]["translated"], 2)
            for mode, eligible in (("cautious", 1), ("relaxed", 2)):
                with self.subTest(mode=mode):
                    output, reasons, extras = root / mode, root / (mode + "-kept"), root / (mode + "-extra")
                    report = build(jp, cn, output, reasons, mode=mode, relaxed_path=extras, keep_original=True)
                    for name in ("table.bin", "pool.bin"):
                        self.assertEqual((output / name).read_bytes(), (jp / name).read_bytes())
                    self.assertEqual(report["counts"]["pack_retained"], eligible)
                    self.assertEqual(report["counts"].get("translated", 0), 0)
                    self.assertEqual(report["counts"]["jp_only"], 1)
                    self.assertEqual(report["shared_fields_changed"], {})
                    self.assertEqual(report["new_strings"], 0)
                    self.assertEqual(sum(report["relaxed_counts"].values()), 0)
                    self.assertEqual(extras.read_bytes(), b"")
                    rows = {r["id"]: r["reason"] for r in map(json.loads, reasons.read_text(encoding="utf-8").splitlines())}
                    self.assertEqual(rows, {"1": "pack_retained", "2": "pack_retained" if mode == "relaxed" else "number_mismatch",
                                            "3": "jp_only"})

    def test_modes_keep_protected_rows_and_record_only_actual_relaxations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jp = {1: "報酬", 2: "4秒", 3: "残り{0}回", 4: "価格160円", 5: "公式TikTok",
                  6: "実装対象外", 7: "確認する", 8: "空の翻訳", 9: ""}
            cn = {1: "奖励", 2: "5秒", 3: "剩余{1}次", 4: "价格6元", 5: "关注抖音",
                  6: "开发剧情", 8: "", 9: "未启用", 100: "查看"}
            write_fixture(root / "JP", "jp", jp.items())
            write_fixture(root / "CN", "chs", cn.items())
            for mode in ("cautious", "relaxed"):
                with self.subTest(mode=mode):
                    dest, retained, log = root / mode, root / (mode + "-kept"), root / (mode + "-applied")
                    pairs = {}
                    report = build(root / "JP", root / "CN", dest, retained, mode=mode,
                                   relaxed_path=log, table_translations=pairs)
                    table = (dest / "table.bin").read_bytes()
                    output = read_rows(table, read_index(table, "jp")["words"], IndexedPool((dest / "pool.bin").read_bytes()))
                    expected = dict(jp)
                    written = (1, 2, 3) if mode == "relaxed" else (1,)
                    expected.update({i: cn[i] for i in written})
                    self.assertEqual(output, expected)
                    self.assertEqual(report["counts"]["translated"], len(written))
                    self.assertEqual(report["relaxed_counts"], dict.fromkeys(("number_mismatch", "format_mismatch"),
                                                                            int(mode == "relaxed")))
                    overrides = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
                    self.assertEqual([(r["id"], r["reason"]) for r in overrides],
                                     [("2", "number_mismatch"), ("3", "format_mismatch")] if mode == "relaxed" else [])
                    kept = {int(r["id"]): r["reason"] for r in map(json.loads, retained.read_text(encoding="utf-8").splitlines())}
                    self.assertEqual({i: kept[i] for i in (4, 5, 6, 7, 8)}, {
                        4: "regional_price", 5: "regional_service", 6: "jp_not_implemented", 7: "jp_only", 8: "empty_cn"})
                    self.assertTrue(all(not pairs.get(jp[i]) for i in (4, 5, 6, 7, 8)))
