"""預測的特徵和答案（stage → 一張每檔每天一列的表）。predict/task.py、predict/backtest.py 用。

一列＝某一天（trade_date）收盤後的一檔上市公司（那天有成交的）。特徵都只用那天（含）以前的資料；
答案（label_notice、label_counted、label_clause1）是下一個交易日有沒有被列注意（任何一款／第 1～8 款／第 1 款），只拿來訓練和對答案。

只算「能用的交易日」：有交易（stage_trading_day 或那天有收盤行情），而且那天的注意股、處置股都整理好了
（stage_notice_day、stage_punish_day 有那天）。缺一天，那天被當成「沒被列」會讓答案錯，所以整天不用；
下一個交易日不是能用的日子（還沒到、或缺資料），答案就是「不知道」（NaN），不拿來訓練。

compute() 只用 pandas 算、不碰資料庫（測試直接餵資料）；load() 從資料庫讀再呼叫它。
"""
import dataclasses
import datetime

import numpy as np
import pandas as pd
import sqlalchemy

from common import repository
from common.rules import COUNTED_CLAUSES

CLAUSES = range(1, 15)        # 第 1～14 款：今天被列哪幾款，各一個 0／1 的特徵
FAR = 99                      # 不在 app_progress 裡（近 30 個交易日沒被列過）：離處置很遠，steps_left 填這個；
                              # 在 app_progress 但 steps_left 是 NULL 的是今天達標，填 0

# 給模型的特徵（順序固定：訓練和預測要一樣）
FEATURES = [
    "ret1", "ret6", "ret6_vs_market", "ret30", "ret60", "ret90",
    "volume_ratio60", "volume_ratio6", "log_close",
    "listed_today", "counted_today", "streak", "days_since_listed",
    "notices10", "notices30", "counted10", "counted30",
    *[f"clause{n}" for n in CLAUSES],
    "steps_left", "punishing", "announced_today",
]
LABELS = ["label_notice", "label_counted", "label_clause1"]


@dataclasses.dataclass
class Inputs:
    """compute() 要的資料（load() 從資料庫讀）。日期欄位都是 datetime.date。"""
    trading_days: list[datetime.date]    # 有交易的日子（由舊到新）
    ready_days: set[datetime.date]       # 注意股、處置股都整理好的日子（stage_notice_day 和 stage_punish_day 都有）
    companies: set[str]                  # 上市公司代號（stage_company；下市的也算，和 app_card.is_company 一樣）
    prices: pd.DataFrame                 # trade_date, stock_id, close_price, volume_shares
    clauses: pd.DataFrame                # trade_date, stock_id, clause
    progress: pd.DataFrame               # trade_date, stock_id, steps_left
    punishes: pd.DataFrame               # announce_date, stock_id, period_start, period_end


def usable_days(trading_days: list[datetime.date], ready_days: set[datetime.date]) -> list[datetime.date]:
    """能用的交易日：有交易、而且注意股、處置股都整理好的。

    >>> d = datetime.date
    >>> usable_days([d(2026, 11, 2), d(2026, 11, 3), d(2026, 11, 4)], {d(2026, 11, 2), d(2026, 11, 4)})
    [datetime.date(2026, 11, 2), datetime.date(2026, 11, 4)]
    """
    return [d for d in trading_days if d in ready_days]


def streak_of(flags: pd.DataFrame) -> pd.DataFrame:
    """每格往前連續幾天是 1（含當天；當天是 0 就是 0）。flags 是 0／1，一列一天、一欄一檔。

    >>> streak_of(pd.DataFrame({"a": [1, 1, 0, 1]}))["a"].tolist()
    [1.0, 2.0, 0.0, 1.0]
    """
    values = flags.to_numpy(dtype=float)
    out = np.zeros_like(values)
    for i in range(len(values)):
        out[i] = (out[i - 1] + 1) * values[i] if i else values[i]
    return pd.DataFrame(out, index=flags.index, columns=flags.columns)


