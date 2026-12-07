"""Check offline report fidelity, isolation of game text and revision-specific decisions."""

import base64
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from coverage_details import FILENAME, cached_details_match, resource_rows, staged_ui_values, write_details
from coverage_report import carousel_rows, pack_overview, picture_coverage, summary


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
    def test_pack_evidence_retention_and_current_report_identity(self):
        aud = {"valid": True, "changed_segments": [{"objects": 12, "changed_objects": 2}], "unchanged_segments": 8,
               "catalog": "manifest_8", "catalog_sha256": "a" * 64, "patched_sha256": "b" * 64,
               "original_sha256": "c" * 64, "errors": []}
        approved = ".res/default_package/BundleFiles/approved.r"
        kept = "StreamingAssets/.res/default_package/original.r"
        report = {"active": {"counts": {}}, "builtin": {"retained_dependencies": {kept: "关联段边界变化"}},
                  "pack_validation": {"policy": "auto", "audits": {approved: aud}, "retained": {kept: "关联段边界变化"},
                                      "incidents": [{"path": approved, "rejected_crc32": 42, "original_crc32": 1}]}}
        plan = {"mode": "cautious", "pack_policy": "auto", "versions": {"active": {"CN": "1", "JP": "5"}}}
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            (stage / "retained-active.jsonl").write_bytes(b"")
            (stage / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            (stage / "report.json").write_text(json.dumps(report), encoding="utf-8")
            doc = write_details(stage)
            self.assertTrue(cached_details_match(doc))
            self.assertTrue(cached_details_match(doc, "cautious", "auto"))
            self.assertFalse(cached_details_match(doc, "cautious", "conservative"))
            self.assertFalse(cached_details_match(doc, "relaxed", "auto"))
            rows = {r["kind"]: r for r in json.loads(ParsedReport(doc).scripts[0])["resources"]}
            self.assertIn("1 个改动段，8 个未改段", rows["资源包结构复核"]["detail"])
            self.assertIn("12 个 Unity 对象", rows["资源包结构复核"]["detail"])
            self.assertIn("42", rows["历史拒载记录"]["detail"])
            self.assertIn("关联段边界变化", rows["整包保留"]["detail"])
            self.assertEqual(rows["语言表与字符串池"]["layer"], "内置")
            self.assertIn("自动验证", doc.read_text(encoding="utf-8"))
            self.assertIn("关联的语言表和字符串池需成对保留", doc.read_text(encoding="utf-8"))
            with self.assertRaisesRegex(ValueError, "不一致"):
                pack_overview(report, {**plan, "pack_policy": "conservative"})

    def test_carousel_includes_new_slots_and_unresolved_configuration(self):
        suffix = "UI/Texture/MainBanner/tex_main_banner_999912.png"
        elsewhere = "UI/Texture/FutureEvent/carousel_title.png"
        picture = {"path": "Assets/ResourcesLang/jp/" + suffix,
                   "layers": {"active": {"status": "skipped", "reason": "日服热更包保留"},
                              "builtin": {"status": "replaced"}}}
        banner = {"reason": "两服指向同一个活动"}
        rows = carousel_rows({"images": [picture]}, {"active": {suffix: banner, elsewhere: banner}})
        self.assertEqual(len(rows), 2)
        outside = next(row for row in rows if row["path"] == elsewhere)
        self.assertEqual(outside["layers"]["active"]["outcome"]["status"], "missing")
        items = resource_rows({"carousel": rows, "texture_selection": {"images": [picture]}})
        self.assertEqual(len(items), 3)
        self.assertTrue(all(item["kind"] == "轮播广告" for item in items))
        self.assertTrue(any("已写入中文图" in item["detail"] and item["layer"] == "内置" for item in items))

    def test_fixed_text_candidates_and_images_show_which_layer_was_retained(self):
        jp, cn = 'キャンセル', '取消'
        kept = {"layer": "active", "kind": "static", "available_text": [{"key": "625FB26B", "jp": jp, "cn": cn}]}
        pics = {"by_layer_counts": {"active": {"replaced": 2}, "builtin": {"replaced": 3}},
                "images": [{"path": "start.png", "layers": {"active": {"status": "skipped", "reason": "原包保留"},
                                                        "builtin": {"status": "replaced"}}}]}
        report = {"static_ui": [{"relative_path": "game.r", "skipped": "保护原件", "edits": [], "preserved": [kept]}],
                  "texture_selection": pics}
        rows = {r['key']: r for r in resource_rows(report)}
        self.assertEqual(rows['625FB26B']['layer'], '热更')
        self.assertEqual(rows['625FB26B']['kind'], '固定文案对照')
        self.assertIn(jp, rows['625FB26B']['detail'])
        self.assertIn(cn, rows['625FB26B']['detail'])
        self.assertIn('未写入此层', rows['625FB26B']['detail'])
        self.assertNotIn('同键回读', rows['625FB26B']['detail'])
        observed = resource_rows(report, ui_values={("builtin", "static", "625FB26B"): "旧版用词"})
        detail = next(r['detail'] for r in observed if r['key'] == "625FB26B")
        self.assertIn('内置层补丁同键回读　旧版用词', detail)
        self.assertIn('内置层', rows['start.png']['detail'])
        self.assertIn('1 个路径仅内置层', picture_coverage(pics))
        del kept['available_text']
        self.assertNotIn('625FB26B', {r['key'] for r in resource_rows(report)})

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
            self.assertFalse(cached_details_match(stage / FILENAME))
            self.assertIn("旧版补丁（未记录模式）", (stage / FILENAME).read_text(encoding="utf-8"))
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

    def test_relaxed_audit_lists_only_written_rows_and_counts_them_once(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp) / "stages" / "v2"
            stage.mkdir(parents=True)
            plan = {"mode": "relaxed", "versions": {"active": {"JP": "2", "CN": "1"}}, "entries": []}
            (stage / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            active = {"counts": {"translated": 3, "protected_shop": 1}, "tables": 2, "rows": 4, "by_table": {},
                      "relaxed_counts": {"number_mismatch": 1, "format_mismatch": 1}}
            report = {"active": active, "static_ui": [], "texture_selection": {"counts": {}, "candidate_images": 0},
                      "unique_atlas_labels": 0, "media": [], "media_selection": {"skipped": {}}, "fonts": []}
            (stage / "report.json").write_text(json.dumps(report), encoding="utf-8")
            def row(table, reason, row_id, jp, cn):
                return {"table": table, "reason": reason, "id": row_id, "jp": jp, "cn": cn}
            kept = row("mall_web", "protected_shop", "2", "100", "60")
            extras = [row("skill", "number_mismatch", "3", "2", "1"),
                      row("skill", "format_mismatch", "9223372036854775807", "{0}", "</script>{1}")]
            (stage / "retained-active.jsonl").write_text(json.dumps(kept), encoding="utf-8")
            relaxed_path = stage / "relaxed-active.jsonl"
            relaxed_path.write_text("\n".join(map(json.dumps, extras)), encoding="utf-8")
            path = write_details(stage, Path(temp) / FILENAME)
            page = ParsedReport(path)
            self.assertIn("stages/v2/relaxed-active.jsonl", page.links)
            self.assertNotIn("</script>", page.scripts[0])
            data = json.loads(page.scripts[0])
            self.assertEqual(data["mode"], "relaxed")
            self.assertEqual(data["rows"], [kept])
            self.assertEqual(data["relaxedRows"], extras)
            self.assertIn("宽松模式额外写入中文 2 条", path.read_text(encoding="utf-8"))
            markdown = summary(report, plan)
            self.assertIn("其中 3 行实际写入中文", markdown)
            self.assertIn("宽松模式额外改写 2 行", markdown)
            self.assertIn("商城价格或购买权益差异 | 1", markdown)
            self.assertIn("未能确认数字等值 | 0", markdown)
            relaxed_path.write_text(json.dumps(extras[0]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "宽松额外改写明细"):
                write_details(stage, path)
            plan["mode"] = "cautious"
            (stage / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            cautious = ParsedReport(write_details(stage, path))
            self.assertEqual(json.loads(cautious.scripts[0])["relaxedRows"], [])
            self.assertNotIn("stages/v2/relaxed-active.jsonl", cautious.links)
            self.assertIn("谨慎模式", path.read_text(encoding="utf-8"))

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

    def test_reads_protected_layer_keys_even_when_builtin_has_no_untranslated_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)
            (stage / "files").mkdir()
            blob = b"data"
            (stage / "files/builtin.r").write_bytes(blob)
            (stage / "AzurPromiliaJP2TC.dll").write_bytes(b"reader")
            report = {"static_ui": [
                {"relative_path": "hot.r", "edits": [], "preserved": [
                    {"kind": "static", "layer": "active", "available_text": [{"key": "AB01"}]}]},
                {"relative_path": "builtin.r", "edits": [
                    {"kind": "static", "layer": "builtin", "stats": {"untranslated": []}, "segment": [0, 4]}]}]}
            plan = {"entries": [{"path": "builtin.r", "patched_sha256": hashlib.sha256(blob).hexdigest()}]}
            with patch("local_catalog.CACHE", stage), patch("local_catalog.DLL_HASH", hashlib.sha256(b"reader").hexdigest()), \
                 patch("coverage_details._read_values", return_value={"AB01": "值"}) as decode:
                self.assertEqual(staged_ui_values(stage, report, plan), {("builtin", "static", "AB01"): "值"})
                decode.assert_called_once_with(blob, "static", ("AB01",))
