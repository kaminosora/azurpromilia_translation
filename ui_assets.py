"""Use the Japanese client's bundled Simplified Chinese Yostar SDK dictionary."""

import codecs
import re

from startup import find_text_asset, replace_text_asset
from text_format import signature


_KEY = re.compile(r"[A-Za-z0-9_.-]+")
_SDK_KEYS = {"Init_Initialization_failed", "UC_bind_email", "login_create_account_give_up"}


def _dictionary(data, name):
    asset = find_text_asset(data, name)
    raw = data[asset.payload_at:asset.payload_at + asset.length]
    lines = raw.decode('utf-8-sig').splitlines(keepends=True)
    entries = {}
    for index, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith('//'):
            continue
        body = line.rstrip('\r\n')
        left, separator, value = body.partition('=')
        key = left.strip()
        if not separator or not _KEY.fullmatch(key) or key in entries:
            raise ValueError(f'账号 SDK 字典 {name} 的第 {index + 1} 行格式不受支持')
        entries[key] = (index, len(left) + 1, len(body), value)
    if not _SDK_KEYS.issubset(entries):
        raise ValueError(f'未能识别账号 SDK 字典 {name}')
    return asset, lines, entries, raw.startswith(codecs.BOM_UTF8)


def build_ui_patch(jp: bytes, cn: bytes) -> tuple[bytes, dict]:
    """Patch only existing, nonempty Japanese SDK entries with matching tokens.

    The shared pipeline passes the CN resources file as its second argument.
    Yostar's SDK ships its own zh-Hans dictionary in the JP file.
    """
    target, lines, japanese, bom = _dictionary(jp, 'ja')
    _, _, chinese, _ = _dictionary(jp, 'zh-Hans')
    stats = {'rows': len(japanese), 'changed': 0, 'identical': 0,
             'empty_jp': 0, 'missing_chs': [], 'token_mismatch': []}
    expected = {}
    for key, (index, start, stop, old) in japanese.items():
        value = chinese[key][3] if key in chinese else ''
        if not old.strip():
            stats['empty_jp'] += 1
        elif not value.strip():
            stats['missing_chs'].append(key)
        elif old == value:
            stats['identical'] += 1
        elif signature(old) != signature(value):
            stats['token_mismatch'].append(key)
        else:
            lines[index] = lines[index][:start] + value + lines[index][stop:]
            expected[key] = value
            stats['changed'] += 1

    if not expected:
        return jp, stats
    payload = ''.join(lines).encode('utf-8-sig' if bom else 'utf-8')
    patched = replace_text_asset(jp, target, payload)
    _, _, checked, _ = _dictionary(patched, 'ja')
    if checked.keys() != japanese.keys() or any(
        checked[key][3] != expected.get(key, item[3]) for key, item in japanese.items()
    ):
        raise ValueError('写入后的账号 SDK 日文字典未通过逐键比对')
    return patched, stats
