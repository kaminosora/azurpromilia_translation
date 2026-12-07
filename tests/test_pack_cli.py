from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cn_pack
import full_translation as cli
from local_catalog import digest


class PackCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name)
        self.store = self.cache / "cn-packs"
        self.jp = self.cache / "JP" / "AzurPromiliaJP_Data"
        self.cn = self.cache / "CN" / "AzurPromilia_Data"
        self.jp.mkdir(parents=True)
        self.cn.mkdir(parents=True)
        (self.jp / "resources.assets").write_bytes(b"jp original")
        (self.jp.parent / "manifest.json").write_bytes(b"original")
        (self.cn / "resources.assets").write_bytes(b"cn source")
        self.index = self.cn.parent / cn_pack.INDEX_NAME
        self.index.write_text('{"version":"123"}')

    def run_cli(self, *args):
        with redirect_stdout(StringIO()):
            cli.main([*map(str, args), "--cache", str(self.cache)])

    def test_pack_management_does_not_require_jp(self):
        with patch.object(cli, "data_dir", return_value=self.cn) as lookup, \
             patch.object(cn_pack, "export_pack") as export, patch.object(cn_pack, "import_pack") as load, \
             patch.object(cn_pack, "read_index", return_value={"parts": [{"size": 100}]}), \
             patch("pack_download.update_pack", return_value={"total_bytes":100,"new_bytes":60,"reused_bytes":40}) as update:
            self.run_cli("export-pack", "--cn", self.cn, "--output", self.cache)
            self.run_cli("import-pack", "--pack", self.index)
            self.run_cli("download-pack")
        lookup.assert_called_once_with(self.cn, "CN")
        export.assert_called_once_with(self.cn, self.cache)
        load.assert_called_once_with(self.index, self.store)
        update.assert_called_once_with(self.store, strategy="incremental", preview=False, output=None)

    def test_pack_builds_pin_source_and_separate_modes(self):
        stages = []

        def find_stage(regions, cache, build_allowed=True, *, mode, pack_policy, native_state):
            self.assertEqual(regions, {"JP": self.jp, "CN": self.cn})
            self.assertFalse(build_allowed)
            self.assertEqual(native_state.parent.parent, self.cache / "state")
            stages.append(cache / "stages" / cli.fingerprint(regions, mode, pack_policy=pack_policy)[0])
            raise RuntimeError("stop after cache lookup")

        with patch.object(cli, "catalog_hashes", return_value={}), \
             patch.object(cli, "data_dir", return_value=self.jp) as lookup, \
             patch.object(cn_pack, "active_root", return_value=self.cn) as active, \
             patch.object(cli, "cached_stage", side_effect=find_stage):
            for mode in ("cautious", "relaxed"):
                for policy in ("auto", "conservative"):
                    with self.assertRaisesRegex(RuntimeError, "stop after cache lookup"):
                        self.run_cli("plan", "--source", "pack", "--jp", self.jp, "--mode", mode,
                                     "--pack-policy", policy, "--state", self.cache / "state")
        self.assertEqual(lookup.call_count, 4)
        self.assertTrue(all(c.args == (self.jp, "JP") for c in lookup.call_args_list))
        active.assert_called_with(self.store, verify=True)
        self.assertEqual(len(set(stages)), 4)
        self.assertTrue(all(p.is_relative_to(self.cache / "pack-builds" / digest(self.index)) for p in stages))

    def test_compare_and_full_preview_work_without_a_game(self):
        fields = {"full_bytes": 500, "download_bytes": 100, "reused_bytes": 400}
        with patch.object(cli, "data_dir", side_effect=AssertionError("不应查找客户端")), \
             patch.object(cn_pack, "read_index", return_value={"version": "22"}) as read, \
             patch.object(cn_pack, "compare_packs", return_value=fields) as compare, \
             patch("pack_download.update_pack", return_value={"total_bytes":500, "new_bytes":500,
                                                              "reused_bytes":0}) as download:
            self.run_cli("compare-pack", "--base", self.index, "--pack", self.cache / "second.json")
            self.run_cli("download-pack", "--strategy", "full", "--preview")
        read.assert_called_once_with(self.index)
        compare.assert_called_once_with({"version": "22"}, self.cache / "second.json")
        download.assert_called_once_with(self.store, strategy="full", preview=True, output=None)

    def test_missing_pack_never_falls_back_and_restore_does_not_need_one(self):
        with patch.object(cli, "data_dir", return_value=self.jp) as lookup, \
             patch.object(cli.update_workflow, "restore", return_value={"action":"official"}) as restore:
            with self.assertRaisesRegex(ValueError, "尚未导入"):
                self.run_cli("plan", "--source", "pack", "--jp", self.jp, "--cn", self.cn)
            self.run_cli("restore", "--jp", self.jp, "--source", "pack", "--state", self.cache)
        self.assertTrue(all(c.args == (self.jp, "JP") for c in lookup.call_args_list))
        restore.assert_called_once_with(self.jp, self.cache)
