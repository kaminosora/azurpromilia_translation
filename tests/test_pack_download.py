import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

import pack_download as net


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Response(io.BytesIO):
    def __init__(self, data, *, status=200, headers=None):
        super().__init__(data)
        self.status, self.headers = status, headers or {}


class PublishedPacks:
    def __init__(self):
        self.downloads = []
        self.assets = []
        self.content = {}

    def asset(self, name, content):
        identity = len(self.content) + 1
        self.content[identity] = content
        record = {"name": name, "id": identity, "state": "uploaded", "size": len(content),
                  "digest": "sha256:" + sha(content)}
        self.assets.append(record)
        return record

    def publish(self, version, volumes):
        self.assets.clear()
        parts = []
        for payload in volumes:
            name = "cn-resources-" + sha(payload) + ".zip"
            self.asset(name, payload)
            parts.append(dict(name=name, sha256=sha(payload), size=len(payload)))
        self.index = json.dumps({"version": str(version), "parts": parts}).encode()
        self.asset(net.INDEX_NAME, self.index)

    def metadata(self, endpoint):
        if endpoint == "/releases/latest":
            return {"id": 10, "tag_name": "cn-release", "assets": list(self.assets)}
        if endpoint == "/releases/10/assets?per_page=100&page=1":
            return list(self.assets)
        raise AssertionError(endpoint)

    def open(self, endpoint, *, binary, offset=0):
        assert binary
        identity = int(endpoint.split("?")[0].rsplit("/", 1)[1])
        self.downloads.append(identity)
        data = self.content[identity]
        return Response(data[offset:], status=206 if offset else 200,
                        headers={"Content-Range": f"bytes {offset}-{len(data)-1}/{len(data)}"})


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Path(temp.name) / "resources"
        self.remote = PublishedPacks()
        self.remote.publish(10, [b"part A", b"part B"])
        self.active = None
        self.damaged = False
        self.installs = 0
        self.addCleanup(patch.stopall)
        patch.object(net, "GitHub", return_value=self.remote).start()
        patch.object(net.cn_pack, "read_index", side_effect=lambda path: json.loads(path.read_bytes())).start()
        patch.object(net.cn_pack, "active_info", side_effect=lambda store: self.active).start()
        patch.object(net.cn_pack, "active_root", side_effect=self.check_active).start()
        patch.object(net.cn_pack, "import_pack", side_effect=self.install).start()
        self.reusable = patch.object(net.cn_pack, "reusable_parts", create=True, return_value=(None, {})).start()
        self.local_chunks = {}

    def check_active(self, store, verify):
        self.assertTrue(verify)
        if self.damaged:
            raise ValueError("damaged")

    def install(self, index, store, *, expected_active):
        data = json.loads(index.read_bytes())
        if expected_active != (self.active["id"] if self.active else None):
            raise ValueError("下载期间已切换")
        for number, part in enumerate(data["parts"]):
            item = index.parent / part["name"]
            if item.is_file():
                payload = item.read_bytes()
            elif number in self.local_chunks:
                payload = self.local_chunks[number]
            else:
                raise net.cn_pack.MissingParts(data, [number])
            self.assertEqual(sha(payload), part["sha256"])
        self.active = {"id": sha(index.read_bytes()), "version": data["version"]}
        self.installs += 1
        self.damaged = False

    def test_same_version_repair_and_content_addressed_updates(self):
        self.assertEqual(net.update_pack(self.store)["action"], "downloaded")
        self.assertEqual(self.remote.downloads, [3, 1, 2])
        self.remote.downloads.clear()
        self.assertEqual(net.update_pack(self.store)["action"], "up_to_date")
        self.assertEqual(self.remote.downloads, [3])
        self.damaged = True
        self.assertEqual(net.update_pack(self.store)["action"], "downloaded")
        self.assertEqual(self.installs, 2)
        self.assertEqual(self.remote.downloads, [3, 3])
        self.remote.publish(11, [b"part A", b"replaced B"])
        self.remote.downloads.clear()
        self.assertEqual(net.update_pack(self.store)["version"], "11")
        self.assertEqual(self.remote.downloads, [6, 5])
        self.assertEqual(len(list((self.store / "github-cache").glob("*.zip"))), 2)

    def test_bad_metadata_and_damaged_body_do_not_activate_new_pack(self):
        net.update_pack(self.store)
        original = dict(self.active)
        self.remote.publish(11, [b"new"])
        self.remote.assets[0]["size"] += 1
        with self.assertRaisesRegex(ValueError, "不一致"):
            net.update_pack(self.store)
        self.remote.assets[0]["size"] -= 1
        self.remote.content[4] = b"bad"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            net.update_pack(self.store)
        self.assertEqual(self.active, original)
        self.assertEqual(self.installs, 1)

    def test_no_automatic_downgrade_or_partial_release(self):
        net.update_pack(self.store)
        self.remote.publish(9, [b"older"])
        self.assertEqual(net.update_pack(self.store)["action"], "local_newer")
        self.damaged = True
        with self.assertRaisesRegex(ValueError, "较新资源包"):
            net.update_pack(self.store)
        self.damaged = False
        self.remote.publish(12, [b"new"])
        del self.remote.assets[0]
        with self.assertRaisesRegex(ValueError, "缺少"):
            net.update_pack(self.store)
        self.assertEqual(self.active["version"], "10")

    def test_manual_import_during_download_is_preserved(self):
        read = self.remote.open
        concurrent = {"id": "f" * 64, "version": "12345"}
        def concurrent_import(endpoint, **options):
            if "/assets/2?" in endpoint:
                self.active = concurrent
            return read(endpoint, **options)
        self.remote.open = concurrent_import
        with self.assertRaisesRegex(ValueError, "下载期间已切换"):
            net.update_pack(self.store)
        self.assertEqual(self.active, concurrent)

    def test_incremental_preview_and_update_from_manual_import(self):
        self.active = {"id": "a" * 64, "version": "8"}
        self.reusable.return_value = (self.store / "old", {0: ["reusable A"]})
        self.local_chunks[0] = b"part A"
        preview = net.update_pack(self.store, preview=True)
        self.assertEqual(preview["action"], "preview")
        self.assertEqual((preview["total_bytes"], preview["new_bytes"], preview["reused_bytes"]), (12, 6, 6))
        self.assertEqual(preview["missing_parts"], [self.remote.assets[1]["name"]])
        self.assertEqual(self.remote.downloads, [3])
        self.assertEqual(self.installs, 0)
        result = net.update_pack(self.store)
        self.assertEqual(result["new_parts"], 1)
        self.assertEqual(self.remote.downloads, [3, 3, 2])
        self.assertEqual(self.installs, 1)

    def test_full_always_downloads_a_complete_portable_folder(self):
        net.update_pack(self.store)
        self.remote.downloads.clear()
        folder = self.store.parent / "share"
        result = net.update_pack(self.store, strategy="full", output=folder, preview=True)
        self.assertEqual((result["new_parts"], result["new_bytes"], result["reused_bytes"]), (2, 12, 0))
        self.assertFalse(folder.exists())
        result = net.update_pack(self.store, strategy="full", output=folder)
        self.assertTrue(result["activated"])
        self.assertEqual(Path(result["index_path"]), folder / net.INDEX_NAME)
        self.assertEqual(self.remote.downloads, [3, 3, 1, 2])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted(a["name"] for a in self.remote.assets))
        self.remote.publish(9, [b"older"])
        result = net.update_pack(self.store, strategy="full")
        self.assertEqual((result["action"], result["activated"]), ("saved", False))
        self.assertEqual(self.active["version"], "10")
        self.assertEqual(json.loads(Path(result["index_path"]).read_bytes())["version"], "9")

    def test_failed_reconstruction_updates_download_statistics(self):
        self.active = {"id": "a" * 64, "version": "8"}
        self.reusable.return_value = (self.store / "old", {0: ["local"]})
        result = net.update_pack(self.store)
        self.assertEqual(result["new_parts"], 2)
        self.assertEqual(self.remote.downloads, [3, 2, 1])


