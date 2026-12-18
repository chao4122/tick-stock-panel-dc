"""Entry gates for the V2 swing portfolio. Never change a holding's exit path."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from statistics import median
from typing import Literal

from pydantic import Field, model_validator

from .comparison import CYCLE, HOLD, WARM, Strict, read_history, tapes
from .selection import (
    GROUPS,
    OutcomeStats,
    account,
    account_metrics,
    features,
    industries,
    portfolios,
)

INDEX = "000300.SH"
MODES = ("A", "B", "C", "D")


class GateScore(OutcomeStats):
    rule: Literal["A", "B", "C", "D"]
    allowed: int = Field(ge=0)
    active: int = Field(ge=0)
    active_gain: float | None = Field(ge=-1)
    active_dd: float | None = Field(ge=0, le=1)


class MarketWindow(Strict):
    group: Literal["main", "early", "late", "ma", "single"]
    first: date
    last: date
    accounts: int = Field(ge=1, le=CYCLE)
    rounds: int = Field(ge=1, le=260)
    rows: list[GateScore] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def valid(self):
        if self.first > self.last or tuple(row.rule for row in self.rows) != MODES:
            raise ValueError("市场实验组无效")
        if any(
            row.better > min(row.up, row.safer)
            or max(row.up, row.safer, row.active) > self.accounts
            or row.worst < row.drawdown
            or row.allowed > self.rounds
            or row.pending > row.trades
            or (row.active_gain is None) != (row.active == 0)
            or (row.active_dd is None) != (row.active == 0)
            or row.active > row.trades
            for row in self.rows
        ):
            raise ValueError("大盘实验统计不匹配")
        a, b, c, d = self.rows
        if max(b.allowed, c.allowed) > a.allowed or d.allowed > min(b.allowed, c.allowed):
            raise ValueError("开仓日期不匹配")
        return self


class MarketStudy(Strict):
    version: Literal["swing-market-v1"]
    end: date
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    industry_digest: str = Field(pattern="^[0-9a-f]{64}$")
    index_digest: str = Field(pattern="^[0-9a-f]{64}$")
    index_close: float = Field(gt=0)
    index_ma: float = Field(gt=0)
    width: float = Field(ge=0, le=1)
    stocks: int = Field(gt=0)
    groups: list[MarketWindow] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def valid(self):
        if tuple(g.group for g in self.groups) != GROUPS or any(
            g.last >= self.end for g in self.groups
        ):
            raise ValueError("大盘回测分段无效")
        return self


@dataclass(frozen=True)
class Signal:
    picks: tuple[str, ...]
    close: float
    ma: float
    width: float
    stocks: int
    leaders: frozenset[str]


def read_index(root, dates):
    import polars as pl

    from app.parquet import scan_daily_parquet

    files = [root / "kline_index_daily" / ("date=" + d.isoformat()) / "part.parquet" for d in dates]

    def fingerprint():
        return [(p.stat().st_size, p.stat().st_mtime_ns) for p in files]

    before = fingerprint()
    data = (
        scan_daily_parquet(files, hive_partitioning=False)
        .filter(pl.col("symbol") == INDEX)
        .select("date", "close")
        .sort("date")
        .collect()
    )
    if before != fingerprint():
        raise ValueError("指数正在更新")
    return data, before, fingerprint


def breadth(frame, dates, industry, published):
    """All stocks with 20 consecutive valid daily bars. No liquidity or momentum prefilter."""
    from bisect import bisect_left

    import polars as pl

    c = pl.col("close")
    i = pl.col("day")
    schedule = pl.DataFrame(
        {
            "date": dates,
            "day": list(range(len(dates))),
            "release": [
                published[k - 1] if (k := bisect_left(published, d)) else None for d in dates
            ],
        }
    )
    panel = (
        frame.select("symbol", "date", "close", "volume", "amount")
        .filter(c.is_finite() & (c > 0) & (pl.col("amount") > 0) & (pl.col("volume") > 0))
        .join(schedule, on="date", how="inner")
        .sort(["symbol", "day"])
        .with_columns(
            (c > c.rolling_mean(20).over("symbol")).alias("above"),
            (i - i.shift(19).over("symbol") == 19).alias("complete"),
        )
        .filter(pl.col("complete") & (i >= WARM - 1))
    )
    widths = {
        t: (width, n)
        for t, width, n in panel.group_by("day").agg(pl.col("above").mean(), pl.len()).iter_rows()
    }
    if len(widths) != len(dates) - WARM + 1:
        raise ValueError("市场宽度缺少完整交易日")
    sectors = (
        panel.join(industry, on=["release", "symbol"], how="inner", validate="m:1")
        .group_by("day", "sector_code")
        .agg(pl.col("above").mean(), pl.len().alias("n"))
        .filter(pl.col("n") >= 10)
    )
    return widths, {(t, s): pct for t, s, pct, _ in sectors.iter_rows()}


def signals(frame, industry, index, now):
    import polars as pl

    dates, ranked, published = features(frame, industry, now)
    if len(dates) < 140:
        raise ValueError("本地数据不足 140 个交易日")
    index = index.sort("date")
    if (
        index["date"].to_list() != dates
        or index["close"].null_count()
        or not index["close"].is_finite().all()
        or index["close"].min() <= 0
    ):
        raise ValueError("沪深300指数日线缺失、重复或无效")
    index = index.with_columns(pl.col("close").rolling_mean(20).alias("ma"))
    use = ranked.filter(pl.col("day").is_between(WARM - 1, len(dates) - HOLD - 6))
    if (use["known"].mean() or 0) < 0.70:
        raise ValueError("可比较的行业数据不足七成")
    widths, sector = breadth(frame, dates, industry, published)
    _, picks = next(portfolios(ranked, ("v2",)))
    top = picks.group_by("day", maintain_order=True).agg(
        pl.col("symbol").head(5), pl.col("sector_code").head(5)
    )
    selected = {t: tuple(zip(stocks, codes, strict=True)) for t, stocks, codes in top.iter_rows()}
    result = {}
    for t in range(WARM - 1, len(dates)):
        candidates = selected.get(t, ())
        pct, n = widths[t]
        leaders = frozenset(s for s, code in candidates if sector.get((t, code), -1) > pct)
        result[t] = Signal(
            tuple(s for s, _ in candidates), index["close"][t], index["ma"][t], pct, n, leaders
        )
    return dates, result


def gate(signal, mode, slots, threshold):
    # Slice BEFORE filtering. Never promote the runner-up in a single-stock account.
    picks = signal.picks[:slots]
    if mode in ("B", "D") and signal.close <= signal.ma:
        return ()
    if mode in ("C", "D") and signal.width < threshold:
        return ()
    if mode == "D":
        return tuple(s for s in picks if s in signal.leaders)
    return picks


def evaluate_window(group, dates, calendar, paths, first, last, limit, threshold=0.50):
    policy = "stop_ma" if group == "ma" else "atr"
    slots = 1 if group == "single" else 5
    count = min(CYCLE, last - first + 1)
    rows = []
    for key in MODES:
        choices = {t: gate(calendar[t], key, slots, threshold) for t in range(first, last + 1)}
        results = [
            account(choices, paths, first + i, last, limit, policy, slots) for i in range(count)
        ]
        if key == "A":
            base = results
        traded = [row for row in results if row[2]]
        rows.append(
            GateScore(
                rule=key,
                active_gain=round(median(row[0] for row in traded), 6) if traded else None,
                active_dd=round(median(row[1] for row in traded), 6) if traded else None,
                allowed=sum(bool(v) for v in choices.values()),
                active=sum(o[2] > 0 for o in results),
                **account_metrics(results, base),
            )
        )
    return MarketWindow(
        group=group,
        first=dates[first + 1],
        last=dates[last + 1],
        accounts=count,
        rounds=last - first + 1,
        rows=rows,
    )


def prepare(frame, industry, index, now):
    dates, calendar = signals(frame, industry, index, now)
    first, last = WARM - 1, len(dates) - HOLD - 6
    stocks = {s for t in range(first, last + 1) for s in calendar[t].picks}
    if not stocks:
        raise ValueError("组合版没有可用候选")
    return dates, calendar, tapes(frame, stocks, dates)


def windows(dates, calendar, paths, threshold=0.50):
    first, last = WARM - 1, len(dates) - HOLD - 6
    split = (first + last + 1) // 2
    return [
        evaluate_window(
            g,
            dates,
            calendar,
            paths,
            split if g == "late" else first,
            split - HOLD - 5 if g == "early" else last,
            split + 1 if g == "early" else len(dates),
            threshold,
        )
        for g in GROUPS
    ]


def market_study(root, end, now):
    frame, digest, fingerprint, initial = read_history(root, end, now)
    industry = industries(root, end)
    dates = sorted(frame["date"].unique().to_list())
    index, before, check = read_index(root, dates)
    dates, calendar, paths = prepare(frame, industry, index, now)
    groups = windows(dates, calendar, paths)
    if initial != fingerprint() or check() != before or not industries(root, end).equals(industry):
        raise ValueError("行情或行业表正在更新，请重试")
    latest = calendar[len(dates) - 1]
    return MarketStudy(
        version="swing-market-v1",
        end=end,
        digest=digest,
        industry_digest=hashlib.sha256(
            industry.hash_rows(seed=42).to_numpy().tobytes()
        ).hexdigest(),
        index_digest=hashlib.sha256(index.hash_rows(seed=42).to_numpy().tobytes()).hexdigest(),
        index_close=latest.close,
        index_ma=latest.ma,
        width=latest.width,
        stocks=latest.stocks,
        groups=groups,
    )
