import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

import graphics_media as media


def chunk(tag, kind, payload, timestamp=0):
    padding = (-len(payload)) % 32
    head = bytearray(32)
    struct.pack_into(">4sI", head, 0, tag, 24 + len(payload) + padding)
    head[9] = 24
    struct.pack_into(">H", head, 10, padding)
    head[15] = kind
    struct.pack_into(">II", head, 16, timestamp, 3000)
    return head + payload + bytes(padding)


def movie(audio=False):
    strings = b"CRIUSF_DIR_STREAM\0filesize\0stmid\0"
    fields = b"\x54" + struct.pack(">I", strings.index(b"filesize")) + b"\x54" + struct.pack(">I", strings.index(b"stmid"))
    rows = 24 + len(fields)
    names = rows + 16
    body = struct.pack(">4I2HI", rows, names, names + len(strings), 0, 2, 8, 2) + fields
    body += struct.pack(">IIII", 0, 0, 3, int.from_bytes(b"@SFV", "big")) + strings
    directory = chunk(b"CRID", 1, b"@UTF" + struct.pack(">I", len(body)) + body)
    ivf = struct.pack("<4sHH4sHHIIII", b"DKIF", 0, 32, b"VP90", 32, 32, 30, 1, 2, 0)
    data = directory + chunk(b"@SFV", 0, ivf + struct.pack("<IQ", 4, 0) + b"abcd")
    data += chunk(b"@SFV", 0, struct.pack("<IQ", 4, 1) + b"efgh", 100)
    if audio:
        data += chunk(b"@SFA", 0, b"audio")
    data += chunk(b"@SFV", 2, b"#CONTENTS END   ===============\0")
    struct.pack_into(">I", data, 32 + 8 + rows, len(data))
    return bytes(data)


class StoryVideoTests(unittest.TestCase):
    def test_only_container_size_and_end_padding_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = Path(tmp) / "CN.usm", Path(tmp) / "JP.r"
            src.write_bytes(movie())
            data = src.read_bytes()
            crc = zlib.crc32(data)
            entry = {"size": len(data), "crc": crc, "segment_crc": crc, "name": "test.usm"}
            source = media._inspect_usm(src, entry)
            self.assertEqual(len(source[3]), 2)
            target_size = len(data) + 64
            self.assertEqual(media._fit_movie(src, dest, source, target_size), hashlib.sha256(dest.read_bytes()).hexdigest())
            self.assertEqual(dest.stat().st_size, target_size)
            self.assertEqual(media._inspect_usm(dest)[1:4], source[1:4])
            self.assertIsNone(media._fit_movie(src, dest, source, len(data) - 32))
            self.assertIsNone(media._fit_movie(src, dest, source, len(data) + 65536))
            src.write_bytes(movie(audio=True))
            self.assertIsNone(media._inspect_usm(src))
            with self.assertRaises(ValueError):
                media._inspect_usm(src, entry)
