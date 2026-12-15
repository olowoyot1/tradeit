"""Transparent, non-executing baseline market research signals."""
from math import log10


def generate_research_signals(markets: list[dict], limit: int = 50) -> list[dict]:
    signals = []
    for market in markets:
        if not market.get("eligible_for_research"):
            continue
        price = market.get("mark_price") or market.get("mid_price")
        previous = market.get("previous_day_price")
        volume = market.get("daily_notional_volume_usd")
        funding = market.get("funding_rate")
        try:
            price, previous, volume, funding = map(float, (price, previous, volume, funding))
        except (TypeError, ValueError):
            continue
        if price <= 0 or previous <= 0 or volume < 1_000_000:
            continue

        change_pct = (price / previous - 1) * 100
        if abs(change_pct) < 1.5:
            continue

        side = "long" if change_pct > 0 else "short"
        funding_adjustment = 5 if (
            (side == "long" and funding <= 0)
            or (side == "short" and funding >= 0)
        ) else (-5 if abs(funding) >= 0.0003 else 0)
        move_score = min(abs(change_pct), 8) * 2
        volume_score = min(log10(max(volume, 1) / 1_000_000) * 4, 8)
        confidence = round(min(90, max(50, 55 + move_score + volume_score + funding_adjustment)))
        reasons = [
            f"24h price move {change_pct:+.2f}%",
            f"24h notional volume ${volume:,.0f}",
            f"funding rate {funding * 100:+.4f}%",
        ]
        if funding_adjustment > 0:
            reasons.append("Funding is not crowded against the momentum direction")
        elif funding_adjustment < 0:
            reasons.append("Funding is elevated against the momentum direction")
        signals.append({
            "signal_id": f"{market.get('dex', 'native')}:{market.get('coin')}:{side}",
            "dex": market.get("dex", "native"),
            "symbol": market.get("coin"),
            "direction": side,
            "signal_type": "momentum_watch",
            "mark_price": price,
            "change_24h_pct": round(change_pct, 4),
            "daily_notional_volume_usd": volume,
            "funding_rate": funding,
            "confidence_score": confidence,
            "reasons": reasons,
            "generated_by": "transparent_rule_engine_v1",
            "status": "research_only",
            "auto_trade_eligible": False,
            "live_execution_enabled": False,
        })
    return sorted(signals, key=lambda item: item["confidence_score"], reverse=True)[:limit]
