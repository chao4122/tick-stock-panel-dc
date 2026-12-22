"""Targeted, unadjusted Tencent daily history for the lightweight portfolio service."""

from datetime import date
from typing import NamedTuple

from app.plugins.sina_public.client import check_bar, number, wire


class DailyBar(NamedTuple):
    day: date
    high: float
    low: float
    close: float
    comparable: bool
    volume: float


def daily_bars(client, symbol):
    key = wire(symbol)
    response = client.get(
        f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={key},day,,,260,",
        headers={"Referer": "https://gu.qq.com/"},
    )
    response.raise_for_status()
    data = response.json()
    if data.get("code") != 0:
        raise ValueError("腾讯历史行情不可用")
    # Never accept qfqday or hfqday as raw prices. Extra event columns are significant.
    rows = data["data"][key]["day"]
    result = []
    for row in rows:
        day = date.fromisoformat(row[0])
        if result and day <= result[-1][0]:
            raise ValueError("腾讯日线日期重复或倒序")
        open_, close, high, low, volume = map(number, row[1:6])
        if not volume:
            continue
        check_bar(open_, high, low, close)
        result.append(DailyBar(day, high, low, close, not any(row[6:]), volume))
    return result


def daily_history(client, symbol):
    return [(bar.day, bar.high, bar.low, bar.close, bar.comparable) for bar in daily_bars(client, symbol)]
