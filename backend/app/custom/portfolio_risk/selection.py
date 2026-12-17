"""Point-in-time screening study using the same daily fills as the exit comparison."""

from __future__ import annotations

import hashlib
from bisect import bisect_left
from datetime import date
from statistics import mean, median
from typing import Literal

from pydantic import Field, model_validator

from .comparison import (
    CAPITAL,
    COMMISSION,
    CYCLE,
    HOLD,
    SLIP,
    WARM,
    Strict,
    drawdown,
    exits,
    read_history,
    tapes,
)

RULES = ("v1", "covered", "sector", "trend", "cool", "both", "matched", "v2")
GROUPS = ("main", "early", "late", "ma", "single")
TABLE = "ext_capco_swing"


class OutcomeStats(Strict):
    gain: float = Field(ge=-1)
    drawdown: float = Field(ge=0, le=1)
    worst: float = Field(ge=0, le=1)
    trades: int = Field(ge=0)
    invested: float = Field(ge=0, le=1)
    better: int = Field(ge=0, le=CYCLE)
    up: int = Field(ge=0, le=CYCLE)
    safer: int = Field(ge=0, le=CYCLE)
    pending: int = Field(ge=0)


class Metric(OutcomeStats):
    rule: Literal["v1", "covered", "sector", "trend", "cool", "both", "matched", "v2"]


class Batch(Strict):
    group: Literal["main", "early", "late", "ma", "single"]
    first: date
    last: date
    accounts: int = Field(gt=0, le=CYCLE)
    rows: list[Metric] = Field(min_length=8, max_length=8)

    @model_validator(mode="after")
    def check(self):
        if self.first > self.last or tuple(row.rule for row in self.rows) != RULES:
            raise ValueError("对照范围无效")
        if any(
            row.better > min(row.up, row.safer)
            or max(row.up, row.safer) > self.accounts
            or row.drawdown > row.worst
            or row.pending > row.trades
            for row in self.rows
        ):
            raise ValueError("组内统计无效")
        return self


