-- Sponsor payment proof & cash-basis receipt ledger (`public.sponsor_deals`, `public.sponsor_receipt_counters`).
-- Order: O-20261231-1928-35e6 (CFO Job 3), approved with CTO amendments 1-6 on 2026-12-31.
-- Applied only through scripts/hub/apply-ddl.sh on a CEO Run card. Idempotent.
-- Revenue rule: count sponsor revenue EXCLUSIVELY WHERE status = 'PAID_RECOGNIZED'.
-- Privacy: never store real bank account numbers, client secrets, or public sharing links here.
-- Rollback: DROP TABLE public.sponsor_deals; DROP TABLE public.sponsor_receipt_counters;

BEGIN;

-- Monthly receipt counter: restarts at 0001 each YYYYMM inside the same transaction as PAID_RECOGNIZED.
CREATE TABLE IF NOT EXISTS public.sponsor_receipt_counters (
    month_key  TEXT PRIMARY KEY CHECK (month_key ~ '^[0-9]{6}$'),
    last_no    INTEGER NOT NULL DEFAULT 0 CHECK (last_no >= 0 AND last_no <= 9999),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.sponsor_deals (
    id                 BIGSERIAL PRIMARY KEY,
    quote_no           TEXT NOT NULL UNIQUE CHECK (length(btrim(quote_no)) > 0 AND length(quote_no) <= 64),
    sponsor_label      TEXT NOT NULL CHECK (length(btrim(sponsor_label)) > 0 AND length(sponsor_label) <= 160),
    quoted_amount      NUMERIC(14, 2) NOT NULL CHECK (quoted_amount > 0),
    quoted_currency    TEXT NOT NULL CHECK (quoted_currency IN ('THB', 'USD')),
    status             TEXT NOT NULL DEFAULT 'QUOTED_UNPAID'
                       CHECK (status IN ('QUOTED_UNPAID', 'PROOF_RECEIVED', 'PAID_RECOGNIZED', 'VOIDED')),
    proof_card_id      TEXT UNIQUE,
    proof_confirmed_at TIMESTAMPTZ,
    confirmed_amount   NUMERIC(14, 2) CHECK (confirmed_amount IS NULL OR confirmed_amount > 0),
    wht_amount         NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (wht_amount >= 0),
    confirmed_currency TEXT CHECK (confirmed_currency IS NULL OR confirmed_currency IN ('THB', 'USD')),
    slip_drive_file_id TEXT,
    slip_md5           TEXT CHECK (slip_md5 IS NULL OR slip_md5 ~ '^[0-9a-f]{32}$'),
    slip_sha256        TEXT UNIQUE CHECK (slip_sha256 IS NULL OR slip_sha256 ~ '^[0-9a-f]{64}$'),
    wht50_drive_file_id TEXT,
    wht50_md5          TEXT CHECK (wht50_md5 IS NULL OR wht50_md5 ~ '^[0-9a-f]{32}$'),
    receipt_no         TEXT UNIQUE CHECK (receipt_no IS NULL OR receipt_no ~ '^REC[0-9]{6}[0-9]{4}$'),
    paid_at            TIMESTAMPTZ,
    void_reason        TEXT CHECK (void_reason IS NULL OR length(btrim(void_reason)) <= 300),
    voided_at          TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_sponsor_proof_received CHECK (
        status NOT IN ('PROOF_RECEIVED', 'PAID_RECOGNIZED')
        OR (
            proof_card_id IS NOT NULL
            AND proof_confirmed_at IS NOT NULL
            AND confirmed_amount IS NOT NULL
            AND confirmed_amount > 0
            AND confirmed_currency IS NOT NULL
            AND slip_drive_file_id IS NOT NULL
            AND slip_md5 IS NOT NULL
        )
    ),
    CONSTRAINT chk_sponsor_paid_recognized CHECK (
        status <> 'PAID_RECOGNIZED'
        OR (
            receipt_no IS NOT NULL
            AND paid_at IS NOT NULL
            AND confirmed_currency = quoted_currency
            AND confirmed_amount + wht_amount = quoted_amount
        )
    ),
    CONSTRAINT chk_sponsor_voided CHECK (
        status <> 'VOIDED'
        OR (
            void_reason IS NOT NULL
            AND length(btrim(void_reason)) > 0
            AND voided_at IS NOT NULL
        )
    ),
    CONSTRAINT chk_sponsor_wht50_pair CHECK (
        (wht50_drive_file_id IS NULL) = (wht50_md5 IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_sponsor_deals_status_paid
    ON public.sponsor_deals (status, paid_at);

COMMIT;
