"""Validated paper-position lifecycle calculations; no exchange execution."""
from typing import Literal

from pydantic import BaseModel, Field

from app.paper import MAX_LEVERAGE, SLIPPAGE_RATE, TAKER_FEE_RATE


class OpenPaperPositionRequest(BaseModel):
    client_trade_id: str = Field(min_length=1, max_length=120)
    symbol: str = Field(min_length=1, max_length=80)
    dex: str = Field(default="native", min_length=1, max_length=80)
    side: Literal["long", "short"]
    entry_price: float = Field(gt=0)
    stop_price: float = Field(gt=0)
    target_price: float = Field(gt=0)
    equity_usd: float = Field(gt=0)


class ClosePaperPositionRequest(BaseModel):
    exit_price: float = Field(gt=0)


def prepare_open(request: OpenPaperPositionRequest) -> dict:
    long_side = request.side == "long"
    if long_side and not request.stop_price < request.entry_price < request.target_price:
        raise ValueError("For a long, stop < entry < target is required")
    if not long_side and not request.target_price < request.entry_price < request.stop_price:
        raise ValueError("For a short, target < entry < stop is required")
    risk_budget = request.equity_usd * 0.0025
    stop_distance = abs(request.entry_price - request.stop_price)
    adverse_entry = request.entry_price * (1 + SLIPPAGE_RATE if long_side else 1 - SLIPPAGE_RATE)
    qty_by_risk = risk_budget / stop_distance
    qty_by_leverage = request.equity_usd * MAX_LEVERAGE / adverse_entry
    quantity = min(qty_by_risk, qty_by_leverage)
    entry_fill = adverse_entry
    entry_fee = quantity * entry_fill * TAKER_FEE_RATE
    stop_risk = quantity * stop_distance
    return {
        "client_trade_id": request.client_trade_id,
        "symbol": request.symbol,
        "dex": request.dex,
        "side": request.side,
        "quantity": quantity,
        "equity_usd": request.equity_usd,
        "entry_reference_price": request.entry_price,
        "entry_fill_price": entry_fill,
        "stop_price": request.stop_price,
        "target_price": request.target_price,
        "entry_fee_usd": entry_fee,
        "stop_risk_usd": stop_risk,
        "effective_leverage": quantity * entry_fill / request.equity_usd,
    }
