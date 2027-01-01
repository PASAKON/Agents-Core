# Org-Name-Agnostic Plan (`#197`)

**Status:** Approved by the CTO on 2027-01-01, with the decisions below. Waves 1 to 5 may start.
**Author:** Project Head `CtoDesk` (`project_head-19240a71`)
**Target:** `Agents-Core` (`/opt/MoonieXHQ/Agents/Core`) and `MoonieX-Console` (`/opt/MoonieXHQ/Projects/MoonieX/Console`)
**Due:** 2027-01-05 18:00 TH

## CTO decisions (2027-01-01)

These override the text below where they differ.

1. Option A: `config/org-identity.yaml`.
2. The CEO asked for English role names, so the end state is `use_personas: false`. Waves 1 to 4 keep today's output. One last small PR flips the switch.
3. The same PR sets the relay prefix to `[CEO via COS]` and the page titles to `Console`, with no company name in them. Readers accept the old and the new prefix.
4. A persona stays only as a voice or writing character, never as a label.
5. `MoonieX Poster` is a product name and stays. Customer-facing brands stay.
6. Wave 1 makes `config/org-identity.yaml` the only place to edit a persona. A test fails if `policies/agents.yaml` disagrees with it while both exist.
7. The Discord apps are already named COS and CTO. Wave 2 changes the two display names in code to match.

## Summary

Today the org works through `policies/agents.yaml` for C-level roles, yet human-visible brand and persona names (`MoonieX`, `SomPong`, `Kavin`, plus `Ging` in Console) remain hardcoded in runtime prompts, Discord voice bot names, letter/email sender headers, relay wake tags, PDF headers, CLI help strings, and Console HTML/JS pages.

Two concrete examples of drift found during this audit:
1. `policies/agents.yaml` lists personas for `cto`, `cmo`, `cfo`, `cgo`, `coo`, and `cawo`, while `MoonieX-Console/public/js/run.js:700-704` hardcodes `Kavin`, `Ging`, and `SomPong`, leaves `cfo` and `cgo` empty, and omits `cawo`.
2. `Agents-Core/runners/mac_agent.py` and `Agents-Core/runners/relay_mcp_server.py` duplicate `[CEO via SomPong]` and `"SomPong"` as literals, and `Agents-Core/tools/node_dispatch.py:1520` matches that exact string.

This document records the audit counts with `file:line`, proposes one shared config file as the single source of truth, sets a group-by-group migration order, defines regression tests to block new hardcoded names, and lists what stays out of scope.

---

## 1. Hardcoded Name Inventory

### Reproducibility Scope

Read-only `grep` commands run on live checkouts (no test suites executed):

- `Agents-Core`:
  - `grep -rnE --exclude-dir=__pycache__ 'MoonieX' tools lib runners scripts config` -> **1,107 raw lines** (mostly filesystem paths `/opt/MoonieXHQ/...`, `/Users/gob/MoonieXHQ/...`, repo names, Infisical project names, comments, and `scripts/test_*.py`).
  - `grep -rnE --exclude-dir=__pycache__ 'SomPong' tools lib runners scripts config policies` -> **446 raw lines** (includes `Projects/MoonieX/SomPong`, comments, docstrings, unix user/service references, and `scripts/test_*.py`).
  - `grep -rnE --exclude-dir=__pycache__ 'Kavin' tools lib runners scripts config policies roles` -> **84 text lines** (**57** in `scripts/test_live_sessions.py` and `scripts/test_session_rename.py`; plus 2 binary `.pyc` notices omitted from text count).
  - `grep -rnE 'MoonieX|SomPong|Kavin' roles policies` -> **41 lines** (35 in `roles/`, 6 in `policies/agents.yaml`; `Kavin` and `SomPong` lines overlap the counts above).
  - `tests/` and `docs/` were excluded from runtime totals so historical specs, ADRs, and unit-test fixtures do not inflate migration scope.
