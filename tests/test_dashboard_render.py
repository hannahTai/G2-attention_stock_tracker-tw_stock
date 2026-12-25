"""dashboard/render.py：總覽、個股頁、錯誤頁的 HTML。資料用假的，不連網路。"""
import datetime
import json
import re

from dashboard import render
from tests.web_fixtures import CARDS, DAY, NEXT, card_of, make_card, prediction_row, stats_response, stock_detail


def overview(tab: str = "all", only: str = "", requested: datetime.date | None = None, cards=None) -> str:
    data = {"trade_date": DAY, "cards": [dict(c) for c in (cards or CARDS)]}
    return render.overview_html(data, [DAY], requested, tab, only)


def tab_count(page: str, label: str) -> int:
    """分頁上「標籤 <span class="count">N</span>」的 N。"""
    marker = f'{label} <span class="count">'
    start = page.index(marker) + len(marker)
    return int(page[start:page.index("<", start)])


# ---------- 總覽 ----------
def test_overview_tabs_add_up_to_all():
    page = overview()
    sections = [tab_count(page, label) for label in ("處置中", "明日出關", "即將處置", "聽牌", "差 2 次", "當日被列", "冷卻中")]
    assert sections == [0, 1, 1, 1, 1, 0, 0]   # 丙公司今天處置最後一天：在明日出關
    assert tab_count(page, "全部") == sum(sections) == 4


def test_all_tab_has_no_section_titles_and_cards_follow_the_stages():
    page = overview()
    assert "sec-title" not in page
    order = [page.index(name) for name in ("丙公司", "丁公司", "乙公司", "甲公司")]   # 明日出關 → 即將處置 → 聽牌 → 差 2 次
    assert order == sorted(order)


def test_tab_notes_are_in_the_tabs():
    page = overview()
    assert '<span class="tip">下一個交易日再被列注意就處置</span>' in page
    tabs = page[page.index('<nav class="tabs"'):page.index("</nav>", page.index('<nav class="tabs"'))]
    assert tabs.count('class="info"') == 7   # 「全部」沒有


def test_only_filter_counts_and_filtering():
    page = overview()
    assert tab_count(page, "當日注意股") == 3 and tab_count(page, "明日出關") == 1
    filtered = overview(only="leave_tomorrow")
    assert "丙公司" in filtered and "甲公司" not in filtered
    assert tab_count(filtered, "全部") == 4 and tab_count(filtered, "聽牌") == 1    # 分頁數字是當天總數，不跟著篩選變
    assert "丙公司" in filtered and "乙公司" not in filtered


def test_links_keep_the_other_parameters():
    page = overview(tab="leave_tomorrow", only="listed")
    assert 'href="?view=wall&amp;date=20261120&amp;tab=one&amp;only=listed"' in page                    # 換分頁，篩選留著
    assert 'href="?view=wall&amp;date=20261120&amp;tab=leave_tomorrow"' in page                         # 取消篩選，分頁留著
    page = render.overview_html({"trade_date": DAY, "cards": [dict(c) for c in CARDS]}, [DAY], None, "leave_tomorrow", "", "33")
    assert 'href="?stock=3333&amp;date=20261120&amp;tab=leave_tomorrow&amp;q=33"' in page   # 點卡片到個股頁，帶著分頁和搜尋


def test_back_link_returns_to_the_same_tab():
    stock = render.stock_html(stock_detail(card_of("3333")), back_params={"tab": "punish", "only": "", "q": "33"})
    assert 'href="?view=wall&amp;date=20261120&amp;tab=punish&amp;q=33">‹ 回監控名單' in stock
    direct = render.stock_html(stock_detail(card_of("3333")))   # 直接開個股頁：回「全部」
    assert 'href="?view=wall&amp;date=20261120">‹ 回監控名單' in direct


def test_old_tab_links_become_filters():
    page = overview(tab="listed")
    assert "甲公司" in page and "丙公司" not in page


def test_announced_disposition_shows_its_dates():
    page = overview()
    assert "11/23 起處置" in page and "11/23–11/27 第一次處置" in page
    assert "等官方公布" not in page


def test_no_if_listed_again_prediction():
    page = overview(tab="one")
    assert "乙公司" in page and "甲公司" not in page
    assert "若 11/23" not in page and "11/24–11/30" not in page
    stock = render.stock_html(stock_detail(card_of("2222")))   # 個股頁也不放推算
    assert "若 11/23" not in stock and "11/24–11/30" not in stock


def test_punish_card_shows_matching_and_preorder():
    page = overview(tab="leave_tomorrow")   # 丙公司：處置最後一天，卡片照樣是處置中
    assert "約每 2 分鐘一次" in page and "全部委託都要預收" in page
    assert "收盤 —" not in page   # 沒有收盤價就不顯示


def test_quiet_card_is_hidden_without_a_note():
    assert "戊公司" not in overview()
    assert "沒有列出" not in overview()


def test_unknown_tab_falls_back_to_all():
    assert "甲公司" in overview(tab="nope")


def test_non_trading_day_shows_a_notice():
    assert "11/21 不是交易日或還沒有資料，改顯示 11/20" in overview(requested=datetime.date(2026, 11, 21))


def test_date_menu_always_shown():
    """交易日選單一直顯示（也是看資料是哪一天的地方），連結用 20261120 的寫法。"""
    assert '<a href="?view=wall&amp;date=20261120" aria-current="date">' in overview()


def test_resume_day_with_one_step_is_in_the_one_section():
    resumed = make_card("6666", "己公司", is_listed_today=0, steps_left=1, streak3=2, streak3_left=1,
                        closest_path="streak3", period_start=datetime.date(2026, 11, 13),
                        period_end=datetime.date(2026, 11, 19), resume_date=DAY, measure_type="第一次處置", **NEXT)
    page = overview(cards=[resumed])
    assert 'class="group-rows g-one"' in page and 'class="group-rows g-rest"' not in page   # 聽牌那一組，不在「其他」
    stock = render.stock_html(stock_detail(resumed))
    assert "11/13–11/19" in stock and "出關，恢復正常交易" in stock


# ---------- 個股頁 ----------
def test_stock_page_sections_in_order():
    page = render.stock_html(stock_detail(card_of("2222")))
    order = [page.index(f"<h3>{h}") for h in ("AI 摘要", "離處置還差幾次", "新聞資訊", "公開資訊", "注意紀錄", "處置紀錄")]
    assert order == sorted(order)


