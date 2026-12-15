import os

import psycopg
from psycopg.rows import dict_row


def latest_snapshot() -> dict:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for cached market snapshots")
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT started_at, completed_at, dex_count, market_count, status, errors
                   FROM market_scan_runs ORDER BY started_at DESC LIMIT 1"""
            )
            run = cur.fetchone()
            if run is None:
                return {"status": "not_scanned", "markets": [], "market_count": 0}
            cur.execute(
                """SELECT dex, coin, mark_price, mid_price, previous_day_price,
                          daily_notional_volume_usd, funding_rate, open_interest,
                          eligible_for_research, eligibility_reasons, scanned_at
                   FROM market_snapshots ORDER BY daily_notional_volume_usd DESC NULLS LAST"""
            )
            markets = cur.fetchall()
    return {
        "environment": "hyperliquid-testnet",
        "read_only": True,
        "live_execution_enabled": False,
        "scan": run,
        "market_count": len(markets),
        "markets": markets,
    }
