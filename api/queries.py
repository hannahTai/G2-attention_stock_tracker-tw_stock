"""讀資料庫：只讀 app_* 表和 VIEW（docs/tables.md 的「VIEW（給網頁讀）」）。

用 conn.execute(...).mappings() 直接拿到一列一個 dict 交給 FastAPI，不經過 DataFrame：
API 只是把資料原樣轉成 JSON，不需要 pandas；少了 DataFrame，也就沒有 pd.NA、NaN、numpy 數字要換回來。
一律用參數化查詢（:day、:stock_id），不把網址上的值拼進 SQL。
每個函式收 conn：呼叫的人用 `with get_engine().connect() as conn:` 開一次連線，一個請求的查詢共用。
參數順序都一樣：conn → stock_id（有的話）→ 日期；要幾筆一律叫 count。SELECT 一律列出網頁要用的欄位，不寫 *。
"""
import datetime
import decimal

import sqlalchemy

from common import date_utils
from common.rules import WATCH_WINDOW_DAYS


def plain(value):
    """資料庫讀出來的值，換成 JSON 好用的樣子。NULL 本來就是 None；DATE、TIMESTAMP、TIME 是 Python 的
    date、datetime、time，FastAPI 會轉成 '2026-11-20'、'15:26:49'，不用換。只有一種要換：

    - NUMERIC（收盤價）讀出來是 Decimal，轉成 JSON 會變成字串 '101.5000' → 數字

    >>> plain(decimal.Decimal("101.5000")), plain(None), plain(3)
    (101.5, None, 3)
    >>> plain(datetime.date(2026, 11, 20))
    datetime.date(2026, 11, 20)
    """
    if isinstance(value, decimal.Decimal):
        return float(value)
    return value


# app_card 給網頁的欄位：app_progress 的欄位（不含 process_date、loaded_at）＋ VIEW 加上的名稱、收盤價、款次、處置中那次、卡片 AI 摘要
CARD_COLUMNS = """
    trade_date, stock_id, count_start, streak3, streak5, in10, in30,
    streak3_left, streak5_left, in10_left, in30_left, steps_left, closest_path, punished_by, has_full_history,
    period_start, period_end, resume_date,
    next_listed_date, next_punish_round, next_period_start, next_period_end, next_resume_date,
    stock_name, is_listed_today, is_company, close_price, price_change, change_pct, reason_text, clauses, is_counted_today,
    measure_type, trigger_condition, match_interval_minutes, announcement_count,
    ai_summary, ai_summary_news_ids, ai_summary_at, ai_summary_reused, ai_summary_failed_version
"""


def _records(conn: sqlalchemy.Connection, sql: str, **params) -> list[dict]:
    """執行 SQL，一列一個 dict（欄位名稱 → 值），每個值都換成 JSON 好用的樣子。"""
    rows = conn.execute(sqlalchemy.text(sql), params).mappings()
    return [{key: plain(value) for key, value in row.items()} for row in rows]


def _dates(conn: sqlalchemy.Connection, sql: str, **params) -> list[datetime.date]:
    """只查一欄日期時，回傳那一欄（API 要拿來比大小、當查詢參數）；NULL 略過（例如表是空的時 MAX() 是 NULL）。"""
    return [value for value in conn.execute(sqlalchemy.text(sql), params).scalars() if value is not None]


def latest_trade_date(conn: sqlalchemy.Connection, on_or_before: datetime.date | None = None) -> datetime.date | None:
    """規則引擎算到的最後一個交易日；給了日期就找那天（含）以前最近的一天。都沒有為 None。"""
    if on_or_before is None:
        days = _dates(conn, "SELECT MAX(trade_date) FROM app_progress")
    else:
        days = _dates(conn, "SELECT MAX(trade_date) FROM app_progress WHERE trade_date <= :day", day=on_or_before)
    return days[0] if days else None


def recent_trade_dates(conn: sqlalchemy.Connection, count: int = 30) -> list[datetime.date]:
    """最近 count 個有算的交易日（新的在前），給日期選單用。"""
    sql = "SELECT DISTINCT trade_date FROM app_progress ORDER BY trade_date DESC LIMIT :count"
    return _dates(conn, sql, count=count)


