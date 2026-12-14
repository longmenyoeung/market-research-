import httpx

from app.adapters.binance_usdm import parse_contracts
from app.analysis.news import (
    aggregate_asset_news,
    analyze_news_item,
    combine_news_and_technicals,
    parse_rss_xml,
)
from app.core.config import Settings
from app.main import create_app
from app.schemas.candles import Candle
from app.schemas.markets import FALLBACK_SYMBOLS, asset_metadata
from app.storage.platform import PlatformStore


def test_default_settings_allow_dynamic_universe_with_static_fallback():
    cfg = Settings(_env_file=None)
    assert cfg.allowed_symbols == []
    assert cfg.public_fallback_enabled is True
    assert cfg.news_scan_symbol_limit == 12
    assert len(FALLBACK_SYMBOLS) > 3
    assert {"BTCUSDT", "ETHUSDT", "XAUTUSDT", "SOLUSDT", "DOGEUSDT"}.issubset(FALLBACK_SYMBOLS)


def test_discovery_without_allowlist_keeps_every_eligible_contract():
    cfg = Settings(_env_file=None)
    raw_symbols = [
        {"symbol": s, "baseAsset": s.replace("USDT", ""), "quoteAsset": "USDT",
            "marginAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING"}
        for s in ("DOGEUSDT", "SOLUSDT", "XAUTUSDT", "BTCUSDT", "ETHUSDT", "PEPEUSDT")
    ]
    contracts = parse_contracts({"symbols": raw_symbols})
    allowed = set(cfg.allowed_symbols)
    filtered = [c for c in contracts if not allowed or c.symbol in allowed]
    assert [c.symbol for c in filtered] == [
        "BTCUSDT", "DOGEUSDT", "ETHUSDT", "PEPEUSDT", "SOLUSDT", "XAUTUSDT",
    ]
    restricted = Settings(_env_file=None, allowed_symbols=["XAUTUSDT", "BTCUSDT"])
    assert [c.symbol for c in contracts if c.symbol in set(restricted.allowed_symbols)] == ["BTCUSDT", "XAUTUSDT"]


def test_fallback_universe_supports_any_discovered_contract():
    from app.adapters.public_fallback import fallback_discovery, gate_contract, okx_inst_id, vision_symbol

    discovery = fallback_discovery([])
    assert discovery.count == len(FALLBACK_SYMBOLS)
    assert {"SOLUSDT", "DOGEUSDT", "XAUTUSDT"}.issubset({c.symbol for c in discovery.contracts})
    assert [c.symbol for c in fallback_discovery(["XAUTUSDT", "BTCUSDT", "ETHUSDT"]).contracts] == [
        "BTCUSDT", "ETHUSDT", "XAUTUSDT",
    ]
    assert gate_contract("SOLUSDT") == "SOL_USDT"
    assert gate_contract("XAUTUSDT") == "XAUT_USDT"
    assert okx_inst_id("DOGEUSDT") == "DOGE-USDT-SWAP"
    assert vision_symbol("PEPEUSDT") == "PEPEUSDT"


async def test_fallback_discovery_uses_live_gate_contract_universe():
    from app.adapters.public_fallback import fetch_fallback_discovery

    payload = [
        {"name": "EDEN_USDT", "status": "trading", "in_delisting": False,
         "order_price_round": "0.0001", "quanto_multiplier": "10", "order_size_min": 1},
        {"name": "BTC_USDT", "status": "trading", "in_delisting": False},
        {"name": "OLD_USDT", "status": "delisted", "in_delisting": False},
        {"name": "GONE_USDT", "status": "trading", "in_delisting": True},
    ]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))

    discovery = await fetch_fallback_discovery([], transport=transport)
    symbols = {contract.symbol for contract in discovery.contracts}
    assert {"EDENUSDT", "BTCUSDT", "XAUTUSDT"}.issubset(symbols)
    assert "OLDUSDT" not in symbols
    assert "GONEUSDT" not in symbols
    assert discovery.count == len(discovery.contracts)

    eden = next(contract for contract in discovery.contracts if contract.symbol == "EDENUSDT")
    assert eden.base_asset == "EDEN"
    assert eden.constraints["tick_size"] == "0.0001"
    assert eden.constraints["minimum_quantity"] == "10"

    filtered = await fetch_fallback_discovery(["EDENUSDT"], transport=transport)
    assert [contract.symbol for contract in filtered.contracts] == ["EDENUSDT"]


