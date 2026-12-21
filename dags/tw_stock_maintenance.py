"""維護：資料庫備份（每天 23:30）、每天的檢查（23:00）、同步到 BigQuery（23:50）。各一個 DAG（一個 DAG 只有一個排程）。
雲端（CLOUD_SQL_BACKUP=1）沒有備份的 DAG：Cloud SQL 每天自己備份。
同步到 BigQuery 只在雲端（有 GCP_PROJECT_ID）：等 23:00 那輪新聞線跑完（平常 20 幾分鐘）再同步。
手動觸發時可以勾 full：整張重搬（Cloud SQL 還原過之後要做一次）。
和資料線一樣用專案 image 的臨時容器跑（備份把主機的 data/backup 掛進去）。失敗就是那個 task 失敗，Airflow 畫面上看得到。
"""
import airflow.sdk

from tw_stock_common import BIGQUERY_SYNC, CLOUD_SQL_BACKUP, DEFAULT_ARGS, START_DATE, TZ, StepOperator

JOBS = [
    ("tw_stock_health_check", "0 23 * * *", "scripts/check_health.py", "檢查股價線的結果、新聞線、網站、備份（雲端不看備份）"),
]
if not CLOUD_SQL_BACKUP:
    JOBS.append(("tw_stock_backup", "30 23 * * *", "scripts/backup_db.py", "資料庫備份（pg_dump，留最近 14 份）"))
if BIGQUERY_SYNC:
    JOBS.append(("tw_stock_bigquery_sync", "50 23 * * *", "scripts/sync_bigquery.py{{ ' --full' if params.full else '' }}",
                 "stage、app、ai 改過的資料同步到 BigQuery"))
# 手動觸發時畫面上可以改的參數
PARAMS = {
    "tw_stock_bigquery_sync": {
        "full": airflow.sdk.Param(False, type="boolean", description="整張重搬（Cloud SQL 還原過之後勾）"),
    },
}

for dag_id, cron, script, description in JOBS:
    with airflow.sdk.DAG(
        dag_id=dag_id,
        description=description,
        schedule=airflow.sdk.CronTriggerTimetable(cron, timezone=TZ),
        start_date=START_DATE,
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        params=PARAMS.get(dag_id, {}),
        tags=["tw_stock"],
    ):
        StepOperator(task_id=dag_id.removeprefix("tw_stock_"), command=f"python {script}", backup=True)
