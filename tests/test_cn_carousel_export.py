import unittest
from types import SimpleNamespace

from cn_pack_catalog import catalog_texture_names


class CarouselExportTests(unittest.TestCase):
    def test_new_slots_from_both_namespaces_and_configuration_are_export_sources(self):
        common = "UI/Texture/MainBanner/Spring/tex_main_banner_90123.png"
        chs = "UI/Texture/MainBanner/tex_main_banner_gacha_70123.png"
        outside = "UI/Texture/FutureEvent/new_carousel_art.png"
        values = [None, "Assets/ResourcesAssets/" + common, "Assets/ResourcesLang/chs/" + chs,
                  "Assets/ResourcesLang/jp/UI/Texture/MainBanner/only_jp.png",
                  "Assets/ResourcesAssets/UI/Texture/IllustrationBook/book_banner.png"]
        pool = SimpleNamespace(count=len(values), text=values.__getitem__)
        self.assertEqual(catalog_texture_names(pool, [outside]), {common, chs, outside})
