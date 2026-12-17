"""注意股，還差幾步？網頁（FastAPI＋Jinja2）。只打資料 API（api/），不直接連資料庫。

前置：API 要先跑著
    uv run uvicorn api.main:app --port 8001
啟動（專案根目錄）
    uv run uvicorn dashboard.app:app --port 8502
    # 瀏覽器打開 http://localhost:8502

這個檔案只做三件事：讀網址參數、打 API、把 render.py 做好的整頁 HTML 回傳給瀏覽器。
畫面用 Jinja2 範本（templates/）＋ static/style.css。換頁都用網址參數：
    ?date=20261120                       首頁（報價牆）：沒有 view、stock、tab、only、q 時都是首頁
    ?view=wall&date=20261120&tab=one&only=listed   卡片牆：交易日、分頁、「只看」篩選（有 tab、only、q 也算卡片牆）
    ?view=wall&q=2330                    卡片牆只留代號或名稱符合的（搜尋框）
    ?stock=1795&date=20261120            個股頁（加 &embed=1：放在下方面板的 iframe 裡，不畫標題列、頁尾）
    ?view=stats&date=20261120&part=history&history=30&period=week   統計頁（part：分頁，未來幾日 future／歷史統計 history）
        history：歷史統計看近 30、60 個交易日或新制以來（all）；period：新增處置每日（day）／每週（week）
伺服器直接回完整的 HTML（CSS 在 <head>），瀏覽器換頁時舊的畫面留到新的出來才換，不會整頁閃一下空白。
API 在同一台、查詢很快（幾十毫秒），所以不另外加 cache。
"""
import datetime
import logging

import fastapi
import fastapi.responses
import fastapi.staticfiles

from common.date_utils import parse_yyyymmdd_strict
from dashboard import client, render, views

# 網頁不是 API：不開 /docs、/openapi.json（openapi_url=None 連 /docs、/redoc 一起關掉）
app = fastapi.FastAPI(openapi_url=None)
app.mount("/static", fastapi.staticfiles.StaticFiles(directory=render.HERE / "static"), name="static")


def parse_date(text: str | None) -> datetime.date | None:
    """網址上的 ?date=：只接受 8 位數字的 20261120（和專案其他地方一樣）；沒給為 None，其他寫法丟 ValueError。

    >>> parse_date("20261110"), parse_date(None)
    (datetime.date(2026, 11, 10), None)
    >>> parse_date("2026-11-10")
    Traceback (most recent call last):
    ValueError: 日期要寫成 8 位數字，例如 20261120
    """
    return parse_yyyymmdd_strict(text) if text else None


def is_embed(params) -> bool:
    """下方面板（iframe）裡的個股頁（?stock=…&embed=1）：個股頁、錯誤頁都不畫標題列、頁尾和「回卡片牆」。"""
    return bool(params.get("stock")) and params.get("embed") == "1" and params.get("view") not in ("stats", "home")


def is_wall(params) -> bool:
    """卡片牆：?view=wall，或帶著卡片牆才有的參數（tab、only、q，舊連結也照樣到卡片牆）。其他沒指定的都是首頁。"""
    return params.get("view") == "wall" or (params.get("view") is None and any(params.get(k) for k in ("tab", "only", "q")))


def page_html(params) -> tuple[str, int]:
    """依網址參數畫出整頁的 HTML，回傳 (HTML, HTTP 狀態碼)。
    網址的日期看不懂 400；API 找不到資料用 API 的狀態碼（例如 404）；API 連不上 502。都顯示錯誤頁。"""
    embed = is_embed(params)
    try:
        requested = parse_date(params.get("date"))
    except ValueError:
        return render.error_html(f"看不懂日期「{params.get('date')}」；請寫成 20261120。", embed), 400
    try:
        if params.get("view") == "stats":
            part = params.get("part", "future")
            if part not in views.PARTS:
                return render.error_html(f"看不懂「part={part}」；只能看未來幾日（future）或歷史統計（history）。"), 400
            history = params.get("history", "30")
            if history not in views.HISTORIES:
                return render.error_html(f"看不懂「history={history}」；只能看近 30、60 個交易日（30、60）或新制以來（all）。"), 400
            period = params.get("period", "week")
            if period not in views.PERIODS:
                return render.error_html(f"看不懂「period={period}」；只能看每日（day）或每週（week）。"), 400
            # 先問 /stats 是哪一天，卡片拿同一天的（兩次之間資料線剛好算完新的一天也不會混）
            stats = client.stats(requested, period, history)
            return render.stats_html(client.cards(stats["trade_date"]), stats, client.dates(), requested, part), 200
        stock_id = params.get("stock")
        if stock_id and params.get("view") != "home":
            back_params = {key: params.get(key, "") for key in ("tab", "only", "q")}   # 從哪個分頁、篩選、搜尋點進來的
            source = params.get("from", "")   # 從首頁（home）、未來幾日（stats）點進來：返回連結回那裡
            return render.stock_html(client.stock(stock_id, requested), requested, back_params, embed, source), 200
        if not is_wall(params):
            return render.home_html(client.cards(requested), client.dates(), requested), 200
        return render.overview_html(client.cards(requested), client.dates(), requested,
                                    params.get("tab", "all"), params.get("only", ""), params.get("q", "")), 200
    except client.ApiError as exc:
        return render.error_html(exc.message, embed, requested), exc.status_code or 502


@app.exception_handler(Exception)
def unexpected_error(request: fastapi.Request, exc: Exception) -> fastapi.responses.HTMLResponse:
    """沒預期到的錯誤（例如 API 改了格式、範本寫錯）：記 log，顯示錯誤頁（500），不顯示程式的錯誤訊息。"""
    logging.getLogger(__name__).exception("網頁出錯：%s", request.url)
    return fastapi.responses.HTMLResponse(render.error_html("網頁出錯了，請稍後再試。", is_embed(request.query_params)),
                                          status_code=500)


@app.get("/")
def page(request: fastapi.Request) -> fastapi.responses.HTMLResponse:
    """唯一的一頁：首頁、總覽、個股頁或統計頁，由網址參數決定。"""
    html, status = page_html(request.query_params)
    return fastapi.responses.HTMLResponse(html, status_code=status)
