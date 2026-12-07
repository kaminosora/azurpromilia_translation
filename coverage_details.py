"""Build a local, searchable view of retained and relaxed gameplay rows."""

import argparse
import base64
from collections import Counter
from functools import lru_cache
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote

from coverage_report import mode_label, pack_overview, pack_rows
from translate import atomic_write


FILENAME = "未对齐明细.html"
_CACHE_META = re.compile(rb'<meta name="azp-pack-report" content="1/(cautious|relaxed)/(auto|conservative)">')


def cached_details_match(path, mode=None, pack_policy=None):
    """Only reuse a saved report which records this report format and the selected policies."""
    try:
        with Path(path).open("rb") as stream:
            marker = _CACHE_META.search(stream.read(512))
    except (FileNotFoundError, IsADirectoryError):
        return False
    return bool(marker and (mode is None or marker[1].decode() == mode)
                and (pack_policy is None or marker[2].decode() == pack_policy))


MISMATCH = ("number_mismatch", "format_mismatch")
REASONS = {
    "number_mismatch": "数字或数量表述未对齐",
    "format_mismatch": "格式或参数未对齐",
    "protected_shop": "商城价格或购买权益差异",
    "regional_price": "命中地区金额规则",
    "regional_service": "命中渠道或发行规则",
    "jp_only": "仅日服有此键",
    "empty_cn": "国服同键缺译",
    "jp_not_implemented": "日服标记未实装",
    "pack_retained": "关联的语言表和字符串池需成对保留",
}

# These are descriptive Chinese names for the resource tables. Actual screens
# can reuse rows from several tables or use a row more than once.
TABLE_NAMES = {
    "abbys_buff": "深渊增益", "achievement": "成就", "buff_info": "增益效果",
    "common_condition": "通用条件", "common_item": "通用物品", "enemy": "敌人资料",
    "errorCode": "错误提示", "game_events": "活动", "game_events_cul_eventoption": "养成事件选项",
    "game_events_cul_eventstep": "养成事件步骤", "game_events_cul_shop": "养成活动商店",
    "game_events_cul_skill_tree": "养成技能树", "game_events_follow": "活动关注提示",
    "game_events_reward": "活动奖励", "guide_pic": "图文引导", "guide_words": "操作引导",
    "hero_clothing": "角色服装", "hero_grade": "角色升阶", "home_buff_count": "家园增益",
    "home_technology": "家园科技", "introduction": "系统说明", "journey_task": "旅程任务",
    "library_readings": "藏书与读物", "mail_bonus_c": "奖励邮件",
    "mall_recharge_diamond": "商城充值档位", "mall_web": "网页商城",
    "optionData": "选项", "optionData_unused": "未使用的选项表", "pami_letter_text": "信件正文",
    "pc_button_hint": "键鼠按键提示", "pet": "奇波资料", "pet_skin": "奇波装扮",
    "quickbar_item": "快捷栏物品", "skill_entry": "技能词条", "skill_level": "技能等级说明",
    "story_convenient": "简易剧情对话", "story_text": "剧情台词", "task_step": "任务步骤",
    "words": "通用界面与交互", "world_spawner": "世界生成对象",
}

# Manual same-name sprite comparison on the recorded hotfix pair. The normal
# atlas passes only log candidates they attempted. Exclusions from this audit
# are never carried forward to a different pair of client revisions.
_AUDITED_ATLAS_EXCLUSIONS = {
    ("EntrustTask", "tex_dungeonentrust_word_js"): "委托任务图集使用多纹理或额外对象。",
    ("RecommendPage", "tex_recommend_vehicle_img_cl1_main_title"): "推荐页图集使用多纹理或额外对象。",
    ("RecommendPage", "tex_shopclothing_word_title"): "推荐页图集使用多纹理或额外对象。",
    ("Login", "tex_icon_game_name"): "登录标记，人工核对后保留原图。",
    ("PetBox", "tex_pet_bg_card"): "奇波箱卡片背景，人工核对后保留原图。",
    ("Scenario_Cul104001", "tex_cul104001_end_word_07"): "活动结尾素材，人工核对后保留原图。",
}

