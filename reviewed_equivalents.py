"""Comparison-only projections for regional phrasing. Always emit the original CN string."""

from collections import Counter
import re
import unicodedata


CONTROL = re.compile(r"(<[^<>\r\n]*>|\{[^{}\r\n]*\}|\[[A-Za-z_][^\]\r\n]*\]|https?://[^\s<>]+)")
NUMBER = re.compile(r"([+-]?)([0-9]+(?:[.,][0-9]+)*)(\s*%)?")
BEFORE_NUM = r"(?<![0-9.,])"

# Both spellings must occur the same number of times. Mark only the visible
# quantity that the two regional grammars express using different notation.
PAIRS = tuple((re.compile(ja), re.compile(zh)) for ja, zh in (
    (BEFORE_NUM + r"1日(?:あたり|当たり|(?=の(?:受取|購入|挑戦|産出)))", r"每日|每天"),
    (BEFORE_NUM + r"1属性", r"[单單]属性"),
    (BEFORE_NUM + r"1回につき", r"每次|每[击擊]"),
    (BEFORE_NUM + r"1種類につき", r"每种|每種"),
    (BEFORE_NUM + r"1スタックにつき", r"每层|每層"),
))
# Japanese counters by object shape and Chinese counters by projectile type.
PROJECTILE_PAIRS = tuple((re.compile(ja), re.compile(zh)) for ja, zh in (
    (BEFORE_NUM + r"1(?:本|枚|発)につき", r"每(?:道|支|片|根|枚|[发發])"),
    (BEFORE_NUM + r"1つにつき", r"每(?:股|个|個)"),
))
DOUBLE = (re.compile(BEFORE_NUM + r"2倍になる(?=。|確率|$)"),
          re.compile(r"(?:(?<=概率)|(?<=产出)|(?<=产量)|(?<=采集物))翻倍"))
PERCENT = re.compile(BEFORE_NUM + r"([0-9]+)\.([0-9]*0)(?=%)")
ACTION = re.compile(r"<(actionkey(?:hold|double)?)>([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)</\1>")
COLOR = re.compile(r"<color=#[0-9A-Fa-f]{6,8}>[^<>]+</color>")
READING = re.compile(r"<ruby=[\u3040-\u30ff\u3400-\u9fff々ー・]+>([^<>]+)</ruby>")


def _percent_value(match):
    # Trim decimal precision only for percentage values, never IDs or clocks.
    tail = match[2].rstrip("0")
    return match[1] + ("." + tail if tail else "")


def _number_projection(table, jp, cn):
    sides = [CONTROL.split(text) for text in (jp, cn)]
    for side in sides:
        side[::2] = [PERCENT.sub(_percent_value, s) for s in side[::2]]
    pairs = PAIRS
    if table in {"home_talent", "home_buff_count"}:
        pairs += (DOUBLE,)
    if table in {"skill_level", "skill_entry"}:
        pairs += PROJECTILE_PAIRS
    for ja, zh in pairs:
        counts = [sum(len(rx.findall(s)) for s in side[::2]) for side, rx in zip(sides, (ja, zh))]
        if counts[0] and counts[0] == counts[1]:
            for side, rx in zip(sides, (ja, zh)):
                side[::2] = [rx.sub(" ", s) for s in side[::2]]
    numbers = [Counter((sign, value, bool(percent)) for s in side[::2]
                       for sign, value, percent in NUMBER.findall(s)) for side in sides]
    if numbers[0] != numbers[1]:
        return None
    return tuple("".join(s) for s in sides)


def _action_projection(jp, cn):
    actions = [list(ACTION.finditer(s)) for s in (jp, cn)]
    if any(len(found) != 1 for found in actions) or actions[0][0].group() != actions[1][0].group():
        return None
    for text, found in zip((jp, cn), actions):
        color = list(COLOR.finditer(text))
        if len(color) != 1 or re.search(r"[<>]", COLOR.sub("", ACTION.sub("", text))):
            return None
        if not (found[0].end() <= color[0].start() or color[0].end() <= found[0].start()):
            return None
    return ACTION.sub(" ", jp), ACTION.sub(" ", cn)


def comparison_pair(table, jp, cn, reason):
    """Return projections for a second ordinary classify() call, or None to retain JP."""
    if not jp or not cn or reason not in ("number_mismatch", "format_mismatch"):
        return None
    pair = tuple(unicodedata.normalize("NFKC", text) for text in (jp, cn))
    if reason == "number_mismatch":
        # Keep gender/variant branches separate. The existing classifier knows
        # how a common single-branch official string maps to multiple branches.
        sides = [s.split("|") for s in pair]
        if len(sides[0]) != len(sides[1]):
            return None
        results = [_number_projection(table, a, b) for a, b in zip(*sides)]
        if any(r is None for r in results):
            return None
        candidate = tuple("|".join(r[i] for r in results) for i in (0, 1))
    elif table == "pc_button_hint":
        candidate = _action_projection(*pair)
    elif table in {"char_voice_words_system", "hero_grade", "pet"}:
        candidate = tuple(READING.sub(r"\1", s) for s in pair)
        if any("<ruby" in s or "</ruby>" in s for s in candidate):
            return None
    else:
        return None
    return candidate if candidate and candidate != pair else None
