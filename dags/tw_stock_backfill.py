"""回補一段期間：手動觸發，表單填 start、end（YYYYMMDD，end 空的＝補到今天）、refetch（已經抓完整的也重抓）。
先股價線、再新聞線（新聞線要讀股價線整理好的注意股）；股價線有失敗照樣跑新聞線。不重試、不觸發新聞線、沒有時間上限
（回補可能要跑好幾個小時，例如 FinMind 6 秒一個）。抓資料部分失敗照樣往下，哪一步失敗看 Airflow 上的紅色。
和每天的兩條線同時跑也沒關係：每一步寫入都只讓比較新的蓋掉舊的，重跑不會重複。
"""
import airflow.sdk

from tw_stock_common import DEFAULT_ARGS, START_DATE, news_line, stock_line

# end 空的：這一輪建立的那天（run_after，台灣時間）；同一輪每一步都一樣，跑過午夜也不會變
SPAN = ("--start {{ params.start }} --end \"{{ params.end or dag_run.run_after }}\" "
        "{{ '--refetch' if params.refetch else '' }}")

with airflow.sdk.DAG(
    dag_id="tw_stock_backfill",
    description="回補：先股價線、再新聞線（觸發時填期間）",
    schedule=None,
    start_date=START_DATE,
    catchup=False,
    max_active_runs=1,
    default_args={**DEFAULT_ARGS, "execution_timeout": None},
    params={
        "start": airflow.sdk.Param("20260701", type="string", pattern=r"^\d{8}$", title="開始（YYYYMMDD）"),
        "end": airflow.sdk.Param("", type="string", pattern=r"^(\d{8})?$", title="結束（YYYYMMDD，空的＝今天）"),
        "refetch": airflow.sdk.Param(False, type="boolean", title="已經抓完整的也重抓"),
    },
    tags=["tw_stock"],
):
    analyze = stock_line(SPAN)
    news_line(SPAN, after=analyze)
