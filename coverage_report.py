"""Write a readable overview alongside the detailed native resource plan."""


def mode_label(mode):
    if mode is None:
        return "旧版补丁（未记录模式）"
    return {"cautious": "谨慎模式", "relaxed": "宽松模式"}[mode]


def pack_overview(report, plan):
    validation = report.get("pack_validation")
    if validation is None and "pack_policy" not in plan:
        return "旧版构建未记录资源包策略和逐包核验结果。"
    from pack_policy import POLICIES
    policy = plan.get("pack_policy")
    if not validation or policy not in POLICIES or validation.get("policy") != policy:
        raise ValueError("构建记录与计划的资源包策略不一致，请重新生成。")
    verified = sum(row["valid"] for row in validation["audits"].values())
    return (f"资源包策略为「{POLICIES[policy]}」。{verified} 个改动的 default_package 包通过结构复核，"
            f"{len(validation['retained'])} 个包按本次策略或核验结果保留原版。"
            f"本机有 {len(validation['incidents'])} 条已归属所选日服的历史拒载记录。")


def pack_rows(report):
    """Describe current structural checks separately from historical runtime evidence."""
    validation = report.get("pack_validation", {})
    rows = []
    def add(kind, path, detail):
        layer = "内置" if path.startswith("StreamingAssets/") else "热更"
        rows.append({"kind": kind, "key": path, "layer": layer, "detail": detail})

    for path, reason in sorted(validation.get("retained", {}).items()):
        add("整包保留", path, reason)
    for path, audit in sorted(validation.get("audits", {}).items()):
        changes = audit["changed_segments"]
        objects = sum(s.get("objects", 0) for s in changes)
        changed = sum(s.get("changed_objects", 0) for s in changes)
        result = "候选通过结构复核" if audit["valid"] else "候选未通过结构复核"
        lines = [f"{result}。{len(changes)} 个改动段，{audit['unchanged_segments']} 个未改段。"
                 f"已解析的改动段中有 {objects:,} 个 Unity 对象，其中 {changed:,} 个对象的内容改变。",
                 f"官方清单　{audit['catalog']}　SHA-256 {audit['catalog_sha256']}",
                 f"日服原件 SHA-256　{audit['original_sha256']}",
                 f"汉化候选 SHA-256　{audit['patched_sha256']}"]
        if "shared_catalog" in audit:
            lines.append(f"共用此物理文件的另一层清单　{audit['shared_catalog']}　SHA-256 {audit['shared_catalog_sha256']}")
        lines.extend(audit["errors"])
        add("资源包结构复核", path, "\n".join(lines))
    for event in validation.get("incidents", []):
        path = event["path"]
        lines = [f"本机游戏日志曾记录 CRC 不符并删除这个路径的文件。"
                 f"当时日服期望 CRC32 为 {event['original_crc32']}，被拒文件 CRC32 为 {event['rejected_crc32']}。"]
        if "rejected_sha256" in event:
            lines.append(f"当时安装收据对应的被拒文件 SHA-256　{event['rejected_sha256']}")
        if "original_sha256" in event:
            lines.append(f"当时安装收据对应的原件 SHA-256　{event['original_sha256']}")
        if "rejected_sha256" not in event:
            lines.append("这次历史事件的内容身份只追溯到 CRC32。")
        add("历史拒载记录", path, "\n".join(lines))
    for layer, label in (("active", "热更"), ("builtin", "内置")):
        for path, reason in report.get(layer, {}).get("retained_dependencies", {}).items():
            rows.append({"kind": "语言表与字符串池", "key": path, "layer": label,
                         "detail": f"此路径触发同层语言表与字符串池成对保留。{reason}"})
    return rows


def picture_coverage(pictures):
    counts = pictures.get("by_layer_counts", {})
    if "active" not in counts or "builtin" not in counts:
        return f"地区图片中有 {pictures.get('counts', {}).get('replaced', 0)} 个路径至少在一层写入。"
    partial = sum(row["layers"].get("builtin", {}).get("status") == "replaced" and
                  row["layers"].get("active", {}).get("status") == "skipped"
                  for row in pictures.get("images", []))
    text = (f"地区图片写入情况：热更层 {counts['active'].get('replaced', 0)} 个路径，"
            f"内置层 {counts['builtin'].get('replaced', 0)} 个路径。")
    if partial:
        text += f"其中 {partial} 个路径仅内置层已写入，热更同名图片保留日服原图。"
    return text


def carousel_rows(pictures, bindings):
    """Join per-layer artwork outcomes to official carousel configuration, including unmatched references."""
    from banner_artwork import is_main_banner
    rows = {}
    seen = set()
    for picture in pictures["images"]:
        path = picture["path"]
        logical = path.removeprefix("Assets/ResourcesLang/jp/").removeprefix("Assets/ResourcesAssets/")
        for layer, outcome in picture["layers"].items():
            binding = bindings.get(layer, {}).get(logical)
            if binding is None and not is_main_banner(logical):
                continue
            rows.setdefault(path, {})[layer] = {"outcome": outcome, "binding": binding}
            seen.add((logical, layer))
    for layer, references in bindings.items():
        for path, binding in references.items():
            if (path, layer) not in seen:
                rows.setdefault(path, {})[layer] = {
                    "outcome": {"status": "missing", "reason": "本地日服图片清单没有解析到此配置引用的图片"},
                    "binding": binding,
                }
    return [{"path": path, "layers": rows[path]} for path in sorted(rows)]


