"""producer 層（轉換）：決定這一輪要整理哪些 raw。raw → stage。

任務清單的每一項是 (任務函式, 參數 dict)，例如 (task.transform_notice, {"date_yyyymmdd": "20261113"})；
build_twse_jobs（股價線）、build_announcement_jobs、build_stock_news_jobs（新聞線的兩條）各是資料線的一步（pipeline/steps.py、dags/）。
範圍跟 crawler 抓的一樣；任務之間互不依賴，一個失敗不影響其他任務。
raw 沒抓到（crawler 失敗）的任務會自己跳過，不算失敗；要不要算進度由 analyze 檢查。
"""

from common import repository
from common.date_utils import dates_between, holiday_years, months_between, prev_month
from crawler import producer as crawler_producer
from transform import task, transformer


def build_jobs(start: str, end: str) -> list[tuple]:
    """全部的任務清單（兩條線的都有）：[(任務函式, 參數 dict), ...]。測試、手動檢查用；資料線的每一步各用自己的 build_xxx_jobs。"""
    return build_twse_jobs(start, end) + build_announcement_jobs(start, end) + build_stock_news_jobs(start, end)


def build_twse_jobs(start: str, end: str) -> list[tuple]:
    """股價線：證交所的（注意股、處置股、注意累計名單、收盤行情、市場成交、開休市日期、公司清單）。"""
    days = dates_between(start, end)
    months = months_between(start, end)
    jobs = [(task.transform_notice, {"date_yyyymmdd": d}) for d in days]
    jobs += [(task.transform_punish, {"date_yyyymmdd": d}) for d in days]
    jobs += [(task.transform_punish_watchlist, {"date_yyyymmdd": d}) for d in days]
    jobs += [(task.transform_stock_price, {"date_yyyymmdd": d}) for d in days]
    jobs += [(task.transform_market_daily, {"month_yyyymm": m}) for m in months]
    jobs += [(task.transform_holiday, {"year": y}) for y in holiday_years(start, end)]   # 11 月起也整理下一年
    jobs += [(task.transform_company, {"date_yyyymmdd": end})]                    # 只用最新一份
    return jobs


def build_announcement_jobs(start: str, end: str) -> list[tuple]:
    """新聞線的觀測站那條：重大訊息（清單、全文）。和新聞那條分開，觀測站抓完就能整理、接著做公告分類，不用等新聞網頁抓完。"""
    months = months_between(start, end)
    announcement_months = set(months) | {prev_month(m) for m in months}   # 重大訊息查當月和上個月
    jobs = []
    for key in repository.list_raw_keys("announcement"):                    # 例如 1303_202611
        stock_id, month_yyyymm = key.split("_")
        if month_yyyymm in announcement_months:
            jobs.append((task.transform_announcement,
                         {"stock_id": stock_id, "year": int(month_yyyymm[:4]), "month": int(month_yyyymm[4:])}))
    # 全文用輸入日期找：輸入日期可能比發言日期早（5/29 輸入、6/1 發言），所以再往前多看一個月
    detail_months = announcement_months | {prev_month(m) for m in announcement_months}
    for key in repository.list_raw_keys("announcement_detail"):              # 例如 9908_20261102_1
        stock_id, enter_yyyymmdd, serial_number = key.split("_")
        if enter_yyyymmdd[:6] in detail_months:
            jobs.append((task.transform_announcement_detail,
                         {"stock_id": stock_id, "enter_yyyymmdd": enter_yyyymmdd, "serial_number": int(serial_number)}))
    return jobs


def build_stock_news_jobs(start: str, end: str) -> list[tuple]:
    """新聞線的新聞那條：FinMind 新聞清單、新聞網頁。"""
    jobs = []
    # 新聞：和 crawler 同一個範圍（每天被關注的上市公司，那天和往前 NEWS_LOOKBACK_DAYS 天）、有抓到的。
    # 不是區間內所有的 raw：一次性的回補（例如全部上市公司的新聞）自己整理，不要每天的資料線跟著重做好幾千份
    fetched_news = set(repository.list_raw_keys("stock_news"))
    news_keys = [key for key in (f"{s}_{d}" for s, d in crawler_producer.stock_news_targets(start, end))   # 例如 2330_20261120
                 if key in fetched_news]
    for key in news_keys:
        stock_id, date_yyyymmdd = key.split("_")
        jobs.append((task.transform_stock_news, {"stock_id": stock_id, "date_yyyymmdd": date_yyyymmdd}))
    # 新聞網頁：這些新聞裡有抓到網頁的（raw_news_detail 的 key 是 news_id）
    pages = set(repository.list_raw_keys("news_detail"))
    news_ids = {i for raw in repository.read_raws("stock_news", news_keys) for i in transformer.stock_news_ids(raw)}
    jobs += [(task.transform_news_detail, {"news_id": i}) for i in sorted(news_ids & pages)]
    return jobs
