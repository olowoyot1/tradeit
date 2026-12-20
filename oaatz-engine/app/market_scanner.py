"""Resumable, read-only Hyperliquid testnet market scanner for Vercel Cron."""

import asyncio
import json
import os
from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
from psycopg.rows import dict_row

BASE_URL = os.getenv(
    "HYPERLIQUID_BASE_URL", "https://api.hyperliquid-testnet.xyz"
).rstrip("/")
if "api.hyperliquid-testnet.xyz" not in BASE_URL:
    raise RuntimeError("Market scanner is restricted to Hyperliquid testnet.")
BATCH_SIZE = max(1, min(int(os.getenv("MARKET_SCAN_BATCH_SIZE", "12")), 12))
REQUEST_SPACING = max(
    0.25, float(os.getenv("MARKET_SCAN_REQUEST_SPACING_SECONDS", "0.35"))
)
TIMEOUT = min(max(float(os.getenv("HTTP_TIMEOUT_SECONDS", "4")), 2), 4)


def db():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is required for the market scanner.")
    return psycopg.connect(url, row_factory=dict_row)


MAX_REQUEST_ATTEMPTS = max(
    1, min(int(os.getenv("MARKET_SCAN_MAX_REQUEST_ATTEMPTS", "4")), 6)
)
RETRY_BASE_SECONDS = max(
    0.25, min(float(os.getenv("MARKET_SCAN_RETRY_BASE_SECONDS", "0.75")), 5.0)
)


def is_retryable_request_error(exc: Exception) -> bool:
    """Retry transient network failures and temporary upstream HTTP responses only."""
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {
        408,
        425,
        429,
        500,
        502,
        503,
        504,
    }


async def info(client: httpx.AsyncClient, payload: dict[str, Any]):
    """Fetch Hyperliquid info with bounded retries for transient network/API failures."""
    for attempt in range(MAX_REQUEST_ATTEMPTS):
        response = None
        try:
            response = await client.post(BASE_URL + "/info", json=payload)
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            if (
                not is_retryable_request_error(exc)
                or attempt + 1 >= MAX_REQUEST_ATTEMPTS
            ):
                raise
            retry_after = (
                response.headers.get("Retry-After") if response is not None else None
            )
            try:
                delay = (
                    min(float(retry_after), 10.0)
                    if retry_after
                    else RETRY_BASE_SECONDS * (2**attempt)
                )
            except ValueError:
                delay = RETRY_BASE_SECONDS * (2**attempt)
            await asyncio.sleep(delay)


def dex_names(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise TypeError("Unexpected perpDexs response")
    names = [""]
    for item in value:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            name = item["name"].strip()
            if name and name not in names:
                names.append(name)
    return names


def market_rows(dex: str, result: Any) -> list[dict]:
    if not isinstance(result, list) or len(result) != 2:
        raise ValueError(f"Unexpected market response for {dex or 'native'}")
    meta, contexts = result
    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("universe"), list)
        or not isinstance(contexts, list)
    ):
        raise TypeError(f"Malformed market response for {dex or 'native'}")
    if len(meta["universe"]) != len(contexts):
        raise ValueError(f"Market/context count mismatch for {dex or 'native'}")
    rows = []
    for asset, ctx in zip(meta["universe"], contexts):
        if not isinstance(asset, dict) or not isinstance(ctx, dict):
            continue

        def num(key, context=ctx):
            try:
                return float(context[key]) if context.get(key) is not None else None
            except (TypeError, ValueError):
                return None

        price = num("markPx") or num("midPx")
        volume = num("dayNtlVlm")
        funding = num("funding")
        reasons = []
        if not asset.get("name"):
            reasons.append("missing_market_symbol")
        if price is None or price <= 0:
            reasons.append("missing_or_invalid_price")
        if volume is None or volume < 1_000_000:
            reasons.append("daily_volume_below_threshold")
        if funding is None:
            reasons.append("funding_unavailable")
        elif abs(funding) > 0.001:
            reasons.append("funding_outside_threshold")
        rows.append(
            {
                "dex": dex or "native",
                "coin": asset.get("name"),
                "mark_price": num("markPx"),
                "mid_price": num("midPx"),
                "previous_day_price": num("prevDayPx"),
                "daily_notional_volume_usd": volume,
                "funding_rate": funding,
                "open_interest": num("openInterest"),
                "eligible_for_research": not reasons,
                "eligibility_reasons": reasons,
            }
        )
    return rows


