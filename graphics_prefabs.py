"""Translate named textures inside multi-object UI prefabs without replacing prefab behaviour."""

from collections import defaultdict
from pathlib import Path
import struct
import tempfile

from graphics_reviewed import STANDALONE
from graphics_textures import JP_ROOT, NUMBERED_TITLES, SUFFIXES, UnsupportedArtwork, _locate, _need
from startup import serialized_objects
from static_ui import SegmentCapacityError, _checked, _repack, _string, _unpack
from translate import atomic_write, sha


SUNSET_LOGO = "Prefab/UI/ActivitySunSet/tex_game_events_langstring_word_logo.png"
SUNSET_SOURCE = "UI/Texture/ActiveSunSet/tex_game_events_langstring_word_logo.png"
# The official embedded copy uses an RGBA crop of the JP standalone BC3 title.
# These fingerprints cover dimensions, format, mip count and pixels of all three images.
REVIEWED_COPIES = {(SUNSET_LOGO, SUNSET_SOURCE): (
    "9e32ad79b05d489f9abbe349d2c9d3c13c66d21827e50808d4ce9a0748ff6796",
    "47a62be65d24189a6884b4ada377f26ebc7788481514cda97997f87a0b7fa81f",
    "b55766b89289c6f158db80aa4910fd422d7aa537a2d5c66bcf370cdc2a823e6f",
)}


def prefab_copy_sources(catalog):
    """Find embedded copies of translatable fixed artwork; ambiguous basenames cannot qualify."""
    standalone = defaultdict(list)
    for key in catalog:
        if key.startswith("UI/Texture/") and key.endswith(".png"):
            standalone[Path(key).name].append(key)
    copies = {}
    for key in sorted(catalog):
        if not key.startswith("Prefab/UI/") or not key.endswith(".png"):
            continue
        matches = standalone[Path(key).name]
        if len(matches) != 1:
            continue
        (source,) = matches
        if "/MainBanner/" not in source and (source in STANDALONE or source in SUFFIXES or NUMBERED_TITLES.fullmatch(source)):
            copies[key] = source
    return copies


def texture_fingerprint(data, header, pixels):
    return sha(data[header+8:header+32] + pixels)


def verified_copy(logical, reference, embedded_image, standalone_image, donor_image):
    if embedded_image == standalone_image:
        return True
    return (embedded_image, standalone_image, donor_image) == REVIEWED_COPIES.get((logical, reference))


def artwork_groups():
    sign = "Prefab/UI/ActivityNdaySign/titlewords/"
    source = "Assets/Arts/UI_FX/ActivityTask/Tex/"
    labels = {}
    for i, word in enumerate(("lai", "zi", "xing", "hai", "de", "lizeng"), 1):
        main = f"fx_ui_Nday_CN_Words_{i:02}"
        glow = f"fx_ui_Nday_Icon_mask_glow_{word}"
        for dest, donor in ((main, main), (glow, glow), (main + "_00", glow)):
            labels[sign + dest + ".png"] = source + donor + ".png"
    star = "tex_gameevents_starbornlevel_maintitle"
    titles = {f"Prefab/UI/ActivityStarLevel/{star}{s}.png":
              f"Assets/ResourcesAssets/UI/Texture/ActivityStarLevel/{star}{s}.png"
              for s in ("", "_01", "_02", "_03", "_glow")}
    effects = {}
    for variant, tail in (("60001", ""), ("60002", "_cul104001")):
        for word in ("outer", "star"):
            name = f"tex_vx_scenario_{word}{tail}.png"
            effects["Prefab/UI/pageActivityScenarioMain/" + name] = f"Assets/Arts/UI_FX/Activity/{variant}/Main/Tex/{name}"
    upgrade = "tex_vx_herofavor_word_upgrade.png"
    return [labels, titles, effects,
            {"Prefab/UI/pageHeroGiveGift/" + upgrade: "Assets/Arts/UI_FX/HeroGiveGift/Tex/" + upgrade},
            {SUNSET_LOGO: "Assets/ResourcesAssets/" + SUNSET_SOURCE}]


