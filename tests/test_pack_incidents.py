import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

import pack_incidents as logs


class PackIncidentsTests(unittest.TestCase):
    name = ".res/default_package/BundleFiles/future_art.r"
    bad = bytes.fromhex("425ab9e9e0aa2213b4c3e192")
    collision = bytes.fromhex("be55214eb39dda0761897cc1")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.jp = root / "JP/Game_Data"
        self.orig = self.jp / self.name
        self.orig.parent.mkdir(parents=True)
        self.orig.write_bytes(b"official")
        self.stage = root / "stage"
        self.stage.write_bytes(self.bad)
        self.folder = self.jp.parent / "PersistentDataPath/Log"
        self.folder.mkdir(parents=True)
        self.log = self.folder / "MJLog_2026_1207_2359_01.log"
        self.location = os.path.normcase(str(self.jp))
        key = hashlib.sha256(self.location.encode()).hexdigest()[:24]
        self.state = root / "state" / key / "native"
        self.state.mkdir(parents=True)
        self.actual = zlib.crc32(self.bad)
        self.expected = zlib.crc32(b"official")
        self.crc = f"[00:00:03.125][1][Error]File CRC Error: {self.orig.as_posix()},crc: {self.actual},fileCRC:{self.expected}"
        self.delete = "[00:00:03.128][1][Error]Find corrupted asset bundle file and delete : future_art.r"

    def write(self, *lines):
        self.log.write_text("\n".join(lines), encoding="utf-8")

    def test_requires_correlated_error_and_deletion_in_this_installation(self):
        cross = self.crc.replace(self.jp.as_posix(), "D:/elsewhere/Game_Data")
        ambiguous = self.crc.replace("default_package", "static_package")
        for lines in ((self.crc,), (self.delete,), (cross, self.delete), (self.delete, self.crc),
                      (self.crc, cross, self.delete), (self.crc, ambiguous, self.delete),
                      (self.crc, self.delete.replace("[1]", "[2]")),
                      (self.crc, self.delete.replace("00:00:03", "00:03:03")),
                      (self.crc.replace("future_art.r,", "future_art.r.part,"), self.delete),
                      (self.crc, self.delete.replace("future_art.r", "different.r")),
                      (self.crc, "[00:00:03.128][1][Error]IOException: .r.part was in use"),
                      (self.crc, self.delete.replace("[Error]", "[Error]-[[nested]]-load error -->"))):
            with self.subTest(lines=lines):
                self.write(*lines)
                self.assertEqual(logs.read_incidents(self.jp), [])
        self.write(self.crc, "(unrelated stack frame)", self.delete)
        rows = logs.read_incidents(self.jp)
        self.assertEqual(rows, [{"path": self.name, "original_crc32": self.expected, "rejected_crc32": self.actual}])
        self.assertIn(self.name, logs.retained_originals(self.jp, rows))
        self.assertTrue(logs.rejected_candidate(self.name, self.orig, self.stage, rows))
        self.stage.write_bytes(b"corrected art")
        self.assertIsNone(logs.rejected_candidate(self.name, self.orig, self.stage, rows))
        self.stage.write_bytes(self.bad)
        self.orig.write_bytes(b"new official pack with reused path")
        self.assertEqual(logs.retained_originals(self.jp, rows), {})
        self.assertIsNone(logs.rejected_candidate(self.name, self.orig, self.stage, rows))
        self.assertIsNone(logs.rejected_candidate("unrelated", self.orig, self.stage, rows))

    def test_persistence_and_fingerprint_do_not_depend_on_timestamps(self):
        self.write(self.crc, self.delete)
        first = logs.read_incidents(self.jp, self.state)
        self.write("new session detail", self.crc.replace(".125", ".127"), self.delete)
        self.assertEqual(logs.read_incidents(self.jp, self.state), first)
        self.log.unlink()
        self.assertEqual(logs.read_incidents(self.jp, self.state), first)
        self.assertEqual(logs.read_incidents(self.jp), [])
        with self.assertRaises(ValueError):
            logs.read_incidents(self.jp, self.jp.parent / "install/state")
        with self.assertRaises(ValueError):
            logs.read_incidents(self.jp, self.state.parent.parent / "another" / "native")

    def test_conservative_resolves_log_casing_before_matching_original_or_installed_backup(self):
        for target in (self.orig, self.jp / "StreamingAssets/.res/static_package/OtherArt.r"):
            with self.subTest(target=target):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"official")
                actual = target.relative_to(self.jp).as_posix()
                self.write(self.crc.replace(self.orig.as_posix(), self.jp.as_posix() + "/" + actual.swapcase()),
                           self.delete.replace("future_art.r", target.name.upper()))
                rows = logs.read_incidents(self.jp)
                self.assertEqual(len(rows), 1)
                self.assertEqual(set(logs.retained_originals(self.jp, rows)), {actual})
                self.assertTrue(logs.rejected_candidate(actual, target, self.stage, rows))

                backup = self.stage.with_name("backup")
                backup.write_bytes(target.read_bytes())
                target.write_bytes(self.bad)
                seen = []
                def source(path):
                    seen.append(path.relative_to(self.jp).as_posix())
                    return backup
                self.assertEqual(set(logs.retained_originals(self.jp, rows, original_path=source)), {actual})
                self.assertEqual(seen, [actual])
                self.assertFalse(logs.retained_originals(self.jp, rows))

    def test_receipt_links_known_output_without_blocking_different_sha_at_same_crc(self):
        self.write(self.crc, self.delete)
        weak = logs.read_incidents(self.jp, self.state)
        row = {"path": self.name, "original_sha256": hashlib.sha256(b"official").hexdigest(),
               "patched_sha256": hashlib.sha256(self.bad).hexdigest()}
        checks = logs.receipt_checksums([row], lambda key: self.jp / key, lambda key: self.stage)
        self.assertEqual(checks, {self.name: [self.expected, self.actual]})
        receipt = {"installation": self.location, "phase": "installed", "applied_at": 2000000000,
                   "entries": [row], "pack_checksums": checks}
        file = self.state / "receipt.json"
        def save():
            file.write_text(json.dumps(receipt), encoding="utf-8")
        save()
        self.assertEqual(logs.read_incidents(self.jp, self.state), weak)
        receipt["applied_at"] = 1
        save()
        strong = logs.read_incidents(self.jp, self.state)
        self.assertEqual(len(strong), 1)
        self.assertEqual(strong[0]["rejected_sha256"], row["patched_sha256"])
        file.unlink()
        self.assertEqual(logs.read_incidents(self.jp, self.state), strong)
        self.assertIn("SHA-256", logs.rejected_candidate(self.name, self.orig, self.stage, strong))
        self.stage.write_bytes(self.collision)
        self.assertEqual(zlib.crc32(self.collision), self.actual)
        self.assertIsNone(logs.rejected_candidate(self.name, self.orig, self.stage, strong))
        self.log.unlink()
        self.assertEqual(logs.read_incidents(self.jp, self.state), strong)

    def test_bounded_tail_doesnt_convert_a_partial_line_into_evidence(self):
        self.write("x" * 540 + self.crc, self.delete)
        with patch.object(logs, "_LOG_BYTES", len(self.crc.encode()) + len(self.delete.encode()) + 2):
            self.assertEqual(logs.read_incidents(self.jp), [])

    def test_history_is_integrity_checked_before_installing(self):
        self.write(self.crc, self.delete)
        logs.read_incidents(self.jp, self.state)
        record, = (self.state / "pack-incidents").glob("*.json")
        record.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "校验"):
            logs.read_incidents(self.jp, self.state)