- `MoonieX-Console`:
  - `grep -rnE 'MoonieX' src public` -> **106 raw lines** (includes comments, paths, domains, `MoonieX Poster` public site/legal HTML, and internal Console UI).
  - `grep -rnE 'SomPong|Kavin' src public scripts` -> **5 raw lines** (3 internal unix-user/mailbox prefix lines in `src/run/notify.js:129,132,158` + 2 human-visible lines in `public/js/run.js:700,702`).
  - `grep -rnE 'MoonieX' scripts` -> **23 raw lines** (mostly deploy paths/comments; 4 human-visible lines in `scripts/run-mail-sender.mjs` and 4 in `scripts/console-deploy.sh`).
  - Extra persona check `grep -rnE 'Ging|Luca|Hoo Lee Sheet' src public` -> **1 line** (`public/js/run.js:701` for `Ging`).

> Per-term raw counts can match the same line twice when two terms appear together (for example `tools/cos_report_pdf.py:904`). The tables below deduplicate by `file:line` and list **human-visible** surfaces only.

### Counts by Category (Human-Visible Surfaces)

| Category | `Agents-Core` | `MoonieX-Console` | Total |
| --- | ---: | ---: | ---: |
| A. Bot names & voice prompts | 5 | 0 | 5 |
| B. Room names, tab titles, personas & launcher messages | 53 | 3 | 56 |
| C. Letter subjects, sender headers, wake markers & relay prompts | 19 | 4 | 23 |
| D. Cards, reports, alerts, server/WebAuthn banners & CLI help | 30 | 6 | 36 |
| E. Internal web pages / UI strings | 0 | 14 | 14 |
| **Total (in-scope human-visible lines)** | **107** | **27** | **134** |

Separately flagged for product-name decision (not counted in the 134 core org-UI lines above):
- `MoonieX Poster` internal queue mail/alert prefixes in `Agents-Core` (`tools/bl_flow_manager.py:916,1166,1182,1629,1643,2669`, `tools/mooniex_poster.py:213` — **7 lines**).
- `MoonieX Poster` public TikTok app/legal pages in `MoonieX-Console` (`src/tiktok/poster.js`, `public/poster/*`, `public/js/poster-app.js`, `public/legal/tiktok-*.html` — see Section 4).

### 1.1 `Agents-Core` Human-Visible Hits (`file:line`)

#### A. Bot Names & Voice Prompts (5 lines)

| File:Line | Hardcoded Text | Notes |
| --- | --- | --- |
| `tools/discord_voice/floor_lock.mjs:10` | `displayName: 'SomPong (COS)'` | Discord voice bot display name |
| `tools/discord_voice/floor_lock.mjs:11` | `displayName: 'Kavin (CTO)'` | Discord voice bot display name |
| `lib/discord_voice_guard.py:115` | Thai read-only voice prompt containing `MoonieX` | Spoken/system prompt |
| `lib/discord_voice_guard.py:184` | `display_name="SomPong (COS)"` | Python voice guard roster |
| `lib/discord_voice_guard.py:194` | `display_name="Kavin (CTO)"` | Python voice guard roster |

#### B. Room Names, Tab Titles, Personas & Launcher Messages (53 lines)

