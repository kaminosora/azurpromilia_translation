import unittest

from graphics_atlas_fit import _fitted, _quality

try:
    from PIL import Image
except ImportError:
    Image = None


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
