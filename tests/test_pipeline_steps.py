"""pipeline/steps.py：資料線的每一步（Airflow 的 task 呼叫）。不連資料庫、不送 Celery。"""
import pytest

from pipeline import steps


@pytest.fixture
def sent(monkeypatch):
    """記下每一步送了什麼、送到哪個佇列（不真的執行）；建表檢查跳過。"""
    calls = []
    monkeypatch.setattr(steps, "schema_is_current", lambda: True)
    monkeypatch.setattr(steps.runner, "run_jobs", lambda jobs, sleep, queue: calls.append((jobs, queue)) or [])
    return calls


@pytest.mark.parametrize(("name", "queue"), [
    ("crawl_twse_calendar", "crawl_twse"), ("crawl_twse_notice", "crawl_twse"),
    ("crawl_mops_list", "crawl_mops"), ("crawl_mops_detail", "crawl_mops"),
    ("crawl_stock_news", "crawl_finmind"), ("crawl_news_detail", "crawl_news"),
    ("transform_twse", "transform"), ("transform_mops", "transform"), ("transform_stock_news", "transform"), ("analyze", "analyze"),
    ("ai_classify", "ai"), ("ai_summary", "ai"), ("ai_embed", "ai"), ("ai_story", "ai"), ("ai_card", "ai"),
])
def test_each_step_sends_its_jobs_to_its_queue(monkeypatch, sent, name, queue):
    monkeypatch.setattr(steps, "ANTHROPIC_API_KEY", "key")
    monkeypatch.setitem(steps.STEPS, name, steps.dataclasses.replace(steps.STEPS[name], build=lambda s, e, r, **kw: [(name, s, e, r)]))
    assert steps.run_step(name, "20261120", "20261121", refetch=True) == 0
    assert sent == [([(name, "20261120", "20261121", True)], queue)]


def test_twse_steps_use_their_named_builders(sent, monkeypatch):
    """證交所的四步各用自己的 build（只查自己要的來源）；注意股那一步多收 daily（每天的股價線才抓注意累計名單）。"""
    names = {"crawl_twse_calendar": "build_calendar_jobs", "crawl_twse_stock_price": "build_stock_price_jobs",
             "crawl_twse_punish": "build_punish_jobs", "crawl_twse_notice": "build_notice_jobs"}
    assert {name: steps.STEPS[name].build.__name__ for name in names} == names
    calls = []
    monkeypatch.setitem(steps.STEPS, "crawl_twse_notice", steps.dataclasses.replace(
        steps.STEPS["crawl_twse_notice"], build=lambda s, e, r, daily: calls.append(daily) or ["job"]))
    steps.main(["crawl_twse_notice", "--run-date", "2026-12-04 10:00:00+00:00"])
    steps.main(["crawl_twse_notice", "--start", "20261204"])
    assert calls == [True, False]   # --run-date（每天的排程）才是 daily


def test_failed_jobs_exit_1_and_nothing_to_do_exits_0(monkeypatch):
    monkeypatch.setattr(steps, "schema_is_current", lambda: True)
    monkeypatch.setattr(steps.runner, "run_jobs", lambda jobs, sleep, queue: ["bad()"])
    monkeypatch.setitem(steps.STEPS, "analyze", steps.dataclasses.replace(steps.STEPS["analyze"], build=lambda s, e, r: ["job"]))
    assert steps.run_step("analyze", "20261120", "20261120") == 1
    monkeypatch.setitem(steps.STEPS, "analyze", steps.dataclasses.replace(steps.STEPS["analyze"], build=lambda s, e, r: []))
    assert steps.run_step("analyze", "20261120", "20261120") == 0   # 沒有要做的：成功（後面的 task 照常跑）


def test_ai_steps_succeed_even_with_failed_jobs(monkeypatch):
    """AI 的步驟：有任務失敗也算成功（不擋後面的向量、卡片；失敗的下一輪再排）。抓資料、整理的步驟一個失敗就失敗。"""
    monkeypatch.setattr(steps, "schema_is_current", lambda: True)
    monkeypatch.setattr(steps, "ANTHROPIC_API_KEY", "key")
    monkeypatch.setattr(steps.runner, "run_jobs", lambda jobs, sleep, queue: jobs[:1])   # 第一個失敗
    for name in ("ai_summary", "transform_twse"):
        monkeypatch.setitem(steps.STEPS, name, steps.dataclasses.replace(steps.STEPS[name], build=lambda s, e, r: ["a", "b"]))
    assert steps.run_step("ai_summary", "20261120", "20261120") == 0
    assert steps.run_step("transform_twse", "20261120", "20261120") == 1
    monkeypatch.setitem(steps.STEPS, "ai_summary", steps.dataclasses.replace(steps.STEPS["ai_summary"], build=lambda s, e, r: ["a"]))
    assert steps.run_step("ai_summary", "20261120", "20261120") == 0   # 唯一的一則失敗（例如被拒答）也不擋卡片
    monkeypatch.setattr(steps.runner, "run_jobs", lambda jobs, sleep, queue: list(jobs))   # 全部失敗
    three = steps.dataclasses.replace(steps.STEPS["ai_summary"], build=lambda s, e, r: ["a", "b", "c"])
    monkeypatch.setitem(steps.STEPS, "ai_summary", three)
    assert steps.run_step("ai_summary", "20261120", "20261120") == 1   # 整批都失敗（金鑰過期、額度用完）：算失敗


