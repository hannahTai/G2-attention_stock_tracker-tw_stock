"""scripts/check_health.py：每天的檢查。備份檔放在 tmp_path，不碰真的資料庫、網站。"""
import datetime
import importlib.util
import os

import pytest

from common import date_utils
from common.config import PROJECT_ROOT

# scripts/ 不是套件，照檔案路徑載入
spec = importlib.util.spec_from_file_location("check_health", PROJECT_ROOT / "scripts" / "check_health.py")
check_health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_health)

NIGHT = datetime.datetime(2026, 11, 24, 22, 30)


def touch(path, when: datetime.datetime, text: str = ""):
    """建一個檔案，最後修改時間設成 when（台灣時間；電腦時區不是台北也一樣）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    stamp = when.replace(tzinfo=date_utils.TAIPEI).timestamp()
    os.utime(path, (stamp, stamp))
    return path


def test_stock_line_needs_todays_results_on_trading_days_after_the_last_retry():
    check = NIGHT.replace(hour=23, minute=0)   # tw_stock_health_check 的時間
    assert "股價線今天（11/24）沒有結果" in check_health.stock_line_problem(check, True, lambda day: False)
    assert check_health.stock_line_problem(check, False, lambda day: False) is None                    # 休市日
    assert check_health.stock_line_problem(NIGHT.replace(hour=20), True, lambda day: False) is None     # 還在等證交所公布
    assert check_health.stock_line_problem(check, True, lambda day: day == NIGHT.date()) is None        # 有今天的結果
    saturday = datetime.datetime(2026, 11, 21, 23, 0)                                                   # 週六補行交易日也要有
    assert "沒有結果" in check_health.stock_line_problem(saturday, True, lambda day: False)


def test_previous_trading_day_needs_its_results_too():
    """上一個交易日沒有結果也要報（那天 22:30 還沒好、之後才失敗的）；週末、休市日跳過。"""
    monday = datetime.date(2026, 11, 23)
    weekdays = lambda day: day.weekday() < 5   # noqa: E731
    assert check_health.previous_stock_day(datetime.date(2026, 11, 24), weekdays) == monday
    assert check_health.previous_stock_day(monday, weekdays) == datetime.date(2026, 11, 20)              # 跳過週末
    not_friday = lambda day: weekdays(day) and day != datetime.date(2026, 11, 20)   # noqa: E731
    assert check_health.previous_stock_day(monday, not_friday) == datetime.date(2026, 11, 19)
    makeup = datetime.date(2026, 11, 21)                                                                  # 週六補行交易
    assert check_health.previous_stock_day(monday, lambda day: weekdays(day) or day == makeup) == makeup
    assert "股價線 11/23 沒有結果" in check_health.previous_day_problem(monday, lambda day: False)
    assert check_health.previous_day_problem(monday, lambda day: True) is None   # 有那天的結果（包含回補補好的）
    assert check_health.previous_day_problem(None) is None


def test_news_line_must_have_fetched_news_lists_recently():
    check = NIGHT.replace(hour=23, minute=0)
    assert check_health.news_line_problem(check, datetime.datetime(2026, 11, 24, 20, 3)) is None       # 20:00 那輪抓了
    assert "超過 4 小時" in check_health.news_line_problem(check, datetime.datetime(2026, 11, 24, 17, 5))   # 20:00 那輪沒抓到
    assert check_health.news_line_problem(NIGHT.replace(hour=7), datetime.datetime(2026, 11, 23, 23, 5)) is None   # 早上第一輪以前不看


def test_backup_must_be_recent(tmp_path):
    assert "找不到備份" in check_health.backup_problem(NIGHT, tmp_path)
    touch(tmp_path / "tw_stock_20261122_233000.sql.gz", datetime.datetime(2026, 11, 22, 23, 30))   # 週日的（週末也備份）
    assert check_health.backup_problem(datetime.datetime(2026, 11, 23, 22, 30), tmp_path) is None   # 週一晚上：前一天的，還可以
    assert "太久沒備份" in check_health.backup_problem(NIGHT, tmp_path)                             # 週二晚上：週一沒備份


def test_cloud_sql_skips_the_backup_check(monkeypatch):
    """雲端：Cloud SQL 自己備份，每天的檢查不看備份檔。"""
    monkeypatch.setattr(check_health, "CLOUD_SQL_BACKUP", True)
    monkeypatch.setattr(check_health, "backup_problem", lambda now: pytest.fail("不該查備份"))
    for name in ("is_trading_day", "previous_stock_day", "calendar_problem", "previous_day_problem",
                 "stock_line_problem", "news_line_problem"):
        monkeypatch.setattr(check_health, name, lambda *args: None)
    monkeypatch.setattr(check_health, "site_problems", lambda: [])
    assert check_health.find_problems(NIGHT) == []


def test_find_problems_keeps_checking_when_the_database_is_down(monkeypatch):
    def down(day):
        raise ConnectionError("連不上")
    monkeypatch.setattr(check_health, "is_trading_day", down)
    monkeypatch.setattr(check_health, "previous_day_problem", lambda previous: None)
    monkeypatch.setattr(check_health, "stock_line_problem", lambda now, trading: f"股價線 trading={trading}")
    monkeypatch.setattr(check_health, "news_line_problem", lambda now: None)
    monkeypatch.setattr(check_health, "backup_problem", lambda now: None)
    monkeypatch.setattr(check_health, "site_problems", lambda: ["網頁沒回應"])
    monkeypatch.setattr(check_health, "calendar_problem", down)   # 查到一半出錯：記成一個問題，其他照查
    assert check_health.find_problems(NIGHT) == ["資料庫連不上：ConnectionError", "開休市日期的檢查出錯：ConnectionError",
                                                 "股價線 trading=True", "網頁沒回應"]


def test_main_exits_1_and_notifies_only_with_problems(monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(check_health, "notify", lambda title, lines: sent.append((title, lines)))
    monkeypatch.setattr(check_health, "find_problems", lambda now: [])
    monkeypatch.setattr("sys.argv", ["check_health.py", "--notify"])
    check_health.main()
    assert "沒有問題" in capsys.readouterr().out and sent == []
    monkeypatch.setattr(check_health, "find_problems", lambda now: ["備份太舊"])
    with pytest.raises(SystemExit) as exit_info:
        check_health.main()
    assert exit_info.value.code == 1 and sent == [("注意股：有 1 個問題", ["備份太舊"])]
