"""api/ 的端點：回 JSON、日期找最近的交易日、錯誤訊息、健康檢查。不連資料庫（queries 換成假資料）。"""
import contextlib
import datetime

import fastapi.testclient
import pytest
import sqlalchemy
import sqlalchemy.exc

from api import main, queries, routes
from tests.web_fixtures import ANNOUNCEMENTS, CARDS, DAY, TRADING_DAYS, card_of, stats_response


@pytest.fixture
def client(monkeypatch):
    class FakeEngine:
        def connect(self):
            return contextlib.nullcontext(None)

    def latest(conn, on_or_before=None):
        if on_or_before is None or on_or_before >= DAY:
            return DAY
        return None   # 假資料只有 DAY 這一天

    monkeypatch.setattr(routes, "get_engine", lambda: FakeEngine())
    monkeypatch.setattr(queries, "latest_trade_date", latest)
    monkeypatch.setattr(queries, "recent_trade_dates", lambda conn: [DAY])
    monkeypatch.setattr(queries, "cards", lambda conn, day: [dict(c) for c in CARDS])
    monkeypatch.setattr(queries, "card", lambda conn, stock_id, day: card_of(stock_id))
    monkeypatch.setattr(queries, "counted_dates",
                        lambda conn, stock_id, day: {"streak3": [datetime.date(2026, 11, 19), DAY]})
    monkeypatch.setattr(queries, "trading_days", lambda conn, day, count=30: list(TRADING_DAYS))
    monkeypatch.setattr(queries, "notice_history",
                        lambda conn, stock_id, start, end: [{"trade_date": DAY, "clauses": "1", "is_counted": 1}])
    monkeypatch.setattr(queries, "punish_history", lambda conn, stock_id, start, end: [])
    monkeypatch.setattr(queries, "price_history",
                        lambda conn, stock_id, start, end: [{"trade_date": DAY, "close_price": 31.5, "price_change": 0.5}])
    monkeypatch.setattr(queries, "halted_days", lambda conn, stock_id, start, end: [])
    monkeypatch.setattr(queries, "announcements", lambda conn, stock_id, start, end: [dict(a) for a in ANNOUNCEMENTS])
    monkeypatch.setattr(queries, "stock_news", lambda conn, stock_id, start, end: [])
    monkeypatch.setattr(queries, "news_by_ids", lambda conn, news_ids: [])
    return fastapi.testclient.TestClient(main.app)


def test_cards_returns_every_row_as_json(client):
    body = client.get("/cards").json()
    assert body["trade_date"] == "2026-11-20"
    assert [c["stock_id"] for c in body["cards"]] == ["1111", "2222", "3333", "4444", "5555"]
    assert body["cards"][0]["close_price"] == 31.5 and body["cards"][1]["next_listed_date"] == "2026-11-23"


def test_dates(client):
    assert client.get("/dates").json() == {"dates": ["2026-11-20"]}


def test_non_trading_day_snaps_to_latest(client):
    assert client.get("/cards", params={"date": "20261121"}).json()["trade_date"] == "2026-11-20"


def test_date_before_any_data_is_404(client):
    response = client.get("/cards", params={"date": "20200101"})
    assert response.status_code == 404 and "以前沒有資料" in response.json()["detail"]


def test_bad_date_is_422_in_chinese(client):
    for value in ("not-a-date", "2026-11-20", "1151120", "20261131"):   # 只接受 8 位數字、存在的日子
        response = client.get("/cards", params={"date": value})
        assert response.status_code == 422, value
        assert "請寫成 8 位數字，例如 20261120" in response.json()["detail"]


def test_eight_digit_date_works(client):
    response = client.get("/stocks/2222", params={"date": "20261120"})
    assert response.status_code == 200 and response.json()["card"]["stock_name"] == "乙公司"


def test_stock_returns_everything_the_page_needs(client):
    body = client.get("/stocks/2222").json()
    assert set(body) == {"trade_date", "card", "counted_dates", "trading_days", "notice_history", "punish_history",
                         "price_days", "prices", "price_halts", "price_notices", "price_punishments", "announcements", "ai_summary",
                         "ai_summary_missing", "news"}
    assert body["counted_dates"] == {"streak3": ["2026-11-19", "2026-11-20"]}
    assert body["prices"] == [{"trade_date": "2026-11-20", "close_price": 31.5, "price_change": 0.5}]   # 走勢圖
    assert body["announcements"][0]["announce_time"] == "15:26:00"
    assert body["ai_summary"] is None and body["news"] == []   # 還沒寫摘要、沒有新聞
    assert body["ai_summary_missing"] == "none"   # 11/20 比今天早超過 NEWS_LOOKBACK_DAYS 天：之後不會補寫


