"""每天檢查一次資料線的結果、網站、備份有沒有問題；有問題結束代碼 1。

    uv run python scripts/check_health.py            # 檢查，結果印出來
    uv run python scripts/check_health.py --notify   # 有問題就跳 Windows 通知（在 Windows 上手動跑時用）

排程：Airflow 的 tw_stock_health_check 每天 23:00 跑（失敗就是那個 task 失敗，Airflow 畫面上看得到）。
排程有沒有跑、哪一步失敗，看 Airflow；這裡查的是結果：
1. 股價線：今天是交易日（不是週末、休市日；週六的補行交易日也算）、過了 22:50，規則引擎就要有今天的結果（app_progress 有今天）；
   上一個交易日也要有（那天檢查時還沒好、之後才失敗的，隔天補報）
2. 新聞線：最近 NEWS_LINE_MAX_GAP（4 小時）內有成功抓到 FinMind 的新聞清單。新聞線每一輪都會重抓當天的清單
   （當天還沒過完，清單還會變），所以太久沒有＝新聞線沒在跑（Airflow 停了、新聞線一直失敗、FinMind 的 token 過期）。
   不看新聞線有沒有任務失敗：新聞網站常擋，幾乎每輪都有幾則失敗，看那個會天天誤報
3. 網站：資料 API 的 /health 回 ok（資料庫連得上）、網頁打得開
4. 備份：最新一份在 1.5 天內（每天 23:30 備份；23:00 檢查時看到的是前一天晚上的，少備份一天就超過）。
   雲端（CLOUD_SQL_BACKUP=1）不查：Cloud SQL 每天自己備份
只讀資料庫、備份資料夾、打網址，不改任何東西。
"""
import argparse
import base64
import datetime
import os
import pathlib
import subprocess
import xml.sax.saxutils

import requests

from common import api_auth, date_utils, repository
from common.config import API_URL, BACKUP_DIR, CLOUD_SQL_BACKUP, DB_NAME
from crawler import client as crawler_client

WEB_URL = os.environ.get("WEB_URL", "http://127.0.0.1:8502")

STOCK_LINE_DONE_BY = datetime.time(22, 50)   # 股價線平常 22:00 多一點跑完（處置股最晚重試到 22:0x），還沒有結果＝今天沒成功
BACKUP_MAX_AGE = datetime.timedelta(days=1, hours=12)
NEWS_LINE_MAX_GAP = datetime.timedelta(hours=4)     # 新聞線每 3 小時一輪（08～23 點），多留一小時


def file_time(path: pathlib.Path) -> datetime.datetime:
    """檔案最後修改的時間（台灣時間，不帶時區；和 main() 的 now 一樣）。"""
    return datetime.datetime.fromtimestamp(path.stat().st_mtime, date_utils.TAIPEI).replace(tzinfo=None)


def is_trading_day(day: datetime.date) -> bool:
    """這天應該有交易：和 crawler 同一個規則（crawler.client.should_trade；開休市日期上寫休市的沒有、週末的補行交易有）。"""
    known = repository.query_rows("SELECT 1 FROM tw_stock.stage_holiday WHERE EXTRACT(YEAR FROM holiday_date) = :y LIMIT 1",
                                  {"y": day.year})
    if not known:   # 那一年的開休市日期還沒抓到：不知道（例如春節），當成不是交易日，不要誤報
        return False
    rows = repository.query_rows("SELECT holiday_name FROM tw_stock.stage_holiday WHERE holiday_date = :d", {"d": day})
    ymd = date_utils.to_yyyymmdd(day)
    closed = {ymd for row in rows if not date_utils.holiday_is_trading(row.holiday_name)}
    open_ = {ymd for row in rows if date_utils.holiday_is_trading(row.holiday_name)}
    return crawler_client.should_trade(ymd, closed, open_)


