from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from banner_artwork import is_main_banner, ui_picture_key, verify_event_title
from graphics_textures import JP_ROOT, PUBLIC_TEXTURES, _banner_pair, build_textures


def sample_background():
    from PIL import Image, ImageDraw
    w,h = 640,128
    im = Image.new("RGBA", (w,h))
    im.putdata([((x*2+y*3)%256,(x*3+y*4)%256,(x+y*7)%256,255)
                for y in range(h) for x in range(w)])
    ImageDraw.Draw(im).rectangle((105,14,440,113), fill="white")
    return im


def parts(path, image):
    from PIL import Image
    path.write_bytes(image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes())
    return {"dimensions": list(image.size), "format": 4, "stream": path, "texture": b"native",
            "geometry": b"rect", "data": b"jp-mesh", "mesh": 3, "sprite": (213,0,0,7)}


def simple_titles(root):
    from PIL import ImageDraw
    rendered = []
    for i in range(2):
        im = sample_background()
        draw = ImageDraw.Draw(im)
        for n in range(4):
            x = 155+35*n
            draw.rectangle((x,50+i*2,x+5,84-i*3), fill="black")
            draw.rectangle((x+2,50+i*2,x+21,54+i*2), fill="black")
            draw.rectangle((x+2,72-i*3,x+17,76-i*3), fill="black")
        rendered.append(im)
    return rendered, [parts(root/f"{i}.bin",im) for i,im in enumerate(rendered)]


EVENT = {"same_event": True, "candidate_for_localization": True, "id": 9001,
         "jp_title":"蒼天の旅路", "cn_title":"星海奇旅"}


class CarouselArtworkTests(unittest.TestCase):
    def test_manifest_names_and_other_namespaces(self):
        for name in ("UI/Texture/MainBanner/2030/new_871.tga",
                     "Assets/ResourcesAssets/UI/Texture/MainBanner/next.webp"):
            self.assertTrue(is_main_banner(name))
        self.assertFalse(is_main_banner("Assets/Arts/UI/Icon/GameEventsBanner/decor.png"))
        self.assertFalse(is_main_banner("UI/Texture/MainBanner/../../x.png"))
        self.assertEqual(ui_picture_key("Assets/ResourcesLang/jp/UI/Texture/Season/new.png"),
                         "UI/Texture/Season/new.png")

    def test_unlisted_future_event_works_and_independent_badge_or_noncommercial_mismatch_fails(self):
        from PIL import ImageDraw
        key = "UI/Texture/MainBanner/new_event_9001.png"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            pictures, pair = simple_titles(folder)
            def recognize(images):
                return [[{"text": EVENT[field], "box": [0,0,im.width,im.height]}]
                        for field,im in zip(("jp_title", "cn_title"),images)]
            with patch("banner_artwork._ocr_images", side_effect=recognize):
                self.assertEqual(_banner_pair(key, EVENT, {}, {}, None, None, lambda: pair)[0], "event_title_ocr")
                for extra in ({"candidate_for_localization": False, "reason":"跳转商城"},
                              {"explicit_conflict":True, "reason":"活动不一致"}):
                    with self.assertRaises(ValueError):
                        _banner_pair(key, dict(EVENT, **extra), {}, {}, None, None, lambda: pair)
                mismatched = dict(pair[1], data=b"cn-grid")
                with self.assertRaisesRegex(ValueError, "网格"):
                    _banner_pair(key, EVENT, {}, {}, None, None, lambda: (pair[0],mismatched))
                for color in ("red", "black"):
                    bad = pictures[1].copy()
                    ImageDraw.Draw(bad).rectangle((180,64,182,66), fill=color)
                    bad_parts = parts(folder/"bad.bin",bad)
                    with self.assertRaisesRegex(ValueError, "颜色|小标记"):
                        verify_event_title(pair[0],bad_parts,EVENT)
            with self.assertRaisesRegex(ValueError, "两服的标题"):
                verify_event_title(*pair,EVENT,recognize=lambda ims: [[]])
            with self.assertRaisesRegex(ValueError, "完整文字"):
                verify_event_title(*pair,EVENT,recognize=lambda ims: [[],[]])

    def test_explicit_conflict_precedes_verified_content_and_identical_texture_needs_identical_mesh(self):
        key = "UI/Texture/MainBanner/tex_main_banner_101.png"
        with patch("graphics_textures.banner_is_current") as check:
            with self.assertRaisesRegex(ValueError, "本服限定"):
                _banner_pair(key, {"explicit_conflict":True,"reason":"本服限定"},None,None,None,None,None)
            check.assert_not_called()

    def test_public_carousel_discovery_external_event_picture_and_shared_authorizations(self):
        keys = ("UI/Texture/MainBanner/unknown-9001.png", "UI/Texture/NextSeason/camp.png")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            jp, cn, stage = (root / name / "Data" for name in ("jp", "cn", "stage"))
            jp.mkdir(parents=True)
            cn.mkdir(parents=True)
            def entry(folder, s):
                return {"path": str(folder / Path(s).name), "offset": 0, "slot": 10,
                        "size": 10, "crc": 123, "slot_crc": 123}
            def locate(data,prefix,layer,resolver,*,catalog=None,suffixes=None):
                if data == jp and prefix == PUBLIC_TEXTURES:
                    self.assertIn("NextSeason/camp.png",suffixes)
                    rows = {k[len("UI/Texture/"):]:entry(jp,k) for k in keys}
                    catalog.update(rows)
                    return rows
                if data == cn and prefix == "Assets/ResourcesLang/chs/":
                    return {k:entry(cn,k) for k in keys if k in suffixes}
                return {}
            bindings = {layer:{keys[1]:dict(EVENT),keys[0]:dict(EVENT)} for layer in ("active","builtin")}
            for k in keys:
                bindings["builtin"][k]["explicit_conflict"] = True
            report = {}
            with patch("graphics_textures._locate",side_effect=locate), patch("graphics_textures._unpack") as unpack:
                self.assertEqual(build_textures(jp,cn,stage,report=report,banner_bindings=bindings),[])
            unpack.assert_not_called()
            self.assertEqual({r["path"] for r in report["images"]},{"Assets/ResourcesAssets/"+k for k in keys})
            for row in report["images"]:
                for v in row["layers"].values():
                    self.assertEqual(v["carousel"]["decision"],"retained")
                    self.assertIn("不同层",v["reason"])


if __name__ == "__main__":
    unittest.main()
