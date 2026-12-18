"""Versioned, small screening results shared by the PC publisher and the cloud."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.market_time import CN_TZ

from .mobile_store import insert_signal
from .shared import digest, encode, local, revision, transaction, utc

CATALOG = {
    "custom_swing_ma20_v1": ("基础波段 V1", "trend"),
    "swing_selection_v2": ("趋势质量 V2", "trend"),
    "swing_environment_d": ("环境过滤 D", "trend"),
    "oversold_bounce": ("超跌反弹", "reversal"),
    "research_double_golden_5_20_v1": ("当日双金叉", "trend"),
    "research_turtle_20_10_v1": ("海龟突破 20/10", "breakout"),
    "pullback_to_support": ("缩量回踩", "reversal"),
    "boll_breakout": ("布林放量突破", "breakout"),
}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Pick(Contract):
    symbol: str = Field(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")
    name: str = Field(default="", max_length=60)
    score: float | None = None
    reason: str = Field(min_length=1, max_length=600)


class Batch(Contract):
    strategy_id: str = Field(max_length=80)
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    rules: str = Field(min_length=1, max_length=600)
    picks: list[Pick] = Field(max_length=5)
    run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{10,32}$")

    @model_validator(mode="after")
    def valid_selection(self):
        if self.strategy_id not in CATALOG or len({row.symbol for row in self.picks}) != len(self.picks):
            raise ValueError("策略编号无效或候选重复")
        return self


class Publish(Contract):
    schema_version: Literal[1] = 1
    as_of: date
    generated_at: datetime
    batches: list[Batch] = Field(min_length=1, max_length=len(CATALOG))

    @model_validator(mode="after")
    def check(self):
        if self.generated_at.utcoffset() is None or len({b.strategy_id for b in self.batches}) != len(self.batches):
            raise ValueError("发布时间必须含时区且策略不得重复")
        return self


def latest_selections():
    with transaction() as cur:
        cur.execute(
            "SELECT batch_id,strategy_id,as_of,generated_at,payload FROM ("
            "SELECT *,ROW_NUMBER() OVER(PARTITION BY strategy_id ORDER BY as_of DESC,generated_at DESC,batch_id DESC) AS rn "
            "FROM tsp_selection_batch WHERE portfolio_id=1"
            ") recent WHERE rn=1"
        )
        batches = {
            row["strategy_id"]: {
                **json.loads(row["payload"]), "batch_id": str(row["batch_id"]),
                "as_of": row["as_of"].isoformat(), "generated_at": local(row["generated_at"]),
            }
            for row in cur.fetchall()
        }
    return [{"id": sid, "name": label, "group": group, "latest": batches.get(sid)}
            for sid, (label, group) in CATALOG.items()]


def publish_selections(value, now):
    generated = value.generated_at.astimezone(CN_TZ)
    if (
        generated > now + timedelta(minutes=5)
        or value.as_of > generated.date()
        or value.as_of.weekday() >= 5
        or (value.as_of == generated.date() and generated.time() < time(15, 15))
    ):
        raise HTTPException(422, "选股批次必须使用已收盘交易日")
    outcomes, events = {}, []
    with transaction() as cur:
        revision(cur, lock=True)
        for batch in value.batches:
            data = batch.model_dump(mode="json")
            cur.execute(
                "SELECT as_of,generated_at,payload FROM tsp_selection_batch WHERE portfolio_id=1 AND strategy_id=%s "
                "ORDER BY as_of DESC,generated_at DESC,batch_id DESC LIMIT 1", (batch.strategy_id,),
            )
            previous = cur.fetchone()
            if previous and (value.as_of, utc(generated)) < (previous["as_of"], previous["generated_at"]):
                outcomes[batch.strategy_id] = "older"
                continue
            if batch.run_id:
                cur.execute(
                    "SELECT run_id FROM tsp_backtest_run WHERE portfolio_id=1 AND run_id=%s AND strategy_id=%s",
                    (batch.run_id, batch.strategy_id),
                )
                if not cur.fetchone():
                    raise HTTPException(422, "所关联的回测不存在或策略不一致")
            cur.execute(
                "INSERT IGNORE INTO tsp_selection_batch "
                "(portfolio_id,strategy_id,as_of,generated_at,payload_hash,payload) VALUES(1,%s,%s,%s,%s,%s)",
                (batch.strategy_id, value.as_of, utc(generated), digest(data), encode(data)),
            )
            created = cur.rowcount == 1
            outcomes[batch.strategy_id] = "published" if created else "unchanged"
            if not created or value.as_of != now.date():
                continue
            label = CATALOG[batch.strategy_id][0]
            already = {p["symbol"] for p in json.loads(previous["payload"])["picks"]} if previous else set()
            for rank, pick in enumerate(batch.picks, start=1):
                if pick.symbol in already:
                    continue
                event = insert_signal(
                    cur, "strategy", pick.symbol, now, [batch.strategy_id, value.as_of.isoformat(), pick.symbol],
                    {"title": f"{label} · 新入选第 {rank} 名", "note": pick.reason, "name": pick.name,
                     "strategy_id": batch.strategy_id},
                )
                if event:
                    events.append(event)
    return outcomes, events