def test_last_four_sections_are_folded_without_inner_folds():
    """新聞、公開資訊、注意紀錄、處置紀錄預設收起來（整個標題列能點）；打開後全部列出，裡面不再摺疊。"""
    page = render.stock_html(stock_detail(card_of("2222")))
    assert page.count('<details class="sec">') == 4 and '<details class="sec" open' not in page
    assert '<details class="more">' not in page

def test_one_step_stock_has_no_predicted_timeline():
    page = render.stock_html(stock_detail(card_of("2222")))
    section = page.split("<h3>處置紀錄")[1]
    assert '<p class="muted">無</p>' in section and "若再被列" not in section


def test_stock_page_met_today_with_announced_dates():
    page = render.stock_html(stock_detail(card_of("4444")))
    assert "即將處置" in page and "11/23 起處置" in page and "11/30" in page
    assert "等官方公布" not in page


def test_stock_page_announcements_are_escaped():
    page = render.stock_html(stock_detail(card_of("2222")))
    assert "更正本公司營收公告 US$ 1,000" in page and "盤前公告" in page
    assert "盤中" not in page   # 15:26 盤後、08:30 盤前都不標


def test_back_link_keeps_the_date():
    assert '<a class="back" href="?view=wall&amp;date=20261120">' in render.stock_html(stock_detail(card_of("2222")))


def test_error_page():
    page = render.error_html("11/20 沒有 9999 的資料")
    assert "11/20 沒有 9999 的資料" in page and '<a href="/"' in page   # 導覽列的首頁連結（標題不再是連結）


def test_page_links_fonts_and_css():
    page = overview()
    assert page.lstrip().startswith("<!doctype html>") and "</html>" in page
    assert f'<link rel="stylesheet" href="{render.FONTS}">' in page.replace("&amp;", "&")
    assert '<link rel="stylesheet" href="/static/style.css?v=' in page


def test_zero_filter_is_not_a_link():
    page = overview()
    assert '<span class="chip zero" aria-disabled="true">當日出關 <span class="count">0</span></span>' in page
    assert "only=leave_today" not in page


def test_empty_filter_result_explains_and_offers_to_clear():
    page = overview(only="leave_today")   # 網址自己打 only=leave_today，但這天沒有
    assert "11/20 沒有符合「當日出關」的股票" in page and '<a href="?view=wall&amp;date=20261120">清除篩選</a>' in page


def test_empty_tab_says_which_kind_is_missing():
    page = overview(tab="soon", cards=[card_of("1111")])   # 只有一檔差 2 次
    assert "11/20 沒有即將處置的股票" in page
    assert "這個分頁沒有股票" not in page


def test_two_steps_is_its_own_group():
    page = overview(tab="two")   # 甲公司：差 2 次
    assert 'class="group-rows g-two"' in page and "差 2 次" in page


def test_group_lists_every_stock_without_more_button():
    many = [make_card(f"{2000 + i}", f"公司{i}") for i in range(14)]
    page = overview(tab="two", cards=many)
    assert all(f"公司{i}" in page for i in range(14)) and "顯示其餘" not in page


def test_path_bars_show_counted_dates_in_the_cells():
    page = render.stock_html(stock_detail(card_of("2222")))   # 連 3 日列第 1 款：計入 11/19、11/20
    assert '<i class="on">11/19</i><i class="on">11/20</i><i class=""></i>' in page
    assert '">18</span>' in page and '">20</span>' in page   # 注意紀錄頭尾兩格：格子裡寫幾號（月份在上面）


def test_no_disposition_says_none():
    page = render.stock_html(stock_detail(card_of("1111")))   # 差 2 次，沒有處置
    section = page.split("<h3>處置紀錄")[1].split("<h3>")[0]
    assert '<p class="muted">無</p>' in section and "還沒有處置日期" not in page


def test_filter_counts_follow_the_tab():
    assert tab_count(overview(), "當日注意股") == 3           # 全部：甲、乙、丁
    assert tab_count(overview(tab="punish"), "當日注意股") == 0   # 處置中只有丙，今天沒被列
    assert tab_count(overview(tab="punish"), "明日出關") == 1
    assert tab_count(overview(tab="punish"), "全部") == 4          # 分頁數字照樣是當天總數


def test_rows_are_the_same_on_every_tab():
    row = '<li class="row tone-violet">'
    assert row in overview() and row in overview(tab="leave_tomorrow")


def test_notice_log_lists_each_listed_day():
    page = render.stock_html(stock_detail(card_of("2222")))   # 測試資料：11/20 被列第 1 款
    log = page.split("<h3>注意紀錄")[1].split("<h3>")[0]
    assert "近 30 個交易日 1 次" in log and "11/20" in log and "第 1 款・累積漲跌幅異常" in log and "計入本次累計" in log


def test_notice_log_lists_every_day_newest_first():
    """注意紀錄：打開後近 30 個交易日每一次都列出來，新的在前；原因都收著，點了才展開。"""
    detail = stock_detail(card_of("2222"))
    detail["notice_history"] = [{"trade_date": d, "clauses": "1", "is_counted": 1, "reason_text": f"原因{d:%m%d}"}
                                for d in detail["trading_days"]]
    page = render.stock_html(detail)
    log = page[page.index("<h3>注意紀錄"):page.index("<h3>處置紀錄")]
    assert "近 30 個交易日 3 次" in log
    assert log.index("原因1120") < log.index("原因1119") < log.index("原因1118")
    assert '<details class="log" open' not in log                    # 原因全文預設收著

def test_announcements_list_older_ones_after_recent_ones():
    """公開資訊：打開後全部列出，新的在前，標題旁寫幾則。"""
    detail = stock_detail(card_of("2222"))
    detail["announcements"].append({"stock_id": "2222", "announce_date": DAY - datetime.timedelta(days=10),
                                    "announce_time": datetime.time(17, 0), "company_name": "乙公司", "subject": "十天前的公告"})
    page = render.stock_html(detail)
    anns = page[page.index('id="announcements"'):]
    assert f"・{len(detail['announcements'])} 則" in anns
    assert anns.index("盤前公告") < anns.index("十天前的公告")

