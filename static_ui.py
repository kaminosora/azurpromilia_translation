"""Build localized StaticText and update-screen bundles from installed game resources."""

from __future__ import annotations

import hashlib
import lzma
import re
import shutil
import struct
import tempfile
import unicodedata
import zlib
from pathlib import Path

from local_catalog import _manifest, reader_command
from gameplay import CURRENCY, SERVICE_PATTERNS, classify, compatible_numbers
from startup import _table, build_startup, find_text_asset, serialized_objects
from text_format import signature


_SCRIPT = Path(__file__).with_suffix(".ps1")
_STATIC_NAME = "ast_staticTextKeyConfig"
_STARTUP_NAME = "updatableBuiltInLangString"


def _reader(action, **values):
    return reader_command(_SCRIPT.read_text(encoding="utf-8"), {"action": action, **values})


def _checked(path, size, crc):
    raw = path.read_bytes()
    if len(raw) != size or zlib.crc32(raw) != crc:
        raise ValueError(f"资源与本层官方清单不一致：{path.name}")
    return raw


def _locations(data, locale, layer, original_path):
    active = layer == "active"
    def manifest(package):
        return str(_manifest(data, package, layer)[0])
    pool_info = _reader("pool", data=str(data), manifest=manifest("raw_base_package"), active=active)
    if not pool_info["path"]:
        return {}
    pool = original_path(Path(pool_info["path"]).resolve())
    _checked(pool, pool_info["size"], pool_info["crc"])
    jobs = [{"kind": "static", "manifest": manifest("default_package"),
             "logical": f"Assets/ResourcesLang/{locale}/UI/StaticText/{_STATIC_NAME}.asset"}]
    if not active or any((data / ".res/static_package/ManifestFiles").glob("*_static_package_*.bytes")):
        jobs.append({"kind": "startup", "manifest": manifest("static_package"),
                     "logical": f"Assets/ResourcesAssets/UI/StaticPages/{_STARTUP_NAME}.csv"})
    items = _reader("locate", data=str(data), pool=str(pool), active=active, jobs=jobs)["items"]
    return {item["kind"]: item for item in items}


def _string(data, at, limit):
    if at + 4 > limit:
        raise ValueError("静态文字字符串头超出范围")
    length = struct.unpack_from("<I", data, at)[0]
    end = at + 4 + length
    next_pos = (end + 3) & ~3
    if next_pos > limit:
        raise ValueError("静态文字字符串超出对象范围")
    return data[at + 4:end].decode("utf-8"), next_pos


def _aligned_string(value):
    raw = value.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw + bytes(-len(raw) % 4)


def _static_table(data):
    base, objects = serialized_objects(data)
    matches = []
    for class_id, record, start, size in objects:
        # MonoBehaviour base fields end at m_Name (28 bytes) in these v22 assets.
        if class_id != 114 or size < 60 or not data.startswith(_aligned_string(_STATIC_NAME), start + 28):
            continue
        stop = start + size
        _, at = _string(data, start + 28, stop)
        _, at = _string(data, at, stop)  # retained locale metadata
        if at + 4 > stop:
            raise ValueError("静态文字条目数缺失")
        count = struct.unpack_from("<I", data, at)[0]
        at += 4
        first = at
        if not 0 < count <= (stop - at) // 8:
            raise ValueError("静态文字条目数无效")
        rows = {}
        for _ in range(count):
            key, at = _string(data, at, stop)
            value, at = _string(data, at, stop)
            if not key or key in rows:
                raise ValueError("静态文字键为空或不唯一")
            rows[key] = value
        if at != stop:
            raise ValueError("静态文字对象含不支持的附加字段")
        matches.append((base, record, start, size, first, rows))
    if len(matches) != 1:
        raise ValueError("找不到唯一的静态文字 MonoBehaviour")
    return matches[0]