async def run_batch() -> dict:
    """Process one bounded DEX batch; DB advisory lock prevents overlapping cron runs."""
    conn = db()
    lock_id = 724113
    try:
        conn.execute("SELECT pg_advisory_lock(%s)", (lock_id,))
        state = conn.execute(
            "SELECT * FROM oaatz_market_scan_state WHERE id=1 FOR UPDATE"
        ).fetchone()
        if (
            not state
            or not state["run_id"]
            or state["status"] in ("complete", "partial")
        ):
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                names = dex_names(await info(client, {"type": "perpDexs"}))
            run = conn.execute(
                """INSERT INTO oaatz_market_scan_runs (status, dex_count, market_count, errors)
                   VALUES ('running', %s, 0, '[]'::jsonb) RETURNING id""",
                (len(names),),
            ).fetchone()
            conn.execute(
                """INSERT INTO oaatz_market_scan_state (id, run_id, dex_names, next_index, status)
                   VALUES (1, %s, %s, 0, 'running')
                   ON CONFLICT (id) DO UPDATE SET run_id=EXCLUDED.run_id,
                   dex_names=EXCLUDED.dex_names, next_index=0, status='running', errors='[]'::jsonb, updated_at=now()""",
                (run["id"], json.dumps(names)),
            )
            conn.commit()
            state = conn.execute(
                "SELECT * FROM oaatz_market_scan_state WHERE id=1 FOR UPDATE"
            ).fetchone()
        # End the implicit read transaction before opening per-DEX write transactions.
        # Otherwise nested transaction contexts become savepoints and conn.close()
        # rolls back the entire batch, leaving next_index stuck at zero.
        conn.commit()
        names = state["dex_names"]
        if isinstance(names, str):
            names = json.loads(names)
        start = int(state["next_index"])
        end = min(start + BATCH_SIZE, len(names))
        errors = []
        market_count = 0
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            for index in range(start, end):
                dex = names[index]
                try:
                    payload = {"type": "metaAndAssetCtxs"}
                    if dex:
                        payload["dex"] = dex
                    rows = market_rows(dex, await info(client, payload))
                    with conn.transaction(), conn.cursor() as cursor:
                        cursor.executemany(
                            """INSERT INTO oaatz_market_snapshots
                                   (run_id,dex,coin,mark_price,mid_price,previous_day_price,
                                    daily_notional_volume_usd,funding_rate,open_interest,
                                    eligible_for_research,eligibility_reasons)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                                   ON CONFLICT (run_id,dex,coin) DO UPDATE SET
                                   mark_price=EXCLUDED.mark_price, mid_price=EXCLUDED.mid_price,
                                   previous_day_price=EXCLUDED.previous_day_price,
                                   daily_notional_volume_usd=EXCLUDED.daily_notional_volume_usd,
                                   funding_rate=EXCLUDED.funding_rate, open_interest=EXCLUDED.open_interest,
                                   eligible_for_research=EXCLUDED.eligible_for_research,
                                   eligibility_reasons=EXCLUDED.eligibility_reasons, scanned_at=now()""",
                            [
                                (
                                    state["run_id"],
                                    r["dex"],
                                    r["coin"],
                                    r["mark_price"],
                                    r["mid_price"],
                                    r["previous_day_price"],
                                    r["daily_notional_volume_usd"],
                                    r["funding_rate"],
                                    r["open_interest"],
                                    r["eligible_for_research"],
                                    json.dumps(r["eligibility_reasons"]),
                                )
                                for r in rows
                            ],
                        )
                    market_count += len(rows)
                except Exception as exc:  # noqa: BLE001 - record a per-DEX failure and continue the scan
                    errors.append(
                        {
                            "dex": dex or "native",
                            "error": f"{type(exc).__name__}: {exc}"[:500],
                        }
                    )
                if index + 1 < end:
                    await asyncio.sleep(REQUEST_SPACING)
        next_index = end
        finished = next_index >= len(names)
        prior_errors = state.get("errors") or []
        if isinstance(prior_errors, str):
            prior_errors = json.loads(prior_errors)
        all_errors = prior_errors + errors
        with conn.transaction():
            conn.execute(
                """UPDATE oaatz_market_scan_state SET next_index=%s, status=%s, errors=%s,
                   updated_at=now() WHERE id=1""",
                (
                    next_index,
                    "complete"
                    if finished and not all_errors
                    else "partial"
                    if finished
                    else "running",
                    json.dumps(all_errors),
                ),
            )
            conn.execute(
                """UPDATE oaatz_market_scan_runs SET market_count=(
                       SELECT count(*) FROM oaatz_market_snapshots WHERE run_id=%s
                   ), errors=%s, status=%s, completed_at=%s WHERE id=%s""",
                (
                    state["run_id"],
                    json.dumps(all_errors),
                    ("complete" if not all_errors else "partial")
                    if finished
                    else "running",
                    datetime.now(UTC) if finished else None,
                    state["run_id"],
                ),
            )
        result = {
            "status": "complete"
            if finished and not all_errors
            else "partial"
            if finished
            else "running",
            "run_id": str(state["run_id"]),
            "dex_count": len(names),
            "processed_this_batch": end - start,
            "processed_total": next_index,
            "market_count_this_batch": market_count,
            "errors_this_batch": errors,
            "next_index": next_index,
            "batch_size": BATCH_SIZE,
            "environment": "hyperliquid-testnet",
            "read_only": True,
            "orders_placed": 0,
            "live_execution_enabled": False,
        }
        if finished and not all_errors:
            from app.paper_strategy import configured_equity, strategy_enabled

            if strategy_enabled():
                try:
                    from app import market_store, persistence

                    snapshot = market_store.latest_snapshot()
                    if snapshot.get("scan", {}).get("id") != str(state["run_id"]):
                        result["paper_strategy"] = {
                            "status": "skipped",
                            "reason": "completed scan snapshot is not latest",
                        }
                    else:
                        result["paper_strategy"] = (
                            persistence.process_paper_strategy_scan(
                                str(state["run_id"]),
                                snapshot.get("markets", []),
                                configured_equity(),
                            )
                        )
                except Exception as exc:  # noqa: BLE001 - report paper-processing failure without changing scan state
                    result["paper_strategy"] = {
                        "status": "error",
                        "message": str(exc)[:300],
                    }
            else:
                result["paper_strategy"] = {"status": "disabled", "orders_placed": 0}
        return result
    finally:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))
        finally:
            conn.close()
