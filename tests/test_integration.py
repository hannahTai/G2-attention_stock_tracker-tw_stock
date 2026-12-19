"""整合測試：連本機 PostgreSQL，驗證去重與冪等、多個 worker 同時整理也不會錯。

    uv run pytest -m integration -v        # 只跑這個檔案的測試
    uv run pytest -m "not integration"     # 不連資料庫（CI 用）

另外建一個測試用資料庫 <DB_NAME>_test，照 schema/*.sql 建表，測完整個刪掉；正式的資料庫完全不碰。
連不到 PostgreSQL 就自動跳過，不會讓其他測試失敗。
"""
import concurrent.futures
import datetime
import decimal
import json
import os
import random

import pandas as pd
import pytest
import sqlalchemy

from ai import task as ai_task
from analyze import task as analyze_task
from api import queries
from common import date_utils, repository, runner
from common.config import DB_NAME, MAX_RETRIES
from common.hash_utils import key_md5, url_md5
from predict import task as predict_task
from tests.test_transform_transformer import (
    PUNISH_API_FIELDS, PUNISH_ROW, ROW_ANDES, ROW_TENGHUI, envelope,
)
from transform import task as transform_task
from transform import transformer

pytestmark = pytest.mark.integration

TEST_DATABASE = f"{DB_NAME}_test"
V1 = datetime.datetime(2026, 11, 9, 21, 0)    # 兩次抓取的時間（版本）：V2 比較新
V2 = datetime.datetime(2026, 11, 10, 21, 0)


# ---------- 測試用資料庫 ----------
@pytest.fixture(scope="module")
def test_engine():
    """建 <資料庫>_test、照 schema/*.sql 建表；整個檔案測完就刪掉。"""
    assert TEST_DATABASE != DB_NAME
    try:
        repository.drop_database(TEST_DATABASE)
        repository.create_tables(TEST_DATABASE)   # 跟正式的一樣：建資料庫、執行 schema/*.sql
    except sqlalchemy.exc.OperationalError:
        if os.environ.get("REQUIRE_DB") == "1":   # CI：連不上資料庫就算失敗，不要靜靜跳過整合測試
            raise
        pytest.skip("連不到 PostgreSQL：先啟動 PostgreSQL、確認 .env 的連線設定")

    engine = repository.get_engine(TEST_DATABASE)
    yield engine

    engine.dispose()
    repository.drop_database(TEST_DATABASE)


@pytest.fixture
def db(test_engine, monkeypatch):
    """每個測試前清空資料表，並讓程式裡所有 get_engine() 都連到測試用資料庫。"""
    with test_engine.begin() as conn:
        tables = conn.execute(sqlalchemy.text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = :schema AND table_type = 'BASE TABLE'"),
            {"schema": repository.SCHEMA}).scalars().all()
        for table in tables:
            if table != "stage_announcement_clause":   # 固定資料，建表時就寫好了
                conn.execute(sqlalchemy.text(f"DELETE FROM {table}"))
    monkeypatch.setattr(repository, "get_engine", lambda database=None: test_engine)
    return test_engine


def count(engine, table: str) -> int:
    with engine.connect() as conn:
        return conn.execute(sqlalchemy.text(f"SELECT COUNT(*) FROM {table}")).scalar()


def put_raw(source, raw_key, body, fetched_at, ok=True):
    """直接寫一份 raw（不打 API）。"""
    repository.insert_raw_row(source, raw_key, fetched_at=datetime.datetime.fromisoformat(fetched_at),
                              http_status=200 if ok else 500, ok=ok, problem=None if ok else "HTTP 500",
                              url="test", request_body=None, body=json.dumps(body, ensure_ascii=False))


# ---------- raw：只新增，讀最新一份成功的 ----------
def test_raw_append_only_and_read_latest_ok(db):
    put_raw("holiday", "2026", {"queryYear": 2026, "v": "A"}, "2026-11-01T21:00:00+08:00")
    put_raw("holiday", "2026", {"queryYear": 2026, "v": "B"}, "2026-11-02T21:00:00+08:00")
    put_raw("holiday", "2026", {"error": "被擋"}, "2026-11-03T21:00:00+08:00", ok=False)   # 最新的是失敗

    assert count(db, "raw_holiday") == 3                                     # 每抓一次一列，舊的都留著
    assert repository.read_raw("holiday", "2026")["body"]["v"] == "B"         # 讀最新一份成功的
    assert repository.list_raw_keys("holiday") == ["2026"]
    assert repository.raw_fetched_times("holiday") == {"2026": datetime.datetime(2026, 11, 2, 21, 0)}


# ---------- stage：重跑筆數不變、值會更新 ----------
def test_stage_upsert_rerun_same_count_and_updates(db):
    holidays = pd.DataFrame({"holiday_date": [datetime.date(2026, 1, 1), datetime.date(2026, 2, 16)],
                             "holiday_name": ["元旦", "春節"], "description": [None, None]})
    transform_task.upsert_stage({"stage_holiday": holidays}, V1)
    transform_task.upsert_stage({"stage_holiday": holidays}, V1)
    assert count(db, "stage_holiday") == 2                                    # 跑兩次還是 2 列

    transform_task.upsert_stage({"stage_holiday": holidays.assign(holiday_name=["元旦", "春節（更正）"])}, V1)
    with db.connect() as conn:
        names = conn.execute(sqlalchemy.text("SELECT holiday_name FROM stage_holiday ORDER BY holiday_date")).scalars()
        assert list(names) == ["元旦", "春節（更正）"]                        # 值更新了，筆數不變
    assert count(db, "stage_holiday") == 2

    with db.connect() as conn:                                                # 沒有重複
        duplicates = conn.execute(sqlalchemy.text(
            "SELECT holiday_date FROM stage_holiday GROUP BY holiday_date HAVING COUNT(*) > 1")).fetchall()
    assert duplicates == []


def test_transform_notice_rerun_and_removed_rows(db):
    """同一天的注意股整理兩次，結果一樣；重抓後官方拿掉一檔，stage 也跟著拿掉。"""
    put_raw("notice", "20261106", envelope([ROW_ANDES, ROW_TENGHUI])["body"], "2026-11-06T21:00:00+08:00")
    transform_task.transform_notice("20261106")
    first = (count(db, "stage_notice"), count(db, "stage_notice_clause"), count(db, "stage_notice_day"))
    transform_task.transform_notice("20261106")
    assert (count(db, "stage_notice"), count(db, "stage_notice_clause"), count(db, "stage_notice_day")) == first
    assert first == (2, 3, 1)                                                 # 2 檔、3 個款次（騰輝第六、十款）

    put_raw("notice", "20261106", envelope([ROW_ANDES])["body"], "2026-11-06T22:00:00+08:00")
    transform_task.transform_notice("20261106")
    assert count(db, "stage_notice") == 1


def test_older_notice_list_does_not_clear_newer(db):
    """兩輪重疊：比較舊的注意股名單晚寫完，不能把那天比較新的名單清掉（整批不寫）。"""
    day = datetime.date(2026, 11, 6)
    newer, _ = transformer.clean_notice(transformer.notice_to_frame(envelope([ROW_ANDES])))
    older, older_clauses = transformer.clean_notice(transformer.notice_to_frame(envelope([ROW_ANDES, ROW_TENGHUI])))
    newer_clauses = transformer.clean_notice(transformer.notice_to_frame(envelope([ROW_ANDES])))[1]

    def tables(notices, clauses):
        return {"stage_notice": notices, "stage_notice_clause": clauses,
                "stage_notice_day": pd.DataFrame({"query_date": [day], "notice_count": [len(notices)]})}

    assert transform_task.upsert_stage(tables(newer, newer_clauses), V2, clear_day=day) == 3
    assert transform_task.upsert_stage(tables(older, older_clauses), V1, clear_day=day) is None   # 較舊：不寫
    assert count(db, "stage_notice") == 1                                      # 還是比較新的那份（1 檔）


# ---------- 同一批裡主鍵重複：資料庫留最後一列 ----------
def test_duplicate_keys_in_one_batch_last_row_wins(db):
    holidays = pd.DataFrame({"holiday_date": [datetime.date(2026, 1, 1)] * 2,
                             "holiday_name": ["元旦（第一列）", "元旦（第二列）"], "description": [None, None]})
    transform_task.upsert_stage({"stage_holiday": holidays}, V1)
    assert count(db, "stage_holiday") == 1
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT holiday_name FROM stage_holiday")).scalar() == "元旦（第二列）"


