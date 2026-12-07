import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from full_translation import build_stage
from pack_policy import checked_stage_segments


class PackRetryTests(unittest.TestCase):
    def test_explicit_stage_must_match_its_producer_segment_declarations(self):
        name = ".res/default_package/BundleFiles/new-name.r"
        entry = {"path": name, "original_sha256": "a"*64, "patched_sha256": "b"*64}
        report = {k: [] for k in ("static_ui", "textures", "prefabs", "atlases", "atlas_fit", "fonts")}
        report["static_ui"].append(dict(relative_path=name, edits=[{"segment": [83, 14]}],
                                        original_sha256=entry["original_sha256"], patched_sha256=entry["patched_sha256"]))
        with tempfile.TemporaryDirectory() as folder:
            stage = Path(folder)
            with self.assertRaisesRegex(ValueError, "重新生成"):
                checked_stage_segments(stage, {}, [entry])
            (stage / "report.json").write_text(json.dumps(report), encoding="utf8")
            for plan in ({}, {"pack_segments": {name: [[50, 47]]}}):
                with self.assertRaisesRegex(ValueError, "重新生成"):
                    checked_stage_segments(stage, plan, [entry])
            self.assertEqual(checked_stage_segments(stage, {"pack_segments": {name: [[83, 14]]}}, [entry]),
                             {name: {(83, 14)}})

    def test_retry_uses_pristine_output_and_retires_only_failed_candidates(self):
        names = [".res/default_package/BundleFiles/upcoming-ui.r",
                 ".res/raw_base_package/BundleFiles/upcoming-pool.r"]
        calls = []
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            target = work / "finished"

            def attempt(regions, stage, temp, inputs, mode, policy, incidents, retained):
                self.assertFalse(stage.exists())
                calls.append(dict(retained))
                stage.mkdir()
                if len(calls) <= len(names):
                    (stage / "discard").write_bytes(b"invalid")
                    return {names[len(calls) - 1]: "candidate failed verification"}
                (stage / "plan.json").write_text("{}", encoding="utf8")
                return {}

            with patch("full_translation._build_attempt", side_effect=attempt):
                build_stage({"JP": work}, target, work, {}, mode="relaxed")
            self.assertEqual([set(rows) for rows in calls], [set(), set(names[:1]), set(names)])
            self.assertEqual([file.name for file in target.iterdir()], ["plan.json"])
            self.assertEqual(list(work.iterdir()), [target])

    def test_unresolved_dependency_never_publishes_partial_stage(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            with patch("full_translation._build_attempt", return_value={"future-pack": "unresolved dependency"}):
                with self.assertRaisesRegex(ValueError, "unresolved dependency"):
                    build_stage({"JP": work}, work / "result", work, {})
            self.assertEqual(list(work.iterdir()), [])
