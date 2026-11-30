import unittest

from gameplay import STORY, classify
from reviewed_equivalents import comparison_pair


def accepted(table, jp, cn):
    story = table in STORY
    initial = classify(jp, cn, story)
    projection = comparison_pair(table, jp, cn, initial)
    return bool(projection and classify(*projection, story) in {"translated", "identical"})


class ReviewedEquivalentsTest(unittest.TestCase):
    def test_paired_visible_counts(self):
        self.assertTrue(accepted("explore", "1日あたり2個", "每日2个"))
        self.assertTrue(accepted("skill_level", "1属性8.00%", "单属性8%"))
        self.assertTrue(accepted("home_talent", "5%の確率で2倍になる。", "5%概率翻倍。"))
        self.assertTrue(accepted("skill_level", "1回につき8.0%", "每次8%"))
        self.assertTrue(accepted("skill_entry", "1スタックにつき2.50%", "每层2.5%"))
        self.assertTrue(accepted("skill_level", "6本。1本につき8.0%", "6道。每道8%"))
        self.assertTrue(accepted("skill_level", "3枚。1枚につき2", "3支。每支2"))
        self.assertTrue(accepted("skill_level", "4つ。1つにつき1回につき3", "4股。每股每次3"))
        self.assertFalse(accepted("skill_level", "6本。1本につき8.0%", "5道。每道8%"))
        self.assertFalse(accepted("skill_level", "6本。2本につき8.0%", "6道。每道8%"))

    def test_changed_counts_units_or_signs(self):
        for jp, cn in (
            ("1日あたり4個", "每天5个"), ("11日あたり2個", "每天2个"),
            ("1日の購入は05:00", "每日04:00购买"), ("1属性8.1%", "单属性8%"),
            ("1属性+8%", "单属性-8%"), ("1属性8.0%", "单属性8"),
            ("1属性 Ver. 1.0", "单属性 Ver. 1"), ("1属性8|2属性4", "单属性4|2属性8"),
            ("1属性8|1属性8", "单属性8"), ("1属性{count}", "单属性{other}"),
            ("1属性10円", "单属性10元"),
        ):
            with self.subTest(jp=jp, cn=cn):
                self.assertFalse(accepted("skill_level", jp, cn))
        self.assertFalse(accepted("home_talent", "5%の確率で2倍になる。", "5%概率不会翻倍。"))
        self.assertFalse(accepted("home_talent", "2倍になることはない。", "产量翻倍。"))

    def test_action_binding_order(self):
        jp = "<actionkeyhold>Input/Door</actionkeyhold><color=#FFFFFF>長押し</color>"
        cn = "<color=#FFFFFF>长按</color><actionkeyhold>Input/Door</actionkeyhold>"
        self.assertTrue(accepted("pc_button_hint", jp, cn))
        self.assertFalse(accepted("pc_button_hint", jp, cn.replace("Input/Door", "Input/Dog")))
        self.assertFalse(accepted("pc_button_hint", jp, cn.replace("FFFFFF", "AAAAAA")))
        self.assertFalse(accepted("pc_button_hint", jp, cn.replace("长按", "{input}长按")))
        self.assertFalse(accepted("pc_button_hint", jp, cn.replace("长按", "<b>长按</b>")))
        self.assertFalse(accepted("unrelated", jp, cn))

    def test_readings_keep_displayed_variables(self):
        jp = "<ruby=ほし>星</ruby>{item}"
        self.assertTrue(accepted("char_voice_words_system", jp, "星{item}"))
        self.assertFalse(accepted("char_voice_words_system", jp, "星{other}"))
        self.assertFalse(accepted("char_voice_words_system", jp, "<ruby=x>星{item}"))
        self.assertFalse(accepted("unrelated", jp, "星{item}"))
