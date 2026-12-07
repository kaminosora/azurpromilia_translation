"""Identify display-string references in reviewed, non-locale LRGB tables."""

import struct

from gametables import Cursor, U32, check


# Rows in the general settings table require an explicit display-only key.
DISPLAY_COLUMNS = {
    "game": ("title", "string", ("value",)),
    "buff_displaycontent": ("id", "int", ("buffName", "buffDesc")),
    "skill_level": ("id", "string", ("skillName", "skillDescribe", "skillDescribeDetail", "name", "skillSpecialDesc")),
}


def _headers(data, pos, size, count):
    end = pos + size
    fields = []
    for _ in range(count):
        check(pos + 2 <= end and data[pos] == 0x16, "共享表字段名称编码已变化")
        length = data[pos + 1]
        pos += 2
        check(pos + length <= end, "共享表字段名称越界")
        fields.append(data[pos:pos + length].decode("utf-8"))
        pos += length
    check(pos == end, "共享表字段名称长度不符")
    return fields


def _layout(data, offset, name, *, primary_key=None):
    size = U32.unpack_from(data, offset)[0]
    start = offset + 4
    end = start + size
    check(44 <= size and end <= len(data) and data[start:start + 8] == b"LRGB1001", "共享表签名或长度无效")
    cols, records, checksum, comments, types_size, names_size = struct.unpack_from(">6I", data, start + 8)
    types_pos = start + 36 + checksum + comments
    names_pos = types_pos + types_size
    meta_end = names_pos + names_size
    check(0 < cols <= 1024 and records >= 3 and meta_end + 8 <= end, "共享表结构越界")
    types = _headers(data, types_pos, types_size, cols)
    names = _headers(data, names_pos, names_size, cols)
    key, key_type = primary_key or DISPLAY_COLUMNS[name][:2]
    check(names[0] == key and types[0] == key_type and len(names) == len(set(names)),
          f"共享表 {name} 主键或字段结构已变化")
    check(all(t in {"int", "string", "bool", "float"} for t in types), f"共享表 {name} 字段宽度尚未支持")
    stride, index_size = struct.unpack_from("<II", data, meta_end)
    count = records - 3
    rows = meta_end + 8 + index_size
    check((not count or stride == 4 * cols) and index_size == count * 4 and rows + count * stride == end,
          f"共享表 {name} 行宽或索引不匹配")
    return types, names, meta_end + 8, rows, count, stride


def _rows(data, pool, name, layout):
    types, names, index, start, count, stride = layout
    output = {}
    for i in range(count):
        pos = start + i * stride
        key = U32.unpack_from(data, pos)[0]
        check(key == U32.unpack_from(data, index + i * 4)[0], f"共享表 {name} 行索引与主键不同")
        if types[0] == "string":
            key = pool.text(key)
        if name == "game":
            if key != "PLAYER_NAME_DEFAULT":
                continue
            check("type" in names and types[names.index("type")] == "string", "game 表缺少类型列")
            kind = U32.unpack_from(data, pos + 4 * names.index("type"))[0]
            check(pool.text(kind) == "string", "默认称呼的配置类型不匹配")
        check(key is not None and key not in output, f"共享表 {name} 主键为空或重复")
        output[key] = pos
    return output


def differences(jp_table, jp_pool, cn_table, cn_pool):
    """Yield (JP uint32 reference offset, JP key, CN key, table name) for differing display text."""
    jindex, cindex = Cursor(jp_table).tables(), Cursor(cn_table).tables()
    for name, (_, _, fields) in DISPLAY_COLUMNS.items():
        if name not in jindex or name not in cindex:
            continue
        jlayout = _layout(jp_table, jindex[name], name)
        clayout = _layout(cn_table, cindex[name], name)
        jcols, ccols = jlayout[1], clayout[1]
        columns = []
        for field in fields:
            if field not in jcols or field not in ccols:
                continue
            j, c = jcols.index(field), ccols.index(field)
            check(jlayout[0][j] == clayout[0][c] == "string", f"{name}.{field} 不再是文本列")
            columns.append((4 * j, 4 * c))
        jrows = _rows(jp_table, jp_pool, name, jlayout)
        crows = _rows(cn_table, cn_pool, name, clayout)
        for row_id, pos in jrows.items():
            other = crows.get(row_id)
            if other is None:
                continue
            for jdelta, cdelta in columns:
                ref = pos + jdelta
                jkey = U32.unpack_from(jp_table, ref)[0]
                ckey = U32.unpack_from(cn_table, other + cdelta)[0]
                original, donor = jp_pool.text(jkey), cn_pool.text(ckey)
                if original and donor and original != donor:
                    yield ref, jkey, ckey, name
