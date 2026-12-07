"""Recognize carousel images and verify the title on a new non-commercial event banner."""

import json
import base64
from collections import Counter
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unicodedata


NAMESPACES = ("Assets/ResourcesAssets/", "Assets/ResourcesLang/jp/", "Assets/ResourcesLang/chs/")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".tga", ".psd", ".webp")


def ui_picture_key(path):
    if not isinstance(path, str):
        return ""
    for prefix in NAMESPACES:
        if path.startswith(prefix):
            path = path[len(prefix):]
            break
    if (not path.startswith("UI/Texture/") or not path.lower().endswith(IMAGE_SUFFIXES)
            or any(part in ("", ".", "..") for part in path.split("/"))
            or any(c in path for c in '\\:*?"<>|') or any(ord(c) < 32 for c in path)):
        return ""
    return path


def is_ui_picture(path):
    return bool(ui_picture_key(path))


def is_main_banner(path):
    return ui_picture_key(path).casefold().startswith("ui/texture/mainbanner/")


def ocr_cache_identity():
    models = Path(os.environ.get("SystemRoot", "C:/Windows")) / "OCR"
    values = []
    for name in ("ja-jp", "zh-cn"):
        path = models / name / "MsOcrRes.orp"
        try:
            st = path.stat()
            values.append([name, st.st_size, st.st_mtime_ns])
        except OSError:
            values.append([name, None])
    return values


def _ocr_images(images):
    executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not executable.is_file():
        raise ValueError("本机没有可读取两种标题文字的 Windows OCR")
    with tempfile.TemporaryDirectory(prefix="azp-banner-ocr-") as temp:
        jobs = []
        for i, (im, locale) in enumerate(zip(images, ("ja", "zh-Hans"))):
            path = Path(temp) / f"{i}.png"
            im.save(path)
            jobs.append({"file": str(path), "language": locale})
        try:
            script = Path(__file__).with_name("banner_ocr.ps1").read_text(encoding="utf-8")
            command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            proc = subprocess.run([str(executable), "-NoLogo", "-NoProfile", "-NonInteractive",
                                   "-EncodedCommand", command],
                                  input=json.dumps(jobs, ensure_ascii=True).encode("ascii"), capture_output=True,
                                  timeout=12, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            result = json.loads(proc.stdout.decode("utf-8-sig"))
        except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Windows OCR 不可用或读取超时") from exc
    if proc.returncode or not isinstance(result, dict) or len(result.get("pages", [])) != 2:
        raise ValueError("缺少日文或简体中文的 Windows OCR，或当前图片无法识别")
    return result["pages"]


def _render(parts):
    from PIL import Image
    size = tuple(parts["dimensions"])
    if len(size) != 2 or not (120 <= size[0] <= 2048 and 28 <= size[1] <= 512 and 2 <= size[0]/size[1] <= 12):
        raise ValueError("图片不符合已适配的横幅尺寸及纵横比")
    stream = parts["stream"].read_bytes()
    if parts["format"] == 4 and len(stream) == 4 * size[0] * size[1]:
        im = Image.frombytes("RGBA", size, stream)
    elif parts["format"] == 12 and all(x % 4 == 0 for x in size) and len(stream) == size[0]*size[1]:
        im = Image.frombytes("RGBA", size, stream, "bcn", 3)
    else:
        raise ValueError("不支持当前横幅纹理格式或附加像素层")
    return im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)


def _text(s):
    return "".join(unicodedata.normalize("NFKC", s).split())


def _title_check(value):
    title = _text(value)
    if (not 2 <= len(title) <= 36 or not re.search(r"[ぁ-ヿ一-龯]", title)
            or re.search(r"[0-9０-９%％¥￥$€£]|割引|割引率|購入|販売|販売中|円|課金|決済|確率|初回|折扣|售价|充值|购买|返利|概率|优惠|限时|限定商品", title)):
        raise ValueError("配置标题含数字、商业提示或缺少可唯一核对的中日文文字")
    return title


def _change_mask(jp, cn):
    from PIL import ImageChops
    diffs = ImageChops.difference(jp, cn).split()
    mask = diffs[0]
    for channel in diffs[1:]:
        mask = ImageChops.lighter(mask, channel)
    return mask.point(lambda p: 255 if p else 0)


