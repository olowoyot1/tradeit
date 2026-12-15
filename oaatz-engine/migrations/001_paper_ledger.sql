CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS paper_positions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_trade_id TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    dex TEXT NOT NULL DEFAULT 'native',
    side TEXT NOT NULL CHECK (side IN ('long', 'short')),
    status TEXT NOT NULL CHECK (status IN ('open', 'closed')),
    quantity NUMERIC(30, 12) NOT NULL CHECK (quantity > 0),
    equity_at_entry NUMERIC(24, 8) NOT NULL CHECK (equity_at_entry > 0),
    entry_reference_price NUMERIC(30, 12) NOT NULL,
    entry_fill_price NUMERIC(30, 12) NOT NULL,
    stop_price NUMERIC(30, 12) NOT NULL,
    target_price NUMERIC(30, 12) NOT NULL,
    exit_reference_price NUMERIC(30, 12),
    exit_fill_price NUMERIC(30, 12),
    entry_fee_usd NUMERIC(24, 8) NOT NULL,
    exit_fee_usd NUMERIC(24, 8),
    gross_pnl_usd NUMERIC(24, 8),
    net_pnl_usd NUMERIC(24, 8),
    opened_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS paper_positions_status_opened_idx
    ON paper_positions (status, opened_at DESC);
CREATE INDEX IF NOT EXISTS paper_positions_symbol_opened_idx
    ON paper_positions (symbol, opened_at DESC);

CREATE TABLE IF NOT EXISTS paper_trade_events (
    id BIGSERIAL PRIMARY KEY,
    position_id UUID NOT NULL REFERENCES paper_positions(id),
    event_type TEXT NOT NULL CHECK (event_type IN ('position_opened', 'position_closed')),
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS paper_trade_events_position_idx
    ON paper_trade_events (position_id, created_at);

CREATE OR REPLACE FUNCTION reject_paper_event_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'paper_trade_events is append-only';
END;
$$;

DROP TRIGGER IF EXISTS paper_trade_events_no_update ON paper_trade_events;
CREATE TRIGGER paper_trade_events_no_update
    BEFORE UPDATE OR DELETE ON paper_trade_events
    FOR EACH ROW EXECUTE FUNCTION reject_paper_event_mutation();