async def test_fallback_discovery_keeps_static_universe_when_gate_is_unreachable():
    from app.adapters.public_fallback import fetch_fallback_discovery

    def unavailable(request):
        raise httpx.ConnectError("Synthetic Gate outage", request=request)

    discovery = await fetch_fallback_discovery([], transport=httpx.MockTransport(unavailable))
    assert discovery.count == len(FALLBACK_SYMBOLS)
    assert "EDENUSDT" not in {contract.symbol for contract in discovery.contracts}


def test_purge_unallowed_symbols_removes_other_coins(tmp_path):
    store = PlatformStore(tmp_path / "purge.db")
    store._initialize()
    store._initialize_records()
    try:
        candle = Candle(
            open_time=1700000000000, close_time=1700003599999,
            open="100", high="105", low="95", close="102",
            volume="10", quote_volume="1000", trades=5,
            taker_buy_volume="5", taker_buy_quote_volume="500", is_closed=True,
        )
        for sym in ("BTCUSDT", "ETHUSDT", "XAUTUSDT", "DOGEUSDT", "SOLUSDT"):
            rows = [(sym, "1h", candle.open_time, candle.close_time, candle.model_dump_json(), "2026-10-30T00:00:00Z")]
            store._save(rows)
            store._put("market_snapshots", f"snap-{sym}", f'{{"symbol": "{sym}", "timeframe": "1h"}}', sym, "1h")
        store._put(
            "market_symbols",
            "universe",
            '{"count": 5, "contracts": [{"symbol": "BTCUSDT"}, {"symbol": "ETHUSDT"}, {"symbol": "XAUTUSDT"}, {"symbol": "DOGEUSDT"}, {"symbol": "SOLUSDT"}]}',
            None,
            None,
        )
        store._put(
            "watchlists",
            "default",
            '{"name": "Favorites", "symbols": ["BTCUSDT", "DOGEUSDT", "XAUTUSDT"], "timeframe": "1h"}',
            None,
            None,
        )

        store._purge_unallowed_symbols(["XAUTUSDT", "BTCUSDT", "ETHUSDT"])

        universes = store._records("market_symbols", None, None, 1)
        assert [c["symbol"] for c in universes[0]["data"]["contracts"]] == ["BTCUSDT", "ETHUSDT", "XAUTUSDT"]
        assert universes[0]["data"]["count"] == 3

        watches = store._records("watchlists", None, None, 1)
        assert watches[0]["data"]["symbols"] == ["BTCUSDT", "XAUTUSDT"]

        snapshots = store._records("market_snapshots", None, None, 10)
        assert {s["data"]["symbol"] for s in snapshots} == {"BTCUSDT", "ETHUSDT", "XAUTUSDT"}
    finally:
        store._close()


def test_news_sentiment_and_khmer_gold_detection():
    gold_bull = analyze_news_item("តម្លៃមាស ឡើងថ្លៃខ្លាំង as central bank buying and safe-haven demand surge")
    assert "XAUTUSDT" in gold_bull["matched_assets"]
    assert gold_bull["sentiment"] == "BULLISH"
    assert gold_bull["score"] > 0

    btc_bear = analyze_news_item("Bitcoin plunges after record ETF outflow and massive liquidations")
    assert "BTCUSDT" in btc_bear["matched_assets"]
    assert btc_bear["sentiment"] == "BEARISH"
    assert btc_bear["score"] < 0

    eth_bull = analyze_news_item("Ethereum rallies on spot ETH ETF inflow and layer-2 institutional adoption")
    assert "ETHUSDT" in eth_bull["matched_assets"]
    assert eth_bull["sentiment"] == "BULLISH"


def test_news_detection_and_display_metadata_support_any_contract():
    from app.analysis.news import combine_news_and_technicals

    assert asset_metadata("SOLUSDT")["base_asset"] == "SOL"
    assert asset_metadata("TESTUSDT")["name"] == "TEST / USDT"

    item = analyze_news_item("Solana rallies on strong demand", universe=["SOLUSDT", "DOGEUSDT"])
    assert item["matched_assets"] == ["SOLUSDT"]

    forced = analyze_news_item("Exchange lists a new perpetual contract", forced_symbol="NEWCOINUSDT",
                               universe=["SOLUSDT"])
    assert forced["matched_assets"] == ["NEWCOINUSDT"]

    combined = combine_news_and_technicals("SOLUSDT", aggregate_asset_news("SOLUSDT", [item]),
                                           {"available": False, "timeframe": "1h"})
    assert combined["name"] == "SOL / USDT"
    assert combined["short_name"] == "SOL"


