"""producer 層（分析）：決定這一輪要算哪幾天的進度。stage → app。

任務清單的每一項是 (任務函式, 參數 dict)，例如 (task.analyze_progress, {"date_yyyymmdd": "20261113"})；
build_jobs 是股價線的一步（pipeline/steps.py 的 analyze）。每個日期一個任務；每天只讀 stage，天和天之間互不依賴，一個失敗不影響其他天。
要在 transform 之後執行（要用到前幾天的 stage）。
"""
from analyze import task
from common.date_utils import dates_between


def build_jobs(start: str, end: str) -> list[tuple]:
    """產生任務清單：每個日期一個 analyze_progress 任務。"""
    return [(task.analyze_progress, {"date_yyyymmdd": d}) for d in dates_between(start, end)]
