"""Stage verified single-stream regional story movies from the installed CN client."""

import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import zlib

from gametables import StringPool
from local_catalog import _manifest, digest, reader_command


_LOCATE = r"""
$mf=[AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($p.manifest)
if ($mf.PackageName -ne 'raw_streaming_package') { throw 'Unexpected movie package' }
$pool=[AzurPromiliaJP2TC.Core.VStringPool]::new([IO.File]::ReadAllBytes($p.pool))
$found=$mf.FindAssetsByPaths($pool,[string[]]$p.paths)
$result=@()
foreach ($name in $found.Keys) {
    $bundle=$found[$name].Item1; $pack=$found[$name].Item2
    $path=[AzurPromiliaJP2TC.Core.YooManifest]::ResolvePackFilePath($p.data,$mf.PackageName,$pack.Name,$p.active)
    $result+=@{name=$name; path=$path; pack_name=$pack.Name; size=$pack.Size; crc=$pack.Crc;
               slot=$bundle.Size; offset=$bundle.Offset; segment_crc=$bundle.Crc; assets=$bundle.AssetCount;
               segments=$mf.GetSegments($bundle.PackId).Count; version=$mf.Version}
}
ConvertTo-Json -Depth 4 -InputObject $result -Compress
"""


def _locations(data, catalog, region, layer):
    pool_path = catalog / "pool.bin"
    with (catalog / "manifest.json").open(encoding="utf-8") as stream:
        info = json.load(stream)
    if (info["region"], info["layer"]) != (region, layer) or digest(pool_path) != info["pool"]["plain_sha256"]:
        raise ValueError("剧情视频与字符串池的地区、层级或哈希不符")
    manifest, sha = _manifest(data, "raw_streaming_package", layer)
    if sha != info["table"]["manifest_sha256"] or manifest.relative_to(data).as_posix() != info["table"]["manifest_path"]:
        raise ValueError("剧情视频清单已经更新，请重新提取对应版本的字符串池")
    directory = f"Assets/ResourcesLang/{info['locale']}/Video/Standalone/Story/"
    with pool_path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        pool = StringPool(raw)
        paths = set()
        for i in range(pool.count):
            text = pool.text(i)
            if text and text.startswith(directory) and re.fullmatch(r"[A-Za-z0-9_-]+\.usm", text[len(directory):]):
                paths.add(text)
    if not paths:
        return {}, manifest, sha
    rows = reader_command(_LOCATE, dict(data=data, pool=pool_path, manifest=manifest, paths=sorted(paths), active=layer == "active"))
    resolved = {}
    for item in rows:
        if item["name"] not in paths or item["name"][len(directory):] in resolved:
            raise ValueError("剧情视频清单返回不一致的逻辑路径")
        if not item["path"]:
            continue
        path = Path(item["path"]).resolve()
        relative = path.relative_to(data).as_posix()
        valid = {f"StreamingAssets/.res/raw_streaming_package/{item['pack_name']}"}
        if layer == "active":
            valid.add(f".res/raw_streaming_package/BundleFiles/{item['pack_name']}")
        if relative not in valid or not path.is_file():
            continue
        if (item["slot"], item["offset"], item["segments"], item["assets"]) != (item["size"], 0, 1, 1):
            continue
        resolved[item["name"][len(directory):]] = {**item, "relative": relative}
    return resolved, manifest, sha


