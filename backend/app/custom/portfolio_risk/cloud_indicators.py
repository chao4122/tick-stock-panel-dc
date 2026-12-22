"""Calculate confirmed daily indicators for the cloud portfolio only."""

from datetime import time

from app.market_time import CN_TZ
from app.plugins.sina_public.client import FEED_ERRORS, PublicClient
from app.plugins.tencent_history import daily_bars

from .daily_indicators import Publish, _is_session, store_summaries, summarize_bars
from .feeds import _done

READY_AT = time(15, 35)


def refresh(symbols, day, now):
    import polars as pl

    now = now.astimezone(CN_TZ)
    if day != now.date() or now.time() < READY_AT or not _is_session(day):
        raise ValueError("收盘指标已错过当日核验窗口")

    data, missing = [], []
    client = PublicClient()
    try:
        try:
            quotes = {row["symbol"]: row for row in client.quotes(symbols)} if symbols else {}
        except FEED_ERRORS:
            quotes = {}
        for symbol in symbols:
            quote = quotes.get(symbol)
            try:
                bars = (
                    [bar for bar in daily_bars(client.http, symbol) if bar.day <= day and _is_session(bar.day)]
                    if quote and _done(day, quote["timestamp"]) and quote["timestamp"] <= now.timestamp() * 1000 else []
                )
                if (len(bars) < 2 or bars[-1].day != day or abs(bars[-1].close - quote["last_price"]) > 0.005
                        or abs(bars[-2].close - quote["prev_close"]) > 0.011):
                    raise ValueError("收盘行情尚未通过核验")
            except FEED_ERRORS:
                missing.append({"symbol": symbol, "name": (quote or {}).get("name", ""), "note": "收盘行情未通过核验或停牌"})
                continue

            # Raw prices cannot be compared across a corporate action.
            start = max((i for i, bar in enumerate(bars) if not bar.comparable), default=0)
            usable = bars[max(start, len(bars) - 180):]
            if len(usable) < 5:
                missing.append({"symbol": symbol, "name": quote["name"], "note": "可比日线不足 5 根"})
                continue
            data.extend({"symbol": symbol, "date": bar.day, "close": bar.close, "volume": bar.volume} for bar in usable)
    finally:
        client.close()

    summaries = summarize_bars(pl.DataFrame(data), "raw") if data else {}
    if summaries:
        store_summaries(Publish(generated_at=now, rows=list(summaries.values())), now)
    return {"as_of": day.isoformat(), "updated": len(summaries), "missing": missing}