def test_older_dispositions_are_listed_under_other():
    """以前的處置：列在「其他處置」下面，不再另外摺疊。"""
    detail = stock_detail(card_of("2222"))
    detail["punish_history"] = [{
        "announce_date": datetime.date(2026, 11, 2), "stock_id": "2222", "stock_name": "乙公司",
        "trigger_condition": "連續三次", "period_start": datetime.date(2026, 11, 3),
        "period_end": datetime.date(2026, 11, 9), "measure_type": "第一次處置", "match_interval_minutes": 5, "content": ""}]
    page = render.stock_html(detail)
    timeline = page[page.index("<h3>處置紀錄"):]
    assert timeline.index("其他處置") < timeline.index("11/03–11/09")

def test_clause_labels_are_colored_by_group():
    """類別標籤依條款分顏色：訴訟是 alert（紅）、財報是 finance（藍）、沒分類的是 other（灰）。"""
    detail = stock_detail(card_of("2222"))
    detail["announcements"] = [
        {"stock_id": "2222", "announce_date": DAY, "announce_time": datetime.time(17, 0), "subject": "收到法院執行命令",
         "announce_clause": "第2款", "clause_name": "訴訟、行政處分"},
        {"stock_id": "2222", "announce_date": DAY, "announce_time": datetime.time(16, 0), "subject": "董事會通過財報",
         "announce_clause": "第31款", "clause_name": "財務報告"}]
    page = render.stock_html(detail)
    assert '<span class="ann-cat alert">訴訟、行政處分</span>' in page
    assert '<span class="ann-cat finance">財務報告</span>' in page


def test_ai_category_replaces_clause_label():
    """有 AI 分類就顯示 AI 的 13 類（顏色照 CATEGORY_GROUPS），官方條款只在還沒分類時用。"""
    detail = stock_detail(card_of("2222"))
    detail["announcements"] = [
        {"stock_id": "2222", "announce_date": DAY, "announce_time": datetime.time(17, 0), "subject": "受邀參加投資論壇",
         "announce_clause": "第12款", "clause_name": "法人說明會", "category": "股東會、董事會、法說會"},
        {"stock_id": "2222", "announce_date": DAY, "announce_time": datetime.time(16, 0), "subject": "子公司累積虧損",
         "announce_clause": "第51款", "clause_name": "其他重大事項", "category": "負面事件"}]
    page = render.stock_html(detail)
    assert '<span class="ann-cat governance">股東會、董事會、法說會</span>' in page
    assert '<span class="ann-cat alert">負面事件</span>' in page
    assert "法人說明會</span>" not in page


def test_glossary_sits_above_the_timeline():
    """有處置時，「預收、撮合是什麼？」在處置紀錄打開後的最上面（時程前面）；沒有處置就不出現。"""
    page = render.stock_html(stock_detail(card_of("3333")))   # 處置中
    timeline = page[page.index("<h3>處置紀錄"):]
    assert "預收、撮合是什麼？" in timeline
    assert timeline.index("預收、撮合是什麼？") < timeline.index('class="timeline"')
    assert "預收、撮合是什麼？" not in render.stock_html(stock_detail(card_of("5555")))   # 沒東西可看

def test_recent_disposition_shows_without_folding():
    """以前的處置如果處置期間碰到最近 7 天，直接列出來，不收起來。"""
    detail = stock_detail(card_of("2222"))
    detail["punish_history"] = [{
        "announce_date": datetime.date(2026, 11, 9), "stock_id": "2222", "stock_name": "乙公司",
        "trigger_condition": "連續三次", "period_start": datetime.date(2026, 11, 10),
        "period_end": datetime.date(2026, 11, 16), "measure_type": "第一次處置", "match_interval_minutes": 5, "content": ""}]
    timeline = render.stock_html(detail)
    timeline = timeline[timeline.index("<h3>處置紀錄"):]
    assert "11/10–11/16" in timeline
    assert "顯示更早的" not in timeline


def test_ai_summary_block_above_notice_log():
    """AI 摘要在注意紀錄上面；沒有摘要就寫原因：還沒寫（等資料到齊），或寫了沒通過檢查。"""
    detail = stock_detail(card_of("2222"))
    page = render.stock_html(detail)
    assert page.index("AI 摘要") < page.index("注意紀錄")
    assert "這天的 AI 摘要還沒寫好：要等當天的注意股、收盤行情、新聞和公告都抓齊才寫" in page
    detail["ai_summary_missing"] = "failed"
    assert "這天 AI 寫的摘要沒通過程式檢查" in render.stock_html(detail)


def test_ai_summary_shows_text_and_sources():
    """有摘要時顯示全文和新聞來源連結（標題要跳脫）。"""
    detail = stock_detail(card_of("2222"))
    detail["ai_summary"] = {"summary": "今天因第一款被列注意。", "summarized_at": "2026-11-19T19:05:00", "reused": True,   # API 的格式
                            "sources": [{"title": "訂單<增加>", "link": "https://example.com/n1", "publisher": "經濟日報",
                                         "news_date": datetime.date(2026, 11, 19)}]}
    page = render.stock_html(detail)
    assert "今天因第一款被列注意。" in page and "還沒寫好" not in page
    assert 'href="https://example.com/n1"' in page and "訂單&lt;增加&gt;" in page
    # 產生的時間（沿用前一天的也只寫時間）
    assert "11/19 19:05 產生</p>" in page and "沿用" not in page


def test_news_block_above_announcements():
    """新聞資訊在公開資訊上面；沒有新聞就寫一行說明。"""
    page = render.stock_html(stock_detail(card_of("2222")))
    assert page.index('id="news"') < page.index('id="announcements"')
    assert "近 30 個交易日沒有新聞" in page

def test_news_block_lists_titles_with_links():
    """新聞：打開後全部列出，當天的在前，標題旁寫幾則。"""
    detail = stock_detail(card_of("2222"))
    detail["news"] = [{"title": "今天<大單>", "link": "https://example.com/b", "publisher": "UDN",
                       "news_date": datetime.date(2026, 11, 20), "also_reported_by": ["自由時報"]},
                      {"title": "接獲<大單>", "link": "https://example.com/a", "publisher": "經濟日報",
                       "news_date": datetime.date(2026, 11, 19)}]
    page = render.stock_html(detail)
    news = page.split('id="news"')[1].split("</section>")[0]
    assert "近 30 個交易日・2 則" in news and "也有 自由時報 報導" in news and 'href="https://example.com/a"' in news
    assert news.index("今天&lt;大單&gt;") < news.index("接獲&lt;大單&gt;")

