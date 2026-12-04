"""Drive the Tk workflow with harmless Python subprocesses in place of a client."""

import sys
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from desktop_ui import NAMES, TranslationWindow


class TestBackend:
    def __init__(self):
        self.paths = {"cn": "CN", "jp": "JP", "launcher": ""}
        self.commands = []
        self.mode = "cautious"
        self.source = "local"
        self.command_settings = []
        self.script = "print('已完成测试', flush=True)"

    def load_settings(self):
        return {**self.paths, "mode": self.mode, "source": self.source}

    def save_mode(self, value):
        self.mode = value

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
        if not paths["jp"] and action not in ("download-pack", "import-pack", "export-pack"):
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
