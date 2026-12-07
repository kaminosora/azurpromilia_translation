"""Fit reviewed official Chinese labels into the existing Japanese Sprite rectangles."""

from dataclasses import replace
from functools import lru_cache
import hashlib
import json
import lzma
import math
import os
from pathlib import Path
import struct
import sys
import sysconfig
import tempfile
import urllib.request
import zipfile

from graphics_atlases import _atlas, _require, _vacant_offset
from graphics_textures import _locate, _shared_claims
from static_ui import _checked, _fs_header, _repack, _unpack, _unpack_segment


PAGED_LABEL_PAIRS = {
    "RecommendPage": {
        "tex_recommend_vehicle_img_cl1_main_title": {
            "ec7d6a46726a3726b88e8eb2b733c280fe2ce7af4bf1ca3c9b42e847d4d35078",
            "6f374cdc3168a7df71103762fa24fa3b2db8fb2d2513580f6d48bf97ba750755"},
        "tex_shopclothing_word_title": {"37b3667f09f0ff13415f959bb6502e83fc01f8ef719d0e5b19b7b38b9c9af3b3"},
    },
    "EntrustTask": {
        "tex_dungeonentrust_word_js": {"f9626cc100e3384fe64c4d850cec4b2593a91e58e847e3a99e3196b47586e895"},
    },
}

LABELS = {
    **{name: tuple(pairs) for name, pairs in PAGED_LABEL_PAIRS.items()},
    "ActivityCommit": ("tex_game_events_subitem_logo_1",
                       *(f"tex_game_events_subitem_worg_logo_{i}" for i in range(2,8))),
    "ActivityMain": ("tex_game_events_day_attendance_bg_btnrukou6",),
    "ActivityPropFollow": ("tex_follow_dec_title_02",),
    "BattleCapture": ("tex_starlink_word_tuijian",),
    "Favorability": ("tex_herofavor_word_upgrade1", "tex_herofavor_word_upgrade2"),
    "HomeDormitory": ("tex_home_dorm_switch_dec_sign",),
    "HomeExchange": ("tex_exchangeorder_bth_caibao",),
    "HomeScience": ("tex_homescience_wold_xdcg_4",),
    "MainCity": ("tex_petduel_world_tzcg","tex_petduel_world_tzsb"),
    "MultipleTeam": ("tex_MultiTeam_word_03","tex_MultiTeam_word_04"),
    "PetDuel": ("tex_petduel_world_tzcg","tex_petduel_world_tzsb"),
    "PetEvo": ("tex_QBJH_PF_text", "tex_petevo_word_pingfen"),
    "PetGene": ("tex_common_word_left_kibo_1","tex_common_word_left_kibo_2"),
    "PlayerCardPage": ("tex_card_dec_lswenzi_jszs","tex_card_dec_lswenzi_qbzs"),
    "Scenario": (
        "tex_cul101010_commomn_word_01", "tex_cul101010form_word_1",
        *(f"tex_cul101010_endcolltion {n}" for n in ("er","san","si","wu","yi")),
        *(f"tex_cul101010_endend_hz_{i}_{n:02}" for i in range(1,6) for n in (1,2) if (i,n)!=(5,1)),
        *(f"tex_cul101010_popup_{n}" for n in ("er","san","yi")),
        "tex_cul101010_rest_jiaojiao", "tex_cul101010_rest_jiaojiao_1",
        *(f"tex_cul101010_startpage01_hz_{n}" for n in ("shilian","xiehou","yuanqi")),
        "tex_cul101010_startpage01_leftdown_003", "tex_cul101010_transition_word_01",
        "tex_cul101010_travel_word_01", "tex_cul101010_travel_word_02", "tex_cul101010_trial02_text_03"),
    "Scenario_Cul104001": (
        *(f"tex_cul104001_end_word_{i:02}" for i in (3,4,5)),
        *(f"tex_cul104001_endend_hz_{n}{i:02}" for n in ("er","san","si","wu","yi") for i in (1,2)
          if (n,i)!=("wu",2)), *(f"tex_cul104001_main_word_{i:02}" for i in range(1,6)),
        *(f"tex_cul104001_popup_text_{i}" for i in ("01","02","03","1","2","3")),
        "tex_cul104001_skill_word_01",
        *(f"tex_cul104001_transition_text_{n}_{i:02}" for i,n in enumerate(("yi","er","san","si","wu"),1)),
        "tex_cul104001_transition_word_01", "tex_cul104001_travel_text_02",
        "tex_cul104001_travel_text_03","tex_cul104001_trial02_text_03"),
    "Wishlist": ("tex_homewishlist_icon_completed",),
    "WorldLevel": ("tex_difficultyswitch_word_dq",),
    "WorldLevelNew": ("tex_ui_world_difficulty_city_difficulting01","tex_ui_world_difficulty_city_difficulting02"),
}

