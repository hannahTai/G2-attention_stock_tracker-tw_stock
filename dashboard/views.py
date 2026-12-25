"""把 API 給的資料（app_card 等表的列）整理成畫面要顯示的東西。不碰網路，可以單獨測試（uv run pytest dashboard）。

讀這個檔案的順序：
  1. status()                一張卡片現在是什麼狀態（全部畫面判斷的起點）
  2. rule_for()              處置的措施（撮合間隔、預收、延長天數），8/10 前後規則不同
  3. wall_card()             總覽一檔：大字、標籤、資訊列
  4. overview()              總覽：分區、分頁數字、「只看」篩選、搜尋
  5. timeline()              個股頁「處置紀錄」：一列一個日期
  6. notice_cells()          個股頁近 30 個營業日的注意紀錄（30 格、注意紀錄列表）
  7. announcement_groups()   個股頁公開資訊
  8. stock_page()            個股頁要的全部東西
  9. stats_page()            統計頁要的全部東西（圖的座標在 charts.py）

命名：畫面要的東西用名詞（status、headline、timeline、announcement_groups…），回傳 dict 或 dataclass；
判斷用的小函式也用名詞（section_of、filters_of、rule_for）；只有布林值用 is_、has_ 開頭。
kind（seal、amber、ok…）對應 static/style.css 的 class（.big.seal、.pill.amber…）。

欄位意思見 docs/tables.md 的 app_progress；處置規則見 docs/rules.md。
"""
import dataclasses
import datetime
import decimal
import re

from common import date_utils, rules, url_utils
from dashboard import charts

# ---------- 固定資料 ----------
# 四條路徑：(畫面上的名稱, 門檻)；門檻和規則引擎同一份（common/rules.py）
PATH_NAMES = {
    "streak3": "連 3 日列第 1 款",     # 連續 3 個營業日被列第 1 款
    "streak5": "連 5 日被列注意",      # 連續 5 個營業日被列注意（第 1～8 款）
    "in10": "10 日內被列 6 日",        # 最近 10 個營業日內有 6 日被列注意
    "in30": "30 日內被列 12 日",       # 最近 30 個營業日內有 12 日被列注意
}
PATHS = {key: (name, rules.THRESHOLDS[key]) for key, name in PATH_NAMES.items()}

# 注意股款次的簡短名稱（要點第四條）；第 1～8 款會算進處置次數
CLAUSE_NAMES = {
    1: "累積漲跌幅異常", 2: "起迄漲跌幅異常", 3: "漲跌＋成交量放大", 4: "漲跌＋週轉率過高",
    5: "漲跌＋券商占比過高", 6: "本益比淨值比＋週轉率", 7: "漲跌＋券資比放大", 8: "存託憑證溢折價",
    9: "日均量放大", 10: "累積週轉率過高", 11: "起迄價差異常", 12: "借券賣出占比高",
    13: "當沖占比過高", 14: "監視會報決議",
}

# 總覽的分區：(代號, 標題, 說明＝分頁 ⓘ 裡這一區是什麼)。每檔只會在一區（section_of() 決定），所以各區加起來＝全部
# 順序照急迫程度：影響明天交易的在前（處置中、明日出關、即將處置），再往下是離處置還有幾步（聽牌、差 2 次），
# 最後是差 3 次的（「差幾次」最多就是 3，因為連 3 日那條一定算得到）：今天被列的、和最近被列過但沒再累積的（冷卻中）
SECTIONS = [
    ("punish", "處置中", "正在處置期間：撮合變慢、大額委託要先預收"),
    ("leave_tomorrow", "明日出關", "今天是處置的最後一天，下一個交易日恢復正常交易"),
    ("soon", "即將處置", "已達處置標準，處置還沒開始"),
    ("one", "聽牌", "下一個交易日再被列注意就處置"),
    ("two", "差 2 次", "再被列注意 2 次就處置"),
    ("today", "當日被列", "這個交易日被列注意，離處置至少還差 3 次"),
    ("cooling", "冷卻中", "最近 30 個交易日被列過，之後沒再累積；滿 30 個交易日沒再被列就移出名單"),
]

# 總覽的分頁＝全部＋各分區，數字加起來一樣
TABS = [("all", "全部")] + [(key, title) for key, title, _ in SECTIONS]
TAB_KEYS = [key for key, _ in TABS]
TAB_NOTES = {key: note for key, _, note in SECTIONS}   # 分頁旁 ⓘ 的說明（「全部」沒有）

# 分頁裡沒有股票時的說明：講清楚是「這天沒有這種股票」（正常），不是資料出問題
EMPTY_TEXT = {
    "all": "沒有需要注意的股票",
    "one": "沒有聽牌的股票",
    "soon": "沒有即將處置的股票",
    "punish": "沒有處置中的股票",
    "leave_tomorrow": "沒有明日出關的股票",
    "two": "沒有差 2 次的股票",
    "today": "今天沒有新被列注意的股票",
    "cooling": "沒有冷卻中的股票",
}

# 「只看」篩選：和分頁不同，一檔可以同時符合好幾個，所以做成可以開關的篩選，不當分頁。
# 寫「當日」不寫「今日」：交易日選單可以看以前的某一天，「當日」指的是選的那天
FILTERS = [
    ("listed", "當日注意股"),
    ("leave_today", "當日出關"),
    ("round1", "第一次處置"),
    ("round2", "第二次處置"),
]
FILTER_KEYS = [key for key, _ in FILTERS]

UNCOUNTED_TODAY_TEXT = "・今天被列的款不算次數"   # 進度條說明後面的附註（監控名單、個股頁、首頁小卡共用）

# 公開資訊的類別標籤分 5 種顏色，看顏色就知道是哪一類公告（條款意思見 schema/stage.sql 的 stage_announcement_clause）。
# 只看條款分「事件種類」，不判斷利多利空。沒列在這裡的（第51款其他重大事項等）是 other，灰色
CLAUSE_GROUPS = {
    # alert 需要留意（紅）：訴訟、退票、停工、重整、舞弊、災難…
    "alert": [1, 2, 3, 5, 19, 25, 26, 28, 30, 34, 37, 42],
    # finance 財務（藍）：財務報告、財務預測、股利、庫藏股、會計變更、內控、海外財報差異
    "finance": [9, 13, 14, 29, 31, 35, 47],
    # deal 交易、投資、籌資（琥珀）：營業讓與、重要契約、減資合併增資、投資計畫、取得處分資產、背書保證、資金貸與、私募、公開收購…
    "deal": [4, 10, 11, 15, 16, 20, 22, 23, 24, 36, 38, 41, 45],
    # governance 公司治理（紫）：董事長總經理、會計師、發言人異動、法說會、股東會、競業許可、股權變動、委員會意見
    "governance": [6, 7, 8, 12, 17, 18, 21, 33, 44],
}
CLAUSE_GROUP = {f"第{n}款": group for group, numbers in CLAUSE_GROUPS.items() for n in numbers}

# AI 分的 13 類（ai.classifier.CATEGORIES）也照同樣 5 色分；還沒分類的公告改用官方條款（CLAUSE_GROUP）
CATEGORY_GROUPS = {
    "alert": ["負面事件"],
    "finance": ["營收、自結損益", "財務報告", "股利、庫藏股"],
    "deal": ["訂單、合約、合作", "新產品、認證、許可", "投資、資產買賣", "籌資"],
    "governance": ["人事異動", "股東會、董事會、法說會"],
}
CATEGORY_GROUP = {name: group for group, names in CATEGORY_GROUPS.items() for name in names}

# 30 格注意紀錄：深藍＝計入本次累計，淺藍＝已計入前次處置（算過、用掉了）；第 9～14 款不列入累計，和沒被列一樣留白
CELL_SHADE = {"counted": "on", "not_counted": "", "reset": "reset", "none": ""}   # 格子的 class
CELL_NOTE = {"counted": "計入本次累計", "not_counted": "第 9～14 款，不列入累計", "reset": "已計入前次處置", "none": "未列注意"}
MONTH_LABEL_GAP = 3   # 月份標籤至少隔幾格才不會疊在一起（「10月」大約佔 3 格寬）

# 公告全文的排版（reflow()）
TABLE_LINE = re.compile(r"\S {2,}\S")    # 字中間有 2 個以上空白：用空白對齊的表格
NEW_ITEM = re.compile(r"\s*(\d+[.、．]|[(（][一二三四五六七八九十\d]+[)）]|[一二三四五六七八九十]+、|[A-Za-z][.、)）])")
LINE_END = ("。", "：", ":", "！", "？")

MARKET_OPEN = datetime.time(9, 0)
MARKET_CLOSE = datetime.time(14, 30)          # 含盤後定價交易


# ---------- 日期、數字的寫法 ----------
def md(day: datetime.date | None) -> str:
    """日期 → 月/日。

    >>> md(datetime.date(2026, 11, 3))
    '11/03'
    >>> md(None)
    '—'
    """
    return day.strftime("%m/%d") if day else "—"


def md_range(start: datetime.date | None, end: datetime.date | None) -> str:
    """起迄日 → 11/24–11/30。

    >>> md_range(datetime.date(2026, 11, 24), datetime.date(2026, 11, 30))
    '11/24–11/30'
    """
    return f"{md(start)}–{md(end)}"


def weekday(day: datetime.date) -> str:
    """星期幾（一～日）。

    >>> weekday(datetime.date(2026, 11, 20))
    '五'
    """
    return charts.WEEKDAYS[day.weekday()]


def roc(day: datetime.date) -> str:
    """西元日期 → 民國年，例如 115/11/20。

    >>> roc(datetime.date(2026, 11, 20))
    '115/11/20'
    """
    return date_utils.to_roc(day, "/")


# ---------- 卡片 AI 摘要、新聞 ----------
def safe_link(link: str | None) -> str | None:
    """新聞連結（外部來的）只放 http、https（url_utils.is_http_url）；其他的（javascript:、data: 這類點了會執行程式的）
    回傳 None，網頁只顯示標題。Jinja2 的 autoescape 只跳脫 < > & "，不檢查網址開頭，所以在這裡擋。

    >>> safe_link("https://udn.com/1"), safe_link(" HTTP://a.com "), safe_link("javascript:alert(1)"), safe_link(None)
    ('https://udn.com/1', 'HTTP://a.com', None, None)
    """
    link = (link or "").strip()
    return link if url_utils.is_http_url(link) else None


def news_item(news: dict) -> dict:
    """API 的一則新聞 → 網頁一列：標題、連結、媒體、日期（MM/DD）、也報這件事的其他媒體。

    >>> news_item({"title": "健策營收創高", "link": "https://udn.com/1", "publisher": "UDN", "news_date": datetime.date(2026, 11, 20),
    ...            "also_reported_by": ["自由時報", "鉅亨網"]})
    {'title': '健策營收創高', 'link': 'https://udn.com/1', 'source': 'UDN', 'date': '11/20', 'also': '自由時報、鉅亨網'}
    """
    return {"title": news["title"], "link": safe_link(news["link"]), "source": news["publisher"], "date": md(news.get("news_date")),
            "also": "、".join(news.get("also_reported_by") or [])}


