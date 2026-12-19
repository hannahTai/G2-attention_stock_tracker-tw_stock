"""預測的回測（walk-forward）：過去每一個交易日，都只用那天以前的資料訓練、預測下一個交易日，和真實的注意股比對。

    uv run python -m predict.backtest --start 20260415                  # 回算、寫進 app_notice_prediction（backfilled＝true）
    uv run python -m predict.backtest --start 20260415 --end 20261130 --dry-run   # 只印結果，不寫

寫入：已經有當天實際算的（backfilled＝false）不蓋掉；回算的重跑會換成新的。統計頁「未來幾日」的準確率就是用這些列算的。
印出：機率 ≥ PREDICT_THRESHOLD 的有幾檔、幾成真的被列；每天前 20 名平均中幾檔；
基準（今天被列的股票，下一個交易日又被列的比例）——預測要贏過這個才有意義。
特徵只算一次（features.load 到 end），每天用 trade_date 切出訓練資料：和每天實際算的結果一樣（tests/test_predict.py 檢查）。
一天約 8 秒（訓練三個模型），半年約 12 分鐘。
"""
import argparse
import datetime
import time

import pandas as pd

from common import date_utils
from common.rules import PREDICT_THRESHOLD
from pipeline.steps import schema_is_current
from predict import features, model, task

TOP_N = 20   # 每天前幾名


def summary(results: pd.DataFrame) -> dict:
    """回算的結果（每天每檔一列，有 trade_date、p_notice、listed_today、label_notice）→ 準確率、基準。只算知道答案的。

    >>> df = pd.DataFrame({"trade_date": [1, 1, 2], "p_notice": [0.9, 0.2, 0.6], "listed_today": [1, 0, 1],
    ...                    "label_notice": [1.0, 0.0, 0.0]})
    >>> summary(df)
    {'days': 2, 'flagged': 2, 'hits': 1, 'precision': 0.5, 'baseline': 0.5, 'top_hits_per_day': 0.5, 'listed_per_day': 0.5}
    """
    known = results[results["label_notice"].notna()]
    flagged = known[known["p_notice"] >= PREDICT_THRESHOLD]
    listed = known[known["listed_today"] == 1]
    days = known["trade_date"].nunique()
    top = known.sort_values("p_notice", ascending=False).groupby("trade_date").head(TOP_N)
    return {
        "days": days,
        "flagged": len(flagged),
        "hits": int(flagged["label_notice"].sum()),
        "precision": round(float(flagged["label_notice"].mean()), 3) if len(flagged) else None,
        "baseline": round(float(listed["label_notice"].mean()), 3) if len(listed) else None,
        "top_hits_per_day": round(float(top["label_notice"].sum()) / days, 1) if days else None,
        "listed_per_day": round(float(known["label_notice"].sum()) / days, 1) if days else None,
    }


def run(start: datetime.date, end: datetime.date, write: bool = True) -> dict:
    """從 start 到 end 每個能用的交易日回算一次；write＝True 就寫進資料庫。回傳 summary。"""
    df = features.load(end)
    days = sorted(d for d in df["trade_date"].unique() if start <= d <= end)
    results, began = [], time.monotonic()
    for i, day in enumerate(days, 1):
        try:
            rows = task.predict_day(df, day, task.target_day(day))
        except model.NotEnoughHistory as e:   # 前面的資料還不夠訓練
            print(f"{day}：跳過（{e}）")
            continue
        written = task.replace_predictions(rows, day, backfilled=True) if write else 0
        if write:   # 那天是實際算的（沒寫）也算：參數只看以前的結果
            task.calibrate_punish(day)
        day_rows = df[df["trade_date"] == day].set_index("stock_id")
        results.append(rows.set_index("stock_id")[["trade_date", "p_notice"]]
                       .join(day_rows[["listed_today", "label_notice"]]).reset_index())
        flagged = int((rows["p_notice"] >= PREDICT_THRESHOLD).sum())
        print(f"{day}（{i}/{len(days)}）：{len(rows)} 檔、機率 ≥ {PREDICT_THRESHOLD:.0%} 的 {flagged} 檔"
              f"{'' if not write else f'，寫了 {written} 列' if written else '，那天已經有實際算的，不寫'}")
    print(f"花了 {time.monotonic() - began:.0f} 秒")
    return summary(pd.concat(results)) if results else {}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="預測的 walk-forward 回測")
    parser.add_argument("--start", required=True, help="YYYYMMDD")
    parser.add_argument("--end", default=None, help="YYYYMMDD，預設今天")
    parser.add_argument("--dry-run", action="store_true", help="只印結果，不寫進資料庫")
    args = parser.parse_args(argv)
    start = date_utils.parse_yyyymmdd_strict(args.start)
    end = date_utils.parse_yyyymmdd_strict(args.end) if args.end else date_utils.today()
    if not schema_is_current():
        raise SystemExit("schema/*.sql 改過，資料庫還沒更新：先跑 wsl docker compose run --rm setup")
    result = run(start, end, write=not args.dry_run)
    print(result)
    if result.get("precision") is not None:
        print(f"機率 ≥ {PREDICT_THRESHOLD:.0%}：{result['flagged']} 檔裡 {result['hits']} 檔真的被列（{result['precision']:.0%}）；"
              f"基準：今天被列的，下一個交易日又被列 {result['baseline']:.0%}")


if __name__ == "__main__":
    main()
