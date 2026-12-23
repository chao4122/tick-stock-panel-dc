"""Lightweight, single-worker entry point. No desktop scheduler or full market sync."""

from __future__ import annotations

import asyncio
import os
import secrets
import threading
from contextlib import asynccontextmanager, suppress
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api import auth as auth_api
from app.bootstrap.middleware import register_middlewares
from app.config import settings
from app.frontend_static import FrontendStaticFiles, frontend_file_response
from app.market_time import cn_today
from app.services import auth
from app.strategy import lots

from . import create_router
from .feeds import TargetedFeed
from .monitor import Monitor


class Holding(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(default="", pattern=r"^(?:lot_[a-z0-9_]{1,34})?$")
    symbol: str = Field(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")
    cost_price: float = Field(gt=0, le=1000000)
    qty: int = Field(gt=0, le=1_000_000_000)
    buy_date: date
    stop_pct: float = Field(gt=0, lt=100)
    target_pct: float = Field(default=0, ge=0, le=10000)
    remind_date: date | None = None
    lead_days: int = 1


def market_feed():
    mode = os.getenv("TSP_RISK_PROVIDER", "public").strip().lower()
    key = os.getenv("FUYAO_API_KEY", "").strip()
    if mode == "auto":
        mode = "fuyao" if key else "public"
    if mode == "public":
        from .public_feed import PublicFeed

        return PublicFeed()
    if mode == "fuyao":
        return TargetedFeed(key)
    raise ValueError("TSP_RISK_PROVIDER 仅支持 public、fuyao 或 auto")


@asynccontextmanager
async def lifespan(app):
    auth.bootstrap_from_env()
    if not auth.is_configured():
        raise RuntimeError("轻量服务需预先配置 AUTH_PASSWORD")
    from .shared import SharedStore

    backend = os.environ.get("TSP_PORTFOLIO_STORAGE", "mysql")
    if backend not in ("mysql", "legacy"):
        raise RuntimeError("无效的持仓存储配置")
    store = SharedStore() if backend == "mysql" else None
    feed = market_feed()
    worker = Monitor(settings.data_dir, feed, "cloud", store=store)
    app.state.portfolio_risk = worker
    minute_watch = None
    if store and os.getenv("TSP_MOBILE_INTRADAY", "1") == "1":
        from .public_feed import PublicFeed

        if isinstance(feed, PublicFeed):
            from .intraday import MinuteWatch

            minute_watch = MinuteWatch(worker)
    app.state.portfolio_minute_watch = minute_watch
    task_loop = None
    trade_watch = None
    app.state.portfolio_tasks = None
    worker.start()
    if minute_watch:
        minute_watch.start()
    if store:
        from .lifecycle_signals import TradeWatch
        from .mobile_tasks import MobileTasks

        app.state.portfolio_tasks = MobileTasks(worker)
        task_loop = asyncio.create_task(app.state.portfolio_tasks.run())
        trade_watch = TradeWatch(worker, market_feed())
        trade_watch.start()
    try:
        yield
    finally:
        if task_loop:
            task_loop.cancel()
            with suppress(asyncio.CancelledError):
                await task_loop
        if trade_watch:
            trade_watch.close()
        if minute_watch:
            minute_watch.close()
        worker.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
register_middlewares(app)
app.include_router(auth_api.router)
app.include_router(create_router(cloud=True))
lock = threading.Lock()
static = Path(settings.static_dir)


@app.get("/health")
def health():
    store = app.state.portfolio_risk.store
    if store:
        store.positions()
    return {"status": "ok", "mode": "portfolio", "storage": "mysql" if store else "legacy"}


@app.get("/api/lots")
def get_lots(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    worker = request.app.state.portfolio_risk
    return {"lots": worker.store.positions() if worker.store else lots.load_all(worker.directory)}


@app.get("/")
@app.get("/risk.html")
def mobile():
    file = static / "risk.html"
    if not file.exists():
        raise HTTPException(503, "请先构建前端")
    response = frontend_file_response(file)
    response.headers["Cache-Control"] = "no-store"
    return response


if (static / "assets").is_dir():
    app.mount("/assets", FrontendStaticFiles(directory=static / "assets"), name="assets")


@app.post("/api/lots")
def save_position(holding: Holding, request: Request):
    worker = request.app.state.portfolio_risk
    if holding.buy_date > cn_today():
        raise HTTPException(422, "买入日期不能晚于今天")
    p = holding.model_dump(mode="json")
    if worker.store:
        result = worker.store.mutate(p, request)
        worker.wake.set()
        return {"ok": True, "lot": result}
    with lock:
        existing = {x["id"]: x for x in lots.load_all(worker.directory)}
        if p["id"] and p["id"] not in existing:
            raise HTTPException(404, "持仓已变更，请刷新")
        if not p["id"]:
            p["id"] = "lot_" + secrets.token_hex(10)
        existing[p["id"]] = p
        if len({x["symbol"] for x in existing.values()}) > 5:
            raise HTTPException(422, "轻量版最多监控 5 只股票")
        lots.validate_lot(p)
        lots.save_one(worker.directory, lots.normalize_lot(p))
    worker.wake.set()
    return {"ok": True, "lot": p}


@app.delete("/api/lots/{lot_id}")
def remove_position(lot_id: str, request: Request):
    worker = request.app.state.portfolio_risk
    if worker.store:
        worker.store.mutate({"id": lot_id}, request, delete=True)
        worker.wake.set()
        return {"ok": True}
    with lock:
        if lot_id not in {x["id"] for x in lots.load_all(worker.directory)}:
            raise HTTPException(404, "持仓已变更，请刷新")
        lots.delete_one(worker.directory, lot_id)
    worker.wake.set()
    return {"ok": True}