# 沒有卡片 AI 摘要的原因（API 的 ai_summary_missing）→ 網頁上的說明
AI_MISSING = {
    "failed": "這天 AI 寫的摘要沒通過程式檢查（太長、數字和資料對不上，或引用的新聞不是這次給的），為了不放錯的內容，先不顯示。",
    "pending": "這天的 AI 摘要還沒寫好：要等當天的注意股、收盤行情、新聞和公告都抓齊才寫（通常晚上 6 點半以後）；"
               "資料還沒到齊的，每天 8、11、14、17、20、23 點會再試。",
    "none": "這天沒有 AI 摘要（AI 摘要開始以前的日子，或當時資料一直沒到齊），之後也不會補寫。",
}


def ai_summary_box(ai_summary: dict | None) -> dict | None:
    """API 的卡片 AI 摘要 → 網頁的框：摘要全文、第三句用到的新聞（標題連結、媒體、日期）、產生的時間。沒有摘要就是 None。
    made：「12/18 19:22 產生」（summarized_at；沿用前一天的也只寫時間）。

    >>> ai_summary_box({"summary": "甲", "summarized_at": "2026-12-18T19:22:19", "reused": True})["made"]
    '12/18 19:22 產生'
    """
    if not ai_summary:
        return None
    at = ai_summary.get("summarized_at")
    made = f"{datetime.datetime.fromisoformat(at):%m/%d %H:%M} 產生" if at else ""
    return {"summary": ai_summary["summary"], "sources": [news_item(s) for s in ai_summary.get("sources") or []], "made": made}


def change(pct: decimal.Decimal | float | None) -> dict | None:
    """漲跌幅（%）→ 收盤價旁邊的字和顏色（台股習慣：漲紅▲、跌綠▼）；沒有為 None（畫面就不顯示）。

    >>> change(decimal.Decimal("3.5")), change(-1.234), change(0)
    ({'text': '▲3.50%', 'kind': 'up'}, {'text': '▼1.23%', 'kind': 'down'}, {'text': '0.00%', 'kind': 'flat'})
    >>> change(None) is None
    True
    """
    if pct is None:
        return None
    return {"text": charts.pct_text(pct), "kind": charts.tone(pct) or "flat"}


def price(value: decimal.Decimal | float | None) -> str | None:
    """收盤價取兩位小數；沒有為 None（畫面就不顯示）。

    >>> price(decimal.Decimal("101.5000"))
    '101.50'
    >>> price(None) is None
    True
    """
    return None if value is None else f"{value:.2f}"


# ---------- 1. 狀態 ----------
def in_punish(card: dict) -> bool:
    """這一天在處置期間內。"""
    start, end = card.get("period_start"), card.get("period_end")
    return bool(start and end and start <= card["trade_date"] <= end)


def status(card: dict) -> str:
    """一張卡片現在最重要的狀態，依序判斷：

      soon        已達處置標準：今天達標，或處置已公布、還沒開始
      punish      處置中
      leave_today 今天出關
      one         聽牌（差 1 次）
      steps       差 2 次以上

    >>> day = datetime.date(2026, 11, 20)
    >>> status({"trade_date": day, "punished_by": "streak3", "period_start": datetime.date(2026, 11, 23)})
    'soon'
    >>> status({"trade_date": day, "period_start": datetime.date(2026, 11, 18), "period_end": datetime.date(2026, 11, 24)})
    'punish'
    >>> status({"trade_date": day, "steps_left": 1})
    'one'
    """
    day, start = card["trade_date"], card.get("period_start")
    if card.get("punished_by") or (start and start > day):
        return "soon"
    if in_punish(card):
        return "punish"
    if card.get("resume_date") == day:
        return "leave_today"
    if card.get("steps_left") == 1:
        return "one"
    return "steps"


def is_quiet(card: dict) -> bool:
    """總覽不放的卡片：今天沒被列、近 30 個營業日沒有會累計的紀錄，而且沒有任何處置的事。

    這種股票在 app_progress 裡（近 30 個營業日被列過注意，例如只被列第 9～14 款），
    但四條路徑都是 0，「差 3 次」只是門檻，放上去會誤導。

    >>> is_quiet({"trade_date": datetime.date(2026, 11, 20), "is_listed_today": 0, "in30": 0, "steps_left": 3})
    True
    """
    if card.get("is_listed_today") or card.get("in30"):
        return False
    return status(card) == "steps"


def filters_of(card: dict) -> set[str]:
    """這張卡片符合哪幾個「只看」篩選（FILTERS 的代號）。round1／round2：當日在處置期間，是第一次／第二次處置。

    >>> sorted(filters_of({"trade_date": datetime.date(2026, 11, 20), "is_listed_today": 1,
    ...                    "resume_date": datetime.date(2026, 11, 20)}))
    ['leave_today', 'listed']
    """
    day, result = card["trade_date"], set()
    if card.get("is_listed_today"):
        result.add("listed")
    if card.get("resume_date") == day:
        result.add("leave_today")
    if card.get("period_start") and card["period_start"] <= day <= card["period_end"]:
        label = round_label(card.get("measure_type"))
        if label in ("第一次處置", "第二次處置"):   # 人工管制撮合不算第一次、也不算第二次
            result.add("round2" if label == "第二次處置" else "round1")
    return result


def section_of(card: dict) -> str:
    """「全部」分頁放哪一區（SECTIONS 的代號）。處置最後一天的放「明日出關」；
    其他的照還差幾次：1 次＝聽牌、2 次＝差 2 次；差 3 次的，當日被列的放「當日被列」，沒有的放「冷卻中」
    （今天出關的也照這個分）。

    >>> section_of({"trade_date": datetime.date(2026, 5, 11), "resume_date": datetime.date(2026, 5, 11), "steps_left": 1})
    'one'
    >>> section_of({"trade_date": datetime.date(2026, 11, 20), "period_start": datetime.date(2026, 11, 13),
    ...             "period_end": datetime.date(2026, 11, 20)})
    'leave_tomorrow'
    """
    state = status(card)
    if state == "punish" and card.get("period_end") == card["trade_date"]:
        return "leave_tomorrow"
    if state in ("soon", "punish"):
        return state
    steps = card.get("steps_left")
    if steps == 1:
        return "one"
    if steps == 2:
        return "two"
    return "today" if card.get("is_listed_today") else "cooling"


def sort_key(card: dict) -> tuple:
    """總覽的順序：分區照 SECTIONS → 處置中快出關的在前 → 差幾次少的在前 → 冷卻中最近被列的在前 → 進度條填得多的在前 → 代號。

    「填得多」＝卡片上那條進度條（card_progress）填滿的格子÷總格數，和眼睛看到的一樣；沒有進度條的排在後面。
    """
    order = [key for key, _, _ in SECTIONS].index(section_of(card))
    end = card.get("period_end")
    bar = card_progress(card)
    filled = sum(bar["kept_cells"]) / bar["threshold"] if bar else 0
    last = card.get("last_listed_date")
    return (order, end.toordinal() if end else 0, card.get("steps_left") or 99, -(last.toordinal() if last else 0),
            -filled, card["stock_id"])


# ---------- 2. 處置的措施 ----------
def round_of(measure: str | None) -> int:
    """處置措施的文字 → 第幾次處置。

    >>> round_of("第二次處置"), round_of("第一次處置"), round_of(None)
    (2, 1, 1)
    """
    return 1 if not measure or "第一次" in measure else 2


def round_label(measure: str | None) -> str:
    """畫面上寫的處置種類：第一次處置／第二次處置照寫；其他措施（例如「人工管制撮合」）照原文寫，不當成第二次處置
    （和統計頁 state_totals 只算 measure_type＝第二次處置 一致）。round_of 只拿來查處置規則（撮合間隔、預收）。

    >>> round_label("第二次處置"), round_label("第一次處置"), round_label("人工管制撮合"), round_label(None)
    ('第二次處置', '第一次處置', '人工管制撮合', '處置')
    """
    if measure and "第二次" in measure:
        return "第二次處置"
    if measure and "第一次" in measure:
        return "第一次處置"
    return measure or "處置"


def rule_for(round_no: int, start: datetime.date | None, minutes: int | None = None) -> dict:
    """處置的措施（要點第六條，見 docs/rules.md）：撮合間隔、預收、遇第 13 款延長成幾天。8/10 起是新制。

    minutes：公告上寫的撮合間隔；有寫就用公告的，沒寫才用規則推算的。

    >>> rule_for(1, datetime.date(2026, 11, 24))
    {'minutes': 2, 'preorder': '單筆 10 張或當日累積 30 張以上要預收', 'extended_days': 7}
    >>> rule_for(2, datetime.date(2026, 7, 28))["minutes"], rule_for(2, datetime.date(2026, 7, 28), minutes=10)["minutes"]
    (20, 10)
    """
    era = rules.rule_era(start)   # 撮合間隔、延長天數和規則引擎同一份（common/rules.py）
    return {
        "minutes": minutes or rules.MATCH_MINUTES[era][min(max(round_no, 1), 2)],   # 第 2 次以後都是第 2 次的間隔
        "preorder": "單筆 10 張或當日累積 30 張以上要預收" if round_no == 1 else "全部委託都要預收",
        "extended_days": rules.PUNISH_DAYS_EXTENDED[era],
    }


def measures_text(rule: dict) -> str:
    """處置措施一句話：撮合間隔＋預收。處置紀錄（現在、以前的處置）都用這一句。

    卡片的資訊列（facts）另外分成「撮合」「預收」兩列，所以那邊不用這句。

    >>> measures_text({"minutes": 2, "preorder": "全部委託都要預收"})
    '約每 2 分鐘撮合一次・全部委託都要預收'
    """
    return f"約每 {rule['minutes']} 分鐘撮合一次・{rule['preorder']}"


def met_paths(punished_by: str | None) -> str:
    """今天達到的路徑（例如 'streak3,in10'）→ 畫面上的名稱。

    >>> met_paths("streak3,in10")
    '連 3 日列第 1 款、10 日內被列 6 日'
    """
    keys = [k for k in (punished_by or "").split(",") if k in PATHS]
    return "、".join(PATHS[k][0] for k in keys)


# ---------- 3. 總覽的卡片 ----------
def clause_list(clauses: str | None) -> list[dict]:
    """款次（例如 '1,13'）→ 每款：款次、名稱、會不會算進處置次數。

    >>> clause_list("1,13")
    [{'no': 1, 'name': '累積漲跌幅異常', 'counted': True}, {'no': 13, 'name': '當沖占比過高', 'counted': False}]
    """
    if not clauses:
        return []
    numbers = [int(x) for x in str(clauses).split(",") if x.strip()]
    return [{"no": n, "name": CLAUSE_NAMES.get(n, f"第{n}款"), "counted": n in rules.COUNTED_CLAUSES} for n in numbers]