def test_transform_punish_duplicate_rows_stored_once(db):
    """同一份 raw 裡同一則處置出現兩次 → stage 只有一列，punish_count 算一則。"""
    body = envelope([PUNISH_ROW, PUNISH_ROW], PUNISH_API_FIELDS)["body"]
    put_raw("punish", "20261109", body, "2026-11-09T21:00:00+08:00")
    transform_task.transform_punish("20261109")
    assert count(db, "stage_punish") == 1
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT punish_count FROM stage_punish_day")).scalar() == 1


def test_duplicate_clause_stored_once(db):
    """同一段文字寫兩次第三款 → 款次表只有一列第三款。"""
    row = ROW_ANDES.copy()
    row[4] = "﹝第三款﹞﹝第一款﹞﹝第三款﹞"
    put_raw("notice", "20261106", envelope([row])["body"], "2026-11-06T21:00:00+08:00")
    transform_task.transform_notice("20261106")
    with db.connect() as conn:
        clauses = conn.execute(sqlalchemy.text("SELECT clause FROM stage_notice_clause ORDER BY clause")).scalars()
        assert list(clauses) == [1, 3]


# ---------- 多個 worker：誰先寫完都一樣，留下最新的 ----------
def punish_named(name: str) -> pd.DataFrame:
    row = PUNISH_ROW.copy()
    row[3] = name
    return transformer.clean_punish(transformer.punish_to_frame(envelope([row], PUNISH_API_FIELDS)))


def stored_punish_name(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(sqlalchemy.text("SELECT stock_name FROM stage_punish")).scalar()


def test_older_does_not_overwrite_newer(db):
    """每張 stage 表都一樣：比較舊的晚寫完，不能蓋掉比較新的；一樣新的可以（手動改壞的重跑會修回來）。"""
    transform_task.upsert_stage({"stage_punish": punish_named("致茂（新）")}, V2)
    transform_task.upsert_stage({"stage_punish": punish_named("致茂（舊）")}, V1)   # 比較舊：不能蓋掉
    assert stored_punish_name(db) == "致茂（新）"

    holidays = pd.DataFrame({"holiday_date": [datetime.date(2026, 1, 1)], "holiday_name": ["元旦"], "description": [None]})
    transform_task.upsert_stage({"stage_holiday": holidays}, V2)
    transform_task.upsert_stage({"stage_holiday": holidays.assign(holiday_name="舊名稱")}, V1)
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT holiday_name FROM stage_holiday")).scalar() == "元旦"
        conn.execute(sqlalchemy.text("UPDATE stage_holiday SET holiday_name = '改壞了'"))
        conn.commit()
    transform_task.upsert_stage({"stage_holiday": holidays}, V2)                    # 一樣新：修回來
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT holiday_name FROM stage_holiday")).scalar() == "元旦"


def test_parallel_punish_writes_keep_newest(db):
    """8 個執行緒同時寫同一則處置公告的不同版本、順序打亂：最後一定是最新的版本，而且沒有任務失敗。"""
    versions = [(punish_named(f"版本{i}"), datetime.datetime(2026, 11, 10 + i, 21, 0)) for i in range(8)]
    random.shuffle(versions)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(runner.run_with_retry, transform_task.upsert_stage,
                               {"tables": {"stage_punish": df}, "version": v}, MAX_RETRIES) for df, v in versions]
        for future in futures:
            future.result()   # 有任務失敗（例如 deadlock 重試完還是失敗）這裡會丟出錯誤
    assert stored_punish_name(db) == "版本7"
    assert count(db, "stage_punish") == 1


# ---------- app：重算同一天，結果一樣 ----------
def test_analyze_rerun_same_result(db):
    days = pd.bdate_range("2026-11-02", "2026-11-06").date
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES (:d, TRUE)"),
                     [{"d": d} for d in days])
        for table in ["stage_notice_day", "stage_punish_day"]:
            conn.execute(sqlalchemy.text(f"INSERT INTO {table} (query_date, {table.split('_')[1]}_count) VALUES (:d, 0)"),
                         [{"d": d} for d in days])
        conn.execute(sqlalchemy.text("INSERT INTO stage_notice_clause (trade_date, stock_id, clause) VALUES (:d, '6533', 1)"),
                     [{"d": d} for d in days[-2:]])   # 最後兩天被列第一款 → 連 3 日還差 1 次

    analyze_task.analyze_progress("20261106")
    first = (count(db, "app_progress"), count(db, "app_progress_date"))
    analyze_task.analyze_progress("20261106")
    assert (count(db, "app_progress"), count(db, "app_progress_date")) == first
    assert first[0] == 1
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT streak3_left FROM app_progress")).scalar() == 1



# ---------- 統計頁的 SQL（api/queries.py）：只算上市公司、未來的交易日扣掉休市日 ----------
def test_stats_queries_on_a_small_market(db):
    """6533 連 3 日第 1 款（最後一天也列第 13 款）→ 11/06 達標；0050 是 ETF（不在上市公司清單），每一項都不算。
    11/06 之後已知的交易日到 11/06，接著推算：11/09 一、11/10 休市、11/11 三…"""
    days = list(pd.bdate_range("2026-11-02", "2026-11-06").date)
    with db.begin() as conn:
        run = lambda sql, rows: conn.execute(sqlalchemy.text(sql), rows)   # noqa: E731
        run("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES (:d, TRUE)", [{"d": d} for d in days])
        for table in ["stage_notice_day", "stage_punish_day"]:
            run(f"INSERT INTO {table} (query_date, {table.split('_')[1]}_count) VALUES (:d, 0)", [{"d": d} for d in days])
        run("INSERT INTO stage_holiday (holiday_date, holiday_name) VALUES (:d, :n)",
            [{"d": datetime.date(2026, 11, 10), "n": "測試休市"},
             {"d": datetime.date(2026, 11, 11), "n": "測試開始交易日"}])   # 「…交易日」有交易
        run("INSERT INTO stage_punish (announce_date, stock_id, stock_name, trigger_condition, period_start, period_end, "
            "measure_type, content, has_star_mark) VALUES (:a, '6533', '6533', '連續三次', :s, :e, '第一次處置', '', FALSE)",
            [{"a": days[-1], "s": datetime.date(2026, 11, 9), "e": datetime.date(2026, 11, 13)}])   # 11/06 達標當天公布處置
        run("INSERT INTO stage_company (company_id, short_name, full_name, industry_code, snapshot_date) "
            "VALUES (:c, :c, :c, :i, :s)", [{"c": "6533", "i": "24", "s": "2026-11-06"}, {"c": "2330", "i": "24", "s": "2026-11-06"},
                                             {"c": "2302", "i": "24", "s": "2026-10-01"}])   # 2302 已下市（不在最新清單）
        run("INSERT INTO stage_notice_clause (trade_date, stock_id, clause) VALUES (:d, :s, :c)",
            [{"d": d, "s": "6533", "c": 1} for d in days[2:]] + [{"d": days[-1], "s": "6533", "c": 13}]
            + [{"d": d, "s": "0050", "c": 1} for d in days[2:]])
    for d in ("20261105", "20261106"):
        analyze_task.analyze_progress(d)

    day = days[-1]
    with db.connect() as conn:
        assert queries.next_trading_days(conn, days[1], count=3) == days[2:5]   # 已知的交易日照實際
        assert queries.next_trading_days(conn, day, count=3) == [datetime.date(2026, 11, 9), datetime.date(2026, 11, 11),
                                                                 datetime.date(2026, 11, 12)]   # 跳過 11/10 休市；11/11 開始交易日照算
        assert queries.first_full_history_day(conn) is None              # 資料不到 30 個營業日
        near = queries.episodes(conn, days[0], day)
        assert [(e["stock_id"], e["first_day"], e["punished"]) for e in near] == [("6533", days[3], True)]   # 11/05 聽牌，隔天公布處置
        assert queries.new_punish(conn, days[0], day) == [{"period_start": datetime.date(2026, 11, 9), "count": 1}]
        # 6533：被列注意 3 天、11/06 公布處置；0050 不是上市公司。規則引擎只算了 11/05、11/06 兩天：平均每天 3／2 檔
        assert queries.state_totals(conn, days[0], day) == {"listed_stocks": 1, "daily_listed": 1.5, "listed_punished": 1,
                                                            "punished_stocks": 1, "punishments": 1, "second_punishments": 0}
        assert queries.top_punished(conn, days[0], day) == [{"stock_id": "6533", "stock_name": "6533", "industry_code": "24", "count": 1,
                                                            "last_start": datetime.date(2026, 11, 9),
                                                            "last_end": datetime.date(2026, 11, 13)}]
        # 半導體業現在有 2 家上市公司（2302 已下市不算）
        assert queries.punish_by_industry(conn, days[0], day) == [{"industry_code": "24", "punishments": 1, "stocks": 1,
                                                                   "companies": 2}]



