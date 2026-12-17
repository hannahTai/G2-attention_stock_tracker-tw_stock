"""日期工具：台北時間的今天、YYYYMMDD 字串、民國轉西元、日期區間。"""
import datetime
import re
import zoneinfo

import pandas as pd

DATE_FMT = "%Y%m%d"                        # 例如 20261106
TAIPEI = zoneinfo.ZoneInfo("Asia/Taipei")  # 「今天」以台北時間為準，不受機器時區影響


# ---------- 今天 ----------
def now() -> datetime.datetime:
    return datetime.datetime.now(TAIPEI)


def today() -> datetime.date:
    return now().date()


def today_yyyymmdd() -> str:
    """今天的日期字串，例如 "20261113"。"""
    return to_yyyymmdd(today())


def to_yyyymmdd(day: datetime.date) -> str:
    """
    >>> to_yyyymmdd(datetime.date(2026, 11, 13))
    '20261113'
    """
    return day.strftime(DATE_FMT)


def parse_yyyymmdd(text: str) -> datetime.date:
    """
    >>> parse_yyyymmdd("20261113")
    datetime.date(2026, 11, 13)
    """
    return datetime.datetime.strptime(text, DATE_FMT).date()


def parse_yyyymmdd_strict(text: str) -> datetime.date:
    """網址上的日期：只接受 8 位數字（parse_yyyymmdd 也收 2026111 這種少一位的），其他寫法、不存在的日子丟 ValueError。

    >>> parse_yyyymmdd_strict("20261110")
    datetime.date(2026, 11, 10)
    >>> parse_yyyymmdd_strict("2026-11-10")
    Traceback (most recent call last):
    ValueError: 日期要寫成 8 位數字，例如 20261120
    """
    if not re.fullmatch(r"\d{8}", text):
        raise ValueError("日期要寫成 8 位數字，例如 20261120")
    return parse_yyyymmdd(text)   # 20261131 這種不存在的日子也會丟 ValueError


# ---------- 民國 ----------
def roc_to_date(text: str) -> datetime.date:
    """民國日期 → date，分隔符號不拘。

    >>> roc_to_date("115.11.06"), roc_to_date("115年11月6日")
    (datetime.date(2026, 11, 6), datetime.date(2026, 11, 6))
    """
    y, m, d = re.findall(r"\d+", text)
    return datetime.date(int(y) + 1911, int(m), int(d))


def next_trading_days(day: datetime.date, calendar: dict[datetime.date, bool], holidays: set[datetime.date], count: int,
                      open_days: set[datetime.date] = frozenset()) -> list[datetime.date]:
    """day 之後的 count 個交易日。交易日曆上有的日子照實際（calendar：日期 → 有沒有交易，含已知沒交易的颱風假）；
    日曆上沒有的（還沒發生，或那天的市場成交還沒抓到）推算：週一～五、扣掉休市日（holidays），加上週末補行交易的（open_days）。
    規則引擎推算出關日（analyze/engine.py 的 add_future_days）、統計頁的未來幾日（api/queries.py）、
    預測的目標日（predict/task.py）都用這個，三個地方的「下一個交易日」才會一樣。

    >>> d = datetime.date
    >>> cal = {d(2026, 11, 23): True, d(2026, 11, 24): False}                  # 11/24 颱風沒交易（實際）
    >>> next_trading_days(d(2026, 11, 20), cal, {d(2026, 11, 26)}, 3)            # 11/25 日曆上還沒有：推算；11/26 休市
    [datetime.date(2026, 11, 23), datetime.date(2026, 11, 25), datetime.date(2026, 11, 27)]
    >>> next_trading_days(d(2026, 11, 20), {}, set(), 2, open_days={d(2026, 11, 21)})   # 11/21 週六補行交易
    [datetime.date(2026, 11, 21), datetime.date(2026, 11, 23)]
    """
    result, d = [], day
    while len(result) < count:
        d += datetime.timedelta(days=1)
        if calendar[d] if d in calendar else ((d.weekday() < 5 or d in open_days) and d not in holidays):
            result.append(d)
    return result


def holiday_is_trading(name: str) -> bool:
    """證交所開休市日期上的一列，那天有沒有交易：名稱是「…交易日」的（開始交易日、最後交易日、補行交易日）有，
    其他（國定假日、「市場無交易，僅辦理結算交割作業」）沒有。crawler 判斷交易日、analyze 推算未來的營業日都用這個。

    >>> holiday_is_trading("國曆新年開始交易日"), holiday_is_trading("中華民國開國紀念日")
    (True, False)
    """
    return name.strip().endswith("交易日")