def plain_reason(text: str | None) -> str:
    """被列原因全文去掉「﹝第一款﹞」這種標記（款次另外用標籤顯示），多句之間換成空格。

    >>> plain_reason("最近六個營業日累積收盤價跌幅達41.15%﹝第一款﹞。")
    '最近六個營業日累積收盤價跌幅達41.15%。'
    """
    if not text:
        return ""
    text = re.sub(r"﹝第[一二三四五六七八九十]+款﹞", "", text)
    return re.sub(r"。(?=\S)", "。 ", text).strip()


def headline(card: dict) -> dict:
    """卡片上的大字和顏色（kind 對應 CSS 的 class）。

    >>> headline({"trade_date": datetime.date(2026, 11, 20), "punished_by": "streak3",
    ...           "period_start": datetime.date(2026, 11, 23)})
    {'text': '11/23 起處置', 'kind': 'orange'}
    >>> headline({"trade_date": datetime.date(2026, 11, 20), "steps_left": 2})
    {'text': '差 2 次', 'kind': 'quiet'}
    """
    state = status(card)
    if state == "soon":
        start = card.get("period_start")
        return {"text": f"{md(start)} 起處置" if start else "達標", "kind": "orange"}
    if state == "punish":   # 處置最後一天（明日出關）用紫色，和標籤、卡片顏色一樣
        return {"text": f"{md(card['resume_date'])} 出關", "kind": "violet" if card.get("period_end") == card["trade_date"] else "seal"}
    steps = card.get("steps_left")   # 當天出關也一樣寫差幾次（處置結束了，看的是下一次），「當日出關」放小標籤
    return {"text": f"差 {steps} 次", "kind": "amber" if steps == 1 else "quiet"}


def tags(card: dict) -> list[dict]:
    """狀態標籤（kind 對應 CSS 的 class）。main＝主要狀態，和分頁名稱同一個詞（即將處置、處置中、聽牌），最多一個、放第一個；
    處置最後一天的主要標籤是「明日出關」（和分頁同名），不另外標處置中。
    其他是次要標籤（第二次處置、「當日出關」、聽牌、再處置為第二次、「當日注意股」，當日＝資料的那天）。
    「再處置為第二次」：差 1 次、而且規則引擎算出再處置會是 30 個營業日內第二次（next_punish_round）。
    「當日注意股」＝那天被列注意（任何一款，不管算不算次數），每種卡片都標。當天出關的卡片和一般卡片一樣（大字寫差幾次），
    只多一個「當日出關」小標籤；又只差 1 次的，主要標籤是聽牌。
    即將處置是推算還是已公布，看大字（「達標」或「11/23 起處置」）。總覽和個股頁都全部顯示。

    >>> [t["text"] for t in tags({"trade_date": datetime.date(2026, 11, 20), "punished_by": "streak3"})]
    ['即將處置']
    >>> [t["text"] for t in tags({"trade_date": datetime.date(2026, 11, 20), "steps_left": 1,
    ...                           "period_start": datetime.date(2026, 11, 13), "period_end": datetime.date(2026, 11, 20),
    ...                           "measure_type": "第二次處置"})]
    ['明日出關', '第二次處置', '聽牌']
    >>> [t["text"] for t in tags({"trade_date": datetime.date(2026, 11, 20), "steps_left": 1, "next_punish_round": 2})]
    ['聽牌', '再處置為第二次']
    """
    day, state = card["trade_date"], status(card)
    main = {
        "soon": {"text": "即將處置", "kind": "orange", "main": True},
        "punish": {"text": "處置中", "kind": "seal", "main": True},
        "one": {"text": "聽牌", "kind": "amber", "main": True},
    }
    one_step = card.get("steps_left") == 1
    if state == "leave_today" and one_step:
        state = "one"   # 今天出關、又只差 1 次：主要是聽牌
    if state == "punish" and card.get("period_end") == day:
        main["punish"] = {"text": "明日出關", "kind": "violet", "main": True}   # 明日出關分頁的卡片；紫色，和當天出關（綠）分開
    result = [main[state]] if state in main else []
    if state == "punish" and round_label(card.get("measure_type")) == "第二次處置":
        result.append({"text": "第二次處置", "kind": "mut", "main": False})
    if card.get("resume_date") == day:
        result.append({"text": "當日出關", "kind": "ok", "main": False})
    if state != "one" and one_step:   # 處置中又差 1 次就會再處置
        result.append({"text": "聽牌", "kind": "amber", "main": False})
    if one_step and card.get("next_punish_round") == 2:   # 規則引擎算的：再處置的話，30 個營業日內第二次（全部委託都要預收）
        result.append({"text": "再處置為第二次", "kind": "mut", "main": False})
    if card.get("is_listed_today"):
        result.append({"text": "當日注意股", "kind": "acc", "main": False})
    return result


def facts(card: dict) -> list[tuple[str, str]]:
    """卡片上的資訊列：(標籤, 內容)。只放已經確定的事（處置日期、撮合、預收），不放推算。

    >>> facts({"trade_date": datetime.date(2026, 11, 20), "period_start": datetime.date(2026, 11, 18),
    ...        "period_end": datetime.date(2026, 11, 24), "measure_type": "第一次處置", "match_interval_minutes": 2})
    [('撮合', '約每 2 分鐘一次'), ('預收', '單筆 10 張或當日累積 30 張以上要預收')]
    """
    state, rows = status(card), []
    if state == "soon" and card.get("period_start"):
        rows.append(("處置", f"{md_range(card['period_start'], card['period_end'])} {card.get('measure_type') or ''}".strip()))
        rows.append(("恢復交易", md(card.get("resume_date"))))
    elif state == "soon":
        rows.append(("達標", f"{met_paths(card.get('punished_by'))}，等官方公布處置日期"))
    elif state == "steps" and section_of(card) == "cooling" and card.get("last_listed_date"):
        rows.append(("上次被列", md(card["last_listed_date"])))
        if card.get("leave_watch_date"):
            rows.append(("移出名單", md(card["leave_watch_date"])))
    elif state == "punish":
        rule = rule_for(round_of(card.get("measure_type")), card.get("period_start"), card.get("match_interval_minutes"))
        rows.append(("撮合", f"約每 {rule['minutes']} 分鐘一次"))
        rows.append(("預收", rule["preorder"]))
    return rows


def path_progress(card: dict, path: str) -> dict:
    """一條路徑的進度：名稱、已達幾次、門檻、還差幾次、進度條格子（True＝已計入）。

    10 日內、30 日內是往回數的窗口：最早計入的日子會滑出去，所以「還差幾次」可能比「門檻 − 已達」多。
    expiring＝已達的次數裡，達標前會滑出窗口的有幾次；kept_cells＝扣掉這些、留得住的格子（卡片用，和「還差幾次」對得起來）。

    >>> p = path_progress({"streak5": 4, "streak5_left": 1}, "streak5")
    >>> p["label"], p["count"], p["threshold"], p["cells"], p["expiring"]
    ('連 5 日被列注意', 4, 5, [True, True, True, True, False], 0)
    >>> p = path_progress({"in10": 4, "in10_left": 3}, "in10")   # 4/6，但最早的 1 次會滑出 10 日 → 還差 3 次
    >>> p["expiring"], p["kept_cells"]
    (1, [True, True, True, False, False, False])
    """
    label, threshold = PATHS[path]
    count = card.get(path) or 0
    left = card.get(f"{path}_left")
    kept = threshold - left if left is not None else count
    return {"key": path, "label": label, "count": count, "threshold": threshold, "left": left,
            "cells": [i < count for i in range(threshold)],
            "expiring": max(0, count - kept), "kept_cells": [i < kept for i in range(threshold)]}


def card_progress(card: dict) -> dict | None:
    """卡片上的進度條：放大字「差 N 次」算出來的那條路徑，兩個數字才對得起來。
    好幾條一樣差 N 次的，放進度最多的那條。即將處置、處置中不放（當天出關照樣放：出關後又被列的話看得到進度）；
    四條都是 0 也照樣放（空的進度條），每張卡片長得一樣。

    >>> base = {"trade_date": datetime.date(2026, 11, 20), "streak3": 0, "streak5": 2, "in10": 2, "in30": 2,
    ...         "streak3_left": 3, "streak5_left": 3, "in10_left": 4, "in30_left": 10, "steps_left": 3, "closest_path": "streak3"}
    >>> card_progress(base)["key"]   # 連 3 日、連 5 日都差 3 次：放有進度的連 5 日（2/5），不放空的 0/3
    'streak5'
    >>> card_progress(dict(base, streak5=0, streak5_left=5, in10=0, in30=0))["key"]   # 四條都是 0：空的連 3 日
    'streak3'
    """
    if status(card) not in ("one", "steps", "leave_today"):
        return None
    steps = card.get("steps_left")
    tied = [path for path in PATHS if card.get(f"{path}_left") == steps] or [card.get("closest_path")]
    best = max(tied, key=lambda path: (card.get(path) or 0) / PATHS[path][1])   # 一樣多時 max 取前面的（PATHS 的順序）
    return path_progress(card, best) if best in PATHS else None


def wall_card(card: dict) -> dict:
    """總覽一檔要顯示的東西（個股頁上半部也用這個）。

    tone：卡片的顏色（上緣色條、滑鼠移上去的底色），跟著主要標籤的顏色走，標籤和卡片才會同色；沒有主要標籤為 ""。
    """
    card_tags = tags(card)
    tone = next((t["kind"] for t in card_tags if t["main"]), "")
    return {
        "stock_id": card["stock_id"],
        "name": card.get("stock_name") or card["stock_id"],
        "close": price(card.get("close_price")),
        "change": change(card.get("change_pct")),
        "status": status(card),
        "section": section_of(card),
        "headline": headline(card),
        "tags": card_tags,
        "tone": tone,
        "facts": facts(card),
        "progress": card_progress(card),
        # 今天被列注意、但只有第 9～14 款（不算次數）：進度條旁邊註明，免得以為被列了次數卻沒變
        "uncounted_today": bool(card.get("is_listed_today")) and not card.get("is_counted_today"),
        "main_tag": next((t["text"] for t in card_tags if t["main"]), ""),   # 主要狀態的字（首頁牆上、小卡的色塊用）
        "more": more_facts(card),
        "summary": card.get("ai_summary") or "",
    }


def more_facts(card: dict) -> list[tuple[str, str]]:
    """首頁小卡多放的資訊列（監控名單一列放不下的）：處置中的處置期間、原因、出關後還差幾次。

    >>> more_facts({"trade_date": datetime.date(2026, 11, 30), "period_start": datetime.date(2026, 11, 24),
    ...             "period_end": datetime.date(2026, 11, 30), "resume_date": datetime.date(2026, 12, 1),
    ...             "measure_type": "第一次處置", "trigger_condition": "連續三次", "steps_left": 3})
    [('處置', '11/24–11/30 第一次處置'), ('原因', '連續三次'), ('出關後', '再被列注意 3 次會再處置')]
    """
    if status(card) != "punish":
        return []
    rows = [("處置", f"{md_range(card.get('period_start'), card.get('period_end'))} {card.get('measure_type') or ''}".strip())]
    if card.get("trigger_condition"):
        rows.append(("原因", card["trigger_condition"]))
    if card.get("steps_left"):
        rows.append(("出關後", f"再被列注意 {card['steps_left']} 次會再處置"))
    return rows


