"""Integration test. Explicit opt-in creates a disposable, loopback-only MySQL."""

import json
import os
import secrets
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.custom.portfolio_risk import cloud, mobile_ai, mobile_store
from app.custom.portfolio_risk.client import ROOT, CloudClient
from app.custom.portfolio_risk.engine import Bar, Market, Quote
from app.custom.portfolio_risk.migrate import migrate
from app.custom.portfolio_risk.monitor import Monitor
from app.custom.portfolio_risk.shared import SharedStore, transaction, write_lot
from app.market_time import CN_TZ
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
            Market(bars, "live", Quote(price, int(value.timestamp() * 1000)))
            if price is not None else Market([], "offline", issue="行情中断")
        )
        market[other] = Market(bars, "live", Quote(other_price, int(now.timestamp() * 1000)))
        worker.tick(now)

    def alerts():
        return [signal for signal in mobile_store.signals(kind="risk") if signal["symbol"] == symbol]

    tick(0, 55)
    assert len(messages) == 1 and messages[0].count(symbol) == 1
    [first] = alerts()
    assert first["delivery"] == "已投递"
    assert first["title"] == "浮盈保护预警"
    mobile_store.mark_read({("risk", int(first["id"].split(":")[1]))})
    tick(30, 57)
    assert alerts()[0]["title"] == "恢复待确认"
    tick(60, 55, other_price=55)
    assert len(messages) == 2 and other in messages[-1] and symbol not in messages[-1]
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
    assert len(messages) == 5 and "趋势走弱" in messages[-1]
    assert len(alerts()) == 3 and alerts()[0]["title"] == "趋势走弱"
    assert not (tmp_path / "user_data" / "portfolio_risk" / "events.json").exists()
