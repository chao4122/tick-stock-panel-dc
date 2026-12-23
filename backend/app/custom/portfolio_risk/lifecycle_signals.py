"""Bounded cloud monitoring for actionable entry, add, reduce and exit reminders."""

from __future__ import annotations

import json
import logging
import threading
from copy import deepcopy
from datetime import datetime, time, timedelta
from decimal import Decimal

from app.market_time import CN_TZ, cn_now
from app.price_limits import is_a_share_stock_symbol

from .daily_indicators import _is_session
from .engine import MAX_AGE, fixed_stop_price, positive, session
from .feeds import previous_day
from .lifecycle import lots_by_symbol, quantity, read_config, read_plans, sellable
from .mobile_store import deliver_signals, insert_signal
from .risk_alerts import COOLDOWN, recovery_quote, risk_key, update_recovery
from .shared import encode, read_lots, revision, transaction

logger = logging.getLogger(__name__)
LABELS = {"entry": "进场", "add": "加仓", "reduce": "减仓", "exit": "离场"}
TURTLE = "research_turtle_20_10_v1"


def decimal(value):
    return Decimal(str(value))


def order_size(symbol):
    if symbol.endswith(".BJ"):
        return 100, 1
    if symbol.endswith(".SH") and symbol.startswith(("688", "689")):
        return 200, 1
    return 100, 100


def buy_size(config, symbol, price, stop, held):
    if not config or not decimal(config["cash"]) > 0:
        return 0, "请配置可用资金" if not config else "可用资金不足"
    price, stop = decimal(price), decimal(stop)
    if price <= stop:
        return 0, "参考价已触及计划止损"
    # Include a small cost buffer so the nominal quantity does not use all cash/risk.
    unit_cost = price * Decimal("1.002")
    cash = decimal(config["cash"])
    room = decimal(config["equity"]) * decimal(config["single_pct"]) / 100 - price * held
    risk = decimal(config["risk"]) / (unit_cost - stop)
    bound, reason = min(
        ((cash / unit_cost, "可用资金"), (room / unit_cost, "单股仓位上限"), (risk, "单笔风险预算")),
        key=lambda pair: pair[0],
    )
    minimum, step = order_size(symbol)
    size = max(0, int(bound)) // step * step
    return (size, reason) if size >= minimum else (0, f"{reason}限制下不足最低申报数量")


