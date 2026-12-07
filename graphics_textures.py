"""Replace reviewed stand-alone UI artwork while keeping Japanese object identities."""

import hashlib
import re
import struct
import tempfile
from pathlib import Path

from banner_artwork import is_main_banner, ui_picture_key, verify_event_title
from graphics_fitted_titles import (MAILBOX, MAINSTORY, MAINSTORY_MARGIN_BLOCKS,
                                   fit_mailbox_pixels, fit_mainstory_pixels)
from graphics_reviewed import (BANNER_CONTENT_PAIRS, HOME_CN, HOME_JP, HOME_NAMES, HOME_SPRITES, STANDALONE,
                               SURVEY_COMPONENTS, banner_content_pair, banner_is_current, compact_banner,
                               retained_outcome, segment_reader)
from local_catalog import _manifest, reader_command
from startup import serialized_objects
from static_ui import _checked, _checked_segment, _reader, _repack, _string, _unpack


SUFFIXES = tuple(
    [f"UI/Texture/Achievement/tex_achievement_text_{i}.png" for i in range(1, 6)]
    + [f"UI/Texture/Scenario/RaisingMain/tex_cul101010_trainshow_txt_{grade}.png"
       for grade in ("bad", "good", "perfect")]
    + [f"UI/Texture/Scenario_Cul104001/Tip/tex_104001_trainshow_txt_{grade}.png"
       for grade in ("bad", "good", "perfect")]
    + [f"UI/Texture/Scenario/RaisingMain/DayChange/tex_cul101010_transition_text_{i:02}.png" for i in range(6)]
    + [f"UI/Texture/Scenario_Cul104001/DayChange__Cul104001/tex_cul104001_transition_text_{i:02}.png" for i in range(6)]
    + [f"UI/Texture/EntrustMainBg/EntrustChapter/tex_dungeonentrust_chapter_logo_{i:02}.png" for i in range(1, 5)]
    + [f"UI/Texture/ActivityHeroTrial/tex_gameevents_charactorplay_maintitle01{suffix}.png"
       for suffix in ("", "_dark")]
    + [f"UI/Texture/ActivityStarLevel/tex_gameevents_starbornlevel_maintitle{suffix}.png"
       for suffix in ("", "_01", "_02", "_03", "_glow")]
    + [f"UI/Texture/Scenario/RaisingMain/tex_cul101010_trial02_text_{i:02}.png" for i in (1, 2)]
    + [f"UI/Texture/Scenario_Cul104001/RaisingMain/tex_cul104001_trial02_text_{i:02}.png" for i in (1, 2)]
    + ["UI/Texture/Scenario/EndCollection/tex_cul101010_endcolltion_bgtxt.png",
       "UI/Texture/Scenario/Settlement/tex_cul101010_end_word_02.png",
       "UI/Texture/Scenario_Cul104001/EndingsCollection_cul104001/tex_cul104001_endcolltion_biaoti.png",
       "UI/Texture/Scenario_Cul104001/Settlement_Cul104001/tex_cul104001_end_word_02.png",
       "UI/Texture/Dungeon/tex_dungeon_btn_start.png",
       "UI/Texture/Scenario_Cul104001/ChiyoWindows/tex_cul104001_window_word_01.png",
       "UI/Texture/Scenario/ActivityEntrance/tex_gameevents_huahuiyuanjie_title.png",
       "UI/Texture/AbyssMainInterface/tex_abyss_main_image_23.png",
       "UI/Texture/IllustrationBook/tex_illustratedbook_readings_bg_bookbanner02_1.png",
       "UI/Texture/ActivityReDungeon/tex_gameevents_zlzg_titleparts01.png"]
)

# These five sprites form a single event title, including its separate strokes.
TITLE_COMPONENTS = frozenset(s for s in SUFFIXES if "/ActivityStarLevel/" in s)
JP_ROOT = "Assets/ResourcesLang/jp/"
PUBLIC_TEXTURES = "Assets/ResourcesAssets/UI/Texture/"
NUMBERED_TITLES = re.compile(
    r"UI/Texture/(?:Achievement/tex_achievement_text_[0-9]+"
    r"|EntrustMainBg/EntrustChapter/tex_dungeonentrust_chapter_logo_[0-9]+)\.png"
)

