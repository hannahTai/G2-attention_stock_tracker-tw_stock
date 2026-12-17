"""預測（predict/）：特徵不偷看未來、答案只在下一個交易日能用時才有、模型輸出的機率合理。不連資料庫。"""
import datetime

import numpy as np
import pandas as pd
import pytest

from predict import backtest, features, model


def make_inputs(n_days: int = 90, n_stocks: int = 30, seed: int = 0) -> features.Inputs:
    """假的市場：n_days 個交易日、n_stocks 檔上市公司，價格隨機走；漲很多的隔天比較容易被列（模型才學得到東西）。"""
    rng = np.random.default_rng(seed)
    days = list(pd.bdate_range("2026-01-05", periods=n_days).date)
    stocks = [f"{1000 + i}" for i in range(n_stocks)]
    prices, clauses = [], []
    for s in stocks:
        close = 50.0
        for d in days:
            change = rng.normal(0, 0.03)
            close *= 1 + change
            prices.append({"trade_date": d, "stock_id": s, "close_price": round(close, 2),
                           "volume_shares": float(rng.integers(1_000, 100_000))})
            if change > 0.04 or rng.random() < 0.01:
                clauses.append({"trade_date": d, "stock_id": s, "clause": 1 if change > 0.04 else 10})
    clauses = pd.DataFrame(clauses)
    progress = clauses.drop_duplicates(["trade_date", "stock_id"]).assign(steps_left=3.0)[["trade_date", "stock_id", "steps_left"]]
    punishes = pd.DataFrame([{"announce_date": days[2], "stock_id": stocks[0], "period_start": days[3], "period_end": days[7]}])
    return features.Inputs(trading_days=days, ready_days=set(days), companies=set(stocks), prices=pd.DataFrame(prices),
                           clauses=clauses, progress=progress, punishes=punishes)


def cut(inputs: features.Inputs, end: datetime.date) -> features.Inputs:
    """只留 end（含）以前的資料：就是那天收盤後真正看得到的。"""
    def before(df: pd.DataFrame, col: str) -> pd.DataFrame:
        return df[df[col] <= end]
    return features.Inputs(trading_days=[d for d in inputs.trading_days if d <= end],
                           ready_days={d for d in inputs.ready_days if d <= end}, companies=inputs.companies,
                           prices=before(inputs.prices, "trade_date"), clauses=before(inputs.clauses, "trade_date"),
                           progress=before(inputs.progress, "trade_date"), punishes=before(inputs.punishes, "announce_date"))


def test_features_do_not_look_ahead():
    """洩漏測試：整段一次算的特徵，和只用到那天的資料算的，那天要完全一樣（回測和每天實際算的才會一樣）。"""
    inputs = make_inputs()
    full = features.compute(inputs)
    for end in (inputs.trading_days[30], inputs.trading_days[-2]):
        part = features.compute(cut(inputs, end))
        a = full[full["trade_date"] == end].set_index("stock_id")[features.FEATURES]
        b = part[part["trade_date"] == end].set_index("stock_id")[features.FEATURES]
        pd.testing.assert_frame_equal(a, b)
        assert part[part["trade_date"] == end]["label_notice"].isna().all()   # 那天的答案（明天）還不知道


def test_label_is_next_trading_day_and_unknown_after_a_gap():
    """答案＝下一個交易日有沒有被列；下一個交易日的注意股還沒整理好（不能用），答案是不知道，那天自己也不算。"""
    inputs = make_inputs(n_days=10, n_stocks=2)
    d = inputs.trading_days
    inputs.clauses = pd.DataFrame([{"trade_date": d[3], "stock_id": "1000", "clause": 1}])
    inputs.ready_days = set(d) - {d[6]}
    table = features.compute(inputs).set_index(["trade_date", "stock_id"])
    assert table.loc[(d[2], "1000"), "label_notice"] == 1 and table.loc[(d[2], "1001"), "label_notice"] == 0
    assert table.loc[(d[3], "1000"), "listed_today"] == 1 and table.loc[(d[3], "1000"), "label_counted"] == 0
    assert d[6] not in table.index.get_level_values("trade_date")      # 缺資料的那天不用
    assert np.isnan(table.loc[(d[5], "1000"), "label_notice"])         # 下一個交易日缺資料：不知道


def test_counted_label_only_clauses_one_to_eight_and_steps_left_filled():
    inputs = make_inputs(n_days=10, n_stocks=2)
    d = inputs.trading_days
    inputs.clauses = pd.DataFrame([{"trade_date": d[4], "stock_id": "1000", "clause": 10},
                                   {"trade_date": d[4], "stock_id": "1001", "clause": 2}])
    inputs.progress = pd.DataFrame([{"trade_date": d[4], "stock_id": "1001", "steps_left": 1.0},
                                    {"trade_date": d[5], "stock_id": "1001", "steps_left": np.nan}])   # 那天達標
    table = features.compute(inputs).set_index(["trade_date", "stock_id"])
    labels = ["label_notice", "label_counted", "label_clause1"]
    assert table.loc[(d[3], "1000"), labels].tolist() == [1, 0, 0]   # 第 10 款不計入處置
    assert table.loc[(d[3], "1001"), labels].tolist() == [1, 1, 0]   # 第 2 款計入，但不是第 1 款
    assert table.loc[(d[4], "1001"), "steps_left"] == 1
    assert table.loc[(d[4], "1000"), "steps_left"] == features.FAR    # 不在 app_progress：離處置很遠
    assert table.loc[(d[5], "1001"), "steps_left"] == 0              # 今天達標（app_progress 是 NULL）：不是很遠
    assert table.loc[(d[4], "1000"), "clause10"] == 1 and table.loc[(d[4], "1001"), "clause2"] == 1


def test_model_probabilities_are_bounded_and_counted_not_above_notice():
    inputs = make_inputs()
    table = features.compute(inputs)
    day = inputs.trading_days[-1]
    trained = model.fit(table, day)
    probs = model.score(trained, table[table["trade_date"] == day])
    assert len(probs) == len(inputs.companies)
    assert probs["p_notice"].between(0, model.MAX_PROBABILITY).all()
    assert (probs["p_counted"] <= probs["p_notice"]).all() and (probs["p_clause1"] <= probs["p_counted"]).all()
    assert trained.empty == ["ret90"]                                                    # 資料不到 90 天：整欄沒有值


def test_model_needs_enough_days():
    inputs = make_inputs(n_days=40)
    with pytest.raises(model.NotEnoughHistory, match="至少要"):
        model.fit(features.compute(inputs), inputs.trading_days[-1])


def test_model_skips_when_a_label_has_one_answer():
    """校正的日子裡從來沒被列第 1 款：學不了，當成資料不夠（跳過），不會在預測時出錯。"""
    inputs = make_inputs()
    table = features.compute(inputs)
    table["label_clause1"] = table["label_clause1"].where(table["label_clause1"].isna(), 0.0)
    with pytest.raises(model.NotEnoughHistory, match="label_clause1"):
        model.fit(table, inputs.trading_days[-1])


def test_backtest_summary_ignores_unknown_answers():
    df = pd.DataFrame({"trade_date": [1, 1, 2], "p_notice": [0.9, 0.8, 0.7], "listed_today": [1, 1, 0],
                       "label_notice": [1.0, np.nan, np.nan]})
    assert backtest.summary(df)["flagged"] == 1 and backtest.summary(df)["days"] == 1