def sell_size(symbol, desired, available, total):
    amount = min(desired, available)
    if amount >= total:
        return total
    minimum, step = order_size(symbol)
    if step == 100:
        # A standard odd-lot balance may be sold together or in one separate order.
        odd = total % step
        round_lots = amount // step * step
        with_odd = ((amount - odd) // step * step) + odd if odd and amount >= odd else 0
        return max(round_lots, with_odd)
    return amount if amount >= minimum else 0


def next_session(day):
    day += timedelta(days=1)
    while not _is_session(day):
        day += timedelta(days=1)
    return day


def trade_signal(action, now, price, as_of, reason, shares, *, name="", stop=None,
                 available=None, pending=0, config=None, held=0):
    day = next_session(now.date()) if action in {"add", "reduce"} or now.time() >= time(15) else now.date()
    expiry = datetime.combine(day, time(15), CN_TZ)
    display_price = f"参考价 {price:.4f}，依据 {as_of}"
    amount = f" · 约 {price * shares:,.2f} 元" if shares else ""
    sizing = f"建议 {shares} 股{amount}" if shares else "暂无可执行股数"
    if available is not None:
        sizing += f"，核验时可卖 {available} 股"
        if pending:
            sizing += f"，另有 {pending} 股受限，下一交易日 {next_session(now.date())} 再核验"
    if config and shares:
        total = held + shares if action in {"entry", "add"} else held - shares
        pct = decimal(price) * total * 100 / decimal(config["equity"])
        sizing += f"，预计成交后单股仓位 {pct:.2f}%"
    return {
        "action": action, "title": LABELS[action] + "提醒", "name": name,
        "note": f"{reason}。{display_price}。{sizing}。有效期至 {expiry:%m-%d %H:%M}，操作前复核。",
        "qty": shares, "price": price, "stop": stop, "as_of": as_of, "expires_at": expiry.isoformat(),
        "available": available, "restricted": pending, "urgent": action in {"reduce", "exit"},
    }


def holding_signal(rows, config, now):
    lots = [r["lot"] for r in rows]
    symbol = lots[0]["symbol"]
    if not is_a_share_stock_symbol(symbol):
        return None
    total = quantity(lots)
    active = [r for r in rows if r["price"] is not None and r["phase"] in {"live", "close"} and r["state"] != "missing"]
    exit_rows = [r for r in active if r["state"] == "stop"]
    confirmed = [r for r in active if r["state"] == "confirmed" and r["phase"] == "close"]
    available = quantity(sellable(lots, now.date()))
    if exit_rows:
        affected = [r["lot"] for r in exit_rows]
        desired = quantity(affected)
        cap = quantity(sellable(affected, now.date()))
        row = exit_rows[0]
        signal = trade_signal("exit", now, row["price"], row["as_of"], f"固定止损触发，涉及 {desired} 股",
                              sell_size(symbol, desired, cap, total), name=row["name"], available=cap,
                              pending=desired - cap, config=config, held=total)
        return {**signal, "lot_ids": [lot["id"] for lot in affected]}
    if confirmed:
        row = confirmed[0]
        desired = int(total * decimal(config["reduce_pct"]) / 100) if config else 0
        reason = f"收盘低于保护线和 MA20，计划减持 {desired} 股" if config else "确认走弱，请先配置减持比例"
        return trade_signal("reduce", now, row["price"], row["as_of"], reason,
                            sell_size(symbol, desired, available, total), name=row["name"],
                            available=available, pending=total - available, config=config, held=total)
    # Add only after every open lot has verified today's close and no active weakness.
    if not config or not active or len(active) != len(rows) or any(
        r["state"] not in {"normal", "target"} or r["phase"] != "close" or r["as_of"] != str(now.date()) for r in active
    ):
        return None
    price = active[0]["price"]
    peaks = [r["peak"] for r in active if positive(r["peak"])]
    if not peaks or price <= max(peaks) or any(price <= max(r["lot"]["cost_price"], r["ma20"] or price) for r in active):
        return None
    stop = max(r["line"] or fixed_stop_price(r["lot"]) for r in active)
    shares, limit = buy_size(config, symbol, price, stop, total)
    return trade_signal("add", now, price, str(now.date()), f"浮盈持仓收盘创新高并站上 MA20，{limit}",
                        shares, name=active[0]["name"], stop=stop, config=config, held=total)


def entry_signal(market, plan, config, symbol, now):
    if not is_a_share_stock_symbol(symbol):
        return None
    q = market.quote if market and market.phase == "live" and not market.issue else None
    if not q or not positive(q.price) or not positive(q.ms):
        return None
    at = datetime.fromtimestamp(q.ms / 1000, CN_TZ)
    if at.date() != now.date() or session(at) != "live" or not -5 <= (now - at).total_seconds() <= MAX_AGE:
        return None
    bars = market.bars
    if not bars or bars[-1].day != previous_day(now.date()) or not positive(q.previous) or abs(q.previous - bars[-1].close) > .011:
        return None
    if plan:
        floor, ceiling, stop = (float(plan[k]) for k in ("floor", "ceiling", "stop"))
        source = "PC 候选观察计划" if plan["batch_id"] else "手动观察计划"
    else:
        if len(bars) < 21 or not all(bar.comparable for bar in bars[-21:]):
            return None
        floor = bars[-1].close
        if floor <= max(bar.high for bar in bars[-21:-1]):
            return None
        ceiling = floor * (1 + float(config["chase_pct"]) / 100)
        stop = min(bar.low for bar in bars[-11:-1])
        source = "PC 海龟突破候选"
    if not stop < floor <= q.price <= ceiling:
        return None
    shares, limit = buy_size(config, symbol, q.price, stop, 0)
    return trade_signal("entry", now, q.price, at.isoformat(timespec="seconds"), f"{source}价格进入计划区间，{limit}",
                        shares, name=q.name, stop=stop, config=config)


def scan_inputs(now):
    with transaction() as cur:
        version = revision(cur)
        config = read_config(cur)
        held = lots_by_symbol(read_lots(cur))
        plans = {p["symbol"]: p for p in read_plans(cur, now.date()) if p["symbol"] not in held}
        if config and config["pc_candidates"]:
            cur.execute(
                "SELECT as_of,payload FROM tsp_selection_batch WHERE portfolio_id=1 AND strategy_id=%s "
                "ORDER BY as_of DESC,generated_at DESC,batch_id DESC LIMIT 1", (TURTLE,),
            )
            candidate = cur.fetchone()
            if candidate and candidate["as_of"] == previous_day(now.date()):
                for pick in json.loads(candidate["payload"])["picks"]:
                    if pick["symbol"] not in held and is_a_share_stock_symbol(pick["symbol"]):
                        plans.setdefault(pick["symbol"], None)
        return version, config, held, plans


def invalidate(cur, state, *, reason="条件已变化，请复核"):
    if state.get("id"):
        cur.execute(
            "UPDATE tsp_mobile_signal SET payload=JSON_SET(payload,'$.invalid_reason',%s) "
            "WHERE portfolio_id=1 AND kind='trade' AND signal_id=%s "
            "AND NOT JSON_CONTAINS_PATH(payload,'one','$.ignored')",
            (reason, state["id"]),
        )


def update_latest(cur, state, price, shares, reason=""):
    updated = [price, shares, reason]
    if updated != state.get("latest"):
        cur.execute(
            "UPDATE tsp_mobile_signal SET payload=JSON_SET(payload,'$.latest',CAST(%s AS JSON)) "
            "WHERE portfolio_id=1 AND signal_id=%s AND kind='trade'",
            (encode({"price": price, "qty": shares, "reason": reason}), state["id"]),
        )
        state["latest"] = updated


def recheck_planned(cur, state, rows, config, now):
    if now.date().isoformat() <= state["signal_day"] or session(now) != "live":
        return
    verified = rows and all(r["phase"] == "live" and r["state"] != "missing" and positive(r["price"]) for r in rows)
    price = rows[0]["price"] if verified else None
    if price is None:
        reason, shares = "行情待核验", 0
    else:
        lots = [row["lot"] for row in rows]
        symbol, total = lots[0]["symbol"], quantity(lots)
        if state["action"] == "reduce":
            avail = quantity(sellable(lots, now.date()))
            desired = int(total * decimal(config["reduce_pct"]) / 100) if config else 0
            shares = sell_size(symbol, desired, avail, total)
            reason = "" if shares else "暂无可卖建议数量"
        elif not config or any(r["state"] not in {"normal", "target"} for r in rows):
            reason, shares = "当前风控状态不支持加仓", 0
        elif not state["price"] <= price <= state["price"] * (1 + float(config["chase_pct"]) / 100):
            reason, shares = "最新价超出加仓执行区间", 0
        else:
            shares, limit = buy_size(config, symbol, price, state["stop"], total)
            reason = "" if shares else limit
    update_latest(cur, state, price, shares, reason)


def persist(now, observed, proposals, live_rows, present_symbols, config=None):
    with transaction() as cur:
        if revision(cur, lock=True) != observed:
            return []
        cur.execute(
            "SELECT symbol,payload FROM tsp_trade_signal_state WHERE portfolio_id=1 "
            "AND (JSON_CONTAINS_PATH(payload,'one','$.action') OR symbol IN %s)",
            (tuple(proposals) or ("",),),
        )
        states = {r["symbol"]: json.loads(r["payload"]) for r in cur.fetchall()}
        outgoing = []
        for symbol in states.keys() | proposals.keys():
            previous = states.get(symbol, {})
            state = deepcopy(previous)
            active = state.get("action")
            signal = proposals.get(symbol)
            action = signal["action"] if signal else None
            continue_recovery = False
            if active == action == "exit":
                update_recovery(state, None)
            if active == "exit" and action != "exit" and symbol in present_symbols:
                rows = {risk_key(r["lot"]): r for r in live_rows.get(symbol, [])}
                watched = {key: ["stop"] for key in state.get("watched", []) if key in rows}
                stamp = recovery_quote(rows, watched) if watched else None
                if not update_recovery(state, stamp) and (watched or not rows):
                    action = None
                    signal = None
                    continue_recovery = now < datetime.fromisoformat(state["expires_at"])
            expired = active and now >= datetime.fromisoformat(state["expires_at"])
            hold_plan = not action and active in {"add", "reduce"} and symbol in present_symbols and not expired
            if hold_plan:
                recheck_planned(cur, state, live_rows.get(symbol, []), config, now)
            elif signal and active == action and not expired:
                previous_qty = state.get("latest", [None, state.get("qty")])[1]
                if signal["qty"] != previous_qty:
                    update_latest(cur, state, signal["price"], signal["qty"], "" if signal["qty"] else "暂无可执行股数")
            replaced = action is not None and action != active
            inactive = action is None and not hold_plan and not continue_recovery
            if active and (expired or replaced or inactive):
                invalidate(cur, state, reason="建议已过期" if expired else "条件已变化，请复核")
                for key in ("action", "id", "expires_at", "watched", "above_since", "quote_at", "latest"):
                    state.pop(key, None)
            if signal and not state.get("action"):
                last = state.get("last", {}).get(action)
                if not last or now - datetime.fromisoformat(last) >= COOLDOWN:
                    event = insert_signal(cur, "trade", symbol, now, [symbol, action, now.isoformat()], signal)
                    if event:
                        state.update(action=action, id=event["id"], expires_at=signal["expires_at"],
                                     signal_day=str(now.date()), price=signal["price"], stop=signal["stop"],
                                     qty=signal["qty"])
                        state.setdefault("last", {})[action] = now.isoformat()
                        if action == "exit":
                            state["watched"] = [risk_key(r["lot"]) for r in live_rows[symbol] if r["state"] == "stop"]
                        outgoing.append(event)
            if state != previous:
                cur.execute(
                    "INSERT INTO tsp_trade_signal_state (portfolio_id,symbol,payload) VALUES(1,%s,%s) "
                    "AS incoming ON DUPLICATE KEY UPDATE payload=incoming.payload", (symbol, encode(state)),
                )
        return outgoing


class TradeWatch:
    def __init__(self, monitor, feed):
        self.monitor = monitor
        self.feed = feed
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name="portfolio-trades", daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=10)

    def run(self):
        try:
            while not self.stop.wait(15):
                try:
                    self.tick(cn_now())
                except Exception:  # noqa: BLE001 -- keep watching after provider or database failures.
                    logger.warning("交易建议暂不可核验")
        finally:
            self.feed.close()

    def tick(self, now):
        if not _is_session(now.date()) or session(now) not in {"live", "pending"}:
            return
        version, config, held, plans = scan_inputs(now)
        snapshot = self.monitor.snapshot(now)
        rows = {}
        if not snapshot["issue"]:
            for row in snapshot["rows"]:
                rows.setdefault(row["lot"]["symbol"], []).append(row)
        proposals = {}
        for symbol, group in rows.items():
            if held.get(symbol) != sorted((r["lot"] for r in group), key=lambda lot: lot["id"]):
                continue
            if signal := holding_signal(group, config, now):
                proposals[symbol] = signal
        if plans and session(now) == "live":
            # At most five symbols per existing provider call. Manual observations take priority.
            symbols = list(plans)[:5]
            markets = self.feed.read(symbols, now)
            for symbol in symbols:
                if signal := entry_signal(markets.get(symbol), plans[symbol], config, symbol, now):
                    proposals[symbol] = signal
        if self.stop.is_set():
            return
        events = persist(now, version, proposals, rows, held.keys(), config)
        deliver_signals(self.monitor.send, "trade", events)