# 監控名單、個股頁多給的日期（冷卻中的股票用）：這天（含）以前最後一次被列注意（任何款，和 stage_watched_stock 的範圍一樣）
LAST_LISTED_COLUMN = """
    (SELECT MAX(c.trade_date) FROM stage_notice_clause c
      WHERE c.stock_id = app_card.stock_id AND c.trade_date <= app_card.trade_date) AS last_listed_date
"""


def add_leave_watch_dates(conn: sqlalchemy.Connection, day: datetime.date, rows: list[dict]) -> list[dict]:
    """每列加 leave_watch_date：最後一次被列之後第 WATCH_WINDOW_DAYS 個交易日，那天起近 30 個交易日都沒被列，移出名單。
    以後的交易日照 next_trading_days 推算（週一～五扣掉休市日）。"""
    calendar = trading_days(conn, day, WATCH_WINDOW_DAYS + 1) + next_trading_days(conn, day, WATCH_WINDOW_DAYS)
    for row in rows:
        last = row.get("last_listed_date")
        i = calendar.index(last) + WATCH_WINDOW_DAYS if last in calendar else None
        row["leave_watch_date"] = calendar[i] if i is not None and i < len(calendar) else None
    return rows


def cards(conn: sqlalchemy.Connection, day: datetime.date) -> list[dict]:
    """監控名單：這一天每檔上市公司一列（不放權證、ETF）。"""
    sql = f"SELECT {CARD_COLUMNS}, {LAST_LISTED_COLUMN} FROM app_card WHERE trade_date = :day AND is_company"
    return add_leave_watch_dates(conn, day, _records(conn, sql, day=day))


def card(conn: sqlalchemy.Connection, stock_id: str, day: datetime.date) -> dict | None:
    """個股卡片上半部；這一天沒有這檔（或不是上市公司，例如權證）為 None。"""
    sql = f"SELECT {CARD_COLUMNS}, {LAST_LISTED_COLUMN} FROM app_card WHERE stock_id = :stock_id AND trade_date = :day AND is_company"
    rows = add_leave_watch_dates(conn, day, _records(conn, sql, stock_id=stock_id, day=day))
    return rows[0] if rows else None


def last_tracked(conn: sqlalchemy.Connection, stock_id: str, day: datetime.date) -> dict:
    """這一天沒有卡片的股票：stock_name 名稱（上市公司清單上的簡稱，沒有就 None）、
    last_date day 以前最後一次在監控名單上（被關注）是哪天（從來沒有就 None）。個股頁找不到時寫清楚原因用。"""
    sql = """
        SELECT (SELECT short_name FROM app_company WHERE company_id = :stock_id) AS stock_name,
               (SELECT MAX(trade_date) FROM app_card WHERE stock_id = :stock_id AND trade_date <= :day AND is_company) AS last_date
    """
    return _records(conn, sql, stock_id=stock_id, day=day)[0]


def counted_dates(conn: sqlalchemy.Connection, stock_id: str, day: datetime.date) -> dict[str, list[datetime.date]]:
    """四條路徑各計入了哪幾天：{'streak3': [日期, ...], ...}。"""
    sql = """
        SELECT path, counted_date FROM app_progress_date
        WHERE stock_id = :stock_id AND trade_date = :day
        ORDER BY counted_date
    """
    result: dict[str, list[datetime.date]] = {}
    for row in _records(conn, sql, stock_id=stock_id, day=day):
        result.setdefault(row["path"], []).append(row["counted_date"])
    return result


def trading_days(conn: sqlalchemy.Connection, day: datetime.date, count: int = 30) -> list[datetime.date]:
    """day（含）往前 count 個交易日，舊的在前。"""
    sql = "SELECT trade_date FROM app_trading_day WHERE trade_date <= :day ORDER BY trade_date DESC LIMIT :count"
    return sorted(_dates(conn, sql, day=day, count=count))


