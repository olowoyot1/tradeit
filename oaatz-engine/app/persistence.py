"""PostgreSQL persistence for the paper-trading ledger.

No exchange order/signing methods exist in this module.
"""
import json
import os
from decimal import Decimal
from uuid import UUID
from typing import Any

import psycopg
from psycopg.rows import dict_row


def connect():
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL is required for persistent paper-trading routes")
    return psycopg.connect(dsn, row_factory=dict_row)


def open_position(data: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        with conn.transaction():
            existing = conn.execute(
                "SELECT * FROM paper_positions WHERE client_trade_id = %s",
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
                raise ValueError("Open and realized losses plus this trade would breach the daily loss stop")
            row = conn.execute(
                """INSERT INTO paper_positions (
                    client_trade_id, symbol, dex, side, status, quantity,
                    equity_at_entry, entry_reference_price, entry_fill_price,
                    stop_price, target_price, entry_fee_usd
                ) VALUES (%s,%s,%s,%s,'open',%s,%s,%s,%s,%s,%s,%s)
                RETURNING *""",
                (
                    data["client_trade_id"], data["symbol"], data["dex"], data["side"],
                    data["quantity"], data["equity_usd"], data["entry_reference_price"],
                    data["entry_fill_price"], data["stop_price"], data["target_price"],
                    data["entry_fee_usd"],
                ),
            ).fetchone()
            conn.execute(
                "INSERT INTO paper_trade_events (position_id,event_type,payload) VALUES (%s,'position_opened',%s)",
                (row["id"], json.dumps(data)),
            )
            return _serialize(row)


def close_position(position_id: str, exit_reference_price: float) -> dict[str, Any]:
    with connect() as conn:
        with conn.transaction():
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
            fill = reference * (Decimal("1") - slip if side == "long" else Decimal("1") + slip)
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
                "exit_reference_price": str(reference), "exit_fill_price": str(fill),
                "exit_fee_usd": str(exit_fee), "gross_pnl_usd": str(gross),
                "net_pnl_usd": str(net),
            }
            conn.execute(
                "INSERT INTO paper_trade_events (position_id,event_type,payload) VALUES (%s,'position_closed',%s)",
                (position_id, json.dumps(payload)),
            )
            return _serialize(updated)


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
