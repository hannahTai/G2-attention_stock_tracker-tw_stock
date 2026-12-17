"""統計頁、個股頁的圖：只算座標（SVG 的 viewBox 單位），不碰 HTML；畫法在 templates/_charts.html。不碰網路，可以單獨測試。

  line_chart()    折線圖：每日家數、第 13 款（每天一個點，可以好幾條線）
  column_chart()  直條圖：新增處置（每天或每週一根，一條平均線）
  price_chart()   個股頁的走勢：近 30 個交易日收盤價一條線，被列注意的日子打點，處置期間畫底色

圖不靠 JavaScript：數字直接標在圖上（線的尾端、平均線）；點一下（或滑鼠移上去）顯示那天的說明卡片（tip，CSS 做的）。
顏色用 kind（accent、amber、seal…），範本把它換成 style.css 的顏色變數。
"""
import dataclasses
import datetime
import math

WIDTH = 1000                     # viewBox 寬；實際顯示的寬度由 CSS 決定（撐滿框）
PAD_LEFT, PAD_RIGHT = 34, 120    # 左邊放 y 軸數字、右邊放線尾端的名稱和數字（名稱最長約 4 個字＋數字）
PAD_TOP, PAD_BOTTOM = 18, 30     # 上面留給說明卡片、下面放月份
END_LABEL_GAP = 15               # 線尾端的標籤至少隔這麼多，不重疊
TIP_WIDTH = 150                  # 點一下顯示的說明卡片：寬、第一行（日期）和每一行的高度
TIP_LINE = 20
TIP_GAP = 10                     # 卡片和那天的直線隔多遠