def _embedded_source(key, original):
    if not original.startswith("jp") or not re.fullmatch(r"[0-9A-F]{8}", key):
        return None
    # These fallback rows carry the original string with a literal jp prefix.
    # Confirm identity against the game's static-text key before using it.
    plain = original[2:]
    unescaped = re.sub(r"\\x([0-9A-Fa-f]{2})", lambda m: chr(int(m[1], 16)), plain)
    for value in (plain, unescaped):
        if hashlib.md5(value.encode("utf-8")).hexdigest()[:8].upper() == key:
            return value
        # The JP fallback sometimes contains soft line breaks where the source
        # has spaces. Retain the JP layout after checking the canonical key.
        if "\n" in value and hashlib.md5(value.replace("\n", " ").encode("utf-8")).hexdigest()[:8].upper() == key:
            return value
    return None


_COLOR = re.compile(r"<color=#?([0-9a-fA-F]{6}|[0-9a-fA-F]{8})>")
_MARKUP = re.compile(r"<[^<>]*>|\{[^{}]*\}")
_FILLER = re.compile(r"([0-9])\1{5,}")
_DUPLICATE = re.compile(r"(.{10,160})\1", re.DOTALL)
_TRANSACTION = re.compile(r"購入後|返金|退款|監護人|监护人|保護者|未成年|本人確認|实名认证")


def _keep_color_syntax(candidate, original):
    source = _COLOR.findall(candidate)
    target = list(_COLOR.finditer(original))
    if [value.lower() for value in source] != [m[1].lower() for m in target]:
        return candidate
    tags = iter(target)
    return _COLOR.sub(lambda _: next(tags)[0], candidate)


def _safe_source(original, candidate):
    if original == candidate:
        return True
    jp, source = (unicodedata.normalize("NFKC", v) for v in (original, candidate))
    if CURRENCY.search(jp) or CURRENCY.search(source):
        return False
    if any(bool(p.search(jp)) != bool(p.search(source)) for p in SERVICE_PATTERNS.values()):
        return False
    if _TRANSACTION.search(jp + source) and not compatible_numbers(jp, source):
        return False
    jp, source = _MARKUP.sub("", jp), _MARKUP.sub("", source)
    if any(m[0] not in jp for m in _FILLER.finditer(source)):
        return False
    # Some official development rows accidentally repeat the effect and its
    # numeric amounts. Reject those values when the JP amounts disagree.
    if not compatible_numbers(jp, source):
        if any(any(ch.isdigit() for ch in m[1]) for m in _DUPLICATE.finditer(source)):
            return False
    return True


def _source_key(value):
    return hashlib.md5(value.encode("utf-8")).hexdigest()[:8].upper()


_DUPLICATE_KEY = re.compile(r"([0-9A-F]{8})\+[1-9][0-9]*")


def _duplicate_translations(rows, chinese):
    """Only a +N family with one observed JP wording and one hash-bound CN spelling may share text."""
    families = {}
    for key in rows.keys() | chinese.keys():
        match = _DUPLICATE_KEY.fullmatch(key)
        if match:
            families.setdefault(match[1], []).append(key)
    verified = {}
    for base, siblings in families.items():
        source = chinese.get(base)
        if (not source or _source_key(source) != base or not rows.get(base)
                or classify(rows[base], source) not in ("translated", "identical")):
            continue
        if any(key in chinese and chinese[key] != source or key in rows and rows[key] != rows[base]
               for key in siblings):
            continue
        for key in siblings:
            if key in rows and key not in chinese:
                verified[key] = source
    return verified


