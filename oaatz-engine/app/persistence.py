"""PostgreSQL persistence for the paper-trading ledger.

No exchange order/signing methods exist in this module.
"""

import json
import os
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row


def connect():
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise RuntimeError(
            "DATABASE_URL is required for persistent paper-trading routes"
        )
    return psycopg.connect(dsn, row_factory=dict_row)


def _open_position(conn, data: dict[str, Any]) -> dict[str, Any]:
    from app.paper_strategy import MAX_OPEN_POSITIONS

    conn.execute("SELECT pg_advisory_xact_lock(%s)", (724115,))
    open_count = conn.execute(
        "SELECT count(*) AS total FROM paper_positions WHERE status='open'"
    ).fetchone()["total"]
    if int(open_count) >= MAX_OPEN_POSITIONS:
        raise ValueError("Maximum of three concurrent paper positions has been reached")
    existing = conn.execute(
        "SELECT 1 FROM paper_positions WHERE client_trade_id = %s",
        (data["client_trade_id"],),
    ).fetchone()
    if existing:
        raise ValueError("client_trade_id has already been used")
    losses = conn.execute(
        """SELECT COALESCE(SUM(GREATEST(-net_pnl_usd, 0)), 0) AS loss
           FROM paper_positions
           WHERE status = 'closed' AND closed_at::date = CURRENT_DATE"""
    ).fetchone()["loss"]
    open_risk = conn.execute(
        """SELECT COALESCE(SUM(ABS(entry_fill_price - stop_price) * quantity), 0) AS risk
           FROM paper_positions WHERE status = 'open'"""
    ).fetchone()["risk"]
    daily_limit = Decimal(str(data["equity_usd"])) * Decimal("0.01")
    proposed_risk = Decimal(str(data["stop_risk_usd"]))
    if Decimal(str(losses)) + Decimal(str(open_risk)) + proposed_risk > daily_limit:
        raise ValueError(
            "Open and realized losses plus this trade would breach the daily loss stop"
        )
    row = conn.execute(
        """INSERT INTO paper_positions (
            client_trade_id, symbol, dex, side, status, quantity,
            equity_at_entry, entry_reference_price, entry_fill_price,
            stop_price, target_price, entry_fee_usd
        ) VALUES (%s,%s,%s,%s,'open',%s,%s,%s,%s,%s,%s,%s)
        RETURNING *""",
        (
            data["client_trade_id"],
            data["symbol"],
            data["dex"],
            data["side"],
            data["quantity"],
            data["equity_usd"],
            data["entry_reference_price"],
            data["entry_fill_price"],
            data["stop_price"],
            data["target_price"],
            data["entry_fee_usd"],
        ),
    ).fetchone()
    conn.execute(
        "INSERT INTO paper_trade_events (position_id,event_type,payload) VALUES (%s,'position_opened',%s)",
        (row["id"], json.dumps(data)),
    )
    return _serialize(row)


