"""Build JP language-row references and a matching native string pool, offline."""

from array import array
from collections import Counter
from contextlib import ExitStack
from functools import lru_cache
import itertools
import json
import math
import re
import struct
import unicodedata

from gametables import PHYSICAL_BASE, U32, StringPool, check, open_data, read_index, row_locations
from text_format import signature
from reviewed_equivalents import comparison_pair


HASH_ENTRY = struct.Struct("<QI")
MODES = ("cautious", "relaxed")
RELAXABLE = ("number_mismatch", "format_mismatch")
SHOP_TABLES = {"mall_recharge_diamond", "mall_web"}
NUMBER = re.compile(r"[0-9]+(?:[.,][0-9]+)*")
THOUSANDS = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")
CURRENCY = re.compile(r"(?<![A-Za-z])(?:JPY|CNY|RMB|USD|HKD|TWD)(?![A-Za-z])|"
                      r"日(?:[圓圆幣币]|元(?!素))|人民币|人民幣|美元|港元|欧元|歐元|"
                      r"(?<=[0-9}零〇一二两三四五六七八九十百千万萬])\s*(?:[円圓圆]|元(?!素))|"
                      r"[¥￥€]|\$(?=\s*[0-9])|日本円|円(?:税込|以上|以下|以内)", re.IGNORECASE)
GAME_ARGUMENT = re.compile(r"\$\(\w+\)|\$\{[^}]+\}|\[[A-Za-z_][\w.-]*(?::[^\]\r\n]+)?\]"
                           r"|#[A-Za-z_]+\d+|%\d+")


HAN_DIGITS = dict(zip("零一二三四五六七八九", range(10))) | {"〇": 0, "两": 2, "兩": 2}
HAN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000, "萬": 10000}
HAN = re.compile("[零〇一二两兩三四五六七八九十百千万萬]+")
NON_VISIBLE = re.compile(r"<[^<>]*>|\{[^{}]*\}|\[[A-Za-z_][\w.:-]*\]")
RUBY = re.compile(r"</?ruby(?:=[^<>]+)?>", re.IGNORECASE)
STORY = {"story_text", "story_convenient", "story", "char_voice_words_explore", "world_text", "pami_letter_reply"}
SERVICES = {
    "yostar": r"yostar|悠星", "wechat": r"wechat|微信", "weibo": r"weibo|微博",
    "bilibili": r"bilibili|哔哩哔哩", "youtube": r"youtube", "facebook": r"facebook",
    "tiktok": r"tiktok", "douyin": r"抖音", "line": r"\bLINE\b|公式LINE|LINE連携",
    "alipay": r"alipay|支付宝", "x": r"公式X|\bon X\b|Xアカウント|X账号",
    "jp_legal": r"資金決済法|特定商取引法", "cn_legal": r"审批文号|文网游备字|国新出审",
}
SERVICE_PATTERNS = {name: re.compile(p, re.IGNORECASE) for name, p in SERVICES.items()}

# Compare the visible quantities in purchase descriptions, even when a formatter
# supplies the value or both storefronts happen to use the same digits.
SHOP_UNITS = {
    alias: unit for unit, aliases in (
        ("percent", ("%",)), ("stars", ("星虹",)), ("coins", ("コイン", "金币", "金幣")),
        ("gems", ("ジェム", "宝石", "寶石")), ("diamonds", ("ダイヤ", "钻石", "鑽石")),
        ("day", ("日間", "日", "天")), ("hour", ("時間", "小时", "小時")),
        ("minute", ("分钟", "分鐘", "分間")), ("second", ("秒間", "秒")),
        ("month", ("か月", "ヶ月", "个月", "個月", "月")),
        ("count", ("個", "个", "件", "枚", "張", "张")), ("times", ("回", "次")),
        ("points", ("ポイント", "点", "點", "pt")), ("multiplier", ("倍",)),
        ("chapter", ("章",)), ("volume", ("巻", "卷")), ("number", ("号", "號")),
    ) for alias in aliases
}
_SHOP_UNIT = "|".join(sorted(SHOP_UNITS, key=len, reverse=True))
SHOP_VALUE = re.compile(
    rf"(?P<sign>[+−-]?)\s*(?P<value>{NUMBER.pattern}|{HAN.pattern}(?=\s*(?:{_SHOP_UNIT}))"
    rf"|\{{[^{{}}\r\n]+\}}|%(?:\d+\$)?[-+0 #]*\d*(?:\.\d+)?[diuoxXfFeEgGaAcspn])"
    rf"\s*(?P<unit>{_SHOP_UNIT})?")


