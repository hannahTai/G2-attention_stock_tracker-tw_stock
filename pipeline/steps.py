"""資料線的每一步：Airflow 的每個 task 跑一步（見 dags/）。一步＝產生一批任務、送進 Celery 的佇列、等做完。

    python -m pipeline.steps analyze                                              # 今天
    python -m pipeline.steps crawl_twse_stock_price --start 20261120              # 一天（--end 預設和 --start 一樣）
    python -m pipeline.steps crawl_stock_news --start 20261101 --end 20261130 --refetch   # 一段期間，已經抓完整的也重抓
    python -m pipeline.steps analyze --run-date "2026-12-04 10:00:00+00:00"        # Airflow 用：排定的時間 → 台灣的那天

順序、平行、重試、失敗了要不要往下跑、同一時間只跑一輪、排程，都在 Airflow 的 DAG 裡（dags/）；這裡只管一步本身。
結束代碼：0＝成功（包含沒有要做的、沒設 ANTHROPIC_API_KEY 而不用做的；AI 的步驟有任務失敗也是 0）、1＝有任務失敗，或 schema 還沒更新。
check_trading_day 印一行 BRANCH=trading／closed／unknown（Airflow 的 DockerOperator 把輸出放進 XCom，分岔用）。
USE_CELERY=0 時任務在這裡依序執行（本機、測試），一樣的結束代碼。
"""
import argparse
import dataclasses
import datetime
import sys
import typing

from ai import producer as ai_producer
from analyze import producer as analyze_producer
from common import date_utils, repository, runner
from common.config import (
    ANTHROPIC_API_KEY, SLEEP_SECONDS, SLEEP_SECONDS_FINMIND, SLEEP_SECONDS_MOPS, SLEEP_SECONDS_NEWS_DETAIL,
)
from crawler import producer as crawler_producer
from crawler import task as crawler_task
from predict import producer as predict_producer
from transform import producer as transform_producer


@dataclasses.dataclass(frozen=True)
class Step:
    """一步：build(start, end, refetch) 產生任務清單，送到 queue。
    needs_claude：要呼叫 Claude（沒有 API key 就不用做）。
    partial_ok：任務失敗也算這一步成功（AI 的步驟：失敗的那幾則記在 tw_stock.job_run，下一輪新聞線會再排；
    不要因為一則被拒答、Claude 一時連不上，就擋住後面的向量、卡片）。整批都失敗（至少 ALL_FAILED_MIN_JOBS 個）才算失敗。
    takes_daily：build 多收一個 daily（每天的股價線才是 True；注意累計名單只有最新一份，見 crawler.producer.build_notice_jobs）。"""
    build: typing.Callable[..., list[tuple]]
    queue: str
    sleep: float = 0.0
    needs_claude: bool = False
    partial_ok: bool = False
    takes_daily: bool = False


def ignore_refetch(build) -> typing.Callable[[str, str, bool], list[tuple]]:
    """只看期間的 build（transform、analyze、ai）：refetch 只有 crawler 用。"""
    return lambda start, end, refetch: build(start, end)


STEPS: dict[str, Step] = {
    # 股價線：證交所四步依序（後面要靠前面判斷那天是不是交易日，順序在 DAG 裡）
    "crawl_twse_calendar": Step(crawler_producer.build_calendar_jobs, "crawl_twse", SLEEP_SECONDS),
    "crawl_twse_stock_price": Step(crawler_producer.build_stock_price_jobs, "crawl_twse", SLEEP_SECONDS),
    "crawl_twse_punish": Step(crawler_producer.build_punish_jobs, "crawl_twse", SLEEP_SECONDS),
    "crawl_twse_notice": Step(crawler_producer.build_notice_jobs, "crawl_twse", SLEEP_SECONDS, takes_daily=True),
    "transform_twse": Step(ignore_refetch(transform_producer.build_twse_jobs), "transform"),
    "analyze": Step(ignore_refetch(analyze_producer.build_jobs), "analyze"),
    "predict": Step(ignore_refetch(predict_producer.build_jobs), "predict"),   # 只做最後一天：預測下一個交易日
    # 新聞線：觀測站（清單 → 全文 → 整理）、新聞（FinMind 清單 → 網頁 → 整理）兩條平行（DAG 裡）
    "crawl_mops_list": Step(crawler_producer.build_mops_jobs, "crawl_mops", SLEEP_SECONDS_MOPS),
    "crawl_mops_detail": Step(crawler_producer.build_detail_jobs, "crawl_mops", SLEEP_SECONDS_MOPS),
    "crawl_stock_news": Step(crawler_producer.build_stock_news_jobs, "crawl_finmind", SLEEP_SECONDS_FINMIND),
    "crawl_news_detail": Step(crawler_producer.build_news_detail_jobs, "crawl_news", SLEEP_SECONDS_NEWS_DETAIL),
    "transform_mops": Step(ignore_refetch(transform_producer.build_announcement_jobs), "transform"),
    "transform_stock_news": Step(ignore_refetch(transform_producer.build_stock_news_jobs), "transform"),
    # AI：全部送 ai 佇列（celery-ai 一次做一個），順序在 DAG 裡
    "ai_classify": Step(ignore_refetch(ai_producer.build_classify_jobs), "ai", needs_claude=True, partial_ok=True),
    "ai_summary": Step(ignore_refetch(ai_producer.build_summary_jobs), "ai", needs_claude=True, partial_ok=True),
    "ai_embed": Step(ignore_refetch(ai_producer.build_embed_jobs), "ai", partial_ok=True),
    "ai_story": Step(ignore_refetch(ai_producer.build_story_jobs), "ai"),   # 整段區間只有一個任務：失敗就是這一步失敗
    "ai_card": Step(ignore_refetch(ai_producer.build_card_jobs), "ai", needs_claude=True, partial_ok=True),
}