| File:Line(s) | Hardcoded Text | Notes |
| --- | --- | --- |
| `policies/agents.yaml:21` | `persona: Kavin` | Intended config source today (CTO) |
| `policies/agents.yaml:115` | `persona: SomPong` | Intended config source today (COS; internal key stays `coo`) |
| `tools/live_sessions.py:68` | `ADDRESS_ALIAS = {"coo": "SomPong"}` | Legacy fallback alias |
| `lib/roles.py:41` | `"SomPong (COS) is ONE always-on session..."` | Runtime refusal string |
| `tools/paseo_cos.py:52,61` | `"work of SomPong, the COS"`, `"You are now SomPong, the COS"` | Paseo handover prompts |
| `scripts/paseo/cos.sh:124` | `"You are SomPong, COS #{sid}, the one COS session..."` | Boot prompt |
| `scripts/paseo/cos-codex.py:65` | `"unified SomPong Family Gate"` | Boot prompt |
| `scripts/paseo/cos-agy.py:52` | `"unified SomPong Family Gate"` | Boot prompt |
| `scripts/spawn-cxo.sh:61` | `"SomPong (COS) runs on Contabo only"` | CLI error |
| `scripts/cxo-claude.sh:136,140,226,238,438` | `"SomPong (COS) ..."` | Launcher warnings/errors |
| `scripts/spawn-cos.sh:55,59,66,72,89,100` | `"SomPong already online..."` / errors | Launcher status lines |
| `scripts/sompong-supervise.sh:231,247` | `"SomPong unix user..."` / `"SomPong is up..."` | Operator alerts |
| `roles/cto.md:3,4,6,29,112` | `Kavin` persona, `CTO (Kavin)`, `[CEO via SomPong]` | Role prompt |
| `roles/cto-windows.md:4` | `CTO Main ("🌐 CTO (Kavin)")` | Role prompt |
| `roles/cos.md:1,3,235,273,274` | `COS - SomPong`, `[CEO via SomPong]`, `COS (SomPong)` | Role prompt |
| `roles/project_manager.md:4` | `Owner: COS (coo, SomPong)` | Role prompt |
| `roles/researcher.md:6,34` | `for SomPong`, `MoonieX proprietary repositories` | Role prompt |
| `roles/project_head.md:5` | `(relayed by SomPong)` | Role prompt attribution |
| `roles/cmo.md:38,137,139,159,184` | `MoonieX Poster`, `SomPong`, `[CEO via SomPong]`, `MoonieX HQ` | Role prompt |
| `roles/cgo.md:84,86,104` | `CEO Orders via SomPong`, `[CEO via SomPong]` | Role prompt |
| `roles/cfo.md:78,80,98` | `CEO Orders via SomPong`, `[CEO via SomPong]` | Role prompt |
| `roles/video_editor.md:4` | `MoonieX channels` | Role prompt |
| `roles/ads_manager.md:4` | `MoonieX currently operates...` | Role prompt (also brand) |
| `roles/script_writer.md:4` | `MoonieX's` | Role prompt |
| `roles/content_strategist.md:21` | `sub-brand (MoonieX, ...)` | Role prompt (also brand list) |

Note: `lib/session_names.py`, `tools/paseo_names.py`, and `lib/config.py` already read `display`, `persona`, and `persona_emoji` dynamically from `policies/agents.yaml`. Lines citing `Kavin` or `SomPong` in `tools/live_sessions.py:83,177,180,245,1340`, `tools/rename_service.py:424`, `lib/session_names.py:13,23,160,372,438,466,531`, `lib/config.py:233`, and `tools/paseo_clevel.py:35` are comments/docstrings only.

#### C. Letter Subjects, Sender Headers, Wake Markers & Relay Prompts (19 lines)

| File:Line(s) | Hardcoded Text | Notes |
| --- | --- | --- |
| `runners/mac_agent.py:90` | `RELAY_PREFIX = "[CEO via SomPong]"` | Must stay coupled with `node_dispatch.py:1520` |
| `runners/mac_agent.py:103` | `SECRETARY_WAKE_LABEL = "SomPong"` | Pane marker `[New message from SomPong]` |
| `runners/relay_mcp_server.py:148` | `RELAY_PREFIX = "[CEO via SomPong] "` | Must stay coupled with `node_dispatch.py:1520` |
| `runners/relay_mcp_server.py:192` | `SECRETARY_WAKE_LABEL = "SomPong"` | Pane marker `[New message from SomPong]` |
| `runners/relay_mcp_server.py:464` | `` `[งานนี้มาจาก CEO ผ่าน SomPong · order #{order_id}]` `` | Thai relayed-order footer |
| `tools/session_digest.py:40` | `CEO_RELAY = "[CEO via SomPong"` | Digest prefix match |
| `tools/node_dispatch.py:1520` | `startswith("[CEO via SomPong]")` | Wake-priority match |
| `runners/cos_dispatch.py:673` | `"Letter from the COS (SomPong) - peer C-level letter..."` | Outgoing letter header |
| `tools/advisor_bridge.py:90` | `"MoonieX COS Bridge <run@terminal.mooniex.com>"` | Display name in scope; email domain out of scope |
| `scripts/gmail-notify-auth.py:98,102` | `"[RUN] ทดสอบแจ้งเตือน — MoonieX"`, `"From: MoonieX Run <...>"` | Auth smoke-test email headers |
| `tools/content_intake_wake.py:237` | `"not SomPong"` | Wake prompt text |
| `tools/sompong_agy_fallback.py:320` | `"live SomPong events"` | Fallback handoff prompt |
| `runners/cos_worker.py:224` | `"research worker for MoonieX"` | Worker system prompt |
| `tools/org_mail_baseline.py:55,370` | `SomPong` in `TITLE_ROLE_RE` and report footer | Baseline mail audit |
| `lib/cos_policy.py:68,77,88` | `"SomPong may delegate/respawn/send..."` | Policy refusal messages |

