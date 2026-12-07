import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import graphics_atlas_fit as atlas_fit
from graphics_atlas_fit import _compact_team_labels, _fitted, _quality

try:
    from PIL import Image
except ImportError:
    Image = None


class TexturePageTests(unittest.TestCase):
    def test_write_is_limited_to_one_complete_pixel_page(self):
        from graphics_atlases import TexturePage
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stream"
            path.write_bytes(b"abcd0123wxyz")
            target = TexturePage(path, 4, 4)
            self.assertEqual(target.read_bytes(), b"0123")
            with self.assertRaises(ValueError):
                target.write_bytes(b"too long")
            target.write_bytes(b"5678")
            self.assertEqual(path.read_bytes(), b"abcd5678wxyz")


class TeamAtlasEncodingTests(unittest.TestCase):
    def test_reviewed_pair_reconstructs_both_nodes_using_existing_single_block_reader(self):
        original = b"UnityFS\0" + struct.pack(">I", 8) + b"5.x.x\0" + b"2022.3.62f3\0"
        payloads = (b"atlas metadata" * 100, bytes(range(16)) * 1000)
        nodes = [{"index": i, "name": name, "length": len(value), "flags": flag}
                 for i, (name, flag, value) in enumerate(zip(("CAB-a", "CAB-a.resS"), (4, 0), payloads))]
        labels = atlas_fit.LABELS["MultipleTeam"]

        def read_plain_segment(data, folder):
            head = data.index(b"\0", data.index(b"\0", 12) + 1) + 1
            size, header_size, _, _ = struct.unpack_from(">QIII", data, head)
            meta = (head + 35) & ~15
            payload = data[(meta + header_size + 15) & ~15:]
            self.assertEqual(size, len(data))
            self.assertEqual(struct.unpack_from(">IIIH", data, meta + 16), (1, len(payload), len(payload), 0))
            self.assertEqual(payload, b"".join(payloads))
            for node, content in zip(nodes, payloads):
                (folder / f"{node['index']}.node").write_bytes(content)
            return nodes, folder / "0.node"

        with tempfile.TemporaryDirectory() as tmp:
            jp = Path(tmp) / "jp"
            cn = Path(tmp) / "cn"
            jp.mkdir()
            cn.mkdir()
            (jp / "segment").write_bytes(original)
            (cn / "segment").write_bytes(b"reviewed")
            for node, content in zip(nodes, payloads):
                (jp / f"{node['index']}.node").write_bytes(content)
            with patch.object(atlas_fit, "_MULTITEAM_JP_SEGMENTS", {hashlib.sha256(original).hexdigest()}), \
                    patch.object(atlas_fit, "_MULTITEAM_CN_SEGMENT", hashlib.sha256(b"reviewed").hexdigest()), \
                    patch.object(atlas_fit, "_unpack_segment", side_effect=read_plain_segment) as reader:
                self.assertIsNone(_compact_team_labels("MultipleTeam", labels, jp, nodes, cn, 1))
                self.assertIsNone(_compact_team_labels("other", labels, jp, nodes, cn, 1000))
                self.assertIsNone(_compact_team_labels("MultipleTeam", labels[:1], jp, nodes, cn, 1000))
                self.assertIsNotNone(_compact_team_labels("MultipleTeam", labels, jp, nodes, cn, 1000))
                (cn / "segment").write_bytes(b"new artwork")
                self.assertIsNone(_compact_team_labels("MultipleTeam", labels, jp, nodes, cn, 1000))
                reader.assert_called_once()


@unittest.skipUnless(Image, "需要 Pillow 执行图集缩放回归")
class AtlasFitTests(unittest.TestCase):
    def test_source_aspect_centers_in_the_original_slot(self):
        donor = Image.new("RGBA", (8, 4), (255, 255, 255, 255))
        fitted, factor = _fitted(donor, (4, 6))
        self.assertEqual(factor, 0.5)
        self.assertEqual(fitted.getchannel("A").getbbox(), (0, 2, 4, 4))
        self.assertEqual(_quality(fitted, fitted.copy()), (0, 0, 1))
        with self.assertRaises(ValueError):
            _fitted(donor, (2, 2))

    def test_quality_detects_lost_strokes_and_ignores_invisible_rgb(self):
        donor = Image.new("RGBA", (4, 4), (11, 42, 55, 0))
        rendered = Image.new("RGBA", donor.size)
        donor.putpixel((1, 1), (255, 255, 255, 255))
        self.assertEqual(_quality(donor, rendered)[2], 0)
        rendered.putpixel((1, 1), donor.getpixel((1, 1)))
        self.assertEqual(_quality(donor, rendered), (0, 0, 1))
