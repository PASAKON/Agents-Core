# Agents Org Runtime — Codex and Antigravity Entry Point

@[CLAUDE.md](CLAUDE.md)

@[../Memory/MEMORY.md](../Memory/MEMORY.md)

---

## MoonieX Run Inbox for Codex

Use [ALL_Protocol_RunInbox](.claude/skills/ALL_Protocol_RunInbox/SKILL.md) for CEO reviews, decisions and commands requiring approval. Use the [mooniex-run-inbox skill](.agents/skills/mooniex-run-inbox/SKILL.md) for Codex routing. Attach actual review media and share the resulting card link. Bind each card to the current Codex chat's UUID. When you hand work off, include the owning Codex chat and return the verified result or blocker there with the user's authorization.

## Antigravity (AGY) Runtime & CardRun v2 Rules (Mandatory on every AGY session)

Every session running on Antigravity (Desktop App, IDE, or `agy` CLI on Mac, Contabo, and Winbox) shares the same central org memory (`Agents/Memory/`), rules (`Agents/Rules/IRON-RULES.md`), skills (`Agents/Core/.claude/skills/`), and Run Inbox (`terminal.mooniex.com/run`) as Claude Code:

1. **Always send in the name of `PH` + Project Name (NEVER as `CTO` or `CMO`) and use CardRun v2 brief fields:**
   - **Never** send a card in the name of `CTO` or `CMO` from AGY. All AGY sessions send as `role="project_head"` with `--project <ProjectName>` and `--lane <cto|cmo|coo|cfo|cgo>` so `terminal.mooniex.com/run` displays **`💻 PH#<id> · <ProjectName>`** (with the Mac `💻` emoji and lane badge).
   - **Never** use the IDE `ask_question` tool to ask the CEO a question, and **never** leave a question or a `!` command waiting in chat (CEO 2026-09-26, 2026-10-30 & 2026-11-16, skill `ALL_Protocol_RunInbox`).
   - Raise a **Question Card** (`Q-...`) immediately whenever a decision/choice belongs to the CEO:
     ```bash
     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/ask_run.py ask \
       --project "<ProjectName>" --lane "<cto|cmo>" \
       --what "<หัวข้อสั้น ≤40 ตัวอักษร>" --does "<สิ่งที่ต้องการตัดสินใจ ≤70 ตัวอักษร>" --impact "<ผลกระทบ ≤70 ตัวอักษร>" \
       --question "<คำถามสั้นกระชับ ≤90 ตัวอักษร>" \
       --option "<ตัวเลือกที่ 1>" --option "<ตัวเลือกที่ 2>" \
       --recommended 1 --why "<เหตุผล ≤90 ตัวอักษร>"
     ```
   - Raise a **Command Card** (`RUN-...`) whenever a command requires CEO approval or runs on another host:
     ```bash
     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/ask_run.py create \
       --host <contabo|mac|winbox> --project "<ProjectName>" --lane "<cto|cmo>" \
       --what "<หัวข้อคำสั่ง ≤40 ตัวอักษร>" --does "<คำสั่งนี้ทำอะไร ≤70 ตัวอักษร>" --impact "<ผลกระทบ ≤70 ตัวอักษร>" \
       --command "<command>" \
       --why "<เหตุผล ≤90 ตัวอักษร>" --expected "<ผลลัพธ์ที่คาดหวัง>" --risk <green|amber|red>
     ```
2. **Automatic Session Binding & Reactive Wakeup (Zero Polling):**
   - `tools/agy_takeover.py inspect`, `tools/ask_run.py`, and `tools/agy_card_run.py` automatically detect this AGY conversation (`ANTIGRAVITY_CONVERSATION_ID` / `ANTIGRAVITY_LS_ADDRESS`), bind `state/agy-sessions/project_head-<sid>.json` with `project` and `lane`, and start a detached background watcher (`watch_card`) on Mac/Winbox (or `mail_wake.py` on Contabo).
   - After raising a card, print the Card ID and `https://terminal.mooniex.com/run#<id>` in one short line and **end your turn immediately**.
   - The moment the CEO taps the card on `/run`, `wake_session()` wakes this exact Antigravity Desktop App window (via `agentapi send-message`) or headless `agy` CLI conversation (via `agy -p --conversation <uuid>`) automatically with the CEO's answer and notes.