def _static_choices(rows, chinese, table_translations, peer_translations=None, prefab_lookup=None, *, use_duplicates=True):
    stats = {"rows": len(rows), "from_cn": 0, "from_jp_embedded": 0, "from_cn_gameplay": 0,
             "from_verified_layer": 0, "from_duplicate_key": 0, "changed": 0, "empty_jp": 0, "untranslated": []}
    duplicates = _duplicate_translations(rows, chinese) if use_duplicates else {}
    translations = {}
    for key, original in rows.items():
        value = original
        expected = signature(original)
        # A missing UI key can sometimes be verified independently against an
        # unambiguous official same-row translation and the UI's own text hash.
        paired = table_translations.get(original) if table_translations and key not in chinese else None
        if paired and (_source_key(paired) != key or
                       classify(original, paired) not in ("translated", "identical")):
            paired = None
        # The JP wording for a static key may differ across installed layers.
        # A peer supplies only independently accepted rows with this exact content key.
        peer = peer_translations.get(key) if peer_translations and key not in chinese else None
        if peer and (_source_key(peer) != key or classify(original, peer) not in ("translated", "identical")
                     or (table_translations is not None and original in table_translations
                         and table_translations[original] is None)):
            peer = None
        for source, candidate in (("from_cn", chinese.get(key)), ("from_jp_embedded", _embedded_source(key, original)),
                                  ("from_cn_gameplay", paired), ("from_verified_layer", peer),
                                  ("from_duplicate_key", duplicates.get(key))):
            if candidate is None or (not candidate.strip() and original.strip()):
                continue
            candidate = _keep_color_syntax(candidate, original)
            if signature(candidate) != expected or not _safe_source(original, candidate):
                continue
            value = candidate
            stats[source] += 1
            if source == "from_duplicate_key":
                stats.setdefault("duplicate_keys", []).append(key)
            break
        else:
            if original.strip():
                stats["untranslated"].append(key)
            else:
                stats["empty_jp"] += 1
        stats["changed"] += value != original
        translations[key] = value
    # Only consult authored UI fields when all primary sources were exhausted.
    # Keep the serialized localization key intact, including any +N suffix.
    missing = {k for k in stats["untranslated"] if k not in chinese and re.fullmatch(r"[0-9A-F]{8}(?:\+[1-9][0-9]*)?", k)}
    if prefab_lookup and missing:
        bound = prefab_lookup(missing)
        used = {}
        for key in sorted(missing.intersection(bound)):
            source = bound[key]["text"]
            if (_source_key(source) != key.partition("+")[0] or not re.search(r"[\u3400-\u9fff]", source)
                    or re.search(r"[\u3040-\u30ff]", source)):
                continue
            original = rows[key]
            value = _keep_color_syntax(source, original)
            if (signature(value) != signature(original) or not _safe_source(original, value)
                    or classify(original, value) not in ("translated", "identical")):
                continue
            translations[key] = value
            used[key] = bound[key]["asset"]
            stats["changed"] += value != original
        stats["prefab_sources"] = used
        stats["untranslated"] = [k for k in stats["untranslated"] if k not in used]
    return translations, stats


def _translate_static(jp, cn, font_chars=None, *, table_translations=None, peer_translations=None, prefab_lookup=None,
                      use_duplicates=True):
    base, record, start, size, first, rows = _static_table(jp)
    translations, stats = _static_choices(rows, _static_table(cn)[-1], table_translations, peer_translations, prefab_lookup,
                                          use_duplicates=use_duplicates)
    data = bytearray(jp[start:first])
    for key, value in translations.items():
        data.extend(_aligned_string(key))
        data.extend(_aligned_string(value))
    out = bytearray(jp)
    if len(data) <= size:
        out[start:start + size] = data.ljust(size, b"\0")
    else:
        out[start:start + size] = bytes(size)
        out.extend(bytes(-len(out) % 8))
        struct.pack_into("<Q", out, record + 8, len(out) - base)
        out.extend(data)
        struct.pack_into(">Q", out, 24, len(out))
    struct.pack_into("<I", out, record + 16, len(data))
    result = bytes(out)
    if list(_static_table(result)[-1].items()) != list(translations.items()):
        raise ValueError("静态文字回读失败")
    if font_chars is not None:
        for value in translations.values():
            font_chars.update(value)
    return result, stats


def _checked_segment(item, original_path):
    path = original_path(Path(item["path"]).resolve())
    raw = _checked(path, item["size"], item["crc"])
    off, size = item["offset"], item["slot"]
    segment = raw[off:off + size]
    if len(segment) != size or zlib.crc32(segment) != item["slot_crc"]:
        raise ValueError("UnityFS 段与官方清单不符")
    return segment


def _unpack(item, directory, original_path):
    directory.mkdir()
    return _unpack_segment(_checked_segment(item, original_path), directory)