# 首頁小卡資訊列的順序
HOME_FACT_ORDER = {label: i for i, label in enumerate(["處置", "原因", "恢復交易", "達標", "撮合", "預收", "出關後", "收盤"])}


def home_stock(c: dict) -> dict:
    """首頁報價牆上的一檔（c 是 wall_card 的結果）：只留 static/home.js 要畫的東西，放進網頁裡的 JSON 小一點。"""
    progress = c["progress"] and {"kept_cells": c["progress"]["kept_cells"],
                                  "label": c["progress"]["label"] + (UNCOUNTED_TODAY_TEXT if c["uncounted_today"] else "")}
    return {"id": c["stock_id"], "name": c["name"], "section": c["section"], "tone": c["tone"],
            "status": c["main_tag"], "headline": c["headline"]["text"], "progress": progress,
            "facts": sorted(c["facts"] + c["more"] + ([("收盤", c["close"])] if c["close"] else []),
                            key=lambda row: HOME_FACT_ORDER.get(row[0], len(HOME_FACT_ORDER))),
            "close": c["close"], "change": c["close"] and c["change"],   # 收盤那列後面的漲跌（home.js 照 kind 上色：漲紅▲、跌綠▼）
            "tags": [t["text"] for t in c["tags"] if not t["main"]], "summary": c["summary"]}


# ---------- 4. 總覽 ----------
def matches(card: dict, search: str) -> bool:
    """搜尋框：代號或名稱裡有這幾個字（不分大小寫）。

    >>> matches({"stock_id": "2465", "stock_name": "麗臺"}, "246"), matches({"stock_id": "6933", "stock_name": "AMAX-KY"}, "amax")
    (True, True)
    """
    text = search.casefold()
    return text in card["stock_id"].casefold() or text in (card.get("stock_name") or "").casefold()


def overview(rows: list[dict], tab: str = "all", only: str = "", search: str = "") -> dict:
    """總覽：一天所有上市公司分成五區（SECTIONS）。分頁＝分區（加起來等於全部），「只看」是另外疊上去的篩選。

    分頁上的數字固定是這一天的總數，不跟著「只看」改變：數字本身就是資訊（今天處置中 3 檔），
    跟著篩選跳反而會讓人誤會（開「當日注意股」時處置中變 0，像是沒有人在處置）。
    「只看」的數字跟著分頁：這個分頁裡有幾檔符合，也就是點了會看到幾檔。

    回傳 tab、only、search（看不懂的值換成預設）、counts（各分頁幾檔）、
    filter_counts（這個分頁裡各篩選幾檔）、shown（篩選、搜尋後顯示幾檔）、
    groups（要顯示的股票照分區分組，照聽牌→即將處置→處置中→明日出關→其他；每組 key、label、note、cards，沒有股票的組不放）。
    沒東西可看的（四條路徑都是 0）不列出，也不算進檔數。
    """
    if tab in FILTER_KEYS:   # 舊網址 tab=listed 之類：當成篩選
        tab, only = "all", tab
    if only == "leave_tomorrow":   # 明日出關以前是篩選，現在是分頁
        tab, only = "leave_tomorrow", ""
    if tab not in TAB_KEYS:
        tab = "all"
    if only not in FILTER_KEYS:
        only = ""

    # 1. 拿掉沒東西可看的卡片（四條路徑都是 0）
    rows = sorted((row for row in rows if not is_quiet(row)), key=sort_key)

    # 2. 分頁的數字：這一天的總數（各區加起來＝全部）；「只看」的數字：這個分頁裡有幾檔
    counts = {key: sum(section_of(row) == key for row in rows) for key, _, _ in SECTIONS}
    counts["all"] = len(rows)
    in_tab = [row for row in rows if tab == "all" or section_of(row) == tab]
    filter_counts = {key: sum(key in filters_of(row) for row in in_tab) for key in FILTER_KEYS}

    # 3. 套上篩選、搜尋（搜尋只篩卡片，分頁和「只看」的數字不變）
    if only:
        rows = [row for row in rows if only in filters_of(row)]
    search = search.strip()
    if search:
        rows = [row for row in rows if matches(row, search)]

    # 4. 要顯示的：照 sort_key 排好，再照分區分組（範本 overview.html 每組一個標題，一檔一列）
    cards = [wall_card(row) for row in rows if tab == "all" or section_of(row) == tab]
    groups = [{"key": key, "label": label, "note": note, "cards": [c for c in cards if c["section"] == key]}
              for key, label, note in SECTIONS]
    return {"tab": tab, "only": only, "search": search,
            "counts": counts, "filter_counts": filter_counts, "shown": len(cards),
            "groups": [g for g in groups if g["cards"]]}


# ---------- 5. 個股頁「處置紀錄」 ----------
@dataclasses.dataclass
class Step:
    """時程的一列。

    kind：plain 一般／seal 處置期間／ok 恢復交易／past 以前的處置（灰色）。
    resume_when：處置後出關的日子，寫在同一列說明下面（「11/30 出關，恢復正常交易」），不另外一列。
    note：說明後面的灰字附註，例如以前的處置「11/02 公布」。
    """
    when: str
    text: str
    kind: str = "plain"
    resume_when: str = ""
    note: str = ""
    summary: str = ""   # 處置紀錄收起來時標題旁的一行（日期・第幾次・出關日）；只有現在這次有


def timeline(card: dict) -> list[Step]:
    """現在的處置（或已公布的處置，出關日寫在同一列）。今天出關是今天的重點，照樣自己一列。
    只放已經發生、已經公布的事，不放「若再被列注意就處置」這種推算。

    >>> steps = timeline({"trade_date": datetime.date(2026, 11, 2), "steps_left": 1,
    ...     "period_start": datetime.date(2026, 10, 30), "period_end": datetime.date(2026, 11, 9),
    ...     "resume_date": datetime.date(2026, 11, 10), "measure_type": "第一次處置",
    ...     "next_listed_date": datetime.date(2026, 11, 3), "next_punish_round": 2})
    >>> [(s.when, s.resume_when, s.summary) for s in steps]
    [('10/30–11/09', '11/10', '10/30–11/09・第一次處置・11/10 出關')]
    """
    day, state, steps = card["trade_date"], status(card), []

    if state in ("soon", "punish", "leave_today") and card.get("period_start"):
        measure = card.get("measure_type") or "處置"
        rule = rule_for(round_of(measure), card["period_start"], card.get("match_interval_minutes"))
        condition = f"（{card['trigger_condition']}）" if card.get("trigger_condition") else ""
        resume = "" if state == "leave_today" else md(card.get("resume_date"))
        when = md_range(card["period_start"], card["period_end"])
        out = f"{md(card['resume_date'])} 出關" if card.get("resume_date") else ""
        summary = "・".join(filter(None, [when, round_label(card.get("measure_type")), out]))
        steps.append(Step(when, f"{measure}{condition}・{measures_text(rule)}", "seal", resume_when=resume, summary=summary))
        if state == "leave_today":
            steps.append(Step(md(card.get("resume_date")), "出關，恢復正常交易", "ok"))
    elif state == "soon":
        steps.append(Step(md(day), f"{met_paths(card.get('punished_by'))}達標，等官方公布處置日期", "seal"))
    elif state == "leave_today":
        steps.append(Step(md(day), "出關，恢復正常交易", "ok"))
    return steps


def past_step(punishment: dict) -> Step:
    """以前的一次處置（app_punish_history 一列）→ 時程的一列（灰色），措施的寫法和現在的處置一樣。

    >>> s = past_step({"announce_date": datetime.date(2026, 11, 2), "period_start": datetime.date(2026, 11, 3),
    ...                "period_end": datetime.date(2026, 11, 9), "measure_type": "第一次處置",
    ...                "trigger_condition": "連續三次", "match_interval_minutes": 5})
    >>> s.when, s.text, s.note
    ('11/03–11/09', '第一次處置（連續三次）・約每 5 分鐘撮合一次・單筆 10 張或當日累積 30 張以上要預收', '11/02 公布')
    """
    measure = punishment.get("measure_type") or "處置"
    rule = rule_for(round_of(measure), punishment["period_start"], punishment.get("match_interval_minutes"))
    condition = f"（{punishment['trigger_condition']}）" if punishment.get("trigger_condition") else ""
    return Step(md_range(punishment["period_start"], punishment["period_end"]),
                f"{measure}{condition}・{measures_text(rule)}", "past", note=f"{md(punishment['announce_date'])} 公布")


# ---------- 6. 個股頁近 30 個營業日的注意紀錄 ----------
@dataclasses.dataclass
class Cell:
    """注意紀錄的一天。kind：counted 會累計／not_counted 不累計／reset 已計入前次處置／none 沒被列注意。"""
    day: datetime.date
    kind: str
    clauses: str
    in_punish: bool
    month_label: str   # 這個月的第一格寫「11月」，其他空白

    @property
    def shade(self) -> str:
        """格子的 class：深藍 on、淺藍 reset，其他留白。"""
        return CELL_SHADE[self.kind]

    @property
    def title(self) -> str:
        """滑鼠移上去的說明，用的字和格子下面的圖例一樣：計入本次累計／已計入前次處置／處置期間。
        白色的格子（沒被列、只被列第 9～14 款）不算次數，只寫日期，跟圖例一樣不另外說明。

        >>> d = datetime.date(2026, 11, 20)
        >>> Cell(d, "counted", "1,5", True, "").title
        '11/20・計入本次累計（第 1、5 款）・處置期間'
        >>> Cell(d, "reset", "6", False, "").title, Cell(d, "not_counted", "13", False, "").title
        ('11/20・已計入前次處置（第 6 款）', '11/20')
        """
        parts = [md(self.day)]
        if self.kind in ("counted", "reset"):
            numbers = "、".join(str(c["no"]) for c in clause_list(self.clauses))
            parts.append(f"{CELL_NOTE[self.kind]}（第 {numbers} 款）")
        if self.in_punish:
            parts.append("處置期間")
        return "・".join(parts)


