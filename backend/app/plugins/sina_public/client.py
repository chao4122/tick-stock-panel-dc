"""HTTPS access for the public Sina quote and minute pages. Never execute JSONP."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from datetime import datetime

import httpx

from app.market_time import CN_TZ

FEED_ERRORS = (ValueError, TypeError, KeyError, IndexError, OverflowError, httpx.HTTPError)
HEADER = {"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"}
CODE = re.compile(r"([0-9]{6})\.(SH|SZ|BJ)")
QUOTE = re.compile(r'var hq_str_((?:sh|sz|bj)[0-9]{6})="([^"]*)";')


def wire(symbol):
    match = CODE.fullmatch(symbol)
    if not match:
        raise ValueError("不支持的证券代码")
    return match[2].lower() + match[1]


def number(value):
    out = float(value)
    if not math.isfinite(out) or out < 0:
        raise ValueError("行情数值异常")
    return out


def check_bar(open_, high, low, close):
    if not 0 < low <= min(open_, close) <= max(open_, close) <= high:
        raise ValueError("行情高低价异常")


def parse_quotes(text, wanted, *, index=False):
    """Sina quotes use shares, except Shanghai index snapshots which already use lots."""
    records = []
    seen = set()
    for match in QUOTE.finditer(text):
        key, payload = match.groups()
        if key not in wanted or key in seen:
            continue
        seen.add(key)
        if not payload:
            continue
        parts = payload.split(",")
        if len(parts) < 32:
            raise ValueError("新浪快照字段不完整")
        open_, prev, price, high, low = map(number, parts[1:6])
        volume, amount = map(number, parts[8:10])
        if not all((open_, prev, price, high, low, volume)):
            continue
        check_bar(open_, high, low, price)
        stamp = datetime.strptime(f"{parts[30]} {parts[31]}", "%Y-%m-%d %H:%M:%S")
        records.append(
            {
                "symbol": wanted[key],
                "name": parts[0],
                "last_price": price,
                "prev_close": prev,
                "open": open_,
                "high": high,
                "low": low,
                "volume": volume if index and key.startswith("sh") else volume / 100,
                "amount": amount,
                "change_amount": price - prev,
                "change_pct": (price - prev) / prev,
                "turnover_rate": None,
                "amplitude": None,
                "session": None,
                "timestamp": int(stamp.replace(tzinfo=CN_TZ).timestamp() * 1000),
            }
        )
    if seen != set(wanted):
        raise ValueError("新浪快照格式异常或响应被截断")
    return records


def parse_minutes(text, key):
    # Restrict both the callback name and payload. HTML, redirects and error pages fail closed.
    prefix = f"var _{key}_1_=("
    _, marker, payload = text.strip().partition(prefix)
    if not marker or not payload.endswith(");"):
        raise ValueError("新浪分钟响应格式异常")
    bars = json.loads(payload[:-2])
    if not isinstance(bars, list):
        raise ValueError("新浪分钟数据不可用")
    rows = {}
    for bar in bars:
        stamp = datetime.strptime(bar["day"], "%Y-%m-%d %H:%M:%S")
        values = tuple(number(bar[f]) for f in ("open", "high", "low", "close"))
        check_bar(*values)
        amount = None if bar.get("amount") in (None, "") else number(bar["amount"])
        row = (*values, number(bar["volume"]) / 100, amount)
        if rows.setdefault(stamp, row) != row:
            raise ValueError("同一分钟存在冲突数据")
    return sorted(rows.items())


class PublicClient:
    def __init__(self, http=None):
        self.http = http or httpx.Client(headers=HEADER, timeout=7.0)
        self._lock = threading.Lock()
        self._next = 0.0

    def close(self):
        self.http.close()

    def _get(self, url, **options):
        with self._lock:
            time.sleep(max(0, self._next - time.monotonic()))
            self._next = time.monotonic() + 0.45
        response = self.http.get(url, **options)
        response.raise_for_status()
        return response

    def quotes(self, symbols, *, index=False):
        unique = list(dict.fromkeys(symbols))
        if len(unique) > 10000:
            raise ValueError("单轮行情数量超限")
        result = []
        for i in range(0, len(unique), 400):
            mapping = {wire(s): s for s in unique[i : i + 400]}
            response = self._get("https://hq.sinajs.cn/list=" + ",".join(mapping))
            text = response.content.decode("gb18030")
            result.extend(parse_quotes(text, mapping, index=index))
        return result

    def minutes(self, symbol, count):
        key = wire(symbol)
        url = (
            f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_{key}_1_=/"
            f"CN_MarketDataService.getKLineData?symbol={key}&scale=1&ma=no&datalen={count}"
        )
        return parse_minutes(self._get(url).text, key)
