CREATE TABLE IF NOT EXISTS sync_state (
    pbx_endpoint VARCHAR(255) PRIMARY KEY,
    last_fetched_timestamp TIMESTAMPTZ NOT NULL,
    last_fetched_id VARCHAR(255)
);

CREATE TABLE IF NOT EXISTS raw_cdrs (
    internal_id BIGSERIAL PRIMARY KEY,
    pbx_cdr_id VARCHAR(255) UNIQUE NOT NULL,
    raw_payload JSONB NOT NULL,
    status VARCHAR(50) DEFAULT 'pending',
    error_reason TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    CONSTRAINT raw_cdrs_status_check CHECK (status IN ('pending', 'processed', 'error'))
);

CREATE INDEX IF NOT EXISTS idx_raw_cdrs_status ON raw_cdrs (status);
