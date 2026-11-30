"""Build versioned native JP language resources locally and install them reversibly."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import gameplay
import local_catalog
import native_install
from translate import (DEFAULTS, PROJECT, TARGET, Installation, atomic_write, closed_game,
                       data_dir, ensure_official, exclusive, manifest_info, sha)
from startup import _table, build_startup, find_text_asset
from ui_assets import _dictionary, build_ui_patch


MODULES = ("full_translation.py", "gameplay.py", "gametables.py", "local_catalog.py", "shared_text.py",
           "startup.py", "ui_assets.py", "text_format.py", "static_ui.py", "static_ui.ps1", "graphics_media.py",
           "graphics_textures.py", "graphics_reviewed.py", "graphics_prefabs.py", "graphics_atlases.py",
           "game_fonts.py", "translate.py", "extra_words.py", "reviewed_equivalents.py", "graphics_fitted_titles.py",
           "coverage_report.py", "graphics_atlas_fit.py")


def fingerprint(regions):
    inputs = {}
    for region, root in regions.items():
        files = set(root.glob("StreamingAssets/.res/*_package/*_package_*.hash"))
        files.update(root.glob(".res/*_package/ManifestFiles/*_package_*.hash"))
        files.update(root.glob("StreamingAssets/.res/*_package/*_package_*.version"))
        data = {p.relative_to(root).as_posix(): local_catalog.digest(p) for p in sorted(files)}
        if region == "JP":
            data["../manifest.json"] = local_catalog.digest(root.parent / "manifest.json")
            player = root.parent / "UnityPlayer.dll"
            if player.is_file():
                data["../UnityPlayer.dll"] = local_catalog.digest(player)
        else:
            data[TARGET] = local_catalog.digest(root / TARGET)
        inputs[region] = data
    engine = {name: local_catalog.digest(PROJECT / name) for name in MODULES}
    encoded = json.dumps([engine, inputs], sort_keys=True).encode()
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


def build_stage(regions, destination, temp, inputs):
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
        result = layer_dir / "translated"
        retained = destination / f"retained-{layer}.jsonl"
        report[layer] = gameplay.build(layer_dir / "JP", layer_dir / "CN", result, retained)
        report[layer]["retained_rows_file"] = retained.name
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
    producers = (("static_ui", lambda: build_static_ui(jp, cn, regions.get("TW"), files, font_chars=font_chars)),
                 ("textures", lambda: build_textures(jp, cn, regions.get("TW"), files, report=report["texture_selection"])),
                 ("prefabs", lambda: build_prefabs(jp, cn, files, report["prefab_selection"])),
                 ("atlases", lambda: build_atlases(jp, cn, regions.get("TW"), files, report=report["atlas_selection"],
                                                   atlas_paths=report["texture_selection"]["atlas_paths"])),
                 ("atlas_fit", lambda: build_atlas_fit(jp, cn, regions.get("TW"), files, previous=report["atlases"],
                                                       report=report["atlas_fit_selection"])),
                 ("fonts", lambda: build_fonts(jp, cn, temp, files, font_chars)),
                 ("media", lambda: build_story_videos(jp, cn, temp, files, report=report["media_selection"])))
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
    atlas_labels = {(name, key) for selection in (report["atlas_selection"], report["atlas_fit_selection"])
                   for name, layers in selection["layers"].items() for labels in layers.values()
                   for key, status in labels.items() if status == "replaced"}
    report["unique_atlas_labels"] = len(atlas_labels)
    validate_files(destination, jp, entries)
    plan = {"schema": 1, "manifests": manifests, "versions": versions, "entries": entries}
    for name, obj in (("report.json", report), ("plan.json", plan)):
        (destination / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    from coverage_report import summary
    (destination / "coverage.md").write_text(summary(report, plan), encoding="utf-8")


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


def cached_stage(regions, cache, build_allowed=True):
    cache = cache.resolve()
    if any(cache.is_relative_to(root.parent) for root in regions.values()):
        raise ValueError("补丁工作目录须位于所有游戏安装目录之外")
    key, inputs = fingerprint(regions)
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
                    build_stage(regions, staged, working, inputs)
                    if fingerprint(regions)[0] != key:
                        raise ValueError("构建过程中客户端版本或工具发生了变化，请重试")
                    staged.rename(destination)
    return destination


def describe(stage):
    report = json.loads((stage / "report.json").read_bytes())
    plan = json.loads((stage / "plan.json").read_bytes())
    for layer in ("active", "builtin"):
        section = report[layer]
        if section.get("skipped"):
            print(f"{layer}：{section['skipped']}")
            continue
        counts = section["counts"]
        print(f"{layer} 主语言表：{section['tables']} 张，同键改写 {counts.get('translated', 0):,} 行，"
              f"另有 {counts.get('reviewed_interaction', 0)} 条人工核对交互词，"
              f"原文相同 {counts.get('identical', 0):,} 行。")
        print("保留日服原值：" + "，".join(f"{label} {counts.get(k, 0):,}" for k, label in (
            ("jp_not_implemented", "标注未实装"), ("jp_only", "日服独有键"), ("regional_price", "金额"),
            ("regional_service", "渠道/发行差异"),
            ("number_mismatch", "数字差异"), ("format_mismatch", "格式差异"), ("empty_cn", "国服缺译"))))
    for part in report["static_ui"]:
        if "stats" in part:
            s = part["stats"]
            print(f"{part.get('layer', '')} {part.get('kind', '静态文字')}：{s.get('rows', 0):,} 键，"
                  f"改写 {s.get('changed', 0):,} 条。")
    print(f"已生成 {len(plan['entries'])} 个游戏资源文件。详细逐表统计：{stage / 'report.json'}")
    if (stage / "coverage.md").is_file():
        print(f"本次覆盖摘要：{stage / 'coverage.md'}")
    pictures = report.get("texture_selection", {}).get("counts", {}).get("replaced", 0)
    labels = report.get("unique_atlas_labels", report.get("atlas_selection", {}).get("changed", 0))
    print(f"已处理 {pictures} 个地区图片路径、图集内另有 {labels} 个字标，"
          f"以及 {len(report['media'])} 段本地化剧情视频。")
    for part in report["fonts"]:
        f = part["stats"]
        print(f"字体 {f['font']}：补入 {f['added']} 个简中字形，审查集合中仍缺 {f['remaining']} 个。")
    print("补丁文件使用自身实际摘要。启动器或游戏修复功能可能恢复原版。")


def main(argv=None):
    cli = argparse.ArgumentParser(description="从本机资源生成、安装或还原日服游戏内简中。")
    cli.add_argument("action", choices=["plan", "apply", "restore", "inventory", "status"])
    for region, default in DEFAULTS.items():
        cli.add_argument("--" + region.lower(), type=Path, default=default)
    cli.add_argument("--state", type=Path, default=PROJECT / "local-state")
    cli.add_argument("--cache", type=Path, default=PROJECT / "local-data")
    cli.add_argument("--stage", type=Path, help="使用已经生成的完整补丁目录")
    args = cli.parse_args(argv)
    jp = data_dir(args.jp, "JP")
    if args.action == "status":
        install = native_install.NativeInstallation(jp, args.state)
        saved = install.load()
        if not saved:
            print("当前日服安装还没有游戏内汉化的操作记录。")
            return
        counts = Counter()
        for item in saved["entries"]:
            try:
                current = native_install.digest(native_install.local_path(jp, item["path"]))
            except FileNotFoundError:
                current = None
            category = ("汉化" if current == item["patched_sha256"] else "原版" if current == item["original_sha256"]
                        else "已移除" if current is None else "不同版本或其他修改")
            counts[category] += 1
            print(f"{category}  {item['path']}")
        print("文件状态：" + json.dumps(counts, ensure_ascii=False))
        return
    if args.action == "restore":
        result = native_install.restore(jp, args.state)
        if result["action"] == "no_backup":
            legacy = Installation(jp, args.state)
            if legacy.read_receipt():
                with exclusive(legacy.lock_directory):
                    result = legacy.restore()
        print("还原结果：" + json.dumps(result, ensure_ascii=False))
        if result["action"] == "version_changed":
            print("版本已经改变，请使用日服启动器的资源修复检查仍有修改的文件。")
        elif result["action"] == "restored":
            print("还原完成，已复核原版文件摘要。")
        elif result["action"] == "official":
            print("当前文件已经是记录中的原版。")
        return
    if args.stage and args.action != "inventory":
        stage = args.stage.resolve()
    else:
        regions = {"JP": jp, "CN": data_dir(args.cn, "CN")}
        if args.tw.exists():
            regions["TW"] = data_dir(args.tw, "TW")
        if args.action == "inventory":
            from inventory import inventory
            print(json.dumps(inventory(regions), ensure_ascii=False, indent=2))
            return
        stage = cached_stage(regions, args.cache, build_allowed=False)
        if not stage:
            print("将从本机两服的当前版本构建补丁，游戏文件不会在构建阶段更改。", flush=True)
            stage = cached_stage(regions, args.cache)
    describe(stage)
    if args.action == "apply":
        closed_game()
        installed = native_install.apply(jp, stage, args.state)
        print("安装结果：" + json.dumps(installed, ensure_ascii=False))
        if installed["action"] == "applied":
            print(f"替换完成，{installed['files']} 个资源已经写入并回读校验。")
        elif installed["action"] == "already_applied":
            print("所有目标文件已是本次生成的汉化版本。")
    else:
        print("预览完成，未写入游戏。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"操作未完成：{exc}")
