"""雲端的保護：資料 API 不公開（common/api_auth.py 帶 ID token）、網頁的流量限制（dashboard/rate_limit.py）。"""
import google.auth.exceptions
import pytest

from common import api_auth
from dashboard import client, rate_limit
from scripts import check_health


class Response:
    """假的 requests 回應：200、帶固定的 JSON。"""
    status_code = 200

    def json(self):
        return {"dates": ["2026-11-20"], "status": "ok"}


class FakeCredentials:
    """假的 IDTokenCredentials：記錄換了幾次 token；fail 時換 token 就出錯（像 metadata server 連不上）。"""

    def __init__(self, fail=False):
        self.valid, self.token, self.refreshed, self.fail = False, None, 0, fail

    def refresh(self, request):
        if self.fail:
            raise google.auth.exceptions.TransportError("metadata server 連不上")
        self.refreshed += 1
        self.valid, self.token = True, f"token-{self.refreshed}"


@pytest.fixture
def credentials(monkeypatch):
    fake = FakeCredentials()
    monkeypatch.setattr(api_auth, "_credentials", lambda audience: fake)
    monkeypatch.setattr(api_auth.config, "API_AUTH", True)
    return fake


def test_no_token_when_api_auth_is_off(monkeypatch):
    monkeypatch.setattr(api_auth.config, "API_AUTH", False)
    monkeypatch.setattr(api_auth, "_credentials", lambda audience: pytest.fail("本機不該去要 token"))
    assert api_auth.headers() == {}


def test_token_is_reused_until_it_expires(credentials):
    assert api_auth.headers() == {"Authorization": "Bearer token-1"}
    assert api_auth.headers() == {"Authorization": "Bearer token-1"}   # 還沒過期：不重要
    credentials.valid = False                                          # 過期了
    assert api_auth.headers() == {"Authorization": "Bearer token-2"}


def test_web_sends_the_token_and_reports_auth_failure_as_api_down(credentials, monkeypatch):
    sent = {}

    def fake_get(url, params, headers, timeout):
        sent.update(headers)
        return Response()

    monkeypatch.setattr(client.requests, "get", fake_get)
    client.dates()
    assert sent == {"Authorization": "Bearer token-1"}

    monkeypatch.setattr(api_auth, "_credentials", lambda audience: FakeCredentials(fail=True))
    with pytest.raises(client.ApiError, match="連不上資料 API"):
        client.dates()


def test_health_check_reports_auth_failure(monkeypatch):
    monkeypatch.setattr(api_auth.config, "API_AUTH", True)
    monkeypatch.setattr(api_auth, "_credentials", lambda audience: FakeCredentials(fail=True))

    monkeypatch.setattr(check_health.requests, "get", lambda *a, **k: Response())
    assert check_health.site_problems() == [f"資料 API 沒回應（{check_health.API_URL}）：AuthError"]


def test_limiter_counts_per_ip_and_resets_every_minute():
    now = [0.0]
    limiter = rate_limit.Limiter(2, clock=lambda: now[0])
    assert [limiter.allow("a"), limiter.allow("a"), limiter.allow("a"), limiter.allow("b")] == [True, True, False, True]
    now[0] = 45.0
    assert limiter.seconds_left() == 15
    now[0] = 61.0                                 # 下一分鐘：重算，舊的 IP 也清掉
    assert limiter.allow("a") and limiter.counts == {"a": 1}


def test_limiter_zero_means_no_limit():
    limiter = rate_limit.Limiter(0)
    assert all(limiter.allow("a") for _ in range(1000)) and limiter.counts == {}
