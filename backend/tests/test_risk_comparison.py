"""Contract checks for personal paired daily exit studies."""

from datetime import date, datetime, time
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.custom.portfolio_risk import comparison as ex
from app.custom.portfolio_risk import create_router
from app.custom.portfolio_risk.engine import Bar, levels, trail
from app.custom.portfolio_risk.feeds import previous_day
from app.custom.portfolio_risk.research import Report, analyze, load_report, store_report
from app.market_time import CN_TZ

ROOT = "/api/custom/portfolio-risk"
DAY = date(2026, 12, 15)
NOW = datetime.combine(DAY, time(18), CN_TZ)


def bar(close=10, op=10, ma=10, atr=0.5, buy=True, sell=True):
    return ex.Candle(op, close, op, ma, atr, buy, sell)


def test_wait_tomorrow_gap_fees_and_halted_sell():
    # Trigger on buy day, next day limit down, then suspension and sale at the gap price.
    path = [bar(9), bar(8, 8, sell=False), None, bar(7, 7)] + [bar()] * 5
    trade = ex.exits(path, 0, "stop", 10)
    assert (trade.signal, trade.sold) == (0, 3)
    assert trade.proceeds == pytest.approx(7 * (1 - 0.0005) * (1 - 0.0002 - 0.0005))
    with pytest.raises(ValueError):
        ex.exits(path[:3], 0, "stop", 10)
    assert ex.exits([bar(9), bar(12, 11)], 0, "ma", 10).sold == 1


def test_fixed_is_independent_of_atr_and_ma():
    assert not ex.should_exit("ma", 9.2, 10, 8, 11)
    for rule in ex.POLICIES[1:]:
        assert ex.should_exit(rule, 9.2, 10, 8, 0)
    assert not ex.should_exit("confirmed", 10.2, 10, 10.1, 10.5)
    assert ex.should_exit("confirmed", 10.2, 10, 10.3, 10.5)
    assert not ex.should_exit("atr", 9.6, 10, 10.5, 9.9)
    assert ex.should_exit("stop_ma", 9.6, 10, 10.5, 9.9)


def test_trailing_previous_bar_and_rebound_measurement():
    path = [bar(12, atr=0.5), bar(10.9, atr=3), bar(11, 10.7), bar(12.3), bar(), bar(), bar()]
    trade = ex.exits(path, 0, "atr", 10)
    assert (trade.peak, trade.signal, trade.sold, trade.rebound) == (12, 1, 2, True)
    assert ex.exits(path[:3], 0, "atr", 10).rebound is None
    assert ex.exits([*path[:3]] + [bar(7)] * 4, 0, "atr", 10).proceeds == trade.proceeds
    with pytest.raises(ValueError):
        ex.exits(path, 0, "confirmed", 10)
    assert trail(11, 12, 3) == 11


def test_hold_cap_and_raw_price_limits():
    trade = ex.exits([bar()] * 21, 0, "ma", 10)
    assert (trade.signal, trade.sold) == (19, 20)
    assert ex.feasible("600000.SH", DAY, 11, 10) == (False, True)
    assert ex.feasible("600000.SH", DAY, 9, 10) == (True, False)
    assert ex.feasible("300001.SZ", DAY, 11, 10) == (True, True)
    assert ex.feasible("688001.SH", DAY, 12, 10) == (False, True)
    assert ex.feasible("920001.BJ", DAY, 7, 10) == (True, False)
    assert ex.feasible("600000.SH", DAY, 10, None) == (False, False)
    assert ex.feasible("600000.SH", date(2025, 10, 13), 10.5, 10) == (False, True)
    assert ex.drawdown([100, 120, 90, 99]) == 0.25


