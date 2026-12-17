"""dashboard/app.py：用 FastAPI 的 TestClient 真的打一次網頁，API 換成假資料（不用開 uvicorn）。

畫面的 HTML 細節在 test_dashboard_render.py 測；這裡只確認網址參數會走到對的頁面、不會出錯、CSS 拿得到。
"""
import fastapi.testclient
import pytest

from dashboard import app as dashboard_app
from dashboard import client
from tests.web_fixtures import CARDS, DAY, card_of, stats_response, stock_detail


@pytest.fixture(autouse=True)
def fake_api(monkeypatch):
    def stock(stock_id, day=None):
        card = card_of(stock_id)
        if card is None:
            raise client.ApiError(f"11/20 沒有 {stock_id} 的資料", 404)
        return stock_detail(card)

    monkeypatch.setattr(client, "dates", lambda: [DAY])
    monkeypatch.setattr(client, "cards", lambda day=None: {"trade_date": DAY, "cards": [dict(c) for c in CARDS]})
    monkeypatch.setattr(client, "stock", stock)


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
    assert 'class="tabs"' in web.get("/?tab=one").text and 'class="tabs"' in web.get("/?q=22").text   # 舊連結：有 tab、q 還是卡片牆
    assert 'id="home-data"' in web.get("/?view=home").text
    assert '<a class="back" href="?date=20261120">‹ 回首頁</a>' in web.get("/?stock=2222&date=20261120&from=home").text   # 從首頁點進來
    assert '<a class="back" href="?view=stats&amp;date=20261120">‹ 回未來幾日</a>' in web.get("/?stock=2222&date=20261120&from=stats").text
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


def test_embedded_stock_error_has_no_header_or_back_link(web):
    """下方面板（embed=1）裡的個股頁出錯：錯誤頁也不畫標題列、「回卡片牆」，免得在面板裡又開一層網頁。"""
    page = web.get("/?stock=9999&embed=1").text
    assert "11/20 沒有 9999 的資料" in page and 'class="topbar"' not in page and "回卡片牆" not in page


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


def test_stats_page_and_bad_params(web, monkeypatch):
    monkeypatch.setattr(client, "stats",
                        lambda day=None, period="week", history="30": {**stats_response(), "period": period, "history": history})
    assert web.get("/", params={"view": "stats"}).status_code == 200
    assert web.get("/", params={"view": "stats", "history": "all"}).status_code == 200
    assert web.get("/", params={"view": "stats", "part": "history"}).status_code == 200
    assert web.get("/", params={"view": "stats", "part": "x"}).status_code == 400
    bad = web.get("/", params={"view": "stats", "history": "90"})
    assert bad.status_code == 400 and "只能看近 30、60 個交易日" in bad.text
    assert web.get("/", params={"view": "stats", "period": "day"}).status_code == 200
    assert web.get("/", params={"view": "stats", "period": "month"}).status_code == 400
