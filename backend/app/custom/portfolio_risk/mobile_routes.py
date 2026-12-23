"""Mobile routes hosted by the existing authenticated portfolio service."""

import asyncio
from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app.market_time import cn_now

from . import daily_indicators, lifecycle, mobile_ai, mobile_selection, mobile_store, mobile_tasks


def cloud_worker(request):
    worker = getattr(request.app.state, "portfolio_risk", None)
    if worker is None or getattr(worker, "store", None) is None:
        raise HTTPException(503, "手机看板需要云端共享存储")
    return worker


def mobile_routes():
    router = APIRouter()
    fallback_slot = asyncio.Lock()

    def tasks_worker(request):
        cloud_worker(request)
        runner = getattr(request.app.state, "portfolio_tasks", None)
        if runner is None:
            raise HTTPException(503, "任务中心需要启用云端任务服务")
        return runner

    def model_slot(request):
        runner = getattr(request.app.state, "portfolio_tasks", None)
        return runner.model_slot if runner is not None else fallback_slot

    @router.get("/trades")
    def trades(request: Request, response: Response):
        cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        return lifecycle.overview(cn_now())

    @router.put("/trades/budget")
    def trade_budget(body: lifecycle.Budget, request: Request):
        cloud_worker(request)
        lifecycle.save_budget(body)
        return {"ok": True}

    @router.put("/trades/watch")
    def trade_watch(body: lifecycle.Watch, request: Request):
        cloud_worker(request)
        lifecycle.save_watch(body, cn_now())
        return {"ok": True}

    @router.delete("/trades/watch/{symbol}")
    def remove_watch(symbol: lifecycle.Symbol, request: Request):
        cloud_worker(request)
        lifecycle.remove_watch(symbol)
        return {"ok": True}

    @router.post("/trades/fills")
    def trade_fill(body: lifecycle.Fill, request: Request):
        worker = cloud_worker(request)
        result = lifecycle.record(body, cn_now())
        worker.wake.set()
        return result

    @router.post("/trades/signals/{signal_id}/ignore")
    def ignore_trade(signal_id: Annotated[int, Path(ge=1, le=2**64 - 1)], request: Request):
        cloud_worker(request)
        lifecycle.ignore_signal(signal_id)
        return {"ok": True}

    @router.get("/tasks")
    def list_tasks(request: Request, response: Response):
        tasks_worker(request)
        response.headers["Cache-Control"] = "no-store"
        return mobile_tasks.recent()

    @router.post("/tasks", status_code=202)
    async def create_task(body: mobile_tasks.RequestBody, request: Request, response: Response):
        runner = tasks_worker(request)
        response.headers["Cache-Control"] = "no-store"
        job = await run_in_threadpool(mobile_tasks.enqueue, body, cn_now())
        runner.wake.set()
        return job

    @router.get("/signals")
    def list_signals(request: Request, response: Response, kind: mobile_store.SignalKind | None = None, unread: bool = False):
        cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        watch = getattr(request.app.state, "portfolio_minute_watch", None)
        return {"signals": mobile_store.signals(kind, unread),
                "minute_status": watch.status if watch else "当前未启用分钟异动"}

    @router.post("/signals/read")
    def read_signals(body: mobile_store.ReadSignals, request: Request):
        cloud_worker(request)
        mobile_store.mark_read(body.keys())
        return {"ok": True}

    @router.get("/signals/preferences")
    def get_preferences(request: Request, response: Response):
        worker = cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        return {"preferences": mobile_store.preferences(), "channel": worker.channel}

    @router.put("/signals/preferences")
    def update_preferences(body: mobile_store.Preferences, request: Request):
        worker = cloud_worker(request)
        return {"preferences": mobile_store.save_preferences(body), "channel": worker.channel}

    @router.get("/selections")
    def selections(request: Request, response: Response):
        cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        return {"strategies": mobile_selection.latest_selections()}

    @router.post("/selections")
    def publish(body: mobile_selection.Publish, request: Request):
        worker = cloud_worker(request)
        outcomes, events = mobile_selection.publish_selections(body, cn_now())
        # A notification failure does not change the already committed selection batch.
        with suppress(HTTPException):
            mobile_store.deliver_signals(worker.send, "strategy", events)
        return {"outcomes": outcomes}

    @router.get("/ai/config")
    def ai_config(request: Request, response: Response):
        cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        return mobile_ai.status()

    @router.put("/ai/config")
    async def save_model(request: Request):
        cloud_worker(request)
        return mobile_ai.save(await mobile_ai.parse_draft(request))

    @router.post("/ai/test")
    async def test_model(request: Request):
        cloud_worker(request)
        draft = await mobile_ai.parse_draft(request)
        slot = model_slot(request)
        if slot.locked():
            raise HTTPException(429, "模型正在处理其他请求")
        async with slot:
            await mobile_ai.call(mobile_ai.resolve_draft(draft), [{"role": "user", "content": "Reply exactly: OK"}])
        return {"ok": True}

    @router.get("/ai/reports")
    def list_reports(
        request: Request, response: Response,
        before: Annotated[int | None, Query(ge=1, le=2**64 - 1)] = None,
    ):
        cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        return mobile_ai.reports(before)

    @router.get("/ai/reports/{report_id}")
    def report_detail(
        report_id: Annotated[int, Path(ge=1, le=2**64 - 1)], request: Request, response: Response,
    ):
        cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        return mobile_ai.get_report(report_id)

    @router.post("/ai/indicators")
    def upload_indicators(body: daily_indicators.Publish, request: Request):
        cloud_worker(request)
        return daily_indicators.store_summaries(body, cn_now())

    @router.post("/ai/analyze")
    async def analyze(body: mobile_ai.Ask, request: Request, response: Response):
        worker = cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        slot = model_slot(request)
        if slot.locked():
            raise HTTPException(429, "模型正在处理其他请求")
        async with slot:
            result = await mobile_ai.analyze(body, worker, cn_now())
            return await run_in_threadpool(mobile_ai.archive_report, body, result, cn_now())

    return router
