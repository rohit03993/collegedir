-- WhatsApp login codes for Admission Setu.
-- Apply this to admission_setu1.
-- It adds two tables. It does not change college rows.

CREATE TABLE IF NOT EXISTS whatsapp_settings (
    id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    phone_number_id text NOT NULL DEFAULT '',
    waba_id text NOT NULL DEFAULT '',
    access_token text NOT NULL DEFAULT '',
    app_secret text NOT NULL DEFAULT '',
    verify_token text NOT NULL DEFAULT '',
    template_name text NOT NULL DEFAULT 'login_otp',
    template_language text NOT NULL DEFAULT 'en',
    include_button boolean NOT NULL DEFAULT true,
    updated_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO whatsapp_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS whatsapp_otp (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone text NOT NULL,
    purpose text NOT NULL DEFAULT 'login',
    digest text NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    message_id text,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed', 'used')),
    delivery text,
    error text,
    proof_hash text,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at timestamptz
);

CREATE INDEX IF NOT EXISTS whatsapp_otp_phone_idx ON whatsapp_otp (phone, created_at DESC);
CREATE INDEX IF NOT EXISTS whatsapp_otp_message_idx ON whatsapp_otp (message_id);