_CSS = """
*{box-sizing:border-box}html{color-scheme:light}
body{margin:0;background:#f5f7f8;color:#1e2930;font:16px/1.58 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1460px;margin:auto;padding:clamp(18px,4vw,55px)}
h1{font-size:clamp(26px,4vw,42px);line-height:1.2;margin:5px 0 12px}p{margin:7px 0}
header{margin-bottom:24px}.muted,small{color:#475a65}
.panel{background:white;border:1px solid #c8d3d8;border-radius:9px;overflow:hidden;margin:15px 0}
details{padding:12px 16px}summary{cursor:pointer;font-weight:650;color:#084e5c}
.view-choice{max-width:22em;margin-bottom:16px}.view-choice[hidden]{display:none}
.filters{display:grid;grid-template-columns:minmax(165px,1fr) minmax(270px,1.7fr) minmax(220px,2fr);gap:14px;padding:16px}
label{display:grid;gap:4px;font-size:14px;font-weight:650}input,select,button{font:inherit}
input,select{border:1px solid #859ba5;border-radius:4px;background:#fff;color:inherit;padding:9px;min-width:0;width:100%}
button{border:1px solid #9db0b8;background:#f7fbfc;border-radius:4px;color:#134353;cursor:pointer;padding:5px 12px}
button:hover:enabled{background:#e2eff3}button:disabled{opacity:.45;cursor:default}button:focus-visible,select:focus-visible,input:focus-visible,summary:focus-visible{outline:3px solid #358eac}
.tablewrap{overflow:auto}table{border-collapse:collapse;width:100%;text-align:left}th{background:#eaf0f2;color:#334a54;font-weight:650}
th,td{padding:9px 12px;vertical-align:top;border-bottom:1px solid #dce3e7}tr:last-child td{border-bottom:0}
.rows{table-layout:fixed;min-width:740px}.rows th:first-child{width:24%}.rows td:first-child{font-size:14px}
.original{white-space:pre-wrap;overflow-wrap:anywhere;tab-size:4}.rows code{display:block;overflow-wrap:anywhere;color:#405763}
.reason{display:inline-block;color:#16516a;margin:4px 0}.absent{color:#63717a}
.summarytable{width:auto;margin-top:12px}.summarytable th,.summarytable td{padding:5px 12px}
.summarytable td:not(:first-child){text-align:right}.summarytable button{background:transparent;padding:1px 0;border:0;text-align:left;text-decoration:underline;text-underline-offset:3px}
.pages{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap;padding:10px 16px;background:#f6f9fa}
.pages div{display:flex;gap:8px;align-items:center}.empty{padding:18px}.empty[hidden]{display:none}
@media(max-width:760px){.filters{grid-template-columns:1fr}.rows{min-width:680px}main{padding:14px}}
"""