def stock_line_problem(now: datetime.datetime, trading: bool, done=None) -> str | None:
    """今天是交易日、過了 STOCK_LINE_DONE_BY，規則引擎卻沒有今天的結果：股價線今天沒成功（看 Airflow 的 tw_stock_stock_line）。"""
    done = done or has_results
    if not trading or now.time() < STOCK_LINE_DONE_BY:   # 股價線每天都排，週六的補行交易日也要有
        return None
    if done(now.date()):
        return None
    return f"股價線今天（{now:%m/%d}）沒有結果（app_progress 沒有今天），看 Airflow 的 tw_stock_stock_line"


def latest_news_fetch() -> datetime.datetime | None:
    """最近一次成功抓到 FinMind 新聞清單的時間（raw_stock_news.fetched_at，台灣時間）；一次都沒有是 None。"""
    return repository.query_rows("SELECT MAX(fetched_at) AS latest FROM tw_stock.raw_stock_news WHERE ok", {})[0].latest


def news_line_problem(now: datetime.datetime, latest=None) -> str | None:
    """新聞線太久沒有成功抓到新聞清單（見最上面的說明）。早上第一輪（08:00）以前不看：前一天 23:00 那輪到現在本來就隔很久。"""
    if now.time() < datetime.time(8, 30):
        return None
    latest = latest_news_fetch() if latest is None else latest
    if latest is None:
        return "新聞線還沒抓過新聞清單（raw_stock_news 沒有成功的）"
    if now - latest > NEWS_LINE_MAX_GAP:
        hours = NEWS_LINE_MAX_GAP.seconds // 3600
        return f"新聞線最後一次抓到新聞清單是 {latest:%m/%d %H:%M}，超過 {hours} 小時：看 Airflow 的 tw_stock_news_line"
    return None


def backup_problem(now: datetime.datetime, backup_dir: pathlib.Path = BACKUP_DIR) -> str | None:
    """最新一份備份太舊（或一份都沒有）。"""
    latest = max(backup_dir.glob(f"{DB_NAME}_*.sql.gz"), key=lambda path: path.stat().st_mtime, default=None)   # 和 backup_db.py 同樣的檔名
    if latest is None:
        return f"找不到備份（{backup_dir}）"
    written = file_time(latest)
    if now - written > BACKUP_MAX_AGE:
        return f"最新的備份是 {written:%m/%d %H:%M}，太久沒備份了，看 Airflow 的 tw_stock_backup"
    return None


def site_problems() -> list[str]:
    """資料 API 的 /health 要回 ok（資料庫連得上）、網頁要打得開。"""
    problems = []
    try:
        health = requests.get(f"{API_URL}/health", headers=api_auth.headers(), timeout=10).json()
        if health.get("status") != "ok":
            problems.append(f"資料 API 連不上資料庫（{API_URL}/health 回 {health}）")
    except (requests.RequestException, ValueError, api_auth.AuthError) as e:
        problems.append(f"資料 API 沒回應（{API_URL}）：{type(e).__name__}")
    try:
        status = requests.get(WEB_URL, timeout=10).status_code
        if status != 200:
            problems.append(f"網頁打不開（{WEB_URL} 回 HTTP {status}）")
    except requests.RequestException as e:
        problems.append(f"網頁沒回應（{WEB_URL}）：{type(e).__name__}")
    return problems


def previous_stock_day(today: datetime.date, is_trading=None) -> datetime.date | None:
    """今天以前最近一個交易日（包含週六的補行交易日）；往前 14 天都沒有為 None。"""
    is_trading = is_trading or is_trading_day
    for back in range(1, 15):
        day = today - datetime.timedelta(days=back)
        if is_trading(day):
            return day
    return None


def has_results(day: datetime.date) -> bool:
    """規則引擎算出這天的還差幾次了嗎（app_progress 有這天）：回補（不放記號）補好的也算。"""
    return bool(repository.query_rows("SELECT 1 FROM tw_stock.app_progress WHERE trade_date = :d LIMIT 1", {"d": day}))


def previous_day_problem(previous: datetime.date | None, done=has_results) -> str | None:
    """上一個交易日規則引擎沒有那天的結果：那天的股價線沒成功（回補補好的不算）。
    那天 23:00 檢查時還沒好、之後才失敗的，在這裡補報；那天已經報過、還沒補的，會再提醒一次。"""
    if previous is None or done(previous):
        return None
    return f"股價線 {previous:%m/%d} 沒有結果（app_progress 沒有那天），看 Airflow 的 tw_stock_stock_line"


