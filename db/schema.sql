CREATE TABLE IF NOT EXISTS accounts (
    id UUID PRIMARY KEY,
    balance_paise BIGINT NOT NULL DEFAULT 0
        CHECK (balance_paise BETWEEN 0 AND 9007199254740991)
);

CREATE TABLE IF NOT EXISTS idempotency_requests (
    key VARCHAR(128) PRIMARY KEY,
    command JSONB NOT NULL,
    response JSONB
);