def test_rss_xml_parser_extracts_items_safely():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item><title>Bitcoin surges past resistance on ETF inflow</title><description>Strong institutional demand.</description></item>
      <item><title>Gold holds near record high as dollar drops</title><description>Safe haven buying continues.</description></item>
    </channel></rss>"""
    parsed = parse_rss_xml(xml, "TestFeed")
    assert len(parsed) == 2
    assert parsed[0]["source"] == "TestFeed"


def test_combined_news_and_technicals_buy_and_sell_plans(settings):
    headlines = [
        analyze_news_item("Gold XAUT surges to record high on central bank buying and rate cut"),
        analyze_news_item("Bitcoin rallies strongly on record ETF inflows and institutional demand"),
        analyze_news_item("Ethereum plunges after hack and heavy ETF outflows"),
    ]
    gold_news = aggregate_asset_news("XAUTUSDT", headlines)
    gold_tech = {
        "available": True, "data_source": "local_archive", "timeframe": "1h",
        "last_price": 3900.0, "trend": "bullish", "momentum": "bullish",
        "rsi": 58.0, "macd": "bullish", "adx": 28.0, "atr": 20.0,
        "support": 3860.0, "resistance": 3950.0, "long_score": 75.0, "short_score": 10.0,
        "ema_50": 3880.0, "vwap": 3890.0, "macd_hist": 1.5, "volume": 1500.0, "volume_ma": 1000.0,
        "htf": {"timeframe": "4h", "ema_50": 3850.0, "ema_200": 3700.0},
    }
    gold_sig = combine_news_and_technicals("XAUTUSDT", gold_news, gold_tech)
    assert gold_sig["action"] == "BUY"
    assert gold_sig["requirements_passed"] == "5/5"
    assert "BUY ACTIVE NOW" in gold_sig["buy_plan"]["when_to_buy"]
    assert len(gold_sig["buy_plan"]["targets"]) == 3

    eth_news = aggregate_asset_news("ETHUSDT", headlines)
    eth_tech = {
        "available": True, "data_source": "local_archive", "timeframe": "1h",
        "last_price": 2200.0, "trend": "bearish", "momentum": "bearish",
        "rsi": 38.0, "macd": "bearish", "adx": 26.0, "atr": 25.0,
        "support": 2120.0, "resistance": 2260.0, "long_score": 10.0, "short_score": 75.0,
        "ema_50": 2250.0, "vwap": 2230.0, "macd_hist": -2.0, "volume": 900.0, "volume_ma": 600.0,
        "htf": {"timeframe": "4h", "ema_50": 2300.0, "ema_200": 2500.0},
    }
    eth_sig = combine_news_and_technicals("ETHUSDT", eth_news, eth_tech)
    assert eth_sig["action"] == "SELL"
    assert "SELL ACTIVE NOW" in eth_sig["sell_plan"]["when_to_sell"]
    assert len(eth_sig["sell_plan"]["targets"]) == 3

    app = create_app(settings)
    assert "/api/v1/news/scan" in app.openapi()["paths"]


def test_5m_and_4h_indicator_context_plans():
    from app.schemas.indicator_study import higher_context
    from app.adapters.public_fallback import continuous_tail, fallback_discovery

    assert higher_context("5m") == ["1h", "4h"]
    assert higher_context("4h") == ["1d"]

    disc = fallback_discovery(["XAUTUSDT", "BTCUSDT", "ETHUSDT"])
    assert [c.symbol for c in disc.contracts] == ["BTCUSDT", "ETHUSDT", "XAUTUSDT"]

    def make_bar(open_ms: int) -> Candle:
        return Candle(
            open_time=open_ms, close_time=open_ms + 300_000 - 1,
            open=100, high=101, low=99, close=100,
            volume=10, quote_volume=1000, trades=10,
            taker_buy_volume=5, taker_buy_quote_volume=500, is_closed=True,
        )

    gapped = [make_bar(0), make_bar(300_000), make_bar(900_000), make_bar(1_200_000), make_bar(1_500_000)]
    tail = continuous_tail(gapped, 300_000)
    assert [c.open_time for c in tail] == [900_000, 1_200_000, 1_500_000]