def calendar_problem(day: datetime.date) -> str | None:
    """那一年的開休市日期還沒抓到（stage_holiday 沒有那一年）：不知道哪天是交易日，股價線的檢查等於關掉了，要說。"""
    known = repository.query_rows("SELECT 1 FROM tw_stock.stage_holiday WHERE EXTRACT(YEAR FROM holiday_date) = :y LIMIT 1",
                                  {"y": day.year})
    return None if known else f"還沒有 {day.year} 年的開休市日期（stage_holiday）：股價線有沒有成功沒辦法檢查"


def find_problems(now: datetime.datetime) -> list[str]:
    """每一項都查，回傳有問題的（沒有就是空的）。某一項查到一半出錯（例如資料庫剛好重啟）也算一個問題，其他照查。
    股價線看今天和上一個交易日：今天的還沒好的，下一次檢查會從上一個交易日看到結果。"""
    try:
        trading = is_trading_day(now.date())
        previous = previous_stock_day(now.date())
    except Exception as e:   # 資料庫連不上：當成交易日照樣查（寧可多通知）
        trading, previous = now.weekday() < 6, None   # 週六可能是補行交易日
        problems = [f"資料庫連不上：{type(e).__name__}"]
    else:
        problems = []
    checks = (("開休市日期", lambda: calendar_problem(now.date())), ("上一個交易日", lambda: previous_day_problem(previous)),
              ("股價線", lambda: stock_line_problem(now, trading)), ("新聞線", lambda: news_line_problem(now)),
              *(() if CLOUD_SQL_BACKUP else (("備份", lambda: backup_problem(now)),)), ("網站", lambda: site_problems()))
    for name, check in checks:
        try:
            result = check()
        except Exception as e:   # 一項出錯不要讓整個檢查停掉（停掉就不會跳通知）
            result = f"{name}的檢查出錯：{type(e).__name__}"
        problems += result if isinstance(result, list) else [result]
    return [p for p in problems if p]


def toast_script(title: str, lines: list[str]) -> str:
    """跳 Windows 通知的 PowerShell 指令（用 PowerShell 的身分發，不用另外裝套件）。

    >>> "&lt;b&gt;" in toast_script("t", ["<b>"])
    True
    """
    text = "".join(f"<text>{xml.sax.saxutils.escape(s)}</text>" for s in [title, *lines][:3])   # 通知最多顯示三行
    text = text.replace("'", "''")   # 放進 PowerShell 的 '…' 字串：單引號要寫兩個
    app_id = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
    return (
        "$ProgressPreference = 'SilentlyContinue';"   # 不印「Preparing modules」的進度
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$xml.LoadXml('<toast><visual><binding template=\"ToastGeneric\">{text}</binding></visual></toast>');"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app_id}')"
        ".Show([Windows.UI.Notifications.ToastNotification]::new($xml))")


def notify(title: str, lines: list[str]) -> None:
    """跳 Windows 通知。中文用 -EncodedCommand（UTF-16）傳，不會變亂碼；在 Windows 或 WSL 裡都叫 powershell.exe。
    跳不出來（不是 Windows、沒登入）就算了，結果照樣印在 log。"""
    encoded = base64.b64encode(toast_script(title, lines).encode("utf-16-le")).decode("ascii")
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                       check=False, timeout=30, capture_output=True)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"（通知跳不出來：{type(e).__name__}）")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--notify", action="store_true", help="有問題就跳 Windows 通知")
    args = parser.parse_args()
    now = date_utils.now().replace(tzinfo=None)
    problems = find_problems(now)
    if not problems:
        print(f"{now:%m/%d %H:%M} 檢查完，沒有問題")
        return
    print(f"{now:%m/%d %H:%M} 有 {len(problems)} 個問題：")
    for problem in problems:
        print(f"- {problem}")
    if args.notify:
        notify(f"注意股：有 {len(problems)} 個問題", problems)
    raise SystemExit(1)


if __name__ == "__main__":
    main()
