"""Single writer per deployment. Network calls never run on TSP's quote thread."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path

from app.market_time import cn_now
from app.services.fs_utils import atomic_write_text
from app.strategy import lots

from .engine import MAX_AGE, Market, evaluate, positive, recover, session
from .feeds import FUYAO_KEY_MISSING, SYMBOL
from .public_feed import PublicFeed
from .risk_alerts import risk_key
from .stock_display import stock_label

logger = logging.getLogger(__name__)
PRIORITY = ("stop", "confirmed", "warn", "missing", "wait", "target", "recovered", "new", "normal")
RISK = {"stop", "confirmed", "warn", "wait"}
REFERENCE_FIELDS = ("as_of", "price", "profit", "line", "ma20", "peak", "atr", "giveback")


def price_reference(row):
    if row["as_of"] and row["price"] is not None:
        return {field: row[field] for field in REFERENCE_FIELDS}
    return None


def with_close_reference(row, previous, bars, now):
    """Keep reference prices out of the fields used to decide or deliver a signal."""
    reference = None
    lot = row["lot"]
    if previous is not None and previous["lot"] == lot:
        reference = previous.get("reference") or price_reference(previous)
    if bars and (reference is None or reference["as_of"][:10] < bars[-1].day.isoformat()):
        prior = evaluate(lot, Market(bars, "rest"), now)
        reference = price_reference(prior)
        last = bars[-1]
        if (reference is None and last.day < now.date() and last.comparable
                and all(positive(value) for value in (last.low, last.close, last.high))
                and last.low <= last.close <= last.high):
            reference = dict.fromkeys(REFERENCE_FIELDS)
            reference.update(as_of=last.day.isoformat(), price=last.close)
    return {**row, "reference": reference} if reference is not None else row


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, allow_nan=False), mode=0o600, durable=True
    )


def read(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def notifier():
    """Separate explicit opt-in so existing lot rules don't silently double-send."""
    channel = os.getenv("TSP_RISK_NOTIFY", "").lower()
    if not channel:
        return "未开启", None
    from app.services import webhook_adapter

    url = os.getenv("TSP_RISK_WEBHOOK", "")
    if channel == "wecom" and webhook_adapter.is_valid_wecom_url(url):
        return "企业微信", lambda title, body: webhook_adapter.send_wecom(url, title, body)
    if channel == "feishu" and webhook_adapter.is_valid_feishu_url(url):
        return "飞书", lambda title, body: webhook_adapter.send_feishu(
            url, title, body, os.getenv("TSP_RISK_FEISHU_SECRET", "")
        )
    return "配置无效", None


def step(previous, row, *, recover_immediately=True):
    """A data gap must not erase an unresolved warning or create a fake recovery."""
    old = previous.get("state")
    active = previous.get("active")
    if row["phase"] in {"rest", "pending"}:
        return previous, row, False
    if recover_immediately and row["state"] == "normal" and (active in RISK or old == "recovered"):
        row = recover(row)
    state = row["state"]
    changed = state != old and state not in {"normal", "new"}
    if state != "missing":
        active = state
    return {"state": state, "active": active}, row, changed


