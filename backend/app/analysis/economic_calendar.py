"""Pure, unit-testable economic-calendar logic: feed parsing, countdown status windows,
release value parsing, USD surprise direction, price-reaction and post-release gold verdicts.

Analysis only. Verdicts are decision-support text for manual review; nothing here places orders.
"""

from datetime import datetime
import hashlib
import re

BLACKOUT_BEFORE_SECONDS = 30 * 60
BLACKOUT_AFTER_SECONDS = 15 * 60
REACTION_BARS = 3
REACTION_FLAT_PERCENT = 0.05
FIVE_MINUTES_MS = 300_000

# Order matters: the USD-weak rules are checked first so "Unemployment Claims" is not
# caught by a broader employment keyword.
USD_WEAK_WHEN_HIGHER: tuple[str, ...] = (
    "unemployment rate", "unemployment claims", "jobless claims", "continuing claims",
)
USD_STRONG_WHEN_HIGHER: tuple[str, ...] = (
    "federal funds rate", "fomc", "interest rate", "rate decision",
    "cpi", "ppi", "pce", "non-farm", "nonfarm", "nfp", "average hourly earnings",
    "retail sales", "gdp",
)


def event_id(title: str, country: str, date: str) -> str:
    return hashlib.blake2b(f"{country}|{title}|{date}".encode(), digest_size=8).hexdigest()


def _to_ms(value: str) -> int | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return int(parsed.timestamp() * 1000)


def parse_calendar_feed(payload: object, *, include_medium: bool = False) -> list[dict]:
    """Normalize the ForexFactory weekly JSON to USD High (optionally Medium) events, sorted by time."""
    if not isinstance(payload, list):
        return []
    allowed_impacts = {"High", "Medium"} if include_medium else {"High"}
    events: list[dict] = []
    for raw in payload:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()[:160]
        country = str(raw.get("country") or "").strip().upper()
        impact = str(raw.get("impact") or "").strip().title()
        date = str(raw.get("date") or "").strip()
        timestamp_ms = _to_ms(date)
        if not title or country != "USD" or impact not in allowed_impacts or timestamp_ms is None:
            continue
        events.append({
            "id": event_id(title, country, date),
            "title": title,
            "country": country,
            "impact": impact.upper(),
            "medium_impact": impact == "Medium",
            "date": date,
            "timestamp_ms": timestamp_ms,
            "forecast": str(raw.get("forecast") or "").strip()[:32] or None,
            "previous": str(raw.get("previous") or "").strip()[:32] or None,
        })
    events.sort(key=lambda e: (e["timestamp_ms"], e["title"]))
    return events


def event_status(timestamp_ms: int, now_ms: int) -> dict:
    """UPCOMING (>30m before), BLACKOUT (30m before to 15m after), RELEASED (>15m after)."""
    seconds_until = (timestamp_ms - now_ms) // 1000
    if seconds_until > BLACKOUT_BEFORE_SECONDS:
        status = "UPCOMING"
    elif seconds_until >= -BLACKOUT_AFTER_SECONDS:
        status = "BLACKOUT"
    else:
        status = "RELEASED"
    return {"seconds_until": int(seconds_until), "status": status, "released": seconds_until <= 0}


_MULTIPLIERS = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
_VALUE_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*([KMBT%])?$", re.IGNORECASE)


