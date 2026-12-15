# OAATZ AI Trading Desk — Read-only Testnet Engine

Read-only Hyperliquid testnet market discovery. No wallet signing, order placement, withdrawals, or live execution are implemented.

Run: pip install -e '.[dev]' then uvicorn app.main:app --reload. Visit /docs, /health and /markets.

The scanner queries public /info data for native perpetuals and each discovered HIP-3 DEX. Eligibility filters are research data-quality gates, not trade signals. The default endpoint is https://api.hyperliquid-testnet.xyz.

Next: verify returned testnet markets, add candle history and explainable research signals, then a paper-trading ledger with fee/slippage assumptions and replay tests. Do not add order placement without a separate design review and explicit authorization.
