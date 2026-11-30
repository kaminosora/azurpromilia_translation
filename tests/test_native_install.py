import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import native_install as native


def sha(data):
    return hashlib.sha256(data).hexdigest()


class NativeTransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        jp = root / "JP" / "AzurPromiliaJP_Data"
        jp.mkdir(parents=True)
        self.names = ["resources.assets", ".res/raw_base_package/BundleFiles/abc.r",
                      "StreamingAssets/.res/default_package/def.r"]
        self.originals = {name: ("old-" + name).encode() for name in self.names}
        for name, data in self.originals.items():
            p = jp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        self.manifest = jp / ".res/raw_base_package/ManifestFiles/0release_raw_base_package_1.hash"
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_bytes(b"revision1")
        self.jp = jp
        self.stage = root / "stage"
        self.state = root / "backups"
        self.contents = self.prepare(1, self.names)
        self.closed = patch.object(native, "closed_game").start()
        self.addCleanup(patch.stopall)

    def prepare(self, revision, names):
        contents = {}
        entries = []
        for n in names:
            dest = self.stage / "files" / n
            dest.parent.mkdir(parents=True, exist_ok=True)
            contents[n] = f"patched-{revision}-{n}".encode()
            dest.write_bytes(contents[n])
            entries.append({"path": n, "original_sha256": sha(self.originals[n]), "patched_sha256": sha(contents[n])})
        manifests = {self.manifest.relative_to(self.jp).as_posix(): sha(self.manifest.read_bytes())}
        self.planfile = self.stage / "plan.json"
        self.planfile.write_text(json.dumps({"schema": 1, "entries": entries, "manifests": manifests, "versions": {"JP": revision}}))
        return contents

    def check(self, expected):
        self.assertEqual({name: (self.jp / name).read_bytes() for name in self.names}, expected)

    def install(self):
        return native.apply(self.jp.parent, self.stage, self.state)

    def restore(self):
        return native.restore(self.jp, self.state)

    def test_player_revision_is_checked_without_allowing_player_edits(self):
        path = self.jp.parent / "UnityPlayer.dll"
        path.write_bytes(b"player A")
        plan = self.stage / "plan.json"
        metadata = json.loads(plan.read_bytes())
        metadata.setdefault("manifests", {})["../UnityPlayer.dll"] = sha(path.read_bytes())
        plan.write_text(json.dumps(metadata))
        path.write_bytes(b"player B")
        with self.assertRaises(ValueError):
            self.install()
        self.check(self.originals)
        entry = dict(metadata["entries"][0], path="../UnityPlayer.dll")
        with self.assertRaises(ValueError):
            native.checked_entries({"schema": 1, "entries": [entry]})

    def test_apply_upgrade_drop_restore(self):
        self.assertEqual(self.install()["files"], 3)
        self.check(self.contents)
        self.assertEqual(self.install()["action"], "already_applied")
        updated = self.prepare(2, self.names[:2])
        self.install()
        self.check(self.originals | updated)
        self.assertEqual(self.restore()["files"], 2)
        self.check(self.originals)
        self.assertEqual(self.restore()["action"], "official")

    def interrupt(self, error):
        original = native.copy_atomically

        def fail_once(source, dest, expected, guard=None):
            if dest == self.jp / self.names[1] and dest.read_bytes() == self.originals[self.names[1]]:
                raise error
            return original(source, dest, expected, guard)

        with patch.object(native, "copy_atomically", side_effect=fail_once):
            with self.assertRaises(type(error) if isinstance(error, KeyboardInterrupt) else ValueError):
                self.install()

    def test_io_error_automatically_rolls_back_all_files(self):
        self.interrupt(OSError("injected write error"))
        self.check(self.originals)

    def test_interrupted_transaction_can_resume_or_restore_without_stage(self):
        self.interrupt(KeyboardInterrupt())
        self.check(self.originals | {self.names[0]: self.contents[self.names[0]]})
        self.install()
        self.check(self.contents)
        self.restore()
        self.interrupt(KeyboardInterrupt())
        self.planfile.unlink()
        self.restore()
        self.check(self.originals)

    def test_version_change_preserves_downloaded_files_even_if_old_manifest_stays(self):
        self.install()
        self.manifest.with_name("0release_raw_base_package_2.hash").write_bytes(b"revision2")
        name = self.names[1]
        (self.jp / name).write_bytes(b"new official resource")
        self.assertEqual(self.restore()["action"], "version_changed")
        self.check(self.contents | {name: b"new official resource"})
        with self.assertRaises(ValueError):
            self.install()

    def test_stale_plan_on_untouched_install_is_refused_when_old_and_new_manifests_coexist(self):
        self.manifest.with_name("0release_raw_base_package_2.hash").write_bytes(b"revision2")
        with self.assertRaises(ValueError):
            self.install()
        self.check(self.originals)

    def test_reject_malformed_stage_unknown_input_and_escape_before_writing(self):
        name = self.names[-1]
        (self.stage / "files" / name).write_bytes(b"broken stage")
        with self.assertRaises(ValueError):
            self.install()
        self.check(self.originals)
        self.prepare(1, self.names)
        plan = json.loads(self.planfile.read_bytes())
        plan["entries"][-1]["path"] = "../manifest.json"
        self.planfile.write_text(json.dumps(plan))
        with self.assertRaises(ValueError):
            self.install()
        self.check(self.originals)
        self.prepare(1, self.names)
        (self.jp / name).write_bytes(b"unknown")
        with self.assertRaises(ValueError):
            self.install()
        self.check(self.originals | {name: b"unknown"})
