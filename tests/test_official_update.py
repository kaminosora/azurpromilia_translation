import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import official_update


def result(time, server, client):
    return (f"[{time}][1][Important]-[Login]-[Version Info]Asset "
            f"server:[{server}] client:[{client}]\n")


def target(time, version):
    return f"[{time}][1][Important]-[Login]-[FsmRequestVersionClient] 进入 FsmInitializePackage, assetVersion:{version}\n"


class OfficialUpdateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.jp = root / "AzurPromiliaJP_Data"
        self.jp.mkdir()
        self.logs = root / "PersistentDataPath/Log"
        self.logs.mkdir(parents=True)
        self.log = self.logs / "MJLog_2026_1130_2200_30.log"
        for file, key in [("manifest.json", "name"), ("game-launcher-config.json", "tag")]:
            (root / file).write_text(json.dumps({key: "AZUPRO_JP", "version": "1.0.2"}))
        self.versions = dict.fromkeys(official_update.HOT_PACKAGES, 20)
        self.versions["static_package"] = 10

        def manifest(data, pkg, layer):
            if self.versions[pkg] is None:
                raise ValueError("incomplete")
            return data / f"0release_{pkg}_{self.versions[pkg]}.bytes", ""

        mock = patch.object(official_update, "selected_manifest", side_effect=manifest)
        mock.start()
        self.addCleanup(mock.stop)
        self.old = "10.20.20.20.20"
        self.new = "10.24.24.24.24"

    def test_detects_only_outstanding_packs_and_checks_last_line(self):
        self.log.write_text(result("22:01:00.000", self.old, self.old)
                            + result("22:02:00.100", self.new, self.old))
        self.versions["default_package"] = 24
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["status"], "update_detected")
        self.assertEqual(info["pending_packages"], list(official_update.HOT_PACKAGES[1:]))
        self.assertEqual(info["last_official_check"]["observed_at_local"], "2026-11-30 22:02:00")
        self.assertIn("default_package 24", official_update.format_report(info))
        self.versions.update(dict.fromkeys(official_update.HOT_PACKAGES, 24))
        self.assertEqual(official_update.inspect_updates(self.jp)["status"], "unknown")

    def test_newer_session_same_day_supersedes_previous_result(self):
        self.log.write_text(result("22:02:00", self.new, self.old))
        later = self.logs / "MJLog_2026_1130_2300_30.log"
        later.write_text(result("23:10:00", self.old, self.old))
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["status"], "unknown")
        self.assertEqual(info["last_official_check"]["server"], [10, 20, 20, 20, 20])
        later.write_text("Starting")
        self.assertEqual(official_update.inspect_updates(self.jp)["reason"], "newer_unconfirmed_session")

    def test_initialization_target_after_equal_versions_exposes_interrupted_hotfix(self):
        self.log.write_text(result("22:01:00.692", self.old, self.old)
                            + target("22:01:00.704", self.new), encoding="utf-8")
        self.versions["default_package"] = 24
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["status"], "update_detected")
        self.assertEqual(info["pending_packages"], list(official_update.HOT_PACKAGES[1:]))
        self.assertEqual(info["last_official_check"]["source"], "initialization")
        self.assertIsNone(info["last_installed_change"])

    def test_completed_hotfix_remains_visible_after_newer_equal_session(self):
        self.log.write_text(result("22:01:00", self.old, self.old) + target("22:01:01", self.new)
                            + result("22:04:25", self.new, self.new), encoding="utf-8")
        later = self.logs / "MJLog_2026_1202_2300_30.log"
        later.write_text(result("23:10:00", self.new, self.new))
        self.versions.update(dict.fromkeys(official_update.HOT_PACKAGES, 24))
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["last_installed_change"], {"from": 20, "to": 24,
                         "observed_at_local": "2026-11-30 22:04:25"})
        self.assertEqual(info["status"], "unknown")
        self.assertIn("20 → 24", official_update.format_report(info))
        self.assertIn("本次启动是否还有热更：未知", official_update.format_report(info))

    def test_unrecognized_new_target_and_different_build_are_inconclusive(self):
        self.log.write_text(result("22:01:00", self.old, self.old) + target("22:02:00", "unsupported"),
                            encoding="utf-8")
        self.assertEqual(official_update.inspect_updates(self.jp)["reason"], "unknown_log_format")
        self.log.write_text(result("22:01:00", self.old, self.old) + target("22:02:00", "11.27.27.27.27"),
                            encoding="utf-8")
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["reason"], "unmapped_release")
        self.assertIsNone(info["last_installed_change"])

    def test_unknown_latest_message_does_not_reuse_previous_or_echo_log(self):
        self.log.write_text(result("22:01:00", self.new, self.old)
                            + result("22:02:00", "new-format", self.old)
                            + "[Login] account=fictional-private-value\n")
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["reason"], "unknown_log_format")
        self.assertIsNone(info["last_official_check"])
        self.assertNotIn("fictional", json.dumps(info))

    def test_split_revisions_and_newer_local_data_are_inconclusive(self):
        self.log.write_text(result("22:02:00", "10.22.22.23.22", self.old))
        self.assertEqual(official_update.inspect_updates(self.jp)["reason"], "unmapped_release")
        self.log.write_text(result("22:02:00", self.new, self.old))
        self.versions["default_package"] = 25
        self.assertEqual(official_update.inspect_updates(self.jp)["reason"], "different_local_release")
        self.versions["default_package"] = 19
        self.assertEqual(official_update.inspect_updates(self.jp)["status"], "unknown")

    def test_app_version_mismatch_missing_catalog_and_dates_across_midnight(self):
        self.log.write_text(result("00:01:23", self.new, self.old))
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["last_official_check"]["observed_at_local"], "2026-12-01 00:01:23")
        self.versions["default_package"] = None
        self.assertEqual(official_update.inspect_updates(self.jp)["reason"], "incomplete_catalog")
        (self.jp.parent / "manifest.json").write_text('{"name":"AZUPRO_JP","version":"1.0.3"}')
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["reason"], "client_version_inconsistent")
        self.assertEqual(info["status"], "unknown")

    def test_no_history_leaves_state_unknown(self):
        info = official_update.inspect_updates(self.jp)
        self.assertEqual(info["reason"], "no_official_result")
        self.assertEqual(info["status"], "unknown")

    def test_cancel_after_catalog_update_keeps_downloader_distinct_from_payload(self):
        def transition(clock, old, new):
            return (f"[{clock}][1][Important]-[None]-Lens.Gameplay.Managers.Fsm{old} --> "
                    f"Lens.Gameplay.Managers.Fsm{new}\n")

        finished = transition("22:02:00", "CreatePackageDownloader", "DownloadPackageOver")
        catalog = transition("22:03:00", "UpdatePackageVersion", "UpdatePackageManifest")
        catalog += transition("22:03:02", "UpdatePackageManifest", "PreDownloadImportFiles")
        downloader = transition("22:03:04", "PreDownloadImportFiles", "CreatePackageDownloader")
        self.log.write_text(finished + catalog + downloader + "[Login] example-private-token\n")
        session = official_update.latest_hotfix_session(self.jp)
        self.assertEqual([e[0] for e in session["events"]], ["catalog_start", "catalog_done", "downloader"])
        notice = "\n".join(official_update.hotfix_lines(session))
        self.assertIn("第 4 行", notice)
        self.assertIn("未记录进入资源文件下载", notice)
        self.assertNotIn("private-token", notice)
        self.log.write_text(catalog + downloader + transition("22:03:06", "CreatePackageDownloader", "DownloadPackageFiles")
                            + transition("22:03:07", "DownloadPackageFiles", "DownloadPackageOver"))
        notice = "\n".join(official_update.hotfix_lines(official_update.latest_hotfix_session(self.jp)))
        self.assertIn("进入下载收尾阶段", notice)
        self.assertNotIn("未记录进入", notice)
        self.log.with_name("MJLog_2026_1201_2200_30.log").write_text("Startup only")
        self.assertEqual(official_update.latest_hotfix_session(self.jp)["events"], [])
