"""Adapters for the desktop repository and a bounded, symbol-only cloud feed."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from app.market_time import CN_TZ
from app.services.trading_day import announced_weekday_closures, cached_verdict

from .engine import Bar, Market, Quote, positive, session

SYMBOL = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)\Z")
FUYAO_KEY_MISSING = "未配置扶摇行情密钥"


def previous_day(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= 5 or day in announced_weekday_closures():
        day -= timedelta(days=1)
    return day


def _done(day: date, stamp) -> bool:
    if not positive(stamp):
        return False
    dt = datetime.fromtimestamp(stamp / 1000, CN_TZ)
    return dt.date() == day and dt.time() >= time(15)


def _issue(text):
    return Market([], "offline", issue=text)


class LocalFeed:
    def __init__(self, repo):
        self.repo = repo
        self.cache = {}

    def close(self):
        self.cache.clear()

    def read(self, symbols, now):
        today = now.date()
        phase = session(now)
        if today in announced_weekday_closures() or cached_verdict(now) is False:
            phase = "rest"
        if phase == "pending":
            phase = "close"
        latest, _ = self.repo.get_enriched_latest(symbols=symbols, refresh=False)
        rows = {r["symbol"]: r for r in latest.to_dicts()} if latest is not None else {}
        result = {}
        self.cache = {k: v for k, v in self.cache.items() if k in symbols}
        for symbol in symbols:
            if self.repo.resolve_asset_type(symbol) != "stock":
                result[symbol] = _issue("仅支持 A 股股票")
                continue
            try:
                result[symbol] = self._one(symbol, now, phase, rows.get(symbol, {}))
            except Exception:  # noqa: BLE001 -- one unreadable symbol cannot hide other holdings
                result[symbol] = _issue("日线未就绪，请检查数据同步")
        return result

    def _one(self, symbol, now, phase, row):
        today = now.date()
        end = today if phase == "close" else previous_day(today)
        cached = self.cache.get(symbol)
        if not cached or cached[0] != end or now.timestamp() - cached[1] >= 180:
            frame = self.repo.get_daily(
                symbol,
                today - timedelta(days=360),
                end,
                columns=["date", "high", "low", "close", "raw_close", "volume", "quote_ts"],
                refresh_latest=False,
            )
            if frame.is_empty():
                return _issue("请先同步持仓所在交易日的日线")
            records = frame.sort("date").to_dicts()
            last = records[-1]
            if last["date"] != end or (last.get("quote_ts") and not _done(end, last["quote_ts"])):
                return _issue("缺少最近交易日的完整收盘数据")
            if phase == "close" and not last.get("quote_ts") and now.time() < time(15, 15):
                return Market([], "pending")
            bars = [
                Bar(
                    r["date"],
                    r["high"],
                    r["low"],
                    r["close"],
                    positive(r.get("raw_close")) and abs(r["raw_close"] - r["close"]) <= 0.005,
                )
                for r in records
                if positive(r.get("volume"))
            ]
            if not bars or bars[-1].day != end:
                return _issue("可能停牌或行情缺失，请核验")
            self.cache[symbol] = end, now.timestamp(), bars
        bars = self.cache[symbol][2]
        quote = None
        if phase in ("live", "break"):
            if row.get("date") != today or not positive(row.get("volume")):
                return _issue("未收到今日有效成交，请核对行情权限及订阅")
            quote = Quote(row.get("raw_close"), row.get("quote_ts"), row.get("prev_close"))
        return Market(bars, phase, quote)


def _midnight(day):
    return int(datetime.combine(day, time.min, CN_TZ).timestamp() * 1000)


def _date(ms):
    return datetime.fromtimestamp(int(ms) / 1000, CN_TZ).date()


class TargetedFeed:
    """Single polling thread. Never invoke full-market snapshots, dumps or fallback providers."""

    def __init__(self, key: str, client=None):
        self.client = client
        if key and not client:
            from app.plugins.fuyao.client import FuyaoClient

            self.client = FuyaoClient(api_key=key, timeout=8)
        self.calendar_key = None
        self.days = set()
        self.cache = {}

    def close(self):
        if self.client:
            self.client.close()

    def _history(self, symbol, end, today):
        item = self.cache.get(symbol)
        if item and item[0] == end:
            return item[1]
        rows = self.client.historical_kline(
            symbol,
            _midnight(today - timedelta(days=360)),
            _midnight(end),
            adjust="none",
            checked=True,
        )
        bars = []
        for r in sorted(rows, key=lambda r: int(r["date_ms"])):
            day = _date(r["date_ms"])
            if day > end or float(r.get("volume") or 0) <= 0:
                continue
            if r.get("thscode", symbol) != symbol:
                raise ValueError("unexpected symbol")
            prev = float(r.get("prev_price") or r.get("prev_close_price") or 0)
            comparable = not bars or not prev or abs(prev - bars[-1].close) <= 0.011
            bars.append(
                Bar(
                    day,
                    float(r["high_price"]),
                    float(r["low_price"]),
                    float(r["close_price"]),
                    comparable,
                )
            )
        if not bars or bars[-1].day != end:
            raise ValueError("incomplete history")
        self.cache[symbol] = end, bars
        return bars

    def read(self, symbols, now):
        if not self.client:
            return {s: _issue(FUYAO_KEY_MISSING) for s in symbols}
        if not symbols:
            return {}
        if len(symbols) > 5 or not all(SYMBOL.fullmatch(s) for s in symbols):
            return {s: _issue("轻量版限 5 只有效股票") for s in symbols}
        today = now.date()
        if self.calendar_key not in (today, (today, now.hour)):
            # A pre-open response can temporarily omit today. Recheck hourly on an unknown weekday.
            days = {_date(r["date_ms"]) for r in self.client.trading_days()}
            if not days or max(days) < previous_day(today) or max(days) > today:
                raise ValueError("incomplete calendar")
            self.days = days
            self.calendar_key = today if today in days else (today, now.hour)
        prev = max(day for day in self.days if day < today)
        phase = session(now) if today in self.days else "rest"
        if phase == "pending":
            if now.time() < time(15, 15):
                return {s: Market([], "pending") for s in symbols}
            phase = "close"
        end = today if phase == "close" else prev
        self.cache = {s: v for s, v in self.cache.items() if s in symbols}
        result = {}
        histories = {}
        for symbol in symbols:
            try:
                histories[symbol] = self._history(symbol, end, today)
            except Exception:  # noqa: BLE001 -- isolate upstream failures per symbol
                result[symbol] = _issue("日线不完整或不可用，等待下一轮核验")
        quotes = {}
        if phase in ("live", "break") and histories:
            # Keep the provider's timestamp. price_snapshot_batch discards the envelope.
            payload = self.client._get(
                "/api/a-share/prices/snapshot", {"thscodes": ",".join(histories)}
            )
            for r in payload.get("item", []):
                symbol = r.get("thscode")
                if symbol not in histories or float(r.get("volume") or 0) <= 0:
                    continue
                stamp = int(r.get("timestamp") or payload.get("timestamp") or 0)
                quotes[symbol] = Quote(
                    float(r.get("last_price") or 0),
                    stamp,
                    float(r.get("prev_price") or r.get("prev_close_price") or 0),
                    str(r.get("name") or "")[:20],
                )
        for symbol, bars in histories.items():
            result[symbol] = Market(bars, phase, quotes.get(symbol))
        return result