_LOCATE = r"""
$pool = [AzurPromiliaJP2TC.Core.VStringPool]::new([AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($p.pool))
$mf = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($p.manifest)
$catalog = @(if ($p.discover) {
    for ($i = 0; $i -lt $pool.Count; $i++) {
        $name = $pool.GetString($i)
        if ($name -and $name.StartsWith($p.prefix, [StringComparison]::Ordinal) -and
            $name -match '\.(png|jpg|jpeg|tga|psd|webp|spriteatlas)$') {
            $suffix = $name.Substring($p.prefix.Length)
            if (!$p.carouselOnly -or $suffix.StartsWith("MainBanner/", [StringComparison]::OrdinalIgnoreCase) -or
                $suffix -cin $p.suffixes) { $suffix }
        }
    }
})
$selected = if ($p.discover) { $catalog } else { $p.suffixes }
$items = @(foreach ($suffix in $selected) {
    $match = $mf.FindAssetByPath($pool, $p.prefix + $suffix)
    if (!$match) { continue }
    $bundle, $pack = $match.Item1, $match.Item2
    $path = [AzurPromiliaJP2TC.Core.YooManifest]::ResolvePackFilePath($p.data,$mf.PackageName,$pack.Name,$p.active)
    if ($path) {
        @{key=$suffix; path=$path; size=$pack.Size; crc=$pack.Crc; offset=$bundle.Offset;
          slot=$bundle.Size; slot_crc=$bundle.Crc; version=$mf.Version}
    }
})
@{items=$items; catalog=$catalog} | ConvertTo-Json -Depth 4 -Compress
"""


def _locate(data, prefix, layer, resolver, *, suffixes=None, catalog=None):
    active = layer == "active"
    pool = _reader("pool", data=str(data), manifest=str(_manifest(data, "raw_base_package", layer)[0]), active=active)
    if not pool["path"]:
        return {}
    path = resolver(Path(pool["path"]).resolve())
    _checked(path, pool["size"], pool["crc"])
    result = reader_command(_LOCATE, {"data": data, "prefix": prefix, "active": active,
                                      "pool": path, "suffixes": list(SUFFIXES if suffixes is None else suffixes),
                                      "discover": catalog is not None, "carouselOnly": prefix == PUBLIC_TEXTURES,
                                      "manifest": _manifest(data, "default_package", layer)[0]})
    if catalog is not None:
        catalog.update(result["catalog"])
    return {item["key"]: item for item in result["items"]}


class UnsupportedArtwork(ValueError):
    pass


def _need(condition, reason):
    if not condition:
        raise UnsupportedArtwork(reason)


