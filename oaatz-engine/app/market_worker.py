"""Persistent read-only Hyperliquid testnet market scanner.

Run as a separate always-on process:
    python -m app.market_worker

This process only calls public /info endpoints and writes market snapshots to Postgres.
It has no wallet, signing, order, or withdrawal functionality.
"""
import asyncio
import json
import os
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb

from app.main import info, number, settings

INTERVAL = max(30, int(os.getenv("MARKET_SCAN_INTERVAL_SECONDS", "60")))
CONCURRENCY = max(1, min(4, int(os.getenv("MARKET_SCAN_CONCURRENCY", "4"))))


def database_url() -> str:
    value = os.getenv("DATABASE_URL")
    if not value:
        raise RuntimeError("DATABASE_URL is required by the persistent market worker")
    return value


async def scan_once() -> dict:
    started = datetime.now(timezone.utc)
    dex_rows = await info({"type": "perpDexs"})
    dex_names = [""]
    for dex in dex_rows:
        if isinstance(dex, dict) and dex.get("name") and dex["name"] not in dex_names:
            dex_names.append(dex["name"])

    semaphore = asyncio.Semaphore(CONCURRENCY)
    errors: list[dict] = []

    async def scan_dex(dex: str) -> list[dict]:
        async with semaphore:
            payload = {"type": "metaAndAssetCtxs"}
            if dex:
                payload["dex"] = dex
            response = await info(payload)
            if not isinstance(response, list) or len(response) != 2:
                raise ValueError("Unexpected market-data response")
            meta, contexts = response
            universe = meta.get("universe") if isinstance(meta, dict) else None
            if not isinstance(universe, list) or not isinstance(contexts, list) or len(universe) != len(contexts):
                raise ValueError("Market universe/context mismatch")
            output = []
            for asset, ctx in zip(universe, contexts):
                if not isinstance(asset, dict) or not isinstance(ctx, dict) or not asset.get("name"):
                    continue
                price = number(ctx.get("markPx")) or number(ctx.get("midPx"))
                volume = number(ctx.get("dayNtlVlm"))
                funding = number(ctx.get("funding"))
                reasons = []
                if price is None or price <= 0:
                    reasons.append("missing_or_invalid_price")
                if volume is None or volume < settings.min_daily_notional_volume_usd:
                    reasons.append("daily_volume_below_threshold")
                if funding is None:
                    reasons.append("funding_unavailable")
                elif abs(funding) > settings.max_abs_funding_rate:
                    reasons.append("funding_outside_threshold")
                output.append({
                    "dex": dex or "native", "coin": asset["name"],
                    "mark_price": number(ctx.get("markPx")),
                    "mid_price": number(ctx.get("midPx")),
                    "previous_day_price": number(ctx.get("prevDayPx")),
                    "daily_notional_volume_usd": volume,
                    "funding_rate": funding,
                    "open_interest": number(ctx.get("openInterest")),
                    "eligible_for_research": not reasons,
                    "eligibility_reasons": Jsonb(reasons),
                })
            return output

    async def guarded(dex: str):
        try:
            return await scan_dex(dex)
        except Exception as exc:
            errors.append({"dex": dex or "native", "error": str(exc)[:300]})
            return []

    batches = await asyncio.gather(*(guarded(dex) for dex in dex_names))
    rows = [row for batch in batches for row in batch]
    completed = datetime.now(timezone.utc)
    status = "success" if not errors else ("partial" if rows else "failed")

    with psycopg.connect(database_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO market_scan_runs
                   (started_at, completed_at, dex_count, market_count, status, errors)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (started, completed, len(dex_names), len(rows), status, Jsonb(errors)),
            )
            if rows:
                cur.executemany(
                    """INSERT INTO market_snapshots
                       (dex, coin, mark_price, mid_price, previous_day_price,
                        daily_notional_volume_usd, funding_rate, open_interest,
                        eligible_for_research, eligibility_reasons, scanned_at)
                       VALUES (%(dex)s, %(coin)s, %(mark_price)s, %(mid_price)s,
                        %(previous_day_price)s, %(daily_notional_volume_usd)s,
                        %(funding_rate)s, %(open_interest)s, %(eligible_for_research)s,
                        %(eligibility_reasons)s, %(scanned_at)s)
                       ON CONFLICT (dex, coin) DO UPDATE SET
                        mark_price=EXCLUDED.mark_price, mid_price=EXCLUDED.mid_price,
                        previous_day_price=EXCLUDED.previous_day_price,
                        daily_notional_volume_usd=EXCLUDED.daily_notional_volume_usd,
                        funding_rate=EXCLUDED.funding_rate, open_interest=EXCLUDED.open_interest,
                        eligible_for_research=EXCLUDED.eligible_for_research,
                        eligibility_reasons=EXCLUDED.eligibility_reasons,
                        scanned_at=EXCLUDED.scanned_at""",
                    [{**row, "scanned_at": completed} for row in rows],
                )
                cur.execute(
                    "DELETE FROM market_snapshots WHERE scanned_at < NOW() - INTERVAL '7 days'"
                )
    return {"status": status, "dex_count": len(dex_names), "market_count": len(rows), "errors": errors}


async def main() -> None:
    if "api.hyperliquid-testnet.xyz" not in settings.hyperliquid_base_url:
        raise RuntimeError("Market worker is restricted to Hyperliquid testnet")
    while True:
        try:
            result = await scan_once()
            print(json.dumps({"event": "market_scan", **result}), flush=True)
        except Exception as exc:
            print(json.dumps({"event": "market_scan_error", "error": str(exc)[:500]}), flush=True)
        await asyncio.sleep(INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())
