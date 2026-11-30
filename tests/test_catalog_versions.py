"""Local package revision selection when the game retains an old manifest."""

import hashlib
from pathlib import Path
import tempfile
import unittest

import local_catalog


class LocalVersionsTest(unittest.TestCase):
    def test_newest_complete_revision_and_incomplete_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            pkg = "raw_base_package"
            folder = data / ".res" / pkg / "ManifestFiles"
            folder.mkdir(parents=True)
            older = folder / f"0release_{pkg}_99.bytes"
            newer = folder / f"0release_{pkg}_101.bytes"
            for path in (older, newer):
                raw = path.stem.encode()
                path.write_bytes(raw)
                path.with_suffix(".hash").write_text(hashlib.md5(raw).hexdigest())
            self.assertEqual(local_catalog._manifest(data, pkg, "active")[0], newer)
            newer.write_bytes(b"incomplete")
            with self.assertRaises(ValueError):
                local_catalog._manifest(data, pkg, "active")
            newer.unlink()
            with self.assertRaises(ValueError):
                local_catalog._manifest(data, pkg, "active")