def notice_history(conn: sqlalchemy.Connection, stock_id: str, start: datetime.date,
                   end: datetime.date) -> list[dict]:
    """期間內被列注意的日子：每天一列（trade_date、clauses 例如 '1,2'、is_counted、reason_text 原因全文），舊的在前。"""
    sql = """
        SELECT trade_date, clauses, is_counted, reason_text FROM app_notice_history
        WHERE stock_id = :stock_id AND trade_date BETWEEN :start AND :end
        ORDER BY trade_date
    """
    return _records(conn, sql, stock_id=stock_id, start=start, end=end)


def price_history(conn: sqlalchemy.Connection, stock_id: str, start: datetime.date,
                  end: datetime.date) -> list[dict]:
    """期間內每天的收盤價、漲跌（個股頁的走勢圖），舊的在前；那天沒成交的沒有那一列。"""
    sql = """
        SELECT trade_date, close_price, price_change FROM app_stock_price
        WHERE stock_id = :stock_id AND trade_date BETWEEN :start AND :end
        ORDER BY trade_date
    """
    return _records(conn, sql, stock_id=stock_id, start=start, end=end)


def halted_days(conn: sqlalchemy.Connection, stock_id: str, start: datetime.date, end: datetime.date) -> list[datetime.date]:
    """期間內這檔停止買賣的日子（例如減資換發新股）：那天的收盤行情整理好了，
    但這檔不在收盤行情裡（有成交的 app_stock_price、沒成交的 app_stock_untraded 都沒有），而且那天以前有過收盤價
    （還沒上市的日子不算）。舊的在前。
    「整理好了」要兩張都有那天：app_stock_untraded 是後來才加的，沒有那天的（還沒回補）分不出是沒成交還是停止買賣，不算。
    （每天都有幾檔沒成交：05/04～12/18 每天至少 5 檔，所以有整理的日子 app_stock_untraded 一定有列）"""
    sql = """
        SELECT d.trade_date FROM (
            SELECT DISTINCT trade_date FROM app_stock_untraded WHERE trade_date BETWEEN :start AND :end
        ) d
        WHERE EXISTS (SELECT 1 FROM app_stock_price a WHERE a.trade_date = d.trade_date)   -- 一天一次主鍵查詢，不掃整段的收盤
          AND NOT EXISTS (SELECT 1 FROM app_stock_price p WHERE p.stock_id = :stock_id AND p.trade_date = d.trade_date)
          AND NOT EXISTS (SELECT 1 FROM app_stock_untraded u WHERE u.stock_id = :stock_id AND u.trade_date = d.trade_date)
          AND EXISTS (SELECT 1 FROM app_stock_price b WHERE b.stock_id = :stock_id AND b.trade_date < d.trade_date)
        ORDER BY d.trade_date
    """
    return [row["trade_date"] for row in _records(conn, sql, stock_id=stock_id, start=start, end=end)]


def punish_history(conn: sqlalchemy.Connection, stock_id: str, start: datetime.date,
                   end: datetime.date) -> list[dict]:
    """期間內公布、或處置期間和期間重疊的處置公告（新的在前）。"""
    sql = """
        SELECT announce_date, stock_id, stock_name, trigger_condition, period_start, period_end,
               measure_type, match_interval_minutes, content
        FROM app_punish_history
        WHERE stock_id = :stock_id AND announce_date <= :end AND period_end >= :start
        ORDER BY announce_date DESC
    """
    return _records(conn, sql, stock_id=stock_id, start=start, end=end)


def announcements(conn: sqlalchemy.Connection, stock_id: str, start: datetime.date,
                  end: datetime.date) -> list[dict]:
    """期間內的公司重大訊息（舊的在前）。"""
    sql = """
        SELECT stock_id, announce_date, announce_time, company_name, subject, is_during_session,
               is_correction, is_explanation, category, has_news, is_negative, ai_summary,
               announce_clause, clause_name, fact_date, content
        FROM app_announcement
        WHERE stock_id = :stock_id AND announce_date BETWEEN :start AND :end
        ORDER BY announce_date, announce_time
    """
    return _records(conn, sql, stock_id=stock_id, start=start, end=end)


# 新聞列表不放的：標題有這些字的是論壇貼文，不是新聞
HIDDEN_NEWS_TITLE_WORDS = ("股市爆料同學會",)


