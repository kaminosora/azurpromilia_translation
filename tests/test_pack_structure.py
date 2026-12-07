import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
import zlib

from pack_structure import _check_shared, _object_comparison, _readable_candidate, _scan_segments
from static_ui import _fs_header


def serialized(text, *, tree=True, obj_id=42, class_id=28):
    meta = bytearray(b"2022.3.62f3\0" + struct.pack("<IBI", 19, tree, 1))
    meta.extend(struct.pack("<iBh", class_id, 0, -1) + bytes(16))
    if tree:
        meta.extend(struct.pack("<II", 1, 0) + bytes(32) + struct.pack("<I", 0))
    meta.extend(struct.pack("<I", 1))
    meta.extend(bytes(-len(meta) % 4))
    meta.extend(struct.pack("<qQIi", obj_id, 0, len(text), 0))
    base = (48 + len(meta) + 15) & ~15
    header = bytes(8) + struct.pack(">I", 22) + bytes(8) + struct.pack(">IQQQ", len(meta), base + len(text), base, 0)
    return (header + meta).ljust(base, b"\0") + text


def bundle(folder, payload):
    (folder / "0.node").write_bytes(payload)
    prefix = b"UnityFS\0" + struct.pack(">I", 8) + b"5.x.x\0" + b"2022.3.62f3\0"
    nodes = [{"name": "CAB-test", "index": 0, "flags": 4}]
    return _fs_header(prefix, nodes, folder, [{"u": len(payload), "c": len(payload), "f": 0}], payload)


class PackStructureTests(unittest.TestCase):
    def test_shared_physical_pack_checks_changed_ranges_in_both_manifest_layers(self):
        baseline = b"abcde"

        def catalog(spans):
            return {"size": len(baseline), "crc": zlib.crc32(baseline),
                    "segments": [{"offset": o, "size": n, "crc": zlib.crc32(baseline[o:o+n])}
                                 for o, n in spans]}

        primary = catalog([(0, 2), (2, 3)])
        result = {"errors": [], "changed_segments": [{"offset": 0, "size": 2}]}
        _check_shared("shared.r", baseline, primary, catalog([(0, 2), (2, 1), (3, 2)]), result)
        self.assertFalse(result["errors"])
        _check_shared("shared.r", baseline, primary, catalog([(0, 5)]), result)
        self.assertIn("边界", result["errors"][0])
        drifted = catalog([(0, 2), (2, 3)])
        drifted["segments"][1]["crc"] += 1
        with self.assertRaisesRegex(ValueError, "另一层官方清单"):
            _check_shared("shared.r", baseline, primary, drifted, result)

    def test_type_trees_and_references_survive_legal_object_edits(self):
        original = serialized(b"JP")
        self.assertEqual(_object_comparison(original, serialized(b"longer CN")), (1, 1))
        for candidate in (serialized(b"JP", tree=False), serialized(b"JP", obj_id=314),
                          original.replace(b"2022.3.62f3", b"2022.3.62f4")):
            with self.assertRaises(ValueError):
                _object_comparison(original, candidate)
        with self.assertRaises(ValueError):
            _object_comparison(serialized(b"JP", class_id=142), serialized(b"CN", class_id=142))

    def test_container_authenticates_lengths_tail_and_node_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            payload = serialized(b"JP")
            raw = bundle(folder, payload)
            self.assertEqual(_readable_candidate(raw + bytes(10), raw), (raw, hashlib.md5(payload).hexdigest()))
            for broken in (raw + b"x", raw[:-1], raw.replace(b"5.x.x", b"6.x.x"), raw[:20]):
                with self.subTest(size=len(broken)), self.assertRaises(ValueError):
                    _readable_candidate(broken, raw)

    def test_direct_compare_ignores_unchanged_unknown_neighbors_and_checks_all_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            first = bundle(folder, serialized(b"JP"))
            new = bundle(folder, serialized(b"CN"))
            last = b"opaque future resource"
            gap = b"gap"
            baseline = first + gap + last
            catalog = {"size": len(baseline), "crc": zlib.crc32(baseline),
                       "segments": [{"offset": 0, "size": len(first), "crc": zlib.crc32(first)},
                                    {"offset": len(first + gap), "size": len(last), "crc": zlib.crc32(last)}]}
            def audit(data, expected):
                result = {"unchanged_segments": 0, "changed_segments": [], "errors": []}
                _scan_segments("case.r", baseline, data, catalog, expected, result, folder, [])
                return result
            allowed = {(0, len(first))}
            result = audit(new + gap + last, allowed)
            self.assertEqual((result["errors"], result["unchanged_segments"]), ([], 1))
            self.assertTrue(audit(new + b"bad" + last, allowed)["errors"])
            self.assertTrue(audit(new + gap + last[:-1] + b"!", allowed)["errors"])
            self.assertTrue(audit(new + gap + last, set())["errors"])
            catalog["crc"] += 1
            with self.assertRaisesRegex(ValueError, "官方清单"):
                audit(new + gap + last, allowed)
