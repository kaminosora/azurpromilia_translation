"""Independently read staged multi-object UI prefabs with UnityPy (optional QA dependency)."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import tempfile

import UnityPy
from UnityPy.helpers.MeshHelper import MeshHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from graphics_prefabs import artwork_groups
from graphics_textures import JP_ROOT, _locate
from static_ui import _unpack
from translate import DEFAULTS, data_dir


def check(condition, message):
    if not condition:
        raise ValueError(message)


def ptr(value):
    return value.m_FileID, value.m_PathID


def image_bytes(image):
    return image.size, image.convert("RGBA").tobytes()


def identity(sprite):
    render = sprite.m_RD
    return (sprite.m_Name, sprite.m_RenderDataKey, sprite.m_AtlasTags, ptr(sprite.m_SpriteAtlas),
            ptr(render.texture), ptr(render.alphaTexture),
            [(s.name, ptr(s.texture)) for s in (render.secondaryTextures or [])])


def check_sprite(old, new, tex_id, official):
    check(identity(old) == identity(new), "Sprite 引用、名称或图集键变化")
    check(ptr(new.m_RD.texture) == (0, tex_id), "Sprite 指向错误的 Texture2D")
    width, height = official[0]
    for rect in (new.m_Rect, new.m_RD.textureRect):
        check((rect.x, rect.y, rect.width, rect.height) == (0, 0, width, height), "Sprite 截取了部分贴图")
    mesh = MeshHandler(new.m_RD, new.object_reader.version)
    mesh.process()
    uv = new.m_RD.uvTransform
    points = [(x*uv.x + uv.y, y*uv.z + uv.w) for x, y, z in mesh.m_Vertices]
    rounded = [(round(x), round(y)) for x, y in points]
    check(all(abs(x-u) < 0.001 and abs(y-v) < 0.001 for (x, y), (u, v) in zip(points, rounded)),
          "Sprite 顶点未对齐整幅贴图")
    check(set(rounded) == {(0, 0), (0, height), (width, 0), (width, height)}, "Sprite 缺少贴图顶点")
    triangles = mesh.get_triangles()[0]
    diagonal = set(triangles[0]) & set(triangles[1]) if len(triangles) == 2 else set()
    a, b = [rounded[i] for i in diagonal] if len(diagonal) == 2 else [(0, 0), (0, 0)]
    check(a[0] != b[0] and a[1] != b[1], "Sprite 两个三角形未完整覆盖贴图")
    check(image_bytes(new.image) == official, "UnityPy Sprite 渲染 RGBA 与国服整图不同")


def qa(stage, jp, cn, version):
    UnityPy.config.FALLBACK_UNITY_VERSION = version
    combined = json.loads((stage / "report.json").read_bytes()) if (stage / "report.json").exists() else {}
    receipts = combined["prefabs"] if combined else json.loads((stage / "result.json").read_bytes())[0]
    paths = {path: src for group in artwork_groups() for path, src in group.items()}
    jp_items, cn_items = {}, {}
    for layer in ("active", "builtin"):
        jp_items[layer] = _locate(jp, JP_ROOT, layer, lambda p: p, suffixes=sorted(paths))
        cn_items[layer] = _locate(cn, "", layer, lambda p: p, suffixes=sorted(set(paths.values())))
    counts = Counter()
    assets = []
    others = Counter()
    boxes = Counter()
    visited = {}
    with tempfile.TemporaryDirectory(prefix="azp-prefab-verify-") as tmp:
        cache = {}

        def original(item):
            key = item["path"], item["offset"], item["slot"]
            if key not in cache:
                root = Path(tmp) / str(len(cache))
                nodes, _ = _unpack(item, root, lambda p: p)
                env = UnityPy.Environment()
                for node in nodes:
                    env.load_file((root / f"{node['index']}.node").read_bytes(), name=node["name"])
                cache[key] = env
            return cache[key]

        for entry in receipts:
            path = entry["relative_path"]
            offset, slot = entry["stats"]["segment"]
            names = entry["stats"]["images"]
            candidates = []
            for layer, descriptors in jp_items.items():
                item = descriptors.get(names[0])
                if item and (Path(item["path"]).resolve(), item["offset"], item["slot"]) == (jp / path, offset, slot):
                    candidates.append(layer)
            check(candidates, "安装清单找不到待测资源")
            original_item = jp_items[candidates[0]][names[0]]
            src = original(original_item)
            patched = (stage / "files" / path).read_bytes()
            visited.setdefault(path, []).append((offset, offset + slot))
            new = UnityPy.load(patched[offset:offset+slot])
            before = {o.path_id: o for o in src.objects}
            after = {o.path_id: o for o in new.objects}
            check({k: v.type for k, v in before.items()} == {k: v.type for k, v in after.items()},
                  "预制体对象 ID 或类型发生变化")
            targets = {Path(p).stem: p for p in names}
            hits = Counter()
            for oid, old_obj in before.items():
                obj = after[oid]
                kind = obj.type.name
                label = obj.peek_name() if kind in ("Texture2D", "Sprite") else None
                if label not in targets:
                    check(old_obj.get_raw_data() == obj.get_raw_data(), f"其他 {kind} 对象发生改变")
                    if kind == "Texture2D":
                        check(old_obj.read().get_image_data() == obj.read().get_image_data(), "无关贴图的像素流改变")
                    others[kind] += 1
                    continue
                name = targets[label]
                don = paths[name]
                references = []
                for layer in candidates:
                    donor = original(cn_items[layer][don])
                    textures = [o for o in donor.objects if o.type.name == "Texture2D" and o.peek_name() == Path(don).stem]
                    check(len(textures) == 1, "国服贴图不唯一")
                    references.append(image_bytes(textures[0].read().image))
                check(all(x == references[0] for x in references), "热更和内置指向同一日服包，但两份国服图不同")
                official = references[0]
                hits[label, kind] += 1
                if kind == "Texture2D":
                    check(image_bytes(obj.read().image) == official, "Texture2D 完整 RGBA 与国服不同")
                    assets.append({"path": name, "layers": candidates, "dimensions": official[0],
                                   "rgba_sha256": hashlib.sha256(official[1]).hexdigest(), "texture_id": oid})
                else:
                    olds, news = old_obj.read(), obj.read()
                    tex = news.m_RD.texture.deref()
                    check(tex.peek_name() == label, "Sprite 绑定目标错误")
                    check_sprite(olds, news, tex.path_id, official)
                    old_box, new_box = olds.m_RD.m_SubMeshes[0].localAABB, news.m_RD.m_SubMeshes[0].localAABB
                    boxes["unchanged" if old_box == new_box else "changed"] += 1
                counts[kind] += 1
            for name in targets:
                check(hits[name, "Texture2D"] == 1 and hits[name, "Sprite"] <= 1, "目标贴图/Sprite 数量错误")
        for path, spans in visited.items():
            original_pack, new_pack = (jp / path).read_bytes(), (stage / "files" / path).read_bytes()
            check(len(original_pack) == len(new_pack), "物理包长度改变")
            for family in ("textures", "atlases", "atlas_fit", "static_ui"):
                for item in combined.get(family, []):
                    if item["relative_path"] != path:
                        continue
                    adjacent = item.get("segments", [edit["segment"] for edit in item.get("edits", [])])
                    spans.extend((offset, offset + length) for offset, length in adjacent)
            end = 0
            for start, until in sorted(set(spans)):
                check(start >= end and original_pack[end:start] == new_pack[end:start], "相邻资源段受到影响")
                end = until
            check(original_pack[end:] == new_pack[end:], "相邻尾段受到影响")
    return {"unitypy": UnityPy.__version__, "unity": version, "packs": len(visited), "segments": len(receipts),
            "unique_textures": len({s["path"] for s in assets}), "verified": counts, "untouched": others,
            "submesh_bounds": boxes, "textures": assets}


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("stage", type=Path)
    args.add_argument("--jp", type=Path, default=DEFAULTS["JP"])
    args.add_argument("--cn", type=Path, default=DEFAULTS["CN"])
    args.add_argument("--unity", required=True, help="本机 UnityPlayer.dll 的版本，如 2022.3.62f3")
    args.add_argument("--report", type=Path, required=True)
    opt = args.parse_args()
    jp, cn = data_dir(opt.jp, "JP"), data_dir(opt.cn, "CN")
    report = opt.report.resolve()
    check(report.suffix.lower() == ".json" and report != (opt.stage / "result.json").resolve()
          and all(not report.is_relative_to(root.parent) for root in (jp, cn)),
          "报告请使用游戏安装目录外的 JSON 文件，并保留原验收清单")
    results = qa(opt.stage.resolve(), jp, cn, opt.unity)
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in results.items() if k != "textures"}, ensure_ascii=False))
