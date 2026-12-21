"""把資料庫的 stage、app、ai 表同步到 BigQuery（分析倉儲）：只搬上次同步之後改過的，不整張覆蓋。

    uv run python scripts/sync_bigquery.py                       # 排程：Airflow 的 tw_stock_bigquery_sync（只在雲端，每天 23:50）
    uv run python scripts/sync_bigquery.py --table app_progress  # 只同步這張（可以給好幾次）
    uv run python scripts/sync_bigquery.py --full                # 每張都整張重搬（Cloud SQL 還原過之後；Airflow 手動觸發勾 full）

每張表怎麼同步（和 PostgreSQL 寫入的方式一樣，BigQuery 才會和它一模一樣）：
- 整天重做的表（REPLACE_DAY：注意股、進度、預測、處置校正）：資料線重做一天是「那天先全部刪掉、再寫新的」，
  BigQuery 也一樣：找出要換的日子，那幾天刪掉、再整批寫入（一個交易）。要換的日子＝上次同步之後被寫過的日子，
  加上 BigQuery 有、PostgreSQL 已經沒有的日子（重做後那天一列都不剩：寫入時間找不到它，比對兩邊的日子才找得到）。
- 其他的表（股價、公告、新聞、AI 結果）：只會新增、用主鍵更新，不會刪；搬上次同步之後改過的列，用主鍵 MERGE（有就更新、沒有就新增）。
「上次同步之後改過」：每張表都有改動時間（updated_at、loaded_at、created_at…，重寫時會換成當下），和 BigQuery 那邊最新的比，
再往前多抓 OVERLAP（記的是交易開始的時間，跑很久的交易可能晚一點才寫進去）；多抓的重做一次結果一樣。
只有兩種情況會整張搬：BigQuery 還沒有這張表（第一次），或欄位和 PostgreSQL 不一樣（schema 改過）。
整張搬先寫進暫存表，全部寫完才一次蓋過去：中途失敗的話，BigQuery 那張表維持原樣（或還不存在），下次再整張搬一次，不會留下半張。
Cloud SQL 還原過（gcp/migrate-db.sh、或 Cloud SQL 自己的備份）：寫入時間會倒退，增量看不出來，要跑一次 --full。
整張重搬只換掉同步的這幾張表，資料集裡自己寫的 VIEW、表不會動。
VIEW 不同步：它們是從這些表算出來的，要用時在 BigQuery 另外寫。
欄位型別照 PostgreSQL 的定（不讓 BigQuery 看資料猜：整數欄有空值就會猜成小數，型別每天變來變去）。
大表分批讀（伺服器端游標，每批 CHUNK_ROWS 列），VM1 的記憶體不會一次吃太多。
不同步：raw_*、job_run（很大、分析用不到）、ai_news_embedding（向量）。
GCP_PROJECT_ID 沒設（本機）就不做事。BigQuery 用 VM 的身分登入（不用金鑰），資料集不存在會自己建。
"""
import argparse
import datetime
import json

import google.api_core.exceptions
import google.cloud.bigquery
import pandas as pd
import sqlalchemy

from common import repository
from common.config import BQ_DATASET, BQ_LOCATION, GCP_PROJECT_ID

bigquery = google.cloud.bigquery
SKIP = {"job_run", "ai_news_embedding"}
CHUNK_ROWS = 50_000
OVERLAP = datetime.timedelta(hours=1)

# 整天重做的表 → 「哪一天」的欄位（transform_notice、analyze 的 replace_app、predict 的 replace_predictions、calibrate_punish）
REPLACE_DAY = {
    "stage_notice": "trade_date", "stage_notice_clause": "trade_date", "stage_notice_day": "query_date",
    "app_progress": "trade_date", "app_progress_date": "trade_date",
    "app_notice_prediction": "trade_date", "app_punish_calibration": "trade_date",
}
# 改動時間的欄位（每張表有其中一個，照這個順序找；重寫時會換成當下）。
# ai_card_summary 用 updated_at：它的 summarized_at 是網頁上的摘要時間，只更新公告則數時不動
WRITE_TIME_COLUMNS = ("updated_at", "loaded_at", "created_at", "called_at", "labeled_at", "summarized_at", "grouped_at")

# PostgreSQL 的型別 → BigQuery 的型別；沒列到的（jsonb、陣列…）都存成 JSON 字串（STRING）。
# 用 BigQuery 回傳表結構時的寫法（INTEGER、FLOAT、BOOLEAN），才能直接和已經存在的表比
BIGQUERY_TYPES = {
    "smallint": "INTEGER", "integer": "INTEGER", "bigint": "INTEGER",
    "numeric": "FLOAT", "real": "FLOAT", "double precision": "FLOAT",
    "text": "STRING", "character varying": "STRING", "character": "STRING",
    "boolean": "BOOLEAN", "date": "DATE", "time without time zone": "TIME",
    "timestamp without time zone": "DATETIME",   # 存的是台灣時間、沒有時區
    "timestamp with time zone": "TIMESTAMP",
}