def prediction(day, stock, p_notice, target, p_counted=None, p_clause1=None):
    """app_notice_prediction 的一列（測試用；backfilled 由 replace_predictions 填）。"""
    p_counted = p_notice if p_counted is None else p_counted
    return {"trade_date": day, "stock_id": stock, "target_date": target, "p_notice": p_notice, "p_counted": p_counted,
            "p_clause1": p_counted if p_clause1 is None else p_clause1, "ret6": 30.0, "volume_ratio60": 4.0,
            "notices10": 2}


def test_predictions_replace_hit_states_and_accuracy(db):
    """寫入：同一天重寫只留新的；回算的不蓋掉實際算的。答案 hit：被列＝true、那天整理好但沒被列＝false、
    還沒整理好＝NULL、後來臨時休市＝NULL。聽牌的觸發處置：只差連續 3 次第 1 款的（1111）看第 1 款，其他路（3333）看第 1～8 款。
    API：只列機率 ≥ 門檻的、聽牌的另列；準確率只算知道答案的。"""
    d1, d2, d3, d4 = (datetime.date(2026, 12, n) for n in (14, 15, 16, 17))
    with db.begin() as conn:
        run = lambda sql, rows: conn.execute(sqlalchemy.text(sql), rows)   # noqa: E731
        run("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES (:d, :t)",
            [{"d": d1, "t": True}, {"d": d2, "t": True}, {"d": d3, "t": False}])   # 12/16 後來颱風休市
        run("INSERT INTO stage_notice_day (query_date, notice_count) VALUES (:d, 1)", [{"d": d} for d in (d1, d2, d3)])
        run("INSERT INTO stage_notice_clause (trade_date, stock_id, clause) VALUES (:d, :s, :c)",
            [{"d": d1, "s": "1111", "c": 1}, {"d": d2, "s": "1111", "c": 10}, {"d": d2, "s": "3333", "c": 2}])
        run("INSERT INTO stage_company (company_id, short_name, full_name, industry_code, snapshot_date) "
            "VALUES (:c, :n, :n, '24', '2026-12-01')", [{"c": "1111", "n": "甲"}, {"c": "2222", "n": "乙"}, {"c": "3333", "n": "丙"}])
        run("INSERT INTO app_progress (trade_date, stock_id, count_start, streak3, streak5, in10, in30, streak3_left, "
            "streak5_left, in10_left, in30_left, steps_left, has_full_history, process_date) "
            "VALUES (:d, :s, :d, 2, 2, 2, 2, :a, :b, :c, 10, 1, TRUE, :d)",
            [{"d": d1, "s": "1111", "a": 1, "b": 3, "c": 4},       # 只差連續 3 次第 1 款
             {"d": d1, "s": "3333", "a": None, "b": 3, "c": 1}])  # 10 天內 6 次：第 1～8 款都算

    first = pd.DataFrame([prediction(d1, "1111", 0.4, d2), prediction(d1, "2222", 0.3, d2)])
    assert predict_task.replace_predictions(first, d1, backfilled=False) == 2
    again = pd.DataFrame([prediction(d1, "1111", 0.8, d2, p_counted=0.6, p_clause1=0.3),
                          prediction(d1, "2222", 0.7, d2, p_counted=0.1), prediction(d1, "3333", 0.4, d2, p_counted=0.35)])
    assert predict_task.replace_predictions(again, d1, backfilled=False) == 3              # 重寫：換成新的
    assert predict_task.replace_predictions(first, d1, backfilled=True) == 0              # 實際算過的不蓋
    later = pd.DataFrame([prediction(d2, "1111", 0.9, d3), prediction(d3, "1111", 0.9, d4)])
    for day, rows in later.groupby("trade_date"):
        predict_task.replace_predictions(rows, day, backfilled=True)

    with db.connect() as conn:
        hits = dict(conn.execute(sqlalchemy.text(
            "SELECT trade_date, hit FROM app_prediction_result WHERE stock_id = '1111'")).fetchall())
        assert hits == {d1: True, d2: None, d3: None}   # 12/15 被列；12/16 休市；12/17 還沒有注意股
        punish = {s: (p, h) for s, p, h in conn.execute(sqlalchemy.text(
            "SELECT stock_id, ROUND(p_punish::numeric, 2), punish_hit FROM app_prediction_result WHERE trade_date = :d"), {"d": d1})}
        assert {s: (float(p) if p is not None else None, h) for s, (p, h) in punish.items()} == {
            "1111": (0.3, False),     # 只差第 1 款：看 p_clause1；12/15 只列第 10 款，沒觸發
            "2222": (None, None),     # 不是聽牌
            "3333": (0.35, True)}     # 第 1～8 款都算：看 p_counted；12/15 列第 2 款，觸發
        # 再校正：以前知道結果的聽牌股不到 MIN_PUNISH_CASES 個，不寫參數，網頁照用原本的
        assert predict_task.calibrate_punish(d1) == 0
        assert conn.execute(sqlalchemy.text(
            "SELECT ROUND(p_punish::numeric, 2) FROM app_prediction_result WHERE trade_date = :d AND stock_id = '1111'"),
            {"d": d1}).scalar() == decimal.Decimal("0.30")
        # 有參數就套上去（intercept ln 3、slope 1＝勝算乘 3）；不是聽牌的照樣是 NULL
        conn.execute(sqlalchemy.text(
            "INSERT INTO app_punish_calibration (trade_date, intercept, slope, cases) VALUES (:d, LN(3), 1, 60)"), {"d": d1})
        punish = dict(conn.execute(sqlalchemy.text(
            "SELECT stock_id, ROUND(p_punish::numeric, 2) FROM app_prediction_result WHERE trade_date = :d"), {"d": d1}).fetchall())
        assert {s: float(p) if p is not None else None for s, p in punish.items()} == {
            "1111": 0.56,     # 0.3 → 勝算 3/7×3 → 0.5625
            "2222": None,
            "3333": 0.62}     # 0.35 → 0.617，比 p_notice（0.4）高
        # 被列注意的清單取兩個裡大的：觸發處置一定要先被列
        assert {r["stock_id"]: round(r["p_notice"], 2) for r in queries.notice_predictions(conn, d1, 0.5)["notice"]} == {
            "1111": 0.8, "2222": 0.7, "3333": 0.62}
        conn.execute(sqlalchemy.text("DELETE FROM app_punish_calibration"))
        assert conn.execute(sqlalchemy.text(
            "SELECT hit FROM app_prediction_result WHERE trade_date = :d AND stock_id = '2222'"), {"d": d1}).scalar() is False

        pred = queries.notice_predictions(conn, d1, 0.5)
        assert pred["target_date"] == d2
        assert [(r["stock_id"], r["stock_name"]) for r in pred["notice"]] == [("1111", "甲"), ("2222", "乙")]
        assert pred["punish"] == []                                          # 1111 被列第 1～8 款的機率 60%，但要第 1 款（30%）
        assert [r["stock_id"] for r in queries.notice_predictions(conn, d1, 0.3)["punish"]] == ["3333", "1111"]
        assert queries.notice_predictions(conn, datetime.date(2026, 12, 1), 0.5) == {"target_date": None, "notice": [], "punish": []}
        # 準確率：12/14 機率 ≥ 50% 的兩檔（1111 中、2222 沒中）；12/14 被列的 1111 隔天又被列（基準 1／1）
        assert queries.prediction_accuracy(conn, d1, d4, 0.5) == {"days": 1, "flagged": 2, "hits": 1, "listed": 1, "listed_hits": 1,
                                                                   "punish_flagged": 0, "punish_hits": 0}