def notice_cells(days: list[datetime.date], history: dict[datetime.date, dict], count_start: datetime.date | None,
                 punish_periods: list[tuple[datetime.date, datetime.date]]) -> list[Cell]:
    """近 30 個營業日每天一格。會累計、但早於 count_start（上次處置公布）的，記為「已計入前次處置」。

    月份寫在每個月的第一格；兩個月份離不到 MONTH_LABEL_GAP 格會疊在一起（「9月10月」變成「9月0月」），
    這時只留後面那個月。

    >>> d = [datetime.date(2026, 10, 30), datetime.date(2026, 11, 2), datetime.date(2026, 11, 3)]
    >>> cells = notice_cells(d, {d[0]: {"clauses": "1", "is_counted": 1}, d[1]: {"clauses": "9", "is_counted": 0}},
    ...                      datetime.date(2026, 11, 3), [])
    >>> [(c.kind, c.month_label) for c in cells]
    [('reset', ''), ('not_counted', '11月'), ('none', '')]
    """
    cells, last_month = [], None
    for day in days:
        row = history.get(day)
        if row is None:
            kind = "none"
        elif not row.get("is_counted"):
            kind = "not_counted"
        elif count_start and day < count_start:
            kind = "reset"
        else:
            kind = "counted"
        label = ""
        if day.month != last_month:
            label = f"{day.month}月"
            labeled = [i for i, c in enumerate(cells) if c.month_label]
            if labeled and len(cells) - labeled[-1] < MONTH_LABEL_GAP:   # 和前一個月份太近：前一個拿掉
                cells[labeled[-1]].month_label = ""
        cells.append(Cell(day=day, kind=kind, clauses=row["clauses"] if row else "",
                          in_punish=any(start <= day <= end for start, end in punish_periods),
                          month_label=label))
        last_month = day.month
    return cells


def cell_legend(cells: list[Cell]) -> list[dict]:
    """30 格下面的圖例：只列這 30 格裡有出現的；一格都沒有計入就寫一句說明（cls 空的＝沒有色塊）。

    >>> d = datetime.date(2026, 11, 20)
    >>> [x["text"] for x in cell_legend([Cell(d, "counted", "1", True, "")])]
    ['計入本次累計', '處置期間']
    >>> cell_legend([Cell(d, "none", "", False, "")])
    [{'cls': '', 'text': '近 30 個交易日沒有計入累計的注意'}]
    """
    kinds = {c.kind for c in cells}
    legend = [{"cls": CELL_SHADE[kind], "text": CELL_NOTE[kind]} for kind in ("counted", "reset") if kind in kinds]
    if any(c.in_punish for c in cells):
        legend.append({"cls": "punish", "text": "處置期間"})
    if not kinds & {"counted", "reset"}:
        legend.append({"cls": "", "text": "近 30 個交易日沒有計入累計的注意"})
    return legend


def notice_log(cells: list[Cell], history: dict[datetime.date, dict]) -> list[dict]:
    """注意紀錄：近 30 個營業日每次被列注意的那天（新的在前）——款次、算不算進累計、原因全文。
    算不算進累計和 30 格注意紀錄同一套（cells 的 kind），兩邊說法才一致。

    >>> d = datetime.date(2026, 11, 20)
    >>> log = notice_log([Cell(d, "counted", "1", False, "")], {d: {"reason_text": "跌幅達41%﹝第一款﹞。"}})
    >>> log[0]["date"], log[0]["weekday"], log[0]["note"], log[0]["reason"]
    ('11/20', '五', '計入本次累計', '跌幅達41%。')
    """
    return [{"day": cell.day, "date": md(cell.day), "weekday": weekday(cell.day), "kind": cell.kind,
             "note": CELL_NOTE[cell.kind], "clauses": clause_list(cell.clauses),
             "reason": plain_reason(history[cell.day].get("reason_text"))}
            for cell in reversed(cells) if cell.kind != "none"]


def counted_text(days: list[datetime.date]) -> str:
    """一條路徑計入了哪幾個交易日，全部列出（最多 12 天：30 日內 12 日的門檻）。

    >>> counted_text([datetime.date(2026, 11, 19), datetime.date(2026, 11, 20)])
    '計入 11/19、11/20'
    >>> counted_text([])
    '還沒有計入的日子'
    """
    if not days:
        return "還沒有計入的日子"
    return "計入 " + "、".join(md(d) for d in days)


# ---------- 7. 個股頁公開資訊 ----------
def reflow(text: str) -> tuple[str, bool]:
    r"""觀測站的重大訊息全文每 35 字左右就硬換行（常斷在句子中間，甚至用逗號開頭）。
    把被切斷的行接回來，讓網頁依框的寬度自己換行；回傳 (整理後的文字, 是否有表格)。

    不接：下一行是新項目（1.、(1)、一、）、這一行以。：結尾、空行。
    整則裡有用空白對齊的表格時完全不動，表格才會對齊。

    >>> reflow("(2)為避免投資人因以高於面額\n價格買進\n，而有投資損失。\n(3)本公司")
    ('(2)為避免投資人因以高於面額價格買進，而有投資損失。\n(3)本公司', False)
    >>> reflow("7.其他應敘明事項(若事件\n  符合規定之事項):\n無。")
    ('7.其他應敘明事項(若事件符合規定之事項):\n無。', False)
    >>> reflow("科目    最近一月\n營收    50.72")[1]
    True
    """
    lines = text.split("\n")
    if any(TABLE_LINE.search(line.strip()) for line in lines):
        return text, True
    out: list[str] = []
    for line in lines:
        joinable = (out and out[-1].strip() and line.strip() and not NEW_ITEM.match(line)
                    and not out[-1].rstrip().endswith(LINE_END))
        if joinable:
            prev, nxt = out[-1].rstrip(), line.strip()
            ascii_pair = prev[-1:].isascii() and prev[-1:].isalnum() and nxt[:1].isascii() and nxt[:1].isalnum()
            out[-1] = prev + (" " if ascii_pair else "") + nxt   # 英文、數字接起來中間留空白，中文不留
        else:
            out.append(line)
    return "\n".join(out), False


def announcement_item(row: dict, trading_days: set[datetime.date]) -> dict:
    """一則公告。盤中＝交易日的 09:00～14:30（含盤後定價），其他時間（盤前、盤後、假日）不標。"""
    time = row.get("announce_time")   # dashboard.client 已經換成 datetime.time
    during = bool(time and MARKET_OPEN <= time <= MARKET_CLOSE and row["announce_date"] in trading_days)
    content, is_table = reflow((row.get("content") or "").strip())
    return {
        "time": time.strftime("%H:%M") if time else "",
        "during_session": during,
        "subject": row["subject"],
        "is_correction": bool(row.get("is_correction")),
        "is_explanation": bool(row.get("is_explanation")),
        # 標籤：有 AI 分類就用 AI 的 13 類，還沒分類的用觀測站的官方條款；顏色見 CATEGORY_GROUPS、CLAUSE_GROUPS
        "label": row.get("category") or row.get("clause_name"),
        "label_group": (CATEGORY_GROUP.get(row["category"], "other") if row.get("category")
                        else CLAUSE_GROUP.get(row.get("announce_clause") or "", "other")),
        "content": content,
        "is_table": is_table,
    }


def announcement_groups(rows: list[dict], trading_days: set[datetime.date]) -> list[dict]:
    """依日期分組，新的在前：新的日期在前，同一天也是晚的時間在前（整份從上到下由新到舊）。

    >>> rows = [{"announce_date": datetime.date(2026, 11, 11), "announce_time": datetime.time(17), "subject": "甲"},
    ...         {"announce_date": datetime.date(2026, 11, 20), "announce_time": datetime.time(9), "subject": "乙"},
    ...         {"announce_date": datetime.date(2026, 11, 20), "announce_time": datetime.time(16, 30), "subject": "丙"}]
    >>> [(g["date"], g["weekday"], [a["subject"] for a in g["items"]]) for g in announcement_groups(rows, set())]
    [('11/20', '五', ['丙', '乙']), ('11/11', '三', ['甲'])]
    """
    groups: dict[datetime.date, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["announce_date"], []).append(announcement_item(row, trading_days))
    return [{"day": day, "date": md(day), "weekday": weekday(day),
             "items": sorted(groups[day], key=lambda a: a["time"], reverse=True)}
            for day in sorted(groups, reverse=True)]


# ---------- 8. 個股頁 ----------
PRICE_RANGES = (30, 60, 90)   # 個股頁走勢圖可以選的長度（交易日）


def price_ranges(detail: dict, day: datetime.date) -> list[dict]:
    """個股頁的走勢圖：近 30、60、90 個交易日各一張 [{days, chart}]；一天都沒有收盤價時是空的（不畫）。
    收盤價一條線，被列注意的日子打點、處置期間畫底色。
    橫軸：交易日曆再加上有收盤價的日子（交易日曆可能晚一兩天才抓到，不然選的那天的收盤會畫不出來、線尾寫成前一天的價錢）。

    >>> d = [datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)]
    >>> charts_ = price_ranges({"price_days": d, "prices": [{"trade_date": d[1], "close_price": 30, "price_change": 1}]}, d[1])
    >>> [c["days"] for c in charts_], price_ranges({"price_days": d, "prices": []}, d[1])
    ([30, 60, 90], [])
    """
    rows = [p for p in detail.get("prices") or [] if p.get("close_price") is not None and p["trade_date"] <= day]
    if not rows:
        return []
    closes = {p["trade_date"]: {"close": float(p["close_price"]),
                                "change": float(p["price_change"]) if p.get("price_change") is not None else None}
              for p in rows}
    listed = {n["trade_date"]: n["clauses"] for n in detail.get("price_notices") or []}
    periods = [(p["period_start"], p["period_end"]) for p in detail.get("price_punishments") or []]
    calendar = detail.get("price_days") or []
    halted = frozenset(detail.get("price_halts") or [])   # 停止買賣的日子：說明寫「停止買賣」，不是「沒有成交」
    result = []
    for count in PRICE_RANGES:
        shown = calendar[-count:]
        first = shown[0] if shown else min(closes)
        axis = sorted(set(shown) | {d for d in closes if d >= first})
        chart = charts.price_chart(axis, {d: closes[d] for d in axis if d in closes}, listed, periods, halted=halted)
        if chart:
            result.append({"days": count, "chart": chart})
    return result