def test_shared_entries_cash_and_giveback():
    days = dates(26)
    paths = {
        "A": [bar(), bar(12), bar(10.8), bar(12.4, 11)] + [bar(12, 12)] * 22,
        "B": [bar(), bar(buy=False)] + [bar()] * 24,
        "C": [bar(), bar(op=900)] + [bar()] * 24,
    }
    result = ex.summary("top", days, 0, 1, {0: ["A", "B", "C"]}, paths)
    assert (result.trades, result.winners, result.blocked, result.unfunded) == (1, 1, 1, 1)
    atr = result.scores[3]
    assert atr.early == 1 and atr.follow == 1 and atr.recovered == 1
    paid = 10 * 1.0005 * 1.0002
    sold = 11 * 0.9995 * 0.9993
    assert atr.giveback == pytest.approx((12 - sold) / paid, abs=1e-6)
    assert atr.gain == pytest.approx(1900 * (sold - paid) / 100000, abs=1e-6)
    assert result.scores[0].days == 20
    assert result.scores[0].gain > atr.gain


def dates(n):
    days = [DAY]
    for _ in range(n - 1):
        days.append(previous_day(days[-1]))
    return days[::-1]


def data():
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
            for i, d in enumerate(dates(140))
            for j in range(6)
            for p in [round(10 + (i * (j + 1)) / 100, 2)]
        ]
    ).with_columns(pl.col("quote_ts").cast(pl.Int64))


def test_ranked_periods_json_and_live_atr(tmp_path):
    df = data()
    result = ex.run(df, NOW, "a" * 64)
    assert result.groups[1].end < result.groups[2].start
    assert result.groups[0].trades == 5 * result.groups[-1].trades
    report = analyze(df.tail(6 * 90), NOW)
    report.comparison = result
    packed = report.model_dump_json()
    assert len(packed.encode()) < 16384
    assert Report.model_validate_json(packed, strict=True) == report
    with pytest.raises(ValidationError):
        Report.model_validate_json(packed.replace('"rule":"ma"', '"rule":"other"'), strict=True)
    store_report(tmp_path, report, NOW)
    assert load_report(tmp_path, NOW)["report"]["comparison"]["digest"] == "a" * 64
    sym = "600000.SH"
    path = ex.tapes(df, {sym}, dates(140))[sym]
    rows = [
        Bar(r["date"], r["high"], r["low"], r["close"])
        for r in df.filter(pl.col("symbol") == sym).to_dicts()
    ]
    assert levels(rows, rows[-12].day, 10)[2] == pytest.approx(path[-1].atr)
    changed = df.with_columns(
        pl.when(pl.col("date") == DAY).then(30.0).otherwise(pl.col("close")).alias("close"),
        pl.when(pl.col("date") == DAY).then(31.0).otherwise(pl.col("high")).alias("high"),
    )
    assert ex.run(changed, NOW, "b" * 64).groups[1] == result.groups[1]


def test_actual_parquet_and_api(tmp_path, monkeypatch):
    monkeypatch.delenv("TSP_RISK_NOTIFY", raising=False)
    import app.custom.portfolio_risk as plugin

    monkeypatch.setattr(plugin, "cn_now", lambda: NOW)
    app = FastAPI()
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    app.include_router(create_router())
    df = data()
    with TestClient(app) as client:
        assert client.post(ROOT + "/compare").status_code == 422
        store_report(tmp_path, analyze(df.tail(6 * 90), NOW.replace(hour=17)), NOW)
        assert client.post(ROOT + "/compare").status_code == 422
        for (d,), daily in df.partition_by("date", as_dict=True).items():
            for key in ("kline_daily_enriched", "kline_daily"):
                directory = tmp_path / key / f"date={d}"
                directory.mkdir(parents=True)
                daily.drop("raw_open").write_parquet(directory / "part.parquet")
        response = client.post(ROOT + "/compare")
        assert response.status_code == 200, response.text
        assert client.get(ROOT).json()["research"]["report"]["comparison"] == response.json()
        raw = tmp_path / "kline_daily" / f"date={DAY}" / "part.parquet"
        df.filter(pl.col("date") == DAY).drop("raw_open").with_columns(
            pl.lit(3.0).alias("close")
        ).write_parquet(raw)
        assert client.post(ROOT + "/compare").status_code == 422
        assert client.get(ROOT).json()["research"]["report"]["comparison"] == response.json()
