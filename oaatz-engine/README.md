# OAATZ AI Trading Desk — Testnet Data + Paper Ledger

## Safety boundary

This service reads market data from Hyperliquid, Binance, Bybit, and Alpaca, and maintains a simulated paper-trading ledger in PostgreSQL. Alpaca API credentials are used only for read-only market data. No broker order endpoints, wallet signing, withdrawals, or live execution are implemented; the API explicitly reports `live_execution_enabled: false`. Automated paper strategy runs are opt-in and remain simulated in the internal ledger; `PAPER_STRATEGY_ENABLED` defaults to `false`. No broker order endpoint is called.

Do not expose this development API publicly without authentication and request controls. Never put wallet secrets or private keys in this project.

## Run locally

```bash
cd oaatz-engine
python -m pip install -e ".[dev]"
uvicorn app.main:app --reload
```

For persistent position and event routes, configure `DATABASE_URL` for a PostgreSQL database such as Neon, then apply the SQL migration:

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/001_paper_ledger.sql
```

No database URL or credentials are stored in this repository. Without `DATABASE_URL`, market-data and one-shot simulation routes still work; persistent ledger routes return HTTP 503.

## Routes

- `GET /health` — service and safety status.
- `GET /risk-policy` — configured risk limits.
- `GET /markets` — Hyperliquid native perpetuals (or a selected HIP-3 DEX via `dex`).
- `GET /broker-markets?broker=hyperliquid|binance|bybit|alpaca` — normalized read-only market data from a selected venue; Alpaca accepts an optional comma-separated `symbols` list (up to 25 tickers).
- `GET /brokers` — supported venues and whether their market-data configuration is present; never returns credentials.
- `GET /markets?eligible_only=true` — Hyperliquid markets passing current research data-quality filters.
- `POST /paper/simulate` — deterministic hypothetical round-trip simulation; never submits an exchange order.
- `POST /paper/positions` — open a persisted simulated position.
- `GET /paper/positions?status=open` — list persisted positions (up to 500).
- `POST /paper/positions/{id}/close` — close a simulated position at a supplied reference price.
- `GET /paper/positions/{id}/events` — read the append-only position event journal.
- `GET /docs` — interactive API documentation.

## Position lifecycle

Opening requires a unique `client_trade_id`, market symbol, side, reference entry, stop, target, and equity. Sizing uses a 0.25% per-trade risk budget and a 2x maximum leverage cap, with adverse entry slippage and an estimated entry fee. The ledger checks today's realized losses plus open stop-risk exposure before accepting another position. The unique client ID prevents duplicate submissions.

Closing applies adverse exit slippage and the estimated exit taker fee, then records gross and net P&L. Each lifecycle change appends an event to `paper_trade_events`; database triggers reject updates and deletes to that event table. Position rows are mutable only to transition from open to closed.

Risk policy: 0.25% risk per trade, 2x max leverage, 1% daily loss stop. Fee (0.00035 per side) and slippage (0.0005 per side) are modeling assumptions, not guaranteed exchange costs or fills. Open positions are not automatically stopped or targeted: this stage records manual simulated closes only.

## Market discovery

The scanner queries Hyperliquid's public `/info` endpoint. It discovers native perpetuals and HIP-3 DEX names, then queries each DEX sequentially. Transient rate limits and server errors receive bounded retries. Eligibility filters are research data-quality gates, not trade signals or investment recommendations.

The default endpoint is `https://api.hyperliquid-testnet.xyz`. Startup rejects a non-testnet URL.

## Verification

GitHub Actions runs automated tests, Ruff lint checks, and a read-only connectivity smoke test. The latest previously verified smoke test discovered 295 HIP-3 DEX entries and 213 native market rows, and validated one sample HIP-3 DEX response. It placed zero orders and made zero withdrawals. The current lifecycle routes require a configured PostgreSQL database for integration testing.

These checks do not validate an AI strategy or guarantee future trading performance.

## Next engineering stages