ALL_FAILED_MIN_JOBS = 3   # AI 的步驟：至少這麼多個、而且全部失敗，才算這一步失敗（金鑰過期、額度用完、模型載不起來：整批壞掉）


def schema_is_current() -> bool:
    """資料庫建表時用的 schema/*.sql 和現在的一樣嗎（雜湊值記在資料庫；還沒建過表也是「不一樣」）。
    每一步開始時都查：schema 改過還沒建，就不寫（用舊的表寫，欄位、VIEW 對不上）。
    這裡只查、不建表：建表會鎖住很多表，不能在別的步驟寫入時做，交給 docker compose 的 setup。"""
    return repository.applied_schema_hash() == repository.schema_hash()


def run_step(name: str, start: str, end: str, refetch: bool = False, daily: bool = False) -> int:
    """跑一步，回傳結束代碼（0 成功、1 失敗）。daily：每天的排程（--run-date）；回補是 False。"""
    step = STEPS[name]
    if step.needs_claude and not ANTHROPIC_API_KEY:
        print(f"沒設 ANTHROPIC_API_KEY，{name} 不用做")
        return 0
    if not schema_is_current():
        print("schema/*.sql 改過，資料庫還沒更新：先跑 wsl docker compose run --rm setup（建表、更新 VIEW），再重跑")
        return 1
    jobs = step.build(start, end, refetch, daily=daily) if step.takes_daily else step.build(start, end, refetch)
    if not jobs:
        print(f"{name}：沒有要做的")
        return 0
    failed = runner.run_jobs(jobs, sleep=step.sleep, queue=step.queue)
    print("\n失敗：", failed or "無")
    if failed and step.partial_ok and not (len(failed) == len(jobs) >= ALL_FAILED_MIN_JOBS):
        print(f"{len(failed)}/{len(jobs)} 個失敗：算這一步成功（失敗的下一輪再排，紀錄在 tw_stock.job_run）")
        return 0
    return 1 if failed else 0


def check_trading_day(day: str) -> int:
    """股價線的分岔：day 是不是交易日（crawler.task.day_status：日曆 ＋ 收盤行情；要在 crawl_twse_calendar、crawl_twse_stock_price 之後）。
    印一行 BRANCH=trading、closed 或 unknown（不知道：平日卻沒有收盤行情，例如颱風假還沒確認、證交所出狀況）；
    前面加 BRANCH=：DAG 找這一行，不怕之後還有別的輸出（例如套件的警告）。
    DAG 照這一行走：closed → skip_no_trading（不打證交所、不重試、不觸發新聞線）；trading、unknown → 照常往下（寧可多做）。"""
    status = crawler_task.day_status(day)
    print(f"{day} 是 {status}")
    print(f"BRANCH={status}")
    return 0


def taipei_day(timestamp: str) -> str:
    """Airflow 排定的時間（例如 2026-12-04 10:00:00+00:00）→ 台灣的那天 YYYYMMDD；空的（手動觸發、被別的 DAG 觸發）就是今天。

    >>> taipei_day("2026-12-04 10:00:00+00:00"), taipei_day("2026-12-04T16:30:00+00:00")
    ('20261204', '20261205')
    """
    if not timestamp:
        return date_utils.today_yyyymmdd()
    return datetime.datetime.fromisoformat(timestamp).astimezone(date_utils.TAIPEI).strftime("%Y%m%d")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="資料線的一步（Airflow 的 task 呼叫）")
    parser.add_argument("step", choices=[*STEPS, "check_trading_day"])
    parser.add_argument("--run-date", default=None, help="Airflow 排定的時間（ISO）；給了就是那天（台灣時間），空的是今天")
    parser.add_argument("--start", default=None, help="YYYYMMDD，預設今天")
    parser.add_argument("--end", default=None, help="YYYYMMDD，或 Airflow 給的時間（ISO，換成台灣的那天）；預設和 --start 一樣")
    parser.add_argument("--refetch", action="store_true", help="只有 crawler 用：已經抓完整的也重抓")
    args = parser.parse_args(argv)
    for name in ("start", "end"):   # YYYYMMDD 或 Airflow 給的時間（ISO）；打錯就清楚地說，不要丟一大串錯誤
        value = getattr(args, name)
        if not value:
            continue
        try:
            date_utils.parse_yyyymmdd_strict(value)   # 8 位數、真的有這一天
        except ValueError:
            try:
                setattr(args, name, taipei_day(value))   # Airflow 給的時間（ISO）
            except ValueError:
                parser.error(f"--{name} {value!r} 不是 YYYYMMDD（或 Airflow 給的時間）")
    if args.run_date is not None:
        args.start = args.end = taipei_day(args.run_date)
    args.start = args.start or date_utils.today_yyyymmdd()
    args.end = args.end or args.start
    if args.end < args.start:
        parser.error(f"--end {args.end} 早於 --start {args.start}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.step == "check_trading_day":
        return check_trading_day(args.end)
    print(f"===== {args.step} {args.start}～{args.end}{'（全部重抓）' if args.refetch else ''}", flush=True)
    return run_step(args.step, args.start, args.end, args.refetch, daily=args.run_date is not None)


if __name__ == "__main__":
    sys.exit(main())
