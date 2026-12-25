"""Alpaca-only scheduled signal worker. Produces proposals, never submits orders."""
import math
from datetime import datetime, timezone
from app.alpaca_opportunities import opportunities

async def run_strategy():
    rows = await opportunities()
    proposals = []
    for row in rows:
        try:
            price = float(row["price"])
            change = float(row["change_pct"])
            volume = float(row["estimated_dollar_volume"])
            if not all(math.isfinite(v) for v in (price, change, volume)):
                continue
            if price <= 0 or change < 1 or volume < 1_000_000:
                continue
            proposals.append({
                "symbol": row["symbol"], "reference_price": price,
                "change_pct": change, "estimated_dollar_volume": volume,
                "stop_reference": round(price * 0.99, 4),
                "target_reference": round(price * 1.02, 4),
                "reason": "Positive daily momentum and liquidity screen",
                "execution_approved": False,
            })
        except (KeyError, TypeError, ValueError):
            continue
    return {"strategy": "alpaca-momentum-v1", "mode": "signals_only",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "proposals": proposals[:5], "orders_placed": 0,
            "live_execution_enabled": False}
