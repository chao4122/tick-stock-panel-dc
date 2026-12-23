"""Shared execution journal. Confirmed fills are the only lifecycle writes to lots."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.market_time import CN_TZ
from app.price_limits import is_a_share_stock_symbol

from .daily_indicators import _is_session
from .shared import digest, encode, read_lots, revision, transaction, utc, write_lot


def ordinary_stock(symbol):
    if not is_a_share_stock_symbol(symbol):
        raise ValueError("持仓生命周期目前只适用普通 A 股")
    return symbol


Symbol = Annotated[str, Field(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$"), AfterValidator(ordinary_stock)]
Money = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=4)]
Price = Annotated[Decimal, Field(gt=0, le=1_000_000, decimal_places=4)]
Percent = Annotated[Decimal, Field(gt=0, le=100, decimal_places=6)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Budget(Contract):
    equity: Money
    cash: Money
    single_pct: Percent
    risk: Money
    reduce_pct: Percent
    chase_pct: Percent
    pc_candidates: bool = True
    revision: int = Field(ge=0)

    @model_validator(mode="after")
    def check(self):
        if not self.equity or not self.risk or self.chase_pct > 10:
            raise ValueError("请填写正数资金与风险预算，追价上限最多 10%")
        return self


class Watch(Contract):
    symbol: Symbol
    floor: Price
    ceiling: Price
    stop: Price
    through: date
    batch_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,18}$")
    strategy_id: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def check(self):
        if not self.stop < self.floor <= self.ceiling:
            raise ValueError("止损价须低于进场价下限，区间上下限须有效")
        if bool(self.batch_id) != bool(self.strategy_id):
            raise ValueError("PC 候选须带策略及批次")
        return self


class Fill(Contract):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{12,75}$")
    revision: int = Field(ge=0)
    symbol: Symbol
    side: Literal["buy", "sell"]
    qty: int = Field(gt=0, le=1_000_000_000)
    price: Price
    fee: Money
    at: datetime
    stop_pct: Percent | None = None
    signal_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,18}$")

    @model_validator(mode="after")
    def check(self):
        if self.at.utcoffset() is None:
            raise ValueError("成交时间须带时区")
        if self.side == "buy" and (self.stop_pct is None or self.stop_pct >= 100):
            raise ValueError("请填写有效的买入批次止损比例")
        return self


def read_config(cur):
    cur.execute("SELECT payload FROM tsp_trade_config WHERE portfolio_id=1")
    row = cur.fetchone()
    return json.loads(row["payload"]) if row else None


def put_config(cur, config):
    cur.execute(
        "INSERT INTO tsp_trade_config (portfolio_id,payload) VALUES(1,%s) "
        "AS incoming ON DUPLICATE KEY UPDATE payload=incoming.payload", (encode(config),),
    )


def save_budget(body):
    with transaction() as cur:
        current = revision(cur, lock=True)
        if body.revision != current:
            raise HTTPException(409, "组合已变化，请刷新后核对资金")
        put_config(cur, body.model_dump(mode="json", exclude={"revision"}))
        cur.execute("UPDATE tsp_portfolio SET revision=revision+1 WHERE portfolio_id=1")


def read_plans(cur, day=None):
    cur.execute("SELECT payload FROM tsp_trade_watch WHERE portfolio_id=1 ORDER BY symbol")
    plans = [json.loads(row["payload"]) for row in cur.fetchall()]
    return plans if day is None else [plan for plan in plans if plan["through"] >= str(day)]


def save_watch(body, now):
    if body.through < now.date() or not _is_session(body.through):
        raise HTTPException(422, "请选择仍有效的观察到期交易日")
    with transaction() as cur:
        revision(cur, lock=True)
        if body.batch_id:
            cur.execute(
                "SELECT payload FROM tsp_selection_batch WHERE portfolio_id=1 AND batch_id=%s AND strategy_id=%s",
                (int(body.batch_id), body.strategy_id),
            )
            row = cur.fetchone()
            if not row or not any(p["symbol"] == body.symbol for p in json.loads(row["payload"])["picks"]):
                raise HTTPException(422, "该股票不在所选 PC 策略批次中")
        plans = read_plans(cur, now.date())
        if sum(p["symbol"] != body.symbol for p in plans) >= 5:
            raise HTTPException(422, "最多同时启用 5 个手动观察计划")
        put = body.model_dump(mode="json")
        cur.execute(
            "INSERT INTO tsp_trade_watch (portfolio_id,symbol,payload) VALUES(1,%s,%s) "
            "AS incoming ON DUPLICATE KEY UPDATE payload=incoming.payload", (body.symbol, encode(put)),
        )
        cur.execute("UPDATE tsp_portfolio SET revision=revision+1 WHERE portfolio_id=1")


def remove_watch(symbol):
    with transaction() as cur:
        revision(cur, lock=True)
        cur.execute("DELETE FROM tsp_trade_watch WHERE portfolio_id=1 AND symbol=%s", (symbol,))
        if cur.rowcount:
            cur.execute("UPDATE tsp_portfolio SET revision=revision+1 WHERE portfolio_id=1")


def ignore_signal(signal_id):
    with transaction() as cur:
        revision(cur, lock=True)
        cur.execute(
            "UPDATE tsp_mobile_signal SET payload=JSON_SET(payload,'$.ignored',TRUE,'$.invalid_reason','已忽略') "
            "WHERE portfolio_id=1 AND signal_id=%s AND kind='trade'", (signal_id,),
        )


def lots_by_symbol(rows):
    result = defaultdict(list)
    for row in rows:
        result[row["symbol"]].append(row)
    return result


def quantity(rows):
    return sum(row["qty"] for row in rows)


def sellable(rows, day):
    return sorted((r for r in rows if r["buy_date"] < str(day)), key=lambda r: (r["buy_date"], r["created_at"], r["id"]))


def open_cycle(cur, symbol):
    cur.execute(
        "SELECT cycle_id FROM tsp_trade_cycle WHERE portfolio_id=1 AND symbol=%s AND closed_on IS NULL",
        (symbol,),
    )
    return cur.fetchone()


def locate_signal(cur, body):
    if body.signal_id is None:
        return {}
    cur.execute(
        "SELECT symbol,payload FROM tsp_mobile_signal WHERE portfolio_id=1 AND kind='trade' AND signal_id=%s",
        (int(body.signal_id),),
    )
    row = cur.fetchone()
    expected = ("entry", "add") if body.side == "buy" else ("reduce", "exit")
    payload = json.loads(row["payload"]) if row else {}
    if not row or row["symbol"] != body.symbol or payload["action"] not in expected:
        raise HTTPException(422, "信号与实际成交方向不匹配")
    return payload


def buy_fees(cur, cycle_id):
    cur.execute(
        "SELECT payload FROM tsp_trade_fill WHERE portfolio_id=1 AND cycle_id=%s "
        "AND JSON_UNQUOTE(JSON_EXTRACT(payload,'$.action')) IN ('entry','add')", (cycle_id,),
    )
    result = {}
    for row in cur.fetchall():
        data = json.loads(row["payload"])
        result[data["allocations"][0]["lot_id"]] = Decimal(data["fee"]) / data["qty"]
    return result


def record(body, now):
    at = body.at.astimezone(CN_TZ)
    payload = body.model_dump(mode="json")
    fingerprint = digest(payload)
    with transaction() as cur:
        current = revision(cur, lock=True)
        cur.execute("SELECT request_hash,payload FROM tsp_trade_fill WHERE portfolio_id=1 AND request_id=%s", (body.request_id,))
        if stored := cur.fetchone():
            if stored["request_hash"] != fingerprint:
                raise HTTPException(409, "此请求已登记，请刷新成交记录")
            return json.loads(stored["payload"])
        if at > now or not _is_session(at.date()):
            raise HTTPException(422, "成交时间应为已发生的交易日")
        if current != body.revision:
            raise HTTPException(409, "持仓或资金设定已变化，请刷新后确认")
        signal = locate_signal(cur, body)
        rows = lots_by_symbol(read_lots(cur))[body.symbol]
        existing = quantity(rows)
        eligible = sellable(rows, at.date())
        affected = set(signal.get("lot_ids", ()))
        if affected:
            eligible.sort(key=lambda lot: lot["id"] not in affected)
        if body.side == "sell" and (body.qty > quantity(eligible) or any(r["buy_date"] > str(at.date()) for r in rows)):
            raise HTTPException(422, "该日期可卖份额不足，或已有更晚的买入批次")
        cur.execute(
            "SELECT MAX(f.traded_at) AS latest FROM tsp_trade_fill f JOIN tsp_trade_cycle c ON c.cycle_id=f.cycle_id "
            "WHERE f.portfolio_id=1 AND c.symbol=%s", (body.symbol,),
        )
        latest = cur.fetchone()["latest"]
        if latest and utc(at) < latest:
            raise HTTPException(409, "请按时间顺序登记该股票的成交")
        cycle = open_cycle(cur, body.symbol)
        if cycle:
            cycle_id = cycle["cycle_id"]
        else:
            opened = min((row["buy_date"] for row in rows), default=str(at.date()))
            cur.execute(
                "INSERT INTO tsp_trade_cycle (portfolio_id,symbol,opened_on,baseline) VALUES(1,%s,%s,%s)",
                (body.symbol, opened, encode(rows)),
            )
            cycle_id = cur.lastrowid

        allocations = []
        realized = None
        from_baseline = False
        if body.side == "buy":
            item = write_lot(cur, {
                "symbol": body.symbol, "buy_date": str(at.date()), "cost_price": float(body.price), "qty": body.qty,
                "stop_pct": float(body.stop_pct), "target_pct": 0, "remind_date": None, "lead_days": 1,
            }, "fill:" + digest([body.request_id, "buy"]).hex(), None, from_trade=True)
            allocations.append({"lot_id": item["id"], "qty": body.qty, "cost": str(body.price)})
            remaining = existing + body.qty
            action = "add" if existing else "entry"
        else:
            pending = body.qty
            fees_in = buy_fees(cur, cycle_id)
            realized = -body.fee
            for item in eligible:
                taken = min(pending, item["qty"])
                rest = item["qty"] - taken
                write_lot(cur, {**item, "qty": rest}, "fill:" + digest([body.request_id, item["id"]]).hex(),
                          item["version"], delete=not rest, from_trade=True)
                allocations.append({"lot_id": item["id"], "qty": taken, "cost": str(item["cost_price"])})
                from_baseline = from_baseline or item["id"] not in fees_in
                realized += (body.price - Decimal(str(item["cost_price"])) - fees_in.get(item["id"], 0)) * taken
                pending -= taken
                if not pending:
                    break
            remaining = existing - body.qty
            action = "reduce" if remaining else "exit"
            if not remaining:
                cur.execute("UPDATE tsp_trade_cycle SET closed_on=%s WHERE cycle_id=%s", (at.date(), cycle_id))

        value = body.price * body.qty
        config = read_config(cur)
        if config:
            change = value if body.side == "sell" else -value
            config["cash"] = str(Decimal(config["cash"]) + change - body.fee)
            put_config(cur, config)
        result = {"symbol": body.symbol, "at": at.isoformat(), "action": action, "qty": body.qty,
                  "price": str(body.price), "fee": str(body.fee), "allocations": allocations,
                  "remaining": remaining, "cycle_id": str(cycle_id), "signal_id": body.signal_id,
                  "realized": str(round(realized, 4)) if realized is not None else None,
                  "from_baseline": from_baseline}
        cur.execute(
            "INSERT INTO tsp_trade_fill (cycle_id,portfolio_id,request_id,request_hash,traded_at,payload) "
            "VALUES(%s,1,%s,%s,%s,%s)", (cycle_id, body.request_id, fingerprint, utc(at), encode(result)),
        )
        cur.execute(
            "UPDATE tsp_mobile_signal e JOIN tsp_trade_signal_state s "
            "ON s.portfolio_id=e.portfolio_id AND e.signal_id=JSON_EXTRACT(s.payload,'$.id') "
            "SET e.payload=JSON_SET(e.payload,'$.invalid_reason','已有新成交，请复核剩余数量') "
            "WHERE e.portfolio_id=1 AND s.symbol=%s AND e.kind='trade' "
            "AND NOT JSON_CONTAINS_PATH(e.payload,'one','$.ignored')", (body.symbol,),
        )
        return result


def overview(now):
    with transaction() as cur:
        version = revision(cur)
        config = read_config(cur)
        watch = read_plans(cur)
        grouped = lots_by_symbol(read_lots(cur))
        cur.execute(
            "SELECT cycle_id,symbol,opened_on,closed_on,baseline FROM tsp_trade_cycle "
            "WHERE portfolio_id=1 ORDER BY cycle_id DESC LIMIT 40"
        )
        cycles = [
            {"id": str(r["cycle_id"]), "symbol": r["symbol"], "opened_on": str(r["opened_on"]),
             "closed_on": str(r["closed_on"]) if r["closed_on"] else None, "baseline": json.loads(r["baseline"])}
            for r in cur.fetchall()
        ]
        cur.execute("SELECT fill_id,payload FROM tsp_trade_fill WHERE portfolio_id=1 ORDER BY fill_id DESC LIMIT 80")
        fills = [{"id": str(r["fill_id"]), **json.loads(r["payload"])} for r in cur.fetchall()]
    return {
        "revision": version, "config": config, "watch": watch, "cycles": cycles, "fills": fills,
        "positions": [
            {"symbol": symbol, "qty": quantity(rows),
             "sellable": quantity(sellable(rows, now.date())) if _is_session(now.date()) else 0,
             "cost": round(sum(r["cost_price"] * r["qty"] for r in rows) / quantity(rows), 4)}
            for symbol, rows in sorted(grouped.items()) if is_a_share_stock_symbol(symbol)
        ],
    }