*(Docstring-only hit excluded from count: `tools/send_to_cxo.py:259`.)*

#### D. Cards, Reports, Alerts & Operator-Facing CLI Strings (30 lines)

| File:Line(s) | Hardcoded Text | Notes |
| --- | --- | --- |
| `tools/cos_report_pdf.py:117,120,123,126,127` | `..._MoonieX_Ops.pdf` | Report PDF filenames |
| `tools/cos_report_pdf.py:725,904` | `"COS SomPong"`, `"MoonieX Operations (COS SomPong)"` | Report header & subtitle |
| `tools/sompong_reminders.py:124,135` | `"[SomPong"` query filter | Live todo tag; needs dual-read before changing |
| `tools/ask_run.py:4318` | help text `"(e.g. SomPong)"` | Run card CLI help |
| `tools/footage_catalog.py:192,470` | `"MoonieX Shared Footage Catalog"` | CLI banner & description |
| `tools/channel_video_catalog.py:31` | `"MoonieX Multi-Channel Video Catalog CLI"` | CLI description |
| `tools/yt_jadetally.py:1423` | `"MoonieX channels"` | CLI description |
| `tools/usage_monitor_push.py:660` | `"MoonieX-Console"` | CLI description |
| `tools/advisor_bridge.py:821` | `"MoonieX-Advisor-Bridge"` | CLI description |
| `tools/sompong_agy_fallback.py:599,608,614,619,626,631,635` | `"SomPong ..."` | CLI argparse descriptions |
| `tools/session_diagram.py:203` | `"ทำไม SomPong ..."` | Example task label |
| `tools/care_inbox.py:1402,1599` | `"MoonieX Care ..."` | CLI banner/description (also brand lane) |
| `tools/care_outbox.py:580` | `"MoonieX Care ..."` | CLI description (also brand lane) |
| `tools/bl_dm/cli.py:4258,4279` | `"MoonieX LuNar Agent"` | CLI help (also brand lane) |
| `tools/crm_backfill.py:386` | `"MoonieX Central CRM v1"` | CLI description |

Product-name decision pending (not counted in the 30 lines above):
- `tools/bl_flow_manager.py:916` (`'from_name': 'MoonieX Poster'`), `:1166,1182,1629,1643,2669` (`[MoonieX Poster ...]`), `tools/mooniex_poster.py:213` (`[MoonieX Poster REVISION · ...]`). Keep as product name if `MoonieX Poster` stays the external TikTok app name, or parameterize via `org.display_name` if internal alerts should follow org name.

### 1.2 `MoonieX-Console` Human-Visible Hits (`file:line`)

#### B. Room / Tab / Run UI Sender Labels (3 lines)

| File:Line | Hardcoded Text | Notes |
| --- | --- | --- |
| `public/js/run.js:700` | `cto: { emoji: '👨‍💻', name: 'Kavin' }` | Sender pill |
| `public/js/run.js:701` | `cmo: { emoji: '👩🏻‍🎨', name: 'Ging' }` | Sender pill (`Ging` extra hit) |
| `public/js/run.js:702` | `coo: { emoji: '👨🏽‍💼', name: 'SomPong' }` | Sender pill (`cfo`/`cgo` blank, `cawo` missing) |

#### C. Letter / Email Sender Headers & Subjects (4 lines)

