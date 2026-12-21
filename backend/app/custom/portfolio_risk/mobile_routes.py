"""Mobile routes hosted by the existing authenticated portfolio service."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app.market_time import cn_now

from . import mobile_ai, mobile_selection, mobile_store


def cloud_worker(request):
    worker = getattr(request.app.state, "portfolio_risk", None)
    if worker is None or getattr(worker, "store", None) is None:
        raise HTTPException(503, "手机看板需要云端共享存储")
    return worker


def mobile_routes():
    router = APIRouter()
    model_slot = asyncio.Lock()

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
        try:
            mobile_store.deliver_signals(worker.send, "strategy", events)
        except HTTPException:
            # The batch already committed. A delivery failure must not imply an upload failure.
            pass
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
        if model_slot.locked():
            raise HTTPException(429, "模型正在处理其他请求")
        async with model_slot:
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

    @router.post("/ai/analyze")
    async def analyze(body: mobile_ai.Ask, request: Request, response: Response):
        worker = cloud_worker(request)
        response.headers["Cache-Control"] = "no-store"
        if model_slot.locked():
            raise HTTPException(429, "模型正在处理其他请求")
        async with model_slot:
            result = await mobile_ai.analyze(body, worker, cn_now())
            return await run_in_threadpool(mobile_ai.archive_report, body, result, cn_now())

    return router