_JS = r"""
"use strict";
const source = JSON.parse(document.getElementById("data").textContent);
const {labels, reasons} = source;
const q = (id) => document.getElementById(id);
const mismatch = new Set(["number_mismatch","format_mismatch"]);
const title = name => labels[name] ? labels[name] + " · " + name : name;
const num = value => value.toLocaleString("zh-CN");
function node(tag, text, className) {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  if (className) e.className = className;
  return e;
}
function option(select, value, name) { select.add(new Option(name, value)); }
const otherType=q("resource-type"), otherSearch=q("resource-query");
const limit=40;
let resourcePage=0;
option(otherType,"","全部资源类型");
for (const kind of new Set(source.resources.map(r=>r.kind))) option(otherType,kind,kind);
function showResources() {
  const word=otherSearch.value.trim().toLowerCase(), fragment=document.createDocumentFragment();
  const found=source.resources.filter(item=>(!otherType.value || item.kind===otherType.value) &&
      (!word || [item.key,item.detail,item.kind,item.layer].some(s=>s.toLowerCase().includes(word))));
  for (const item of found.slice(resourcePage*limit,(resourcePage+1)*limit)) {
    const tr=node("tr"), identity=node("td");
    identity.append(node("strong",item.kind),node("code",item.layer));
    tr.append(identity,node("td",item.key,"original"),node("td",item.detail,"original"));
    fragment.append(tr);
  }
  q("resource-body").replaceChildren(fragment);
  const pages=Math.ceil(found.length/limit);
  q("resource-count").textContent = "当前筛选 " + num(found.length) + " 项" +
      (pages ? "　·　第 " + (resourcePage+1) + " / " + pages + " 页" : "");
  q("resource-prev").disabled=resourcePage===0; q("resource-next").disabled=resourcePage+1>=pages;
}
function filterResources() { resourcePage=0; showResources(); }
otherType.addEventListener("change",filterResources); otherSearch.addEventListener("input",filterResources);
q("resource-prev").addEventListener("click",()=>{resourcePage--;showResources();});
q("resource-next").addEventListener("click",()=>{resourcePage++;showResources();});
showResources();
const view=q("view"), reason=q("reason"), table=q("table"), search=q("query");
const extraReasons={number_mismatch:"放宽数字检查", format_mismatch:"放宽格式或参数检查"};
option(view, "retained", "保留日文");
if (source.mode === "relaxed") {
  option(view, "relaxed", "宽松额外改写");
  if (source.relaxedRows.length) view.value = "relaxed";
} else {
  view.closest("label").hidden = true;
}
let rows=[], matched=[], page=0;
function changeView() {
  const extra = view.value === "relaxed";
  rows = extra ? source.relaxedRows : source.rows;
  const byTable = new Map(), present = new Set();
  for (const row of rows) {
    if (!byTable.has(row.table)) byTable.set(row.table, {total:0, num:0, fmt:0});
    const tally = byTable.get(row.table);
    tally.total++;
    if (row.reason === "number_mismatch") tally.num++;
    if (row.reason === "format_mismatch") tally.fmt++;
    present.add(row.reason);
  }
  const sorted=[...byTable.keys()].sort((a,b) => {
    const x=byTable.get(a), y=byTable.get(b);
    return y.num+y.fmt-x.num-x.fmt || y.total-x.total || a.localeCompare(b);
  });
  reason.replaceChildren();
  if (!extra && [...present].some(key=>mismatch.has(key))) option(reason, "mismatch", "数字和格式未对齐");
  option(reason, "all", extra ? "全部放宽原因" : "全部保留原因");
  const displayed = extra ? extraReasons : reasons;
  for (const key of [...new Set([...Object.keys(displayed),...present])]) {
    if (present.has(key)) option(reason,key,displayed[key] || key);
  }
  table.replaceChildren(); option(table,"","全部语言表");
  q("summary-title").textContent = extra ? "按表查看宽松额外改写数量" : "按表查看非空保留行数量";
  q("summary-other").hidden = extra;
  q("summary-body").replaceChildren();
  for (const name of sorted) {
    option(table,name,title(name));
    const t=byTable.get(name), tr=node("tr");
    const cell=node("td"), button=node("button", title(name));
    button.type = "button";
    button.addEventListener("click", () => {
      table.value=name; reason.value=!extra && t.num+t.fmt ? "mismatch" : "all"; search.value="";
      filter(); q("results").scrollIntoView();
    });
    cell.append(button); tr.append(cell,node("td",num(t.num)),node("td",num(t.fmt)));
    if (!extra) tr.append(node("td",num(t.total-t.num-t.fmt)));
    q("summary-body").append(tr);
  }
  q("jp-heading").textContent = extra ? "改写前的日服原文" : "保留的日服原文";
  q("cn-heading").textContent = extra ? "已写入的中文" : "国服同键原文";
  filter();
}
function filter() {
  const word = search.value.trim().toLowerCase();
  matched = rows.filter(r => (reason.value==="all" || (reason.value==="mismatch" ? mismatch.has(r.reason) : r.reason===reason.value))
    && (!table.value || r.table===table.value)
    && (!word || [r.jp,r.cn,r.id,title(r.table)].some(v=>v && v.toLowerCase().includes(word))));
  page=0; render();
}
function render() {
  const body=q("body"), fragment=document.createDocumentFragment();
  for (const r of matched.slice(page*limit,(page+1)*limit)) {
    const tr=node("tr"), info=node("td");
    const label = (view.value === "relaxed" ? extraReasons : reasons)[r.reason] || r.reason;
    info.append(node("strong",labels[r.table] || r.table),node("code",r.table),node("span",label,"reason"),node("code",r.id));
    tr.append(info,node("td",r.jp,"original"),node("td",r.cn || (r.reason==="jp_only" ? "国服无此行号" : "国服原文为空"),r.cn ? "original" : "absent"));
    fragment.append(tr);
  }
  body.replaceChildren(fragment);
  const pages = Math.ceil(matched.length / limit);
  q("state").textContent = "当前筛选 " + num(matched.length) + " 行" +
    (matched.length ? "　·　第 " + (page+1) + " / " + pages + " 页" : "");
  q("prev").disabled = page===0; q("next").disabled = page+1>=pages;
  q("empty").hidden = matched.length>0;
}
reason.addEventListener("change",filter); table.addEventListener("change",filter); search.addEventListener("input",filter);
view.addEventListener("change",changeView);
q("prev").addEventListener("click",()=>{if(page>0){page--;render();}});
q("next").addEventListener("click",()=>{if((page+1)*limit<matched.length){page++;render();}});
changeView();
"""


