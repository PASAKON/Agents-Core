-- ORG-283133 S2 (PM-20261229-002): optional columns on the existing `letters` table.
-- DO NOT run automatically in this PR. The code in lib/db.py checks column presence
-- and works cleanly both before and after this migration is applied.
--
-- States stored in `delivery_state`:
--   stored -> queued -> received -> read   (monotonic; never higher than proof)
--   failed | expired                       (terminal; never overwrites received/read)
--
-- Existing `status` (pending|delivered|failed|expired) stays for older readers.

ALTER TABLE letters ADD COLUMN IF NOT EXISTS letter_key TEXT;
ALTER TABLE letters ADD COLUMN IF NOT EXISTS delivery_state TEXT;
ALTER TABLE letters ADD COLUMN IF NOT EXISTS queued_at TEXT;
ALTER TABLE letters ADD COLUMN IF NOT EXISTS received_at TEXT;
ALTER TABLE letters ADD COLUMN IF NOT EXISTS read_at TEXT;
ALTER TABLE letters ADD COLUMN IF NOT EXISTS next_retry_at TEXT;
ALTER TABLE letters ADD COLUMN IF NOT EXISTS alerted_at TEXT;
ALTER TABLE letters ADD COLUMN IF NOT EXISTS last_nonce TEXT;

CREATE INDEX IF NOT EXISTS idx_letters_letter_key ON letters(letter_key);
CREATE INDEX IF NOT EXISTS idx_letters_delivery_state ON letters(to_host, delivery_state);
