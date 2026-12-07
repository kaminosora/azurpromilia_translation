"""Scope observed pack failures to their installation, official content and cache policy."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

from coverage_details import resource_rows
import full_translation as build
import graphics_textures as images
from pack_incidents import read_incidents, retained_originals
import static_ui


class RuntimeRetainedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.jp, self.cn, self.stage = (root / name / "Data" for name in ("jp", "cn", "out"))
        self.jp.mkdir(parents=True)
        self.cn.mkdir(parents=True)
        self.name = ".res/default_package/BundleFiles/test.r"
        self.target = self.jp / self.name
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"official")
        self.log = self.jp.parent / "PersistentDataPath/Log/MJLog_2026_1208_0001_00.log"

    def report_failed_candidate(self):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.log.write_text(f"[00:02:00.100][1][Error]File CRC Error: {self.target.as_posix()},"
                            f"crc: {zlib.crc32(b'old modification')},fileCRC:{zlib.crc32(b'official')}\n"
                            "[00:02:00.150][1][Error]Find corrupted asset bundle file and delete : test.r\n",
                            encoding="utf-8")
        return read_incidents(self.jp)

    def test_missing_or_revised_original_is_not_suppressed(self):
        incidents = self.report_failed_candidate()
        self.assertIn(self.name, retained_originals(self.jp, incidents))
        self.target.write_bytes(b"new-game-revision")
        self.assertFalse(retained_originals(self.jp, incidents))
        self.target.unlink()
        self.assertFalse(retained_originals(self.jp, incidents))

    def test_ui_and_textures_on_same_pack_stay_original_and_appear_in_details(self):
        retained = retained_originals(self.jp, self.report_failed_candidate())
        def single_segment(path):
            data = path.read_bytes()
            crc = zlib.crc32(data)
            return {"path": path, "offset": 0, "size": len(data), "slot": len(data), "crc": crc, "slot_crc": crc}

        source = single_segment(self.target)
        donor_path = self.cn / "source.r"
        donor_path.write_bytes(b"official Chinese artwork")
        donor = single_segment(donor_path)
        with patch.object(static_ui, "_locations", return_value={"static": source, "startup": source}), \
             patch.object(static_ui, "_inspect_static_sources", return_value=({"available_text": []}, {})):
            static = static_ui.build_static_ui(self.jp, self.cn, self.stage, retained_packs=retained)
        self.assertEqual(static[0]["edits"], [])
        suffix = sorted(images.TITLE_COMPONENTS)[0]

        def locate(data, prefix, layer, resolver, *, catalog=None, suffixes=None):
            if data == self.jp and prefix == images.JP_ROOT:
                catalog.add(suffix)
                return {suffix: source}
            if data == self.cn and suffix in (suffixes or []):
                return {suffix: donor}
            return {}

        selection = {}
        with patch.object(images, "_locate", side_effect=locate):
            self.assertEqual(images.build_textures(self.jp, self.cn, self.stage, report=selection,
                                                  retained_packs=retained), [])
        self.assertEqual(selection["counts"], {"skipped": 1})
        rows = resource_rows({"static_ui": static, "texture_selection": selection})
        reason = retained[self.name]
        self.assertTrue(any(row["key"] == self.name and reason in row["detail"] for row in rows))
        self.assertTrue(any(row["key"].endswith(suffix) and reason in row["detail"] for row in rows))
        self.assertFalse((self.stage / self.name).exists())
        self.assertEqual(self.target.read_bytes(), b"official")

    def test_cache_is_separate_after_new_incident_or_policy_change(self):
        cache = Path(self.temp.name) / "cache"
        (self.jp.parent / "manifest.json").write_text("{}")
        regions = {"JP": self.jp}
        with patch.object(build, "catalog_hashes", return_value={}):
            old, _ = build.fingerprint(regions)
            stale = cache / "stages" / old
            stale.mkdir(parents=True)
            (stale / "plan.json").write_text(json.dumps({"mode": "cautious", "pack_policy": "auto"}))
            self.assertEqual(build.cached_stage(regions, cache, build_allowed=False), stale)
            incidents = self.report_failed_candidate()
            current, _ = build.fingerprint(regions, incidents=incidents)
            cautious, _ = build.fingerprint(regions, incidents=incidents, pack_policy="conservative")
            self.assertEqual(len({old, current, cautious}), 3)
            self.assertIsNone(build.cached_stage(regions, cache, build_allowed=False))
            current_cache = cache / "stages" / current
            current_cache.mkdir()
            (current_cache / "plan.json").write_text(json.dumps({"mode": "cautious", "pack_policy": "auto"}))
            self.assertEqual(build.cached_stage(regions, cache, build_allowed=False), current_cache)
            self.assertIsNone(build.cached_stage(regions, cache, build_allowed=False, pack_policy="conservative"))

    def test_same_revision_late_ui_download_invalidates_cache_without_tracking_patch_bytes(self):
        (self.jp.parent / "manifest.json").write_text("{}")
        (self.cn / build.TARGET).write_bytes(b"official")
        regions = {"JP": self.jp, "CN": self.cn}
        donor = self.cn / self.name
        donor.parent.mkdir(parents=True)
        with patch.object(build, "catalog_hashes", return_value={}):
            before = build.fingerprint(regions)
            self.target.write_bytes(b"translated JP contents")
            donor.with_suffix(".r.part").write_bytes(b"downloading")
            self.assertEqual(before, build.fingerprint(regions))
            donor.with_suffix(".r.part").rename(donor)
            complete = build.fingerprint(regions)
            self.assertNotEqual(before[0], complete[0])
            self.assertEqual(before[1], complete[1])
            builtin = self.cn / "StreamingAssets/.res/default_package" / donor.name
            builtin.parent.mkdir(parents=True)
            donor.rename(builtin)
            self.assertNotEqual(complete[0], build.fingerprint(regions)[0])
