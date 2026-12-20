CREATE TABLE IF NOT EXISTS paper_strategy_runs (
    scan_run_id UUID PRIMARY KEY,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    outcome JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS paper_strategy_observations (
    dex TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('long', 'short')),
    reference_price NUMERIC NOT NULL CHECK (reference_price > 0),
    scan_run_id UUID NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (dex, symbol)
);
