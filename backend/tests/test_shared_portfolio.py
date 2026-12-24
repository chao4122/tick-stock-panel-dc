"""Integration test. Explicit opt-in creates a disposable, loopback-only MySQL."""

import asyncio
import json
import os
import secrets
import subprocess
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.custom.portfolio_risk import (
    cloud, cloud_indicators, create_router, daily_indicators, mobile_ai, mobile_routes, mobile_store, mobile_tasks, monitor,
)
from app.custom.portfolio_risk.client import ROOT, CloudClient
from app.custom.portfolio_risk import lifecycle_signals
from app.custom.portfolio_risk.engine import Bar, Market, Quote
from app.custom.portfolio_risk.migrate import migrate
from app.custom.portfolio_risk.monitor import Monitor
from app.custom.portfolio_risk.shared import SharedStore, transaction, write_lot
from app.market_time import CN_TZ, cn_now
from app.repository import DataStore, KlineRepository
from app.services import auth


@pytest.fixture
def mysql(monkeypatch):
    if os.getenv("TSP_TEST_MYSQL") != "1":
        pytest.skip("set TSP_TEST_MYSQL=1 with the local mysql:8.4 image")
    import pymysql

    name = "tsp-qa-" + secrets.token_hex(8)
    password = secrets.token_hex(22)
    cfg = {
        "MYSQL_DATABASE": "tsp_qa",
        "MYSQL_USER": "tsp",
        "MYSQL_PASSWORD": password,
        "MYSQL_ROOT_PASSWORD": secrets.token_hex(22),
    }
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "-d",
            "--name",
            name,
            "--tmpfs",
            "/var/lib/mysql:size=576m",
            "-p",
            "127.0.0.1::3306",
            *[x for k in cfg for x in ("-e", k)],
            "mysql:8.4",
            "--innodb-buffer-pool-size=64M",
        ],
        env={**os.environ, **cfg},
        check=True,
    )
    try:
        port = int(
            subprocess.check_output(["docker", "port", name, "3306/tcp"])
            .decode()
            .strip()
            .split(":")[-1]
        )
        for _ in range(90):
            try:
                conn = pymysql.connect(
                    host="127.0.0.1",
                    port=port,
                    user="tsp",
                    password=password,
                    database="tsp_qa",
                    connect_timeout=2,
                    read_timeout=3,
                )
                break
            except pymysql.MySQLError:
                time.sleep(1)
        else:
            pytest.fail("MySQL did not start")
        with conn, conn.cursor() as cur:
            deploy = Path(__file__).resolve().parents[2] / "deploy/huawei"
            for schema_file in ("schema.sql", "mobile-schema.sql", "mobile-schema.sql"):
                for statement in (deploy / schema_file).read_text(encoding="utf8").split(";"):
                    if statement.strip():
                        cur.execute(statement)
        for k, v in {**cfg, "MYSQL_HOST": "127.0.0.1", "MYSQL_PORT": str(port)}.items():
            monkeypatch.setenv("TSP_" + k, v)
        yield
    finally:
        subprocess.run(["docker", "stop", "-t", "10", name], check=True)