def open_position(data: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn, conn.transaction():
        return _open_position(conn, data)


def _close_position(
    conn, position_id: str, exit_reference_price: float, exit_reason: str | None = None
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM paper_positions WHERE id = %s FOR UPDATE",
        (position_id,),
    ).fetchone()
    if not row:
        raise LookupError("Paper position not found")
    if row["status"] != "open":
        raise ValueError("Paper position is already closed")
    side = row["side"]
    slip = Decimal("0.0005")
    fee_rate = Decimal("0.00035")
    reference = Decimal(str(exit_reference_price))
    fill = reference * (Decimal(1) - slip if side == "long" else Decimal(1) + slip)
    qty = Decimal(row["quantity"])
    entry = Decimal(row["entry_fill_price"])
    gross = qty * (fill - entry) if side == "long" else qty * (entry - fill)
    exit_fee = qty * fill * fee_rate
    net = gross - Decimal(row["entry_fee_usd"]) - exit_fee
    updated = conn.execute(
        """UPDATE paper_positions SET status='closed',
           exit_reference_price=%s, exit_fill_price=%s, exit_fee_usd=%s,
           gross_pnl_usd=%s, net_pnl_usd=%s, closed_at=now()
           WHERE id=%s RETURNING *""",
        (reference, fill, exit_fee, gross, net, position_id),
    ).fetchone()
    payload = {
        "exit_reference_price": str(reference),
        "exit_fill_price": str(fill),
        "exit_fee_usd": str(exit_fee),
        "gross_pnl_usd": str(gross),
        "net_pnl_usd": str(net),
    }
    if exit_reason:
        payload["exit_reason"] = exit_reason
    conn.execute(
        "INSERT INTO paper_trade_events (position_id,event_type,payload) VALUES (%s,'position_closed',%s)",
        (position_id, json.dumps(payload)),
    )
    return _serialize(updated)


def close_position(position_id: str, exit_reference_price: float) -> dict[str, Any]:
    with connect() as conn, conn.transaction():
        return _close_position(conn, position_id, exit_reference_price)


def list_positions(status: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM paper_positions WHERE status=%s ORDER BY opened_at DESC LIMIT 500",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM paper_positions ORDER BY opened_at DESC LIMIT 500"
            ).fetchall()
        return [_serialize(row) for row in rows]


def list_events(position_id: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, position_id, event_type, payload, created_at
               FROM paper_trade_events WHERE position_id=%s ORDER BY id""",
            (position_id,),
        ).fetchall()
        return [_serialize(row) for row in rows]


def process_paper_strategy_scan(
    scan_run_id: str, markets: list[dict], equity_usd: float
) -> dict[str, Any]:
    """Evaluate one successful full scan once; all entries/exits remain ledger-only."""
    from hashlib import sha256

    from app.lifecycle import OpenPaperPositionRequest, prepare_open
    from app.paper_strategy import (
        MAX_ADVERSE_ENTRY_DRIFT_PCT,
        MAX_OPEN_POSITIONS,
        STRATEGY_ID,
        adverse_entry_drift_pct,
        entry_candidates,
        entry_levels,
        exit_reason,
    )

    market_by_key = {
        (str(market.get("dex") or "native"), str(market.get("coin") or "")): market
        for market in markets
        if market.get("coin")
    }
    candidates = {
        (signal["dex"], signal["symbol"]): signal
        for signal in entry_candidates(markets)
        if signal.get("symbol")
    }
    outcome = {
        "strategy_id": STRATEGY_ID,
        "scan_run_id": str(scan_run_id),
        "positions_opened": 0,
        "positions_closed": 0,
        "signals_waiting_for_next_scan": 0,
        "skips": [],
        "mode": "paper",
        "orders_placed": 0,
        "live_execution_enabled": False,
    }

    with connect() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (724115,))
        previous = conn.execute(
            "SELECT outcome FROM paper_strategy_runs WHERE scan_run_id=%s FOR UPDATE",
            (scan_run_id,),
        ).fetchone()
        if previous:
            return _serialize(previous["outcome"])

        positions = conn.execute(
            "SELECT * FROM paper_positions WHERE status='open' ORDER BY opened_at FOR UPDATE"
        ).fetchall()
        for position in positions:
            if not str(position["client_trade_id"]).startswith(f"{STRATEGY_ID}:"):
                continue
            key = (position["dex"], position["symbol"])
            market = market_by_key.get(key)
            if not market:
                continue
            current_price = market.get("mark_price") or market.get("mid_price")
            try:
                current_price = float(current_price)
            except (TypeError, ValueError):
                continue
            reason = exit_reason(position, current_price)
            if reason:
                _close_position(conn, str(position["id"]), current_price, reason)
                outcome["positions_closed"] += 1

        eligible_keys = set(candidates)
        observations = conn.execute(
            "SELECT dex, symbol FROM paper_strategy_observations FOR UPDATE"
        ).fetchall()
        for observation in observations:
            key = (observation["dex"], observation["symbol"])
            if key not in eligible_keys:
                conn.execute(
                    "DELETE FROM paper_strategy_observations WHERE dex=%s AND symbol=%s",
                    key,
                )

        for (dex, symbol), signal in sorted(
            candidates.items(),
            key=lambda item: item[1]["confidence_score"],
            reverse=True,
        ):
            market = market_by_key.get((dex, symbol))
            if not market:
                continue
            current_price = market.get("mark_price") or market.get("mid_price")
            try:
                current_price = float(current_price)
            except (TypeError, ValueError):
                continue
            if current_price <= 0:
                continue

            open_market = conn.execute(
                "SELECT 1 FROM paper_positions WHERE status='open' AND dex=%s AND symbol=%s LIMIT 1",
                (dex, symbol),
            ).fetchone()
            if open_market:
                conn.execute(
                    "DELETE FROM paper_strategy_observations WHERE dex=%s AND symbol=%s",
                    (dex, symbol),
                )
                outcome["skips"].append(
                    {"dex": dex, "symbol": symbol, "reason": "position_already_open"}
                )
                continue

            cooling_down = conn.execute(
                """SELECT 1 FROM paper_positions WHERE status='closed' AND dex=%s AND symbol=%s
                   AND closed_at > now() - interval '30 minutes' LIMIT 1""",
                (dex, symbol),
            ).fetchone()
            if cooling_down:
                conn.execute(
                    "DELETE FROM paper_strategy_observations WHERE dex=%s AND symbol=%s",
                    (dex, symbol),
                )
                outcome["skips"].append(
                    {"dex": dex, "symbol": symbol, "reason": "cooldown"}
                )
                continue

            observation = conn.execute(
                """SELECT direction, reference_price, scan_run_id FROM paper_strategy_observations
                   WHERE dex=%s AND symbol=%s FOR UPDATE""",
                (dex, symbol),
            ).fetchone()
            if observation is None or observation["direction"] != signal["direction"]:
                conn.execute(
                    """INSERT INTO paper_strategy_observations (dex,symbol,direction,reference_price,scan_run_id)
                       VALUES (%s,%s,%s,%s,%s) ON CONFLICT (dex,symbol) DO UPDATE SET
                       direction=EXCLUDED.direction, reference_price=EXCLUDED.reference_price,
                       scan_run_id=EXCLUDED.scan_run_id, observed_at=now()""",
                    (dex, symbol, signal["direction"], current_price, scan_run_id),
                )
                outcome["signals_waiting_for_next_scan"] += 1
                continue
            if str(observation["scan_run_id"]) == str(scan_run_id):
                outcome["signals_waiting_for_next_scan"] += 1
                continue

            drift = adverse_entry_drift_pct(
                float(observation["reference_price"]),
                current_price,
                signal["direction"],
            )
            if drift > MAX_ADVERSE_ENTRY_DRIFT_PCT:
                conn.execute(
                    """UPDATE paper_strategy_observations SET reference_price=%s, scan_run_id=%s,
                       observed_at=now() WHERE dex=%s AND symbol=%s""",
                    (current_price, scan_run_id, dex, symbol),
                )
                outcome["signals_waiting_for_next_scan"] += 1
                outcome["skips"].append(
                    {"dex": dex, "symbol": symbol, "reason": "adverse_entry_drift"}
                )
                continue

            open_count = conn.execute(
                "SELECT count(*) AS total FROM paper_positions WHERE status='open'"
            ).fetchone()["total"]
            if int(open_count) >= MAX_OPEN_POSITIONS:
                conn.execute(
                    """UPDATE paper_strategy_observations SET reference_price=%s, scan_run_id=%s,
                       observed_at=now() WHERE dex=%s AND symbol=%s""",
                    (current_price, scan_run_id, dex, symbol),
                )
                outcome["signals_waiting_for_next_scan"] += 1
                outcome["skips"].append(
                    {"dex": dex, "symbol": symbol, "reason": "max_open_positions"}
                )
                continue

            stop_price, target_price = entry_levels(current_price, signal["direction"])
            stable_key = f"{scan_run_id}|{dex}|{symbol}|{signal['direction']}"
            request = OpenPaperPositionRequest(
                client_trade_id=f"{STRATEGY_ID}:{sha256(stable_key.encode()).hexdigest()}",
                symbol=symbol,
                dex=dex,
                side=signal["direction"],
                entry_price=current_price,
                stop_price=stop_price,
                target_price=target_price,
                equity_usd=equity_usd,
            )
            data = prepare_open(request)
            data["strategy_id"] = STRATEGY_ID
            data["signal_confidence"] = signal["confidence_score"]
            data["signal_change_24h_pct"] = signal["change_24h_pct"]
            data["signal_reference_price"] = observation["reference_price"]
            try:
                _open_position(conn, data)
            except ValueError as exc:
                conn.execute(
                    "DELETE FROM paper_strategy_observations WHERE dex=%s AND symbol=%s",
                    (dex, symbol),
                )
                outcome["skips"].append(
                    {"dex": dex, "symbol": symbol, "reason": str(exc)}
                )
                continue
            conn.execute(
                "DELETE FROM paper_strategy_observations WHERE dex=%s AND symbol=%s",
                (dex, symbol),
            )
            outcome["positions_opened"] += 1

        conn.execute(
            "INSERT INTO paper_strategy_runs (scan_run_id,outcome) VALUES (%s,%s)",
            (scan_run_id, json.dumps(outcome)),
        )
    return outcome


def latest_paper_strategy_run() -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT scan_run_id, processed_at, outcome FROM paper_strategy_runs ORDER BY processed_at DESC LIMIT 1"
        ).fetchone()
    return _serialize(row) if row else None


def _serialize(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _serialize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_serialize(item) for item in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value
