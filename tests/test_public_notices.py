import unittest
from datetime import date, datetime

from public_notices import _JST, _collect


def article(number, day, title, weight=0):
    return {"id": number, "title": title, "weight": weight,
            "publishTime": int(datetime.fromisoformat(day).replace(tzinfo=_JST).timestamp() * 1000)}


def response(rows, count=None):
    return {"code": 0, "data": {"rows": rows, "count": len(rows) if count is None else count}}


class PublicNoticesTest(unittest.TestCase):
    def test_seven_japan_dates_and_explicit_game_titles(self):
        rows = [
            article(9, "2026-12-02", "緊急メンテナンスのお知らせ"),
            article(8, "2026-12-01", "公式サイトのメンテナンスについて"),
            article(7, "2026-12-01", "リリース記念キャンペーン"),
            article(6, "2026-11-30", "ゲームデータの更新のお知らせ"),
            article(5, "2026-11-26", "Ｖｅｒ．１．１．０配信のお知らせ"),
            article(4, "2026-11-25", "定期メンテナンス終了のお知らせ"),
            article(3, "2026-11-24T23:59:59", "緊急アップデートのお知らせ"),
        ]
        found = _collect(lambda i, t: response(rows), date(2026, 12, 1))
        self.assertEqual([n["url"].rsplit("/", 1)[-1] for n in found], ["6", "5", "4"])
        self.assertEqual(found[-1]["date"], "2026-11-25")

    def test_old_pinned_entry_does_not_hide_next_page(self):
        page1 = [article(20, "2026-08-11", "メンテナンス", weight=9)]
        page1 += [article(i, "2026-12-01", "イベント") for i in range(19, 10, -1)]
        pages = {1: response(page1, 12), 2: response([article(9, "2026-11-28", "修正パッチ配信"),
                                                      article(8, "2026-09-01", "FAQ")], 12)}
        found = _collect(lambda i, t: pages[i], date(2026, 12, 1))
        self.assertEqual(found, [{"title": "修正パッチ配信", "date": "2026-11-28",
                                 "url": "https://azurpromilia.jp/news/9"}])

    def test_valid_no_matches_and_unusable_response_are_distinct(self):
        today = date(2026, 12, 1)
        item = article(1, "2026-11-30", "イベント")
        self.assertEqual(_collect(lambda i, t: response([item]), today), [])
        for invalid in (None, {"code": 1}, response([]), response([item], 3),
                        response([item, item]), response([dict(item, publishTime=None)])):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _collect(lambda i, t: invalid, today)
        def offline(i, timeout):
            raise TimeoutError("simulated")
        with self.assertRaises(OSError):
            _collect(offline, today)
