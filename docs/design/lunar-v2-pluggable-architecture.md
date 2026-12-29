# `LuNar v2` — Plug-and-Play Multi-Platform × Multi-Playbook Architecture (`#141`)

Canonical design reference for `lib/lunar_v2/`, `config/lunar-playbooks/`, `config/lunar-plugs/`, and `tools/lunar_v2.py`. Adapted from `docs/plans/lunar-v2-pluggable-architecture-2026-12-30.md`.

## 1. Three Decoupled Layers

1. **Layer 1 — `ConnectorAdapter` & `PlatformPolicy` (`lib/lunar_v2/connectors.py`):**
   - `tiktok_dm`: `<=300` chars/bubble, strips emojis/banned glyphs and raw URLs (`.com`/`.ee`/scheme), emits Bio-Link cue + standalone `line_oa_buffer` bubble (`@484hmkqs` or `@mooniex`).
   - `tiktok_comments`: `<=140` chars, strips URLs, `%`/`$`, and banned words `code`/`โค้ด`.
   - `line_oa`: chooses free `line_reply_api_free` when `reply_token` is present and `<55s` fresh, else `chat_line_biz_fallback`.
   - `line_openchat`: strips `https://`/`http://` scheme only, prepends `@mention`, max `3` bubbles.
   - `fb_messenger`, `ig_dm`, `youtube_comments`: webhook envelopes via `SomPongChannelGateway`.
2. **Layer 2 — Safety, Isolation & Routing Kernel (`lib/lunar_v2/kernel.py`, `router.py`, `firewall.py`):**
   - `DebounceBuffer`: `75-90s` typing-settle coalescer per `(plug_id, thread_id)`, emitting at most `1` holding ack on media or multi-bubble burst.
   - Per-plug isolation: dedicated SQLite ledger (`state_dir/ledger_db`) and outside-git `0600` `private.yaml` (`xm_code`, `exness_link`, `line_oa_id`). Static validation rejects duplicate active `cdp_port`, `home_lock_key`, or `ledger_path`, and rejects raw URLs or code-like tokens in YAML.
   - `IntentRouter`: `priority 0` safety preemption > `priority 1+` keyword/regex route > `sticky_active_playbook` > `default` route.
   - `BrandFirewallFilter`: enforces `forbid_handles`, cross-plug `banned_codes`, `%`/`$` rebate promises, playbook `forbidden_terms`, and wraps `lib.care.outbound_facts.evaluate_outbound_facts(..., mode="enforce")` for known `CARE_CHANNELS`. Fails closed to `action="needs_human"`.
3. **Layer 3 — Pluggable Playbooks & Bounded `tool_pack` (`lib/lunar_v2/playbooks.py`, `config/lunar-playbooks/`):**
   - `lunar_ib_closing_v1` (`[partner_lookup_ro, tutorial_video_picker]`) — shared 3–5 turn closing parameterized by `private_vars`.
   - `value_magnet_academy_v1` (`[partner_lookup_ro, academy_grant_ro]`) — free `/dashboard/academy` E-book/Mini-Course + `0.01 lot` `MoonRush V2` / `MoonFlow SMC` unlock.
   - `care_backpay_support_v1` (`[partner_lookup_ro, rebate_audit_ro, run_card_escalate]`) — XM `08:00-11:00 TH` MyWallet rule and missing-money/back-pay escalation.
   - `entertainment_community_v1` (`[]`) — strictly zero broker/IB tools (`ToolPackGuard` raises `PermissionError` on violation).
   - `b2b_sponsor_concierge_v1` (`[run_card_escalate]`) — sponsor/client brief intake escalated to `cos`.

## 2. CLI Surface (`tools/lunar_v2.py`)

```bash
bash scripts/hub/org-python.sh tools/lunar_v2.py list-plugs [--json]
bash scripts/hub/org-python.sh tools/lunar_v2.py validate [--json]
bash scripts/hub/org-python.sh tools/lunar_v2.py route --plug <plug_id> --text "<msg>" [--active-playbook <id>] [--json]
bash scripts/hub/org-python.sh tools/lunar_v2.py simulate --plug <plug_id> --text "<msg>" [--reply-token-age-s N] [--json]
```

## 3. Non-Overlap & Cutover

- Phase 1 (`#141`) lives entirely in `lib/lunar_v2/`, `config/lunar-playbooks/`, `config/lunar-plugs/`, `tools/lunar_v2.py`, `docs/design/lunar-v2-pluggable-architecture.md`, and `tests/test_lunar_v2_pluggable.py`, with zero edits to `#140` files (`config/channels/**`, `lib/channel_registry.py`, `tools/bl_dm/**`, `lib/care/**`).
- Phase 2 wires live `ClaudeFlow`/`SomPongChannelGateway` LINE reply-token-first delivery and `/dashboard/academy` partner unlock.
