import pytest

from app.adapters.base import MarketDataError
from app.analysis.binance_strength import (
    basis_input,
    combine_strength,
    depth_imbalance,
    depth_input,
    funding_input,
    label_for,
    oi_input,
    strength_score,
)
from app.services.binance_strength import load_binance_strength

NOW = 1_796_909_400_000
HOUR = 3_600_000


def mark_row(rate=0.0001, mark=100.05, index=100.0, age_ms=0):
    return {"funding_rate": rate, "mark_price": mark, "index_price": index,
            "mark_time": NOW - age_ms, "next_funding_time": NOW + HOUR}


def oi_points(start=1000.0, end=1030.0, last_age_ms=0, count=6):
    step = (end - start) / (count - 1)
    last = NOW - last_age_ms
    return [{"time": last - (count - 1 - i) * HOUR, "value": start + i * step, "notional": 0.0} for i in range(count)]


def hourly(start_close=100.0, end_close=102.0, last_age_ms=0, count=6):
    last = NOW - last_age_ms
    step = (end_close - start_close) / (count - 1)
    return [{"close_time": last - (count - 1 - i) * HOUR, "close": start_close + i * step, "is_closed": True}
            for i in range(count)]


def depth(bid_qty=3.0, ask_qty=1.0, age_ms=0):
    return {"bids": [[99.9, bid_qty]], "asks": [[100.1, ask_qty]], "event_time": NOW - age_ms, "levels": 20}


# ---------- normalization + clamping ----------

@pytest.mark.parametrize("rate,n", [(0.00025, -0.5), (-0.00025, 0.5), (0.0, 0.0), (0.002, -1.0), (-0.01, 1.0)])
def test_funding_normalization_and_clamp(rate, n):
    result = funding_input(rate, NOW, NOW)
    assert result["available"] and result["normalized"] == pytest.approx(n)


def test_funding_reason_text():
    assert funding_input(0.00045, NOW, NOW)["reason"] == "Funding +0.045%: longs crowded, weakens BUY."


@pytest.mark.parametrize("mark,n", [(100.05, -0.5), (99.95, 0.5), (101.0, -1.0), (90.0, 1.0)])
def test_basis_normalization_and_clamp(mark, n):
    result = basis_input(mark, 100.0, NOW, NOW)
    assert result["available"] and result["normalized"] == pytest.approx(n, abs=1e-4)


@pytest.mark.parametrize("oi_end,price_end,n", [
    (1025.0, 102.0, 0.5),    # +2.5% OI, price up -> +0.5
    (1025.0, 98.0, -0.5),    # +2.5% OI, price down -> -0.5
    (1200.0, 102.0, 1.0),    # +20% OI clamps to 1
])
def test_oi_normalization_and_clamp(oi_end, price_end, n):
    result = oi_input(oi_points(end=oi_end), hourly(end_close=price_end), NOW)
    assert result["available"] and result["normalized"] == pytest.approx(n)
    assert result["raw_value"]["oi_change_pct"] == pytest.approx((oi_end - 1000) / 10)


def test_oi_falling_gives_zero_with_reason():
    result = oi_input(oi_points(end=950.0), hourly(end_close=110.0), NOW)
    assert result["available"] is True and result["normalized"] == 0.0
    assert result["reason"] == "OI falling: positions closing, no confirmation."


def test_oi_uses_last_six_points_only():
    points = [{"time": NOW - 20 * HOUR, "value": 1.0, "notional": 0.0}] + oi_points(end=1025.0)
    assert oi_input(points, hourly(), NOW)["raw_value"]["oi_change_pct"] == pytest.approx(2.5)


@pytest.mark.parametrize("bid_qty,ask_qty,n", [(3.0, 1.0, 1.0), (1.0, 1.3, None)])
def test_depth_normalization_and_clamp(bid_qty, ask_qty, n):
    result = depth_input(depth(bid_qty, ask_qty), NOW)
    imbalance = depth_imbalance([[99.9, bid_qty]], [[100.1, ask_qty]])
    expected = n if n is not None else max(-1.0, min(1.0, imbalance / 0.3))
    assert result["normalized"] == pytest.approx(expected, abs=1e-4)