def parse_release_value(value: object) -> float | None:
    """Parse '0.3%', '250K', '4.25%', '-12.5B', '1,234' into a float; None when unparseable."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip().replace(",", "").replace(" ", "").lstrip("<>~")
    match = _VALUE_RE.match(text)
    if not match:
        return None
    number = float(match.group(1))
    suffix = (match.group(2) or "").upper()
    return number * _MULTIPLIERS.get(suffix, 1.0)


def usd_rule(title: str) -> str | None:
    """Return 'weak_when_higher', 'strong_when_higher' or None for events without a known mapping."""
    lower = title.lower()
    if any(k in lower for k in USD_WEAK_WHEN_HIGHER):
        return "weak_when_higher"
    if any(re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", lower) for k in USD_STRONG_WHEN_HIGHER):
        return "strong_when_higher"
    return None


def surprise_direction(title: str, actual: object, forecast: object, previous: object = None) -> dict:
    """Compare actual with forecast (previous as fallback) and map to USD and gold direction."""
    rule = usd_rule(title)
    actual_v = parse_release_value(actual)
    basis = "forecast"
    reference_v = parse_release_value(forecast)
    if reference_v is None:
        basis, reference_v = "previous", parse_release_value(previous)
    result = {"rule": rule, "actual_value": actual_v, "reference_value": reference_v, "basis": basis,
              "surprise": None, "usd": None, "gold": None, "reason": ""}
    if actual_v is None:
        result["reason"] = "Actual value missing or unreadable."
        return result
    if reference_v is None:
        result["reason"] = "No forecast or previous value to compare against."
        return result
    if actual_v > reference_v:
        result["surprise"] = "HIGHER"
    elif actual_v < reference_v:
        result["surprise"] = "LOWER"
    else:
        result["surprise"] = "INLINE"
        result["reason"] = f"Actual {actual} matched the {basis} {reference_v:g}; no fundamental surprise."
        return result
    if rule is None:
        result["reason"] = f"No USD direction rule for '{title}'."
        return result
    usd_strong = (result["surprise"] == "HIGHER") == (rule == "strong_when_higher")
    result["usd"] = "STRONG" if usd_strong else "WEAK"
    result["gold"] = "SELL" if usd_strong else "BUY"
    result["reason"] = (
        f"Actual {actual} came in {result['surprise'].lower()} than the {basis} "
        f"({forecast if basis == 'forecast' else previous}): USD {result['usd'].lower()}, so gold leans {result['gold']}."
    )
    return result


def price_reaction(candles: list[dict], release_ms: int, *, bars: int = REACTION_BARS,
                   flat_percent: float = REACTION_FLAT_PERCENT) -> dict:
    """Direction of the first closed 5m candle(s) that open at or after the release time.

    Candles are dicts with open_time, open, close and is_closed. The move is measured from the
    first bar's open to the last used bar's close.
    """
    after = sorted(
        (c for c in candles if int(c["open_time"]) >= release_ms and c.get("is_closed", True)),
        key=lambda c: int(c["open_time"]),
    )[:bars]
    if not after:
        return {"direction": "UNAVAILABLE", "change_percent": None, "bars_used": 0,
                "reason": "No closed 5m candle after the release yet."}
    start, end = float(after[0]["open"]), float(after[-1]["close"])
    change = (end - start) / start * 100 if start else 0.0
    direction = "UP" if change >= flat_percent else "DOWN" if change <= -flat_percent else "FLAT"
    return {"direction": direction, "change_percent": round(change, 4), "bars_used": len(after),
            "reason": f"First {len(after)} closed 5m bar(s) moved {change:+.3f}% ({direction})."}


def gold_verdict(fundamental: dict | None, reaction: dict) -> dict:
    """BUY/SELL only when the fundamental surprise and price reaction agree; otherwise WAIT.

    With no actual entered, the verdict comes from the price reaction alone at lower confidence.
    """
    reaction_side = {"UP": "BUY", "DOWN": "SELL"}.get(reaction.get("direction"))
    has_actual = bool(fundamental) and fundamental.get("actual_value") is not None
    if not has_actual:
        if reaction_side:
            return {"verdict": reaction_side, "confidence": "LOW", "basis": "reaction-only, lower confidence",
                    "reason": f"No actual entered. {reaction['reason']} Reaction-only, lower confidence."}
        return {"verdict": "WAIT", "confidence": "NONE", "basis": "reaction-only, lower confidence",
                "reason": f"No actual entered. {reaction.get('reason', '')} Waiting for a clear reaction."}
    fund_side = fundamental.get("gold")
    if fund_side is None:
        return {"verdict": "WAIT", "confidence": "NONE", "basis": "fundamental + reaction",
                "reason": f"{fundamental.get('reason', '')} {reaction.get('reason', '')}".strip()}
    if reaction_side is None:
        return {"verdict": "WAIT", "confidence": "NONE", "basis": "fundamental + reaction",
                "reason": f"{fundamental['reason']} Waiting for price confirmation: {reaction.get('reason', '')}"}
    if fund_side == reaction_side:
        return {"verdict": fund_side, "confidence": "HIGH", "basis": "fundamental + reaction",
                "reason": f"{fundamental['reason']} {reaction['reason']} Both agree: {fund_side}."}
    return {"verdict": "WAIT", "confidence": "NONE", "basis": "fundamental + reaction",
            "reason": f"{fundamental['reason']} But price reacted the other way. {reaction['reason']} Conflict: WAIT."}


def crypto_bias(gold: dict) -> dict:
    """Lighter-weighted BTC/ETH bias from the same release. USD weak tends to support crypto."""
    verdict = gold.get("verdict")
    side = verdict if verdict in ("BUY", "SELL") else "WAIT"
    return {"verdict": side, "weight": 0.5, "confidence": "LOW" if side != "WAIT" else "NONE",
            "reason": f"Light USD-driven bias from the gold verdict ({gold.get('basis')}); weight 0.5."}