1. Connect a Neon database and run the migration; add DB-backed integration tests.
2. Add historical candles and deterministic replay/backtesting with fees and slippage.
3. Add explainable AI research signals with market eligibility and risk gates.
4. Add hybrid approval queues, alerts, monitoring, and a kill switch.
5. Complete a sustained paper-trading evaluation before considering any live execution design.

## Vercel deployment

The Vercel project root directory is `oaatz-engine` (configured in Vercel project settings). The FastAPI serverless entry point is `api/index.py`, which exports the application from `app.main`.

The project is pinned to Python 3.12 for Vercel builds. Configure `DATABASE_URL` in Vercel Project Settings before using persistent paper-position routes. Without it, those routes intentionally return HTTP 503; read-only market-data and health routes remain available.

This deployment is an API foundation only. It does not host the separate MagicPath dashboard, run an always-on worker, or enable live exchange execution.


## Live dashboard and persistent market scanner

The FastAPI service now serves the dashboard at `/`. It reads testnet market data from `/markets`, risk policy from `/risk-policy`, and paper positions from the persistent ledger. The dashboard prefers the worker's cached `/market-snapshot` endpoint and falls back to a direct read-only exchange scan if no cached snapshot is available.

### Database setup

1. Create a Neon PostgreSQL database.
2. Apply migrations in order:
   - `migrations/001_paper_ledger.sql`
   - `migrations/002_market_scanner.sql`
   - `migrations/003_paper_strategy.sql`
3. Add `DATABASE_URL` to the Vercel project environment variables for the `tradeit` project. Use the Neon pooled connection string where appropriate. Never commit it to Git or paste it into chat.
4. Redeploy the API.

Until these steps are complete, paper-ledger and cached-snapshot endpoints intentionally return a configuration error rather than pretending persistence is active.

### Persistent market worker

Run the worker as a separate long-lived process (Railway, Render, Fly.io, or another worker host):

```bash
cd oaatz-engine
pip install .
python -m app.market_worker
```

Required environment:
- `DATABASE_URL`: Neon PostgreSQL connection string
- `HYPERLIQUID_BASE_URL=https://api.hyperliquid-testnet.xyz`

Optional:
- `MARKET_SCAN_INTERVAL_SECONDS=300` (minimum 60)
- `MARKET_SCAN_REQUEST_SPACING_SECONDS=0.5` (minimum 0.25; slows the full-universe scan to reduce exchange rate limits)

The worker only reads public Hyperliquid testnet market metadata and writes snapshots. It contains no wallet, order, signing, or withdrawal functionality. The worker must be deployed separately; Vercel serverless functions are not an always-on worker.

### Current boundaries

- Hyperliquid, Binance USD-M, and Bybit linear feeds use their public read-only testnet market-data endpoints. Binance/Bybit testnet rows are excluded from research eligibility because testnet volume and funding are not representative of live liquidity.
- Alpaca uses its IEX stock market-data endpoint and the configured API key/secret only for reads; broker orders are not submitted.
- All paper positions are simulated in the internal ledger. The defined momentum strategy can be enabled for completed scans with `PAPER_STRATEGY_ENABLED=true`; it remains off by default and never submits broker orders.
- Paper-trade routes require migration 001 and `DATABASE_URL`.
- Cached market snapshots require migration 002 and a running worker.
- Direct `/markets` reads one DEX per request (native by default; pass `?dex=DEX_NAME` for a HIP-3 DEX). Full-universe discovery is performed sequentially by the persistent worker to avoid exchange rate limits. `?dex=all` is intentionally rejected on the serverless API.
- No live order execution, wallet signing, or withdrawals are implemented.


### Paper strategy v1

`GET /research/signals` remains a research-only endpoint. The separate `momentum-paper-v1` evaluator consumes successful full-universe snapshots in the persistent worker and can create simulated ledger positions when `PAPER_STRATEGY_ENABLED=true` (default `false`). Set `PAPER_STRATEGY_EQUITY_USD` to the paper account's starting equity; it defaults to `$180`. The status and exact rules are available at `GET /paper/strategy/status`.

