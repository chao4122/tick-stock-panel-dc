"""Small, versioned result file. Neither credentials nor strategy code cross hosts."""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.market_time import CN_TZ
from app.services.trading_day import announced_weekday_closures

from .comparison import Comparison
from .feeds import previous_day
from .market import MarketStudy
from .monitor import read, save
from .selection import Selection


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Candidate(StrictModel):
    symbol: str = Field(pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")
    close: float = Field(gt=0, le=1e6)
    momentum: float = Field(gt=0, le=1e5)
    ma20: float = Field(gt=0, le=1e6)
    amount: float = Field(ge=0, le=1e16)


class Study(StrictModel):
    days: Literal[5, 10, 20]
    rank_ic: float | None = Field(ge=-1, le=1)
    samples: int = Field(ge=0, le=100)
    mean_return: float | None = Field(ge=-1, le=1e5)
    observations: int = Field(ge=0, le=500)


class Baseline(StrictModel):
    run_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    start: date
    end: date
    trades: int = Field(ge=0)
    total_return: float
    max_drawdown: float
    win_rate: float = Field(ge=0, le=1)
    checked: bool


class Report(StrictModel):
    comparison: Comparison | None = None
    selection: Selection | None = None
    market: MarketStudy | None = None
    baseline: Baseline | None = None
    strategy: Literal["swing-ma20-v1"]
    as_of: date
    generated: datetime
    universe: int = Field(ge=1, le=100000)
    eligible: int = Field(ge=0, le=100000)
    candidates: list[Candidate] = Field(max_length=5)
    study: list[Study] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def consistent(self):
        if self.market and (
            self.market.end != self.as_of
            or (
                self.selection
                and (
                    self.market.digest != self.selection.digest
                    or self.market.industry_digest != self.selection.industry_digest
                )
            )
        ):
            raise ValueError("市场实验日期或数据指纹不一致")
        if self.selection and self.selection.end != self.as_of:
            raise ValueError("选股实验日期与快照不符")
        if self.comparison and self.comparison.end != self.as_of:
            raise ValueError("对照实验与选股日不符")
        if self.baseline and (self.baseline.end != self.as_of or self.baseline.start > self.as_of):
            raise ValueError("回测日期与选股日不符")
        if any(c.close <= c.ma20 or c.amount < 100_000_000 for c in self.candidates):
            raise ValueError("候选不满足基准规则")
        if self.generated.tzinfo is None or self.as_of > self.generated.astimezone(CN_TZ).date():
            raise ValueError("研究日期无效")
        if self.eligible > self.universe or len(self.candidates) != min(self.eligible, 5):
            raise ValueError("候选数量与筛选范围不匹配")
        if len({c.symbol for c in self.candidates}) != len(self.candidates):
            raise ValueError("候选重复")
        if [s.days for s in self.study] != [5, 10, 20]:
            raise ValueError("研究周期不完整")
        return self


def report_path(root):
    return root / "user_data" / "portfolio_risk" / "research.json"


def load_report(root, now):
    return present_report(read(report_path(root), None), now)


def present_report(raw, now):
    if not raw:
        return None
    report = Report.model_validate(raw)
    valid_until = report.as_of + timedelta(days=1)
    while valid_until.weekday() >= 5 or valid_until in announced_weekday_closures():
        valid_until += timedelta(days=1)
    return {
        "report": report.model_dump(mode="json"),
        "until": valid_until.isoformat(),
        "expired": now > datetime.combine(valid_until, time(15), CN_TZ),
    }


def store_report(root, report, now):
    if not accept_report(report, now, read(report_path(root), None)):
        return False
    save(report_path(root), report.model_dump(mode="json"))
    return True


def accept_report(report, now, old):
    if report.generated > now + timedelta(minutes=2):
        raise ValueError("不能导入未来生成的结果")
    data = report.model_dump(mode="json")
    if old:
        prior = Report.model_validate(old)
        if prior.model_dump(mode="json") == data:
            return False
        if (
            report.as_of == prior.as_of
            and report.generated > prior.generated
            and report.baseline is None
            and report.comparison is None
            and report.selection is None
            and report.market is None
            and (prior.baseline or prior.comparison or prior.selection or prior.market)
            and report.model_dump(
                exclude={"generated", "baseline", "comparison", "selection", "market"}
            )
            == prior.model_dump(
                exclude={"generated", "baseline", "comparison", "selection", "market"}
            )
        ):
            return False
        if report.as_of < prior.as_of or report.generated <= prior.generated:
            raise ValueError("已保留更新结果，同版本冲突或旧文件无法覆盖")
    return True


def attach_baseline(root, run_id, now, remote=None):
    """Include only reviewed baseline fields in the transferable summary."""
    from app.backtest.evidence import load_evidence

    data = (remote.load() or {}).get("report") if remote else read(report_path(root), None)
    if not data:
        raise ValueError("请先完成本地扫描")
    report = Report.model_validate(data)
    evidence = load_evidence(root, run_id)
    cfg = evidence["config"]
    required = {
        "strategy_id": "custom_swing_ma20_v1",
        "end": report.as_of.isoformat(),
        "entry_fill": "open_t+1",
        "exit_fill": "open_t+1",
        "mode": "position",
        "max_positions": 5,
        "initial_capital": 100000,
        "commission_pct": 0.0002,
        "stamp_tax_pct": 0.0005,
        "slippage_bps": 5,
        "asset_type": "stock",
        "price_basis": "qfq",
    }
    if (
        any(cfg.get(k) != v for k, v in required.items())
        or cfg.get("symbols")
        or evidence["strategy"].get("changed_during_run")
    ):
        raise ValueError("策略、参数或日期与研究摘要不符")
    stats = evidence["result_summary"]
    report.baseline = Baseline(
        run_id=run_id,
        start=cfg["start"],
        end=cfg["end"],
        trades=stats["n_trades"],
        total_return=stats["total_return"],
        max_drawdown=stats["max_drawdown"],
        win_rate=stats["win_rate"],
        checked=all(
            evidence.get(k, {}).get("status") == "passed" for k in ("lookahead", "execution_timing")
        ),
    )
    report.generated = now
    if remote:
        remote.publish(report)
    else:
        store_report(root, report, now)
    return report.baseline


def _finite(v):
    return round(v, 6) if v is not None and math.isfinite(v) else None


def rank_history(frame, now):
    import polars as pl

    if frame.is_empty() or frame["date"].n_unique() < 25:
        raise ValueError("至少需要 25 个交易日的完整前复权日线")
    if frame.select(pl.struct("date", "symbol").is_duplicated().any()).item():
        raise ValueError("检测到重复日线，请先修复")
    dates = sorted(frame["date"].unique().to_list())
    if dates[-1] > now.date() or (dates[-1] == now.date() and now.time() < time(15, 15)):
        raise ValueError("盘中日线不能作为收盘样本")
    if any(previous_day(b) != a for a, b in pairwise(dates)):
        raise ValueError("存在缺失交易日，请先核对交易日历并修复日线")
    d, c, a = [pl.col(k) for k in ("date", "close", "amount")]
    as_of = dates[-1]
    universe = frame.filter(d == as_of).height
    base = (
        frame.filter(c.is_finite() & (c > 0) & a.is_finite() & (a > 0))
        .sort(["symbol", "date"])
        .with_columns(
            d.replace_strict(
                dict(zip(dates, range(len(dates)), strict=True)), return_dtype=pl.Int32
            ).alias("day")
        )
    )
    idx = pl.col("day")
    ma = pl.col("ma20")
    mom = pl.col("momentum")
    med = pl.col("median")
    panel = base.with_columns(
        c.rolling_mean(20).over("symbol").alias("ma20"),
        (c / c.shift(20).over("symbol") - 1).alias("momentum"),
        a.rolling_median(20).over("symbol").alias("median"),
    ).with_columns(
        ma.shift(5).over("symbol").alias("prior_ma"),
        (idx - idx.shift(24).over("symbol") == 24).alias("complete"),
    )
    pool = panel.filter(pl.col("complete") & (med >= 100_000_000))
    ranked = pool.filter((c > ma) & (ma > pl.col("prior_ma")) & (mom > 0)).sort(
        ["day", "momentum", "symbol"], descending=[False, True, False]
    )
    return dates, universe, base, pool, ranked


def analyze(frame, now):
    """Descriptive event study, not an executable P&L. Never rank by a future outcome."""
    import polars as pl

    dates, universe, base, pool, ranked = rank_history(frame, now)
    as_of = dates[-1]
    d, s, c, idx = [pl.col(k) for k in ("date", "symbol", "close", "day")]
    top = ranked.group_by("day", maintain_order=True).head(5)
    candidates = [
        Candidate(
            symbol=r["symbol"],
            close=r["close"],
            ma20=r["ma20"],
            momentum=r["momentum"],
            amount=r["median"],
        )
        for r in top.filter(d == as_of).sort("momentum", descending=True).iter_rows(named=True)
    ]
    study = []
    for horizon in (5, 10, 20):
        # Join on the market trading index, not a stock's next available row after suspension.
        future = base.select(s, (idx - horizon).alias("day"), c.alias("future"))
        sample = pool.join(future, on=["symbol", "day"]).with_columns(
            (pl.col("future") / c - 1).alias("ret")
        )
        ic = (
            sample.group_by("day")
            .agg(pl.len().alias("n"), pl.corr("momentum", "ret", method="spearman").alias("ic"))
            .filter((pl.col("n") >= 3) & pl.col("ic").is_finite())
        )
        selected = sample.join(top.select("symbol", "day"), on=["symbol", "day"], how="semi")
        study.append(
            Study(
                days=horizon,
                rank_ic=_finite(ic["ic"].mean()),
                samples=ic.height,
                mean_return=_finite(selected["ret"].mean()),
                observations=selected.height,
            )
        )
    return Report(
        strategy="swing-ma20-v1",
        as_of=as_of,
        generated=now,
        universe=universe,
        eligible=ranked.filter(d == as_of).height,
        candidates=candidates,
        study=study,
    )


def scan(root, now):
    import polars as pl

    from app.parquet import scan_enriched_parquet

    files = []
    for path in sorted(
        (root / "kline_daily_enriched").glob("date=????-??-??/part.parquet"), reverse=True
    ):
        day = date.fromisoformat(path.parent.name[5:])
        if day < now.date() or (day == now.date() and now.time() >= time(15, 15)):
            files.append(path)
        if len(files) == 90:
            break
    if len(files) < 25:
        raise ValueError("本地不足 25 个交易日，请先在数据页同步日线并完成指标计算")
    fingerprint = [(f.stat().st_size, f.stat().st_mtime_ns) for f in files]
    frame = (
        scan_enriched_parquet(files, hive_partitioning=False)
        .select("symbol", "date", "close", "amount", "quote_ts")
        .collect()
    )
    if fingerprint != [(f.stat().st_size, f.stat().st_mtime_ns) for f in files]:
        raise ValueError("日线正在更新，请稍后重试")
    if frame["date"].n_unique() != len(files):
        raise ValueError("日线分区不完整，请先修复")
    cutoff = int(datetime.combine(now.date(), time(15), CN_TZ).timestamp() * 1000)
    if frame.filter((pl.col("date") == now.date()) & (pl.col("quote_ts") < cutoff)).height:
        raise ValueError("今日快照尚未收盘，请等待盘后更新")
    return analyze(frame, now)