# ---------- PostgreSQL 這邊 ----------
def query(sql: str, **params) -> list:
    with repository.get_engine().connect() as conn:
        return conn.execute(sqlalchemy.text(sql), params).all()


def table_names() -> list[str]:
    """要同步的表：stage_、app_、ai_ 開頭（不含 VIEW），扣掉 SKIP。"""
    rows = query("SELECT table_name FROM information_schema.tables WHERE table_schema = :schema "
                 "AND table_type = 'BASE TABLE' AND table_name ~ '^(stage|app|ai)_' ORDER BY table_name",
                 schema=repository.SCHEMA)
    return [name for (name,) in rows if name not in SKIP]


def column_types(name: str) -> dict[str, str]:
    """這張表每個欄位的 BigQuery 型別（照欄位順序）。"""
    rows = query("SELECT column_name, data_type FROM information_schema.columns "
                 "WHERE table_schema = :schema AND table_name = :name ORDER BY ordinal_position",
                 schema=repository.SCHEMA, name=name)
    return {column: BIGQUERY_TYPES.get(data_type, "STRING") for column, data_type in rows}


def primary_key(name: str) -> list[str]:
    """主鍵的欄位（照主鍵的順序）。"""
    rows = query("SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                 "WHERE i.indrelid = CAST(:table AS regclass) AND i.indisprimary "
                 "ORDER BY array_position(i.indkey::int2[], a.attnum)", table=f"{repository.SCHEMA}.{name}")
    return [column for (column,) in rows]


def changed_days(name: str, day_column: str, write_time: str, since: datetime.datetime) -> set[datetime.date]:
    """since 之後被寫過的日子。name、欄位名稱只會是程式裡定好的，可以直接放進 SQL。"""
    rows = query(f"SELECT DISTINCT {day_column} FROM {repository.SCHEMA}.{name} WHERE {write_time} > :since", since=since)
    return {day for (day,) in rows}


def all_days(name: str, day_column: str) -> set[datetime.date]:
    """這張表現在有的日子。"""
    return {day for (day,) in query(f"SELECT DISTINCT {day_column} FROM {repository.SCHEMA}.{name}")}


def read_chunks(sql: str, **params):
    """一批一批讀（每批 CHUNK_ROWS 列）。用伺服器端游標（stream_results），資料庫一次只送一批過來；
    讀的中間要等 BigQuery 載入，交易會閒置，所以這個交易不套「閒置 5 分鐘就斷線」（SET LOCAL：交易結束就恢復）。"""
    with repository.get_engine().connect() as conn:
        conn.execute(sqlalchemy.text("SET LOCAL idle_in_transaction_session_timeout = 0"))   # 要在開游標之前
        stream = conn.execution_options(stream_results=True, max_row_buffer=CHUNK_ROWS)
        yield from pd.read_sql(sqlalchemy.text(sql), stream, params=params, chunksize=CHUNK_ROWS)


def to_bigquery_frame(df: pd.DataFrame, types: dict[str, str]) -> pd.DataFrame:
    """照 BigQuery 的型別轉：整數 → 可以有空值的整數（不會因為有空值變成小數）；NUMERIC（Decimal）→ 浮點數；
    該存字串的欄位如果是 JSON、陣列 → JSON 字串。日期、時間、文字不用轉。"""
    df = df.copy()
    for column, bq_type in types.items():
        if bq_type == "INTEGER":
            df[column] = df[column].astype("Int64")
        elif bq_type == "FLOAT":
            df[column] = df[column].astype(float)
        elif bq_type == "STRING":
            df[column] = df[column].map(
                lambda v: v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str),
                na_action="ignore").astype("string")
    return df


# ---------- BigQuery 這邊 ----------
def table_id(name: str) -> str:
    return f"{GCP_PROJECT_ID}.{BQ_DATASET}.{name}"


def load(client, chunks, target: str, types: dict[str, str]) -> int:
    """一批一批載入 target：第一批整張覆蓋、之後接在後面；一批都沒有也覆蓋成空的（清掉舊的）。回傳列數。"""
    schema = [bigquery.SchemaField(column, bq_type) for column, bq_type in types.items()]
    rows, mode = 0, bigquery.WriteDisposition.WRITE_TRUNCATE

    def load_one(df: pd.DataFrame) -> None:
        config = bigquery.LoadJobConfig(schema=schema, write_disposition=mode)
        client.load_table_from_dataframe(to_bigquery_frame(df, types), target, job_config=config).result()

    for chunk in chunks:
        load_one(chunk)
        rows, mode = rows + len(chunk), bigquery.WriteDisposition.WRITE_APPEND
    if mode == bigquery.WriteDisposition.WRITE_TRUNCATE:   # 一批都沒有
        load_one(pd.DataFrame({column: pd.Series(dtype=object) for column in types}))
    return rows


def synced_until(client, name: str, types: dict[str, str]) -> datetime.datetime | None:
    """BigQuery 那邊這張表最新的寫入時間；沒有這張表、欄位和 PostgreSQL 不一樣、或是空的，回傳 None（要整張覆蓋）。"""
    try:
        table = client.get_table(table_id(name))
    except google.api_core.exceptions.NotFound:
        return None
    if [(f.name, f.field_type) for f in table.schema] != list(types.items()):
        return None
    write_time = write_time_column(types)
    rows = list(client.query(f"SELECT MAX({write_time}) AS latest FROM `{table_id(name)}`").result())
    return rows[0]["latest"] if rows else None


