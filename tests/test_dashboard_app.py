"""dashboard/app.py：用 FastAPI 的 TestClient 真的打一次網頁，API 換成假資料（不用開 uvicorn）。

畫面的 HTML 細節在 test_dashboard_render.py 測；這裡只確認網址參數會走到對的頁面、不會出錯、CSS 拿得到。
"""
import datetime

import fastapi.testclient
import pytest

from dashboard import app as dashboard_app
from dashboard import client, rate_limit
from tests.web_fixtures import CARDS, DAY, card_of, stats_response, stock_detail


@pytest.fixture(autouse=True)
def fake_api(monkeypatch):
    def stock(stock_id, day=None):
        card = card_of(stock_id)
        if stock_id == "2491":   # 最近沒被列注意、以前在名單上過
            raise client.ApiError("吉祥全 2491 最近 30 個交易日沒有被列為注意股，所以 11/20 沒有它的資料（…10/13）。", 404,
                                  datetime.date(2026, 10, 13))
        if card is None:
            raise client.ApiError(f"11/20 沒有 {stock_id} 的資料", 404)
        return stock_detail(card)

    monkeypatch.setattr(client, "dates", lambda: [DAY])
    monkeypatch.setattr(client, "cards", lambda day=None: {"trade_date": DAY, "cards": [dict(c) for c in CARDS]})
    monkeypatch.setattr(client, "stock", stock)
    monkeypatch.setattr(client, "stats", lambda day=None: stats_response())


@pytest.fixture
def web():
    return fastapi.testclient.TestClient(dashboard_app.app)


def test_pages_are_html(web):
    for url in ("/", "/?stock=2222", "/?date=20261120&tab=one"):
        resp = web.get(url)
        assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/html"), url


def test_url_parameters_pick_the_page(web):
    assert 'id="home-data"' in web.get("/").text and 'id="home-data"' in web.get("/?date=20261120").text   # 沒指定：首頁
    assert 'class="tabs"' in web.get("/?view=wall").text
    assert 'class="tabs"' in web.get("/?tab=one").text and 'class="tabs"' in web.get("/?q=22").text   # 舊連結：有 tab、q 還是監控名單
    assert 'id="home-data"' in web.get("/?view=home").text
    assert '<a class="back" href="?date=20261120">‹ 回首頁</a>' in web.get("/?stock=2222&date=20261120&from=home").text   # 從首頁點進來
    assert '<a class="back" href="?view=stats&amp;date=20261120">‹ 回未來幾日</a>' in web.get("/?stock=2222&date=20261120&from=stats").text
    history = web.get("/?stock=2222&date=20261120&from=history").text
    assert '<a class="back" href="?view=stats&amp;date=20261120&amp;part=history">‹ 回歷史統計</a>' in history
    assert 'class="hero' in web.get("/?stock=2222&date=20261120").text


def test_css_is_served(web):
    css = web.get("/static/style.css")
    assert css.status_code == 200 and "--seal" in css.text


def test_every_page_has_the_theme_switch(web):
    """深淺色：每頁在 <head> 同步載入 theme.js（不加 defer，畫面出來前就決定），標題列或首頁導覽列有切換鈕；嵌入的個股頁沒有標題列。"""
    for url in ("/", "/?view=wall", "/?view=stats", "/?stock=2222"):
        html = web.get(url).text
        assert '<script src="/static/theme.js?v=' in html and 'class="theme-btn"' in html, url
    assert 'class="theme-btn"' not in web.get("/?stock=2222&embed=1").text
    assert 'data-theme="light"' in web.get("/static/style.css").text and web.get("/static/theme.js").status_code == 200


def test_unknown_stock_shows_error_page(web):
    resp = web.get("/?stock=9999")
    assert resp.status_code == 404 and "11/20 沒有 9999 的資料" in resp.text


def test_stock_missing_that_day_explains_and_links_to_its_last_day(web):
    """那天沒有、以前有的股票：文字說明最近沒有被列注意；多一個「看 10/13 的資料」，點了才看（其他參數照舊）。"""
    page = web.get("/?stock=2491&date=20261120&from=history&embed=1").text
    assert "最近 30 個交易日沒有被列為注意股，所以 11/20 沒有它的資料" in page
    assert '<a href="?stock=2491&amp;date=20261013&amp;from=history&amp;embed=1">看 10/13 的資料</a>' in page
    assert "的資料</a>" not in web.get("/?stock=9999").text   # 從來沒有的：沒有連結


def test_embedded_stock_error_has_no_header_or_back_link(web):
    """下方面板（embed=1）裡的個股頁出錯：錯誤頁也不畫標題列、「回監控名單」，免得在面板裡又開一層網頁。"""
    page = web.get("/?stock=9999&embed=1").text
    assert "11/20 沒有 9999 的資料" in page and 'class="topbar"' not in page and "回監控名單" not in page