def test_rest_card_bar_matches_the_headline():
    """進度條放大字「差 3 次」的那條：30 日內 4/12 雖然進度最多，但還差 8 次，和「差 3 次」對不起來，不放。"""
    rest = make_card("7777", "庚公司", streak3=0, streak5=1, in10=1, in30=4, steps_left=3, closest_path="streak3",
                     streak3_left=3, streak5_left=4, in10_left=5, in30_left=8)
    card = overview(cards=[rest]).split("庚公司")[1].split("</li>")[0]
    assert "差 3 次" in card and '<span>連 3 日列第 1 款</span>' in card
    assert "30 日內" not in card


def test_rest_row_without_counted_days():
    nothing = make_card("7777", "庚公司", streak3=0, streak5=0, in10=0, in30=0, steps_left=3, closest_path="streak3",
                        clauses="9", is_counted_today=0)   # 今天只被列第 9 款
    card = overview(tab="rest", cards=[nothing]).split("庚公司")[1].split("</article>")[0]
    assert 'class="bar"' in card and "今天被列的款不算次數" in card   # 空的進度條照樣放，和其他卡片一樣


def test_row_shows_the_close_price():
    page = overview()
    assert 'class="px"><span class="mono">' in page


def test_leave_today_is_a_normal_card_with_a_small_tag():
    """當日出關和一般卡片一樣：大字寫差幾次、有進度條，只多一個「當日出關」小標籤；排序也和一般卡片一樣。"""
    left = make_card("8888", "辛公司", steps_left=3, resume_date=DAY, streak5=2, streak5_left=3, in10=2, in30=2,
                     period_start=datetime.date(2026, 11, 6), period_end=datetime.date(2026, 11, 19))
    page = overview(cards=[left])
    card = page.split("辛公司")[1].split("</li>")[0]
    assert '<span class="sub-tag mut">當日出關</span>' in card and "差 3 次" in card and 'class="bar"' in card


def test_rest_is_sorted_by_steps_then_how_full_the_bar_is():
    """「其他」：差 2 次的在前；一樣差幾次，進度條填得多的（看格子比例）在前。當日出關不特別排前面。"""
    two = make_card("5001", "差二", steps_left=2, streak5=3, streak5_left=2, streak3_left=3, in10_left=4, in30_left=9)
    full = make_card("5002", "填多", steps_left=3, streak3=0, streak3_left=3, streak5=2, streak5_left=3, in10_left=4, in30_left=9)
    empty = make_card("5003", "空的", steps_left=3, streak3=0, streak3_left=3, streak5=0, streak5_left=5, in10=1, in30=1,
                      in10_left=5, in30_left=11, resume_date=DAY)
    page = overview(cards=[empty, full, two])
    assert page.index("差二") < page.index("填多") < page.index("空的")


def test_secondary_tags_sit_next_to_the_name_and_the_group_names_the_state():
    page = overview(tab="leave_tomorrow")   # 丙公司：處置最後一天、第二次
    name = page[page.index("丙公司"):].split("</span></span>")[0]
    assert '<span class="sub-tag mut">第二次處置' in name and "處置中" not in name
    assert '<h2 id="g-leave_tomorrow">明日出關' in page   # 主要狀態寫在分組標題，不在每一列重複


def test_leave_today_listed_again_shows_sub_tag_and_bar():
    """當日出關又被列、差 1 次：主要標籤是聽牌，「當日出關」「當日注意股」是小標籤；大字差 1 次，進度條放差 1 次的那條。"""
    again = make_card("8888", "辛公司", resume_date=DAY, is_listed_today=1, clauses="1", is_counted_today=1,
                      period_start=datetime.date(2026, 11, 6), period_end=datetime.date(2026, 11, 19),
                      steps_left=1, streak3=2, streak3_left=1, closest_path="streak3")
    page = overview(cards=[again])
    card = page.split("辛公司")[1].split("</li>")[0]
    assert '<span class="sub-tag mut">當日出關</span><span class="sub-tag mut">當日注意股</span>' in card
    assert 'class="group-rows g-one"' in page
    assert "差 1 次" in card and card.count('<i class="on">') == 2 and "連 3 日列第 1 款" in card


def test_card_bar_counts_what_is_left_when_old_days_slide_out():
    """10 日內 4/6，但最早的 1 次達標前會滑出 10 日 → 還差 3 次：卡片填 3 格、空 3 格，和大字「差 3 次」一樣；個股頁寫原因。"""
    card = make_card("7777", "庚公司", streak3=0, streak5=0, in10=4, in30=4, steps_left=3, closest_path="streak3",
                     streak3_left=3, streak5_left=5, in10_left=3, in30_left=8)
    html = overview(cards=[card]).split("庚公司")[1].split("</article>")[0]
    assert "差 3 次" in html and "10 日內被列 6 日" in html
    assert html.count('<i class="on">') == 3 and html.count("<i class=\"\">") == 3
    stock = render.stock_html(stock_detail(card))
    assert "10 日內被列 6 日：最早計入的 1 次在達標前會超出期間，所以還差 3 次。" in stock


def test_listed_today_cards_get_a_tag():
    page = overview()   # 甲、乙、丁今天被列注意，丙沒有
    for name, listed in (("甲公司", True), ("乙公司", True), ("丁公司", True), ("丙公司", False)):
        card = page.split(name)[1].split("</li>")[0]
        assert ('<span class="sub-tag mut">當日注意股</span>' in card) == listed, name


def test_row_sits_in_the_group_of_its_main_state():
    """每一列放在主要狀態那一組：明日出關、聽牌、即將處置；列的 tone 和組同色。"""
    page = overview()
    for name, tone, group in (("丙公司", "violet", "leave_tomorrow"), ("乙公司", "amber", "one"), ("丁公司", "orange", "soon")):
        at = page.index(name)
        assert page.rindex('<section class="group-rows', 0, at) == page.rindex(f'<section class="group-rows g-{group}"', 0, at), name
        assert page.rindex(f'<li class="row tone-{tone}">', 0, at) == page.rindex("<li class=", 0, at), name


def test_stock_hero_has_tags_bar_and_close():
    """個股頁最上面：標籤在名稱右邊（小框在左、色塊在右）、進度條、底部收盤價；不放公告連結（公開資訊在下面）。"""
    page = render.stock_html(stock_detail(card_of("2222")))   # 乙公司：聽牌、今天被列
    hero = page[page.index('<div class="hero'):page.index("AI 摘要")]
    assert ('<div class="card-tags"><span class="sub-tag mut">再處置為第二次</span><span class="sub-tag acc">當日注意股</span>'
            '<span class="pill amber">聽牌</span></div>') in hero
    assert 'class="progress"' in hero and 'class="card-foot"' in hero and 'href="#announcements"' not in hero


