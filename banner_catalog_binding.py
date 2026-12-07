"""Read the official local carousel and its jump destinations from a prepared catalog."""

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import re
import struct

from banner_artwork import is_ui_picture
from gametables import Cursor, StringPool, open_data, read_index, read_rows
from gameplay import CURRENCY
from shared_text import _layout, _rows


_SENSITIVE = re.compile(r"課金|课金|充值|返金|退款|利用規約|条款|購入|购买|有料|付[费費]|価格|售价|折扣|割引|[％%]")
_BANNER = {"id": "int", "name": "string", "pic": "string", "show": "int", "type": "int",
           "param": "string", "timelimitId": "int"}
_EVENT = {"id": "int", "name": "string", "show": "int", "type": "int", "systemId": "int",
          "timelimit": "int", "endShowType": "int", "currencyid": "int", "ptShopId": "int",
          "ptCurrencyId": "int", "eventShareQR": "string"}
_DESTINATIONS = {1: ("common_jump", {"id": "int", "type": "int", "page": "string", "param": "string"}),
                 2: ("game_events", _EVENT),
                 5: ("gacha_pool", {"gachaId": "int", "UP_hero_SSR": "string", "UP_soulessence_SSR": "string"})}


def _read_table(data, index, pool, name, required):
    if name not in index:
        return None
    layout = _layout(data, index[name], name, primary_key=(next(iter(required)), "int"))
    types, names = layout[:2]
    fields = dict(zip(names, types))
    if "_field_types" in fields or any(fields.get(key) != typ for key, typ in required.items()):
        return None
    result = {}
    for key, pos in _rows(data, pool, name, layout).items():
        raw = struct.unpack_from("<" + "I" * len(names), data, pos)
        record = {field: pool.text(v) if typ == "string" else v
                  for field, typ, v in zip(names, types, raw)}
        # A newly introduced channel, date, price tier or any other field is
        # part of the full comparison, including its type and whether it exists.
        record["_field_types"] = fields
        result[key] = record
    return result


def _title(rows, ref):
    return rows.get(int(ref), "") if isinstance(ref, str) and re.fullmatch(r"[0-9]{1,19}", ref) else ""


def _relative_picture(path):
    return isinstance(path, str) and path.startswith("UI/Texture/") and is_ui_picture(path)


def _catalog(directory, region=None, *, pictures_only=False):
    """Use the same verified table/pool bytes that generated this native catalog."""
    if directory is None:
        return None, {}
    directory = Path(directory)
    try:
        meta = json.loads((directory / "manifest.json").read_bytes())
        locale = {"JP": "jp", "CN": "chs"}[meta["region"]]
        if ((region and meta["region"] != region) or meta["locale"] != locale
                or meta["layer"] not in {"active", "builtin"} or meta["table"].get("missing")):
            return None, {}
        with ExitStack() as stack:
            data, strings = (open_data(stack, directory / (k + ".bin")) for k in ("table", "pool"))
            if any(hashlib.sha256(raw).hexdigest() != meta[k]["plain_sha256"]
                   for k, raw in (("table", data), ("pool", strings))):
                return None, {}
            index, pool = Cursor(data).tables(), StringPool(strings)
            banners = _read_table(data, index, pool, "common_banner", _BANNER)
            if banners is None:
                return None, {}
            if pictures_only:
                return meta["layer"], {row["pic"]: True for row in banners.values()
                                       if _relative_picture(row["pic"])}
            langs = read_index(data, locale)
            localized = {name: read_rows(data, langs[name], pool) if name in langs else {}
                         for name in ("common_banner", "game_events")}
            targets = {}
            for kind, (name, required) in _DESTINATIONS.items():
                try:
                    targets[kind] = _read_table(data, index, pool, name, required)
                except (ValueError, struct.error):
                    targets[kind] = None
            pictures = {}
            for b in banners.values():
                pic = b["pic"] or ""
                if not _relative_picture(pic):
                    continue
                dest_id = b["param"] or ""
                target_table = targets.get(b["type"])
                target_known = target_table is not None and bool(re.fullmatch(r"[1-9][0-9]{0,9}", dest_id))
                dest = target_table.get(int(dest_id)) if target_known else None
                event_title = _title(localized["game_events"], dest.get("name")) if dest and b["type"] == 2 else ""
                row = {"banner": b, "title": _title(localized["common_banner"], b["name"]),
                       "destination": dest, "destination_table_verified": target_known, "event_title": event_title}
                # A texture used in multiple slots cannot be attributed uniquely.
                if pic in pictures:
                    old = pictures[pic]
                    old["conflict"] = old.get("conflict", False) or old["banner"] != b
                    old["reused"] = True
                else:
                    pictures[pic] = row
            return meta["layer"], pictures
    except (OSError, ValueError, KeyError, IndexError, TypeError, struct.error):
        return None, {}


