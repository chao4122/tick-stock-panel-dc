"""MA5/MA20 and MACD DIF/DEA cross upward on the same daily bar."""

import numpy as np

from app.backtest.matrix import make_signal_matrix, matrix_feature, valid_shift

META = {
    "id": "research_double_golden_5_20_v1",
    "name": "当日双金叉",
    "description": "MA5 上穿 MA20，且 DIF 同日上穿 DEA。任一死叉或满 20 个交易日退出。",
    "asset_types": ["stock"],
    "timeframes": ["1d"],
    "params": [],
    "scoring": {"momentum_20d": 0.5, "vol_ratio_5d": 0.5},
    "order_by": "score",
    "descending": True,
    "limit": 5,
}
EXECUTION_BACKEND = "matrix_native"
MAX_HOLD_DAYS = 20


class DoubleGoldenCross:
    def required_fields(self):
        return frozenset({"close", "volume"})

    def required_warmup_bars(self, params):
        return 60

    def compute_signals(self, market, params):
        ma = matrix_feature(market, "ma5") - matrix_feature(market, "ma20")
        macd = matrix_feature(market, "macd_dif") - matrix_feature(market, "macd_dea")
        prior_ma, prior_macd = valid_shift(ma, 1), valid_shift(macd, 1)
        entry = (ma > 0) & (prior_ma <= 0) & (macd > 0) & (prior_macd <= 0)
        exit_ = ((ma < 0) & (prior_ma >= 0)) | ((macd < 0) & (prior_macd >= 0))
        return make_signal_matrix(market.shape, entry=entry.astype(np.uint8), exit=exit_.astype(np.uint8))


MATRIX_STRATEGY = DoubleGoldenCross()
