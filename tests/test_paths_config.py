import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import paths_config as paths
import desktop_backend


class DesktopPathsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.jp = self.root / "YostarGames/AZUPRO_JP/AzurPromiliaJP_Data"
        self.cn = self.root / "AzurPromilia/AzurPromilia_Game/AzurPromilia_Data"
        self.jp.mkdir(parents=True)
        self.cn.mkdir(parents=True)
        (self.jp / "resources.assets").write_bytes(b"jp")
        (self.cn / "resources.assets").write_text('{"region":"chs"}', encoding="utf-8")
        self.launcher = self.root / "YostarGames" / paths.LAUNCHER / (paths.LAUNCHER + ".exe")
        self.launcher.parent.mkdir()
        self.launcher.touch()
        self.config = self.root / "tool/local-state/desktop-paths.json"
        patch.object(paths, "SETTINGS_FILE", self.config).start()
        patch.object(paths, "PROJECT", self.root / "tool").start()
        # The CN fixture stores only the real appConfig region field.
        patch("translate.find_text_asset", return_value=SimpleNamespace(payload_at=0, length=16)).start()
        self.addCleanup(patch.stopall)

    def test_missing_startup_asset_allows_only_verified_jp_recovery_paths(self):
        (self.jp / "resources.assets").unlink()
        settings = {"jp": str(self.jp.parent.parent), "source": "pack"}
        manifest = {"name": "AZUPRO_JP", "files": [{"path": "/AzurPromiliaJP_Data/resources.assets", "hash": 1, "size": 2}]}
        path = self.jp.parent / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(paths.validate_settings(settings, "guarded-start")["launcher"], str(self.launcher))
        for action in ("restore", "recover-update", "prepare-update", "status"):
            self.assertEqual(paths.validate_settings(settings, action)["jp"], str(self.jp))
        with self.assertRaisesRegex(ValueError, "未找到"):
            paths.validate_settings(settings, "apply")
        for bad in (dict(manifest, name="some_other_game"), dict(manifest, files=[])):
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "无法确认安装目录"):
                paths.validate_settings(settings, "restore")

    def test_detection_keeps_custom_launcher_and_resolves_parent_folders(self):
        custom = self.root / "独立启动器目录" / self.launcher.name
        custom.parent.mkdir()
        custom.touch()
        candidates = [("cn", self.cn.parent.parent), ("jp", self.jp.parent.parent), ("launcher", self.launcher)]
        with patch.object(paths, "_locations", return_value=candidates):
            detected = paths.detect_settings({"jp": str(self.root / "moved"), "launcher": str(custom)})
        self.assertEqual(detected, {"cn": str(self.cn), "jp": str(self.jp), "launcher": str(custom)})
        self.assertEqual(paths.resolve_launcher(self.jp.parent), self.launcher)
        self.assertEqual(paths.resolve_launcher(self.jp, custom.parent), custom)
        other_exe = custom.parent / "launcher.exe"
        other_exe.touch()
        with self.assertRaises(ValueError):
            paths.resolve_launcher(self.jp, other_exe)

    def test_save_load_partial_invalid_and_corrupt_configuration(self):
        empty = {**dict.fromkeys(paths.FIELDS, ""), "mode": "cautious", "source": "local", "pack_policy": "auto"}
        self.assertEqual(paths.load_settings(), empty)
        saved = paths.save_settings({"cn": str(self.cn.parent), "jp": "", "launcher": ""})
        self.assertEqual(saved, {**empty, "cn": str(self.cn)})
        self.assertEqual(paths.load_settings(), saved)
        with self.assertRaises(ValueError):
            paths.save_settings({"cn": str(self.jp)})
        self.assertEqual(paths.load_settings(), saved)
        self.config.write_bytes(b"{interrupted")
        self.assertEqual(paths.load_settings(), empty)
        self.config.write_text(json.dumps({"schema": 77, "jp": "stale"}), encoding="utf-8")
        self.assertEqual(paths.load_settings(), empty)

    def test_mode_preserves_legacy_paths_and_survives_path_changes(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"schema": 1, "jp": "moved"}), encoding="utf-8")
        self.assertEqual(paths.load_settings()["mode"], "cautious")
        saved = paths.save_mode("relaxed")
        self.assertEqual(saved["jp"], "moved")
        self.assertEqual(paths.save_settings({"jp": str(self.jp)})["mode"], "relaxed")
        self.assertEqual(paths.load_settings()["jp"], str(self.jp))
        with self.assertRaises(ValueError):
            paths.save_mode("invalid")
        self.assertEqual(paths.load_settings()["mode"], "relaxed")

    def test_actions_use_selected_mode_only_when_they_need_it(self):
        settings = {"cn": str(self.cn), "jp": str(self.jp), "launcher": str(self.launcher), "mode": "relaxed",
                    "pack_policy": "conservative"}
        for action in ("apply", "finish-update", "plan", "play", "details"):
            cmd = desktop_backend.command(action, settings)
            self.assertEqual(cmd[cmd.index("--mode") + 1], "relaxed")
            self.assertEqual(cmd[cmd.index("--pack-policy") + 1], "conservative")
        for action in ("guarded-start", "check-online", "status", "prepare-update", "recover-update", "restore"):
            cmd = desktop_backend.command(action, settings)
            self.assertNotIn("--mode", cmd)
            self.assertNotIn("--pack-policy", cmd)

    def test_policy_is_independent_and_conservative_report_has_its_own_path(self):
        self.assertEqual(paths.load_settings()["pack_policy"], "auto")
        paths.save_pack_policy("conservative")
        self.assertEqual(paths.save_mode("relaxed")["pack_policy"], "conservative")
        self.assertEqual(paths.save_settings({"jp": str(self.jp)})["pack_policy"], "conservative")
        self.assertEqual(paths.save_pack_policy("auto")["mode"], "relaxed")
        with self.assertRaises(ValueError):
            paths.save_pack_policy("ignore-checks")
        folder = paths.PROJECT / "local-data"
        folder.mkdir()
        automatic = paths.mode_report_path(folder, "relaxed", "auto")
        self.assertEqual(automatic, paths.mode_report_path(folder, "relaxed"))
        automatic.touch()
        conservative = {"mode": "relaxed", "pack_policy": "conservative"}
        with self.assertRaises(ValueError):
            paths.validate_settings(conservative, "details")
        paths.mode_report_path(folder, "relaxed", "conservative").write_bytes(
            b'<meta name="azp-pack-report" content="1/relaxed/conservative">')
        self.assertEqual(paths.validate_settings(conservative, "details"), dict.fromkeys(paths.FIELDS, ""))

    def test_import_export_and_download_only_require_their_own_paths(self):
        index = self.root / "unpacked" / "cn-resources.json"
        for action, options, expected in (
                ("import-pack", {"pack": str(index)}, ["--pack", str(index)]),
                ("download-pack", {}, []),
                ("export-pack", {"output": str(self.root), "cn": str(self.cn)}, ["--output", str(self.root)])):
            argv = desktop_backend.command(action, options)
            self.assertNotIn("--jp", argv)
            self.assertNotIn("--launcher", argv)
            self.assertNotIn("--source", argv)
            if expected:
                self.assertEqual(argv[-2:], expected)
            self.assertEqual("--cn" in argv, action == "export-pack")
        with self.assertRaises(ValueError):
            desktop_backend.command("export-pack", {"output": str(self.root)})

    def test_pack_source_keeps_stale_cn_path_optional_and_is_persisted(self):
        saved = paths.save_settings({"jp": str(self.jp), "cn": str(self.cn)})
        paths.save_source("pack")
        (self.cn / "resources.assets").unlink()
        saved = paths.save_settings(saved)
        self.assertEqual(saved["source"], "pack")
        for action in ("plan", "play", "apply", "finish-update", "inventory"):
            argv = desktop_backend.command(action, saved)
            self.assertNotIn("--cn", argv)
            self.assertEqual(argv[argv.index("--source") + 1], "pack")
        for action in ("restore", "guarded-start", "check-online", "recover-update"):
            argv = desktop_backend.command(action, saved)
            self.assertNotIn("--source", argv)
            self.assertNotIn("--cn", argv)
        with patch.object(paths, "_resolve", wraps=paths._resolve) as resolver:
            paths.detect_settings(saved, include_cn=False)
            self.assertNotIn("cn", [call.args[0] for call in resolver.call_args_list])
        with self.assertRaises(ValueError):
            paths.save_source("bad")
        self.assertEqual(paths.load_settings()["source"], "pack")

    def test_validate_only_action_inputs_with_actual_region_filter(self):
        jp_only = {"jp": str(self.jp.parent.parent), "cn": str(self.root / "missing"), "launcher": ""}
        self.assertEqual(paths.validate_settings(jp_only, "restore")["jp"], str(self.jp))
        self.assertEqual(paths.validate_settings(jp_only, "guarded-start")["launcher"], str(self.launcher))
        for action in ("plan", "apply", "finish-update", "play"):
            with self.assertRaises(ValueError):
                paths.validate_settings(jp_only, action)
        saved = paths.validate_settings({**jp_only, "cn": str(self.cn)}, "play")
        self.assertEqual(saved["cn"], str(self.cn))
        (self.cn / "resources.assets").write_text('{"region":"cht"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "国服"):
            paths.validate_settings(saved, "play")
        with patch.object(paths, "_locations", return_value=[]):
            self.assertEqual(paths.detect_settings(saved)["cn"], "")
        with self.assertRaises(ValueError):
            paths.validate_settings({}, "details")
        report = paths.mode_report_path(paths.PROJECT / "local-data", "cautious")
        report.parent.mkdir(parents=True)
        report.write_bytes(b"old-format report")
        with self.assertRaises(ValueError):
            paths.validate_settings({}, "details")
        report.write_bytes(b'<meta name="azp-pack-report" content="1/cautious/auto">')
        self.assertEqual(paths.validate_settings({}, "details"), dict.fromkeys(paths.FIELDS, ""))
        with self.assertRaises(ValueError):
            paths.validate_settings({"mode": "relaxed"}, "details")