@pytest.mark.parametrize("name", ["ai_classify", "ai_summary", "ai_card"])
def test_claude_steps_do_nothing_without_api_key(monkeypatch, sent, name):
    """要呼叫 Claude 的步驟沒有 API key：成功（後面的步驟照常），什麼都不送。"""
    monkeypatch.setattr(steps, "ANTHROPIC_API_KEY", "")
    assert steps.run_step(name, "20261120", "20261120") == 0
    assert sent == []


def test_embed_and_story_run_without_api_key(monkeypatch, sent):
    monkeypatch.setattr(steps, "ANTHROPIC_API_KEY", "")
    for name in ("ai_embed", "ai_story"):
        monkeypatch.setitem(steps.STEPS, name, steps.dataclasses.replace(steps.STEPS[name], build=lambda s, e, r: ["job"]))
        assert steps.run_step(name, "20261120", "20261120") == 0
    assert [queue for _, queue in sent] == ["ai", "ai"]


def test_every_step_refuses_to_write_when_schema_changed(monkeypatch):
    """schema/*.sql 改過、資料庫還沒更新：每一步都不寫，結束代碼 1（不會用舊的表寫）。"""
    calls = []
    monkeypatch.setattr(steps.repository, "schema_hash", lambda: "new")
    monkeypatch.setattr(steps.repository, "applied_schema_hash", lambda: "old")
    monkeypatch.setattr(steps.runner, "run_jobs", lambda *a, **kw: calls.append(a) or [])
    assert steps.run_step("analyze", "20261120", "20261120") == 1
    assert calls == []
    monkeypatch.setattr(steps.repository, "applied_schema_hash", lambda: "new")
    assert steps.schema_is_current()


def test_args_default_to_today_and_end_follows_start(monkeypatch):
    monkeypatch.setattr(steps.date_utils, "today_yyyymmdd", lambda: "20261120")
    args = steps.parse_args(["analyze"])
    assert (args.start, args.end, args.refetch) == ("20261120", "20261120", False)
    args = steps.parse_args(["crawl_stock_news", "--start", "20261101", "--refetch"])
    assert (args.start, args.end, args.refetch) == ("20261101", "20261101", True)
    with pytest.raises(SystemExit):
        steps.parse_args(["analyze", "--start", "20261120", "--end", "20261119"])
    with pytest.raises(SystemExit):
        steps.parse_args(["no_such_step"])
    with pytest.raises(SystemExit):
        steps.parse_args(["analyze", "--start", "20261101", "--end", "2026113"])   # 打錯：清楚的錯誤，不是一大串
    with pytest.raises(SystemExit):
        steps.parse_args(["analyze", "--start", "20261301"])                       # 8 位數但不是日期
    assert steps.parse_args(["analyze", "--start", "20261101", "--end", "2026-12-05 16:30:00+00:00"]).end == "20261206"   # 回補：run_after


@pytest.mark.parametrize("status", ["closed", "trading", "unknown"])
def test_check_trading_day_prints_the_branch_marker(monkeypatch, capsys, status):
    """印一行 BRANCH=trading／closed／unknown（DockerOperator 把輸出放進 XCom，DAG 找這一行分岔）。"""
    monkeypatch.setattr(steps.crawler_task, "day_status", lambda day: status)
    assert steps.main(["check_trading_day", "--start", "20261205"]) == 0
    assert f"BRANCH={status}" in capsys.readouterr().out.splitlines()


def test_run_date_is_the_scheduled_day_in_taipei(monkeypatch):
    """Airflow 給排定的時間（UTC）：換成台灣的那天；空的（手動、被股價線觸發）是今天。"""
    monkeypatch.setattr(steps.date_utils, "today_yyyymmdd", lambda: "20261206")
    args = steps.parse_args(["analyze", "--run-date", "2026-12-04 10:00:00+00:00"])
    assert (args.start, args.end) == ("20261204", "20261204")
    assert steps.parse_args(["analyze", "--run-date", "2026-12-04T16:30:00+00:00"]).start == "20261205"   # 台灣已經過午夜
    assert steps.parse_args(["analyze", "--run-date", ""]).start == "20261206"