def test_ai_reports_survive_a_new_session_and_are_paginated(mysql, tmp_path, monkeypatch):
    monkeypatch.setenv("TSP_PORTFOLIO_STORAGE", "mysql")
    monkeypatch.setenv("TSP_RISK_PROVIDER", "fuyao")
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "auth_password", secrets.token_hex(16))
    auth.invalidate_runtime_caches()
    with transaction() as cur:
        cur.execute("INSERT INTO tsp_portfolio (portfolio_id,display_name) VALUES(1,'Test')")
    monkeypatch.setattr(mobile_ai, "get_config", lambda: {"model": "demo", "api_key": "fake-private-key"})
    monkeypatch.setattr(mobile_ai, "evidence", lambda *_: (
        {"holdings": [{"name": "测试标的"}]}, [{"label": "持仓风控", "at": None}],
    ))
    monkeypatch.setattr(mobile_ai, "call", AsyncMock(side_effect=["**核心结论**\n风险待复核"] * 11 + [" "]))
    path = ROOT + "/ai/reports"
    with TestClient(cloud.app) as phone:
        assert phone.get(path).status_code == 401
        assert phone.post("/api/auth/login", json={"password": settings.auth_password}).is_success
        assert phone.get(path).json() == {"reports": [], "next_cursor": None}
        saved = []
        for _ in range(11):
            response = phone.post(ROOT + "/ai/analyze", json={"symbol": "300736.SZ", "topic": "risk"})
            assert response.is_success
            assert "fake-private-key" not in response.text
            saved.append(response.json())
        assert phone.post(ROOT + "/ai/analyze", json={"symbol": "300736.SZ"}).status_code == 502

    with TestClient(cloud.app) as other_device:
        assert other_device.post("/api/auth/login", json={"password": settings.auth_password}).is_success
        first = other_device.get(path)
        assert first.headers["cache-control"] == "no-store"
        page = first.json()
        assert page["reports"] == list(reversed(saved[1:]))
        older = other_device.get(path, params={"before": page["next_cursor"]}).json()
        assert older == {"reports": [saved[0]], "next_cursor": None}
        assert len({report["id"] for report in saved}) == 11
        assert saved[0]["name"] == "测试标的"
        assert other_device.get(path, params={"before": 0}).status_code == 422


def test_pc_daily_indicators_sync_to_mobile_ai(mysql, tmp_path, monkeypatch):
    monkeypatch.setenv("TSP_PORTFOLIO_STORAGE", "mysql")
    monkeypatch.setenv("TSP_RISK_PROVIDER", "fuyao")
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "auth_password", secrets.token_hex(16))
    auth.invalidate_runtime_caches()
    with transaction() as cur:
        cur.execute("INSERT INTO tsp_portfolio (portfolio_id,display_name) VALUES(1,'Test')")

    holding, candidate = "600519.SH", "000001.SZ"
    pc_data = tmp_path / "pc"
    pc_repo = KlineRepository(DataStore(pc_data, defer_database=True))
    start = date(2024, 11, 1)
    days = [start + timedelta(days=i) for i in range(50) if (start + timedelta(days=i)).weekday() < 5]
    pc_repo.append_enriched(pl.DataFrame([
        {"symbol": symbol, "date": day, "close": 20.0 + index, "volume": 100.0 + index}
        for index, day in enumerate(days) for symbol in (holding, candidate)
    ]))
    model = AsyncMock(return_value="### 核心结论\n测试内容")
    monkeypatch.setattr(mobile_ai, "get_config", lambda: {"model": "demo"})
    monkeypatch.setattr(mobile_ai, "call", model)

    with TestClient(cloud.app) as phone:
        assert phone.post(ROOT + "/ai/indicators", json={}).status_code == 401
        assert phone.post("/api/auth/login", json={"password": settings.auth_password}).is_success
        position = dict(symbol=holding, cost_price=25, qty=100, stop_pct=5, buy_date="2024-11-05")
        assert phone.post("/api/lots", headers={"Idempotency-Key": "test-ai-indicator-lot"}, json=position).is_success
        result = phone.post(ROOT + "/selections", json={
            "as_of": str(days[-1]), "generated_at": cn_now().isoformat(),
            "batches": [{"strategy_id": "oversold_bounce", "version": "a" * 64, "rules": "测试设置",
                         "picks": [{"symbol": candidate, "reason": "测试候选"}]}],
        })
        assert result.is_success

        monkeypatch.setenv("TSP_CLOUD_URL", "http://127.0.0.1:3018")
        monkeypatch.setenv("TSP_CLOUD_PASSWORD", settings.auth_password)
        pc = CloudClient(pc_data)
        pc.http.close()
        pc.http = phone
        desktop = FastAPI()
        desktop.state.repo = pc_repo
        desktop.state.portfolio_risk = pc
        desktop.include_router(create_router())
        result = TestClient(desktop).post(ROOT + "/ai/indicators/publish")
        assert result.json() == {"as_of": str(days[-1]), "received": 2, "skipped": []}

        saved = daily_indicators.read_summary(candidate, days[-1])
        assert daily_indicators.read_summary(candidate, days[-2]) is None
        older = datetime.combine(days[-1], datetime.min.time(), CN_TZ).replace(hour=16)
        stale = {**saved, "ma20": 1}
        body = {"generated_at": older.isoformat(), "rows": [stale]}
        assert phone.post(ROOT + "/ai/indicators", json=body).is_success
        assert daily_indicators.read_summary(candidate, days[-1]) == saved
        assert phone.post(ROOT + "/ai/indicators", json={
            **body, "generated_at": older.replace(hour=14).isoformat(),
        }).status_code == 422

        response = phone.post(ROOT + "/ai/analyze", json={"symbol": holding, "topic": "risk"})
        assert response.is_success
        assert {"label": "PC 收盘日线指标（前复权）", "at": str(days[-1])} in response.json()["sources"]
        evidence = json.loads(model.await_args.args[1][-1]["content"])["证据"]
        assert evidence["daily_indicators"]["ma20"] == pytest.approx(20 + len(days) - 1 - 9.5)
        assert evidence["daily_indicators"]["price_basis"] == "qfq"
        assert evidence["daily_indicators"]["bars"] == len(days)

        response = phone.post(ROOT + "/ai/analyze", json={
            "symbol": candidate, "topic": "selection", "strategy_id": "oversold_bounce",
        })
        assert response.is_success
        evidence = json.loads(model.await_args.args[1][-1]["content"])["证据"]
        assert evidence["daily_indicators"]["as_of"] == evidence["selection"]["as_of"]