def texture(data, objects, stream_name, stream, name):
    items = []
    for cl, record, start, size in objects:
        if cl != 28:
            continue
        end = start + size
        label, h = _string(data, start, end)
        if label != name:
            continue
        _need(h + 112 <= end, "纹理结构发生变化")
        width, height, amount, stripped, fmt, mip = struct.unpack_from("<6I", data, h + 8)
        at, length = struct.unpack_from("<QI", data, h + 96)
        owner, tail = _string(data, h + 108, end)
        _need(tail == end and owner.rsplit("/", 1)[-1] == stream_name and amount == length and
              at + length <= len(stream) and width and height and mip == 1 and not stripped and
              fmt in (4, 10, 12, 28, 29), "纹理流、格式或分层不支持")
        items.append((h, struct.unpack_from("<q", data, record)[0], width, height, at, length))
    _need(len(items) == 1, "未找到唯一的同名纹理")
    return items[0]


def unpacked(item, folder):
    try:
        nodes, serialized = _unpack(item, folder, lambda x: x)
    except ValueError as exc:
        if str(exc) == "资源包内的 Unity 序列化节点不唯一":
            raise UnsupportedArtwork(str(exc)) from exc
        raise
    streams = [n for n in nodes if n["name"].endswith(".resS")]
    _need(len(streams) == 1, "预制体的像素流不唯一")
    stream = streams[0]
    pixels = folder / f"{stream['index']}.node"
    data = serialized.read_bytes()
    try:
        base, objects = serialized_objects(data)
    except ValueError as exc:
        raise UnsupportedArtwork(f"预制体序列化布局无法核实：{exc}") from exc
    return nodes, serialized, pixels, stream["name"], data, base, objects


_CHANNELS = b"\x00\x00\x00\x03" + bytes(12) + b"\x01\x00\x00\x02" + bytes(36)


def full_rect(obj, pos, tid, target_size, source_size):
    # These UI sprites have one 2D submesh, a centered pivot, no skin, physics
    # paths or atlas. A rectangular sprite avoids clipping donor glyph strokes
    # to the outline of the former Japanese letters.
    x, y, w, h, ox, oy, l, b, r, t, ppu, px, py = struct.unpack_from("<13f", obj, pos)
    _need((x, y, ox, oy, l, b, r, t) == (0,) * 8 and (w, h) == target_size and
          ppu > 0 and px == py == 0.5, "非居中或带边框的精灵")
    _need(struct.unpack_from("<iiqiqiqi", obj, pos + 84) == (0, 0, 0, 0, tid, 0, 0, 0), "精灵另有图集或引用")
    mesh = pos + 128
    _need(struct.unpack_from("<I", obj, mesh)[0] == 1, "精灵子网格数不受支持")
    cursor = mesh + 52
    nindices = struct.unpack_from("<I", obj, cursor)[0]
    cursor = (cursor + 4 + nindices + 3) & ~3
    vertices, channels = struct.unpack_from("<II", obj, cursor)
    _need(3 <= vertices <= 65535 and channels == 14 and
          obj[cursor+8:cursor+64] == _CHANNELS, "精灵顶点布局不受支持")
    cursor += 64
    data_len = struct.unpack_from("<I", obj, cursor)[0]
    tail = (cursor + 4 + data_len + 3) & ~3
    _need(len(obj) - tail == 68 and struct.unpack_from("<I", obj, tail)[0] == 0 and
          obj[tail+60:] == bytes(8) and struct.unpack_from("<I", obj, tail+36)[0] == 64,
          "精灵含物理轮廓、骨骼或其他打包布局")
    dw, dh = source_size
    dpi = ppu * max(1, dw / w, dh / h)
    rx, ry = dw / (2*dpi), dh / (2*dpi)
    prefix = bytearray(obj[:mesh])
    struct.pack_into("<2f", prefix, pos+8, dw, dh)
    struct.pack_into("<f", prefix, pos+40, dpi)
    result = prefix + struct.pack("<7I6f", 1, 0, 6, 0, 0, 0, 4, *([0.] * 6))
    result += struct.pack("<I6H", 12, 3, 0, 1, 2, 1, 0)
    result += struct.pack("<2I", 4, 14) + _CHANNELS + struct.pack("<I", 80)
    for vx, vy in ((-rx, ry), (rx, -ry), (rx, ry), (-rx, -ry)):
        result += struct.pack("<3f", vx, vy, 0)
    result += bytes(32)  # This sprite format computes UVs using the transform below.
    result += struct.pack("<I8fI5fII", 0, 0, 0, dw, dh, 0, 0, -1, -1, 64, dpi, dw/2, dpi, dh/2, 1, 0, 0)
    return result