def days_since(flags: pd.DataFrame, cap: int = 60) -> pd.DataFrame:
    """每格離上一次是 1 過了幾天（當天是 1 就是 0）；之前都沒有、或超過 cap 天就是 cap。

    >>> days_since(pd.DataFrame({"a": [0, 1, 0, 0]}), cap=9)["a"].tolist()
    [9.0, 0.0, 1.0, 2.0]
    """
    values = flags.to_numpy(dtype=float)
    out = np.full_like(values, float(cap))
    for i in range(len(values)):
        before = out[i - 1] + 1 if i else float(cap)
        out[i] = np.where(values[i] > 0, 0.0, np.minimum(before, cap))
    return pd.DataFrame(out, index=flags.index, columns=flags.columns)


def matrix(rows: pd.DataFrame, days: list[datetime.date], stocks: pd.Index, value: str | None = None) -> pd.DataFrame:
    """長表 → 一列一天、一欄一檔的表。value 給了就取那一欄（同一格有兩列取最後一個），沒給就是「有沒有這一列」（0／1）。"""
    if value is None:
        rows = rows.assign(_one=1.0)
        value = "_one"
    wide = rows.pivot_table(index="trade_date", columns="stock_id", values=value, aggfunc="last")
    wide = wide.reindex(index=days, columns=stocks)
    return wide.fillna(0.0) if value == "_one" else wide.astype(float)


def compute(inputs: Inputs) -> pd.DataFrame:
    """每個能用的交易日、每檔那天有成交的上市公司一列：trade_date、stock_id、FEATURES、LABELS（不知道答案的是 NaN）。"""
    days = usable_days(inputs.trading_days, inputs.ready_days)
    prices = inputs.prices[inputs.prices["stock_id"].isin(inputs.companies) & inputs.prices["trade_date"].isin(days)]
    stocks = pd.Index(sorted(prices["stock_id"].unique()), name="stock_id")
    if not days or stocks.empty:
        return pd.DataFrame(columns=["trade_date", "stock_id", *FEATURES, *LABELS])

    close = matrix(prices, days, stocks, "close_price")
    volume = matrix(prices, days, stocks, "volume_shares")
    feats: dict[str, pd.DataFrame] = {}

    # 行情：漲幅（%，和 n 個能用的交易日前的收盤比）、和大盤（當天全部上市公司 6 日漲幅的中位數）比、成交量是之前均量的幾倍
    def ret(n: int) -> pd.DataFrame:
        return (close / close.shift(n) - 1) * 100
    for n in (1, 6, 30, 60, 90):
        feats[f"ret{n}"] = ret(n)
    feats["ret6_vs_market"] = feats["ret6"].sub(feats["ret6"].median(axis=1), axis=0)
    volume_before = volume.shift(1)   # 不含當天：當天的量和「之前」的平均比
    feats["volume_ratio60"] = volume / volume_before.rolling(60, min_periods=20).mean()
    feats["volume_ratio6"] = volume / volume_before.rolling(6, min_periods=3).mean()
    feats["log_close"] = np.log(close.where(close > 0))

    # 被列紀錄：今天有沒有被列、連續幾天、離上次幾天、近 10／30 個交易日幾天（全部、第 1～8 款）、今天被列哪幾款
    clauses = inputs.clauses[inputs.clauses["trade_date"].isin(days)]
    listed = matrix(clauses, days, stocks)
    counted = matrix(clauses[clauses["clause"].isin(COUNTED_CLAUSES)], days, stocks)
    feats["listed_today"] = listed
    feats["counted_today"] = counted
    feats["streak"] = streak_of(listed)
    feats["days_since_listed"] = days_since(listed)
    feats["notices10"] = listed.rolling(10, min_periods=1).sum()
    feats["notices30"] = listed.rolling(30, min_periods=1).sum()
    feats["counted10"] = counted.rolling(10, min_periods=1).sum()
    feats["counted30"] = counted.rolling(30, min_periods=1).sum()
    for n in CLAUSES:
        feats[f"clause{n}"] = matrix(clauses[clauses["clause"] == n], days, stocks)

    # 處置：還差幾次（規則引擎；今天達標的 0、不在 app_progress 的離處置很遠）、今天在處置期間、今天公布處置
    # app_progress 的 next_* 是「假設明天再被列」算的，不用
    reached = inputs.progress.assign(steps_left=inputs.progress["steps_left"].fillna(0))
    feats["steps_left"] = matrix(reached, days, stocks, "steps_left").fillna(FAR)
    punishing = pd.DataFrame(0.0, index=days, columns=stocks)
    day_index = pd.Index(days)
    for row in inputs.punishes.itertuples(index=False):   # 公布了（那天以前看得到）而且在處置期間
        if row.stock_id in punishing.columns:
            start = max(row.announce_date, row.period_start)
            punishing.loc[(day_index >= start) & (day_index <= row.period_end), row.stock_id] = 1.0
    feats["punishing"] = punishing
    feats["announced_today"] = matrix(inputs.punishes.rename(columns={"announce_date": "trade_date"}), days, stocks)

    # 答案：下一個交易日有沒有被列。下一個交易日要是能用的日子（不然還不知道、或資料缺了），才知道答案
    trading = sorted(set(inputs.trading_days))
    position = {d: i for i, d in enumerate(trading)}
    known = [position[d] + 1 < len(trading) and i + 1 < len(days) and trading[position[d] + 1] == days[i + 1]
             for i, d in enumerate(days)]
    known_frame = pd.DataFrame(np.repeat(np.array(known)[:, None], len(stocks), axis=1), index=days, columns=stocks)
    feats["label_notice"] = listed.shift(-1).where(known_frame)
    feats["label_counted"] = counted.shift(-1).where(known_frame)
    feats["label_clause1"] = feats["clause1"].shift(-1).where(known_frame)

    # 長表：一格一列，只留那天有成交的
    table = pd.concat({name: frame.stack(future_stack=True) for name, frame in feats.items()}, axis=1)
    table.index = table.index.set_names(["trade_date", "stock_id"])
    table = table[close.stack(future_stack=True).notna()].reset_index()
    return table[["trade_date", "stock_id", *FEATURES, *LABELS]]