def holiday_sets(rows) -> tuple[set[datetime.date], set[datetime.date]]:
    """證交所開休市日期的 (日期, 名稱) → (休市的, 有交易的)，給 next_trading_days 的 holidays、open_days。

    >>> holiday_sets([(datetime.date(2026, 1, 1), "中華民國開國紀念日"), (datetime.date(2026, 2, 7), "補行交易日")])
    ({datetime.date(2026, 1, 1)}, {datetime.date(2026, 2, 7)})
    """
    closed, open_days = set(), set()
    for day, name in rows:
        (open_days if holiday_is_trading(name) else closed).add(day)
    return closed, open_days


def to_roc(day: datetime.date, sep: str) -> str:
    """date → 民國日期，月日補 0（證交所的寫法）。

    >>> to_roc(datetime.date(2026, 11, 3), "."), to_roc(datetime.date(2026, 11, 3), "/")
    ('115.11.03', '115/11/03')
    """
    return f"{day.year - 1911}{sep}{day.month:02d}{sep}{day.day:02d}"


def roc_date_in(text: str) -> datetime.date | None:
    """文字裡第一個「115年11月12日」這種日期；沒有就回傳 None。

    >>> roc_date_in("115年11月12日 公布注意累計次數…"), roc_date_in("沒有日期")
    (datetime.date(2026, 11, 12), None)
    """
    found = re.search(r"\d+年\d+月\d+日", text)
    return roc_to_date(found.group()) if found else None


def roc_to_dates(s: pd.Series) -> pd.Series:
    """roc_to_date 的整欄版（比逐筆轉換快）。

    >>> roc_to_dates(pd.Series(["115.11.06", "*115/10/01"])).tolist()
    [datetime.date(2026, 11, 6), datetime.date(2026, 10, 1)]
    """
    ymd = s.str.extract(r"(\d+)\D+(\d+)\D+(\d+)").astype(int)
    return pd.to_datetime(pd.DataFrame({"year": ymd[0] + 1911, "month": ymd[1], "day": ymd[2]})).dt.date


def roc_compact_to_yyyymmdd(roc: str) -> str:
    """民國年月日連寫（觀測站的 enterDate）→ YYYYMMDD。後 4 碼是月日，前面是民國年（2 或 3 碼）。

    >>> roc_compact_to_yyyymmdd("1151102"), roc_compact_to_yyyymmdd("991231")
    ('20261102', '20101231')
    """
    return f"{int(roc[:-4]) + 1911}{roc[-4:]}"


def yyyymmdd_to_roc_compact(text: str) -> str:
    """
    >>> yyyymmdd_to_roc_compact("20261102")
    '1151102'
    """
    return f"{int(text[:4]) - 1911}{text[4:]}"


def roc_compact_to_dates(s: pd.Series) -> pd.Series:
    """roc_compact_to_yyyymmdd 的整欄版，轉成 date。

    >>> roc_compact_to_dates(pd.Series(["1151102", "991231"])).tolist()
    [datetime.date(2026, 11, 2), datetime.date(2010, 12, 31)]
    """
    return pd.to_datetime(s.map(roc_compact_to_yyyymmdd), format=DATE_FMT).dt.date


# ---------- 區間 ----------
def dates_between(start: str, end: str) -> list[str]:
    """start～end（YYYYMMDD）的每一天。

    >>> dates_between("20261112", "20261113")
    ['20261112', '20261113']
    """
    return pd.date_range(start, end).strftime(DATE_FMT).tolist()


def months_between(start: str, end: str) -> list[str]:
    """start～end（YYYYMMDD）經過的每個月。

    >>> months_between("20261230", "20270102")
    ['202612', '202701']
    """
    return pd.period_range(pd.Timestamp(start), pd.Timestamp(end), freq="M").strftime("%Y%m").tolist()


def prev_month(month_yyyymm: str) -> str:
    """上個月，跨年也對；傳 YYYYMMDD 也可以（只看前 6 碼）。

    >>> prev_month("202611"), prev_month("20260115")
    ('202610', '202512')
    """
    return (pd.Period(f"{month_yyyymm[:4]}-{month_yyyymm[4:6]}", "M") - 1).strftime("%Y%m")


def days_before(date_yyyymmdd: str, days: int) -> str:
    """往前 days 天（YYYYMMDD），跨月、跨年也對。

    >>> days_before("20261103", 7)
    '20261027'
    """
    return to_yyyymmdd(parse_yyyymmdd(date_yyyymmdd) - datetime.timedelta(days=days))


def holiday_years(start: str, end: str) -> list[int]:
    """要抓、要整理哪幾年的開休市日期：期間經過的年份；期間到了 11 月以後，再加下一年。

    證交所 11 月起公布下一年的開休市日期。年底算「若再列注意」的處置日期會推到明年，要有明年的休市日。
    >>> holiday_years("20261001", "20261031"), holiday_years("20261001", "20261119")
    ([2026], [2026, 2027])
    """
    years = {int(m[:4]) for m in months_between(start, end)}
    if int(end[4:6]) >= 11:
        years.add(int(end[:4]) + 1)
    return sorted(years)
