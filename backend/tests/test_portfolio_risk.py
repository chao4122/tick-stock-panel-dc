from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import settings
from app.custom.portfolio_risk import cloud, create_router
from app.custom.portfolio_risk.engine import Bar, Market, Quote, demo, evaluate, levels
from app.custom.portfolio_risk.feeds import LocalFeed, TargetedFeed, previous_day
from app.custom.portfolio_risk.monitor import Monitor
from app.custom.portfolio_risk.public_feed import PublicFeed
from app.custom.portfolio_risk.research import Report, analyze, load_report, scan, store_report
from app.market_time import CN_TZ
from app.services import auth
from app.strategy import lots

NOW = datetime(2026, 12, 16, 10, 5, tzinfo=CN_TZ)
ROOT = "/api/custom/portfolio-risk"
TODAY = NOW.date()


def history(n):
    dates = [previous_day(TODAY)]
    for _ in range(n - 1):
        dates.append(previous_day(dates[-1]))
    return dates[::-1]


DAYS = history(60)
BARS = [Bar(d, 61, 59, 60) for d in DAYS]
LOT = dict(
    id="lot_test",
    symbol="600000.SH",
    buy_date=str(DAYS[-6]),
    cost_price=50,
    qty=100,
    stop_pct=8,
    target_pct=0,
)


def live(price=55.8, age=0):
    return Market(BARS, "live", Quote(price, int(NOW.timestamp() - age) * 1000, 60))


@pytest.mark.parametrize(
    "stage,state",
    [("warn", "warn"), ("close", "confirmed"), ("stale", "missing"), ("recovered", "recovered")],
)
def test_demo(stage, state):
    row = demo(NOW, stage)
    assert row["state"] == state
    if state != "missing":
        assert row["line"] == 56


def test_wilder_trailing_close_no_lookahead():
    line, peak, atr = levels(BARS, DAYS[-6], 50)
    assert (line, peak, atr) == (56, 60, 2)
    assert levels(BARS, DAYS[-6], 57)[0] is None
    assert evaluate(LOT, live(56), NOW)["state"] == "normal"
    assert evaluate(LOT, live(), NOW)["giveback"] == 8.4
    assert evaluate(LOT, live(46), NOW)["state"] == "stop"
    end = NOW.replace(hour=16)
    result = evaluate(LOT, Market([*BARS, Bar(TODAY, 72, 59, 70)], "close"), end)
    assert result["line"] == 56 < result["next_line"]
    assert result["ma20"] == 60.5
    weak = evaluate(LOT, Market([*BARS, Bar(TODAY, 60, 50, 54)], "close"), end)
    assert weak["next_line"] == 56 and weak["state"] == "confirmed"
    assert evaluate(LOT, Market(BARS, "close"), end)["state"] == "missing"


def test_coverage_and_corporate_actions():
    for sample in [
        Market(BARS[:5], "live", live().quote),
        Market(BARS, "live", Quote(52, live().quote.ms, 57)),
        Market([*BARS[:-1], Bar(DAYS[-1], 62, 59, 60, False)], "live", live().quote),
        live(54, 121),
        live(54, -10),
        live(54, 86400),
    ]:
        assert evaluate(LOT, sample, NOW)["state"] == "missing"
    today = {**LOT, "buy_date": str(TODAY)}
    assert evaluate(today, live(), NOW)["state"] == "new"
    assert evaluate(today, live(45), NOW)["restricted"]
    assert evaluate({**LOT, "buy_date": None}, live(), NOW)["state"] == "missing"


def test_monitor_dedup_restore_recovery_and_failed_delivery(tmp_path):
    lots.save_one(tmp_path, lots.normalize_lot(LOT))
    value = live()
    messages = []
    feed = SimpleNamespace(read=lambda symbols, now: {LOT["symbol"]: value})

    def monitor():
        return Monitor(tmp_path, feed, "cloud", ("test", lambda title, body: messages.append(body)))

    m = monitor()
    m.tick(NOW)
    m.tick(NOW)
    m = monitor()
    m.tick(NOW)
    assert len(messages) == 1
    assert m.snapshot(NOW)["events"][0]["delivery"] == "投递失败"
    value = live(57)
    m.tick(NOW)
    m.tick(NOW)
    assert len(messages) == 2 and m.snapshot(NOW)["rows"][0]["state"] == "recovered"
    value = live(54)
    m.tick(NOW)
    value = Market([*BARS, Bar(TODAY, 61, 54, 54)], "close")
    m.tick(NOW.replace(hour=16))
    assert len(messages) == 4 and m.book["events"][0]["state"] == "confirmed"
    assert m.snapshot(NOW.replace(hour=17))["rows"][0]["state"] == "missing"
    lots.delete_one(tmp_path, LOT["id"])
    m.tick(NOW)
    assert not m.snapshot(NOW)["rows"] and not m.book["states"]