def nice_max(value: float, step: int) -> int:
    """y 軸最上面：最大值往上取到 step 的倍數；全是 0 時也留一格。

    >>> nice_max(54, 10), nice_max(11, 5), nice_max(0, 10)
    (60, 15, 10)
    """
    return max(step, -(-int(value) // step) * step)


@dataclasses.dataclass
class Axis:
    """x、y 換算：x 是第幾個點，y 是數值。"""
    count: int
    y_max: int
    height: int
    width: int = WIDTH

    def x(self, i: float) -> float:
        span = self.width - PAD_LEFT - PAD_RIGHT
        return PAD_LEFT + (span * i / (self.count - 1) if self.count > 1 else span / 2)

    def y(self, value: float) -> float:
        return PAD_TOP + (1 - value / self.y_max) * (self.height - PAD_TOP - PAD_BOTTOM)

    @property
    def bottom(self) -> float:
        return self.height - PAD_BOTTOM


def y_ticks(axis: Axis, step: int) -> list[dict]:
    """y 軸的格線：每 step 一條。

    >>> [t["label"] for t in y_ticks(Axis(10, 20, 200), 10)]
    [0, 10, 20]
    """
    return [{"label": v, "y": round(axis.y(v), 1)} for v in range(0, axis.y_max + 1, step)]


def date_ticks(days: list[datetime.date], x, count: int = 7, label=None) -> list[dict]:
    """x 軸：平均標大約 count 個日期（月/日），第一天、最後一天一定標；x 是「第幾個 → x 座標」的函式。
    anchor：第一個靠左對齊、最後一個靠右對齊，字才不會超出圖；其他置中。最後一個和前一個太近就拿掉前一個。
    label：日子 → 標籤的字（不給就寫月/日）。

    >>> days = [datetime.date(2026, 10, 14) + datetime.timedelta(days=i) for i in range(30)]
    >>> [t["label"] for t in date_ticks(days, lambda i: i * 10)]
    ['10/14', '10/19', '10/24', '10/29', '11/03', '11/08', '11/12']
    >>> [t["anchor"] for t in date_ticks(days[:2], lambda i: i)]
    ['start', 'end']
    """
    if not days:
        return []
    step = max(1, -(-(len(days) - 1) // (count - 1)))   # 無條件進位，標的數量不超過 count
    picks = list(range(0, len(days), step))
    last = len(days) - 1
    if picks[-1] != last:
        if last - picks[-1] < step / 2 and len(picks) > 1:
            picks.pop()   # 最後一個標籤太近，讓給最後一天
        picks.append(last)
    label = label or (lambda d: f"{d:%m/%d}")   # 標籤怎麼寫：預設月/日；每週的直條圖寫「週一～週五」
    return [{"label": label(days[i]), "x": round(x(i), 1),
             "anchor": "start" if i == 0 else "end" if i == last else "middle"} for i in picks]


def spread_labels(ys: list[float], gap: float, bottom: float, top: float = PAD_TOP) -> list[float]:
    """線尾端的標籤：照 y 排好，太近的往下推，至少隔 gap；最下面的超過 bottom 就整組往上移，但不高過 top（照原本的順序回傳）。

    >>> spread_labels([100, 104, 50], 15, 250)
    [100, 115, 50]
    >>> spread_labels([249, 250], 15, 250)   # 都在 0 附近：往上移，不超出圖
    [235, 250]
    >>> spread_labels([30, 30, 30], 15, 40, top=18)   # 往上移到超過 top 的停在 top
    [18, 25, 40]
    """
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    result = list(ys)
    for prev, cur in zip(order, order[1:], strict=False):
        result[cur] = max(result[cur], result[prev] + gap)
    overflow = max(0, max(result, default=0) - bottom)
    return [max(top, y - overflow) for y in result]


def tip(center: float, top: float, title: str, rows: list[dict], width: int = WIDTH, card_width: int = TIP_WIDTH) -> dict:
    """點一下（或滑鼠移上去）顯示的說明卡片：放在那天直線的右邊，太靠右就放左邊。rows：[{label, value, kind}]。

    >>> card = tip(900, 18, "11/26", [{"label": "注意股", "value": 19, "kind": "accent"}])
    >>> card["x"] < 900, card["height"], card["rows"][0]["y"]
    (True, 52, 66)
    """
    x, side = center + TIP_GAP, "right"
    if x + card_width > width - 4:
        x, side = center - TIP_GAP - card_width, "left"
    y = top + 4
    return {"x": round(x, 1), "y": round(y, 1), "width": card_width, "height": 12 + TIP_LINE * (len(rows) + 1), "side": side,
            "title": title, "title_y": round(y + 24, 1),
            "rows": [dict(r, y=round(y + 24 + TIP_LINE * (i + 1), 1)) for i, r in enumerate(rows)]}


def line_chart(days: list[datetime.date], series: list[dict], height: int = 280, step: int = 10,
               width: int = WIDTH) -> dict:
    """折線圖。series：[{name, kind, values}]，values 和 days 一樣長。
    width：viewBox 寬；並排的小圖用窄一點的（例如 560），畫出來的字才不會縮得太小。

    回傳範本要的東西：viewBox 寬高、y 格線、月份、每條線的 points、尾端標籤、
    每天一條看不見的直條（hits）：點一下或滑鼠移上去，畫那天的直線、每條線上的點，和說明卡片（tip）。

    >>> chart = line_chart([datetime.date(2026, 11, 25), datetime.date(2026, 11, 26)],
    ...                    [{"name": "注意股", "kind": "accent", "values": [14, 19]}])
    >>> chart["lines"][0]["end"]["text"], chart["hits"][1]["label"], chart["hits"][1]["tip"]["rows"][0]["value"]
    ('19', '11/26：注意股 19 檔', 19)
    """
    axis = Axis(len(days), nice_max(max((max(s["values"], default=0) for s in series), default=0), step), height, width)
    lines = []
    for s in series:
        points = " ".join(f"{axis.x(i):.1f},{axis.y(v):.1f}" for i, v in enumerate(s["values"]))
        last = s["values"][-1] if s["values"] else 0
        lines.append({"name": s["name"], "kind": s["kind"], "points": points,
                      "end": {"x": round(axis.x(len(days) - 1), 1), "y": round(axis.y(last), 1), "text": str(last)}})
    for line, label_y in zip(lines, spread_labels([line["end"]["y"] for line in lines], END_LABEL_GAP, axis.bottom), strict=True):
        line["end"]["label_y"] = round(label_y, 1)
    step_x = axis.x(1) - axis.x(0) if len(days) > 1 else width - PAD_LEFT - PAD_RIGHT
    hits = [{"x": round(axis.x(i) - step_x / 2, 1), "width": round(step_x, 1), "center": round(axis.x(i), 1),
             "label": f"{d:%m/%d}：" + "、".join(f"{s['name']} {s['values'][i]} 檔" for s in series),
             "points": [{"y": round(axis.y(s["values"][i]), 1), "kind": s["kind"]} for s in series],
             "tip": tip(axis.x(i), PAD_TOP, day_title(d),
                        [{"label": s["name"], "value": s["values"][i], "kind": s["kind"]} for s in series], width)}
            for i, d in enumerate(days)]
    return {
        "width": width, "height": height, "top": PAD_TOP, "bottom": axis.bottom,
        "left": PAD_LEFT, "right": width - PAD_RIGHT, "y_ticks": y_ticks(axis, step),
        "x_ticks": date_ticks(days, axis.x, 7 if width >= WIDTH else 4), "lines": lines, "hits": hits,
    }


WEEK_LABEL_GAP = 100   # 每週直條圖的日期標籤（「12/07～12/11」）至少隔這麼寬（圖的座標），才不會疊在一起


def column_chart(weeks: list[datetime.date], counts: list[int], height: int = 200, step: int = 10,
                 complete: int | None = None, period: str = "week", first: int = 0) -> dict:
    """直條圖，一條平均線標「平均 N」。period＝week：一週一根（weeks 是每週的星期一）；
    day：一天一根（weeks 是交易日）。橫軸平均標幾個日期（每週標那週的週一～週五）。
    只有第 first～complete 根是完整的：前面的（期間從週中開始，第一週不滿一週）、
    後面的（這週還沒過完、已公布還沒開始的）照樣畫（淡色），但不算進平均。

    >>> column_chart([datetime.date(2026, 12, 7)], [4])["x_ticks"][0]["label"]
    '12/07～12/11'
    >>> weeks = [datetime.date(2026, 8, 10) + datetime.timedelta(weeks=i) for i in range(18)]
    >>> xs = [t["x"] for t in column_chart(weeks, [1] * 18)["x_ticks"]]
    >>> min(b - a for a, b in zip(xs, xs[1:])) >= WEEK_LABEL_GAP
    True

    >>> chart = column_chart([datetime.date(2026, 8, 10), datetime.date(2026, 8, 17)], [6, 1], complete=1)
    >>> [b["partial"] for b in chart["bars"]], chart["average"]["text"], chart["bars"][1]["tip"]["title"]
    ([False, True], '平均 6.0', '08/17～08/21（未滿一週）')
    >>> column_chart([datetime.date(2026, 11, 27)], [1], period="day")["bars"][0]["label"]
    '11/27：新增處置 1 次'
    >>> chart = column_chart([datetime.date(2026, 10, 12), datetime.date(2026, 10, 19)], [1, 4], first=1)
    >>> [b["partial"] for b in chart["bars"]], chart["average"]["text"]
    ([True, False], '平均 4.0')
    """
    week = period == "week"

    def when(w: datetime.date) -> str:
        return f"{w:%m/%d}～{w + datetime.timedelta(days=4):%m/%d}" if week else day_title(w)

    axis = Axis(len(weeks), nice_max(max(counts, default=0), step), height)
    slot = (WIDTH - PAD_LEFT - PAD_RIGHT) / max(len(weeks), 1)
    full = len(weeks) if complete is None else complete
    partial = [i < first or i >= full for i in range(len(weeks))]
    bars = [{"x": round(PAD_LEFT + i * slot + 2, 1), "y": round(axis.y(c), 1), "width": round(slot - 4, 1),
             "height": round(axis.y(0) - axis.y(c), 1), "partial": partial[i],
             "slot_x": round(PAD_LEFT + i * slot, 1), "slot_width": round(slot, 1),
             "label": f"{w:%m/%d}{'那週' if week else ''}：新增處置 {c} 次" + ("（未滿一週，不計入平均）" if week and partial[i] else ""),
             "tip": tip(PAD_LEFT + (i + 0.5) * slot, PAD_TOP,
                        when(w) + (("（未滿一週）" if week else "（尚未開始）") if partial[i] else ""),
                        [{"label": "新增處置", "value": c, "kind": "seal"}])}
            for i, (w, c) in enumerate(zip(weeks, counts, strict=True))]
    part = counts[first:full]
    avg = sum(part) / len(part) if part else None
    average = ({"x1": round(PAD_LEFT + first * slot, 1), "x2": round(PAD_LEFT + full * slot, 1), "y": round(axis.y(avg), 1),
                "value": avg, "text": f"平均 {avg:.1f}"} if avg is not None else None)
    # 標在直條中間；每週標那週的週一～週五（「12/07～12/11」），一看就知道一根是一週
    x_ticks = date_ticks(weeks, lambda i: PAD_LEFT + (i + 0.5) * slot, label=when if week else None)
    if week:   # 「12/07～12/11」比較長：置中在直條下面；和右邊那個靠太近（字會疊在一起）的拿掉，最後一週（這週）一定留
        kept = [x_ticks[-1]] if x_ticks else []
        for t in reversed(x_ticks[:-1]):
            if kept[-1]["x"] - t["x"] >= WEEK_LABEL_GAP:
                kept.append(t)
        x_ticks = [{**t, "anchor": "middle"} for t in reversed(kept)]
    return {
        "width": WIDTH, "height": height, "top": PAD_TOP, "bottom": axis.bottom,
        "left": PAD_LEFT, "right": WIDTH - PAD_RIGHT, "y_ticks": y_ticks(axis, step), "x_ticks": x_ticks,
        "bars": bars, "average": average,
    }


def pct_text(pct: float, decimals: int = 2, signs: str = "▲▼") -> str:
    """漲跌幅 → 「▲3.50%」「▼1.23%」「0.00%」：和個股卡片、卡片牆的寫法一樣（台股習慣漲▲跌▼、預設兩位小數）。
    signs＝"+−"：寫正負號（統計頁名詞與算法裡的範圍，例如「−5.0%～+12.0%」）。

    >>> pct_text(3.5), pct_text(-1.234), pct_text(0), pct_text(6.84, 1), pct_text(-1.6, 1, "+−")
    ('▲3.50%', '▼1.23%', '0.00%', '▲6.8%', '−1.6%')
    """
    return (signs[0] if pct > 0 else signs[1] if pct < 0 else "") + f"{abs(pct):.{decimals}f}%"


WEEKDAYS = "一二三四五六日"


def day_title(day: datetime.date) -> str:
    """說明卡片、圖上的日期：「11/20（週五）」。

    >>> day_title(datetime.date(2026, 11, 20))
    '11/20（週五）'
    """
    return f"{day:%m/%d}（週{WEEKDAYS[day.weekday()]}）"


def tone(value: float | None) -> str:
    """漲跌的顏色 class：漲 up（紅）、跌 down（綠）、0 或沒有為空字串。

    >>> tone(1.2), tone(-0.1), tone(0), tone(None)
    ('up', 'down', '', '')
    """
    return "up" if value and value > 0 else "down" if value and value < 0 else ""


def short_price(value: float) -> str:
    """圖上的價錢：最多兩位小數，尾巴的 0 不寫（778.00 → 778、37.50 → 37.5），字少一點才不會擠。

    >>> short_price(778.0), short_price(37.5), short_price(37.05)
    ('778', '37.5', '37.05')
    """
    return f"{value:.2f}".rstrip("0").rstrip(".")


PRICE_TIP_WIDTH = 190   # 走勢圖的說明卡片寬一點：漲跌（▲6.5（+1.5%））、被列的款比統計頁的數字長


def price_range(low: float, high: float, ticks: int = 4) -> tuple[float, float, float]:
    """走勢圖的 y 軸：上下界取到「好看的間隔」（1、2、2.5、5 乘 10 的次方）的倍數，大約 ticks 格。
    收盤價不從 0 開始畫（股價差幾 % 才看得出起伏）；一整段都同一個價也留一格。

    >>> price_range(31.2, 38.9), price_range(98.6, 98.6), price_range(1520, 1785)
    ((30, 40, 2), (98.6, 98.65, 0.05), (1500, 1800, 100))
    """
    span = high - low or max(abs(high) * 0.002, 0.01)
    raw = span / ticks
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw - 1e-12)
    lo, hi = math.floor(low / step + 1e-9) * step, math.ceil(high / step - 1e-9) * step
    if hi <= lo:
        hi = lo + step
    return round(lo, 6), round(hi, 6), step


def price_label(value: float, step: float) -> str:
    """y 軸、說明卡片的價錢：間隔是整數就不寫小數，0.5 寫一位、0.25 寫兩位；破千加逗號。

    >>> price_label(1500, 100), price_label(32.5, 2.5), price_label(98.75, 0.25)
    ('1,500', '32.5', '98.75')
    """
    decimals = 0 if step >= 1 and float(step).is_integer() else (1 if round(step * 10, 6).is_integer() else 2)
    return f"{value:,.{decimals}f}"


def price_chart(days: list[datetime.date], closes: dict[datetime.date, dict], listed: dict[datetime.date, str],
                punish_periods: list[tuple[datetime.date, datetime.date]], height: int = 240) -> dict | None:
    """個股頁的走勢圖：days 是近 30、60 或 90 個交易日；closes[日子] = {close, change}（沒成交的日子沒有，線在那裡斷開）；
    listed[日子] = 那天被列的款（例如 "1,2"），在線上打藍點；處置期間畫淡紅底色。一天都沒有收盤價時回傳 None（不畫）。
    每天一塊看不見的直條（hits），點一下或滑鼠移上去顯示那天的收盤、漲跌、被列哪幾款（和統計頁的圖同一套說明卡片）。

    >>> d = [datetime.date(2026, 12, 1), datetime.date(2026, 12, 2), datetime.date(2026, 12, 3)]
    >>> chart = price_chart(d, {d[0]: {"close": 30, "change": 0}, d[2]: {"close": 33, "change": 3}}, {d[2]: "1"},
    ...                     [(d[1], d[2])])
    >>> len(chart["segments"]), [p["day"] for p in chart["dots"]], [lv["text"] for lv in chart["levels"]], len(chart["bands"])
    (2, ['12/03'], ['2日高 33', '2日低 30', '今日收盤 33'], 1)
    >>> chart["hits"][2]["tip"]["rows"][1]["value"], chart["hits"][1]["tip"]["rows"][0]["value"]
    ('▲10.00%', '沒有成交')
    >>> price_chart(d, {d[0]: {"close": 30, "change": 0}}, {}, [])["levels"][2]["text"]   # 最後一天沒成交
    '12/01 收盤 30'
    >>> price_chart(d, {}, {}, []) is None
    True
    """
    values = [closes[d]["close"] for d in days if d in closes]
    if not values:
        return None
    # 上下各多留一點（最高最低的 8%）：最低、最高不會貼在圖的上下緣
    pad = (max(values) - min(values)) * 0.08 or max(values) * 0.01
    lo, hi, step = price_range(max(0.0, min(values) - pad), max(values) + pad)
    left = 14 + 7.5 * max(len(price_label(v, step)) for v in (lo, hi))   # y 軸的數字多長，左邊就留多寬
    right = WIDTH - 118   # 右邊寫虛線的價錢（「30日高 1,234.5」）
    count = len(days)
    top, bottom = PAD_TOP, height - PAD_BOTTOM

    def x(i: float) -> float:
        return left + ((right - left) * i / (count - 1) if count > 1 else (right - left) / 2)

    def y(v: float) -> float:
        return top + (1 - (v - lo) / (hi - lo)) * (bottom - top)

    slot = x(1) - x(0) if count > 1 else right - left
    # 線：連續有收盤價的日子連成一段，沒成交的日子斷開
    segments, current = [], []
    for i, d in enumerate(days):
        if d in closes:
            current.append(f"{x(i):.1f},{y(closes[d]['close']):.1f}")
        elif current:
            segments.append(" ".join(current))
            current = []
    if current:
        segments.append(" ".join(current))
    bands = []
    for start, end in punish_periods:
        inside = [i for i, d in enumerate(days) if start <= d <= end]
        if inside:
            x1, x2 = max(left, x(inside[0]) - slot / 2), min(right, x(inside[-1]) + slot / 2)
            bands.append({"x": round(x1, 1), "width": round(x2 - x1, 1)})

    def punished(d: datetime.date) -> bool:
        return any(start <= d <= end for start, end in punish_periods)

    def change_text(row: dict) -> str:
        change = row.get("change")
        before = row["close"] - change if change is not None else 0
        return pct_text(change / before * 100) if before else "—"

    hits = []
    for i, d in enumerate(days):
        row = closes.get(d)
        # kind plain：說明卡片那一行不畫色點（收盤、漲跌不是哪一條線）；tone：漲紅跌綠
        change = row.get("change") if row else None
        rows = ([{"label": "收盤", "value": short_price(row["close"]), "kind": "plain"},
                 {"label": "漲跌", "value": change_text(row), "kind": "plain",
                  "tone": tone(change)}] if row else
                [{"label": "收盤", "value": "沒有成交", "kind": "plain"}])
        if d in listed:
            rows.append({"label": "被列注意", "value": f"第{listed[d].replace(',', '、')}款", "kind": "accent"})
        if punished(d):
            rows.append({"label": "處置期間", "value": "", "kind": "seal"})
        hits.append({"x": round(x(i) - slot / 2, 1), "width": round(slot, 1), "center": round(x(i), 1),
                     "label": f"{d:%m/%d}：" + "、".join(f"{r['label']} {r['value']}".strip() for r in rows),
                     "points": [{"y": round(y(row["close"]), 1), "kind": "ink"}] if row else [],
                     "tip": tip(x(i), top, day_title(d), rows, card_width=PRICE_TIP_WIDTH)})
    traded = [d for d in days if d in closes]
    last_day = traded[-1]
    last = closes[last_day]["close"]
    # 橫向虛線：30 日高、30 日低（這段期間最高、最低的收盤，不是盤中的高低；同一種虛線）、今日收盤（點線），
    # 右邊寫「30日高 xxx」（股票網站常見的「52 週高／低」寫法）；標籤太近的往下推開（spread_labels），不疊在一起
    # 最後一天（選的那天，整頁的「今天」）有成交寫「今日收盤」；那天沒成交，寫最後一次成交是哪天
    last_name = "今日收盤" if last_day == days[-1] else f"{last_day:%m/%d} 收盤"
    seen = len(values)   # 有成交的天數：沒成交的日子沒有價錢，「30日高」只在 30 天都有成交時才這樣寫
    levels = [{"kind": "high", "text": f"{seen}日高 {short_price(max(values))}", "y": y(max(values))},
              {"kind": "low", "text": f"{seen}日低 {short_price(min(values))}", "y": y(min(values))},
              {"kind": "last", "text": f"{last_name} {short_price(last)}", "y": y(last)}]
    for level, label_y in zip(levels, spread_labels([lv["y"] for lv in levels], 15, bottom + 6, top - 6), strict=True):
        level["y"], level["label_y"] = round(level["y"], 1), round(label_y + 4, 1)
    ticks = []
    v = lo
    while v <= hi + 1e-9:
        ticks.append({"label": price_label(v, step), "y": round(y(v), 1)})
        v += step
    return {
        "width": WIDTH, "height": height, "top": top, "bottom": bottom, "left": round(left, 1), "right": right,
        "y_ticks": ticks, "x_ticks": date_ticks(days, x), "segments": segments, "bands": bands,
        "dots": [{"x": round(x(i), 1), "y": round(y(closes[d]["close"]), 1), "day": f"{d:%m/%d}"}
                 for i, d in enumerate(days) if d in listed and d in closes],
        "hits": hits, "levels": levels,
    }
