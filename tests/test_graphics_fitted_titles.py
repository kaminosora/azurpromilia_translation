import struct
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from graphics_fitted_titles import MAILBOX, MAILBOX_PAIR, fit_mailbox_pixels
from graphics_textures import _verify_sprite_metadata
from startup import serialized_objects


def native_objects(trailing=bytes(13)):
    types = (28, 142, 213)
    metadata = bytearray(b"2022.3.62f3\0" + struct.pack("<i?I", 19, True, len(types)))
    for kind in types:
        metadata.extend(struct.pack("<iBh", kind, 0, -1) + bytes(16))
        metadata.extend(struct.pack("<II", 1, 4) + bytes(32) + b"foo\0" + struct.pack("<I", 0))
    metadata.extend(struct.pack("<I", len(types)))
    metadata.extend(bytes(-len(metadata) % 4))
    body = b"texture!" + b"bundle!!" + b"sprite!!"
    for index in range(len(types)):
        metadata.extend(struct.pack("<qQIi", 100 + index, 8 * index, 8, index))
    metadata.extend(trailing)
    base = (48 + len(metadata) + 15) & ~15
    header = bytearray(48)
    struct.pack_into(">I", header, 8, 22)
    struct.pack_into(">IQQ", header, 20, len(metadata), base + len(body), base)
    return bytes(header + metadata).ljust(base, b"\0") + body


class FittedTitlesTest(unittest.TestCase):
    def test_serialized_metadata_keeps_version_platform_trees_and_object_ids(self):
        original = native_objects()
        base, records = serialized_objects(original)
        sprite = next(row for row in records if row[0] == 213)
        target = {"data": original, "base": base, "sprite": sprite}
        for field in (48, original.index(0, 48) + 1, original.index(0, 48) + 5, 100, records[0][1], sprite[1] + 20):
            changed = bytearray(original)
            changed[field] ^= 1
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "类型树"):
                _verify_sprite_metadata(target, changed)
        allowed = bytearray(original)
        for field in (24, sprite[1] + 8, sprite[1] + 16, base):
            allowed[field] ^= 1
        _verify_sprite_metadata(target, allowed)

    def test_mailbox_rounding_preserves_rgb_and_alpha_coverage_masks(self):
        pixels = bytes(value for a in range(256) for value in (a, 5, 219, a))
        dimensions = {"format": 4, "dimensions": (256, 1)}
        with patch("graphics_fitted_titles.digest", side_effect=MAILBOX_PAIR):
            compact, error = fit_mailbox_pixels(MAILBOX, Path("jp"), Path("cn"), dimensions, pixels)
        self.assertEqual(error, 1)
        for channel in range(3):
            self.assertEqual(compact[channel::4], pixels[channel::4])
        for a, b in zip(pixels[3::4], compact[3::4]):
            self.assertLessEqual(abs(a - b), 1)
            self.assertEqual((a == 0, a == 255), (b == 0, b == 255))

    def test_unreviewed_sprite_pair_or_layout_is_left_alone(self):
        values = {"format": 4, "dimensions": (2, 2)}
        pixels = bytes(16)
        with tempfile.TemporaryDirectory() as tmp:
            segment = Path(tmp) / "segment"
            segment.write_bytes(b"changed artwork")
            for name, parts, data in ((MAILBOX, values, pixels), ("other", values, pixels),
                                      (MAILBOX, dict(values, format=12), pixels), (MAILBOX, values, b"short")):
                self.assertIsNone(fit_mailbox_pixels(name, segment, segment, parts, data))


if __name__ == "__main__":
    unittest.main()
