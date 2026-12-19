"""api/ 和 dashboard/ 測試共用的假資料：app_card 的列、個股頁的 API 回應。

每張假卡片代表一種狀態，寫在 CARDS 旁邊。
"""
import datetime

DAY = datetime.date(2026, 11, 20)


def make_card(stock_id: str, name: str, **overrides) -> dict:
    """app_card 的一列；沒給的欄位用「今天被列注意、差 2 次」的預設值。"""
    row = {
        "trade_date": DAY, "stock_id": stock_id, "stock_name": name, "count_start": datetime.date(2026, 10, 1),
        "streak3": 1, "streak5": 3, "in10": 3, "in30": 3,
        "streak3_left": 2, "streak5_left": 2, "in10_left": 3, "in30_left": 9,
        "steps_left": 2, "closest_path": "streak5", "punished_by": None, "has_full_history": 1,
        "period_start": None, "period_end": None, "resume_date": None,
        "next_listed_date": None, "next_punish_round": None, "next_period_start": None,
        "next_period_end": None, "next_resume_date": None,
        "is_listed_today": 1, "is_company": 1, "close_price": 31.5, "reason_text": "最近六個營業日累積漲幅達 32%﹝第一款﹞。",
        "clauses": "1", "is_counted_today": 1,
        "measure_type": None, "trigger_condition": None, "match_interval_minutes": None, "announcement_count": 1,
    }
    row.update(overrides)
    return row


NEXT = {"next_listed_date": datetime.date(2026, 11, 23), "next_punish_round": 2,
        "next_period_start": datetime.date(2026, 11, 24), "next_period_end": datetime.date(2026, 11, 30),
        "next_resume_date": datetime.date(2026, 12, 1)}

CARDS = [
    make_card("1111", "甲公司"),                                                     # 差 2 次
    make_card("2222", "乙公司", steps_left=1, streak3=2, streak3_left=1, closest_path="streak3", **NEXT),   # 聽牌
    make_card("3333", "丙公司", is_listed_today=0, clauses=None, is_counted_today=0, steps_left=None,       # 處置中
              close_price=None, period_start=datetime.date(2026, 11, 16), period_end=datetime.date(2026, 11, 20),
              resume_date=datetime.date(2026, 11, 23), measure_type="第二次處置", match_interval_minutes=2),
    make_card("4444", "丁公司", steps_left=None, streak3=3, streak3_left=None, punished_by="streak3",       # 今日達標、已公布
              period_start=datetime.date(2026, 11, 23), period_end=datetime.date(2026, 11, 27),
              resume_date=datetime.date(2026, 11, 30), measure_type="第一次處置"),
    make_card("5555", "戊公司", is_listed_today=0, clauses=None, is_counted_today=0,                       # 沒東西可看
              streak3=0, streak5=0, in10=0, in30=0, steps_left=3, closest_path="streak3"),
]

TRADING_DAYS = [datetime.date(2026, 11, 18), datetime.date(2026, 11, 19), DAY]

ANNOUNCEMENTS = [
    {"announce_date": DAY, "announce_time": datetime.time(15, 26), "subject": "更正本公司營收公告 US$ 1,000",
     "is_correction": 1, "is_explanation": 0, "clause_name": "其他重大事項", "content": "說明全文"},
    {"announce_date": DAY, "announce_time": datetime.time(8, 30), "subject": "盤前公告",
     "is_correction": 0, "is_explanation": 0, "clause_name": None, "content": None},
]


NEXT_TRADING_DAYS = [datetime.date(2026, 11, 23), datetime.date(2026, 11, 24), datetime.date(2026, 11, 25),
                     datetime.date(2026, 11, 26), datetime.date(2026, 11, 27)]


def episode(punished: bool, close10: float | None = None) -> dict:
    """API /stats 的 episodes 一列（一段聽牌）：第一天收盤 100、加權指數 20000；close10 是之後第 10 個交易日的收盤
    （None＝還沒到），到了的那天指數 20200（同期大盤 +1%）。"""
    return {"stock_id": "9999", "first_day": datetime.date(2026, 10, 1), "punished": punished,
            "first_close": 100, "first_taiex": 20000,
            "day10": datetime.date(2026, 10, 15) if close10 is not None else None, "close10": close10,
            "taiex10": 20200 if close10 is not None else None}


def punish_return(before: float, end: float, after5: float | None = None, within5: bool = False) -> dict:
    """API /stats 的 punish_returns 一列：處置前一天收盤 before、最後一天 end、出關後第 5 個交易日 after5；
    加權指數 20000 → 20400（處置期間 +2%）→ 20196（出關後 −1%）。"""
    return {"stock_id": "9999", "period_start": datetime.date(2026, 10, 1), "period_end": datetime.date(2026, 10, 7),
            "before_close": before, "before_taiex": 20000, "end_close": end, "end_taiex": 20400,
            "after5_close": after5, "after5_taiex": 20196 if after5 is not None else None, "next_within5": within5}


