"""Build versioned native JP language resources locally and install them reversibly."""

import argparse
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import gameplay
import local_catalog
import native_install
import update_workflow
from coverage_details import cached_details_match, write_details
from version_preflight import catalog_hashes
from translate import (DEFAULTS, PROJECT, TARGET, atomic_write, closed_game,
                       data_dir, ensure_official, exclusive, manifest_info, sha)
from startup import _table, build_startup, find_text_asset
from ui_assets import _dictionary, build_ui_patch


MODULES = ("full_translation.py", "gameplay.py", "gametables.py", "local_catalog.py", "shared_text.py",
           "startup.py", "ui_assets.py", "text_format.py", "static_ui.py", "static_ui.ps1", "graphics_media.py",
           "graphics_textures.py", "graphics_reviewed.py", "graphics_prefabs.py", "graphics_atlases.py",
           "game_fonts.py", "translate.py", "extra_words.py", "reviewed_equivalents.py", "graphics_fitted_titles.py",
           "coverage_report.py", "graphics_atlas_fit.py", "version_preflight.py",
           "prefab_text_sources.py", "prefab_text_sources.ps1", "banner_artwork.py", "banner_ocr.ps1",
           "banner_catalog_binding.py", "pack_policy.py", "pack_incidents.py", "pack_structure.py", "pack_structure.ps1")


def ui_pack_inventory(root):
    # Optional UI packs can arrive after the manifest. Names stay stable when
    # this tool reversibly changes a registered file's contents.
    layers = []
    for relative in ("StreamingAssets/.res/default_package", ".res/default_package/BundleFiles"):
        try:
            with os.scandir(root / relative) as entries:
                names = sorted(entry.name.casefold() for entry in entries
                               if entry.name.lower().endswith(".r") and entry.is_file(follow_symlinks=False))
        except FileNotFoundError:
            names = []
        layers.append(sha("\0".join(names).encode("utf-8")))
    return layers


