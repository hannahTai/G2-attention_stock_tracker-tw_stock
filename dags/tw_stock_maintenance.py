"""維護：資料庫備份（週一～五 23:30）、每天的檢查（23:00）。各一個 DAG（一個 DAG 只有一個排程）。
和資料線一樣用專案 image 的臨時容器跑（備份把主機的 data/backup 掛進去）。失敗就是那個 task 失敗，Airflow 畫面上看得到。
"""
import airflow.sdk

from tw_stock_common import DEFAULT_ARGS, START_DATE, TZ, StepOperator

for dag_id, cron, script, description in (
    ("tw_stock_backup", "30 23 * * 1-5", "scripts/backup_db.py", "資料庫備份（pg_dump，留最近 14 份）"),
    ("tw_stock_health_check", "0 23 * * *", "scripts/check_health.py", "檢查股價線的結果、新聞線、網站、備份"),
):
    with airflow.sdk.DAG(
        dag_id=dag_id,
        description=description,
        schedule=airflow.sdk.CronTriggerTimetable(cron, timezone=TZ),
        start_date=START_DATE,
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        tags=["tw_stock"],
    ):
        StepOperator(task_id=dag_id.removeprefix("tw_stock_"), command=f"python {script}", backup=True)
