"""新聞線：每天 08、11、14、17、20、23 點（台灣時間），加上股價線跑完那一次（處理今天）。
觀測站、新聞（查哪些公司讀股價線整理好的 stage_watched_stock）→ 整理 → AI。max_active_runs＝1：同一時間只跑一輪。
"""
import airflow.sdk

from tw_stock_common import DEFAULT_ARGS, STAGE_READY, START_DATE, TZ, news_line

with airflow.sdk.DAG(
    dag_id="tw_stock_news_line",
    description="新聞線：觀測站、新聞 → 整理 → AI",
    schedule=airflow.sdk.AssetOrTimeSchedule(
        timetable=airflow.sdk.CronTriggerTimetable("0 8,11,14,17,20,23 * * *", timezone=TZ), assets=[STAGE_READY]),
    start_date=START_DATE,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["tw_stock"],
):
    news_line()
