-- Resumable, idempotent scanner state and per-run market snapshots.
CREATE TABLE IF NOT EXISTS oaatz_market_scan_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    dex_count INTEGER NOT NULL DEFAULT 0,
    market_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('running','complete','partial','failed')),
    errors JSONB NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX IF NOT EXISTS oaatz_market_scan_runs_started_idx
    ON oaatz_market_scan_runs (started_at DESC);

CREATE TABLE IF NOT EXISTS oaatz_market_snapshots (
    id BIGSERIAL PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES oaatz_market_scan_runs(id) ON DELETE CASCADE,
    dex TEXT NOT NULL,
    coin TEXT NOT NULL,
    mark_price NUMERIC(30,12),
    mid_price NUMERIC(30,12),
    previous_day_price NUMERIC(30,12),
    daily_notional_volume_usd NUMERIC(30,8),
    funding_rate NUMERIC(30,16),
    open_interest NUMERIC(30,12),
    eligible_for_research BOOLEAN NOT NULL DEFAULT false,
    eligibility_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    scanned_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id,dex,coin)
);
CREATE INDEX IF NOT EXISTS oaatz_market_snapshots_run_volume_idx
    ON oaatz_market_snapshots (run_id,daily_notional_volume_usd DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS oaatz_market_snapshots_dex_coin_idx
    ON oaatz_market_snapshots (dex,coin);

CREATE TABLE IF NOT EXISTS oaatz_market_scan_state (
    id SMALLINT PRIMARY KEY CHECK (id=1),
    run_id UUID REFERENCES oaatz_market_scan_runs(id),
    dex_names JSONB NOT NULL DEFAULT '[]'::jsonb,
    next_index INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (status IN ('not_started','running','complete','partial','failed')),
    errors JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO oaatz_market_scan_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