def replace_targets(item, pairs, folder, donors, *, references=None):
    nodes, file, pixels, owner, original, _, objects = unpacked(item, folder)
    data = bytearray(original)
    stream = bytearray(pixels.read_bytes())
    original_stream = bytes(stream)
    changes = []
    prior_ranges = {}
    unparsed_reference = False
    for cl, rec, start, size in objects:
        if owner.encode() not in original[start:start + size]:
            continue
        if cl != 28:
            unparsed_reference = True
            continue
        end = start + size
        _, head = _string(original, start, end)
        if head + 112 > end or _string(original, head + 108, end)[1] != end:
            unparsed_reference = True
            continue
        old_at, amount = struct.unpack_from("<QI", original, head + 96)
        prior_ranges[head] = (old_at, old_at + amount)
    for logical, src in pairs:
        name = Path(logical).stem
        cdata, cstream, cowner, cobjs = donors[src]
        cn = texture(cdata, cobjs, cowner, cstream, Path(src).stem)
        jp = texture(original, objects, owner, original_stream, name)
        h, tid, w, ht, offset, length = jp
        ch, _, cw, cheight, coff, clen = cn
        source = cstream[coff:coff+clen]
        if references and logical in references:
            reference, fingerprint = references[logical]
            original_digest = texture_fingerprint(original, h, original_stream[offset:offset+length])
            _need(sorted(obj[0] for obj in cobjs) == [28, 142, 213], "国服对照图不是独立单精灵纹理")
            source_digest = texture_fingerprint(cdata, ch, source)
            _need(verified_copy(logical, reference, original_digest, fingerprint, source_digest),
                  "预制体图层与日服独立图的像素或纹理属性不一致，当前三份原图未经核实")
            _need(original_digest != source_digest, "预制体内已使用相同的纹理内容")
        if name.endswith("_00") and name.startswith("fx_ui_Nday_CN_Words_"):
            alias = texture(original, objects, owner, original_stream, Path(src).stem)
            _, _, aw, ah, aoff, alen = alias
            _need((aw, ah) == (w, ht) and original_stream[aoff:aoff+alen] == original_stream[offset:offset+length],
                  "日服动画的备用笔画已与对应发光图分离")
        exclusive_range = (not unparsed_reference and h in prior_ranges and
                           all(k == h or hi <= offset or lo >= offset+length for k, (lo, hi) in prior_ranges.items()))
        if exclusive_range:
            stream[offset:offset+length] = bytes(length)
        if exclusive_range and clen <= length:
            new_at = offset
            stream[offset:offset+clen] = source
        else:
            stream.extend(bytes(-len(stream) % 16))
            new_at = len(stream)
            stream.extend(source)
        data[h+8:h+32] = cdata[ch+8:ch+32]
        struct.pack_into("<QI", data, h+96, new_at, clen)
        sprites = []
        for cl, rec, start, size in objects:
            if cl != 213:
                continue
            label, pos = _string(original, start, start + size)
            if label == name:
                sprites.append((rec, start, size, pos))
        _need(len(sprites) <= 1, "存在无法区分的同名精灵")
        for rec, start, size, pos in sprites:
            replacement = full_rect(original[start:start+size], pos-start, tid, (w, ht), (cw, cheight))
            _need(len(replacement) <= size, "新精灵超出原对象分配")
            data[start:start+size] = replacement.ljust(size, b"\0")
            struct.pack_into("<I", data, rec+16, len(replacement))
        changes.append((name, source, (cw, cheight)))
    checked_objects = serialized_objects(data)[1]
    for name, source, dims in changes:
        _, _, w, h, at, size = texture(data, checked_objects, owner, stream, name)
        _need((w,h) == dims and stream[at:at+size] == source, "预制体内文字像素回读失败")
    file.write_bytes(data)
    pixels.write_bytes(stream)
    for n in nodes:
        n["length"] = (folder / f"{n['index']}.node").stat().st_size
    return _repack(folder, nodes, item["slot"])