def test_embedded_stock_page_has_no_header_or_back_link():
    """從監控名單的下方面板打開（embed）：不畫標題列、頁尾、回監控名單。"""
    page = render.stock_html(stock_detail(card_of("2222")), embed=True)
    assert 'class="topbar"' not in page and "回監控名單" not in page and 'class="foot"' not in page
    assert 'class="topbar"' in render.stock_html(stock_detail(card_of("2222")))

def test_card_shows_change_next_to_close():
    """收盤價旁邊寫漲跌幅：漲紅（up）、跌綠（down）；沒有漲跌幅就只寫收盤價。"""
    up = make_card("7777", "庚公司", close_price=725.0, change_pct=3.5)
    down = make_card("8888", "辛公司", close_price=50.0, change_pct=-1.2)
    page = overview(cards=[up, down, make_card("9999", "壬公司", close_price=10.0)])
    assert '725.00</span> <span class="chg up mono">▲3.50%</span>' in page
    assert '<span class="chg down mono">▼1.20%</span>' in page
    assert page.split("壬公司")[1].split("</article>")[0].count("chg ") == 0


# ---------- 統計頁 ----------
def stats_page(requested: datetime.date | None = None, stats: dict | None = None, part: str = "history") -> str:
    return render.stats_html({"trade_date": DAY, "cards": [dict(c) for c in CARDS]}, stats or stats_response(), [DAY],
                             requested, part)


def test_stats_page_has_two_tabs_drawn_one_at_a_time():
    """兩個分頁：未來幾日（明天交易限制、未來出關日程）、歷史統計（三個問題依序：會不會被處置、聽牌之後股價、最近多不多；
    一張 SVG 圖），一次只畫一個。"""
    future, history = stats_page(part="future"), stats_page()
    assert all(f'id="{i}-title"' in future for i in ("tomorrow", "release")) and 'id="history-group"' not in future
    ids = ["history", "chance", "move", "punish"]
    positions = [history.index(f'id="{i}-title"') for i in ids]
    assert positions == sorted(positions) and 'id="tomorrow-title"' not in history
    assert history.count('<svg class="chart') == 1
    assert 'aria-current="page"><span class="k">NEXT</span>未來幾日' in future
    assert 'aria-current="page"><span class="k">HIST</span>歷史統計' in history
    assert 'href="?view=stats&amp;date=20261120&amp;part=history" data-swap="stats-body page-nav stats-head"' in future
    assert future.index('id="page-nav"') < future.index('id="main"')   # 分頁在標題列：監控名單／未來幾日／歷史統計


def test_stats_page_links_go_to_the_right_places():
    """明日交易限制點開列出股票、連到個股頁；歷史統計固定新制以來，沒有期間、每日／每週的切換。"""
    future = stats_page(part="future")
    tomorrow = future.split('id="tomorrow-title"')[1].split("</section>")[0]
    assert "view=wall" not in tomorrow   # 明日交易限制點開列出股票，不跳去監控名單
    assert 'href="?stock=4444&amp;date=20261120&amp;from=stats">丁公司' in tomorrow   # 即將處置：丁公司，連到個股頁
    assert "tab=leave_tomorrow" not in future   # 明日出關在出關日程的第一列，不另外一格
    assert "日</a>" not in future.split('id="release-title"')[1].split("</section>")[0]   # 出關日程沒有 2／3／5 日的切換
    history = stats_page().split('id="history-group"')[1]
    assert "history=" not in history and "period=" not in history and 'class="seg"' not in history
    assert '<span class="mono">08/10～11/20</span>（新制以來）' in history and 'class="period"' not in history


def test_release_rows_open_to_list_the_stocks():
    """未來出關日程：有出關的那天點開列出是哪幾檔（連到個股頁）；0 檔的不能點開。丙公司 11/23 出關。"""
    page = stats_page(part="future")
    page = page.split('id="release-title"')[1].split("</section>")[0]
    opened = page.split('<details class="rel">')[1].split("</details>")[0]
    assert "11/23" in opened and 'href="?stock=3333&amp;date=20261120&amp;from=stats">丙公司' in opened
    assert page.count('<details class="rel">') == 1   # 其他天 0 檔


def test_prediction_block_lists_stocks_above_threshold_with_facts():
    """未來幾日下排兩塊：明天可能被列注意（機率 ≥ 50%）、明天可能觸發處置（聽牌的），在明天交易限制、出關日程後面；
    名稱是膠囊、點了拉出個股頁，點開看數字；被列注意底下一句準確率，和「被列的隔天再被列」比；說明是機器學習估計、不是股價預測。"""
    page = stats_page(part="future")
    ids = ["tomorrow-title", "release-title", "predict-title", "predict-punish-title"]
    assert [page.index(f'id="{i}"') for i in ids] == sorted(page.index(f'id="{i}"') for i in ids)
    block = page.split('id="predict-title"')[1].split("</section>")[0]
    notice = block
    punish = page.split('id="predict-punish-title"')[1].split("</section>")[0]
    assert "11/23</span> 週一・機率 ≥ 50% 的" in block and "11/23</span> 週一・機率 ≥ 50% 的" in punish
    assert re.findall(r'<b class="pred-pct mono">(\d+%)</b>', punish) == ["64%"]   # 聽牌的：觸發處置（第 1～8 款）的機率
    assert re.findall(r'<b class="pred-pct mono">(\d+%)</b>', notice) == ["72%", "55%"]
    assert '<span class="pred-bar" role="img" aria-label="乙公司 機率 55%"><i style="width: 55' in notice   # 整排寬的長條
    # 點開是三格數字：大字在下面的 dd、說明在 dt；漲跌和監控名單同一個樣子（漲紅▲）
    assert ('<div><dt>近 6 日漲跌</dt><dd class="mono chg up">▲32.3%</dd></div>'
            '<div><dt>量是均量的</dt><dd class="mono">5.3 倍</dd></div>'
            '<div><dt>近 10 日被列</dt><dd class="mono">6 天</dd></div>') in notice
    assert '<ol class="rel-list pred pred-notice">' in notice   # 中了沒的顏色跟著區塊：注意藍、處置玫瑰
    assert '<a class="pred-name" href="?stock=2222&amp;date=20261120&amp;from=stats">乙公司' in notice
    assert "rel-stocks" not in notice                                                  # 名稱就是連結，不另外放膠囊
    assert "pred-result" not in block                                                  # 還不知道答案
    assert "近 29 個交易日，機率 ≥ 50% 的 190 檔裡，約 6 成真的被列；被列注意的股票隔天再被列，約 4 成。" in block
    assert "機器學習" in block and "不是股價預測" in block


