"""Match already decoded Azur Promilia language tables from two clients by (table, row ID)."""

import argparse
from collections import Counter
from contextlib import ExitStack
import json
import mmap
import os
from pathlib import Path
import struct
import sys
import tempfile


PHYSICAL_BASE = 4120
WRAPPED_HEADER = struct.pack("<II", 1, 4112)
U32 = struct.Struct("<I")
ROW = struct.Struct("<qI")


class FormatError(ValueError):
    pass


def check(condition, message):
    if not condition:
        raise FormatError(message)


def open_data(stack, path):
    handle = stack.enter_context(path.open("rb"))
    check(os.fstat(handle.fileno()).st_size >= 8, f"文件太短：{path}")
    data = stack.enter_context(mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ))
    check(data[:8] != WRAPPED_HEADER, f"这是客户端封装文件，请使用已解码、去除 4120 字节封装头的明文数据：{path}")
    return data


class Cursor:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def uint(self):
        check(self.pos + 4 <= len(self.data), "索引提前结束")
        result = U32.unpack_from(self.data, self.pos)[0]
        self.pos += 4
        return result

    def name(self):
        length = self.uint()
        end = self.pos + length
        check(0 < length and end <= len(self.data), "表名或语言名长度无效")
        value = self.data[self.pos:end].decode("utf-8")
        self.pos = end
        return value

    def count(self, minimum_entry_size):
        count = self.uint()
        check(count <= (len(self.data) - self.pos) // minimum_entry_size, "索引计数超出文件范围")
        return count

    def tables(self):
        tables = {}
        for _ in range(self.count(9)):
            name = self.name()
            check(name not in tables, f"索引内有重复表名 {name!r}")
            offset = self.uint() - PHYSICAL_BASE
            check(0 <= offset <= len(self.data) - 4, f"表 {name!r} 的地址超出文件范围")
            tables[name] = offset
        return tables


def read_index(table, locale):
    cursor = Cursor(table)
    cursor.tables()  # The shared-table directory precedes the locale directories.
    languages = {}
    for _ in range(cursor.count(9)):
        name = cursor.name()
        check(name not in languages, f"索引内有重复语言 {name!r}")
        languages[name] = cursor.tables()
    check(locale in languages, f"未找到语言 {locale!r}，文件中的语言为 {sorted(languages)}")
    selected = languages[locale]
    check(selected and min(selected.values()) >= cursor.pos, "语言表为空或表地址落在目录内")
    return selected


class StringPool:
    def __init__(self, data):
        start = U32.unpack_from(data)[0]
        check(4 <= start <= len(data) - 20, "字符串池头地址无效")
        length, physical_start, offsets, values, count = struct.unpack_from("<5I", data, start)
        self.data = data
        self.count = count
        self.offsets = offsets - PHYSICAL_BASE
        self.values = values - PHYSICAL_BASE
        check(physical_start == start + PHYSICAL_BASE and start + length == len(data), "字符串池版本或长度不匹配")
        check(start + 20 <= self.offsets <= self.offsets + 4 * count <= self.values <= len(data), "字符串池索引超出范围")

    def text(self, index):
        check(index < self.count, f"字符串编号 {index} 超出范围，请核对同一地区、同一层和同一版本的配套字符串池")
        start = U32.unpack_from(self.data, self.offsets + 4 * index)[0] - PHYSICAL_BASE
        check(self.values <= start <= len(self.data) - 4, "字符串地址超出文件范围")
        length = struct.unpack_from("<i", self.data, start)[0]
        if length < 0:
            return None
        end = start + 4 + length
        check(end <= len(self.data), "字符串长度超出文件范围")
        return self.data[start + 4:end].decode("utf-8")


def row_locations(data, offset):
    length = U32.unpack_from(data, offset)[0]
    start = offset + 4
    end = start + length
    check(length >= 44 and end <= len(data) and data[start:start + 8] == b"LRGB1001", "语言表签名或长度无效")
    columns, records, *sections = struct.unpack_from(">6I", data, start + 8)
    check(columns == 2 and records >= 3, "遇到不支持的语言表布局")
    pos = start + 36 + sum(sections)
    check(pos + 8 <= end, "语言表分段长度超出范围")
    stride, index_size = struct.unpack_from("<II", data, pos)
    pos += 8 + index_size
    count = records - 3
    check((not count or stride == ROW.size) and pos + count * ROW.size == end, "语言表行宽或行数与文件不符")
    seen = set()
    for _ in range(count):
        row_id, string_id = ROW.unpack_from(data, pos)
        check(row_id not in seen, f"同一张表内行号 {row_id} 重复")
        seen.add(row_id)
        yield row_id, string_id, pos + 8
        pos += ROW.size


def read_rows(data, offset, pool):
    return {key: pool.text(string_id) for key, string_id, _ in row_locations(data, offset)}


def export(jp_table, jp_pool, cn_table, cn_pool, output):
    inputs = (jp_table, jp_pool, cn_table, cn_pool)
    check(output.suffix.lower() == ".jsonl", "输出必须是 .jsonl 文件")
    check(not output.exists() or not any(output.samefile(path) for path in inputs), "输出路径与输入文件相同")
    with ExitStack() as stack:
        jp, jp_strings, cn, cn_strings = [open_data(stack, path) for path in inputs]
        jp_index = read_index(jp, "jp")
        cn_index = read_index(cn, "chs")
        jp_strings, cn_strings = StringPool(jp_strings), StringPool(cn_strings)
        totals = Counter(dict.fromkeys(("jp_rows", "cn_rows", "common_ids", "cn_only", "matched",
                                        "identical", "missing_id", "empty_target", "empty_source"), 0))
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=output.parent, prefix=".gametables-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
                for table in sorted(jp_index.keys() | cn_index.keys()):
                    try:
                        jrows = read_rows(jp, jp_index[table], jp_strings) if table in jp_index else {}
                        crows = read_rows(cn, cn_index[table], cn_strings) if table in cn_index else {}
                    except (FormatError, UnicodeError) as exc:
                        raise FormatError(f"{table}: {exc}") from exc
                    common = len(crows.keys() & jrows.keys())
                    totals["jp_rows"] += len(jrows)
                    totals["cn_rows"] += len(crows)
                    totals["common_ids"] += common
                    totals["cn_only"] += len(crows) - common
                    for row_id, source in jrows.items():
                        target = crows.get(row_id)
                        if row_id not in crows:
                            status = "missing_id"
                        elif not target:
                            status = "empty_target"
                        elif not source:
                            status = "empty_source"
                        elif source == target:
                            status = "identical"
                        else:
                            status = "matched"
                        totals[status] += 1
                        row = {"table": table, "id": str(row_id), "jp": source, "chs": target, "status": status}
                        out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, output)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return {"jp_tables": len(jp_index), "cn_tables": len(cn_index), **totals}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="核对已解码的日服 jp / 国服 chs 主文字表与字符串池，按表名和行 ID 导出 JSONL。每服的两份明文输入须来自同一构建和资源层。")
    for option, description in (("jp-table", "日服明文表数据"), ("jp-pool", "配套的日服明文字符串池"),
                                ("cn-table", "国服明文表数据"), ("cn-pool", "配套的国服明文字符串池"),
                                ("out", "输出 JSONL 文件路径")):
        cli.add_argument("--" + option, type=Path, required=True, help=description)
    args = cli.parse_args()
    try:
        result = export(args.jp_table, args.jp_pool, args.cn_table, args.cn_pool, args.out)
    except (OSError, ValueError) as exc:
        sys.exit(f"导出失败：{exc}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
