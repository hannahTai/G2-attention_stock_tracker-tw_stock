"""dags/：Airflow 讀得進來、每條線的步驟和順序對。沒裝 Airflow 就跳過（專案的環境不裝 Airflow）。

    uv run pytest tests/test_dags.py      # 本機沒裝 Airflow：跳過
在 Airflow 的 image 裡跑（不 import 專案的程式）：
    docker compose exec airflow-scheduler sh -c "uv pip install -q --python /opt/airflow-venv/bin/python pytest
        && python -m pytest tests/test_dags.py --noconftest"
"""
import pathlib
import sys

import jinja2

import pytest

pytest.importorskip("airflow")

try:   # Airflow 3 的 DagBag 換過位置
    import airflow.dag_processing.dagbag as dagbag_module
except ImportError:
    import airflow.models as dagbag_module

DAG_FOLDER = pathlib.Path(__file__).resolve().parent.parent / "dags"
sys.path.insert(0, str(DAG_FOLDER))   # Airflow 會把 DAG 資料夾放進 sys.path（DAG 檔 import tw_stock_common），測試也一樣

TWSE = ["crawl_twse_calendar", "crawl_twse_stock_price", "crawl_twse_punish", "crawl_twse_notice"]


@pytest.fixture(scope="module")
def dags():
    bag = dagbag_module.DagBag(dag_folder=str(DAG_FOLDER))
    assert bag.import_errors == {}
    return bag.dags


def upstream(dag, task_id):
    return set(dag.get_task(task_id).upstream_task_ids)


def keeps_going(dag, task_id):
    return dag.get_task(task_id).trigger_rule == "none_skipped"   # 前一步失敗照做；被跳過（休市）就跟著跳過


def test_all_dags_load(dags):
    assert set(dags) == {"tw_stock_stock_line", "tw_stock_news_line", "tw_stock_backfill", "tw_stock_backup",
                         "tw_stock_health_check"}
    assert all(dag.max_active_runs == 1 and not dag.catchup for dag in dags.values())


def test_cloud_sql_has_no_backup_dag(monkeypatch):
    """雲端（CLOUD_SQL_BACKUP=1）：Cloud SQL 自己備份，只留每天的檢查。"""
    monkeypatch.setenv("CLOUD_SQL_BACKUP", "1")
    monkeypatch.delitem(sys.modules, "tw_stock_common", raising=False)   # 重新讀環境變數；測完換回原本的
    bag = dagbag_module.DagBag(dag_folder=str(DAG_FOLDER / "tw_stock_maintenance.py"))
    assert bag.import_errors == {}
    assert set(bag.dags) == {"tw_stock_health_check"}


def test_bigquery_sync_only_in_the_cloud(monkeypatch):
    """有 GCP_PROJECT_ID（雲端）才有同步到 BigQuery 的 DAG。"""
    monkeypatch.setenv("GCP_PROJECT_ID", "tw-stock-test")
    monkeypatch.delitem(sys.modules, "tw_stock_common", raising=False)   # 重新讀環境變數；測完換回原本的
    bag = dagbag_module.DagBag(dag_folder=str(DAG_FOLDER / "tw_stock_maintenance.py"))
    assert bag.import_errors == {}
    dag = bag.dags["tw_stock_bigquery_sync"]
    assert dag.params["full"] is False                     # 手動觸發可以勾 full（整張重搬）
    template = jinja2.Template(dag.tasks[0].command)
    assert template.render(params={"full": False}) == "python scripts/sync_bigquery.py"
    assert template.render(params={"full": True}) == "python scripts/sync_bigquery.py --full"


