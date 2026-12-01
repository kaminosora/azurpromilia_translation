"""Local package revision selection when the game retains an old manifest."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import local_catalog
import version_preflight as preflight


def write_manifest(data, pkg, revision, layer="active", *, body_package=None, body_version=None,
                   marker=False, family="0release", fmt="2.3.1"):
    directory = data / ".res" / pkg / "ManifestFiles" if layer == "active" else data / "StreamingAssets/.res" / pkg
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{family}_{pkg}_{revision}.bytes"

    def field(text):
        content = str(text).encode("utf-8")
        return len(content).to_bytes(2, "little") + content

    raw = (b"OOY\x00" + field(fmt) + bytes(11) + field("ScriptableBuildPipeline")
           + field(body_package or pkg) + field(body_version or revision))
    path.write_bytes(raw)
    path.with_suffix(".hash").write_text(hashlib.md5(raw).hexdigest(), encoding="ascii")
    if marker:
        path.with_suffix(".version").write_text(str(revision), encoding="ascii")
    return path


class LocalVersionsTest(unittest.TestCase):
    def test_newest_complete_revision_and_incomplete_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            pkg = "raw_base_package"
            older = write_manifest(data, pkg, 99)
            newer = write_manifest(data, pkg, 101)
            older.unlink()  # A stale incomplete revision cannot eclipse a newer complete pair.
            self.assertEqual(local_catalog._manifest(data, pkg, "active")[0], newer)
            newer.write_bytes(b"incomplete")
            with self.assertRaises(ValueError):
                local_catalog._manifest(data, pkg, "active")
            newer.unlink()
            with self.assertRaises(ValueError):
                local_catalog._manifest(data, pkg, "active")

    def test_wrong_package_or_revision_in_md5_valid_catalog(self):
        for kwargs in ({"body_version": "9"}, {"body_package": "default_package"}, {"fmt": "9.0"}):
            with self.subTest(kwargs), tempfile.TemporaryDirectory() as tmp:
                data = Path(tmp)
                write_manifest(data, "raw_base_package", 10, **kwargs)
                with self.assertRaises(ValueError):
                    local_catalog._manifest(data, "raw_base_package", "active")

    def test_version_marker_contents_and_newer_marker_without_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            pkg = "static_package"
            original = write_manifest(data, pkg, 8, "builtin", marker=True)
            self.assertEqual(local_catalog._manifest(data, pkg, "active")[0], original)
            original.with_suffix(".version").write_text("9", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "指示文件"):
                local_catalog._manifest(data, pkg, "builtin")
            original.with_suffix(".version").write_text("8", encoding="ascii")
            incomplete = data / ".res" / pkg / "ManifestFiles" / f"0release_{pkg}_9.version"
            incomplete.parent.mkdir(parents=True)
            incomplete.write_text("9", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "尚未下载完整"):
                local_catalog._manifest(data, pkg, "active")

    def test_new_pair_with_missing_established_version_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            write_manifest(data, "raw_base_package", 10, "builtin", marker=True)
            write_manifest(data, "raw_base_package", 11, "builtin")
            with self.assertRaisesRegex(ValueError, "缺少 .version"):
                local_catalog._manifest(data, "raw_base_package", "builtin")

    def test_check_published_hash_and_ambiguous_family(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            path = write_manifest(data, "raw_base_package", 3)
            path.with_suffix(".hash").write_text("0" * 32, encoding="ascii")
            with self.assertRaisesRegex(ValueError, "不匹配"):
                local_catalog._manifest(data, "raw_base_package", "active")
            write_manifest(data, "raw_base_package", 4, family="00")
            with self.assertRaisesRegex(ValueError, "系列"):
                local_catalog._manifest(data, "raw_base_package", "active")

    def test_snapshot_uses_package_local_versions_for_both_regions(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            for number, pkg in enumerate(preflight.PACKAGES, 10):
                write_manifest(data, pkg, number, "builtin", marker=True)
            first = preflight.catalog_hashes(data)
            self.assertEqual(len(first), 12)
            self.assertEqual(first, preflight.catalog_hashes(data))
            for name, digest in first.items():
                self.assertEqual(digest, hashlib.sha256((data / name).read_bytes()).hexdigest())
            active = write_manifest(data, "static_package", 41)
            self.assertIn(active.relative_to(data).as_posix(), preflight.catalog_hashes(data))
            missing = write_manifest(data, "raw_streaming_package", 15)
            missing.unlink()
            with self.assertRaisesRegex(ValueError, "尚未下载完整"):
                preflight.catalog_hashes(data, "CN")
            with self.assertRaisesRegex(ValueError, "尚未下载完整"):
                preflight.catalog_hashes(data, "JP")
            with self.assertRaisesRegex(ValueError, "未知地区"):
                preflight.catalog_hashes(data, "TW")

    def test_first_active_catalog_appears_during_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            for pkg in preflight.PACKAGES:
                write_manifest(data, pkg, 20, "builtin", marker=True)
            original = preflight._verified_hashes

            def changing_catalog(paths, package):
                if package == "default_package":
                    write_manifest(data, package, 30)
                return original(paths, package)

            with patch.object(preflight, "_verified_hashes", changing_catalog):
                with self.assertRaisesRegex(ValueError, "核对期间"):
                    preflight.catalog_hashes(data)

    def test_partials_match_only_the_target_pack_and_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            entries = [{"path": "resources.assets"}, ".res/default_package/BundleFiles/abc.r",
                       "StreamingAssets/.res/static_package/xyz.r"]
            unrelated = [".res/static_package/TempFiles/abc.part", ".res/default_package/TempFiles/xyz.r.part"]
            target = [".res/default_package/TempFiles/abc.part", ".res/static_package/TempFiles/xyz.r.part"]
            for name in unrelated:
                path = data / name
                path.parent.mkdir(parents=True)
                path.touch()
            preflight.ensure_no_target_downloads(data, entries)
            for name in target:
                (data / name).touch()
            self.assertEqual(preflight.target_partials(data, entries), target)
            with self.assertRaisesRegex(ValueError, "未完成的热更"):
                preflight.ensure_no_target_downloads(data, entries)