def test_phone_jobs_run_without_pc_and_persist_in_mysql(mysql, tmp_path, monkeypatch):
    monkeypatch.setenv("TSP_PORTFOLIO_STORAGE", "mysql")
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "auth_password", secrets.token_hex(16))
    auth.invalidate_runtime_caches()
    close = datetime(2024, 12, 16, 15, 35, tzinfo=CN_TZ)
    start = time.monotonic()
    clock = lambda: close + timedelta(seconds=time.monotonic() - start)
    for module in (mobile_tasks, mobile_routes, monitor):
        monkeypatch.setattr(module, "cn_now", clock)

    symbol = "300570.SZ"
    days = sorted(close.date() - timedelta(days=ago) for ago in range(60)
                  if daily_indicators._is_session(close.date() - timedelta(days=ago)))
    history = [[str(day), 40 + i, 40 + i, 41 + i, 39 + i, 100 + i] for i, day in enumerate(days)]
    bars = [Bar(day, row[3], row[4], row[2]) for day, row in zip(days, history, strict=True)]
    stamp = int(close.replace(minute=0).timestamp() * 1000)
    quote = {"symbol": symbol, "name": "测试标的", "timestamp": stamp,
             "last_price": history[-1][2], "prev_close": history[-2][2]}
    quotes = [quote]
    fake_response = SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: {"code": 0, "data": {"sz300570": {"day": history}}},
    )
    monkeypatch.setattr(cloud_indicators, "PublicClient", lambda: SimpleNamespace(
        quotes=lambda _symbols: quotes, http=SimpleNamespace(get=lambda *_a, **_kw: fake_response), close=lambda: None,
    ))
    monkeypatch.setattr(cloud, "market_feed", lambda: SimpleNamespace(
        read=lambda *_: {symbol: Market(bars, "close", Quote(quote["last_price"], stamp, quote["prev_close"], quote["name"]))},
        close=lambda: None,
    ))
    monkeypatch.setattr(mobile_ai, "get_config", lambda: {"model": "test"})
    analyzed = []

    async def slow_model(config, messages, *, limit):
        analyzed.append(json.loads(messages[-1]["content"]))
        while len(analyzed) == 1 and not released:
            await asyncio.sleep(0.02)
        return "### 核心结论\n包含日期的测试报告"

    released = False
    monkeypatch.setattr(mobile_ai, "call", slow_model)
    with transaction() as cur:
        cur.execute("INSERT INTO tsp_portfolio (portfolio_id,display_name) VALUES(1,'Test')")
        write_lot(cur, {"id": "lot_test", "symbol": symbol, "cost_price": 60, "qty": 100, "stop_pct": 5,
                       "target_pct": 0, "buy_date": "2024-12-10", "remind_date": None, "lead_days": 0},
                  "test-task-lot", None, importing=True)
    mobile_tasks.schedule(close.replace(minute=34))
    assert mobile_tasks.recent() == {"tasks": []}
    with transaction() as cur:
        cur.execute(
            "INSERT INTO tsp_mobile_task (portfolio_id,kind,status,payload,message,schedule_day,attempts,"
            "created_at,available_at,started_at,finished_at) VALUES "
            "(1,'daily_indicators','failed',JSON_OBJECT(),'任务执行失败，请稍后重试',%s,1,%s,%s,%s,%s)",
            (close.date(), *([mobile_tasks.utc(close)] * 4)),
        )
        failed_daily_id = str(cur.lastrowid)

    def login(phone):
        assert phone.post("/api/auth/login", json={"password": settings.auth_password}).is_success

    def wait_for(phone, kind, status):
        end = time.monotonic() + 12
        while time.monotonic() < end:
            tasks = phone.get(ROOT + "/tasks").json()["tasks"]
            if match := next((task for task in tasks if task["kind"] == kind and task["status"] == status), None):
                return match
            time.sleep(0.1)
        pytest.fail(f"{kind} did not reach {status}: {tasks!r}")

    with TestClient(cloud.app) as phone:
        assert phone.get(ROOT + "/tasks").status_code == 401
        login(phone)
        daily = wait_for(phone, "daily_indicators", "succeeded")
        assert daily["id"] == failed_daily_id
        assert daily["result"] == {"as_of": str(close.date()), "updated": 1, "missing": []}
        summary = daily_indicators.read_summary(symbol, close.date())
        assert summary["price_basis"] == "raw"
        assert summary["ma20"] == pytest.approx(history[-1][2] - 9.5)
        assert all(summary[field] is not None for field in ("macd_hist", "rsi_14", "vol_ratio_5d"))

        request = {"kind": "analysis", "ask": {"symbol": symbol}}
        pending = phone.post(ROOT + "/tasks", json=request)
        assert pending.status_code == 202
        job = wait_for(phone, "analysis", "running")
        assert job["id"] == pending.json()["id"]
        assert phone.post(ROOT + "/tasks", json=request).json()["id"] == job["id"]
        assert phone.post(ROOT + "/tasks", json={"kind": "review"}).status_code == 202
        phone.cookies.clear()
        assert phone.get(ROOT + "/tasks").status_code == 401
        released = True
        login(phone)
        done = wait_for(phone, "analysis", "succeeded")
        assert done["id"] == job["id"]
        assert analyzed[0]["证据"]["daily_indicators"] == summary
        assert "测试报告" in phone.get(ROOT + "/ai/reports/" + done["result"]["report_id"]).json()["analysis"]
        review = wait_for(phone, "review", "succeeded")
        assert review["result"]["rows"][0]["symbol"] == symbol

        pc_summary = {**summary, "price_basis": "qfq", "ma20": 55}
        daily_indicators.store_summaries(daily_indicators.Publish(
            generated_at=close, rows=[daily_indicators.DailySummary(**pc_summary)],
        ), clock())
        cloud_indicators.refresh([symbol], close.date(), clock())
        assert daily_indicators.read_summary(symbol, close.date()) == pc_summary
        quotes[:] = [{**quote, "last_price": 1}]
        rejected = cloud_indicators.refresh([symbol], close.date(), clock())
        assert rejected["updated"] == 0 and rejected["missing"][0]["symbol"] == symbol

    with TestClient(cloud.app) as phone:
        login(phone)
        assert wait_for(phone, "analysis", "succeeded")["id"] == job["id"]
        assert wait_for(phone, "review", "succeeded")["id"] == review["id"]
        daily_jobs = [task for task in phone.get(ROOT + "/tasks").json()["tasks"] if task["kind"] == "daily_indicators"]
        assert daily_jobs == [daily]
        assert len(analyzed) == 1


