"""Load public Binance metrics for the strength score. Any fetch failure degrades to unavailable inputs.

Uses only the existing allowlisted adapters through PlatformService: bulk premiumIndex (via
platform.metrics), per-symbol depth/openInterestHist (via platform.derivatives) and closed 1h klines.
"""

from datetime import UTC, datetime
import logging
from typing import TYPE_CHECKING

from app.adapters.base import MarketDataError
from app.analysis.binance_strength import strength_score
from app.schemas.candles import CandleQuery

if TYPE_CHECKING:
    from app.services.platform import PlatformService

logger = logging.getLogger(__name__)


async def _mark_row(platform: "PlatformService", symbol: str) -> dict | None:
    try:
        bulk = await platform.metrics()
    except MarketDataError as exc:
        logger.info("Strength score metrics unavailable: code=%s", exc.code)
        return None
    row = (bulk or {}).get("rows", {}).get(symbol)
    return row if isinstance(row, dict) else None


async def _derivatives(platform: "PlatformService", symbol: str) -> dict | None:
    try:
        return await platform.derivatives(symbol)
    except MarketDataError as exc:
        logger.info("Strength score derivatives unavailable: symbol=%s code=%s", symbol, exc.code)
        return None


async def _hourly_candles(platform: "PlatformService", symbol: str, prefer_archive: bool) -> list[dict]:
    query = CandleQuery(symbol=symbol, timeframe="1h", limit=30)
    sources = ("archive",) if prefer_archive else ("live", "archive")
    for source in sources:
        try:
            page = await (platform.market.analysis_candles(query) if source == "live" else platform.market.archive(query))
        except MarketDataError:
            continue
        closed = [{"close_time": int(c.close_time), "close": float(c.close), "is_closed": True}
                  for c in page.candles if c.is_closed]
        if closed:
            return closed
    return []


async def load_binance_strength(platform: "PlatformService", symbol: str, action: str,
                                *, now_ms: int | None = None) -> dict:
    """Return the binance_strength payload for one symbol; never raises MarketDataError."""
    now_ms = now_ms if now_ms is not None else int(datetime.now(UTC).timestamp() * 1000)
    prefer_archive = platform.scan.get("status") in {"cached", "error"} or platform.scan.get("cached_rows") is True
    mark_row = await _mark_row(platform, symbol)
    derivatives = await _derivatives(platform, symbol)
    candles = await _hourly_candles(platform, symbol, prefer_archive) if derivatives else []
    return strength_score(mark_row=mark_row, derivatives=derivatives, candles=candles, action=action, now_ms=now_ms)
