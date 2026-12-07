"""Transfer named, isolated BC3 regions between corresponding Unity SpriteAtlas assets."""

from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
import math
from pathlib import Path
import struct
import tempfile

from graphics_textures import _locate
from startup import serialized_objects
from static_ui import _checked, _repack, _string, _unpack


REVIEWED = {
    "BattleSettle": ("tex_battlefailed_word_title",),
    "Common": ("tex_common_ui_item_bg_xy1", "tex_common_ui_item_bg_xy2", "tex_common_ui_item_bg_xy3",
               "tex_common_icon_raritycsqrtd-tag1", "tex_item_word_get"),
    "HomeProduct": ("tex_home_production_word_lq",),
    "MultiCoopTask": ("tex_chat_btn_friendbutton11_s",),
    "MainCity": ("tex_mainui_word_huode",),
    "PetEvo": ("tex_QBJH_jhtext", "tex_QBJH_THtext"),
    "PetGet": ("tex_petget_word_get",),
    "PetGene": ("tex_petdnamutation_word_tubian", "tex_petdnamutation_word_xin"),
    "Satiety": ("tex_petdiningtable_icon_rukou",),
    "Scenario": (*[f"tex_cul101010form_word_{n:02}" for n in range(1, 6)],
                 *[f"tex_cul101010_end_word_{n:02}" for n in (3, 4, 5)],
                 "tex_cul101010_startpage01_flowerbtn_parts03", "tex_cul101010_endend_hz_5_01",
                 "tex_cul101010_skill_word_01"),
    "Scenario_Cul104001": (*[f"tex_cul104001form_word_{n:02}" for n in range(1, 6)],
                           "tex_cul104001_endend_hz_wu02"),
    "Wishlist": ("tex_homewishlist_icon_completed",),
}


def _require(test, reason):
    if not test:
        raise ValueError(reason)


@dataclass(frozen=True)
class Region:
    rect: tuple
    offset: tuple
    atlas_offset: tuple
    uv: tuple
    scale: float
    flags: int
    key: bytes
    position: int

    def blocks(self, *, padding=0):
        x, y, w, h = self.rect
        return (math.floor((x-padding) / 4), math.floor((y-padding) / 4),
                math.ceil((x+w+padding) / 4), math.ceil((y+h+padding) / 4))


@dataclass(frozen=True)
class TexturePage:
    path: Path
    offset: int
    length: int

    def read_bytes(self):
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            data = stream.read(self.length)
        _require(len(data) == self.length, "图集纹理页数据不完整")
        return data

    def write_bytes(self, data):
        _require(len(data) == self.length, "图集纹理页大小发生变化")
        with self.path.open("r+b") as stream:
            stream.seek(self.offset)
            _require(stream.write(data) == self.length, "图集纹理页未完整写入")


def _texture_page(data, tex, stream, folder):
    end = tex[2] + tex[3]
    _, pos = _string(data, tex[2], end)
    _require(pos + 112 <= end, "纹理描述不完整")
    w, h, size, _, fmt, mips = struct.unpack_from("<6I", data, pos + 8)
    off, n = struct.unpack_from("<QI", data, pos + 96)
    filename, pos = _string(data, pos + 108, end)
    _require(pos == end and fmt == 12 and mips == 1 and w > 0 and h > 0 and
             w % 4 == h % 4 == 0 and w * h == size == n and off + n <= stream["length"] and
             filename.rsplit("/", 1)[-1] == stream["name"], "仅支持单层、完整的 BC3 图集纹理页")
    return w, h, TexturePage(folder / f"{stream['index']}.node", off, n)


