"""Check offline report fidelity, isolation of game text and revision-specific decisions."""

import base64
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from coverage_details import FILENAME, resource_rows, staged_ui_values, write_details


class ParsedReport(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.scripts = []
        self.script = None
        self.policy = ""
        self.links = []
        self.feed(path.read_text(encoding="utf-8"))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.script = len(self.scripts)
            self.scripts.append("")
        elif tag == "meta" and attrs.get("http-equiv") == "Content-Security-Policy":
            self.policy = attrs["content"]
        elif tag == "a":
            self.links.append(attrs["href"])

    def handle_data(self, data):
        if self.script is not None:
            self.scripts[self.script] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = None


class CoverageDetailsTest(unittest.TestCase):
    def test_rows_links_csp_and_idempotent_output(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            stage = cache / "stages" / "v1"
            stage.mkdir(parents=True)
            report = {"active": {"counts": {"number_mismatch": 1, "format_mismatch": 1}}}
            (stage / "report.json").write_text(json.dumps(report), encoding="utf-8")
            plan = {"versions": {"active": {"JP": "2", "CN": "1"}}}
            (stage / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            rows = [
                {"id": "-9223372036854775807", "reason": "number_mismatch", "table": "price",
                 "jp": "</script><img src=x>\n10円 & 代金", "cn": "4元\n<b>赠品</b>"},
                {"id": "9223372036854775807", "reason": "format_mismatch", "table": "dialog",
                 "jp": "旅人%s%s", "cn": "旅人%s"},
                {"id": "10", "reason": "jp_only", "table": "words", "jp": "街", "cn": None},
            ]
            (stage / "retained-active.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
            archived = ParsedReport(write_details(stage))
            self.assertEqual(archived.links, ["retained-active.jsonl", "report.json"])
            path = write_details(stage, cache / FILENAME)
            published = ParsedReport(path)
            self.assertEqual(published.links, ["stages/v1/retained-active.jsonl", "stages/v1/report.json"])
            self.assertEqual(len(published.scripts), 2)
            data, script = published.scripts
            self.assertNotIn("</script>", data)
            self.assertEqual(rows, json.loads(data)["rows"])
            digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()
            self.assertIn(f"script-src 'sha256-{digest}'", published.policy)
            stat = path.stat()
            self.assertEqual(path, write_details(stage, path))
            self.assertEqual(stat.st_mtime_ns, path.stat().st_mtime_ns)
            report["active"]["counts"]["format_mismatch"] = 2
            (stage / "report.json").write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "行数"):
                write_details(stage, path)
            self.assertEqual(stat.st_mtime_ns, path.stat().st_mtime_ns)

    def test_build_outcomes_override_earlier_pass_and_merge_layers(self):
        report = {
            "static_ui": [{"edits": [{"stats": {"untranslated": ["ABCDE"]}, "kind": "static",
                                      "layer": layer} for layer in ("active", "builtin")]}],
            "sdk": {"token_mismatch": ["action"]},
            "atlas_selection": {"layers": {"Login": {"active": {"tex_icon_game_name": "未写入"}},
                                          "Mixed": {"active": {"pending": "容量不足", "smaller": "暂缓"}}}},
            "atlas_fit_selection": {"layers": {"Login": {"active": {"tex_icon_game_name": "replaced"}},
                                              "Mixed": {"active": {"smaller": "replaced"}}}},
            "media_selection": {"skipped": {"scene.usm": {"reason": "容量不足", "cn_bytes": 20, "jp_bytes": 18}}},
        }
        result = {r["key"]: r for r in resource_rows(report)}
        self.assertEqual(set(result), {"ABCDE", "action", "Mixed / pending", "scene.usm"})
        self.assertEqual(result["ABCDE"]["layer"], "内置、热更")
        self.assertIn("18 字节", result["scene.usm"]["detail"])
        audited = {r["key"] for r in resource_rows(report, {"JP": "3299062", "CN": "3271113"})}
        self.assertIn("EntrustTask / tex_dungeonentrust_word_js", audited)
        self.assertNotIn("Login / tex_icon_game_name", audited)

    def test_ui_readback_only_uses_matching_in_stage_file(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)
            files = stage / "files"
            files.mkdir()
            binary = b"abcd"
            (files / "pack").write_bytes(binary)
            (stage / "secret").write_bytes(binary)
            (stage / "AzurPromiliaJP2TC.dll").write_bytes(b"reader")
            digest = hashlib.sha256(binary).hexdigest()
            paths = ("pack", "../secret")
            edits = [{"kind": "static", "layer": "active", "stats": {"untranslated": ["abc"]}, "segment": [0, 4]}]
            report = {"static_ui": [{"relative_path": path, "edits": edits} for path in paths]}
            plan = {"entries": [{"path": path, "patched_sha256": digest} for path in paths]}
            with patch("local_catalog.CACHE", stage), patch("local_catalog.DLL_HASH", hashlib.sha256(b"reader").hexdigest()), \
                 patch("coverage_details._read_values", return_value={"abc": "<冒険>"}) as decode:
                values = staged_ui_values(stage, report, plan)
                decode.assert_called_once_with(binary, "static", ("abc",))
                self.assertIn("<冒険>", resource_rows(report, ui_values=values)[0]["detail"])
                (files / "pack").write_bytes(b"other")
                self.assertFalse(staged_ui_values(stage, report, plan))
                decode.assert_called_once()
