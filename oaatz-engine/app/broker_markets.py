"""Read-only market-data adapters for supported venues.

This module never signs requests or submits orders. Alpaca credentials are used
only for its market-data API; simulated positions stay in the local paper ledger.
"""
import math
import re
from typing import Any

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict


class AlpacaCredentials(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", ".env.development.local"), extra="ignore")
    apca_api_key_id: str | None = None
    apca_api_secret_key: str | None = None


def get_alpaca_credentials() -> tuple[str | None, str | None]:
    credentials = AlpacaCredentials()
    return credentials.apca_api_key_id, credentials.apca_api_secret_key


BROKERS = {
    "hyperliquid": {"name": "Hyperliquid", "asset_class": "Crypto perpetuals", "environment": "Testnet", "auth_required": False},
    "binance": {"name": "Binance", "asset_class": "USD-M perpetuals", "environment": "Testnet", "auth_required": False},
    "bybit": {"name": "Bybit", "asset_class": "Linear perpetuals", "environment": "Testnet", "auth_required": False},
    "alpaca": {"name": "Alpaca", "asset_class": "US equities", "environment": "IEX market data", "auth_required": True},
}
ALPACA_DEFAULT_SYMBOLS = ("AAPL", "SPY", "MSFT", "NVDA", "TSLA")
SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")


class BrokerMarketDataError(RuntimeError):
    pass


def finite_number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def normalize_market(
    broker: str,
    symbol: str,
    price: Any,
    previous_price: Any,
    volume: Any,
    funding: Any = None,
    *,
    testnet: bool = False,
) -> dict[str, Any] | None:
    mark_price = finite_number(price)
    prior = finite_number(previous_price)
    notional = finite_number(volume)
    funding_rate = finite_number(funding)
    if not symbol or mark_price is None or mark_price <= 0:
        return None

    reasons = []
    if notional is None or notional < 1_000_000:
        reasons.append("daily_volume_below_threshold")
    if funding_rate is None:
        reasons.append("funding_unavailable")
    elif abs(funding_rate) > 0.001:
        reasons.append("funding_outside_threshold")
    if testnet:
        reasons.append("testnet_data_not_representative")
    return {
        "dex": broker,
        "coin": symbol,
        "mark_price": mark_price,
        "mid_price": mark_price,
        "previous_day_price": prior,
        "daily_notional_volume_usd": notional,
        "funding_rate": funding_rate,
        "open_interest": None,
        "eligible_for_research": not reasons,
        "eligibility_reasons": reasons,
    }


async def _get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    try:
        response = await client.get(url, params=params, headers=headers)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise BrokerMarketDataError("Market data provider request failed") from exc


async def fetch_binance_markets() -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=8.0) as client:
        tickers, premiums = await _get_json(
            client, "https://testnet.binancefuture.com/fapi/v1/ticker/24hr"
        ), await _get_json(client, "https://testnet.binancefuture.com/fapi/v1/premiumIndex")

    if not isinstance(tickers, list) or not isinstance(premiums, list):
        raise BrokerMarketDataError("Unexpected Binance market-data structure")
    funding_by_symbol = {
        row.get("symbol"): row
        for row in premiums
        if isinstance(row, dict) and isinstance(row.get("symbol"), str)
    }
    markets = []
    for ticker in tickers:
        if not isinstance(ticker, dict):
            continue
        symbol = ticker.get("symbol")
        if not isinstance(symbol, str) or not symbol.endswith("USDT"):
            continue
        premium = funding_by_symbol.get(symbol, {})
        price = finite_number(premium.get("markPrice")) or finite_number(ticker.get("lastPrice"))
        change_pct = finite_number(ticker.get("priceChangePercent"))
        previous = price / (1 + change_pct / 100) if change_pct is not None and change_pct > -100 else None
        row = normalize_market(
            "binance", symbol, price, previous, ticker.get("quoteVolume"), premium.get("lastFundingRate"), testnet=True
        )
        if row:
            markets.append(row)
    return sorted(markets, key=lambda item: item["daily_notional_volume_usd"] or 0, reverse=True)


async def fetch_bybit_markets() -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=8.0) as client:
        payload = await _get_json(
            client,
            "https://api-testnet.bybit.com/v5/market/tickers",
            params={"category": "linear"},
        )
    if not isinstance(payload, dict) or payload.get("retCode") != 0:
        raise BrokerMarketDataError("Unexpected Bybit market-data response")
    result = payload.get("result")
    tickers = result.get("list") if isinstance(result, dict) else None
    if not isinstance(tickers, list):
        raise BrokerMarketDataError("Unexpected Bybit ticker structure")

    markets = []
    for ticker in tickers:
        if not isinstance(ticker, dict) or not str(ticker.get("symbol", "")).endswith("USDT"):
            continue
        row = normalize_market(
            "bybit",
            ticker.get("symbol", ""),
            ticker.get("markPrice") or ticker.get("lastPrice"),
            ticker.get("prevPrice24h"),
            ticker.get("turnover24h"),
            ticker.get("fundingRate"),
            testnet=True,
        )
        if row:
            markets.append(row)
    return sorted(markets, key=lambda item: item["daily_notional_volume_usd"] or 0, reverse=True)


async def fetch_alpaca_markets(symbols: str | None = None) -> list[dict[str, Any]]:
    key, secret = get_alpaca_credentials()
    if not key or not secret:
        raise BrokerMarketDataError("Alpaca market data is not configured")

    requested = tuple(part.strip().upper() for part in (symbols or ",".join(ALPACA_DEFAULT_SYMBOLS)).split(","))
    if not requested or len(requested) > 25 or any(not SYMBOL_PATTERN.fullmatch(symbol) for symbol in requested):
        raise ValueError("Alpaca symbols must be 1–25 comma-separated stock ticker symbols")

    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    async with httpx.AsyncClient(timeout=8.0) as client:
        payload = await _get_json(
            client,
            "https://data.alpaca.markets/v2/stocks/snapshots",
            params={"symbols": ",".join(requested), "feed": "iex"},
            headers=headers,
        )
    if not isinstance(payload, dict):
        raise BrokerMarketDataError("Unexpected Alpaca market-data structure")

    markets = []
    for symbol in requested:
        snapshot = payload.get(symbol)
        if not isinstance(snapshot, dict):
            continue
        latest = snapshot.get("latestTrade") or {}
        previous_bar = snapshot.get("prevDailyBar") or {}
        daily_bar = snapshot.get("dailyBar") or previous_bar
        price = latest.get("p")
        previous_price = previous_bar.get("c")
        shares = finite_number(daily_bar.get("v"))
        close = finite_number(previous_price)
        notional = shares * close if shares is not None and close is not None else None
        row = normalize_market("alpaca", symbol, price, previous_price, notional)
        if row:
            row["eligibility_reasons"] = ["crypto_funding_rule_not_applicable"]
            row["eligible_for_research"] = False
            markets.append(row)
    return markets


async def fetch_markets(broker: str, *, symbols: str | None = None) -> list[dict[str, Any]]:
    if broker == "binance":
        return await fetch_binance_markets()
    if broker == "bybit":
        return await fetch_bybit_markets()
    if broker == "alpaca":
        return await fetch_alpaca_markets(symbols)
    raise ValueError("Unsupported broker")