def test_public_feed_hides_legacy_missing_fuyao_key_events(tmp_path):
    key_event = {"state": "missing", "note": "未配置扶摇行情密钥"}
    current_issue = {"state": "missing", "note": "腾讯未返回最近完整日线，暂停信号"}
    warning = {"state": "warn", "note": "盘中跌破保护线"}
    events = [key_event] * 26 + [current_issue, warning]
    store = SimpleNamespace(positions=list, book=lambda: {"states": {}, "events": events})
    public = Monitor(tmp_path, PublicFeed(), "cloud", ("未开启", None), store=store)
    assert public.snapshot(NOW)["events"] == [current_issue, warning]
    assert public.book["events"] == [key_event] * 26 + [current_issue, warning]
    fuyao = Monitor(tmp_path, TargetedFeed(""), "cloud", ("未开启", None), store=store)
    assert fuyao.snapshot(NOW)["events"][0] == key_event



def test_public_close_wait_keeps_reference_and_confirms_after_retry(tmp_path):
    lots.save_one(tmp_path, lots.normalize_lot(LOT))
    symbol = LOT["symbol"]
    at = datetime.combine(TODAY, time(15, 0), CN_TZ)
    daily_ready = False
    bars = [(bar.day, bar.high, bar.low, bar.close, bar.comparable) for bar in BARS]

    def history(_http, _symbol):
        return [*bars, (TODAY, 61, 54, 54, True)] if daily_ready else bars

    client = SimpleNamespace(http=None, quotes=lambda _symbols: [{
        "symbol": symbol, "last_price": 54, "timestamp": int(at.timestamp() * 1000),
        "prev_close": 60, "name": "样本股票",
    }])
    messages = []
    monitor = Monitor(
        tmp_path, PublicFeed(client, history), "cloud",
        ("test", lambda _title, message: messages.append(message)),
    )
    monitor.tick(at)
    [pending] = monitor.snapshot(at)["rows"]
    assert pending["lot"]["id"] == LOT["id"] and pending["lot"]["qty"] == LOT["qty"]
    assert pending["phase"] == "pending" and pending["state"] == "missing" and pending["price"] is None
    assert pending["reference"]["as_of"] == str(DAYS[-1])
    assert pending["reference"]["price"] == 60 and pending["reference"]["profit"] == 20
    assert pending["reference"]["line"] == 56 and pending["reference"]["ma20"] == 60

    late = at + timedelta(minutes=15)
    monitor.tick(late)
    [pending] = monitor.snapshot(late)["rows"]
    assert pending["phase"] == "pending" and pending["price"] is None
    assert "腾讯未返回" in pending["note"] and pending["reference"]["price"] == 60
    daily_ready = True
    before_retry = late + timedelta(minutes=4, seconds=59)
    monitor.tick(before_retry)
    assert monitor.snapshot(before_retry)["rows"][0]["phase"] == "pending"
    assert not messages

    retry = late + timedelta(minutes=5)
    monitor.tick(retry)
    [closed] = monitor.snapshot(retry)["rows"]
    assert closed["lot"] == pending["lot"]
    assert closed["phase"] == "close" and closed["state"] == "confirmed"
    assert closed["price"] == 54 and "reference" not in closed
    assert len(messages) == 1


def test_pending_snapshot_prefers_last_verified_intraday_quote(tmp_path):
    lots.save_one(tmp_path, lots.normalize_lot(LOT))
    close = datetime.combine(TODAY, time(15), CN_TZ)
    last_live = close - timedelta(seconds=15)
    live_quote = Quote(55.8, int(last_live.timestamp() * 1000))
    market = Market(BARS, "live", live_quote)
    feed = SimpleNamespace(read=lambda _symbols, _now: {LOT["symbol"]: market})
    monitor = Monitor(tmp_path, feed, "local", ("test", None))

    monitor.tick(last_live)
    [transition] = monitor.snapshot(close)["rows"]
    assert transition["price"] is None and transition["reference"]["price"] == 55.8

    market = Market(BARS, "pending")
    monitor.tick(close)
    [pending] = monitor.snapshot(close)["rows"]
    assert pending["price"] is None and pending["state"] == "missing"
    assert pending["reference"]["price"] == 55.8
    assert pending["reference"]["as_of"] == last_live.isoformat()


