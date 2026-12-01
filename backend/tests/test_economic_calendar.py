import json

import httpx
import pytest

from app.adapters.base import MarketDataError
from app.analysis.economic_calendar import (
    event_status,
    gold_verdict,
    parse_calendar_feed,
    parse_release_value,
    price_reaction,
    surprise_direction,
)
from app.analysis.news import aggregate_asset_news, combine_news_and_technicals, entry_checklist
from app.services import economic_calendar as cal
from app.storage.platform import PlatformStore

FEED = [
    {"title": "CPI m/m", "country": "USD", "date": "2026-12-10T08:30:00-05:00", "impact": "High",
     "forecast": "0.3%", "previous": "0.2%"},
    {"title": "Unemployment Claims", "country": "USD", "date": "2026-12-11T08:30:00-05:00", "impact": "High",
     "forecast": "225K", "previous": "220K"},
    {"title": "ISM Services PMI", "country": "USD", "date": "2026-12-11T10:00:00-05:00", "impact": "Medium",
     "forecast": "52.1", "previous": "51.8"},
    {"title": "German ZEW", "country": "EUR", "date": "2026-12-09T05:00:00-05:00", "impact": "High",
     "forecast": "10", "previous": "9"},
    {"title": "Bank Holiday", "country": "USD", "date": "2026-12-12T00:00:00-05:00", "impact": "Holiday"},
    {"title": "Broken", "country": "USD", "date": "not-a-date", "impact": "High"},
]
CPI_MS = 1_796_909_400_000  # 2026-12-10T13:30:00Z


# ---------- feed parsing ----------

def test_feed_parsing_filters_usd_high_and_optional_medium():
    high = parse_calendar_feed(FEED)
    assert [e["title"] for e in high] == ["CPI m/m", "Unemployment Claims"]
    assert high[0]["timestamp_ms"] == CPI_MS
    assert high[0]["forecast"] == "0.3%" and len(high[0]["id"]) == 16
    with_medium = parse_calendar_feed(FEED, include_medium=True)
    assert [e["title"] for e in with_medium][-1] == "ISM Services PMI"
    assert with_medium[-1]["medium_impact"] is True
    assert parse_calendar_feed({"not": "a list"}) == []


# ---------- countdown / status windows ----------

@pytest.mark.parametrize("offset_seconds,status", [
    (31 * 60, "UPCOMING"), (30 * 60, "BLACKOUT"), (60, "BLACKOUT"), (0, "BLACKOUT"),
    (-15 * 60, "BLACKOUT"), (-15 * 60 - 1, "RELEASED"), (-3600, "RELEASED"),
])
def test_status_windows(offset_seconds, status):
    now = CPI_MS - offset_seconds * 1000
    result = event_status(CPI_MS, now)
    assert result["status"] == status
    assert result["seconds_until"] == offset_seconds


# ---------- value parsing ----------

@pytest.mark.parametrize("text,value", [
    ("0.3%", 0.3), ("250K", 250_000), ("4.25%", 4.25), ("-12.5B", -12.5e9), ("1,234", 1234),
    (" 52.1 ", 52.1), ("<0.1%", 0.1), (3, 3.0),
])
def test_release_value_parsing(text, value):
    assert parse_release_value(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["", "abc", "1.2.3", None, "%", True])
def test_release_value_rejects_garbage(text):
    assert parse_release_value(text) is None


# ---------- surprise direction ----------

@pytest.mark.parametrize("title,actual,forecast,gold", [
    ("CPI m/m", "0.5%", "0.3%", "SELL"),
    ("Core PCE Price Index m/m", "0.1%", "0.3%", "BUY"),
    ("Non-Farm Employment Change", "300K", "180K", "SELL"),
    ("Retail Sales m/m", "-0.4%", "0.2%", "BUY"),
    ("Advance GDP q/q", "3.1%", "2.0%", "SELL"),
    ("Unemployment Rate", "4.4%", "4.2%", "BUY"),
    ("Unemployment Claims", "210K", "225K", "SELL"),
    ("Federal Funds Rate", "4.50%", "4.25%", "SELL"),
    ("FOMC Statement Rate", "4.00%", "4.25%", "BUY"),
])
def test_surprise_direction_map(title, actual, forecast, gold):
    assert surprise_direction(title, actual, forecast)["gold"] == gold


def test_surprise_inline_unknown_and_previous_fallback():
    assert surprise_direction("CPI m/m", "0.3%", "0.3%")["surprise"] == "INLINE"
    assert surprise_direction("CPI m/m", "0.3%", "0.3%")["gold"] is None
    assert surprise_direction("Fed Chair Speaks", "1", "0")["gold"] is None
    fallback = surprise_direction("CPI m/m", "0.5%", None, "0.2%")
    assert fallback["basis"] == "previous" and fallback["gold"] == "SELL"


# ---------- price reaction + verdict agreement ----------

def bars(*closes, start=CPI_MS, open_price=100.0):
    out, prev = [], open_price
    for i, close in enumerate(closes):
        out.append({"open_time": start + i * 300_000, "open": prev, "close": close, "is_closed": True})
        prev = close
    return out


