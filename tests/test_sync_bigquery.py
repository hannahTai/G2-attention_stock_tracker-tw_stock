"""scripts/sync_bigquery.py：型別轉換、第一次整張搬、整天替換、MERGE、本機不同步。不連 BigQuery、資料庫（用假的）。"""
import datetime
import decimal
import importlib.util
import json
import sys

import google.api_core.exceptions
import google.cloud.bigquery
import pandas as pd
import pytest

from common.config import PROJECT_ROOT

# scripts/ 不是套件，照檔案路徑載入
spec = importlib.util.spec_from_file_location("sync_bigquery", PROJECT_ROOT / "scripts" / "sync_bigquery.py")
sync_bigquery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_bigquery)

DAY1, DAY2 = datetime.date(2026, 12, 18), datetime.date(2026, 12, 19)
SYNCED = datetime.datetime(2026, 12, 20, 23, 50)


class FakeJob:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def result(self):
        return self.rows


class FakeClient:
    """記下每個動作。tables：BigQuery 已經有的表 → (表結構, 最新寫入時間)；days：BigQuery 那邊有的日子。"""

    def __init__(self, tables=None, days=()):
        self.tables, self.days = tables or {}, list(days)
        self.datasets, self.loads, self.queries, self.deleted, self.copies = [], [], [], [], []

    def create_dataset(self, dataset, exists_ok):
        self.datasets.append((dataset.dataset_id, dataset.location, exists_ok))

    def get_table(self, table_id):
        name = table_id.rsplit(".", 1)[1]
        if name not in self.tables:
            raise google.api_core.exceptions.NotFound(table_id)
        schema, _ = self.tables[name]
        return google.cloud.bigquery.Table(table_id, schema=[google.cloud.bigquery.SchemaField(c, t) for c, t in schema.items()])

    def query(self, sql, job_config=None):
        self.queries.append((sql, job_config))
        if sql.startswith("SELECT MAX"):
            name = sql.split("`")[1].rsplit(".", 1)[1]
            return FakeJob([{"latest": self.tables[name][1]}])
        if sql.startswith("SELECT DISTINCT"):
            return FakeJob([{"trade_date": day} for day in self.days])
        return FakeJob()

    def load_table_from_dataframe(self, df, table_id, job_config):
        self.loads.append((table_id.rsplit(".", 1)[1], len(df), job_config.write_disposition))
        return FakeJob()

    def copy_table(self, source, destination, job_config):
        self.copies.append((source.rsplit(".", 1)[1], destination.rsplit(".", 1)[1], job_config.write_disposition))
        return FakeJob()

    def delete_table(self, table_id, not_found_ok):
        self.deleted.append(table_id.rsplit(".", 1)[1])


def fake_database(monkeypatch, types, keys, chunks_by_sql=None, days=(), existing_days=()):
    """假的 PostgreSQL：每張表的欄位型別、主鍵；read_chunks 依 SQL 回傳資料；
    changed_days 回傳 days（上次同步之後寫過的日子）、all_days 回傳 existing_days（現在有的日子）。"""
    monkeypatch.setattr(sync_bigquery, "GCP_PROJECT_ID", "tw-stock-test")
    monkeypatch.setattr(sync_bigquery, "column_types", lambda name: types)
    monkeypatch.setattr(sync_bigquery, "primary_key", lambda name: keys)
    monkeypatch.setattr(sync_bigquery, "changed_days", lambda *args: set(days))
    monkeypatch.setattr(sync_bigquery, "all_days", lambda *args: set(existing_days) | set(days))
    reads = []

    def read_chunks(sql, **params):
        reads.append((sql, params))
        return iter([pd.DataFrame({c: range(n) for c in types}) for n in (chunks_by_sql or {}).get(sql.split(" WHERE")[0], [3])])
    monkeypatch.setattr(sync_bigquery, "read_chunks", read_chunks)
    return reads


PROGRESS = {"trade_date": "DATE", "stock_id": "STRING", "loaded_at": "DATETIME"}
PRICE = {"trade_date": "DATE", "stock_id": "STRING", "close_price": "FLOAT", "loaded_at": "DATETIME"}


