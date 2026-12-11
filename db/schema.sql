CREATE TABLE IF NOT EXISTS accounts (
    id UUID PRIMARY KEY,
    balance_paise BIGINT NOT NULL DEFAULT 0
        CHECK (balance_paise BETWEEN 0 AND 9007199254740991)
);

CREATE TABLE IF NOT EXISTS idempotency_requests (
    key VARCHAR(128) PRIMARY KEY,
    command JSONB NOT NULL,
    status_code SMALLINT NOT NULL DEFAULT 200,
    response JSONB
);

-- Upgrades a database created before refusals were saved; its saved responses are all successes.
ALTER TABLE idempotency_requests ADD COLUMN IF NOT EXISTS status_code SMALLINT NOT NULL DEFAULT 200;