def stock_news(conn: sqlalchemy.Connection, stock_id: str, start: datetime.date, end: datetime.date) -> list[dict]:
    """期間內這檔的新聞（新的在前）：標題、連結、媒體、日期。同一件事（story_id 一樣）只列最早的那則，
    also_reported_by 是其他報這件事的媒體。論壇貼文（HIDDEN_NEWS_TITLE_WORDS）不列。"""
    sql = """
        WITH news AS (
            SELECT news_id, news_date, news_time, publisher, title, link, story_id
            FROM app_stock_news
            WHERE stock_id = :stock_id AND news_date BETWEEN :start AND :end
              AND NOT title LIKE ANY(:hidden)
        ), firsts AS (
            SELECT DISTINCT ON (story_id) *
            FROM news
            ORDER BY story_id, news_time, news_id
        )
        SELECT f.news_id, f.news_date, f.news_time, f.publisher, f.title, f.link,
               ARRAY(SELECT DISTINCT o.publisher FROM news o
                     WHERE o.story_id = f.story_id AND o.publisher <> f.publisher ORDER BY o.publisher) AS also_reported_by
        FROM firsts f
        ORDER BY f.news_time DESC
    """
    return _records(conn, sql, stock_id=stock_id, start=start, end=end, hidden=[f"%{w}%" for w in HIDDEN_NEWS_TITLE_WORDS])


def news_by_ids(conn: sqlalchemy.Connection, news_ids: list[str]) -> list[dict]:
    """這幾則新聞的標題、連結、媒體、日期（照給的順序）；卡片 AI 摘要第三句的出處用。"""
    if not news_ids:
        return []
    rows = _records(conn, "SELECT DISTINCT ON (news_id) news_id, news_date, publisher, title, link "
                          "FROM app_stock_news WHERE news_id = ANY(:ids) ORDER BY news_id", ids=news_ids)
    by_id = {row["news_id"]: row for row in rows}
    return [by_id[news_id] for news_id in news_ids if news_id in by_id]


# ---------- 統計頁 ----------
# 都只算上市公司（JOIN app_company，和 app_card.is_company 同一個判斷），只看 day（含）以前的資料

def next_trading_days(conn: sqlalchemy.Connection, day: datetime.date, count: int = 5) -> list[datetime.date]:
    """day 之後的 count 個交易日。交易日曆已知的日子照實際（app_calendar，含已知沒交易的颱風假）；
    還沒發生的推算：週一～五、扣掉休市日，加上週末補行交易的（app_holiday 的 is_trading），
    和規則引擎、預測用同一個函式（date_utils.next_trading_days）。颱風這種臨時休市要等實際資料才知道。"""
    calendar = dict(conn.execute(sqlalchemy.text("SELECT trade_date, is_trading FROM app_calendar WHERE trade_date > :day"),
                                 {"day": day}).fetchall())
    holidays = conn.execute(sqlalchemy.text("SELECT holiday_date, is_trading FROM app_holiday WHERE holiday_date > :day"),
                            {"day": day}).fetchall()
    closed = {d for d, trading in holidays if not trading}
    return date_utils.next_trading_days(day, calendar, closed, count, {d for d, trading in holidays if trading})


def first_full_history_day(conn: sqlalchemy.Connection) -> datetime.date | None:
    """規則引擎第一個有完整 30 個營業日資料的交易日（has_full_history）；在那之前「差幾次」不準，每日檔數從這天畫起。"""
    days = _dates(conn, "SELECT MIN(trade_date) FROM app_progress WHERE has_full_history")
    return days[0] if days else None




def new_punish(conn: sqlalchemy.Connection, start: datetime.date, day: datetime.date) -> list[dict]:
    """每週新增處置幾次：start 以後開始、day（含）以前公布的處置，依處置開始日那週分組（period_start＝那週的星期一）。
    最後一週可能含已公布、還沒開始的。沒有處置的週沒有列。"""
    sql = """
        SELECT date_trunc('week', ph.period_start)::date AS period_start,
               COUNT(DISTINCT (ph.stock_id, ph.period_start, ph.period_end)) AS count   -- 同一次公告兩次只算一次
        FROM app_punish_history ph
        JOIN app_company c ON c.company_id = ph.stock_id
        WHERE ph.period_start >= :start AND ph.announce_date <= :day
        GROUP BY 1
        ORDER BY 1
    """
    return _records(conn, sql, start=start, day=day)