# Windows CPython wheels published by Pillow 11.3.0 (amd64, ARM64).
WHEELS = {
    "cp39": ("e5c5858ad8ec655450a7c7df532e9842cf8df7cc349df7225c60d5d348c8aada",
             "6abdbfd3aea42be05702a8dd98832329c167ee84400a1d1f61ab11437f1717eb"),
    "cp310": ("19d2ff547c75b8e3ff46f4d9ef969a06c30ab2d4263a9e287733aa8b2429ce8f",
              "819931d25e57b513242859ce1876c58c59dc31587847bf74cfe06b2e0cb22d2f"),
    "cp311": ("1a992e86b0dd7aeb1f053cd506508c0999d710a8f07b4c791c63843fc6a807ac",
              "30807c931ff7c095620fe04448e2c2fc673fcbb1ffe2a7da3fb39613489b1ddd"),
    "cp312": ("a6444696fce635783440b7f7a9fc24b3ad10a9ea3f0ab66c5905be1c19ccf17d",
              "2aceea54f957dd4448264f9bf40875da0415c83eb85f55069d89c0ed436e3542"),
    "cp313": ("0bce5c4fd0921f99d2e858dc4d4d64193407e1b99478bc5cacecba2311abde51",
              "1904e1264881f682f02b7f8167935cce37bc97db457f8e7849dc3a6a52b99580"),
    "cp314": ("a418486160228f64dd9e9efcd132679b7a02a5f22c982c78b6fc7dab3fefb635",
              "155658efb5e044669c08896c0c44231c5e9abcaadbc5cd3648df2f7c0b96b9a6"),
}


def _pillow():
    try:
        from PIL import Image
        Image.frombytes("RGBA",(4,4),bytes(16),"bcn",3)
        _ = Image.Resampling.LANCZOS
        return
    except (ImportError,OSError,ValueError,AttributeError):
        pass
    tag=f"cp{sys.version_info.major}{sys.version_info.minor}"
    plat=sysconfig.get_platform().replace("-","_")
    _require(tag in WHEELS and plat in ("win_amd64","win_arm64") and not sysconfig.get_config_var("Py_GIL_DISABLED"),
             "此 Python 需要安装支持 BC3 的 Pillow 11.2.1 或更新版本")
    sha=WHEELS[tag][plat=="win_arm64"]
    name=f"pillow-11.3.0-{tag}-{tag}-{plat}.whl"
    cache=Path(__file__).resolve().parent/"local"/"pillow"
    cache.mkdir(parents=True,exist_ok=True)
    wheel=cache/name
    if not wheel.is_file() or hashlib.sha256(wheel.read_bytes()).hexdigest()!=sha:
        with urllib.request.urlopen("https://pypi.org/pypi/pillow/11.3.0/json",timeout=45) as response:
            meta=json.load(response)
        item=next(x for x in meta["urls"] if x["filename"]==name and x["digests"]["sha256"]==sha)
        _require(item["url"].startswith("https://files.pythonhosted.org/"),"Pillow 下载地址不是官方源")
        with urllib.request.urlopen(item["url"],timeout=60) as response:
            raw=response.read(16*1024*1024)
        _require(hashlib.sha256(raw).hexdigest()==sha,"Pillow 发行文件 SHA-256 校验失败")
        from translate import atomic_write
        atomic_write(wheel,raw)
    target=cache/(tag+"-"+plat+"-"+sha[:12])
    if not target.is_dir():
        with tempfile.TemporaryDirectory(dir=cache) as temp:
            destination=Path(temp)/"site"
            with zipfile.ZipFile(wheel) as archive:
                archive.extractall(destination)
            os.replace(destination,target)
    sys.path.insert(0,str(target))
    # No PIL multimedia modules have been used when an older Pillow was detected.
    for module in list(sys.modules):
        if module=="PIL" or module.startswith("PIL."):
            sys.modules.pop(module,None)
    from PIL import Image
    Image.frombytes("RGBA",(4,4),bytes(16),"bcn",3)


