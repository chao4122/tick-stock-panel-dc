"""Cloud portfolio repository. One writer for signals, many versioned HTTP clients."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import HTTPException

from app.market_time import CN_TZ

from .research import Report, accept_report, present_report


def encode(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).digest()


def utc(dt):
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def local(dt):
    return dt.replace(tzinfo=timezone.utc).astimezone(CN_TZ).isoformat()


@contextmanager
def transaction():
    import pymysql

    db = None
    try:
        db = pymysql.connect(
            host=os.environ["TSP_MYSQL_HOST"],
            port=int(os.getenv("TSP_MYSQL_PORT", "3306")),
            user=os.environ["TSP_MYSQL_USER"],
            password=os.environ["TSP_MYSQL_PASSWORD"],
            database=os.environ["TSP_MYSQL_DATABASE"],
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=4,
            read_timeout=8,
            write_timeout=8,
            init_command="SET time_zone = '+00:00'",
        )
        with db.cursor() as cur:
            yield cur
        db.commit()
    except pymysql.MySQLError:
        raise HTTPException(503, "云端数据库暂不可用，请稍后重试。未切换到本地存储。") from None
    finally:
        if db is not None and db.open:
            db.close()


def revision(cur, lock=False):
    cur.execute(
        "SELECT revision FROM tsp_portfolio WHERE portfolio_id=1" + (" FOR UPDATE" if lock else "")
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(503, "尚未初始化共享组合，请先核对迁移结果")
    return row["revision"]


def read_lots(cur):
    cur.execute(
        "SELECT lot_id AS id,symbol,buy_date,cost_price,qty,stop_pct,target_pct,remind_date,"
        "lead_days,version,risk_revision,created_at FROM tsp_lot "
        "WHERE portfolio_id=1 AND deleted_at IS NULL ORDER BY lot_id"
    )
    rows = list(cur.fetchall())
    for row in rows:
        for k in ("cost_price", "stop_pct", "target_pct"):
            row[k] = float(row[k])
        row["created_at"] = local(row["created_at"])
        for k in ("buy_date", "remind_date"):
            if row[k]:
                row[k] = row[k].isoformat()
    return rows


def risk_key(lot):
    return f"{lot['id']}:{lot['risk_revision']}"


def write_lot(cur, payload, key, expected, delete=False, importing=False):
    rev = revision(cur, lock=True)
    fingerprint = digest([payload, expected, delete])
    cur.execute(
        "SELECT request_hash,after_data FROM tsp_lot_change WHERE portfolio_id=1 AND request_id=%s",
        (key,),
    )
    replay = cur.fetchone()
    if replay:
        if replay["request_hash"] != fingerprint:
            raise HTTPException(409, "同一个请求标识不能用于不同操作")
        return json.loads(replay["after_data"])
    records = {p["id"]: p for p in read_lots(cur)}
    lot_id = payload.get("id") or "lot_" + secrets.token_hex(10)
    before = records.get(lot_id)
    if not importing and (delete or payload.get("id")):
        if not before or expected != before["version"]:
            raise HTTPException(409, "该批次已被其他设备修改或移除，请关闭编辑框并刷新")
    if importing and before:
        raise ValueError("批次 ID 重复")
    if delete:
        cur.execute(
            "UPDATE tsp_lot SET deleted_at=UTC_TIMESTAMP(6),version=version+1 "
            "WHERE portfolio_id=1 AND lot_id=%s",
            (lot_id,),
        )
        after = {**before, "deleted": True, "version": expected + 1}
        op = "delete"
    else:
        for field, digits in (("cost_price", 4), ("stop_pct", 6), ("target_pct", 6)):
            value = Decimal(str(payload[field]))
            if value != round(value, digits):
                raise HTTPException(422, "价格或幅度精度超出限制")
        if len({r["symbol"] for k, r in records.items() if k != lot_id} | {payload["symbol"]}) > 5:
            raise HTTPException(422, "轻量版最多监控 5 只股票")
        fields = (
            "symbol",
            "buy_date",
            "cost_price",
            "qty",
            "stop_pct",
            "target_pct",
            "remind_date",
            "lead_days",
        )
        values = tuple(payload[f] for f in fields)
        if before:
            reset = any(
                before[f] != payload[f]
                for f in fields
                if f not in {"qty", "lead_days", "remind_date"}
            )
            cur.execute(
                "UPDATE tsp_lot SET symbol=%s,buy_date=%s,cost_price=%s,qty=%s,stop_pct=%s,"
                "target_pct=%s,remind_date=%s,lead_days=%s,version=version+1,risk_revision=risk_revision+%s "
                "WHERE portfolio_id=1 AND lot_id=%s",
                (*values, int(reset), lot_id),
            )
            op = "edit"
        else:
            created = (
                utc(datetime.fromisoformat(payload["created_at"]))
                if importing and payload.get("created_at")
                else None
            )
            cur.execute(
                "INSERT INTO tsp_lot (portfolio_id,lot_id,symbol,buy_date,cost_price,qty,stop_pct,"
                "target_pct,remind_date,lead_days,created_at) VALUES (1,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                "COALESCE(%s,UTC_TIMESTAMP(6)))",
                (lot_id, *values, created),
            )
            op = "import" if importing else "create"
        after = next(r for r in read_lots(cur) if r["id"] == lot_id)
    cur.execute("UPDATE tsp_portfolio SET revision=revision+1 WHERE portfolio_id=1")
    cur.execute(
        "INSERT INTO tsp_lot_change (portfolio_id,revision,lot_id,request_id,request_hash,"
        "origin,operation,before_data,after_data) VALUES(1,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            rev + 1,
            lot_id,
            key,
            fingerprint,
            "migration" if importing else "api",
            op,
            encode(before) if before else None,
            encode(after),
        ),
    )
    return after


def latest(cur):
    cur.execute(
        "SELECT payload FROM tsp_research_report WHERE portfolio_id=1 "
        "ORDER BY as_of DESC,generated_at DESC LIMIT 1"
    )
    row = cur.fetchone()
    return json.loads(row["payload"]) if row else None


def put_report(cur, report, now):
    revision(cur, lock=True)
    data = report.model_dump(mode="json")
    if not accept_report(report, now, latest(cur)):
        return False
    cur.execute(
        "INSERT INTO tsp_research_report (portfolio_id,report_hash,as_of,generated_at,origin,payload) "
        "VALUES(1,%s,%s,%s,'research',%s)",
        (digest(data), report.as_of, utc(report.generated), encode(data)),
    )
    return True


def insert_event(cur, event, key):
    cur.execute(
        "INSERT INTO tsp_risk_event (portfolio_id,event_key,lot_id,symbol,occurred_at,state,label,note,delivery) "
        "VALUES(1,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            key,
            event["id"],
            event["symbol"],
            utc(datetime.fromisoformat(event["at"])),
            event["state"],
            event["label"],
            event["note"],
            event["delivery"],
        ),
    )


def put_state(cur, lot, state, number, now):
    cur.execute(
        "REPLACE INTO tsp_risk_state (portfolio_id,lot_id,risk_revision,state,active,transition_no,checked_at) "
        "VALUES(1,%s,%s,%s,%s,%s,%s)",
        (lot["id"], lot["risk_revision"], state["state"], state.get("active"), number, utc(now)),
    )


class SharedStore:
    def positions(self):
        with transaction() as cur:
            revision(cur)
            return read_lots(cur)

    def mutate(self, payload, request, delete=False):
        import re

        key = request.headers.get("Idempotency-Key", "")
        version = request.headers.get("X-Lot-Version", "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{12,80}", key):
            raise HTTPException(428, "请刷新并使用新版客户端")
        expected = int(version) if re.fullmatch(r"[0-9]{1,18}", version) else None
        with transaction() as cur:
            return write_lot(cur, payload, key, expected, delete)

    def report(self, now):
        with transaction() as cur:
            return present_report(latest(cur), now)

    def publish(self, report: Report, now):
        with transaction() as cur:
            return put_report(cur, report, now)

    def book(self):
        with transaction() as cur:
            revision(cur)
            cur.execute(
                "SELECT lot_id, risk_revision, state, active FROM tsp_risk_state WHERE portfolio_id=1"
            )
            states = {
                f"{r['lot_id']}:{r['risk_revision']}": {"state": r["state"], "active": r["active"]}
                for r in cur.fetchall()
            }
            cur.execute(
                "UPDATE tsp_risk_event SET delivery='投递结果未知' WHERE portfolio_id=1 AND delivery='待发送'"
            )
            cur.execute(
                "SELECT lot_id AS id,symbol,occurred_at,state,label,note,delivery FROM tsp_risk_event "
                "WHERE portfolio_id=1 AND archived_at IS NULL ORDER BY occurred_at DESC,event_id DESC LIMIT 80"
            )
            events = list(cur.fetchall())
            for e in events:
                e["at"] = local(e.pop("occurred_at"))
            return {"states": states, "events": events}

    def transition(self, positions, states, events, now):
        with transaction() as cur:
            revision(cur, lock=True)
            if positions != read_lots(cur):
                return None
            cur.execute("SELECT lot_id,transition_no FROM tsp_risk_state WHERE portfolio_id=1")
            counts = {r["lot_id"]: r["transition_no"] for r in cur.fetchall()}
            changed = {e["id"]: e for e in events}
            keys = []
            for lot in positions:
                state = states.get(risk_key(lot))
                if not state:
                    continue
                number = counts.get(lot["id"], 0)
                event = changed.get(lot["id"])
                if event:
                    number += 1
                    key = digest([risk_key(lot), number])
                    insert_event(cur, event, key)
                    keys.append(key)
                put_state(cur, lot, state, number, now)
            return keys

    def delivered(self, keys, result):
        with transaction() as cur:
            cur.executemany(
                "UPDATE tsp_risk_event SET delivery=%s WHERE portfolio_id=1 AND event_key=%s",
                [(result, k) for k in keys],
            )