- Universe: eligible markets with at least `$1M` daily notional volume and funding inside the existing `±0.10%` gate.
- Entry: existing 24-hour momentum signal with confidence `≥70`; observe it on one full scan, then enter on the next successful scan only if adverse drift is at most `0.25%`.
- Exit: `1%` stop, `2%` target, or a `24-hour` time stop. Stops are checked before targets. Exits use the next observed scan price and model adverse slippage and fees.
- Limits: `0.25%` equity risk per trade, `2×` leverage, at most `3` concurrent ledger positions (including manual positions), 30-minute per-market cooldown, and a `1%` daily loss stop. No averaging down or pyramiding.
- Idempotency: each completed scan is processed once under a database advisory lock; deterministic client trade IDs prevent duplicate entries. Strategy observations and scan outcomes are persisted.

This is a test harness, not a backtested or validated trading edge. Snapshot cadence can leave stop/target touches between scans unobserved. Paper automation is off until explicitly enabled, and `live_execution_enabled` remains false.


## Render always-on market worker

The repository includes a Render Blueprint at the repository root (`render.yaml`). It provisions a separate background worker using the same resumable scanner and Neon tables as the Vercel API. This avoids the legacy one-shot scanner path and prevents the worker from writing to obsolete table names.

### Deploy

1. In Render, create a Blueprint from this GitHub repository and select the root `render.yaml`.
2. Set the worker's `DATABASE_URL` to the same Neon connection string used by the Vercel API. Use the Neon pooled connection string if required by your connection limits. Do not put the value in GitHub or chat.
3. Keep `HYPERLIQUID_BASE_URL` set to `https://api.hyperliquid-testnet.xyz`.
4. Deploy the background worker. The service starts with `python -m app.market_worker`.
5. Verify the Render logs show `worker_started` followed by `market_scan_batch` events. Then verify `/scanner/status` advances and `/market-snapshot` returns saved markets.

The worker processes 12 DEXs per batch, waits approximately 10 seconds between batches, and resumes from the Neon checkpoint. A full pass over roughly 296 DEX entries therefore takes several minutes, depending on API response time and retries. The dashboard polls the API every 15 seconds and displays scanner progress.

The Render background worker uses a paid Starter instance; Render does not provide an always-on background worker on its free web-service tier. Confirm the current price in Render before deploying. This worker remains testnet/read-only and has no exchange order, wallet signing, or withdrawal functionality.

### Important distinction

The dashboard's 15-second refresh is not a promise of tick-by-tick prices. This stage continuously refreshes full-universe market snapshots in batches. A separate WebSocket market-data stream and persisted live-price layer are a later optimization; they should be added only after validating HIP-3 subscription coverage and database write volume.


## Free local worker testing (Windows)

You can run the continuous scanner on your own Windows PC at no hosting cost while keeping the dashboard/API on Vercel and snapshots in Neon.

1. Clone the repository and open PowerShell.
2. Enter the engine folder: `cd tradeit\oaatz-engine`.
3. Run `Set-ExecutionPolicy -Scope Process Bypass` for this PowerShell window only, then run `.\run-local-worker.ps1`.
4. On first run, the script creates `.env.local` from `.env.local.example` and opens it in Notepad. Paste your Neon pooled PostgreSQL connection string after `DATABASE_URL=`, save, and close Notepad. Do not share this value or commit `.env.local`.
5. Run `.\run-local-worker.ps1` again. It creates a Python virtual environment, installs the engine, validates the testnet-only endpoint, and starts the scanner.
6. Keep the PowerShell window and PC awake during the scan. Press Ctrl+C to stop; progress is checkpointed in Neon and can resume when restarted.

The worker processes up to 12 DEX entries per batch and waits 10 seconds between batches by default. It only reads Hyperliquid testnet public market data and writes market snapshots to Neon. It does not place orders, sign transactions, or withdraw funds. A local worker stops when the PC sleeps, loses connectivity, or the process is closed. No Render service is required for this free test setup.