def _pixel_box(region):
    x,y,w,h = region.rect
    return (math.ceil(x-.5), math.ceil(y-.5), math.ceil(x+w-.5), math.ceil(y+h-.5))


def _region_crop(image, r):
    return image.crop(_pixel_box(r))


def _fitted(im, size):
    from PIL import Image
    w,h = size
    ratio = min(1, w/im.width, h/im.height)
    _require(ratio >= .45, "等比缩小后细节不足")
    scaled = max(1,round(im.width*ratio)), max(1,round(im.height*ratio))
    if scaled != im.size:
        im = im.convert("RGBa").resize(scaled, Image.Resampling.LANCZOS).convert("RGBA")
    result = Image.new("RGBA",(w,h))
    result.paste(im,((w-im.width)//2,(h-im.height)//2))
    return result,ratio


def _quality(expected, actual):
    from PIL import ImageChops, ImageStat
    a,b = expected.getchannel("A"),actual.getchannel("A")
    mask = ImageChops.lighter(a,b).point(lambda v: 255 if v >= 8 else 0)
    _require(mask.getbbox() is not None,"国服图块无可见像素")
    error = ImageStat.Stat(ImageChops.difference(expected.convert("RGBa"),actual.convert("RGBa")),mask)
    first = a.point(lambda v:255 if v>=64 else 0)
    second = b.point(lambda v:255 if v>=64 else 0)
    union = ImageChops.lighter(first,second).histogram()[255]
    overlap = ImageChops.darker(first,second).histogram()[255]
    iou = overlap/union if union else 1.0
    return max(error.rms[:3]), error.rms[3], iou


@lru_cache(maxsize=2048)
def _alpha_palette(a,b):
    palette=([a,b,*[((7-i)*a+i*b)//7 for i in range(1,7)]] if a>b else
             [a,b,*[((5-i)*a+i*b)//5 for i in range(1,5)],0,255])
    # A nearest-intensity lookup avoids recomputing the eight choices for each texel.
    codes=bytes(min(range(8),key=lambda i: abs(value-palette[i])) for value in range(256))
    errors=tuple((value-palette[codes[value]])**2 for value in range(256))
    return codes,errors


@lru_cache(maxsize=8192)
def _alpha_block(values, proposed):
    lo, hi=min(values),max(values)
    if lo==hi:
        return bytes((lo,hi))+bytes(6)
    interior=[v for v in values if 0<v<255]
    candidates={(hi,lo), (proposed[0],proposed[1])}
    if interior:
        candidates.add((min(interior),max(interior)))
    best=None
    for a,b in sorted(candidates):
        codes,errors=_alpha_palette(a,b)
        score=sum(errors[v] for v in values)
        if best is None or score<best[0]:
            word=sum(codes[v]<<(3*i) for i,v in enumerate(values))
            best=score,bytes((a,b))+word.to_bytes(6,"little")
    return best[1]


def _rgb565(values):
    r,g,b=(min(255,max(0,round(v))) for v in values)
    return ((r*31+127)//255)<<11 | ((g*63+127)//255)<<5 | ((b*31+127)//255)


def _expand565(value):
    r,g,b=value>>11,(value>>5)&63,value&31
    return r<<3|r>>2,g<<2|g>>4,b<<3|b>>2


@lru_cache(maxsize=8192)
def _bc3_block(raw):
    pixels=list(struct.iter_unpack("4B",raw))
    alphas=raw[3::4]
    alpha=_alpha_block(alphas,bytes((max(alphas),min(alphas))))
    visible=[p for p in pixels if p[3]>0]
    if not visible:
        return alpha+bytes(8)
    # Fit a line through the block's colours. Weighted least squares protects
    # visible strokes from colour values in nearly transparent neighbouring texels.
    strongest=max(p[3] for p in visible)
    opaque=[p for p in visible if p[3]*8>=strongest]
    span=[max(p[k] for p in opaque)-min(p[k] for p in opaque) for k in range(3)]
    channel=max(range(3),key=span.__getitem__)
    endpoints=(_rgb565(min(opaque,key=lambda p:p[channel])[:3]), _rgb565(max(opaque,key=lambda p:p[channel])[:3]))
    previous=set()
    best=None
    weights=((3,0),(0,3),(2,1),(1,2))
    for _ in range(3):
        a,b=sorted(endpoints,reverse=True)
        if (a,b) in previous:
            break
        previous.add((a,b))
        p,q=_expand565(a),_expand565(b)
        colors=[p,q,tuple((2*x+y)//3 for x,y in zip(p,q)),tuple((x+2*y)//3 for x,y in zip(p,q))]
        score=word=uu=uv=vv=0
        rhs_u=[0,0,0];rhs_v=[0,0,0]
        for i,(r,g,bv,opacity) in enumerate(pixels):
            errors=[(r-x)**2+(g-y)**2+(bv-z)**2 for x,y,z in colors]
            idx=errors.index(min(errors))
            word|=idx<<(2*i)
            wt=opacity*opacity
            score+=errors[idx]*wt
            u,v=weights[idx]
            uu+=wt*u*u;uv+=wt*u*v;vv+=wt*v*v
            for k,value in enumerate((r,g,bv)):
                rhs_u[k]+=wt*3*u*value
                rhs_v[k]+=wt*3*v*value
        if best is None or score<best[0]:
            best=score,struct.pack("<HHI",a,b,word)
        det=uu*vv-uv*uv
        if not det:
            break
        endpoints=(_rgb565((rhs_u[k]*vv-rhs_v[k]*uv)/det for k in range(3)),
                   _rgb565((rhs_v[k]*uu-rhs_u[k]*uv)/det for k in range(3)))
    return alpha+best[1]


def _encode(tile):
    raw=tile.tobytes()
    body=bytearray()
    stride=tile.width*4
    for y in range(0,tile.height,4):
        for x in range(0,tile.width,4):
            block=b"".join(raw[(y+i)*stride+x*4:(y+i)*stride+x*4+16] for i in range(4))
            body.extend(_bc3_block(block))
    return body


def _moved(r,dx,dy):
    return replace(r,rect=(r.rect[0]+dx,r.rect[1]+dy,*r.rect[2:]),
                   atlas_offset=(r.atlas_offset[0]+dx,r.atlas_offset[1]+dy),
                   uv=(r.uv[0],r.uv[1]+dx,r.uv[2],r.uv[3]+dy))


def _paint(jp, original, before, which, moved, image):
    from PIL import Image
    w,h = jp[2:4]
    a,b,c,d = moved.blocks(padding=1)
    a,b,c,d = max(0,a),max(0,b),min(w//4,c),min(h//4,d)
    x,y,right,top = a*4,b*4,c*4,d*4
    old = before.crop((x,y,right,top))
    desired = old.copy()
    l,bt,r,t = _pixel_box(moved)
    desired.paste((0,0,0,0),(max(0,l-x-1),max(0,bt-y-1),min(right-x,r-x+1),min(top-y,t-y+1)))
    desired.paste(image,(l-x,bt-y))
    encoded = _encode(desired)
    merged = bytearray(encoded)
    changes = {}
    for by in range(b,d):
        for bx in range(a,c):
            off = (by*(w//4)+bx)*16
            local = ((by-b)*(c-a)+bx-a)*16
            block = encoded[local:local+16]
            rect = ((bx-a)*4,(by-b)*4,(bx-a+1)*4,(by-b+1)*4)
            if desired.crop(rect).tobytes()==old.crop(rect).tobytes():
                merged[local:local+16] = original[off:off+16]
            elif original[off:off+16]!=block:
                changes[off] = block
    decoded = Image.frombytes("RGBA",desired.size,bytes(merged),"bcn",3)
    for i,other in enumerate(jp[1]):
        if i == which:
            continue
        ox,oy,ow,oh = other.rect
        rect = max(x,math.floor(ox)-1),max(y,math.floor(oy)-1),min(right,math.ceil(ox+ow)+1),min(top,math.ceil(oy+oh)+1)
        if rect[0]<rect[2] and rect[1]<rect[3]:
            area = (rect[0]-x,rect[1]-y,rect[2]-x,rect[3]-y)
            _require(decoded.crop(area).tobytes()==old.crop(area).tobytes(),"编码会改变相邻精灵的采样像素")
    fitted = decoded.crop((l-x,bt-y,r-x,t-y))
    rgb,alpha,iou = _quality(image,fitted)
    _require(rgb<=22 and alpha<=14 and iou>=.93, "BC3 回读字形轮廓或色差超出阈值")
    return changes, {"color_rms":round(rgb,3),"alpha_rms":round(alpha,3),"alpha_iou":round(iou,4)}


def _fit(jp,cn,raw,before,donor,name):
    _require(jp[0].count(name)==cn[0].count(name)==1,"两区没有唯一的同名精灵")
    ji,ci=jp[0].index(name),cn[0].index(name)
    j,c=jp[1][ji],cn[1][ci]
    _require(j.flags==c.flags and (j.flags & 0x3f)==3 and j.scale==c.scale,
             "精灵未按相同方向进行矩形打包")
    size=_region_crop(before,j).size
    image,ratio=_fitted(_region_crop(donor,c),size)
    positions=[(0,0)]
    vacant=_vacant_offset(jp,j,j)
    if vacant and vacant not in positions:
        positions.append(vacant)
    last=""
    for dx,dy in positions:
        moved=_moved(j,dx,dy)
        try:
            blocks,quality=_paint(jp,raw,before,ji,moved,image)
        except ValueError as exc:
            last=str(exc)
            continue
        quality["scale"]=round(ratio,4)
        return blocks,moved,quality
    raise ValueError(last or "缺少安全的图集位置")


def _unpack_prior(segment, folder):
    """Read a verified prior builder output. Its optional compact block uses ordinary Unity LZMA."""
    folder.mkdir()
    head=segment.index(b"\0",segment.index(b"\0",12)+1)+1
    size,n,u,flags=struct.unpack_from(">QIII",segment,head)
    _require(segment[:8]==b"UnityFS\0" and flags==0x240 and n==u and size<=len(segment),
             "前序构建图集不是支持的标准 UnityFS")
    meta=(head+35)&~15
    count=struct.unpack_from(">I",segment,meta+16)[0]
    original,stored,codec=struct.unpack_from(">IIH",segment,meta+20)
    if count==1 and codec==1:
        start=(meta+n+15)&~15
        body=segment[start:start+stored]
        _require(len(body)>=5 and start+stored==size,"前序图集的 LZMA 块长度无效")
        prop=body[0]
        filters=[dict(id=lzma.FILTER_LZMA1,dict_size=int.from_bytes(body[1:5],"little"),
                      lc=prop%9,lp=(prop//9)%5,pb=prop//45)]
        plain=lzma.decompress(body[5:],format=lzma.FORMAT_RAW,filters=filters)
        _require(len(plain)==original and hashlib.md5(plain).digest()==segment[meta:meta+16],
                 "前序图集的像素块回读不一致")
        decoded=bytearray(segment[:start])+plain
        struct.pack_into(">Q",decoded,head,len(decoded))
        struct.pack_into(">IIH",decoded,meta+20,original,original,0)
        return _unpack_segment(decoded,folder)
    return _unpack_segment(segment[:size],folder)


_MULTITEAM_JP_SEGMENTS = {
    "0db6f328738e17356db2a3823f3f0607844c7954f7029595eba4be1e145779a1",
    "6329732df7967037d0ae119e65bb7c9fc4ec18fb1340d0226014166561495417",
}
_MULTITEAM_CN_SEGMENT = "a266b3d0e0e9f24821384cc9eadd830ddcf1bc87cd866251c65ba43f875178d7"


def _compact_team_labels(atlas, changes, directory, nodes, donor_dir, budget):
    """Try a lossless LZMA encoding suited to this reviewed atlas's 16-byte BC3 blocks."""
    if atlas != "MultipleTeam" or set(changes) != set(LABELS[atlas]):
        return None
    original = (directory / "segment").read_bytes()
    if (hashlib.sha256(original).hexdigest() not in _MULTITEAM_JP_SEGMENTS or
            hashlib.sha256((donor_dir / "segment").read_bytes()).hexdigest() != _MULTITEAM_CN_SEGMENT):
        return None
    payloads = [(directory / f"{node['index']}.node").read_bytes() for node in nodes]
    plain = b"".join(payloads)
    options = dict(id=lzma.FILTER_LZMA1, dict_size=1 << 20, lc=0, lp=4, pb=4,
                   mf=lzma.MF_BT2, nice_len=192, depth=160)
    properties = (options["pb"] * 5 + options["lp"]) * 9 + options["lc"]
    body = struct.pack("<BI", properties, options["dict_size"]) + lzma.compress(
        plain, format=lzma.FORMAT_RAW, filters=[options])
    result = _fs_header(original, nodes, directory, [{"u": len(plain), "c": len(body), "f": 1}], body)
    if len(result) > budget:
        return None
    verify = directory / "verify-team-labels"
    recovered, _ = _unpack_prior(result, verify)
    _require(recovered == nodes and all((verify / f"{n['index']}.node").read_bytes() == payload
                                        for n, payload in zip(nodes, payloads)), "多人编队图集逐节点回读失败")
    return result


def _write_position(serialized, moved):
    struct.pack_into("<2f",serialized,moved.position+48,*moved.rect[:2])
    struct.pack_into("<2f",serialized,moved.position+72,*moved.atlas_offset)
    struct.pack_into("<4f",serialized,moved.position+80,*moved.uv)


def _label_pair(jp,cn,name,jimage,cimage):
    pair = hashlib.sha256()
    for atlas, image in ((jp, jimage), (cn, cimage)):
        _require(atlas[0].count(name) == 1, "两区没有唯一的同名精灵")
        art = _region_crop(image, atlas[1][atlas[0].index(name)])
        pair.update(struct.pack("<II", *art.size))
        pair.update(art.tobytes())
    return pair.hexdigest()


def _apply_labels(jp,cn,jfile,names,atomic, *, reviewed_pairs=None):
    from PIL import Image
    raw=bytearray(jp[-1].read_bytes())
    visible=Image.frombytes("RGBA",jp[2:4],bytes(raw),"bcn",3)
    donor=Image.frombytes("RGBA",cn[2:4],cn[-1].read_bytes(),"bcn",3)
    serialized=bytearray(jfile.read_bytes())
    results={}
    successes={}
    if reviewed_pairs:
        for name in names:
            try:
                _require(_label_pair(jp,cn,name,visible,donor) in reviewed_pairs[name],
                         "两区当前图块的像素与已审核的成对字图不符")
            except ValueError as exc:
                results[name] = str(exc)
    for name in names:
        if name in results:
            continue
        try:
            blocks,moved,quality=_fit(jp,cn,raw,visible,donor,name)
        except ValueError as exc:
            results[name]=str(exc)
            continue
        for pos,block in blocks.items():
            raw[pos:pos+16]=block
            x,y=(pos% (jp[2]*4))//4,(pos//(jp[2]*4))*4
            visible.paste(Image.frombytes("RGBA",(4,4),bytes(block),"bcn",3),(x,y))
        i=jp[0].index(name)
        if moved!=jp[1][i]:
            jp[1][i]=moved
            _write_position(serialized,moved)
        successes[name]=quality
        results[name]="replaced"
    if atomic and len(successes)!=len(names):
        for key in successes:
            results[key]="同一组的其他字图未通过检查"
        return {},results
    if successes:
        jp[-1].write_bytes(raw)
        jfile.write_bytes(serialized)
    return successes,results


def build_atlas_fit(jp,cn,stage_files,*,previous=(),report=None,original_path=None,retained_packs=None):
    """Layer fitted labels on identified official or previously rebuilt atlas segments."""
    _pillow()
    jp,cn,stage=(Path(p).resolve() for p in (jp,cn,stage_files))
    _require(not stage.is_relative_to(jp.parent) and not stage.is_relative_to(cn.parent),
             "图集暂存目录必须位于游戏目录外")
    identity=lambda p:p
    resolve=original_path or identity
    priors={e["relative_path"]:e for e in previous}
    suffixes=[f"UI/Atlas/{name}.spriteatlas" for name in LABELS]
    done,entries,details={},{},{}
    with tempfile.TemporaryDirectory(prefix="azp-atlas-fit-") as tmp:
        root=Path(tmp)
        layers = {}
        for layer in ("active","builtin"):
            targets=_locate(jp,"Assets/ResourcesLang/jp/",layer,resolve,suffixes=suffixes)
            donors=_locate(cn,"Assets/ResourcesAssets/",layer,identity,suffixes=suffixes)
            layers[layer] = suffixes, targets, donors
        _, conflicts = _shared_claims(jp, layers)
        for layer, (_,targets,donors) in layers.items():
            for suffix in suffixes:
                name=Path(suffix).stem
                labels=LABELS[name]
                status=details.setdefault(name,{})[layer]={}
                if suffix not in targets or suffix not in donors:
                    status.update({n:"两区本层没有完整对应资源" for n in labels})
                    continue
                target=targets[suffix]
                path=Path(target["path"]).resolve()
                relative=path.relative_to(jp).as_posix()
                off,slot=target["offset"],target["slot"]
                address=(relative,off,slot)
                hold = (retained_packs or {}).get(relative) or conflicts.get(address)
                if hold:
                    status.update({n:hold for n in labels})
                    continue
                if address in done:
                    oldname,prior_status=done[address]
                    _require(oldname==name,"多个图集共用同一物理位置")
                    status.update(prior_status)
                    continue
                done[address]=(name,status)
                jdir,cdir=root/(layer+"-jp-"+name),root/(layer+"-cn-"+name)
                original=_checked(resolve(path),target["size"],target["crc"])
                dest=stage/relative
                current=dest.read_bytes() if dest.exists() else original
                _require(len(current)==len(original),"先前补丁的图集物理包大小已变化")
                if relative in priors and relative not in entries:
                    _require(hashlib.sha256(current).hexdigest()==priors[relative]["patched_sha256"],
                             "前序图集暂存摘要已变化")
                sub=current[off:off+slot]
                if sub==original[off:off+slot]:
                    jnodes,jfile=_unpack(target,jdir,resolve)
                else:
                    _require([off,slot] in priors.get(relative,{}).get("segments",[]),
                             "与前序未知修改覆盖同一图集")
                    jnodes,jfile=_unpack_prior(sub,jdir)
                cnodes,cfile=_unpack(donors[suffix],cdir,identity)
                reviewed = PAGED_LABEL_PAIRS.get(name)
                page_labels = labels if reviewed else ()
                try:
                    j=_atlas(jnodes,jdir,jfile,name,page_labels=page_labels)
                    c=_atlas(cnodes,cdir,cfile,name,page_labels=page_labels)
                except (ValueError,struct.error) as exc:
                    status.update({n:str(exc) for n in labels})
                    continue
                changes,checks=_apply_labels(j,c,jfile,labels,name in ("ActivityCommit","Favorability"),
                                            reviewed_pairs=reviewed)
                status.update(checks)
                if not changes:
                    continue
                _atlas(jnodes,jdir,jfile,name,page_labels=page_labels)
                try:
                    packed=_repack(jdir,jnodes,slot)
                except ValueError as exc:
                    if "超过清单为该资源预留的空间" not in str(exc):
                        raise
                    packed = _compact_team_labels(name, changes, jdir, jnodes, cdir, slot)
                    if packed is None:
                        status.update({key:"重建后超出资源段容量" for key in changes})
                        continue
                dest.parent.mkdir(parents=True,exist_ok=True)
                final=current[:off]+packed.ljust(slot,b"\0")+current[off+slot:]
                dest.write_bytes(final)
                sha=hashlib.sha256(final).hexdigest()
                _require(hashlib.sha256(dest.read_bytes()).hexdigest()==sha,"图集暂存文件回读失败")
                entry=entries.setdefault(relative,{"relative_path":relative,"kind":"atlas_fit",
                    "original_sha256":hashlib.sha256(original).hexdigest(),
                    "previous_staged_sha256":hashlib.sha256(current).hexdigest(),
                    "stats":{"changed":0,"atlases":[]},"segments":[]})
                entry["patched_sha256"]=sha
                entry["segments"].append([off,slot])
                entry["stats"]["changed"]+=len(changes)
                entry["stats"]["atlases"].append({"layer":layer,"atlas":name,"sprites":changes})
    if report is not None:
        included={(a,n) for a,layers in details.items() for result in layers.values()
                  for n,status in result.items() if status=="replaced"}
        report.update(changed=len(included),reviewed_sprites=sum(map(len,LABELS.values())),layers=details)
    return list(entries.values())