class TransferTests(unittest.TestCase):
    def test_corrupt_interrupted_prefix_is_redownloaded(self):
        payload = b"abcdef"
        asset = dict(id=8, name="part.zip", size=len(payload), digest="sha256:" + sha(payload))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "archive.part"
            dest.write_bytes(b"bad")
            client = Mock()
            client.open.side_effect = [Response(b"def", status=206, headers={"Content-Range": "bytes 3-5/6"}),
                                       Response(payload)]
            net._download(client, asset, dest)
            self.assertEqual([call.kwargs["offset"] for call in client.open.call_args_list], [3, 0])
            self.assertEqual(dest.read_bytes(), payload)

    def test_connection_retries_continue_or_restart_ignored_range(self):
        content = b"abcdefgh"
        asset = dict(id=5, name="part.zip", size=len(content), digest="sha256:" + sha(content))
        with tempfile.TemporaryDirectory() as tmp, patch.object(net.time, "sleep"):
            for resume in (True, False):
                with self.subTest(resume=resume):
                    destination = Path(tmp) / str(resume)
                    client = Mock()
                    client.open.side_effect = [Response(content[:3]),
                        Response(content[3:], status=206, headers={"Content-Range": "bytes 3-7/8"})
                        if resume else Response(content)]
                    net._download(client, asset, destination)
                    self.assertEqual(client.open.call_args_list[1].kwargs["offset"], 3)
                    self.assertEqual(destination.read_bytes(), content)

    def test_partial_release_listing_is_scoped_to_the_original_release(self):
        release = {"id": 94, "assets": []}
        client = Mock()
        rows = [{"name": "volume"}]
        client.metadata.return_value = rows
        net._ensure_listed(client, release, {"volume"})
        client.metadata.assert_called_once_with("/releases/94/assets?per_page=100&page=1")
        self.assertEqual(release["assets"], rows)

    def test_private_auth_is_scoped_to_api_request(self):
        client = net.GitHub()
        denied = HTTPError("https://api.github.com", 404, "Not Found", {}, None)
        seen = []
        def open_once(req, timeout):
            seen.append(req.get_header("Authorization"))
            if len(seen) == 1:
                raise denied
            redirect = net.GitHubRedirect()
            follow = redirect.redirect_request(req, None, 302, "", {},
                                               "https://release-assets.githubusercontent.com/content")
            self.assertIsNone(follow.get_header("Authorization"))
            return Response(b"ok")
        with patch.object(client.opener, "open", side_effect=open_once), patch.object(net, "_gh_token", return_value="local-test"):
            self.assertEqual(client.open("/releases/latest").read(), b"ok")
        self.assertEqual(seen, [None, "Bearer local-test"])
        handler = net.GitHubRedirect()
        with self.assertRaises(ValueError):
            handler.redirect_request(Request("https://api.github.com"), None, 302, "", {}, "http://outside.test/file")
