"""DAG 共用的小工具（課程的串法三：每一步用 DockerOperator 起一個臨時容器）。

每一步起一個專案 image（STEP_IMAGE）的臨時容器，跑 python -m pipeline.steps <步驟>（產生任務、送進 Celery、等做完），跑完刪掉。
Airflow 不用裝專案的套件，DAG 也不 import 專案的程式；容器靠共用的 Docker 網路（STEP_NETWORK）用服務名稱連 db、rabbitmq。
結束代碼 0 成功、1 失敗。

設定和金鑰：臨時容器不會讀 compose 的 .env，要明確給。連線設定、金鑰在 task 真的執行時才從 scheduler 自己的環境變數
（compose 給的 .env）複製過去（StepOperator.execute），不寫在 DAG 裡，也不會出現在 Airflow 畫面的 Rendered Template。

規則：每一步預設要前一步成功才做。keep_going＝True 的步驟前一步失敗也照做（trigger_rule＝none_skipped）：
新聞線、回補抓的資料多，常常「大部分成功、少數幾份失敗」，後面照樣整理抓到的。每天的股價線只抓一天、一步沒幾份，不用。
"""
import datetime
import os

import airflow.providers.docker.operators.docker
import airflow.providers.standard.operators.branch
import airflow.providers.standard.operators.empty
import airflow.sdk
import docker.types
import pendulum

TZ = pendulum.timezone("Asia/Taipei")
START_DATE = pendulum.datetime(2026, 12, 1, tz=TZ)   # 排程從這天起算（catchup=False：不補以前的；啟動時只補最近錯過的那一輪）

STEP_IMAGE = os.environ.get("STEP_IMAGE", "attention-stock-tracker")       # 專案的 image（和 Celery worker 同一個）
STEP_NETWORK = os.environ.get("STEP_NETWORK", "tw_stock_network")           # 和 db、rabbitmq 同一個 Docker 網路
HOST_PROJECT_DIR = os.environ.get("HOST_PROJECT_DIR", "")                    # 專案在主機上的路徑（掛備份資料夾、開發時掛程式碼）
STEP_MOUNT_CODE = os.environ.get("STEP_MOUNT_CODE") == "1"                  # 開發時：把主機上的程式碼掛進容器（用最新的，不用重 build）
CLOUD_SQL_BACKUP = os.environ.get("CLOUD_SQL_BACKUP") == "1"                # 雲端：Cloud SQL 自己備份，不排 pg_dump 的備份
BIGQUERY_SYNC = bool(os.environ.get("GCP_PROJECT_ID"))                      # 雲端：每天同步到 BigQuery

# 臨時容器要的設定（專案讀的環境變數，見 common/config.py）：執行時從 scheduler 的環境變數複製
STEP_ENV_NAMES = (
    "DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME", "RABBITMQ_HOST", "RABBITMQ_PORT", "RABBITMQ_USER",
    "RABBITMQ_PASSWORD", "USE_CELERY", "FINMIND_TOKEN", "FINMIND_BASE", "TWSE_BASE", "TWSE_OPENAPI_BASE", "MOPS_BASE",
    "ANTHROPIC_API_KEY", "AI_CLASSIFY_MODEL", "AI_SUMMARY_MODEL", "AI_CARD_MODEL", "EMBED_MODEL", "HF_HOME",
    "NEWS_LOOKBACK_DAYS", "NETWORK_CHECK_URL", "SLEEP_SECONDS", "SLEEP_SECONDS_MOPS", "SLEEP_SECONDS_FINMIND",
    "SLEEP_SECONDS_NEWS_DETAIL", "MAX_RETRIES", "RETRY_DELAY_SECONDS", "RESULT_WAIT_SECONDS", "JOB_LOG", "LOG_DIR",
    "LOG_KEEP_DAYS", "API_URL", "WEB_URL", "BACKUP_DIR", "PG_DUMP", "CLOUD_SQL_BACKUP", "API_AUTH",
    "GCP_PROJECT_ID", "BQ_DATASET", "BQ_LOCATION",
)

# 每天的股價線跑完（analyze 成功）就更新這個 Asset；新聞線除了固定時間，看到它更新也跑一次（處理今天）
STAGE_READY = airflow.sdk.Asset("tw_stock://stage/notice")

# 處理這一輪的那天（台灣時間）：排定的時間；被 STAGE_READY 觸發、手動觸發的沒有排定時間，用這一輪建立的時間（run_after）。
# 同一輪的每一步都拿到一樣的值，跑過午夜也還是同一天
RUN_DATE = "--run-date \"{{ dag_run.logical_date or dag_run.run_after }}\""

DEFAULT_ARGS = {
    "owner": "tw_stock",
    "retries": 0,                                   # 每個任務的重試在 Celery（common/worker.py 的 Job）；要重試的步驟自己設
    "execution_timeout": datetime.timedelta(hours=6),
}