@lru_cache(maxsize=8)
def _read_values(segment, kind, keys):
    from static_ui import _STARTUP_NAME, _static_table, _unpack_segment
    from startup import _table, find_text_asset
    with tempfile.TemporaryDirectory() as temp:
        _, node = _unpack_segment(segment, Path(temp))
        raw = node.read_bytes()
    if kind == "static":
        rows = _static_table(raw)[-1]
        return {key: rows[key] for key in keys if key in rows}
    header, rows, _, _ = _table(raw, find_text_asset(raw, _STARTUP_NAME))
    return {key: rows[key][0][header.index("jp")] for key in keys if key in rows}


def staged_ui_values(stage, report, plan):
    """Read reported keys back from the local plan's verified staged files."""
    from local_catalog import CACHE, DLL_HASH, digest
    # Rendering a copied or archived report must never fetch the native reader.
    dll = CACHE / "AzurPromiliaJP2TC.dll"
    if not report.get("static_ui") or not dll.is_file() or digest(dll) != DLL_HASH:
        return {}
    staged = (stage / "files").resolve()
    hashes = {entry["path"]: entry["patched_sha256"] for entry in plan.get("entries", [])}
    compare_builtin = {row["key"] for part in report["static_ui"] for kept in part.get("preserved", [])
                       if kept["layer"] == "active" and kept["kind"] == "static"
                       for row in kept.get("available_text", [])}
    values = {}
    for part in report["static_ui"]:
        relative = part.get("relative_path", "")
        path = (staged / relative).resolve()
        if relative not in hashes or not path.is_relative_to(staged) or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                # The final plan may include later image edits in the same pack.
                checksum = hashlib.sha256()
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    checksum.update(block)
                if checksum.hexdigest() != hashes[relative]:
                    continue
                length = stream.tell()
                for edit in part["edits"]:
                    keys = set(edit["stats"].get("untranslated", []))
                    if edit["layer"] == "builtin" and edit["kind"] == "static":
                        keys.update(compare_builtin)
                    if not keys or edit["kind"] not in ("static", "startup"):
                        continue
                    offset, size = edit["segment"]
                    if not (0 <= offset <= length and 0 < size <= min(length - offset, 16 * 1024 * 1024)):
                        continue
                    stream.seek(offset)
                    segment = stream.read(size)
                    if len(segment) == size:
                        result = _read_values(segment, edit["kind"], tuple(sorted(keys)))
                        values.update({(edit["layer"], edit["kind"], key): text for key, text in result.items()})
        except (OSError, ValueError, KeyError):
            # Optional decoder unavailable or the cached format is unsupported.
            # The report still has the original resource keys.
            continue
    return values


