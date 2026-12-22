"""Desktop extension and shared mobile API."""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import ValidationError

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar
from app.market_time import cn_now

from .client import CloudClient
from .engine import demo
from .feeds import LocalFeed
from .monitor import Monitor
from .research import Report, load_report, scan, store_report

EXTENSION_ID = "personal.portfolio-risk"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION


@asynccontextmanager
async def desktop_worker(app):
    repo = getattr(app.state, "repo", None)
    if repo is None:
        yield
        return
    if "TSP_CLOUD_URL" in os.environ or os.getenv("TSP_SHARED") == "1":
        client = CloudClient(repo.store.data_dir)
        app.state.portfolio_risk = client
        app.state.shared_portfolio = client
        try:
            yield
        finally:
            client.close()
        return
    worker = Monitor(repo.store.data_dir, LocalFeed(repo), "local")
    app.state.portfolio_risk = worker
    worker.start()
    try:
        yield
    finally:
        worker.close()


def create_router(cloud: bool = False):
    router = APIRouter(
        prefix="/api/custom/portfolio-risk",
        tags=["portfolio-risk"],
        lifespan=None if cloud else desktop_worker,
    )
    write_lock = threading.Lock()

    def service(request):
        worker = getattr(request.app.state, "portfolio_risk", None)
        if worker is None:
            raise HTTPException(503, "持仓服务尚未就绪")
        return worker

    def current_report(worker, now):
        return (
            worker.load() if isinstance(worker, CloudClient) else load_report(worker.directory, now)
        )

    def publish(worker, report, now):
        if isinstance(worker, CloudClient):
            return worker.publish(report)
        return store_report(worker.directory, report, now)

    @router.get("")
    def overview(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        worker = service(request)
        now = cn_now()
        data = worker.snapshot(now)
        if isinstance(worker, CloudClient):
            return data
        data["storage"] = "mysql" if worker.store else "file"
        try:
            data["research"] = (
                worker.store.report(now) if worker.store else load_report(worker.directory, now)
            )
        except (OSError, ValueError, KeyError):
            data["research"] = None
            data["report_error"] = "无法校验研究摘要，请检查文件"
        return data

    @router.get("/demo/{stage}")
    def simulation(stage: Literal["warn", "recovered", "close", "stale"]):
        return demo(cn_now(), stage)

    if not cloud:

        @router.post("/ai/indicators/publish")
        def publish_ai_indicators(request: Request):
            import polars as pl

            from app.enriched_generation import EnrichedGenerationUnavailableError

            from .daily_indicators import publish_from_desktop

            worker = service(request)
            repo = getattr(request.app.state, "repo", None)
            if not isinstance(worker, CloudClient) or repo is None:
                raise HTTPException(503, "请使用已连接云端的 PC 工作台")
            if not write_lock.acquire(blocking=False):
                raise HTTPException(409, "请等待本地计算完成")
            try:
                return publish_from_desktop(repo, worker, cn_now())
            except EnrichedGenerationUnavailableError:
                raise HTTPException(409, "请等待 PC 日线同步和指标重算完成") from None
            except (OSError, pl.exceptions.PolarsError):
                raise HTTPException(503, "无法读取 PC 日线，请检查数据后重试") from None
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            finally:
                write_lock.release()

        @router.post("/selections/publish")
        def publish_selections(request: Request):
            from .mobile_screen import build_publication
            from .mobile_selection import CATALOG

            worker = service(request)
            repo = getattr(request.app.state, "repo", None)
            if not isinstance(worker, CloudClient) or repo is None:
                raise HTTPException(503, "请使用已连接云端的 PC 工作台")
            if not write_lock.acquire(blocking=False):
                raise HTTPException(409, "请等待本地计算完成")
            try:
                batch, failures = build_publication(repo, cn_now())
                result = worker.call("/api/custom/portfolio-risk/selections", "POST", batch.model_dump(mode="json"))
                return {"as_of": batch.as_of, "failures": failures, **result,
                        "labels": {sid: name for sid, (name, _) in CATALOG.items()}}
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            finally:
                write_lock.release()

        @router.post("/baseline/{run_id}")
        def baseline(request: Request, run_id: str):
            from .research import attach_baseline

            worker = service(request)
            if not write_lock.acquire(blocking=False):
                raise HTTPException(409, "请等待本地计算完成")
            try:
                return attach_baseline(
                    worker.directory,
                    run_id,
                    cn_now(),
                    getattr(request.app.state, "shared_portfolio", None),
                )
            except OSError:
                raise HTTPException(503, "无法读取回测记录，请核对云端上传状态") from None
            except (KeyError, TypeError, ValueError):
                raise HTTPException(422, "请核对回测编号、策略设置与研究日期") from None
            finally:
                write_lock.release()

        @router.post("/market")
        def market(request: Request):
            from .market import market_study

            worker = service(request)
            if not write_lock.acquire(blocking=False):
                raise HTTPException(409, "请等待本地计算完成")
            try:
                now = cn_now()
                current = current_report(worker, now)
                if not current:
                    raise HTTPException(422, "请先完成本地扫描")
                report = Report.model_validate(current["report"])
                study = market_study(worker.directory, report.as_of, now)
                if report.selection and (
                    study.digest != report.selection.digest
                    or study.industry_digest != report.selection.industry_digest
                ):
                    raise HTTPException(409, "行情或行业表已改变，请先刷新选股对照")
                report.market = study
                report.generated = cn_now()
                publish(worker, report, report.generated)
                return study
            except HTTPException:
                raise
            except (ValueError, FileNotFoundError) as exc:
                reason = str(exc)
                if not reason.startswith(
                    (
                        "指数正在",
                        "沪深300",
                        "市场宽度",
                        "行业成分",
                        "缺少有公告日期",
                        "信号日之前",
                        "可比较的行业",
                        "行情或行业表",
                        "组合版没有",
                    )
                ):
                    reason = "请核对至少 140 个交易日的个股、沪深300日线及行业表"
                raise HTTPException(422, reason) from None
            except Exception:  # noqa: BLE001 -- keep local paths private
                raise HTTPException(503, "大盘过滤实验未完成，已保留上次结果") from None
            finally:
                write_lock.release()

        @router.post("/selection")
        def selection(request: Request):
            from .selection import compare_selection

            worker = service(request)
            if not write_lock.acquire(blocking=False):
                raise HTTPException(409, "请等待本地计算完成")
            try:
                now = cn_now()
                current = current_report(worker, now)
                if not current:
                    raise HTTPException(422, "请先完成本地扫描")
                report = Report.model_validate(current["report"])
                report.selection = compare_selection(worker.directory, report.as_of, now)
                if report.market and (
                    report.market.digest != report.selection.digest
                    or report.market.industry_digest != report.selection.industry_digest
                ):
                    report.market = None
                report.generated = cn_now()
                publish(worker, report, report.generated)
                return report.selection
            except HTTPException:
                raise
            except (ValueError, FileNotFoundError) as exc:
                reason = str(exc)
                if not reason.startswith(
                    ("行业成分", "缺少有公告日期", "信号日之前", "可比较的行业", "行情或行业表")
                ):
                    reason = "请核对至少 140 个交易日的原始日线、指标及行业表"
                raise HTTPException(422, reason) from None
            except Exception:  # noqa: BLE001 -- keep credentials and paths private
                raise HTTPException(503, "选股对照未完成，已保留上次结果") from None
            finally:
                write_lock.release()

        @router.post("/compare")
        def compare(request: Request):
            from .comparison import compute

            worker = service(request)
            if not write_lock.acquire(blocking=False):
                raise HTTPException(409, "请等待本地计算完成")
            try:
                now = cn_now()
                current = current_report(worker, now)
                if not current:
                    raise HTTPException(422, "请先完成本地扫描")
                report = Report.model_validate(current["report"])
                report.comparison = compute(worker.directory, report.as_of, now)
                report.generated = cn_now()
                publish(worker, report, report.generated)
                return report.comparison
            except HTTPException:
                raise
            except (ValueError, FileNotFoundError):
                raise HTTPException(
                    422, "请核对至少 140 个交易日的原始及指标日线，检查未成交持仓与有效样本"
                ) from None
            except Exception:  # noqa: BLE001 -- keep local paths and internals private
                raise HTTPException(503, "风控回测未完成，已保留上次结果") from None
            finally:
                write_lock.release()

        @router.post("/scan")
        def run_screen(request: Request):
            worker = service(request)
            if not write_lock.acquire(blocking=False):
                raise HTTPException(409, "当前正在计算")
            try:
                report = scan(worker.directory, cn_now())
                publish(worker, report, cn_now())
                return current_report(worker, cn_now())["report"]
            except HTTPException:
                raise
            except ValidationError:
                raise HTTPException(422, "数据格式或指标异常，请检查日线") from None
            except ValueError as exc:
                message = str(exc)
                if not message.startswith(
                    (
                        "本地不足",
                        "至少需要",
                        "存在缺失",
                        "检测到重复",
                        "盘中日线",
                        "日线",
                        "今日快照",
                    )
                ):
                    message = "数据或研究日期异常，请先核对本地日线"
                raise HTTPException(422, message) from None
            except Exception:  # noqa: BLE001 -- isolate storage errors without exposing local paths
                raise HTTPException(503, "本地扫描失败，请检查数据分区是否完整") from None
            finally:
                write_lock.release()
    else:

        @router.post("/report")
        async def upload(request: Request):
            body = bytearray()
            async for block in request.stream():
                if len(body) + len(block) > 32768:
                    raise HTTPException(413, "文件不能超过 32 KB")
                body.extend(block)
            try:
                report = Report.model_validate_json(bytes(body), strict=True)
            except ValidationError:
                raise HTTPException(422, "摘要内容不符合本版规范") from None
            try:
                worker = service(request)
                if worker.store:
                    from starlette.concurrency import run_in_threadpool

                    changed = await run_in_threadpool(worker.store.publish, report, cn_now())
                else:
                    with write_lock:
                        changed = store_report(service(request).directory, report, cn_now())
            except ValueError:
                raise HTTPException(409, "日期无效或文件版本冲突，已保留原有摘要") from None
            return {"updated": changed}

    from .runs import routes

    router.include_router(routes(cloud))
    if cloud:
        from .mobile_routes import mobile_routes

        router.include_router(mobile_routes())
    return router


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(create_router())