def test_types_follow_postgresql_not_the_data():
    types = {"trade_date": "DATE", "close_price": "FLOAT", "volume": "INTEGER", "news_ids": "STRING",
             "args": "STRING", "name": "STRING"}
    df = pd.DataFrame({
        "trade_date": [DAY1, DAY2],
        "close_price": [decimal.Decimal("101.5"), None],
        "volume": [1000.0, None],                       # 有空值的整數欄，pandas 讀成小數
        "news_ids": [[1, 2], None],
        "args": [{"day": "20261201", "名稱": "台積電"}, None],
        "name": ["台積電", None],
    })
    out = sync_bigquery.to_bigquery_frame(df, types)
    assert out["close_price"][0] == 101.5 and pd.isna(out["close_price"][1])
    assert str(out["volume"].dtype) == "Int64" and out["volume"][0] == 1000 and pd.isna(out["volume"][1])
    assert out["news_ids"][0] == "[1, 2]" and pd.isna(out["news_ids"][1])
    assert json.loads(out["args"][0]) == {"day": "20261201", "名稱": "台積電"}   # 中文不轉成 \u 編碼
    assert out["name"][0] == "台積電"                                       # 文字不加引號
    assert out["trade_date"].tolist() == df["trade_date"].tolist()          # 日期不動
    assert isinstance(df["close_price"][0], decimal.Decimal)                 # 不改到傳進來的


def test_first_sync_overwrites_the_whole_table_in_chunks(monkeypatch):
    fake_database(monkeypatch, PRICE, ["trade_date", "stock_id"], {"SELECT * FROM tw_stock.stage_stock_price": [3, 2]})
    client = FakeClient()   # BigQuery 還沒有這張表
    sync_bigquery.sync(client, ["stage_stock_price"])
    assert client.datasets == [("tw_stock", "asia-east1", True)]
    # 先寫進暫存表，全部寫完才一次蓋過去（中途失敗不會留下半張）
    assert client.loads == [("_staging_stage_stock_price", 3, "WRITE_TRUNCATE"), ("_staging_stage_stock_price", 2, "WRITE_APPEND")]
    assert client.copies == [("_staging_stage_stock_price", "stage_stock_price", "WRITE_TRUNCATE")]
    assert client.deleted == ["_staging_stage_stock_price"]
    assert client.queries == []


def test_failed_first_sync_leaves_bigquery_untouched(monkeypatch):
    fake_database(monkeypatch, PRICE, ["trade_date", "stock_id"])

    def broken_chunks(sql, **params):
        yield pd.DataFrame({c: range(3) for c in PRICE})
        raise RuntimeError("讀到一半斷線")
    monkeypatch.setattr(sync_bigquery, "read_chunks", broken_chunks)
    client = FakeClient()
    with pytest.raises(RuntimeError):
        sync_bigquery.sync_table(client, "stage_stock_price")
    assert client.copies == []   # 正式的表沒被動到，下次再整張搬


def test_first_sync_of_an_empty_table_creates_it(monkeypatch):
    fake_database(monkeypatch, PROGRESS, ["trade_date", "stock_id"], {"SELECT * FROM tw_stock.app_progress": []})
    client = FakeClient()
    assert sync_bigquery.sync_table(client, "app_progress") == "整張搬過去 0 列"
    assert client.loads == [("_staging_app_progress", 0, "WRITE_TRUNCATE")]
    assert client.copies == [("_staging_app_progress", "app_progress", "WRITE_TRUNCATE")]


def test_redone_days_are_replaced_like_postgresql(monkeypatch):
    reads = fake_database(monkeypatch, PROGRESS, ["trade_date", "stock_id"], days=[DAY1, DAY2])
    client = FakeClient({"app_progress": (PROGRESS, SYNCED)}, days=[DAY1])
    assert sync_bigquery.sync_table(client, "app_progress") == "換掉 2 天（2026-12-18～2026-12-19），3 列"
    assert reads == [("SELECT * FROM tw_stock.app_progress WHERE trade_date = ANY(:days)", {"days": [DAY1, DAY2]})]
    assert client.loads == [("_staging_app_progress", 3, "WRITE_TRUNCATE")]
    sql, config = client.queries[-1]
    assert "DELETE FROM `tw-stock-test.tw_stock.app_progress` WHERE trade_date IN UNNEST(@days)" in sql
    assert sql.startswith("BEGIN TRANSACTION;") and sql.endswith("COMMIT TRANSACTION;")
    assert [(p.name, p.values) for p in config.query_parameters] == [("days", [DAY1, DAY2])]
    assert client.deleted == ["_staging_app_progress"]


def test_rows_written_since_last_sync_are_merged(monkeypatch):
    reads = fake_database(monkeypatch, PRICE, ["trade_date", "stock_id"])
    client = FakeClient({"stage_stock_price": (PRICE, SYNCED)})
    assert sync_bigquery.sync_table(client, "stage_stock_price") == "MERGE 3 列"
    assert reads == [("SELECT * FROM tw_stock.stage_stock_price WHERE loaded_at > :since",
                      {"since": SYNCED - sync_bigquery.OVERLAP})]   # 多往前抓一段
    sql, _ = client.queries[-1]
    assert sql == ("MERGE `tw-stock-test.tw_stock.stage_stock_price` T USING `tw-stock-test.tw_stock._staging_stage_stock_price` S "
                   "ON T.trade_date = S.trade_date AND T.stock_id = S.stock_id "
                   "WHEN MATCHED THEN UPDATE SET close_price = S.close_price, loaded_at = S.loaded_at "
                   "WHEN NOT MATCHED THEN INSERT ROW")