| File:Line | Hardcoded Text | Notes |
| --- | --- | --- |
| `src/notify/ceo.js:196` | `` from_name: `MoonieX ${displayRole(mail.role)}` `` | Outgoing CEO notification email |
| `scripts/run-mail-sender.mjs:37` | `const FROM = { relay_new: 'MoonieX Relay', digest: 'MoonieX Digest' };` | Email sender fallback map |
| `scripts/run-mail-sender.mjs:111` | `return own || FROM[entry.event] || 'MoonieX Run';` | Default email sender name |
| `scripts/run-mail-sender.mjs:127` | `` `Subject: ${encodeWord(String(entry.subject || entry.thread_id || 'MoonieX'))}` `` | Default email subject fallback |

#### D. Server Banner, WebAuthn RP Name & Deploy Descriptions (6 lines)

| File:Line | Hardcoded Text | Notes |
| --- | --- | --- |
| `src/config.js:338` | `rpName: process.env.WEBAUTHN_RP_NAME || 'MoonieX Console'` | Display name only; never change `rpId`/origin |
| `src/server.js:55` | `"[console] MoonieX Console listening on ..."` | Startup log banner |
| `scripts/console-deploy.sh:198,211,356,453` | `Description=... MoonieX Console ...`, `WEBAUTHN_RP_NAME=MoonieX Console` | Systemd unit labels & env template |

#### E. Internal Web Pages / UI Strings (14 lines)

| File:Line | Hardcoded Text | Notes |
| --- | --- | --- |
| `src/maintenance.js:24` | `<title>MoonieX Console — Maintenance</title>` | Maintenance HTML |
| `public/index.html:6` | `<title>MoonieX Console — sessions</title>` | Sessions page |
| `public/chat.html:6` | `<title>MoonieX Console — chat</title>` | Chat page |
| `public/parked.html:6` | `<title>MoonieX Console — parked</title>` | Parked sessions page |
| `public/portfolio.html:6` | `<title>Project · MoonieX Console</title>` | Portfolio page |
| `public/relay.html:6` | `<title>เข้าระบบ — MoonieX Console</title>` | Login relay page |
| `public/run.html:6` | `<title>คำสั่ง — MoonieX Console</title>` | Run inbox page |
| `public/flow.html:6` | `<title>Flow · MoonieX Console</title>` | Flow detail page |
| `public/flows.html:6` | `<title>Flow · MoonieX Console</title>` | Flows list page |
| `public/usage.html:6` | `<title>Usage - MoonieX Console</title>` | Usage page |
| `public/login.html:6,21,24` | `<title>`, `.title`, `.login-brand` (`MoonieX Console` / `mooniex console — login`) | Login page (3 lines) |
| `public/manifest.json:2` | `"name": "MoonieX Console"` | PWA manifest name |

*(Note: `public/run.html:28`, `public/flow.html:27`, and `public/flows.html:24` show `terminal.mooniex.com/...` as static fallback origin text; domains are out of scope, though deriving display text from `location.host` in a separate PR is optional. `public/login.html:55` references `mooniex-webapp /admin`, an app/repo label.)*

---

## 2. Single Config File Proposal

### Recommendation: `config/org-identity.yaml` (plus thin fallback)

Comparing two options:
- **Option A — New `config/org-identity.yaml` (recommended):** Keeps human-visible naming separate from role permissions/models in `policies/agents.yaml`. Both Python (`Agents-Core`) and Node (`MoonieX-Console`, which already configures `agentsCoreDir` in `src/config.js:490`) read one small, strict YAML/JSON-friendly file with zero extra permission surface.
- **Option B — Extend `policies/agents.yaml`:** Reuses an existing file, but mixes org display branding, email sender labels, and wake prefixes into the permission/model registry that gates runtime access.

`policies/agents.yaml` remains authoritative for **role keys, `c_level` roster, models, and permissions**; `config/org-identity.yaml` owns **human-visible display identity** (and Wave 1 moves or mirrors `persona`/`persona_emoji` without changing `coo` internal key or `display: COO` needed by Postgres RLS trigger `deploy/coo-gate/org_coo_role.sql`).

