import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import banner_catalog_binding as binding


PIC = "UI/Texture/NextSeason/teaser_new.png"


def event():
    return {"banner": {"id": 801, "name": "987", "pic": PIC, "show": 1, "type": 2,
                       "param": "42", "timelimitId": 99},
            "title": "新活动", "event_title": "新活动",
            "destination": {"id": 42, "name": "123", "show": 1, "type": 7, "systemId": 42,
                            "timelimit": 43, "endShowType": 2, "currencyid": 0,
                            "ptShopId": 0, "ptCurrencyId": 0, "eventShareQR": ""}}


class BannerCatalogTests(unittest.TestCase):
    def test_new_slot_and_renamed_directory_match_without_manual_slot_list(self):
        jp, cn = event(), event()
        jp["title"] = jp["event_title"] = "新しいイベント"
        got = binding._compare(jp, cn)
        self.assertTrue(got["same_event"])
        self.assertTrue(got["candidate_for_localization"])
        self.assertEqual(got["jp_title"], jp["title"])
        self.assertFalse(got["explicit_conflict"])
        for path in (PIC, "UI/Texture/季节活动/第二期/teaser.JPG", "UI/Texture/Future/b.webp"):
            self.assertTrue(binding._relative_picture(path))
        for path in ("https://foo/ui.png", "UI/Texture/../ui.png", "UI/Texture/a//ui.png",
                     "UI/Texture/a.png?rev=2", "UI/Texture/..\\evil.png", "UI/Texture/a:ads.png",
                     "Assets/ResourcesLang/jp/" + PIC, "UI/Texture/Future/teaser.exe"):
            with self.subTest(path=path):
                self.assertFalse(binding._relative_picture(path))

    def test_unconfirmed_content_and_explicit_reassignment_are_distinct(self):
        jp, cn = event(), event()
        cn["event_title"] = "Another"
        self.assertFalse(binding._compare(jp, cn)["candidate_for_localization"])
        self.assertFalse(binding._compare(jp, cn)["explicit_conflict"])
        cn["banner"]["param"] = "43"
        self.assertTrue(binding._compare(jp, cn)["explicit_conflict"])
        cn = event()
        cn["destination"]["ptShopId"] = 20
        self.assertTrue(binding._compare(jp, cn)["explicit_conflict"])
        for changes in ({"endShowType": 1}, {"currencyid": 7}, {"eventShareQR": "qr.png"}):
            with self.subTest(changes=changes):
                cn = event()
                cn["destination"].update(changes)
                got = binding._compare(copy.deepcopy(cn), cn)
                self.assertTrue(got["same_event"])
                self.assertFalse(got["explicit_conflict"])
                self.assertFalse(got["candidate_for_localization"])
                self.assertFalse(got["title_pixels_only_candidate"])

    def test_unknown_and_web_routes_have_no_positive_content_evidence(self):
        for kind in (3, 4, 99):
            row = event()
            row["banner"].update(type=kind, param="https://external.invalid/path")
            row["destination"] = None
            result = binding._compare(row, row)
            self.assertFalse(result["candidate_for_localization"])
            self.assertFalse(result["explicit_conflict"])
            self.assertEqual(result["param"], "")

    def test_changed_release_channel_or_new_fields_override_a_reviewed_pair(self):
        for location, column, initial, changed in [
                ("banner", "channelId", 1, 2), ("banner", "startAt", "2026-12-08", "2026-12-09"),
                ("banner", "show", 1, 0), ("banner", "name", "987", "777"),
                ("destination", "priceTier", "tier_1", "tier_2"),
                ("destination", "channel", "shop_a", "shop_b")]:
            with self.subTest(location=location, field=column):
                jp, cn = event(), event()
                jp[location][column], cn[location][column] = initial, changed
                row = binding._compare(jp, cn)
                self.assertTrue(row["explicit_conflict"])
                self.assertFalse(row["candidate_for_localization"])
                self.assertFalse(row["title_pixels_only_candidate"])
                self.assertIn(column, row["different_fields"])
        jp, cn = event(), event()
        jp["banner"]["introducedInOneRegion"] = 0
        self.assertTrue(binding._compare(jp, cn)["explicit_conflict"])

    def test_missing_destination_requires_both_tables_to_be_readable(self):
        jp, cn = event(), event()
        jp["destination_table_verified"] = cn["destination_table_verified"] = True
        cn["destination"] = None
        self.assertTrue(binding._compare(jp, cn)["explicit_conflict"])
        cn["destination_table_verified"] = False
        self.assertFalse(binding._compare(jp, cn)["explicit_conflict"])
        self.assertFalse(binding._compare(jp, cn)["candidate_for_localization"])

    def test_absence_requires_two_verified_same_layer_catalogs_to_prove_conflict(self):
        for side, layer, expected in (({}, "active", True), ({}, None, False), ({}, "builtin", False)):
            with self.subTest(layer=layer):
                with patch.object(binding, "_catalog", side_effect=[("active", {PIC: event()}), (layer, side)]):
                    row = binding.read_banner_bindings("jp", "cn")[PIC]
                self.assertFalse(row["candidate_for_localization"])
                self.assertEqual(row["explicit_conflict"], expected)
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(binding.banner_picture_paths(Path(folder)))
            self.assertFalse(binding.read_banner_bindings(Path(folder), None))
