"""把資料套進 Jinja2 範本（templates/），變成整頁的 HTML（app.py 回傳給瀏覽器）。不碰網路，可以單獨測試。

  home_html()      首頁（會捲動的報價牆，點一檔看重點）
  overview_html()  總覽（監控名單）
  stock_html()     個股頁
  stats_html()     統計頁
  error_html()     錯誤頁

連結都是網址參數（?date=20261120&tab=one、?stock=1795&date=20261120），app.py 讀網址決定畫哪一頁。
back_query：總覽目前的分頁、只看、搜尋（tab、only、q）寫成的查詢字串。點卡片進個股頁時帶著，個股頁的「回監控名單」才回到同一個地方。
"""
import datetime
import pathlib
import urllib.parse

import jinja2

from dashboard import views

HERE = pathlib.Path(__file__).parent

# autoescape：資料裡的 < > & 會被跳脫，公告主旨裡就算有 HTML 也不會被當成網頁執行
ENV = jinja2.Environment(loader=jinja2.FileSystemLoader(HERE / "templates"), autoescape=True)

FONTS = ("https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600"
         "&family=Noto+Sans+TC:wght@400;500;700;900&display=swap")


PICKER_DAYS = 30   # 交易日選單只列最近幾個交易日


def picker_dates(dates: list[datetime.date], day: datetime.date) -> list[datetime.date]:
    """交易日選單：最近 PICKER_DAYS 個交易日，新的在上；正在看的那天比這些舊時也放進去（放在最後）。

    >>> d = [datetime.date(2026, 11, i) for i in range(1, 27)] + [datetime.date(2026, 10, i) for i in range(1, 32)]
    >>> got = picker_dates(d, datetime.date(2026, 10, 1))
    >>> len(got), got[0], got[-2], got[-1]
    (31, datetime.date(2026, 11, 26), datetime.date(2026, 10, 28), datetime.date(2026, 10, 1))
    """
    recent = sorted(set(dates) | {day}, reverse=True)[:PICKER_DAYS]
    return recent if day in recent else [*recent, day]


def ymd(day: datetime.date) -> str:
    """網址上的日期寫法，和專案其他地方一樣。

    >>> ymd(datetime.date(2026, 11, 10))
    '20261110'
    """
    return day.strftime("%Y%m%d")


# static_version：static/ 每個檔的修改時間，接在網址後面（?v=…），改了瀏覽器才會重抓；各檔分開算，只改一個只重抓那一個。
# 啟動時算一次就好：改 CSS、JS 時 uvicorn --reload 會重啟（--reload-include *.css、*.js），雲端只有換 image 才會變
ENV.globals.update(md=views.md, roc=views.roc, ymd=ymd, fonts=FONTS,
                   uncounted_today_text=views.UNCOUNTED_TODAY_TEXT,
                   static_version={p.name: int(p.stat().st_mtime) for p in (HERE / "static").iterdir() if p.is_file()})


def render(template: str, **context) -> str:
    """套用一個範本，回傳 HTML。"""
    return ENV.get_template(template).render(**context)


def notice_text(requested: datetime.date | None, day: datetime.date) -> str | None:
    """要求的日期沒有資料、改顯示別天時的提醒。

    >>> notice_text(datetime.date(2026, 11, 21), datetime.date(2026, 11, 20))
    '11/21 不是交易日或還沒有資料，改顯示 11/20'
    """
    if requested is None or requested == day:
        return None
    return f"{views.md(requested)} 不是交易日或還沒有資料，改顯示 {views.md(day)}"


def view_query(params: dict, wall: bool = True) -> str:
    """監控名單的網址參數（date、tab、only、q）→ 查詢字串，前面固定加 view=wall（沒有 view 是首頁）；空的、預設的（tab=all）不寫。

    >>> view_query({"date": "20261120", "tab": "all", "only": "", "q": "246"})
    'view=wall&date=20261120&q=246'

    wall=False 不加 view=wall：點列進個股頁時帶著的參數（個股頁的「回監控名單」再加回來）。
    """
    kept = {k: v for k, v in params.items() if v and not (k == "tab" and v == "all")}
    return urllib.parse.urlencode({"view": "wall", **kept} if wall else kept)