def test_tsp_repository_read_only_and_stale():
    latest = pl.DataFrame(
        [
            dict(
                symbol=LOT["symbol"],
                date=TODAY,
                raw_close=55.8,
                volume=30,
                prev_close=60,
                quote_ts=live().quote.ms,
            )
        ]
    )
    repo = SimpleNamespace(
        get_enriched_latest=lambda **kw: (latest, TODAY),
        resolve_asset_type=lambda s: "stock",
        get_daily=lambda *args, **kw: pl.DataFrame(
            [
                dict(date=d, close=60, high=61, low=59, raw_close=60, volume=1, quote_ts=None)
                for d in DAYS
            ]
        ),
    )
    feed = LocalFeed(repo)
    symbol = LOT["symbol"]
    assert evaluate(LOT, feed.read([symbol], NOW)[symbol], NOW)["state"] == "warn"
    assert (
        evaluate(LOT, feed.read([symbol], NOW)[symbol], NOW + timedelta(minutes=4))["state"]
        == "missing"
    )
    repo.resolve_asset_type = lambda s: "etf"
    assert feed.read([symbol], NOW)[symbol].issue


def test_targeted_request_has_no_market_fallback():
    calls = []
    symbol = LOT["symbol"]

    def ms(d):
        return int(datetime.combine(d, time.min, CN_TZ).timestamp()) * 1000

    class Fake:
        def trading_days(self):
            return [{"date_ms": ms(d)} for d in [*DAYS, TODAY]]

        def historical_kline(self, s, start, end, **kwargs):
            assert s == symbol and kwargs == {"adjust": "none", "checked": True}
            calls.append(s)
            return [
                dict(date_ms=ms(d), high_price=61, low_price=59, close_price=60, volume=1000)
                for d in DAYS
            ]

        def _get(self, path, params):
            assert path.endswith("/prices/snapshot") and params == {"thscodes": symbol}
            return {
                "item": [{"thscode": symbol, "last_price": 55.8, "volume": 100, "prev_price": 60}],
                "timestamp": live().quote.ms,
            }

    feed = TargetedFeed("", Fake())
    for _ in range(2):
        assert evaluate(LOT, feed.read([symbol], NOW)[symbol], NOW)["state"] == "warn"
    assert calls == [symbol]
    assert TargetedFeed("").read([symbol], NOW)[symbol].issue


def panel():
    return pl.DataFrame(
        [
            dict(
                symbol=f"{600000 + j}.SH",
                date=d,
                close=10 + (j + 1) * i / 50,
                amount=2e8,
                quote_ts=None,
            )
            for j in range(7)
            for i, d in enumerate(DAYS)
        ]
    )


def test_research_and_transfer(tmp_path):
    report = analyze(panel(), NOW)
    assert report.universe == report.eligible == 7
    assert len(report.candidates) == 5 and report.candidates[0].symbol == "600006.SH"
    assert [s.samples for s in report.study] == [31, 26, 16]
    assert all(s.rank_ic == 1 for s in report.study)
    assert store_report(tmp_path, report, NOW)
    assert not store_report(tmp_path, report, NOW)
    assert not load_report(tmp_path, NOW)["expired"]
    assert load_report(tmp_path, NOW.replace(hour=16))["expired"]
    with pytest.raises(ValueError):
        store_report(
            tmp_path, report.model_copy(update={"generated": NOW - timedelta(seconds=5)}), NOW
        )
    with pytest.raises(ValidationError):
        Report.model_validate({**report.model_dump(), "lots": []})
    assert not analyze(panel().with_columns(pl.lit(10.0).alias("close")), NOW).candidates
    with pytest.raises(ValueError):
        analyze(panel().filter(pl.col("date") != DAYS[-4]), NOW)
    with pytest.raises(ValueError):
        scan(tmp_path, NOW)


def test_parquet_scan(tmp_path):
    for day, sub in panel().partition_by("date", as_dict=True).items():
        directory = tmp_path / "kline_daily_enriched" / f"date={day[0]}"
        directory.mkdir(parents=True)
        sub.with_columns(pl.col("quote_ts").cast(pl.Int64)).write_parquet(
            directory / "part.parquet"
        )
    assert scan(tmp_path, NOW).eligible == 7


def test_stale_snapshot_before_next_tick(tmp_path):
    lots.save_one(tmp_path, lots.normalize_lot(LOT))
    feed = SimpleNamespace(read=lambda symbols, now: {LOT["symbol"]: live(age=110)})
    monitor = Monitor(tmp_path, feed, "local", ("test", None))
    monitor.tick(NOW)
    assert monitor.snapshot(NOW)["rows"][0]["state"] == "warn"
    row = monitor.snapshot(NOW + timedelta(seconds=15))["rows"][0]
    assert row["state"] == "missing" and row["price"] is None


