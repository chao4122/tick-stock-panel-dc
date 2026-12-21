"""Consolidate shared holding alerts using the evaluator's existing decisions."""

from copy import deepcopy
from datetime import datetime, timedelta

from .engine import fixed_stop_price, session

RISK_KIND = {"warn": "warn", "wait": "warn", "confirmed": "confirmed", "stop": "stop"}
SEVERITY = {"warn": 1, "confirmed": 2, "stop": 3}
COOLDOWN = timedelta(minutes=30)
RECOVERY = timedelta(minutes=3)
MAX_QUOTE_GAP = timedelta(seconds=90)


def risk_key(lot):
    return f"{lot['id']}:{lot['risk_revision']}"


def recovery_quote(rows, watched):
    stamps = []
    for key, levels in watched.items():
        row = rows[key]
        if row["phase"] != "live" or row["state"] == "missing" or row["price"] is None or not row["as_of"]:
            return None
        for kind in levels:
            line = fixed_stop_price(row["lot"]) if kind == "stop" else row["line"]
            if line is None or row["price"] <= line:
                return None
        stamp = datetime.fromisoformat(row["as_of"])
        if session(stamp) != "live":
            return None
        stamps.append(stamp)
    return min(stamps)


def update_recovery(active, stamp):
    if stamp is None:
        active.pop("above_since", None)
        active.pop("quote_at", None)
        return False

    last = datetime.fromisoformat(active["quote_at"]) if "quote_at" in active else None
    if last is None or not timedelta(0) <= stamp - last <= MAX_QUOTE_GAP:
        active["above_since"] = stamp.isoformat()
    active["quote_at"] = stamp.isoformat()
    return stamp - datetime.fromisoformat(active["above_since"]) >= RECOVERY


def describe_trigger(row, kind):
    line = fixed_stop_price(row["lot"]) if kind == "stop" else row["line"]
    if line is None:
        return row["label"]
    name = "止损线" if kind == "stop" else "浮盈保护线"
    return f"{row['label']}，价格 {row['price']:.4f}，{name} {line:.4f}"


def advance_alert(previous, rows, now, push_enabled):
    """Return persisted state, a change to the existing signal, and any outbound text."""
    progress = deepcopy(previous)
    active = progress.get("active")
    by_lot = {risk_key(row["lot"]): row for row in rows}
    triggers = [row for row in rows if row["state"] in RISK_KIND]
    message = None

    if triggers:
        leader = max(triggers, key=lambda row: SEVERITY[RISK_KIND[row["state"]]])
        kind = RISK_KIND[leader["state"]]
        if active is None:
            active = {"lot_id": leader["lot"]["id"], "first": describe_trigger(leader, kind), "watched": {}}
            progress["active"] = active
        watched = {key: levels for key, levels in active["watched"].items() if key in by_lot}
        for row in triggers:
            key = risk_key(row["lot"])
            level = "stop" if row["state"] == "stop" else "trail"
            watched[key] = sorted(set(watched.get(key, ())) | {level})
        active["watched"] = watched
        update_recovery(active, None)

        highest = active.get("highest")
        if highest is None or SEVERITY[kind] > SEVERITY[highest]:
            active["highest"] = kind
            sent = progress.setdefault("last_attempt", {})
            last = sent.get(kind)
            if push_enabled and (last is None or now - datetime.fromisoformat(last) >= COOLDOWN):
                sent[kind] = now.isoformat()
                message = f"{describe_trigger(leader, kind)}。{leader['note']}"
        state, label, note = leader["state"], leader["label"], leader["note"]
    elif active is None:
        return previous, None, None
    else:
        watched = {key: levels for key, levels in active["watched"].items() if key in by_lot}
        if watched.keys() != active["watched"].keys():
            update_recovery(active, None)
        active["watched"] = watched
        if not watched:
            state, label, note = "closed", "监控已结束", "涉及的持仓批次已移除或风控设置已更新。"
            del progress["active"]
        else:
            stamp = recovery_quote(by_lot, watched)
            if update_recovery(active, stamp):
                state, label, note = "recovered", "已恢复", "有效盘中报价连续站回相关价格线以上 3 分钟。"
                del progress["active"]
            elif stamp is not None:
                state, label, note = "recovering", "恢复待确认", "已站回相关价格线，等待连续 3 分钟确认。"
            else:
                state, label, note = "recovering", "风险待复核", "等待站回相关价格线和有效盘中报价。"

    view = {"state": state, "label": label, "note": f"首次触发 · {active['first']}\n当前 · {note}"}
    if view == active.get("view") and message is None:
        return progress, None, None
    active["view"] = view
    return progress, {**view, "id": active["lot_id"]}, message