def resource_rows(report, versions=None, ui_values=None):
    """Collect recorded non-main-table decisions, merging duplicate layer entries."""
    entries = {}
    def add(kind, key, detail, layer=""):
        entries.setdefault((kind, key, detail), set()).add({"active": "热更", "builtin": "内置"}.get(layer, layer))

    for part in report.get("static_ui", []):
        for kept in part.get("preserved", []):
            kind = "静态界面" if kept["kind"] == "static" else "更新提示"
            add(kind, part["relative_path"], part["skipped"], kept["layer"])
            for row in kept.get("available_text", []):
                detail = f"保留的日文　{row['jp']}\n可匹配的中文（未写入此层）　{row['cn']}"
                if row.get("prefab"):
                    detail += "\n同键控件中的中文来源　" + row["prefab"]
                if kept["layer"] == "active" and kept["kind"] == "static":
                    builtin = (ui_values or {}).get(("builtin", "static", row["key"]))
                    if builtin is not None:
                        detail += "\n内置层补丁同键回读　" + (builtin or "（空白）")
                add("固定文案对照", row["key"], detail, kept["layer"])
            if kept.get("available_text_warning"):
                add(kind, part["relative_path"], kept["available_text_warning"], kept["layer"])
        for edit in part["edits"]:
            for key, asset in edit["stats"].get("prefab_sources", {}).items():
                add("控件来源文案", key, "从控件同键的原文生成并写入本层：" + asset, edit["layer"])
            for key in edit["stats"].get("additional_keys_over_capacity", []):
                add("固定文案容量", key, "包含新增控件文案时，压缩段超过当前清单长度。本次使用之前可容纳的内容。", edit["layer"])
            for key in edit["stats"].get("untranslated", []):
                kind = "静态界面" if edit["kind"] == "static" else "更新提示"
                value = (ui_values or {}).get((edit["layer"], edit["kind"], key))
                detail = "构建记录保留此键，未逐键记录失败原因。"
                if value is not None:
                    detail = "日服原文　" + (value if value.strip() else "（空白）")
                add(kind, key, detail, edit["layer"])
    for key in report.get("startup", {}).get("untranslated", []):
        add("启动文字", key, "未匹配可用译文。", "内置")
    sdk = report.get("sdk", {})
    for category, desc in (("missing_chs", "日服 SDK 简中词典缺项"), ("token_mismatch", "两种语言的格式参数不同")):
        for key in sdk.get(category, []):
            add("账号 SDK", key, desc, "内置")
    carousel = report.get("carousel", [])
    carousel_paths = {row["path"] for row in carousel}
    banner_status = {"replaced": "已写入中文图", "identical": "两服原图相同", "skipped": "保留日服原图",
                     "missing": "配置引用的本地图未找到", "unreviewed": "画面对应关系待确认", "reviewed": "已核对并保留"}
    for row in carousel:
        for layer, entry in row["layers"].items():
            outcome, binding = entry["outcome"], entry["binding"]
            lines = [banner_status.get(outcome["status"], outcome["status"])]
            if outcome.get("reason"):
                lines.append(outcome["reason"])
            decision = outcome.get("carousel", {}).get("reason")
            if decision and decision not in lines:
                lines.append(decision)
            if binding:
                titles = " / ".join(t for t in (binding.get("jp_title"), binding.get("cn_title")) if t)
                if titles:
                    lines.append("投放标题　" + titles)
                lines.append(binding.get("reason") or "本层本地轮播配置包含此项")
            else:
                lines.append("从轮播图片目录发现，本层本地配置未提供可核实的投放记录")
            add("轮播广告", row["path"], "。".join(lines), layer)
    for item in report.get("texture_selection", {}).get("images", []):
        if item["path"] in carousel_paths:
            continue
        for layer, outcome in item["layers"].items():
            if outcome["status"] == "replaced":
                continue
            detail = outcome.get("reason") or ("目标像素原本相同" if outcome["status"] == "identical" else outcome["status"])
            if layer == "active" and outcome["status"] == "skipped" and item["layers"].get("builtin", {}).get("status") == "replaced":
                detail += " 内置层的同名图片已写入中文。"
            add("地区图片", item["path"], detail, layer)
    sprites = {}
    for section in ("atlas_selection", "atlas_fit_selection"):
        for atlas, layers in report.get(section, {}).get("layers", {}).items():
            for layer, results in layers.items():
                for sprite, result in results.items():
                    sprites.setdefault((atlas, layer, sprite), []).append(result)
    for (atlas, layer, sprite), outcomes in sprites.items():
        if "replaced" not in outcomes:
            add("图集字标", atlas + " / " + sprite, "。".join(dict.fromkeys(outcomes)), layer)
    if versions == {"JP": "3299062", "CN": "3271113"}:
        for (atlas, sprite), detail in _AUDITED_ATLAS_EXCLUSIONS.items():
            if (atlas, "active", sprite) not in sprites:
                add("图集字标", atlas + " / " + sprite, detail, "热更逐项核对")
    for movie, result in report.get("media_selection", {}).get("skipped", {}).items():
        desc = result["reason"] if isinstance(result, dict) else result
        if isinstance(result, dict) and "cn_bytes" in result and "jp_bytes" in result:
            desc += f"。国服 {result['cn_bytes']:,} 字节，日服 {result['jp_bytes']:,} 字节。"
        add("剧情视频", movie, desc)
    return pack_rows(report) + [{"kind": kind, "key": key, "detail": detail, "layer": "、".join(sorted(layers))}
                                for (kind, key, detail), layers in entries.items()]


