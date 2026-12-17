"""dashboard/views.py：總覽的分區、分頁數字、篩選；個股頁的時程、公告、處置進度。不連網路。"""
import datetime

from dashboard import views
from tests.web_fixtures import CARDS, DAY, NEXT, card_of, make_card, stats_response, stock_detail


def section_names(page: dict, key: str) -> list[str]:
    """key="cards"：處置相關和聽牌（差 2 次、差 3 次以外）的各組接在一起；其他 key：那一組。"""
    calm = {"two", "today", "cooling"}
    return [c["name"] for g in page["groups"] if (g["key"] not in calm if key == "cards" else g["key"] == key) for c in g["cards"]]


# ---------- 總覽 ----------
def test_tabs_add_up_to_all():
    counts = views.overview([dict(c) for c in CARDS])["counts"]
    keys = ("punish", "leave_tomorrow", "soon", "one", "two", "today", "cooling")
    assert [counts[k] for k in keys] == [0, 1, 1, 1, 1, 0, 0]   # 丙公司今天處置最後一天
    assert counts["all"] == 4


def test_all_tab_is_not_grouped_but_follows_the_stages():
    page = views.overview([dict(c) for c in CARDS])
    assert [g["key"] for g in page["groups"]] == ["leave_tomorrow", "soon", "one", "two"]   # 照急迫程度分組，沒有股票的組不放
    assert [g["label"] for g in page["groups"]][0] == "明日出關" and page["groups"][0]["note"] == views.TAB_NOTES["leave_tomorrow"]
    assert section_names(page, "cards") == ["丙公司", "丁公司", "乙公司"]     # 明日出關 → 即將處置 → 聽牌


def test_only_filter_counts_and_filtering():
    page = views.overview([dict(c) for c in CARDS])
    assert page["filter_counts"]["listed"] == 3 and "leave_tomorrow" not in page["filter_counts"]   # 明日出關是分頁，不是篩選
    assert (page["filter_counts"]["round1"], page["filter_counts"]["round2"]) == (0, 1)   # 丙公司當日在第二次處置；丁公司 11/23 才開始
    assert section_names(views.overview([dict(c) for c in CARDS], only="round2"), "cards") == ["丙公司"]
    filtered = views.overview([dict(c) for c in CARDS], only="listed")
    assert section_names(filtered, "cards") == ["丁公司", "乙公司"] and section_names(filtered, "two") == ["甲公司"]
    old_url = views.overview([dict(c) for c in CARDS], only="leave_tomorrow")   # 舊網址：換成明日出關分頁
    assert old_url["tab"] == "leave_tomorrow" and section_names(old_url, "cards") == ["丙公司"]
    assert filtered["counts"] == views.overview([dict(c) for c in CARDS])["counts"]   # 分頁數字是當天總數，不跟著篩選變


def test_unknown_filter_is_ignored():
    assert views.overview([dict(c) for c in CARDS], only="nope")["counts"]["all"] == 4


def test_quiet_card_is_hidden():
    page = views.overview([dict(c) for c in CARDS])
    assert "戊公司" not in [c["name"] for g in page["groups"] for c in g["cards"]]


def test_announced_disposition_shows_its_dates():
    card = views.wall_card(card_of("4444"))
    assert card["headline"]["text"] == "11/23 起處置"
    assert ("處置", "11/23–11/27 第一次處置") in card["facts"]


def test_one_step_card_says_what_happens_if_listed_again():
    assert "if_next" not in views.wall_card(card_of("2222"))   # 不放推算


def test_punish_card_shows_matching_and_preorder():
    card = views.wall_card(card_of("3333"))
    assert ("撮合", "約每 2 分鐘一次") in card["facts"] and ("預收", "全部委託都要預收") in card["facts"]
    assert card["close"] is None   # 沒有收盤價就不顯示


def test_resume_day_with_one_step_goes_to_one_section():
    resumed = make_card("6666", "己公司", is_listed_today=0, steps_left=1, streak3=2, streak3_left=1,
                        closest_path="streak3", period_start=datetime.date(2026, 11, 13),
                        period_end=datetime.date(2026, 11, 19), resume_date=DAY, measure_type="第一次處置", **NEXT)
    page = views.overview([resumed])
    assert section_names(page, "cards") == ["己公司"] and section_names(page, "two") == []
    steps = views.stock_page(stock_detail(resumed))["timeline"]
    assert ("11/13–11/19" in [s.when for s in steps]) and ("出關，恢復正常交易" in [s.text for s in steps])


