"""Deterministic OHLC replay for research; never submits venue orders."""
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

from pydantic import BaseModel, Field, model_validator

from app.lifecycle import OpenPaperPositionRequest, prepare_open
from app.paper import DAILY_LOSS_STOP_PCT, SLIPPAGE_RATE, TAKER_FEE_RATE
from app.paper_strategy import (
    MAX_ADVERSE_ENTRY_DRIFT_PCT,
    MAX_HOLD,
    STOP_DISTANCE_PCT,
    TARGET_DISTANCE_PCT,
    adverse_entry_drift_pct,
    entry_candidates,
    entry_levels,
    exit_reason,
)

BAR_INTERVAL = timedelta(hours=1)
LOOKBACK_BARS = 24
MAX_BARS = 5_000


class BacktestBar(BaseModel):
    timestamp: datetime
    open: float = Field(gt=0, allow_inf_nan=False)
    high: float = Field(gt=0, allow_inf_nan=False)
    low: float = Field(gt=0, allow_inf_nan=False)
    close: float = Field(gt=0, allow_inf_nan=False)
    daily_notional_volume_usd: float = Field(ge=0, allow_inf_nan=False)
    funding_rate: float = Field(allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_candle(self):
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("high must be at least open, close, and low")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("low must be no greater than open, close, and high")
        return self


class BacktestRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=80)
    dex: str = Field(default="native", min_length=1, max_length=80)
    equity_usd: float = Field(default=180, gt=0, le=10_000_000, allow_inf_nan=False)
    bars: list[BacktestBar] = Field(min_length=LOOKBACK_BARS + 1, max_length=MAX_BARS)


def _utc_day(value: datetime) -> date:
    return value.astimezone(UTC).date()


def _validate_series(bars: list[BacktestBar]) -> None:
    if len(bars) > MAX_BARS:
        raise ValueError(f"At most {MAX_BARS} hourly candles are accepted")
    if len(bars) <= LOOKBACK_BARS:
        raise ValueError(f"At least {LOOKBACK_BARS + 1} hourly candles are required")
    for previous, current in pairwise(bars):
        if current.timestamp <= previous.timestamp:
            raise ValueError("candles must be in strictly increasing timestamp order")
        if current.timestamp - previous.timestamp != BAR_INTERVAL:
            raise ValueError("candles must be contiguous one-hour bars")


def _close_trade(position: dict, reference_price: float, reason: str) -> dict:
    side = position["side"]
    exit_fill = reference_price * (
        1 - SLIPPAGE_RATE if side == "long" else 1 + SLIPPAGE_RATE
    )
    quantity = position["quantity"]
    entry_fill = position["entry_fill_price"]
    gross = quantity * (
        exit_fill - entry_fill if side == "long" else entry_fill - exit_fill
    )
    exit_fee = quantity * exit_fill * TAKER_FEE_RATE
    funding = position["funding_pnl_usd"]
    net = gross - position["entry_fee_usd"] - exit_fee + funding
    return {
        "side": side,
        "opened_at": position["opened_at"].isoformat(),
        "closed_at": position["last_timestamp"].isoformat(),
        "entry_reference_price": position["entry_reference_price"],
        "entry_fill_price": entry_fill,
        "exit_reference_price": reference_price,
        "exit_fill_price": exit_fill,
        "stop_price": position["stop_price"],
        "target_price": position["target_price"],
        "quantity": quantity,
        "exit_reason": reason,
        "gross_pnl_usd": gross,
        "entry_fee_usd": position["entry_fee_usd"],
        "exit_fee_usd": exit_fee,
        "funding_pnl_usd": funding,
        "net_pnl_usd": net,
    }