def test_stock_line_branches_on_trading_day(dags):
    dag = dags["tw_stock_stock_line"]
    path = ["start", *TWSE[:2], "check_trading_day", *TWSE[2:], "transform_twse", "analyze", "predict", "end"]
    assert all(upstream(dag, after) == {before} for before, after in zip(path, path[1:], strict=False) if after != "end")
    assert upstream(dag, "skip_no_trading") == {"check_trading_day"}                       # 休市走這條
    assert upstream(dag, "end") == {"predict", "skip_no_trading"}                          # 兩條路在 end 匯合
    assert dag.get_task("end").trigger_rule == "none_failed_min_one_success"
    check = dag.get_task("check_trading_day")
    assert check.task_type == "StepBranchOperator"                                          # 臨時容器印 trading/closed/unknown
    assert check.branches == {"closed": "skip_no_trading", "trading": "crawl_twse_punish", "unknown": "crawl_twse_punish"}
    rules = {t: dag.get_task(t).trigger_rule for t in path[1:-1]}
    assert rules == {"crawl_twse_calendar": "all_success", "crawl_twse_stock_price": "none_skipped",   # 一份沒抓到照樣抓下一份
                     "check_trading_day": "all_done",          # 證交所一時連不上也照樣看是不是交易日（unknown 照常往下）
                     "crawl_twse_punish": "none_skipped", "crawl_twse_notice": "none_skipped",   # check 失敗＝unknown
                     "transform_twse": "none_skipped", "analyze": "all_success",   # analyze 缺資料會自己拒絕那天
                     "predict": "all_success"}
    retries = {t: (dag.get_task(t).retries, dag.get_task(t).retry_delay.total_seconds() // 60) for t in path[1:-1]}
    assert retries == {"crawl_twse_calendar": (2, 15), "crawl_twse_stock_price": (4, 30), "check_trading_day": (2, 15),
                       "crawl_twse_punish": (4, 60), "crawl_twse_notice": (4, 60),          # 等證交所公布：每小時重試
                       "transform_twse": (2, 15), "analyze": (2, 15), "predict": (2, 15)}   # 資料庫、worker 一時出狀況
    assert check.inherits_from_skipmixin                                                    # 清掉重跑時跳過的照樣跳過
    assert [o.uri for o in dag.get_task("analyze").outlets] == ["tw_stock://stage/notice"]   # 新聞線看 analyze，predict 失敗不影響
    assert dag.get_task("predict").outlets == []
    assert "dag_run.logical_date or dag_run.run_after" in dag.get_task("analyze").command   # 同一輪每一步同一天
    assert '"0 18 * * *"' in (DAG_FOLDER / "tw_stock_stock_line.py").read_text(encoding="utf-8")   # 每天都排，休市由 check_trading_day 判斷


def test_news_line_two_parallel_branches_meet_at_card(dags):
    dag = dags["tw_stock_news_line"]
    assert upstream(dag, "start") == set()
    assert upstream(dag, "crawl_mops_list") == upstream(dag, "crawl_stock_news") == {"start"}   # 從同一個 start 分出兩條
    assert upstream(dag, "crawl_mops_detail") == {"crawl_mops_list"}
    assert upstream(dag, "transform_mops") == {"crawl_mops_detail"}
    assert upstream(dag, "ai_classify") == {"transform_mops"}              # 觀測站整理完就分類，不等新聞網頁
    assert upstream(dag, "transform_stock_news") == {"crawl_news_detail"}
    assert upstream(dag, "ai_summary") == {"transform_stock_news"}
    assert upstream(dag, "ai_embed") == {"ai_summary"}
    assert upstream(dag, "ai_story") == {"ai_embed"}
    assert upstream(dag, "ai_card") == {"ai_classify", "ai_story"}         # 兩條在卡片匯合
    going = {t.task_id for t in dag.tasks if keeps_going(dag, t.task_id)}
    assert going == {"crawl_mops_detail", "transform_mops", "crawl_news_detail", "transform_stock_news"}   # AI 都是前一步成功才做
    assert upstream(dag, "end") == {"ai_card"}

def test_backfill_runs_news_after_stock_without_retry_or_signal(dags):
    dag = dags["tw_stock_backfill"]
    assert upstream(dag, "start") == {"analyze"}
    assert keeps_going(dag, "start")                                                       # 股價線失敗照樣跑新聞線
    assert all(t.retries == 0 and t.execution_timeout is None for t in dag.tasks)          # 回補不重試、沒有時間上限
    assert dag.get_task("analyze").outlets == []                                           # 回補不觸發新聞線
    assert "check_trading_day" not in dag.task_ids                                          # 一段期間：不用關卡
    assert "predict" not in dag.task_ids                                                    # 過去的日子用 predict/backtest.py 回算
    assert upstream(dag, "end") == {"analyze", "ai_card"}                                  # 哪一條失敗，這一輪就算失敗
    assert "{{ params.start }}" in dag.get_task("crawl_twse_calendar").command


def test_every_step_is_a_temporary_project_container(dags):
    """串法三：每一步起專案 image 的臨時容器跑 python -m pipeline.steps <步驟>，接共用網路，跑完刪掉；金鑰不寫在 DAG 裡。"""
    for dag_id in ("tw_stock_stock_line", "tw_stock_news_line", "tw_stock_backfill"):
        steps = [t for t in dags[dag_id].tasks if t.task_type in ("StepOperator", "StepBranchOperator")]
        assert steps and all(t.command.startswith("python -m pipeline.steps " + t.task_id) for t in steps)
        for t in steps:
            assert (t.image, t.network_mode, t.auto_remove, t.mount_tmp_dir) == (
                "attention-stock-tracker", "tw_stock_network", "force", False)
            assert set(t.environment) == {"TZ", "PYTHONUTF8", "PYTHONUNBUFFERED"}          # 金鑰在執行時才複製
    maintenance = [dags[d].tasks[0] for d in ("tw_stock_backup", "tw_stock_health_check")]
    assert [t.command for t in maintenance] == ["python scripts/backup_db.py", "python scripts/check_health.py"]


def test_step_containers_get_every_setting_the_project_reads():
    """臨時容器的設定是照 STEP_ENV_NAMES 一個一個複製的：common/config.py 讀的每個環境變數都要在裡面，
    不然新加的設定在容器裡會默默用預設值。"""
    import re
    import tw_stock_common
    config = (DAG_FOLDER.parent / "common" / "config.py").read_text(encoding="utf-8")
    read = set(re.findall(r'(?:os\.environ\.get|secret)\(\s*"([A-Z0-9_]+)"', config))
    ignored = {"PG_CONTAINER", "PSQL"}   # 只在 Windows 本機用（找 WSL 裡的容器、psql 的路徑）
    assert read - ignored <= set(tw_stock_common.STEP_ENV_NAMES), read - ignored - set(tw_stock_common.STEP_ENV_NAMES)

