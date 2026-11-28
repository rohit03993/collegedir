-- Lists, campaigns, and the saved template body for Admission Setu WhatsApp.
-- Apply this to admission_setu1. It does not change college rows.

ALTER TABLE whatsapp_templates
    ADD COLUMN IF NOT EXISTS components jsonb NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS whatsapp_lists (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS whatsapp_list_members (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    list_id bigint NOT NULL REFERENCES whatsapp_lists (id) ON DELETE CASCADE,
    name text NOT NULL DEFAULT '',
    phone text NOT NULL,
    UNIQUE (list_id, phone)
);

CREATE INDEX IF NOT EXISTS whatsapp_list_members_phone_idx ON whatsapp_list_members (phone);

CREATE TABLE IF NOT EXISTS whatsapp_campaigns (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    template_name text NOT NULL,
    template_language text NOT NULL DEFAULT 'en',
    category text NOT NULL DEFAULT '',
    variables jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS whatsapp_campaign_recipients (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    campaign_id bigint NOT NULL REFERENCES whatsapp_campaigns (id) ON DELETE CASCADE,
    phone text NOT NULL,
    name text NOT NULL DEFAULT '',
    message_id text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'pending',
    error text NOT NULL DEFAULT '',
    sent_at timestamptz
);

CREATE INDEX IF NOT EXISTS whatsapp_campaign_recipients_campaign_idx
    ON whatsapp_campaign_recipients (campaign_id, status);
CREATE INDEX IF NOT EXISTS whatsapp_campaign_recipients_message_idx
    ON whatsapp_campaign_recipients (message_id);
