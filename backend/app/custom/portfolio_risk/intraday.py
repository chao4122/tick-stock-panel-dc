"""Bounded minute-watch worker for the small public-feed cloud deployment."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta

from app.market_time import CN_TZ, cn_now
from app.plugins.sina_public.client import FEED_ERRORS, PublicClient
from app.services.trading_day import announced_weekday_closures

from .engine import session
from .feeds import previous_day
from .mobile_store import deliver_signals, insert_signal
from .shared import revision, transaction, utc

logger = logging.getLogger(__name__)
MINUTE = timedelta(minutes=1)
COOLDOWN = timedelta(minutes=30)


def session_start(stamp):
    clock = stamp.time()
    if time(9, 31) <= clock <= time(11, 30):
        return stamp.replace(hour=9, minute=31)
    if time(13, 1) <= clock <= time(15):
        return stamp.replace(hour=13, minute=1)
    return None


def window(values, end, count):
    first = end - (count - 1) * MINUTE
    start = session_start(end)
    if start is None or first < start:
        return None
    rows = [values.get(first + i * MINUTE) for i in range(count)]
    return rows if all(row is not None for row in rows) else None


def trading_days_before(day, n=5):
    for _ in range(n):
        day = previous_day(day)
        yield day


def find_moves(recent, previous, now):
    """Input is normalized Sina rows: close at index 3 and volume in lots at index 4."""
    wall = now.astimezone(CN_TZ).replace(tzinfo=None)
    complete = wall.replace(second=0, microsecond=0) - MINUTE
    fresh = [stamp for stamp in recent if stamp.date() == wall.date()
             and stamp <= complete and wall - stamp < timedelta(minutes=3)
             and session_start(stamp) == session_start(complete) and session_start(stamp) is not None]
    if not fresh:
        return [], False
    end = max(fresh)
    at = end.replace(tzinfo=CN_TZ)
    signals = []
    prices = window(recent, end, 6)
    if prices and prices[0][3] > 0:
        delta = prices[-1][3] / prices[0][3] - 1
        if abs(delta) >= 0.02 - 1e-10:
            action = "快速上涨" if delta > 0 else "快速下跌"
            signals.append(("move-5m", at, "5 分钟" + action, f"连续五分钟涨跌 {delta:+.2%}。观察量能和关键价格。"))
    current = window(recent, end, 15)
    volumes = []
    if current:
        for day in trading_days_before(end.date()):
            rows = window(previous, datetime.combine(day, end.time()), 15)
            if rows is None:
                break
            volumes.append(sum(row[4] for row in rows))
    baseline = sum(volumes) / 5 if len(volumes) == 5 else 0
    if current and baseline > 0:
        ratio = sum(row[4] for row in current) / baseline
        if ratio >= 2.0:
            signals.append(("volume-15m", at, "15 分钟明显放量", f"区间成交量为前五个交易日同时段均量的 {ratio:.2f} 倍。"))
    return signals, bool(baseline)


def save_movements(symbol, name, candidates):
    if not candidates:
        return []
    events = []
    with transaction() as cur:
        revision(cur, lock=True)
        for rule, at, title, note in candidates:
            cur.execute(
                "SELECT signal_id FROM tsp_mobile_signal WHERE portfolio_id=1 AND kind='movement' "
                "AND symbol=%s AND occurred_at>%s AND JSON_UNQUOTE(JSON_EXTRACT(payload,'$.rule'))=%s LIMIT 1",
                (symbol, utc(at - COOLDOWN), rule),
            )
            if cur.fetchone():
                continue
            event = insert_signal(cur, "movement", symbol, at, [symbol, rule, at.isoformat()],
                                  {"title": title, "note": note, "name": name, "rule": rule})
            if event:
                events.append(event)
    return events


class MinuteWatch:
    def __init__(self, worker):
        self.worker = worker
        self.client = PublicClient()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name="holding-minute-watch", daemon=True)
        self.status = "等待交易时段"
        self.history = {}
        self.retry_after = {}

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=10)

    def run(self):
        try:
            while not self.stop.is_set():
                try:
                    self.tick(cn_now())
                except Exception:  # A minute-data failure must not interrupt the holding watcher.
                    self.status = "分钟行情暂不可用"
                    logger.warning("持仓分钟异动核验失败")
                self.stop.wait(60)
        finally:
            self.client.close()

    def tick(self, now):
        day = now.date()
        if day.weekday() >= 5 or day in announced_weekday_closures() or session(now) != "live":
            self.status = "等待交易时段"
            return
        lots = self.worker.store.positions()
        symbols = sorted({p["symbol"] for p in lots})
        if not symbols:
            self.status = "未登记持仓"
            return
        if len(symbols) > 5:
            self.status = "持仓监控数量超限"
            return
        keep = {(symbol, day) for symbol in symbols}
        self.history = {key: value for key, value in self.history.items() if key in keep}
        self.retry_after = {key: value for key, value in self.retry_after.items() if key in keep}
        names = {row["lot"]["symbol"]: row.get("name", "") for row in self.worker.rows}
        fresh, baselines, outgoing = 0, 0, []
        for symbol in symbols:
            if self.stop.is_set():
                return
            key = (symbol, day)
            try:
                refresh = key not in self.history and (key not in self.retry_after or now >= self.retry_after[key])
                rows = dict(self.client.minutes(symbol, 1500 if refresh else 24))
                if refresh:
                    self.retry_after[key] = now + timedelta(minutes=20)
                    past = {stamp: bar for stamp, bar in rows.items() if stamp.date() < day}
                    if set(trading_days_before(day)).issubset({stamp.date() for stamp in past}):
                        self.history[key] = past
                recent = {stamp: bar for stamp, bar in rows.items() if stamp.date() == day}
                if not recent:
                    continue
                current_now = cn_now()
                if self.stop.is_set() or session(current_now) != "live" or current_now.date() != day:
                    return
                candidates, baseline = find_moves(recent, self.history.get(key, {}), current_now)
                if any(t <= current_now.replace(tzinfo=None) - MINUTE and
                       current_now.replace(tzinfo=None) - t < timedelta(minutes=3) for t in recent):
                    fresh += 1
                baselines += int(baseline)
                outgoing.extend(save_movements(symbol, names.get(symbol, ""), candidates))
            except FEED_ERRORS:
                self.retry_after[key] = now + timedelta(minutes=20)
        if not fresh:
            self.status = "分钟行情未更新"
        elif baselines < len(symbols):
            self.status = f"分钟行情 {fresh}/{len(symbols)} 只可用 · 放量样本 {baselines}/{len(symbols)}"
        else:
            self.status = f"正在监测 {fresh}/{len(symbols)} 只持仓"
        deliver_signals(self.worker.send, "movement", outgoing)
