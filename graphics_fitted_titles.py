"""Reviewed image fallbacks that preserve the JP serialized file and pixel format."""

import struct

from local_catalog import digest


MAILBOX = "UI/Texture/PamiTalk/tex_pamiletter_word_mailbox_01.png"
MAILBOX_PAIR = (
    "ff14154a09c18c981b0452711af25be7001941889dd202d411c26b09c4663989",
    "d5eac44db73e0436966ddbbe72b2045f1b80a538aae04e94fd694f9c132a3e62",
)

MAINSTORY = "UI/Texture/GameActBg/tex_game_events_mainstory_worg_logo_text.png"
MAINSTORY_MARGIN_BLOCKS = 7
MAINSTORY_PAIR = (
    "607111f05ef274fdba7c91cffe0d06a6520c47db3f4b83500b5f44626a5ecfbb",
    "0452a2f68666515fd496ced3cf82c9799ffd545b0d4ea0c022bba240ebbaa96c",
)

# An independent visual review of these built-in banners found matching characters
# and event subjects. Do not mix a JP hash from one pair with a CN hash from another.
BUILTIN_BANNER_PAIRS = {
    "UI/Texture/MainBanner/tex_main_banner_gacha_1001.png": (
        "699237d7fef2b23903e2107664b0821eba05617f49ead75b6275cc99b145fe15",
        "276b9b1191429e76397e102219fcc8b805e7d00d5f35577ed533f67fe4119a3a"),
    "UI/Texture/MainBanner/tex_main_banner_gacha_1002.png": (
        "6617dd3c4f05bba199e8ebeec38e9456203fe64f48d722415b27037a36bdd24d",
        "5d5ee71f6eb43be08bf3b9c876bcf09afb7136ad21895f2721538f61feb29987"),
    "UI/Texture/MainBanner/tex_main_banner_gacha_2001.png": (
        "c3ea637a3b23ca6ef16837dc5a3ce351c8a919a6a5574a304e7f14e2e82fb195",
        "d9becc52966b04c2f2a1df36b893d9fc5859bc3f2a2cb60b6612856a6544f5d3"),
    "UI/Texture/MainBanner/tex_main_banner_gacha_2002.png": (
        "452cdcbc464f21f9fb665df2f450922257dce5ad2a6cc0b537628b340cf22844",
        "2786b5950c8bdccd0e3f4a8b067e98a7e8148198a11c39aeaa1e6a2ba6bea7b0"),
}


def fit_mailbox_pixels(suffix, jp_segment, cn_segment, parts, pixels):
    """Use bounded alpha rounding only on the reviewed RGBA32 mailbox sprite."""
    if suffix != MAILBOX or parts["format"] != 4:
        return None
    width, height = parts["dimensions"]
    if len(pixels) != width * height * 4 or (digest(jp_segment), digest(cn_segment)) != MAILBOX_PAIR:
        return None
    alpha = pixels[3::4]
    # Keep coverage at the ends exact, including almost-transparent and almost-opaque pixels.
    levels = bytes(v if v in (0, 1, 254, 255) else ((v * 127 + 127) // 255 * 255 + 63) // 127
                   for v in range(256))
    compact = bytearray(pixels)
    compact[3::4] = alpha.translate(levels)
    error = max(abs(a - b) for a, b in zip(alpha, compact[3::4]))
    if error > 1:
        raise ValueError("邮箱标题的单像素透明度误差超出 1/255")
    return bytes(compact), error


def fit_mainstory_pixels(suffix, jp_segment, cn_segment, parts, pixels):
    """Compact transparent BC3 blocks well outside the title and its filtering margin."""
    if suffix != MAINSTORY or parts["format"] != 12 or tuple(parts["dimensions"]) != (516, 268):
        return None
    width, height = parts["dimensions"]
    # _parts returns the texture record through the stream offset and size, before its path.
    layout = parts["texture"][-108:]
    if len(layout) != 108 or len(pixels) != (width // 4) * (height // 4) * 16:
        return None
    if (struct.unpack_from("<6I", layout, 8) != (width, height, len(pixels), 0, 12, 1)
            or struct.unpack_from("<iifiii", layout, 56) != (1, 0, 0.0, 1, 1, 1)
            or struct.unpack_from("<QI", layout, 96) != (0, len(pixels))):
        return None
    if (digest(jp_segment), digest(cn_segment)) != MAINSTORY_PAIR:
        return None

    from graphics_atlas_fit import _pillow
    _pillow()
    from PIL import Image, ImageChops, ImageFilter

    original = Image.frombytes("RGBA", (width, height), pixels, "bcn", 3)
    visible = original.getchannel("A").point(lambda a: 255 if a else 0)
    # Even one visible pixel gives a nonzero average in its 4x4 block. Keep that
    # block and seven rings of neighbours byte-for-byte for the bilinear sampler.
    occupied = visible.reduce(4).point(lambda a: 255 if a else 0)
    protected = occupied.filter(ImageFilter.MaxFilter(2 * MAINSTORY_MARGIN_BLOCKS + 1))
    compact = bytearray(pixels)
    for index, keep in enumerate(protected.tobytes()):
        if not keep:
            compact[index*16:(index+1)*16] = bytes(16)

    compact = bytes(compact)
    actual = Image.frombytes("RGBA", original.size, compact, "bcn", 3)
    red, green, blue, alpha = ImageChops.difference(original, actual).split()
    rgb_change = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    margin = protected.resize(original.size, Image.Resampling.NEAREST)
    if alpha.getbbox() or ImageChops.multiply(rgb_change, ImageChops.lighter(margin, visible)).getbbox():
        raise ValueError("主线活动标题的透明度、可见像素或周围透明边缘发生了变化")
    return compact, width * height - rgb_change.histogram()[0]