def stock_page(detail: dict) -> dict:
    """個股頁要的全部東西。detail 是 API /stocks/{stock_id} 的回應（日期、時間已換回 date、time）。

    版面（一欄）：狀態 → AI 摘要 → 股價走勢（30／60／90 個交易日，可切換）→ 離處置還差幾次 → 新聞資訊 → 公開資訊 → 注意紀錄 → 處置紀錄。
    新聞資訊（news）當天的在前；公開資訊（announcements，一天一組）、注意紀錄（notices）、以前的處置（past）新的在前。
    """
    day, row, days = detail["trade_date"], detail["card"], detail["trading_days"]
    history = {h["trade_date"]: h for h in detail["notice_history"]}
    punishments = detail["punish_history"]

    # 四條路徑：進度、計入的日期、今天達標或差 1 次
    paths = []
    for key in PATHS:
        path = path_progress(row, key)
        counted = detail["counted_dates"].get(key, [])
        path["dates"] = counted_text(counted)
        # 寫在進度條每一格上的日期：第 i 個填滿的格子＝第 i 個計入的日子
        path["labels"] = [md(counted[i]) if i < len(counted) else "" for i in range(path["threshold"])]
        path["met"] = key in (row.get("punished_by") or "").split(",")
        paths.append(path)

    # 處置紀錄：現在這次（或已公布、還沒開始的這次）在 timeline 裡；下面列以前的處置，不重複
    steps = timeline(row)
    past = [p for p in punishments if p["period_start"] != row.get("period_start")]

    # 注意紀錄：30 格和列表同一套 kind
    cells = notice_cells(days, history, row.get("count_start"),
                         [(p["period_start"], p["period_end"]) for p in punishments])
    log = notice_log(cells, history)   # 新的在前

    price_charts = price_ranges(detail, day)

    # 新聞資訊：當天的先列，前幾天的接在後面（sorted 是穩定排序，同一天裡照 API 的順序）
    news = [news_item(n) for n in sorted(detail.get("news") or [], key=lambda n: n.get("news_date") != day)]
    return {
        "day": day,
        "card": row,
        "wall": wall_card(row),
        "ai_summary": ai_summary_box(detail.get("ai_summary")),   # 卡片 AI 摘要；還沒寫、沒通過檢查的是 None（網頁顯示說明）
        "ai_missing": AI_MISSING.get(detail.get("ai_summary_missing") or "pending"),
        "news": news,
        # 公開資訊
        "announcement_total": len(detail["announcements"]),
        "announcements": announcement_groups(detail["announcements"], set(days)),
        # 注意紀錄
        "notice_total": len(log),
        "notices": log,
        # 處置紀錄
        "timeline": steps,
        "has_punishment": bool(steps or past),
        "show_glossary": any(s.kind == "seal" for s in steps) or bool(past),   # 有處置內容才需要解釋預收、撮合
        "past": [past_step(p) for p in past],   # API 已照公布日新的在前
        # 離處置還差幾次
        "paths": paths,
        "cells": cells,
        "legend": cell_legend(cells),
        # 走勢：近 30、60、90 個交易日各一張（網頁上切換）；沒有任何收盤價時是空的（不畫）
        "price_charts": price_charts,
    }


# ---------- 9. 統計頁 ----------
PARTS = {"future": "未來幾日", "history": "歷史統計"}   # 統計頁的兩個分頁（網址 ?part=），預設未來幾日
RELEASE_DAYS = 5                  # 未來出關日程看幾個交易日
FEW_EPISODES = 20                 # 歷史統計：聽牌不到這麼多次，比例不太準，標「次數少」
SAME_PCT = 0.5                    # 兩組平均漲跌差不到這麼多個百分點，說「差不多」
# 證交所的產業別代碼（上市公司清單的「產業別」）→ 名稱；沒列到的代碼顯示「產業 NN」
INDUSTRY_NAMES = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維", "05": "電機機械", "06": "電器電纜",
    "08": "玻璃陶瓷", "09": "造紙工業", "10": "鋼鐵工業", "11": "橡膠工業", "12": "汽車工業", "14": "建材營造業",
    "15": "航運業", "16": "觀光餐旅", "17": "金融保險業", "18": "貿易百貨業", "19": "綜合", "20": "其他業",
    "21": "化學工業", "22": "生技醫療業", "23": "油電燃氣業", "24": "半導體業", "25": "電腦及週邊設備業", "26": "光電業",
    "27": "通信網路業", "28": "電子零組件業", "29": "電子通路業", "30": "資訊服務業", "31": "其他電子業", "32": "文化創意業",
    "33": "農業科技業", "34": "電子商務", "35": "綠能環保", "36": "數位雲端", "37": "運動休閒", "38": "居家生活",
    "91": "存託憑證",
}


def tomorrow_limits(cards: list[dict], next_day: datetime.date | None) -> list[dict]:
    """明日交易限制：處置中、即將處置、聽牌，名稱、顏色、順序和監控名單的分頁一樣。
    樣子和「未來出關日程」一樣：一類一列（長條＋檔數），點開列出是哪幾檔（stocks，照代號排）；width 是長條佔最長那根的百分比。
    數字：處置中＝明日仍在處置（不含明日才開始的）；即將處置＝明日開始處置；
    聽牌＝明日再被列注意 1 次就處置（監控名單「聽牌」分頁那些）。
    明日出關不放這裡：「未來出關日程」的第一列就是明日。
    「即將處置」分頁還有今天剛達標、明天才公布的（後天才開始），所以分頁裡的檔數可能比這格多。

    >>> day, nxt = datetime.date(2026, 11, 26), datetime.date(2026, 11, 27)
    >>> rows = tomorrow_limits([{"trade_date": day, "stock_id": "1", "period_start": nxt, "period_end": datetime.date(2026, 12, 3)},
    ...                         {"trade_date": day, "stock_id": "2", "steps_left": 1}], nxt)
    >>> [(r["label"], [s["id"] for s in r["stocks"]]) for r in rows]
    [('處置中', []), ('即將處置', ['1']), ('聽牌', ['2'])]
    """
    kinds = [
        ("處置中", "明天還在處置", "seal", lambda c: c.get("period_start") and c["period_start"] < next_day <= c["period_end"]),
        ("即將處置", "明天開始處置", "orange", lambda c: c.get("period_start") == next_day),
        ("聽牌", "再列注意 1 次即處置", "amber", lambda c: section_of(c) == "one"),
    ]
    rows = stock_groups(cards, [lambda c, t=test: bool(next_day) and t(c) for *_, test in kinds])
    return [{"label": label, "note": note, "kind": kind, **row} for (label, note, kind, _), row in zip(kinds, rows, strict=True)]


def bar_widths(values: list[float], full: float = 100) -> list[float]:
    """每個值的長條寬度：佔最大那個的百分比（最大的是 full）；全部是 0 或沒有資料時都是 0。

    >>> bar_widths([4, 2, 0]), bar_widths([-2, 1], full=50), bar_widths([0])
    ([100.0, 50.0, 0.0], [50.0, 25.0], [0.0])
    """
    top = max((abs(v) for v in values), default=0) or 1
    return [round(abs(v) / top * full, 1) for v in values]


def stock_groups(cards: list[dict], tests: list) -> list[dict]:
    """每個 test 挑出符合的股票（照代號排），一組一列 {count, width, stocks}；width 是長條佔最長那根的百分比。

    >>> rows = stock_groups([{"stock_id": "2"}, {"stock_id": "1", "stock_name": "甲"}], [lambda c: True, lambda c: False])
    >>> [(r["count"], r["width"]) for r in rows], rows[0]["stocks"]
    ([(2, 100.0), (0, 0.0)], [{'id': '1', 'name': '甲'}, {'id': '2', 'name': '2'}])
    """
    stocks = [sorted(({"id": c["stock_id"], "name": c.get("stock_name") or c["stock_id"]} for c in cards if test(c)),
                     key=lambda s: s["id"]) for test in tests]
    return [{"count": len(s), "width": w, "stocks": s} for s, w in zip(stocks, bar_widths([len(s) for s in stocks]), strict=True)]


def release_rows(cards: list[dict], days: list[datetime.date]) -> list[dict]:
    """這幾個交易日每天有幾檔出關（resume_date＝恢復正常交易的那天）、是哪幾檔（照代號排，點開列出來）；
    width 是長條佔最長那根的百分比。

    >>> d = datetime.date(2026, 12, 1)
    >>> cards = [{"resume_date": d, "stock_id": "2", "stock_name": "乙"}, {"resume_date": d, "stock_id": "1", "stock_name": "甲"}]
    >>> rows = release_rows(cards, [datetime.date(2026, 11, 30), d])
    >>> [(r["count"], r["width"]) for r in rows], [s["name"] for s in rows[1]["stocks"]]
    ([(0, 0.0), (2, 100.0)], ['甲', '乙'])
    """
    rows = stock_groups(cards, [lambda c, d=d: c.get("resume_date") == d for d in days])
    return [{"day": d, "weekday": weekday(d), **row} for d, row in zip(days, rows, strict=True)]


def prediction_facts(row: dict) -> list[dict]:
    """點開一檔預測時看的數字（都是已經發生的事實，不是模型的權重）：近 6 日漲跌、成交量是 60 日均量幾倍、近 10 天被列幾天。
    一個數字一格：value 大字、label 在下面說明；漲跌的 tone（up／down）和監控名單、個股頁同一個樣子（漲紅▲、跌綠▼）。

    >>> facts = prediction_facts({"ret6": -3.25, "volume_ratio60": 5.31, "notices10": 6})
    >>> [(f["value"], f["label"], f["tone"]) for f in facts]   # doctest: +NORMALIZE_WHITESPACE
    [('▼3.2%', '近 6 日漲跌', 'down'), ('5.3 倍', '量是均量的', ''), ('6 天', '近 10 日被列', '')]
    >>> [f["value"] for f in prediction_facts({"ret6": None, "volume_ratio60": None, "notices10": 0})]
    ['0 天']
    """
    facts = []
    if row.get("ret6") is not None:
        facts.append({"value": charts.pct_text(row["ret6"], 1), "label": "近 6 日漲跌", "tone": charts.tone(row["ret6"])})
    if row.get("volume_ratio60") is not None:
        facts.append({"value": f"{row['volume_ratio60']:.1f} 倍", "label": "量是均量的", "tone": ""})
    facts.append({"value": f"{row.get('notices10') or 0} 天", "label": "近 10 日被列", "tone": ""})
    return facts


def prediction_rows(rows: list[dict], key: str, hit_key: str) -> list[dict]:
    """預測的一組（一檔一列）：名稱、機率（pct 整數 %、width 長條寬度＝機率）、點開看的數字、
    答案（result：hit 中、miss 沒中，還不知道是空字串；選到過去的日子才會有）。

    >>> r = prediction_rows([{"stock_id": "2471", "stock_name": "資通", "p_notice": 0.574, "hit": False,
    ...                       "ret6": None, "volume_ratio60": None, "notices10": 2}], "p_notice", "hit")[0]
    >>> r["id"], r["name"], r["pct"], r["width"], r["result"]
    ('2471', '資通', 57, 57.4, 'miss')
    """
    return [{"id": r["stock_id"], "name": r["stock_name"], "pct": percent(r[key], 1), "width": round(r[key] * 100, 1),
             "facts": prediction_facts(r), "result": {True: "hit", False: "miss"}.get(r[hit_key], "")} for r in rows]


