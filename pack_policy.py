"""Evaluate a proposed pack against this installation's evidence before any write."""

import json
from pathlib import Path

from native_install import local_path
from pack_incidents import rejected_candidate
from pack_structure import audit_packs
from paths_config import PACK_POLICY_NAMES as POLICIES


def checked_policy(value):
    if not isinstance(value, str) or value not in POLICIES:
        raise ValueError("未知资源包处理策略")
    return value


def default_pack(name):
    return name.startswith((".res/default_package/BundleFiles/", "StreamingAssets/.res/default_package/"))


def assess(jp, files, entries, incidents, *, original_path, expected_segments=None):
    audits = audit_packs(jp, files, entries, original_path=original_path, expected_segments=expected_segments)
    rejected = {path: "；".join(row["errors"]) for path, row in audits.items() if not row["valid"]}
    if incidents:
        observed = {row["path"].casefold() for row in incidents}
        for entry in entries:
            name = entry["path"]
            if name.casefold() not in observed or entry["original_sha256"] == entry["patched_sha256"]:
                continue
            reason = rejected_candidate(name, original_path(Path(jp) / name), Path(files) / name,
                                        incidents, candidate_sha256=entry["patched_sha256"])
            if reason:
                rejected[name] = reason
    return audits, rejected


def planned_segments(report):
    """Collect the independently declared write ranges of all default-package producers."""
    result = {}
    for section in ("static_ui", "textures", "prefabs", "atlases", "atlas_fit", "fonts"):
        for part in report[section]:
            name = part["relative_path"]
            if part.get("skipped") or not default_pack(name) or part["original_sha256"] == part["patched_sha256"]:
                continue
            segments = part.get("segments", [])
            if section == "static_ui":
                segments = [edit["segment"] for edit in part["edits"]]
            elif section == "prefabs":
                segments = [part["stats"]["segment"]]
            if not segments:
                raise ValueError(f"生成记录缺少资源段位置：{name}")
            result.setdefault(name, set()).update(tuple(s) for s in segments)
    return result


def checked_stage_segments(stage, plan, entries):
    changed = {row["path"] for row in entries if default_pack(row["path"])
               and row["original_sha256"] != row["patched_sha256"]}
    if not changed:
        return {}
    try:
        report = json.loads(local_path(stage, "report.json").read_bytes())
        spans = planned_segments(report)
    except (FileNotFoundError, ValueError, TypeError, KeyError, IndexError) as exc:
        raise ValueError("暂存补丁缺少可核实的资源段生成记录，请重新生成。原有备份可继续还原。") from exc
    declared = {name: [list(pair) for pair in sorted(pairs)] for name, pairs in spans.items()}
    if set(declared) != changed or declared != plan.get("pack_segments"):
        raise ValueError("暂存补丁计划与生成器登记的资源段不符，请重新生成。原有备份可继续还原。")
    return spans
