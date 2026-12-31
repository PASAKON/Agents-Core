# #186 Part B — Zero-Token Join/Leave Notices (Phase 2 UI Spec) & Rollout Checklist

Status: design note only. Part B (`tools/room_hibernate.py`) ships the live switch (off by default),
staged rollout order, instant kill switch, and throwaway probe harness WITHOUT sending chat notices.

## Why Phase 2 Is Separate

- `"<Name> left the chat"` and `"<Name> joined the chat"` MUST be zero-token UI system notices.
- Sending them through `paseo agent send` wakes the model and wastes tokens (forbidden by CTO brief).
- Paseo 0.22.4 has no CLI verb or public event hook for inserting synthetic timeline notices without
  invoking the agent runtime.

## Proposed Phase 2 UI/Server PR (Wait for CTO Go-Ahead)

- **Scope:** small additive patch in the Paseo daemon + web/mobile timeline renderer (do NOT fork
  Paseo without explicit CTO approval).
- **Trigger:**
  - `idle-runtime-cleanup/index.js`: emit a `room_lifecycle` event (`kind: "slept"`, `agentId`, `ts`)
    immediately after `closeIfEligible` returns `true` (zero model calls).
  - Agent runtime reopen path: emit `room_lifecycle` (`kind: "woke"`, `agentId`, `ts`) when a `closed`
    agent is reloaded and enters `running`/`idle`.
- **Event payload (no chat text, no secrets):**
  `{"type": "system_notice", "kind": "slept" | "woke", "agent_id": "<uuid>", "ts_ms": 0, "tokens": 0}`
- **UI rendering:** compact muted inline divider (`"<Name> left the chat"` / `"<Name> joined the chat"`),
  excluded from prompt context construction and token accounting.
- **Safety / rollback:** behind a feature flag (`ORG_ROOM_LIFECYCLE_NOTICES=1`, default off); turning
  the flag off suppresses rendering and leaves hibernate untouched.
- **Tests:** prove zero `agent send` calls, zero tokens logged, and clean omission from model history.

## Contabo Staged Rollout Order (Only After CTO Accepts Part A's 24 h Log)

1. Run the throwaway probe test on Contabo host (never on real CXO/COS/PH rooms):
   `bash scripts/hub/org-python.sh -m tools.room_hibernate probe --probe-sid <sid> --paseo-home /opt/mooniex-paseo/home --json`
   Verify `verdict == "pass"`, `same_agent_id == true`, `same_conversation != false`, `letter_read_once == true`,
   and review `ram_freed_mb`, `wake_seconds`, and `tokens_per_wake` (cold-cache cost vs RAM saved).
2. Enable stages one at a time (keep `coo`/COS always on — refused by code even if passed):
   - `switch on --paseo-home /opt/mooniex-paseo/home`
   - `switch enable-stage CtoTools`
   - `switch enable-stage CtoDesk`
   - `switch enable-stage project_head`
   - `switch enable-stage cfo`
   - `switch enable-stage cgo`
   - `switch enable-stage cmo`
   - `switch enable-stage cto`
3. Emergency kill switch (takes effect immediately when run via CLI, or on next 5 m timer tick if file touched):
   `bash scripts/hub/org-python.sh -m tools.room_hibernate switch off --paseo-home /opt/mooniex-paseo/home`
   (creates `<paseo_home>/hibernate-off`, sets `enabled: false` while preserving `saved_stages`, and atomically writes
   `room-lifecycle.json` with Paseo-as-shipped defaults: `rooms: {}`, `default_minutes: 60`, and `never` = COS only).

## Mac Editors

Run the same tool (`ORG_PASEO_HOME=~/.local/share/mooniex-paseo/home`) only after Contabo has run clean
for 2 days. Do not enable Mac stages before CTO reviews Contabo's 2-day numbers.