def prediction_block(stats: dict) -> dict:
    """統計頁「未來幾日」的預測：這天收盤後預測下一個交易日（target_date，沒有預測為 None）；
    notice 明天可能被列注意、punish 聽牌的明天可能觸發處置（機率都 ≥ threshold）；
    accuracy：近 30 個交易日預測的準確率（機率 ≥ 門檻的幾檔、幾成真的被列；基準：被列的隔天再被列幾成），還沒有答案為 None；
    punish_accuracy：同一段聽牌股觸發處置的（機率 ≥ 門檻的幾檔、其中幾檔真的觸發；檔數少，寫檔數不寫幾成），沒有為 None。

    >>> b = prediction_block({"predict_threshold": 0.5, "predictions": {"target_date": datetime.date(2026, 12, 18),
    ...     "notice": [], "punish": []}, "prediction_accuracy": {"days": 29, "flagged": 190, "hits": 108,
    ...     "listed": 600, "listed_hits": 241, "punish_flagged": 9, "punish_hits": 6}})
    >>> b["threshold"], b["weekday"], b["accuracy"], b["punish_accuracy"]
    (50, '五', {'days': 29, 'flagged': 190, 'tenths': 6, 'baseline_tenths': 4}, {'days': 29, 'flagged': 9, 'hits': 6})
    """
    pred, acc = stats["predictions"], stats["prediction_accuracy"]
    target, flagged = pred["target_date"], acc["flagged"]
    return {
        "target_date": target,
        "weekday": weekday(target) if target else "",
        "threshold": percent(stats["predict_threshold"], 1),
        "notice": prediction_rows(pred["notice"], "p_notice", "hit"),
        "punish": prediction_rows(pred["punish"], "p_punish", "punish_hit"),
        "accuracy": {"days": acc["days"], "flagged": flagged, "tenths": tenths(acc["hits"], flagged),
                     "baseline_tenths": tenths(acc["listed_hits"], acc["listed"])} if flagged else None,
        "punish_accuracy": {"days": acc["days"], "flagged": acc["punish_flagged"], "hits": acc["punish_hits"]}
                           if acc.get("punish_flagged") else None,
    }


def fill_periods(rows: list[dict], start: datetime.date | None = None, day: datetime.date | None = None) -> list[datetime.date]:
    """每週新增處置的橫軸（每週的星期一）：沒有處置的週也要有一格（補 0）。
    從 start 那週連到 day 那週（或最後一個已公布的那週，取晚的）。

    >>> rows = [{"period_start": datetime.date(2026, 11, 2), "count": 2}, {"period_start": datetime.date(2026, 11, 16), "count": 3}]
    >>> [md(w) for w in fill_periods(rows)]
    ['11/02', '11/09', '11/16']
    >>> [md(w) for w in fill_periods(rows, datetime.date(2026, 10, 28), datetime.date(2026, 11, 26))]
    ['10/26', '11/02', '11/09', '11/16', '11/23']
    """
    starts = [r["period_start"] for r in rows]
    ends = [d for d in (starts[-1] if starts else None, day) if d]
    if not ends:
        return []
    first = min(d for d in (starts[0] if starts else None, start) if d)
    week, last, result = first - datetime.timedelta(days=first.weekday()), max(ends), []
    while week <= last:
        result.append(week)
        week += datetime.timedelta(days=7)
    return result


def average(values: list[int]) -> float | None:
    """平均；沒有資料為 None。

    >>> average([1, 3, 5]), average([])
    (3.0, None)
    """
    return sum(values) / len(values) if values else None


def tenths(k: int, n: int) -> int:
    """n 次裡 k 次，換成「每 10 次約幾次」；n 是 0 時為 0。

    >>> tenths(97, 177), tenths(1, 0)
    (5, 0)
    """
    return int(k / n * 10 + 0.5) if n else 0   # 四捨五入（Python 的 round 是「五取偶」）


def percent(n: int, base: int) -> int:
    """n／base 的百分比（整數）；base 是 0 時為 0。

    >>> percent(8, 38), percent(1, 8), percent(1, 0)
    (21, 13, 0)
    """
    return int(n / base * 100 + 0.5) if base else 0   # 四捨五入（Python 的 round 是「五取偶」，12.5 會變 12）


def chance(episodes: list[dict]) -> dict:
    """聽牌之後會不會被處置（一段聽牌算一次）：episodes 幾次、punished 其中幾次被處置、missed 沒被處置、rate 百分比、
    tenths 每 10 次約幾次、few 次數少（不到 FEW_EPISODES）。

    >>> c = chance([{"punished": True}, {"punished": False}, {"punished": True}])
    >>> c["episodes"], c["punished"], c["missed"], c["rate"], c["tenths"], c["few"]
    (3, 2, 1, 67, 7, True)
    """
    n, k = len(episodes), sum(1 for e in episodes if e["punished"])
    return {"episodes": n, "punished": k, "missed": n - k, "rate": percent(k, n), "tenths": tenths(k, n),
            "few": 0 < n < FEW_EPISODES}


def ratio_pct(a, b) -> float | None:
    """a → b 漲跌幾 %（b／a − 1）；有一個沒有、或 a 是 0 時為 None。

    >>> ratio_pct(100, 75), ratio_pct(None, 3), ratio_pct(10, None)
    (-25.0, None, None)
    """
    return (float(b) / float(a) - 1) * 100 if a and b is not None else None


def move_word(avg: float) -> str:
    """平均漲跌的白話：「跌 1.8%」「漲 0.4%」，太小的（一位小數是 0）寫「持平」。

    >>> move_word(-1.84), move_word(0.4), move_word(0.04)
    ('跌 1.8%', '漲 0.4%', '持平')
    """
    if round(abs(avg), 1) == 0:
        return "持平"
    return f"{'漲' if avg > 0 else '跌'} {abs(avg):.1f}%"


def return_summary(values: list[float]) -> dict | None:
    """一組漲跌幅：avg 平均、text（▲▼ 一位小數）、word 白話（跌 1.8%）、tone 漲紅跌綠、
    n 幾次、down 其中幾次下跌、down_tenths 每 10 次約幾次下跌。沒有資料為 None。

    >>> s = return_summary([-25, -5, 0, 8, 12])
    >>> s["avg"], s["text"], s["word"], s["tone"], s["n"], s["down"], s["down_tenths"]
    (-2.0, '▼2.0%', '跌 2.0%', 'down', 5, 2, 4)
    >>> return_summary([]) is None
    True
    """
    if not values:
        return None
    n, avg = len(values), average(values)
    down = sum(v < 0 for v in values)
    return {"avg": avg, "text": charts.pct_text(avg, 1), "word": move_word(avg), "tone": charts.tone(avg),
            "n": n, "down": down, "down_tenths": tenths(down, n)}


def scale_bars(summaries: dict) -> dict:
    """幾條平均漲跌長條（以 0 為中線）：width＝長條佔整條的百分比，最長那根佔滿半邊（50）。沒有資料的（None）留著。

    >>> bars = scale_bars({"a": {"avg": -2.0}, "b": {"avg": 1.0}, "c": None})
    >>> bars["a"]["width"], bars["b"]["width"], bars["c"]
    (50.0, 25.0, None)
    """
    have = {k: s for k, s in summaries.items() if s}
    widths = dict(zip(have, bar_widths([s["avg"] for s in have.values()], full=50), strict=True))
    return {k: s and {**s, "width": widths[k]} for k, s in summaries.items()}


MOVE_BARS = ("punished", "missed", "taiex")                            # after_moves 的長條
PUNISH_BARS = ("during", "during_taiex", "after", "after_taiex")       # punish_moves 的長條


def same_scale(*groups: tuple[dict, tuple[str, ...]]) -> list[dict]:
    """同一頁的幾塊平均漲跌長條用同一把尺（scale_bars 一起算）：▲3% 在哪一塊都一樣長。groups：(那一塊, 長條的 key)。

    >>> a, b = same_scale(({"x": {"avg": 2.0}}, ("x",)), ({"y": {"avg": -4.0}, "z": None}, ("y", "z")))
    >>> a["x"]["width"], b["y"]["width"], b["z"]
    (25.0, 50.0, None)
    """
    bars = scale_bars({(i, k): g[k] for i, (g, keys) in enumerate(groups) for k in keys})
    return [{**g, **{k: bars[(i, k)] for k in keys}} for i, (g, keys) in enumerate(groups)]


def gap_text(a: dict | None, b: dict | None, other: str) -> str | None:
    """a 和 b（叫做 other）的平均漲跌比：「比大盤多跌約 1.4 個百分點」，差不到 SAME_PCT 的「和大盤差不多」；少一個為 None。

    >>> gap_text({"avg": -1.8}, {"avg": -0.4}, "大盤"), gap_text({"avg": 1.0}, {"avg": 0.8}, "大盤")
    ('比大盤多跌約 1.4 個百分點', '和大盤差不多')
    >>> gap_text(None, {"avg": 1.0}, "大盤") is None
    True
    """
    if not a or not b:
        return None
    gap = a["avg"] - b["avg"]
    if abs(gap) < SAME_PCT:
        return f"和{other}差不多"
    return f"比{other}多{'漲' if gap > 0 else '跌'}約 {abs(gap):.1f} 個百分點"


def summarize(rows: list[dict], a: str, b: str) -> dict | None:
    """rows 裡每一列 a → b 的漲跌（算不到的不算）的 return_summary。"""
    return return_summary([v for r in rows if (v := ratio_pct(r.get(a), r.get(b))) is not None])


def after_moves(episodes: list[dict]) -> dict:
    """聽牌之後股價怎麼走：聽牌第一天的收盤 → 之後第 after_days 個交易日的收盤（還沒到的不算），
    punished 後來被處置的、missed 沒被處置的、taiex 後來被處置的那幾段、同兩天的加權指數（和 punished 比同一段時間），
    各一條長條（寬度由 same_scale 和處置期間的一起算）；
    versus_missed：後來被處置的和沒被處置的比（gap_text）。

    >>> moves = after_moves([
    ...     {"punished": True, "first_close": 100, "close10": 80, "first_taiex": 100, "taiex10": 101},
    ...     {"punished": False, "first_close": 50, "close10": 55, "first_taiex": 100, "taiex10": 99},
    ...     {"punished": False, "first_close": 50, "close10": None, "first_taiex": 100, "taiex10": None}])
    >>> moves["punished"]["text"], moves["missed"]["text"], moves["missed"]["n"], moves["taiex"]["n"], moves["versus_missed"]
    ('▼20.0%', '▲10.0%', 1, 1, '比沒被處置的（漲 10.0%）多跌約 30.0 個百分點')
    """
    done = [e for e in episodes if e.get("close10") is not None]
    punished = [e for e in done if e["punished"]]
    bars = {"punished": summarize(punished, "first_close", "close10"),
            "missed": summarize([e for e in done if not e["punished"]], "first_close", "close10"),
            "taiex": summarize(punished, "first_taiex", "taiex10")}
    missed = bars["missed"]
    return {**bars, "versus_missed": gap_text(bars["punished"], missed, f"沒被處置的（{missed['word']}）" if missed else "")}


