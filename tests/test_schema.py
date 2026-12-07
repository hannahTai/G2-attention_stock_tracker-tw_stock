"""schema/*.sql 裡的固定資料：不連資料庫，直接讀 SQL 檔檢查。執行：uv run pytest"""
import re

from common import rules
from common.config import PROJECT_ROOT


def test_clause_table_has_every_clause_once():
    """重大訊息條款對照表：第 1～51 款各一列，款次文字和數字對得上（第31款 ↔ 31）。"""
    sql = (PROJECT_ROOT / "schema" / "stage.sql").read_text(encoding="utf-8")
    rows = re.findall(r"\('第(\d+)款', (\d+), '([^']+)', '([^']+)'\)", sql)
    assert [int(text) for text, _, _, _ in rows] == list(range(1, 52))
    assert all(text == number for text, number, _, _ in rows)
    assert all(len(name) <= 20 for _, _, name, _ in rows)   # short_name VARCHAR(20)


def test_watched_window_is_defined_once():
    """關注的股票往前看幾個交易日：schema/view.sql 的 LAG(trade_date, 29) 要和 WATCH_WINDOW_DAYS（30）一樣
    （crawler、規則引擎用這個常數）。"""
    view = (PROJECT_ROOT / "schema" / "view.sql").read_text(encoding="utf-8")
    watched = view[view.index("CREATE VIEW stage_watched_stock"):]
    assert f"LAG(trade_date, {rules.WATCH_WINDOW_DAYS - 1})" in watched
