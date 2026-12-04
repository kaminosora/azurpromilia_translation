"""Download a CN resource pack from one published GitHub Release."""

from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import cn_pack
from native_install import digest, local_path
from translate import atomic_write, exclusive


REPOSITORY = "kaminosora/azurpromilia_translation"
API = f"https://api.github.com/repos/{REPOSITORY}"
INDEX_NAME = "cn-resources.json"
MAX_INDEX = 4 * 1024 * 1024
MAX_METADATA = 8 * 1024 * 1024
CHUNK = 1024 * 1024
ATTEMPTS = 3


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        host = url.hostname or ""
        if (url.scheme != "https" or url.username is not None or url.password is not None
                or url.port not in (None, 443)
                or not (host in ("api.github.com", "github.com") or host.endswith(".githubusercontent.com"))):
            raise ValueError("GitHub 返回了无法识别的资源下载地址。")
        result = super().redirect_request(req, fp, code, msg, headers, newurl)
        if result is not None:
            result.remove_header("Authorization")
        return result


def _gh_token():
    gh = shutil.which("gh")
    if not gh:
        return None
    try:
        process = subprocess.run([gh, "auth", "token", "--hostname", "github.com"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    token = process.stdout.strip()
    return token.decode("ascii") if process.returncode == 0 and re.fullmatch(rb"[!-~]+", token) else None


class GitHub:
    def __init__(self):
        self.opener = build_opener(GitHubRedirect())
        self.token = None
        self.checked_login = False

    def open(self, endpoint, *, binary=False, offset=0):
        accept = "application/octet-stream" if binary else "application/vnd.github+json"
        req = Request(API + endpoint, headers={"Accept": accept, "User-Agent": "AzurPromiliaTranslation",
                                               "X-GitHub-Api-Version": "2022-11-28",
                                               "Accept-Encoding": "identity", "Cache-Control": "no-cache"})
        if offset:
            req.add_header("Range", f"bytes={offset}-")
        while True:
            if self.token:
                req.add_unredirected_header("Authorization", "Bearer " + self.token)
            try:
                return self.opener.open(req, timeout=60)
            except HTTPError as error:
                error.close()
                if error.code == 403 and urlsplit(error.geturl()).hostname != "api.github.com":
                    raise URLError("GitHub 附件临时地址已失效") from None
                if error.code not in (401, 403, 404):
                    raise
                if not self.checked_login:
                    self.checked_login = True
                    self.token = _gh_token()
                    if self.token:
                        continue
                if error.code == 404:
                    raise ValueError("GitHub 没有提供此 Release 或附件。若仓库为私有，请用有读取权限的账号登录 gh auth login 后重试。") from None
                raise ValueError(f"GitHub 拒绝下载（HTTP {error.code}）。请检查网络、API 限额及当前 GitHub 账号的仓库读取权限。") from None

    def metadata(self, endpoint):
        for attempt in range(ATTEMPTS):
            try:
                with self.open(endpoint) as response:
                    raw = response.read(MAX_METADATA + 1)
                if len(raw) > MAX_METADATA:
                    raise ValueError("GitHub 返回的 Release 信息过大。")
                return json.loads(raw)
            except (HTTPError, URLError, TimeoutError, ConnectionError, HTTPException) as error:
                _retry(error, attempt)


def _retry(error, attempt):
    if isinstance(error, HTTPError) and error.code not in (408, 429, 500, 502, 503, 504):
        raise ValueError(f"GitHub 下载失败（HTTP {error.code}），请重试并检查 Release 附件。") from None
    if attempt + 1 == ATTEMPTS:
        raise ValueError("GitHub 下载在重试后仍未完成。请稍后再试，也可手动下载并导入资源包。") from None
    print("连接中断，正在重试…", flush=True)
    time.sleep(1 << attempt)


def _release(client):
    release = client.metadata("/releases/latest")
    if (not isinstance(release, dict) or release.get("draft") or release.get("prerelease")
            or type(release.get("id")) is not int or not isinstance(release.get("tag_name"), str)
            or not isinstance(release.get("assets"), list)):
        raise ValueError("GitHub 未返回可用的最新正式 Release。")
    return release


def _find_asset(release, name):
    found = [row for row in release["assets"] if isinstance(row, dict) and row.get("name") == name]
    if len(found) != 1:
        raise ValueError(f"Release {release['tag_name']} 缺少唯一附件 {name}。请确认资源索引与所有分卷都已发布。")
    asset = found[0]
    if (type(asset.get("id")) is not int or asset["id"] <= 0 or asset.get("state") != "uploaded"
            or type(asset.get("size")) is not int or asset["size"] <= 0
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", str(asset.get("digest")))):
        raise ValueError(f"GitHub 附件 {name} 尺寸或 SHA-256 信息不完整。")
    return asset


def _ensure_listed(client, release, names):
    if names <= {row.get("name") for row in release["assets"] if isinstance(row, dict)}:
        return
    # Fetch all assets by the original release ID if GitHub's embedded list is partial.
    assets = []
    for page in range(1, 11):
        batch = client.metadata(f"/releases/{release['id']}/assets?per_page=100&page={page}")
        if not isinstance(batch, list):
            raise ValueError("GitHub 返回的附件列表无效。")
        assets.extend(batch)
        if len(batch) < 100:
            break
    release["assets"] = assets


def _download(client, asset, destination):
    limit = asset["size"]
    expected = asset["digest"][7:]
    if destination.exists():
        if destination.stat().st_size == limit and digest(destination) == expected:
            return
        if destination.stat().st_size >= limit:
            destination.unlink()
    for attempt in range(ATTEMPTS):
        offset = destination.stat().st_size if destination.exists() else 0
        # Request a fresh signed CDN location on every retry.
        endpoint = f"/releases/assets/{asset['id']}?download={time.time_ns()}"
        try:
            with client.open(endpoint, binary=True, offset=offset) as response:
                if response.status == 206:
                    content_range = response.headers.get("Content-Range", "")
                    if content_range != f"bytes {offset}-{limit-1}/{limit}":
                        raise ValueError(f"GitHub 附件 {asset['name']} 返回的续传范围不正确。")
                elif response.status == 200:
                    offset = 0
                else:
                    raise ValueError(f"GitHub 附件下载返回未知状态：{response.status}")
                resumed = offset != 0
                with destination.open("ab" if offset else "wb") as output:
                    progress = offset
                    while block := response.read(CHUNK):
                        offset += len(block)
                        if offset > limit:
                            raise ValueError(f"GitHub 附件 {asset['name']} 超出公布的长度。")
                        output.write(block)
                        if offset - progress >= 32 * CHUNK:
                            print(f"已下载 {offset / CHUNK:.0f}/{limit / CHUNK:.0f} MiB", flush=True)
                            progress = offset
            if offset != limit:
                raise ConnectionError("incomplete response")
        except (HTTPError, URLError, TimeoutError, ConnectionError, HTTPException) as error:
            _retry(error, attempt)
            continue
        if digest(destination) != expected:
            destination.unlink()
            if resumed and attempt + 1 < ATTEMPTS:
                print("续传分卷未通过校验，正在从头下载该卷…", flush=True)
                continue
            raise ValueError(f"GitHub 附件 {asset['name']} 的 SHA-256 不符。")
        return


def _ordinary_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 1024):
        raise ValueError(f"下载目标含不受支持的文件或链接：{path.name}")
    return True


def _cached_volume(cache, asset):
    dest = cache / asset["name"]
    return (_ordinary_file(dest) and dest.stat().st_size == asset["size"]
            and digest(dest) == asset["digest"][7:])


def _fetch_volume(client, asset, folder, position, count):
    dest = folder / asset["name"]
    partial = dest.with_suffix(".zip.part")
    _ordinary_file(dest)
    _ordinary_file(partial)
    print(f"正在下载资源分卷 {position}/{count}（{asset['size'] / CHUNK:.1f} MiB）…", flush=True)
    _download(client, asset, partial)
    os.replace(partial, dest)


def _stats(parts, missing):
    total = sum(p["size"] for p in parts)
    needed = sum(parts[i]["size"] for i in missing)
    return {"total_parts": len(parts), "new_parts": len(missing), "reused_parts": len(parts) - len(missing),
            "total_bytes": total, "new_bytes": needed, "reused_bytes": total - needed,
            "missing_parts": [parts[i]["name"] for i in sorted(missing)]}


def _describe(stats):
    print(f"共 {stats['total_parts']} 个分卷，需联网 {stats['new_parts']} 个（{stats['new_bytes'] / CHUNK:.1f} MiB），"
          f"可省 {stats['reused_bytes'] / CHUNK:.1f} MiB。断点续传按剩余长度下载。", flush=True)
    for name in stats["missing_parts"]:
        print(f"待下载分卷：{name}", flush=True)


def update_pack(store, *, strategy="incremental", preview=False, output=None):
    if strategy not in ("incremental", "full"):
        raise ValueError("下载方式须为 incremental 或 full。")
    if output is not None and strategy != "full":
        raise ValueError("选择完整下载后可指定分享包保存目录。")
    store = Path(store).resolve()
    store.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(store / "network-lock"), tempfile.TemporaryDirectory(prefix="cn-download-", dir=store.parent) as work:
        directory = Path(work)
        client = GitHub()
        print("正在检查 GitHub 最新正式 Release…", flush=True)
        release = _release(client)
        _ensure_listed(client, release, {INDEX_NAME})
        index_asset = _find_asset(release, INDEX_NAME)
        if index_asset["size"] > MAX_INDEX:
            raise ValueError("GitHub 资源包索引过大。")
        index = directory / INDEX_NAME
        _download(client, index_asset, index)
        data = cn_pack.read_index(index)
        pack_id = index_asset["digest"][7:]
        tag = release["tag_name"]
        try:
            current = cn_pack.active_info(store)
        except (ValueError, OSError):
            current = None
        local_version = current["version"] if current else None
        info = {"release": tag, "version": data["version"], "id": pack_id, "strategy": strategy,
                "remote_version": data["version"], "previous_version": local_version}
        print(f"GitHub 国服资源版本 {data['version']}，当前导入版本 {local_version or '无'}。", flush=True)
        newer = bool(current and int(current["version"]) > int(data["version"]))
        if current and (current["id"] == pack_id or newer) and strategy == "incremental":
            try:
                cn_pack.active_root(store, verify=True)
            except (ValueError, OSError):
                if newer:
                    raise ValueError("本地较新资源包校验失败。请重新导入该版本的资源包，或手动导入希望使用的版本。") from None
                print("本地资源包未通过完整性核对，将重新下载或从已校验分卷修复。", flush=True)
            else:
                status = "up_to_date" if current["id"] == pack_id else "local_newer"
                print(f"当前资源包已校验，版本 {current['version']}，无需下载分卷。", flush=True)
                stats = _stats(data["parts"], set())
                _describe(stats)
                return {**info, **stats, "action": "preview" if preview else status,
                        "version": current["version"], "id": current["id"]}
        _ensure_listed(client, release, {part["name"] for part in data["parts"]})
        assets = []
        for part in data["parts"]:
            asset = _find_asset(release, part["name"])
            if asset["size"] != part["size"] or asset["digest"] != "sha256:" + part["sha256"]:
                raise ValueError(f"Release 附件与资源索引不一致：{part['name']}")
            assets.append(asset)
        cache = store / "github-cache"
        cache.mkdir(exist_ok=True)
        local_path(store, cache.name)
        missing = set(range(len(assets)))
        candidates = {}
        if strategy == "incremental":
            folder = cache
            missing = {i for i in missing if not _cached_volume(cache, assets[i])}
            if current and missing:
                _, candidates = cn_pack.reusable_parts(store, data)
        else:
            folder = (Path(output).expanduser().resolve() if output is not None
                      else store.parent / "下载的国服资源包" / f"{data['version']}-{pack_id[:12]}")
            if folder.is_relative_to(store) and folder != cache:
                raise ValueError("完整包保存目录须位于受管理资源库之外。")
        missing_from_server = missing - candidates.keys()
        stats = _stats(data["parts"], missing_from_server)
        _describe(stats)
        if preview:
            return {**info, **stats, "action": "preview"}
        folder.mkdir(parents=True, exist_ok=True)
        # A cached ZIP that failed SHA-256 must not shadow verified local donor
        # chunks. The importer can copy these chunks directly without recompressing.
        for i in missing - missing_from_server:
            (cache / assets[i]["name"]).unlink(missing_ok=True)
        for i in sorted(missing_from_server):
            _fetch_volume(client, assets[i], folder, i + 1, len(assets))
        final_index = folder / INDEX_NAME
        _ordinary_file(final_index)
        atomic_write(final_index, index.read_bytes())
        if newer:
            print(f"完整包已保存，本机较新版本 {current['version']} 继续使用。", flush=True)
        else:
            expected = current["id"] if current else None
            try:
                cn_pack.import_pack(final_index, store, expected_active=expected)
            except cn_pack.MissingParts as error:
                recover = set(error.parts)
                if strategy != "incremental" or not recover or not recover <= set(range(len(assets))) - missing_from_server:
                    raise
                print(f"导入时有 {len(recover)} 个分卷的本机数据不再可用，正在补下载。", flush=True)
                for i in sorted(recover):
                    _fetch_volume(client, assets[i], folder, i + 1, len(assets))
                missing_from_server.update(recover)
                cn_pack.import_pack(final_index, store, expected_active=expected)
        if folder == cache:
            current_names = {a["name"] for a in assets}
            for path in cache.iterdir():
                if re.fullmatch(r"cn-resources-[a-f0-9]{64}\.zip(?:\.part)?", path.name) and path.name not in current_names:
                    try:
                        path.unlink()
                    except OSError:
                        pass
        if strategy == "full":
            print(f"完整资源包已保存：{final_index}", flush=True)
        return {**info, **_stats(data["parts"], missing_from_server), "action": "saved" if newer else "downloaded",
                "index_path": str(final_index) if strategy == "full" else None, "activated": not newer}