def banner_picture_paths(catalog_dir):
    """Return real common_banner.pic local UI texture paths, including new subdirectories."""
    return set(_catalog(catalog_dir, pictures_only=True)[1])


def _differences(a, b):
    a_types, b_types = a.get("_field_types", {}), b.get("_field_types", {})
    return sorted(k for k in (a.keys() | b.keys()) - {"_field_types"}
                  if k not in a or k not in b or a[k] != b[k] or a_types.get(k) != b_types.get(k))


def _compare(left, right):
    record = {"same_event": False, "candidate_for_localization": False,
              "title_pixels_only_candidate": False, "explicit_conflict": False}
    if not left or not right:
        return {**record, "reason": "缺少可核实的双服轮播条目"}
    if left.get("reused") or right.get("reused"):
        return {**record, "explicit_conflict": bool(left.get("conflict") or right.get("conflict")),
                "reason": "同一图片被多个轮播条目复用"}
    b, c = left["banner"], right["banner"]
    record.update(id=b["id"], type=b["type"], param=b["param"] if b["type"] in _DESTINATIONS else "",
                  time_id=b["timelimitId"], jp_title=left["title"], cn_title=right["title"])
    if b != c:
        return {**record, "explicit_conflict": True, "reason": "两服轮播配置字段不一致", "different_fields": _differences(b, c)}
    dest = left["destination"]
    if b["type"] not in _DESTINATIONS:
        return {**record, "reason": "网页、预留或未知跳转"}
    other = right["destination"]
    if (bool(dest) != bool(other) and left.get("destination_table_verified") and right.get("destination_table_verified")):
        return {**record, "explicit_conflict": True, "reason": "两服目标表均已核实，但仅一服包含该跳转目标"}
    if dest and other and dest != other:
        return {**record, "explicit_conflict": True, "reason": "两服完整跳转目标配置不一致", "different_fields": _differences(dest, other)}
    if not dest or not other or not (left["title"] and right["title"]):
        return {**record, "reason": "缺少目标配置或两服本地标题"}
    if b["show"] != 1 or b["timelimitId"] <= 0:
        return {**record, "reason": "显示开关关闭或排期标识无效"}
    record.update(same_event=True, destination_table=_DESTINATIONS[b["type"]][0])
    if b["type"] == 1:
        return {**record, "page": dest["page"], "reason": "功能跳转，可能指向商城或渠道"}
    if b["type"] == 5:
        return {**record, "reason": "观测卡池，标题无法代表图中所有概率或条件"}
    record.update(event_type=dest["type"], event_time_id=dest["timelimit"], end_display_type=dest["endShowType"])
    if (dest["show"] != 1 or dest["systemId"] != dest["id"] or dest["timelimit"] <= 0
            or left["event_title"] != left["title"] or right["event_title"] != right["title"]):
        return {**record, "reason": "活动自身的标题、功能编号、展示开关或排期标识未能核实"}
    if any(dest[k] for k in ("currencyid", "ptShopId", "ptCurrencyId", "eventShareQR")):
        return {**record, "reason": "活动配置包含货币、积分商店或外部分享入口"}
    if any(CURRENCY.search(t) or _SENSITIVE.search(t) for t in (left["title"], right["title"])):
        return {**record, "reason": "活动标题含金额、比例或消费条款"}
    if dest["endShowType"] == 1:
        return {**record, "reason": "限时活动只有排期编号，标题识别词框不能排除框内紧邻的日期或角标"}
    if dest["endShowType"] != 2:
        return {**record, "reason": "结束展示为特殊或未知类型，本地表只有排期编号，无法核对具体起止时刻"}
    return {**record, "candidate_for_localization": True,
            "reason": "两服启用、结束展示为永久，目标行和各自本地标题一致，仍须核实图片中的其他内容"}


def read_banner_bindings(jp_catalog_dir, cn_catalog_dir):
    """Map each local picture to evidence; candidates still require independent pixel/content checks."""
    jl, jp = _catalog(jp_catalog_dir, "JP")
    cl, cn = _catalog(cn_catalog_dir, "CN")
    if jl and cl and jl != cl:
        return {p: {"same_event": False, "candidate_for_localization": False, "explicit_conflict": False,
                    "title_pixels_only_candidate": False,
                    "reason": "两服目录属于不同资源层"}
                for p in sorted(jp.keys() | cn.keys())}
    rows = {}
    for path in sorted(jp.keys() | cn.keys()):
        row = _compare(jp.get(path), cn.get(path))
        if jl and cl and (path not in jp or path not in cn):
            row.update(explicit_conflict=True, reason="两服均已读取有效轮播配置，仅一服指向此图片")
        rows[path] = row
    return rows