def _unpack_segment(segment, directory):
    file = directory / "segment"
    file.write_bytes(segment)
    nodes = _reader("unpack", segment=str(file), dir=str(directory))["nodes"]
    serialized = [n for n in nodes if n["flags"] & 4]
    if len(serialized) != 1:
        raise ValueError("资源包内的 Unity 序列化节点不唯一")
    return nodes, directory / f"{serialized[0]['index']}.node"


def _fs_header(original, nodes, directory, blocks, compressed):
    # Preserve the bundle's version strings. Emit the standard unencrypted UnityFS layout.
    if original[:8] != b"UnityFS\0" or struct.unpack_from(">I", original, 8)[0] != 8:
        raise ValueError("UnityFS 版本不支持")
    pos = original.index(b"\0", original.index(b"\0", 12) + 1) + 1
    prefix = original[:pos]
    combined_hash = hashlib.md5()
    table = bytearray()
    offset = 0
    for n in nodes:
        payload = (directory / f"{n['index']}.node").read_bytes()
        combined_hash.update(payload)
        table.extend(struct.pack(">QQI", offset, len(payload), n["flags"]))
        table.extend(n["name"].encode("utf-8") + b"\0")
        offset += len(payload)
    info = combined_hash.digest() + struct.pack(">I", len(blocks))
    info += b"".join(struct.pack(">IIH", b["u"], b["c"], b["f"]) for b in blocks)
    info += struct.pack(">I", len(nodes)) + table
    head_len = (len(prefix) + 20 + 15) & ~15
    data_at = (head_len + len(info) + 15) & ~15
    size = data_at + len(compressed)
    header = prefix + struct.pack(">QIII", size, len(info), len(info), 0x240)
    return (header.ljust(head_len, b"\0") + info).ljust(data_at, b"\0") + compressed


class SegmentCapacityError(ValueError):
    pass


def _repack(directory, nodes, budget):
    plain, compressed = directory / "plain", directory / "compressed"
    with plain.open("wb") as stream:
        for n in nodes:
            with (directory / f"{n['index']}.node").open("rb") as src:
                shutil.copyfileobj(src, stream)
    original = (directory / "segment").read_bytes()
    blocks = _reader("compress", input=str(plain), output=str(compressed))["blocks"]
    result = _fs_header(original, nodes, directory, blocks, compressed.read_bytes())
    if len(result) > budget:
        # An ordinary Unity LZMA block can fit tighter slots. Its five-byte
        # properties precede the raw LZMA1 payload.
        src = plain.read_bytes()
        filters = [{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 20, "lc": 3, "lp": 0, "pb": 2}]
        body = bytes([0x5D]) + struct.pack("<I", 1 << 20) + lzma.compress(src, format=lzma.FORMAT_RAW, filters=filters)
        result = _fs_header(original, nodes, directory, [{"u": len(src), "c": len(body), "f": 1}], body)
        if len(result) > budget:
            raise SegmentCapacityError("标准 UnityFS 超过清单为该资源预留的空间")
        if lzma.decompress(body[5:], format=lzma.FORMAT_RAW, filters=filters) != src:
            raise ValueError("标准 UnityFS 的 LZMA 数据回读不一致")
    else:
        check = directory / "verify"
        check.mkdir()
        recovered, _ = _unpack_segment(result, check)
        if nodes != recovered or any((directory / f"{n['index']}.node").read_bytes() !=
                                     (check / f"{n['index']}.node").read_bytes() for n in nodes):
            raise ValueError("标准 UnityFS 逐节点回读失败")
    return result


def _separate_static_segments(left, right, original_path):
    first, second = (Path(original_path(Path(item["path"]).resolve())) for item in (left, right))
    if first != second and not (first.is_file() and second.is_file() and first.samefile(second)):
        return True
    return left["offset"] + left["slot"] <= right["offset"] or right["offset"] + right["slot"] <= left["offset"]


