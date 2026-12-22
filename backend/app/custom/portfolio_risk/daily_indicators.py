"""Daily indicators shared with the mobile report service."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.market_time import CN_TZ
from app.services.trading_day import announced_weekday_closures

from .shared import encode, transaction, utc

_READY_AT = time(15, 15)
_CLOSE = time(15)
_HISTORY_DAYS = 180
_MIN_BARS = {
    "ma5": 5, "ma10": 10, "ma20": 20,
    "macd_dif": 34, "macd_dea": 34, "macd_hist": 34,
    "rsi_14": 15, "vol_ratio_5d": 6,
}
_Price = Annotated[float, Field(gt=0)]


class DailySummary(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    symbol: str = Field(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")
    as_of: date
    price_basis: Literal["qfq", "raw"] = "qfq"
    bars: int = Field(ge=5, le=_HISTORY_DAYS)
    close: _Price
    ma5: _Price | None
    ma10: _Price | None
    ma20: _Price | None
    macd_dif: float | None
    macd_dea: float | None
    macd_hist: float | None
    rsi_14: Annotated[float, Field(ge=0, le=100)] | None
    vol_ratio_5d: Annotated[float, Field(ge=0)] | None

    @model_validator(mode="after")
    def check_warmup(self):
        if any(self.bars < minimum and getattr(self, key) is not None for key, minimum in _MIN_BARS.items()):
            raise ValueError("指标预热样本不足")
        return self


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generated_at: datetime
    rows: list[DailySummary] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def validate_batch(self):
        if self.generated_at.utcoffset() is None or len({r.symbol for r in self.rows}) != len(self.rows):
            raise ValueError("生成时间须包含时区，股票不得重复")
        return self


def _is_session(day: date) -> bool:
    return day.weekday() < 5 and day not in announced_weekday_closures()


def _closed_cutoff(now: datetime) -> date:
    local_now = now.astimezone(CN_TZ)
    return local_now.date() - timedelta(days=local_now.time() < _READY_AT)


def summarize_daily(repo, symbols: list[str], now: datetime) -> dict[str, DailySummary]:
    import polars as pl

    from app.parquet import scan_enriched_parquet
    from app.repository.storage import enriched_dirname, enriched_partition_dates

    root = repo.store.data_dir
    end = _closed_cutoff(now)
    generation = repo.get_enriched_generation_snapshot("stock").through(end)
    days = [d for d in enriched_partition_dates(root, "stock", end=end) if _is_session(d)][-_HISTORY_DAYS:]
    if not days:
        raise ValueError("请先在 PC 同步已收盘日线并计算指标")
    paths = [root / enriched_dirname("stock") / f"date={day}" / "part.parquet" for day in days]
    quote = pl.from_epoch("quote_ts", time_unit="ms").dt.replace_time_zone("UTC").dt.convert_time_zone("Asia/Shanghai")
    df = (
        scan_enriched_parquet(paths, hive_partitioning=False)
        .filter(pl.col("symbol").is_in(symbols) & pl.col("date").is_in(days))
        .select("symbol", "date", "close", "volume", "quote_ts")
        .collect()
    )
    # Batch history has a null quote timestamp. Realtime snapshots must be from
    # their own trading day and at or after the closing boundary.
    complete = df.filter(
        pl.col("quote_ts").is_null()
        | ((quote.dt.date() == pl.col("date")) & (quote.dt.time() >= _CLOSE)
           & (pl.col("quote_ts") <= int(now.timestamp() * 1000)))
    )
    if complete.select(pl.struct("symbol", "date").is_duplicated().any()).item():
        raise ValueError("PC 日线有重复记录，请先完成数据校验")
    valid = (pl.col("close").is_finite() & (pl.col("close") > 0)
             & pl.col("volume").is_finite() & (pl.col("volume") >= 0)).fill_null(False)
    if complete.filter(~valid).height:
        raise ValueError("PC 日线含异常价格或成交量，请先完成数据校验")
    results = summarize_bars(complete.filter(pl.col("volume") > 0), "qfq")
    if generation != repo.get_enriched_generation_snapshot("stock").through(end):
        raise ValueError("PC 日线正在更新，请稍后重新同步")
    return results


def summarize_bars(complete, price_basis: Literal["qfq", "raw"]) -> dict[str, DailySummary]:
    import polars as pl

    from app.indicators.pipeline import compute_indicators

    results = {}
    if not complete.is_empty():
        calculated = compute_indicators(complete, needed=set(_MIN_BARS))
        latest = calculated.group_by("symbol").agg(
            pl.len().alias("bars"), pl.col("date").last().alias("as_of"),
            pl.col("close").last(), *(pl.col(key).last() for key in _MIN_BARS),
        )
        for row in latest.filter(pl.col("bars") >= 5).iter_rows(named=True):
            for key, minimum in _MIN_BARS.items():
                value = row[key]
                if row["bars"] < minimum or value is None or not math.isfinite(value):
                    row[key] = None
            results[row["symbol"]] = DailySummary(**row, price_basis=price_basis)
    return results


def store_summaries(batch: Publish, now: datetime) -> dict:
    stamp = utc(batch.generated_at)
    if batch.generated_at > now + timedelta(minutes=5) or any(
        row.as_of > min(_closed_cutoff(batch.generated_at), _closed_cutoff(now)) or not _is_session(row.as_of)
        for row in batch.rows
    ):
        raise HTTPException(422, "仅接收已收盘交易日的技术指标")
    # For the same day, desktop-adjusted bars take precedence over raw public bars.
    stored_basis = "JSON_UNQUOTE(tsp_mobile_daily_indicator.payload->'$.price_basis')"
    incoming_basis = "JSON_UNQUOTE(JSON_EXTRACT(incoming.payload,'$.price_basis'))"
    replace = (
        f"({incoming_basis}='qfq' AND {stored_basis}='raw') OR "
        f"({incoming_basis}={stored_basis} AND incoming.generated_at>tsp_mobile_daily_indicator.generated_at)"
    )
    with transaction() as cur:
        cur.executemany(
            "INSERT INTO tsp_mobile_daily_indicator (portfolio_id,symbol,as_of,generated_at,payload) "
            "VALUES(1,%s,%s,%s,%s) AS incoming ON DUPLICATE KEY UPDATE "
            f"generated_at=IF({replace},incoming.generated_at,tsp_mobile_daily_indicator.generated_at), "
            f"payload=IF({incoming_basis}='qfq' AND {stored_basis}='raw' OR "
            f"{incoming_basis}={stored_basis} AND incoming.generated_at=tsp_mobile_daily_indicator.generated_at,"
            "incoming.payload,tsp_mobile_daily_indicator.payload)",
            [(row.symbol, row.as_of, stamp, encode(row.model_dump(mode="json"))) for row in batch.rows],
        )
    return {"received": len(batch.rows)}


def read_summary(symbol: str, end: date) -> dict | None:
    with transaction() as cur:
        cur.execute(
            "SELECT payload FROM tsp_mobile_daily_indicator WHERE portfolio_id=1 AND symbol=%s AND as_of<=%s "
            "ORDER BY as_of DESC LIMIT 1",
            (symbol, end),
        )
        row = cur.fetchone()
    return json.loads(row["payload"]) if row else None


def publish_from_desktop(repo, client, now: datetime) -> dict:
    from .client import ROOT

    holdings = client.call("/api/lots")["lots"]
    strategies = client.call(ROOT + "/selections")["strategies"]
    symbols = sorted({lot["symbol"] for lot in holdings} | {
        pick["symbol"] for item in strategies for pick in (item["latest"] or {}).get("picks", [])
    })
    if not symbols:
        raise ValueError("云端暂无持仓或已发布的选股候选")
    summaries = summarize_daily(repo, symbols, now)
    if not summaries:
        raise ValueError("这些股票尚无足够的已收盘日线，无法同步指标")
    rows = [summaries[symbol] for symbol in symbols if symbol in summaries]
    batch = Publish(generated_at=now, rows=rows)
    saved = client.call(ROOT + "/ai/indicators", "POST", batch.model_dump(mode="json"))
    return {**saved, "as_of": max(row.as_of for row in rows), "skipped": sorted(set(symbols) - summaries.keys())}
