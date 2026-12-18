"""Long-only daily 20/10 channel strategy for the A-share research workbench."""

import numpy as np

from app.backtest.matrix import make_signal_matrix, valid_rolling_max, valid_rolling_min, valid_shift

META = {
    "id": "research_turtle_20_10_v1",
    "name": "海龟突破 20/10",
    "description": "收盘价穿越此前 20 日最高价入场，跌破此前 10 日最低价退出。仅做多，无加仓。",
    "asset_types": ["stock"],
    "timeframes": ["1d"],
    "params": [],
    "scoring": {"momentum_20d": 0.5, "vol_ratio_5d": 0.5},
    "order_by": "score",
    "descending": True,
    "limit": 5,
}
EXECUTION_BACKEND = "matrix_native"


class TurtleBreakout:
    def required_fields(self):
        return frozenset({"high", "low", "close", "volume"})

    def required_warmup_bars(self, params):
        return 60

    def compute_signals(self, market, params):
        high = valid_shift(valid_rolling_max(market.high, np.isfinite(market.high), 20), 1)
        low = valid_shift(valid_rolling_min(market.low, np.isfinite(market.low), 10), 1)
        previous = valid_shift(market.close, 1)
        entry = (market.close > high) & (previous <= valid_shift(high, 1))
        exit_ = market.close < low
        return make_signal_matrix(market.shape, entry=entry.astype(np.uint8), exit=exit_.astype(np.uint8))


MATRIX_STRATEGY = TurtleBreakout()
