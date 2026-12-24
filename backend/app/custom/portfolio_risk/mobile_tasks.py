"""Persistent job queue for the single cloud portfolio worker."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.market_time import cn_now

from . import cloud_indicators, mobile_ai
from .daily_indicators import _is_session
from .shared import digest, encode, local, revision, transaction, utc

logger = logging.getLogger(__name__)
_MAX_ACTIVE = 10
_MAX_DAILY_ATTEMPTS = 3


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["review"]


class Analysis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["analysis"]
    ask: mobile_ai.Ask


RequestBody = Annotated[Review | Analysis, Field(discriminator="kind")]

_PUBLIC_FIELDS = (
    "task_id,kind,status,payload,result,message,schedule_day,created_at,started_at,finished_at"
)


def present(row):
    payload = json.loads(row["payload"])
    return {
        "id": str(row["task_id"]), "kind": row["kind"], "status": row["status"],
        "symbol": payload.get("symbol"), "topic": payload.get("topic"),
        "schedule_day": row["schedule_day"].isoformat() if row["schedule_day"] else None,
        "result": json.loads(row["result"]) if row["result"] else None,
        "message": row["message"],
        **{key: local(row[key]) if row[key] else None for key in ("created_at", "started_at", "finished_at")},
    }


def recent():
    with transaction() as cur:
        cur.execute(
            f"SELECT {_PUBLIC_FIELDS} FROM tsp_mobile_task WHERE portfolio_id=1 "
            "ORDER BY (status IN ('queued','running')) DESC,task_id DESC LIMIT 30"
        )
        return {"tasks": [present(row) for row in cur.fetchall()]}


def enqueue(body: Review | Analysis, now):
    payload = body.ask.model_dump(mode="json") if isinstance(body, Analysis) else {}
    request_hash = digest(payload)
    with transaction() as cur:
        revision(cur, lock=True)
        cur.execute(
            f"SELECT {_PUBLIC_FIELDS} FROM tsp_mobile_task WHERE portfolio_id=1 AND kind=%s "
            "AND request_hash=%s AND status IN ('queued','running') LIMIT 1",
            (body.kind, request_hash),
        )
        if row := cur.fetchone():
            return present(row)
        cur.execute("SELECT COUNT(*) AS total FROM tsp_mobile_task WHERE portfolio_id=1 AND status IN ('queued','running')")
        if cur.fetchone()["total"] >= _MAX_ACTIVE:
            raise HTTPException(429, "待执行任务较多，请等前面的任务完成")
        stamp = utc(now)
        cur.execute(
            "INSERT INTO tsp_mobile_task (portfolio_id,kind,status,payload,request_hash,created_at,available_at) "
            "VALUES(1,%s,'queued',%s,%s,%s,%s)", (body.kind, encode(payload), request_hash, stamp, stamp),
        )
        cur.execute(f"SELECT {_PUBLIC_FIELDS} FROM tsp_mobile_task WHERE task_id=%s", (cur.lastrowid,))
        return present(cur.fetchone())


def schedule(now):
    if now.time() < cloud_indicators.READY_AT or not _is_session(now.date()):
        return
    with transaction() as cur:
        stamp = utc(now)
        cur.execute(
            "INSERT INTO tsp_mobile_task (portfolio_id,kind,status,payload,schedule_day,created_at,available_at) "
            "SELECT 1,'daily_indicators','queued',JSON_OBJECT(),%s,%s,%s FROM DUAL "
            "WHERE EXISTS (SELECT 1 FROM tsp_lot WHERE portfolio_id=1 AND deleted_at IS NULL) "
            "ON DUPLICATE KEY UPDATE task_id=task_id", (now.date(), stamp, stamp),
        )


def claim(now):
    with transaction() as cur:
        stamp = utc(now)
        cur.execute(
            "SELECT task_id,kind,payload,schedule_day,attempts FROM tsp_mobile_task WHERE portfolio_id=1 "
            "AND status='queued' AND available_at<=%s ORDER BY available_at,task_id LIMIT 1 FOR UPDATE",
            (stamp,),
        )
        job = cur.fetchone()
        if job:
            job["attempts"] += 1
            cur.execute(
                "UPDATE tsp_mobile_task SET status='running',started_at=%s,attempts=%s,message='' WHERE task_id=%s",
                (stamp, job["attempts"], job["task_id"]),
            )
        return job


def recover(now):
    with transaction() as cur:
        cur.execute(
            "UPDATE tsp_mobile_task SET status='queued',available_at=%s,message='服务已重启，等待重新核验' "
            "WHERE portfolio_id=1 AND status='running' AND kind='daily_indicators' AND schedule_day=%s",
            (utc(now), now.date()),
        )
        cur.execute(
            "UPDATE tsp_mobile_task SET status='failed',finished_at=%s,message='服务重启中断了任务，请重新提交' "
            "WHERE portfolio_id=1 AND status='running'", (utc(now),),
        )
        # Recover today's one-shot failures from the previous image, without replaying old dates.
        cur.execute(
            "UPDATE tsp_mobile_task SET status='queued',available_at=%s,finished_at=NULL,message='服务已更新，等待重新核验' "
            "WHERE portfolio_id=1 AND status='failed' AND kind='daily_indicators' AND schedule_day=%s "
            "AND attempts=1 AND result IS NULL AND message='任务执行失败，请稍后重试'",
            (utc(now), now.date()),
        )


def finish(job, now, *, result=None, message="", failed=False, retry_at=None, report=None):
    with transaction() as cur:
        cur.execute("SELECT status FROM tsp_mobile_task WHERE portfolio_id=1 AND task_id=%s FOR UPDATE", (job["task_id"],))
        current = cur.fetchone()
        if not current or current["status"] != "running":
            return
        if report is not None:
            ask, analysis = report
            saved = mobile_ai.insert_report(cur, ask, analysis, now)
            result = {"report_id": saved["id"], "name": saved["name"]}
        cur.execute(
            "UPDATE tsp_mobile_task SET status=%s,result=%s,message=%s,finished_at=%s,available_at=%s "
            "WHERE portfolio_id=1 AND task_id=%s AND status='running'",
            ("queued" if retry_at else "failed" if failed else "succeeded",
             encode(result) if result is not None else None, message,
             None if retry_at else utc(now), utc(retry_at or now), job["task_id"]),
        )


class MobileTasks:
    def __init__(self, monitor, clock=None):
        self.monitor = monitor
        self.clock = clock or cn_now
        self.model_slot = asyncio.Lock()
        self.wake = asyncio.Event()

    async def run(self):
        recovered = False
        next_schedule = None
        completion = None
        while True:
            self.wake.clear()
            try:
                now = self.clock()
                if not recovered:
                    await run_in_threadpool(recover, now)
                    recovered = True
                if completion is not None:
                    await run_in_threadpool(finish, job, completed_at, **completion)
                    completion = None
                if next_schedule is None or now >= next_schedule:
                    await run_in_threadpool(schedule, now)
                    next_schedule = now + timedelta(seconds=30)
                job = await run_in_threadpool(claim, now)
                if job:
                    completion = await self.execute(job)
                    completed_at = self.clock()
                    continue
            except Exception:  # Queue needs to survive temporary MySQL downtime.
                logger.warning("手机任务队列暂不可用，稍后重试")
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=5)
            except TimeoutError:
                pass

    async def execute(self, job):
        try:
            if job["kind"] == "analysis":
                ask = mobile_ai.Ask.model_validate_json(job["payload"])
                async with self.model_slot:
                    analysis = await mobile_ai.analyze(ask, self.monitor, self.clock())
                return {"report": (ask, analysis)}
            if job["kind"] == "review":
                result = await asyncio.wait_for(self.review(), timeout=60)
                return {"result": result}
            symbols = sorted({lot["symbol"] for lot in await run_in_threadpool(self.monitor.store.positions)})
            result = await run_in_threadpool(cloud_indicators.refresh, symbols, job["schedule_day"], self.clock())
            missing = len(result["missing"])
            retry_at = self.clock() + timedelta(minutes=5)
            retry = missing and job["attempts"] < _MAX_DAILY_ATTEMPTS and retry_at.date() == job["schedule_day"]
            message = f"{missing} 只待核验"
            if retry:
                message += "，5 分钟后重试"
            return {"result": result, "message": message if missing else "",
                    "failed": bool(missing and not result["updated"]), "retry_at": retry_at if retry else None}
        except TimeoutError:
            return {"failed": True, "message": "持仓复核超时，请稍后重试"}
        except HTTPException as exc:
            return {"failed": True, "message": str(exc.detail)[:255]}
        except Exception as exc:
            if job["kind"] == "daily_indicators":
                if isinstance(exc, ModuleNotFoundError):
                    logger.error("盘后指标模块缺少依赖 %s，任务编号 %s", exc.name, job["task_id"])
                    return {"failed": True, "message": "云端指标运行环境缺少依赖，请更新服务"}
                logger.warning("盘后指标任务失败（%s），任务编号 %s", type(exc).__name__, job["task_id"])
                return {"failed": True, "message": "盘后指标计算失败，请检查服务日志"}
            logger.warning("手机任务执行失败（%s），任务编号 %s", type(exc).__name__, job["task_id"])
            return {"failed": True, "message": "任务执行失败，请稍后重试"}

    async def review(self):
        requested_at = self.clock()
        self.monitor.wake.set()
        while True:
            with self.monitor.lock:
                checked = self.monitor.at
            if checked and checked >= requested_at:
                snapshot = await run_in_threadpool(self.monitor.snapshot, self.clock())
                if snapshot["checked_at"] and not snapshot["issue"] and datetime.fromisoformat(snapshot["checked_at"]) >= requested_at:
                    rows = [
                        {"symbol": row["lot"]["symbol"], **{key: row.get(key) for key in ("name", "state", "label", "as_of", "note")}}
                        for row in snapshot["rows"]
                    ]
                    return {"checked_at": snapshot["checked_at"], "rows": rows}
            await asyncio.sleep(0.5)