def test_prediction_block_past_day_marks_results_and_empty_states():
    """過去的日子標出中了沒；沒有到門檻的寫「沒有」；那天沒有預測寫「這天沒有預測」，沒有準確率就不寫那句。"""
    stats = stats_response()
    stats["predictions"] = {**stats["predictions"], "punish": [],
                            "notice": [prediction_row("1111", "甲公司", 0.72, 0.64, hit=True),
                                       prediction_row("2222", "乙公司", 0.55, None, hit=False)]}
    page = stats_page(stats=stats, part="future")
    block = page.split('id="predict-title"')[1].split("</section>")[0]
    assert '<span class="pred-result hit"><span aria-hidden="true">✓</span>中</span>' in block   # 記號＋字（讀螢幕軟體只唸字）
    assert '<span class="pred-result miss"><span aria-hidden="true">✕</span>沒中</span>' in block
    assert "聽牌的股票，明天觸發處置的機率都不到 50%" in page.split('id="predict-punish-title"')[1].split("</section>")[0]
    none = {**stats_response(), "predictions": {"target_date": None, "notice": [], "punish": []},
            "prediction_accuracy": {"days": 0, "flagged": 0, "hits": 0, "listed": 0, "listed_hits": 0,
                                   "punish_flagged": 0, "punish_hits": 0}}
    block = stats_page(stats=none, part="future").split('id="predict-title"')[1].split("</section>")[0]
    assert "這天沒有預測" in block and "成真的被列" not in block


def test_stats_insights_state_numbers_only():
    """歷史統計：最上面三個重點（大數字＋一句比較，點了跳到那一塊）；
    只陳述數字和次數，不用統計術語、不寫「筆」、不給建議。"""
    page = stats_page()
    history = page.split('id="history-group"')[1].split("<footer")[0]   # 頁尾的免責聲明另外寫
    assert 'class="intro"' not in history   # 沒有開場說明
    keys = history.split('<ol class="keys"')[1].split("</ol>")[0]
    assert [re.sub(r"<.*?>", "", k) for k in re.findall(r'<b class="key-n.*?</b>', keys)] == ["40%", "▼15.0%", "0 次"]
    assert [h for h in re.findall(r'href="#(\w+)-title"', keys)] == ["chance", "move", "punish"]
    assert "每 10 次聽牌，約 <b>4</b> 次最後被處置</span>" in keys
    assert "後來被處置的，平均跌 15.0%；沒被處置的平均漲 3.0%" in keys
    assert "本週（到 11/20）新增處置；平均每週 <b>1.2</b> 次" in keys
    for word in ("中位數", "一半", "95%", "信賴區間", "顯著", "超額報酬", "筆", "可能範圍", "名詞與算法",
                 "差 2 次", "連續 3 天", "10 天內 6 次"):   # 不寫術語，也不再依路分
        assert word not in history, word
    assert all(word not in history for word in ("會漲", "推薦", "主因", "建議", "避開"))


def test_stats_page_drops_blocks_that_do_not_help_decide():
    """拿掉一般投資人用不到的：被處置的原因（各款）、漏斗、每天的變化；也沒有收起來的區塊（圖下「看數字」的表除外）。"""
    history = stats_page().split('id="history-group"')[1].replace('<details class="chart-data">', "")
    for gone in ("多半因為什麼", "期間內有幾檔", "每天的變化", "<details"):
        assert gone not in history, gone


def test_weekly_punish_compares_this_week_with_the_average():
    """最近處置股多不多：本週和平均每週比；本週還沒過完、又還沒超過平均時不說少。"""
    block = stats_page().split('id="punish-title"')[1].split("</section>")[0]
    assert "本週新增處置 <b>0</b> 次，比平均每週 <b>1.2</b> 次少。" in block
    unfinished = {**stats_response(), "next_trading_days": [datetime.date(2026, 11, 19)]}   # 下一個交易日還在這週（假的）
    block = stats_page(stats=unfinished).split('id="punish-title"')[1].split("</section>")[0]
    assert "本週新增處置 <b>0</b> 次，本週還沒過完（平均每週 <b>1.3</b> 次）。" in block
    busy = {**stats_response(), "new_punish": stats_response()["new_punish"] + [{"period_start": datetime.date(2026, 11, 16), "count": 9}]}
    block = stats_page(stats=busy).split('id="punish-title"')[1].split("</section>")[0]
    assert "本週新增處置 <b>9</b> 次，比平均每週 <b>1.8</b> 次多。" in block


def test_nav_switches_between_wall_and_stats_and_keeps_the_date():
    assert 'aria-current="page"><span class="k">HIST</span>歷史統計</a>' in stats_page()
    assert 'aria-current="page"><span class="k">NEXT</span>未來幾日</a>' in stats_page(part="future")
    wall = overview()
    assert '<a href="?view=wall&amp;date=20261120" aria-current="page"><span class="k">WATCH</span>監控名單</a>' in wall
    assert '<a href="?view=stats&amp;date=20261120"><span class="k">NEXT</span>未來幾日</a>' in wall
    assert '<a href="?view=stats&amp;part=history&amp;date=20261120"><span class="k">HIST</span>歷史統計</a>' in wall
    stock = render.stock_html(stock_detail(card_of("2222")))
    assert 'aria-current="page">' not in stock.split('class="nav"')[1].split("</nav>")[0]   # 個股頁兩個都不標


def test_glossary_explains_day_trading_and_margin():
    page = render.stock_html(stock_detail(card_of("3333")))
    assert "當沖、融資融券" in page and "融資自備款或融券保證金" in page


