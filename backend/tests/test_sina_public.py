"""No network access or API keys are required for the public providers."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.custom.portfolio_risk import cloud
from app.custom.portfolio_risk.engine import evaluate
from app.custom.portfolio_risk.public_feed import PublicFeed
from app.data_providers import custom
from app.data_providers.base import ProviderRequestError
from app.market_time import CN_TZ
from app.plugins.sina_public.client import PublicClient, parse_minutes, parse_quotes, wire
from app.plugins.sina_public.provider import SinaProvider
from app.plugins.tencent_history import daily_history

SZ = "300570.SZ"
KEY = "sz300570"
NOW = datetime(2026, 12, 17, 10, 30, tzinfo=CN_TZ)
BAR = dict(
    day="2026-12-17 10:30:00",
    open="10",
    high="11",
    low="9",
    close="10.5",
    volume="5123",
    amount="52414",
)


def quote(key=KEY, stamp="10:30:00"):
    cols = ["测试", "10", "10", "10.5", "11", "9", "10", "10.5", "5123", "52414"]
    return f'var hq_str_{key}="' + ",".join(cols + ["0"] * 20 + ["2026-12-17", stamp, "00"]) + '";'


def minute(*bars):
    return f"var _{KEY}_1_=(" + json.dumps(list(bars)) + ");"


def client(handler):
    return PublicClient(httpx.Client(transport=httpx.MockTransport(handler)))


def test_quote_fields_and_market_units():
    (q,) = parse_quotes(quote(), {KEY: SZ})
    assert q["symbol"] == SZ and q["change_pct"] == pytest.approx(0.05)
    assert q["volume"] == 51.23 and q["amount"] == 52414
    assert q["timestamp"] == NOW.timestamp() * 1000
    assert (
        parse_quotes(quote("sh000001"), {"sh000001": "000001.SH"}, index=True)[0]["volume"] == 5123
    )
    assert (
        parse_quotes(quote("sz399001"), {"sz399001": "399001.SZ"}, index=True)[0]["volume"] == 51.23
    )
    assert parse_quotes('var hq_str_sz300570="";', {KEY: SZ}) == []
    assert wire("920001.BJ") == "bj920001"
    with pytest.raises(ValueError):
        wire("300570.SZ&x")
    with pytest.raises(ValueError):
        parse_quotes(quote(), {"sh600519": "600519.SH"})


def test_quote_batches(monkeypatch):
    calls = []

    def handler(request):
        codes = request.url.path.split("=")[1].split(",")
        calls.append(len(codes))
        return httpx.Response(200, content="\n".join(quote(c) for c in codes).encode("gb18030"))

    monkeypatch.setattr("app.plugins.sina_public.client.time.sleep", lambda _: None)
    p = client(handler)
    assert len(p.quotes([f"{i:06d}.SZ" for i in range(401)] + ["000000.SZ"])) == 401
    assert calls == [400, 1]
    p.close()


@pytest.mark.parametrize(
    "status,text", [(429, "limited"), (200, "<html>"), (200, quote().replace("10.5", "NaN"))]
)
def test_whole_quote_failure_is_isolated(status, text, caplog):
    p = SinaProvider(
        client(lambda _: httpx.Response(status, content=text.encode("gb18030"))), lambda: [SZ]
    )
    assert p.get_realtime() == []
    assert p.get_realtime_symbols([SZ]) is None
    assert "本轮不发布" in caplog.text
    with pytest.raises(ProviderRequestError):
        p.get_minute([SZ], NOW, NOW)
    p.close()


def test_minute_beijing_filter_amount_gaps_and_cache():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(
            200, text=minute(BAR, dict(BAR, day="2026-12-17 10:28:00", amount=None), BAR)
        )

    p = SinaProvider(client(handler))
    start = NOW.astimezone(UTC) - timedelta(minutes=2)
    progress = []
    d = p.get_minute([SZ], start, NOW, on_chunk_done=lambda n, total: progress.append((n, total)))
    assert d["datetime"].to_list() == [
        start.astimezone(CN_TZ).replace(tzinfo=None),
        NOW.replace(tzinfo=None),
    ]
    assert d["amount"].to_list() == [None, 52414]
    assert d["volume"].to_list() == [51.23, 51.23]
    assert progress == [(1, 1)]
    assert p.get_minute([SZ], NOW, NOW).height == 1 and len(calls) == 1
    assert p.get_minute([], NOW, NOW).is_empty()
    with pytest.raises(ProviderRequestError):
        p.get_minute([SZ], NOW, NOW, freq="5m")

    def cancel(*_):
        raise RuntimeError("cancel")

    with pytest.raises(RuntimeError, match="cancel"):
        list(p.iter_minute([SZ], NOW, NOW, on_chunk_done=cancel))
    p.close()


@pytest.mark.parametrize(
    "text",
    [
        "null",
        minute(BAR, dict(BAR, close="10")),
        minute(dict(BAR, low=30)),
        minute(BAR) + "alert(1);",
        minute(BAR).replace(KEY, "sh600519"),
    ],
)
def test_bad_minutes_are_not_executed_or_filled(text):
    with pytest.raises(ValueError):
        parse_minutes(text, KEY)


def test_public_manifest():
    assert custom.provider_has_dataset("sina_public", "minute")
    assert custom.provider_has_dataset("sina_public", "realtime")
    assert not custom.provider_has_dataset("sina_public", "full_minute")
    assert not custom.provider_has_dataset("sina_public", "daily")
    assert custom.get_provider("sina_public").minute_history_days == 5


def test_daily_requires_unadjusted_and_marks_events():
    row = ["2026-12-16", "10", "10.5", "11", "9", "120", {"cqr": "2026-12-16"}]
    for k in ("day", "qfqday"):
        with httpx.Client(
            transport=httpx.MockTransport(
                lambda _, k=k: httpx.Response(200, json={"code": 0, "data": {KEY: {k: [row]}}})
            )
        ) as http:
            if k == "day":
                assert daily_history(http, SZ)[0][1:] == (11, 9, 10.5, False)
            else:
                with pytest.raises(KeyError):
                    daily_history(http, SZ)


def test_cloud_limits_history_cache_and_stale():
    calls = []

    def history(http, s):
        calls.append(s)
        return [(NOW.date() - timedelta(days=1), 11, 9, 10, True), (NOW.date(), 11, 9, 10.5, True)]

    feed = PublicFeed(
        client(lambda _: httpx.Response(200, content=quote().encode("gb18030"))), history
    )
    assert feed.read([SZ] * 6, NOW)[SZ].issue and not calls
    assert feed.read([SZ], NOW)[SZ].bars[-1].close == 10
    lot = {"symbol": SZ, "buy_date": "2026-12-15", "cost_price": 11}
    later = NOW + timedelta(minutes=10)
    stale = evaluate(lot, feed.read([SZ], later)[SZ], later)
    assert stale["state"] == "missing" and "过期" in stale["note"]
    assert calls == [SZ]
    assert feed.read([SZ], NOW.replace(hour=15, minute=5))[SZ].phase == "pending"
    assert feed.read([SZ], NOW.replace(hour=15, minute=30))[SZ].issue
    feed.close()


def test_cloud_stops_polling_after_verified_close():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=quote(stamp="15:00:01").encode("gb18030"))

    today = NOW.date()
    days = [(today - timedelta(days=1), 11, 9, 10, True), (today, 11, 9, 10.5, True)]
    feed = PublicFeed(client(handler), lambda *_: days)
    for hour in (16, 18):
        market = feed.read([SZ], NOW.replace(hour=hour))[SZ]
        assert market.phase == "close" and not market.issue
    assert len(requests) == 1
    feed.close()


def test_cloud_mode(monkeypatch):
    monkeypatch.setenv("TSP_RISK_PROVIDER", "auto")
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    feed = cloud.market_feed()
    assert isinstance(feed, PublicFeed)
    feed.close()
    monkeypatch.setenv("TSP_RISK_PROVIDER", "fuyao")
    assert cloud.market_feed().read([SZ], NOW)[SZ].issue
    monkeypatch.setenv("TSP_RISK_PROVIDER", "bad")
    with pytest.raises(ValueError):
        cloud.market_feed()
