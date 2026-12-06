"""Read-only checks for the installed regional YooAsset catalogs and downloads."""

import hashlib
from pathlib import Path
import re


PACKAGES = ("raw_base_package", "raw_streaming_package", "default_package", "static_package")
CATALOG_SUFFIXES = {".bytes", ".hash", ".version"}
TARGET_PACK = re.compile(
    r"(?:StreamingAssets/\.res/(?P<builtin>[a-z0-9_]+_package)/"
    r"|\.res/(?P<cache>[a-z0-9_]+_package)/BundleFiles/)(?P<stem>[A-Za-z0-9_-]+)\.r"
)


def _select(directory, package):
    by_stem = {}
    family = None
    for path in directory.glob(f"*_{package}_*"):
        if path.suffix not in CATALOG_SUFFIXES:
            continue
        match = re.fullmatch(rf"(.+)_{re.escape(package)}_([0-9]+)", path.stem)
        if not match or family is not None and family != match[1]:
            raise ValueError(f"同一目录中的清单名称或发布系列无法判定：{directory}，{path.name}")
        family = match[1]
        by_stem.setdefault((int(match[2]), path.stem), set()).add(path.suffix)
    if not by_stem:
        return None
    newest = max(revision for revision, _ in by_stem)
    chosen = [stem for revision, stem in by_stem if revision == newest]
    if len(chosen) != 1:
        raise ValueError(f"目录中有多个同版本清单：{directory}，版本 {newest}")
    stem = chosen[0]
    suffixes = by_stem[(newest, stem)]
    required = {".bytes", ".hash"}
    if any(".version" in names for names in by_stem.values()):
        required.add(".version")
    missing = required - suffixes
    if missing:
        raise ValueError(f"最新版资源清单尚未下载完整：{directory / stem}，缺少 {', '.join(sorted(missing))}")
    return tuple(directory / (stem + suffix) for suffix in sorted(suffixes))


def _selection(data_dir, package, layer):
    if layer == "active":
        paths = _select(data_dir / ".res" / package / "ManifestFiles", package)
        if paths:
            return paths
    elif layer != "builtin":
        raise ValueError(f"未知资源层：{layer}")
    paths = _select(data_dir / "StreamingAssets/.res" / package, package)
    if not paths:
        raise ValueError(f"{data_dir} 中缺少 {package} 的{layer}层清单")
    return paths


def _read_exact(stream, size):
    value = stream.read(size)
    if len(value) != size:
        raise ValueError("清单头被截断")
    return value


def _text_field(stream):
    size = int.from_bytes(_read_exact(stream, 2), "little")
    return _read_exact(stream, size).decode("utf-8")


def _verify_header(stream, package, revision):
    if _read_exact(stream, 4) != b"OOY\x00":
        raise ValueError("未知清单文件头")
    fmt = _text_field(stream)
    if fmt != "2.3.1":
        raise ValueError(f"尚未验证的清单格式 {fmt!r}")
    _read_exact(stream, 11)  # flags, filename style and bundle type
    _text_field(stream)  # build pipeline
    internal_pkg, internal_rev = _text_field(stream), _text_field(stream)
    if (internal_pkg, internal_rev) != (package, revision):
        raise ValueError(f"清单自报 {internal_pkg}/{internal_rev}，文件名为 {package}/{revision}")


def file_stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _verified_hashes(paths, package):
    catalog, hash_file, *markers = paths  # .bytes, .hash and optional .version
    revision = catalog.stem.rsplit("_", 1)[1]
    before = {path: file_stamp(path) for path in paths}
    sha256, md5 = hashlib.sha256(), hashlib.md5()
    with catalog.open("rb") as stream:
        try:
            _verify_header(stream, package, revision)
        except ValueError as exc:
            raise ValueError(f"{catalog}：{exc}") from exc
        stream.seek(0)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha256.update(block)
            md5.update(block)
    hash_bytes = hash_file.read_bytes()
    if md5.hexdigest().encode("ascii") != hash_bytes.strip().lower():
        raise ValueError(f"清单内容与发布的 .hash 不匹配：{catalog}")
    result = {catalog: sha256.hexdigest(), hash_file: hashlib.sha256(hash_bytes).hexdigest()}
    for marker in markers:
        raw = marker.read_bytes()
        if raw.strip() != revision.encode("ascii"):
            raise ValueError(f"版本指示文件的内容与清单版本 {revision} 不一致：{marker}")
        result[marker] = hashlib.sha256(raw).hexdigest()
    if any(file_stamp(path) != previous for path, previous in before.items()):
        raise ValueError(f"读取期间资源清单已变化，请完成更新后重试：{catalog}")
    return result, before


def selected_manifest(data_dir, package, layer):
    """Return the selected .bytes path and its verified SHA-256 for one layer."""
    data_dir = Path(data_dir)
    paths = _selection(data_dir, package, layer)
    hashes, _ = _verified_hashes(paths, package)
    if _selection(data_dir, package, layer) != paths:
        raise ValueError(f"读取期间 {package} 的{layer}层新增或切换了资源清单")
    return paths[0], hashes[paths[0]]


def catalog_hashes(data_dir, region="JP"):
    """Snapshot consumed catalogs relative to *_Data as a JSON-ready path/SHA-256 map."""
    data_dir = Path(data_dir)
    if region not in {"JP", "CN"}:
        raise ValueError(f"未知地区：{region}")
    layers = [(pkg, layer) for pkg in PACKAGES for layer in ("builtin", "active")]
    chosen = {(pkg, layer): _selection(data_dir, pkg, layer) for pkg, layer in layers}
    hashes, stamps = {}, {}
    for (pkg, _), paths in chosen.items():
        if paths[0] not in hashes:
            found, seen = _verified_hashes(paths, pkg)
            hashes.update(found)
            stamps.update(seen)
    if (any(_selection(data_dir, pkg, layer) != paths for (pkg, layer), paths in chosen.items())
            or any(file_stamp(path) != previous for path, previous in stamps.items())):
        raise ValueError(f"{region} 在核对期间更新了资源清单，请完成更新后重试")
    return {p.relative_to(data_dir).as_posix(): hashes[p] for p in sorted(hashes)}


def download_snapshot(data_dir, entries):
    """Capture each registered target's partial downloads without reading their payloads."""
    data_dir = Path(data_dir)
    downloads = {}
    for entry in entries:
        name = entry["path"] if isinstance(entry, dict) else str(entry)
        name = name.replace("\\", "/")
        if name == "resources.assets":
            continue
        match = TARGET_PACK.fullmatch(name)
        if not match:
            raise ValueError(f"待检查资源路径无效：{name}")
        folder = data_dir / ".res" / (match["builtin"] or match["cache"]) / "TempFiles"
        for suffix in (".part", ".r.part"):
            path = folder / (match["stem"] + suffix)
            try:
                stamp = file_stamp(path)
            except FileNotFoundError:
                continue
            downloads.setdefault(name, {})[path.relative_to(data_dir).as_posix()] = stamp
    return downloads


def target_partials(data_dir, entries):
    return sorted({path for group in download_snapshot(data_dir, entries).values() for path in group})


def ensure_no_target_downloads(data_dir, entries):
    conflicts = target_partials(data_dir, entries)
    if conflicts:
        raise ValueError("待写入的资源包有未完成的热更下载，已暂停本工具的文件操作。请从日服官方启动器续传，"
                         "如需在游戏内下载，完成更新后退出游戏及托盘启动器，再执行「意外热更后恢复」。"
                         "请保留下载分片和本地还原备份：" + "、".join(conflicts))