def fingerprint(regions, mode="cautious", *, pack_policy="auto", incidents=()):
    from banner_artwork import ocr_cache_identity
    from pack_policy import checked_policy
    if mode not in gameplay.MODES:
        raise ValueError(f"未知文本模式：{mode}")
    inputs = {}
    for region, root in regions.items():
        data = catalog_hashes(root, region)
        if region == "JP":
            data["../manifest.json"] = local_catalog.digest(root.parent / "manifest.json")
            player = root.parent / "UnityPlayer.dll"
            if player.is_file():
                data["../UnityPlayer.dll"] = local_catalog.digest(player)
        else:
            data[TARGET] = local_catalog.digest(root / TARGET)
        inputs[region] = data
    engine = {name: local_catalog.digest(PROJECT / name) for name in MODULES if name != "full_translation.py"}
    engine["pack_policy"] = checked_policy(pack_policy)
    engine["pack_incidents"] = list(incidents)
    engine["banner_ocr_models"] = ocr_cache_identity()
    tree = ast.parse((PROJECT / "full_translation.py").read_bytes())
    tree.body = [node for node in tree.body if not (isinstance(node, ast.FunctionDef) and node.name in ("main", "describe"))]
    engine["full_translation.py"] = sha(ast.dump(tree).encode())
    ui_packs = {region: ui_pack_inventory(root) for region, root in regions.items()}
    encoded = json.dumps([engine, inputs, mode, ui_packs], sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest(), inputs


def record_file(path, original, updated, kind, stats):
    return {"path": path, "original_sha256": original, "patched_sha256": updated,
            "kind": kind, "stats": stats}


def validate_files(stage, jp, entries):
    for item in native_install.checked_entries({"schema": 1, "entries": entries}):
        name = item["path"]
        if local_catalog.digest(native_install.local_path(jp, name)) != item["original_sha256"]:
            raise ValueError(f"生成期间日服原文件变化，请完成更新或还原后重试：{name}")
        if local_catalog.digest(native_install.local_path(stage, "files/" + name)) != item["patched_sha256"]:
            raise ValueError(f"生成文件回读不一致：{name}")


def build_stage(regions, destination, temp, inputs, mode="cautious", *, pack_policy="auto", incidents=()):
    from pack_incidents import retained_originals
    from pack_policy import checked_policy
    checked_policy(pack_policy)
    retained = retained_originals(regions["JP"], incidents) if pack_policy == "conservative" else {}
    while True:
        with tempfile.TemporaryDirectory(dir=temp, prefix="verify-") as folder:
            work = Path(folder)
            stage = work / "result"
            rejected = _build_attempt(regions, stage, work, inputs, mode, pack_policy, incidents, retained)
            if not rejected:
                stage.rename(destination)
                return
            if any(name in retained for name in rejected):
                raise ValueError("资源包验证未通过，无法单独还原此资源的依赖。\n" +
                                 "\n".join(f"{n}　{reason}" for n, reason in rejected.items()))
            print("以下候选未通过核验，保留对应原件并重新生成有关联的资源：", rejected, flush=True)
            retained.update(rejected)


def _build_attempt(regions, destination, temp, inputs, mode, pack_policy, incidents, retained_packs):
    from banner_catalog_binding import read_banner_bindings
    from prefab_text_sources import read_prefab_sources
    from static_ui import build_static_ui
    from graphics_media import build_story_videos
    from graphics_textures import build_textures
    from graphics_prefabs import build_prefabs
    from graphics_atlases import build_atlases
    from graphics_atlas_fit import build_atlas_fit
    from game_fonts import build_fonts
    jp, cn = regions["JP"], regions["CN"]
    files = destination / "files"
    files.mkdir(parents=True)
    manifests = dict(inputs["JP"])
    versions = {}
    entries = []
    report = {}
    table_translations = {}
    banner_bindings = {}
    for layer in ("active", "builtin"):
        layer_dir = temp / layer
        print(f"正在核对{('热更' if layer == 'active' else '内置')}层原版语言资源…", flush=True)
        jp_meta = local_catalog.prepare(jp, "JP", layer, layer_dir / "JP", allow_missing_table=layer == "builtin")
        cn_meta = local_catalog.prepare(cn, "CN", layer, layer_dir / "CN", allow_missing_table=layer == "builtin")
        versions[layer] = {"JP": jp_meta["table"]["version"], "CN": cn_meta["table"]["version"]}
        for kind in ("table", "pool"):
            manifests[jp_meta[kind]["manifest_path"]] = jp_meta[kind]["manifest_sha256"]
        if jp_meta["table"].get("missing") or cn_meta["table"].get("missing"):
            report[layer] = {"skipped": "此层主表未落盘", "JP_missing": bool(jp_meta["table"].get("missing")),
                             "CN_missing": bool(cn_meta["table"].get("missing"))}
            continue
        banner_bindings[layer] = read_banner_bindings(layer_dir / "JP", layer_dir / "CN")
        result = layer_dir / "translated"
        retained = destination / f"retained-{layer}.jsonl"
        relaxed = destination / f"relaxed-{layer}.jsonl" if mode == "relaxed" else None
        kept_sources = {jp_meta[k]["path"]: retained_packs[jp_meta[k]["path"]] for k in ("table", "pool")
                        if jp_meta[k]["path"] in retained_packs}
        report[layer] = gameplay.build(layer_dir / "JP", layer_dir / "CN", result, retained,
                                       table_translations=table_translations, mode=mode, relaxed_path=relaxed,
                                       keep_original=bool(kept_sources))
        if kept_sources:
            report[layer]["retained_dependencies"] = kept_sources
        report[layer]["retained_rows_file"] = retained.name
        if relaxed is not None:
            report[layer]["relaxed_rows_file"] = relaxed.name
        for kind in ("table", "pool"):
            original = jp_meta[kind]
            path = original["path"]
            if local_catalog.digest(result / (kind + ".bin")) == original["plain_sha256"]:
                continue
            local_catalog.encode(jp / path, result / (kind + ".bin"), files / path)
            entries.append(record_file(path, original["sha256"], local_catalog.digest(files / path), kind, {}))
    current = (jp / TARGET).read_bytes()
    ensure_official(current, manifest_info(jp))
    donor = (cn / TARGET).read_bytes()
    startup, startup_stats = build_startup(current, donor)
    patched, sdk_stats = build_ui_patch(startup, donor)
    report["startup"], report["sdk"] = startup_stats, sdk_stats
    font_chars = set()
    header, rows, _, _ = _table(patched, find_text_asset(patched, "builtInLangString"))
    dest = header.index("jp")
    for row, _ in rows.values():
        font_chars.update(row[dest])
    for _, _, _, value in _dictionary(patched, "ja")[2].values():
        font_chars.update(value)
    if patched != current:
        atomic_write(files / TARGET, patched)
        entries.append(record_file(TARGET, sha(current), sha(patched), "resources", {}))
    print("正在重建静态界面文字与地区媒体资源…", flush=True)
    report["media_selection"] = {}
    report["texture_selection"] = {}
    report["prefab_selection"] = {}
    report["atlas_selection"] = {}
    report["atlas_fit_selection"] = {}
    producers = (("static_ui", lambda: build_static_ui(jp, cn, files, font_chars=font_chars,
                                                      table_translations=table_translations, retained_packs=retained_packs,
                                                      prefab_reader=read_prefab_sources)),
                 ("textures", lambda: build_textures(jp, cn, files, report=report["texture_selection"],
                                                      retained_packs=retained_packs, banner_bindings=banner_bindings)),
                 ("prefabs", lambda: build_prefabs(jp, cn, files, report["prefab_selection"],
                                                  retained_packs=retained_packs)),
                 ("atlases", lambda: build_atlases(jp, cn, files, report=report["atlas_selection"],
                                                   atlas_paths=report["texture_selection"]["atlas_paths"],
                                                   retained_packs=retained_packs)),
                 ("atlas_fit", lambda: build_atlas_fit(jp, cn, files, previous=report["atlases"],
                                                       report=report["atlas_fit_selection"], retained_packs=retained_packs)),
                 ("fonts", lambda: build_fonts(jp, cn, temp, files, font_chars, retained_packs=retained_packs)),
                 ("media", lambda: build_story_videos(jp, cn, temp, files, report=report["media_selection"],
                                                      retained_packs=retained_packs)))
    by_path = {entry["path"]: entry for entry in entries}
    for name, producer in producers:
        print(f"正在处理 {name}…", flush=True)
        components = producer()
        report[name] = components
        for part in components:
            if part.get("skipped") or part.get("patched_sha256") == part.get("original_sha256"):
                continue
            path = part["relative_path"]
            old = by_path.get(path)
            if old:
                if (part["original_sha256"] != old["original_sha256"] or
                        part.get("previous_staged_sha256") != old["patched_sha256"]):
                    raise ValueError(f"资源的多个变更没有按同一基线合并：{path}")
                old["patched_sha256"] = part["patched_sha256"]
                old["kind"] += "+" + part.get("kind", name)
            else:
                item = record_file(path, part["original_sha256"], part["patched_sha256"], part.get("kind", name), {})
                entries.append(item)
                by_path[path] = item
    update_picture_report(report)
    from coverage_report import carousel_rows
    report["carousel"] = carousel_rows(report["texture_selection"], banner_bindings)
    atlas_labels = {(name, key) for selection in (report["atlas_selection"], report["atlas_fit_selection"])
                   for name, layers in selection["layers"].items() for labels in layers.values()
                   for key, status in labels.items() if status == "replaced"}
    report["unique_atlas_labels"] = len(atlas_labels)
    validate_files(destination, jp, entries)
    from pack_policy import assess, planned_segments
    segments = planned_segments(report)
    print("正在按日服官方清单复核改动段、相邻数据与 Unity 对象结构…", flush=True)
    audited, rejected = assess(jp, files, entries, incidents, original_path=Path, expected_segments=segments)
    rejected.update({e["path"]: retained_packs[e["path"]] for e in entries if e["path"] in retained_packs})
    if rejected:
        return rejected
    report["pack_validation"] = {"policy": pack_policy, "audits": audited, "retained": retained_packs,
                                 "incidents": list(incidents)}
    plan = {"schema": 1, "source_regions": ["CN", "JP"], "mode": mode, "manifests": manifests,
            "versions": versions, "entries": entries, "pack_policy": pack_policy,
            "pack_segments": {name: sorted(spans) for name, spans in segments.items()}}
    for name, obj in (("report.json", report), ("plan.json", plan)):
        (destination / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    from coverage_report import summary
    (destination / "coverage.md").write_text(summary(report, plan), encoding="utf-8")
    return {}


def update_picture_report(report):
    from graphics_textures import JP_ROOT
    pictures = report["texture_selection"]
    per_path = {row["path"]: row for row in pictures["images"]}
    for group in report["prefab_selection"]["groups"]:
        for path in group["paths"]:
            row = per_path.get(JP_ROOT + path)
            if not row or group["layer"] not in row["layers"]:
                continue
            reason = group["reason"]
            row["layers"][group["layer"]] = ({"status": "skipped", "reason": reason} if reason else
                                              {"status": "replaced", "rule": "prefab_texture"})
    for row in per_path.values():
        values = {v["status"] for v in row["layers"].values()}
        row["status"] = next(s for s in ("replaced", "skipped", "unreviewed", "identical", "reviewed") if s in values)
    pictures["counts"] = dict(Counter(row["status"] for row in per_path.values()))
    pictures["by_layer_counts"] = {k: dict(Counter(row["layers"][k]["status"] for row in per_path.values()
                                                  if k in row["layers"])) for k in pictures["by_layer"]}


def cached_stage(regions, cache, build_allowed=True, *, mode="cautious", pack_policy="auto", native_state=None):
    from pack_incidents import read_incidents
    cache = cache.resolve()
    if any(cache.is_relative_to(root.parent) for root in regions.values()):
        raise ValueError("补丁工作目录须位于所有游戏安装目录之外")
    incidents = read_incidents(regions["JP"], native_state)
    key, inputs = fingerprint(regions, mode, pack_policy=pack_policy, incidents=incidents)
    destination = cache / "stages" / key
    if not (destination / "plan.json").exists():
        if not build_allowed:
            return None
        destination.parent.mkdir(parents=True, exist_ok=True)
        with exclusive(cache / "locks" / key):
            if not (destination / "plan.json").exists():
                with tempfile.TemporaryDirectory(prefix="building-", dir=destination.parent) as workspace:
                    working = Path(workspace)
                    staged = working / "result"
                    build_stage(regions, staged, working, inputs, mode, pack_policy=pack_policy, incidents=incidents)
                    latest = read_incidents(regions["JP"], native_state)
                    if fingerprint(regions, mode, pack_policy=pack_policy, incidents=latest)[0] != key:
                        raise ValueError("构建过程中客户端版本或工具发生了变化，请重试")
                    staged.rename(destination)
    plan = json.loads(native_install.local_path(destination, "plan.json").read_bytes())
    if plan.get("mode") != mode or plan.get("pack_policy") != pack_policy:
        raise ValueError("缓存补丁与所选文本模式不符，请检查该版本的生成目录。")
    return destination


def describe(stage):
    from pack_policy import POLICIES
    from coverage_report import mode_label, picture_coverage
    report = json.loads((stage / "report.json").read_bytes())
    plan = json.loads((stage / "plan.json").read_bytes())
    print(f"文本替换条件：{mode_label(plan.get('mode'))}")
    validation = report.get("pack_validation")
    if validation:
        print(f"资源包处理：{POLICIES[validation['policy']]}，通过结构核验 {len(validation['audits'])} 包。")
        for name, reason in validation["retained"].items():
            print(f"  保留原件　{name}　{reason}")
    update_workflow.print_hot_versions("本次补丁使用的资源", plan.get("versions"))
    for layer in ("active", "builtin"):
        section = report[layer]
        if section.get("skipped"):
            print(f"{layer}：{section['skipped']}")
            continue
        counts = section["counts"]
        print(f"{layer} 主语言表：{section['tables']} 张，同键改写 {counts.get('translated', 0):,} 行，"
              f"原文相同 {counts.get('identical', 0):,} 行。")
        if plan.get("mode") == "relaxed":
            extra = section["relaxed_counts"]
            print(f"其中宽松额外改写：数字差异 {extra.get('number_mismatch', 0):,} 行，"
                  f"格式差异 {extra.get('format_mismatch', 0):,} 行。")
        print("保留日服原值：" + "，".join(f"{label} {counts.get(k, 0):,}" for k, label in (
            ("jp_not_implemented", "标注未实装"), ("jp_only", "日服独有键"), ("regional_price", "金额"),
            ("protected_shop", "商城价格或购买权益差异"), ("regional_service", "渠道/发行差异"),
            ("number_mismatch", "数字差异"), ("format_mismatch", "格式差异"), ("empty_cn", "国服缺译"),
            ("pack_retained", "关联的语言表和字符串池需成对保留"))))
    for part in report["static_ui"]:
        if part.get("skipped"):
            print(f"保留日服界面资源 {part['relative_path']}：{part['skipped']}")
        if "stats" in part:
            s = part["stats"]
            print(f"{part.get('layer', '')} {part.get('kind', '静态文字')}：{s.get('rows', 0):,} 键，"
                  f"改写 {s.get('changed', 0):,} 条。")
    print(f"已生成 {len(plan['entries'])} 个游戏资源文件。详细逐表统计：{stage / 'report.json'}")
    if (stage / "coverage.md").is_file():
        print(f"本次覆盖摘要：{stage / 'coverage.md'}")
    labels = report.get("unique_atlas_labels", report.get("atlas_selection", {}).get("changed", 0))
    if "texture_selection" in report:
        print(picture_coverage(report["texture_selection"]))
    print(f"已处理图集内 {labels} 个字标，"
          f"以及 {len(report['media'])} 段本地化剧情视频。")
    for part in report["fonts"]:
        f = part["stats"]
        print(f"字体 {f['font']}：补入 {f['added']} 个简中字形，审查集合中仍缺 {f['remaining']} 个。")
    print("补丁文件使用自身实际摘要。启动器或游戏修复功能可能恢复原版。")


def main(argv=None):
    from paths_config import NEEDS_JP, mode_report_path
    cli = argparse.ArgumentParser(description="从本地国服或导入的国服资源包生成、安装和还原日服汉化。")
    cli.add_argument("action", choices=["plan", "apply", "restore", "inventory", "status", "details",
                                       "prepare-update", "finish-update", "recover-update", "check-online", "guarded-start", "play",
                                       "export-pack", "import-pack", "download-pack", "compare-pack"])
    for region, default in DEFAULTS.items():
        cli.add_argument("--" + region.lower(), type=Path, default=default)
    cli.add_argument("--state", type=Path, default=PROJECT / "local-state")
    cli.add_argument("--cache", type=Path, default=PROJECT / "local-data")
    cli.add_argument("--source", choices=("local", "pack"), default="local", help="翻译来源：本地国服 local 或已导入资源包 pack")
    cli.add_argument("--pack", type=Path, help="导入的 cn-resources.json（分卷应在同目录）")
    cli.add_argument("--output", type=Path, help="导出或下载完整资源包的目标目录")
    cli.add_argument("--base", type=Path, help="对比或增量导出所使用的旧版 cn-resources.json")
    cli.add_argument("--complete-export", action="store_true", help="沿用旧包分卷布局，写出可独立分发的全部分卷")
    cli.add_argument("--strategy", choices=("incremental", "full"), default="incremental", help="按需下载或重新下载完整包")
    cli.add_argument("--preview", action="store_true", help="只计算在线资源的更新量")
    cli.add_argument("--stage", type=Path, help="使用已经生成的完整补丁目录")
    cli.add_argument("--mode", choices=gameplay.MODES, help="主表文本替换条件：cautious 谨慎（默认），relaxed 宽松")
    cli.add_argument("--pack-policy", choices=("auto", "conservative"), help="资源包策略：自动验证（默认）或保留故障包原件")
    cli.add_argument("--launcher", type=Path, help="日服官方启动器路径（查更启动和汉化游玩使用）")
    args = cli.parse_args(argv)
    pack_store = args.cache.resolve() / "cn-packs"
    if args.action in ("export-pack", "compare-pack"):
        from cn_pack import compare_packs, export_pack, read_index
        if args.action == "compare-pack" and (not args.base or not args.pack):
            cli.error("比较需要 --base 旧索引 和 --pack 新索引")
        base = read_index(args.base) if args.base else None
        if args.action == "compare-pack":
            stats = compare_packs(base, args.pack)
            print("资源差异：" + json.dumps(stats, ensure_ascii=False))
            _pack_stats(stats["full_bytes"], stats["download_bytes"], stats["reused_bytes"])
            return
        if not args.output:
            cli.error("导出需要 --output 指定目标目录")
        kwargs = {"base": args.base, "delta_only": not args.complete_export} if base is not None else {}
        result = export_pack(data_dir(args.cn, "CN"), args.output, **kwargs)
        if base is None:
            total = sum(part["size"] for part in read_index(result)["parts"])
            _pack_stats(total, total, 0)
        else:
            stats = compare_packs(base, result)
            _pack_stats(stats["full_bytes"], stats["full_bytes"] if args.complete_export else stats["download_bytes"],
                        0 if args.complete_export else stats["reused_bytes"])
        print(f"国服资源包已导出：{result}")
        return
    if args.action == "import-pack":
        from cn_pack import import_pack
        if not args.pack:
            cli.error("导入需要 --pack 指定 cn-resources.json")
        root = import_pack(args.pack, pack_store)
        print(f"国服资源包已校验并导入：{root}")
        return
    if args.action == "download-pack":
        from pack_download import update_pack
        result = update_pack(pack_store, strategy=args.strategy, preview=args.preview, output=args.output)
        _pack_stats(result["total_bytes"], result["new_bytes"], result["reused_bytes"])
        print("国服资源包更新结果：" + json.dumps(result, ensure_ascii=False, default=str))
        return
    mode = args.mode or "cautious"
    policy = args.pack_policy or "auto"
    latest_details = args.cache.resolve() / "未对齐明细.html"
    mode_details = mode_report_path(latest_details.parent, mode, policy)
    selected_details = mode_details if args.mode or args.pack_policy else latest_details
    explicit_selection = args.mode or args.pack_policy
    if args.action == "details" and not args.stage and cached_details_match(
            selected_details, mode if explicit_selection else None, policy if explicit_selection else None):
        print(f"打开上一次生成的明细：{selected_details}")
        os.startfile(str(selected_details))
        return
    jp = data_dir(args.jp, "JP", recoverable_jp=args.action in NEEDS_JP)
    if args.action in ("check-online", "guarded-start"):
        from launch_preflight import run
        run(jp, args.state, launch=args.action == "guarded-start", launcher=args.launcher)
        return
    if args.action == "status":
        update_workflow.show_status(jp, args.state)
        return
    if args.action in ("prepare-update", "recover-update"):
        result = update_workflow.prepare_update(jp, args.state, recover=True)
        print("更新准备结果：" + json.dumps(result, ensure_ascii=False))
        if result["action"] == "no_backup":
            print("没有本工具登记的补丁。可运行官方更新，整个客户端的完整性请以官方检查为准。")
        elif result["action"] == "official_download_pending":
            update_workflow.print_download_handoff(result)
        elif result["action"] == "version_changed":
            print("先在官方客户端完成资源检查和所需下载。两服资源就绪后，可执行「替换并启动游玩」或「更新后仅替换」。")
        else:
            print("已核对并恢复本工具登记的日服原件，可运行官方更新。")
        if result["action"] != "version_changed":
            print("完成日服更新，补齐本地国服资源或更新导入的国服资源包，退出游戏与启动器后再执行「替换并启动游玩」。")
        return
    if args.action == "restore":
        result = update_workflow.restore(jp, args.state)
        print("还原结果：" + json.dumps(result, ensure_ascii=False))
        if result["action"] == "version_changed":
            update_workflow.print_missing(result)
            if result.get("still_patched"):
                raise ValueError("清单已更新，仍有旧补丁。请使用「意外热更后恢复」按新清单核对本机备份。")
            print("清单已更新，当前已无可识别的旧补丁残留。")
        elif result["action"] == "restored":
            print("还原完成，已复核原版文件摘要。")
        elif result["action"] == "official_download_pending":
            update_workflow.print_download_handoff(result)
        elif result["action"] == "official":
            print("当前文件已经是记录中的原版。")
        return
    installing = args.action in ("apply", "finish-update", "play")
    finish_update = args.action in ("finish-update", "play")
    after_install = None
    if args.action == "play":
        from launch_preflight import launch_after_install
        from paths_config import resolve_launcher
        exe = resolve_launcher(jp, args.launcher)
        after_install = lambda: launch_after_install(exe)
    if installing:
        closed_game()
        update_workflow.ensure_install_allowed(native_install.NativeInstallation(jp, args.state), finish_update)
    if args.stage and args.action != "inventory":
        stage = args.stage.resolve()
        plan = json.loads(native_install.local_path(stage, "plan.json").read_bytes())
        plan_mode = plan.get("mode")
        if args.pack_policy and plan.get("pack_policy", "auto") != policy:
            raise ValueError("指定补丁目录与选中的资源包策略不同，请重新生成。")
        if args.mode and plan_mode != args.mode:
            raise ValueError("指定的补丁目录与所选模式不符，请选择该模式的补丁目录或重新生成。")
        if installing:
            native_install.checked_mode(plan_mode)
    else:
        stage_cache = args.cache
        if args.source == "pack":
            from cn_pack import active_root
            cn = active_root(pack_store, verify=True)
            index = cn.parent / "cn-resources.json"
            # Content can change under an unchanged official manifest after optional downloads.
            # Pin this build to the verified immutable snapshot, including during a concurrent update.
            stage_cache = args.cache / "pack-builds" / local_catalog.digest(index)
            print(f"国服来源：已导入资源包（热更 {json.loads(index.read_bytes())['version']}）", flush=True)
        else:
            cn = data_dir(args.cn, "CN")
        regions = {"JP": jp, "CN": cn}
        if args.action == "inventory":
            from inventory import inventory
            print(json.dumps(inventory(regions), ensure_ascii=False, indent=2))
            return
        install = native_install.NativeInstallation(jp, args.state)
        stage = cached_stage(regions, stage_cache, build_allowed=False, mode=mode, pack_policy=policy,
                             native_state=install.state)
        if not stage:
            with exclusive(install.lock):
                receipt = install.load()
                if receipt and any(r["status"] in ("patched", "previous_patch")
                                   for r in install.inspect_files(receipt, backups=False)):
                    if not install.same_version(receipt):
                        raise ValueError("日服清单已变化。请在日服完成热更并退出后使用「意外热更后恢复」。")
                    if not installing:
                        raise ValueError("生成此模式的报告需要日服原件。请先执行「还原日服原件」，再生成报告。")
                    update_workflow.ensure_install_allowed(install, finish_update)
                    print("此模式尚无本版缓存。正在从本地已验证的备份还原日服，再生成所选补丁。", flush=True)
                    result = install.restore()
                    if result["action"] not in ("restored", "official"):
                        raise ValueError("日服状态在准备构建时发生变化，请检查安装状态后重试。")
            print("将从本机两服的当前版本构建补丁，游戏文件不会在构建阶段更改。", flush=True)
            stage = cached_stage(regions, stage_cache, mode=mode, pack_policy=policy, native_state=install.state)
    if not args.stage:
        write_details(stage)
        write_details(stage, mode_details)
        atomic_write(latest_details, mode_details.read_bytes())
        details = mode_details
    else:
        details = stage / "未对齐明细.html"
    if args.action == "details":
        if args.stage:
            details = write_details(stage)
        os.startfile(str(details))
        return
    describe(stage)
    if details.is_file():
        print(f"可筛选的未对齐明细：{details}")
    if installing:
        closed_game()
        installed = native_install.apply(jp, stage, args.state, pack_policy=args.pack_policy,
                                         finish_update=finish_update, after_install=after_install)
        print("安装结果：" + json.dumps(installed, ensure_ascii=False))
        if installed["action"] == "applied":
            print(f"替换完成，{installed['files']} 个资源已经写入并回读校验。")
        elif installed["action"] == "already_applied":
            print("所有目标文件已是本次生成的汉化版本。")
        if args.action == "play":
            print("已打开日服官方启动器，可进入游戏。")
    else:
        print("预览完成，未写入游戏。")


def _pack_stats(total, new, reused):
    print("资源分卷统计：" + json.dumps({"total_bytes": total, "new_bytes": new, "reused_bytes": reused},
                                       ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"操作未完成：{exc}")
