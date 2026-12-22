"""網頁的流量限制：同一個 IP 每分鐘最多 WEB_RATE_LIMIT 個請求，超過回 429（0＝不限，本機預設）。

雲端網頁是唯一公開的入口（資料 API 不公開），有人狂刷時擋在這裡，API 和 Cloud SQL 就不會被拖垮。
計數放在記憶體：Cloud Run 最多開 3 個容器，各自算，所以實際上限最多是 3 倍，夠擋單一來源狂刷。
"""
import ipaddress
import time


def client_ip(forwarded_for: str | None, peer: str | None) -> str:
    """真正的訪客 IP。Cloud Run 會把訪客 IP 加在 X-Forwarded-For 的最後面；前面的是訪客自己可以亂填的，不能信。
    前提是 Cloud Run 前面沒有別的代理（Cloudflare 橘色雲朵、Load Balancer）：加了的話最後一個會變成代理的 IP，要改這裡。
    IPv6 一個家用網路就有一整段 /64 可以換著用，所以同一段算同一個訪客。
    本機沒經過 Cloud Run，沒有這個 header，用連線的 IP。

    >>> client_ip("1.2.3.4, 5.6.7.8", "169.254.1.1"), client_ip(None, "127.0.0.1"), client_ip(None, None)
    ('5.6.7.8', '127.0.0.1', '')
    >>> client_ip("2001:db8:1:2:aaaa::1", None) == client_ip("2001:db8:1:2:bbbb::9", None)
    True
    """
    ip = forwarded_for.split(",")[-1].strip() if forwarded_for else (peer or "")
    if ":" in ip:
        try:
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        except ValueError:   # 看不懂的位址：照原樣算
            return ip
    return ip


class Limiter:
    """固定一分鐘一個窗：換分鐘就整個清掉重算（記憶體只放這一分鐘出現過的 IP，不會越長越大）。"""

    def __init__(self, per_minute: int, clock=time.monotonic):
        self.per_minute = per_minute
        self.clock = clock
        self.window = -1
        self.counts: dict[str, int] = {}

    def allow(self, ip: str) -> bool:
        """這個 IP 這次可以進來嗎（會算進這一分鐘的次數）。per_minute 是 0 就一律放行。"""
        if self.per_minute <= 0:
            return True
        window = int(self.clock() // 60)
        if window != self.window:
            self.window, self.counts = window, {}
        self.counts[ip] = self.counts.get(ip, 0) + 1
        return self.counts[ip] <= self.per_minute

    def seconds_left(self) -> int:
        """離這一分鐘結束還有幾秒（給 Retry-After）。"""
        return max(1, 60 - int(self.clock() % 60))
