import json
from pathlib import Path
import struct
import tempfile
import unittest

import gametables


def u32(value):
    return struct.pack("<I", value)


def named(value):
    encoded = value.encode()
    return u32(len(encoded)) + encoded


def language_table(locale, rows):
    index = u32(0) + u32(1) + named(locale) + u32(1) + named("dialogue")
    header = b"LRGB1001" + struct.pack(">6I", 2, len(rows) + 3, 0, 0, 0, 0)
    records = b"".join(struct.pack("<qI", *row) for row in rows)
    table = header + struct.pack("<III", 0, 12, 0) + records
    return index + u32(4120 + len(index) + 4) + u32(len(table)) + table


def string_pool(strings):
    payload = bytearray()
    offsets = bytearray()
    strings_at = 24 + 4 * len(strings)
    for text in strings:
        offsets.extend(u32(4120 + strings_at + len(payload)))
        if text is None:
            payload.extend(struct.pack("<i", -1))
        else:
            encoded = text.encode()
            payload.extend(u32(len(encoded)) + encoded)
    size = strings_at + len(payload) - 4
    return struct.pack("<6I", 4, size, 4124, 4144, 4120 + strings_at, len(strings)) + offsets + payload


class GameTableTests(unittest.TestCase):
    def test_local_ids_survive_pool_reordering_and_failed_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jp_table, jp_pool, cn_table, cn_pool = [root / name for name in ("jt", "js", "ct", "cs")]
            output = root / "dictionary.jsonl"
            long_id = 2**56 + 3
            jp_rows = [(1, 0), (2, 1), (3, 2), (long_id, 3)]
            cn_rows = [(1, 2), (2, 1), (5, 0), (long_id, 3)]
            jp_table.write_bytes(language_table("jp", jp_rows))
            cn_table.write_bytes(language_table("chs", cn_rows))
            jp_pool.write_bytes(string_pool(["開く", "A", "x", "y"]))
            cn_pool.write_bytes(string_pool(["z", "A", "打开", None]))
            args = (jp_table, jp_pool, cn_table, cn_pool, output)
            counts = gametables.export(*args)
            self.assertEqual((counts["jp_rows"], counts["cn_rows"], counts["common_ids"]), (4, 4, 3))
            original = output.read_bytes()
            records = [json.loads(line) for line in original.splitlines()]
            self.assertEqual([r["status"] for r in records], ["matched", "identical", "missing_id", "empty_target"])
            self.assertEqual((records[0]["chs"], records[-1]["id"]), ("打开", str(long_id)))

            for invalid in (jp_table.read_bytes()[:-1], language_table("jp", [(1, 0), (1, 2)]),
                            language_table("jp", [(1, 88)]), struct.pack("<II", 1, 4112)):
                with self.subTest(header=invalid[:8]):
                    jp_table.write_bytes(invalid)
                    with self.assertRaises(gametables.FormatError):
                        gametables.export(*args)
                    self.assertEqual(output.read_bytes(), original)
