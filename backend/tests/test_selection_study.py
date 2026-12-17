"""Timing, independent accounts and round-trip tests for selection v2."""

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.custom.portfolio_risk import comparison as ex
from app.custom.portfolio_risk import create_router
from app.custom.portfolio_risk import selection as sel
from app.custom.portfolio_risk.feeds import previous_day
from app.custom.portfolio_risk.research import Report, analyze, load_report, store_report
from app.market_time import CN_TZ

ROOT = "/api/custom/portfolio-risk"
DAY = date(2026, 12, 15)
NOW = datetime.combine(DAY, time(18), CN_TZ)
DAYS = [DAY]
for _ in range(139):
    DAYS.append(previous_day(DAYS[-1]))
DAYS.reverse()


def panel():
    return pl.DataFrame(
        [
            dict(
                symbol=f"{600000 + j}.SH",
                date=d,
                open=p,
                close=p,
                low=p - 0.1,
                high=p + 0.1,
                volume=10000.0,
                amount=2e8,
                raw_close=p,
                raw_open=p,
                quote_ts=None,
            )
            for i, d in enumerate(DAYS)
            for j in range(24)
            for p in [round(10 + i * (j + 1) / 450, 3)]
        ]
    ).with_columns(pl.col("quote_ts").cast(pl.Int64))


def snapshot(release=DAYS[0]):
    return pl.DataFrame(
        [
            dict(symbol=f"{600000 + j}.SH", release=release, sector_code="J66" if j < 12 else "C39")
            for j in range(24)
        ]
    )


def test_announcement_not_used_same_day_and_removals():
    change = DAYS[77]
    earlier = snapshot()
    updated = (
        snapshot(change)
        .filter(pl.col("symbol") != "600023.SH")
        .with_columns(pl.lit("D44").alias("sector_code"))
    )
    _, ranked, pub = sel.features(panel(), pl.concat([earlier, updated]), NOW)
    assert pub == [DAYS[0], change]

    def item(i, symbol):
        return ranked.filter((pl.col("day") == i) & (pl.col("symbol") == symbol)).to_dicts()[0]

    assert item(77, "600022.SH")["sector_code"] == "C39"
    assert item(78, "600022.SH")["sector_code"] == "D44"
    assert not item(78, "600023.SH")["known"]
    assert item(77, "600023.SH")["known"]
    with pytest.raises(ValueError):
        sel.features(panel(), updated, NOW)
    with pytest.raises(ValueError):
        sel.features(panel(), snapshot(DAYS[0] - timedelta(days=300)), NOW)


def test_cutoffs_and_deterministic_order():
    sample = dict(
        day=1,
        known=True,
        market=0.05,
        peer=0.08,
        excess=0.08,
        momentum=0.16,
        efficiency=0.3,
        up=11,
        premium=0.1,
        recent=0.12,
    )
    rows = [
        dict(sample, symbol=str(i), **d)
        for i, d in enumerate(
            [
                {},
                {"up": 10},
                {"recent": 0.1201},
                {"premium": 0.101},
                {"known": False},
                {"efficiency": 0.299},
                {"peer": 0.05},
                {"excess": 0},
                {},
            ]
        )
    ]
    groups = {
        key: df["symbol"].to_list() for key, df in sel.portfolios(pl.DataFrame(rows, strict=False))
    }
    assert groups["v2"] == ["0", "8"]
    assert "4" in groups["both"] and "4" not in groups["matched"]
    assert "1" in groups["cool"] and "2" in groups["trend"]
    assert "3" in groups["sector"] and "5" not in groups["trend"]