def _pack_static_text(directory, nodes, node, cn_data, budget, font_chars, **sources):
    original = node.read_bytes()
    chars = set()
    translated, stats = _translate_static(original, cn_data, chars, **sources)
    node.write_bytes(translated)
    try:
        packed = _repack(directory, nodes, budget)
    except SegmentCapacityError:
        deferred = sorted(set(stats.get("prefab_sources", {})).union(stats.get("duplicate_keys", [])))
        if not deferred:
            raise
        chars.clear()
        sources.pop("prefab_lookup", None)
        translated, stats = _translate_static(original, cn_data, chars, **sources, use_duplicates=False)
        node.write_bytes(translated)
        packed = _repack(directory, nodes, budget)
        stats["additional_keys_over_capacity"] = deferred
    if font_chars is not None:
        font_chars.update(chars)
    return packed, stats


def _inspect_static_sources(target, donor, folder, original_path, table_translations, prefab_lookup=None):
    if donor is None:
        return {"available_text_warning": "国服对应静态文字表缺失，未生成逐键对照"}, {}
    # Original size, pack CRC and segment CRC must still agree with each manifest.
    # A new serialization layout may prevent the optional read-only preview.
    try:
        segments = (_checked_segment(target, original_path), _checked_segment(donor, lambda path: path))
    except FileNotFoundError:
        return {"available_text_warning": "对照使用的原版资源未落盘，未生成逐键对照"}, {}
    folder.mkdir()
    try:
        tables = []
        for region, segment in zip(("JP", "CN"), segments):
            directory = folder / region
            directory.mkdir()
            _, serialized = _unpack_segment(segment, directory)
            tables.append(_static_table(serialized.read_bytes())[-1])
        originals, chinese = tables
        values, stats = _static_choices(originals, chinese, table_translations, prefab_lookup=prefab_lookup)
    except (ValueError, struct.error) as exc:
        return {"available_text_warning": f"原版文件已校验，当前读取器无法生成逐键对照：{exc}"}, {}
    preview = [{"key": key, "jp": originals[key], "cn": value} for key, value in values.items()
               if value != originals[key]]
    authored = stats.get("prefab_sources", {})
    for row in preview:
        if row["key"] in authored:
            row["prefab"] = authored[row["key"]]
    rejected = set(stats["untranslated"])
    verified = {key: value for key, value in values.items()
                if key not in rejected and key not in authored and value.strip() and _source_key(value) == key}
    return {"available_text": preview}, verified