# ---------- 個股頁 ----------
def test_one_step_stock_has_no_predicted_timeline():
    page = views.stock_page(stock_detail(card_of("2222")))
    assert page["timeline"] == [] and not page["has_punishment"]   # 聽牌、沒有處置：不放「若再被列就處置」的推算


def test_stock_page_met_today_with_announced_dates():
    page = views.stock_page(stock_detail(card_of("4444")))
    assert [t["text"] for t in page["wall"]["tags"]][0] == "即將處置"
    assert page["wall"]["headline"]["text"] == "11/23 起處置"
    assert "11/30" in [s.resume_when for s in page["timeline"]]   # 出關日寫在處置那一列
    assert next(p for p in page["paths"] if p["key"] == "streak3")["met"]


def test_stock_page_announcements_not_marked_during_session():
    page = views.stock_page(stock_detail(card_of("2222")))
    items = [a for g in page["announcements"] for a in g["items"]]
    assert sorted(a["subject"] for a in items) == ["更正本公司營收公告 US$ 1,000", "盤前公告"]
    assert [a["time"] for a in items] == ["15:26", "08:30"]   # 同一天照 API 給的順序（API 已依時間排好）
    assert not any(a["during_session"] for a in items)   # 15:26 盤後、08:30 盤前都不標


def test_stock_page_paths_and_notice_record():
    page = views.stock_page(stock_detail(card_of("2222")))
    streak3 = next(p for p in page["paths"] if p["key"] == "streak3")
    assert streak3["dates"] == "計入 11/19、11/20" and streak3["left"] == 1
    assert [c.kind for c in page["cells"]] == ["none", "none", "counted"]


def test_cooling_is_sorted_by_progress():
    """一樣差 3 次（冷卻中）：進度條（差 3 次的那條）填得多的在前。"""
    low = make_card("1001", "少", is_listed_today=0, streak3=0, streak5=0, in10=0, in30=1, steps_left=3, closest_path="streak3",
                    streak3_left=3, streak5_left=5, in10_left=6, in30_left=11)
    high = make_card("1002", "多", is_listed_today=0, streak3=0, streak5=0, in10=3, in30=3, steps_left=3, closest_path="streak3",
                     streak3_left=3, streak5_left=5, in10_left=3, in30_left=9)   # 10 日內 3/6 也差 3 次：進度條放這條
    assert section_names(views.overview([low, high]), "cooling") == ["多", "少"]


def test_three_steps_split_by_listed_today_and_cooling_shows_dates():
    """差 3 次：當日被列的放「當日被列」；沒有的放「冷卻中」，寫上次被列、哪天移出名單，最近被列的在前。"""
    base = {"streak3": 0, "streak5": 0, "in10": 1, "in30": 1, "steps_left": 3, "closest_path": "streak3"}
    today = make_card("3001", "今", **base)
    old = make_card("3002", "舊", is_listed_today=0, last_listed_date=datetime.date(2026, 11, 2),
                    leave_watch_date=datetime.date(2026, 12, 14), **base)
    new = make_card("3003", "新", is_listed_today=0, last_listed_date=datetime.date(2026, 11, 18),
                    leave_watch_date=datetime.date(2027, 1, 4), **base)
    page = views.overview([old, today, new])
    assert section_names(page, "today") == ["今"] and section_names(page, "cooling") == ["新", "舊"]
    assert views.facts(new) == [("上次被列", "11/18"), ("移出名單", "01/04")]


def test_search_filters_cards_but_keeps_tab_counts():
    page = views.overview([dict(c) for c in CARDS], search="1111")
    assert [c["stock_id"] for g in page["groups"] for c in g["cards"]] == ["1111"]
    assert page["counts"]["all"] == views.overview([dict(c) for c in CARDS])["counts"]["all"]   # 分頁數字不跟著搜尋變


