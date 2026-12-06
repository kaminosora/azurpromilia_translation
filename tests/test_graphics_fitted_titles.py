import struct
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from graphics_fitted_titles import (MAILBOX, MAILBOX_PAIR, MAINSTORY, MAINSTORY_PAIR,
                                   fit_mailbox_pixels, fit_mainstory_pixels)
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
    def mainstory_sample(self):
        width, height = 516, 268
        columns, rows = width // 4, height // 4
        red = struct.pack("<HHI", 0xf800, 0xf800, 0)
        transparent_red = bytes(8) + red
        pixels = bytearray(transparent_red * (columns * rows))
        centre = (rows // 2 * columns + columns // 2) * 16
        # A single pixel with alpha 1 must protect its block and all seven rings.
        pixels[centre:centre+8] = b"\x00\x01\x01" + bytes(5)
        texture = bytearray(108)
        struct.pack_into("<6I", texture, 8, width, height, len(pixels), 0, 12, 1)
        struct.pack_into("<iifiii", texture, 56, 1, 0, 0.0, 1, 1, 1)
        struct.pack_into("<QI", texture, 96, 0, len(pixels))
        return {"format":12, "dimensions":(width,height), "texture":bytes(texture)}, bytes(pixels)

    def test_mainstory_only_changes_hidden_rgb_outside_seven_rings(self):
        parts, pixels = self.mainstory_sample()
        with patch("graphics_fitted_titles.digest", side_effect=MAINSTORY_PAIR):
            compact, hidden_pixels = fit_mainstory_pixels(MAINSTORY, Path("jp"), Path("cn"), parts, pixels)
        width, height = parts["dimensions"]
        columns, rows = width // 4, height // 4
        for y in range(rows):
            for x in range(columns):
                start = 16 * (y * columns + x)
                kept = max(abs(y - rows//2), abs(x - columns//2)) <= 7
                original = pixels[start:start+16]
                self.assertEqual(compact[start:start+16], original if kept else bytes(16))
        self.assertEqual(hidden_pixels, width * height - 15 * 15 * 16)

    def test_mainstory_requires_reviewed_layout_and_both_segments(self):
        parts, pixels = self.mainstory_sample()
        for offset in (8, 24, 28, 56, 68, 96, 104):
            changed = bytearray(parts["texture"])
            changed[offset] ^= 1
            with self.subTest(offset=offset), patch("graphics_fitted_titles.digest", side_effect=MAINSTORY_PAIR):
                self.assertIsNone(fit_mainstory_pixels(MAINSTORY, Path("jp"), Path("cn"),
                                                       dict(parts, texture=bytes(changed)), pixels))
        with patch("graphics_fitted_titles.digest", side_effect=MAINSTORY_PAIR[::-1]):
            self.assertIsNone(fit_mainstory_pixels(MAINSTORY, Path("jp"), Path("cn"), parts, pixels))
        self.assertIsNone(fit_mainstory_pixels("other", Path("jp"), Path("cn"), parts, pixels))
        self.assertIsNone(fit_mainstory_pixels(MAINSTORY, Path("jp"), Path("cn"), parts, pixels[:-1]))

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
