"""Reviewed image fallbacks that preserve the JP serialized file and pixel format."""

from local_catalog import digest


MAILBOX = "UI/Texture/PamiTalk/tex_pamiletter_word_mailbox_01.png"
MAILBOX_PAIR = (
    "ff14154a09c18c981b0452711af25be7001941889dd202d411c26b09c4663989",
    "d5eac44db73e0436966ddbbe72b2045f1b80a538aae04e94fd694f9c132a3e62",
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
