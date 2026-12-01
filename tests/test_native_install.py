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
        self.publish_catalog(1)
        self.jp = jp
        self.stage = root / "stage"
        self.state = root / "backups"
        self.contents = self.prepare(1, self.names)
        self.closed = patch.object(native, "closed_game").start()
        self.addCleanup(patch.stopall)

    def publish_catalog(self, revision):
        self.manifest = self.manifest.with_name(f"0release_raw_base_package_{revision}.hash")
        catalog = f"official catalog {revision}".encode()
        self.manifest.with_suffix(".bytes").write_bytes(catalog)
        self.manifest.write_text(hashlib.md5(catalog).hexdigest(), encoding="ascii")

    def installation(self):
        return native.NativeInstallation(self.jp, self.state)

    def test_game_handoff_follows_successful_commit_and_cleared_update_marker(self):
        from unittest.mock import Mock
        import update_workflow
        install = self.installation()
        update_workflow.mark(install, 'ready')
        target = self.jp / self.names[0]
        target.write_bytes(b'unknown version')
        start = Mock()
        with self.assertRaises(ValueError):
            native.apply(self.jp, self.stage, self.state, finish_update=True, after_install=start)
        start.assert_not_called()
        self.assertEqual(update_workflow.pending_update(install), 'ready')
        target.write_bytes(self.originals[self.names[0]])
        def failed_start():
            self.check(self.contents)
            self.assertEqual(install.load()['phase'], 'installed')
            self.assertIsNone(update_workflow.pending_update(install))
            raise OSError('launcher unavailable')
        with self.assertRaisesRegex(OSError, 'launcher unavailable'):
            native.apply(self.jp, self.stage, self.state, finish_update=True, after_install=failed_start)
        self.check(self.contents)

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
        self.planfile.write_text(json.dumps({"schema": 1, "source_regions": ["CN", "JP"], "mode": "cautious", "entries": entries,
                                             "manifests": manifests, "versions": {"JP": revision}}))
        return contents

    def check(self, expected):
        self.assertEqual({name: (self.jp / name).read_bytes() for name in self.names}, expected)

    def install(self):
        return native.apply(self.jp.parent, self.stage, self.state)

    def restore(self):
        return native.restore(self.jp, self.state)

    def test_legacy_stage_cannot_be_reinstalled_and_its_receipt_can_restore(self):
        self.install()
        plan = json.loads(self.planfile.read_bytes())
        del plan["source_regions"]
        self.planfile.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, "双端来源"):
            self.install()
        self.check(self.contents)
        self.assertEqual(self.restore()["action"], "restored")
        self.check(self.originals)

    def test_unmarked_plan_can_only_be_restored(self):
        self.install()
        install = self.installation()
        receipt = install.load()
        del receipt["mode"]
        install.journal(receipt)
        plan = json.loads(self.planfile.read_bytes())
        del plan["mode"]
        self.planfile.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, "有效文本模式"):
            self.install()
        self.check(self.contents)
        self.restore()
        self.check(self.originals)

    def test_uncached_mode_preview_leaves_install_alone_and_apply_rebuilds_from_originals(self):
        from contextlib import redirect_stdout
        from io import StringIO
        import full_translation
        self.install()
        cache = self.state.parent / "cache"
        options = ["--jp", str(self.jp), "--cn", str(self.jp), "--state", str(self.state),
                   "--cache", str(cache), "--mode", "relaxed"]

        def build(regions, destination, build_allowed=True, *, mode):
            self.assertEqual(mode, "relaxed")
            if not build_allowed:
                return None
            self.check(self.originals)
            self.contents = self.prepare(2, self.names)
            plan = json.loads(self.planfile.read_bytes())
            plan["mode"] = mode
            self.planfile.write_text(json.dumps(plan))
            return self.stage

        def details(stage, destination=None):
            if destination:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text("test report")

        with patch.object(full_translation, "cached_stage", side_effect=build), \
             patch.object(full_translation, "data_dir", return_value=self.jp), \
             patch.object(full_translation, "closed_game"), patch.object(full_translation, "describe"), \
             patch.object(full_translation, "write_details", side_effect=details), redirect_stdout(StringIO()):
            with self.assertRaisesRegex(ValueError, "还原日服原件"):
                full_translation.main(["plan", *options])
            self.check(self.contents)
            full_translation.main(["apply", *options])
        self.assertEqual(self.installation().inspect()["mode"], "relaxed")
        self.check(self.contents)
        self.restore()
        self.check(self.originals)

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

    def test_old_only_patch_must_be_cleared_before_new_receipt_supersedes_it(self):
        self.install()
        old = self.installation()
        receipt = old.receipt.read_bytes()
        kept, retired, removed = self.names
        self.publish_catalog(2)
        self.originals[kept] = b"v2 official baseline"
        (self.jp / kept).write_bytes(self.originals[kept])
        (self.jp / removed).unlink()
        new = self.prepare(2, [kept])
        with self.assertRaisesRegex(ValueError, "abc.r"):
            self.install()
        self.assertEqual(old.receipt.read_bytes(), receipt)
        self.assertEqual((self.jp / kept).read_bytes(), self.originals[kept])
        self.assertEqual(self.restore()["still_patched"], [retired])
        (self.jp / retired).write_bytes(b"v2 downloaded")
        self.install()
        self.assertEqual((self.jp / kept).read_bytes(), new[kept])
        archives = list((old.state / "history").glob("*.json"))
        self.assertEqual([json.loads(p.read_bytes()) for p in archives], [json.loads(receipt)])
        self.restore()
        self.assertEqual((self.jp / kept).read_bytes(), self.originals[kept])
        self.assertEqual((self.jp / retired).read_bytes(), b"v2 downloaded")
        self.assertFalse((self.jp / removed).exists())

    def test_only_interrupted_install_plan_can_resume(self):
        self.interrupt(KeyboardInterrupt())
        old = self.installation()
        receipt = old.receipt.read_bytes()
        self.prepare(2, self.names[:2])
        with self.assertRaisesRegex(ValueError, "上次安装尚未完成"):
            self.install()
        self.assertEqual(old.receipt.read_bytes(), receipt)
        self.restore()
        self.check(self.originals)
        self.install()
        self.assertEqual(old.inspect()["phase"], "installed")

    def test_pending_old_format_receipt_can_resume_identical_plan(self):
        self.interrupt(KeyboardInterrupt())
        old = self.installation()
        receipt = old.load()
        del receipt["plan_id"]
        old.journal(receipt)
        self.install()
        self.check(self.contents)

    def test_interrupted_restore_can_only_finish_restoring(self):
        self.install()
        copy = native.copy_atomically
        def interrupt(source, dest, expected, guard=None):
            if dest == self.jp / self.names[1]:
                raise KeyboardInterrupt
            return copy(source, dest, expected, guard)
        with patch.object(native, "copy_atomically", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.restore()
        self.assertEqual(self.installation().inspect()["phase"], "restoring")
        with self.assertRaisesRegex(ValueError, "上次还原尚未完成"):
            self.install()
        self.restore()
        self.check(self.originals)

    def test_commit_rechecks_earlier_targets(self):
        copy = native.copy_atomically
        def overwrite_first(source, dest, expected, guard=None):
            copy(source, dest, expected, guard)
            if dest == self.jp / self.names[-1] and expected == sha(self.contents[self.names[-1]]):
                (self.jp / self.names[0]).write_bytes(self.originals[self.names[0]])
        with patch.object(native, "copy_atomically", side_effect=overwrite_first):
            with self.assertRaisesRegex(ValueError, "整批提交后"):
                self.install()
        self.check(self.originals)
        self.assertEqual(self.installation().inspect()["phase"], "restored")

    def test_broken_or_missing_backups_stop_restore_before_first_write(self):
        old = self.installation()
        self.assertEqual(old.inspect()["phase"], "no_backup")
        self.install()
        items = old.load()["entries"]
        old.backup(items[1]).unlink()
        old.backup(items[2]).write_bytes(b"damaged")
        view = old.inspect()
        self.assertEqual(view["counts"], {"patched": 3})
        self.assertEqual([x["backup"] for x in view["files"]], ["verified", "missing", "damaged"])
        with self.assertRaisesRegex(ValueError, "备份缺失或校验失败"):
            self.restore()
        self.check(self.contents)
        self.assertEqual(old.inspect()["phase"], "installed")

    def test_mismatched_catalog_or_new_partial_catalog_invalidates_stage(self):
        self.manifest.with_suffix(".bytes").write_bytes(b"partially replaced catalog")
        with self.assertRaisesRegex(ValueError, "资源清单"):
            self.install()
        self.check(self.originals)
        self.publish_catalog(1)
        pending = self.jp / ".res/default_package/ManifestFiles/0release_default_package_1.version"
        pending.parent.mkdir(parents=True)
        pending.write_bytes(b"1")
        with self.assertRaisesRegex(ValueError, "本机资源版本"):
            self.install()
        self.check(self.originals)

    def test_old_stage_checks_same_revision_marker_and_both_catalog_sidecars(self):
        version = self.manifest.with_suffix(".version")
        version.write_text("99", encoding="ascii")
        with self.assertRaisesRegex(ValueError, ".version 内容"):
            self.install()
        self.check(self.originals)
        version.write_text("1", encoding="ascii")
        self.install()
        self.restore()
        plan = json.loads(self.planfile.read_bytes())
        catalog = self.manifest.with_suffix(".bytes")
        plan["manifests"] = {catalog.relative_to(self.jp).as_posix(): sha(catalog.read_bytes())}
        self.planfile.write_text(json.dumps(plan))
        self.manifest.unlink()
        with self.assertRaisesRegex(ValueError, "缺少配对"):
            self.install()
        self.check(self.originals)

    def test_zero_change_apply_and_restore_reject_matching_pending_download(self):
        self.install()
        partial = self.jp / ".res/raw_base_package/TempFiles/abc.part"
        partial.parent.mkdir()
        partial.touch()
        with self.assertRaisesRegex(ValueError, "未完成的热更下载"):
            self.install()
        self.assertEqual(self.installation().load()["phase"], "installed")
        partial.unlink()
        self.restore()
        partial.touch()
        with self.assertRaisesRegex(ValueError, "未完成的热更下载"):
            self.restore()
        self.check(self.originals)

    def test_final_verification_rechecks_download_in_unchanged_target(self):
        self.install()
        view = self.installation()
        partial = self.jp / ".res/raw_base_package/TempFiles/abc.r.part"
        partial.parent.mkdir()
        def start_download(receipt):
            partial.touch()
            return True
        with patch.object(view, "same_version", side_effect=start_download):
            with self.assertRaisesRegex(ValueError, "未完成的热更下载"):
                view.commit_files(view.load(), {}, "patched_sha256")
        self.check(self.contents)

    def test_pending_download_only_blocks_matching_targets(self):
        partials = self.jp / ".res/raw_base_package/TempFiles"
        partials.mkdir()
        (partials / "other.part").write_bytes(b"unrelated")
        self.install()
        candidate = partials / "abc.part"
        candidate.write_bytes(b"incoming")
        with self.assertRaises(ValueError):
            self.restore()
        self.check(self.contents)
        candidate.unlink()
        self.restore()
        candidate.write_bytes(b"incoming")
        with self.assertRaises(ValueError):
            self.install()
        self.check(self.originals)

    def test_new_release_family_of_declared_read_only_package_invalidates_receipt(self):
        manifest = self.jp / "StreamingAssets/.res/static_package/0release_static_package_1.hash"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(hashlib.md5(b"static").hexdigest(), encoding="ascii")
        manifest.with_suffix(".bytes").write_bytes(b"static")
        plan = json.loads(self.planfile.read_bytes())
        plan["manifests"][manifest.relative_to(self.jp).as_posix()] = sha(manifest.read_bytes())
        self.planfile.write_text(json.dumps(plan))
        self.install()
        pending = self.jp / ".res/static_package/ManifestFiles/newchannel_static_package_2.version"
        pending.parent.mkdir(parents=True)
        pending.write_text("2", encoding="ascii")
        self.assertEqual(self.restore()["action"], "version_changed")
        with self.assertRaisesRegex(ValueError, "本机资源版本"):
            self.install()
        self.check(self.contents)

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