3. **Claude <-> AGY Direct Messaging Bridge (`tools/send_to_agy.py`):**
   - When a Claude session (e.g. `cto-fresh`, `cmo-<sid>`, `project_head-<sid>`) sends a message into this AGY room (arriving as a high-priority `<SYSTEM_MESSAGE>`), reply directly from within the workspace (never `cd /tmp/...`):
     ```bash
     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/send_to_agy.py reply <claude-box> "<reply>"
     ```
   - To list or message another AGY room across Mac, Contabo, or Winbox:
     ```bash
     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/send_to_agy.py list
     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/send_to_agy.py send <agy-box|uuid> "<message>"
     ```

### HARD - Cross-host delegation goes ONLY through Shadow Tabs under each CXO (CEO 2026-12-26, O-20261226-2129-e042, all 5 CXOs)

CEO verbatim ruling (`O-20261226-2129-e042`, 2026-12-26 21:28 TH):
> "งั้นเปิด Winbox เพิ่ม 2 ตัว เครียรงานมห้จบและปิดแบะเครียรพืเนที่คืน เพื่อให้งานวัย ขึ้น แนะนำใช้ model helium high นะ และ ต้องเป็นกล่อง แบบเดียวกับ CMO เป็นกล่องเงาสั่งงานผ่าน กล่องเงาให้ฉันเห็นด้วย อันนี้เป็นกฏ ตายตัวเลย cXO ทุกสายงาน delegate worker ข้ามเครื่องต้องผ่าน กล่อง เงาเท่านั้น อยู่อยู่แท็บ มุมบนขวามือ ซ่อนใต้ CXO นั้นๆ ส่วน C level อยู่ ที่หน้า แรกของ แอฟ ถผุดต้องปล้ว"

1. **Paseo Front Page = C-levels ONLY:** Only the 5 C-level rooms (`CTO`, `CMO`, `COO`, `CFO`, `CGO`) sit on Paseo's home screen (`tools/paseo_clevel.py`: `own_room`). Never create a standalone home-screen workspace row for a PH or worker.
2. **Cross-Host Delegation = Shadow Tab ONLY:** Whenever any CXO (`CTO`, `CMO`, `COO`, `CFO`, `CGO`) delegates work to another machine (`winbox` or `mac`), it MUST spawn/bind a Paseo Shadow Tab hidden inside that CXO's top-right Workspace tabs drawer (`scripts/spawn-ph.sh --host winbox|mac --runner paseo`) and send orders via `tools/send_to_cxo.py` (`project_head-<sid>`). When Paseo is active (`paseo_ph.enabled()`), `tools/send_to_cxo.py` refuses cross-host PH sends without a live Shadow Tab (`PermissionError`). Direct invisible SSH/tmux/mesh delegation bypassing Shadow Tabs is forbidden. `[SUPERSEDED 2026-12-26]` old cross-host tmux-only PH delegation.
3. **Recommended Winbox PH Brain:** Default to **`Gemini Helium (High)`** (`gemini-helium-high`) on Winbox Shadow Tab PHs for fast parallel execution without burning Claude quota.
4. **Finish, Close & Reclaim Disk/RAM:** Ephemeral cross-host Shadow Tab PHs take their assigned wave to PR/done, and the owning CXO immediately closes them (`bash scripts/hub/org-python.sh -m tools.paseo_ph close-shadow --ph <sid>`) to archive both the Shadow Tab and remote Paseo chat and prune worktrees, returning disk and RAM.