def test_future_cannot_change_past_and_v1_matches():
    df = panel()
    x = sel.experiment(df, snapshot(), NOW, "a" * 64)
    altered = df.with_columns(
        pl.when(pl.col("date") >= DAYS[90])
        .then(pl.col("close") - 0.05)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    y = sel.experiment(altered, snapshot(), NOW, "b" * 64)
    assert x.groups[1] == y.groups[1]
    assert x.groups[1].last < x.groups[2].first
    assert x.eligible > 0 and x.coverage == 1
    _, ranked, _ = sel.features(df, snapshot(), NOW)
    real = analyze(df.tail(90 * 24), NOW)
    original = dict(sel.portfolios(ranked))["v1"].filter(pl.col("date") == DAY).head(5)
    assert original["symbol"].to_list() == [c.symbol for c in real.candidates]
    real.selection = x
    real.comparison = ex.run(df, NOW, "a" * 64)
    packed = real.model_dump_json()
    assert len(packed.encode()) < 16384 and Report.model_validate_json(packed, strict=True) == real
    with pytest.raises(ValidationError):
        Report.model_validate_json(packed.replace('"coverage":1.0', '"coverage":1.8'), strict=True)
    with pytest.raises(ValueError):
        sel.experiment(df, snapshot().head(10), NOW, "a" * 64)


def test_buys_next_open_and_includes_fees_and_locks():
    def bar(op, close, can=True):
        return ex.Candle(op, close, op, 12, 1, can, can)

    path = [bar(100, 100), bar(10, 9), bar(8, 8, False), bar(7, 10)] + [bar(12, 13)] * 23
    gain, dd, n, invested, pending = sel.account({0: ["A"]}, {"A": path}, 0, 0, 27, "atr", 5)
    net = (7 * 0.9995 * 0.9993 - 10 * 1.0005 * 1.0002) * 1900
    assert gain == pytest.approx(net / 100000) and dd == pytest.approx(-gain)
    assert n == 1 and 0 < invested < 1 and not pending
    assert sel.account({0: ["A"]}, {"A": path}, 0, 0, 3, "atr", 5)[-1] == 1
    path[1] = bar(10, 9, False)
    assert sel.account({0: ["A"]}, {"A": path}, 0, 0, 27, "atr", 5) == (0, 0, 0, 0, 0)


def _index():
    return pl.DataFrame({"date": DAYS, "close": [1000.0 + i for i in range(len(DAYS))]})


def test_market_thresholds_and_no_promotion():
    from dataclasses import replace

    from app.custom.portfolio_risk.market import Signal, gate

    s = Signal(("first", "second"), 101, 100, 0.50, 200, frozenset(["second"]))
    assert gate(s, "A", 5, 0.5) == s.picks
    assert gate(s, "B", 5, 0.5) == s.picks
    assert gate(s, "C", 5, 0.5) == s.picks
    assert gate(s, "D", 5, 0.5) == ("second",)
    assert not gate(s, "D", 1, 0.5)
    for rule in ("B", "D"):
        assert not gate(replace(s, close=100), rule, 5, 0.5)
    for rule in ("C", "D"):
        assert not gate(replace(s, width=0.4999), rule, 5, 0.5)


def test_market_denominator_and_industry_use_all_consecutive_prices():
    from app.custom.portfolio_risk import market

    c = pl.col("symbol")
    raw = panel().with_columns(
        pl.when(c < "600012.SH")
        .then(100 - pl.col("close"))
        .otherwise(pl.col("close"))
        .alias("close"),
        pl.when(c == "600001.SH").then(100.0).otherwise(pl.col("amount")).alias("amount"),
    )
    widths, sector = market.breadth(raw, DAYS, snapshot(), [DAYS[0]])
    assert widths[50] == (0.5, 24) and sector[(50, "J66")] == 0 and sector[(50, "C39")] == 1
    # A missing bar removes the stock for 20 consecutive sessions only.
    missing = raw.filter(~((c == "600001.SH") & (pl.col("date") == DAYS[44])))
    widths, _ = market.breadth(missing, DAYS, snapshot(), [DAYS[0]])
    assert widths[43] == (0.5, 24) and widths[63] == (12 / 23, 23) and widths[64] == (0.5, 24)
    _, calendar = market.signals(raw, snapshot(), _index(), NOW)
    assert calendar[50].leaders and calendar[50].ma == 1040.5
    assert market.gate(calendar[50], "D", 5, 0.5) == calendar[50].picks


def test_market_invalid_index_and_future_isolation():
    from app.custom.portfolio_risk import market

    frame = panel()
    index = _index()
    for bad in (
        index.slice(1),
        pl.concat([index, index.tail(1)]),
        index.with_columns(pl.lit(float("nan")).alias("close")),
    ):
        with pytest.raises(ValueError, match="沪深300"):
            market.signals(frame, snapshot(), bad, NOW)
    a = market.prepare(frame, snapshot(), index, NOW)
    after = pl.col("date") > DAYS[88]
    b = market.prepare(
        frame.with_columns(
            pl.when(after).then(pl.col("close") - 0.05).otherwise(pl.col("close")).alias("close")
        ),
        snapshot(),
        index.with_columns(pl.when(after).then(500.0).otherwise(pl.col("close")).alias("close")),
        NOW,
    )
    assert a[1][88] == b[1][88]
    assert market.windows(*a)[1] == market.windows(*b)[1]
    assert market.windows(*a)[0].rows[1].trades > market.windows(*b)[0].rows[1].trades


def test_market_no_trade_accounts_and_exact_v2_replay():
    from app.custom.portfolio_risk import market

    frame = panel()
    v2 = sel.experiment(frame, snapshot(), NOW, "a" * 64)
    index = _index().with_columns(pl.lit(100.0).alias("close"))
    results = market.windows(*market.prepare(frame, snapshot(), index, NOW))
    for g, old in zip(results, v2.groups, strict=True):
        control, trend, width, combo = g.rows
        for field in ("trades", "gain", "invested", "pending", "drawdown", "worst"):
            assert getattr(control, field) == getattr(old.rows[-1], field) == getattr(width, field)
        assert not trend.active and trend.active_gain is None and trend.drawdown == 0
        assert not combo.trades and combo.active_dd is None and combo.gain == 0


def test_market_route_real_index_and_preserve_on_failure(tmp_path, monkeypatch):
    import app.custom.portfolio_risk as plugin
    from app.custom.portfolio_risk import market

    monkeypatch.setattr(plugin, "cn_now", lambda: NOW)
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    app = FastAPI()
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    app.include_router(create_router())
    df = panel()
    monkeypatch.setattr(market, "read_history", lambda *args: (df, "a" * 64, lambda: 1, 1))
    monkeypatch.setattr(market, "industries", lambda *args: snapshot())
    with TestClient(app) as c:
        assert c.post(ROOT + "/market").status_code == 422
        report = analyze(df.tail(90 * 24), NOW - timedelta(minutes=1))
        store_report(tmp_path, report, NOW)
        assert c.post(ROOT + "/market").status_code == 422
        for (date_,), sub in _index().partition_by("date", as_dict=True).items():
            folder = tmp_path / "kline_index_daily" / ("date=" + str(date_))
            folder.mkdir(parents=True)
            sub.with_columns(pl.lit(market.INDEX).alias("symbol")).write_parquet(
                folder / "part.parquet"
            )
        result = c.post(ROOT + "/market")
        assert result.status_code == 200, result.text
        assert c.get(ROOT).json()["research"]["report"]["market"] == result.json()
        report.generated = NOW + timedelta(minutes=1)
        assert not store_report(tmp_path, report, report.generated)
        before = load_report(tmp_path, NOW)["report"]
        packed = Report.model_validate(before).model_dump_json()
        assert Report.model_validate_json(packed, strict=True).market.version == "swing-market-v1"
        with pytest.raises(ValidationError):
            Report.model_validate_json(packed.replace('"rule":"A"', '"rule":"D"'), strict=True)
        _index().tail(1).with_columns(pl.lit("000001.SH").alias("symbol")).write_parquet(
            folder / "part.parquet"
        )
        assert c.post(ROOT + "/market").status_code == 422
        assert load_report(tmp_path, NOW)["report"] == before


def test_api_selection_and_stale_preservation(tmp_path, monkeypatch):
    import app.custom.portfolio_risk as plugin

    monkeypatch.setattr(plugin, "cn_now", lambda: NOW)
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    app = FastAPI()
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    app.include_router(create_router())
    df = panel()
    with TestClient(app) as c:
        assert c.post(ROOT + "/selection").status_code == 422
        report = analyze(df.tail(90 * 24), NOW - timedelta(minutes=1))
        store_report(tmp_path, report, NOW)
        monkeypatch.setattr(sel, "read_history", lambda *args: (df, "a" * 64, lambda: 1, 1))
        assert c.post(ROOT + "/selection").status_code == 422
        directory = tmp_path / "ext_data" / sel.TABLE / "timeseries" / ("date=" + str(DAYS[0]))
        directory.mkdir(parents=True)
        snapshot().drop("release").write_parquet(directory / "part.parquet")
        result = c.post(ROOT + "/selection")
        assert result.status_code == 200, result.text
        assert c.get(ROOT).json()["research"]["report"]["selection"] == result.json()
        report.generated = NOW + timedelta(minutes=1)
        assert not store_report(tmp_path, report, report.generated)
        snapshot().drop("release").with_columns(pl.lit("J66").alias("sector_code")).head(
            2
        ).write_parquet(directory / "part.parquet")
        assert c.post(ROOT + "/selection").status_code == 422
        assert load_report(tmp_path, NOW)["report"]["selection"] == result.json()
