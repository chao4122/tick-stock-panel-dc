"""Standalone daily sensitivity check. Run from backend using its environment.
Only the child process varies settings. No reports, positions or live rules are written.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(
        description="Compare ATR widths and slippage on local daily bars"
    )
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from app.custom.portfolio_risk import comparison as sim
    from app.custom.portfolio_risk.engine import trail
    from app.market_time import cn_now

    now = cn_now()
    raw_exits = sim.exits
    paired = []
    widths = (1.5, 2, 2.5)

    def line_for(width):
        return lambda line, peak, atr: trail(line, peak, atr * width / 2)

    def observe(path, entry, rule, cost):
        result = raw_exits(path, entry, rule, cost)
        if rule == "atr":
            outcomes = {}
            for width in widths:
                with patch.object(sim, "trail", line_for(width)):
                    outcomes[width] = raw_exits(path, entry, rule, cost)
            assert outcomes[2] == result
            paired.append((entry, cost * (1 + sim.COMMISSION), outcomes))
        return result

    # Retain exactly the original entry stream. Compare counterfactual per-trade
    # returns independently; the alternative exits do not feed back into sizing.
    with patch.object(sim, "exits", observe):
        original = sim.compute(args.data, args.end, now)
    print(original.digest)
    offset = 0
    for group in original.groups:
        sample = paired[offset : offset + group.trades]
        offset += group.trades
        shared = [row for row in sample if min(o.peak for o in row[2].values()) >= row[1] * 1.05]
        for width in widths:
            early = [o[width] for i, _, o in sample if o[width].signal - i + 1 < sim.HOLD]
            rebounds = [o.rebound for o in early if o.rebound is not None]
            backs = [
                max(0, o[width].peak - max(paid, o[width].proceeds)) / paid for _, paid, o in shared
            ]
            returns = [o[width].proceeds / paid - 1 for _, paid, o in sample]
            print(
                json.dumps(
                    dict(
                        group=group.group,
                        width=width,
                        n=len(sample),
                        profit_sample=len(shared),
                        mean_net=round(100 * sum(returns) / len(returns), 3),
                        mean_back=round(100 * sum(backs) / len(backs), 3) if backs else None,
                        early=len(early),
                        recovered=sum(rebounds),
                        follow=len(rebounds),
                    )
                )
            )
    assert offset == len(paired)

    # Across separately funded scenarios the common cash budget and exact trade set
    # can differ. Drawdowns below are stress scenarios, not matched return differences.
    for k, slip in [(1.5, 0.0005), (2, 0.0005), (2.5, 0.0005), (2, 0.002)]:
        with patch.object(sim, "trail", line_for(k)), patch.object(sim, "SLIP", slip):
            study = sim.compute(args.data, args.end, now)
        if study.digest != original.digest:
            raise RuntimeError("Data changed during experiment")
        for group in study.groups:
            atr = next(s for s in group.scores if s.rule == "atr")
            print(
                json.dumps(
                    dict(
                        scenario=group.group,
                        width=k,
                        slip=slip,
                        n=group.trades,
                        drawdown=atr.drawdown,
                        gain=atr.gain,
                        worst=atr.worst,
                        giveback=atr.giveback,
                    )
                )
            )


if __name__ == "__main__":
    main()