def test_target_day_follows_calendar_then_holidays(db):
    """預測的目標日：交易日曆有的照實際（12/16 沒交易），之後推算（週末、休市日跳過；「…交易日」照算）。"""
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES (:d, :t)"),
                     [{"d": datetime.date(2026, 12, 15), "t": True}, {"d": datetime.date(2026, 12, 16), "t": False},
                      {"d": datetime.date(2026, 12, 17), "t": True}])
        conn.execute(sqlalchemy.text("INSERT INTO stage_holiday (holiday_date, holiday_name) VALUES (:d, :n)"),
                     [{"d": datetime.date(2026, 12, 18), "n": "測試休市"}])
    assert predict_task.target_day(datetime.date(2026, 12, 15)) == datetime.date(2026, 12, 17)
    assert predict_task.target_day(datetime.date(2026, 12, 17)) == datetime.date(2026, 12, 21)   # 12/18 休市、週末
    with db.begin() as conn:   # 最後一個交易日之後，日曆已經知道 12/21 颱風沒交易：不能當成推算的交易日
        conn.execute(sqlalchemy.text("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES ('2026-12-21', FALSE)"))
    assert predict_task.target_day(datetime.date(2026, 12, 17)) == datetime.date(2026, 12, 22)
    with db.connect() as conn:   # 統計頁的之後幾個交易日也一樣跳過 12/21
        assert queries.next_trading_days(conn, datetime.date(2026, 12, 17), count=2) == [
            datetime.date(2026, 12, 22), datetime.date(2026, 12, 23)]
    with db.begin() as conn:   # 週六補行交易（名稱是「…交易日」）：預測、統計頁都算那天
        conn.execute(sqlalchemy.text("INSERT INTO stage_holiday (holiday_date, holiday_name) VALUES ('2026-12-26', '補行交易日')"))
    assert predict_task.target_day(datetime.date(2026, 12, 25)) == datetime.date(2026, 12, 26)
    with db.connect() as conn:
        assert queries.next_trading_days(conn, datetime.date(2026, 12, 24), count=3) == [
            datetime.date(2026, 12, 25), datetime.date(2026, 12, 26), datetime.date(2026, 12, 28)]
    with db.begin() as conn:   # 日曆中間缺幾天（市場成交還沒抓到）、後面已經有 2027/01/02 週六：缺的照推算，不當成沒交易
        conn.execute(sqlalchemy.text("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES ('2027-01-02', FALSE)"))
    assert predict_task.target_day(datetime.date(2026, 12, 17)) == datetime.date(2026, 12, 22)


def test_predict_skips_a_day_it_cannot_predict(db):
    """那天沒有資料（例如只缺收盤行情）就跳過、不算失敗：股價線照樣是綠的，統計頁寫「這天沒有預測」。"""
    assert "跳過" in predict_task.predict_notice("20261217")
    assert count(db, "app_notice_prediction") == 0


def test_punish_returns_with_taiex_and_next_punishment(db):
    """處置後股價：處置前一天、處置最後一天、出關後第 5 個交易日的收盤和加權指數（同一天）。
    6533 第一次處置 11/03～11/05，出關後第 3 天（11/10）又開始第二次：next_within5、出關後 5 日的收盤、指數為 NULL。
    2330 處置 11/03～11/04、11/05 沒有成交（處置期間最後一個有成交的收盤是 11/04），出關後第 5 天 11/12 的收盤照算。"""
    days = list(pd.bdate_range("2026-11-02", "2026-11-13").date)
    with db.begin() as conn:
        run = lambda sql, rows: conn.execute(sqlalchemy.text(sql), rows)   # noqa: E731
        run("INSERT INTO stage_trading_day (trade_date, is_trading, taiex_index) VALUES (:d, TRUE, :t)",
            [{"d": d, "t": 20000 + i * 100} for i, d in enumerate(days)])
        run("INSERT INTO stage_company (company_id, short_name, full_name, industry_code, snapshot_date) "
            "VALUES (:c, :c, :c, '24', '2026-11-02')",
            [{"c": "6533"}, {"c": "2330"}])
        run("INSERT INTO stage_stock_price (trade_date, stock_id, stock_name, close_price, price_change) VALUES (:d, :s, :s, :p, 0)",
            [{"d": d, "s": "6533", "p": 100 + i} for i, d in enumerate(days)]
            + [{"d": d, "s": "2330", "p": 500 + i * 10} for i, d in enumerate(days) if d != datetime.date(2026, 11, 5)])
        run("INSERT INTO stage_punish (announce_date, stock_id, stock_name, trigger_condition, period_start, period_end, "
            "measure_type, content, has_star_mark) VALUES (:a, :s, :s, '連續三次', :p, :e, '第一次處置', '', FALSE)",
            [{"a": days[0], "s": "6533", "p": days[1], "e": days[3]}, {"a": days[5], "s": "6533", "p": days[6], "e": days[8]},
             {"a": days[0], "s": "2330", "p": days[1], "e": days[3]}])
    with db.connect() as conn:
        rows = {(r["stock_id"], r["period_start"]): r for r in queries.punish_returns(conn, days[0], days[-1])}
    first, again, tsmc = rows[("6533", days[1])], rows[("6533", days[6])], rows[("2330", days[1])]
    assert (first["before_date"], float(first["before_close"]), float(first["before_taiex"])) == (days[0], 100, 20000)
    assert (first["end_date"], float(first["end_close"]), float(first["end_taiex"])) == (days[3], 103, 20300)
    assert first["next_within5"] and first["after5_close"] is None and first["after5_taiex"] is None
    assert not again["next_within5"] and again["after5_date"] is None   # 出關後第 5 個交易日還沒到
    assert (tsmc["end_date"], float(tsmc["end_close"]), float(tsmc["end_taiex"])) == (days[2], 520, 20200)   # 11/05 沒成交
    assert (tsmc["after5_date"], float(tsmc["after5_close"]), float(tsmc["after5_taiex"])) == (days[8], 580, 20800)
    assert not tsmc["next_within5"]


def test_episodes_group_one_step_days_and_price_after_ten_days(db):
    """每一段聽牌（直接寫 app_progress，不跑規則引擎）：
    A：11/03 差 2、11/04 聽牌、11/05 差 2、11/06 差 3 → 聽牌一段，沒被處置（差 2 的日子不算）；
       聽牌第一天 11/04 收盤 102 → 之後第 10 個交易日 11/18 收盤 112，同兩天的加權指數 20200 → 21200。
    B：11/23、11/24 聽牌，11/25 公布處置 → 被處置；第 10 個交易日還沒到。
    C：最後一天 11/27 才聽牌：還不知道結果，不列。"""
    days = list(pd.bdate_range("2026-11-02", "2026-11-27").date)
    left = {"A": [3, 2, 1, 2, 3], "B": [None] * 14 + [3, 1, 1], "C": [None] * 19 + [1]}
    with db.begin() as conn:
        run = lambda sql, rows: conn.execute(sqlalchemy.text(sql), rows)   # noqa: E731
        run("INSERT INTO stage_trading_day (trade_date, is_trading, taiex_index) VALUES (:d, TRUE, :t)",
            [{"d": d, "t": 20000 + i * 100} for i, d in enumerate(days)])
        run("INSERT INTO stage_company (company_id, short_name, full_name, industry_code, snapshot_date) "
            "VALUES (:c, :c, :c, '24', '2026-11-02')", [{"c": c} for c in left])
        run("INSERT INTO stage_stock_price (trade_date, stock_id, stock_name, close_price, price_change) VALUES (:d, 'A', 'A', :p, 0)",
            [{"d": d, "p": 100 + i} for i, d in enumerate(days)])
        run("INSERT INTO stage_punish (announce_date, stock_id, stock_name, trigger_condition, period_start, period_end, "
            "measure_type, content, has_star_mark) VALUES (:a, 'B', 'B', '連續三次', :s, :e, '第一次處置', '', FALSE)",
            [{"a": days[17], "s": days[18], "e": days[19]}])
        rows = [{"d": days[i], "s": stock, "steps": steps}
                for stock, values in left.items() for i, steps in enumerate(values) if steps is not None]
        run("INSERT INTO app_progress (trade_date, stock_id, count_start, streak3, streak5, in10, in30, "
            "steps_left, has_full_history, process_date) VALUES (:d, :s, :d, 0, 0, 0, 0, :steps, TRUE, :d)", rows)
        run("INSERT INTO app_progress (trade_date, stock_id, count_start, streak3, streak5, in10, in30, has_full_history, "
            "process_date, punished_by) VALUES (:d, 'B', :d, 3, 0, 0, 0, TRUE, :d, 'in30')", [{"d": days[17]}])   # 11/25 達標
    with db.connect() as conn:
        near = queries.episodes(conn, days[0], days[-1])
    assert [(e["stock_id"], e["first_day"], e["punished"]) for e in near] == [("A", days[2], False), ("B", days[15], True)]
    a, b = near[0], near[1]
    assert (a["first_close"], a["day10"], a["close10"], a["first_taiex"], a["taiex10"]) == (102, days[12], 112, 20200, 21200)
    assert b["close10"] is None and b["day10"] is None   # 第 10 個交易日還沒到