def test_api_down_is_502(web, monkeypatch):
    def down(day=None):
        raise client.ApiError("資料 API 連不上")
    monkeypatch.setattr(client, "cards", down)
    resp = web.get("/")
    assert resp.status_code == 502 and "資料 API 連不上" in resp.text


def test_stock_page_title_has_the_stock(web):
    assert "<title>乙公司 2222・注意股，還差幾步？</title>" in web.get("/?stock=2222").text
    assert "<title>注意股，還差幾步？</title>" in web.get("/").text


def test_news_link_only_http(web, monkeypatch):
    """新聞連結是外部來的：javascript: 這類不放成連結（只顯示標題），點了不會執行程式。"""
    def stock(stock_id, day=None):
        detail = stock_detail(card_of("2222"))
        detail["news"] = [{"title": "壞連結", "link": "javascript:alert(1)", "publisher": "X", "news_date": None},
                          {"title": "好連結", "link": "https://udn.com/1", "publisher": "UDN", "news_date": None}]
        return detail
    monkeypatch.setattr(client, "stock", stock)
    page = web.get("/?stock=2222").text
    assert "javascript:" not in page and 'href="https://udn.com/1"' in page and "壞連結" in page


def test_date_only_accepts_eight_digits(web):
    for text in ("abc", "2026-11-20", "2026/11/20", "1151120", "20261131"):
        resp = web.get("/", params={"date": text})
        assert resp.status_code == 400 and "請寫成 20261120" in resp.text, text


def test_unexpected_error_shows_error_page(monkeypatch):
    """沒預期到的錯誤（例如 API 少了欄位）：500、錯誤頁，不把程式的錯誤訊息給使用者看。"""
    def broken(day=None):
        raise KeyError("trade_date")
    monkeypatch.setattr(client, "cards", broken)
    resp = fastapi.testclient.TestClient(dashboard_app.app, raise_server_exceptions=False).get("/")
    assert resp.status_code == 500 and "網頁出錯了，請稍後再試。" in resp.text and "KeyError" not in resp.text


def test_no_api_docs_on_the_web_page(web):
    assert web.get("/docs").status_code == 404


def test_stats_page_and_bad_params(web):
    assert web.get("/", params={"view": "stats"}).status_code == 200
    assert web.get("/", params={"view": "stats", "part": "history"}).status_code == 200
    assert web.get("/", params={"view": "stats", "part": "x"}).status_code == 400
    # 以前的期間、每日／每週參數（舊連結）不管它，照樣是新制以來、每週
    assert web.get("/", params={"view": "stats", "part": "history", "history": "60", "period": "day"}).status_code == 200


def test_client_reads_the_missing_stock_detail(monkeypatch):
    """API 的 404 detail 是 {message, last_date}：ApiError 拿到訊息和那天（字串的 detail 照舊）。"""
    class Response:
        status_code = 404

        def __init__(self, detail):
            self.detail = detail

        def json(self):
            return {"detail": self.detail}

    monkeypatch.setattr(client.requests, "get", lambda *a, **k: Response({"message": "吉祥全 2491 …", "last_date": "2026-10-13"}))
    with pytest.raises(client.ApiError) as caught:
        client.get("/stocks/2491")
    assert (caught.value.message, caught.value.status_code, caught.value.last_date) == ("吉祥全 2491 …", 404, datetime.date(2026, 10, 13))
    monkeypatch.setattr(client.requests, "get", lambda *a, **k: Response("11/20 以前沒有資料"))
    with pytest.raises(client.ApiError) as caught:
        client.get("/cards")
    assert (caught.value.message, caught.value.last_date) == ("11/20 以前沒有資料", None)


def test_web_returns_429_after_too_many_requests(web, monkeypatch):
    """同一個訪客一分鐘超過上限回 429（雲端的流量限制，dashboard/rate_limit.py）。"""
    monkeypatch.setattr(dashboard_app, "limiter", rate_limit.Limiter(2))
    visitor = {"X-Forwarded-For": "9.9.9.9, 1.1.1.1"}   # 最後一個才是 Cloud Run 看到的訪客 IP
    assert [web.get("/", headers=visitor).status_code for _ in range(3)] == [200, 200, 429]
    blocked = web.get("/", headers=visitor)
    assert blocked.status_code == 429 and "請等一分鐘" in blocked.text and int(blocked.headers["Retry-After"]) >= 1
    assert web.get("/static/style.css", headers=visitor).status_code == 200            # 靜態檔不算
    assert web.get("/", headers={"X-Forwarded-For": "9.9.9.9, 2.2.2.2"}).status_code == 200   # 別的訪客不受影響
