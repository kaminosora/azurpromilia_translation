from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from graphics_prefabs import build_prefabs, prefab_copy_sources, REVIEWED_COPIES, SUNSET_LOGO, SUNSET_SOURCE, verified_copy


class PrefabCopySourcesTest(unittest.TestCase):
    def test_cross_pack_images_must_be_identical_or_a_reviewed_three_way_match(self):
        known = REVIEWED_COPIES[SUNSET_LOGO, SUNSET_SOURCE]
        self.assertTrue(verified_copy(SUNSET_LOGO, SUNSET_SOURCE, *known))
        self.assertFalse(verified_copy(SUNSET_LOGO, SUNSET_SOURCE, *known[:2], "later_event"))
        self.assertFalse(verified_copy("Different UI", SUNSET_SOURCE, *known))
        self.assertTrue(verified_copy("future", "reviewed label", "same pixels", "same pixels", "CN pixels"))

    def test_discovers_new_numbered_titles_without_inferred_advertisements(self):
        image = "tex_achievement_text_98765.png"
        target = "Prefab/UI/NewPanel/" + image
        donor = "UI/Texture/Achievement/" + image
        banner = "tex_main_banner_101.png"
        catalog = {target, donor, "Prefab/UI/Event/" + banner, "UI/Texture/MainBanner/" + banner}
        self.assertEqual(prefab_copy_sources(catalog), {target: donor})
        catalog.add("UI/Texture/Other/" + image)
        self.assertEqual(prefab_copy_sources(catalog), {})

    def test_protected_pack_stops_the_entire_group_before_unpacking(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            jp, cn = root / "jp", root / "cn"
            physical = ".res/default_package/BundleFiles/protected.r"
            ref = {"path": str(jp / physical), "offset": 32, "slot": 20}
            other = {"path": str(jp / "other.r"), "offset": 32, "slot": 20}
            source = "Assets/ResourcesAssets/" + SUNSET_SOURCE
            def locate(data, prefix, layer, identity, *, catalog=None, suffixes=None):
                if catalog is not None:
                    catalog.update((SUNSET_LOGO, SUNSET_SOURCE))
                    return {SUNSET_LOGO: ref, SUNSET_SOURCE: other, "paired": other}
                return {source: {"path": str(cn / "source.r")}}
            report = {}
            with patch("graphics_prefabs.artwork_groups", return_value=[{SUNSET_LOGO: source, "paired": source}]), \
                 patch("graphics_prefabs._locate", side_effect=locate), \
                 patch("graphics_prefabs.unpacked") as unpack:
                self.assertEqual(build_prefabs(jp, cn, root / "stage", report, retained_packs={physical: "保留"}), [])
                unpack.assert_not_called()
            self.assertEqual(len(report["groups"]), 2)
            self.assertTrue(all(physical in row["reason"] for row in report["groups"]))
