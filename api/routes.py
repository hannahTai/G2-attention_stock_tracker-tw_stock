"""API 端點：只回 JSON，給 dashboard/（網頁）呼叫。

  GET /health                  網站活著、資料庫連得上
  GET /dates                   最近 30 個有算的交易日（日期選單用）
  GET /cards?date=             這一天每檔上市公司一列（卡片牆）
  GET /stocks/{stock_id}?date= 個股頁要的全部資料
  GET /stats?date=             統計頁要的全部資料

函式名稱用動詞（list_、get_），和 FastAPI 文件、課程一樣；Swagger 上會顯示成 List Cards、Get Stock。
回傳的是資料庫的原始值（日期在 JSON 裡是 2026-11-20 這種字串），怎麼顯示由 dashboard/ 決定。
路由用一般的 def（不是 async def）：查資料庫是同步的，FastAPI 會把 def 放到執行緒裡跑，不會卡住其他請求。
互動式文件：http://localhost:8001/docs
"""
import datetime

import fastapi
import sqlalchemy
import sqlalchemy.exc

from api import queries
from common import rules
from common.date_utils import parse_yyyymmdd_strict
from common.repository import get_engine

router = fastapi.APIRouter()

# Swagger（/docs）上的分組
TAG_SYSTEM = "系統"
TAG_STOCK = "注意股"

# 統計頁的歷史統計最早到這天（近 30、60 個交易日也不早於這天）：8/10 新制施行起，只看新制
STATS_START = rules.NEW_RULE_DATE

# 個股頁走勢圖最長看幾個交易日（注意股第二款「起迄兩個營業日漲跌」最長看 90 個營業日）
PRICE_DAYS = 90

DATE_HELP = "交易日，只接受 8 位數字，例如 20261120；不給就是最新一天。沒有資料的日子改用那天以前最近的交易日"


def parse_date(text: str | None) -> datetime.date | None:
    """網址上的日期：只接受 8 位數字的 20261120（和專案其他地方一樣）。空的為 None；其他寫法回 422。

    >>> parse_date("20261120"), parse_date("")
    (datetime.date(2026, 11, 20), None)
    """
    if not text:
        return None
    try:
        return parse_yyyymmdd_strict(text)
    except ValueError:
        raise fastapi.HTTPException(status_code=422, detail=f"看不懂日期「{text}」；請寫成 8 位數字，例如 20261120。") from None


def pick_day(conn: sqlalchemy.Connection, requested: datetime.date | None) -> datetime.date:
    """要回哪一天：沒給日期 → 最新一天；給的日期沒有資料（假日、還沒算到）→ 那天以前最近的交易日。"""
    day = queries.latest_trade_date(conn, requested)
    if day is None:
        if requested is None:
            raise fastapi.HTTPException(status_code=404, detail="還沒有任何一天的資料，先跑股價線")
        raise fastapi.HTTPException(status_code=404, detail=f"{requested} 以前沒有資料")
    return day


