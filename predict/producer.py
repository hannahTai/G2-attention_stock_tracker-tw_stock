"""producer 層（預測）：這一輪要預測哪一天。stage、app_progress → app_notice_prediction。

任務清單的每一項是 (任務函式, 參數 dict)；build_jobs 是股價線的一步（pipeline/steps.py 的 predict），在 analyze 之後。
只做期間的最後一天（end）：預測是「今天收盤後 → 下一個交易日」，回補一段期間時過去的日子用 predict/backtest.py 回算
（每天都要重新訓練、比較久，不放進資料線）。
"""
from predict import task


def build_jobs(start: str, end: str) -> list[tuple]:
    """產生任務清單：只有一個，預測 end 那天的下一個交易日。

    >>> [(job.name, args) for job, args in build_jobs("20261201", "20261205")]
    [('predict.task.predict_notice', {'date_yyyymmdd': '20261205'})]
    """
    return [(task.predict_notice, {"date_yyyymmdd": end})]