def test_stock_price_chart_covers_90_days_but_records_only_30(client, monkeypatch):
    """走勢圖一次給 90 個交易日；注意紀錄、處置紀錄從同一批資料挑近 30 個交易日（和用 30 天查的結果一樣）。"""
    calendar = [datetime.date(2026, 7, 1) + datetime.timedelta(days=i) for i in range(90)]
    starts = []
    monkeypatch.setattr(queries, "trading_days", lambda conn, day, count=30: calendar[-count:])
    monkeypatch.setattr(queries, "notice_history", lambda conn, stock_id, start, end: starts.append(start) or [
        {"trade_date": calendar[0], "clauses": "2", "is_counted": 1}, {"trade_date": calendar[-1], "clauses": "1", "is_counted": 1}])
    monkeypatch.setattr(queries, "punish_history", lambda conn, stock_id, start, end: [
        {"period_start": calendar[1], "period_end": calendar[5]}, {"period_start": calendar[-3], "period_end": calendar[-1]}])
    body = client.get("/stocks/2222").json()
    assert starts == [calendar[0]] and len(body["price_days"]) == 90 and len(body["trading_days"]) == 30
    assert [n["clauses"] for n in body["notice_history"]] == ["1"]
    assert body["price_notices"] == [{"trade_date": str(calendar[0]), "clauses": "2"}, {"trade_date": str(calendar[-1]), "clauses": "1"}]
    assert len(body["punish_history"]) == 1 and len(body["price_punishments"]) == 2


def test_stock_ai_summary_comes_with_its_news_sources(client, monkeypatch):
    """卡片 AI 摘要第三句用到的新聞：標題、連結從資料庫查（照 news_ids 的順序），不用 LLM 打的字。"""
    monkeypatch.setattr(queries, "card", lambda conn, stock_id, day: {
        **card_of(stock_id), "ai_summary": "因累積漲幅太大被列注意（新聞 1）", "ai_summary_news_ids": ["n1"],
        "ai_summary_at": datetime.datetime(2026, 11, 20, 19, 5)})
    monkeypatch.setattr(queries, "news_by_ids", lambda conn, news_ids: [
        {"news_id": n, "title": "健策營收創高", "link": "https://udn.com/1", "publisher": "UDN"} for n in news_ids])
    body = client.get("/stocks/2222").json()
    assert body["ai_summary"]["summary"].startswith("因累積漲幅太大")
    assert [s["title"] for s in body["ai_summary"]["sources"]] == ["健策營收創高"]
    assert body["ai_summary"]["summarized_at"] == "2026-11-20T19:05:00" and body["ai_summary_missing"] is None


def test_stats_returns_everything_the_page_needs(client, monkeypatch):
    """統計頁：之後的交易日、每週新增處置、每一段聽牌、概況、處置前後的股價、排行；
    歷史統計從 8/10 新制起（規則引擎資料更早就有完整 30 個營業日）。"""
    fake = stats_response()
    asked = {}
    monkeypatch.setattr(queries, "next_trading_days", lambda conn, day: fake["next_trading_days"])
    monkeypatch.setattr(queries, "first_full_history_day", lambda conn: datetime.date(2026, 6, 12))
    monkeypatch.setattr(queries, "new_punish", lambda conn, start, day: asked.setdefault("punish", start) and fake["new_punish"])
    monkeypatch.setattr(queries, "episodes", lambda conn, start, day: asked.setdefault("episodes", start) and fake["episodes"])
    monkeypatch.setattr(queries, "state_totals", lambda conn, start, day: asked.setdefault("totals", start) and fake["totals"])
    monkeypatch.setattr(queries, "punish_returns", lambda conn, start, day: fake["punish_returns"])
    monkeypatch.setattr(queries, "top_punished", lambda conn, start, day: fake["top_punished"])
    monkeypatch.setattr(queries, "punish_by_industry", lambda conn, start, day: fake["industries"])
    monkeypatch.setattr(queries, "notice_predictions", lambda conn, day, threshold: fake["predictions"])
    monkeypatch.setattr(queries, "trading_days", lambda conn, day, count: asked.setdefault("accuracy_days", count) and [
        datetime.date(2026, 10, 9), day])
    monkeypatch.setattr(queries, "prediction_accuracy",
                        lambda conn, start, day, threshold: asked.setdefault("accuracy", (start, threshold))
                        and fake["prediction_accuracy"])
    body = client.get("/stats").json()
    assert set(body) == {"trade_date", "next_trading_days", "history_start", "new_punish", "after_days", "episodes",
                         "totals", "punish_returns", "top_punished", "industries",
                         "predict_threshold", "predictions", "prediction_accuracy"}
    assert body["predict_threshold"] == 0.5 and body["predictions"]["target_date"] == "2026-11-23"
    assert asked.pop("accuracy_days") == 31                          # 近 30 個交易日的預測（最新一天的答案還不知道，多看一天）
    assert asked.pop("accuracy") == (datetime.date(2026, 10, 9), 0.5)
    assert body["next_trading_days"][0] == "2026-11-23" and body["after_days"] == 10
    assert body["top_punished"][0]["last_start"] == "2026-11-10" and body["industries"][0]["industry_code"] == "28"
    assert asked == {"punish": datetime.date(2026, 8, 10), "episodes": datetime.date(2026, 8, 10),
                     "totals": datetime.date(2026, 8, 10)}
    assert body["history_start"] == "2026-08-10"
    monkeypatch.setattr(queries, "first_full_history_day", lambda conn: datetime.date(2026, 9, 1))
    assert client.get("/stats").json()["history_start"] == "2026-09-01"   # 規則引擎資料不滿 30 個營業日的日子不算


