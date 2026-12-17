"""Offline diagnostics for the personal market screen. No strategy changes or orders."""

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from statistics import median
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from app.custom.portfolio_risk import comparison, selection
from app.custom.portfolio_risk import market as m
from app.market_time import cn_now


def rotate(mode, calendar, paths, dates):
    """Rotate whole decision masks, not prices. This diagnostic is not tradable."""
    first, last = m.WARM - 1, len(dates) - m.HOLD - 6
    days = list(range(first, last + 1))
    masks = []
    for t in days:
        sig = calendar[t]
        include = m.gate(sig, mode, 5, 0.50)
        masks.append([i for i, s in enumerate(sig.picks) if s in include])
    trials = []
    for shift in range(len(days)):
        choices = {}
        for j, t in enumerate(days):
            keep = masks[(j + shift) % len(days)]
            choices[t] = [calendar[t].picks[i] for i in keep if i < len(calendar[t].picks)]
        outcomes = [
            m.account(choices, paths, first + i, last, len(dates), "atr", 5) for i in range(m.CYCLE)
        ]
        trials.append(
            (
                median(r[0] for r in outcomes),
                median(r[1] for r in outcomes),
                sum(r[2] for r in outcomes),
            )
        )
    real = trials[0]
    rest = trials[1:]
    return dict(
        shifts=len(rest),
        target_slots=sum(map(len, masks)),
        real=real,
        median_gain=median(r[0] for r in rest),
        median_drawdown=median(r[1] for r in rest),
        median_trades=median(r[2] for r in rest),
        higher_return_than=sum(real[0] > r[0] for r in rest),
        lower_drawdown_than=sum(real[1] < r[1] for r in rest),
        dominates=sum(real[0] > r[0] and real[1] < r[1] for r in rest),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    now = cn_now()
    frame, digest, stat, before = m.read_history(args.data, args.end, now)
    industry = m.industries(args.data, args.end)
    index, signature, check = m.read_index(args.data, sorted(frame["date"].unique().to_list()))
    dates, cal, paths = m.prepare(frame, industry, index, now)
    data = dict(stock_digest=digest, thresholds={}, placebo={})
    for threshold in (0.4, 0.5, 0.6):
        results = m.windows(dates, cal, paths, threshold)
        data["thresholds"][str(threshold)] = [r.model_dump(mode="json") for r in results[:3]]
    with patch.object(comparison, "SLIP", 0.002), patch.object(selection, "SLIP", 0.002):
        data["cost_20bps"] = m.windows(dates, cal, paths)[0].model_dump(mode="json")
    for mode in ("B", "C", "D"):
        data["placebo"][mode] = rotate(mode, cal, paths, dates)
    # Additional check: combined index and breadth mask without the sector gate.
    from dataclasses import replace

    no_sector = {t: replace(s, leaders=frozenset(s.picks)) for t, s in cal.items()}
    data["index_and_width"] = m.windows(dates, no_sector, paths)[0].rows[-1].model_dump(mode="json")
    if (
        before != stat()
        or check() != signature
        or not m.industries(args.data, args.end).equals(industry)
    ):
        raise ValueError("Market data changed during diagnostics")
    print(json.dumps(data))


if __name__ == "__main__":
    main()
