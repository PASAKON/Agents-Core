-- T003 Phase 1 Measurement: Append-only, idempotent funnel event table (`public.cgo_funnel_events`).
-- MIGRATION FILE ONLY — DO NOT APPLY TO PRODUCTION WITHOUT CTO DB/SECURITY REVIEW & APPROVAL.
-- Target path in repo: `schemas/cgo_funnel_events_t003.sql` (reviewed by CTO Kavin #c93d9ff5).
--
-- Authority:
--   - Q-20261230-1831-6b3c: Phase 1 measurement ONLY (no chat A/B arms, no proactive 0-lot/dormant outreach).
--   - Q-20261230-1854-a1df: Base repair + LINE OA unfollow event capture.
--
-- Spec: /opt/MoonieXHQ/Work/cgo-t003-phase1-funnel-events-spec-2026-12-31.md
--
-- Privacy / Retention / Access-Control Notes (NOT merely "Zero-PII"):
--   - `lead_hash` (`lh_<24hex>`) and `trader_hash` (`th_<24hex>`) are keyed HMAC-SHA256
--     pseudonymous identifiers (Infisical secret `CGO_FUNNEL_HMAC_KEY`, `Agents-Core/prod`).
--     While `CGO_FUNNEL_HMAC_KEY` or source chat/partner tables exist, they remain
--     pseudonymous personal data (re-linkable by an authorized holder of the key), NOT
--     irreversibly anonymous data.
--   - Never store raw usernames, @handles, LINE userIds, emails, phones, raw MT4/MT5 IDs,
--     raw chat text, or dollar/split payout amounts in any column or `props_json`.
--   - Browser-cookie identities (`platform = 'web'`) and chat identities (`tiktok`, `line`)
--     are separate hash domains; never infer a join between them from time proximity.
--   - Channel alias rule (CTO confirmed): `@mooniex`/`@587kfqpt` -> `mooniex`,
--     `@mypasakon` -> `mypasakon`, `@484hmkqs`/`bl`/`blackliquidity` -> `black_liquidity`.
--     Attribute `@mooniex` rows to `mypasakon` ONLY when explicitly tagged
--     (`QPHQ7`, `45775`, `ทองตรุษจีน`, `ชีททอง1`); otherwise keep honest as `mooniex`.
--   - Recommended production retention: review & purge rows older than 24 months (or rotate
--     HMAC key per epoch with a documented key-epoch column before cross-year joins).
--
-- Rollback:
--   DROP TABLE IF EXISTS public.cgo_funnel_events;

CREATE TABLE IF NOT EXISTS public.cgo_funnel_events (
    event_id           BIGSERIAL PRIMARY KEY,
    idempotency_key    TEXT NOT NULL UNIQUE,
    occurred_at_utc    TIMESTAMPTZ NOT NULL,
    recorded_at_utc    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    event_type         TEXT NOT NULL CHECK (event_type IN (
                           'cta_comment_matched',
                           'chat_opened',
                           'linkhub_outbound_clicked',
                           'value_magnet_delivered',
                           'broker_bind_step_sent',
                           'account_number_submitted',
                           'broker_verified_0_lot',
                           'first_lot_traded',
                           'active_30d_heartbeat',
                           'dormant_14d_flagged',
                           'chat_unfollowed'
                       )),
    channel_id         TEXT NOT NULL CHECK (channel_id ~ '^[a-z][a-z0-9_]{1,40}$'),
    platform           TEXT NOT NULL CHECK (platform IN ('tiktok', 'line', 'web', 'partner_api')),
    lead_hash          TEXT CHECK (lead_hash IS NULL OR lead_hash ~ '^lh_[0-9a-f]{24}$'),
    trader_hash        TEXT CHECK (trader_hash IS NULL OR trader_hash ~ '^th_[0-9a-f]{24}$'),
    parent_sub_ib_hash TEXT CHECK (parent_sub_ib_hash IS NULL OR parent_sub_ib_hash ~ '^sh_[0-9a-f]{16}$'),
    video_id           TEXT CHECK (video_id IS NULL OR video_id ~ '^([0-9]{18,20}|[A-Za-z0-9_-]{11})$'),
    ep_code            TEXT,
    keyword_cta        TEXT,
    broker             TEXT CHECK (broker IS NULL OR broker IN ('xm', 'exness')),
    campaign_code      TEXT,
    link_method        TEXT NOT NULL CHECK (link_method IN (
                           'comment_bridge_exact',
                           'comment_handle_7d',
                           'comment_context_exact',
                           'unique_keyword_exact',
                           'shared_magnet_keyword',
                           'explicit_url_or_ref_token',
                           'unattributed_generic',
                           'chat_account_submitted',
                           'webapp_broker_connect',
                           'webapp_direct',
                           'joined_via_account_submitted',
                           'campaign_code_only',
                           'line_webhook_unfollow'
                       )),
    props_json         JSONB NOT NULL DEFAULT '{}'::jsonb
                       CHECK (jsonb_typeof(props_json) = 'object'),
    CONSTRAINT chk_cgo_funnel_has_actor
        CHECK (lead_hash IS NOT NULL OR trader_hash IS NOT NULL),
    CONSTRAINT chk_cgo_funnel_bridge_both
        CHECK (event_type <> 'account_number_submitted'
               OR (lead_hash IS NOT NULL AND trader_hash IS NOT NULL)),
    CONSTRAINT chk_cgo_funnel_unfollow_line
        CHECK (event_type <> 'chat_unfollowed'
               OR (platform = 'line' AND lead_hash IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS idx_cgo_funnel_event_time
    ON public.cgo_funnel_events (event_type, occurred_at_utc DESC);

CREATE INDEX IF NOT EXISTS idx_cgo_funnel_lead_hash
    ON public.cgo_funnel_events (lead_hash, occurred_at_utc)
    WHERE lead_hash IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_cgo_funnel_trader_hash
    ON public.cgo_funnel_events (trader_hash, occurred_at_utc)
    WHERE trader_hash IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_cgo_funnel_video_id
    ON public.cgo_funnel_events (channel_id, video_id, event_type)
    WHERE video_id IS NOT NULL;

-- Least-privilege role template (review & apply manually by CTO — NOT executed here):
-- REVOKE ALL ON TABLE public.cgo_funnel_events FROM PUBLIC;
-- GRANT SELECT ON TABLE public.cgo_funnel_events TO data_analyst;
-- GRANT INSERT, SELECT ON TABLE public.cgo_funnel_events TO cgo_funnel_writer;
-- GRANT USAGE, SELECT ON SEQUENCE public.cgo_funnel_events_event_id_seq TO cgo_funnel_writer;
-- REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.cgo_funnel_events FROM cgo_funnel_writer, data_analyst;