def test_halted_days_are_missing_from_the_whole_price_list(db):
    """停止買賣：那天的收盤行情整理好了，這檔有成交、沒成交的兩張表都沒有，而且以前有過收盤價。
    A：11/03、11/04 不在收盤行情裡（停止買賣）；B：11/03 有列、沒成交（不算）；C：11/04 才第一次有收盤價（之前還沒上市，不算）。"""
    days = list(pd.bdate_range("2026-11-02", "2026-11-05").date)
    prices = [(days[0], "A"), (days[3], "A"), (days[0], "B"), (days[1], "B"), (days[2], "B"), (days[3], "B"),
              (days[2], "C"), (days[3], "C")] + [(d, "D") for d in days]   # D 每天都有：每天的收盤行情都整理好了
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("INSERT INTO stage_stock_price (trade_date, stock_id, stock_name, close_price, price_change) "
                                     "VALUES (:d, :s, :s, 10, 0)"), [{"d": d, "s": s} for d, s in prices])
        conn.execute(sqlalchemy.text("INSERT INTO stage_stock_untraded (trade_date, stock_id, stock_name) VALUES (:d, :s, :s)"),
                     [{"d": days[1], "s": "B"}] + [{"d": d, "s": "E"} for d in days[:3]])   # E 每天都沒成交；11/05 沒有沒成交的資料
        conn.execute(sqlalchemy.text("DELETE FROM stage_stock_price WHERE stock_id = 'B' AND trade_date = :d"), {"d": days[1]})
    with db.connect() as conn:
        assert queries.halted_days(conn, "A", days[0], days[-1]) == [days[1], days[2]]
        # 沒成交的表還沒有那天（還沒回補）：分不出是沒成交還是停止買賣，不算停止買賣
        conn.execute(sqlalchemy.text("DELETE FROM stage_stock_untraded WHERE trade_date = :d"), {"d": days[2]})
        assert queries.halted_days(conn, "A", days[0], days[-1]) == [days[1]]
        assert queries.halted_days(conn, "B", days[0], days[-1]) == []
        assert queries.halted_days(conn, "C", days[0], days[-1]) == []


# ---------- analyze 算之前的檢查：往前 30 個營業日都要有資料 ----------
def test_analyze_needs_every_day_in_window(db):
    days = list(pd.bdate_range("2026-11-02", "2026-11-06").date)   # 11/02～11/06 五個營業日
    weekend = [datetime.date(2026, 11, 7), datetime.date(2026, 11, 8)]
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES (:d, :t)"),
                     [{"d": d, "t": True} for d in days] + [{"d": d, "t": False} for d in weekend])
        conn.execute(sqlalchemy.text("INSERT INTO stage_notice_day (query_date, notice_count) VALUES (:d, 0)"),
                     [{"d": d} for d in days if d != datetime.date(2026, 11, 4)])   # 11/04 的注意股沒抓到
        conn.execute(sqlalchemy.text("INSERT INTO stage_punish_day (query_date, punish_count) VALUES (:d, 0)"),
                     [{"d": d} for d in days])

    assert analyze_task.missing_inputs(datetime.date(2026, 11, 6)) == ["stage_notice_day/20261104"]   # 前面缺一天也不算
    assert analyze_task.missing_inputs(datetime.date(2026, 11, 3)) == []                               # 11/04 之前的不受影響
    assert analyze_task.missing_inputs(datetime.date(2026, 11, 9)) == ["stage_trading_day/20261109",
                                                                       "stage_notice_day/20261104"]   # 市場成交還沒到 11/09
    assert analyze_task.missing_inputs(datetime.date(2026, 10, 30)) == ["stage_notice_day/20261030"]  # 資料還沒開始
    with pytest.raises(RuntimeError, match="缺少必要的資料"):
        analyze_task.analyze_progress("20261106")


# ---------- 新聞：raw_stock_news → stage_news、stage_stock_news；raw_news_detail → stage_news_detail ----------
NEWS_LINK = "https://udn.com/news/1"


def stock_news_raw(stock_id):
    return {"msg": "success", "status": 200, "data": [
        {"date": "2026-11-20 01:00:00", "stock_id": stock_id, "link": NEWS_LINK, "source": "UDN", "title": "台積電 - UDN"}]}


def test_news_shared_by_two_stocks_joins_page_in_view(db):
    """同一則新聞兩檔都有：stage_news 一列、stage_stock_news 兩列；網頁的導言接得上（Python 算的 news_id 過得了 CHECK）；重跑筆數不變。"""
    put_raw("stock_news", "2330_20261120", stock_news_raw("2330"), "2026-11-21T09:00:00+08:00")
    put_raw("stock_news", "2317_20261120", stock_news_raw("2317"), "2026-11-21T09:01:00+08:00")
    page = {"final_url": NEWS_LINK, "content_type": "text/html",
            "head": "<head><meta property='og:description' content='台積電第三季財報驚豔。'></head>", "text_chars": 500}
    put_raw("news_detail", url_md5(NEWS_LINK), page, "2026-11-21T09:05:00+08:00")
    for _ in range(2):
        transform_task.transform_stock_news("2330", "20261120")
        transform_task.transform_stock_news("2317", "20261120")
        transform_task.transform_news_detail(url_md5(NEWS_LINK))

    assert (count(db, "stage_news"), count(db, "stage_stock_news"), count(db, "stage_news_detail")) == (1, 2, 1)
    with db.connect() as conn:
        rows = conn.execute(sqlalchemy.text("SELECT stock_id, title, lead FROM app_stock_news ORDER BY stock_id")).all()
    assert [tuple(r) for r in rows] == [("2317", "台積電", "台積電第三季財報驚豔。"), ("2330", "台積電", "台積電第三季財報驚豔。")]


def test_news_detail_done_skips_permanent_failures_only(db):
    """成功、被擋（403）、轉址（沒打）的不再抓；5xx 下次再試。"""
    repository.save_raw_record("news_detail", "ok", url="u1", http_status=200, body={"head": ""})
    repository.save_raw_record("news_detail", "blocked", url="u2", http_status=403, body={}, problem="HTTP 403")
    repository.save_raw_record("news_detail", "redirect", url="u3", http_status=None, body={}, problem="轉址連結")
    repository.save_raw_record("news_detail", "down", url="u4", http_status=503, body={}, problem="HTTP 503")
    assert repository.raw_keys_done("news_detail") == {"ok", "blocked", "redirect"}


def test_news_id_must_be_md5_of_link(db):
    """news_id 和 link 對不上（例如有一邊忘了去空白）：CHECK 擋下，不會默默接不起來。"""
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="stage_news_id_is_md5"), db.begin() as conn:
        conn.execute(sqlalchemy.text(
            "INSERT INTO stage_news (news_id, link, news_time, news_date, title) VALUES (:news_id, :link, :t, :d, 't')"),
            {"news_id": url_md5(NEWS_LINK + "x"), "link": NEWS_LINK, "t": V1, "d": V1.date()})


# ---------- ai_*：只新增 ----------
def test_announcement_label_inserted_twice_keeps_first(db):
    """同一個任務被送了兩次：同一則、同一版只留第一次的結果，不報錯。"""
    label = {"announcement_id": key_md5("6108", "20261114", 3), "prompt_version": "v2",
             "category": "營運", "is_correction": False, "has_news": True, "is_negative": False, "summary": "第一次", "reason": "r",
             "summary_ok": True, "model": "claude-haiku-5-5"}
    repository.insert_announcement_label(label)
    repository.insert_announcement_label({**label, "summary": "第二次"})
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT summary FROM ai_announcement_label")).scalars().all() == ["第一次"]


