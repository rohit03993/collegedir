-- Public accounts for Admission Setu.
-- A person signs in with a WhatsApp code. Staff keep email and password.
-- Apply this to admission_setu1. It does not change college rows.

CREATE TABLE IF NOT EXISTS accounts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone text NOT NULL UNIQUE,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS account_sessions (
    token text PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS account_sessions_account_idx ON account_sessions (account_id);

CREATE TABLE IF NOT EXISTS account_predictions (
    account_id bigint PRIMARY KEY REFERENCES accounts (id) ON DELETE CASCADE,
    exam text NOT NULL,
    category text NOT NULL,
    gender text NOT NULL,
    home_state text NOT NULL,
    input_type text NOT NULL,
    rank integer,
    percentile numeric,
    marks numeric,
    crl integer,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS account_choices (
    account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    position smallint NOT NULL,
    seat_key text NOT NULL,
    college text NOT NULL,
    slug text NOT NULL DEFAULT '',
    branch text NOT NULL,
    quota text NOT NULL DEFAULT '',
    round_name text NOT NULL DEFAULT '',
    gender text NOT NULL DEFAULT '',
    opening_rank integer,
    closing_rank integer,
    chance text NOT NULL DEFAULT '',
    PRIMARY KEY (account_id, seat_key)
);

ALTER TABLE staff ADD COLUMN IF NOT EXISTS phone text NOT NULL DEFAULT '';

CREATE UNIQUE INDEX IF NOT EXISTS staff_phone_idx ON staff (phone) WHERE phone <> '';
