import asyncio
import json
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.custom.portfolio_risk import mobile_ai, mobile_selection, mobile_store
from app.custom.portfolio_risk.intraday import find_moves
from app.custom.portfolio_risk.mobile_routes import mobile_routes
from app.market_time import CN_TZ


def bar(price, volume=10):
    return price, price, price, price, volume, None


def test_minute_signals_use_completed_bars_and_same_time_volume():
    close = datetime(2026, 12, 18, 10, 30)
    bars = {close - timedelta(minutes=i): bar(102 if i == 0 else 99, 25) for i in range(15)}
    bars[close + timedelta(minutes=1)] = bar(150, 1000)
    history = {
        datetime.combine(day, close.time()) - timedelta(minutes=i): bar(99)
        for day in (date(2026, 12, d) for d in range(11, 18) if date(2026, 12, d).weekday() < 5)
        for i in range(15)
    }
    moves, volume = find_moves(bars, history, datetime(2026, 12, 18, 10, 31, 10, tzinfo=CN_TZ))
    assert volume
    assert [rule for rule, *_ in moves] == ["move-5m", "volume-15m"]
    assert all(at.minute == 30 for _, at, *_ in moves)
    incomplete = {stamp: row for stamp, row in history.items() if stamp.day != 17}
    moves, volume = find_moves(bars, incomplete, datetime(2026, 12, 18, 10, 31, tzinfo=CN_TZ))
    assert not volume
    assert [rule for rule, *_ in moves] == ["move-5m"]


@pytest.mark.parametrize("when", [
    datetime(2026, 12, 18, 13, 4, tzinfo=CN_TZ),
    datetime(2026, 12, 18, 13, 20, tzinfo=CN_TZ),
])
def test_minute_signals_skip_missing_and_lunch_windows(when):
    before = datetime(2026, 12, 18, 11, 30)
    after = datetime(2026, 12, 18, 13, 3)
    bars = {before - timedelta(minutes=i): bar(90) for i in range(15)}
    bars.update({after - timedelta(minutes=i): bar(102) for i in range(3)})
    assert find_moves(bars, {}, when) == ([], False)


def test_selection_rejects_duplicate_picks_intraday_and_future():
    pick = mobile_selection.Pick(symbol="600001.SH", reason="测试条件")
    with pytest.raises(ValueError):
        mobile_selection.Batch(strategy_id="oversold_bounce", version="a" * 64, rules="规则", picks=[pick, pick])
    batch = mobile_selection.Batch(strategy_id="oversold_bounce", version="a" * 64, rules="规则", picks=[])
    for hour in (14, 17):
        generated = datetime(2026, 12, 18, hour, 0, tzinfo=CN_TZ)
        value = mobile_selection.Publish(as_of=generated.date(), generated_at=generated, batches=[batch])
        with pytest.raises(HTTPException, match="已收盘"):
            mobile_selection.publish_selections(value, datetime(2026, 12, 18, 15, 30, tzinfo=CN_TZ))


def test_read_keys_validate_type_and_deduplicate():
    assert mobile_store.ReadSignals(ids=["risk:1", "risk:1", "mobile:4"]).keys() == {("risk", 1), ("mobile", 4)}
    with pytest.raises(HTTPException):
        mobile_store.ReadSignals(ids=["risk:0"]).keys()


def test_legacy_signal_delivery_is_readable_and_new_signals_set_delivery(monkeypatch):
    broken = "仅站内".encode().decode("cp1252")
    now = datetime(2026, 12, 18, 15, tzinfo=CN_TZ)
    cursor = SimpleNamespace(
        execute=Mock(), rowcount=1, lastrowid=1,
        fetchall=lambda: [{"signal_id": i, "kind": "trade", "symbol": "600584.SH",
                           "occurred_at": now, "payload": "{}", "delivery": value, "read_at": None}
                          for i, value in enumerate((broken, "已投递"), 1)],
    )
    monkeypatch.setattr(mobile_store, "transaction", lambda: nullcontext(cursor))
    assert [s["delivery"] for s in mobile_store.signals("trade")] == ["仅站内", "已投递"]
    mobile_store.insert_signal(cursor, "trade", "600584.SH", now, "key", {})
    statement, parameters = cursor.execute.call_args.args
    assert "payload,delivery" in statement
    assert parameters[-1] == "仅站内"


@pytest.mark.parametrize(("kind", "symbol", "provided", "label"), [
    ("movement", "300570.SZ", "  行情简称  ", "行情简称 · 300570.SZ"),
    ("strategy", "300570.SZ", "300570", "太辰光 · 300570.SZ"),
    ("strategy", "999999.SZ", "名称待同步", "999999.SZ"),
])
def test_mobile_signal_push_uses_stock_name(monkeypatch, kind, symbol, provided, label):
    cursor = SimpleNamespace(execute=Mock())
    monkeypatch.setattr(mobile_store, "transaction", lambda: nullcontext(cursor))
    monkeypatch.setattr(
        mobile_store, "preferences",
        lambda: mobile_store.Preferences(movement_push=True, strategy_push=True),
    )
    send = Mock(return_value=True)
    mobile_store.deliver_signals(send, kind, [
        {"id": 1, "symbol": symbol, "name": provided, "title": "测试信号", "note": "测试详情"},
    ])
    send.assert_called_once_with("TSP 信号提醒", f"{label} · 测试信号 · 测试详情")


