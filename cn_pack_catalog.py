"""Select only the CN installation files consumed by the native translation builders."""

from pathlib import Path
import tempfile

from banner_artwork import is_main_banner
from banner_catalog_binding import banner_picture_paths
from game_fonts import locate as locate_fonts
from gametables import StringPool
from graphics_atlas_fit import LABELS
from graphics_atlases import REVIEWED
from graphics_media import _locations as locate_movies
from graphics_prefabs import artwork_groups
from graphics_reviewed import HOME_CN, HOME_JP, HOME_NAMES, STANDALONE
from graphics_textures import NUMBERED_TITLES, SUFFIXES, _locate
from local_catalog import prepare
from static_ui import _locations as locate_static
from translate import TARGET, data_dir
from version_preflight import catalog_hashes, ensure_no_target_downloads


def catalog_texture_names(pool, configured_pictures):
    names = set(configured_pictures)
    for i in range(pool.count):
        value = pool.text(i)
        if not value:
            continue
        for prefix in ("Assets/ResourcesAssets/", "Assets/ResourcesLang/chs/"):
            if value.startswith(prefix):
                suffix = value[len(prefix):]
                if NUMBERED_TITLES.fullmatch(suffix) or is_main_banner(suffix):
                    names.add(suffix)
    return names


def select_files(cn, *, progress=print):
    """Return (root, active version, relative file -> expected integrity fields, snapshot)."""
    root = data_dir(Path(cn), "CN")
    manifests = catalog_hashes(root, "CN")
    files = {name: {"sha256": h} for name, h in manifests.items()}
    files[TARGET] = {}
    versions = {}

    def register(item):
        rel = Path(item["path"]).resolve().relative_to(root).as_posix()
        check = {"size": item["size"], "crc": item["crc"]}
        if files.setdefault(rel, check) != check:
            raise ValueError(f"国服资源在不同清单中的校验信息冲突：{rel}")

    base = "Assets/ResourcesAssets/"
    localized = "Assets/ResourcesLang/chs/"
    atlases = {f"UI/Atlas/{name}.spriteatlas" for name in REVIEWED.keys() | LABELS.keys()}
    effects = {path for group in artwork_groups() for path in group.values()}
    titles = set(SUFFIXES) | {s for s in STANDALONE if not s.startswith(HOME_JP)}
    with tempfile.TemporaryDirectory(prefix="azp-donor-catalog-") as tmp:
        for layer in ("active", "builtin"):
            progress(f"正在读取国服{'热更' if layer == 'active' else '内置'}资源清单…", flush=True)
            catalog = Path(tmp) / layer
            meta = prepare(root, "CN", layer, catalog, allow_missing_table=layer == "builtin")
            versions[layer] = str(meta["table"]["version"])
            for key in ("table", "pool"):
                entry = meta[key]
                if not entry.get("missing"):
                    files[entry["path"]] = {"sha256": entry["sha256"]}
            for item in locate_static(root, "chs", layer, Path).values():
                register(item)
            for item in locate_fonts(root, layer, catalog, "chs").values():
                register(item)
            movies, _, _ = locate_movies(root, catalog, "CN", layer)
            for item in movies.values():
                register(item)
            pool = StringPool((catalog / "pool.bin").read_bytes())
            configured = [] if meta["table"].get("missing") else banner_picture_paths(catalog)
            names = titles | catalog_texture_names(pool, configured)
            # Keep both catalog namespaces available to the original game's fallback lookup.
            for prefix, wanted in ((base, names | atlases), (localized, names),
                                   (HOME_CN, HOME_NAMES), ("", effects)):
                for item in _locate(root, prefix, layer, Path, suffixes=sorted(wanted)).values():
                    register(item)
    ensure_no_target_downloads(root, [k for k in files if k.endswith(".r")])
    if manifests != catalog_hashes(root, "CN"):
        raise ValueError("国服在筛选文件期间完成了热更，请重新导出")
    return root, versions["active"], files, manifests