def build_prefabs(jp, cn, stage_files, report, *, retained_packs=None):
    configured = artwork_groups()
    wanted = {k for g in configured for k in g}
    prefix = "Assets/ResourcesAssets/"
    retained_packs = retained_packs or {}
    edits = {}
    outcomes = {}
    with tempfile.TemporaryDirectory(prefix="azp-prefabs-") as tmp:
        root = Path(tmp)
        for layer in ("active", "builtin"):
            catalog = set()
            dests = _locate(jp, JP_ROOT, layer, lambda p:p, catalog=catalog)
            copies = prefab_copy_sources(catalog)
            discovered = defaultdict(dict)
            for name, ref in copies.items():
                if name not in wanted and name in dests:
                    d = dests[name]
                    discovered[d["path"], d["offset"], d["slot"]][name] = prefix + ref
            groups = [*configured, *discovered.values()]
            source_names = {v for g in groups for v in g.values()}
            sources = _locate(cn, "", layer, lambda p:p, suffixes=sorted(source_names))
            missing = sorted({ref for ref in copies.values() if prefix + ref in source_names and prefix + ref not in sources})
            if missing:
                localized = _locate(cn, "Assets/ResourcesLang/chs/", layer, Path, suffixes=missing)
                sources.update({prefix + ref: item for ref, item in localized.items()})
            for group_id, group in enumerate(groups):
                if not group.keys() & dests.keys():
                    continue
                paths = list(group)
                physical = [Path(dests[k]["path"]).relative_to(jp).as_posix() for k in group if k in dests]
                protected = next((name for name in physical if name in retained_packs), None)
                if protected:
                    outcomes[layer, group_id] = (paths, f"同组目标位于保留的日服资源包：{protected}")
                    continue
                if not group.keys() <= dests.keys() or not set(group.values()) <= sources.keys():
                    outcomes[layer, group_id] = (paths, "缺少同组日服或国服组件")
                    continue
                by_slot = defaultdict(list)
                cache = {}
                donors = {}
                references = {}
                changes = {}
                try:
                    for k, v in group.items():
                        d, s = dests[k], sources[v]
                        if k == SUNSET_LOGO or k not in wanted:
                            ref = copies.get(k)
                            _need(ref in dests, "缺少唯一的同名日服独立对照图")
                            _, _, pixels, owner, data, _, objs = unpacked(dests[ref], root / f"{layer}-{group_id}-ref-{len(references)}")
                            _need(sorted(o[0] for o in objs) == [28, 142, 213], "日服对照图不是独立单精灵纹理")
                            stream = pixels.read_bytes()
                            h, _, _, _, at, size = texture(data, objs, owner, stream, Path(ref).stem)
                            references[k] = ref, texture_fingerprint(data, h, stream[at:at+size])
                        address = d["path"], d["offset"], d["slot"]
                        by_slot[address].append((k, v))
                        ck = s["path"], s["offset"]
                        if ck not in cache:
                            _, _, pix, owner, raw, _, obj = unpacked(s, root / f"{layer}-{group_id}-src-{len(cache)}")
                            cache[ck] = raw, pix.read_bytes(), owner, obj
                        donors[v] = cache[ck]
                    for idx, (addr, pairs) in enumerate(by_slot.items()):
                        target = dests[pairs[0][0]]
                        segment = replace_targets(target, pairs, root / f"{layer}-{group_id}-jp-{idx}", donors,
                                                  references=references)
                        if addr in edits:
                            _, previous, names = edits[addr]
                            _need(previous == segment and set(names) == {k for k, _ in pairs},
                                  "两层共用同一资源段，但对应内容不同，已保留优先的热更层")
                            continue
                        changes[addr] = (target, segment, [name for name, _ in pairs])
                except (UnsupportedArtwork, struct.error, SegmentCapacityError) as exc:
                    outcomes[layer, group_id] = (paths, str(exc))
                    continue
                edits.update(changes)
                outcomes[layer, group_id] = (paths, None)
    report["groups"] = [{"layer": layer, "paths": paths, "reason": reason}
                        for (layer, _), (paths, reason) in outcomes.items()]
    entries = []
    for (path, off, slot), (target, segment, paths) in edits.items():
        physical = Path(path)
        rel = physical.relative_to(jp).as_posix()
        dest = stage_files / rel
        original = _checked(physical, target["size"], target["crc"])
        before = dest.read_bytes() if dest.is_file() else original
        if len(before) != len(original) or before[off:off+slot] != original[off:off+slot]:
            raise ValueError("预制体文字与其他模块修改了同一资源段")
        patched = before[:off] + segment.ljust(slot, b"\0") + before[off+slot:]
        atomic_write(dest, patched)
        entries.append({"relative_path": rel, "original_sha256": sha(original), "previous_staged_sha256": sha(before),
                        "patched_sha256": sha(patched), "kind": "prefab", "stats": {"images": paths, "segment": [off,slot]}})
    return entries