def _file_size_field(raw):
    # CRI's @UTF directory contains one container row plus the video stream row.
    # Only the container size changes when extending final chunk padding.
    base = 8 + raw[9]
    directory_end = 8 + int.from_bytes(raw[4:8], "big") - int.from_bytes(raw[10:12], "big")
    buf = raw[base:directory_end]
    if len(buf) < 32 or buf[:4] != b"@UTF" or 8 + int.from_bytes(buf[4:8], "big") != len(buf):
        raise ValueError("无法识别剧情视频的 CRI UTF 目录")
    rows, names, _, table_name, columns, stride, count = struct.unpack_from(">4I2HI", buf, 8)
    rows += 8
    names += 8
    if count != 2 or not 32 <= rows <= names <= len(buf) or rows + count * stride > names:
        raise ValueError("CRI 目录不是单视频流布局")
    def string(offset):
        start = names + offset
        if not names <= start < len(buf):
            raise ValueError("CRI 目录字段名超出范围")
        return buf[start:buf.index(b"\0", start)]
    if string(table_name) != b"CRIUSF_DIR_STREAM":
        raise ValueError("未找到 CRI 文件目录")
    fields = {}
    col = 0
    pos = 32
    for _ in range(columns):
        if pos + 5 > rows:
            raise ValueError("CRI 目录字段已截断")
        flag, key = struct.unpack_from(">BI", buf, pos)
        pos += 5
        sizes = (1, 1, 2, 2, 4, 4, 8, 8, 4, 8, 4, 8)
        kind, storage = flag & 15, flag & 240
        if kind >= len(sizes) or storage not in (0x10, 0x30, 0x50):
            raise ValueError("不支持的 CRI 目录字段类型")
        size = sizes[kind]
        if storage == 0x30:
            pos += size
        elif storage == 0x50:
            fields[string(key)] = (col, size)
            col += size
    if col != stride or pos > rows or fields.get(b"filesize", (0, 0))[1] != 4 or fields.get(b"stmid", (0, 0))[1] != 4:
        raise ValueError("CRI 目录没有可识别的分流或大小字段")
    ids = [buf[rows + i * stride + fields[b"stmid"][0]:rows + i * stride + fields[b"stmid"][0] + 4] for i in range(count)]
    if sorted(ids) != [bytes(4), b"@SFV"]:
        raise ValueError("CRI 目录包含视频以外的流")
    offset = base + rows + ids.index(bytes(4)) * stride + fields[b"filesize"][0]
    if struct.unpack_from(">I", raw, offset)[0] != len(raw):
        raise ValueError("CRI 容器记录的文件大小不符")
    return offset


def _inspect_usm(path, item=None):
    """Walk the entire CRI container and compare the timestamp of every VP9 frame."""
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        if item:
            crc = zlib.crc32(raw) & 0xffffffff
            if len(raw) != item["size"] or crc != item["crc"] or crc != item["segment_crc"]:
                raise ValueError(f"剧情视频原件未通过资源清单核验：{item['name']}")
        original_hash = hashlib.sha256(raw).hexdigest()
        pos = 0
        timings = hashlib.sha256()
        frame_hashes = []
        video = None
        while pos < len(raw):
            if pos + 32 > len(raw):
                raise ValueError("截断的 USM 区块")
            tag, size = struct.unpack_from(">4sI", raw, pos)
            header_len, padding, channel, kind = raw[pos + 9], struct.unpack_from(">H", raw, pos + 10)[0], raw[pos + 12], raw[pos + 15]
            end = pos + 8 + size
            payload = pos + 8 + header_len
            if header_len < 24 or end > len(raw) or payload > end - padding:
                raise ValueError("USM 区块边界无效")
            if tag not in (b"CRID", b"@SFV") or channel != 0 or kind not in (0, 1, 2, 3):
                return None  # Audio, subtitle or another track needs a different editing strategy.
            if (pos == 0) != (tag == b"CRID") or (tag == b"CRID" and kind != 1):
                raise ValueError("USM 目录头不一致")
            if tag == b"@SFV" and kind == 0:
                if not video:
                    if payload + 32 > end - padding:
                        raise ValueError("缺少 IVF 视频头")
                    magic, version, length, codec, width, height, rate, scale, frames, _ = struct.unpack_from("<4sHH4sHHIIII", raw, payload)
                    if (magic, version, length, codec) != (b"DKIF", 0, 32, b"VP90") or min(width, height, rate, scale, frames) <= 0:
                        return None
                    video = dict(codec="VP9", width=width, height=height, fps_n=rate, fps_d=scale, frames=frames)
                    payload += length
                if payload + 12 > end - padding:
                    raise ValueError("USM 视频帧记录不完整")
                frame_len, stamp = struct.unpack_from("<IQ", raw, payload)
                if payload + 12 + frame_len != end - padding:
                    raise ValueError("USM 视频帧大小超出区块")
                timings.update(struct.pack("<Q", stamp) + raw[pos + 16:pos + 24])
                frame_hashes.append(hashlib.sha256(raw[payload + 12:end - padding]).digest())
            pos = end
        if not video or len(frame_hashes) != video["frames"]:
            raise ValueError("实际帧数与 USM 的声明不符")
        size_field = _file_size_field(raw)
        end_chunk = pos - 64
        if raw[end_chunk:end_chunk + 16] != b"@SFV\x00\x00\x008\x00\x18\x00\x00\x00\x00\x00\x02" or not raw[end_chunk + 32:].startswith(b"#CONTENTS END"):
            end_chunk = None
        return original_hash, video, timings.digest(), frame_hashes, (size_field, end_chunk)


