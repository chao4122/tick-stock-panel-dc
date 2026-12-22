from datetime import date, datetime, timedelta

import polars as pl
import pytest

from app.custom.portfolio_risk.daily_indicators import summarize_daily
from app.market_time import CN_TZ
from app.repository import DataStore, KlineRepository


def write_daily(root, day, rows):
    path = root / "kline_daily_enriched" / f"date={day}"
    path.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([{"date": day, **row} for row in rows]).write_parquet(path / "part.parquet")


def test_pc_indicators_skip_intraday_and_guard_indicator_warmup(tmp_path):
    symbols = ["600519.SH", "000001.SZ", "300570.SZ"]
    start = date(2024, 11, 1)
    days = [start + timedelta(days=i) for i in range(50) if (start + timedelta(days=i)).weekday() < 5]
    repo = KlineRepository(DataStore(tmp_path, defer_database=True))
    for index, day in enumerate(days):
        rows = [{"symbol": symbols[0], "close": 20.0 + index, "volume": 100.0 + index}]
        if index >= len(days) - 5:
            rows.append({"symbol": symbols[1], "close": 12.0, "volume": 100.0})
        write_daily(tmp_path, day, rows)

    monday = date(2024, 12, 23)
    full_stamp = datetime(2024, 12, 23, 15, 1, tzinfo=CN_TZ)
    write_daily(tmp_path, monday, [
        {"symbol": symbols[0], "close": 2000.0, "volume": 2000.0,
         "quote_ts": int(full_stamp.replace(hour=14).timestamp() * 1000)},
        {"symbol": symbols[1], "close": 12.0, "volume": 100.0,
         "quote_ts": int(full_stamp.timestamp() * 1000)},
    ])

    before = summarize_daily(repo, symbols, full_stamp)
    assert before[symbols[0]].as_of == before[symbols[1]].as_of == days[-1]
    rows = summarize_daily(repo, symbols, full_stamp.replace(minute=20))
    assert set(rows) == set(symbols[:2])
    mature = rows[symbols[0]]
    assert mature.as_of == days[-1] and mature.price_basis == "qfq"
    assert mature.ma5 == pytest.approx(mature.close - 2)
    assert mature.ma10 == pytest.approx(mature.close - 4.5)
    assert mature.ma20 == pytest.approx(mature.close - 9.5)
    assert mature.macd_dif > 0 and mature.macd_dea > 0
    assert mature.macd_hist == pytest.approx(2 * (mature.macd_dif - mature.macd_dea))
    assert mature.rsi_14 == pytest.approx(100)
    assert mature.vol_ratio_5d == pytest.approx((99 + len(days)) / (96 + len(days)))

    recent = rows[symbols[1]]
    assert recent.as_of == monday and recent.ma5 == 12.0 and recent.vol_ratio_5d == 1.0
    assert recent.ma10 is None and recent.ma20 is None and recent.macd_dif is None and recent.rsi_14 is None


def test_pc_indicators_refuse_duplicate_symbol_days(tmp_path):
    repo = KlineRepository(DataStore(tmp_path, defer_database=True))
    day = date(2024, 12, 20)
    row = {"symbol": "600519.SH", "close": 30.0, "volume": 100.0}
    write_daily(tmp_path, day, [row, row])
    with pytest.raises(ValueError, match="重复"):
        summarize_daily(repo, [row["symbol"]], datetime(2024, 12, 20, 16, tzinfo=CN_TZ))