def read_rows(path):
    dataset = []
    with path.open(encoding="utf-8") as entries:
        for line in entries:
            row = json.loads(line)
            if (not all(isinstance(row.get(key), str) for key in ("id", "table", "jp", "reason")) or
                    not re.fullmatch(r"-?[0-9]+", row["id"]) or
                    (row.get("cn") is not None and not isinstance(row["cn"], str))):
                raise ValueError("逐行清单的文字或行号格式不正确")
            dataset.append(row)
    return dataset


def write_details(stage, output=None):
    """Write the self-contained HTML for a validated stage and return its path."""
    stage = Path(stage)
    report = json.loads((stage / "report.json").read_bytes())
    plan = json.loads((stage / "plan.json").read_bytes())
    mode = plan.get("mode")
    pack_intro = pack_overview(report, plan)
    policy = plan.get("pack_policy")
    versions = plan["versions"]["active"]
    destination = Path(output) if output is not None else stage / FILENAME
    if destination.suffix.lower() != ".html":
        raise ValueError("明细报告输出文件须使用 .html 后缀")
    dataset = read_rows(stage / "retained-active.jsonl")
    actual = Counter(r["reason"] for r in dataset)
    for reason in MISMATCH:
        if actual[reason] != report["active"]["counts"].get(reason, 0):
            raise ValueError("未对齐明细的行数与生成报告不一致")
    extra = read_rows(stage / "relaxed-active.jsonl") if mode == "relaxed" else []
    extra_counts = Counter(r["reason"] for r in extra)
    if mode == "relaxed" and (set(extra_counts).difference(MISMATCH) or
                              extra_counts != +Counter(report["active"]["relaxed_counts"])):
        raise ValueError("宽松额外改写明细的行数或原因与生成报告不一致")
    payload = json.dumps({"mode": mode, "packPolicy": policy, "versions": versions, "labels": TABLE_NAMES, "reasons": REASONS,
                          "rows": dataset, "relaxedRows": extra,
                          "resources": resource_rows(report, versions, staged_ui_values(stage, report, plan))},
                         ensure_ascii=False, separators=(",", ":"))
    # A JSON script element still recognizes </script> in literal JSON. Make
    # all markup delimiters ordinary JSON escapes before embedding the data.
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    digest = base64.b64encode(hashlib.sha256(_JS.encode()).digest()).decode("ascii")
    def local_link(name):
        path = (stage / name).resolve()
        try:
            return quote(Path(os.path.relpath(path, destination.parent.resolve())).as_posix(), safe="/.")
        except ValueError:  # On Windows the user can export the HTML to a different drive.
            return escape(path.as_uri(), quote=True)
    intro = (f"保留日文的非空行共 {len(dataset):,} 条，其中数字差异 {actual['number_mismatch']:,} 条、"
             f"格式或参数差异 {actual['format_mismatch']:,} 条。")
    extra_link = ""
    if mode == "relaxed":
        intro += (f"宽松模式额外写入中文 {len(extra):,} 条，其中数字差异 {extra_counts['number_mismatch']:,} 条、"
                  f"格式或参数差异 {extra_counts['format_mismatch']:,} 条。")
        extra_link = f'<a href="{local_link("relaxed-active.jsonl")}">宽松额外改写清单（JSONL）</a>　'
    marker = (f'<meta name="azp-pack-report" content="1/{mode}/{policy}">' if policy and mode in ("cautious", "relaxed") else "")
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">{marker}<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>游戏主表替换明细</title><style>{_CSS}</style></head><body><main>
<header><p class="muted">{mode_label(mode)}　·　构建时的日服热更 {escape(str(versions['JP']))}　国服热更 {escape(str(versions['CN']))}</p>
<h1>游戏主表替换明细</h1><p>{intro}</p>
<p>{escape(pack_intro)}</p>
<p class="muted">每行对应一个资源行号，同一句话可能用于多个技能等级。表名反映数据用途，具体画面可能复用同一条文字。</p>
<p><a href="{local_link('retained-active.jsonl')}">保留日文清单（JSONL）</a>　{extra_link}<a href="{local_link('report.json')}">完整构建记录（JSON）</a></p></header>
<label class="view-choice"{'' if mode == 'relaxed' else ' hidden'}>查看记录<select id="view"></select></label>
<details class="panel"><summary id="summary-title">按表查看数量</summary><div class="tablewrap">
<table class="summarytable"><thead><tr><th>内容与原始表名</th><th>数字差异</th><th>格式差异</th><th id="summary-other">其他保留行</th></tr></thead><tbody id="summary-body"></tbody></table></div></details>
<details class="panel"><summary>查看资源包核验、整包保留、固定文案和图片</summary>
<p class="muted">可输入界面文字、图片名或 .r 文件名。选择“资源包结构复核”可查看候选文件与官方清单的核对结果。历史拒载记录描述当时的文件。记录中的“热更”和“内置”是两份独立资源，同一界面在游戏中取用哪一份需实际确认。</p>
<div class="filters"><label>资源类型<select id="resource-type"></select></label><label>查找资源<input type="search" id="resource-query" placeholder="日文、中文、键、图片名或保留原因"></label></div>
<div class="pages"><span id="resource-count" role="status"></span><div><button id="resource-prev" type="button">上一页</button><button id="resource-next" type="button">下一页</button></div></div>
<div class="tablewrap"><table class="rows"><thead><tr><th>资源类型 / 层</th><th>键或资源名称</th><th>构建记录</th></tr></thead><tbody id="resource-body"></tbody></table></div></details>
<section class="panel" id="results" aria-label="逐行对照"><div class="filters">
<label>原因<select id="reason"></select></label><label>语言表<select id="table"></select></label>
<label>搜索<input id="query" type="search" placeholder="日文、中文、表名或完整行号"></label></div>
<div class="pages"><span id="state" role="status"></span><div><button id="prev" type="button">上一页</button><button id="next" type="button">下一页</button></div></div>
<div class="tablewrap"><table class="rows"><thead><tr><th>语言表 / 原因 / 行号</th><th id="jp-heading">日服原文</th><th id="cn-heading">国服同键原文</th></tr></thead><tbody id="body"></tbody></table></div>
<p id="empty" class="empty" hidden>没有符合条件的行，可更换表或搜索词。</p></section>
<noscript>启用 JavaScript 后可以筛选。也可以用文本编辑器读取上方链接的逐行清单。</noscript>
</main><script type="application/json" id="data">{payload}</script><script>{_JS}</script></body></html>"""
    encoded = doc.encode("utf-8")
    if not destination.is_file() or destination.read_bytes() != encoded:
        atomic_write(destination, encoded)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从已生成的补丁生成可离线筛选的日服保留原文表。")
    parser.add_argument("stage", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    print(write_details(args.stage, args.out))
