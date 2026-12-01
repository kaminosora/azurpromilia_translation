"""Read-only inventory of installed client resources. No game payloads are exported."""

import itertools
import json
import os
import re
from pathlib import Path


def _package_names(root):
    if not root.is_dir():
        return set()
    return {child.name for child in root.iterdir() if child.is_dir() and child.name.endswith("_package")}


def _sizes(root):
    if not root.is_dir():
        return {}
    with os.scandir(root) as entries:
        return {
            entry.name: entry.stat(follow_symlinks=False).st_size
            for entry in entries
            if entry.name.lower().endswith(".r") and entry.is_file(follow_symlinks=False)
        }


def _revisions(manifests, package):
    # More than one revision can exist in a download cache. Listing all of them
    # avoids treating an old local manifest as the version used by the server.
    pattern = re.compile(r".+_" + re.escape(package) + r"_([0-9][0-9A-Za-z._-]{0,63})\.bytes")
    return sorted({m[1] for p in manifests.glob("*.bytes") if (m := pattern.fullmatch(p.name))})


def _version(data_dir):
    root = data_dir.parent
    for candidate in (root / "_index" / "version", root / "game-launcher-config.json"):
        if candidate.is_file() and candidate.stat().st_size < 128 * 1024:
            info = json.loads(candidate.read_text(encoding="utf-8-sig"))
            version = info.get("version") if isinstance(info, dict) else None
            if isinstance(version, str) and re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", version):
                return version
    return None


def _region(data_dir):
    built_root, cache_root = data_dir / "StreamingAssets" / ".res", data_dir / ".res"
    packages = {}
    union = {}
    for name in sorted(_package_names(built_root) | _package_names(cache_root)):
        built_dir, cache_dir = built_root / name, cache_root / name
        built, cached = _sizes(built_dir), _sizes(cache_dir / "BundleFiles")
        combined = {**built, **cached}
        union.update({(name, filename): size for filename, size in combined.items()})
        packages[name] = {
            "builtin_revisions": _revisions(built_dir, name),
            "cache_revisions": _revisions(cache_dir / "ManifestFiles", name),
            "builtin_files": len(built),
            "builtin_bytes": sum(built.values()),
            "cache_files": len(cached),
            "cache_bytes": sum(cached.values()),
            "both_layers": len(built.keys() & cached.keys()),
        }
    report = {
        "installed": data_dir.is_dir(),
        "client_version": _version(data_dir) if data_dir.is_dir() else None,
        "packages": packages,
        "unique_package_filenames": len(union),
    }
    for field in ("builtin_files", "builtin_bytes", "cache_files", "cache_bytes"):
        report[field] = sum(package[field] for package in packages.values())
    for field in ("builtin_revisions", "cache_revisions"):
        report[field] = sorted({rev for package in packages.values() for rev in package[field]})
    return report, union


def inventory(data_dirs: dict[str, Path]) -> dict:
    """Report versions, file counts and cross-region filename/size overlap.

    Counts describe .r files physically present. Bundle identity and logical
    text keys cannot be inferred from these statistics.
    """
    if set(data_dirs) != {"JP", "CN"}:
        raise ValueError("资源统计需要日服和国服两个安装路径")
    regions = {}
    files = {}
    for code, data_dir in data_dirs.items():
        regions[code], files[code] = _region(Path(data_dir))
    overlap = {}
    for left, right in itertools.combinations(sorted(files), 2):
        a, b = files[left], files[right]
        shared = a.keys() & b.keys()
        overlap[f"{left}-{right}"] = {
            "same_package_and_filename": len(shared),
            "also_same_size": sum(a[key] == b[key] for key in shared),
            "left_only": len(a) - len(shared),
            "right_only": len(b) - len(shared),
        }
    return {
        "regions": regions,
        "overlap": overlap,
        "gameplay_text_mappings_verified_by_inventory": 0,
    }
