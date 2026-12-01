import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import paths_config as paths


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
        patch.object(paths, "REPORT_FILE", self.root / "本机报告.html").start()
        # The CN fixture stores only the real appConfig region field.
        patch("translate.find_text_asset", return_value=SimpleNamespace(payload_at=0, length=16)).start()
        self.addCleanup(patch.stopall)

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
        empty = dict.fromkeys(paths.FIELDS, "")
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
        paths.REPORT_FILE.touch()
        self.assertEqual(paths.validate_settings({}, "details"), dict.fromkeys(paths.FIELDS, ""))