def _parts(work, nodes, node_path, image_name):
    """Accept a single v22 Texture2D, Sprite, AssetBundle and separate pixel node."""
    data = node_path.read_bytes()
    base, objects = serialized_objects(data)
    _need(sorted(obj[0] for obj in objects) == [28, 142, 213], "不是独立的单精灵纹理")
    nodes_pixel = [n for n in nodes if n["name"].endswith(".resS") and n["flags"] == 0]
    _need(len(nodes) == 2 and len(nodes_pixel) == 1, "纹理流不唯一")
    pixel_node = nodes_pixel[0]
    stream = work / f"{pixel_node['index']}.node"
    texture = next(o for o in objects if o[0] == 28)
    _, record, start, size = texture
    tex_name, after_name = _string(data, start, start + size)
    _need(tex_name == image_name and after_name+112 <= start+size, "纹理名称或结构变化")
    width, height, nbytes = struct.unpack_from("<3I", data, after_name + 8)
    stream_offset, stream_size = struct.unpack_from("<QI", data, after_name + 96)
    stream_name, end = _string(data, after_name + 108, start + size)
    _need(end == start + size and stream_name == f"archive:/{pixel_node['name'][:-5]}/{pixel_node['name']}"
          and stream_offset == 0 and nbytes == stream_size == pixel_node["length"], "像素流布局无法核对")
    _need(width and height, "图片尺寸为零")
    tex_id = struct.unpack_from("<q", data, record)[0]
    spr = next(o for o in objects if o[0] == 213)
    _, record, start, size = spr
    name, pos = _string(data, start, start + size)
    _need(name == HOME_SPRITES.get(image_name, image_name) and pos + 132 <= start + size, "精灵名称或结构变化")
    # In this Sprite layout the render-data key (atlas GUID and local ID) is
    # followed by an empty atlas-tag array, a null SpriteAtlas and the texture
    # references. The remaining render data contains the mesh and texture rect.
    refs = struct.unpack_from("<iiqiqiqi", data, pos + 84)
    _need(refs == (0, 0, 0, 0, tex_id, 0, 0, 0), "精灵还依赖其他图集或纹理")
    _need(struct.unpack_from("<I", data, pos+128)[0] == 1, "精灵子网格数目变化")
    return {"data": data, "base": base, "sprite": spr, "mesh": pos + 128,
            "geometry": data[pos:pos+60], "texture": data[texture[2]:after_name+108],
            "dimensions": [width, height], "format": struct.unpack_from("<i", data, after_name+24)[0], "stream": stream}


def _copy_geometry(target, donor):
    _need(target["geometry"] == donor["geometry"] and target["texture"] == donor["texture"],
          "两区纹理尺寸、格式或精灵坐标不一致")
    _, record, start, size = target["sprite"]
    _, _, cstart, csize = donor["sprite"]
    replacement = target["data"][start:target["mesh"]] + donor["data"][donor["mesh"]:cstart+csize]
    data = bytearray(target["data"])
    if len(replacement) <= size:
        data[start:start+size] = replacement.ljust(size, b"\0")
    else:
        data[start:start+size] = bytes(size)
        data.extend(bytes(-len(data) % 8))
        struct.pack_into("<Q", data, record + 8, len(data) - target["base"])
        data.extend(replacement)
        struct.pack_into(">Q", data, 24, len(data))
    struct.pack_into("<I", data, record+16, len(replacement))
    return bytes(data)


def _verify_sprite_metadata(target, candidate):
    # Only the file length and the Sprite object's data offset/length may change.
    # The original metadata includes the engine version, platform, type trees and object IDs.
    original = target["data"]
    record = target["sprite"][1]
    for start, end in ((0, 24), (32, record + 8), (record + 20, target["base"])):
        if candidate[start:end] != original[start:end]:
            raise ValueError("日服精灵的序列化版本、平台、类型树或对象元数据发生变化")


def _fit_slot_pixels(suffix, jp_segment, cn_segment, donor, pixels):
    if suffix == MAINSTORY:
        result = fit_mainstory_pixels(suffix, jp_segment, cn_segment, donor, pixels)
        if result is not None:
            compact, changed = result
            return compact, {"alpha_exact": True, "visible_rgb_exact": True,
                             "hidden_rgb_changed_pixels": changed, "protected_margin_pixels": 4 * MAINSTORY_MARGIN_BLOCKS}
    elif suffix == MAILBOX:
        result = fit_mailbox_pixels(suffix, jp_segment, cn_segment, donor, pixels)
        if result is not None:
            compact, error = result
            return compact, {"alpha_max_error": error, "rgb_exact": True}
    else:
        result = compact_banner(suffix, donor, pixels)
        if result is not None:
            compact, error = result
            return compact, {"rgb_max_error": error, "alpha_exact": True}
    return None


