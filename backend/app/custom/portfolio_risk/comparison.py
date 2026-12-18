"""Paired, daily exit experiments. No orders, broker state or provider access."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import date, datetime, time
from itertools import accumulate
from statistics import mean, median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.market_time import CN_TZ
from app.price_limits import price_limit_pct

from .engine import advance_atr, trail

Policy = Literal["ma", "stop", "stop_ma", "atr", "confirmed"]
POLICIES = ("ma", "stop", "stop_ma", "atr", "confirmed")
CAPITAL = 100_000
WARM = 40
HOLD = 20
CYCLE = HOLD + 1
COMMISSION, STAMP, SLIP = 0.0002, 0.0005, 0.0005


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Score(Strict):
    rule: Policy
    drawdown: float = Field(ge=0, le=1)
    worst: float = Field(ge=0, le=1)
    gain: float = Field(ge=-1)
    giveback: float | None = Field(ge=0)
    tail: float | None = Field(ge=0)
    lost: int = Field(ge=0)
    early: int = Field(ge=0)
    recovered: int = Field(ge=0)
    follow: int = Field(ge=0)
    delayed: int = Field(ge=0)
    days: float = Field(ge=1)
    better: int = Field(ge=0, le=CYCLE)


class Sample(Strict):
    group: Literal["top", "early", "recent", "spread", "single"]
    start: date
    end: date
    trades: int = Field(gt=0)
    winners: int = Field(ge=0)
    blocked: int = Field(ge=0)
    unfunded: int = Field(ge=0)
    skipped: int = Field(ge=0)
    accounts: int = Field(gt=0, le=CYCLE)
    scores: list[Score] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def check(self):
        if (
            self.start >= self.end
            or self.winners > self.trades
            or tuple(s.rule for s in self.scores) != POLICIES
        ):
            raise ValueError("分组或样本不正确")
        for s in self.scores:
            if (
                s.lost > self.winners
                or not s.recovered <= s.follow <= s.early <= self.trades
                or s.delayed > self.trades
                or s.better > self.accounts
                or s.worst < s.drawdown
                or (s.giveback is None) != (not self.winners)
                or (s.tail is None) != (not self.winners)
            ):
                raise ValueError("统计口径不匹配")
        return self


class Comparison(Strict):
    version: Literal["paired-close-v1"]
    start: date
    end: date
    bars: int = Field(ge=140, le=260)
    adjusted: bool
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    groups: list[Sample] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def check(self):
        if [g.group for g in self.groups] != ["top", "early", "recent", "spread", "single"] or any(
            not self.start < g.start < g.end <= self.end for g in self.groups
        ):
            raise ValueError("实验日期或分组错误")
        return self


@dataclass(frozen=True, slots=True)
class Candle:
    # Indicators and P&L in enriched prices, execution checks in actual exchange prices.
    open: float
    close: float
    raw_open: float
    ma: float
    atr: float
    buyable: bool
    sellable: bool


@dataclass(frozen=True, slots=True)
class Outcome:
    sold: int
    signal: int
    proceeds: float
    peak: float
    rebound: bool | None


def feasible(symbol, day, raw, prev):
    if not prev or prev <= 0:
        return False, False
    px = int(raw * 100 + 0.5)
    last = int(prev * 100 + 0.5)
    limit = round(price_limit_pct(symbol, day) * 100)
    # At the opening auction, assume no fill on the adverse limit.
    upper = (last * (100 + limit) + 50) // 100
    lower = (last * (100 - limit) + 50) // 100
    if price_limit_pct(symbol, day, is_risk_warning=True) < limit / 100:
        # Historical ST membership is unavailable. Also block an exact legacy ST limit.
        if px == (last * 105 + 50) // 100:
            upper = px
        if px == (last * 95 + 50) // 100:
            lower = px
    return px < upper, px > lower


def tapes(frame, relevant, dates):
    import polars as pl

    out = {}
    idx = {d: i for i, d in enumerate(dates)}
    cols = [
        "symbol",
        "date",
        "open",
        "high",
        "low",
        "close",
        "raw_open",
        "raw_close",
        "volume",
        "amount",
    ]
    data = (
        frame.filter(pl.col("symbol").is_in(sorted(relevant))).select(cols).sort(["symbol", "date"])
    )
    for (symbol,), part in data.partition_by("symbol", as_dict=True).items():
        path = [None] * len(dates)
        prev = last = atr = None
        closes = []
        for _, day, op, high, low, close, raw, last_close, vol, amt in part.iter_rows():
            if not vol or vol <= 0 or not amt or amt <= 0:
                continue
            if (
                not all(
                    v and math.isfinite(v) and v > 0
                    for v in (op, high, low, close, raw, last_close)
                )
                or not low - 0.011 <= close <= high + 0.011
            ):
                raise ValueError("存在异常日线")
            buy, sell = feasible(symbol, day, raw, last)
            atr = advance_atr(atr, prev, high, low)
            closes.append(close)
            path[idx[day]] = Candle(op, close, raw, mean(closes[-20:]), atr, buy, sell)
            prev, last = close, last_close
        out[symbol] = path
    return out


def should_exit(rule, price, cost, ma, line):
    weak = price < round(ma, 4)
    protected = line > cost and price < round(line, 4)
    if rule == "ma":
        return weak
    if price <= round(cost * 0.92, 4):
        return True
    return (
        (rule == "stop_ma" and weak)
        or (rule == "atr" and protected)
        or (rule == "confirmed" and protected and weak)
    )


def exits(path, entry, rule, cost):
    """Signals only use settled bars. A queued sell stays queued across halts/down limits."""
    peak = line = 0.0
    signal = None
    for day in range(entry, len(path)):
        bar = path[day]
        if signal is not None and bar and bar.sellable:
            cash = bar.open * (1 - SLIP) * (1 - COMMISSION - STAMP)
            follow = path[day : day + 5]
            rebound = None
            if len(follow) == 5 and all(follow) and peak > cost:
                rebound = any(b.close >= peak for b in follow)
            return Outcome(day, signal, cash, peak, rebound)
        if signal is None and (
            day - entry + 1 >= HOLD or (bar and should_exit(rule, bar.close, cost, bar.ma, line))
        ):
            signal = day
        if bar:
            peak = max(peak, bar.close)
            line = trail(line, peak, bar.atr)
    # Do not silently liquidate a halted name, or remove a loss from just one policy.
    raise ValueError("存在到期仍无法成交的持仓，需补齐后续行情")


def drawdown(curve):
    return max(1 - value / high for value, high in zip(curve, accumulate(curve, max), strict=True))


def summary(group, dates, first, last, choices, paths):
    """21 phase-shifted accounts per policy. Only paired buys, never recycle proceeds early."""
    paired = []
    accounts = []
    blocked = unfunded = skipped = 0
    for phase in range(CYCLE):
        # Simultaneous comparison portfolios use the same share count, funded by all five.
        curves = {key: [CAPITAL] * len(dates) for key in POLICIES}
        busy = -1
        count = 0
        for t in range(first + phase, last + 1, CYCLE):
            entry = t + 1
            if entry <= busy:
                skipped += 1
                continue
            budget = min(c[entry - 1] for c in curves.values()) / (1 if group == "single" else 5)
            for symbol in choices.get(t, ()):
                path = paths[symbol]
                bar = path[entry]
                if not bar or not bar.buyable:
                    blocked += 1
                    continue
                raw_spend = bar.raw_open * (1 + SLIP) * (1 + COMMISSION)
                qty = 100 * int(budget / (100 * raw_spend))
                if qty < (200 if symbol.startswith(("688", "689")) else 100):
                    unfunded += 1
                    continue
                amount = raw_spend * qty
                cost = bar.open * (1 + SLIP)
                paid = cost * (1 + COMMISSION)
                outcomes = {k: exits(path, entry, k, cost) for k in POLICIES}
                shared = min(o.peak for o in outcomes.values()) >= paid * 1.05
                paired.append((entry, paid, shared, outcomes))
                count += 1
                for k, o in outcomes.items():
                    busy = max(busy, o.sold)
                    mark = bar.open
                    curve = curves[k]
                    for d in range(entry, len(dates)):
                        if d >= o.sold:
                            mark = o.proceeds
                        elif path[d]:
                            mark = path[d].close
                        curve[d] += amount * (mark / paid - 1)
        if count:
            accounts.append({k: (drawdown(c), c[-1] / CAPITAL - 1) for k, c in curves.items()})
    if not paired:
        raise ValueError("可成交样本不足")
    scores = []
    for k in POLICIES:
        dd = [account[k][0] for account in accounts]
        backs = []
        lost = early = recovered = follow = delayed = 0
        days = []
        for entry, paid, shared, outcomes in paired:
            o = outcomes[k]
            days.append(o.sold - entry)
            delayed += int(o.sold > o.signal + 1)
            if shared:
                # Same denominator as the UI: percentage points on cost. Cap at actual float.
                backs.append(max(0, (o.peak - max(paid, o.proceeds)) / paid))
                lost += int(o.proceeds <= paid)
            if o.signal - entry + 1 < HOLD:
                early += 1
                if o.rebound is not None:
                    follow += 1
                    recovered += int(o.rebound)
        scores.append(
            Score(
                rule=k,
                drawdown=round(median(dd), 6),
                worst=round(max(dd), 6),
                gain=round(median(a[k][1] for a in accounts), 6),
                giveback=round(mean(backs), 6) if backs else None,
                tail=round(sorted(backs)[math.ceil(len(backs) * 0.9) - 1], 6) if backs else None,
                lost=lost,
                early=early,
                follow=follow,
                recovered=recovered,
                delayed=delayed,
                days=round(mean(days), 2),
                better=sum(a[k][0] < a["ma"][0] - 1e-10 for a in accounts),
            )
        )
    return Sample(
        group=group,
        start=dates[first + 1],
        end=dates[last + 1],
        trades=len(paired),
        winners=sum(s for _, _, s, _ in paired),
        accounts=len(accounts),
        scores=scores,
        blocked=blocked,
        unfunded=unfunded,
        skipped=skipped,
    )


def run(frame, now, digest):
    import polars as pl

    from .research import rank_history

    dates, _, _, _, ranked = rank_history(frame.select("symbol", "date", "close", "amount"), now)
    if len(dates) < 140:
        raise ValueError("日线不足 140 个交易日")
    first = WARM - 1
    last = len(dates) - HOLD - 6
    top = {}
    spread = {}
    symbols = set()
    for day, s in ranked.group_by("day", maintain_order=True).agg("symbol").iter_rows():
        if first <= day <= last:
            top[day] = s[:5]
            spread[day] = s if len(s) <= 5 else [s[len(s) * q // 10] for q in (1, 3, 5, 7, 9)]
            symbols.update(top[day])
            symbols.update(spread[day])
    paths = tapes(frame, symbols, dates)
    split = (first + last + 1) // 2
    # Truncate the first period completely before the second period's first buy.
    earlier = {s: path[: split + 1] for s, path in paths.items()}
    groups = [
        summary("top", dates, first, last, top, paths),
        summary("early", dates[: split + 1], first, split - HOLD - 5, top, earlier),
        summary("recent", dates, split, last, top, paths),
        summary("spread", dates, first, last, spread, paths),
        summary(
            "single", dates, first, last, {day: batch[:1] for day, batch in top.items()}, paths
        ),
    ]
    return Comparison(
        version="paired-close-v1",
        start=dates[0],
        end=dates[-1],
        adjusted=frame.select(((pl.col("raw_close") - pl.col("close")).abs() > 0.005).any()).item(),
        digest=digest,
        bars=len(dates),
        groups=groups,
    )


def read_history(root, as_of, now):
    import polars as pl

    from app.parquet import scan_daily_parquet, scan_enriched_parquet

    files = sorted(
        p
        for p in (root / "kline_daily_enriched").glob("date=????-??-??/part.parquet")
        if p.parent.name[5:] <= as_of.isoformat()
    )[-260:]
    if len(files) < 140 or files[-1].parent.name[5:] != as_of.isoformat():
        raise ValueError("本地日线或研究日期不完整")
    raw = [root / "kline_daily" / p.parent.name / p.name for p in files]

    def fingerprint():
        return [(f.stat().st_mtime_ns, f.stat().st_size) for f in files + raw]

    initial = fingerprint()
    panel = scan_enriched_parquet(files, hive_partitioning=False).select(
        "symbol",
        "date",
        "open",
        "high",
        "low",
        "close",
        "raw_close",
        "volume",
        "amount",
        "quote_ts",
    )
    prices = scan_daily_parquet(raw, hive_partitioning=False).select(
        "symbol", "date", pl.col("open").alias("raw_open"), pl.col("close").alias("reference")
    )
    frame = panel.join(prices, on=["symbol", "date"], how="left", validate="1:1").collect()
    if (
        frame["date"].n_unique() != len(files)
        or frame["date"].max() != as_of
        or frame["raw_open"].null_count()
        or frame["raw_close"].null_count()
        or frame.select(((pl.col("reference") - pl.col("raw_close")).abs() > 0.005).any()).item()
    ):
        raise ValueError("原始日线与指标分区不匹配")
    cutoff = int(datetime.combine(now.date(), time(15), CN_TZ).timestamp() * 1000)
    if frame.filter((pl.col("date") == now.date()) & (pl.col("quote_ts") < cutoff)).height:
        raise ValueError("最新分区包含盘中快照")
    frame = frame.drop("reference", "quote_ts").sort(["date", "symbol"])
    digest = hashlib.sha256(frame.hash_rows(seed=42).to_numpy().tobytes()).hexdigest()
    if initial != fingerprint():
        raise ValueError("行情正在更新")
    return frame, digest, fingerprint, initial


def compute(root, as_of, now):
    frame, digest, fingerprint, initial = read_history(root, as_of, now)
    result = run(frame, now, digest)
    if initial != fingerprint():
        raise ValueError("行情正在更新")
    return result
