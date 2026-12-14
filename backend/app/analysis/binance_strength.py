"""Binance public-data strength score: a 0-100 confirmation score from funding, basis, OI and depth.

Pure functions only. The score is decision-support context and never changes the 5-requirement gate.
Each input is normalized to n in [-1, 1] from the BUY side; buy_score = round(50 + 50*mean(n)).
"""

FUNDING_SCALE = 0.0005
BASIS_SCALE = 0.001
OI_SCALE_PCT = 5.0
DEPTH_SCALE = 0.3
OI_WINDOW_POINTS = 6
FAST_STALE_MS = 5 * 60 * 1000
OI_STALE_MS = 2 * 60 * 60 * 1000
STRONG_AT = 65
NEUTRAL_AT = 45


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _missing(name: str, raw: object, reason: str) -> dict:
    return {"name": name, "raw_value": raw, "normalized": None, "available": False, "reason": reason}


def _stale(time_ms: object, now_ms: int, limit_ms: int) -> bool:
    return not isinstance(time_ms, int) or isinstance(time_ms, bool) or now_ms - time_ms > limit_ms


def funding_input(rate: object, time_ms: object, now_ms: int) -> dict:
    value = _finite(rate)
    if value is None:
        return _missing("funding", rate, "Funding rate unavailable.")
    if _stale(time_ms, now_ms, FAST_STALE_MS):
        return _missing("funding", value, "Funding rate is older than 5 minutes.")
    n = -clamp(value / FUNDING_SCALE, -1, 1)
    if value > 0:
        reason = f"Funding {value * 100:+.3f}%: longs crowded, weakens BUY."
    elif value < 0:
        reason = f"Funding {value * 100:+.3f}%: shorts crowded, supports BUY."
    else:
        reason = "Funding 0.000%: no crowding."
    return {"name": "funding", "raw_value": value, "normalized": round(n, 4), "available": True, "reason": reason}


def basis_input(mark_price: object, index_price: object, time_ms: object, now_ms: int) -> dict:
    mark, index = _finite(mark_price), _finite(index_price)
    if mark is None or index is None or mark <= 0 or index <= 0:
        return _missing("basis", None, "Mark or index price unavailable.")
    basis = (mark - index) / index
    if _stale(time_ms, now_ms, FAST_STALE_MS):
        return _missing("basis", round(basis, 8), "Mark/index price is older than 5 minutes.")
    n = -clamp(basis / BASIS_SCALE, -1, 1)
    if basis > 0:
        reason = f"Basis {basis * 100:+.3f}%: futures premium, weakens BUY."
    elif basis < 0:
        reason = f"Basis {basis * 100:+.3f}%: futures discount, supports BUY."
    else:
        reason = "Basis 0.000%: futures match the index."
    return {"name": "basis", "raw_value": round(basis, 8), "normalized": round(n, 4), "available": True, "reason": reason}


def oi_window(points: object, *, window: int = OI_WINDOW_POINTS) -> tuple[float, int, int] | None:
    """Return (oi_change_pct, start_ms, end_ms) over the last `window` open-interest points."""
    if not isinstance(points, list) or len(points) < window:
        return None
    first, last = points[-window], points[-1]
    try:
        start_value, end_value = float(first["value"]), float(last["value"])
        start_ms, end_ms = int(first["time"]), int(last["time"])
    except (KeyError, TypeError, ValueError):
        return None
    if start_value <= 0 or end_ms <= start_ms:
        return None
    return (end_value - start_value) / start_value * 100, start_ms, end_ms


def price_change_pct(candles: list[dict], start_ms: int, end_ms: int) -> float | None:
    """Percent change between the last closed 1h close at or before start_ms and at or before end_ms."""
    closed = sorted((c for c in candles if c.get("is_closed", True)), key=lambda c: int(c["close_time"]))

    def close_at(ms: int) -> float | None:
        eligible = [c for c in closed if int(c["close_time"]) <= ms]
        return float(eligible[-1]["close"]) if eligible else None

    start, end = close_at(start_ms), close_at(end_ms)
    if start is None or end is None or start <= 0:
        return None
    return (end - start) / start * 100