def written_numbers(text):
    values = Counter()
    # Official CN often renders JP "1秒ごと" or "1回につき" as 每秒 / 每次.
    values["1"] += len(re.findall(r"每(?:秒|次|个|只|枚|人|层|段|轮|回合|名|发|颗|件|分钟)|毎(?:秒|回)", text))
    values["1"] += len(re.findall(r"[单單]次", text))
    values["2"] += len(re.findall(r"[双雙]倍", text))
    for word in HAN.findall(text):
        if all(c in HAN_DIGITS for c in word):
            values["".join(str(HAN_DIGITS[c]) for c in word)] += 1
        else:
            whole = group = digit = 0
            for c in word:
                if c in HAN_DIGITS:
                    digit = HAN_DIGITS[c]
                elif HAN_UNITS[c] == 10000:
                    whole += (group + digit or 1) * 10000
                    group = digit = 0
                else:
                    group += (digit or 1) * HAN_UNITS[c]
                    digit = 0
            values[str(whole + group + digit)] += 1
    return values


def compatible_numbers(a, b):
    a, b = NON_VISIBLE.sub("", a), NON_VISIBLE.sub("", b)
    def numbers(text):
        return Counter(n.replace(",", "") if THOUSANDS.fullmatch(n) else n for n in NUMBER.findall(text))
    left, right = numbers(a), numbers(b)
    if left == right:
        return True
    return not ((left - right) - written_numbers(b) or (right - left) - written_numbers(a))


def classify(jp, cn, story=False):
    if not jp or not jp.strip():
        return "empty_jp"
    if not cn or not cn.strip():
        return "empty_cn"
    if "実装対象外" in jp or "未実装" in jp and ".xlsx" in jp:
        return "jp_not_implemented"
    if jp == cn:
        return "identical"
    a, b = (unicodedata.normalize("NFKC", s) for s in (jp, cn))
    if CURRENCY.search(a) or CURRENCY.search(b):
        # A currency sign can mean different things on the two storefronts.
        # Keep explicit payment terms/amounts exactly as presented in JP.
        return "regional_price"
    if any(bool(pattern.search(a)) != bool(pattern.search(b)) for pattern in SERVICE_PATTERNS.values()):
        return "regional_service"
    if story:
        # Furigana and an explicit player name can legitimately differ between
        # the two official readings. The game supports both split and common lines.
        a = RUBY.sub("", a).replace("{playerName}", "")
        b = RUBY.sub("", b).replace("{playerName}", "")
    left, right = (a.split("|"), b.split("|")) if story else ([a], [b])
    if len(left) == 1:
        left *= len(right)
    if len(right) == 1:
        right *= len(left)
    if len(left) != len(right):
        return "format_mismatch"
    for ja, zh in zip(left, right):
        if signature(ja) != signature(zh) or sorted(GAME_ARGUMENT.findall(ja)) != sorted(GAME_ARGUMENT.findall(zh)):
            return "format_mismatch"
        if not compatible_numbers(ja, zh):
            return "number_mismatch"
    return "translated"


def shop_values(text):
    text = re.sub(r"</?[A-Za-z][^>\r\n]*>", "", unicodedata.normalize("NFKC", text))
    values = []
    for match in SHOP_VALUE.finditer(text):
        value = match["value"]
        if HAN.fullmatch(value):
            value = written_numbers(value).most_common(1)[0][0]
        elif THOUSANDS.fullmatch(value):
            value = value.replace(",", "")
        if re.fullmatch(r"[0-9]+\.[0-9]+", value):
            value = value.rstrip("0").rstrip(".")
        sign = match["sign"].replace("−", "-")
        values.append((sign, value, SHOP_UNITS.get(match["unit"])))
    return values


def classify_row(table, jp, cn):
    story = table in STORY
    decision = classify(jp, cn, story)
    if decision not in RELAXABLE and decision != "translated":
        return decision
    if table in SHOP_TABLES and (shop_values(jp) != shop_values(cn) or
                                 sorted(GAME_ARGUMENT.findall(jp)) != sorted(GAME_ARGUMENT.findall(cn))):
        return "protected_shop"
    if decision in RELAXABLE:
        projected = comparison_pair(table, jp, cn, decision)
        if projected and classify(*projected, story) in ("translated", "identical"):
            return "translated"
    return decision


