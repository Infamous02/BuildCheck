-- 002: part prices and business settings for quotes.
-- Safe to re-run (IF NOT EXISTS / ON CONFLICT), and schema.sql already includes it.

ALTER TABLE cpus         ADD COLUMN IF NOT EXISTS price_usd NUMERIC(10,2);
ALTER TABLE motherboards ADD COLUMN IF NOT EXISTS price_usd NUMERIC(10,2);
ALTER TABLE memory_kits  ADD COLUMN IF NOT EXISTS price_usd NUMERIC(10,2);
ALTER TABLE gpus         ADD COLUMN IF NOT EXISTS price_usd NUMERIC(10,2);
ALTER TABLE cases        ADD COLUMN IF NOT EXISTS price_usd NUMERIC(10,2);
ALTER TABLE psus         ADD COLUMN IF NOT EXISTS price_usd NUMERIC(10,2);
ALTER TABLE coolers      ADD COLUMN IF NOT EXISTS price_usd NUMERIC(10,2);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT
);

-- labor_fee_usd and tax_rate are PLACEHOLDERS: set the real values with
--   UPDATE settings SET value = '...' WHERE key = 'labor_fee_usd';
INSERT INTO settings (key, value) VALUES
  ('labor_fee_usd', '150.00'),
  ('tax_rate', '0.0725'),
  ('business_name', 'Twin Creek Digital'),
  ('business_email', 'hunter@twincreekdigital.com'),
  ('quote_valid_days', '7')
ON CONFLICT (key) DO NOTHING;