AFTER_DAYS = 10   # 聽牌之後看幾個交易日的漲跌（公布後 5 個交易日的處置＋結束後幾天）


def episodes(conn: sqlalchemy.Connection, start: datetime.date, day: datetime.date) -> list[dict]:
    """每一段聽牌（一段一列），統計頁「聽牌之後會不會被處置」「聽牌之後股價怎麼走」用：
    同一檔連續幾個交易日都聽牌（差 1 次）是同一段。
    交易日用規則引擎算過的日子（app_progress 的 trade_date，到 day 為止）來數：市場成交（app_trading_day）可能還沒抓到最新幾天。
    punished：這一段裡、或結束後的下一個交易日公布處置。還不知道下一個交易日（最後一天是 day）、也還沒被處置的還不知道結果，不列。
    期間開始前就在聽牌的，從期間第一天算起。
    聽牌第一天的收盤（first_close，那天沒成交用之前最後一個收盤）和之後第 AFTER_DAYS 個交易日的收盤（close10，
    那天沒成交用之前最後一個；還沒到 day 的為 NULL），first_taiex、taiex10：同兩天的加權指數。收盤價、指數都沒有還原除權息。"""
    sql = """
        WITH td AS (
            SELECT trade_date, ROW_NUMBER() OVER (ORDER BY trade_date) AS rn
            FROM (SELECT DISTINCT trade_date FROM app_progress WHERE trade_date BETWEEN :start AND :day) d   -- 只要期間內的相對順序
        ), one AS (
            SELECT p.stock_id, p.trade_date, td.rn,
                   td.rn - ROW_NUMBER() OVER (PARTITION BY p.stock_id ORDER BY p.trade_date) AS grp
            FROM app_progress p
            JOIN app_company c ON c.company_id = p.stock_id
            JOIN td ON td.trade_date = p.trade_date
            WHERE p.steps_left = 1 AND p.trade_date BETWEEN :start AND :day
        ), streak AS (
            SELECT stock_id, MIN(trade_date) AS first_day, MAX(trade_date) AS last_day, MAX(rn) AS last_rn
            FROM one GROUP BY stock_id, grp
        ), judged AS (
            SELECT s.stock_id, s.first_day, nd.next_day, EXISTS (
                SELECT 1 FROM app_punish_history ph
                WHERE ph.stock_id = s.stock_id AND ph.announce_date BETWEEN s.first_day AND COALESCE(nd.next_day, s.last_day)
            ) AS punished
            FROM streak s
            LEFT JOIN LATERAL (SELECT td.trade_date AS next_day FROM td WHERE td.rn = s.last_rn + 1) nd ON TRUE
        )
        SELECT j.stock_id, j.first_day, j.punished,
               b.close_price AS first_close, bt.taiex_index AS first_taiex,
               e.trade_date AS day10, e.close_price AS close10, et.taiex_index AS taiex10
        FROM judged j
        LEFT JOIN LATERAL (
            SELECT s.trade_date, s.close_price FROM app_stock_price s
            WHERE s.stock_id = j.stock_id AND s.trade_date <= j.first_day AND s.close_price IS NOT NULL
            ORDER BY s.trade_date DESC LIMIT 1
        ) b ON TRUE
        LEFT JOIN LATERAL (   -- 之後第 AFTER_DAYS 個交易日；還沒到 day 的不算
            SELECT d.trade_date FROM app_trading_day d
            WHERE d.trade_date > j.first_day ORDER BY d.trade_date OFFSET :offset LIMIT 1
        ) d10 ON d10.trade_date <= :day
        LEFT JOIN LATERAL (
            SELECT s.trade_date, s.close_price FROM app_stock_price s
            WHERE s.stock_id = j.stock_id AND s.trade_date > j.first_day AND s.trade_date <= d10.trade_date
              AND s.close_price IS NOT NULL
            ORDER BY s.trade_date DESC LIMIT 1
        ) e ON TRUE
        LEFT JOIN app_trading_day bt ON bt.trade_date = b.trade_date
        LEFT JOIN app_trading_day et ON et.trade_date = e.trade_date
        WHERE j.punished OR j.next_day IS NOT NULL
        ORDER BY j.first_day, j.stock_id
    """
    return _records(conn, sql, start=start, day=day, offset=AFTER_DAYS - 1)