def test_nothing_changed_runs_no_query(monkeypatch):
    fake_database(monkeypatch, PRICE, ["trade_date", "stock_id"], {"SELECT * FROM tw_stock.stage_stock_price": []})
    client = FakeClient({"stage_stock_price": (PRICE, SYNCED)})
    assert sync_bigquery.sync_table(client, "stage_stock_price") == "沒有變動"
    assert [sql for sql, _ in client.queries if not sql.startswith("SELECT MAX")] == []


@pytest.mark.parametrize("bigquery_schema", [
    {"trade_date": "DATE", "stock_id": "STRING", "loaded_at": "DATETIME"},   # PostgreSQL 加了欄位
    {**PRICE, "close_price": "STRING"},                                       # 型別不一樣
])
def test_schema_change_reloads_the_table(monkeypatch, bigquery_schema):
    fake_database(monkeypatch, PRICE, ["trade_date", "stock_id"])
    client = FakeClient({"stage_stock_price": (bigquery_schema, SYNCED)})
    assert sync_bigquery.sync_table(client, "stage_stock_price").startswith("整張搬過去")


def test_day_redone_to_nothing_is_deleted_in_bigquery(monkeypatch):
    """重做後那天一列都不剩：寫入時間找不到它，但 BigQuery 還有、PostgreSQL 沒有 → 那天在 BigQuery 刪掉。"""
    fake_database(monkeypatch, PROGRESS, ["trade_date", "stock_id"], {"SELECT * FROM tw_stock.app_progress": []},
                  existing_days=[DAY1])
    client = FakeClient({"app_progress": (PROGRESS, SYNCED)}, days=[DAY1, DAY2])
    assert sync_bigquery.sync_table(client, "app_progress") == "換掉 1 天（2026-12-19～2026-12-19），0 列"
    sql, config = client.queries[-1]
    assert "DELETE FROM" in sql and [(p.name, p.values) for p in config.query_parameters] == [("days", [DAY2])]


def test_card_summary_uses_its_own_change_time():
    """ai_card_summary 只更新公告則數時 summarized_at 不動（網頁上的摘要時間），改看 updated_at。"""
    types = {"card_id": "STRING", "summarized_at": "DATETIME", "updated_at": "DATETIME"}
    assert sync_bigquery.write_time_column(types) == "updated_at"


def test_replace_day_tables_have_a_write_time():
    assert set(sync_bigquery.REPLACE_DAY) >= {"stage_notice", "app_progress", "app_notice_prediction"}
    assert sync_bigquery.write_time_column({"trade_date": "DATE", "created_at": "DATETIME"}) == "created_at"


def test_main_does_nothing_without_a_gcp_project(monkeypatch, capsys):
    monkeypatch.setattr(sync_bigquery, "GCP_PROJECT_ID", "")
    monkeypatch.setattr(sync_bigquery, "table_names", lambda: pytest.fail("本機不該連資料庫"))
    monkeypatch.setattr(sys, "argv", ["sync_bigquery.py"])
    sync_bigquery.main()
    assert "不同步" in capsys.readouterr().out


def test_main_rejects_tables_it_does_not_sync(monkeypatch):
    monkeypatch.setattr(sync_bigquery, "GCP_PROJECT_ID", "tw-stock-test")
    monkeypatch.setattr(sync_bigquery, "table_names", lambda: ["app_progress"])
    monkeypatch.setattr(sys, "argv", ["sync_bigquery.py", "--table", "job_run; DROP TABLE x"])
    with pytest.raises(SystemExit, match="沒有這些表"):
        sync_bigquery.main()


def test_full_reloads_even_when_bigquery_is_up_to_date(monkeypatch):
    """Cloud SQL 還原過（寫入時間倒退）：--full 不看上次同步到哪，整張重搬；只換同步的表。"""
    fake_database(monkeypatch, PRICE, ["trade_date", "stock_id"])
    client = FakeClient({"stage_stock_price": (PRICE, SYNCED)})
    assert sync_bigquery.sync_table(client, "stage_stock_price", full=True) == "整張搬過去 3 列"
    assert client.copies == [("_staging_stage_stock_price", "stage_stock_price", "WRITE_TRUNCATE")]
