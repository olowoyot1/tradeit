"""Guarded Alpaca live-equity execution primitives.

Live order submission is disabled unless ALPACA_LIVE_TRADING_ENABLED=true.
This module is deliberately separate from the existing Hyperliquid testnet
scanner until the Alpaca-only strategy and dashboard wiring are completed.
"""
from __future__ import annotations

import hashlib
import os
from decimal import Decimal, ROUND_DOWN
from typing import Any

import httpx

LIVE_BASE_URL = "https://api.alpaca.markets"
RISK_PER_TRADE = Decimal("0.0025")
DAILY_LOSS_LIMIT = Decimal("0.01")
MAX_POSITION_ALLOCATION = Decimal("0.10")
MAX_OPEN_POSITIONS = 5


class AlpacaTradingError(RuntimeError):
    pass


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise AlpacaTradingError(f"Invalid {field} returned by Alpaca") from exc
    if not result.is_finite():
        raise AlpacaTradingError(f"Invalid {field} returned by Alpaca")
    return result


def calculate_position_size(
    equity: Decimal, entry_price: Decimal, stop_price: Decimal
) -> Decimal:
    """Return fractional share quantity using risk and concentration caps."""
    if equity <= 0 or entry_price <= 0 or stop_price <= 0:
        raise AlpacaTradingError("Equity, entry and stop prices must be positive")
    if stop_price >= entry_price:
        raise AlpacaTradingError("For a long-only trade, stop must be below entry")
    risk_budget = equity * RISK_PER_TRADE
    risk_per_share = entry_price - stop_price
    risk_qty = risk_budget / risk_per_share
    allocation_qty = (equity * MAX_POSITION_ALLOCATION) / entry_price
    qty = min(risk_qty, allocation_qty)
    return qty.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)


class AlpacaLiveClient:
    def __init__(self) -> None:
        self.key = os.getenv("APCA_API_KEY_ID", "").strip()
        self.secret = os.getenv("APCA_API_SECRET_KEY", "").strip()
        if not self.key or not self.secret:
            raise AlpacaTradingError("Alpaca live API credentials are not configured")
        self.client = httpx.AsyncClient(
            base_url=LIVE_BASE_URL,
            timeout=12.0,
            headers={
                "APCA-API-KEY-ID": self.key,
                "APCA-API-SECRET-KEY": self.secret,
                "Accept": "application/json",
            },
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def _get(self, path: str) -> Any:
        response = await self.client.get(path)
        response.raise_for_status()
        return response.json()

    async def account(self) -> dict:
        return await self._get("/v2/account")

    async def clock(self) -> dict:
        return await self._get("/v2/clock")

    async def positions(self) -> list[dict]:
        return await self._get("/v2/positions")

    async def open_orders(self) -> list[dict]:
        return await self._get("/v2/orders?status=open&limit=500")

    async def asset(self, symbol: str) -> dict:
        return await self._get(f"/v2/assets/{symbol}")

    async def status(self) -> dict:
        account, clock, positions = await __import__("asyncio").gather(
            self.account(), self.clock(), self.positions()
        )
        return {
            "broker": "alpaca",
            "environment": "live",
            "account_status": account.get("status"),
            "trading_blocked": account.get("trading_blocked"),
            "account_blocked": account.get("account_blocked"),
            "equity": account.get("equity"),
            "last_equity": account.get("last_equity"),
            "buying_power": account.get("buying_power"),
            "market_open": clock.get("is_open"),
            "open_positions": len(positions),
            "live_execution_enabled": os.getenv(
                "ALPACA_LIVE_TRADING_ENABLED", "false"
            ).lower() == "true",
            "orders_placed": 0,
        }

    async def submit_long_bracket(
        self,
        *,
        symbol: str,
        entry_price: Decimal,
        stop_price: Decimal,
        take_profit_price: Decimal,
        signal_id: str,
        holding_period: str,
    ) -> dict:
        """Submit a protected long bracket only after every safety gate passes."""
        if os.getenv("ALPACA_LIVE_TRADING_ENABLED", "false").lower() != "true":
            raise AlpacaTradingError("Live execution kill switch is OFF")
        if holding_period not in {"day", "swing"}:
            raise AlpacaTradingError("holding_period must be day or swing")
        symbol = symbol.strip().upper()
        if not symbol.isalnum() or not (1 <= len(symbol) <= 12):
            raise AlpacaTradingError("Invalid equity symbol")
        if take_profit_price <= entry_price or stop_price >= entry_price:
            raise AlpacaTradingError("Invalid bracket prices")

        account, clock, positions, orders, asset = await __import__("asyncio").gather(
            self.account(), self.clock(), self.positions(), self.open_orders(), self.asset(symbol)
        )
        if account.get("status") != "ACTIVE":
            raise AlpacaTradingError("Alpaca account is not ACTIVE")
        if account.get("trading_blocked") or account.get("account_blocked"):
            raise AlpacaTradingError("Alpaca has blocked trading on this account")
        if not clock.get("is_open"):
            raise AlpacaTradingError("US market is closed; no order submitted")
        if len(positions) >= MAX_OPEN_POSITIONS:
            raise AlpacaTradingError("Maximum open-position limit reached")
        if not asset.get("tradable") or asset.get("status") != "active":
            raise AlpacaTradingError("Alpaca reports this symbol is not currently tradable")
        if any(position.get("symbol") == symbol for position in positions):
            raise AlpacaTradingError("A position in this symbol already exists")

        equity = _decimal(account.get("equity"), "equity")
        last_equity = _decimal(account.get("last_equity"), "last_equity")
        if last_equity <= 0:
            raise AlpacaTradingError("Cannot verify daily loss against prior equity")
        daily_loss = max(Decimal("0"), (last_equity - equity) / last_equity)
        if daily_loss >= DAILY_LOSS_LIMIT:
            raise AlpacaTradingError("Daily loss limit reached; trading is paused")

        qty = calculate_position_size(equity, entry_price, stop_price)
        if qty <= 0:
            raise AlpacaTradingError("Calculated order quantity is zero")
        notional = qty * entry_price
        cash = _decimal(account.get("cash"), "cash")
        if notional > cash:
            raise AlpacaTradingError("Insufficient settled cash; margin borrowing is disabled")

        signal_hash = hashlib.sha256(signal_id.encode()).hexdigest()[:20]
        client_order_id = f"oaatz-{symbol.lower()}-{signal_hash}"
        if any(order.get("client_order_id") == client_order_id for order in orders):
            raise AlpacaTradingError("Duplicate signal already has an open order")

        tif = "day" if holding_period == "day" else "gtc"
        payload = {
            "symbol": symbol,
            "qty": format(qty, "f"),
            "side": "buy",
            "type": "limit",
            "limit_price": format(entry_price, "f"),
            "time_in_force": tif,
            "order_class": "bracket",
            "take_profit": {"limit_price": format(take_profit_price, "f")},
            "stop_loss": {"stop_price": format(stop_price, "f")},
            "client_order_id": client_order_id,
            "extended_hours": False,
        }
        response = await self.client.post("/v2/orders", json=payload)
        response.raise_for_status()
        result = response.json()
        return {
            "broker": "alpaca",
            "environment": "live",
            "order": result,
            "risk_budget_usd": str(equity * RISK_PER_TRADE),
            "estimated_position_notional_usd": str(notional),
            "daily_loss_pct": str(daily_loss * 100),
        }
