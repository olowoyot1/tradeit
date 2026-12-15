CREATE TABLE IF NOT EXISTS market_snapshots (
    dex TEXT NOT NULL,
    coin TEXT NOT NULL,
    mark_price NUMERIC,
    mid_price NUMERIC,
    previous_day_price NUMERIC,
    daily_notional_volume_usd NUMERIC,
    funding_rate NUMERIC,
    open_interest NUMERIC,
    eligible_for_research BOOLEAN NOT NULL DEFAULT FALSE,
    eligibility_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    scanned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dex, coin)
);
CREATE INDEX IF NOT EXISTS market_snapshots_scanned_at_idx ON market_snapshots (scanned_at DESC);
CREATE INDEX IF NOT EXISTS market_snapshots_eligible_idx ON market_snapshots (eligible_for_research, daily_notional_volume_usd DESC);

CREATE TABLE IF NOT EXISTS market_scan_runs (
    id BIGSERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    dex_count INTEGER NOT NULL DEFAULT 0,
    market_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('running','success','partial','failed')),
    errors JSONB NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX IF NOT EXISTS market_scan_runs_started_at_idx ON market_scan_runs (started_at DESC);