def _has_shared_art(jp, cn, changes):
    """Count unique, opaque, textured patches outside the title, with exact equality."""
    width, height = jp.size
    tiles = set()
    for row in range(3):
        for col in range(8):
            bounds = (col*width//8, row*height//3, (col+1)*width//8, (row+1)*height//3)
            if changes.crop(bounds).getbbox():
                continue
            patch = jp.crop(bounds)
            if patch.getchannel("A").histogram()[255] < .85 * patch.width*patch.height:
                continue
            # Quantization is only a detail test. Equality is exact on every RGBA byte.
            detail = patch.convert("RGB").resize((16, 12)).point(lambda v: v & 0xe0)
            samples = detail.tobytes()
            if len(set(tuple(samples[i:i+3]) for i in range(0, len(samples), 3))) >= 10:
                if patch.tobytes() == cn.crop(bounds).tobytes():
                    tiles.add(samples)
    return len(tiles) >= 5


def _title_ink(im):
    """Require an opaque two-colour text panel with antialiasing and no isolated specks."""
    if im.getchannel("A").getextrema() != (255, 255):
        raise ValueError("标题区域含透明装饰，无法隔离字形")
    w, h = im.size
    rgb = im.convert("RGB")
    pixels = list(rgb.getdata())
    bg = pixels[0]
    if (any(p != bg for p in pixels[:w] + pixels[-w:]) or
            any(pixels[y*w] != bg or pixels[y*w+w-1] != bg for y in range(h))):
        raise ValueError("标题区域没有独立、纯色且闭合的底板")
    colors = Counter(pixels)
    ink = next((c for c, n in colors.most_common() if n >= 8 and max(abs(a-b) for a,b in zip(c,bg)) >= 110), None)
    if ink is None:
        raise ValueError("标题区域缺少可核对的单色文字")
    ramp = {tuple(round(a + t*(b-a)/255) for a,b in zip(bg,ink)) for t in range(256)}
    if not set(colors).issubset(ramp):
        raise ValueError("标题区域还含独立颜色或装饰，保留本服图像")
    strong = {i for i,c in enumerate(pixels) if max(abs(a-b) for a,b in zip(c,bg)) >= 75}
    while strong:
        seed = strong.pop()
        component = [seed]
        for pos in component:
            x, y = pos % w, pos // w
            for yy in range(max(0,y-1), min(h,y+2)):
                for xx in range(max(0,x-1), min(w,x+2)):
                    p = yy*w + xx
                    if p in strong:
                        strong.remove(p)
                        component.append(p)
        if len(component) <= 9:
            raise ValueError("标题字形区域内另有独立小标记，无法核准")
    return bg, ink


def verify_event_title(left, right, binding, *, recognize=None):
    """Accept only the current event's exact bilingual title over an otherwise unchanged picture."""
    from graphics_atlas_fit import _pillow
    _pillow()
    from PIL import Image, ImageChops, ImageDraw
    if not (binding and binding.get("same_event") is True and not binding.get("explicit_conflict")
            and binding.get("candidate_for_localization") is True):
        raise ValueError((binding or {}).get("reason") or "缺少两服同一非商业活动的配置绑定")
    expected = [_title_check(binding.get(field, "")) for field in ("jp_title", "cn_title")]
    jp, cn = _render(left), _render(right)
    if jp.size != cn.size:
        raise ValueError("横幅尺寸不同")
    mask = _change_mask(jp, cn)
    box = mask.getbbox()
    if not box:
        return "identical_pixels"
    w, h = jp.size
    a,b,c,d = box
    if (a == 0 or b == 0 or c == w or d == h or (c-a) > .65*w or (d-b) > .85*h
            or (c-a)*(d-b) > .42*w*h or mask.histogram()[255] > .18*w*h):
        raise ValueError("差异跨出标题范围，可能包含新增角标、人物或活动说明")
    if not _has_shared_art(jp, cn, mask):
        raise ValueError("标题外缺少足够多逐像素相同且不重复的有细节画面")
    pad = max(5, min(32, (d-b)//2))
    crop = (max(0, a-pad), max(0, b-5), min(w, c+pad), min(h, d+5))
    scale = 4
    prepared = []
    palette = []
    for im in (jp, cn):
        rgba = im.crop(crop)
        palette.append(_title_ink(rgba))
        rgb = Image.new("RGB", rgba.size, (255,255,255))
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        prepared.append(rgb.resize((rgb.width*scale, rgb.height*scale), Image.Resampling.LANCZOS))
    if palette[0] != palette[1]:
        raise ValueError("两服标题底板或文字使用不同颜色")
    pages = (recognize or _ocr_images)(prepared)
    coverage = Image.new("L", jp.size)
    draw = ImageDraw.Draw(coverage)
    if not isinstance(pages, list) or len(pages) != 2:
        raise ValueError("OCR 未返回两服的标题")
    for page, title in zip(pages, expected):
        if not isinstance(page, list) or any(not isinstance(word, dict) or not isinstance(word.get("text"), str)
                or not isinstance(word.get("box"), (list, tuple)) or len(word["box"]) != 4
                or any(type(v) is not int for v in word["box"]) for word in page):
            raise ValueError("OCR 标题和坐标不完整")
        if _text("".join(word["text"] for word in page)) != title:
            raise ValueError("图中识别的完整文字与本服活动标题不一致，无法排除其他宣传说明")
        for word in page:
            x,y,ww,hh = word["box"]
            if not (0 <= x < x+ww <= prepared[0].width and 0 <= y < y+hh <= prepared[0].height):
                raise ValueError("OCR 返回的标题位置超出图片")
            draw.rectangle((crop[0]+x//scale-2, crop[1]+y//scale-2,
                            crop[0]+(x+ww+scale-1)//scale+2, crop[1]+(y+hh+scale-1)//scale+2), fill=255)
    if ImageChops.subtract(mask, coverage).getbbox():
        raise ValueError("标题字块外仍有像素变化，保留本服宣传内容")
    return "event_title_ocr"