def _atlas(nodes, folder, node, name, *, page_labels=()):
    data = node.read_bytes()
    _, objects = serialized_objects(data)
    textures = [o for o in objects if o[0] == 28]
    _require(textures and sorted(o[0] for o in objects if o[0] != 28) == [142, 687078895] and
             (len(textures) == 1 or page_labels), "不支持多纹理或额外对象的图集")
    streams = [n for n in nodes if n["flags"] == 0 and n["name"].endswith(".resS")]
    _require(len(nodes) == 2 and len(streams) == 1, "图集没有独立且唯一的像素流")
    stream = streams[0]
    pages = {struct.unpack_from("<q", data, tex[1])[0]: _texture_page(data, tex, stream, folder) for tex in textures}
    _require(len(pages) == len(textures), "图集纹理对象 ID 重复")
    ranges = sorted((p.offset, p.offset + p.length) for _, _, p in pages.values())
    _require(ranges[0][0] == 0 and ranges[-1][1] == stream["length"]
             and all(a[1] == b[0] for a, b in zip(ranges, ranges[1:])), "图集各纹理页有重叠或空隙")
    atlas = next(o for o in objects if o[0] == 687078895)
    end = atlas[2] + atlas[3]
    logical, pos = _string(data, atlas[2], end)
    _require(logical == name, "图集名称不匹配")
    count = struct.unpack_from("<I", data, pos)[0]
    _require(0 < count <= (end - pos) // 112, "精灵索引数量无效")
    pos += 4
    for _ in range(count):
        file_id, pid = struct.unpack_from("<iq", data, pos)
        _require(file_id > 0 and pid != 0, "图集内精灵不是外部资源引用")
        pos += 12
    _require(struct.unpack_from("<I", data, pos)[0] == count, "名称表与精灵数量不一致")
    pos += 4
    names = []
    for _ in range(count):
        key, pos = _string(data, pos, end)
        names.append(key)
    _require(struct.unpack_from("<I", data, pos)[0] == count, "渲染表与名称数量不一致")
    pos += 4
    regions = []
    owners = []
    keys = set()
    for _ in names:
        key = data[pos:pos+24]
        refs = struct.unpack_from("<iqiq", data, pos + 24)
        rect = struct.unpack_from("<4f", data, pos + 48)
        offset = struct.unpack_from("<2f", data, pos + 64)
        atlas_offset = struct.unpack_from("<2f", data, pos + 72)
        uv = struct.unpack_from("<4f", data, pos + 80)
        scale, flags, secondary = struct.unpack_from("<fII", data, pos + 96)
        x, y, rw, rh = rect
        texture_id = refs[1]
        _require(key not in keys and texture_id in pages and refs == (0, texture_id, 0, 0) and secondary == 0,
                 "存在重复渲染键、分离透明纹理或辅助纹理")
        w, h, _ = pages[texture_id]
        _require(all(math.isfinite(v) for v in (*rect, *offset, *atlas_offset, *uv, scale)) and
                 0 <= x <= x+rw <= w+.001 and 0 <= y <= y+rh <= h+.001, "精灵范围超出像素流")
        keys.add(key)
        owners.append(texture_id)
        regions.append(Region(rect, offset, atlas_offset, uv, scale, flags, key, pos))
        pos += 108
    _, pos = _string(data, pos, end)
    _require(pos+4 == end and data[pos:end] == bytes(4), "暂不支持变体图集")
    if len(pages) == 1:
        w, h, page = next(iter(pages.values()))
        return names, regions, w, h, page.path
    _require(all(names.count(label) == 1 for label in page_labels), "图集无法唯一定位目标精灵")
    chosen = {owners[names.index(label)] for label in page_labels}
    _require(len(chosen) == 1, "这组精灵分布在不同纹理页")
    owner, = chosen
    same_page = [i for i, texture_id in enumerate(owners) if texture_id == owner]
    return [names[i] for i in same_page], [regions[i] for i in same_page], *pages[owner]


def _intersects(left, right):
    return left[0] < right[2] and right[0] < left[2] and left[1] < right[3] and right[1] < left[3]


@lru_cache(maxsize=8192)
def _rgba(block):
    """Expand a standard BC3 block to compare exact texels around sprite borders."""
    a, b = block[:2]
    alphas = ([a, b, *[((7-i)*a+i*b)//7 for i in range(1, 7)]] if a>b else
              [a, b, *[((5-i)*a+i*b)//5 for i in range(1, 5)], 0, 255])
    acodes = int.from_bytes(block[2:8], "little")
    first, second, codes = struct.unpack_from("<HHI", block, 8)
    def rgb(value):
        r, g, b = value >> 11, (value >> 5) & 63, value & 31
        return (r<<3 | r>>2, g<<2 | g>>4, b<<3 | b>>2)
    p, q = rgb(first), rgb(second)
    colors = [p, q, tuple((2*a+b)//3 for a,b in zip(p,q)), tuple((a+2*b)//3 for a,b in zip(p,q))]
    return tuple((*colors[(codes>>(2*i))&3], alphas[(acodes>>(3*i))&7]) for i in range(16))


def _sampled(region, x, y):
    left, bottom, w, h = region.rect
    return left-1 <= x <= left+w+1 and bottom-1 <= y <= bottom+h+1


def _blocks(jp, cn, name, original, donor):
    jnames, jr, jw, jh, _ = jp
    cnames, cr, cw, ch, _ = cn
    _require(jnames.count(name) == cnames.count(name) == 1, "两区没有唯一同名精灵")
    j, c = jr[jnames.index(name)], cr[cnames.index(name)]
    jx, jy, _, _ = j.rect
    cx, cy, _, _ = c.rect
    dx, dy = cx - jx, cy - jy
    close = lambda a, b: math.isclose(a, b, abs_tol=.001, rel_tol=0)
    _require(j.rect[2:] == c.rect[2:] and j.offset == c.offset and j.flags == c.flags and
             j.scale == c.scale and j.uv[::2] == c.uv[::2] and close(c.uv[1] - j.uv[1], dx) and
             close(c.uv[3] - j.uv[3], dy) and close(c.atlas_offset[0] - j.atlas_offset[0], dx) and
             close(c.atlas_offset[1] - j.atlas_offset[1], dy), "精灵裁切、旋转、缩放或 UV 不匹配")
    _require(close(dx/4,round(dx/4)) and close(dy/4,round(dy/4)), "两区 BC3 像素块网格不对齐")
    dx, dy = round(dx/4), round(dy/4)
    target_bounds = j.blocks(padding=1)
    left, bottom, right, top = target_bounds
    left, right = max(0, left, -dx), min(right, jw//4, cw//4-dx)
    bottom, top = max(0, bottom, -dy), min(top, jh//4, ch//4-dy)
    # Keep each other sprite's interpolation border intact as well.
    foreign = [other for other in jr
               if other is not j and _intersects(other.blocks(padding=1), target_bounds)]
    changes = {}
    for y in range(bottom, top):
        for x in range(left, right):
            ji = (y*(jw//4) + x)*16
            ci = ((y+dy)*(cw//4) + x+dx)*16
            block = donor[ci:ci+16]
            if original[ji:ji+16] == block:
                continue
            if foreign:
                old = _rgba(original[ji:ji+16])
                new = _rgba(block)
                changed = [(x*4+i%4+.5,y*4+i//4+.5) for i in range(16) if old[i]!=new[i]]
                if not any(_sampled(j, px, py) for px,py in changed):
                    continue
                _require(not any(_sampled(neighbor,px,py) for neighbor in foreign for px,py in changed),
                         "变化的像素也被相邻精灵采样")
            changes[ji] = block
    return changes


def _vacant_offset(jp, j, c):
    """Find an unused BC3 rectangle, including one texel of interpolation margin."""
    left, bottom, right, top = c.blocks(padding=1)
    width, height = right-left, top-bottom
    columns, rows = jp[2]//4, jp[3]//4
    occupied = [r.blocks(padding=1) for r in jp[1] if r is not j]
    preferred_x, preferred_y = j.blocks(padding=1)[:2]
    for y in sorted(range(rows-height+1), key=lambda n: abs(n-preferred_y)):
        bands = sorted((max(0,a), min(columns,b)) for a,lo,b,hi in occupied if lo<y+height and y<hi)
        start = 0
        choices = []
        for low, high in [*bands, (columns,columns)]:
            if low >= start+width:
                choices.append(max(start, min(preferred_x, low-width)))
            start = max(start,high)
        if choices:
            x = min(choices, key=lambda n: abs(n-preferred_x))
            return round(c.rect[0] - j.rect[0]) + (x-left)*4, round(c.rect[1]-j.rect[1]) + (y-bottom)*4
    return None


def _transfer(jp, cn, name, original, donor):
    try:
        return _blocks(jp, cn, name, original, donor), None
    except ValueError as exc:
        if str(exc) not in ("两区 BC3 像素块网格不对齐", "变化的像素也被相邻精灵采样"):
            raise
    ji = jp[0].index(name)
    j, c = jp[1][ji], cn[1][cn[0].index(name)]
    dx, dy = (c.rect[i] - j.rect[i] for i in (0, 1))
    _require(abs(dx-round(dx)) < .001 and abs(dy-round(dy)) < .001, "图块采样的亚像素位置不一致")
    offsets = sorted(((x, y) for x in range(-3, 4) for y in range(-3, 4)
                      if (round(dx)-x) % 4 == 0 and (round(dy)-y) % 4 == 0),
                     key=lambda p: abs(p[0])+abs(p[1]))
    vacant = _vacant_offset(jp, j, c)
    if vacant and vacant not in offsets:
        offsets.append(vacant)
    for x, y in offsets:
        left, bottom, w, h = j.rect
        left, bottom = left+x, bottom+y
        if left < 0 or bottom < 0 or left+w > jp[2] or bottom+h > jp[3]:
            continue
        moved = replace(j, rect=(left, bottom, w, h),
                        atlas_offset=(j.atlas_offset[0]+x, j.atlas_offset[1]+y),
                        uv=(j.uv[0], j.uv[1]+x, j.uv[2], j.uv[3]+y))
        regions = list(jp[1])
        regions[ji] = moved
        try:
            changes = _blocks((jp[0], regions, *jp[2:]), cn, name, original, donor)
        except ValueError:
            continue
        return changes, moved
    raise ValueError("原图集缺少能对齐该精灵且不影响其他精灵的空隙")


def build_atlases(jp, cn, stage_files, *, original_path=None, report=None, atlas_paths=(), retained_packs=None):
    jp, cn, stage = (Path(p).resolve() for p in (jp, cn, stage_files))
    _require(not stage.is_relative_to(jp.parent) and not stage.is_relative_to(cn.parent),
             "图集生成目录必须位于游戏安装目录外")
    identity = lambda p: p
    resolver = original_path or identity
    suffixes = [f"UI/Atlas/{name}.spriteatlas" for name in REVIEWED]
    entries, details, seen = {}, {}, {}
    with tempfile.TemporaryDirectory(prefix="azp-atlases-") as tmp:
        root = Path(tmp)
        for layer in ("active", "builtin"):
            targets = _locate(jp, "Assets/ResourcesLang/jp/", layer, resolver, suffixes=suffixes)
            donors = _locate(cn, "Assets/ResourcesAssets/", layer, identity, suffixes=suffixes)
            for suffix in suffixes:
                name = Path(suffix).stem
                status = details.setdefault(name, {})[layer] = {}
                if suffix not in targets or suffix not in donors:
                    status.update({key: "两区本层没有完整对应资源" for key in REVIEWED[name]})
                    continue
                item = targets[suffix]
                path = Path(item["path"]).resolve()
                relative = path.relative_to(jp).as_posix()
                if relative in (retained_packs or {}):
                    status.update({key: retained_packs[relative] for key in REVIEWED[name]})
                    continue
                offset, slot = item["offset"], item["slot"]
                address = (relative, offset, slot)
                if address in seen:
                    prev_name, prev_status = seen[address]
                    _require(prev_name == name, "多个图集指向同一物理段，无法区分")
                    status.update(prev_status)
                    continue
                seen[address] = (name, status)
                jf, cf = root / (layer+"-jp-"+name), root / (layer+"-cn-"+name)
                jnodes, jfile = _unpack(item, jf, resolver)
                cnodes, cfile = _unpack(donors[suffix], cf, identity)
                try:
                    j = _atlas(jnodes, jf, jfile, name)
                    c = _atlas(cnodes, cf, cfile, name)
                except (ValueError, struct.error) as exc:
                    status.update({key: str(exc) for key in REVIEWED[name]})
                    continue
                raw, donor = j[-1].read_bytes(), c[-1].read_bytes()
                serialized = bytearray(jfile.read_bytes())
                all_blocks = {}
                included = []
                for key in REVIEWED[name]:
                    try:
                        changes, moved = _transfer(j, c, key, raw, donor)
                    except ValueError as exc:
                        status[key] = str(exc)
                        continue
                    if not changes and moved is None:
                        status[key] = "像素块已一致"
                        continue
                    _require(not all_blocks.keys() & changes.keys(), "不同目标精灵的像素块意外重叠")
                    all_blocks.update(changes)
                    included.append(key)
                    if moved is not None:
                        j[1][j[0].index(key)] = moved
                        struct.pack_into("<2f", serialized, moved.position+48, *moved.rect[:2])
                        struct.pack_into("<2f", serialized, moved.position+72, *moved.atlas_offset)
                        struct.pack_into("<4f", serialized, moved.position+80, *moved.uv)
                if not included:
                    continue
                pixels = bytearray(raw)
                for pos, block in all_blocks.items():
                    pixels[pos:pos+16] = block
                _require(len(pixels) == len(raw), "像素块超出纹理范围")
                j[-1].write_bytes(pixels)
                jfile.write_bytes(serialized)
                check = _atlas(jnodes, jf, jfile, name)
                _require(check[0] == j[0] and check[2:] == j[2:] and
                         all(check[1][i].key == r.key and
                             all(abs(a-b) < .001 for a,b in zip(check[1][i].rect, r.rect))
                             for i, r in enumerate(j[1])), "图集更新坐标回读失败")
                try:
                    packed = _repack(jf, jnodes, slot)
                except ValueError as exc:
                    if "超过清单为该资源预留的空间" not in str(exc):
                        raise
                    status.update({key: "重建后超出原资源段容量" for key in included})
                    continue
                dest = stage / relative
                original = _checked(resolver(path), item["size"], item["crc"])
                current = dest.read_bytes() if dest.exists() else original
                _require(len(current) == len(original) and
                         current[offset:offset+slot] == original[offset:offset+slot],
                         "图集与先前暂存的其他修改范围发生冲突")
                final = current[:offset] + packed.ljust(slot, b"\0") + current[offset+slot:]
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(final)
                sha = hashlib.sha256(final).hexdigest()
                _require(hashlib.sha256(dest.read_bytes()).hexdigest() == sha, "图集暂存文件回读失败")
                entry = entries.setdefault(relative, {"relative_path": relative, "kind": "sprite_atlas",
                    "original_sha256": hashlib.sha256(original).hexdigest(),
                    "previous_staged_sha256": hashlib.sha256(current).hexdigest(),
                    "segments": [], "stats": {"changed": 0, "atlases": []}})
                entry["patched_sha256"] = sha
                entry["segments"].append([offset, slot])
                entry["stats"]["changed"] += len(included)
                entry["stats"]["atlases"].append({"atlas": name, "layer": layer, "sprites": included,
                                                  "bc3_blocks": len(all_blocks)})
                status.update({key: "replaced" for key in included})
    if report is not None:
        changed = {(name, key) for name, layers in details.items() for assets in layers.values()
                   for key, status in assets.items() if status == "replaced"}
        report.update(changed=len(changed), reviewed_sprites=sum(map(len, REVIEWED.values())),
                      layers=details, unreviewed_atlases=sorted(path for path in atlas_paths
                                                               if Path(path).stem not in REVIEWED))
    return list(entries.values())
