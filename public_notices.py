"""Read the Japanese site's public news feed for recent game update notices."""

from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
import re
from time import monotonic
import unicodedata
from urllib.request import Request, urlopen


NEWS_URL = "https://azurpromilia.jp/news/list"
_FEED = "https://azurpromilia.jp/official/api/webcms/official?key=news&index={}&size=10"
_JST = timezone(timedelta(hours=9))
_LIMIT = 2 * 1024 * 1024
_UPDATE = re.compile(
    r"メンテナンス|ホットフィックス|修正パッチ|アップデート|バージョンアップ|"
    r"(?:リソース|ゲームデータ|データ|クライアント|バージョン|ゲーム本体)(?:の)?(?:更新|アップデート)|"
    r"ver(?:sion)?[.\s]*\d+(?:\.\d+)+(?:[^。]{0,15})(?:更新|配信|リリース)", re.I)
_OTHER_TARGET = re.compile(r"公式(?:サイト|ストア|ショップ|生放送)|ウェブサイト|Webサイト|決済システム|"
                           r"ファンキット|グッズショップ", re.I)


def _page(index, timeout):
    url = _FEED.format(index)
    request = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.geturl() != url or response.headers.get_content_type() != "application/json":
                raise ValueError("日服官网公告没有返回预期的 JSON 列表")
            raw = response.read(_LIMIT + 1)
    except HTTPException as error:
        raise OSError("日服官网公告响应未完整接收") from error
    if len(raw) > _LIMIT:
        raise ValueError("日服官网公告响应超过单页读取上限")
    return json.loads(raw)


def _collect(fetch, today):
    cutoff = today - timedelta(days=6)
    notices = []
    seen = set()
    total = None
    preceding = None
    chronological = True
    deadline = monotonic() + 15
    for index in range(1, 21):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise OSError("日服官网公告查询超时")
        document = fetch(index, min(8, remaining))
        if not isinstance(document, dict) or type(document.get("code")) is not int or document["code"] != 0:
            raise ValueError("日服官网公告接口返回异常")
        data = document.get("data")
        if not isinstance(data, dict) or type(data.get("count")) is not int or data["count"] < 1:
            raise ValueError("日服官网没有返回可核对的新闻总数")
        if total is not None and total != data["count"]:
            raise ValueError("日服官网新闻在翻页期间发生变化")
        total = data["count"]
        rows = data.get("rows")
        if not isinstance(rows, list) or len(rows) != min(10, total - len(seen)):
            raise ValueError("日服官网新闻分页不完整")
        reached_older = False
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("日服官网新闻条目格式异常")
            item_id, stamp, title = row.get("id"), row.get("publishTime"), row.get("title")
            if (type(item_id) is not int or item_id <= 0 or item_id in seen or
                    type(stamp) is not int or not 10**12 <= stamp < 10**13 or
                    not isinstance(title, str) or not title.strip() or type(row.get("weight")) is not int):
                raise ValueError("日服官网新闻缺少有效的编号、日期、排序权重或日文标题")
            seen.add(item_id)
            published = datetime.fromtimestamp(stamp / 1000, _JST).date()
            if row["weight"] == 0:
                # The official list is newest first. Pinned entries can predate
                # adjacent rows. An out-of-order normal row disables early exit.
                if preceding is not None and stamp > preceding:
                    chronological = False
                preceding = stamp
                reached_older |= published < cutoff
            text = unicodedata.normalize("NFKC", title)
            if cutoff <= published <= today and _UPDATE.search(text) and not _OTHER_TARGET.search(text):
                notices.append({"title": title.strip(), "date": published.isoformat(),
                                "url": f"https://azurpromilia.jp/news/{item_id}"})
        if len(seen) == total or (chronological and reached_older):
            return sorted(notices, key=lambda item: item["date"], reverse=True)
    raise ValueError("日服官网新闻页数超过本次查询范围")


def update_notices():
    """Return matching titles published on the seven latest Japan dates.

    An empty successful result only describes explicitly titled official news.
    Transport and unrecognizable/incomplete responses raise OSError or ValueError.
    """
    return _collect(_page, datetime.now(_JST).date())
