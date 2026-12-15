# OAATZ AI Trading Desk — Testnet Data + Paper Simulator

## Safety boundary

This service reads public Hyperliquid testnet market data and simulates hypothetical trades. It has no wallet signing, order placement, withdrawals, or live execution code. The API explicitly reports `live_execution_enabled: false`.

Do not expose this development API publicly without authentication and request controls. Never put wallet secrets or private keys in this project.

## Run locally

```bash
cd oaatz-engine
python -m pip install -e ".[dev]"
uvicorn app.main:app --reload
```

Useful routes:

- `GET /health` — service and safety status.
- `GET /risk-policy` — configured risk limits.
- `GET /markets` — native perpetuals plus discovered HIP-3 DEX markets.
- `GET /markets?eligible_only=true` — markets passing current research data-quality filters.
- `POST /paper/simulate` — deterministic hypothetical round-trip simulation; never submits an exchange order.
- `GET /docs` — interactive API documentation.

## Paper simulation example

```json
{
  "symbol": "BTC",
  "side": "long",
  "entry_price": 90000,
  "stop_price": 89500,
  "target_price": 91500,
  "exit_price": 91000,
  "equity_usd": 180,
  "daily_realized_loss_usd": 0
}
```

The simulator sizes positions using a 0.25% per-trade risk budget, caps leverage at 2x, enforces a 1% daily loss stop, and estimates adverse slippage and taker fees on both sides. The leverage cap is applied after entry slippage. A simulation response includes estimated quantity, notional, leverage, stop risk, fees, gross P&L, and net P&L.

The simulator currently performs a one-shot round-trip calculation. It does not maintain open positions, persist a trade journal, generate trade signals, or call an AI model. Results are estimates, not fills or performance claims.

## Market discovery

The scanner queries Hyperliquid's public `/info` endpoint. It discovers native perpetuals and HIP-3 DEX names, then queries each DEX sequentially. Transient rate limits and server errors receive bounded retries. Eligibility filters are research data-quality gates, not trade signals or investment recommendations.

The default endpoint is `https://api.hyperliquid-testnet.xyz`. Startup rejects a non-testnet URL.

## Verification

GitHub Actions runs the automated tests, Ruff lint checks, and a read-only connectivity smoke test. The latest verified smoke test discovered 295 HIP-3 DEX entries and 213 native market rows, and validated one sample HIP-3 DEX response. It placed zero orders and made zero withdrawals.

These checks confirm the testnet data interface and simulator logic; they do not validate an AI strategy or guarantee future trading performance.

## Next engineering stages

1. Persist paper positions, fills, and an immutable event journal in PostgreSQL/Neon.
2. Add historical candles and deterministic replay/backtesting with fees and slippage.
3. Add explainable AI research signals with market eligibility and risk gates.
4. Add hybrid approval queues, alerts, monitoring, and a kill switch.
5. Complete a sustained paper-trading evaluation before considering any live execution design.