def test_chart_points_show_a_tip_card_on_tap():
    """每週一塊點得到（tabindex="-1"，不是 Tab 停點）的區域，裡面有說明卡片：那週的日期＋新增處置幾次。"""
    page = stats_page()
    point = page.split('<g class="pt" tabindex="-1" aria-label="08/17那週：新增處置 6 次">')[1].split("</g></g>")[0]
    assert '<text class="tip-date"' in point and "08/17～08/21" in point
    assert '<text class="tip-row"' in point and ">新增處置</text>" in point and ">6</text>" in point
    assert 'tabindex="0"' not in page.split("<main")[1]   # 圖上不是 Tab 停點
    assert "<title>" not in page.split("<body>")[1]   # 圖裡不用瀏覽器內建的小提示


def table_rows(block: str, n: int = 0) -> list[list[str]]:
    """圖下「看數字」第 n 張表格的每一列（去掉標籤的字）。"""
    table = block.split('<details class="chart-data">')[1].split("</details>")[0]
    return [[re.sub(r"<.*?>", "", c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row)]
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table.split("<tbody>")[n + 1].split("</tbody>")[0])]


def test_weekly_chart_has_a_table_of_its_numbers():
    """每週新增處置的圖下有「看數字」的表：一週一列（最近的在上面），未滿一週的註明，最後一列是平均。"""
    block = stats_page().split('id="punish-title"')[1].split("</section>")[0]
    rows = table_rows(block)
    assert rows[-1] == ["08/10～08/14", "12"] and rows[-2] == ["08/17～08/21", "6"]
    assert rows[0][0].startswith("11/16～11/20")
    assert "<tfoot><tr><th scope=\"row\">平均（完整的週）</th><td class=\"num\">1.2</td>" in block   # 18 次 / 15 週


def test_tabs_swap_the_section_without_reloading():
    """兩個分頁的切換：連結上有 data-swap（stats.js 只換掉那一塊），沒有 JavaScript 時照樣是一般連結。"""
    page = stats_page()
    assert page.count('data-swap="stats-body page-nav stats-head"') == 2   # 兩個分頁
    assert "history-group page-nav" not in page   # 歷史統計裡沒有其他切換
    assert '<script src="/static/stats.js' in page
    assert "stats.js" not in overview()   # 其他頁不載入 stats.js


def test_home_page_puts_the_wall_stocks_in_its_data():
    """首頁：報價牆的股票（監控名單列出的那些）放在 #home-data 給 home.js；導覽列標首頁、連到監控名單的分頁。"""
    page = render.home_html({"trade_date": DAY, "cards": [dict(c) for c in CARDS]}, [DAY, DAY - datetime.timedelta(days=1)])
    data = json.loads(page.split('id="home-data">')[1].split("</script>")[0])
    by_id = {s["id"]: s for s in data["stocks"]}
    assert data["day"] == "20261120" and by_id["3333"]["status"] == "明日出關" and by_id["2222"]["headline"] == "差 1 次"
    assert 'aria-current="page"><span class="k">HOME</span>首頁' in page
    assert '<a href="?view=wall&amp;tab=one&amp;date=20261120"' in page and "/static/home.js" in page
    assert '<a href="?date=20261119" ><span class="mono">115/11/19</span></a>' in page   # 首頁也有交易日選單，只換日期


def test_error_page_back_link_keeps_the_date():
    assert 'href="?view=wall&amp;date=20261120">回監控名單' in render.error_html("找不到", day=datetime.date(2026, 11, 20))
    assert 'href="?view=wall">回監控名單' in render.error_html("找不到")


def test_stock_page_draws_the_price_chart_only_with_prices():
    """個股頁的股價走勢：有收盤價才畫；被列注意那天（11/20）打藍點，點一下的說明寫收盤、漲跌、被列哪一款。"""
    detail = stock_detail(card_of("2222"))
    assert "股價走勢" not in render.stock_html(detail)   # API 沒給收盤價：不畫
    detail["prices"] = [{"trade_date": datetime.date(2026, 11, 18), "close_price": 30, "price_change": -1},
                        {"trade_date": DAY, "close_price": 33, "price_change": 3}]   # 11/19 沒成交
    page = render.stock_html(detail)
    block = page.split("<h3>股價走勢")[1].split("</section>")[0]
    assert [f'for="pr{n}">{n} 日</label>' in block for n in (30, 60, 90)] == [True] * 3   # 30／60／90 日切換
    assert 'id="pr30" value="30" checked' in page and block.count('<svg class="chart price"') == 3
    block = block.split('class="pc pc60"')[0]   # 下面只看預設的 30 日
    assert all(f'class="level level-{k}"' in block for k in ("high", "low", "last"))   # 最高、最低、目前收盤的橫向虛線
    assert ">2日高 33</text>" in block and ">2日低 30</text>" in block   # 虛線旁的價錢（3 天裡 2 天有成交）
    assert ">11/20 收盤 33</text>" in block
    assert '<svg class="chart price"' in block and block.count('<circle class="lone"') == 2   # 11/19 斷開：前後各單獨一天，畫點
    assert block.split('<g class="pt"')[0].count('<circle class="dot-accent"') == 1 and 'class="band"' not in block   # 沒有處置：沒有紅底
    assert "11/20：收盤 33、漲跌 ▲10.00%、被列注意 第1款" in block and "11/19：收盤 沒有成交" in block
    detail["price_halts"] = [datetime.date(2026, 11, 19)]   # 停止買賣（例如減資換發新股）：不是沒有成交
    halted = render.stock_html(detail)
    assert "11/19：收盤 停止買賣" in halted and '<rect class="band halt"' in halted   # 和處置期間一樣畫底色（灰）
    assert '<i class="key-band key-halt"></i>停止買賣' in halted and "灰底是停止買賣" in halted
    assert "chart-data" not in block   # 走勢圖下沒有「看數字」的表（每天的數字點一下就看得到）
    assert page.index("<h3>股價走勢") < page.index("<h3>離處置還差幾次")


def test_chance_block_splits_punished_and_missed():
    """聽牌之後會不會被處置：一句話＋一條長條分兩段（被處置、沒被處置），次數少的另外說。"""
    block = stats_page().split('id="chance-title"')[1].split("</section>")[0]
    assert "聽牌的 <b>10</b> 次裡，<b>4</b> 次最後被處置（40%），也就是每 10 次約 4 次。次數還少，比例不太準。" in block
    assert '<i class="split-yes" style="width: 40%">' in block
    assert [re.sub(r"<.*?>", "", k) for k in re.findall(r'<span class="split-k[^"]*">(.*?)</span>(?=<span|</span>)', block)] == [
        "被處置 4 次", "沒被處置 6 次"]


