# Shadow Tab Model Groups — Design (Step 1)

Owner: PH CtoTools (`#42d94121`) · Reviewer: CTO (`cto-c93d9ff5`) · Branch: `ph/shadow-model-groups`.
CEO (26 Dec ~03:00 TH): *"ทั้งหมดจะมี 6 ช่อง ของแต่ละ platform และของแต่ละเครื่อง รวมทั้งหมด เป็น 9 ช่อง"* · *"อันไหนเลือกไม่ได้ ไม่ต้องขึ้น"*.

## Goal

Nine model groups in Contabo Paseo's model sheet (Claude, Codex, AGY × 🌐 Contabo, 💻 Mac, 🖥️ Win):

| Machine | Claude | Codex | AGY | Implementation |
|---|---|---|---|---|
| 🌐 Contabo | `claude` (`🌐 Claude`) | `codex` (`🌐 Codex`) | `antigravity` (`🌐 AGY`) | Existing native providers; labels set in `config.json` |
| 💻 Mac | `mac-claude` (`💻 Mac Claude`) | `mac-codex` (`💻 Mac Codex`) | `mac-agy` (`💻 Mac AGY`) | Shared ACP connector (`shadow-acp.py`); `mac-agy` replaces `shadow-bl` |
| 🖥️ Win | `win-claude` (`🖥️ Win Claude`) | `win-codex` (`🖥️ Win Codex`) | `win-agy` (`🖥️ Win AGY`) | Same shape; **not enabled** until winbox has a Paseo room |

Rules: one shared group per `(machine, family)` (room id belongs to the tab, never to the group); unavailable engines and models are hidden; model names match Paseo verbatim; effort stays separate in Paseo's thinking select.

## 1. Model List, Model Change & Mac Offline