def test_trade_lifecycle_preserves_opening_lots_and_sends_quantities(mysql, tmp_path, monkeypatch):
    today = datetime(2024, 12, 16, 10, tzinfo=CN_TZ)
    symbol, candidate, manual = "600000.SH", "300570.SZ", "000001.SZ"
    monkeypatch.setattr(mobile_routes, "cn_now", lambda: today)
    monkeypatch.setenv("TSP_PORTFOLIO_STORAGE", "mysql")
    monkeypatch.setenv("TSP_RISK_PROVIDER", "fuyao")
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "auth_password", secrets.token_hex(16))
    auth.invalidate_runtime_caches()
    with transaction() as cur:
        cur.execute("INSERT INTO tsp_portfolio (portfolio_id,display_name) VALUES(1,'Test')")
        write_lot(cur, {"id": "lot_existing", "symbol": symbol, "cost_price": 50, "qty": 200, "stop_pct": 5,
                        "target_pct": 0, "buy_date": "2024-12-12", "remind_date": None, "lead_days": 0},
                  "test-trade-existing", None, importing=True)
    base = ROOT + "/trades"
    with TestClient(cloud.app) as phone:
        assert phone.get(base).status_code == 401
        assert phone.post("/api/auth/login", json={"password": settings.auth_password}).is_success
        old = phone.get(base).json()
        assert old["positions"] == [{"symbol": symbol, "qty": 200, "sellable": 200, "cost": 50}]
        assert not old["fills"]
        assert phone.put(base + "/budget", json={
            "revision": old["revision"], "equity": "100000", "cash": "20000", "single_pct": "40",
            "risk": "650", "reduce_pct": "50", "chase_pct": "2",
        }).is_success
        assert phone.put(base + "/watch", json={
            "symbol": manual, "floor": "49", "ceiling": "52", "stop": "48", "through": "2024-12-16",
        }).is_success
        previous = lifecycle_signals.previous_day(today.date())
        batch = phone.post(ROOT + "/selections", json={
            "as_of": str(previous), "generated_at": today.isoformat(),
            "batches": [{"strategy_id": lifecycle_signals.TURTLE, "version": "a" * 64, "rules": "测试突破",
                         "picks": [{"symbol": candidate, "reason": "测试候选"}]}],
        })
        assert batch.is_success
        version, config, held, plans = lifecycle_signals.scan_inputs(today)
        assert set(plans) == {manual, candidate}
        stamp = int(today.timestamp() * 1000)
        entry = lifecycle_signals.entry_signal(
            Market([Bar(previous, 51, 48, 50)], "live", Quote(50, stamp, 50, "观察样本")),
            plans[manual], config, manual, today,
        )
        assert entry["qty"] == 300 and "单笔风险预算" in entry["note"]
        assert lifecycle_signals.entry_signal(
            Market([Bar(previous, 51, 48, 50)], "live", Quote(50, stamp - 180_000, 50)),
            plans[manual], config, manual, today,
        ) is None
        days = sorted(previous - timedelta(days=i) for i in range(34)
                      if daily_indicators._is_session(previous - timedelta(days=i)))
        turtle = [Bar(day, 48.8, 48, 48.5) for day in days[:-1]] + [Bar(previous, 50, 49, 50)]
        assert lifecycle_signals.entry_signal(Market(turtle, "live", Quote(50, stamp, 50)), None, config, candidate, today)["qty"]
        entered = lifecycle_signals.persist(today, version, {manual: entry}, {}, held.keys())
        assert len(entered) == 1
        assert not lifecycle_signals.persist(today + timedelta(seconds=20), version, {manual: entry}, {}, held.keys())
        assert phone.put(ROOT + "/signals/preferences", json={"trade_push": True}).is_success
        notifications = []
        mobile_store.deliver_signals(lambda title, note: notifications.append(note) or True, "trade", entered)
        assert "观察样本" in notifications[0] and "建议 300 股" in notifications[0]
        assert phone.get(ROOT + "/signals", params={"kind": "trade"}).json()["signals"][0]["qty"] == 300

        def fill(side, qty, key, *, selected=symbol, signal_id=None, submit=True):
            body = {
                "symbol": selected, "side": side, "qty": qty, "price": "51", "fee": "1", "at": today.isoformat(),
                "revision": phone.get(base).json()["revision"], "request_id": "test-lifecycle-" + key,
                "stop_pct": "5" if side == "buy" else None, "signal_id": signal_id,
            }
            return phone.post(base + "/fills", json=body) if submit else body

        recorded = fill("buy", 100, "entry", selected=manual, signal_id=str(entered[0]["id"]))
        assert recorded.json()["action"] == "entry"
        repeat = fill("buy", 100, "add", submit=False)
        added = phone.post(base + "/fills", json=repeat)
        assert added.is_success and added.json()["action"] == "add"
        assert phone.post(base + "/fills", json=repeat).json() == added.json()
        assert fill("sell", 300, "restricted").status_code == 422
        old_lot = next(lot for lot in phone.get("/api/lots").json()["lots"] if lot["id"] == "lot_existing")
        assert phone.delete("/api/lots/lot_existing", headers={
            "Idempotency-Key": "test-trade-guard", "X-Lot-Version": str(old_lot["version"]),
        }).status_code == 409
        close = today.replace(hour=15, minute=35)
        lot = {**old_lot, "qty": 200}
        active = {
            "lot": lot, "phase": "close", "as_of": str(close.date()), "price": 54.0,
            "line": 51, "peak": 53, "ma20": 52, "state": "normal", "name": "",
        }
        assert lifecycle_signals.holding_signal([active], config, close)["action"] == "add"
        reduction = lifecycle_signals.holding_signal([{**active, "state": "confirmed"}], config, close)
        assert reduction["action"] == "reduce"
        version = phone.get(base).json()["revision"]
        lifecycle_signals.persist(close, version, {symbol: reduction}, {symbol: [active]}, {symbol}, config)
        stop = lifecycle_signals.holding_signal([{**active, "state": "stop", "price": 45}], config, close)
        assert stop["action"] == "exit" and stop["qty"] == 200

        today += timedelta(days=1)
        live = {**active, "phase": "live", "as_of": today.isoformat(), "price": 49.5}
        assert not lifecycle_signals.persist(today, version, {}, {symbol: [live]}, {symbol}, config)
        next_day = next(s for s in phone.get(ROOT + "/signals", params={"kind": "trade"}).json()["signals"] if s["action"] == "reduce")
        assert next_day["latest"] == {"price": 49.5, "qty": 100, "reason": ""}
        reduced = fill("sell", 100, "reduce").json()
        assert reduced["action"] == "reduce" and reduced["allocations"][0]["lot_id"] == "lot_existing"
        assert reduced["from_baseline"] and Decimal(reduced["realized"]) == 99
        exited = fill("sell", 200, "exit").json()
        assert exited["action"] == "exit" and not exited["remaining"]

    with TestClient(cloud.app) as phone:
        assert phone.post("/api/auth/login", json={"password": settings.auth_password}).is_success
        saved = phone.get(base).json()
        cycle = next(cycle for cycle in saved["cycles"] if cycle["symbol"] == symbol)
        assert cycle["baseline"][0]["qty"] == 200 and cycle["closed_on"] == "2024-12-17"
        assert [item["action"] for item in saved["fills"]] == ["exit", "reduce", "add", "entry"]
        assert [(p["symbol"], p["qty"]) for p in saved["positions"]] == [(manual, 100)]
        assert saved["config"]["cash"] == "25096"