# ---------- 統計頁 ----------
def test_stats_tomorrow_limits_and_releases_come_from_the_cards():
    """下一個交易日 11/23：丁公司開始處置、丙公司恢復正常交易；3 天內出關只有丙公司（丁公司 11/30 才出關）。"""
    page = views.stats_page([dict(c) for c in CARDS], stats_response())
    assert page["next_day"] == datetime.date(2026, 11, 23)
    assert [(t["label"], t["count"], [s["id"] for s in t["stocks"]]) for t in page["tomorrow"]] == [
        ("處置中", 0, []), ("即將處置", 1, ["4444"]), ("聽牌", 1, ["2222"])]
    assert [r["count"] for r in page["releases"]] == [1, 0, 0, 0, 0]   # 固定看 5 個交易日


def test_stats_numbers_for_the_insights():
    """漏斗、聽牌之後被處置幾成、處置後的漲跌（和大盤比）、原因、產業、本週新增處置：都從 API 的數字算。"""
    page = views.stats_page([dict(c) for c in CARDS], stats_response())
    assert [(c["label"], c["value"]) for c in page["funnel"]] == [
        ("被列為注意股", 30), ("聽牌過", 8), ("被處置", 5), ("30 個交易日內第二次處置", 1)]
    assert page["one_outcome"]["rate"] == 40 and page["one_outcome"]["few"]   # 4／10 次，不到 20 次
    o = page["outcomes"]
    assert (o["during"]["median"], o["during"]["n"], o["after"]["n"], o["excluded"]) == ("−8.5%", 2, 1, 1)
    assert o["versus"]["n"] == 2   # 和大盤比：股價、指數都有的兩次
    assert o["during"]["lean"] == "漲跌差不多" and o["after"]["lean"] == "多半上漲"   # 一句結論的說法
    c = page["clauses"]
    assert (c["first"]["no"], c["first"]["count"], c["total"], c["all"]) == (1, 4, 5, 6)   # all＝期間內公布的處置 6 次
    assert [r["no"] for r in c["top"]] == [1, 2, 3, 4] and [r["no"] for r in c["rest"]] == [6]   # 0 次的不列進「其他」
    assert c["top_path"]["key"] == "streak3"
    assert page["punish_now"] == 0 and page["punish_avg"] == 18 / 16   # 11/16 那週沒有新增；8/03～11/16 共 16 週


def test_stats_page_without_next_trading_days_does_not_break():
    stats = {**stats_response(), "next_trading_days": [], "daily": [], "new_punish": []}
    page = views.stats_page([dict(c) for c in CARDS], stats)
    assert page["next_day"] is None and [t["count"] for t in page["tomorrow"]] == [0, 0, 0]
    assert page["punish_now"] == 0 and page["punish_avg"] == 0   # 沒有處置的週也算，平均 0


def test_one_step_card_warns_when_next_punishment_is_the_second():
    """聽牌、規則引擎算出再處置是 30 個營業日內第二次：多一個「再處置為第二次」小標籤。"""
    texts = [t["text"] for t in views.tags(card_of("2222"))]   # 乙公司：聽牌、next_punish_round＝2
    assert texts == ["聽牌", "再處置為第二次", "當日注意股"]
    assert "再處置為第二次" not in [t["text"] for t in views.tags(make_card("7777", "庚公司", steps_left=1))]


def test_manual_matching_is_not_counted_as_second_punishment():
    """人工管制撮合不是第二次處置：只看篩選不放進第一次／第二次，處置紀錄的摘要照寫原文。"""
    day = datetime.date(2026, 11, 20)
    card = {"trade_date": day, "period_start": day, "period_end": datetime.date(2026, 11, 26), "measure_type": "人工管制撮合"}
    assert views.filters_of(card) == set()
    assert views.filters_of({**card, "measure_type": "第二次處置"}) == {"round2"}


def test_clause_block_without_any_clause_does_not_claim_zero():
    """查得到處置、卻查不到任何一款（資料缺）：不寫「0 次是因為…」。"""
    page = views.clause_rows({"total": 3, "by_clause": [], "paths": []})
    assert page["first"] is None and page["top_path"] is None


def test_funnel_bar_never_overflows():
    """聽牌過可能比被列注意多（期間開始前被列、期間內才聽牌）：長條最多畫滿那一格。"""
    cells = views.funnel({"listed_stocks": 10, "one_stocks": 12, "punished_stocks": 3, "second_stocks": 1})
    assert max(c["width"] for c in cells) == 100.0

