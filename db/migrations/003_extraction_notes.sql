-- 003: reviewer notes and per-field evidence for extracted records.
--   extraction_notes  conditional/ambiguous specs from the manual ("M.2_2 disables SATA 5/6"),
--                     low-confidence fields and extractor problems, one per line
--   evidence          {"column": {"page": 7, "evidence": "...", "confidence": 1.0}, ...}
--                     so the review page and the builder can cite the source page
-- Join tables also get created_at so the review queue can show when they arrived.
-- Safe to re-run, and schema.sql already includes it.

ALTER TABLE cpus         ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE motherboards ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE memory_kits  ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE gpus         ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE cases        ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE psus         ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE coolers      ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE board_cpu_support ADD COLUMN IF NOT EXISTS extraction_notes TEXT;
ALTER TABLE board_qvl         ADD COLUMN IF NOT EXISTS extraction_notes TEXT;

ALTER TABLE cpus         ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE motherboards ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE memory_kits  ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE gpus         ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE cases        ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE psus         ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE coolers      ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE board_cpu_support ADD COLUMN IF NOT EXISTS evidence JSONB;
ALTER TABLE board_qvl         ADD COLUMN IF NOT EXISTS evidence JSONB;

ALTER TABLE board_cpu_support ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE board_qvl         ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now();
