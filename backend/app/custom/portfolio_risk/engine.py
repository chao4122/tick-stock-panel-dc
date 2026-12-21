"""Risk decisions are pure. Dates and timestamps are all for the Shanghai market."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time

from app.market_time import CN_TZ

MAX_AGE = 120
LABELS = {
    "stop": "触及止损线",
    "confirmed": "趋势走弱",
    "warn": "浮盈保护预警",
    "missing": "待核验",
    "recovered": "已恢复",
    "normal": "观察中",
    "wait": "等待收盘",
    "new": "当日买入",
    "target": "达到目标",
}


@dataclass(frozen=True)
class Bar:
    day: date
    high: float
    low: float
    close: float
    # Cost and all post-entry levels must share the latest raw price basis.
    comparable: bool = True


@dataclass(frozen=True)
class Quote:
    price: float
    ms: int
    previous: float | None = None
    name: str = ""


@dataclass(frozen=True)
class Market:
    bars: list[Bar]
    phase: str  # live, break, pending, close or rest
    quote: Quote | None = None
    issue: str = ""


def session(now: datetime) -> str:
    t = now.astimezone(CN_TZ).time()
    if time(9, 30) <= t < time(11, 30) or time(13) <= t < time(15):
        return "live"
    if time(11, 30) <= t < time(13):
        return "break"
    return "pending" if t >= time(15) else "rest"


def positive(value) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def advance_atr(atr, previous, high, low):
    tr = high - low if previous is None else max(high, previous) - min(low, previous)
    return tr if atr is None else (atr * 13 + tr) / 14


def trail(line, peak, atr):
    return max(line, peak - 2 * atr)


def levels(bars: list[Bar], buy: date, cost: float) -> tuple[float | None, float, float]:
    """Wilder ATR, same true-range and adjust=False convention as TSP."""
    if len(bars) < 20 or bars[0].day > buy:
        raise ValueError("历史日线不足，需覆盖买入日及至少 20 根已完成日线")
    peak = floor = atr = 0.0
    previous = None
    for i, b in enumerate(bars):
        if (
            not all(positive(x) for x in (b.high, b.low, b.close))
            or not b.low <= b.close <= b.high
            or (i and b.day <= bars[i - 1].day)
        ):
            raise ValueError("日线数值或顺序异常")
        if not b.comparable and b.day >= buy:
            raise ValueError("持仓期内价格口径变化，请核对除权与成本")
        atr = advance_atr(atr if i else None, previous, b.high, b.low)
        previous = b.close
        if b.day >= buy:
            peak = max(peak, b.close)
            if i >= 13:
                floor = trail(floor, peak, atr)
    return (floor if floor > cost else None), peak, atr


def fixed_stop_price(lot):
    stop = lot.get("stop_pct", 0)
    return round(lot["cost_price"] * (1 - stop / 100), 4) if stop > 0 else None


def evaluate(lot: dict, market: Market, now: datetime) -> dict:
    today = now.astimezone(CN_TZ).date()
    cost = lot["cost_price"]
    result = {
        "lot": lot,
        "name": "",
        "phase": market.phase,
        "price": None,
        "as_of": None,
        "line": None,
        "next_line": None,
        "ma20": None,
        "peak": None,
        "atr": None,
        "profit": None,
        "giveback": None,
        "restricted": lot.get("buy_date") == str(today),
    }

    def decision(state, note):
        return {**result, "state": state, "label": LABELS[state], "note": note}

    if market.issue:
        return decision("missing", market.issue)
    if not lot.get("buy_date") or not positive(cost):
        return decision("missing", "请补充买入日及有效成本")
    buy = date.fromisoformat(lot["buy_date"])
    if buy > today:
        return decision("missing", "买入日期尚未到达")
    bars = market.bars
    closing = market.phase == "close"
    if closing and (not bars or bars[-1].day != today):
        return decision("missing", "今日完整日线尚未发布")
    history = bars[:-1] if closing else bars
    if market.phase in ("live", "break"):
        q = market.quote
        if not q or not positive(q.price) or not positive(q.ms):
            return decision("missing", "缺少有效报价或行情时间")
        stamp = datetime.fromtimestamp(q.ms / 1000, CN_TZ)
        result.update(as_of=stamp.isoformat(), name=q.name)
        reference = now if market.phase == "live" else datetime.combine(today, time(11, 30), CN_TZ)
        if (
            stamp.date() != today
            or stamp.time() < time(9, 30)
            or (now.time() >= time(13) and stamp.time() < time(13))
            or not -5 <= (reference - stamp).total_seconds() <= MAX_AGE
        ):
            return decision("missing", "行情已过期或时间异常，暂停信号")
        if history and positive(q.previous) and abs(history[-1].close - q.previous) > 0.011:
            return decision("missing", "昨收不匹配，请核对日线和复权")
        price = q.price
    elif closing:
        price = bars[-1].close
        result["as_of"] = str(today)
    elif market.phase == "pending":
        return decision("missing", "等待收盘日线，暂不确认趋势")
    elif bars:
        price = bars[-1].close
        result["as_of"] = str(bars[-1].day)
    else:
        return decision("missing", "暂无可用日线")
    if not positive(price) or (history and history[-1].day >= today):
        return decision("missing", "行情日期或价格异常")
    if closing and (not bars[-1].comparable or not history or history[-1].day >= bars[-1].day):
        return decision("missing", "收盘价口径异常，请核对除权与成本")
    if any(not b.comparable and b.day >= buy for b in history):
        return decision("missing", "持仓期间发生复权变化，请核对成本")
    if buy == today and market.phase == "rest":
        return decision("missing", "当日行情尚未开始")
    result.update(price=price, profit=round((price / cost - 1) * 100, 2))
    target = lot.get("target_pct", 0)
    stop_price = fixed_stop_price(lot)
    hard_stop = market.phase != "rest" and stop_price is not None and price <= stop_price
    try:
        line, peak, atr = levels(history, buy, cost)
        result.update(
            line=round(line, 4) if line else None,
            atr=round(atr, 3),
            peak=peak or None,
            giveback=round(max(0, peak - price) / cost * 100, 2) if peak > cost else None,
        )
        if closing:
            tomorrow = levels(bars, buy, cost)[0]
            result["next_line"] = round(tomorrow, 4) if tomorrow else None
        result["ma20"] = round(sum(b.close for b in bars[-20:]) / 20, 4)
    except ValueError as exc:
        if not hard_stop:
            return decision("missing", str(exc))
    if hard_stop:
        return decision("stop", "已到达预设亏损限额，核对可卖份额和原计划，暂停新增风险。")
    if market.phase == "rest":
        return decision("normal", "休市中，展示最近完整日线和下一交易日保护线。")
    if buy == today:
        return decision("new", "今日新增批次，待首个完整收盘后更新保护线。")
    if result["line"] and price < result["line"]:
        if closing and price < result["ma20"]:
            return decision("confirmed", "收盘低于保护线和 MA20，下一交易时段复核减仓条件。")
        if closing:
            return decision("wait", "收盘低于保护线，MA20 尚未确认走弱，下一交易日继续观察。")
        return decision("warn", "跌破保护线，先暂停加仓，等待收盘与 MA20 确认。")
    if target > 0 and price >= round(cost * (1 + target / 100), 4):
        return decision("target", "到达原定目标，复核浮盈保护计划。")
    return decision(
        "normal", "尚未跌破保护线，继续观察。" if line else "保护线尚未高于成本，保留原止损计划。"
    )


def demo(now: datetime, stage: str) -> dict:
    """Synthetic bars are never sent to storage or notification delivery."""
    from datetime import timedelta

    day = now.astimezone(CN_TZ).date()
    while day.weekday() > 4:
        day -= timedelta(days=1)
    days = [
        day - timedelta(days=i) for i in range(50, 0, -1) if (day - timedelta(days=i)).weekday() < 5
    ]
    bars = [Bar(d, 61, 59, 60) for d in days]
    lot = dict(
        id="demo",
        symbol="示例 A",
        qty=100,
        cost_price=50,
        buy_date=str(days[-6]),
        target_pct=0,
        stop_pct=8,
        remind_date=None,
        lead_days=1,
    )
    clock = {
        "warn": time(10, 5),
        "recovered": time(10, 45),
        "close": time(15, 30),
        "stale": time(11),
    }
    at = datetime.combine(day, clock[stage], CN_TZ)
    if stage == "close":
        market = Market([*bars, Bar(day, 60, 55, 55.2)], "close")
    else:
        age = 600 if stage == "stale" else 0
        market = Market(
            bars,
            "live",
            Quote(56.6 if stage == "recovered" else 55.8, int(at.timestamp() - age) * 1000),
        )
    row = evaluate(lot, market, at)
    if stage == "recovered":
        row = recover(row)
    return row


def recover(row: dict) -> dict:
    return {
        **row,
        "state": "recovered",
        "label": LABELS["recovered"],
        "note": "当前已回到阈值之上，撤销之前的风险提示。",
    }
