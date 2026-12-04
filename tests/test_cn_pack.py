import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import cn_pack as pack


class ResourcePackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game" / "AzurPromilia_Data"
        self.root.mkdir(parents=True)
        self.catalog = self.root / "StreamingAssets/.res/raw_streaming_package/00_raw_streaming_package_123.bytes"
        self.catalog.parent.mkdir(parents=True)
        self.catalog.write_bytes(b"synthetic catalog")
        self.name = ".res/default_package/BundleFiles/a.r"
        bundle = self.root / self.name
        bundle.parent.mkdir(parents=True)
        bundle.write_bytes(b"x0123456789012345678")
        (self.root / "resources.assets").write_bytes(b"synthetic resources")
        self.sources = {"resources.assets": {}, self.catalog.relative_to(self.root).as_posix(): {}, self.name: {}}
        self.out = self.base / "export"
        self.store = self.base / "store"
        for target, value in (("data_dir", lambda root, _: root),
                              ("select_files", lambda root: (root, "123", self.sources, {})),
                              ("catalog_hashes", lambda *_: {}),
                              ("_check_language_tables", lambda *_: None),
                              ("selected_manifest", lambda *_: (self.catalog, "")),
                              ("CHUNK", 8), ("VOLUME_TARGET", 17)):
            ctx = patch.object(pack, target, value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_portable_export_import_repair_and_reactivation(self):
        (self.root / "account.json").write_bytes(b"private")
        idx = pack.export_pack(self.root, self.out)
        original = idx.read_bytes()
        self.assertEqual(original, pack.export_pack(self.root, self.base / "again").read_bytes())
        self.assertGreater(len(pack.read_index(idx)["parts"]), 1)
        self.assertIsNone(pack.active_info(self.store))
        imported = pack.import_pack(idx, self.store)
        self.assertEqual("123", pack.active_info(self.store)["version"])
        self.assertEqual(pack.active_root(self.store, verify=True), imported)
        self.assertFalse((imported / "account.json").exists())
        for name in self.sources:
            self.assertEqual((imported / name).read_bytes(), (self.root / name).read_bytes())
        self.assertEqual(imported, pack.import_pack(idx, self.store))

        # Publish changed data under the stable index and verify that old readers keep their tree.
        (self.root / self.name).write_bytes(b"new translated data")
        new_index = pack.export_pack(self.root, self.out)
        current = pack.import_pack(new_index, self.store)
        self.assertNotEqual(imported, current)
        self.assertTrue((imported / self.name).is_file())
        with (current / self.name).open("ab") as stream:
            stream.write(b"damage")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            pack.active_root(self.store, verify=True)
        fixed = pack.import_pack(new_index, self.store)
        self.assertNotEqual(current, fixed)
        self.assertEqual(fixed, pack.active_root(self.store, verify=True))

        # An earlier complete pack can be selected again without replacing the repaired generation.
        self.assertEqual(imported, pack.import_pack(self.base / "again" / pack.INDEX_NAME, self.store))
        self.assertTrue((fixed / self.name).is_file())

    def test_damaged_or_missing_volume_cannot_replace_previous_version(self):
        first = pack.import_pack(pack.export_pack(self.root, self.out), self.store)
        (self.root / self.name).write_bytes(b"replacement")
        idx = pack.export_pack(self.root, self.out)
        obj = pack.read_index(idx)
        path = self.out / obj["parts"][0]["name"]
        data = path.read_bytes()
        path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            pack.import_pack(idx, self.store)
        self.assertEqual(pack.active_root(self.store, verify=True), first)
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            pack.import_pack(idx, self.store)
        self.assertEqual(pack.active_root(self.store), first)

    def test_reject_cross_tree_paths_and_injected_zip_member(self):
        idx = pack.export_pack(self.root, self.out)
        raw = json.loads(idx.read_bytes())
        for invalid in ("../test.py", "c:/absolute.r", "resources.assets:ads",
                        ".res/default_package/BundleFiles/NUL.r", "player.exe"):
            with self.subTest(invalid=invalid):
                broken = dict(raw, files=[dict(raw["files"][0], path=invalid)] + raw["files"][1:])
                with self.assertRaises(ValueError):
                    pack._checked_index(pack._json(broken))
        old = raw["parts"][0]
        volume = self.out / old["name"]
        with zipfile.ZipFile(volume, "a") as archive:
            archive.writestr("../script.py", b"payload")
        h = hashlib.sha256(volume.read_bytes()).hexdigest()
        name = f"cn-resources-{h}.zip"
        volume.rename(self.out / name)
        raw["parts"][0] = {"name": name, "size": (self.out / name).stat().st_size, "sha256": h}
        idx.write_bytes(pack._json(raw))
        with self.assertRaisesRegex(ValueError, "ZIP 目录结构|未知或重复"):
            pack.import_pack(idx, self.store)
        self.assertFalse((self.store / "active.json").exists())
        self.assertFalse((self.base / "script.py").exists())

    def test_failed_new_export_keeps_previous_index(self):
        idx = pack.export_pack(self.root, self.out)
        original = idx.read_bytes()
        self.sources[self.name] = {"crc": -1}
        with self.assertRaisesRegex(ValueError, "清单不符"):
            pack.export_pack(self.root, self.out)
        self.assertEqual(idx.read_bytes(), original)

    def test_download_race_and_unusable_language_catalog_leave_current_import(self):
        idx = pack.export_pack(self.root, self.out)
        imported = pack.import_pack(idx, self.store, expected_active=None)
        identity = pack.active_info(self.store)["id"]
        (self.root / self.name).write_bytes(b"other revision")
        next_index = pack.export_pack(self.root, self.out)
        with self.assertRaisesRegex(ValueError, "下载期间已切换"):
            pack.import_pack(next_index, self.store, expected_active=None)
        with patch.object(pack, "_check_language_tables", side_effect=ValueError("missing CN table")):
            with self.assertRaisesRegex(ValueError, "missing CN table"):
                pack.import_pack(next_index, self.store, expected_active=identity)
        self.assertEqual(pack.active_root(self.store, verify=True), imported)
        new = pack.import_pack(next_index, self.store, expected_active=identity)
        self.assertNotEqual(imported, new)
        self.assertEqual(new, pack.import_pack(next_index, self.store, expected_active=identity))
