import struct
import tempfile
import unittest
from pathlib import Path

from graphics_fitted_titles import TITLE_PAIRS, _without_type_trees, fit_title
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
    def test_native_type_descriptions_are_optional_and_all_objects_preserved(self):
        original = native_objects()
        compact = _without_type_trees(original)
        self.assertLess(len(compact), len(original))
        def contents(data):
            _, records = serialized_objects(data)
            return [(kind, data[record:record+24], data[start:start+size]) for kind, record, start, size in records]
        self.assertEqual(contents(compact), contents(original))

    def test_preserves_files_with_external_or_script_metadata(self):
        with self.assertRaises(ValueError):
            _without_type_trees(native_objects(bytes(12) + b"x"))

    def test_unknown_player_does_not_enable_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp)
            (game / "UnityPlayer.dll").write_bytes(b"unknown player")
            for suffix in TITLE_PAIRS:
                self.assertIsNone(fit_title(suffix, game / "Game_Data", game, game, [], game / "0.node", 1000))


if __name__ == "__main__":
    unittest.main()