def test_price_reaction_uses_only_bars_after_release():
    before = [{"open_time": CPI_MS - 300_000, "open": 50.0, "close": 200.0, "is_closed": True}]
    up = price_reaction(before + bars(100.3, 100.5, 100.6), CPI_MS)
    assert up["direction"] == "UP" and up["bars_used"] == 3
    assert price_reaction(bars(99.8, 99.6), CPI_MS)["direction"] == "DOWN"
    assert price_reaction(bars(100.01), CPI_MS)["direction"] == "FLAT"
    assert price_reaction([], CPI_MS)["direction"] == "UNAVAILABLE"
    open_bar = [{"open_time": CPI_MS, "open": 100.0, "close": 105.0, "is_closed": False}]
    assert price_reaction(open_bar, CPI_MS)["direction"] == "UNAVAILABLE"


def test_verdict_requires_agreement():
    hot_cpi = surprise_direction("CPI m/m", "0.5%", "0.3%")  # gold SELL
    down, up = price_reaction(bars(99.5), CPI_MS), price_reaction(bars(100.5), CPI_MS)
    agree = gold_verdict(hot_cpi, down)
    assert agree["verdict"] == "SELL" and agree["confidence"] == "HIGH"
    conflict = gold_verdict(hot_cpi, up)
    assert conflict["verdict"] == "WAIT" and "Conflict" in conflict["reason"]
    pending = gold_verdict(hot_cpi, price_reaction([], CPI_MS))
    assert pending["verdict"] == "WAIT"


def test_reaction_only_verdict_is_labeled_lower_confidence():
    result = gold_verdict(None, price_reaction(bars(100.5), CPI_MS))
    assert result["verdict"] == "BUY"
    assert result["confidence"] == "LOW"
    assert result["basis"] == "reaction-only, lower confidence"
    assert gold_verdict(None, price_reaction(bars(100.0), CPI_MS))["verdict"] == "WAIT"


# ---------- fetch: allowlist + mocked transport + fallback ----------

@pytest.mark.parametrize("method,url,kwargs", [
    ("POST", cal.CALENDAR_FEED_URL, {}),
    ("GET", "https://nfs.faireconomy.media/ff_calendar_nextweek.json", {}),
    ("GET", "https://evil.example.com/ff_calendar_thisweek.json", {}),
    ("GET", cal.CALENDAR_FEED_URL + "?x=1", {}),
    ("GET", cal.CALENDAR_FEED_URL, {"headers": {"Authorization": "x"}}),
    ("GET", cal.CALENDAR_FEED_URL, {"headers": {"Cookie": "x"}}),
])
async def test_calendar_guard_blocks_before_transport(method, url, kwargs):
    def forbidden(request):
        raise AssertionError("Unsafe calendar request reached transport")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden),
                                 event_hooks={"request": [cal._enforce_calendar_read_only]}) as client:
        with pytest.raises(RuntimeError):
            await client.request(method, url, **kwargs)


async def test_fetch_uses_get_without_redirects():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=FEED)

    payload, warning = await cal.fetch_calendar_feed(transport=httpx.MockTransport(handler))
    assert warning is None and payload == FEED
    assert seen[0].method == "GET" and str(seen[0].url) == cal.CALENDAR_FEED_URL

    redirect = httpx.MockTransport(lambda r: httpx.Response(302, headers={"Location": "https://evil.example.com"}))
    payload, warning = await cal.fetch_calendar_feed(transport=redirect)
    assert payload is None and "302" in warning


class _Market:
    def __init__(self, candles=None):
        self.candles = candles or []

    async def get_candles(self, query):
        raise MarketDataError("offline", "offline", 503)

    async def archive(self, query):
        class Page:
            candles = self.candles
        return Page()


class _Platform:
    def __init__(self, store, market=None):
        self.store, self.market = store, market or _Market()


@pytest.fixture
async def store(tmp_path):
    s = PlatformStore(tmp_path / "cal.db")
    await s.initialize()
    yield s
    await s.aclose()


@pytest.fixture(autouse=True)
def reset_calendar_cache():
    cal._memory.update({"fetched_monotonic": None, "events": None})
    yield
    cal._memory.update({"fetched_monotonic": None, "events": None})


async def test_calendar_countdown_and_stale_fallback(store):
    platform = _Platform(store)
    ok = httpx.MockTransport(lambda r: httpx.Response(200, json=FEED))
    now = CPI_MS - 10 * 60 * 1000
    live = await cal.economic_calendar(platform, now_ms=now, transport=ok)
    assert live["stale"] is False and live["blackout_active"] is True
    assert live["next_event"]["title"] == "CPI m/m" and live["next_event"]["seconds_until"] == 600

    cal._memory.update({"fetched_monotonic": None, "events": None})
    down = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("offline")))
    stale = await cal.economic_calendar(platform, now_ms=now, transport=down)
    assert stale["stale"] is True and "unreachable" in stale["warning"]
    assert [e["title"] for e in stale["events"]] == ["CPI m/m", "Unemployment Claims"]