- **Where the real list comes from:** the remote host's Paseo (`paseo provider models <provider> --thinking --json`, same shape `tools/paseo_ph.py:thinking()` already parses).
- **Keeping to one new mesh verb:** `shadow_read` (already on Mac) returns optional provider metadata (`available_models` with `id`, `name`, `thinking_options`, plus the room's current `provider`, `model`, `effort`) so we do not add a second read verb. `shadow-acp.py` caches the last answer at `state/shadow-tab/models-<host>-<family>.json` (mode `0600`) only for diagnostics, not for faking availability.
- **Listing & changing models in ACP (`configOptions`):**
  - On `session/new` and `session/load`, `shadow-acp.py` returns `configOptions` selects with categories `"model"` and `"thought_level"` for that `(host, family)` and the room's current selection (never changing the Mac on open/load/reload).
  - On `session/set_config_option` (`configId` in `{"model", "thought_level"}`), `shadow-acp.py` checks the value against the live model list, rejects unknowns with JSON-RPC `-32602`, and calls `mesh.dispatch(host, "shadow_set_model", room_id, family, model_id, effort)`.
  - `shadow-acp.py` remains zero-model (0 tokens); it never spawns `claude`, `codex`, or `agy`.
- **When the Mac is off or an engine is unavailable:**
  - If `shadow_read` fails (`MeshConnectFailed` / `MeshUnreachable`), `shadow-acp.py` answers the catalog / `session/new` / `session/load` request with a **JSON-RPC error** (`code: -32001`, saying the Mac is off), not an empty list.
  - A group is added to `config.json` only when that engine works on that machine.

## 2. Per-Tab Room ID & Tabs With No Allowed Room

- **No room id in `config.json`:** the shared provider runs `shadow-acp.py --host <mac|winbox> --family <claude|codex|agy>`.
- **How the room id reaches the connector per tab (in order):**
  1. Primary: read the Contabo tab's binding record `state/shadow-tab/tabs/<PASEO_AGENT_ID>.json` (`{"host": "mac", "room_id": "578274eb"}`) written when the shadow tab is created.
  2. Fallback (if Paseo does not pass `PASEO_AGENT_ID` to ACP children): resolve the `cwd` passed in `session/new` / `session/load` against `state/shadow-tab/rooms/<room_id>/`.
  - A room id typed inside a prompt is **always ignored**. Every resolved id is re-checked against `config/shadow-rooms.yaml` (currently only `578274eb`).
- **Tab with no allowed room:** `shadow-acp.py` never contacts the Mac, exposes no models (`[]`), replies with one Thai line (`แท็ปนี้ยังไม่ได้ผูกกับห้องบน Mac ที่อนุญาต จึงไม่ส่งข้อความ`), and ends the turn (`stopReason: "end_turn"`).
- **`tools/paseo_ph.py:_is_shadow_tab` (PR #1151):** extend to accept the shared form `[venv/python, shadow-acp.py, "--host", <mac|winbox>, "--family", <claude|codex|agy>]` alongside the existing `--room <8-hex>` form during rollout, still allowing only keys `{"extends", "label", "command"}` (no `env`, no extra flags).

## 3. Switching a Tab Between Groups — Replay Safety

- **Does Paseo replay old chat?** **Yes.** Already measured in this repo:
  - `scripts/paseo/ORG-ADAPTER.md`: on AI switch, Paseo replays the tail of the chat (80 rows / 100,000 chars).
  - `scripts/paseo/coo-agy.py:35`: `HISTORY = "<chat-history-summary>"` marks the replayed block before the first message.
- **Invariant:** replayed history from a tab switch (`Mac Claude → Mac AGY`, `Mac → Contabo`, etc.) must **never** reach the Mac room via `shadow_send`.
- **Detection & stripping in `shadow-acp.py`:**
  1. Before sending any prompt, scan every text block in `params.prompt`.
  2. Drop any block whose trimmed text starts with `<chat-history-summary>`, and strip any inline `<chat-history-summary>...</chat-history-summary>` section (case-insensitive). If an opening `<chat-history-summary>` tag has no closing tag, drop everything from the opening tag to the end of the block (fail closed).
  3. If nothing remains after stripping, return `{"stopReason": "end_turn"}` immediately with **zero** `shadow_send` calls.
  4. If fresh user text accompanies a replay block, send **only** the fresh text.
  5. Group switching itself changes no room message; only explicit fresh user prompts call `shadow_send`.
- **Tests (in `tests/test_shadow_tab.py`):**
  - Replay-only prompt → `fake.sent == []`, `stopReason == "end_turn"`.
  - Replay block + fresh user block → only fresh text sent; `<chat-history-summary>` absent from payload.
  - Inline `<chat-history-summary>...</chat-history-summary>` merged with user text → tag section stripped before send.
  - Simulated `Mac Claude → Mac AGY` switch with no fresh prompt → 0 `shadow_send` calls.

## 4. The One New Mesh Verb: `shadow_set_model`

Added to `tools/node_dispatch.py` (`LOCAL_AUDIT_VERBS`, `HANDLERS`, `_ARGSPEC`) and `lib/mesh.py` (`VERB_TIMEOUT_S["shadow_set_model"] = 30`).

| Property | Contract |
|---|---|
| Host gate | `_self_host() == "mac"` only (winbox later). Fails closed elsewhere (`Refusal`, exit 2). |
| Room gate | `room_id` must match `[0-9a-f]{8}` **and** be listed in `config/shadow-rooms.yaml` (whatever rooms it lists). |
| Fixed args (4) | `(room_id, family, model_id, effort)` — no flags, no JSON blob, no extra keys. `family`: `claude\|codex\|agy` (switches provider via `switchAgentProvider` when different from the room's current provider). `model_id`: `^[A-Za-z0-9._:/\[\]-]{1,80}$` **and** present in live `paseo provider models <provider> --thinking --json`. `effort`: `^(default\|low\|medium\|high\|xhigh\|max)$` **and** valid for `model_id`. |
| Helper | Fixed-arg Node helper `scripts/paseo/shadow-set-model.mjs` using `@getpaseo/client` beside the CLI `paseo_ph` uses (`setAgentModel`, `setAgentThinkingOption`, `switchAgentProvider`). It connects like the CLI: `waitForDaemonReady` of `@getpaseo/server/daemon-files`, then `createHostClient` of `@getpaseo/client/node`. Refuses when missing. |
| Busy / perm gate | Runs `paseo agent inspect <room_id> --json` first (reuses `_shadow_check_inspect`). Refuses if `Archived` is true (`Failure`), if `Status` in `("running", "working", "busy", "in_progress")` (`Refusal`), or if `PendingPermissions` is non-empty (`Refusal`). |
| Scope | Fixed argv list (no shell). Cannot change `env` or `cwd`. A change of provider names the org mode itself (claude `auto`, codex `auto`, antigravity `default`; without one Paseo starts Claude with permissions bypassed) and sends one fixed line, because Paseo starts the new AI on a message. |
| Audit & reply | Audited locally in `state/mesh-audit/maintenance.jsonl`. Returns `{"room_id", "provider", "model", "effort", "changed": true}`. |

## 5. Icons

- Out of scope for this PR (CTO decision after checking Paseo 0.22.4: a plugin provider must implement the whole runtime and cannot wrap `extends: "acp"`, and no patch inside `node_modules` is allowed).

## 6. Cards, Restarts & CTO Review

| Change | CTO review | Mac update card | Contabo Paseo restart |
|---|---|---|---|
| `docs/design/shadow-model-groups.md` (this step) | Yes (OK to code) | No | No |
| `tools/node_dispatch.py` (`shadow_set_model`, `shadow_read` model metadata) + `lib/mesh.py` | **Yes (permission change)** | **Yes** | No |
| `scripts/paseo/shadow-acp.py` (shared connector, replay strip, model list) | Yes | No | No |
| `tools/paseo_ph.py` (`_is_shadow_tab`) | **Yes (shared guard)** | No | No |
| Contabo `config.json` (labels + `mac-*`, remove `shadow-bl`) | Yes | No | No (`paseo reload`) |
| Icons plugin (or kept-across-updates patch) | Yes | No | **Yes (one card)** |
| 🖥️ Win groups (`win-*`) | Deferred | No | Deferred |

## Unverified — CTO to Confirm in `/opt/mooniex-paseo` Before Coding

This room's read guard blocks `/opt/mooniex-paseo`. Please confirm these 3 details from the installed Paseo 0.22.4:
1. `acp-agent.js`: exact ACP payload shape Paseo reads for model/thinking lists (`models` vs `configOptions`) and whether returning `[]` hides an unavailable ACP group in the sheet.
2. `provider-snapshot-manager.js ~871`: whether a local plugin can register an `extends: "acp"` connector with `iconSvg` (and exact plugin directory/manifest format).
3. Exact Paseo 0.22.4 CLI subcommand to change an existing idle agent's model and thinking option (no prompt sent).
