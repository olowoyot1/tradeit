"""Read-only stock opportunity screening; no order submission."""
from app.broker_markets import fetch_alpaca_markets

async def opportunities():
    rows = await fetch_alpaca_markets()
    signals = []
    for row in rows:
        price, previous = row.get("mark_price"), row.get("previous_day_price")
        volume = row.get("daily_notional_volume_usd")
        if not price or not previous or not volume or volume < 1_000_000:
            continue
        change = (price / previous - 1) * 100
        if change <= 0:
            continue
        signals.append({
            "symbol": row["coin"], "price": price,
            "previous_close": previous, "change_pct": round(change, 2),
            "estimated_dollar_volume": volume,
            "style": "day_or_swing_watchlist",
            "reason": "Positive change versus prior close; liquidity screen passed",
            "execution_approved": False,
        })
    return sorted(signals, key=lambda x: x["change_pct"], reverse=True)
