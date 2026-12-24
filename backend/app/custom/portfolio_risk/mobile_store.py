"""MySQL presentation of existing holding events and new mobile signals."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .shared import digest, encode, local, revision, transaction, utc
from .stock_display import stock_label

SignalKind = Literal["risk", "movement", "strategy", "trade"]
SIGNAL_LIMIT = 50
RISK_STATES = ("stop", "confirmed", "warn", "wait", "target", "recovering", "recovered", "closed")
IMPORTANT_STATES = ("stop", "confirmed", "warn", "wait", "recovering")
IN_APP_ONLY = "仅站内"

# Older MySQL deployments interpreted the UTF-8 column default as MySQL latin1 (Windows-1252).
_LEGACY_IN_APP = {
    IN_APP_ONLY.encode("utf-8").decode(encoding) for encoding in ("cp1252", "latin1")
}


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    risk_push: bool = True
    movement_push: bool = False
    strategy_push: bool = False
    trade_push: bool = False


class ReadSignals(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ids: list[str] = Field(min_length=1, max_length=SIGNAL_LIMIT)

    def keys(self):
        from fastapi import HTTPException
        import re

        if any(not re.fullmatch(r"(risk|mobile):[1-9][0-9]{0,18}", key) for key in self.ids):
            raise HTTPException(422, "信号编号无效")
        return {(kind, int(number)) for kind, number in (key.split(":") for key in self.ids)}


def read_preferences(cur):
    cur.execute("SELECT payload FROM tsp_mobile_preferences WHERE portfolio_id=1")
    row = cur.fetchone()
    return Preferences.model_validate_json(row["payload"]) if row else Preferences()


def preferences():
    with transaction() as cur:
        return read_preferences(cur)


def save_preferences(value):
    with transaction() as cur:
        revision(cur)
        body = encode(value.model_dump())
        cur.execute(
            "INSERT INTO tsp_mobile_preferences (portfolio_id,payload) VALUES(1,%s) "
            "ON DUPLICATE KEY UPDATE payload=%s", (body, body),
        )
    return value


def signals(kind=None, unread=False):
    with transaction() as cur:
        marks = "AND r.read_at IS NULL" if unread else ""
        events = []
        if kind in (None, "risk"):
            cur.execute(
                "SELECT e.event_id,e.symbol,e.occurred_at,e.state,e.label,e.note,e.delivery,r.read_at "
                "FROM tsp_risk_event e LEFT JOIN tsp_mobile_signal_read r ON r.portfolio_id=e.portfolio_id "
                "AND r.origin='risk' AND r.event_id=e.event_id "
                "WHERE e.portfolio_id=1 AND e.archived_at IS NULL AND e.state IN %s " + marks +
                " ORDER BY e.occurred_at DESC,e.event_id DESC LIMIT %s",
                (RISK_STATES, SIGNAL_LIMIT),
            )
            events.extend(
                dict(
                    id=f"risk:{r['event_id']}", kind="risk", symbol=r["symbol"],
                    occurred_at=local(r["occurred_at"]), title=r["label"], note=r["note"],
                    urgent=r["state"] in IMPORTANT_STATES, delivery=r["delivery"],
                    read=r["read_at"] is not None,
                )
                for r in cur.fetchall()
            )
        if kind != "risk":
            condition = " AND e.kind=%s" if kind else ""
            cur.execute(
                "SELECT e.signal_id,e.kind,e.symbol,e.occurred_at,e.payload,e.delivery,r.read_at "
                "FROM tsp_mobile_signal e LEFT JOIN tsp_mobile_signal_read r ON r.portfolio_id=e.portfolio_id "
                "AND r.origin='mobile' AND r.event_id=e.signal_id "
                "WHERE e.portfolio_id=1 " + marks + condition +
                " ORDER BY e.occurred_at DESC,e.signal_id DESC LIMIT %s",
                (kind, SIGNAL_LIMIT) if kind else (SIGNAL_LIMIT,),
            )
            events.extend(
                dict(
                    json.loads(r["payload"]), id=f"mobile:{r['signal_id']}", kind=r["kind"],
                    symbol=r["symbol"], occurred_at=local(r["occurred_at"]),
                    delivery=IN_APP_ONLY if r["delivery"] in _LEGACY_IN_APP else r["delivery"],
                    read=r["read_at"] is not None,
                )
                for r in cur.fetchall()
            )
        events.sort(key=lambda row: row["occurred_at"], reverse=True)
        return events[:SIGNAL_LIMIT]


def mark_read(keys):
    with transaction() as cur:
        for origin, ids in (
            ("risk", [number for group, number in keys if group == "risk"]),
            ("mobile", [number for group, number in keys if group == "mobile"]),
        ):
            if not ids:
                continue
            source = "tsp_risk_event" if origin == "risk" else "tsp_mobile_signal"
            column = "event_id" if origin == "risk" else "signal_id"
            cur.execute(
                f"INSERT IGNORE INTO tsp_mobile_signal_read (portfolio_id,origin,event_id,read_at) "
                f"SELECT portfolio_id,%s,{column},UTC_TIMESTAMP(6) FROM {source} "
                f"WHERE portfolio_id=1 AND {column} IN %s",
                (origin, tuple(ids)),
            )


def insert_signal(cur, kind, symbol, at, key, payload):
    cur.execute(
        "INSERT IGNORE INTO tsp_mobile_signal (portfolio_id,event_key,kind,symbol,occurred_at,payload,delivery) "
        "VALUES(1,%s,%s,%s,%s,%s,%s)",
        (digest([kind, key]), kind, symbol, utc(at), encode(payload), IN_APP_ONLY),
    )
    if cur.rowcount:
        return {"id": int(cur.lastrowid), "symbol": symbol, **payload}
    return None


def deliver_signals(notifier, kind, events):
    if not events or not notifier or not getattr(preferences(), f"{kind}_push"):
        return
    ids = tuple(event["id"] for event in events)
    with transaction() as cur:
        cur.execute(
            "UPDATE tsp_mobile_signal SET delivery='投递结果未知' WHERE portfolio_id=1 AND signal_id IN %s",
            (ids,),
        )
    content = "\n".join(
        f"{stock_label(event['symbol'], event.get('name'))} · {event['title']} · {event['note']}"
        for event in events
    )
    try:
        delivered = notifier("TSP 信号提醒", content)
    except Exception:  # Optional delivery must not prevent reading the persisted signal.
        delivered = False
    with transaction() as cur:
        cur.execute(
            "UPDATE tsp_mobile_signal SET delivery=%s WHERE portfolio_id=1 AND signal_id IN %s",
            ("已投递" if delivered else "投递失败", ids),
        )
