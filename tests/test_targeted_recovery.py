import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

from native_install import NativeInstallation
import targeted_recovery as recovery
from translate import crc64xz
from version_preflight import PACKAGES


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def field(text):
    raw = text.encode("ascii")
    return len(raw).to_bytes(2, "little") + raw


class TargetedRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.jp = root / "JP" / "AzurPromiliaJP_Data"
        self.package = "raw_base_package"
        folder = f".res/{self.package}/BundleFiles/"
        self.names = ["resources.assets", folder + "kept.r", folder + "retired.r", folder + "changed.r",
                      folder + "downloaded.r", folder + "missing.r"]
        self.original = {n: ("old " + n).encode() for n in self.names}
        self.patched = {n: ("translated " + n).encode() for n in self.names}
        for name in self.names:
            path = self.jp / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.patched[name])
        (self.jp / self.names[-2]).write_bytes(b"new official")
        (self.jp / self.names[-1]).unlink()
        for package in PACKAGES:
            for rev, directory in ((1, self.jp / "StreamingAssets/.res" / package),
                                   (2, self.jp / ".res" / package / "ManifestFiles")):
                directory.mkdir(parents=True, exist_ok=True)
                catalog = directory / f"0release_{package}_{rev}.bytes"
                raw = b"OOY\0" + field("2.3.1") + bytes(11) + field("pipeline") + field(package) + field(str(rev))
                catalog.write_bytes(raw)
                catalog.with_suffix(".hash").write_text(hashlib.md5(raw).hexdigest(), encoding="ascii")
        main = self.original[self.names[0]]
        self.launcher = self.jp.parent / "manifest.json"
        self.launcher.write_text(json.dumps({"name": "AZUPRO_JP", "files": [
            {"path": "/AzurPromiliaJP_Data/resources.assets", "hash": str(crc64xz(main)), "size": str(len(main))}]}))
        self.install = NativeInstallation(self.jp, root / "state")
        self.items = [{"path": n, "original_sha256": sha(self.original[n]), "patched_sha256": sha(self.patched[n])}
                      for n in self.names]
        for item in self.items:
            backup = self.install.backup(item)
            backup.parent.mkdir(exist_ok=True, parents=True)
            backup.write_bytes(self.original[item["path"]])
        self.install.journal({"schema": 1, "installation": self.install.location, "phase": "installed",
                              "manifests": {}, "entries": self.items, "identity": {"hashes": {}, "revisions": []}})
        self.receipt = self.install.receipt.read_bytes()
        patch.object(recovery, "closed_game").start()
        self.records = patch.object(recovery, "pack_records", side_effect=self.current_records).start()
        self.addCleanup(patch.stopall)

    def current_records(self, groups):
        records = {}
        for group in groups.values():
            self.assertEqual(group["package"], self.package)
            self.assertEqual(Path(group["catalog"]).parent, self.jp / ".res" / self.package / "ManifestFiles")
            for filename, name in group["targets"].items():
                if filename == "retired.r":
                    records[name] = {"absent": True}
                    continue
                raw = b"official changed" if filename == "changed.r" else self.original[name]
                records[name] = {"size": len(raw), "crc": zlib.crc32(raw)}
        return records

    def test_only_current_authority_and_matching_backups_restore(self):
        result = recovery.recover(self.install)
        self.assertEqual(result["restored"], self.names[:2] + self.names[-1:])
        self.assertEqual(result["still_patched"], self.names[2:4])
        self.assertEqual([s["path"] for s in result["skipped"]], self.names[2:4])
        for name in self.names[:2]:
            self.assertEqual((self.jp / name).read_bytes(), self.original[name])
        for name in self.names[2:4]:
            self.assertEqual((self.jp / name).read_bytes(), self.patched[name])
        self.assertEqual((self.jp / self.names[-2]).read_bytes(), b"new official")
        self.assertEqual((self.jp / self.names[-1]).read_bytes(), self.original[self.names[-1]])
        self.assertEqual(self.install.receipt.read_bytes(), self.receipt)
        self.assertEqual(recovery.recover(self.install)["files"], 0)

    def test_active_cache_never_uses_builtin_authority(self):
        folder = self.jp / ".res" / self.package / "ManifestFiles"
        for path in folder.iterdir():
            path.unlink()
        result = recovery.recover(self.install)
        self.assertEqual(result["restored"], self.names[:1])
        self.assertEqual(result["still_patched"], self.names[1:4])
        self.assertEqual(result["missing"], self.names[-1:])
        self.assertFalse((self.jp / self.names[-1]).exists())
        self.records.assert_not_called()

    def test_cross_version_resume_requires_confirmed_retirement_or_current_official_bytes(self):
        retired, changed = self.names[2:4]
        (self.jp / retired).unlink()
        (self.jp / changed).write_bytes(b"official changed")
        receipt = self.install.load()
        receipt["phase"] = "awaiting_download"
        receipt["download_targets"] = [retired, changed]
        old = f".res/{self.package}/ManifestFiles/0release_{self.package}_1.hash"
        receipt["identity"]["revisions"] = [old]
        self.install.journal(receipt)
        self.install.check_download_completion(self.install.load())
        self.assertFalse((self.jp / retired).exists())
        (self.jp / changed).write_bytes(b"unverified bytes")
        with self.assertRaisesRegex(ValueError, "未通过新版官方"):
            self.install.check_download_completion(receipt)
        (self.jp / changed).write_bytes(b"official changed")
        receipt["identity"]["revisions"] = [old.replace("_1.hash", "_2.hash")]
        with self.assertRaisesRegex(ValueError, "无法确认续传资源或其退役状态"):
            self.install.check_download_completion(receipt)

    def test_ambiguous_or_unavailable_current_catalog_never_confirms_retirement(self):
        name = self.names[2]
        (self.jp / name).unlink()
        receipt = self.install.load()
        receipt["download_targets"] = [name]
        old = f".res/{self.package}/ManifestFiles/0release_{self.package}_1.hash"
        receipt["identity"]["revisions"] = [old]
        self.records.side_effect = None
        self.records.return_value = {name: None}
        with self.assertRaisesRegex(ValueError, "当前同层官方清单无法确认"):
            self.install.check_download_completion(receipt)
        self.records.side_effect = ValueError("offline reader unavailable")
        with self.assertRaisesRegex(ValueError, "offline reader unavailable"):
            self.install.check_download_completion(receipt)
        folder = self.jp / ".res" / self.package / "ManifestFiles"
        for path in folder.iterdir():
            path.unlink()
        self.records.reset_mock()
        with self.assertRaisesRegex(ValueError, "当前同层官方清单无法确认"):
            self.install.check_download_completion(receipt)
        self.records.assert_not_called()

    def test_missing_reader_or_bad_backup_skips_independent_files(self):
        self.records.side_effect = ValueError("offline reader missing")
        self.install.backup(self.items[0]).write_bytes(b"damaged")
        result = recovery.recover(self.install)
        self.assertEqual(result["files"], 0)
        self.assertEqual(result["still_patched"], self.names[:4])
        self.assertIn("offline reader missing", result["skipped"][1]["reason"])

    def test_recovery_rechecks_official_evidence_before_atomic_commit(self):
        copy = recovery.copy_atomically
        def change_launcher(source, dest, expected, guard, **options):
            self.launcher.write_text(json.dumps({"name": "AZUPRO_JP", "files": []}))
            copy(source, dest, expected, guard, **options)
        with patch.object(recovery, "copy_atomically", side_effect=change_launcher):
            with self.assertRaisesRegex(ValueError, "清单已变化"):
                recovery.recover(self.install)
        for name in self.names[:4]:
            self.assertEqual((self.jp / name).read_bytes(), self.patched[name])

    def test_interrupted_recovery_only_retries_still_patched_paths(self):
        copy = recovery.copy_atomically
        def interrupt(source, dest, expected, guard, **options):
            if dest == self.jp / self.names[1]:
                raise KeyboardInterrupt
            copy(source, dest, expected, guard, **options)
        with patch.object(recovery, "copy_atomically", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                recovery.recover(self.install)
        result = recovery.recover(self.install)
        self.assertEqual(result["restored"], self.names[1:2] + self.names[-1:])
        self.assertEqual(result["still_patched"], self.names[2:4])

    def test_download_started_during_current_manifest_recheck_prevents_write(self):
        (self.jp / self.names[0]).write_bytes(self.original[self.names[0]])
        part = self.jp / ".res/raw_base_package/TempFiles/kept.part"
        part.parent.mkdir()
        snapshot = recovery.snapshot
        def check_while_downloading(jp):
            evidence = snapshot(jp)
            if check.call_count == 2:
                part.write_bytes(b"official partial")
            return evidence
        with patch.object(recovery, "snapshot", side_effect=check_while_downloading) as check, \
                self.assertRaisesRegex(ValueError, "未完成的热更下载"):
            recovery.recover(self.install)
        self.assertEqual((self.jp / self.names[1]).read_bytes(), self.patched[self.names[1]])
        self.assertEqual(part.read_bytes(), b"official partial")

    def test_only_missing_files_reach_official_handoff_with_unverified_paths_reported(self):
        import update_workflow
        for name in self.names[:2]:
            (self.jp / name).write_bytes(self.original[name])
        for name in self.names[2:4]:
            (self.jp / name).unlink()
        with patch.object(update_workflow, "closed_game"):
            result = update_workflow.prepare_locked(self.install, self.install.state, recover=True)
        self.assertEqual(result["missing"], self.names[2:4])
        self.assertFalse(result["still_patched"])
        self.assertEqual(result["targeted_recovery"]["restored"], self.names[-1:])
        self.assertEqual(update_workflow.pending_update(self.install), "ready")

    def test_missing_target_with_paused_download_is_left_to_the_official_updater(self):
        name = self.names[-1]
        pending = self.jp / ".res/raw_base_package/TempFiles/missing.part"
        pending.parent.mkdir()
        pending.touch()
        result = recovery.recover(self.install)
        self.assertEqual(result["missing"], [name])
        self.assertIn({"path": name, "reason": "此文件有未完成的官方下载"}, result["skipped"])
        self.assertFalse((self.jp / name).exists())