### Proposed Schema (`config/org-identity.yaml`)

```yaml
schema_version: 1

org:
  display_name: "MoonieX"          # used in titles, PDFs, email headers, prompts
  short_name: "MoonieX"            # compact label where width is limited
  console_name: "MoonieX Console"  # UI <title>, manifest, WebAuthn rpName default
  email_from_prefix: "MoonieX"     # e.g. "MoonieX CTO", "MoonieX Run"
  relay_prefix_template: "[CEO via {cos_label}]"
  wake_label_template: "{cos_label}"
  use_personas: true               # false -> pure English role labels (CTO, COS, CMO, ...)

roles:
  ceo:
    ui_label: "CEO"
    persona: ""
    emoji: ""
  cto:
    ui_label: "CTO"
    persona: "Kavin"
    emoji: "👨‍💻"
  cmo:
    ui_label: "CMO"
    persona: "Ging"
    emoji: "👩🏻‍🎨"
  cgo:
    ui_label: "CGO"
    persona: "Hoo Lee Sheet"
    emoji: "👴"
  cfo:
    ui_label: "CFO"
    persona: "Luca"
    emoji: "🧮"
  coo:                             # internal key stays `coo`
    ui_label: "COS"                # human-visible English label
    persona: "SomPong"
    emoji: "👨🏽‍💼"
  cawo:
    ui_label: "CAWO"
    persona: ""
    emoji: ""
  project_head:
    ui_label: "PH"
    persona: ""
    emoji: ""
```

### Runtime Access Pattern

1. **Python (`Agents-Core`)**: Add `lib/org_identity.py` (import-light, same fallback pattern as `lib/roles.py` for PyYAML-less system `python3`).
   - `org_name()` -> `org.display_name` (fallback `"Org"`)
   - `role_ui_label(role)` -> `roles[role].ui_label` (default `role.upper()`, `"coo"` -> `"COS"`)
   - `role_display(role)` -> `f"{persona} ({ui_label})"` when `use_personas` and `persona` is set, else `ui_label`
   - `relay_prefix()` / `wake_label()` -> expanded from `org.relay_prefix_template` / `org.wake_label_template`
   - `lib/config.py`'s `persona_for()` / `persona_emoji_for()` delegate to `lib/org_identity.py` once migrated, so `tools/paseo_names.py` and `lib/session_names.py` require no naming format rewrite.
2. **Node (`MoonieX-Console`)**: Add `src/orgIdentity.js` reading `<agentsCoreDir>/config/org-identity.yaml` (cached at startup, tiny flat-subset parser or existing YAML dependency; safe fallback to English role labels `CTO`/`COS`/`CMO`/`CGO`/`CFO`/`CAWO`/`PH` if file missing).
   - Expose `GET /api/ui/identity` (auth-gated or minimal `{consoleName, roles}` payload for `login.html`/`manifest.json`) and inject `consoleName` into HTML title rendering and `manifest.json`.
   - `src/notify/ceo.js` and `scripts/run-mail-sender.mjs` read `email_from_prefix` and `console_name` from `src/orgIdentity.js`.
   - `public/js/run.js` stops hardcoding `SENDER_LANES` names and uses `/api/ui/identity` (fixing the `cfo`/`cgo`/`cawo` drift in the same step).
3. **Why changing the org name becomes one PR:** Renaming the org or flipping `use_personas: false` edits `config/org-identity.yaml` alone. Existing transcripts and live LungNote filters keep dual-read support during transition.

---

## 3. Group-by-Group Migration Order

Each wave is one small, reversible PR (or paired `Agents-Core` + `MoonieX-Console` PRs). Zero behavior changes when `config/org-identity.yaml` keeps today's values.

