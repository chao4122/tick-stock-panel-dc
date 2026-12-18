"""PC-only selection publisher. It reuses the screener and wave research rules."""

from __future__ import annotations

import logging
import math
from datetime import time
from pathlib import Path

from .mobile_selection import Batch, Pick, Publish
from .shared import digest

logger = logging.getLogger(__name__)
BUILTINS = ("oversold_bounce", "pullback_to_support", "boll_breakout")
RESEARCH = ("research_double_golden_5_20_v1", "research_turtle_20_10_v1")
BASIC = {"enabled": True, "exclude_st": True, "exclude_new_days": 60, "amount_min": 1e8}


def measure(value, percent=False):
    return (f"{value * 100:.2f}%" if percent else f"{value:.2f}") if isinstance(value, (int, float)) and math.isfinite(value) else "暂无"


def ranked_batch(sid, strategy, result):
    rules = strategy.meta["description"]
    picks = []
    for row in result.rows[:5]:
        score = result.scores.get(row["symbol"])
        reason = (
            f"通过当日条件。收盘 {measure(row.get('close'))}，"
            f"20 日动量 {measure(row.get('momentum_20d'), percent=True)}，"
            f"5 日量比 {measure(row.get('vol_ratio_5d'))}。"
        )
        picks.append(Pick(
            symbol=row["symbol"], name=row.get("name") or "",
            score=score if score is not None and math.isfinite(score) else None, reason=reason,
        ))
    return Batch(
        strategy_id=sid, version=digest([strategy.file_path.read_bytes().hex(), BASIC]).hex(),
        rules=rules, picks=picks,
    )


def wave_batches(root, as_of, now, names, batches, failures):
    import polars as pl

    from . import comparison, market, research, selection

    fingerprint = None
    try:
        frame, _, read_fingerprint, initial = comparison.read_history(root, as_of, now)
        fingerprint = (read_fingerprint, initial)
        _, _, _, _, ranked = research.rank_history(frame.select("symbol", "date", "close", "amount"), now)
        current_rows = ranked.filter(pl.col("date") == as_of).sort(["momentum", "symbol"], descending=[True, False])
        batches.append(Batch(
            strategy_id="custom_swing_ma20_v1",
            version=digest([Path(research.__file__).read_bytes().hex(), "wave-v1"]).hex(),
            rules="收盘站上上升的 MA20，近 20 日成交额中位数至少 1 亿元，按正动量排序。",
            picks=[Pick(
                symbol=r["symbol"], name=names.get(r["symbol"], ""), score=None,
                reason=f"20 日动量 {measure(r['momentum'], True)}，MA20 {measure(r['ma20'])}。",
            ) for r in current_rows.head(5).to_dicts()],
        ))
        industry = selection.industries(root, as_of)
        dates, features, _ = selection.features(frame, industry, now)
        _, selected = next(selection.portfolios(features, ("v2",)))
        latest = selected.filter(pl.col("date") == as_of).head(5).to_dicts()
        v2 = Batch(
            strategy_id="swing_selection_v2",
            version=digest([Path(selection.__file__).read_bytes().hex(), "wave-v2"]).hex(),
            rules="行业动量高于市场，个股强于行业，趋势效率达标并通过防追高条件。",
            picks=[Pick(
                symbol=r["symbol"], name=names.get(r["symbol"], ""), score=None,
                reason=f"超额动量 {measure(r['excess'], True)}，趋势效率 {measure(r['efficiency'])}，"
                f"距 MA20 {measure(r['premium'], True)}。",
            ) for r in latest],
        )
        batches.append(v2)
        index, before, check = market.read_index(root, dates)
        days, calendar = market.signals(frame, industry, index, now)
        signal = calendar[len(days) - 1]
        allowed = market.gate(signal, "D", 5, 0.50)
        if check() != before:
            raise ValueError("指数日线正在更新")
        batches.append(Batch(
            strategy_id="swing_environment_d",
            version=digest([v2.version, Path(market.__file__).read_bytes().hex(), "D", 0.50]).hex(),
            rules="趋势质量 V2 叠加沪深300站上 MA20、市场宽度不低于 50% 和领先行业。",
            picks=[p.model_copy(update={"reason": f"{p.reason} 市场宽度 {measure(signal.width, True)}，通过环境过滤。"}) for p in v2.picks if p.symbol in allowed],
        ))
    except (OSError, ValueError, KeyError, pl.exceptions.PolarsError):
        logger.warning("部分波段选股无法发布，保留云端已有批次")
    if fingerprint is not None:
        read_fingerprint, initial = fingerprint
        try:
            stable = read_fingerprint() == initial
        except OSError:
            stable = False
        if not stable:
            batches[:] = [batch for batch in batches if batch.strategy_id in (*BUILTINS, *RESEARCH)]
    complete = {b.strategy_id for b in batches}
    for sid in ("custom_swing_ma20_v1", "swing_selection_v2", "swing_environment_d"):
        if sid not in complete:
            failures[sid] = "所需日线、行业或指数快照不足或正在更新"


def build_publication(repo, now):
    import polars as pl

    from app.services.screener import ScreenerService
    from app.strategy.engine import StrategyEngine

    screener = ScreenerService(repo)
    as_of = screener.latest_date()
    if not as_of or as_of > now.date() or (as_of == now.date() and now.time() < time(15, 15)):
        raise ValueError("请先同步已收盘的日线后发布")
    current = screener._load_enriched_for_date(as_of)
    if current.is_empty():
        raise ValueError("最近一期日线为空")
    if as_of == now.date():
        cutoff = int(now.replace(hour=15, minute=0, second=0, microsecond=0).timestamp() * 1000)
        if "quote_ts" not in current.columns or current.filter(pl.col("quote_ts").is_null() | (pl.col("quote_ts") < cutoff)).height:
            raise ValueError("最近分区含盘中快照，请先完成盘后同步")
    names = {r["symbol"]: r.get("name") or "" for r in current.select("symbol", "name").to_dicts()}
    batches, failures = [], {}
    directory = Path(__file__).resolve().parents[2] / "strategy"
    for folder, ids in (("seeds", BUILTINS), ("research", RESEARCH)):
        engine = StrategyEngine(strategy_dirs=[directory / folder])
        overrides = {sid: {"basic_filter": BASIC, "limit": 5} for sid in ids}
        try:
            context = screener.build_strategy_context(engine, as_of, list(ids), current=current, overrides_map=overrides)
        except (OSError, ValueError, pl.exceptions.PolarsError):
            failures.update(dict.fromkeys(ids, "所需日线分区不可用"))
            continue
        for sid in ids:
            try:
                result = engine.run(sid, context, overrides=overrides[sid])
                batches.append(ranked_batch(sid, engine.get(sid), result))
            except (OSError, ValueError, KeyError, pl.exceptions.PolarsError):
                failures[sid] = "策略扫描未完成，保留上次结果"
    wave_batches(repo.store.data_dir, as_of, now, names, batches, failures)
    if not batches:
        raise ValueError("没有可发布的策略批次")
    return Publish(as_of=as_of, generated_at=now, batches=batches), failures