def test_depth_balanced_notional_is_zero():
    balanced = {"bids": [[100.0, 2.0]], "asks": [[100.0, 2.0]], "event_time": NOW}
    assert depth_input(balanced, NOW)["normalized"] == 0.0


def test_depth_imbalance_uses_notional():
    assert depth_imbalance([[100.0, 1.0]], [[200.0, 1.0]]) == pytest.approx(-1 / 3)


# ---------- missing + stale exclusion ----------

@pytest.mark.parametrize("result", [
    funding_input(None, NOW, NOW),
    funding_input(float("nan"), NOW, NOW),
    basis_input(None, 100.0, NOW, NOW),
    basis_input(100.0, 0.0, NOW, NOW),
    oi_input(None, hourly(), NOW),
    oi_input(oi_points(count=4), hourly(), NOW),
    oi_input(oi_points(), [], NOW),
    depth_input(None, NOW),
    depth_input({"bids": [], "asks": [], "event_time": NOW}, NOW),
])
def test_missing_or_invalid_inputs_are_unavailable(result):
    assert result["available"] is False and result["normalized"] is None and result["reason"]


def test_stale_thresholds():
    assert funding_input(0.0001, NOW - 5 * 60_000, NOW)["available"] is True
    assert funding_input(0.0001, NOW - 5 * 60_000 - 1, NOW)["available"] is False
    assert basis_input(100.05, 100.0, NOW - 6 * 60_000, NOW)["available"] is False
    assert depth_input(depth(age_ms=6 * 60_000), NOW)["available"] is False
    assert oi_input(oi_points(last_age_ms=2 * HOUR), hourly(last_age_ms=2 * HOUR), NOW)["available"] is True
    assert oi_input(oi_points(last_age_ms=2 * HOUR + 1), hourly(), NOW)["available"] is False


def test_stale_input_is_excluded_from_mean():
    fresh = strength_score(mark_row=mark_row(rate=-0.0005, mark=99.9), derivatives={"depth": depth(age_ms=10 * 60_000)},
                           candles=[], action="BUY", now_ms=NOW)
    # funding +1 and basis +1 are available; stale depth and missing OI are excluded.
    assert fresh["buy_score"] == 100
    assert [i["available"] for i in fresh["inputs"]] == [True, True, False, False]


def test_all_unavailable_gives_null_scores():
    result = strength_score(mark_row=None, derivatives=None, candles=[], action="WAIT", now_ms=NOW)
    assert result["buy_score"] is None and result["sell_score"] is None
    assert result["label"] == "UNAVAILABLE" and len(result["inputs"]) == 4


def test_fallback_placeholder_metrics_are_not_scored():
    placeholder = {"funding_rate": 0.0001, "mark_price": 100.0, "index_price": 100.0, "mark_time": NOW}
    result = strength_score(mark_row=placeholder, derivatives=None, candles=[], action="BUY", now_ms=NOW)
    assert result["label"] == "UNAVAILABLE"
    assert "fallback" in result["inputs"][0]["reason"]


# ---------- combine + labels ----------

def _inp(n, available=True):
    return {"name": "x", "raw_value": n, "normalized": n if available else None, "available": available, "reason": "r"}


@pytest.mark.parametrize("values", [[0.3], [1.0, -0.2, 0.5], [-1.0, -1.0], [0.0, 0.01, -0.33, 0.77]])
def test_sell_is_100_minus_buy(values):
    result = combine_strength([_inp(v) for v in values], "BUY", NOW)
    assert result["sell_score"] == 100 - result["buy_score"]
    assert result["buy_score"] == round(50 + 50 * sum(values) / len(values))