def test_cloud_model_test_reads_draft_and_never_saves_key(monkeypatch):
    values = {}
    monkeypatch.setattr(mobile_ai.secrets_store, "load", lambda: dict(values))
    monkeypatch.setattr(mobile_ai.secrets_store, "save", values.update)
    mock = AsyncMock(return_value="OK")
    monkeypatch.setattr(mobile_ai, "call", mock)
    app = FastAPI()
    app.state.portfolio_risk = SimpleNamespace(store=object())
    app.include_router(mobile_routes())
    request = {"base_url": "https://api.openai.com/v1", "model": "demo", "api_key": "fake-private-key"}
    with TestClient(app) as client:
        assert client.post("/ai/test", json=request).json() == {"ok": True}
        assert not values
        saved = client.put("/ai/config", json=request)
        assert saved.json()["configured"]
        assert "fake-private-key" not in saved.text
        assert "fake-private-key" not in client.get("/ai/config").text
        denied = client.post("/ai/test", json={**request, "base_url": "https://127.0.0.1/v1"})
        assert denied.status_code == 422
        wrong_host = client.put("/ai/config", json={"base_url": "https://api.deepseek.com", "model": "demo"})
        assert wrong_host.status_code == 422
    mock.assert_awaited_once()


def test_analysis_snapshot_supplies_cited_dates_and_checks_target(monkeypatch):
    worker = SimpleNamespace(snapshot=lambda now: {
        "checked_at": "2026-12-18T14:07:00+08:00",
        "rows": [{"lot": {"symbol": "600001.SH", "qty": 500}, "as_of": "2026-12-18T14:06:00+08:00",
                  "state": "warn", "price": 21.0, "line": 22.0, "atr": 1.2, "peak": 25.0},
                 {"lot": {"symbol": "600001.SH"}, "phase": "pending", "price": None,
                  "reference": {"as_of": "2026-12-17", "price": 21.5, "atr": 1.3}}],
    })
    facts, sources = mobile_ai.evidence(mobile_ai.Ask(symbol="600001.SH"), worker, None)
    assert facts["holdings"][0]["line"] == 22.0
    assert facts["holdings"][0]["atr"] == 1.2
    assert facts["holdings"][0]["peak"] == 25.0
    assert "qty" not in facts["holdings"][0]
    assert facts["holdings"][1]["price"] is None
    assert facts["holdings"][1]["reference"]["price"] == 21.5
    assert sources == [{"label": "持仓风控", "at": "2026-12-18T14:07:00+08:00"},
                       {"label": "持仓参考行情", "at": "2026-12-17"}]
    with pytest.raises(HTTPException):
        mobile_ai.evidence(mobile_ai.Ask(symbol="600002.SH"), worker, None)


def test_mobile_model_reports_truncated_completions(monkeypatch):
    import httpx

    async def respond(request):
        assert json.loads(request.content)["max_tokens"] == 3000
        return httpx.Response(200, json={"choices": [
            {"index": 0, "message": {"role": "assistant", "content": "未完的报告"}, "finish_reason": "length"}
        ]})

    monkeypatch.setattr(mobile_ai, "httpx", SimpleNamespace(AsyncClient=lambda **kwargs: (
        httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)
    )))
    config = {"model": "demo", "base_url": "https://api.openai.com/v1", "api_key": "test"}
    with pytest.raises(HTTPException, match="报告未完成"):
        asyncio.run(mobile_ai.call(config, [{"role": "user", "content": "test"}], limit=3000))


def test_mobile_analysis_refreshes_missing_daily_data_after_close(monkeypatch):
    now = datetime(2026, 12, 18, 16, tzinfo=CN_TZ)
    summary = {"as_of": "2026-12-18", "price_basis": "raw", "close": 50.64,
               "ma20": 56.09, "rsi_14": 35.42, "vol_ratio_5d": 1.07}
    worker = SimpleNamespace(feed=object(), snapshot=lambda _: {
        "checked_at": now.isoformat(),
        "rows": [{"lot": {"symbol": "600584.SH", "cost_price": 52.86, "stop_pct": 5},
                  "as_of": "2026-12-18", "profit": -4.2, "atr": 2.815, "peak": 52.03}],
    })
    monkeypatch.setattr(mobile_ai, "PublicFeed", object)
    monkeypatch.setattr(mobile_ai, "get_config", lambda: {"model": "demo"})
    monkeypatch.setattr(mobile_ai.daily_indicators, "read_summary", Mock(side_effect=[None, summary]))
    refresh = Mock(return_value={"updated": 1})
    monkeypatch.setattr(mobile_ai.cloud_indicators, "refresh", refresh)
    model = AsyncMock(return_value="### 核心结论\n等待复核")
    monkeypatch.setattr(mobile_ai, "call", model)

    report = asyncio.run(mobile_ai.analyze(mobile_ai.Ask(symbol="600584.SH"), worker, now))
    refresh.assert_called_once_with(["600584.SH"], now.date(), now)
    assert report["name"] == "长电科技"
    assert report["indicator_notice"] is None
    daily, holding = report["metrics"]
    assert {"label": "5 日量比", "value": "1.07 倍"} in daily["rows"]
    assert {"label": "相对成本收益率", "value": "-4.20%"} in holding["rows"]
    assert {"label": "固定止损线", "value": "50.2170 元"} in holding["rows"]
    assert json.loads(model.await_args.args[1][-1]["content"])["指标与单位"] == report["metrics"]