| Wave | Repo(s) | Scope | Risk & Rollback |
| --- | --- | --- | --- |
| **Wave 1** | `Agents-Core` | Add `config/org-identity.yaml`, `lib/org_identity.py`, unit tests, and wire `lib/config.py` (`persona_for`, `persona_emoji_for`) to read it (with `policies/agents.yaml` fallback during transition). Add baseline regression test (allow-listing Waves 2-4 files). | Low; pure additive helper with identical default output. |
| **Wave 2** | `Agents-Core` | **Bot & Room/Session Labels:** `tools/discord_voice/floor_lock.mjs`, `lib/discord_voice_guard.py`, `lib/roles.py`, `tools/paseo_cos.py`, `tools/live_sessions.py:68`, `scripts/paseo/cos*.{sh,py}`, `scripts/spawn-*.sh`, `scripts/cxo-claude.sh`, `scripts/sompong-supervise.sh`. | Low-medium; Discord bot names change only when config changes. Check `live_sessions.py` alias dual-read. |
| **Wave 3** | `Agents-Core` | **Letters, Wake Markers & Reports:** `runners/mac_agent.py`, `runners/relay_mcp_server.py`, `tools/session_digest.py`, `tools/node_dispatch.py`, `runners/cos_dispatch.py`, `runners/cos_worker.py`, `tools/content_intake_wake.py`, `tools/sompong_agy_fallback.py`, `tools/advisor_bridge.py`, `scripts/gmail-notify-auth.py`, `lib/cos_policy.py`, `tools/cos_report_pdf.py`, CLI descriptions. | Medium; keep dual-read for legacy `[CEO via SomPong]` and `[SomPong` reminder tag (`tools/sompong_reminders.py:124,135`) until one full cycle passes. |
| **Wave 4** | `MoonieX-Console` | Add `src/orgIdentity.js`, dynamic `manifest.json` + HTML `<title>` injection, `src/config.js:338` (`rpName` default), `src/server.js:55`, `src/maintenance.js:24`, `src/notify/ceo.js:196`, `scripts/run-mail-sender.mjs`, `public/js/run.js:700-704` (reads `/api/ui/identity`). Update `scripts/console-deploy.sh` unit descriptions. | Low; keep WebAuthn `rpId` and origin untouched so passkeys stay valid. |
| **Wave 5** | `Agents-Core` | **Role Prompts & Docs:** Replace hardcoded persona/org/relay strings in `roles/*.md` with role-neutral placeholders or generated snippets (verify `cmo`, `ads_manager`, `content_strategist` where customer brand `MoonieX` is intentional). | Low; prose-only, no code runtime change. |
| **Wave 6 (optional)** | Both | Remove transition fallbacks and `policies/agents.yaml` duplicate persona keys once Wave 1-5 soak cleanly; add CEO decision on `MoonieX Poster` internal alerts (`bl_flow_manager.py`, `mooniex_poster.py`). | Low. |

---

## 4. Regression Tests (Catch New Hardcoded Names)

Follow the existing pattern in `tests/test_c_level_roles.py`:

1. **`Agents-Core/tests/test_org_identity_no_hardcode.py`:**
   - Loads forbidden human-visible literals from `config/org-identity.yaml` (`org.display_name` plus every non-empty `roles.<r>.persona`, so renaming the org updates the lint automatically).
   - Scans runtime code dirs (`tools/`, `lib/`, `runners/`, `scripts/`, `roles/`, excluding `scripts/test_*.py` and `tests/`).
   - Strips comments/docstrings for Python (via `ast` / `tokenize`) and `#` comments for shell, while checking string literals and `.md` prompt lines.
   - Ignores an explicit, documented allow-list of out-of-scope patterns (paths containing `MoonieXHQ`, repo names `PASAKON/MoonieX-*`, `terminal.mooniex.com`, systemd unit names, Infisical project IDs, unix user `sompong`, and customer-brand modules under `tools/care_*`, `lib/care/*`, `tools/bl_dm/*`, `tools/bl_line_oa/*`, `tools/line_group_post.py`, `config/fb_pages.yaml`).
   - Fails CI on any new hardcoded occurrence outside that allow-list, plus a shrinking baseline file for Waves 2-5 so migrated files can never regress.
