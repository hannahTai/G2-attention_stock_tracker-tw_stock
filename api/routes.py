"""API 端點：只回 JSON，給 dashboard/（網頁）呼叫。

  GET /health                  網站活著、資料庫連得上
  GET /dates                   最近 30 個有算的交易日（日期選單用）
  GET /cards?date=             這一天每檔上市公司一列（監控名單）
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

from ai.card_summarizer import PROMPT_VERSION
from api import queries
from common import date_utils, rules
from common.config import NEWS_LOOKBACK_DAYS
from common.date_utils import parse_yyyymmdd_strict
from common.repository import get_engine

router = fastapi.APIRouter()

# Swagger（/docs）上的分組
TAG_SYSTEM = "系統"
TAG_STOCK = "注意股"

# 統計頁的歷史統計從這天起：8/10 新制施行起，只看新制
STATS_START = rules.NEW_RULE_DATE

# 統計頁「未來幾日」的預測：準確率看最近幾個交易日做的預測（最新一天的答案還不知道，多看一天）
ACCURACY_DAYS = 30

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


def summary_missing(card: dict, day: datetime.date) -> str | None:
    """沒有卡片 AI 摘要的原因（有摘要是 None）：failed＝現在這一版（PROMPT_VERSION）寫了但沒通過檢查
    （舊版沒通過、這一版還沒寫的不算，照下面算）；
    pending＝還沒寫、之後還會寫（新聞線每輪補往前 NEWS_LOOKBACK_DAYS 天內沒寫成的）；
    none＝更早的日子，之後不會再寫（AI 摘要開始以前，或當時資料一直沒到齊）。"""
    if card.get("ai_summary"):
        return None
    if card.get("ai_summary_failed_version") == PROMPT_VERSION:
        return "failed"
    return "pending" if (date_utils.today() - day).days <= NEWS_LOOKBACK_DAYS else "none"


def missing_stock(conn: sqlalchemy.Connection, stock_id: str, day: datetime.date) -> dict:
    """個股頁找不到這一天的卡片：message 用文字說清楚為什麼——這裡只追蹤近 rules.WATCH_WINDOW_DAYS 個交易日被列注意過的上市公司，
    這檔最近沒有被列注意；last_date：以前在追蹤名單上的最後一天（沒有為 None），網頁做成「看那天的資料」連結，點了才看。"""
    found = queries.last_tracked(conn, stock_id, day)
    who = f"{found['stock_name']} {stock_id}" if found["stock_name"] else stock_id
    window = rules.WATCH_WINDOW_DAYS
    rule = f"這裡只追蹤最近 {window} 個交易日內被列為注意股的上市公司"
    last = found["last_date"]
    if last:
        message = (f"{who} 最近 {window} 個交易日沒有被列為注意股，所以 {day:%m/%d} 沒有它的資料"
                   f"（{rule}；它最後一次在追蹤名單上是 {last:%m/%d}）。")
    else:   # 只說資料裡看得到的：可能不是上市公司（ETF、權證），或被列注意是在資料開始以前
        message = (f"{who} 在 {day:%m/%d} 以前都不在追蹤名單上，所以沒有它的資料"
                   f"（{rule}；ETF、權證這類不是上市公司的不追蹤）。")
    return {"message": message, "last_date": last.isoformat() if last else None}


@router.get("/stocks/{stock_id}", tags=[TAG_STOCK])
def get_stock(stock_id: str, date: str | None = fastapi.Query(None, description=DATE_HELP)) -> dict:
    """個股：卡片、四條路徑計入的日子、近 30 個營業日的注意紀錄、近 90 個營業日的收盤價（走勢圖）、處置紀錄、公開資訊（重大訊息）、
    卡片 AI 摘要（和第三句的出處）、近 30 個營業日的新聞（和公開資訊同一段）。"""
    with get_engine().connect() as conn:
        day = pick_day(conn, parse_date(date))
        card = queries.card(conn, stock_id, day)
        if card is None:
            raise fastapi.HTTPException(status_code=404, detail=missing_stock(conn, stock_id, day))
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
            "price_halts": queries.halted_days(conn, stock_id, price_start, day),   # 停止買賣的日子（沒有收盤價，說明寫「停止買賣」）
            "price_notices": [{"trade_date": n["trade_date"], "clauses": n["clauses"]} for n in notices],
            "price_punishments": [{"period_start": p["period_start"], "period_end": p["period_end"]} for p in punishments],
            "announcements": queries.announcements(conn, stock_id, start, day),
            "ai_summary": ({"summary": card["ai_summary"], "summarized_at": card.get("ai_summary_at"),
                            "reused": bool(card.get("ai_summary_reused")),
                            "sources": queries.news_by_ids(conn, card["ai_summary_news_ids"] or [])}
                           if card.get("ai_summary") else None),
            "ai_summary_missing": summary_missing(card, day),
            "news": queries.stock_news(conn, stock_id, start, day),   # 含當天；資料庫裡有幾天就列幾天（被關注的日子才抓新聞）
        }


@router.get("/stats", tags=[TAG_STOCK])
def get_stats(date: str | None = fastapi.Query(None, description=DATE_HELP)) -> dict:
    """統計頁：之後 5 個交易日（未來出關日程）、這天收盤後的預測（明天誰會被列注意、聽牌的誰會觸發處置）和準確率，
    和歷史統計（STATS_START 新制施行以來）：
    每一段聽牌（有沒有被處置、聽牌之後的股價和加權指數）、每週新增處置、概況、每次處置期間和出關後的股價、
    每檔被處置幾次（含產業別）、各產業被處置幾次（方塊圖用，全部的股票和產業）。
    都只算上市公司、只看這一天（含）以前；起日不早於規則引擎有完整 30 個營業日資料的那天（在那之前「差幾次」不準）。"""
    with get_engine().connect() as conn:
        day = pick_day(conn, parse_date(date))
        start = max(STATS_START, queries.first_full_history_day(conn) or STATS_START)
        return {
            "trade_date": day,
            "next_trading_days": queries.next_trading_days(conn, day),
            # 預測：這天收盤後預測下一個交易日（機率 ≥ 門檻的），和近 ACCURACY_DAYS 個交易日預測的準確率
            "predict_threshold": rules.PREDICT_THRESHOLD,
            "predictions": queries.notice_predictions(conn, day, rules.PREDICT_THRESHOLD),
            "prediction_accuracy": queries.prediction_accuracy(
                conn, (queries.trading_days(conn, day, ACCURACY_DAYS + 1) or [day])[0], day, rules.PREDICT_THRESHOLD),
            "history_start": start,
            "new_punish": queries.new_punish(conn, start, day),
            "after_days": queries.AFTER_DAYS,
            "episodes": queries.episodes(conn, start, day),
            "totals": queries.state_totals(conn, start, day),
            "punish_returns": queries.punish_returns(conn, start, day),
            "top_punished": queries.top_punished(conn, start, day),
            "industries": queries.punish_by_industry(conn, start, day),
        }