def mv_rows(block: str) -> list[tuple]:
    """平均漲跌的每一列：(名稱, 長條方向, 寬度, 平均, 幾次裡幾次跌)。"""
    row = (r'<span class="mv-label">(.*?)</span>\s*<span class="mv-track"[^>]*><i class="(\w+)" style="width: ([\d.]+)%"></i></span>\s*'
           r'<span class="mv-val"><b[^>]*>(.*?)</b><span class="mv-sub">(.*?)</span>')
    return re.findall(row, block)


def test_move_block_compares_averages_with_the_market():
    """聽牌之後 10 個交易日：一句結論（平均漲跌＋10 次裡約幾次下跌、和沒被處置的比、大盤），
    三條以 0 為中線的平均漲跌長條（跌往左、漲往右，最長那根佔滿半邊）。"""
    block = stats_page().split('id="move-title"')[1].split("</section>")[0]
    assert ("後來被處置的平均<b>跌 15.0%</b>（10 次裡約 10 次下跌），比沒被處置的（漲 3.0%）多跌約 18.0 個百分點；"
            "那幾段時間大盤平均漲 1.0%。") in block
    assert mv_rows(block) == [("後來被處置", "down", "50.0", "▼15.0%", "3 次裡 3 次跌"),
                              ("沒被處置", "up", "10.0", "▲3.0%", "5 次裡 1 次跌"),
                              ("同一段時間的大盤", "up", "3.3", "▲1.0%", "3 次裡 0 次跌")]
    assert "← 平均跌" in block and "還沒過 10 個交易日的不算" in block


def test_general_stats_below_the_three_questions():
    """三個問題下面：其他統計（概況、處置期間和出關後的股價、哪些產業和股票最常被處置），都直接打開。"""
    history = stats_page().split('id="history-group"')[1]
    order = ["one-title", "chance-title", "move-title", "punish-title", "general-title", "overview-title", "punish-move-title",
             "map-title"]
    assert [history.index(f'id="{i}"') for i in order] == sorted(history.index(f'id="{i}"') for i in order)
    facts = history.split('<ul class="tally">')[1].split("</ul>")[0]
    assert [re.sub(r"<.*?>", "", n) for n in re.findall(r'<b class="fact-n.*?</b>', facts)] == ["40 檔", "18 次", "3 次", "25%"]
    assert "平均每個交易日 <b>12.5</b> 檔" in facts and "40 檔裡 <b>10</b> 檔" in facts
    block = history.split('id="punish-move-title"')[1].split("</section>")[0]
    assert ("處置期間平均<b>漲 5.0%</b>（10 次裡約 3 次下跌），比大盤多漲約 3.0 個百分點；"
            "出關後 5 個交易日平均<b>漲 2.5%</b>（10 次裡約 5 次下跌），比大盤多漲約 3.5 個百分點。") in block
    assert [r[0] for r in mv_rows(block)] == ["處置股", "大盤（加權指數）", "處置股", "大盤（加權指數）"]
    assert "5 天內又被處置的 1 次不算" in block


def test_punish_map_shows_industries_and_lists_the_picked_one():
    """方塊圖：一格一個產業（越多越深），點了只換這一塊（data-swap），網址帶 industry；寬螢幕、手機各一張。
    下面是點的那個產業的股票，一樣是方塊圖（格子連到個股頁，從下方拉出；說明寫幾次、最近一次）；沒有「看數字」的表。"""
    block = stats_page().split('<section class="block" id="map-block"')[1].split("</section>")[0]
    assert block.count('<div class="tm tm-wide"') == 2 and block.count('<div class="tm tm-narrow"') == 2   # 產業、點開的產業的股票
    wide = block.split('<div class="tm tm-wide"')[1].split('<div class="tm tm-narrow"')[0]
    cells = re.findall(r'<a class="tm-cell lv(\d)" href="\?(.*?)#map-title" data-swap="map-block"( aria-current="true")?', wide)
    assert [(lv, q, bool(cur)) for lv, q, cur in cells] == [
        ("5", "view=stats&amp;date=20261120&amp;part=history&amp;industry=28", True),
        ("4", "view=stats&amp;date=20261120&amp;part=history&amp;industry=24", False)]
    assert 'aria-label="電子零組件業：被處置 3 次（1 檔）"' in wide and '<span class="tm-name">電子零組件業</span>' in wide
    assert ('電子零組件業<span class="muted">被處置 <b class="mono">3</b> 次、<b class="mono">1</b> 檔'
            "（這個產業共 104 家上市公司）") in block
    stocks = block.split('<h4 class="tm-pick">')[1]
    assert stocks.count('<a class="tm-cell tm-stock lv5" href="?stock=6213&amp;date=20261120&amp;from=history"') == 2   # 寬螢幕、手機
    assert 'aria-label="聯茂 6213（電子零組件業）：被處置 3 次，最近 11/10～11/16"' in stocks
    assert '<span class="tm-name">聯茂</span>' in stocks
    assert "看數字" not in block and "冠西電" not in block


def test_punish_map_lists_the_industry_from_the_url():
    """網址的 industry：列出那個產業的股票、那一格標成點開的。"""
    page = render.stats_html({"cards": [dict(c) for c in CARDS]}, stats_response(), [DAY], part="history", industry="24")
    block = page.split('<section class="block" id="map-block"')[1].split("</section>")[0]
    stocks = block.split('<h4 class="tm-pick">')[1]
    assert "冠西電" in stocks and "聯茂" not in stocks
    assert re.search(r'industry=24#map-title" data-swap="map-block" aria-current="true"', block)


def test_price_chart_includes_the_selected_day_even_if_the_calendar_lags():
    """交易日曆還沒抓到選的那天：那天有收盤價照樣畫進去，「收盤」是那天的價錢，不是前一天的。"""
    detail = stock_detail(card_of("2222"))
    detail["price_days"] = detail["price_days"][:-1]   # 日曆少了 11/20（DAY）
    detail["prices"] = [{"trade_date": datetime.date(2026, 11, 19), "close_price": 30, "price_change": 0},
                        {"trade_date": DAY, "close_price": 33, "price_change": 3}]
    block = render.stock_html(detail).split("<h3>股價走勢")[1].split("</section>")[0]
    assert ">11/20 收盤 33</text>" in block and "11/20：收盤 33" in block

