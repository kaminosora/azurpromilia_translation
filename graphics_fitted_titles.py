"""Fit two reviewed text sprites into their original slots on the matching Windows player."""

import hashlib
import lzma
import struct
from pathlib import Path

from local_catalog import digest
from startup import serialized_objects
from static_ui import _fs_header


# UnityPlayer.dll 2022.3.62f3 (d753e4a22e15). The native type layout must match.
PLAYER_SHA256 = "b0f21533a4869d56151fa0a53bc96b85fa1a7267bc17803f09ee9db7ac903629"
TITLE_PAIRS = {
    "UI/Texture/GameActBg/tex_game_events_mainstory_worg_logo_text.png": (
        "607111f05ef274fdba7c91cffe0d06a6520c47db3f4b83500b5f44626a5ecfbb",
        "0452a2f68666515fd496ced3cf82c9799ffd545b0d4ea0c022bba240ebbaa96c"),
    "UI/Texture/PamiTalk/tex_pamiletter_word_mailbox_01.png": (
        "ff14154a09c18c981b0452711af25be7001941889dd202d411c26b09c4663989",
        "d5eac44db73e0436966ddbbe72b2045f1b80a538aae04e94fd694f9c132a3e62"),
}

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


def _without_type_trees(data):
    """Write the v22 DisableWriteTypeTree representation of these three native objects."""
    base, records = serialized_objects(data)
    if sorted(r[0] for r in records) != [28, 142, 213]:
        raise ValueError("图片必须只包含纹理、AssetBundle 和精灵")
    end = 48 + struct.unpack_from(">I", data, 20)[0]
    engine_end = data.index(0, 48, end)
    if data[engine_end + 5] != 1 or struct.unpack_from("<I", data, engine_end + 6)[0] != 3:
        raise ValueError("无匹配的原始三类内建类型树")
    pos = engine_end + 10
    compact = bytearray(data[:pos])
    compact[engine_end + 5] = 0
    classes = []
    for _ in range(3):
        class_id, stripped, script = struct.unpack_from("<iBh", data, pos)
        if class_id not in (28, 142, 213) or stripped or script != -1:
            raise ValueError("压缩目标含其他类型或脚本")
        classes.append(class_id)
        compact.extend(data[pos:pos+23])
        pos += 23
        node_count, string_count = struct.unpack_from("<II", data, pos)
        pos += 8 + 32 * node_count + string_count
        if pos + 4 > end or struct.unpack_from("<I", data, pos)[0]:
            raise ValueError("内建类型树含其他依赖")
        pos += 4
    if (sorted(classes) != [28, 142, 213] or struct.unpack_from("<I", data, pos)[0] != 3
            or (pos + 7) & ~3 != records[0][1] or data[records[-1][1]+24:end] != bytes(13)):
        raise ValueError("图片含额外引用、对象或类型元数据")
    compact.extend(data[pos:pos+4])
    compact.extend(bytes(-len(compact) % 4))
    compact.extend(data[records[0][1]:end])
    metadata_size = len(compact) - 48
    compact.extend(bytes(-len(compact) % 16))
    new_base = len(compact)
    compact.extend(data[base:])
    struct.pack_into(">IQQ", compact, 20, metadata_size, len(compact), new_base)
    result = bytes(compact)
    actual_base, copied = serialized_objects(result)
    if len(copied) != len(records) or result[actual_base:] != data[base:]:
        raise ValueError("图片序列化对象内容发生变化")
    for (kind, old, start, size), (new_kind, new, new_start, new_size) in zip(records, copied):
        if (kind != new_kind or size != new_size or start - base != new_start - actual_base
                or data[old:old+24] != result[new:new+24]):
            raise ValueError("图片对象类型、ID、引用位置或大小发生变化")
    return result


def fit_title(suffix, jp_data, jp_work, cn_work, nodes, serialized, slot):
    """Return verified lossless UnityFS bytes, or None if a reviewed input or budget differs."""
    expected = TITLE_PAIRS.get(suffix)
    if expected is None:
        return None
    player = Path(jp_data).parent / "UnityPlayer.dll"
    if not player.is_file() or digest(player) != PLAYER_SHA256:
        return None
    source = (jp_work / "segment").read_bytes()
    if (hashlib.sha256(source).hexdigest(), digest(cn_work / "segment")) != expected:
        return None
    serial_nodes = [n for n in nodes if n["flags"] & 4]
    if len(nodes) != 2 or len(serial_nodes) != 1 or serialized != jp_work / f"{serial_nodes[0]['index']}.node":
        return None
    before = serialized.read_bytes()
    trimmed = _without_type_trees(before)
    sizes = [dict(n, length=len(trimmed)) if n == serial_nodes[0] else dict(n) for n in nodes]
    # Keep other in-progress transformations intact in the caller's workspace.
    serialized.write_bytes(trimmed)
    try:
        plain = b"".join((jp_work / f"{n['index']}.node").read_bytes() for n in sizes)
        filters = [{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 20, "lc": 2, "lp": 2, "pb": 2, "nice_len": 273}]
        # Unity's LZMA1 stream starts with the property byte and little-endian dictionary size.
        props = bytes([(2 * 5 + 2) * 9 + 2]) + struct.pack("<I", 1 << 20)
        block = props + lzma.compress(plain, format=lzma.FORMAT_RAW, filters=filters)
        packed = _fs_header(source, sizes, jp_work, [{"u": len(plain), "c": len(block), "f": 1}], block)
        if len(packed) > slot:
            return None
        if not packed.endswith(block) or lzma.decompress(block[5:], format=lzma.FORMAT_RAW, filters=filters) != plain:
            raise ValueError("无损图片压缩包逐节点解压校验失败")
        return packed
    finally:
        serialized.write_bytes(before)