@pytest.mark.parametrize("score,label", [(None, "UNAVAILABLE"), (100, "STRONG"), (65, "STRONG"), (64, "NEUTRAL"),
                                         (45, "NEUTRAL"), (44, "OPPOSING"), (0, "OPPOSING")])
def test_label_thresholds(score, label):
    assert label_for(score) == label


def test_label_uses_signal_side_and_wait_picks_higher():
    inputs = [_inp(0.4)]  # buy 70, sell 30
    assert combine_strength(inputs, "BUY", NOW)["label"] == "STRONG"
    sell = combine_strength(inputs, "SELL", NOW)
    assert sell["label"] == "OPPOSING" and sell["side"] == "SELL"
    wait = combine_strength(inputs, "WAIT", NOW)
    assert wait["side"] == "BUY" and wait["label"] == "STRONG"
    bearish_wait = combine_strength([_inp(-0.1)], "WAIT", NOW)  # buy 45, sell 55
    assert bearish_wait["side"] == "SELL" and bearish_wait["label"] == "NEUTRAL"


def test_unavailable_inputs_excluded_from_combine():
    result = combine_strength([_inp(1.0), _inp(None, available=False)], "BUY", NOW)
    assert result["buy_score"] == 100


# ---------- service with mocked metrics ----------

class _Page:
    def __init__(self, candles):
        self.candles = candles


class _Candle:
    def __init__(self, close_time, close):
        self.close_time, self.close, self.is_closed = close_time, close, True


class _Market:
    def __init__(self, candles, fail=False):
        self._candles, self._fail = candles, fail

    async def analysis_candles(self, query):
        assert query.timeframe == "1h"
        if self._fail:
            raise MarketDataError("upstream_unavailable", "down", 502)
        return _Page(self._candles)

    async def archive(self, query):
        if self._fail:
            raise MarketDataError("upstream_unavailable", "down", 502)
        return _Page(self._candles)


class _Platform:
    def __init__(self, *, metrics=None, derivatives=None, metrics_error=None, derivatives_error=None, fail_candles=False):
        self.scan = {"status": "idle"}
        self._metrics, self._derivatives = metrics, derivatives
        self._metrics_error, self._derivatives_error = metrics_error, derivatives_error
        self.market = _Market([_Candle(c["close_time"], c["close"]) for c in hourly()], fail=fail_candles)

    async def metrics(self):
        if self._metrics_error:
            raise self._metrics_error
        return self._metrics

    async def derivatives(self, symbol):
        if self._derivatives_error:
            raise self._derivatives_error
        return self._derivatives


async def test_service_combines_all_four_inputs():
    platform = _Platform(metrics={"rows": {"XAUTUSDT": mark_row(rate=-0.00025, mark=99.95)}},
                         derivatives={"depth": depth(3.0, 1.0), "open_interest_history": oi_points(end=1025.0)})
    result = await load_binance_strength(platform, "XAUTUSDT", "BUY", now_ms=NOW)
    assert [i["name"] for i in result["inputs"]] == ["funding", "basis", "open_interest", "depth"]
    assert all(i["available"] for i in result["inputs"])
    # mean(0.5, 0.5, 0.5, 1.0) = 0.625 -> 81
    assert result["buy_score"] == 81 and result["sell_score"] == 19 and result["label"] == "STRONG"


async def test_service_survives_fetch_failures():
    err = MarketDataError("upstream_unavailable", "down", 502)
    partial = _Platform(metrics_error=err, derivatives={"depth": depth(1.0, 3.0), "open_interest_history": oi_points()},
                        fail_candles=True)
    result = await load_binance_strength(partial, "BTCUSDT", "SELL", now_ms=NOW)
    assert [i["available"] for i in result["inputs"]] == [False, False, False, True]
    assert result["sell_score"] == 100 and result["label"] == "STRONG"

    dead = _Platform(metrics_error=err, derivatives_error=err)
    result = await load_binance_strength(dead, "ETHUSDT", "WAIT", now_ms=NOW)
    assert result["label"] == "UNAVAILABLE" and result["buy_score"] is None