def _inventory_report(catalogs, outcomes):
    paths = sorted(set.union(*catalogs.values()))
    atlases = [path for path in paths if path.lower().endswith(".spriteatlas")]
    images = [path for path in paths if path not in atlases]
    rows = []
    counts = {}
    by_layer_counts = {layer: {} for layer in catalogs}
    for path in images:
        layers = {layer: outcomes[layer][path] for layer, paths_in_layer in catalogs.items() if path in paths_in_layer}
        statuses = {row["status"] for row in layers.values()}
        status = next(label for label in ("replaced", "skipped", "unreviewed", "identical", "reviewed") if label in statuses)
        counts[status] = counts.get(status, 0) + 1
        for layer, detail in layers.items():
            totals = by_layer_counts[layer]
            totals[detail["status"]] = totals.get(detail["status"], 0) + 1
        located_path = next((row["manifest_path"] for row in layers.values() if row.get("manifest_path")), None)
        rows.append({"path": located_path or (path if path.startswith("Assets/") else JP_ROOT + path),
                     "status": status, "layers": layers})
    return {"candidate_images": len(images), "png_candidates": sum(s.lower().endswith(".png") for s in images),
            "counts": counts, "by_layer": {layer: sum(path in paths_in_layer for path in images)
                                           for layer, paths_in_layer in catalogs.items()},
            "by_layer_counts": by_layer_counts, "images": rows, "atlas_paths": [JP_ROOT + path for path in atlases]}


def _shared_claims(jp, layers):
    """Reject conflicting owners or donors before changing a segment used by both layers."""
    owners = {}
    for layer, (_, targets, _) in layers.items():
        for suffix, item in targets.items():
            rel = Path(item["path"]).resolve().relative_to(jp).as_posix()
            owners.setdefault((rel, item["offset"], item["slot"]), []).append((layer, suffix))
    shared = {address: claims for address, claims in owners.items() if len(claims) > 1
              and any(name in layers[layer][0] for layer, name in claims)}
    conflicts = {}
    for address, claims in shared.items():
        if len({name for _, name in claims}) != 1:
            conflicts[address] = "多个逻辑图片共用日服同一资源段"
            continue
        targets = [layers[layer][1][name] for layer, name in claims]
        if len({(i["size"], i["crc"], i["slot_crc"]) for i in targets}) != 1:
            conflicts[address] = "日服各层清单对共享资源段的官方校验信息不同"
            continue
        sources = [layers[layer][2].get(name) for layer, name in claims]
        if not all(sources):
            conflicts[address] = "日服各层共用此资源段，但部分国服供体缺失"
            continue
        variants = {(i["path"], i["offset"], i["slot"], i["size"], i["crc"], i["slot_crc"]): i for i in sources}
        if len(variants) > 1 and len({hashlib.sha256(_checked_segment(i, Path)).digest()
                                      for i in variants.values()}) != 1:
            conflicts[address] = "日服各层共用此资源段，但国服各层对应的图片内容不同"
    return shared, conflicts


def _location(item):
    return (Path(item["path"]).resolve(), item["offset"], item["slot"], item["size"], item["crc"], item["slot_crc"])


def _banner_pair(suffix, binding, target, donor, jp_digest, cn_digest, parts):
    """Use the same decision for protected previews and writable Japanese containers."""
    if binding.get("explicit_conflict"):
        raise UnsupportedArtwork(binding.get("reason") or "两服活动配置冲突")
    if banner_is_current(suffix, target, donor, jp_digest, cn_digest):
        return "reviewed_segment", "两服完整资源段均与已核对的画面相同"
    left, right = parts()
    if suffix in BANNER_CONTENT_PAIRS and banner_content_pair(left, right) in BANNER_CONTENT_PAIRS[suffix]:
        return "reviewed_content", "两服纹理、精灵网格及完整像素分别与已核对的画面相同"
    # An unreviewed title may change only sampled pixels, never texture sampling, UV or the visible region.
    def render_layout(item):
        _, _, start, length = item["sprite"]
        return item["texture"], item["geometry"], item["data"][item["mesh"]:start + length]
    _need(render_layout(left) == render_layout(right), "两服纹理属性、取样区域或网格不同，无法只替换标题像素")
    if left["stream"].read_bytes() == right["stream"].read_bytes():
        return "identical_pixels", "两服使用相同像素及精灵取样区域"
    try:
        decision = verify_event_title(left, right, binding)
    except (ValueError, ImportError, OSError) as exc:
        raise UnsupportedArtwork(str(exc)) from exc
    return decision, "两服配置指向同一活动，标题 OCR 各自吻合，标题外像素一致"


