"""Exercise apply, update conflicts and restore against a disposable client copy."""

import argparse
import csv
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
import translate
from startup import find_text_asset, replace_text_asset


def file_hash(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def read_table(data):
    obj = find_text_asset(data, "builtInLangString")
    payload = data[obj.payload_at:obj.payload_at + obj.length].decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(payload, newline=""))
    return obj, list(reader.fieldnames), list(reader)


def future_table(data, new_rows):
    obj, columns, old = read_table(data)
    # Move the JP column, invert row order and add a column unknown to the patcher.
    columns = ["jp", "future_test_column", *(col for col in columns if col != "jp")]
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(dict(row, future_test_column="future, extra metadata") for row in reversed(old))
    writer.writerows(new_rows)
    return replace_text_asset(data, obj, stream.getvalue().encode("utf-8-sig"))


class CopyIntegration(unittest.TestCase):
    def check_updated_baseline(self, install, temp_cn, manifest):
        baseline = install.target.read_bytes()
        donor_path = temp_cn / translate.TARGET
        cn = donor_path.read_bytes()
        new_key = "test_vnext_new_key"
        fallback = "test_vnext_placeholders_fallback"
        retain = "test_vnext_placeholders_keep"
        jp_new = future_table(baseline, [
            {"key": new_key, "jp": "追加 {0}", "chs": "日服内置 {0}"},
            {"key": fallback, "jp": "個数 {0}", "chs": "内置数量 {0}"},
            {"key": retain, "jp": "残り {0}", "chs": "缺少参数"},
        ])
        donor_new = future_table(cn, [
            {"key": fallback, "chs": "国服数量 {1}"},
            {"key": retain, "chs": "剩余 {2}"},
            {"key": new_key, "chs": '新增 "{0}",\n第二行'},
        ])
        self.assertGreater(len(jp_new), len(baseline))
        self.assertNotEqual(find_text_asset(jp_new, "builtInLangString").start,
                            find_text_asset(baseline, "builtInLangString").start)
        # Simulate the launcher completing a new release in the disposable install.
        install.target.write_bytes(jp_new)
        donor_path.write_bytes(donor_new)
        entry = {"path": f"/{install.jp.name}/{translate.TARGET}", "size": len(jp_new),
                 "hash": str(translate.crc64xz(jp_new))}
        manifest.write_text(json.dumps({"name": "AZUPRO_JP", "files": [entry]}), encoding="utf-8")
        with translate.exclusive(install.directory):
            applied = install.translate(temp_cn, True)
        self.assertEqual(applied["action"], "applied")
        self.assertEqual(applied["original_sha256"], translate.sha(jp_new))
        self.assertNotEqual(applied["original_sha256"], translate.sha(baseline))
        _, columns, rows = read_table(install.target.read_bytes())
        _, expected_columns, expected_rows = read_table(jp_new)
        self.assertEqual(columns, expected_columns)
        self.assertEqual([row["key"] for row in rows], [row["key"] for row in expected_rows])
        for old, actual in zip(expected_rows, rows):
            self.assertEqual({k: v for k, v in old.items() if k != "jp"},
                             {k: v for k, v in actual.items() if k != "jp"})
        by_key = {row["key"]: row["jp"] for row in rows}
        self.assertEqual(by_key[new_key], '新增 "{0}",\n第二行')
        self.assertEqual(by_key[fallback], "内置数量 {0}")
        self.assertEqual(by_key[retain], "残り {0}")
        self.assertIn(retain, applied["startup"]["untranslated"])
        with translate.exclusive(install.directory):
            self.assertEqual(install.restore()["action"], "restored")
        self.assertEqual(install.target.read_bytes(), jp_new)

    def test_real_copy_lifecycle(self):
        jp = translate.data_dir(self.jp_source, "JP")
        cn = translate.data_dir(self.cn_source, "CN")
        real_target, real_donor = jp / translate.TARGET, cn / translate.TARGET
        official_manifest = jp.parent / "manifest.json"
        originals = {p: file_hash(p) for p in (real_target, official_manifest, real_donor)}
        with tempfile.TemporaryDirectory(prefix="azurp-translation-test-") as temp:
            root = Path(temp).resolve()
            temp_jp = root / "JP" / jp.name
            temp_cn = root / "CN" / cn.name
            for directory in (temp_jp, temp_cn):
                directory.mkdir(parents=True)
                self.assertTrue(directory.is_relative_to(root))
            target = temp_jp / translate.TARGET
            manifest = temp_jp.parent / "manifest.json"
            shutil.copyfile(official_manifest, manifest)
            shutil.copyfile(real_donor, temp_cn / translate.TARGET)
            # A user may already have applied this tool to the live JP installation.
            # Reuse its verified original backup as read-only test input in that case.
            live = translate.Installation(jp, self.source_state)
            receipt = live.read_receipt()
            if receipt and originals[real_target] == receipt["patched"]:
                target.write_bytes(live.original(receipt))
            else:
                shutil.copyfile(real_target, target)
            source_digest = file_hash(target)
            install = translate.Installation(temp_jp, root / "state")
            # Process names are global. Replacing a temporary file does not touch the active client.
            with patch.object(translate, "closed_game"):
                planned = install.translate(temp_cn, False)
                self.assertEqual(planned["action"], "plan")
                self.assertFalse(install.receipt.exists())
                self.assertEqual(file_hash(target), source_digest)

                with translate.exclusive(install.directory):
                    first = install.translate(temp_cn, True)
                self.assertEqual(first["action"], "applied")
                self.assertEqual(first["patched_sha256"], planned["patched_sha256"])
                self.assertEqual(file_hash(target), first["patched_sha256"])
                self.assertEqual(file_hash(Path(first["backup"])), source_digest)
                self.assertEqual(file_hash(manifest), originals[official_manifest])
                patched = target.read_bytes()
                for name in ("builtInLangString", "ja", "zh-Hans"):
                    self.assertGreater(find_text_asset(patched, name).length, 0)

                with translate.exclusive(install.directory):
                    repeat = install.translate(temp_cn, True)
                self.assertEqual(repeat["action"], "already_applied")
                self.assertEqual(file_hash(target), first["patched_sha256"])

                # Simulate the update interval between a new launcher manifest and its content.
                next_version = b"test-only next official resource"
                next_info = {
                    "name": "AZUPRO_JP",
                    "files": [{"path": f"/{temp_jp.name}/{translate.TARGET}", "size": len(next_version),
                               "hash": str(translate.crc64xz(next_version))}],
                }
                manifest.write_text(json.dumps(next_info), encoding="utf-8")
                with self.assertRaises(ValueError):
                    install.restore()
                with self.assertRaises(ValueError):
                    install.translate(temp_cn, True)
                self.assertEqual(file_hash(target), first["patched_sha256"])
                # After an update finishes, restore must keep the newer official file.
                target.write_bytes(next_version)
                self.assertEqual(install.restore()["action"], "official")
                self.assertEqual(target.read_bytes(), next_version)

                shutil.copyfile(official_manifest, manifest)
                # Corruption by another tool must not be silently overwritten.
                with self.assertRaises(ValueError):
                    install.restore()
                self.assertEqual(target.read_bytes(), next_version)
                target.write_bytes(patched)
                with translate.exclusive(install.directory):
                    restored = install.restore()
                self.assertEqual(restored["action"], "restored")
                self.assertEqual(file_hash(target), source_digest)
                self.assertEqual(install.restore()["action"], "official")
                self.check_updated_baseline(install, temp_cn, manifest)
        self.assertEqual(originals, {p: file_hash(p) for p in originals})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jp", type=Path, default=translate.DEFAULTS["JP"])
    parser.add_argument("--cn", type=Path, default=translate.DEFAULTS["CN"])
    parser.add_argument("--state", type=Path, default=PROJECT / "local-state",
                        help="Read-only source of the official backup if JP is already patched")
    args = parser.parse_args()
    CopyIntegration.jp_source, CopyIntegration.cn_source = args.jp, args.cn
    CopyIntegration.source_state = args.state
    unittest.main(argv=[sys.argv[0]], verbosity=2)
