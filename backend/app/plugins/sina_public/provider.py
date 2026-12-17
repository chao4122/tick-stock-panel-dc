"""Desktop provider for A-share snapshots and recent unadjusted minute bars."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace

import polars as pl

from app.data_providers.base import ProviderRequestError
from app.market_time import CN_TZ, cn_today

from .client import CODE, FEED_ERRORS, PublicClient

SNAPSHOT_ERRORS = (*FEED_ERRORS, OSError, pl.exceptions.PolarsError)

logger = logging.getLogger(__name__)
SCHEMA = {
    "symbol": pl.String,
    "datetime": pl.Datetime("us"),
    **dict.fromkeys(("open", "high", "low", "close", "volume", "amount"), pl.Float64),
}


def _universe():
    # A partial instruments table must not silently remove an exchange. Never use an
    # intraday partition as the next snapshot's universe (it may have only a few rows).
    from app.config import settings

    root = settings.data_dir
    today = cn_today()
    paths = sorted((root / "kline_daily").glob("date=????-??-??"))
    days = [p for p in paths if p.name < f"date={today}"][-3:]
    files = [p for day in days for p in day.glob("*.parquet")]
    master = root / "instruments/instruments.parquet"
    if master.is_file():
        files.append(master)
    codes = set()
    for file in files:
        codes.update(pl.read_parquet(file, columns=["symbol"], glob=False)["symbol"].drop_nulls())
    return sorted(s for s in codes if CODE.fullmatch(s))


def _wall(value):
    if value is not None and value.tzinfo:
        return value.astimezone(CN_TZ).replace(tzinfo=None)
    return value


class SinaProvider:
    name = "sina_public"
    builtin = True
    minute_history_days = 5

    def __init__(self, client=None, universe=_universe):
        self.config = SimpleNamespace(
            name=self.name,
            display_name="新浪公开行情",
            builtin=True,
            datasets=dict.fromkeys(("realtime", "minute")),
            path=None,
        )
        self.client = client or PublicClient()
        self.universe = universe
        self._cache = OrderedDict()
        self._lock = threading.Lock()

    def close(self):
        self.client.close()

    def get_realtime(self):
        try:
            symbols = self.universe()
            if not symbols:
                logger.warning("本地证券表和日线为空，无法确定新浪股票池")
                return []
            return self.client.quotes(symbols)
        except SNAPSHOT_ERRORS as exc:
            logger.warning("新浪股票快照未完成，本轮不发布: %s", type(exc).__name__)
            return []

    def get_realtime_symbols(self, symbols, *, asset_type="stock"):
        try:
            return self.client.quotes(
                [s for s in symbols if CODE.fullmatch(s)], index=asset_type == "index"
            )
        except FEED_ERRORS as exc:
            logger.warning("新浪订阅快照不可用: %s", type(exc).__name__)
            return None

    def get_realtime_indices(self, symbols):
        return self.get_realtime_symbols(symbols, asset_type="index")

    def _bars(self, symbol, count):
        key = (symbol, count)
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.monotonic() < hit[0]:
                return hit[1]
        data = self.client.minutes(symbol, count)
        with self._lock:
            self._cache[key] = (time.monotonic() + 15, data)
            self._cache.move_to_end(key)
            if len(self._cache) > 48:
                self._cache.popitem(last=False)
        return data

    def iter_minute(
        self, symbols, start_time, end_time, asset_type="stock", freq="1m", on_chunk_done=None
    ):
        if freq != "1m" or asset_type not in {"stock", "index", "etf"}:
            raise ProviderRequestError("新浪公开源仅支持股票、指数和 ETF 的 1 分钟 K")
        start, end = _wall(start_time), _wall(end_time)
        if start and end and start > end:
            raise ProviderRequestError("分钟时间范围无效")
        count = 240 if start and start.date() == cn_today() else 1500
        items = list(dict.fromkeys(symbols))
        rows = []
        for n, symbol in enumerate(items, 1):
            try:
                for stamp, bar in self._bars(symbol, count):
                    if (start is None or stamp >= start) and (end is None or stamp <= end):
                        rows.append((symbol, stamp, *bar))
            except FEED_ERRORS as exc:
                raise ProviderRequestError(
                    f"新浪分钟 K 请求或解析失败 ({type(exc).__name__})"
                ) from None
            if on_chunk_done:
                on_chunk_done(n, len(items))
            if rows and (len(rows) >= 5000 or n == len(items)):
                yield pl.DataFrame(rows, schema=SCHEMA, orient="row")
                rows = []

    def get_minute(
        self, symbols, start_time, end_time, asset_type="stock", on_chunk_done=None, freq="1m"
    ):
        frames = list(
            self.iter_minute(
                symbols,
                start_time,
                end_time,
                asset_type=asset_type,
                freq=freq,
                on_chunk_done=on_chunk_done,
            )
        )
        return pl.concat(frames) if frames else pl.DataFrame(schema=SCHEMA)
