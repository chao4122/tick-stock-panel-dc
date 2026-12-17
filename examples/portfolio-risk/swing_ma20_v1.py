"""个人波段基准 · 仅用于验证趋势和动量过滤，不触发自动交易。"""
import polars as pl

META = {
    "id": "custom_swing_ma20_v1",
    "name": "个人波段 · MA20 与动量",
    "description": "日线收盘高于上升的 MA20，近 20 日成交额中位数不低于一亿元，取正动量前五。",
    "tags": ["趋势", "波段"],
    "asset_types": ["stock"],
    "timeframes": ["1d"],
    "params": [],
    "basic_filter": {},
    "scoring": {"momentum_20d": 1.0},
    "order_by": "score",
    "descending": True,
    "limit": 5,
}
EXECUTION_BACKEND = "python_history_legacy"
LOOKBACK_DAYS = 30
REQUIRED_FEATURES = ["ma20", "momentum_20d"]
ENTRY_SIGNALS = []
EXIT_SIGNALS = ["signal_ma20_breakdown"]
MAX_HOLD_DAYS = 20
RULES = """
1. 至少有连续 25 个交易日的有效行情，收盘高于 MA20，MA20 高于五个交易日前。
2. 近 20 日成交额中位数至少 1 亿元，20 日动量为正，按动量从高到低保留前五。
3. 以次日开盘撮合作为研究基准，跌破 MA20 或最长持有 20 日退出。实际以回测设置为准。
"""


def filter_history(df: pl.DataFrame, params: dict) -> pl.DataFrame:
    if df.is_empty():
        return df
    work = (
        df.with_columns(pl.col("date").rank("dense").cast(pl.Int32).alias("_day"))
        .filter((pl.col("amount") > 0) & (pl.col("close") > 0))
        .sort(["symbol", "date"])
        .with_columns(
            pl.col("amount").rolling_median(20).over("symbol").alias("_median"),
            pl.col("ma20").shift(5).over("symbol").alias("_past"),
            pl.col("_day").shift(24).over("symbol").alias("_first"),
        )
        .filter(
            (pl.col("_day") - pl.col("_first") == 24)
            & (pl.col("close") > pl.col("ma20"))
            & (pl.col("ma20") > pl.col("_past"))
            & (pl.col("_median") >= 100_000_000)
            & (pl.col("momentum_20d") > 0)
        )
        .sort(["date", "momentum_20d", "symbol"], descending=[False, True, False])
        .filter(pl.col("symbol").cum_count().over("date") <= 5)
    )
    return work.select(df.columns)