def punish_returns(conn: sqlalchemy.Connection, start: datetime.date, day: datetime.date) -> list[dict]:
    """start 以後開始、day（含）以前已經出關的處置，每次一列：
    before_date／before_close 處置前最後一個有成交的交易日和收盤、end_date／end_close 處置期間最後一個有成交的收盤、
    after5_date 出關後第 5 個交易日、after5_close 那天的收盤（還沒到、那天沒成交、或這 5 天裡又開始下一次處置的為 NULL：
    下一次處置的漲跌不算進這一次的「出關後」）；next_within5：出關後 5 個交易日內又開始下一次處置（這種不算出關後的漲跌）。
    before_taiex、end_taiex、after5_taiex：同一天的加權指數（app_trading_day.taiex_index），和大盤比用；after5 為 NULL 時也是 NULL。
    同一次處置公告兩次的只算一次。漲跌＝end／before − 1、出關後 5 日＝after5／end − 1。收盤價、指數都沒有還原除權息。"""
    sql = """
        WITH ph AS (
            SELECT DISTINCT ph.stock_id, ph.period_start, ph.period_end
            FROM app_punish_history ph
            JOIN app_company c ON c.company_id = ph.stock_id
            WHERE ph.period_start >= :start AND ph.period_end <= :day
        )
        SELECT ph.stock_id, ph.period_start, ph.period_end,
               b.trade_date AS before_date, b.close_price AS before_close, bt.taiex_index AS before_taiex,
               e.trade_date AS end_date, e.close_price AS end_close, et.taiex_index AS end_taiex,
               a.d AS after5_date,
               CASE WHEN NOT nx.within5 THEN s5.close_price END AS after5_close,
               CASE WHEN NOT nx.within5 AND s5.close_price IS NOT NULL THEN at.taiex_index END AS after5_taiex,
               nx.within5 AS next_within5
        FROM ph
        LEFT JOIN LATERAL (
            SELECT s.trade_date, s.close_price FROM app_stock_price s
            WHERE s.stock_id = ph.stock_id AND s.trade_date < ph.period_start AND s.close_price IS NOT NULL
            ORDER BY s.trade_date DESC LIMIT 1
        ) b ON TRUE
        LEFT JOIN LATERAL (
            SELECT s.trade_date, s.close_price FROM app_stock_price s
            WHERE s.stock_id = ph.stock_id AND s.trade_date BETWEEN ph.period_start AND ph.period_end AND s.close_price IS NOT NULL
            ORDER BY s.trade_date DESC LIMIT 1
        ) e ON TRUE
        LEFT JOIN LATERAL (   -- 出關後第 5 個交易日；還沒到 day 的不算
            SELECT d.trade_date AS d FROM app_trading_day d
            WHERE d.trade_date > ph.period_end ORDER BY d.trade_date OFFSET 4 LIMIT 1
        ) a ON a.d <= :day
        CROSS JOIN LATERAL (  -- 這 5 個交易日裡又開始下一次處置（第 5 天還不知道的不算）
            SELECT a.d IS NOT NULL AND EXISTS (
                SELECT 1 FROM app_punish_history nx
                WHERE nx.stock_id = ph.stock_id AND nx.period_start > ph.period_end AND nx.period_start <= a.d
            ) AS within5
        ) nx
        LEFT JOIN app_stock_price s5 ON s5.stock_id = ph.stock_id AND s5.trade_date = a.d
        LEFT JOIN app_trading_day bt ON bt.trade_date = b.trade_date
        LEFT JOIN app_trading_day et ON et.trade_date = e.trade_date
        LEFT JOIN app_trading_day at ON at.trade_date = a.d
        ORDER BY ph.period_start, ph.stock_id
    """
    return _records(conn, sql, start=start, day=day)


