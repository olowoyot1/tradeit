"""Deterministic paper-trade sizing and round-trip simulation.

This module never submits exchange orders and has no wallet or signing code.
"""
from typing import Literal

from pydantic import BaseModel, Field

RISK_PER_TRADE_PCT = 0.25
MAX_LEVERAGE = 2.0
DAILY_LOSS_STOP_PCT = 1.0
TAKER_FEE_RATE = 0.00035
SLIPPAGE_RATE = 0.0005


class PaperTradeRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=80)
    side: Literal["long", "short"]
    entry_price: float = Field(gt=0)
    stop_price: float = Field(gt=0)
    target_price: float = Field(gt=0)
    exit_price: float = Field(gt=0)
    equity_usd: float = Field(gt=0)
    daily_realized_loss_usd: float = Field(default=0, ge=0)


def simulate_round_trip(request: PaperTradeRequest) -> dict:
    """Size and simulate a hypothetical round trip using conservative fills."""
    entry = request.entry_price
    stop = request.stop_price
    target = request.target_price
    exit_price = request.exit_price
    is_long = request.side == "long"

    if is_long and not stop < entry < target:
        raise ValueError("For a long, stop < entry < target is required")
    if not is_long and not target < entry < stop:
        raise ValueError("For a short, target < entry < stop is required")

    daily_loss_limit = request.equity_usd * DAILY_LOSS_STOP_PCT / 100
    if request.daily_realized_loss_usd >= daily_loss_limit:
        raise ValueError("Daily loss stop has been reached")

    risk_budget = request.equity_usd * RISK_PER_TRADE_PCT / 100
    stop_distance = abs(entry - stop)
    quantity_by_risk = risk_budget / stop_distance
    max_notional = request.equity_usd * MAX_LEVERAGE
    adverse_entry_price = entry * (1 + SLIPPAGE_RATE if is_long else 1 - SLIPPAGE_RATE)
    quantity_by_leverage = max_notional / adverse_entry_price
    quantity = min(quantity_by_risk, quantity_by_leverage)
    actual_stop_risk = quantity * stop_distance

    if request.daily_realized_loss_usd + actual_stop_risk > daily_loss_limit:
        raise ValueError("Trade risk would breach the daily loss stop")

    if is_long:
        entry_fill = entry * (1 + SLIPPAGE_RATE)
        exit_fill = exit_price * (1 - SLIPPAGE_RATE)
        gross_pnl = quantity * (exit_fill - entry_fill)
    else:
        entry_fill = entry * (1 - SLIPPAGE_RATE)
        exit_fill = exit_price * (1 + SLIPPAGE_RATE)
        gross_pnl = quantity * (entry_fill - exit_fill)

    entry_notional = quantity * entry_fill
    exit_notional = quantity * exit_fill
    fees = (entry_notional + exit_notional) * TAKER_FEE_RATE
    net_pnl = gross_pnl - fees

    return {
        "mode": "paper",
        "symbol": request.symbol,
        "side": request.side,
        "quantity": round(quantity, 10),
        "entry_reference_price": entry,
        "entry_fill_price": entry_fill,
        "exit_reference_price": exit_price,
        "exit_fill_price": exit_fill,
        "stop_price": stop,
        "target_price": target,
        "equity_usd": request.equity_usd,
        "risk_budget_usd": risk_budget,
        "estimated_stop_risk_usd": actual_stop_risk,
        "notional_usd": entry_notional,
        "effective_leverage": entry_notional / request.equity_usd,
        "gross_pnl_usd": gross_pnl,
        "estimated_fees_usd": fees,
        "net_pnl_usd": net_pnl,
        "net_return_on_equity_pct": net_pnl / request.equity_usd * 100,
        "assumptions": {
            "risk_per_trade_pct": RISK_PER_TRADE_PCT,
            "max_leverage": MAX_LEVERAGE,
            "daily_loss_stop_pct": DAILY_LOSS_STOP_PCT,
            "taker_fee_rate_per_side": TAKER_FEE_RATE,
            "slippage_rate_per_side": SLIPPAGE_RATE,
        },
        "live_execution_enabled": False,
        "orders_placed": 0,
    }
