"""Append missing CN outlines to the JP gameplay fonts, retaining old glyph IDs."""

import io
import json
from pathlib import Path
import re
import struct
import sys
import tempfile
import urllib.request

from gametables import StringPool, read_index, row_locations
from local_catalog import _manifest, digest
from startup import serialized_objects
from static_ui import _reader, _repack, _unpack
from translate import PROJECT, atomic_write, sha


_FONTS = ("a00", "b00", "c00")
_INPUT_FONTS = {"a00_jp_input_noheight": "a00", "b00_jp_input_noheight": "b00"}
_WHEEL = "fonttools-4.58.4-py3-none-any.whl"
_URL = "https://files.pythonhosted.org/packages/0b/2f/c536b5b9bb3c071e91d536a4d11f969e911dbb6b227939f4c5b0bca090df/" + _WHEEL
_SHA = "a10ce13a13f26cbb9f37512a4346bb437ad7e002ff6fa966a7ce7ff5ac3528bd"
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]")


def dependencies():
    try:
        import fontTools
    except ModuleNotFoundError:
        wheel = PROJECT / "local" / "font-tools" / _WHEEL
        if not wheel.is_file() or digest(wheel) != _SHA:
            with urllib.request.urlopen(_URL, timeout=60) as r:
                data = r.read(8 << 20)
            if sha(data) != _SHA:
                raise ValueError("字体工具下载摘要不匹配")
            atomic_write(wheel, data)
        sys.path.insert(0, str(wheel))


def font_object(data, name):
    base, objects = serialized_objects(data)
    matches = []
    for cl, record, start, size in objects:
        if cl != 128:
            continue
        obj = data[start:start + size]
        n = struct.unpack_from("<I", obj)[0]
        if obj[4:4+n] != name.encode("utf-8"):
            continue
        for match in re.finditer(b"OTTO", obj[:16384]):
            pos = match.start()
            if pos >= 4:
                length = struct.unpack_from("<I", obj, pos-4)[0]
                if 10000 < length <= size-pos:
                    matches.append((base, record, start, size, pos, length))
    if len(matches) != 1:
        raise ValueError(f"未识别唯一的 OpenType 字体对象：{name}")
    return matches[0]


def append_glyphs(original, donor, needed):
    from fontTools.pens.t2CharStringPen import T2CharStringPen
    from fontTools.ttLib import TTFont

    jp = TTFont(io.BytesIO(original), recalcTimestamp=False)
    cn = TTFont(io.BytesIO(donor), recalcTimestamp=False)
    oldmap, source = jp.getBestCmap(), cn.getBestCmap()
    added = sorted(needed.difference(oldmap) & source.keys())
    remaining = len(needed.difference(oldmap).difference(source))
    if not added:
        return original, {"added": 0, "remaining": remaining}
    if "CFF " not in jp or jp["head"].unitsPerEm != cn["head"].unitsPerEm:
        raise ValueError("字体类型或坐标单位不兼容")
    order = list(jp.getGlyphOrder())
    glyph_ids = {cp: jp.getGlyphID(g) for cp, g in oldmap.items()}
    top = jp["CFF "].cff.topDictIndex[0]
    cs = top.CharStrings
    cid = hasattr(top, "ROS")
    last = max((int(s[3:]) for s in order if re.fullmatch("cid[0-9]+", s)), default=0)
    private = top.FDArray[0].Private if cid else top.Private
    outlines = cn.getGlyphSet()
    unicode_maps = [table for table in jp["cmap"].tables if table.isUnicode() and table.format in (4, 12)]
    for cp in added:
        src = source[cp]
        last += 1
        dest = f"cid{last:05d}" if cid else f"apU{cp:05X}"
        width, bearing = cn["hmtx"][src]
        pen = T2CharStringPen(None if width == private.defaultWidthX else width - private.nominalWidthX, outlines)
        outlines[src].draw(pen)
        charstring = pen.getCharString(private=private, globalSubrs=jp["CFF "].cff.GlobalSubrs)
        if dest in cs.charStrings or last > 65535:
            raise ValueError("缺少可用的字体字形编号")
        cs.charStrings[dest] = len(cs.charStringsIndex)
        cs.charStringsIndex.append(charstring)
        if cid:
            top.FDSelect.append(0)
        order.append(dest)
        jp["hmtx"][dest] = (width, bearing)
        if "vmtx" in jp:
            jp["vmtx"][dest] = cn["vmtx"][src] if "vmtx" in cn else (jp["head"].unitsPerEm, 0)
        for cmap in unicode_maps:
            if cmap.format == 12 or cp <= 65535:
                cmap.cmap[cp] = dest
    top.charset = order
    if cid:
        top.CIDCount = max(getattr(top, "CIDCount", 0), last + 1)
    jp.setGlyphOrder(order)
    out = io.BytesIO()
    jp.save(out)
    data = out.getvalue()
    checked = TTFont(io.BytesIO(data))
    cmap = checked.getBestCmap()
    if any(checked.getGlyphID(cmap.get(cp, ".notdef")) != i for cp, i in glyph_ids.items()) or any(cp not in cmap for cp in added):
        raise ValueError("字体回读时原字形编号或新增字符不匹配")
    return data, {"added": len(added), "remaining": remaining, "original_chars": len(glyph_ids)}


