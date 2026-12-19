"""task 層（預測）：一個任務做一天：讀 stage、app_progress → 算特徵 → 用那天以前的資料訓練 → 預測下一個交易日 → 寫 app。

  predict_notice(date_yyyymmdd)：股價線 analyze 之後的 predict 那一步（pipeline/steps.py），只做那一輪的最後一天

predict_notice 用 @app.task 註冊成 Celery 任務（見 common/worker.py），在 predict 佇列（celery-predict，一次做一個）。
walk-forward 回算過去：predict/backtest.py（同一套 features、model、寫入，只是 backfilled＝true）。
"""
import datetime

import pandas as pd
import sqlalchemy

from common import date_utils, repository
from common.date_utils import parse_yyyymmdd
from common.rules import PREDICT_THRESHOLD
from common.worker import Job, app
from predict import features, model

TABLE = "app_notice_prediction"


def target_day(day: datetime.date) -> datetime.date:
    """day 的下一個交易日（預測哪一天）：交易日曆上有的照實際（含颱風假），沒有的推算
    （date_utils.next_trading_days，和規則引擎、統計頁一樣）。"""
    with repository.get_engine().connect() as conn:
        calendar = dict(conn.execute(sqlalchemy.text(
            "SELECT trade_date, is_trading FROM tw_stock.stage_trading_day WHERE trade_date > :day"), {"day": day}).fetchall())
        holidays = conn.execute(sqlalchemy.text(
            "SELECT holiday_date, holiday_name FROM tw_stock.stage_holiday WHERE holiday_date > :day"), {"day": day}).fetchall()
    closed, open_days = date_utils.holiday_sets(holidays)
    return date_utils.next_trading_days(day, calendar, closed, 1, open_days)[0]


def prediction_rows(rows: pd.DataFrame, probs: pd.DataFrame, target: datetime.date) -> pd.DataFrame:
    """寫進 app_notice_prediction 的列：機率、網頁點開要看的三個數字（backfilled 由 replace_predictions 填）。"""
    out = rows[["trade_date", "stock_id", "ret6", "volume_ratio60", "notices10"]].join(probs)
    return out.assign(target_date=target,
                      notices10=out["notices10"].astype(int),
                      ret6=out["ret6"].round(2), volume_ratio60=out["volume_ratio60"].round(2))


def replace_predictions(rows: pd.DataFrame, day: datetime.date, backfilled: bool) -> int:
    """換掉那天（trade_date）的預測，回傳寫了幾列。同一天同時只讓一個交易清、寫（advisory lock，和 analyze 一樣）。
    回算的（backfilled）不蓋掉當天實際算的：那天已經有實際算的就不寫、回傳 0。每一列的 backfilled 照這裡給的。"""
    with repository.get_engine().begin() as conn:
        conn.execute(sqlalchemy.text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"predict/{day}"})
        if backfilled:
            live = conn.execute(sqlalchemy.text(
                f"SELECT 1 FROM tw_stock.{TABLE} WHERE trade_date = :day AND NOT backfilled LIMIT 1"), {"day": day}).first()
            if live:
                return 0
        repository.delete_where_in(conn, TABLE, "trade_date", [day])
        repository.insert_rows(conn, TABLE, rows.assign(backfilled=backfilled))
    return len(rows)


def predict_day(df: pd.DataFrame, day: datetime.date, target: datetime.date) -> pd.DataFrame:
    """用 day 以前的資料訓練，預測 day 收盤後的每一檔（df 是 features 的整張表）。day 沒有資料時是空的。"""
    rows = df[df["trade_date"] == day]
    if rows.empty:
        return rows
    probs = model.score(model.fit(df, day), rows)
    return prediction_rows(rows, probs, target)


def calibrate_punish(day: datetime.date) -> int:
    """那天聽牌股「明天觸發處置」機率的再校正參數（model.fit_punish_calibration），寫進 app_punish_calibration：
    只用那天收盤時已經知道結果的聽牌股（target_date ≤ day）。回傳用了幾個例子；不夠的那天不寫、回傳 0（網頁照用原本的機率）。
    只看以前的結果，和那天誰是聽牌無關：app_progress 之後重算也不用重跑。"""
    with repository.get_engine().begin() as conn:
        past = pd.read_sql(sqlalchemy.text(
            "SELECT p_punish_raw, punish_hit FROM tw_stock.app_prediction_result "
            "WHERE punish_hit IS NOT NULL AND target_date <= :day"), conn, params={"day": day})
        fitted = model.fit_punish_calibration(past)
        repository.delete_where_in(conn, "app_punish_calibration", "trade_date", [day])
        if fitted is None:
            return 0
        conn.execute(sqlalchemy.text(
            "INSERT INTO tw_stock.app_punish_calibration (trade_date, intercept, slope, cases) VALUES (:day, :a, :b, :n)"),
            {"day": day, "a": fitted[0], "b": fitted[1], "n": len(past)})
    return len(past)


@app.task(base=Job)
def predict_notice(date_yyyymmdd: str) -> str:
    """任務：預測那天（YYYYMMDD）的下一個交易日誰會被列注意，寫進 app_notice_prediction。
    那天不能預測（沒有收盤行情、注意股或處置股還沒整理好，或之前的交易日還不夠訓練）就跳過、不算失敗：
    只缺收盤行情的那天，股價線照樣是綠的（重試也等不到），統計頁那天寫「這天沒有預測」。"""
    day = parse_yyyymmdd(date_yyyymmdd)
    df = features.load(day)
    try:
        rows = predict_day(df, day, target_day(day))
    except model.NotEnoughHistory as e:
        return f"predict {date_yyyymmdd}：跳過，{e}"
    if rows.empty:
        return f"predict {date_yyyymmdd}：跳過，沒有可以預測的資料（沒有收盤行情，或注意股、處置股還沒整理好）"
    written = replace_predictions(rows, day, backfilled=False)
    calibrate_punish(day)
    flagged = int((rows["p_notice"] >= PREDICT_THRESHOLD).sum())
    return f"predict {date_yyyymmdd} → {rows['target_date'].iloc[0]:%Y%m%d}：{written} 檔，機率 ≥ {PREDICT_THRESHOLD:.0%} 的 {flagged} 檔"
