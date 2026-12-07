"""Drive the Tk workflow with harmless Python subprocesses in place of a client."""

import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import desktop_backend
from desktop_ui import NAMES, TranslationWindow


class TestBackend:
    def __init__(self):
        self.paths = {"cn": "CN", "jp": "JP", "launcher": ""}
        self.commands = []
        self.mode = "cautious"
        self.pack_policy = "auto"
        self.source = "local"
        self.command_settings = []
        self.script = "print('已完成测试', flush=True)"

    def load_settings(self):
        return {**self.paths, "mode": self.mode, "source": self.source, "pack_policy": self.pack_policy}

    def save_mode(self, value):
        self.mode = value

    def save_pack_policy(self, value):
        self.pack_policy = value

    def save_source(self, value):
        self.source = value

    def pack_version(self):
        return "12345"

    def detect_settings(self, current, *, include_cn=True):
        return current.copy()

    def save_settings(self, values):
        self.paths = {key: value.upper() for key, value in values.items()}
        return self.paths.copy()

    def command(self, action, paths):
        if not paths["jp"] and action not in ("download-pack", "import-pack", "export-pack", "compare-pack"):
            raise ValueError("需要日服目录")
        self.commands.append(action)
        self.command_settings.append(paths.copy())
        return [sys.executable, "-X", "utf8", "-u", "-c", self.script]


class DesktopWindowTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.backend = TestBackend()
        self.app = TranslationWindow(self.root, self.backend)
        self.wait()

    def wait(self):
        deadline = time.monotonic() + 8
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertIsNone(self.app.busy)

    def button(self, action):
        return next(b for b in self.app.controls if b.winfo_class() == "TButton"
                    and b.cget("text") == NAMES[action])

    def test_buttons_stream_utf8_and_lock_controls_until_worker_exits(self):
        self.backend.script = "import time; print('正在读取副本', flush=True); time.sleep(.3); print('副本已核对')"
        self.button("guarded-start").invoke()
        self.button("play").invoke()
        self.app.close()
        self.assertTrue(self.root.winfo_exists())
        self.assertTrue(all(control.instate(["disabled"]) for control in self.app.controls))
        self.app.show("log")
        self.wait()
        self.assertEqual(self.backend.commands, ["guarded-start"])
        self.assertIn("正在读取副本", self.app.log.get("1.0", "end"))
        self.assertIn("副本已核对", self.app.log.get("1.0", "end"))
        self.assertTrue(all(control.instate(["!disabled"]) for control in self.app.controls))

    def test_settings_and_worker_failures_are_visible(self):
        self.app.vars["jp"].set("new")
        self.button("play").invoke()
        self.assertEqual(self.app.page, "paths")
        self.assertFalse(self.backend.commands)
        self.app.save_paths()
        self.assertEqual(self.app.vars["jp"].get(), "NEW")
        self.backend.script = "import sys; print('模拟校验失败', file=sys.stderr); sys.exit(1)"
        self.button("play").invoke()
        self.wait()
        self.assertEqual(self.app.page, "log")
        self.assertIn("未完成", self.app.footer.cget("text"))
        self.assertIn("模拟校验失败", self.app.log.get("1.0", "end"))

    def test_changed_version_does_not_report_successful_restore(self):
        self.backend.script = """print('还原结果：{"action": "version_changed"}')"""
        self.button("restore").invoke()
        self.wait()
        self.assertEqual(self.app.page, "log")
        self.assertIn("版本已变化", self.app.footer.cget("text"))

    def test_open_preparation_logs_uses_the_selected_installation(self):
        from native_install import NativeInstallation
        with TemporaryDirectory() as temp, patch("desktop_ui.os.startfile") as open_folder:
            project = Path(temp)
            jp = project / "AZUPRO_JP/AzurPromiliaJP_Data"
            jp.mkdir(parents=True)
            (jp / "resources.assets").write_bytes(b"original")
            logs = NativeInstallation(jp, project / "local-state").state / "logs"
            self.app.vars["jp"].set(str(jp))
            with patch("desktop_ui.PROJECT", project):
                self.app.open_preparation_logs()
                self.assertIn("还没有保存", self.app.footer.cget("text"))
                open_folder.assert_not_called()
                logs.mkdir(parents=True)
                self.app.open_preparation_logs()
                open_folder.assert_called_once_with(str(logs))

    def test_restore_buttons_distinguish_official_handoff_from_completion(self):
        for action, prefix in (("guarded-start", "更新准备结果"), ("restore", "还原结果")):
            with self.subTest(action=action):
                line = prefix + '：{"action":"official_download_pending","files":32}'
                self.backend.script = f"print({line!r}); print('TempFiles/test.r.part')"
                self.button(action).invoke()
                self.wait()
                self.assertEqual(self.app.page, "log")
                self.assertIn("32 个文件", self.app.footer.cget("text"))
                self.assertIn("续传", self.app.footer.cget("text"))
                self.assertIn("test.r.part", self.app.log.get("1.0", "end"))

    def test_mode_selection_is_shared_and_does_not_save_pending_paths(self):
        def choices(title):
            return [control for control in self.app.controls if control.winfo_class() == "TRadiobutton"
                    and control.cget("text") == title]
        cautious, relaxed = choices("谨慎"), choices("宽松")
        self.assertEqual(len(relaxed), 2)
        self.assertTrue(all(control.instate(["selected"]) for control in cautious))
        self.app.vars["jp"].set("pending")
        relaxed[0].invoke()
        self.assertTrue(all(control.instate(["selected"]) for control in relaxed))
        self.assertEqual(self.backend.mode, "relaxed")
        self.assertIn("富文本", self.app.mode_hint.get())
        self.assertEqual(self.backend.paths["jp"], "JP")
        self.assertEqual(self.app.form()["jp"], "pending")
        self.app.vars["jp"].set("JP")
        self.button("plan").invoke()
        self.wait()
        self.assertEqual(self.backend.command_settings[-1]["mode"], "relaxed")
        self.app.show("tools")
        cautious[1].invoke()
        self.assertEqual(self.backend.mode, "cautious")

    def test_pack_policy_propagates_to_both_pages_and_run_settings(self):
        conservative = [c for c in self.app.controls if c.winfo_class() == "TRadiobutton"
                        and c.cget("value") == "conservative"]
        self.assertEqual(len(conservative), 2)
        conservative[0].invoke()
        self.assertEqual(self.backend.pack_policy, "conservative")
        self.assertEqual(self.backend.mode, "cautious")
        self.assertTrue(all(c.instate(["selected"]) for c in conservative))
        self.app.show("tools")
        self.button("plan").invoke()
        self.wait()
        self.assertEqual(self.backend.command_settings[-1]["pack_policy"], "conservative")
        self.assertIn("日服原件", self.app.mode_hint.get())

    def test_startup_never_silently_switches_a_saved_installation(self):
        self.backend.detect_settings = lambda paths, **options: dict(paths, jp="OTHER", launcher="OTHER_LAUNCHER")
        self.app.detect(initial=True)
        self.wait()
        self.assertEqual(self.app.page, "paths")
        self.assertEqual(self.app.form()["jp"], "JP")
        self.assertEqual(self.app.form()["launcher"], "")
        self.app.detect()
        self.wait()
        self.assertEqual(self.app.form()["jp"], "OTHER")
        self.assertEqual(self.app.settings["jp"], "JP")

    def test_import_without_clients_and_failed_download_preserves_preferences(self):
        self.app.settings = {"jp": "", "launcher": "", "cn": ""}
        self.app.fill_paths(self.app.settings)
        self.app.show("packs")
        self.app.vars["cn"].set("unsaved")
        self.backend.script = "raise SystemExit(1)"
        self.button("download-pack").invoke()
        self.wait()
        self.assertEqual(self.app.source.get(), "local")
        self.assertEqual(self.app.page, "log")
        self.backend.script = "print('资源包已校验')"
        with patch("desktop_ui.filedialog.askopenfilename", return_value="D:/share/cn-resources.json"):
            self.button("import-pack").invoke()
        self.wait()
        self.assertEqual(self.app.page, "packs")
        self.assertEqual(self.backend.source, "pack")
        self.assertIn("12345", self.app.pack_info.get())
        self.assertEqual(self.app.vars["cn"].get(), "unsaved")
        self.assertIn("D:/share/cn-resources.json", self.backend.command_settings[-1].values())

    def test_export_uses_selected_folder_without_changing_source(self):
        self.app.source.set("pack")
        self.app.select_source()
        with patch("desktop_ui.filedialog.askdirectory", return_value="D:/share"):
            self.button("export-pack").invoke()
        self.wait()
        self.assertEqual(self.backend.command_settings[-1]["output"], "D:/share")
        self.assertEqual(self.backend.source, "pack")

    def test_preview_compares_without_clients_or_changing_source(self):
        self.app.settings = {"cn": "", "jp": "", "launcher": ""}
        self.app.fill_paths(self.app.settings)
        self.backend.script = """print('资源分卷统计：{"total_bytes":4096,"new_bytes":1024,"reused_bytes":3072}')"""
        self.button("download-preview").invoke()
        self.wait()
        self.assertEqual(self.backend.commands[-1], "download-pack")
        self.assertTrue(self.backend.command_settings[-1]["preview"])
        self.assertEqual(self.backend.command_settings[-1]["strategy"], "incremental")
        self.assertIn("需传输 1.0 KiB", self.app.pack_stats.get())
        self.assertEqual(self.app.page, "packs")
        self.assertEqual(self.backend.source, "local")

        with patch("desktop_ui.filedialog.askopenfilename", side_effect=["D:/old/index.json", "D:/new/index.json"]):
            self.button("compare-pack").invoke()
        self.wait()
        self.assertEqual(self.backend.commands[-1], "compare-pack")
        self.assertEqual(self.backend.command_settings[-1]["base"], "D:/old/index.json")
        self.assertEqual(self.backend.command_settings[-1]["pack"], "D:/new/index.json")
        self.assertIn("可复用 3.0 KiB", self.app.pack_stats.get())
        self.assertEqual(self.backend.source, "local")

    def test_incremental_export_and_full_download_keep_distinct_paths_and_source(self):
        with patch("desktop_ui.filedialog.askopenfilename", return_value="D:/v1/cn-resources.json"), \
             patch("desktop_ui.filedialog.askdirectory", return_value="D:/delta"):
            self.button("export-delta").invoke()
        self.wait()
        self.assertEqual(self.backend.commands[-1], "export-pack")
        self.assertEqual(self.backend.command_settings[-1]["base"], "D:/v1/cn-resources.json")
        self.assertEqual(self.backend.command_settings[-1]["output"], "D:/delta")
        self.assertEqual(self.backend.source, "local")
        with patch("desktop_ui.filedialog.askdirectory", return_value="D:/full"):
            self.button("download-full").invoke()
        self.wait()
        self.assertEqual(self.backend.commands[-1], "download-pack")
        self.assertEqual(self.backend.command_settings[-1]["output"], "D:/full")
        self.assertEqual(self.backend.command_settings[-1]["strategy"], "full")
        self.assertEqual(self.backend.source, "pack")

    def test_cancelled_index_or_output_selection_does_not_start_a_job(self):
        with patch("desktop_ui.filedialog.askopenfilename", side_effect=["D:/old/cn-resources.json", ""]):
            self.button("compare-pack").invoke()
        with patch("desktop_ui.filedialog.askopenfilename", return_value=""), \
             patch("desktop_ui.filedialog.askdirectory") as output:
            self.button("export-delta").invoke()
            output.assert_not_called()
        with patch("desktop_ui.filedialog.askdirectory", return_value=""):
            self.button("download-full").invoke()
        self.assertFalse(self.backend.commands)
        self.assertIsNone(self.app.busy)


class DesktopPackCommandTests(unittest.TestCase):
    def test_portable_pythonw_uses_the_console_interpreter_in_its_own_directory(self):
        with TemporaryDirectory() as directory:
            python = Path(directory, "python.exe")
            python.touch()
            with patch.object(desktop_backend.sys, "executable", str(python.with_name("pythonw.exe"))):
                args = desktop_backend.command("download-pack", {"strategy": "incremental", "preview": True})
            self.assertEqual(args[0], str(python))
            self.assertEqual(args[-4:], ["download-pack", "--strategy", "incremental", "--preview"])
            self.assertIn(str(desktop_backend.PROJECT / "full_translation.py"), args)

    def test_compare_and_full_download_use_only_selected_files(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            old = str(folder / "old" / "cn-resources.json")
            new = str(folder / "new" / "cn-resources.json")
            args = desktop_backend.command("compare-pack", {"base": old, "pack": new})
            self.assertEqual(args[-5:], ["compare-pack", "--base", old, "--pack", new])
            args = desktop_backend.command("download-pack", {"strategy": "full", "output": str(folder)})
            self.assertEqual(args[-5:], ["download-pack", "--strategy", "full", "--output", str(folder)])
