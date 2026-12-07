from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

from graphics_reviewed import BANNER_CONTENT_PAIRS, BANNER_PAIRS, banner_content_pair
from graphics_textures import JP_ROOT, build_textures


class BannerContentTests(unittest.TestCase):
    def test_pair_binds_pixels_geometry_and_texture_settings_on_both_clients(self):
        with tempfile.TemporaryDirectory() as temp:
            def parts(name):
                stream = Path(temp) / name
                stream.write_bytes(name.encode())
                return {"data": b"obj-header-mesh", "mesh": 11, "sprite": (213, 0, 0, 15),
                        "geometry": b"rect", "texture": b"settings", "stream": stream}

            jp, cn = parts("jp"), parts("cn")
            expected = banner_content_pair(jp, cn)
            self.assertNotEqual(expected, banner_content_pair(cn, jp))
            # A serialized file can move the same Sprite object without changing its rendering.
            moved = dict(jp, data=b"----" + jp["data"], mesh=15, sprite=(213, 0, 4, 15))
            self.assertEqual(expected, banner_content_pair(moved, cn))
            for original, other in ((jp, cn), (cn, jp)):
                old = banner_content_pair(original, other)
                for field in ("texture", "geometry", "data"):
                    with self.subTest(side=original["stream"].name, field=field):
                        new = dict(original)
                        new[field] = original[field][:-1] + b"X"
                        self.assertNotEqual(old, banner_content_pair(new, other))
                content = original["stream"].read_bytes()
                original["stream"].write_bytes(content[:-1] + b"X")
                self.assertNotEqual(old, banner_content_pair(original, other))
                original["stream"].write_bytes(content)

    def test_content_approvals_only_cover_previously_reviewed_banner_paths(self):
        self.assertEqual(set(BANNER_CONTENT_PAIRS), set(BANNER_PAIRS))
        for pairs in BANNER_CONTENT_PAIRS.values():
            self.assertEqual(len(pairs), len(set(pairs)))
            for value in pairs:
                self.assertEqual(len(bytes.fromhex(value)), 32)

    def test_conflicting_or_missing_donor_leaves_shared_jp_segment_untouched(self):
        key = "UI/Texture/MainBanner/tex_main_banner_101.png"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            jp, cn, stage = (root / "jp/data", root / "cn/data", root / "stage/files")
            def item(folder, name, raw):
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / name
                path.write_bytes(raw)
                crc = zlib.crc32(raw)
                return {"path": str(path), "offset": 0, "slot": len(raw),
                        "size": len(raw), "crc": crc, "slot_crc": crc}

            target = item(jp, "one.r", b"original")
            active = item(cn, "active.r", b"event 1")
            builtin = item(cn, "builtin.r", b"event 2")
            for sources in ((active, builtin), (None, builtin), (active, None)):
                def locate(data, prefix, layer, resolver, *, suffixes=None, catalog=None):
                    if prefix == JP_ROOT:
                        catalog.add(key)
                        return {key: target}
                    if prefix == "Assets/ResourcesAssets/":
                        entry = sources[0 if layer == "active" else 1]
                        return {key: entry} if entry else {}
                    return {}
                report = {}
                with patch("graphics_textures._locate", side_effect=locate), \
                        patch("graphics_textures._unpack") as unpack:
                    self.assertEqual(build_textures(jp, cn, stage, report=report), [])
                unpack.assert_not_called()
                self.assertTrue(all(v["status"] == "skipped" for v in report["images"][0]["layers"].values()))
                self.assertFalse((stage / "one.r").exists())
