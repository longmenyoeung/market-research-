"""High-impact USD economic calendar with countdown, blackout windows and post-release gold verdicts.

Outbound access is a single allowlisted public JSON GET (ForexFactory weekly feed) with no
credentials, no redirects and no environment proxy. Analysis only; no orders are ever placed.
"""

from datetime import UTC, datetime
import logging
import time
from typing import TYPE_CHECKING

import httpx

from app.adapters.base import MarketDataError
from app.analysis.economic_calendar import (
    crypto_bias,
    event_status,
    gold_verdict,
    parse_calendar_feed,
    price_reaction,
    surprise_direction,
)
from app.schemas.candles import CandleQuery

if TYPE_CHECKING:
    from app.services.platform import PlatformService

logger = logging.getLogger(__name__)

CALENDAR_FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
ALLOWED_CALENDAR_URLS: frozenset[str] = frozenset({CALENDAR_FEED_URL})
CALENDAR_CACHE_SECONDS = 15 * 60
CALENDAR_TABLE = "economic_calendar"
GOLD_SYMBOL = "XAUTUSDT"
CRYPTO_SYMBOLS = ("BTCUSDT", "ETHUSDT")

_memory: dict = {"fetched_monotonic": None, "events": None}


async def _enforce_calendar_read_only(request: httpx.Request) -> None:
    forbidden = {"authorization", "proxy-authorization", "cookie", "x-mbx-apikey"}
    if (request.method != "GET" or str(request.url) not in ALLOWED_CALENDAR_URLS or request.content
            or forbidden.intersection(request.headers)):
        raise RuntimeError("Only the allowlisted public calendar GET without credentials is permitted.")


async def fetch_calendar_feed(timeout_seconds: float = 4.0,
                              transport: httpx.AsyncBaseTransport | None = None) -> tuple[list | None, str | None]:
    """Return (raw JSON list, warning). Fails gracefully with (None, warning)."""
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            event_hooks={"request": [_enforce_calendar_read_only]},
        ) as client:
            resp = await client.get(CALENDAR_FEED_URL)
    except (httpx.HTTPError, RuntimeError):
        return None, "Economic calendar unreachable (offline or blocked)."
    if resp.status_code != 200:
        return None, f"Economic calendar returned HTTP {resp.status_code}."
    try:
        payload = resp.json()
    except ValueError:
        return None, "Economic calendar returned invalid JSON."
    if not isinstance(payload, list):
        return None, "Economic calendar returned an unexpected shape."
    return payload, None


async def _load_events(platform: "PlatformService", *, include_medium: bool, force: bool = False,
                       transport: httpx.AsyncBaseTransport | None = None,
                       allow_network: bool = True) -> tuple[list[dict], bool, str | None, str | None]:
    """Return (events, stale, warning, fetched_at). Uses a 15-minute memory cache and store fallback."""
    fetched = _memory["fetched_monotonic"]
    if not force and fetched is not None and time.monotonic() - fetched < CALENDAR_CACHE_SECONDS and _memory["events"] is not None:
        raw, fetched_at = _memory["events"]
        return parse_calendar_feed(raw, include_medium=include_medium), False, None, fetched_at
    raw, warning = await fetch_calendar_feed(transport=transport) if allow_network else (None, None)
    if raw is not None:
        fetched_at = datetime.now(UTC).isoformat()
        _memory["fetched_monotonic"] = time.monotonic()
        _memory["events"] = (raw, fetched_at)
        await platform.store.put(CALENDAR_TABLE, "feed", {"raw": raw, "fetched_at": fetched_at})
        return parse_calendar_feed(raw, include_medium=include_medium), False, None, fetched_at
    saved = await _record(platform, "feed")
    if saved and isinstance(saved.get("raw"), list):
        return parse_calendar_feed(saved["raw"], include_medium=include_medium), True, warning, saved.get("fetched_at")
    return [], True, warning, None


async def _record(platform: "PlatformService", key: str) -> dict | None:
    for row in await platform.store.records(CALENDAR_TABLE, limit=50):
        if row.get("id") == key and isinstance(row.get("data"), dict):
            return row["data"]
    return None


async def _actuals(platform: "PlatformService") -> dict:
    data = await _record(platform, "actuals")
    return data.get("values", {}) if data else {}


async def _reaction_candles(platform: "PlatformService", release_ms: int) -> list[dict]:
    query = CandleQuery(symbol=GOLD_SYMBOL, timeframe="5m", limit=6, start_time=release_ms)
    candles = []
    try:
        page = await platform.market.get_candles(query)
        candles = page.candles
    except MarketDataError:
        try:
            candles = (await platform.market.archive(query)).candles
        except MarketDataError:
            candles = []
    return [{"open_time": c.open_time, "open": float(c.open), "close": float(c.close), "is_closed": c.is_closed}
            for c in candles]