def overview_html(data: dict, dates: list[datetime.date], requested: datetime.date | None = None,
                  tab: str = "all", only: str = "", search: str = "") -> str:
    """總覽。data 是 API /cards 的回應，dates 是 /dates 的回應。"""
    day = data["trade_date"]
    page = views.overview(data["cards"], tab, only, search)
    current = {"date": ymd(day), "tab": page["tab"], "only": page["only"], "q": page["search"]}

    def url_with(**changes) -> str:
        """目前的網址參數，只換掉指定的；空的、預設的（tab=all）不寫。"""
        return view_query({**current, **changes})

    back_query = view_query({"tab": page["tab"], "only": page["only"], "q": page["search"]}, wall=False)
    filters = views.FILTERS
    return render("overview.html", day=day, notice=notice_text(requested, day), back_query=back_query, current_view="wall",
                  dates=picker_dates(dates, day), tabs=views.TABS, filters=filters,
                  only_label=dict(filters).get(page["only"], ""),
                  empty_text=views.EMPTY_TEXT, tab_notes=views.TAB_NOTES, url_with=url_with, **page)


def home_html(data: dict, dates: list[datetime.date], requested: datetime.date | None = None) -> str:
    """首頁：全幅報價牆（static/home.js 畫在 canvas 上）。data 是 API /cards 的回應。
    牆上放總覽列出的股票（四條路徑都是 0 的不放，views.overview 已濾掉），照分組的順序；每檔的內容見 views.home_stock。"""
    day = data["trade_date"]
    page = views.overview(data["cards"])
    stocks = [views.home_stock(c) for g in page["groups"] for c in g["cards"]]
    return render("home.html", day=day, notice=notice_text(requested, day), current_view="home", stocks=stocks,
                  counts=page["counts"], dates=picker_dates(dates, day), tabs=views.TABS,
                  home_query=lambda date: urllib.parse.urlencode({"date": date}))   # 交易日選單：首頁只換日期


def stock_html(detail: dict, requested: datetime.date | None = None, back_params: dict | None = None, embed: bool = False,
               source: str = "") -> str:
    """個股頁。detail 是 API /stocks/{stock_id} 的回應；back_params 是從總覽帶來的 tab、only、q（「回監控名單」用）。
    embed：放在監控名單的下方面板裡（?embed=1），不畫標題列、頁尾和「回監控名單」。source：從哪裡點進來，返回連結回那裡（home＝首頁、stats＝未來幾日、history＝歷史統計，其他＝監控名單）。"""
    page = views.stock_page(detail)
    if source == "home":
        back_query, back_label = urllib.parse.urlencode({"date": ymd(page["day"])}), "回首頁"
    elif source == "stats":
        back_query, back_label = urllib.parse.urlencode({"view": "stats", "date": ymd(page["day"])}), "回未來幾日"
    elif source == "history":
        back_query, back_label = urllib.parse.urlencode({"view": "stats", "date": ymd(page["day"]), "part": "history"}), "回歷史統計"
    else:
        back_query, back_label = view_query({"date": ymd(page["day"]), **(back_params or {})}), "回監控名單"
    return render("stock.html", notice=notice_text(requested, page["day"]), back_query=back_query, back_label=back_label,
                  embed=embed, **page)


def stats_html(cards: dict, stats: dict, dates: list[datetime.date], requested: datetime.date | None = None,
               part: str = "future", industry: str | None = None) -> str:
    """統計頁。cards 是 API /cards 的回應（明日交易限制、未來出關日程用），stats 是 /stats 的回應，dates 是 /dates 的回應。
    industry：歷史統計的方塊圖點了哪個產業（views.punish_map 的 pick）。"""
    page = views.stats_page(cards["cards"], stats, industry)
    date = ymd(page["day"])
    current = {"view": "stats", "date": date, "part": part}

    def stats_query(**changes) -> str:
        """統計頁目前的參數，只換掉指定的（交易日、分頁）；預設值（未來幾日）不寫。"""
        params = {**current, **changes}
        return urllib.parse.urlencode({k: v for k, v in params.items() if not (k == "part" and v == "future")})

    return render("stats.html", notice=notice_text(requested, page["day"]), current_view="stats", part=part, parts=views.PARTS,
                  dates=picker_dates(dates, page["day"]),
                  stats_query=stats_query, **page)


def error_html(message: str, embed: bool = False, day: datetime.date | None = None,
               retry_query: str = "", retry_day: datetime.date | None = None) -> str:
    """錯誤頁：一行說明＋回監控名單的連結（API 連不上、找不到資料、網址日期看不懂）。
    embed：個股頁放在下方面板的 iframe 裡出錯時，不畫標題列、頁尾和「回監控名單」（免得在面板裡又開一層網頁）。
    retry_query、retry_day：個股頁那天沒有資料、但 retry_day 有時，多一個「看 MM/DD 的資料」連結（點了才看，面板裡也有）。"""
    return render("error.html", day=None, back_date=ymd(day) if day else "", message=message, embed=embed,
                  retry_query=retry_query, retry_day=retry_day)