2. **`Agents-Core/tests/test_org_identity.py`:**
   - Verifies fallback behavior without PyYAML and without `config/org-identity.yaml` (mirrors `test_c_level_roles.py:test_fallback_without_pyyaml`).
   - Verifies `use_personas: false` yields pure English labels (`CTO`, `COS`, `CMO`, `CGO`, `CFO`, `CAWO`, `PH`) and never emits `Kavin`/`SomPong`/`Ging`/`Luca`.
   - Verifies `node_dispatch.py` and `session_digest.py` match the prefix returned by `org_identity.relay_prefix()` rather than a frozen literal.
3. **`MoonieX-Console/test/org-identity.test.js`:**
   - Scans `src/`, `public/*.html`, `public/js/`, and `scripts/run-mail-sender.mjs` (excluding `src/tiktok/`, `public/poster/`, `public/legal/`, `public/js/poster-*.js`, and out-of-scope path/domain/unit patterns) for hardcoded `MoonieX`, `SomPong`, `Kavin`, `Ging`, `Luca`.
   - Verifies `/api/ui/identity` returns all active roles from `config/org-identity.yaml` (fixing `cfo`/`cgo`/`cawo` parity) and falls back cleanly when `agentsCoreDir` lacks the file.
   - Verifies changing `console_name` updates rendered `<title>`, `manifest.json`, and `ceo.js` `from_name` without altering `WEBAUTHN_RP_ID`.

---

## 5. Out of Scope (Do Not Migrate)

The following items must stay unchanged in `#197`:

- **Repository names:** `Agents-Core`, `MoonieX-Console`, `MoonieX-SomPong`, `MoonieX-ClaudeFlow`, `MoonieX-WebApp`, `MoonieX-Option`, `MoonieX-ExpertAdvisor`, `MoonieX-ScreenBooking`, `MoonieX-Bedrock`, `MoonieX-Game`, `MoonieX-ComfyRunpod`, `MoonieX-CookierunBot`, `MoonieX-LineAutomation`, `MoonieX-Scriptable`, `MoonieX-HQ`, `MoonieX-Wikis`, etc.
- **Domains & WebAuthn origins/IDs:** `mooniex.com`, `terminal.mooniex.com`, email domain `@terminal.mooniex.com`, `WEBAUTHN_RP_ID` / origin (changing `rpId` breaks existing passkeys).
- **Filesystem paths & local storage keys:** `/opt/MoonieXHQ/...`, `/Users/gob/MoonieXHQ/...`, `C:\Users\passg\mooniex\...`, `C:\Users\passg\MoonieXHQ\...`, `/etc/mooniex`, `/etc/sompong`, `/run/sompong-coo`, `localStorage` keys (`mooniex_device_id`, `mooniex.project-v4.show`), crypto HKDF info strings (`mooniex-relay-vault-v1`, `mooniex-relay-vault-v1-hmac` in `Console/public/js/vaultCrypto.js:10-11`), Drive root `BACKUP/MoonieX HQ`.
- **Systemd service names, unix users & Infisical project IDs:** `mooniex-*.service`, `sompong-*.service`, unix user/group `sompong` / `secretary`, mailbox prefix `sompong:` (`Console/src/run/notify.js:129,132,158`), Infisical projects (`MoonieX-Console`, `MoonieX-SomPong`, `MoonieX-ClaudeFlow`, etc.), Telegram bot handles (`@SSomPongBot`, `@MoonieXBot`).
- **Internal role key `coo`:** Must remain `coo` across Postgres RLS trigger `deploy/coo-gate/org_coo_role.sql` (`actor LIKE 'COO#%'`), hub tables, locks, and `policies/agents.yaml` (`display: COO`). Only human-visible labels render `COS`.
- **Customer-facing brand names:** `@mooniex`, `MoonieX Officials`, `MoonieX VIP`, `MoonieX TradeTech`, `MoonieX Care`, `น้องมูน`, `MoonieX` brand-isolation blocklists (`tools/bl_line_oa/engine.py`, `tools/bl_dm/offense.py`, `tools/bl_comment_reply.py`, `tools/care_runner.py`), `LuNar` customer persona, and public TikTok app/legal pages for `MoonieX Poster` (`Console/src/tiktok/poster.js`, `Console/public/poster/*`, `Console/public/js/poster-app.js`, `Console/public/legal/tiktok-*.html`).