def test_shared_devices_and_migration(mysql, tmp_path, monkeypatch):
    monkeypatch.setenv("TSP_PORTFOLIO_STORAGE", "mysql")
    monkeypatch.setenv("TSP_RISK_PROVIDER", "fuyao")
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "auth_password", secrets.token_hex(16))
    auth.invalidate_runtime_caches()
    auth.bootstrap_from_env()
    old = tmp_path / "user_data/lots/lot_first.json"
    old.parent.mkdir(parents=True, exist_ok=True)
    original = dict(
        id="lot_first",
        symbol="300736.SZ",
        cost_price=25,
        qty=100,
        stop_pct=5,
        buy_date="2024-03-01",
    )
    old.write_text(json.dumps(original))
    migrate(tmp_path)
    migrate(tmp_path, apply=True)
    with pytest.raises(ValueError):
        migrate(tmp_path, apply=True)
    assert SharedStore().positions()[0]["id"] == "lot_first"
    root = "/api/lots"
    with TestClient(cloud.app) as phone:
        assert phone.get(ROOT).status_code == 401
        assert phone.post("/api/auth/login", json={"password": settings.auth_password}).is_success
        monkeypatch.setenv("TSP_CLOUD_URL", "https://cloud.invalid")
        monkeypatch.setenv("TSP_CLOUD_PASSWORD", settings.auth_password)
        pc = CloudClient(tmp_path / "pc")
        pc.http.close()
        pc.http = TestClient(cloud.app)
        assert pc.snapshot(None)["storage"] == "mysql"
        from fastapi import FastAPI

        from app.api.lots import router as lot_api

        desktop = FastAPI()
        desktop.include_router(lot_api)
        with TestClient(desktop) as web:
            # Even when extension setup failed, never use the desktop filesystem.
            assert web.get(root).status_code == 503
            desktop.state.shared_portfolio = pc
            assert web.get(root).json()["lots"][0]["id"] == "lot_first"
        from types import SimpleNamespace

        write = SimpleNamespace(
            headers={"Idempotency-Key": "test-device-one-1", "X-Lot-Version": "1"}
        )
        edited = pc.save(write, {**original, "qty": 200})["lot"]
        assert edited["version"] == 2 and phone.get(root).json()["lots"][0]["qty"] == 200
        assert pc.save(write, {**original, "qty": 200})["lot"] == edited
        headers = {"Idempotency-Key": "test-device-two-1", "X-Lot-Version": "1"}
        assert phone.post(root, headers=headers, json=original).status_code == 409
        assert phone.delete(root + "/lot_first", headers=headers).status_code == 409
        assert phone.get(ROOT).json()["rows"][0]["lot"]["qty"] == 200
        add = {**original, "id": "", "symbol": "688368.SH"}
        headers = {"Idempotency-Key": "create-request-one"}
        assert phone.post(root, json=add, headers=headers).is_success
        assert phone.post(root, json=add, headers=headers).is_success
        assert len(pc.call(root)["lots"]) == 2
        report = dict(
            strategy="swing-ma20-v1",
            as_of="2024-03-01",
            generated="2024-03-01T16:00:00+08:00",
            universe=200,
            eligible=0,
            candidates=[],
            study=[
                dict(days=d, rank_ic=None, samples=0, mean_return=None, observations=0)
                for d in (5, 10, 20)
            ],
        )
        assert phone.post(ROOT + "/report", json=report).json() == {"updated": True}
        assert pc.load()["report"]["eligible"] == 0
        data = {
            "run_id": "1234abcdef",
            "evidence": {
                "schema_version": 1,
                "run_id": "1234abcdef",
                "config": {"strategy_id": "test"},
                "result_summary": {"n_trades": 3},
            },
            "trades": [{"qty": 200}],
        }
        assert pc.call(ROOT + "/runs", "POST", data)["created"]
        assert not pc.call(ROOT + "/runs", "POST", data)["created"]
        assert phone.get(ROOT + "/runs/1234abcdef").json() == data
        assert phone.get(ROOT + "/runs").json()["runs"][0]["summary"]["n_trades"] == 3
        assert phone.delete(
            root + "/lot_first",
            headers={"Idempotency-Key": "delete-request-two", "X-Lot-Version": "2"},
        ).is_success
        assert len(pc.call(root)["lots"]) == 1
        assert json.loads(old.read_text()) == original
        assert not (tmp_path / "user_data/portfolio_risk").exists()
        assert not (tmp_path / "pc").exists()
        with monkeypatch.context() as outage:
            outage.setenv("TSP_MYSQL_PORT", "1")
            assert phone.get(ROOT).status_code == 503
            assert phone.post(root, json=add, headers=headers).status_code == 503
        pc.close()
    auth.invalidate_runtime_caches()