def oi_input(points: object, candles: list[dict], now_ms: int) -> dict:
    window = oi_window(points)
    if window is None:
        return _missing("open_interest", None, "Open-interest history unavailable.")
    oi_change, start_ms, end_ms = window
    raw = {"oi_change_pct": round(oi_change, 4), "price_change_pct": None}
    if now_ms - end_ms > OI_STALE_MS:
        return _missing("open_interest", raw, "Open-interest history is older than 2 hours.")
    price_change = price_change_pct(candles, start_ms, end_ms)
    if price_change is None:
        return _missing("open_interest", raw, "No closed 1h candles for the open-interest window.")
    raw["price_change_pct"] = round(price_change, 4)
    if oi_change <= 0:
        return {"name": "open_interest", "raw_value": raw, "normalized": 0.0, "available": True,
                "reason": "OI falling: positions closing, no confirmation."}
    sign = 1 if price_change > 0 else -1 if price_change < 0 else 0
    n = sign * clamp(oi_change / OI_SCALE_PCT, 0, 1)
    if sign > 0:
        reason = f"OI {oi_change:+.2f}% with price {price_change:+.2f}%: new longs, supports BUY."
    elif sign < 0:
        reason = f"OI {oi_change:+.2f}% with price {price_change:+.2f}%: new shorts, supports SELL."
    else:
        reason = f"OI {oi_change:+.2f}% with flat price: no direction."
    return {"name": "open_interest", "raw_value": raw, "normalized": round(n, 4), "available": True, "reason": reason}


def depth_imbalance(bids: object, asks: object) -> float | None:
    try:
        bid_notional = sum(float(p) * float(q) for p, q in bids)
        ask_notional = sum(float(p) * float(q) for p, q in asks)
    except (TypeError, ValueError):
        return None
    total = bid_notional + ask_notional
    return None if total <= 0 else (bid_notional - ask_notional) / total


def depth_input(depth: object, now_ms: int) -> dict:
    if not isinstance(depth, dict):
        return _missing("depth", None, "Order-book depth unavailable.")
    imbalance = depth_imbalance(depth.get("bids"), depth.get("asks"))
    if imbalance is None:
        return _missing("depth", None, "Order-book depth is empty or invalid.")
    if _stale(depth.get("event_time"), now_ms, FAST_STALE_MS):
        return _missing("depth", round(imbalance, 4), "Order-book depth is older than 5 minutes.")
    n = clamp(imbalance / DEPTH_SCALE, -1, 1)
    if imbalance > 0:
        reason = f"Depth imbalance {imbalance * 100:+.1f}%: more bid notional, supports BUY."
    elif imbalance < 0:
        reason = f"Depth imbalance {imbalance * 100:+.1f}%: more ask notional, supports SELL."
    else:
        reason = "Depth imbalance 0.0%: balanced book."
    return {"name": "depth", "raw_value": round(imbalance, 4), "normalized": round(n, 4), "available": True, "reason": reason}


def label_for(score: int | None) -> str:
    if score is None:
        return "UNAVAILABLE"
    if score >= STRONG_AT:
        return "STRONG"
    if score >= NEUTRAL_AT:
        return "NEUTRAL"
    return "OPPOSING"


def combine_strength(inputs: list[dict], action: str, as_of: int | None) -> dict:
    """Combine normalized inputs into buy/sell scores and a label for the signal's side."""
    values = [i["normalized"] for i in inputs if i.get("available") and i.get("normalized") is not None]
    if not values:
        return {"buy_score": None, "sell_score": None, "label": "UNAVAILABLE",
                "side": action if action in ("BUY", "SELL") else None, "as_of": as_of, "inputs": inputs}
    buy_score = int(round(50 + 50 * sum(values) / len(values)))
    sell_score = 100 - buy_score
    side = action if action in ("BUY", "SELL") else "BUY" if buy_score >= sell_score else "SELL"
    score = buy_score if side == "BUY" else sell_score
    return {"buy_score": buy_score, "sell_score": sell_score, "label": label_for(score), "side": side,
            "as_of": as_of, "inputs": inputs}


def strength_score(*, mark_row: dict | None, derivatives: dict | None, candles: list[dict], action: str,
                   now_ms: int) -> dict:
    mark_row = mark_row or {}
    derivatives = derivatives or {}
    # Only the Binance premiumIndex parser sets next_funding_time. Fallback-provider rows carry placeholder
    # funding (hardcoded) and mark == index == last price, so they must not be scored as Binance data.
    if mark_row and "next_funding_time" not in mark_row:
        reason = "Not from Binance premiumIndex (fallback provider placeholder); excluded."
        funding = _missing("funding", None, reason)
        basis = _missing("basis", None, reason)
    else:
        funding = funding_input(mark_row.get("funding_rate"), mark_row.get("mark_time"), now_ms)
        basis = basis_input(mark_row.get("mark_price"), mark_row.get("index_price"), mark_row.get("mark_time"), now_ms)
    inputs = [
        funding,
        basis,
        oi_input(derivatives.get("open_interest_history"), candles, now_ms),
        depth_input(derivatives.get("depth"), now_ms),
    ]
    return combine_strength(inputs, action, now_ms)