def punish_moves(rows: list[dict]) -> dict:
    """處置期間和出關後的股價（一次處置一列，API /stats 的 punish_returns）：
    during＝處置前一天 → 處置最後一天的收盤，after＝出關後 5 個交易日；during_taiex、after_taiex 同一段時間的加權指數；
    四條長條（寬度由 same_scale 和聽牌之後的一起算）。versus_during、versus_after：和大盤比（gap_text）；
    excluded：出關後 5 天內又被處置、不算進出關後的有幾次。

    >>> m = punish_moves([
    ...     {"before_close": 100, "end_close": 75, "after5_close": 82.5, "before_taiex": 100, "end_taiex": 102, "after5_taiex": 101},
    ...     {"before_close": 50, "end_close": 54, "after5_close": None, "next_within5": True},
    ...     {"before_close": None, "end_close": 10, "after5_close": None}])
    >>> m["during"]["text"], m["during"]["n"], m["after"]["text"], m["during_taiex"]["text"], m["excluded"]
    ('▼8.5%', 2, '▲10.0%', '▲2.0%', 1)
    """
    bars = {"during": summarize(rows, "before_close", "end_close"),
            "during_taiex": summarize(rows, "before_taiex", "end_taiex"),
            "after": summarize(rows, "end_close", "after5_close"),
            "after_taiex": summarize(rows, "end_taiex", "after5_taiex")}
    return {**bars, "versus_during": gap_text(bars["during"], bars["during_taiex"], "大盤"),
            "versus_after": gap_text(bars["after"], bars["after_taiex"], "大盤"),
            "excluded": sum(1 for r in rows if r.get("next_within5"))}


def history_totals(totals: dict) -> dict:
    """歷史統計的概況：API 的 state_totals 再加上 listed_rate（被列注意過的裡面幾 % 之後被處置）。

    >>> history_totals({"listed_stocks": 238, "listed_punished": 65})["listed_rate"]
    27
    """
    return {**totals, "listed_rate": percent(totals["listed_punished"], totals["listed_stocks"])}


MAP_INDUSTRIES = 8   # 方塊圖：被處置最多的幾個產業各一格，其他的併成「其他產業」一格
MAP_LEVELS = 5       # 格子的顏色深淺分幾級（次數越多越深）
OTHERS = "others"    # 「其他產業」那一格的 key
# 方塊圖兩種版面（寬、窄）各算一次，網頁照框的寬度選一個（style.css 的 .tm-box）：框寬 ≥ 720px 用寬的，否則用窄的（最寬 460px）。
# MAP_WIDE_MIN、MAP_NARROW_MIN 是最窄會顯示成幾 px（窄的：320px 寬的手機扣掉左右留白），照這個算格子寫不寫得下
MAP_WIDE_MIN = 720
MAP_NARROW_MIN = 260


def industry_name(code: str | None) -> str:
    """產業別代碼 → 名稱（INDUSTRY_NAMES，沒列到的寫「產業 NN」；沒有代碼的寫「產業不明」）。

    >>> industry_name("24"), industry_name("99"), industry_name(None)
    ('半導體業', '產業 99', '產業不明')
    """
    if not code:
        return "產業不明"
    return INDUSTRY_NAMES.get(code, f"產業 {code}")


def punish_map(stocks: list[dict], industries: list[dict], pick: str | None = None) -> dict | None:
    """哪些產業最常被處置（方塊圖），點一個產業看是哪些股票。
    stocks 是每檔被處置幾次（API 的 top_punished），industries 是各產業（punish_by_industry，次數多的在前）。
    被處置最多的 MAP_INDUSTRIES 個產業各一格，其他的併成一格（key OTHERS）；level 1～MAP_LEVELS 是顏色深淺（其他產業 0：灰色）。
    wide、narrow：寬螢幕、手機的方塊圖（charts.treemap）。selected：點的那一格（pick 是產業代碼或 OTHERS；沒點或看不懂的是最多的那個），
    rows 是那一格的股票（照次數排），也畫成方塊圖（selected 的 wide、narrow）；股票的深淺和所有產業的股票一起比（最多的那檔最深）。
    沒有處置時為 None。

    >>> m = punish_map([{"stock_id": "1", "stock_name": "甲", "industry_code": "24", "count": 3},
    ...                 {"stock_id": "2", "stock_name": "乙", "industry_code": "99", "count": 1}],
    ...                [{"industry_code": "24", "punishments": 3, "stocks": 1, "companies": 5},
    ...                 {"industry_code": "99", "punishments": 1, "stocks": 1, "companies": 2}])
    >>> [(g["name"], g["count"], g["level"]) for g in m["groups"]], m["selected"]["key"], [r["level"] for r in m["selected"]["rows"]]
    ([('半導體業', 3, 5), ('產業 99', 1, 2)], '24', [5])
    >>> [c["label"] for c in m["selected"]["wide"]["cells"]]
    ['甲']
    >>> punish_map(m["groups"][0]["rows"], [], pick="99") is not None, punish_map([], []) is None
    (True, True)
    """
    if not stocks:
        return None
    info = {r["industry_code"]: r for r in industries}
    by_code: dict = {}
    for s in stocks:
        code = s.get("industry_code")
        by_code.setdefault(code, []).append({**s, "industry": industry_name(code), "label": s.get("stock_name") or s["stock_id"]})
    order = list(info)
    # 沒有產業別的（例如公司資料裡已經沒有的）不自成一格，併進「其他」：網址的 industry 參數也對不到它
    codes = sorted((c for c in by_code if c), key=lambda c: (-sum(i["count"] for i in by_code[c]),
                                                             order.index(c) if c in order else len(order)))
    groups = [{"key": c, "name": industry_name(c), "rows": by_code[c], "companies": info.get(c, {}).get("companies")}
              for c in codes[:MAP_INDUSTRIES]]
    rest = codes[MAP_INDUSTRIES:] + [c for c in by_code if not c]
    if rest:
        rows = sorted((i for c in rest for i in by_code[c]), key=lambda i: -i["count"])   # sorted 穩定：次數一樣的照原本的順序
        name = f"其他 {len([c for c in rest if c])} 個產業" if any(rest) else "其他"
        groups.append({"key": OTHERS, "name": name, "rows": rows, "companies": None})
    def level(count: int, top: int) -> int:   # 深淺：無條件進位，最多的是最深的一級
        return max(1, -(-count * MAP_LEVELS // top))

    top = max((sum(i["count"] for i in g["rows"]) for g in groups if g["key"] != OTHERS), default=1)   # 單一產業最多的（不看其他）
    top_stock = max(s["count"] for s in stocks)
    for g in groups:
        g["count"] = sum(i["count"] for i in g["rows"])
        g["stocks"] = len(g["rows"])
        g["label"] = g["name"]
        g["level"] = 0 if g["key"] == OTHERS else level(g["count"], top)
        g["rows"] = [{**r, "level": level(r["count"], top_stock)} for r in g["rows"]]
    selected = next((g for g in groups if g["key"] == pick), groups[0])
    selected = {**selected, "wide": charts.treemap(selected["rows"], 1000, 300, MAP_WIDE_MIN),
                "narrow": charts.treemap(selected["rows"], 340, 380, MAP_NARROW_MIN)}
    return {"groups": groups, "wide": charts.treemap(groups, 1000, 340, MAP_WIDE_MIN),
            "narrow": charts.treemap(groups, 340, 420, MAP_NARROW_MIN),
            "selected": selected, "levels": MAP_LEVELS}


def week_compare(now: int, avg: float | None, done: bool) -> str | None:
    """本週新增處置和平均每週比：多／少／差不多（差不到 0.5 次）；本週還沒過完、又還沒超過平均時不比（unfinished）。

    >>> week_compare(5, 3.0, False), week_compare(1, 3.0, False), week_compare(1, 3.0, True), week_compare(3, 3.2, True)
    ('多', 'unfinished', '少', '差不多')
    >>> week_compare(2, None, True) is None
    True
    """
    if avg is None:
        return None
    if now - avg >= 0.5:
        return "多"
    if not done:
        return "unfinished"
    return "少" if avg - now >= 0.5 else "差不多"


def stats_page(cards: list[dict], stats: dict, industry: str | None = None) -> dict:
    """統計頁要的全部東西。cards 是 API /cards 的 cards，stats 是 /stats 的回應（日期已換回 date）。

    兩組：「明日與未來幾日」（明天交易限制、未來 RELEASE_DAYS 個交易日哪天出關）和「歷史統計」（8/10 新制以來，由 API 算好起日）。
    歷史統計給一般投資人看：先回答三個問題，每個都附比較的對象——聽牌之後會不會被處置、
    聽牌之後股價怎麼走（後來被處置的、沒被處置的、同期大盤）、最近處置股多不多（本週和平均每週比）；
    下面是一般的統計：概況、處置期間和出關後的股價、哪些產業最常被處置（方塊圖；industry：點了哪個產業，列出那個產業的股票）。
    漲跌都寫平均＋10 次裡約幾次下跌。只陳述過去的數字和次數，不推論以後會怎樣。
    """
    day = stats["trade_date"]
    start = stats["history_start"]
    next_days = stats["next_trading_days"]
    next_day = next_days[0] if next_days else None

    weeks = fill_periods(stats["new_punish"], start, day)
    by_week = {r["period_start"]: r["count"] for r in stats["new_punish"]}
    counts = [by_week.get(w, 0) for w in weeks]
    # 這週過完了沒：下一個交易日已經在下一週（週五放假也算過完）；不知道下一個交易日時，看這週五過了沒
    complete = sum(1 for w in weeks if (next_day >= w + datetime.timedelta(days=7) if next_day else w + datetime.timedelta(days=4) <= day))
    first = 1 if weeks and weeks[0] < start else 0   # 從週中開始：第一週不滿一週
    this_week = day - datetime.timedelta(days=day.weekday())
    punish_now = by_week.get(this_week, 0)
    punish_avg = average(counts[first:complete])
    week_done = this_week not in weeks or weeks.index(this_week) < complete
    # 聽牌之後、處置期間和出關後的長條用同一把尺：兩塊的 ▲3% 一樣長
    moves, moved = same_scale((after_moves(stats["episodes"]), MOVE_BARS), (punish_moves(stats["punish_returns"]), PUNISH_BARS))
    return {
        "day": day,
        "history_start": start,
        # 明日與未來幾日
        "next_day": next_day,
        "next_weekday": weekday(next_day) if next_day else "",
        "tomorrow": tomorrow_limits(cards, next_day),
        "release_days": RELEASE_DAYS,
        "releases": release_rows(cards, next_days[:RELEASE_DAYS]),
        "prediction": prediction_block(stats),
        # 歷史統計：三個問題
        "one": chance(stats["episodes"]),
        "after_days": stats["after_days"],
        "moves": moves,
        "punish_chart": charts.column_chart(weeks, counts, complete=complete, first=first),
        "punish_now": punish_now,
        "punish_avg": punish_avg,
        "punish_compare": week_compare(punish_now, punish_avg, week_done),
        # 歷史統計：一般的統計
        "totals": history_totals(stats["totals"]),
        "punish_moves": moved,
        "punish_map": punish_map(stats["top_punished"], stats["industries"], industry),
    }
