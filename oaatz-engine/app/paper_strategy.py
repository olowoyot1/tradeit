"""Deterministic rule set for simulated, non-broker paper positions."""

from datetime import UTC, datetime, timedelta
from math import isfinite

from app.signals import generate_research_signals

STRATEGY_ID = "momentum-paper-v1"
MIN_CONFIDENCE = 70
MAX_ADVERSE_ENTRY_DRIFT_PCT = 0.25
STOP_DISTANCE_PCT = 1.0
TARGET_DISTANCE_PCT = 2.0
MAX_OPEN_POSITIONS = 3
COOLDOWN = timedelta(minutes=30)
MAX_HOLD = timedelta(hours=24)


def strategy_enabled() -> bool:
    import os

    return os.getenv("PAPER_STRATEGY_ENABLED", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def configured_equity() -> float:
    import os

    try:
        equity = float(os.getenv("PAPER_STRATEGY_EQUITY_USD", "180"))
    except (TypeError, ValueError) as exc:
        raise ValueError("PAPER_STRATEGY_EQUITY_USD must be a positive number") from exc
    if not isfinite(equity) or equity <= 0:
        raise ValueError("PAPER_STRATEGY_EQUITY_USD must be a positive number")
    return equity


def entry_candidates(markets: list[dict]) -> list[dict]:
    signals = generate_research_signals(markets, limit=min(max(len(markets), 1), 2000))
    return [
        signal for signal in signals if signal["confidence_score"] >= MIN_CONFIDENCE
    ]


def adverse_entry_drift_pct(
    reference_price: float, current_price: float, side: str
) -> float:
    if reference_price <= 0 or current_price <= 0 or side not in {"long", "short"}:
        raise ValueError("Positive prices and a valid side are required")
    move = (current_price / reference_price - 1) * 100
    return max(0.0, move if side == "long" else -move)


def entry_levels(entry_price: float, side: str) -> tuple[float, float]:
    if not isfinite(entry_price) or entry_price <= 0 or side not in {"long", "short"}:
        raise ValueError("Positive entry price and a valid side are required")
    stop_fraction = STOP_DISTANCE_PCT / 100
    target_fraction = TARGET_DISTANCE_PCT / 100
    if side == "long":
        return entry_price * (1 - stop_fraction), entry_price * (1 + target_fraction)
    return entry_price * (1 + stop_fraction), entry_price * (1 - target_fraction)


def exit_reason(
    position: dict, current_price: float, now: datetime | None = None
) -> str | None:
    if not isfinite(current_price) or current_price <= 0:
        return None
    side = position["side"]
    stop = float(position["stop_price"])
    target = float(position["target_price"])
    if side == "long":
        if current_price <= stop:
            return "stop_loss"
        if current_price >= target:
            return "take_profit"
    elif side == "short":
        if current_price >= stop:
            return "stop_loss"
        if current_price <= target:
            return "take_profit"
    opened_at = position["opened_at"]
    if isinstance(opened_at, str):
        opened_at = datetime.fromisoformat(opened_at)
    current_time = now or datetime.now(UTC)
    if opened_at.tzinfo is None:
        opened_at = opened_at.replace(tzinfo=UTC)
    if current_time - opened_at >= MAX_HOLD:
        return "time_stop"
    return None