class IndexedPool(StringPool):
    def __init__(self, data):
        super().__init__(data)
        self.string_section, base, offsets, payload, self.capacity, self.hash_count = struct.unpack_from("<6I", data)
        self.bucket_index = offsets - PHYSICAL_BASE
        self.bucket_start = payload - PHYSICAL_BASE
        check(base == PHYSICAL_BASE and self.capacity and
              24 <= self.bucket_index <= self.bucket_start - 4 * self.capacity and
              self.bucket_start <= self.string_section, "不支持的字符串池哈希布局")

    def bucket(self, index):
        address = U32.unpack_from(self.data, self.bucket_index + index * 4)[0]
        if not address:
            return ()
        pos = address - PHYSICAL_BASE
        check(self.bucket_start <= pos <= self.string_section - 4, "字符串哈希桶位置错误")
        count = U32.unpack_from(self.data, pos)[0]
        end = pos + 4 + count * HASH_ENTRY.size
        check(end <= self.string_section, "字符串哈希桶越界")
        return HASH_ENTRY.iter_unpack(memoryview(self.data)[pos + 4:end])

    def entries(self):
        view = memoryview(self.data)[self.bucket_index:self.bucket_index + 4 * self.capacity]
        for index, (address,) in enumerate(U32.iter_unpack(view)):
            if address:
                yield from self.bucket(index)

    def lookup(self, h, value):
        for stored, key in self.bucket(h % self.capacity):
            if stored == h and self.text(key) == value:
                return key
        return None


def prime_below(n):
    n = n if n % 2 else n - 1
    while n >= 3:
        if all(n % i for i in range(3, math.isqrt(n) + 1, 2)):
            return n
        n -= 2
    raise ValueError("本层的原版字符串池没有足够空间容纳译文")