async def test_submit_actual_combines_with_archive_reaction(store, monkeypatch):
    class Candle:
        def __init__(self, open_time, o, c):
            self.open_time, self.open, self.close, self.is_closed = open_time, o, c, True

    market = _Market([Candle(CPI_MS, 2650.0, 2640.0), Candle(CPI_MS + 300_000, 2640.0, 2635.0)])
    platform = _Platform(store, market)
    cal._memory.update({"fetched_monotonic": 10**12, "events": (FEED, "2026-12-10T00:00:00Z")})
    monkeypatch.setattr(cal.time, "monotonic", lambda: 10**12 + 1)
    cpi = parse_calendar_feed(FEED)[0]
    result = await cal.submit_actual(platform, cpi["id"], "0.5%", now_ms=CPI_MS + 20 * 60 * 1000)
    assert result["actual"] == "0.5%" and result["status"] == "RELEASED"
    assert result["gold_verdict"]["verdict"] == "SELL"
    assert result["crypto_bias"]["BTCUSDT"]["weight"] == 0.5
    with pytest.raises(MarketDataError):
        await cal.submit_actual(platform, "0000000000000000", "1%")


# ---------- 5-requirement gate ----------

def _tech(**overrides):
    base = {
        "available": True, "timeframe": "1h", "last_price": 3900.0, "trend": "bullish", "momentum": "bullish",
        "rsi": 60.0, "macd_hist": 1.0, "ema_50": 3880.0, "vwap": 3890.0, "volume": 1500.0, "volume_ma": 1000.0,
        "atr": 20.0, "support": 3860.0, "resistance": 3950.0, "long_score": 75.0, "short_score": 10.0,
        "htf": {"timeframe": "4h", "ema_50": 3850.0, "ema_200": 3700.0},
    }
    return {**base, **overrides}


NEUTRAL_NEWS = aggregate_asset_news("XAUTUSDT", [])


def test_all_five_pass_gives_buy():
    sig = combine_news_and_technicals("XAUTUSDT", NEUTRAL_NEWS, _tech())
    assert sig["action"] == "BUY" and sig["requirements_passed"] == "5/5"
    assert [c["name"] for c in sig["checklist"]] == [
        "Higher-timeframe trend", "Price vs EMA50 and VWAP", "Momentum (RSI + MACD)",
        "Volume above 20-bar average", "News filter"]


@pytest.mark.parametrize("overrides,failed", [
    ({"htf": {"timeframe": "4h", "ema_50": 3600.0, "ema_200": 3700.0}}, "Higher-timeframe trend"),
    ({"vwap": 3950.0}, "Price vs EMA50 and VWAP"),
    ({"rsi": 80.0}, "Momentum (RSI + MACD)"),
    ({"macd_hist": -0.5}, "Momentum (RSI + MACD)"),
    ({"volume": 900.0}, "Volume above 20-bar average"),
    ({"volume_ma": None}, "Volume above 20-bar average"),
])
def test_any_failed_rule_forces_wait(overrides, failed):
    sig = combine_news_and_technicals("XAUTUSDT", NEUTRAL_NEWS, _tech(**overrides))
    assert sig["action"] == "WAIT"
    assert sig["requirements_passed"] == "4/5"
    assert [c["name"] for c in sig["checklist"] if not c["passed"]] == [failed]
    assert sig["buy_plan"] is not None  # existing fields remain


def test_news_filter_blackout_and_opposing_verdict():
    blackout = {"blackout_active": True, "blackout_event": {"title": "CPI m/m", "seconds_until": 120}}
    sig = combine_news_and_technicals("XAUTUSDT", NEUTRAL_NEWS, _tech(), blackout)
    assert sig["action"] == "WAIT" and sig["news_blackout"] is True
    assert "blackout" in sig["checklist"][4]["detail"]

    opposing = {"blackout_active": False, "gold_verdict": {"verdict": "SELL"}}
    assert combine_news_and_technicals("XAUTUSDT", NEUTRAL_NEWS, _tech(), opposing)["action"] == "WAIT"
    agreeing = {"blackout_active": False, "gold_verdict": {"verdict": "BUY"},
                "next_event": {"title": "NFP", "seconds_until": 7200}}
    sig = combine_news_and_technicals("XAUTUSDT", NEUTRAL_NEWS, _tech(), agreeing)
    assert sig["action"] == "BUY" and sig["next_event"]["title"] == "NFP"


def test_sell_checklist_uses_mirrored_thresholds():
    checks = entry_checklist("SELL", _tech(last_price=3800.0, rsi=20.0, macd_hist=-1.0,
                                           htf={"timeframe": "4h", "ema_50": 3600.0, "ema_200": 3700.0}),
                             NEUTRAL_NEWS)
    assert [c["passed"] for c in checks] == [True, True, False, True, True]  # RSI 20 is beyond the 25 extreme


def test_calendar_payload_is_json_safe():
    json.dumps(parse_calendar_feed(FEED), allow_nan=False)