def summary(report, plan):
    layer = report["active"]
    v = plan["versions"]["active"]
    counts = layer["counts"]
    changed = counts.get("translated", 0) + counts.get("reviewed_interaction", 0)
    table = layer["by_table"]
    lines = ["# 本版本汉化范围", "", f"{mode_label(plan.get('mode'))}。日服热更 {v['JP']}，国服热更 {v['CN']}。"
             f"共生成 {len(plan['entries'])} 个日服资源文件。", "",
             pack_overview(report, plan), "",
             f"主表共有 {layer['tables']} 张语言表、{layer['rows']:,} 行。"
             f"其中 {changed:,} 行实际写入中文，{counts.get('identical', 0):,} 行原文相同，"
             f"{counts.get('empty_jp', 0):,} 行是日服空槽。", ""]
    if plan.get("mode") == "relaxed":
        relaxed = layer["relaxed_counts"]
        numbers = relaxed.get("number_mismatch", 0)
        formats = relaxed.get("format_mismatch", 0)
        lines += [f"已写入的中文里，宽松模式额外改写 {numbers + formats:,} 行，"
                  f"其中数字差异 {numbers:,} 行、格式或参数差异 {formats:,} 行。"
                  " [查看宽松额外改写清单](relaxed-active.jsonl)", ""]
    lines += ["| 部分常用文本 | 改写行数 |", "| --- | ---: |"]
    for name, label in (("story_text","剧情台词"), ("story_convenient","剧情简易对话"),
                        ("task_target","任务目标"), ("common_item","通用物品"),
                        ("skill","技能"), ("skill_level","技能等级说明")):
        if name in table:
            lines.append(f"| {label}（`{name}`） | {table[name].get('translated', 0):,} |")
    lines += ["", "## 主表保留原因", "",
              "| 原因 | 行数 |", "| --- | ---: |"]
    for key, label in (("protected_shop","商城价格或购买权益差异"),("jp_not_implemented","日服标注未实装"),("regional_price","地区金额"),
                       ("regional_service","渠道或发行差异"),("number_mismatch","未能确认数字等值"),
                       ("format_mismatch","未能确认格式或参数兼容"),("jp_only","仅日服有此键"),
                       ("empty_cn","国服缺译"), ("pack_retained","关联的语言表和字符串池需成对保留")):
        lines.append(f"| {label} | {counts.get(key, 0):,} |")
    for item in pack_rows(report):
        if item["kind"] in ("整包保留", "语言表与字符串池"):
            lines.extend(["", f"- {item['layer']}层{item['kind']}　`{item['key']}`　{item['detail']}"])
    lines += ["", "[打开可筛选的未对齐明细](未对齐明细.html)，或下载含非空保留行和 64 位行号的 [逐行清单](retained-active.jsonl)。", "",
              "## 界面、图片与字体", ""]
    for part in report["static_ui"]:
        if part.get("skipped"):
            for kept in part["preserved"]:
                layer_label = "热更" if kept["layer"] == "active" else "内置"
                kind_label = "静态界面文字" if kept["kind"] == "static" else "启动提示"
                candidates = kept.get('available_text')
                lookup = f" 明细可查 {len(candidates):,} 条有中文候选的原文。" if candidates else ""
                lines.append(f"- {layer_label}{kind_label}保留日服原文。{part['skipped']}{lookup}")
        for edit in part["edits"]:
            stat = edit["stats"]
            label = "内置" if edit["layer"] == "builtin" else "热更"
            kind = "静态界面" if edit["kind"] == "static" else "更新提示"
            lines.append(f"- {label}{kind}共 {stat['rows']:,} 键，改写 {stat['changed']:,} 条。")
    pics = report["texture_selection"]
    for layer, label in (("active", "热更"), ("builtin", "内置")):
        banners = [row["layers"][layer] for row in report.get("carousel", []) if layer in row["layers"]]
        if banners:
            configured = sum(b["binding"] is not None for b in banners)
            written = sum(b["outcome"]["status"] == "replaced" for b in banners)
            lines.append(f"- {label}层轮播广告共检查 {len(banners)} 个路径，其中 {configured} 个有本地投放配置记录，"
                         f"{written} 个写入。可在明细中搜索“轮播广告”查看每张图的处理结果。")
    lines += [f"- {picture_coverage(pics)}检查清单共 {pics['candidate_images']} 个，包含同图、装饰和未能适配的项目。",
              f"- 已换入 {report['unique_atlas_labels']} 个图集字标。",
              f"- 本次写入 {len(report['media'])} 段剧情视频，另有 {len(report['media_selection']['skipped'])} 段保留日服画面。"]
    for part in report["fonts"]:
        s = part["stats"]
        lines.append(f"- 字体 `{s['font']}` 补入 {s['added']:,} 个字形，核对字集还有 {s['remaining']:,} 个缺字。")
    lines += ["", "全部逐表统计和按资源分类的原因见 [详细报告](report.json)。"
              "以上数字来自本机资源回读。实际页面还可能使用服务器下发的文字或其他素材。", ""]
    return "\n".join(lines)