def replay_backtest(request: BacktestRequest) -> dict:
    """Replay one market using 1h closes for signals and OHLC for conservative exits."""
    bars = request.bars
    _validate_series(bars)
    equity = request.equity_usd
    peak_equity = equity
    max_drawdown_pct = 0.0
    equity_curve = [equity]
    trades: list[dict] = []
    daily_losses: dict[date, float] = {}
    pending: dict | None = None
    position: dict | None = None
    cooldown_until: datetime | None = None

    for index, bar in enumerate(bars):
        current_time = bar.timestamp
        if position is not None:
            position["last_timestamp"] = current_time
            position["funding_pnl_usd"] -= (
                position["quantity"]
                * position["entry_fill_price"]
                * bar.funding_rate
                * (1 if position["side"] == "long" else -1)
            )
            exit_candle = {
                **position,
                "opened_at": position["opened_at"],
                "stop_price": position["stop_price"],
                "target_price": position["target_price"],
            }
            stop_hit = (
                bar.low <= position["stop_price"]
                if position["side"] == "long"
                else bar.high >= position["stop_price"]
            )
            target_hit = (
                bar.high >= position["target_price"]
                if position["side"] == "long"
                else bar.low <= position["target_price"]
            )
            reason = exit_reason(exit_candle, bar.close, current_time)
            if stop_hit:
                reason = "stop_loss"
                reference = (
                    min(bar.open, position["stop_price"])
                    if position["side"] == "long"
                    else max(bar.open, position["stop_price"])
                )
            elif target_hit:
                reason = "take_profit"
                reference = position["target_price"]
            elif reason == "time_stop":
                reference = bar.close
            else:
                reference = None
            if reason:
                trade = _close_trade(position, reference, reason)
                trades.append(trade)
                equity += trade["net_pnl_usd"]
                if trade["net_pnl_usd"] < 0:
                    day = _utc_day(current_time)
                    daily_losses[day] = daily_losses.get(day, 0.0) - trade["net_pnl_usd"]
                cooldown_until = current_time + timedelta(minutes=30)
                position = None
                pending = None
                equity_curve.append(equity)

        if position is not None or index < LOOKBACK_BARS or index == len(bars) - 1:
            continue

        previous_close = bars[index - LOOKBACK_BARS].close
        market = {
            "dex": request.dex,
            "coin": request.symbol,
            "mark_price": bar.close,
            "previous_day_price": previous_close,
            "daily_notional_volume_usd": bar.daily_notional_volume_usd,
            "funding_rate": bar.funding_rate,
            "eligible_for_research": (
                bar.daily_notional_volume_usd >= 1_000_000
                and abs(bar.funding_rate) <= 0.001
            ),
        }
        candidates = entry_candidates([market])
        candidate = candidates[0] if candidates else None
        if candidate is None:
            pending = None
            continue
        if pending is None or pending["direction"] != candidate["direction"]:
            pending = {
                "direction": candidate["direction"],
                "reference_price": bar.close,
                "timestamp": current_time,
                "confidence": candidate["confidence_score"],
            }
            continue
        if current_time <= pending["timestamp"]:
            continue
        drift = adverse_entry_drift_pct(
            pending["reference_price"], bar.close, pending["direction"]
        )
        if drift > MAX_ADVERSE_ENTRY_DRIFT_PCT:
            pending = {
                **pending,
                "reference_price": bar.close,
                "timestamp": current_time,
                "confidence": candidate["confidence_score"],
            }
            continue
        if cooldown_until and current_time < cooldown_until:
            continue

        stop, target = entry_levels(bar.close, pending["direction"])
        prepared = prepare_open(
            OpenPaperPositionRequest(
                client_trade_id=f"backtest:{request.dex}:{request.symbol}:{index}",
                symbol=request.symbol,
                dex=request.dex,
                side=pending["direction"],
                entry_price=bar.close,
                stop_price=stop,
                target_price=target,
                equity_usd=equity,
            )
        )
        day_loss = daily_losses.get(_utc_day(current_time), 0.0)
        daily_limit = equity * DAILY_LOSS_STOP_PCT / 100
        if day_loss + prepared["stop_risk_usd"] > daily_limit:
            pending = None
            continue
        position = {
            **prepared,
            "opened_at": current_time,
            "last_timestamp": current_time,
            "funding_pnl_usd": 0.0,
            "signal_confidence": pending["confidence"],
            "signal_change_24h_pct": candidate["change_24h_pct"],
        }
        pending = None

    if position is not None:
        trade = _close_trade(position, bars[-1].close, "end_of_data")
        trades.append(trade)
        equity += trade["net_pnl_usd"]
        equity_curve.append(equity)

    peak_equity = request.equity_usd
    for curve_value in equity_curve:
        peak_equity = max(peak_equity, curve_value)
        if peak_equity > 0:
            max_drawdown_pct = max(
                max_drawdown_pct, (peak_equity - curve_value) / peak_equity * 100
            )
    wins = [trade["net_pnl_usd"] for trade in trades if trade["net_pnl_usd"] > 0]
    losses = [-trade["net_pnl_usd"] for trade in trades if trade["net_pnl_usd"] < 0]
    gross_wins, gross_losses = sum(wins), sum(losses)
    return {
        "mode": "research_backtest",
        "symbol": request.symbol,
        "dex": request.dex,
        "bar_interval": "1h",
        "bars_processed": len(bars),
        "starting_equity_usd": request.equity_usd,
        "ending_equity_usd": equity,
        "net_return_pct": (equity / request.equity_usd - 1) * 100,
        "max_drawdown_pct": max_drawdown_pct,
        "trade_count": len(trades),
        "win_rate_pct": len(wins) / len(trades) * 100 if trades else 0.0,
        "profit_factor": gross_wins / gross_losses if gross_losses else None,
        "trades": trades,
        "assumptions": {
            "signal": "momentum-paper-v1 using 24 hourly closes and the current research eligibility gates",
            "entry": "signal observed on consecutive hourly bars; entry at the second bar close when drift is within 0.25%",
            "stop_pct": STOP_DISTANCE_PCT,
            "target_pct": TARGET_DISTANCE_PCT,
            "max_hold_hours": MAX_HOLD.total_seconds() / 3600,
            "risk_per_trade_pct": 0.25,
            "max_leverage": 2.0,
            "daily_loss_stop_pct": DAILY_LOSS_STOP_PCT,
            "fee_rate_per_side": TAKER_FEE_RATE,
            "slippage_rate_per_side": SLIPPAGE_RATE,
            "funding": "each hourly funding rate is applied to entry notional while a position is open",
            "ambiguous_candle": "stop is assumed to execute first when stop and target are both touched",
            "limitations": [
                "single market replay; portfolio-level concurrent exposure is not modeled",
                "does not model order book depth, partial fills, queue position, latency, or liquidation",
                "hourly bars cannot resolve intrabar path; ambiguous stop/target candles use the conservative stop-first assumption",
                "results are historical simulations, not a forecast or evidence of future profitability",
            ],
        },
        "research_only": True,
        "orders_placed": 0,
        "live_execution_enabled": False,
    }