def test_news_summary_listed_once_and_shown_in_view(db):
    """被關注的股票、有網頁、全文夠長的新聞才列出來摘要；摘要過就不再列；通過檢查的摘要出現在 app_stock_news。"""
    put_raw("stock_news", "2330_20261120", stock_news_raw("2330"), "2026-11-21T09:00:00+08:00")
    put_raw("news_detail", url_md5(NEWS_LINK), {"final_url": NEWS_LINK, "head": "", "text_chars": 500}, "2026-11-21T09:05:00+08:00")
    transform_task.transform_stock_news("2330", "20261120")
    transform_task.transform_news_detail(url_md5(NEWS_LINK))
    day = datetime.date(2026, 11, 20)
    assert repository.list_unsummarized_news(day, day, "v1", 200) == []   # 2330 這段期間沒被關注
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES (:d, TRUE)"), {"d": day})
        conn.execute(sqlalchemy.text("INSERT INTO stage_company (company_id, short_name, full_name, industry_code, snapshot_date) "
                                     "VALUES ('2330', '台積電', '台積電', '24', :d)"), {"d": day})
        conn.execute(sqlalchemy.text(
            "INSERT INTO stage_notice (trade_date, stock_id, stock_name, reason_text) VALUES (:d, '2330', '台積電', 'r')"), {"d": day})
        conn.execute(sqlalchemy.text("INSERT INTO stage_notice_clause (trade_date, stock_id, clause) VALUES (:d, '2330', 1)"), {"d": day})
    assert repository.list_unsummarized_news(day, day, "v1", 200) == [url_md5(NEWS_LINK)]
    assert repository.list_unsummarized_news(day, day, "v1", 1000) == []   # 全文太短

    # 網頁打不開、全文太短：記一列「跳過」，1 天內不再排、網站不顯示；超過 1 天再試，成功就換成真的摘要
    news_id = url_md5(NEWS_LINK)
    repository.insert_news_summary({"news_id": news_id, "prompt_version": "v0", "summary": "", "summary_ok": False,
                                    "model": repository.NEWS_SKIPPED_MODEL})
    assert repository.list_unsummarized_news(day, day, "v0", 200) == [] and repository.has_news_summary(news_id, "v0")
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("UPDATE tw_stock.ai_news_summary SET summarized_at = LOCALTIMESTAMP - INTERVAL '25 hours'"))
    assert repository.list_unsummarized_news(day, day, "v0", 200) == [news_id] and not repository.has_news_summary(news_id, "v0")
    repository.insert_news_summary({"news_id": news_id, "prompt_version": "v0", "summary": "這次打開了", "summary_ok": True,
                                    "model": "m"})
    repository.insert_news_summary({"news_id": news_id, "prompt_version": "v0", "summary": "第二次", "summary_ok": True,
                                    "model": "m"})   # 已經有真的摘要：不動
    with db.connect() as conn:
        summary = conn.execute(sqlalchemy.text("SELECT summary FROM tw_stock.ai_news_summary WHERE prompt_version = 'v0'")).scalar()
        assert summary == "這次打開了"
        conn.execute(sqlalchemy.text("DELETE FROM tw_stock.ai_news_summary WHERE prompt_version = 'v0'"))
        conn.commit()

    row = {"news_id": url_md5(NEWS_LINK), "prompt_version": "v1", "summary": "台積電財報亮眼", "summary_ok": True, "model": "m"}
    repository.insert_news_summary(row)
    repository.insert_news_summary({**row, "summary": "第二次"})   # 同一版再寫一次：不動
    assert repository.list_unsummarized_news(day, day, "v1", 200) == []
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT ai_summary FROM app_stock_news")).scalar() == "台積電財報亮眼"


def test_announcement_id_matches_sql_and_joins_detail(db):
    """Python 算的 announcement_id 過得了 CHECK（等於 SQL 的 md5）；app_announcement 用它接上全文。"""
    announcement = pd.DataFrame({"company_id": ["9908"], "announce_date": [datetime.date(2026, 11, 2)],
                                 "enter_date": [datetime.date(2026, 11, 2)], "serial_number": [1],
                                 "announce_time": ["14:39:07"], "company_name": ["大台北"], "subject": ["公告第三季財報"]})
    announcement.insert(4, "announcement_id", transformer.announcement_ids(announcement))
    detail = announcement[["company_id", "enter_date", "serial_number", "announcement_id"]].assign(
        announce_clause="第31款", fact_date=datetime.date(2026, 11, 5), content="全文")
    transform_task.upsert_stage({"stage_announcement": announcement, "stage_announcement_detail": detail}, V1)
    with db.connect() as conn:
        row = conn.execute(sqlalchemy.text("SELECT announcement_id, content FROM app_announcement")).one()
    assert row.announcement_id == key_md5("9908", "20261102", 1) and row.content == "全文"
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="stage_announcement_id_is_md5"), db.begin() as conn:
        conn.execute(sqlalchemy.text("UPDATE stage_announcement SET announcement_id = :bad"), {"bad": "0" * 32})


def test_app_announcement_labels_come_from_ai_with_keyword_fallback(db):
    """更正、說明的標記：有公告分類的結果就用它；還沒分類（剛發的公告）用主旨關鍵字。"""
    announcement = pd.DataFrame({"company_id": ["9908"], "announce_date": [datetime.date(2026, 11, 2)],
                                 "enter_date": [datetime.date(2026, 11, 2)], "serial_number": [1],
                                 "announce_time": ["14:39:07"], "company_name": ["大台北"], "subject": ["更正第三季財報"]})
    announcement.insert(4, "announcement_id", transformer.announcement_ids(announcement))
    transform_task.upsert_stage({"stage_announcement": announcement}, V1)
    query = sqlalchemy.text("SELECT is_correction, is_explanation, category, ai_summary FROM app_announcement")
    with db.connect() as conn:
        assert tuple(conn.execute(query).one()) == (True, False, None, None)    # 還沒分類：主旨有「更正」
    repository.insert_announcement_label({
        "announcement_id": key_md5("9908", "20261102", 1), "prompt_version": "v2", "category": "澄清／回應媒體",
        "is_correction": False, "has_news": False, "is_negative": True, "summary": "澄清媒體報導", "reason": "r",
        "summary_ok": True, "model": "m"})
    with db.connect() as conn:
        assert tuple(conn.execute(query).one()) == (False, True, "澄清／回應媒體", "澄清媒體報導")   # 用公告分類的判斷
    with db.connect() as conn:   # 壞消息另外一欄
        assert conn.execute(sqlalchemy.text("SELECT is_negative FROM app_announcement")).scalar() is True


