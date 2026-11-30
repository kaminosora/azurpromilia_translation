"""Regression cases for cross-region language matching."""

import unittest

from gameplay import classify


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
