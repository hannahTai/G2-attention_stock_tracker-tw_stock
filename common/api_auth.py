"""雲端的資料 API 不公開（只有網頁和 VM 的服務帳戶能呼叫）：呼叫時要帶 Google 發的 ID token。

API_AUTH=1 才帶（gcp/deploy-run.sh 給網頁設、gcp/env-from-secrets.sh 給 VM1 設）；本機不設，什麼都不帶。
token 向機器的 metadata server 要（Cloud Run、VM 上都有），約 1 小時過期，快過期才重要一次。
google-auth 在用到時才 import：本機的容器不用裝它，網頁照樣跑。
"""
import functools
import threading

from common import config

_lock = threading.Lock()   # 網頁同時處理好幾個請求：同一時間只讓一個去換 token


class AuthError(Exception):
    """要不到 token（metadata server 連不上、帳戶沒權限）：呼叫端當成「API 連不上」處理。"""


@functools.cache
def _credentials(audience: str):
    """給 audience（API 的網址）用的 ID token；同一個網址共用一份，過期前一直用同一個 token。"""
    import google.auth.compute_engine
    import google.auth.transport.requests
    return google.auth.compute_engine.IDTokenCredentials(
        google.auth.transport.requests.Request(), target_audience=audience, use_metadata_identity_endpoint=True)


def headers() -> dict[str, str]:
    """呼叫 API 要加的 header：API_AUTH 沒開是空的；開了是 Authorization: Bearer <ID token>。要不到丟 AuthError。"""
    if not config.API_AUTH:
        return {}
    import google.auth.exceptions
    import google.auth.transport.requests
    try:
        credentials = _credentials(config.API_URL)
        with _lock:
            if not credentials.valid:   # 第一次、或快過期了（google-auth 會提早幾分鐘當成過期）
                credentials.refresh(google.auth.transport.requests.Request())
    except google.auth.exceptions.GoogleAuthError as exc:
        raise AuthError(f"要不到呼叫 API 的身分（{type(exc).__name__}）") from exc
    return {"Authorization": f"Bearer {credentials.token}"}