def stats_response() -> dict:
    """API /stats 的回應（日期已換回 date）。和 CARDS 搭配：下一個交易日 11/23 丁公司開始處置、丙公司恢復正常交易。
    聽牌 10 次、4 次被處置。聽牌之後 10 個交易日：被處置的 −20%、−10%、−15%（一次還沒到），
    沒被處置的 +5%、−2%、+10%、0%、+2%（一次還沒到）。
    新增處置：8/10 那週 12 次、8/17 那週 6 次，到 11/16 那週共 15 週。
    處置期間：−10%、+20%、+5%；出關後：+10%、−5%（一次 5 天內又被處置）。"""
    return {
        "trade_date": DAY,
        "history_start": datetime.date(2026, 8, 10),
        "next_trading_days": list(NEXT_TRADING_DAYS),
        "new_punish": [{"period_start": datetime.date(2026, 8, 10), "count": 12},
                       {"period_start": datetime.date(2026, 8, 17), "count": 6}],
        "after_days": 10,
        "episodes": [
            episode(True, 80), episode(True, 90), episode(True, 85), episode(True),
            episode(False, 105), episode(False, 98), episode(False, 110), episode(False, 100), episode(False, 102),
            episode(False),
        ],
        "totals": {"listed_stocks": 40, "daily_listed": 12.5, "listed_punished": 10, "punished_stocks": 10,
                   "punishments": 18, "second_punishments": 3},
        "punish_returns": [punish_return(100, 90, 99), punish_return(50, 60, 57), punish_return(20, 21, None, True)],
        "top_punished": [
            {"stock_id": "6213", "stock_name": "聯茂", "industry_code": "28", "count": 3,
             "last_start": datetime.date(2026, 11, 10), "last_end": datetime.date(2026, 11, 16)},
            {"stock_id": "2466", "stock_name": "冠西電", "industry_code": "24", "count": 2,
             "last_start": datetime.date(2026, 10, 1), "last_end": datetime.date(2026, 10, 7)},
        ],
        "industries": [{"industry_code": "28", "punishments": 6, "stocks": 4, "companies": 104},
                       {"industry_code": "24", "punishments": 3, "stocks": 2, "companies": 96}],
        # 預測：11/23 甲公司可能被列注意（72%，聽牌，觸發處置 64%）、乙公司 55%；近 29 天機率 ≥ 50% 的 190 檔中 108 檔
        "predict_threshold": 0.5,
        "predictions": {"target_date": NEXT_TRADING_DAYS[0],
                        "notice": [prediction_row("1111", "甲公司", 0.72, 0.64), prediction_row("2222", "乙公司", 0.55, None)],
                        "punish": [prediction_row("1111", "甲公司", 0.72, 0.64)]},
        "prediction_accuracy": {"days": 29, "flagged": 190, "hits": 108, "listed": 600, "listed_hits": 241,
                                "punish_flagged": 9, "punish_hits": 6},
    }


def prediction_row(stock_id: str, name: str, p_notice: float, p_punish: float | None, hit: bool | None = None) -> dict:
    """API /stats 的 predictions 一列（p_punish：聽牌的才有）。"""
    return {"stock_id": stock_id, "stock_name": name, "p_notice": p_notice, "p_punish": p_punish,
            "ret6": 32.3, "volume_ratio60": 5.31, "notices10": 6, "hit": hit, "punish_hit": hit}


def card_of(stock_id: str) -> dict | None:
    return next((dict(c) for c in CARDS if c["stock_id"] == stock_id), None)


def stock_detail(card: dict) -> dict:
    """API /stocks/{stock_id} 的回應（日期、時間已換回 date、time，和 dashboard.client 給的一樣）。"""
    return {
        "trade_date": DAY,
        "card": card,
        "counted_dates": {"streak3": [datetime.date(2026, 11, 19), DAY]},
        "trading_days": list(TRADING_DAYS),
        "notice_history": [{"trade_date": DAY, "clauses": "1", "is_counted": 1}],
        "punish_history": [],
        "price_days": list(TRADING_DAYS),   # 走勢圖的日曆（這裡只有 30 天，和 trading_days 一樣）
        "price_notices": [{"trade_date": DAY, "clauses": "1"}],
        "price_punishments": [],
        "announcements": [dict(a) for a in ANNOUNCEMENTS],
    }
