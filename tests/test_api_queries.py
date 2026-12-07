"""api/queries.py 不連資料庫的部分：冷卻中的股票哪天移出名單（add_leave_watch_dates）。"""
import datetime

from api import queries
from common.rules import WATCH_WINDOW_DAYS


def test_leave_watch_date_is_the_30th_trading_day_after_the_last_listing(monkeypatch):
    """最後一次被列之後第 30 個交易日移出名單；以後的交易日照 next_trading_days 推算；推算不到、沒被列過為 None。"""
    day = datetime.date(2026, 12, 7)
    past = [day - datetime.timedelta(days=i) for i in range(WATCH_WINDOW_DAYS + 1)][::-1]   # 舊的在前，最後一天是 day
    future = [day + datetime.timedelta(days=i) for i in range(1, WATCH_WINDOW_DAYS + 1)]
    monkeypatch.setattr(queries, "trading_days", lambda conn, d, count: past)
    monkeypatch.setattr(queries, "next_trading_days", lambda conn, d, count: future)
    rows = [{"last_listed_date": day}, {"last_listed_date": past[0]}, {"last_listed_date": None},
            {"last_listed_date": datetime.date(2020, 1, 1)}]
    got = [r["leave_watch_date"] for r in queries.add_leave_watch_dates(None, day, rows)]
    assert got == [future[-1], day, None, None]   # 30 個交易日前被列的，今天就移出