def build_textures(jp, cn, stage_files, *, original_path=None, report=None, retained_packs=None, banner_bindings=None):
    """Stage standalone title/rating artwork and return one receipt per pack."""
    jp, cn, stage = (Path(p).resolve() for p in (jp, cn, stage_files))
    identity = lambda p: p
    resolver = original_path or identity
    if stage.is_relative_to(jp.parent) or stage.is_relative_to(cn.parent):
        raise ValueError("图片生成目录必须位于游戏安装目录外")
    stage.mkdir(parents=True, exist_ok=True)
    output = {}
    checked_addresses = {}
    catalogs = {}
    outcomes = {}
    path_conflicts = {}
    jp_paths = {}
    blocked_targets = {}
    bindings = {}
    pending = []
    incomplete_components = set()
    retained_components = {}
    jp_digest, cn_digest = segment_reader(resolver), segment_reader(identity)
    with tempfile.TemporaryDirectory(prefix="azp-images-") as tmp:
        root = Path(tmp)
        layers = {}
        for layer in ("active", "builtin"):
            bound = bindings[layer] = {ui_picture_key(s): b for s, b in (banner_bindings or {}).get(layer, {}).items()
                                       if ui_picture_key(s) and isinstance(b, dict)}
            catalog = catalogs[layer] = set()
            targets = _locate(jp, JP_ROOT, layer, resolver, catalog=catalog)
            manifest_paths = jp_paths[layer] = {name: JP_ROOT + name for name in targets}
            public_catalog = set()
            public = _locate(jp, PUBLIC_TEXTURES, layer, resolver, catalog=public_catalog,
                             suffixes=[s[len("UI/Texture/"):] for s in bound])
            catalog.update("UI/Texture/" + name for name in public_catalog)
            catalog.update(bound)
            for name, item in public.items():
                s = "UI/Texture/" + name
                if s in targets and _location(targets[s]) != _location(item):
                    reason = "日服公共目录与日语目录中存在不同的同名轮播图"
                    path_conflicts[layer, s] = reason
                    for alternate in (targets[s], item):
                        loc, off, slot, *_ = _location(alternate)
                        blocked_targets[loc.relative_to(jp).as_posix(), off, slot] = reason
                else:
                    targets[s] = item
                    manifest_paths.setdefault(s, PUBLIC_TEXTURES + name)
            home_catalog = set()
            home_targets = _locate(jp, HOME_JP, layer, resolver, catalog=home_catalog)
            targets.update({HOME_JP + name: item for name, item in home_targets.items()})
            catalog.update(HOME_JP + name for name in home_catalog if not name.lower().endswith(".spriteatlas"))
            selected = sorted(s for s in catalog if s in SUFFIXES or s in STANDALONE or NUMBERED_TITLES.fullmatch(s)
                              or is_main_banner(s) or s in bound)
            game_paths = [s for s in selected if not s.startswith(HOME_JP)]
            donors = _locate(cn, "Assets/ResourcesAssets/", layer, identity, suffixes=game_paths)
            regional = sorted(s for s in game_paths if s not in donors or is_main_banner(s) or s in bound)
            if regional:
                for s, item in _locate(cn, "Assets/ResourcesLang/chs/", layer, identity, suffixes=regional).items():
                    if s in donors and _location(donors[s]) != _location(item):
                        path_conflicts[layer, s] = "国服公共目录与中文目录中存在不同的同名轮播图"
                    else:
                        donors[s] = item
            home_donors = _locate(cn, HOME_CN, layer, identity, suffixes=sorted(HOME_NAMES.intersection(home_catalog)))
            donors.update({HOME_JP + name: item for name, item in home_donors.items()})
            layers[layer] = selected, targets, donors
        shared, conflicts = _shared_claims(jp, layers)
        conflicts.update(blocked_targets)
        for address, claims in shared.items():
            claim_bindings = [bindings[layer].get(name, {}) for layer, name in claims]
            if any(b != claim_bindings[0] for b in claim_bindings) or any(c in path_conflicts for c in claims):
                conflicts[address] = "同一日服资源段在不同层的活动关系、用途或素材来源不一致"
        for layer, (selected, targets, donors) in layers.items():
            catalog = catalogs[layer]
            results = outcomes[layer] = {s: retained_outcome(s, targets.get(s), jp_digest) for s in catalog}
            ready = set()
            preserved = set()
            for i, suffix in enumerate(selected):
                binding = bindings[layer].get(suffix, {})
                carousel = is_main_banner(suffix) or suffix in bindings[layer]
                detail = {"decision": "retained", "reason": "", "binding": binding}
                outcome = results[suffix] = {"carousel": detail} if carousel else {}
                if carousel and suffix in jp_paths[layer]:
                    outcome["manifest_path"] = jp_paths[layer][suffix]
                if suffix not in targets or suffix not in donors:
                    region = "日服" if suffix not in targets else "国服"
                    outcome.update(status="skipped", reason=f"{region}本层的官方清单或本机资源缺少对应图片")
                    detail["reason"] = outcome["reason"]
                    continue
                target, donor = targets[suffix], donors[suffix]
                path = Path(target["path"]).resolve()
                rel = path.relative_to(jp).as_posix()
                retained = (retained_packs or {}).get(rel)
                if retained:
                    outcome.update(status="skipped", reason=retained, retained_pack=rel)
                    preserved.add(suffix)
                    if not carousel:
                        continue
                off, slot = target["offset"], target["slot"]
                address = (rel, off, slot)
                conflict = conflicts.get(address) or path_conflicts.get((layer, suffix))
                if conflict:
                    outcome.update(status="skipped", reason=conflict)
                    detail["reason"] = conflict
                    continue
                if address in checked_addresses:
                    results[suffix] = checked_addresses[address].copy()
                    if carousel and suffix in jp_paths[layer]:
                        results[suffix]["manifest_path"] = jp_paths[layer][suffix]
                    if results[suffix]["status"] in ("replaced", "identical"):
                        ready.add(suffix)
                    continue
                checked_addresses[address] = outcome
                directory = root / f"{layer}-{i}-jp"
                other = root / f"{layer}-{i}-cn"
                loaded = []
                def load():
                    if not loaded:
                        try:
                            nodes, asset = _unpack(target, directory, resolver)
                            cnodes, casset = _unpack(donor, other, identity)
                        except ValueError as exc:
                            if "资源包内的 Unity 序列化节点不唯一" in str(exc):
                                raise UnsupportedArtwork(str(exc)) from exc
                            raise
                        try:
                            loaded.extend((nodes, asset, _parts(directory, nodes, asset, Path(suffix).stem),
                                           _parts(other, cnodes, casset, Path(suffix).stem)))
                        except (ValueError, struct.error) as exc:
                            raise UnsupportedArtwork(str(exc)) from exc
                    return loaded[2], loaded[3]
                try:
                    if carousel:
                        decision, reason = _banner_pair(suffix, binding, target, donor, jp_digest, cn_digest, load)
                        detail.update(decision=decision, reason=reason)
                        outcome["pairing"] = decision
                        if retained:
                            continue
                        if decision == "identical_pixels":
                            outcome.update(status="identical", reason=reason)
                            ready.add(suffix)
                            continue
                    left, right = load()
                    jnodes, jasset = loaded[:2]
                    serialized = left["data"] if carousel and decision == "event_title_ocr" else _copy_geometry(left, right)
                except (UnsupportedArtwork, struct.error) as exc:
                    detail["reason"] = str(exc)
                    outcome.update(status="skipped", reason=retained or str(exc))
                    continue
                pixels = right["stream"].read_bytes()
                if left["stream"].read_bytes() == pixels and left["data"] == serialized:
                    outcome.update(status="identical", reason="像素和精灵的网格及 UV 均相同")
                    ready.add(suffix)
                    continue
                jasset.write_bytes(serialized)
                left["stream"].write_bytes(pixels)
                for node in jnodes:
                    node["length"] = (directory / f"{node['index']}.node").stat().st_size
                checked = _parts(directory, jnodes, jasset, Path(suffix).stem)
                _verify_sprite_metadata(left, checked["data"])
                _, _, ss, n = checked["sprite"]
                _, _, ds, dn = right["sprite"]
                if checked["data"][checked["mesh"]:ss+n] != right["data"][right["mesh"]:ds+dn]:
                    raise ValueError("替换后的精灵网格和 UV 未通过回读")
                try:
                    segment = _repack(directory, jnodes, slot)
                except ValueError as exc:
                    if "超过清单为该资源预留的空间" not in str(exc):
                        raise
                    fallback = None if carousel and decision == "event_title_ocr" else _fit_slot_pixels(
                        suffix, directory / "segment", other / "segment", right, pixels)
                    if fallback is None:
                        outcome.update(status="skipped", reason="保留日服类型树及完整像素后超出资源段容量，没有适用的图片回退")
                        continue
                    compact, quality = fallback
                    left["stream"].write_bytes(compact)
                    try:
                        segment = _repack(directory, jnodes, slot)
                    except ValueError as retry_exc:
                        if "超过清单为该资源预留的空间" not in str(retry_exc):
                            raise
                        outcome.update(status="skipped", reason="保留日服类型树且限制逐像素误差后仍超出资源段容量")
                        continue
                    outcome.update(quality)
                pending.append((layer, suffix, address, path, target, segment, left["dimensions"]))
                outcome.update(status="replaced", rule=("event_title_ocr" if carousel and decision == "event_title_ocr"
                               else "reviewed" if suffix in SUFFIXES or suffix in STANDALONE else "numbered_family"))
                ready.add(suffix)
            for group in (TITLE_COMPONENTS, SURVEY_COMPONENTS):
                if preserved.intersection(group):
                    retained_components.setdefault(layer, set()).update(group)
                if group.intersection(catalog) and not group.issubset(ready | preserved):
                    incomplete_components.update(group)
    for group in (TITLE_COMPONENTS, SURVEY_COMPONENTS):
        for claims in shared.values():
            if any(name in group and name in retained_components.get(layer, ()) for layer, name in claims):
                for layer, name in claims:
                    if name in group:
                        retained_components.setdefault(layer, set()).update(group)
    for layer, results in outcomes.items():
        for path in (incomplete_components | retained_components.get(layer, set())).intersection(results):
            if results[path]["status"] == "replaced":
                results[path] = {"status": "skipped", "reason": "拼合标题的其他笔画或图层缺失或不兼容"}
    for layer, suffix, (rel, off, slot), path, target, segment, dimensions in pending:
        if suffix in incomplete_components or suffix in retained_components.get(layer, ()):
            continue
        original = _checked(resolver(path), target["size"], target["crc"])
        dest = stage / rel
        had_prior_stage = dest.exists() and rel not in output
        base = dest.read_bytes() if dest.exists() else original
        if len(base) != len(original) or base[off:off+slot] != original[off:off+slot]:
            raise ValueError("图片资源段与先前暂存的修改覆盖范围冲突")
        final = base[:off] + segment.ljust(slot, b"\0") + base[off+slot:]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(final)
        new_hash = hashlib.sha256(final).hexdigest()
        if hashlib.sha256(dest.read_bytes()).hexdigest() != new_hash:
            raise ValueError("暂存的图片资源包回读失败")
        entry = output.setdefault(rel, {"relative_path": rel, "original_sha256": hashlib.sha256(original).hexdigest(),
            "layer": layer, "kind":"texture", "version":target["version"], "segments":[],
            "stats":{"changed":0,"images":[]}})
        entry["patched_sha256"] = new_hash
        if had_prior_stage:
            entry["previous_staged_sha256"] = hashlib.sha256(base).hexdigest()
        entry["segments"].append([off,slot])
        entry["stats"]["images"].append({"path":suffix, "dimensions":dimensions})
        entry["stats"]["changed"] += 1
    if report is not None:
        report.update(_inventory_report(catalogs, outcomes))
    return list(output.values())
