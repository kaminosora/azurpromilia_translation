"""Keep engine-verified original packs out of generated translations and coverage totals."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

from coverage_details import resource_rows
import full_translation as build
import graphics_textures as images
import native_install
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
        self.checksum = hashlib.sha256(b"official").hexdigest()
        allowlist = patch.dict(native_install.RUNTIME_VERIFIED_ORIGINALS, {self.name: self.checksum}, clear=True)
        allowlist.start()
        self.addCleanup(allowlist.stop)

    def test_missing_or_revised_original_is_not_suppressed(self):
        self.assertIn(self.name, build.runtime_retained_packs(self.jp))
        self.target.write_bytes(b"new-game-revision")
        self.assertFalse(build.runtime_retained_packs(self.jp))
        self.target.unlink()
        self.assertFalse(build.runtime_retained_packs(self.jp))

    def test_ui_and_textures_on_same_pack_stay_original_and_appear_in_details(self):
        retained = build.runtime_retained_packs(self.jp)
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
        self.assertTrue(any(row["key"] == self.name and "CRC" in row["detail"] for row in rows))
        self.assertTrue(any(row["key"].endswith(suffix) and "CRC" in row["detail"] for row in rows))
        self.assertFalse((self.stage / self.name).exists())
        self.assertEqual(self.target.read_bytes(), b"official")

    def test_cache_key_changes_for_new_retention_rule_and_old_plan_fails_validation(self):
        cache = Path(self.temp.name) / "cache"
        (self.jp.parent / "manifest.json").write_text("{}")
        regions = {"JP": self.jp}
        with patch.object(build, "catalog_hashes", return_value={}):
            with patch.dict(native_install.RUNTIME_VERIFIED_ORIGINALS, {}, clear=True):
                old, _ = build.fingerprint(regions)
            stale = cache / "stages" / old
            stale.mkdir(parents=True)
            (stale / "plan.json").write_text(json.dumps({"mode": "cautious"}))
            self.assertNotEqual(old, build.fingerprint(regions)[0])
            self.assertIsNone(build.cached_stage(regions, cache, build_allowed=False))
        row = {"path": self.name, "original_sha256": self.checksum, "patched_sha256": "f" * 64}
        with self.assertRaisesRegex(ValueError, "保留日服原件"):
            build.validate_files(self.stage, self.jp, [row])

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