class Pick(Strict):
    symbol: str = Field(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")
    sector: str = Field(pattern=r"^[A-S][0-9]{2}$")
    excess: float = Field(gt=0)
    efficiency: float = Field(ge=0.30, le=1.000001)
    premium: float = Field(gt=0, le=0.100001)


class Selection(Strict):
    version: Literal["swing-selection-v2"]
    end: date
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    industry_digest: str = Field(pattern="^[0-9a-f]{64}$")
    sources: list[date] = Field(min_length=1, max_length=12)
    coverage: float = Field(ge=0, le=1)
    eligible: int = Field(ge=0)
    picks: list[Pick] = Field(max_length=5)
    groups: list[Batch] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def check(self):
        if tuple(g.group for g in self.groups) != GROUPS or any(
            g.last >= self.end for g in self.groups
        ):
            raise ValueError("无效的选股对照")
        if (
            self.sources != sorted(set(self.sources))
            or self.sources[-1] >= self.end
            or len({p.symbol for p in self.picks}) != min(5, self.eligible)
            or len(self.picks) != min(5, self.eligible)
        ):
            raise ValueError("无效的行业数据或候选")
        return self


def industries(root, end):
    import polars as pl

    partitions = sorted(
        (root / "ext_data" / TABLE / "timeseries").glob("date=????-??-??/part.parquet")
    )
    sources = []
    for p in partitions:
        stamp = date.fromisoformat(p.parent.name[5:])
        if stamp >= end:
            continue
        df = pl.read_parquet(p, hive_partitioning=False).select("symbol", "sector_code")
        if (
            df.is_empty()
            or df["symbol"].n_unique() != df.height
            or df["symbol"].null_count()
            or df["sector_code"].null_count()
            or not df["sector_code"].str.contains("^[A-S][0-9]{2}$").all()
        ):
            raise ValueError("行业成分快照无效")
        sources.append(df.with_columns(pl.lit(stamp).alias("release")))
    if not sources:
        raise ValueError("缺少有公告日期的中上协历史行业表")
    return pl.concat(sources).sort(["release", "symbol"])


def features(frame, industry, now):
    """Attach the newest full snapshot published strictly before each signal date."""
    import polars as pl

    from .research import rank_history

    dates, _, base, pool, ranked = rank_history(
        frame.select("symbol", "date", "close", "amount"), now
    )
    releases = sorted(industry["release"].unique().to_list())
    lookup = [bisect_left(releases, d) - 1 for d in dates]
    pub = [releases[i] if i >= 0 else None for i in lookup]
    if pub[WARM - 1] is None or any(
        (d - r).days > 250 for d, r in zip(dates[WARM - 1 :], pub[WARM - 1 :], strict=True)
    ):
        raise ValueError("信号日之前没有可用行业快照，或快照超过 250 天")
    calendar = pl.DataFrame({"date": dates, "release": pub})
    # Match a complete cross-section, never carry removed names through later snapshots.
    annotated = (
        pool.select("date", "symbol", "day", "momentum")
        .join(calendar, on="date", how="left")
        .join(industry, on=["release", "symbol"], how="left", validate="m:1")
        .with_columns(
            pl.col("momentum").median().over("day").alias("market"),
            pl.col("momentum").median().over(["day", "sector_code"]).alias("peer"),
            pl.len().over(["day", "sector_code"]).alias("members"),
        )
    )
    c = pl.col("close")
    diff = c.diff().over("symbol")
    path = base.with_columns(diff.alias("step")).select(
        "symbol",
        "day",
        (c - c.shift(20).over("symbol")).alias("rise"),
        pl.col("step").abs().rolling_sum(20).over("symbol").alias("distance"),
        (pl.col("step") > 0).cast(pl.Int32).rolling_sum(20).over("symbol").alias("up"),
        (c / c.shift(5).over("symbol") - 1).alias("recent"),
    )
    ranked = (
        ranked.join(
            annotated.select("day", "symbol", "sector_code", "members", "peer", "market"),
            on=["symbol", "day"],
            how="left",
            validate="1:1",
        )
        .join(path, on=["symbol", "day"], how="left", validate="1:1")
        .with_columns(
            (pl.col("rise") / pl.col("distance")).alias("efficiency"),
            (c / pl.col("ma20") - 1).alias("premium"),
            (pl.col("momentum") - pl.col("peer")).alias("excess"),
            (pl.col("sector_code").is_not_null() & (pl.col("members") >= 10)).alias("known"),
        )
    )
    return dates, ranked, sorted({p for p in pub[WARM - 1 :] if p})


def portfolios(df, rules=RULES):
    import polars as pl

    known = pl.col("known")
    sector = known & (pl.col("peer") > pl.col("market")) & (pl.col("excess") > 0)
    trend = (pl.col("efficiency") >= 0.30) & (pl.col("up") >= 11)
    cool = (pl.col("premium") <= 0.10 + 1e-12) & (pl.col("recent") <= 0.12 + 1e-12)
    masks = [
        pl.lit(True),
        known,
        sector,
        trend,
        cool,
        trend & cool,
        known & trend & cool,
        sector & trend & cool,
    ]
    for key, mask in zip(RULES, masks, strict=True):
        if key not in rules:
            continue
        score = "excess" if key in ("sector", "v2") else "momentum"
        yield key, df.filter(mask).sort(["day", score, "symbol"], descending=[False, True, False])


def account(choices, paths, start, last, limit, policy, slots):
    """Each account has its own cash. A different selector cannot change the baseline."""
    cash = CAPITAL
    equity = [cash] * limit
    busy = -1
    n = pending = 0
    exposure = 0.0
    for t in range(start, last + 1, CYCLE):
        entry = t + 1
        if entry <= busy:
            continue
        budget = cash / slots
        for symbol in choices.get(t, ())[:slots]:
            path = paths[symbol][:limit]
            bar = path[entry]
            if not bar or not bar.buyable:
                continue
            raw = bar.raw_open * (1 + SLIP) * (1 + COMMISSION)
            qty = 100 * int(budget / (100 * raw))
            if qty < (200 if symbol.startswith(("688", "689")) else 100):
                continue
            amount = raw * qty
            paid = bar.open * (1 + SLIP) * (1 + COMMISSION)
            n += 1
            try:
                sale = exits(path, entry, policy, bar.open * (1 + SLIP))
            except ValueError:
                # No tradable auction left in this sample. Keep the last observable close.
                sale = None
                pending += 1
            sold = sale.sold if sale else limit
            mark = bar.open
            for d in range(entry, sold):
                if path[d]:
                    mark = path[d].close
                equity[d] += amount * (mark / paid - 1)
            exposure += (sold - entry) * amount / (budget * slots)
            if sale:
                pnl = amount * (sale.proceeds / paid - 1)
                cash += pnl
                for d in range(sold, limit):
                    equity[d] += pnl
            busy = max(busy, sold)
    return (equity[-1] / CAPITAL - 1, drawdown(equity), n, exposure / (limit - start - 1), pending)


def account_metrics(outcomes, base):
    """Compare aligned start dates before rounding either account."""
    gains, dd, trades, exposure, pending = zip(*outcomes, strict=True)
    return dict(
        gain=round(median(gains), 6),
        drawdown=round(median(dd), 6),
        worst=round(max(dd), 6),
        trades=sum(trades),
        invested=round(mean(exposure), 6),
        pending=sum(pending),
        up=sum(x[0] > ref[0] for x, ref in zip(outcomes, base, strict=True)),
        safer=sum(x[1] < ref[1] for x, ref in zip(outcomes, base, strict=True)),
        better=sum(x[0] > ref[0] and x[1] < ref[1] for x, ref in zip(outcomes, base, strict=True)),
    )


def batch(group, dates, choices, paths, first, last, limit):
    policy = "stop_ma" if group == "ma" else "atr"
    slots = 1 if group == "single" else 5
    rows = []
    count = min(CYCLE, last - first + 1)
    for rule in RULES:
        outcomes = [
            account(choices[rule], paths, first + i, last, limit, policy, slots)
            for i in range(count)
        ]
        if rule == "v1":
            base = outcomes
        rows.append(Metric(rule=rule, **account_metrics(outcomes, base)))
    return Batch(
        group=group, first=dates[first + 1], last=dates[last + 1], accounts=count, rows=rows
    )


def experiment(frame, industry, now, digest):
    import polars as pl

    if frame["date"].n_unique() < 140:
        raise ValueError("本地日线不足 140 个交易日")
    dates, df, published = features(frame, industry, now)
    first, last = WARM - 1, len(dates) - HOLD - 6
    split = (first + last + 1) // 2
    universe = df.filter(pl.col("day").is_between(first, last))
    coverage = universe["known"].mean()
    if not coverage or coverage < 0.70:
        raise ValueError("可比较的行业数据不足七成")
    symbols = set()
    choices = {}
    for rule, ranked in portfolios(df):
        choices[rule] = {
            d: s
            for d, s in ranked.filter(pl.col("day").is_between(first, last))
            .group_by("day", maintain_order=True)
            .agg(pl.col("symbol").head(5))
            .iter_rows()
        }
        for stocks in choices[rule].values():
            symbols.update(stocks)
        if rule == "v2":
            latest = ranked.filter(pl.col("date") == dates[-1])
    current = [
        Pick(
            symbol=r["symbol"],
            sector=r["sector_code"],
            excess=r["excess"],
            efficiency=r["efficiency"],
            premium=r["premium"],
        )
        for r in latest.head(5).iter_rows(named=True)
    ]
    paths = tapes(frame, symbols, dates)
    groups = []
    for g in GROUPS:
        begin = split if g == "late" else first
        stop = split - HOLD - 5 if g == "early" else last
        bound = split + 1 if g == "early" else len(dates)
        groups.append(batch(g, dates, choices, paths, begin, stop, bound))
    return Selection(
        version="swing-selection-v2",
        end=dates[-1],
        digest=digest,
        industry_digest=hashlib.sha256(
            industry.hash_rows(seed=42).to_numpy().tobytes()
        ).hexdigest(),
        sources=published,
        coverage=round(coverage, 6),
        eligible=latest.height,
        picks=current,
        groups=groups,
    )


def compare_selection(root, as_of, now):
    frame, digest, fingerprint, initial = read_history(root, as_of, now)
    industry = industries(root, as_of)
    result = experiment(frame, industry, now, digest)
    if initial != fingerprint() or not industries(root, as_of).equals(industry):
        raise ValueError("行情或行业表正在更新，请重试")
    return result