def state_totals(conn: sqlalchemy.Connection, start: datetime.date, day: datetime.date) -> dict:
    """start～day 期間內的概況（只算上市公司，一檔只算一次）：
    listed_stocks 幾檔被列注意過、daily_listed 平均每個交易日幾檔被列注意（交易日用規則引擎算過的日子）、
    listed_punished 被列注意過的裡面幾檔之後（到 day 為止）被處置、
    punished_stocks 幾檔被處置過、punishments 共幾次處置（公布日在期間內；同一次公告兩次只算一次）、
    second_punishments 其中幾次是第二次處置（measure_type＝第二次處置；人工管制撮合不算）。"""
    row = conn.execute(sqlalchemy.text("""
        WITH listed AS (
            SELECT n.stock_id, MIN(n.trade_date) AS first_day, COUNT(*) AS days
            FROM app_notice_history n
            JOIN app_company c ON c.company_id = n.stock_id
            WHERE n.trade_date BETWEEN :start AND :day
            GROUP BY n.stock_id
        ), ph AS (
            SELECT DISTINCT ph.stock_id, ph.period_start, ph.period_end, ph.measure_type, ph.announce_date
            FROM app_punish_history ph
            JOIN app_company c ON c.company_id = ph.stock_id
            WHERE ph.announce_date BETWEEN :start AND :day
        )
        SELECT
            (SELECT COUNT(*) FROM listed) AS listed_stocks,
            (SELECT COALESCE(SUM(days), 0) FROM listed)::float
                / NULLIF((SELECT COUNT(DISTINCT trade_date) FROM app_progress WHERE trade_date BETWEEN :start AND :day), 0)
                AS daily_listed,
            (SELECT COUNT(*) FROM listed l WHERE EXISTS (
                SELECT 1 FROM ph WHERE ph.stock_id = l.stock_id AND ph.announce_date >= l.first_day)) AS listed_punished,
            (SELECT COUNT(DISTINCT stock_id) FROM ph) AS punished_stocks,
            (SELECT COUNT(DISTINCT (stock_id, period_start, period_end)) FROM ph) AS punishments,
            (SELECT COUNT(DISTINCT (stock_id, period_start, period_end)) FROM ph WHERE measure_type = '第二次處置')
                AS second_punishments
    """), {"start": start, "day": day}).mappings().one()
    return {k: (v if k == "daily_listed" else int(v)) for k, v in row.items()}


def top_punished(conn: sqlalchemy.Connection, start: datetime.date, day: datetime.date) -> list[dict]:
    """start～day 公布的處置，每檔被處置幾次（同一次公告兩次只算一次）：stock_id、stock_name、
    industry_code 產業別、count 幾次、last_start、last_end 最近一次的處置期間。次數一樣的，最近一次比較晚的在前。"""
    sql = """
        SELECT ph.stock_id, MAX(c.short_name) AS stock_name, MAX(c.industry_code) AS industry_code,
               COUNT(DISTINCT (ph.period_start, ph.period_end)) AS count,
               MAX(ph.period_start) AS last_start, MAX(ph.period_end) AS last_end
        FROM app_punish_history ph
        JOIN app_company c ON c.company_id = ph.stock_id
        WHERE ph.announce_date BETWEEN :start AND :day
        GROUP BY ph.stock_id
        ORDER BY count DESC, last_start DESC, ph.stock_id
    """
    return _records(conn, sql, start=start, day=day)


def punish_by_industry(conn: sqlalchemy.Connection, start: datetime.date, day: datetime.date) -> list[dict]:
    """start～day 公布的處置，依產業（app_company.industry_code）分：punishments 幾次（同一次公告兩次只算一次）、
    stocks 幾檔，companies 這個產業現在有幾家上市公司。次數多的在前。"""
    sql = """
        WITH ph AS (
            SELECT DISTINCT ph.stock_id, ph.period_start, ph.period_end
            FROM app_punish_history ph
            WHERE ph.announce_date BETWEEN :start AND :day
        ), listed AS (   -- 各產業現在有幾家上市公司
            SELECT industry_code, COUNT(*) FILTER (WHERE is_listed_now) AS companies
            FROM app_company GROUP BY industry_code
        )
        SELECT c.industry_code, COUNT(*) AS punishments, COUNT(DISTINCT ph.stock_id) AS stocks, MAX(l.companies) AS companies
        FROM ph
        JOIN app_company c ON c.company_id = ph.stock_id
        JOIN listed l ON l.industry_code = c.industry_code
        GROUP BY c.industry_code
        ORDER BY punishments DESC, c.industry_code
    """
    return _records(conn, sql, start=start, day=day)