def test_cloud_holding_alerts_merge_and_survive_restart(mysql, tmp_path):
    symbol = "600000.SH"
    other = "000001.SZ"
    start = datetime(2026, 12, 18, 10, tzinfo=CN_TZ)
    day = start.date()
    days = sorted(day - timedelta(days=ago) for ago in range(1, 46)
                  if (day - timedelta(days=ago)).weekday() < 5)
    bars = [Bar(d, 61, 59, 60) for d in days]
    with transaction() as cur:
        cur.execute("INSERT INTO tsp_portfolio (portfolio_id,display_name) VALUES(1,'test')")
        for lot_id, code, cost in (("lot_a", symbol, 50), ("lot_b", symbol, 51), ("lot_c", other, 50)):
            write_lot(cur, {
                "id": lot_id, "symbol": code, "cost_price": cost, "qty": 100, "stop_pct": 8,
                "target_pct": 0, "buy_date": str(days[-5]), "remind_date": None, "lead_days": 0,
            }, lot_id, None, importing=True)

    market = {}
    messages = []

    def send(_title, body):
        messages.append(body)
        return True

    feed = SimpleNamespace(read=lambda _symbols, _now: market)

    def monitor():
        return Monitor(tmp_path, feed, "cloud", ("飞书", send), store=SharedStore())

    worker = monitor()

    def tick(seconds, price, *, stamp=None, other_price=57):
        now = start + timedelta(seconds=seconds)
        value = start + timedelta(seconds=stamp) if stamp is not None else now
        market[symbol] = (
            Market(bars, "live", Quote(price, int(value.timestamp() * 1000), name="行情简称"))
            if price is not None else Market([], "offline", issue="行情中断")
        )
        market[other] = Market(bars, "live", Quote(other_price, int(now.timestamp() * 1000)))
        worker.tick(now)

    def alerts():
        return [signal for signal in mobile_store.signals(kind="risk") if signal["symbol"] == symbol]

    tick(0, 55)
    assert len(messages) == 1 and messages[0].count(symbol) == 1
    assert messages[0].startswith(f"行情简称 · {symbol} · 浮盈保护预警")
    [first] = alerts()
    assert first["delivery"] == "已投递"
    assert first["title"] == "浮盈保护预警"
    mobile_store.mark_read({("risk", int(first["id"].split(":")[1]))})
    tick(30, 57)
    assert alerts()[0]["title"] == "恢复待确认"
    tick(60, 55, other_price=55)
    assert len(messages) == 2 and symbol not in messages[-1]
    assert messages[-1].startswith(f"平安银行 · {other} · 浮盈保护预警")
    assert alerts()[0]["read"]

    tick(90, 45)
    assert len(messages) == 3 and "触及止损线" in messages[-1]
    [upgraded] = alerts()
    assert upgraded["id"] == first["id"] and upgraded["occurred_at"] == first["occurred_at"]
    assert not upgraded["read"] and upgraded["title"] == "触及止损线"
    assert "首次触发 · 浮盈保护预警" in upgraded["note"]

    worker = monitor()
    tick(120, 45)
    tick(150, 57)
    tick(180, 57, stamp=150)
    tick(210, 56)  # Equal to the ATR line cannot confirm recovery.
    assert alerts()[0]["title"] == "风险待复核"
    tick(240, 57)
    tick(270, None)
    assert alerts()[0]["title"] == "风险待复核"
    for seconds in range(300, 480, 30):
        tick(seconds, 57)
    worker = monitor()  # Fresh prices already observed before restart still count.
    tick(479, 57)
    assert alerts()[0]["title"] == "恢复待确认"
    tick(480, 57)
    assert alerts()[0]["title"] == "已恢复" and len(messages) == 3

    tick(510, 55)
    assert len(alerts()) == 2 and alerts()[0]["delivery"] == "仅站内"
    assert len(messages) == 3
    for seconds in range(540, 721, 30):
        tick(seconds, 57)
    assert alerts()[0]["title"] == "已恢复"
    worker = monitor()
    tick(1800, 55)  # Exactly thirty minutes from the first warning.
    tick(3600, 55)  # A single active episode does not repeat at the cooldown boundary.
    assert len(messages) == 4 and len(alerts()) == 3

    market[symbol] = Market([*bars, Bar(day, 61, 54, 55)], "close")
    market[other] = Market([*bars, Bar(day, 61, 57, 57)], "close")
    worker.tick(start.replace(hour=15, minute=5))
    assert len(messages) == 5 and messages[-1].startswith(f"浦发银行 · {symbol} · 趋势走弱")
    assert len(alerts()) == 3 and alerts()[0]["title"] == "趋势走弱"
    assert not (tmp_path / "user_data" / "portfolio_risk" / "events.json").exists()