def rebuild_pool(old, additions):
    """Keep all old keys and hash lookups. Pack new entries in the native slot."""
    if not additions:
        return bytes(old.data)
    strings = bytearray()
    added_offsets = []
    for h, value in additions:
        added_offsets.append(len(strings))
        raw = value.encode("utf-8")
        strings.extend(U32.pack(len(raw)))
        strings.extend(raw)
    count = old.count + len(additions)
    old_payload_len = len(old.data) - old.values
    payload_start = len(old.data) - old_payload_len - len(strings)
    string_section = payload_start - 4 * count - 20
    old_hashes = array("Q")
    old_keys = array("I")
    for h, key in old.entries():
        check(key < old.count, "原始哈希表引用了不存在的字符串")
        old_hashes.append(h)
        old_keys.append(key)
    original_entries = len(old_keys)
    check(old.hash_count == old.count and original_entries in (old.count, old.count - 1),
          "未知的字符串哈希表版本")
    for index, (h, _) in enumerate(additions, old.count):
        old_hashes.append(h)
        old_keys.append(index)
    # Each occupied bucket needs a count and each slot an offset. Bounding
    # both by capacity guarantees the hash section fits its available space.
    cap = prime_below(min(old.capacity, (string_section - 24 - len(old_keys) * HASH_ENTRY.size) // 8))
    counts = array("I", [0]) * cap
    for h in old_hashes:
        counts[h % cap] += 1
    out = bytearray(len(old.data))
    bucket_start = 24 + 4 * cap
    struct.pack_into("<6I", out, 0, string_section, PHYSICAL_BASE, PHYSICAL_BASE + 24,
                     PHYSICAL_BASE + bucket_start, cap, count)
    cursor = bucket_start
    for i, n in enumerate(counts):
        if n:
            U32.pack_into(out, 24 + 4*i, PHYSICAL_BASE + cursor)
            U32.pack_into(out, cursor, n)
            counts[i] = cursor + 4
            cursor += 4 + HASH_ENTRY.size * n
    check(cursor <= string_section, "哈希索引超过可用空间")
    for h, key in zip(old_hashes, old_keys):
        bucket = h % cap
        HASH_ENTRY.pack_into(out, counts[bucket], h, key)
        counts[bucket] += HASH_ENTRY.size
    offsets = string_section + 20
    struct.pack_into("<5I", out, string_section, len(out) - string_section, PHYSICAL_BASE + string_section,
                     PHYSICAL_BASE + offsets, PHYSICAL_BASE + payload_start, count)
    for i in range(old.count):
        address = U32.unpack_from(old.data, old.offsets + 4*i)[0]
        U32.pack_into(out, offsets + 4*i, address + payload_start - old.values)
    for i, relative in enumerate(added_offsets, old.count):
        U32.pack_into(out, offsets + 4*i, PHYSICAL_BASE + payload_start + old_payload_len + relative)
    out[payload_start:payload_start + old_payload_len] = memoryview(old.data)[old.values:]
    out[payload_start + old_payload_len:] = strings
    result = IndexedPool(out)
    for i, (h, value) in enumerate(additions, old.count):
        check(result.text(i) == value and result.lookup(h, value) == i, "新增字符串回读失败")
    # Check that every old (hash, key) is present in its new bucket, including
    # resource paths shared by unrelated gameplay systems.
    for h, key in itertools.islice(zip(old_hashes, old_keys), original_entries):
        check((h, key) in result.bucket(h % cap), "原版字符串哈希索引未保留")
    return out


def record_translation(pairs, original, translated):
    if original and translated and pairs.setdefault(original, translated) != translated:
        # Multiple official translations of the same JP text make its UI context ambiguous.
        pairs[original] = None


def build(jp_dir, cn_dir, output, retained_path=None, *, table_translations=None,
          mode="cautious", relaxed_path=None, keep_original=False):
    """Build two plain layer files. The caller wraps them in the native codec."""
    if mode not in MODES:
        raise ValueError(f"未知替换模式：{mode}")
    output.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        retained = stack.enter_context(retained_path.open("w", encoding="utf-8")) if retained_path else None
        relaxed_log = stack.enter_context(relaxed_path.open("w", encoding="utf-8")) if relaxed_path else None
        table, jp_data, source, cn_data = (open_data(stack, f) for f in (
            jp_dir / "table.bin", jp_dir / "pool.bin", cn_dir / "table.bin", cn_dir / "pool.bin"))
        jp, cn = IndexedPool(jp_data), IndexedPool(cn_data)
        jt, ct = read_index(table, "jp"), read_index(source, "chs")
        jp_text = lru_cache(131072)(jp.text)
        cn_text = lru_cache(131072)(cn.text)
        decide = lru_cache(131072)(classify_row)
        wanted = {}
        changes = []
        breakdown = {}
        relaxed_counts = dict.fromkeys(RELAXABLE, 0)
        for name, offset in jt.items():
            by_id = {i: k for i, k, _ in row_locations(source, ct[name])} if name in ct else {}
            stats = Counter()
            for row_id, key, field in row_locations(table, offset):
                donor = by_id.get(row_id)
                original = jp_text(key)
                value = cn_text(donor) if donor is not None else None
                decision = decide(name, original, value) if donor is not None else "jp_only"
                if table_translations is not None and original and value:
                    if decision in ("translated", "identical", *RELAXABLE):
                        record_translation(table_translations, original, value)
                    else:
                        # A protected source must not supply or disambiguate a static UI label.
                        table_translations[original] = None
                audit = retained
                reason = decision
                if keep_original and (decision == "translated" or mode == "relaxed" and decision in RELAXABLE):
                    decision = reason = "pack_retained"
                elif mode == "relaxed" and decision in RELAXABLE:
                    relaxed_counts[decision] += 1
                    audit = relaxed_log
                    decision = "translated"
                elif decision in ("translated", "identical"):
                    audit = None
                stats[decision] += 1
                if decision == "translated":
                    wanted[donor] = value
                    changes.append((field, donor))
                if audit and original and original.strip():
                    row = {"table": name, "id": str(row_id), "reason": reason, "jp": original, "cn": value}
                    audit.write(json.dumps(row, ensure_ascii=False) + "\n")
            breakdown[name] = dict(stats)
        from shared_text import differences
        shared = Counter()
        for field, key, donor, name in (() if keep_original else differences(table, jp, source, cn)):
            value = cn_text(donor)
            decision = classify(jp_text(key), value)
            if decision == "translated":
                wanted[donor] = value
                changes.append((field, donor))
                shared[name] += 1
        donor_hash = {k: h for h, k in cn.entries() if k in wanted}
        check(wanted.keys() == donor_hash.keys(), "有译文字段缺少字符串索引")
        new_keys = {}
        assigned = {}
        additions = []
        for donor, value in wanted.items():
            h = donor_hash[donor]
            pair = h, value
            if pair not in assigned:
                found = jp.lookup(h, value)
                if found is None:
                    found = jp.count + len(additions)
                    additions.append(pair)
                assigned[pair] = found
            new_keys[donor] = assigned[pair]
        pool = rebuild_pool(jp, additions)
        rebuilt = bytearray(table)
        checked = IndexedPool(pool)
        for field, donor in changes:
            U32.pack_into(rebuilt, field, new_keys[donor])
        for field, donor in changes:
            check(checked.text(U32.unpack_from(rebuilt, field)[0]) == wanted[donor], "写回的语言行与国服不符")
        (output / "table.bin").write_bytes(rebuilt)
        (output / "pool.bin").write_bytes(pool)
    total = Counter()
    for stats in breakdown.values():
        total.update(stats)
    return {"tables": len(jt), "rows": sum(total.values()), "counts": dict(total), "relaxed_counts": relaxed_counts,
            "shared_fields_changed": dict(shared), "new_strings": len(additions), "by_table": breakdown}