# ---------- 預測（統計頁「未來幾日」）----------
def notice_predictions(conn: sqlalchemy.Connection, day: datetime.date, threshold: float) -> dict:
    """day 收盤後做的預測（predict/ 寫的 app_notice_prediction）：
    target_date 預測哪一天（那天沒有預測為 None）；
    notice：明天被列注意的機率 ≥ threshold 的上市公司，機率高的在前（聽牌股取 p_notice、p_punish 大的：
    觸發處置一定要先被列，p_punish 再校正過，p_notice 沒有）；
    punish：聽牌的明天觸發處置的機率（p_punish，app_prediction_result 依差的那一路選第 1 款或第 1～8 款）≥ threshold 的，機率高的在前。
    每列有名稱、機率、網頁點開看的三個數字（ret6、volume_ratio60、notices10），和答案 hit、punish_hit（還不知道是 None）。"""
    target = _dates(conn, "SELECT MAX(target_date) FROM app_notice_prediction WHERE trade_date = :day", day=day)
    if not target:
        return {"target_date": None, "notice": [], "punish": []}
    sql = """
        SELECT r.stock_id, COALESCE(c.short_name, r.stock_id) AS stock_name,
               GREATEST(r.p_notice, r.p_punish) AS p_notice, r.p_punish,
               r.ret6, r.volume_ratio60, r.notices10, r.hit, r.punish_hit
        FROM app_prediction_result r
        LEFT JOIN app_company c ON c.company_id = r.stock_id
        WHERE r.trade_date = :day AND GREATEST(r.p_notice, r.p_punish) >= :threshold
        ORDER BY 3 DESC, r.stock_id
    """
    rows = _records(conn, sql, day=day, threshold=threshold)
    return {
        "target_date": target[0],
        "notice": [r for r in rows if r["p_notice"] >= threshold],
        "punish": sorted((r for r in rows if (r["p_punish"] or 0) >= threshold), key=lambda r: (-r["p_punish"], r["stock_id"])),
    }


def prediction_accuracy(conn: sqlalchemy.Connection, start: datetime.date, day: datetime.date, threshold: float) -> dict:
    """start～day 做的預測裡已經知道答案的：days 幾天、flagged 機率 ≥ threshold 幾檔、hits 其中真的被列幾檔；
    基準：listed 當天被列的有幾檔、listed_hits 其中下一個交易日又被列幾檔（「昨天被列的再猜一次」）；
    punish_flagged 聽牌的觸發處置機率 ≥ threshold 幾檔、punish_hits 其中真的觸發幾檔。
    被列注意的機率和清單一樣，聽牌股取 p_notice、p_punish 大的。
    包含上線前回算的（backfilled）：都只用那天以前的資料訓練。"""
    sql = """
        SELECT COUNT(DISTINCT r.trade_date) AS days,
               COUNT(*) FILTER (WHERE GREATEST(r.p_notice, r.p_punish) >= :threshold) AS flagged,
               COUNT(*) FILTER (WHERE GREATEST(r.p_notice, r.p_punish) >= :threshold AND r.hit) AS hits,
               COUNT(n.stock_id) AS listed,
               COUNT(n.stock_id) FILTER (WHERE r.hit) AS listed_hits,
               COUNT(*) FILTER (WHERE r.p_punish >= :threshold AND r.punish_hit IS NOT NULL) AS punish_flagged,
               COUNT(*) FILTER (WHERE r.p_punish >= :threshold AND r.punish_hit) AS punish_hits
        FROM app_prediction_result r
        LEFT JOIN app_notice_history n ON n.trade_date = r.trade_date AND n.stock_id = r.stock_id
        WHERE r.trade_date BETWEEN :start AND :day AND r.hit IS NOT NULL
    """
    return _records(conn, sql, start=start, day=day, threshold=threshold)[0]