@router.get("/health", tags=[TAG_SYSTEM])
def get_health() -> dict:
    """健康檢查：網站活著、資料庫連得上。錯誤細節不回給外面（可能有主機、帳號）。"""
    try:
        with get_engine().connect() as conn:
            conn.execute(sqlalchemy.text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except sqlalchemy.exc.SQLAlchemyError:
        return {"status": "degraded", "database": "error"}


@router.get("/dates", tags=[TAG_STOCK])
def list_dates() -> dict:
    """最近 30 個有算的交易日，新的在前。"""
    with get_engine().connect() as conn:
        return {"dates": queries.recent_trade_dates(conn)}


@router.get("/cards", tags=[TAG_STOCK])
def list_cards(date: str | None = fastapi.Query(None, description=DATE_HELP)) -> dict:
    """這一天每檔上市公司一列（app_card）。trade_date 是實際回的日子，可能和要求的不同。"""
    with get_engine().connect() as conn:
        day = pick_day(conn, parse_date(date))
        return {"trade_date": day, "cards": queries.cards(conn, day)}


@router.get("/stocks/{stock_id}", tags=[TAG_STOCK])
def get_stock(stock_id: str, date: str | None = fastapi.Query(None, description=DATE_HELP)) -> dict:
    """個股：卡片、四條路徑計入的日子、近 30 個營業日的注意紀錄、近 90 個營業日的收盤價（走勢圖）、處置紀錄、公開資訊（重大訊息）、
    卡片 AI 摘要（和第三句的出處）、近 30 個營業日的新聞（和公開資訊同一段）。"""
    with get_engine().connect() as conn:
        day = pick_day(conn, parse_date(date))
        card = queries.card(conn, stock_id, day)
        if card is None:
            raise fastapi.HTTPException(status_code=404, detail=f"{day:%m/%d} 沒有 {stock_id} 的資料")
        # 走勢圖可以看 30、60、90 個交易日，一次抓 90 天；注意紀錄、處置紀錄只要近 30 天，從裡面挑（條件和 SQL 一樣）
        price_days = queries.trading_days(conn, day, PRICE_DAYS)
        days = price_days[-30:]
        start = days[0] if days else day
        price_start = price_days[0] if price_days else day
        notices = queries.notice_history(conn, stock_id, price_start, day)
        punishments = queries.punish_history(conn, stock_id, price_start, day)
        return {
            "trade_date": day,
            "card": card,
            "counted_dates": queries.counted_dates(conn, stock_id, day),
            "trading_days": days,
            "notice_history": [n for n in notices if n["trade_date"] >= start],
            "punish_history": [p for p in punishments if p["period_end"] >= start],
            # 走勢圖：近 90 個交易日、每天的收盤價、被列注意的日子（款次）、處置期間
            "price_days": price_days,
            "prices": queries.price_history(conn, stock_id, price_start, day),
            "price_notices": [{"trade_date": n["trade_date"], "clauses": n["clauses"]} for n in notices],
            "price_punishments": [{"period_start": p["period_start"], "period_end": p["period_end"]} for p in punishments],
            "announcements": queries.announcements(conn, stock_id, start, day),
            "ai_summary": ({"summary": card["ai_summary"], "summarized_at": card.get("ai_summary_at"),
                            "reused": bool(card.get("ai_summary_reused")),
                            "sources": queries.news_by_ids(conn, card["ai_summary_news_ids"] or [])}
                           if card.get("ai_summary") else None),
            "news": queries.stock_news(conn, stock_id, start, day),   # 含當天；資料庫裡有幾天就列幾天（被關注的日子才抓新聞）
        }


@router.get("/stats", tags=[TAG_STOCK])
def get_stats(date: str | None = fastapi.Query(None, description=DATE_HELP),
              period: str = fastapi.Query("week", pattern="^(day|week)$", description="新增處置的分組：day 每天、week 每週"),
              history: str = fastapi.Query("30", pattern="^(30|60|all)$",
                                           description="歷史統計的期間：30、60＝近 30、60 個交易日，all＝新制施行以來")) -> dict:
    """統計頁：之後 5 個交易日（未來出關日程），和歷史統計（期間由 history 決定，最早到 STATS_START）：
    每日檔數（含第 13 款）、新增處置（每天或每週）、
    被處置的原因（各款、走哪一條路，一次處置算一次）、
    處置期間和出關後的股價與加權指數、聽牌之後被處置幾次（一段聽牌算一次）。都只算上市公司、只看這一天（含）以前；
    期間的起日不早於規則引擎有完整 30 個營業日資料的那天（在那之前「差幾次」不準）。"""
    with get_engine().connect() as conn:
        day = pick_day(conn, parse_date(date))
        start = STATS_START
        if history != "all":
            days = queries.trading_days(conn, day, count=int(history))
            start = max(STATS_START, days[0] if days else day)
        start = max(start, queries.first_full_history_day(conn) or start)   # 不滿 30 個營業日的不算：所有圖、合計都從同一天起
        return {
            "trade_date": day,
            "next_trading_days": queries.next_trading_days(conn, day),
            "history": history,
            "history_start": start,
            "daily": queries.daily_counts(conn, start, day),
            "period": period,
            "new_punish": queries.new_punish(conn, start, day, period),
            "trigger_clauses": queries.trigger_clauses(conn, start, day),
            "state_totals": queries.state_totals(conn, start, day),
            "punish_returns": queries.punish_returns(conn, start, day),
            "one_outcomes": queries.one_outcomes(conn, start, day),
        }
