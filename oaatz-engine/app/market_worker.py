"""Always-on, resumable Hyperliquid testnet market scanner worker.

The worker intentionally reuses the same Neon-backed scanner as the Vercel
cron endpoint. This keeps one schema, one checkpoint, and one source of truth.
"""
import asyncio
import json
import os
import time

from app.market_scanner import run_batch, BASE_URL

INTERVAL_SECONDS = max(5, int(os.getenv("MARKET_SCAN_INTERVAL_SECONDS", "10")))


async def main() -> None:
    if "api.hyperliquid-testnet.xyz" not in BASE_URL:
        raise RuntimeError("Market worker is restricted to Hyperliquid testnet.")

    print(json.dumps({
        "event": "worker_started",
        "interval_seconds": INTERVAL_SECONDS,
        "environment": "hyperliquid-testnet",
        "read_only": True,
        "live_execution_enabled": False,
    }), flush=True)

    while True:
        started = time.monotonic()
        try:
            result = await run_batch()
            print(json.dumps({
                "event": "market_scan_batch",
                **result,
            }, default=str), flush=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep worker alive after transient failures
            # Keep the process alive through transient database/network errors.
            print(json.dumps({
                "event": "market_scan_batch_error",
                "error": str(exc)[:500],
                "environment": "hyperliquid-testnet",
                "read_only": True,
            }), flush=True)

        elapsed = time.monotonic() - started
        await asyncio.sleep(max(1, INTERVAL_SECONDS - elapsed))


if __name__ == "__main__":
    asyncio.run(main())
