-- Templates and inbox for Admission Setu WhatsApp.
-- Apply this to admission_setu1. It does not change college rows.

CREATE TABLE IF NOT EXISTS whatsapp_templates (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    meta_id text NOT NULL DEFAULT '',
    name text NOT NULL,
    language text NOT NULL DEFAULT 'en',
    category text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT '',
    body text NOT NULL DEFAULT '',
    synced_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (name, language)
);

CREATE TABLE IF NOT EXISTS whatsapp_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone text NOT NULL,
    direction text NOT NULL CHECK (direction IN ('in', 'out')),
    kind text NOT NULL DEFAULT 'text',
    body text NOT NULL DEFAULT '',
    template_name text NOT NULL DEFAULT '',
    message_id text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS whatsapp_contacts (
    phone text PRIMARY KEY,
    name text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS whatsapp_messages_phone_idx ON whatsapp_messages (phone, created_at);
CREATE INDEX IF NOT EXISTS whatsapp_messages_meta_idx ON whatsapp_messages (message_id);
