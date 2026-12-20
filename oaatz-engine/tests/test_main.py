import asyncio

import pytest
from fastapi import HTTPException

from app import main


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://api.hyperliquid-testnet.xyz", True),
        ("https://api.hyperliquid-testnet.xyz/", True),
        ("http://api.hyperliquid-testnet.xyz", False),
        ("https://api.hyperliquid-testnet.xyz.attacker.invalid", False),
        ("https://attacker.invalid/api.hyperliquid-testnet.xyz", False),
        ("https://user@api.hyperliquid-testnet.xyz", False),
        ("https://api.hyperliquid-testnet.xyz.evil:443", False),
        ("not a URL", False),
    ],
)
def test_testnet_base_url_requires_exact_https_host(url, expected):
    assert main.is_testnet_base_url(url) is expected


def test_number_rejects_nonfinite_and_invalid_values():
    assert main.number("NaN") is None
    assert main.number("Infinity") is None
    assert main.number("not-a-number") is None
    assert main.number("12.5") == 12.5


def test_market_scan_covers_native_and_hip3_and_marks_eligibility(monkeypatch):
    calls = []

    async def fake_info(payload):
        calls.append(payload)
        if payload["type"] == "perpDexs":
            return [None, {"name": "xyz"}, {"name": "xyz"}]
        if payload.get("dex", "") == "":
            return [
                {"universe": [{"name": "BTC", "szDecimals": 5, "maxLeverage": 50}]},
                [
                    {
                        "markPx": "100",
                        "midPx": "99",
                        "dayNtlVlm": "5000000",
                        "funding": "0.0001",
                        "openInterest": "1000",
                    }
                ],
            ]
        return [
            {"universe": [{"name": "xyz:TSLA", "szDecimals": 3, "maxLeverage": 3}]},
            [
                {
                    "markPx": "200",
                    "midPx": "199",
                    "dayNtlVlm": "100",
                    "funding": "0.0001",
                    "openInterest": "10",
                }
            ],
        ]

    monkeypatch.setattr(main, "info", fake_info)
    native = asyncio.run(main.markets(dex="native"))
    hip3 = asyncio.run(main.markets(dex="xyz"))

    assert native["market_count"] == 1
    assert native["markets"][0]["coin"] == "BTC"
    assert native["markets"][0]["eligible_for_research"] is True
    assert hip3["market_count"] == 1
    assert hip3["markets"][0]["coin"] == "xyz:TSLA"
    assert hip3["markets"][0]["eligible_for_research"] is False
    assert {"type": "metaAndAssetCtxs", "dex": "xyz"} in calls
    assert native["live_execution_enabled"] is False


def test_eligible_only_filters_low_volume_market(monkeypatch):
    async def fake_info(payload):
        if payload["type"] == "perpDexs":
            return [None]
        return [
            {"universe": [{"name": "BTC"}, {"name": "THIN"}]},
            [
                {"markPx": "100", "dayNtlVlm": "5000000", "funding": "0.0001"},
                {"markPx": "1", "dayNtlVlm": "10", "funding": "0.0001"},
            ],
        ]

    monkeypatch.setattr(main, "info", fake_info)
    result = asyncio.run(main.markets(eligible_only=True))
    assert result["market_count"] == 1
    assert result["markets"][0]["coin"] == "BTC"


def test_market_scan_returns_502_on_upstream_failure(monkeypatch):
    async def fake_info(payload):
        raise RuntimeError("upstream unavailable")

    monkeypatch.setattr(main, "info", fake_info)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.markets())
    assert exc.value.status_code == 502
    assert "market-data request failed" in exc.value.detail


def test_market_scan_rejects_mismatched_universe_and_contexts(monkeypatch):
    async def fake_info(payload):
        if payload["type"] == "perpDexs":
            return [None]
        return [
            {"universe": [{"name": "BTC"}, {"name": "ETH"}]},
            [{"markPx": "100", "dayNtlVlm": "5000000", "funding": "0.0001"}],
        ]

    monkeypatch.setattr(main, "info", fake_info)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.markets())
    assert exc.value.status_code == 502
    assert "Market/context count mismatch" in exc.value.detail


def test_full_universe_scan_is_worker_only():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.markets(dex="all"))
    assert exc.value.status_code == 503


def test_research_signals_use_cached_snapshot(monkeypatch):
    monkeypatch.setattr(
        main.market_store,
        "latest_snapshot",
        lambda: {
            "markets": [
                {
                    "dex": "native",
                    "coin": "BTC",
                    "eligible_for_research": True,
                    "mark_price": 105,
                    "previous_day_price": 100,
                    "daily_notional_volume_usd": 20_000_000,
                    "funding_rate": -0.0001,
                }
            ]
        },
    )
    result = asyncio.run(main.research_signals())
    assert result["signal_count"] == 1
    assert result["signals"][0]["direction"] == "long"
    assert result["research_only"] is True
    assert result["auto_trade_enabled"] is False


def test_brokers_catalog_stays_paper_only(monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "paper-key")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "paper-secret")
    result = asyncio.run(main.brokers())
    assert {broker["id"] for broker in result["brokers"]} == {
        "hyperliquid",
        "binance",
        "bybit",
        "alpaca",
    }
    assert result["paper_only"] is True
    assert result["auto_trade_enabled"] is False
    assert result["live_execution_enabled"] is False
    assert "paper-key" not in str(result)
    assert "paper-secret" not in str(result)


def test_broker_market_data_returns_provider_metadata(monkeypatch):
    async def fake_fetch(broker, *, symbols=None):
        assert broker == "binance"
        return [{"dex": "binance", "coin": "BTCUSDT", "mark_price": 100}]

    monkeypatch.setattr(main.broker_markets, "fetch_markets", fake_fetch)
    result = asyncio.run(main.broker_market_data(broker="binance"))
    assert result["market_count"] == 1
    assert result["markets"][0]["coin"] == "BTCUSDT"
    assert result["live_execution_enabled"] is False
    assert result["auto_trade_enabled"] is False


def test_broker_market_data_rejects_unknown_provider():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.broker_market_data(broker="unknown"))
    assert exc.value.status_code == 422


def test_broker_market_data_reports_missing_alpaca_credentials(monkeypatch):
    async def fail_fetch(*args, **kwargs):
        raise main.broker_markets.BrokerMarketDataError(
            "Alpaca market data is not configured"
        )

    monkeypatch.setattr(main.broker_markets, "fetch_markets", fail_fetch)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.broker_market_data(broker="alpaca"))
    assert exc.value.status_code == 503


def test_paper_strategy_status_reports_opt_in_and_no_live_execution(monkeypatch):
    monkeypatch.setenv("PAPER_STRATEGY_ENABLED", "false")
    monkeypatch.setattr(main.persistence, "latest_paper_strategy_run", lambda: None)
    result = asyncio.run(main.paper_strategy_status())
    assert result["status"] == "disabled"
    assert result["equity_usd"] == 180
    assert result["mode"] == "paper"
    assert result["orders_placed"] == 0
    assert result["live_execution_enabled"] is False
    assert result["rules"]["maximum_open_positions"] == 3


def test_paper_strategy_rejects_invalid_equity_configuration(monkeypatch):
    monkeypatch.setenv("PAPER_STRATEGY_EQUITY_USD", "NaN")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.paper_strategy_status())
    assert exc.value.status_code == 503