def _fit_movie(src, dest, source, original_size):
    padding = original_size - src.stat().st_size
    if not 0 <= padding <= 65535 or padding % 32 or (padding and source[4][1] is None):
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        file = Path(work) / "movie.usm"
        shutil.copyfile(src, file)
        if digest(file) != source[0]:
            raise ValueError("国服剧情视频在构建期间更改")
        if padding:
            size_field, last = source[4]
            with file.open("r+b") as stream:
                stream.seek(size_field)
                stream.write(struct.pack(">I", original_size))
                stream.seek(last + 4)
                stream.write(struct.pack(">I", 56 + padding))
                stream.seek(last + 10)
                stream.write(struct.pack(">H", padding))
                stream.seek(0, 2)
                stream.write(bytes(padding))
        check = _inspect_usm(file)
        if file.stat().st_size != original_size or not check or check[1:4] != source[1:4]:
            raise ValueError("剧情视频重封装未通过分辨率、时间轴与逐帧字节校验")
        if dest.exists():
            if digest(dest) != check[0]:
                raise ValueError(f"剧情视频与其他模块输出冲突：{dest.name}")
        else:
            os.replace(file, dest)
        return check[0]


def build_story_videos(jp, cn, catalogs, stage_files, *, original_path=None, report=None, retained_packs=None):
    """Use catalogs/<builtin|active>/<JP|CN>; stage only explicitly localized video-only cinematics."""
    jp, cn, catalogs, stage = (Path(p).resolve() for p in (jp, cn, catalogs, stage_files))
    if any(stage.is_relative_to(d.parent) for d in (jp, cn)):
        raise ValueError("剧情视频暂存目录须位于两个游戏安装目录外")
    src_path = original_path or (lambda path: path)
    output = {}
    skipped = {}
    checks = {}
    discovered = {}
    for layer in ("builtin", "active"):
        for region, root in (("JP", jp), ("CN", cn)):
            paths, manifest, sha = _locations(root, catalogs / layer / region, region, layer)
            checks[manifest] = sha
            discovered[region, layer] = paths
    inspected = {}

    def inspect(path, item):
        key = path, item["size"], item["crc"], item["segment_crc"]
        if key not in inspected:
            inspected[key] = _inspect_usm(path, item)
        return inspected[key]

    for layer in ("builtin", "active"):
        for name, target in sorted(discovered["JP", layer].items()):
            if target["relative"] in (retained_packs or {}):
                skipped[name] = retained_packs[target["relative"]]
                continue
            donor = discovered["CN", layer].get(name)
            if not donor:
                continue
            baseline = inspect(Path(src_path(Path(target["path"]))), target)
            donor_file = Path(donor["path"])
            source = inspect(donor_file, donor)
            if not baseline or not source or baseline[1:3] != source[1:3]:
                skipped[name] = "视频轨、分辨率或时间轴不符"
                continue
            changed = sum(a != b for a, b in zip(baseline[3], source[3]))
            if not changed:
                continue
            rel = target["relative"]
            if rel in output:
                if output[rel]["stats"]["donor_sha256"] != source[0]:
                    raise ValueError(f"同一日服剧情包对应多个不同的国服版本：{name}")
                output[rel]["stats"]["layers"].append(layer)
                continue
            dest = stage / rel
            fitted = _fit_movie(donor_file, dest, source, target["size"])
            if not fitted:
                skipped[name] = {"reason": "国服完整视频不能以合法终块填充容纳于原槽",
                                 "jp_bytes": target["size"], "cn_bytes": donor["size"], "cn_file": donor["relative"]}
                continue
            stats = {**baseline[1], "layers": [layer], "name": name, "changed_frames": changed,
                     "audio_tracks": 0, "jp_bytes": target["size"], "cn_bytes": donor["size"],
                     "jp_manifest": target["version"], "cn_manifest": donor["version"], "donor_sha256": source[0]}
            output[rel] = dict(relative_path=rel, original_sha256=baseline[0], patched_sha256=fitted, kind="story_video", stats=stats)
    if any(digest(path) != sha for path, sha in checks.items()):
        raise ValueError("构建期间视频清单发生变化，请重新生成补丁")
    if report is not None:
        report.update(included=len(output), skipped=skipped)
    return list(output.values())