async def _decorate(platform: "PlatformService", event: dict, now_ms: int, actuals: dict,
                    *, with_reaction: bool) -> dict:
    status = event_status(event["timestamp_ms"], now_ms)
    out = {**event, **status, "actual": actuals.get(event["id"])}
    if status["released"]:
        fundamental = (surprise_direction(event["title"], out["actual"], event.get("forecast"), event.get("previous"))
                       if out["actual"] else None)
        reaction = (price_reaction(await _reaction_candles(platform, event["timestamp_ms"]), event["timestamp_ms"])
                    if with_reaction else {"direction": "UNAVAILABLE", "reason": "Reaction not evaluated."})
        gold = gold_verdict(fundamental, reaction)
        out["fundamental"] = fundamental
        out["reaction"] = reaction
        out["gold_verdict"] = {"symbol": GOLD_SYMBOL, **gold}
        out["crypto_bias"] = {sym: crypto_bias(gold) for sym in CRYPTO_SYMBOLS}
    return out


async def economic_calendar(platform: "PlatformService", *, include_medium: bool = False,
                            now_ms: int | None = None, transport: httpx.AsyncBaseTransport | None = None,
                            allow_network: bool = True) -> dict:
    """Upcoming and recent USD events with countdown, status and post-release verdicts."""
    now_ms = now_ms if now_ms is not None else int(datetime.now(UTC).timestamp() * 1000)
    events, stale, warning, fetched_at = await _load_events(platform, include_medium=include_medium, transport=transport,
                                                            allow_network=allow_network)
    actuals = await _actuals(platform)
    decorated: list[dict] = []
    # Released events older than 24h are dropped; only the most recent few released get candle lookups.
    recent_released = [e for e in events if e["timestamp_ms"] <= now_ms and now_ms - e["timestamp_ms"] <= 86_400_000][-3:]
    reaction_ids = {e["id"] for e in recent_released}
    for event in events:
        if event["timestamp_ms"] <= now_ms and event["id"] not in reaction_ids and now_ms - event["timestamp_ms"] > 86_400_000:
            continue
        decorated.append(await _decorate(platform, event, now_ms, actuals, with_reaction=event["id"] in reaction_ids))
    high = [e for e in decorated if not e["medium_impact"]]
    next_event = next((e for e in high if e["status"] != "RELEASED" and e["seconds_until"] > -15 * 60), None)
    latest_released = next((e for e in reversed(high) if e["released"]), None)
    return {
        "as_of": datetime.fromtimestamp(now_ms / 1000, UTC).isoformat(),
        "source": "ForexFactory weekly calendar (public JSON)",
        "fetched_at": fetched_at,
        "stale": stale,
        "warning": warning,
        "events": decorated,
        "next_event": next_event,
        "latest_released": latest_released,
        "blackout_active": any(e["status"] == "BLACKOUT" for e in high),
        "manual_only": True,
    }


async def submit_actual(platform: "PlatformService", event_id: str, actual: str, *, now_ms: int | None = None) -> dict:
    """Save a user-entered actual for a known event and return the event with its verdict."""
    events, _stale, _warning, _fetched = await _load_events(platform, include_medium=True)
    event = next((e for e in events if e["id"] == event_id), None)
    if event is None:
        raise MarketDataError("unknown_event", "Unknown economic event id.", 404)
    values = await _actuals(platform)
    values[event_id] = actual
    await platform.store.put(CALENDAR_TABLE, "actuals", {"values": dict(list(values.items())[-200:])})
    now_ms = now_ms if now_ms is not None else int(datetime.now(UTC).timestamp() * 1000)
    return await _decorate(platform, event, now_ms, values, with_reaction=event["timestamp_ms"] <= now_ms)


def news_filter_context(calendar: dict | None) -> dict:
    """Compact view used by the 5-requirement gate: blackout flag, next event and latest gold verdict."""
    if not calendar:
        return {"blackout_active": False, "blackout_event": None, "next_event": None, "gold_verdict": None,
                "crypto_bias": None}
    high = [e for e in calendar.get("events", []) if not e.get("medium_impact")]
    blackout = next((e for e in high if e.get("status") == "BLACKOUT"), None)
    latest = calendar.get("latest_released") or {}
    nxt = calendar.get("next_event")
    return {
        "blackout_active": blackout is not None,
        "blackout_event": {"id": blackout["id"], "title": blackout["title"], "seconds_until": blackout["seconds_until"]}
        if blackout else None,
        "next_event": {key: nxt.get(key) for key in ("id", "title", "date", "timestamp_ms", "seconds_until", "status",
                                                     "forecast", "previous")} if nxt else None,
        "gold_verdict": latest.get("gold_verdict"),
        "crypto_bias": latest.get("crypto_bias"),
    }