def test_news_rag_ranks_by_cosine_and_card_summary_shows_in_app_card(db):
    """pgvector：向量寫得進去（重寫是換掉，不重複）、照 cosine 距離排；卡片 AI 摘要通過檢查的才出現在 app_card。"""
    put_raw("stock_news", "2330_20261120", stock_news_raw("2330"), "2026-11-21T09:00:00+08:00")
    transform_task.transform_stock_news("2330", "20261120")
    vector = "[" + ",".join(["1.0"] + ["0.0"] * 1023) + "]"
    day = datetime.date(2026, 11, 20)
    [todo] = repository.list_news_to_embed(day, day, "m")
    assert todo["news_id"] == url_md5(NEWS_LINK) and todo["input_hash"] is None
    for text_hash in ("a" * 32, "b" * 32):
        repository.save_news_embeddings([{"news_id": url_md5(NEWS_LINK), "model": "m", "embedding": vector, "input_hash": text_hash}])
    assert repository.list_news_to_embed(day, day, "m")[0]["input_hash"] == "b" * 32 and count(db, "ai_news_embedding") == 1
    [news] = repository.stock_news_candidates("2330", day, day, "m", vector)
    assert news["news_id"] == url_md5(NEWS_LINK) and abs(news["similarity"] - 1.0) < 1e-6

    with db.begin() as conn:   # app_card 要有一列（app_progress）
        conn.execute(sqlalchemy.text(
            "INSERT INTO app_progress (trade_date, stock_id, count_start, streak3, streak5, in10, in30, has_full_history, process_date) "
            "VALUES (:d, '2330', :d, 1, 1, 1, 1, TRUE, :d)"), {"d": day})
    row = {"card_id": key_md5("2330", "20261120"), "prompt_version": "v1", "stock_id": "2330", "card_date": day,
           "summary": "因累積漲幅太大被列注意。", "news_ids": [url_md5(NEWS_LINK)], "input_hash": "0" * 32,
           "summary_ok": True, "reused": False, "model": "m"}
    repository.insert_card_summary(row)
    with db.connect() as conn:
        card = conn.execute(sqlalchemy.text("SELECT ai_summary, ai_summary_news_ids, ai_summary_failed_version FROM app_card")).one()
    assert card.ai_summary == "因累積漲幅太大被列注意。" and card.ai_summary_news_ids == [url_md5(NEWS_LINK)]
    assert card.ai_summary_failed_version is None
    # 新一版（v2）沒通過檢查：照樣顯示 v1 的摘要；ai_summary_failed_version 是最新寫過那一版
    repository.insert_card_summary({**row, "prompt_version": "v2", "summary_ok": False})
    with db.connect() as conn:
        card = conn.execute(sqlalchemy.text("SELECT ai_summary, ai_summary_failed_version FROM app_card")).one()
    assert (card.ai_summary, card.ai_summary_failed_version) == ("因累積漲幅太大被列注意。", "v2")
    with db.begin() as conn:   # 下面只看 v1
        conn.execute(sqlalchemy.text("DELETE FROM tw_stock.ai_card_summary WHERE prompt_version = 'v2'"))
    assert repository.previous_card_summary("2330", datetime.date(2026, 11, 21), "v1")["summary"] == row["summary"]

    # 寫完以後又出現新的公告：不算寫過（下一輪重寫）；重寫換掉原本那列。announcement_count 是 NULL 的舊列不重寫
    assert repository.has_card_summary("2330", day, "v1")   # 舊列（NULL）
    repository.insert_card_summary({**row, "announcement_count": 0})
    assert repository.has_card_summary("2330", day, "v1")   # 0 則公告，現在也 0 則
    with db.begin() as conn:
        conn.execute(sqlalchemy.text(
            "INSERT INTO tw_stock.stage_announcement (company_id, announce_date, enter_date, serial_number, announcement_id, "
            "announce_time, company_name, subject) "
            "VALUES ('2330', :d, :d, 9, md5('2330_20261120_9'), '19:30', '台積電', '傍晚的公告')"), {"d": day})
    assert not repository.has_card_summary("2330", day, "v1")
    # 重寫的沒通過檢查：留著原本通過的摘要，只更新公告則數（不會一直重排）
    repository.insert_card_summary({**row, "summary": "沒通過。", "summary_ok": False, "announcement_count": 1})
    assert repository.has_card_summary("2330", day, "v1")
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT summary, summary_ok FROM tw_stock.ai_card_summary")).one() == (row["summary"], True)
    repository.insert_card_summary({**row, "summary": "重送的。", "announcement_count": 1})   # 公告則數一樣（任務送了兩次）：不動
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT summary FROM tw_stock.ai_card_summary")).scalar() == row["summary"]
    repository.insert_card_summary({**row, "summary": "重寫了。", "announcement_count": 2})   # 又多一則公告：換成新的
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT summary FROM tw_stock.ai_card_summary")).scalars().all() == ["重寫了。"]


def test_same_story_grouped_and_listed_once(db):
    """三家報同一件事（向量很像）、一則別的事：同一件事歸到最早那則；API 的新聞列表只列一則，寫其他媒體。"""
    same = "[" + ",".join(["1.0"] + ["0.0"] * 1023) + "]"
    other = "[" + ",".join(["0.0", "1.0"] + ["0.0"] * 1022) + "]"
    news = [("https://a.com/1", "09:00", "UDN", "健策接獲大單", same), ("https://b.com/1", "10:00", "自由時報", "健策拿下訂單", same),
            ("https://c.com/1", "11:00", "鉅亨網", "健策接獲大單", same), ("https://d.com/1", "12:00", "UDN", "健策除息", other),
            ("https://g.com/1", "12:30", "CMoney", "3653 健策 - 明天會漲嗎- 股市爆料同學會",
             "[" + ",".join(["0.0"] * 4 + ["1.0"] + ["0.0"] * 1019) + "]"),   # 論壇貼文：新聞列表不列
            ("https://e.com/1", "13:00", "CMoney", "【下週觀察】健策跌近一成仍留3清單",
             "[" + ",".join(["0.0"] * 3 + ["1.0"] + ["0.0"] * 1020) + "]"),
            ("https://f.com/1", "14:00", "CMoney投資網誌", "【下週觀察】健策跌近一成仍留3清單-起漲K線",
             "[" + ",".join(["0.0", "0.0", "1.0"] + ["0.0"] * 1021) + "]")]   # 向量不像，但標題是同一篇
    with db.begin() as conn:
        for link, time, publisher, title, vector in news:
            conn.execute(sqlalchemy.text(
                "INSERT INTO stage_news (news_id, link, news_time, news_date, publisher, title) "
                "VALUES (md5(:link), :link, :t, :d, :p, :title)"),
                {"link": link, "t": datetime.datetime.fromisoformat(f"2026-11-20T{time}"), "d": datetime.date(2026, 11, 20),
                 "p": publisher, "title": title})
            conn.execute(sqlalchemy.text("INSERT INTO stage_stock_news (stock_id, news_id) VALUES ('3653', md5(:link))"), {"link": link})
            conn.execute(sqlalchemy.text(
                "INSERT INTO ai_news_embedding (news_id, model, embedding, input_hash) VALUES (md5(:link), :m, CAST(:v AS vector), :h)"),
                {"link": link, "m": ai_task.EMBED_MODEL, "v": vector, "h": "0" * 32})
    for _ in range(2):   # 重跑：換成一樣的結果，不重複
        assert "3 則和別則是同一件事" in ai_task.group_news_stories("20261120", "20261120")
    assert count(db, "ai_news_story") == 7
    day = datetime.date(2026, 11, 20)
    with db.connect() as conn:
        listed = queries.stock_news(conn, "3653", day, day)
    assert [(n["title"], n["also_reported_by"]) for n in listed] == [
        ("【下週觀察】健策跌近一成仍留3清單", ["CMoney投資網誌"]), ("健策除息", []), ("健策接獲大單", ["自由時報", "鉅亨網"])]