def replace_font(data, loc, sfnt):
    base, record, start, size, pos, length = loc
    original = data[start:start+size]
    old_end = (pos + length + 3) & ~3
    obj = original[:pos-4] + struct.pack("<I", len(sfnt)) + sfnt + bytes(-len(sfnt) % 4) + original[old_end:]
    result = bytearray(data)
    if len(obj) <= size:
        result[start:start+size] = obj.ljust(size, b"\0")
    else:
        result[start:start+size] = bytes(size)
        result.extend(bytes(-len(result) % 8))
        struct.pack_into("<Q", result, record+8, len(result)-base)
        result.extend(obj)
        struct.pack_into(">Q", result, 24, len(result))
    struct.pack_into("<I", result, record+16, len(obj))
    return result


def glyph_set(catalogs):
    region = catalogs / "active" / "CN"
    table = (region / "table.bin").read_bytes()
    pool = StringPool((region / "pool.bin").read_bytes())
    keys = {k for offset in read_index(table, "chs").values() for _, k, _ in row_locations(table, offset)}
    return {ord(ch) for k in keys for ch in _CJK.findall(pool.text(k) or "")}


def locate(data, layer, catalog, locale):
    meta = json.loads((catalog / "manifest.json").read_bytes())
    manifest = str(_manifest(data, "default_package", layer)[0])
    names = (*_FONTS, *_INPUT_FONTS) if locale == "jp" else _FONTS
    jobs = [{"kind": f, "manifest": manifest, "logical": f"Assets/ResourcesLang/{locale}/UI/Font/{f}.otf"} for f in names]
    found = _reader("locate", data=str(data), pool=str(data / meta["pool"]["path"]), active=(layer == "active"), jobs=jobs)
    return {x["kind"]: x for x in found["items"]}


def build_fonts(jp, cn, catalogs, stage_files, extra_chars=(), *, retained_packs=None):
    dependencies()
    needed = glyph_set(catalogs)
    needed.update(ord(c) for c in extra_chars if _CJK.fullmatch(c))
    entries = {}
    with tempfile.TemporaryDirectory(prefix="azp-fonts-") as tmp:
        work = Path(tmp)
        for layer in ("active", "builtin"):
            targets = locate(jp, layer, catalogs / layer / "JP", "jp")
            donors = locate(cn, layer, catalogs / layer / "CN", "chs")
            for name in sorted(targets):
                source_name = _INPUT_FONTS.get(name, name)
                if source_name not in donors:
                    continue
                target, donor = targets[name], donors[source_name]
                rel = Path(target["path"]).relative_to(jp).as_posix()
                if rel in (retained_packs or {}):
                    continue
                marker = (rel, target["offset"])
                if marker in entries:
                    continue
                left = work / f"{layer}-jp-{name}"
                nodes, node = _unpack(target, left, lambda p: p)
                _, cn_node = _unpack(donor, work / f"{layer}-cn-{name}", lambda p: p)
                data, chinese = node.read_bytes(), cn_node.read_bytes()
                jloc, cloc = font_object(data, name), font_object(chinese, source_name)
                jstart, cstart = jloc[2] + jloc[4], cloc[2] + cloc[4]
                new, stats = append_glyphs(data[jstart:jstart+jloc[5]], chinese[cstart:cstart+cloc[5]], needed)
                if not stats["added"]:
                    continue
                rebuilt = replace_font(data, jloc, new)
                newloc = font_object(rebuilt, name)
                start = newloc[2] + newloc[4]
                if rebuilt[start:start+newloc[5]] != new:
                    raise ValueError("写回后的字体文件不匹配")
                node.write_bytes(rebuilt)
                for n in nodes:
                    n["length"] = (left / f"{n['index']}.node").stat().st_size
                offset, slot = target["offset"], target["slot"]
                segment = _repack(left, nodes, slot)
                original = Path(target["path"]).read_bytes()
                dest = stage_files / rel
                existing = dest.read_bytes() if dest.exists() else original
                if len(existing) != len(original) or existing[offset:offset+slot] != original[offset:offset+slot]:
                    raise ValueError("字体资源段与其他替换目标重叠")
                payload = existing[:offset] + segment.ljust(slot, b"\0") + existing[offset+slot:]
                atomic_write(dest, payload)
                entries[marker] = {"relative_path": rel, "original_sha256": sha(original),
                                   "previous_staged_sha256": sha(existing), "patched_sha256": sha(payload),
                                   "kind": "font", "segments": [[offset, slot]],
                                   "stats": {**stats, "font": name, "required": len(needed)}}
    return list(entries.values())
