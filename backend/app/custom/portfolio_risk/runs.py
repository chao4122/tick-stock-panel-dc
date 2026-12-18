"""Authenticated result archive. Raw quote partitions stay on the PC."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from .client import ROOT
from .mobile_selection import CATALOG
from .shared import digest, encode, local, revision, transaction


def archive(data):
    run_id = data.get("run_id")
    evidence = data.get("evidence")
    if (
        not isinstance(run_id, str)
        or not re.fullmatch("[0-9a-f]{10,32}", run_id)
        or not isinstance(evidence, dict)
        or evidence.get("run_id") != run_id
        or evidence.get("schema_version") != 1
        or not isinstance(evidence.get("result_summary"), dict)
        or not isinstance(evidence.get("config"), dict)
    ):
        raise HTTPException(422, "回测编号或结果格式无效")
    strategy = evidence["config"].get("strategy_id")
    if not isinstance(strategy, str) or not 0 < len(strategy) <= 160:
        raise HTTPException(422, "缺少策略编号")
    with transaction() as cur:
        revision(cur, lock=True)
        cur.execute(
            "SELECT payload_hash FROM tsp_backtest_run WHERE portfolio_id=1 AND run_id=%s",
            (run_id,),
        )
        prior = cur.fetchone()
        fingerprint = digest(data)
        if prior and prior["payload_hash"] != fingerprint:
            raise HTTPException(409, "回测编号冲突，已保留原记录")
        if not prior:
            cur.execute(
                "INSERT INTO tsp_backtest_run (portfolio_id,run_id,strategy_id,summary,payload_hash,payload) "
                "VALUES(1,%s,%s,%s,%s,%s)",
                (run_id, strategy, encode(evidence["result_summary"]), fingerprint, encode(data)),
            )
        return {"run_id": run_id, "created": not prior}


def routes(cloud: bool):
    router = APIRouter()

    if cloud:

        @router.post("/runs")
        async def upload_run(request: Request):
            if not request.app.state.portfolio_risk.store:
                raise HTTPException(503, "未开启共享存储")
            buf = bytearray()
            async for part in request.stream():
                if len(buf) + len(part) > 12 * 1024 * 1024:
                    raise HTTPException(413, "回测报告超过 12 MiB")
                buf.extend(part)
            try:
                obj = json.loads(buf)
                if not isinstance(obj, dict):
                    raise ValueError
                return await run_in_threadpool(archive, obj)
            except (ValueError, RecursionError):
                raise HTTPException(422, "无法解析回测报告") from None

    @router.get("/runs")
    def history(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        if not cloud:
            remote = getattr(request.app.state, "shared_portfolio", None)
            return remote.call(ROOT + "/runs") if remote else {"runs": []}
        with transaction() as cur:
            cur.execute(
                "SELECT run_id,strategy_id,summary,created_at,"
                "CASE WHEN strategy_id IN %s THEN NULL "
                "ELSE JSON_UNQUOTE(JSON_EXTRACT(payload,'$.strategy_info.name')) END AS archived_name "
                "FROM tsp_backtest_run WHERE portfolio_id=1 ORDER BY created_at DESC LIMIT 30",
                (tuple(CATALOG),),
            )
            history = []
            for row in cur.fetchall():
                strategy = CATALOG.get(row["strategy_id"])
                archived_name = row.pop("archived_name")
                name = archived_name.strip() if isinstance(archived_name, str) else ""
                history.append({
                    **row, "created_at": local(row["created_at"]), "summary": json.loads(row["summary"]),
                    "strategy_name": strategy[0] if strategy else (name or None),
                })
            return {"runs": history}

    @router.get("/runs/{run_id}")
    def result(run_id: str, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        if not re.fullmatch("[0-9a-f]{10,32}", run_id):
            raise HTTPException(400, "无效的回测编号")
        if not cloud:
            remote = getattr(request.app.state, "shared_portfolio", None)
            if not remote:
                raise HTTPException(404, "未开启共享存储")
            return remote.call(ROOT + "/runs/" + run_id)
        with transaction() as cur:
            cur.execute(
                "SELECT payload FROM tsp_backtest_run WHERE portfolio_id=1 AND run_id=%s", (run_id,)
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "找不到云端回测结果")
            return json.loads(row["payload"])

    return router
