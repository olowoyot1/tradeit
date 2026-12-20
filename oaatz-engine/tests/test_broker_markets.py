import asyncio
from pathlib import Path
from typing import ClassVar

import pytest

from app import broker_markets


class StubResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class StubClient:
    responses: ClassVar[dict] = {}
    requests: ClassVar[list] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, params=None, headers=None):
        self.requests.append((url, params, headers))
        return StubResponse(self.responses[url])


def test_normalize_market_rejects_invalid_price_and_nonfinite_values():
    assert broker_markets.normalize_market("binance", "BTCUSDT", "NaN", 100, 1_000_000, 0) is None
    row = broker_markets.normalize_market("binance", "BTCUSDT", "101", "100", "Infinity", "0.0001")
    assert row["mark_price"] == 101
    assert row["daily_notional_volume_usd"] is None
    assert row["eligible_for_research"] is False


def test_fetch_binance_markets_normalizes_and_filters(monkeypatch):
    ticker_url = "https://testnet.binancefuture.com/fapi/v1/ticker/24hr"
    premium_url = "https://testnet.binancefuture.com/fapi/v1/premiumIndex"
    StubClient.responses = {
        ticker_url: [
            {"symbol": "BTCUSDT", "lastPrice": "99", "priceChangePercent": "10", "quoteVolume": "5000000"},
            {"symbol": "BTCUSD_PERP", "lastPrice": "99", "priceChangePercent": "10", "quoteVolume": "5000000"},
        ],
        premium_url: [{"symbol": "BTCUSDT", "markPrice": "100", "lastFundingRate": "0.0001"}],
    }
    StubClient.requests = []
    monkeypatch.setattr(broker_markets.httpx, "AsyncClient", StubClient)

    rows = asyncio.run(broker_markets.fetch_binance_markets())

    assert len(rows) == 1
    assert rows[0]["coin"] == "BTCUSDT"
    assert rows[0]["mark_price"] == 100
    assert rows[0]["previous_day_price"] == pytest.approx(100 / 1.1)
    assert rows[0]["eligible_for_research"] is False
    assert "testnet_data_not_representative" in rows[0]["eligibility_reasons"]


def test_fetch_bybit_markets_normalizes_public_tickers(monkeypatch):
    url = "https://api-testnet.bybit.com/v5/market/tickers"
    StubClient.responses = {
        url: {
            "retCode": 0,
            "result": {"list": [
                {"symbol": "ETHUSDT", "markPrice": "2500", "lastPrice": "2499", "prevPrice24h": "2400", "turnover24h": "8000000", "fundingRate": "0.0002"},
                {"symbol": "ETHUSD", "markPrice": "2500", "prevPrice24h": "2400", "turnover24h": "8000000", "fundingRate": "0.0002"},
            ]},
        }
    }
    monkeypatch.setattr(broker_markets.httpx, "AsyncClient", StubClient)

    rows = asyncio.run(broker_markets.fetch_bybit_markets())

    assert len(rows) == 1
    assert rows[0]["dex"] == "bybit"
    assert rows[0]["coin"] == "ETHUSDT"
    assert rows[0]["previous_day_price"] == 2400
    assert rows[0]["eligible_for_research"] is False
    assert "testnet_data_not_representative" in rows[0]["eligibility_reasons"]


def test_fetch_alpaca_uses_paper_market_data_credentials(monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "test-key")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "test-secret")
    url = "https://data.alpaca.markets/v2/stocks/snapshots"
    StubClient.responses = {
        url: {
            "AAPL": {
                "latestTrade": {"p": 210},
                "prevDailyBar": {"c": 200, "v": 100000},
                "dailyBar": {"v": 120000},
            }
        }
    }
    StubClient.requests = []
    monkeypatch.setattr(broker_markets.httpx, "AsyncClient", StubClient)

    rows = asyncio.run(broker_markets.fetch_alpaca_markets("AAPL"))

    assert rows[0]["coin"] == "AAPL"
    assert rows[0]["mark_price"] == 210
    assert rows[0]["daily_notional_volume_usd"] == 24_000_000
    assert rows[0]["eligible_for_research"] is False
    assert StubClient.requests[0][2] == {
        "APCA-API-KEY-ID": "test-key",
        "APCA-API-SECRET-KEY": "test-secret",
    }


def test_alpaca_requires_credentials_and_valid_symbols(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    with pytest.raises(broker_markets.BrokerMarketDataError, match="not configured"):
        asyncio.run(broker_markets.fetch_alpaca_markets("AAPL"))

    monkeypatch.setenv("APCA_API_KEY_ID", "test-key")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "test-secret")
    with pytest.raises(ValueError, match="ticker symbols"):
        asyncio.run(broker_markets.fetch_alpaca_markets("AAPL,INVALID SYMBOL"))


def test_alpaca_credentials_load_from_project_development_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    Path(tmp_path, ".env.development.local").write_text(
        "APCA_API_KEY_ID=local-test-key\nAPCA_API_SECRET_KEY=local-test-secret\n"
    )
    monkeypatch.chdir(tmp_path)

    assert broker_markets.get_alpaca_credentials() == (
        "local-test-key",
        "local-test-secret",
    )
