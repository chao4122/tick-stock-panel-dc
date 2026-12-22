"""Opt-in, holdings-only public quotes and history for the small cloud image."""

from datetime import time

from app.market_time import CN_TZ
from app.plugins.sina_public.client import FEED_ERRORS, PublicClient
from app.plugins.tencent_history import daily_history
from app.services.trading_day import announced_weekday_closures

from .engine import Bar, Market, Quote, session
from .feeds import SYMBOL, _done, _issue, previous_day


class PublicFeed:
    def __init__(self, client=None, history=daily_history):
        self.client = client or PublicClient()
        self.history = history
        self.cache = {}
        self.retry_at = {}
        self.confirmed = {}

    def close(self):
        self.client.close()

    def _history(self, symbol, end, now):
        key = (symbol, end)
        if key in self.cache:
            return self.cache[key]
        if now.timestamp() < self.retry_at.get(key, 0):
            return []
        self.retry_at[key] = now.timestamp() + 300
        bars = []
        for day, high, low, close, comparable in self.history(self.client.http, symbol):
            if day > end:
                break
            if not comparable:
                # Do not carry an ex-dividend gap into the ATR of a later position.
                bars.clear()
            bars.append(Bar(day, high, low, close, comparable))
        if not bars or bars[-1].day != end:
            return []
        self.cache[key] = bars
        return bars

    def _pending(self, symbol, end, now, issue=""):
        try:
            bars = self._history(symbol, end, now)
        except FEED_ERRORS:
            bars = []
        return Market(bars, "pending", issue=issue)

    def read(self, symbols, now):
        if not symbols:
            return {}
        if len(symbols) > 5 or not all(SYMBOL.fullmatch(s) for s in symbols):
            return {s: _issue("轻量版限 5 只有效股票") for s in symbols}
        now = now.astimezone(CN_TZ)
        today = now.date()
        phase = session(now)
        if today.weekday() >= 5 or today in announced_weekday_closures():
            phase = "rest"
        if phase == "pending" and now.time() >= time(15, 15):
            phase = "close"
        prior_day = previous_day(today)
        end = today if phase == "close" else prior_day
        keys = {(s, day) for s in symbols for day in (end, prior_day)}
        self.cache = {k: v for k, v in self.cache.items() if k in keys}
        self.retry_at = {k: v for k, v in self.retry_at.items() if k in keys}
        self.confirmed = {k: v for k, v in self.confirmed.items() if k in keys}
        if phase == "pending":
            return {s: self._pending(s, prior_day, now) for s in symbols}
        result = {}
        for s in symbols:
            if phase == "close" and (s, end) in self.confirmed:
                result[s] = self.confirmed[(s, end)]
                continue
            try:
                bars = self._history(s, end, now)
            except FEED_ERRORS:
                bars = []
            if not bars:
                issue = "腾讯未返回最近完整日线，暂停信号"
                result[s] = self._pending(s, prior_day, now, issue) if phase == "close" else _issue(issue)
            elif phase == "rest":
                result[s] = Market(bars, phase)
        wanted = [s for s in symbols if s not in result]
        if not wanted:
            return result
        try:
            quotes = {r["symbol"]: r for r in self.client.quotes(wanted)}
        except FEED_ERRORS:
            quotes = {}
        for s in wanted:
            r = quotes.get(s)
            bars = self.cache[(s, end)]
            if not r:
                issue = "新浪行情缺失或停牌，暂停信号"
                result[s] = self._pending(s, prior_day, now, issue) if phase == "close" else _issue(issue)
                continue
            q = Quote(r["last_price"], r["timestamp"], r["prev_close"], r["name"])
            if phase == "close" and (
                not _done(today, q.ms)
                or abs(bars[-1].close - q.price) > 0.005
                or len(bars) < 2
                or abs(bars[-2].close - q.previous) > 0.011
            ):
                result[s] = self._pending(s, prior_day, now, "收盘时间、收盘价或昨收未通过交叉核验")
                self.cache.pop((s, end), None)
                continue
            result[s] = Market(bars, phase, q)
            if phase == "close":
                self.confirmed[(s, end)] = result[s]
        return result