def build_static_ui(jp: Path, cn: Path, stage_files: Path, *, original_path=None, font_chars=None, table_translations=None,
                    retained_packs=None, prefab_reader=None):
    """Write verified full packs below stage_files and return per-pack receipts."""
    jp, cn, stage = Path(jp).resolve(), Path(cn).resolve(), Path(stage_files).resolve()
    src_path = original_path or (lambda p: p)
    identity = lambda p: p
    regions = {"JP": (jp, "jp", src_path), "CN": (cn, "chs", identity)}
    if any(stage.is_relative_to(data.parent) for data, _, _ in regions.values()):
        raise ValueError("生成目录必须位于客户端安装目录外")
    stage.mkdir(parents=True, exist_ok=True)
    output = {}
    discovered = {}
    retained_details = {}
    active_candidates = {}
    with tempfile.TemporaryDirectory(prefix="azp-static-ui-") as work:
        root = Path(work)
        for layer in ("builtin", "active"):
            for region, (data, locale, resolver) in regions.items():
                discovered[region, layer] = _locations(data, locale, layer, resolver)
            targets = discovered["JP", layer]
            if "static" not in targets or (layer == "builtin" and "startup" not in targets):
                raise ValueError(f"日服 {layer} 缺少可定位的界面文字资源")
        separate = _separate_static_segments(discovered["JP", "active"]["static"],
                                              discovered["JP", "builtin"]["static"], src_path)
        seen, sources = {}, {}

        def bound_sources(layer, keys):
            layers = (layer,) if separate else ("active", "builtin")
            for side in layers:
                unseen = keys - seen.setdefault(side, set())
                if unseen:
                    sources.setdefault(side, {}).update(prefab_reader(jp, side, unseen, src_path))
                    seen[side].update(unseen)
            if separate:
                return sources[layer]
            return {k: row for k, row in sources["builtin"].items()
                    if k in sources["active"] and sources["active"][k]["text"] == row["text"]}

        for layer in ("builtin", "active"):
            static = discovered["JP", layer]["static"]
            retained = retained_packs and Path(static["path"]).resolve().relative_to(jp).as_posix() in retained_packs
            if retained or (layer == "active" and separate):
                donor = discovered["CN", layer].get("static") or discovered["CN", "builtin"].get("static")
                detail, candidates = _inspect_static_sources(
                    static, donor, root / f"preview-{layer}", src_path, table_translations,
                    (lambda keys: bound_sources(layer, keys)) if prefab_reader else None)
                if retained:
                    retained_details[layer] = detail
                if layer == "active" and separate:
                    active_candidates = candidates
        for layer in ("builtin", "active"):
            targets = discovered["JP", layer]
            for kind, target in targets.items():
                path = Path(target["path"]).resolve()
                relative = path.relative_to(jp).as_posix()
                if retained_packs and relative in retained_packs:
                    part = output.setdefault(relative, {"relative_path": relative, "edits": [],
                                                       "skipped": retained_packs[relative], "preserved": []})
                    extra = retained_details[layer] if kind == "static" else {}
                    part["preserved"].append({"layer": layer, "kind": kind, **extra})
                    continue
                baseline = src_path(path)
                existing = output.get(relative)
                offset, slot = target["offset"], target["slot"]
                if existing:
                    ranges = [edit["segment"] for edit in existing["edits"]]
                    if [offset, slot] in ranges:
                        if any(edit["segment"] == [offset, slot] and edit["kind"] != kind for edit in existing["edits"]):
                            raise ValueError("同一 UnityFS 段包含多个不同目标，需核对新版布局")
                        continue
                    if any(lo < offset + slot and offset < lo + length for lo, length in ranges):
                        raise ValueError("客户端清单中的目标资源段发生重叠")
                workdir = root / f"JP-{layer}-{kind}"
                nodes, jp_node = _unpack(target, workdir, src_path)
                item = discovered["CN", layer].get(kind) or discovered["CN", "builtin"].get(kind)
                if not item:
                    raise ValueError(f"国服 {layer} 缺少 {kind} 对应的文字资源")
                _, cn_node = _unpack(item, root / f"CN-{layer}-{kind}", identity)
                if kind == "startup":
                    translated, stats = build_startup(jp_node.read_bytes(), cn_node.read_bytes(), _STARTUP_NAME)
                    if font_chars is not None:
                        columns, entries, _, _ = _table(translated, find_text_asset(translated, _STARTUP_NAME))
                        column = columns.index("jp")
                        for row, _ in entries.values():
                            font_chars.update(row[column])
                    jp_node.write_bytes(translated)
                    replacement = _repack(workdir, nodes, target["slot"])
                else:
                    replacement, stats = _pack_static_text(workdir, nodes, jp_node, cn_node.read_bytes(),
                        target["slot"], font_chars, table_translations=table_translations,
                        peer_translations=active_candidates if layer == "builtin" else None,
                        prefab_lookup=(lambda keys: bound_sources(layer, keys)) if prefab_reader else None)
                pack = _checked(baseline, target["size"], target["crc"])
                destination = stage / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                previous = destination.read_bytes() if existing else pack
                if existing and (hashlib.sha256(previous).hexdigest() != existing["patched_sha256"]
                                 or hashlib.sha256(pack).hexdigest() != existing["original_sha256"]):
                    raise ValueError("生成期间界面资源包发生变化")
                result = previous[:offset] + replacement.ljust(slot, b"\0") + previous[offset + slot:]
                destination.write_bytes(result)
                if destination.read_bytes() != result:
                    raise ValueError("生成的界面资源包回读失败")
                edit = {"layer": layer, "kind": kind, "version": target["version"],
                        "segment": [offset, slot], "stats": stats}
                if existing:
                    existing["edits"].append(edit)
                    existing["patched_sha256"] = hashlib.sha256(result).hexdigest()
                else:
                    output[relative] = {"relative_path": relative, "original_sha256": hashlib.sha256(pack).hexdigest(),
                                        "patched_sha256": hashlib.sha256(result).hexdigest(), **edit, "edits": [edit]}
    return list(output.values())