class Monitor:
    def __init__(self, directory: Path, feed, mode: str, notify=None, *, store=None):
        self.store = store
        self.directory = directory
        self.path = directory / "user_data" / "portfolio_risk" / "events.json"
        self.feed = feed
        self.mode = mode
        self.channel, self.send = notify or notifier()
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.closed = False
        self.worker = threading.Thread(target=self._run, daemon=True, name="portfolio-risk")
        self.rows = []
        self.at = None
        self.failure = ""
        self.book = store.book() if store else read(self.path, {"states": {}, "events": []})
        for event in self.book["events"]:
            if event.get("delivery") == "待发送":
                event["delivery"] = "投递结果未知"

    def start(self):
        self.worker.start()

    def close(self):
        self.closed = True
        self.wake.set()
        if self.worker.is_alive():
            self.worker.join(timeout=10)

    def _run(self):
        try:
            while not self.closed:
                self.wake.clear()
                try:
                    self.tick(cn_now())
                except Exception:  # noqa: BLE001 -- worker must survive malformed inputs
                    logger.warning("持仓风险服务检查失败，暂停展示旧结论")
                    with self.lock:
                        self.failure = "风险检查失败，请核对数据服务及写入权限"
                self.wake.wait(30)
        finally:
            self.feed.close()

    def tick(self, now):
        positions = self.store.positions() if self.store else lots.load_all(self.directory)
        symbols = sorted({p["symbol"] for p in positions if SYMBOL.fullmatch(p["symbol"])})
        try:
            markets = self.feed.read(symbols, now) if symbols else {}
        except Exception:  # noqa: BLE001 -- providers may include credentials in errors
            markets = {}
        states, rows, events = {}, [], []
        previous_rows = {row["lot"]["id"]: row for row in self.rows}
        for p in positions:
            key = str(
                (
                    p["id"],
                    p["symbol"],
                    p["cost_price"],
                    p.get("buy_date"),
                    p.get("stop_pct"),
                    p.get("target_pct"),
                )
            )
            if self.store:
                key = risk_key(p)
            market = markets.get(
                p["symbol"], Market([], "offline", issue="未获取有效行情，请核对数据源和代码")
            )
            try:
                row = evaluate(p, market, now)
            except (TypeError, ValueError, ArithmeticError, OSError):
                row = evaluate(p, Market([], "offline", issue="数据格式异常，请核对该批次"), now)
            prior = self.book["states"].get(key, {})
            states[key], row, changed = step(prior, row, recover_immediately=self.store is None)
            if row["phase"] == "pending":
                row = with_close_reference(row, previous_rows.get(p["id"]), market.bars, now)
            rows.append(row)
            if changed:
                events.append(
                    {
                        "id": p["id"],
                        "at": now.isoformat(),
                        "symbol": p["symbol"],
                        "label": row["label"],
                        "state": row["state"],
                        "note": row["note"],
                        "delivery": "仅站内",
                    }
                )
        if self.store:
            persisted = self.store.transition(positions, states, events, now, rows=rows, notify=self.send is not None)
            if persisted is None:
                self.wake.set()
                return
            history, outgoing = persisted
            book = {"states": states, "events": self.book["events"] if history is None else history}
        else:
            if positions != lots.load_all(self.directory):
                self.wake.set()
                return
            outgoing = []
            if self.send:
                for event in events:
                    event["delivery"] = "待发送"
                    outgoing.append({"symbol": event["symbol"], "text": f"{event['label']} · {event['note']}"})
            book = {"states": states, "events": (events + self.book["events"])[:80]}
            if book != self.book:
                save(self.path, book)

        with self.lock:
            self.book = book
            self.at, self.failure = now, ""
            self.rows = sorted(rows, key=lambda r: PRIORITY.index(r["state"]))

        if self.send and outgoing:
            names = {symbol: market.quote.name for symbol, market in markets.items() if market.quote}
            lines = [
                f"{stock_label(event['symbol'], names.get(event['symbol']))} · {event['text']}"
                for event in outgoing
            ]
            try:
                ok = self.send("持仓复核 " + now.strftime("%H:%M"), "\n".join(lines))
            except Exception:  # noqa: BLE001 -- isolate optional delivery adapters
                ok = False
            result = "已投递" if ok else "投递失败"
            if self.store:
                ids = {event["event_id"] for event in outgoing}
                self.store.delivered(ids, result)
                with self.lock:
                    for event in book["events"]:
                        if event["event_id"] in ids:
                            event["delivery"] = result
            else:
                with self.lock:
                    for event in events:
                        event["delivery"] = result
                    save(self.path, book)

    def snapshot(self, now):
        from copy import deepcopy

        positions = self.store.positions() if self.store else lots.load_all(self.directory)
        with self.lock:
            missing = self.failure
            if not missing and (not self.at or (now - self.at).total_seconds() > 90):
                missing = "等待后台更新，请稍后刷新"
            if self.at and (self.at.date() != now.date() or session(self.at) != session(now)):
                missing = "交易时段已变化，正在重新核验"
                self.wake.set()
            if {p["id"]: p for p in positions} != {r["lot"]["id"]: r["lot"] for r in self.rows}:
                missing = "持仓有变化，正在重新检查"
                self.wake.set()
            rows = []
            for row in self.rows:
                if missing:
                    break
                if (
                    row["phase"] == "live"
                    and row["state"] != "missing"
                    and row["as_of"]
                    and (now - datetime.fromisoformat(row["as_of"])).total_seconds() > MAX_AGE
                ):
                    row = evaluate(
                        row["lot"], Market([], "offline", issue="行情已过期，请等待更新"), now
                    )
                rows.append(row)
            if missing:
                previous_rows = {row["lot"]["id"]: row for row in self.rows}
                for position in positions:
                    row = evaluate(position, Market([], "offline", issue=missing), now)
                    previous = previous_rows.get(position["id"])
                    if (self.at and self.at.date() == now.date() and session(now) == "pending"
                            and previous is not None and previous["phase"] in {"live", "break", "pending", "close"}):
                        row = with_close_reference(row, previous, [], now)
                    rows.append(row)
            events = self.book["events"]
            if isinstance(self.feed, PublicFeed):
                # Imported Fuyao setup errors do not apply to the current public feed.
                events = [
                    event
                    for event in events
                    if not (event["state"] == "missing" and event["note"] == FUYAO_KEY_MISSING)
                ]
            return deepcopy(
                {
                    "mode": self.mode,
                    "channel": self.channel,
                    "rows": rows,
                    "events": events[:25],
                    "issue": missing,
                    "checked_at": self.at.isoformat() if self.at else None,
                }
            )