def bigquery_days(client, name: str, day_column: str) -> set[datetime.date]:
    """BigQuery 那邊這張表有的日子。"""
    return {row[day_column] for row in client.query(f"SELECT DISTINCT {day_column} FROM `{table_id(name)}`").result()}


def write_time_column(types: dict[str, str]) -> str:
    return next(column for column in WRITE_TIME_COLUMNS if column in types)


def merge_sql(name: str, staging: str, keys: list[str], columns: list[str]) -> str:
    """主鍵對到就更新、對不到就新增。"""
    on = " AND ".join(f"T.{key} = S.{key}" for key in keys)
    updates = ", ".join(f"{column} = S.{column}" for column in columns if column not in keys)
    return (f"MERGE `{table_id(name)}` T USING `{table_id(staging)}` S ON {on} "
            f"WHEN MATCHED THEN UPDATE SET {updates} WHEN NOT MATCHED THEN INSERT ROW")


def replace_days_sql(name: str, staging: str, day_column: str, columns: list[str]) -> str:
    """那幾天先刪掉、再寫入（一個交易：中間失敗就都不變）。日子用查詢參數 @days 給。"""
    column_list = ", ".join(columns)
    return (f"BEGIN TRANSACTION; "
            f"DELETE FROM `{table_id(name)}` WHERE {day_column} IN UNNEST(@days); "
            f"INSERT INTO `{table_id(name)}` ({column_list}) SELECT {column_list} FROM `{table_id(staging)}`; "
            f"COMMIT TRANSACTION;")


def sync_table(client, name: str, full: bool = False) -> str:
    """同步一張表，回傳給 log 看的一行。full：不管上次同步到哪，整張重搬。"""
    types = column_types(name)
    source = f"SELECT * FROM {repository.SCHEMA}.{name}"
    staging = f"_staging_{name}"
    since = None if full else synced_until(client, name, types)
    if since is None:   # 第一次、schema 改過、或 full：先寫進暫存表，全部寫完才一次蓋過去
        rows = load(client, read_chunks(source), table_id(staging), types)
        copy = bigquery.CopyJobConfig(write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE)
        client.copy_table(table_id(staging), table_id(name), job_config=copy).result()
        client.delete_table(table_id(staging), not_found_ok=True)
        return f"整張搬過去 {rows} 列"

    since -= OVERLAP
    write_time = write_time_column(types)
    if name in REPLACE_DAY:
        day_column = REPLACE_DAY[name]
        gone = bigquery_days(client, name, day_column) - all_days(name, day_column)   # 重做後一列都不剩的日子
        days = sorted(changed_days(name, day_column, write_time, since) | gone)
        if not days:
            return "沒有變動"
        rows = load(client, read_chunks(f"{source} WHERE {day_column} = ANY(:days)", days=days), table_id(staging), types)
        sql = replace_days_sql(name, staging, day_column, list(types))
        params = [bigquery.ArrayQueryParameter("days", "DATE", days)]
        result = f"換掉 {len(days)} 天（{days[0]}～{days[-1]}），{rows} 列"
    else:
        rows = load(client, read_chunks(f"{source} WHERE {write_time} > :since", since=since), table_id(staging), types)
        if not rows:
            client.delete_table(table_id(staging), not_found_ok=True)
            return "沒有變動"
        sql, params = merge_sql(name, staging, primary_key(name), list(types)), []
        result = f"MERGE {rows} 列"
    client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params)).result()
    client.delete_table(table_id(staging), not_found_ok=True)
    return result


def sync(client, names: list[str], full: bool = False) -> None:
    """一張一張同步。一張失敗就停（Airflow 上看得到是哪張；重跑會從上次成功的地方接著同步）。"""
    dataset = bigquery.Dataset(f"{GCP_PROJECT_ID}.{BQ_DATASET}")
    dataset.location = BQ_LOCATION
    client.create_dataset(dataset, exists_ok=True)
    for name in names:
        print(f"{name}：{sync_table(client, name, full)}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--table", action="append", help="只同步這張（可以給好幾次）；不給就全部")
    parser.add_argument("--full", action="store_true", help="整張重搬（Cloud SQL 還原過之後用）")
    args = parser.parse_args()
    if not GCP_PROJECT_ID:
        print("沒有設 GCP_PROJECT_ID（本機）：不同步")
        return
    names = table_names()
    if args.table:
        unknown = set(args.table) - set(names)
        if unknown:
            raise SystemExit(f"沒有這些表（或不同步）：{'、'.join(sorted(unknown))}")
        names = args.table
    sync(bigquery.Client(project=GCP_PROJECT_ID, location=BQ_LOCATION), names, args.full)
    print(f"同步完成{'（整張重搬）' if args.full else ''}：{len(names)} 張表 → {GCP_PROJECT_ID}.{BQ_DATASET}")


if __name__ == "__main__":
    main()
