"""股價線：每天 18:00（台灣時間）。證交所 → 整理 → 還差幾次 → 預測明天。休市（假日、週末、平常的週六）check_trading_day 走 skip_no_trading。

處置股、注意股大約 17:30～17:45 公布；還沒公布時處置股那一步失敗、每小時重試，最晚到 22:00 多一點（重試見 tw_stock_common）。
analyze 成功就觸發一次新聞線。max_active_runs＝1：同一時間只跑一輪。
"""
import airflow.sdk

from tw_stock_common import DEFAULT_ARGS, START_DATE, TZ, daily_stock_line

with airflow.sdk.DAG(
    dag_id="tw_stock_stock_line",
    description="股價線：證交所 → 整理 → 還差幾次 → 預測明天",
    schedule=airflow.sdk.CronTriggerTimetable("0 18 * * *", timezone=TZ),
    start_date=START_DATE,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["tw_stock"],
):
    daily_stock_line()