def test_baseline_from_native_evidence(tmp_path):
    from app.backtest.evidence import save_evidence
    from app.custom.portfolio_risk.research import attach_baseline

    report = analyze(panel(), NOW)
    store_report(tmp_path, report, NOW)
    cfg = dict(
        strategy_id="custom_swing_ma20_v1",
        end=report.as_of.isoformat(),
        start=str(DAYS[1]),
        entry_fill="open_t+1",
        exit_fill="open_t+1",
        max_positions=5,
        mode="position",
        initial_capital=100000,
        commission_pct=0.0002,
        stamp_tax_pct=0.0005,
        slippage_bps=5,
        asset_type="stock",
        price_basis="qfq",
    )
    evidence = dict(
        schema_version=1,
        run_id="1111111111",
        strategy={},
        config=cfg,
        lookahead={"status": "passed"},
        execution_timing={"status": "passed"},
        result_summary=dict(n_trades=4, total_return=-0.05, max_drawdown=-0.11, win_rate=0.5),
    )
    save_evidence(tmp_path, evidence)
    result = attach_baseline(tmp_path, evidence["run_id"], NOW + timedelta(minutes=1))
    assert result.checked and result.trades == 4
    report.generated = NOW + timedelta(minutes=3)
    assert not store_report(tmp_path, report, report.generated)
    assert load_report(tmp_path, NOW)["report"]["baseline"]["total_return"] == -0.05
    save_evidence(
        tmp_path, {**evidence, "run_id": "2222222222", "config": {**cfg, "end": str(DAYS[-2])}}
    )
    with pytest.raises(ValueError):
        attach_baseline(tmp_path, "2222222222", NOW + timedelta(minutes=4))


def test_strategy_matches_research_without_future_prices():
    import runpy
    from pathlib import Path

    template = (
        Path(__file__).resolve().parents[2] / "examples" / "portfolio-risk" / "swing_ma20_v1.py"
    )
    strategy = runpy.run_path(str(template))
    df = (
        panel()
        .sort(["symbol", "date"])
        .with_columns(
            pl.col("close").rolling_mean(20).over("symbol").alias("ma20"),
            (pl.col("close") / pl.col("close").shift(20) - 1).over("symbol").alias("momentum_20d"),
        )
    )
    hit = strategy["filter_history"](df, {})
    as_of = DAYS[-3]
    trimmed = df.filter(pl.col("date") <= as_of)
    expected = [c.symbol for c in analyze(trimmed, NOW).candidates]
    assert hit.filter(pl.col("date") == as_of)["symbol"].to_list() == expected
    assert hit.filter(pl.col("date") <= as_of).equals(strategy["filter_history"](trimmed, {}))


def test_desktop_routes(tmp_path, monkeypatch):
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    app = FastAPI()
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    app.include_router(create_router())
    with TestClient(app) as client:
        assert client.get(ROOT).json()["rows"] == []
        assert client.get(ROOT + "/demo/warn").json()["line"] == 56
        assert client.get(ROOT + "/demo/invalid").status_code == 422
        assert client.post(ROOT + "/scan").status_code == 422
        assert client.post(ROOT + "/report").status_code == 404
        assert not lots.load_all(tmp_path)


def test_cloud_auth_lots_and_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("TSP_PORTFOLIO_STORAGE", "legacy")
    monkeypatch.setenv("TSP_RISK_PROVIDER", "fuyao")
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "auth_password", "isolated-test-only")
    auth.invalidate_runtime_caches()
    with TestClient(cloud.app) as client:
        if (cloud.static / "risk.html").is_file():
            assert client.get("/").headers["cache-control"] == "no-store"
        assert client.get(ROOT).status_code == 401
        assert (
            client.post("/api/auth/login", json={"password": settings.auth_password}).status_code
            == 200
        )
        assert client.get(ROOT).status_code == 200
        assert client.post(ROOT + "/scan").status_code == 404
        assert client.post(ROOT + "/compare").status_code == 404
        assert client.post(ROOT + "/selection").status_code == 404
        assert client.post(ROOT + "/market").status_code == 404
        assert client.post(ROOT + "/report", content=b"*" * 32769).status_code == 413
        assert client.post(ROOT + "/report", json={"bad": 7}).status_code == 422
        actual = datetime.now(CN_TZ)
        report = analyze(panel(), NOW).model_copy(
            update={"generated": actual, "as_of": actual.date()}
        )
        for changed in [True, False]:
            assert client.post(ROOT + "/report", json=report.model_dump(mode="json")).json() == {
                "updated": changed
            }
        url = "/api/lots"
        lot = {**LOT, "id": "", "buy_date": str(date.today() - timedelta(days=5))}
        assert client.post(url, json={**lot, "symbol": "bad"}).status_code == 422
        res = client.post(url, json=lot)
        assert res.status_code == 200
        key = res.json()["lot"]["id"]
        assert client.get(ROOT).json()["rows"][0]["state"] == "missing"
        assert client.delete(url + "/" + key).status_code == 200
        assert not client.get(ROOT).json()["rows"]
    auth.invalidate_runtime_caches()
