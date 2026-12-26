# COO -> COS Rename Audit - Part A (O-20261227-0235-6bba)

Date: 2026-12-27
Owner: CtoDesk (#19240a71), lane `cto`, reporting to `cto-c93d9ff5`
Plan: `docs/plans/cos-rename-plan-2026-12-27.md`
Baseline: `Agents-Core` `dc2048dd` (HEAD on `main`, `origin/main` `8189513b` PR #1190)
Status note: `/opt/MoonieXHQ/Agents/Core/STATUS.md` does not exist on disk; progress is tracked here and in PR descriptions / CTO report letters.

## 1. Scope Summary

Part A covers only:
- `.claude/skills/**` (46 matched files; 44 real, 2 Cookie Run false positives)
- `.agents/**` (1 file: `.agents/skills/takeover/SKILL.md`)
- `claude-home/**` (3 real files; `hooks/office-inbox.mjs`, `mcp/mooniex-coord/*`, `README.md`, `skills.txt` are false positives)
- `roles/**` (8 files: `coo.md`, `cfo.md`, `cgo.md`, `cmo.md`, `cto.md`, `project_head.md`, `project_manager.md`, `researcher.md`)
- `docs/**` excluding `docs/reports/**` (and keeping dated `docs/ops/**`, `docs/research/**`, `docs/scripts/**`, `docs/WAVE*`, `docs/org/SKILL-KINDS-2026-09-27.md`, `docs/org/skill-rename/*.json` untouched)
- `knowledge/**` (188 grep hits; all verified non-role template/cookie/cool words)
- `CLAUDE.md` (lines 130, 178, 179 prose; line 131 is part of verbatim CEO quote - keep exact quote)
- Comments and descriptions in `config/**` (9 real files; `agy-browse.yaml`, `agy-settings-*.json`, `machine-contract.yaml` are false positives)
- `Agents-Rules` (`/opt/MoonieXHQ/Agents/Rules`): only `IRON-RULES.md` L1642, L1661, L1670 (L1610 is verbatim CEO quote - keep)
- `Agents-Wikis` (`/opt/MoonieXHQ/Agents/Wikis`): 0 live changes (1 real hit is dated research header `research/2026-10-29-line-oa-sendable-message-types.md` L10)

## 2. Renames, Aliases, and Live References (One Row per Name)

| old | new | kind | who uses it | alias |
|---|---|---|---|---|
| `COO_Procedure_PartnerCampaigns` | `COS_Procedure_PartnerCampaigns` | skill dir + name | `.claude/skills/COO_Procedure_PartnerCampaigns/SKILL.md`, `BROWSER_OPERATOR_Knowledge_XmPartners`, `CXO_Knowledge_ChannelPartnerLinks`, `docs/org/SKILL-INDEX.md` | `tools/skill_rename.py` leaves `MOVED` stub at old dir (30 days) + `aka:` |
| `COO_Procedure_ToolValueWeekly` | `COS_Procedure_ToolValueWeekly` | skill dir + name | `.claude/skills/COO_Procedure_ToolValueWeekly/SKILL.md`, `CTO_Knowledge_Jules`, `docs/org/SKILL-INDEX.md`, `docs/plans/tool-value-weekly-and-enforcement-2026-10-13.md`, **Part B:** `tools/tool_value.py` L81, L1447 | `tools/skill_rename.py` leaves `MOVED` stub + `aka:` |
| `COO_Protocol_SkillCurator` | `COS_Protocol_SkillCurator` | skill dir + name | `.claude/skills/COO_Protocol_SkillCurator/SKILL.md`, `.claude/skills/skill-curator/SKILL.md`, `session-close`, `docs/org/SKILL-INDEX.md`, **Part B:** `tests/test_skill_rename.py` | `tools/skill_rename.py` leaves `MOVED` stub + `aka:` |
| `COO_Rules_MoonieXCare` | `COS_Rules_MoonieXCare` | skill dir + name (already MOVED stub -> `CARE_Rules_MoonieX`) | `.claude/skills/COO_Rules_MoonieXCare/SKILL.md`, `CARE_Rules_MoonieX` (`aka:`), `docs/org/SKILL-INDEX.md` | Keep as `MOVED` stub pointing to `CARE_Rules_MoonieX` (expires 2027-01-02); do NOT rename into a new `COS_Rules_MoonieXCare` live skill unless `skill_rename.py` stub replacement is desired - **hold and keep existing stub unchanged** (it already redirects to `CARE_Rules_MoonieX`) |
| `COO_Standard_LunarChatClosing` | keep until Phase C (deferred) | skill dir + name | `.claude/skills/COO_Standard_LunarChatClosing/SKILL.md`, `CXO_Knowledge_ChannelPartnerLinks`, `docs/org/SKILL-INDEX.md`, **live runtime code:** `lib/care/channels.py` L79/L102, `lib/crm/central_crm.py` L334, `tools/lunar_gateway_api.py` L73, `tests/test_phone_short_bubbles.py` L30 | **Deferred to Phase C** (CTO review on PR #1199: live services read this SKILL.md directly at runtime, so a `MOVED` stub would break customers). Move together with code and service restart in Phase C. |
| `roles/coo.md` | `roles/cos.md` | role file | `roles/coo.md`, `docs/design/sompong-coo-prompt.md`, `docs/design/sompong-coo-session.md`, **Part B:** `scripts/paseo/coo.sh` L99, `tools/paseo_coo.py` L50/L57 | symlink `roles/coo.md -> cos.md` |
| `claude-home/commands/spawn-coo.md` | `claude-home/commands/spawn-cos.md` | command file (`claude-home/`) | `claude-home/commands/spawn-coo.md`, `docs/design/sompong-coo-prompt.md` | symlink `claude-home/commands/spawn-coo.md -> spawn-cos.md`; **CTO review PR** (under `claude-home/`), keep `scripts/spawn-coo.sh` reference until Part B adds `spawn-cos.sh` |
| `docs/design/sompong-coo-session.md` | `docs/design/sompong-cos-session.md` | live design doc | `roles/coo.md` L11, `config/projects.yaml` L398, `CTO_Standard_SomPongChannelGateway` L26, `docs/design/mooniex-care.md` L222 | symlink `docs/design/sompong-coo-session.md -> sompong-cos-session.md` (or keep filename and update prose; recommend symlink on rename) |
| `docs/design/sompong-coo-prompt.md` | keep (PARKED) | parked design doc | Referenced by `sompong-coo-session.md` L4; marked `Status: PARKED` (2026-09-27) | Keep file name (history/parked design); do not edit Thai CEO-context prompt |
| `owner: COO` | `owner: COS` | skill YAML frontmatter | 12 skills (`ALL_Protocol_SkillAuthor`, `ALL_Rules_Approvals`, `ALL_Rules_HQ_Filing`, `BROWSER_OPERATOR_Knowledge_XmPartners`, `CARE_Protocol_Playbook`, `CARE_Rules_MoonieX`, `COO_Procedure_PartnerCampaigns`, `COO_Procedure_ToolValueWeekly`, `COO_Protocol_SkillCurator`, `COO_Rules_MoonieXCare`, `CXO_Knowledge_ChannelPartnerLinks`, `CXO_Knowledge_GDrive_FolderMap`, `CXO_Knowledge_LINE_Messaging`, `CXO_Procedure_GDrive_BulkTransfer`, `CXO_Rules_GDrive_Filing`, `COO_Standard_LunarChatClosing`) | `config/skill-kinds.yaml` `c_levels` includes BOTH `COS` and `COO` until Phase C |
| `COO` (prose / labels) | `COS` | display/docs prose | `CLAUDE.md`, `roles/*.md`, `.agents/skills/takeover/SKILL.md`, `.claude/skills/*/SKILL.md`, `claude-home/hooks/allowlist-notify.mjs`, `claude-home/settings.json`, `config/bl-comment-inbox-replies.md`, `config/care.yaml`, `config/org-pipes.yaml` (L2, L137, L196), `config/path-owners.yaml` (L13, L131), `config/plans.yaml`, `config/projects.yaml`, `docs/design/*`, `docs/org/SKILL-INDEX.md`, active `docs/plans/*`, `Agents-Rules/IRON-RULES.md` (L1642, L1661, L1670) | None needed for human-read prose; keep CEO verbatim quotes untouched |

Note on `COO_Rules_MoonieXCare` and `COO_Standard_LunarChatClosing`:
- `COO_Rules_MoonieXCare` is already a `MOVED` stub to `CARE_Rules_MoonieX` expiring `2027-01-02`. Leave it untouched until **Phase C** cleanup/restart.
- `COO_Standard_LunarChatClosing` is read directly at runtime by live customer-facing services (`lib/care/channels.py:79,102`, `lib/crm/central_crm.py:334`, `tools/lunar_gateway_api.py:73`). Replacing it with a `MOVED` stub breaks live traffic immediately after sync, so it is kept at its exact `origin/main` content and moved together with `COO_Rules_MoonieXCare`, code updates, and service restart in **Phase C**.
- That means **3 live `COO_*` skills** are renamed in Part A PR #1199 (`COO_Procedure_PartnerCampaigns`, `COO_Procedure_ToolValueWeekly`, `COO_Protocol_SkillCurator`). Verified with `git grep` on `tools/ lib/ runners/ scripts/`: zero code opens those 3 by path (only comments/docstrings in `tools/tool_value.py:81,1447`).

## 3. Dynamic Uses (f-string, glob, regex, config lookup)

Each dynamic pattern gets its own row so nothing breaks while `coo` remains the stored hub key until Phase C:

| file:line | old pattern | new pattern | kind | alias / safety |
|---|---|---|---|---|
| `config/skill-kinds.yaml:18` | `c_levels: [CTO, CMO, CGO, CFO, COO, CXO]` | `c_levels: [CTO, CMO, CGO, CFO, COS, COO, CXO]` | YAML allow-list read by `scripts/skill-lint.py` & `skill-curator.py` | Both `COS` and `COO` accepted until Phase C |
| `config/decisions/sompong.route.yaml:47` | `pattern: 'ให้ cfo\|ให้ cmo\|ให้ cgo\|ให้ coo\|...'` | `pattern: 'ให้ cfo\|ให้ cmo\|ให้ cgo\|ให้ cos\|ให้ coo\|...'` | regex classifier rule | Matches both `ให้ cos` and `ให้ coo` |
| `config/mac-read.yaml:21` | `coo: [COO, SomPong, "Som Pong", care, "MoonieX Care", "น้องมูน"]` | `coo: [COS, COO, SomPong, "Som Pong", care, "MoonieX Care", "น้องมูน"]` | keyword lookup list under YAML key `coo` | Key `coo` stays Phase C/B; `COS` added first, `COO` retained |
| `config/mac-read.yaml:29` | `coo: [coo]` | `coo: [coo]` (leave key/value until Part B/Phase C maps `cos -> coo`) | role-to-lane mapping | Record for Phase C |
| `config/mac-read.yaml:40` | `coo: [Projects/MoonieX/SomPong]` | keep key `coo` until Part B/Phase C | path mapping | Record for Phase C |
| `.agents/skills/takeover/SKILL.md:43` | `--lane <cto\|cmo\|coo\|cfo\|cgo>` | `--lane <cto\|cmo\|cos\|coo\|cfo\|cgo>` | CLI flag doc | Keep `coo` documented until Part B updates `ask_run.py` |
| `claude-home/hooks/allowlist-notify.mjs:35` | `(CTO/CMO/CGO/CFO/COO)` | `(CTO/CMO/CGO/CFO/COS)` | hook notification string | **CTO review PR** (`claude-home/hooks/`) |
| `claude-home/settings.json:265` | `CTO, CFO, CMO, CGO, COO` | `CTO, CFO, CMO, CGO, COS` | settings context string | **CTO review PR** (`claude-home/settings.json`) |
| `docs/design/ordertrack-mockup/{a,b,widgets}.html` | `.lane-coo`, `data-lane="COO"`, `value="COO"` | Update visible labels to `COS` only (or keep mockup as historical design snapshot) | static HTML mockup | Keep `.lane-coo` CSS / `data-lane` if mockup is treated as design history |

## 4. Phase C Only (DO NOT Touch in Part A or Part B - Recorded Here)

Items found during Part A audit that must wait for CTO's Phase C CEO card:
- **Live runtime skill paths deferred to Phase C (with code + service restart):** `COO_Standard_LunarChatClosing` (`lib/care/channels.py:79,102`, `lib/crm/central_crm.py:334`, `tools/lunar_gateway_api.py:73`) and `COO_Rules_MoonieXCare` (existing `MOVED` stub -> `CARE_Rules_MoonieX`).
- Pipe IDs and lane keys in `config/org-pipes.yaml`: `coo-care-approved-reply`, `coo-bl-dm-approved-reply`, `coo-partner-client`, `coo-tiktok-story`, `coo-pm-pipe`, `owner_lane: coo`, `operator: coo`. (Referenced across `roles/*.md` and code; update only comments/display name L2, L137, L196 in Part A.)
- Hub/DB role strings in docs & code refs: `'coo'`, `org_coo`, `deploy/coo-gate/`, `org-coo-gate.service`, `org-coo-dispatch.service`, `org-sompong-agy-fallback.service`, `org_coo_role.py`, `org_coo_role.sql`, socket `/run/org-coo-gate`.
- Infisical project `Org-Coo`.
- Session / tmux / mailbox / lock names: `coo-<sid>`, `coo-agy-0a537a88`, `state/locks/coo-*`, `runners/coo_mcp_server.py`, `runners/coo_worker.py`, `runners/coo_agy_settings.json`, `scripts/spawn-coo.sh`.
- Private Contabo registry path: `/opt/MoonieXHQ/Work/coo/channel-partner-campaigns.yaml` (requires live filesystem move coordinated with code/Phase C).
- SomPong repo docs paths: `/opt/MoonieXHQ/Projects/MoonieX/SomPong/docs/coo/tiktok-keywords.md`, `SomPong/docs/coo/run-audit-2026-10-26.md`, `SomPong/docs/coo/project-manager-design-2026-12-26.md`.
- `roles/project_manager.md` & `roles/coo.md`: CLI/mailbox role arguments `--role coo`, `coo` recipient, `coo-pm-pipe` stay `coo` until Phase C (human prose says `COS` / `COS (coo)` where clarity helps).
- `config/mac-read.yaml` top-level keys `coo:` (coupled to `tools/mac_read.py` / `tools/takeover.py`).
- `config/path-owners.yaml` L131 path `runners/coo_mcp_server.py` (coupled to Part B / Phase C).

## 5. Part B Handoff List (39 Cross-Ref Lines for CtoTools #42d94121)

Code files in Part B that reference the renamed skills or `roles/coo.md` (stubs/symlinks keep them working until B updates them):
- `lib/care/channels.py`: L79, L102 (`COO_Standard_LunarChatClosing/SKILL.md`)
- `lib/crm/central_crm.py`: L325, L334 (`COO_Standard_LunarChatClosing`)
- `tools/lunar_gateway_api.py`: L73 (`COO_Standard_LunarChatClosing`)
- `tools/lunar_goal_watchdog.py`: L13 (`COO_Standard_LunarChatClosing`)
- `tools/bl_dm/lunar.py`: L1035 (`COO_Standard_LunarChatClosing`)
- `tools/bl_dm/offense.py`: L3 (`COO_Standard_LunarChatClosing`)
- `tools/tool_value.py`: L81, L1447 (`COO_Procedure_ToolValueWeekly`)
- `scripts/paseo/coo.sh`: L99 (`roles/coo.md`)
- `tools/paseo_coo.py`: L50, L57 (`roles/coo.md`)
- `tests/test_lunar_gateway_api.py`: L28, L29, L67, L69, L221, L233 (`COO_Standard_LunarChatClosing`)
- `tests/test_phone_short_bubbles.py`: L30 (`COO_Standard_LunarChatClosing`)
- `tests/test_skill_rename.py`: L34, L137, L175, L216, L217, L255, L259 (`COO_Protocol_SkillCurator` - note: test fixture!)
- `tests/fixtures/bl_comment_reply/inbox-replies.md`: L3 (`COO` prose)

SomPong repo refs in Part B (Phase C / SomPong repo):
- `lib/channel_video_catalog.py`: L10, L51 (`SomPong/docs/coo/tiktok-keywords.md`)
- `lib/pm_registry.py`: L4 (`SomPong/docs/coo/project-manager-design-2026-12-26.md`)
- `tools/bl_comment_reply.py`: L73, L263 (`SomPong/docs/coo/tiktok-keywords.md`)
- `tools/pm_watch.py`: L5 (`SomPong/docs/coo/project-manager-design-2026-12-26.md`)
- `tests/test_agy_permit.py`: L211, L259, L260, L267, L268 (`docs/coo`)

## 6. Never Change (History, Quotes, False Positives)

- **Verbatim CEO quotes (must stay exact):**
  - `CLAUDE.md` L131 (`"เมื่อ Disk 90% ++ หน้าที่ C-Elvel CTO CMO COO CFO ..."`)
  - `roles/cmo.md` L18 (`"รอบหน้าย้ายงาน CMO ไปทำ MAC นะ ... CTO กับ COO ..."`)
  - `roles/cmo.md` L139 (verbatim quote)
  - `Agents-Rules/IRON-RULES.md` L1610 (`> CEO 2026-10-14 ~13:20 TH, verbatim (relayed by COO SomPong): ...`)
  - `ALL_Protocol_SkillAuthor` L392 (`[SUPERSEDED]` historical CEO ruling)
  - `ALL_Rules_DiskHygiene` L35 verbatim quote snippet
  - `docs/design/sompong-coo-prompt.md` L3-L47 (PARKED 2026-09-27 snapshot)
- **History / dated records / ledgers:**
  - `docs/reports/**`
  - `docs/ops/**` (incl. `sompong-coo-deploy-2026-10-01.md`, `live-sessions.md`, `escalation-watch.md`)
  - `docs/research/**`
  - `docs/scripts/**` (episode scripts)
  - `docs/org/SKILL-KINDS-2026-09-27.md` and `docs/org/skill-rename/*.json`
  - `docs/plans/coo-gate-STATUS.md`, `docs/plans/cootooling-STATUS.md`, `docs/plans/pr-coo-pipes.md`, `docs/plans/org-restructure-STATUS.md`, `docs/plans/projectpage-STATUS.md`, `docs/plans/lastbell-STATUS.md`, `docs/plans/safe-restart-STATUS.md` (dated status logs / past sessions)
  - `docs/prompts/**` (creative prompt files - double-check if any are "cool"/"cook" words)
  - `Agents-Rules/decisions/0035-node-token-served-by-hub.md` L75 (dated ADR)
  - `Agents-Wikis/research/2026-10-29-line-oa-sendable-message-types.md` L10 (dated research header)
  - Historical `Field notes` lines inside `.claude/skills/*/SKILL.md` that record dated past events, commits, or old tool/test names (`test_spawn_coo.py`, `send_to_coo`, `coo-research-delegate`, `coo-skillnotes`, `org_coo`, `Org-Coo`, `coo-agy-0a537a88`).
  - `CARE_Rules_MoonieX` L8-L19 `author:`/`history:` audit trail with `{role: coo, ...}` (leave `role: coo` historical log untouched; update active body/owner).
- **Non-role words / false positives:**
  - `cookie`, `cookies`, `cookie_extract`, `Cookierun`, `CookieRun`, `cookierun-labeling`, `CTO_Knowledge_CookieRun_Labeling`, `docs/COOKIERUN-COMBI.md`
  - `cool`, `cooldown`, `fire_cooldown_s`, `arctic-cool`
  - `cook`, `cookbook`, `cooker`, `cookware`, `cooked`, `Tim Cook`
  - `coop`, `co-op`, `cooperative`, `iCoop`, `Jaecoo`, `Metricool`, `Coordinape`
  - `coord`, `coords`, `coordinate`, `coordination`, `mooniex-coord`, `mooniex_coord`
  - `claude-home/hooks/office-inbox.mjs` L122 (`mooniex_coord`), `claude-home/mcp/mooniex-coord/`, `claude-home/README.md` L15, `claude-home/skills.txt` L38 (`CookieRun`)
  - `config/agy-browse.yaml` (`cooldown`), `config/agy-settings-*.json` (regex allow-list), `config/machine-contract.yaml` (`CookierunBot`)
  - `knowledge/design-knowledge/**` (188 hits: cookies/cool templates)
  - `docs/briefs/chatudo-*` and `ANTIGRAVITY-console-login-relay.md` (cookie/coordinate)
  - `docs/design/secrets-infisical/{PLAN,RESEARCH-2026-09-25,plan-page.html}` (CookierunBot/Scoop)

## 7. Small PR Plan (Part A)

Each PR branches from `origin/main` in its own worktree under `worktrees/`, keeps <= ~40 files, verifies old-name compatibility + `skill-lint.py` + `gitleaks` + HumanVoice check.

| PR | Scope | Merge Authority | Key Checks |
|---|---|---|---|
| **PR A1** | `config/` descriptions, `skill-kinds.yaml` (`COS` + `COO`), `sompong.route.yaml` regex (`ให้ cos\|ให้ coo`), `mac-read.yaml` keywords (`COS`, `COO`), `org-pipes.yaml` comments/display only | Self-merge (CtoDesk) | pytest `test_skill_rename`/`test_mac_read`/`test_decide` + YAML parse + gitleaks |
| **PR A2** | 4 live `COO_*` skills -> `COS_*` via `tools/skill_rename.py` (keep `COO_Rules_MoonieXCare` stub intact; Part A files only; leave `MOVED` stubs) + regenerate `docs/org/SKILL-INDEX.md` | Self-merge (CtoDesk) | Old `MOVED` stubs exist & valid; `scripts/skill-lint.py`; pytest `test_skill_rename`; send 1-line note to CtoTools `#42d94121` |
| **PR A3** | `roles/coo.md -> roles/cos.md` (+ symlink `roles/coo.md -> cos.md`), role prose in `roles/*.md`, `.agents/skills/takeover/SKILL.md`, `CLAUDE.md` (preserve CEO verbatim quotes) | Self-merge (CtoDesk) | Symlink `roles/coo.md` resolves cleanly; gitleaks; HumanVoice |
| **PR A4** | Live `.claude/skills/*/SKILL.md` prose & `owner: COO -> owner: COS` (skip `Field notes` history, verbatim CEO quotes, `CARE_Rules_MoonieX` history entries, Cookie Run false positives) + `docs/org/SKILL-INDEX.md` refresh | Self-merge (CtoDesk) | `scripts/skill-lint.py`; HumanVoice on edited Thai lines; gitleaks |
| **PR A5** | `claude-home/`: `commands/spawn-coo.md -> spawn-cos.md` (+ symlink), `hooks/allowlist-notify.mjs` L35, `settings.json` L265 | **CTO review** (`--kind report`, NO self-merge) | Symlink works; node syntax check on `.mjs`; JSON valid; gitleaks |
| **PR A6** | `Agents-Rules` repo: `IRON-RULES.md` L1642, L1661, L1670 (leave L1610 CEO verbatim quote untouched) | **CTO review** (`--kind report`, NO self-merge) | Diff only those 3 lines; gitleaks |
| **PR A7** | Live `docs/design/`: `sompong-coo-session.md -> sompong-cos-session.md` (+ symlink) + live prose in `mooniex-care.md`, `bl-comment-reply.md`, `gmail-broker.md`, `mac-read.md`, `org-mesh.md`, `wake-rule.md`, `worker-placement.md`, `sompong-reminders.md`, `portfolio-monitor-v3.md`, `portfolio-monitor-v4.md` (exclude Phase C identifiers & history) | Self-merge (CtoDesk) | Symlink works; gitleaks; HumanVoice |

After PR merges sync live: check `systemctl is-active org-coo-gate org-coo-dispatch` (if permitted) and verify COS room health; send final `--kind report` letter to `cto`.