def mounts(*, backup: bool = False) -> list:
    """臨時容器要掛的主機資料夾：開發時的程式碼（STEP_MOUNT_CODE）、備份資料夾（tw_stock_backup）。"""
    found = []
    if STEP_MOUNT_CODE and HOST_PROJECT_DIR:
        found.append(docker.types.Mount(target="/app", source=HOST_PROJECT_DIR, type="bind"))
    if backup and HOST_PROJECT_DIR:
        found.append(docker.types.Mount(target="/app/data/backup", source=f"{HOST_PROJECT_DIR}/data/backup", type="bind"))
    return found


class StepOperator(airflow.providers.docker.operators.docker.DockerOperator):
    """專案 image 的臨時容器（跑完就刪，成功失敗都刪：輸出都在 Airflow 的 log 裡）。
    連線設定、金鑰在執行時才從 scheduler 的環境變數複製過去（見最上面）。"""

    def __init__(self, *, command: str, backup: bool = False, **kwargs):
        super().__init__(image=STEP_IMAGE, command=command, network_mode=STEP_NETWORK, mounts=mounts(backup=backup),
                         environment={"TZ": "Asia/Taipei", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
                         docker_url="unix://var/run/docker.sock", auto_remove="force", mount_tmp_dir=False, **kwargs)

    def execute(self, context):
        self._private_environment = {name: os.environ[name] for name in STEP_ENV_NAMES if name in os.environ}
        return super().execute(context)


class StepBranchOperator(StepOperator, airflow.providers.standard.operators.branch.BranchMixIn):
    """會分岔的一步：容器印的 BRANCH=<字>（XCom）對到 branches 裡的哪一條路（task_id）。"""

    inherits_from_skipmixin = True   # 和 Airflow 的 BaseBranchOperator 一樣：清掉重跑時，被分岔跳過的路照樣跳過

    def __init__(self, *, branches: dict[str, str], **kwargs):
        super().__init__(do_xcom_push=True, xcom_all=True, **kwargs)
        self.branches = branches

    def execute(self, context):
        # xcom_all：容器全部的輸出；找 BRANCH= 開頭的那一行（不怕前後還有別的輸出，例如套件的警告）
        output = super().execute(context) or []
        chunks = [output] if isinstance(output, str) else output
        marked = [line.strip().removeprefix("BRANCH=") for chunk in chunks for line in chunk.splitlines()
                  if line.strip().startswith("BRANCH=")]
        result = marked[-1] if marked else ""
        if result not in self.branches:
            raise RuntimeError(f"{self.task_id} 印的是 {result!r}，不是 {list(self.branches)} 其中一個")
        return self.do_branch(context, self.branches[result])


def step(name: str, span: str = RUN_DATE, *, keep_going: bool = False, **kwargs):
    """一步：臨時容器跑 python -m pipeline.steps <name> <span>。span 是期間的參數（預設 RUN_DATE；回補是 --start … --end …）。"""
    return StepOperator(task_id=name, command=f"python -m pipeline.steps {name} {span}",
                        trigger_rule="none_skipped" if keep_going else "all_success", **kwargs)


def empty(task_id: str, **kwargs):
    """不做事的 task（start、end、skip_no_trading）：讓圖上的分岔、匯合看得清楚。"""
    return airflow.providers.standard.operators.empty.EmptyOperator(task_id=task_id, **kwargs)


def daily_stock_line() -> None:
    """每天的股價線：

        start → crawl_twse_calendar → crawl_twse_stock_price → check_trading_day ┬→ skip_no_trading ──────────────────┐
                                                                                 └→ crawl_twse_punish → crawl_twse_notice ┤
                                                                                    → transform_twse → analyze → predict ─┴→ end

    - check_trading_day 分岔：休市（假日、週末、平常的週六）走 skip_no_trading，後面不打證交所、不重試、不觸發新聞線
      （不知道是不是交易日的，例如平日卻沒有收盤行情，照常往下）
    - 抓資料的步驟和 transform_twse 前一步失敗也照做（keep_going）：有一份沒抓到（例如注意累計名單一直沒更新）照樣抓下一份、
      整理抓到的、算還差幾次（和以前一樣）。真的缺了算不了的（注意股、處置股），analyze 會拒絕那天、失敗，整輪算失敗；
      只缺不影響還差幾次的（收盤行情、注意累計名單），整輪是綠的、那一步是紅的（Airflow 的格子上看得到）；
      沒有收盤行情的那天 predict 跳過、不算失敗（統計頁那天寫「這天沒有預測」）。
      注意累計名單晚公布時，注意股那一步會一直重試，整理、算還差幾次跟著等（少見，最晚 22:00 多一點）
    - 重試：
      開休市日期：證交所一時連不上，15 分鐘後重試、最多 2 次；check_trading_day、整理、算還差幾次也是（資料庫、worker 一時出狀況）
      收盤行情：14:30 就公布了，18:00 抓不到是證交所出狀況，30 分鐘後重試、最多 4 次（到 20:00 左右；那天之後不會再抓）
      處置股：證交所 17:30～17:45 才公布（晚一點也有），還沒公布就失敗，每小時重試、最多 4 次（到 22:00 多一點）
      注意股（含注意累計名單）：通常和處置股一起公布，偶爾名單晚一點，每小時重試、最多 4 次（注意累計名單只有最新一份，
      錯過就補不回來）。處置股、注意股通常一起好：平常 22:00 多一點就跑完；兩個都很晚才好的少見情況會跑過 23:00，
      那天 23:00 的檢查會報（隔天的檢查看得到結果）
    - predict：analyze 之後，用到今天的資料訓練、預測下一個交易日誰會被列注意（predict/）。失敗不影響新聞線
      （新聞線看的是 analyze 的 STAGE_READY），但整輪會是紅的；15 分鐘後重試、最多 2 次
    - analyze 成功就更新 STAGE_READY，觸發一次新聞線（處理今天：處置股、注意股都很晚才好、跑過午夜的少見情況，
      觸發的那次處理的是隔天，前一天的新聞、卡片由之後的新聞線補：清單和卡片都往前看 7 天）
    """
    def retry(times: int, minutes: int) -> dict:
        return {"retries": times, "retry_delay": datetime.timedelta(minutes=minutes)}

    # 前面兩步失敗（證交所一時連不上）也照樣看：日曆說休市就休市，說要交易卻沒有收盤行情就是 unknown，照常往下抓
    check = StepBranchOperator(task_id="check_trading_day", command=f"python -m pipeline.steps check_trading_day {RUN_DATE}",
                               trigger_rule="all_done", **retry(2, 15),
                               branches={"closed": "skip_no_trading", "trading": "crawl_twse_punish",
                                         "unknown": "crawl_twse_punish"})
    end = empty("end", trigger_rule="none_failed_min_one_success")   # 兩條路只會走一條
    airflow.sdk.chain(empty("start"), step("crawl_twse_calendar", **retry(2, 15)),
                      step("crawl_twse_stock_price", keep_going=True, **retry(4, 30)), check,
                      step("crawl_twse_punish", keep_going=True, **retry(4, 60)),   # check_trading_day 失敗也照抓（當成 unknown）
                      step("crawl_twse_notice", keep_going=True, **retry(4, 60)),
                      step("transform_twse", keep_going=True, **retry(2, 15)),
                      step("analyze", outlets=[STAGE_READY], **retry(2, 15)), step("predict", **retry(2, 15)), end)
    check >> empty("skip_no_trading") >> end


def stock_line(span: str):
    """回補用的股價線（一段期間）：證交所四步依序 → 整理 → 算還差幾次。回傳最後一步（analyze）。
    不預測（predict 只做「今天 → 明天」；過去的日子用 predict/backtest.py 回算）。
    不分岔（每一天的任務自己會看是不是交易日）、不重試、不觸發新聞線；抓資料部分失敗照樣往下（keep_going）。"""
    steps = [
        step("crawl_twse_calendar", span),
        step("crawl_twse_stock_price", span, keep_going=True),
        step("crawl_twse_punish", span, keep_going=True),
        step("crawl_twse_notice", span, keep_going=True),
        step("transform_twse", span, keep_going=True),
        step("analyze", span),
    ]
    airflow.sdk.chain(*steps)
    return steps[-1]


def news_line(span: str = RUN_DATE, *, after=None) -> None:
    """新聞線：兩條平行，最後一起寫卡片。after：回補時接在股價線後面（股價線失敗照樣跑）。

        start ┬ 觀測站：crawl_mops_list → crawl_mops_detail → transform_mops ──────→ ai_classify ──────────────────────┐
              └ 新聞：  crawl_stock_news → crawl_news_detail → transform_stock_news → ai_summary → ai_embed → ai_story ┴→ ai_card → end

    - 兩條各自整理完就做自己的 AI：觀測站做公告分類、新聞做新聞摘要（ai worker 不用閒著等另一條；AI 全部在 ai 佇列，一次做一個）
    - 抓資料之後的步驟 keep_going：新聞網站常擋，有幾份失敗照樣整理抓到的
    - AI 前一步成功才做；兩條在卡片 AI 摘要匯合。所以卡片只在兩條都整理好、AI 都成功時才寫
      （資料不完整寫出來的卡片不會自己更正；沒寫成的下一輪補，卡片往前看 7 天）
    """
    start = empty("start", trigger_rule="none_skipped" if after is not None else "all_success")
    card = step("ai_card", span)
    airflow.sdk.chain(start, step("crawl_mops_list", span), step("crawl_mops_detail", span, keep_going=True),
                      step("transform_mops", span, keep_going=True), step("ai_classify", span), card)
    airflow.sdk.chain(start, step("crawl_stock_news", span), step("crawl_news_detail", span, keep_going=True),
                      step("transform_stock_news", span, keep_going=True), step("ai_summary", span), step("ai_embed", span),
                      step("ai_story", span), card)
    end = empty("end")
    card >> end
    if after is not None:   # 回補：end 要兩條線都成功，哪一條失敗這一輪就算失敗
        after >> start
        after >> end