def query(conn, sql: str, end: datetime.date, date_columns: list[str]) -> pd.DataFrame:
    """執行一句 SQL（:end 換成 end），日期欄位轉成 datetime.date。"""
    df = pd.read_sql(sqlalchemy.text(sql), conn, params={"end": end})
    for col in date_columns:
        df[col] = pd.to_datetime(df[col]).dt.date
    return df


def load(end: datetime.date) -> pd.DataFrame:
    """從資料庫讀到 end（含）為止的 stage、app_progress，算特徵（compute）。"""
    with repository.get_engine().connect() as conn:
        def dates(sql: str) -> list[datetime.date]:
            return query(conn, sql, end, ["d"])["d"].tolist()

        # 有交易的日子：交易日曆說有交易的，加上有收盤行情的（市場成交那個月還沒抓到時，日曆還沒有最近幾天）
        trading = sorted(set(dates("SELECT trade_date AS d FROM tw_stock.stage_trading_day WHERE is_trading AND trade_date <= :end"))
                         | set(dates("SELECT DISTINCT trade_date AS d FROM tw_stock.stage_stock_price WHERE trade_date <= :end")))
        ready = set(dates("SELECT n.query_date AS d FROM tw_stock.stage_notice_day n "
                          "JOIN tw_stock.stage_punish_day p ON p.query_date = n.query_date WHERE n.query_date <= :end"))
        companies = set(query(conn, "SELECT DISTINCT company_id FROM tw_stock.stage_company", end, [])["company_id"])
        inputs = Inputs(
            trading_days=trading, ready_days=ready, companies=companies,
            prices=query(conn, "SELECT trade_date, stock_id, close_price, volume_shares FROM tw_stock.stage_stock_price "
                               "WHERE trade_date <= :end AND close_price IS NOT NULL", end, ["trade_date"]),
            clauses=query(conn, "SELECT trade_date, stock_id, clause FROM tw_stock.stage_notice_clause WHERE trade_date <= :end",
                          end, ["trade_date"]),
            progress=query(conn, "SELECT trade_date, stock_id, steps_left FROM tw_stock.app_progress WHERE trade_date <= :end",
                           end, ["trade_date"]),
            punishes=query(conn, "SELECT announce_date, stock_id, period_start, period_end FROM tw_stock.stage_punish "
                                 "WHERE announce_date <= :end", end, ["announce_date", "period_start", "period_end"]),
        )
    for frame, columns in ((inputs.prices, ["close_price", "volume_shares"]), (inputs.progress, ["steps_left"])):
        for col in columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")   # DECIMAL → float
    return compute(inputs)
