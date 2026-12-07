import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import launch_preflight
from native_install import NativeInstallation
import update_workflow as workflow


class UpdateWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.jp = root / 'AZUPRO_JP' / 'AzurPromiliaJP_Data'
        self.jp.mkdir(parents=True)
        (self.jp / 'resources.assets').write_bytes(b'original')
        self.state = root / 'state'
        self.install = NativeInstallation(self.jp, self.state)
        self.closed = patch.object(workflow, 'closed_game').start()
        patch.object(launch_preflight, 'closed_game').start()
        self.addCleanup(patch.stopall)

    def test_interrupted_preparation_can_resume_and_blocks_early_apply(self):
        with patch.object(NativeInstallation, 'restore', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            workflow.prepare_update(self.jp, self.state)
        self.assertEqual(workflow.pending_update(self.install), 'preparing')
        for finish in (True, False):
            with self.assertRaisesRegex(ValueError, '准备未完成'):
                workflow.ensure_install_allowed(self.install, finish)
        self.assertEqual(workflow.prepare_update(self.jp, self.state)['action'], 'no_backup')
        with self.assertRaisesRegex(ValueError, '更新后仅替换'):
            workflow.ensure_install_allowed(self.install, False)
        workflow.ensure_install_allowed(self.install, True)
        workflow.finish_if_pending(self.install, False)
        self.assertEqual(workflow.pending_update(self.install), 'ready')
        workflow.finish_if_pending(self.install, True)
        self.assertIsNone(workflow.pending_update(self.install))

    def test_new_manifest_leaves_hold_until_local_recovery_succeeds(self):
        changed = {'action': 'version_changed', 'still_patched': ['example.r']}
        with patch.object(NativeInstallation, 'restore', return_value=changed), self.assertRaisesRegex(ValueError, 'example.r'):
            workflow.prepare_update(self.jp, self.state)
        self.assertEqual(workflow.pending_update(self.install), 'preparing')
        with patch.object(NativeInstallation, 'restore', side_effect=[changed, dict(changed, still_patched=[])]), \
             patch('targeted_recovery.recover', return_value={'files': 1}):
            result = workflow.prepare_update(self.jp, self.state, recover=True)
        self.assertEqual(result['targeted_recovery']['files'], 1)
        self.assertEqual(workflow.pending_update(self.install), 'ready')

    def test_handoff_reports_actual_restorations_and_downloads_still_needed(self):
        result = {'action': 'official_download_pending', 'files': 32, 'missing': ['folder/missing.r'],
                  'pending_downloads': ['folder/missing.part', 'folder/other.part']}
        with patch.object(NativeInstallation, 'restore', return_value=result):
            self.assertEqual(workflow.prepare_update(self.jp, self.state), result)
        with redirect_stdout(io.StringIO()) as output:
            workflow.print_download_handoff(result)
        self.assertIn('还原 32 个', output.getvalue())
        for name in result['missing'] + result['pending_downloads']:
            self.assertIn(name, output.getvalue())
        self.assertEqual(workflow.pending_update(self.install), 'ready')

    def test_launch_with_unknown_update_requires_completed_preparation(self):
        name = 'AZUPRO_JP_Gamelauncher'
        path = self.jp.parent.parent / name / (name + '.exe')
        path.parent.mkdir()
        path.touch()
        with patch('official_update.inspect_updates', return_value={}), patch('official_update.format_report', return_value='未知'), \
             patch('public_notices.update_notices', side_effect=OSError('连接超时')) as notices, \
             patch('launch_preflight.subprocess.Popen') as launch, redirect_stdout(io.StringIO()):
            launch_preflight.run(self.jp, self.state, launch=False)
            self.assertIsNone(workflow.pending_update(self.install))
            launch.assert_not_called()
            with patch.object(NativeInstallation, 'restore', side_effect=ValueError('更新期间')), self.assertRaises(ValueError):
                launch_preflight.run(self.jp, self.state, launch=True)
            launch.assert_not_called()
            launch_preflight.run(self.jp, self.state, launch=True)
            launch.assert_called_once()
            notices.assert_called_once_with()
            command, = launch.call_args.args
            self.assertEqual([Path(p) for p in command], [path])
            self.assertEqual(launch.call_args.kwargs, dict(cwd=path.parent, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True))
        self.assertEqual(workflow.pending_update(self.install), 'ready')

    def test_empty_news_preserves_independent_game_result(self):
        report = "上次官方检查已发现待更新资源"
        with patch("public_notices.update_notices", return_value=[]), \
             patch("official_update.inspect_updates", return_value={}), \
             patch("official_update.format_report", return_value=report), redirect_stdout(io.StringIO()) as output:
            launch_preflight.run(self.jp, self.state, launch=False)
        text = output.getvalue()
        self.assertLess(text.index("部分游戏内热更不刊登公告"), text.index(report))
        self.assertIn("进入游戏完成资源检查", text)
        self.assertIsNone(workflow.pending_update(self.install))

    def test_handoff_log_persists_skip_reason_and_confirmed_retirement(self):
        targets = ["still-known.r", "old-cache.r"]
        before = {"action": "version_changed", "still_patched": targets, "missing": []}
        after = dict(before, still_patched=targets[:1])
        recovery = {"files": 1, "restored": targets[1:], "restored_retired": targets[1:],
                    "retired_catalogs": {targets[1]: "new_manifest.bytes"},
                    "skipped": [{"path": targets[0], "reason": "备份缺失"}]}
        with patch.object(NativeInstallation, "restore", side_effect=[before, after]), \
             patch("targeted_recovery.recover", return_value=recovery), redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(ValueError, "still-known.r"):
            workflow.prepare_update(self.jp, self.state, recover=True)
        record, = (self.install.state / "logs").glob("prepare-*.txt")
        log = record.read_text(encoding="utf-8")
        for detail in ("旧缓存原路径撤销", "old-cache.r", "new_manifest.bytes",
                       "still-known.r", "备份缺失", "查更交接中止"):
            self.assertIn(detail, log)
        self.assertNotIn("可以进入官方更新", log)
        self.assertEqual(workflow.pending_update(self.install), "preparing")