def test_unknown_stock_is_404_and_says_why(client, monkeypatch):
    """那天沒有這檔的卡片：用文字說清楚最近沒有被列注意（只追蹤最近 30 個交易日被列注意過的）；以前在名單上過的，寫最後一次是哪天。"""
    found = {"stock_name": "吉祥全", "last_date": datetime.date(2026, 10, 13)}
    monkeypatch.setattr(queries, "last_tracked", lambda conn, stock_id, day: found)
    response = client.get("/stocks/2491")
    assert response.status_code == 404
    assert response.json()["detail"] == {
        "message": "吉祥全 2491 最近 30 個交易日沒有被列為注意股，所以 11/20 沒有它的資料"
                   "（這裡只追蹤最近 30 個交易日內被列為注意股的上市公司；它最後一次在追蹤名單上是 10/13）。",
        "last_date": "2026-10-13"}
    monkeypatch.setattr(queries, "last_tracked", lambda conn, stock_id, day: {"stock_name": None, "last_date": None})
    assert client.get("/stocks/9999").json()["detail"] == {
        "message": "9999 在 11/20 以前都不在追蹤名單上，所以沒有它的資料"
                   "（這裡只追蹤最近 30 個交易日內被列為注意股的上市公司；ETF、權證這類不是上市公司的不追蹤）。",
        "last_date": None}


def test_unexpected_error_hides_details(client, monkeypatch):
    def broken(conn, day):
        raise RuntimeError("password=secret")

    monkeypatch.setattr(queries, "cards", broken)
    response = fastapi.testclient.TestClient(main.app, raise_server_exceptions=False).get("/cards")
    assert response.status_code == 500 and "secret" not in response.text


def test_health_hides_error_details(monkeypatch):
    class BrokenEngine:
        def connect(self):
            raise sqlalchemy.exc.OperationalError("SELECT 1", {}, Exception("password=secret"))

    monkeypatch.setattr(routes, "get_engine", lambda: BrokenEngine())
    body = fastapi.testclient.TestClient(main.app).get("/health").json()
    assert body == {"status": "degraded", "database": "error"}


def test_stock_without_summary_says_whether_it_failed(client, monkeypatch):
    """沒有摘要：現在這一版寫了但沒通過檢查是 failed；舊版沒通過、這一版還沒寫的照日期算（太早的是 none）。"""
    failed = {"ai_summary_failed_version": routes.PROMPT_VERSION}
    monkeypatch.setattr(queries, "card", lambda conn, stock_id, day: {**card_of(stock_id), **failed})
    assert client.get("/stocks/2222").json()["ai_summary_missing"] == "failed"
    failed["ai_summary_failed_version"] = "v1"
    assert client.get("/stocks/2222").json()["ai_summary_missing"] == "none"


def test_stock_summary_pending_only_while_it_can_still_be_written(client, monkeypatch):
    """還沒寫的摘要：新聞線還會補寫的日子（今天往前 NEWS_LOOKBACK_DAYS 天內）是 pending，更早的是 none。"""
    monkeypatch.setattr(routes.date_utils, "today", lambda: DAY + datetime.timedelta(days=routes.NEWS_LOOKBACK_DAYS))
    assert client.get("/stocks/2222").json()["ai_summary_missing"] == "pending"
    monkeypatch.setattr(routes.date_utils, "today", lambda: DAY + datetime.timedelta(days=routes.NEWS_LOOKBACK_DAYS + 1))
    assert client.get("/stocks/2222").json()["ai_summary_missing"] == "none"
