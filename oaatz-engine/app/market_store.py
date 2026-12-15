"""Read the latest resumable scanner run from Neon."""
import os
import psycopg
from psycopg.rows import dict_row


def latest_snapshot() -> dict:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for cached market snapshots")
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        run = conn.execute(
            """SELECT id, started_at, completed_at, dex_count, market_count, status, errors
               FROM oaatz_market_scan_runs ORDER BY started_at DESC LIMIT 1"""
        ).fetchone()
        if run is None:
            return {"status": "not_scanned", "markets": [], "market_count": 0}
        markets = conn.execute(
            """SELECT dex, coin, mark_price, mid_price, previous_day_price,
                      daily_notional_volume_usd, funding_rate, open_interest,
                      eligible_for_research, eligibility_reasons, scanned_at
               FROM oaatz_market_snapshots WHERE run_id=%s
               ORDER BY daily_notional_volume_usd DESC NULLS LAST""",
            (run["id"],),
        ).fetchall()
        run["id"] = str(run["id"])
    return {
        "environment": "hyperliquid-testnet", "read_only": True,
        "live_execution_enabled": False, "scan": run,
        "market_count": len(markets), "markets": markets,
    }


def scanner_status() -> dict:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for scanner status")
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        state = conn.execute(
            """SELECT run_id, jsonb_array_length(dex_names) AS dex_count,
                      next_index, status, errors, updated_at
               FROM oaatz_market_scan_state WHERE id=1"""
        ).fetchone()
    if not state:
        return {"status": "not_started", "processed": 0, "dex_count": 0}
    state["run_id"] = str(state["run_id"]) if state["run_id"] else None
    return {**state, "environment": "hyperliquid-testnet", "read_only": True,
            "live_execution_enabled": False}