def test_card_summary_reads_only_stage_and_ai(db):
    """卡片 AI 摘要只讀 stage 和公告分類：要寫哪幾張（和監控名單同一批：往前 30 個交易日被列注意過的上市公司，
    stage_watched_stock）、事實（今天沒被列注意的帶最近一次被列注意）、公告。"""
    day = datetime.date(2026, 11, 20)
    with db.begin() as conn:

        def run(sql, **params):
            return conn.execute(sqlalchemy.text(sql), params)
        for company in ("2330", "2317", "1101", "9910"):
            run("INSERT INTO stage_company (company_id, short_name, full_name, industry_code, snapshot_date) "
                "VALUES (:c, :c, :c, '24', :d)", c=company, d=day)
        for trading in (datetime.date(2026, 11, 18), datetime.date(2026, 11, 19), day):
            run("INSERT INTO stage_trading_day (trade_date, is_trading) VALUES (:d, TRUE)", d=trading)
            run("INSERT INTO stage_notice_day (query_date, notice_count) VALUES (:d, 1)", d=trading)   # 那天的注意股、
            run("INSERT INTO stage_punish_day (query_date, punish_count) VALUES (:d, 1)", d=trading)   # 處置股整理好了
        # 這幾檔 11/20 的新聞清單、11 月的公告清單抓到了（9910 沒抓：不寫）。
        # 抓取時間固定在 11/20 晚上：用現在的話，過了 11/21 08:00 就算完整清單，後面「注意股比清單晚抓」那段就測不到
        for stock in ("1101", "2317", "2330"):
            for source, key in (("raw_stock_news", f"{stock}_20261120"), ("raw_announcement", f"{stock}_202611"),
                                ("raw_announcement", f"{stock}_202610")):   # 上個月的公告清單也抓過
                run(f"INSERT INTO {source} (raw_key, fetched_at, http_status, ok, url, body) "
                    "VALUES (:k, '2026-11-20 20:00', 200, TRUE, 'test', '{}')", k=key)
        run("INSERT INTO stage_notice (trade_date, stock_id, stock_name, reason_text) "   # 1101：前兩天被列注意，今天沒有
            "VALUES (:d, '1101', '台泥', '最近六個營業日累積收盤價漲幅達32.10%')", d=datetime.date(2026, 11, 18))
        run("INSERT INTO stage_notice_clause (trade_date, stock_id, clause) VALUES (:d, '1101', 1)", d=datetime.date(2026, 11, 18))
        run("INSERT INTO stage_notice (trade_date, stock_id, stock_name, reason_text) "   # 2317：昨天被列注意、今天在注意累計名單上
            "VALUES (:d, '2317', '鴻海', '最近六個營業日累積收盤價漲幅達30.00%')", d=datetime.date(2026, 11, 19))
        run("INSERT INTO stage_notice_clause (trade_date, stock_id, clause) VALUES (:d, '2317', 1)", d=datetime.date(2026, 11, 19))
        run("INSERT INTO stage_notice (trade_date, stock_id, stock_name, reason_text) "
            "VALUES (:d, '2330', '台積電', '最近六個營業日累積收盤價跌幅達37.82%')", d=day)
        for stock in ("2317", "084028"):   # 084028 是權證，不是上市公司
            run("INSERT INTO stage_punish_watchlist (data_date, stock_id, stock_name, progress_text) "
                "VALUES (:d, :s, :s, '連續二次')", d=day, s=stock)
        for clause in (13, 1):
            run("INSERT INTO stage_notice_clause (trade_date, stock_id, clause) VALUES (:d, '2330', :c)", d=day, c=clause)
        run("INSERT INTO stage_stock_price (trade_date, stock_id, stock_name, close_price, price_change) "
            "VALUES (:d, '2330', '台積電', 900, -100)", d=day)
        run("INSERT INTO stage_punish (announce_date, stock_id, stock_name, trigger_condition, period_start, period_end, "
            "measure_type, match_interval_minutes, content, has_star_mark) "
            "VALUES (:d, '2330', '台積電', '連續三次', :s, :e, '第一次處置', 5, '…', FALSE)",
            d=day, s=datetime.date(2026, 11, 17), e=datetime.date(2026, 11, 23))
        announcement_id = key_md5("2330", "20261119", 1)
        run("INSERT INTO stage_announcement (company_id, announce_date, enter_date, serial_number, announcement_id, "
            "announce_time, company_name, subject) VALUES ('2330', :d, :d, 1, :a, '15:00', '台積電', '公告子公司破產')",
            d=datetime.date(2026, 11, 19), a=announcement_id)
        run("INSERT INTO ai_announcement_label (announcement_id, prompt_version, category, is_correction, has_news, "
            "is_negative, summary, reason, summary_ok, model) "
            "VALUES (:a, 'v3', '其他', FALSE, TRUE, TRUE, '子公司破產', '…', TRUE, 'm')", a=announcement_id)

    assert repository.list_unsummarized_cards(day, day, "v8") == [("1101", day), ("2317", day), ("2330", day)]
    # 新聞線要查的公司：11/21（週六）沒有名單，用 11/20 的；權證、ETF 不算
    assert repository.watched_companies(day, datetime.date(2026, 11, 21)) == {day: {"1101", "2317", "2330"},
                                                                              datetime.date(2026, 11, 21): {"1101", "2317", "2330"}}
    # 11/19 收盤行情還沒整理好（股價線還在跑）：先不寫那天的卡片，不會寫成漏掉漲跌的摘要
    assert repository.list_unsummarized_cards(datetime.date(2026, 11, 19), day, "v8") == [("1101", day), ("2317", day), ("2330", day)]
    facts = repository.card_facts("2330", day)
    assert facts["is_listed_today"] and facts["reason_text"].startswith("最近六個") and facts["clauses"] == "1,13"
    assert float(facts["change_pct"]) == -10.0   # -100 ÷ (900 + 100)
    assert facts["punish"]["match_interval_minutes"] == 5 and facts["punish"]["period_end"] == datetime.date(2026, 11, 23)
    watch = repository.card_facts("2317", day)
    assert not watch["is_listed_today"] and watch["change_pct"] is None and watch["punish"] is None
    earlier = repository.card_facts("1101", day)   # 今天沒被列注意：帶最近一次被列注意
    assert not earlier["is_listed_today"] and earlier["stock_name"] == "台泥"
    assert earlier["last_notice"]["trade_date"] == datetime.date(2026, 11, 18) and earlier["last_notice"]["clauses"] == "1"
    assert repository.card_facts("9910", day) is None   # 沒被列注意過、沒處置、不在名單上：不是監控名單上的股票
    [announcement] = repository.recent_announcements("2330", datetime.date(2026, 10, 21), day)
    assert (announcement["category"], announcement["is_negative"], announcement["ai_summary"]) == ("其他", True, "子公司破產")
    # 11/20 的注意股在清單之後才抓到（清單是下午的舊的）：先不寫，等新聞線重抓
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("UPDATE stage_notice_day SET source_fetched_at = '2026-11-20 21:00' "
                                     "WHERE query_date = :d"), {"d": day})
    assert repository.list_unsummarized_cards(day, day, "v8") == []
    # 回補：注意股比清單晚抓，但清單已經完整（新聞清單隔天 08:00 以後抓的、公告清單那個月過完以後抓的）：照樣寫
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("UPDATE raw_stock_news SET fetched_at = '2026-11-21 09:00' WHERE raw_key LIKE '%_20261120'"))
        conn.execute(sqlalchemy.text("UPDATE raw_announcement SET fetched_at = '2026-12-01 09:00' WHERE raw_key LIKE '%_202611'"))
        conn.execute(sqlalchemy.text("UPDATE stage_notice_day SET source_fetched_at = '2026-12-02 09:00' WHERE query_date = :d"),
                     {"d": day})
    assert repository.list_unsummarized_cards(day, day, "v8") == [("1101", day), ("2317", day), ("2330", day)]
    with db.begin() as conn:
        conn.execute(sqlalchemy.text("UPDATE stage_notice_day SET source_fetched_at = NULL WHERE query_date = :d"), {"d": day})
    # 同一張卡片這一版失敗 3 次（例如 LLM 拒答）：不再問，不會一直花錢
    with db.begin() as conn:
        for _ in range(repository.MAX_FAILED_CALLS):
            conn.execute(sqlalchemy.text(
                "INSERT INTO ai_llm_call (task, ref_key, model, prompt_version, status, seconds, called_at) "
                "VALUES ('summarize_card', :k, 'm', 'v8', 'failure', 1, LOCALTIMESTAMP)"), {"k": key_md5("2330", "20261120")})
    assert repository.list_unsummarized_cards(day, day, "v8") == [("1101", day), ("2317", day)]
    assert ("2330", day) in repository.list_unsummarized_cards(day, day, "v9")   # 換 prompt 版本重新算
    # 之前的失敗之後寫好了，後來又出現新的公告：重寫只數寫好以後的失敗，照樣排
    repository.insert_card_summary({"card_id": key_md5("2330", "20261120"), "prompt_version": "v8", "stock_id": "2330",
                                    "card_date": day, "summary": "寫好了。", "news_ids": [], "input_hash": "0" * 32,
                                    "summary_ok": True, "reused": False, "model": "m", "announcement_count": 0,
                                    "summarized_at": date_utils.now().replace(tzinfo=None) + datetime.timedelta(minutes=1)})
    with db.begin() as conn:
        conn.execute(sqlalchemy.text(
            "INSERT INTO tw_stock.stage_announcement (company_id, announce_date, enter_date, serial_number, announcement_id, "
            "announce_time, company_name, subject) "
            "VALUES ('2330', :d, :d, 9, md5('2330_20261120_9'), '19:30', '台積電', '傍晚的公告')"), {"d": day})
    assert ("2330", day) in repository.list_unsummarized_cards(day, day, "v8")


def test_create_tables_records_the_schema_hash(db):
    """create_tables 把 schema/*.sql 的雜湊值記在資料庫（每一步開始時比對，改過要先建）。"""
    with db.connect() as conn:
        applied = conn.execute(sqlalchemy.text(
            "SELECT obj_description(to_regnamespace(:s), 'pg_namespace')"), {"s": repository.SCHEMA}).scalar()
    assert applied == repository.schema_hash()


def test_create_tables_can_run_at_the_same_time(db):
    """create_tables 同時跑（例如 docker compose 的 setup 跑了兩次、同時開始，都會 DROP、CREATE VIEW）：不會出錯。"""
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for future in [pool.submit(repository.create_tables, TEST_DATABASE) for _ in range(4)]:
            future.result()   # 出錯會在這裡丟出來
    with db.connect() as conn:
        assert conn.execute(sqlalchemy.text("SELECT count(*) FROM app_card")).scalar() == 0


def test_create_database_can_run_at_the_same_time(test_engine):
    """全新的伺服器上股價線、新聞線同時開始：兩邊都查到資料庫不存在、同時建，後建的不算失敗。"""
    name = f"{TEST_DATABASE}_race"
    repository.drop_database(name)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for future in [pool.submit(repository.create_database, name) for _ in range(4)]:
                future.result()
    finally:
        repository.drop_database(name)
