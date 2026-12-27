# Agents Org Runtime — Environment Context

This file auto-loads into every Claude Code session whose working directory
is this repo — on the Mac (full dev machine) **and** on the Contabo VPS (via
MoonieX Console mobile chat, launched through `scripts/cto-claude.sh`).
Read it to know which machine you're on and which projects you can actually touch.

## Which machine am I on?
- **Mac**: repo lives at `/Users/gob/Projects/Agents`. Every project under
  `/Users/gob/Projects/` is reachable — no restriction.
- **Contabo VPS** (mobile Console sessions): repo lives at
  `/opt/MoonieXHQ/Agents/Core` (`/opt/mooniex-agents` is a compat link until ~2026-10-01). Only repos actually cloned onto this box are
  reachable — everything else needs `git clone` onto the box first.
  Confirm with `hostname` / `pwd` if unsure.

## Project availability on Contabo (mobile Console)

Contabo's work root is `/opt/MoonieXHQ` (same names as the Mac HQ; `/root/MoonieXHQ`
links to it — the real folder sits under `/opt` because `/root` is 0700 and the
secretary/driveup/photoup services must reach Agents/Core). Moved 2026-09-23; every old
path below is a compat link for a week — write the new one.
Plan + record: `docs/ops/contabo-hq-migration-plan-2026-09-23.md`.

| Project | Path on Contabo | Old path (link) |
|---|---|---|
| Agents-Core (this org repo) | `/opt/MoonieXHQ/Agents/Core` (moved 2026-09-24) | `/opt/mooniex-agents` |
| MoonieX-Console | `/opt/MoonieXHQ/Projects/MoonieX/Console` | `/opt/mooniex-console` |
| MoonieX-ClaudeFlow | `/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow` | `/root/projects/mooniex-claudeflow` |
| MoonieX-Option | `/opt/MoonieXHQ/Projects/MoonieX/Option` | `/root/projects/mooniex-option` |
| MoonieX-AlphaTrader | `/opt/MoonieXHQ/Projects/MoonieX/AlphaTrader` | `/root/projects/mooniex-alphatrader` |
| MoonieX-LineAutomation | `/opt/MoonieXHQ/Projects/MoonieX/LineAutomation` | `/root/projects/mooniex-line-automation` |
| LinePoster (no repo) | `/opt/MoonieXHQ/Projects/MoonieX/LinePoster` | `/root/projects/mooniex-line-poster` |
| LungNote-MCP | `/opt/MoonieXHQ/Projects/LungNote/Mcp` | `/opt/lungnote-mcp` |
| MoonieX-Scriptable (cloned 2026-10-22) | `/opt/MoonieXHQ/Projects/MoonieX/Scriptable` | — |
| MoonieX-ComfyRunpod (cloned 2026-10-23, Colab renders only; the H3 studio stays on the Mac) | `/opt/MoonieXHQ/Projects/MoonieX/ComfyRunpod` | — |
| MoonieX-ExpertAdvisor (created 2026-10-27, private; MT5 itself runs on winbox) | `/opt/MoonieXHQ/Projects/MoonieX/ExpertAdvisor` | — |
| claude-usage-monitor (tool, stays outside) | `/opt/claude-usage-monitor` | — |

Compose projects keep their old names (`COMPOSE_PROJECT_NAME` pinned in each `.env`), so
`docker compose` run from the new folder manages the same containers.

**NOT on Contabo yet** — a mobile/Console session cannot edit these until someone
clones them onto the box: `mooniex-webapp`,
`mooniex-remotion`, `mooniex-wa-system`, `mooniex-company`, `mooniex-nohuman`,
`mooniex-website-templete`, `mooniex-hyperframes`, `mooniex-claudesign`,
`mooniex-controller-system`.

**PARKED 2026-08-03** — pushed to GitHub and archived (read-only); the local
folders carry a `PARKED-` prefix. Do not start work in these without CEO
sign-off: `PARKED-mooniex-video-engine`, `PARKED-mooniex-moonx`. Retired the
same day: `mooniex-genui` (GitHub repo renamed `DELETE-MoonieX-Website`,
superseded by `MoonieX-Design`).

If a task needs one of the "NOT on Contabo" repos from a mobile session, say so
explicitly and tell the CEO it needs cloning onto Contabo first — don't silently
attempt it or assume GitHub presence is enough.

## Wiki access

Wiki tools (`wiki_read`/`wiki_write`/etc.) are multi-root and namespaced. Roots
are declared in `config/wikis.yaml` (ADR 0013): **`org:`** = `Agents-Wikis`, the
org runtime rules that bind every agent on every project; **`mooniex:`** =
`MoonieX-Wikis`, MoonieX product facts, and the default namespace when a path
carries no prefix.

| | Mac | Contabo |
|---|---|---|
| `org:` | ✅ `/Users/gob/MoonieXHQ/Agents/Rules` | ✅ `/opt/MoonieXHQ/Agents/Rules` |
| `mooniex:` | ✅ `/Users/gob/MoonieXHQ/Agents/Wikis` | ✅ `/opt/MoonieXHQ/Agents/Wikis` (CEO 2026-08-09) |

**Both namespaces resolve on Contabo.** `org:` landed 2026-08-03 with the
ADR-0013 split; `mooniex:` followed on 2026-08-09, which also fixed every
UNPREFIXED path on that box — those had been failing because `mooniex` is the
default namespace, so `wiki_read('INDEX.md')` resolved to a root that was not
there. Prefixing with `org:` is no longer required.

`config/wikis.yaml` carries Mac absolute paths; `cto-claude.sh` /
`cxo-claude.sh` export `WIKI_ROOT_ORG=/opt/MoonieXHQ/Agents/Rules` and
`WIKI_ROOT_MOONIEX=/opt/MoonieXHQ/Agents/Wikis` (old `/opt/*-wikis` as fallback) when those directories exist, which is
how Contabo resolves them. Any namespace can be repointed the same way with
`WIKI_ROOT_<NS>`.

**Both namespaces are git checkouts on every host** (Contabo, Mac and winbox).
GitHub is the file source; every launcher runs `tools/kit_sync.py pull` at
session start. Edit on any host by commit + push to the wiki repo; never rsync.
The winbox Wikis deploy key is read-only, so pushing needs a write-authorized
credential. Agents-Memory follows the same git model, pulled at session start
with `tools/memory_sync.py pull`; its winbox deploy key is read-write.

## Maintenance

Whenever a repo is cloned onto (or removed from) the Contabo box, update BOTH:
1. The table above.
2. Wiki `projects/mooniex-console.md` §"Project availability" (Mac session only).

## Task ledger — the Postgres hub (since G1, 2026-10-02)

- Every org tool reads and writes tasks in the hub: Postgres 16 on Contabo, bound to the
  tailnet IP. `state/tasks.db` is an archived tombstone; `lib/db.py` raises `ArchivedDB` on it.
- A process needs `ORG_DB_URL` (from Infisical at spawn time, never typed or echoed) and the
  venv's psycopg. Run org Python as `bash scripts/hub/org-python.sh <args>`. Start any other
  command that touches the ledger (launchd, systemd, an sshd forced command, a tmux pane)
  through `scripts/hub/with-org-db-env.sh <command>`. A bare `python3`, or a shell started
  before the cutover, lands on the tombstone.
- Design: `docs/design/tasks-db-hub.md`. Machines and cross-machine calls:
  `docs/design/org-mesh.md`; health check `tools/mesh_check.py` (`docs/ops/mesh-check.md`).

## Kit hub: one source for skills and org files (CEO 2026-10-30, every role, every machine)

- `origin/main` on GitHub is the only source for skills, roles, tools and docs. CTO Main on Contabo is the only
  merger. Design: `docs/design/kit-hub.md`.
- Mac and winbox: change a shared file on a branch `kit/<host>/<sid8>-<topic>`, push it, open a PR to `main`, and
  send CTO Main one `report` letter with the PR number. Never commit a shared file on your own main.
- Contabo: keep committing on the live checkout's main. The hub sync publishes it as a PR.
- Before work that needs a skill, check it against `origin/main`:
  `git fetch -q origin main && git diff --stat HEAD origin/main -- .claude/skills/<name>`.
  A `KIT STALE` line at session start means `git pull --ff-only` first.

## Which host runs the work (CEO 2026-10-30, every role, every machine)

CEO, 30 Oct ~02:30 TH: "เอาจริงๆ ไม่ควรเลือก MAC หรือ WINDOW ก่อน ควรกระจายเท่าๆ กัน ให้มันไม่เต็ม เหลือไว้เผือ ฉุก เฉินเล้กน้อย เช่น Contabo ใช้ ประาน 80% ก็เริ่ม กระจาย Winbox กับ MAC เท่าๆ กันได้เลย". Plan: `state/ph-briefs/hostspawn-host-fill-plan.md`; the code is
PH HostSpawn's (#a08).
- A host's fill is the highest of its RAM used %, CPU % and disk used %.
- Contabo takes new work while its fill is under 80%. From 80%, the work goes to whichever of winbox and the Mac
  is online and less full; a tie goes to the one running fewer workers. No host takes new work at 80% or more:
  the last 20% is kept for emergencies. When no host can take a task, the task waits in the queue.
- **The limit is 90% since 4 Nov** (CEO: "Disk RAM CPU เงื่อนไขเดียวกันนะ ปรับ 90% จะไม่สามารถ สร้างตัวอื่นเพิ่มได้อีก
  กฏใช้รวมกันกับ MAC WINBOX และ CONTABO ได้เลย"; `config/hosts.yaml` `fill_limit_pct: 90`). Read every 80% in
  this section as 90%: RAM, CPU and disk alike, on Contabo, winbox and the Mac.
- A host at 90% or more is every lane C-level's job (CTO, CMO, COS, CFO), CEO 4 Nov: "เมื่อ Disk 90% ++ หน้าที่
  C-Elvel CTO CMO COO CFO เจ้าของ โปรเจค ต้อง เครียรที่ให้คนอื่นด้วย ตามกฏ นะ" · "ถ้า CTO CMO COO CFO เห็น จะต้อง
  ช่วยกันดูแลงานตัวเองในเรื่องนี้ด้วย". Whoever sees it frees what its own lane and projects hold on that host
  (disk by `ALL_Rules_DiskHygiene`; RAM/CPU by saving or closing idle sessions of its lane), in the same turn,
  without waiting for the host's owner or the CEO.
- One exception (CEO 30 Oct, Q-20261030-0315-9f03): work that can run only on Contabo may start while Contabo is at
  80% or more from CPU alone, if its RAM used is under 80% (`ram_free_gb` ≥ 1.6 in `tools/host_fill.py --json`).
  Only one such job runs at a time, across every lane; a worker, a render and a Flow card each count as one.
- A task or a PH that names its host keeps it (CEO 2026-12-07 moved ExpertAdvisor onto winbox in isolated portable MT5 `C:\Users\passg\mt5-bt`, never `C:\Program Files\MetaTrader 5`; `[SUPERSEDED 2026-12-07]` "ExpertAdvisor never runs on winbox"); winbox has no fixed RAM
  reserve; work starts there while RAM, CPU and disk are each under 90% (CEO 11 Nov, Q-20261111-0524-640c);
  renders stay on Contabo until the winbox render test has passed.
- The router is switched on (`config/hosts.yaml` `router.enabled: true`, 2026-11-02): when `host=` is omitted,
  `create_task` and `spawn_ph` pick the least-full online host that fits (`tools/host_fill.py`). Pass `host=` only
  when a task or PH must be pinned to a specific host.
- Code comes back only through git: branch, PR, merge. Media never goes in git: it goes to Drive, is checked by
  md5 and is then deleted on the host that made it. Nothing is copied between hosts by hand.

## CMO renders run only on the Mac (CEO 2026-12-23)

CMO sessions may stay on Contabo; every CMO video render runs on the Mac (`host=mac`), never on Contabo or winbox.
This beats the host router above and "renders stay on Contabo" for the CMO lane. `roles/cmo.md` has the CEO quote.

## The CTO runs only on Contabo (CEO 2026-10-30, every role, every machine)

CEO, 30 Oct ~02:30 TH: "และ CTO ควรมี อยู่แค่ Contabo เครื่องเดียว MAC และ Window ไม่ควรมี ถ้ามี งานต้อง Merge บน MAC หรือ Winbox ส่ง มาให้ CTO บน Contabo ช่วยดูให้ ผ่านระยะไกลไก้ไมน่าจะมีปัญหา" · "C level Spawn PH ต่างเครื่องได้" · "และ เพิ่มเติม PH ในแต่ละเครื่องเมื่อเจอ บัค สามารถ ส่ง Github issue ได้เลย และ สามารถ เขียน Skills เรียนรู้ ได้ในแต่ ละสายงานและ Project ของตัวเอง เพื่อส่งมา ให้ CTO หรือ CMO ตรวจ และ ใช้เป็น Skill กับ Worker อื่นๆ ได้เลย".
- Never start a CTO session on the Mac or winbox. Merge work from there takes the kit hub route above: a branch,
  a PR and one `report` letter to CTO Main, which reviews the PR and merges it on GitHub.
- A C-level may open a PH on any host. A PH still merges its own project's PRs (IRON §62); a shared file or a
  conflict goes to CTO Main.
- A PH on any host files GitHub issues and writes skills: `roles/project_head.md`, row "Bugs and skills".

## Every C-level hands topics to Project Heads (CEO 2026-12-24, every C-level and PH)

CEO, 24 Dec 05:29 TH, on Q-20261223-2227-709b, option "ใช้แบบนี้".
1. Every C-level, not only the CTO, opens Project Heads by topic, as many as the hosts can carry (§Which host runs
   the work). One PH may hold several related topics.
2. The PH takes its topic to the end: it repairs, tests and merges, then closes. The C-level keeps the overview,
   settles conflicts and cleans up. It does not review each PR inside a topic.
3. The CTO still reviews these itself before a merge: permissions, secrets, databases, moves of a C-level session,
   rules, and files that several lanes share.

The price, named on the card: one reviewer less inside a lane.

### HARD - Cross-host delegation goes ONLY through Shadow Tabs under each CXO (CEO 2026-12-26, O-20261226-2129-e042, all 5 CXOs)

CEO verbatim ruling (`O-20261226-2129-e042`, 2026-12-26 21:28 TH):
> "งั้นเปิด Winbox เพิ่ม 2 ตัว เครียรงานมห้จบและปิดแบะเครียรพืเนที่คืน เพื่อให้งานวัย ขึ้น แนะนำใช้ model helium high นะ และ ต้องเป็นกล่อง แบบเดียวกับ CMO เป็นกล่องเงาสั่งงานผ่าน กล่องเงาให้ฉันเห็นด้วย อันนี้เป็นกฏ ตายตัวเลย cXO ทุกสายงาน delegate worker ข้ามเครื่องต้องผ่าน กล่อง เงาเท่านั้น อยู่อยู่แท็บ มุมบนขวามือ ซ่อนใต้ CXO นั้นๆ ส่วน C level อยู่ ที่หน้า แรกของ แอฟ ถผุดต้องปล้ว"

1. **Paseo Front Page = the 5 C-levels and the Project Heads (CEO 27 Dec 2026):** "ถ้า PH จะอยู่ หน้าเดียวกับ C level". The 5 C-level rooms (`CTO`, `CMO`, `COS`, `CFO`, `CGO`) and each Project Head of an independent project the CEO talks to himself (ExpertAdvisor, CookieRun) have their own row on the home page (`tools/paseo_clevel.py`: `own_room`). What sits in a C-level's Workspace tabs drawer is a **worker**, not a PH: CtoDesk, CtoTools, CtoWin1/2, BlackLiquidity, MYPASAKON. `tools/paseo_ph.py open_shadow_tab` picks the place from the project name. `[SUPERSEDED 2026-12-27]` "C-levels ONLY … never a standalone home-screen row for a PH".
2. **Cross-Host Delegation = Shadow Tab ONLY:** Whenever any CXO (`CTO`, `CMO`, `COS`, `CFO`, `CGO`) delegates work to another machine (`winbox` or `mac`), it MUST spawn/bind a Paseo Shadow Tab (a worker: hidden inside that CXO's top-right Workspace tabs drawer; a Project Head: its own home-page row) (`scripts/spawn-ph.sh --host winbox|mac --runner paseo`) and send orders via `tools/send_to_cxo.py` (`project_head-<sid>`). When Paseo is active (`paseo_ph.enabled()`), `tools/send_to_cxo.py` refuses cross-host PH sends without a live Shadow Tab (`PermissionError`). Direct invisible SSH/tmux/mesh delegation bypassing Shadow Tabs is forbidden. `[SUPERSEDED 2026-12-26]` old cross-host tmux-only PH delegation.
3. **Recommended Winbox PH Brain:** Default to **`Gemini Helium (High)`** (`gemini-helium-high`) on Winbox Shadow Tab PHs for fast parallel execution without burning Claude quota.
4. **Finish, Close & Reclaim Disk/RAM:** Ephemeral cross-host Shadow Tab PHs take their assigned wave to PR/done, and the owning CXO immediately closes them (`bash scripts/hub/org-python.sh -m tools.paseo_ph close-shadow --ph <sid>`) to archive both the Shadow Tab and remote Paseo chat and prune worktrees, returning disk and RAM.

## Saving and closing sessions is the lane C-level's job (CEO 2026-10-30, every C-level and PH)

CEO, 30 Oct 17:42 TH, on Q-20261030-1035-e686: "เรื่อง sessionsave และ session close เป็นหน้าที่ของ CXO ที่ดูแลสายนั้นๆ ดุลพินิตลำดับคสามสำคัญเองได้เลย เขียนเป็กฏชัดเจน save ได้ close ได้ แต่ ถ้าเรียกกลับมา ได้เสมอ อหรืองานนั้นทำต่อได้ หรืองานนั้นปิดไปแล้ว".
- The C-level that owns a lane saves (`/session-save`) or closes (`/session-close`) the sessions in that lane: its
  PHs, its workers and its own sessions on any host. It picks the moment by its own priority. It never asks the
  CEO to save or close a session.
- Save or close a session only when at least one of these holds:
  1. It can be called back at any time: its transcript and resume id are kept (`state/locks/<name>.uuid` or the
     hub's `resume_uuid`).
  2. Its work can go on without it: the handover is filed (a `report` letter, `STATUS.md` or a LungNote item).
  3. Its work is closed: the portfolio row is closed or at 100%, its PRs are merged, and no open task names it.
  If none holds, finish the work or hand it over first. A PH at 100% with nothing pending is still closed at once
  by whoever sees it (CEO 28 Oct).
- How, by host:
  - Contabo: `scripts/session-kill.sh --status saved|closed <role>-<id>`. It also records the status in the hub.
  - winbox: one contabo card runs a sha256-pinned ps1 over `ssh winbox`. The ps1 stops only that session's
    claude.exe tree, and it stops without killing anything if terminal64 is in the tree.
  - Mac: a Remote Control session has no tmux, so `session-kill.sh` cannot end it. No route exists yet (#599):
    leave the session idle and record it. Never ask anyone, the CEO included, to type `/exit` in it.
  - On winbox and the Mac, record the status yourself: `bash scripts/hub/org-python.sh -m tools.session_status
    close --role <role> --session-id <id> --status saved|closed --note "<why>"`.
- A session that its lane C-level tells to save or close does so with the skill. If a step is refused, the session
  stops and sends one `blocker` letter. Nobody retries the step by another route.

## Each C-level runs its own work through pipes (CEO 2026-12-25 and 2026-12-26, every C-level and PH)

CEO, 26 Dec ~01:40 TH: "เขาจะได้ไม่ต้องทำ ผ่านคุณตลอดงานไหนเป็นของเขาโดยตรงทำผ่าน ท่อ + runcard ได้เลย".
- A pipe is a ready tool listed in `config/org-pipes.yaml`: owner lane, tool, card type, status, known faults.
  List them with `.venv/bin/python -m tools.org_pipes list --lane <lane>`; test them with `check`.
- The CTO builds and repairs pipes. The lane's C-level or PH runs them itself, on its own cases, and raises its own
  Run card where the pipe needs one. It does not send routine work to the CTO.
- Write to the CTO only when a pipe (1) has a bug, (2) needs an upgrade, or (3) does not exist yet. Send one letter
  with the pipe id, the exact command, the error and the Run card id.
- A pipe gives no new right. Money, secrets, deletion and posts to customers still need the CEO's card.

### When a Skill becomes a Code Gate or a Pipe (CEO 2026-12-26, Q-20261226-0206-ca69, all 5 CXOs)

CEO ruling on `Q-20261226-0206-ca69` (`2026-12-26T02:07:14.497Z`): `"ใช้เกณฑ์นี้ทั้ง 5 CXO (ผิดซ้ำ 2 งาน + นิ่ง 7 วัน = ด่าน, ซ้ำเกิน 3 ครั้ง = ท่อ, ร้าง 30 วันยุบ)"`. Plan: `docs/plans/lauren-tan-code-gates-transcripts-and-plan-2026-12-26.md` §5.
1. **New systems start as `SKILL.md`.** Day-1 safety uses existing shared money, secret, MD5 and pre-send gates, never premature custom pipes.
2. **Code Gate threshold:** `>= 2` independent misses (ADR 0026) + `100%` deterministic Yes/No check + rule stable `>= 7` days. Remove the duplicated prose ban from `SKILL.md` in the same PR (taste, story and humor stay in `SKILL.md`). Owner CXO proposes → CTO approves and merges.
3. **Pipe (`config/org-pipes.yaml`) threshold:** `> 3` manual repeats and `>= 4` expected runs/month (or a paid API / external send boundary). Owner CXO requests → CTO decides Go/No-Go (refuses volatile or low-ROI pipes).
4. **Zero-churn & ROI enforcement:** separate volatile thresholds and wordlists into YAML config (never hardcode them in Python engine code; the owner CXO edits config). Single-Door `PreToolUse` blocks legacy bypass paths once a pipe is `working`. `> 2` engine-code edits in `14` days triggers a CTO churn freeze (move volatile parts back to YAML or `SKILL.md`). `0` uses in `30` days flags `ต่ำกว่าเกณฑ์` in Monday tool-value reporting for consolidation or archive.

## Messaging another session (CEO 2026-10-13 & 2026-12-06, every C-level and PH, every machine)

- **Claude C-level / PH sessions (`SendMessage` or `send_to_cxo`):** Before sending, run `bash scripts/live-sessions.sh` (one call, every host, under 1k tokens) and send only to a name it prints, verbatim — never to a name from memory or an old ListAgents list; "N agents are named X" → re-send with the `[ref]` the error marks active. Design + rollout: `docs/ops/live-sessions.md`.
- **Antigravity (AGY) rooms on Mac / Contabo / Winbox (e.g. BlackLiquidity `project_head-bl-autoqueue` / `1ec08f78`, MYPASAKON `5e00df47`, Jade Tally `f22cf62a`):** `live-sessions.sh` hides AGY rows by default (`ORG_LIVE_SESSIONS_AGY=0`), and `SendMessage`/`send_to_cxo` cannot wake AGY rooms. Always discover and wake AGY rooms via `tools/send_to_agy.py` (skill `CXO_Protocol_AGYMessaging`):
  1. List AGY rooms: `bash scripts/hub/org-python.sh tools/send_to_agy.py list --host mac` (or `ORG_LIVE_SESSIONS_AGY=1 bash scripts/live-sessions.sh`).
  2. Send & wake immediately (`<0.2s` via `agentapi`): `bash scripts/hub/org-python.sh tools/send_to_agy.py send <box|uuid> "<message>" --from <role>-<sid> --host mac` — verify `[woke=True · agentapi]` on stdout. Never spawn raw `agy -p` over SSH against an open Desktop App room, and never ask the CEO to relay messages by hand.

## Contabo — one tmux server holds every session

- Every C-level, worker and SomPong pane runs in ONE root tmux server (`/tmp/tmux-0/default`).
  Whatever stops the systemd unit holding the server or its panes ends every session at once:
  a service restart did on 2026-10-02, an OOM kill of root's user manager on 2026-10-01.
- Before restarting ANY service on Contabo, look where tmux lives:
  `for p in $(pgrep -f '^tmux'); do echo $p $(tail -1 /proc/$p/cgroup); done`, and for panes
  `for pp in $(tmux list-panes -a -F '#{pane_pid}'); do tail -1 /proc/$pp/cgroup; done | sort | uniq -c`.
  If either names that service, do not restart it; tell the CEO.
- The server belongs in `org-tmux.scope`. `scripts/org-tmux-adopt.sh` moves a new server there
  and `scripts/install-org-tmux-adopt.sh` installs it (installed when
  `grep -q org-tmux-adopt /etc/tmux.conf` succeeds). A unit with systemd's default
  `OOMPolicy=stop` is stopped whole when the OOM killer kills one process in it.
- Start a new shared server from a service, or with `DBUS_SESSION_BUS_ADDRESS` and
  `XDG_RUNTIME_DIR` unset. Started from an ssh login, tmux 3.4 puts every pane under
  `user@0.service`, outside the server's scope.

## winbox — a live MT5 EA runs there (CTO Main 2026-10-29, every role, every machine)

**Closed 2026-12-23 (CEO, chat 13:49 TH: "ปิด EA ให้หน่อย").** `ea-live.ps1` mode is `off`, MT5 is not running, and the task
`MoonieX-EA-Watch` is disabled. The limits below bind again only after the CEO orders an EA back on; nobody starts MT5
from `C:\Program Files\MetaTrader 5` or enables that task without his order.

- MT5 on winbox runs PH ExpertAdvisor's EA: a dry run from 29 Oct, a real-money account from 30 Oct.
- Before any winbox reboot (`scripts/winbox-restart.sh`, `shutdown /r`, an update, a card),
  `ssh winbox powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\passg\ea-live\ea-live.ps1 flat` must exit 0.
  The EA closes its trades at 06:50 TH, so plan a reboot for 06:50–07:00 TH.
- Never kill `terminal64.exe` (MT5), by name or by pid. Never run the MT5 Strategy Tester on
  winbox while the EA is live: it shares the live install and data folder.
  - The one exception is the EA's own watchdog (PH ExpertAdvisor). It restarts MT5 when MT5 hangs
    or its .ex5/.set files change. That restart is part of the EA's design.
- Anything that has to break one of these goes to CTO Main first.

## Questions to the CEO go on a question card at once (CEO 2026-10-13 and 2026-10-30, every C-level and PH)

CEO, 30 Oct ~04:15 TH, after a PH asked him in chat: "อยากให้การใช้งาน RUn ใช้งานได้ทันที เมื่อติด Blocker นะ ยิ่ง PH ยิ่งควร … บังคับใช้ ทั้ง CXO และ PH เลย".
A question for the CEO (a choice, a go/no-go, "which one?", "is this the right account?") goes on a Run
Inbox **question card** the moment you have it, **even when he is typing in your chat**: org MCP `ask_ceo`,
CLI `tools/ask_run.py ask`. Never ask it in chat, never leave it waiting there, and never hand it to SomPong
to relay. A blocker that needs his hands (a decision, a tap, a login) goes on its card the same way.
The Stop hook `scripts/hook-phone-only-commands.py` refuses a C-level or PH reply that asks him something
with no card, or no `blocker` letter, in the same turn. He taps an answer on terminal.mooniex.com/run, and
`ask_run_wait Q-…` returns it. Only he can answer, and that hub record is his decision: cite the `Q-…` id
when you act on it. **A question card never replaces a command card.** Anything that runs a command,
spends money or touches a secret goes on a command card (`ask_run`, Face ID). Rules: skill
`ALL_Protocol_RunInbox` §Question cards. The Mac has a Run Inbox token and peer executor (`RUN_PEER_EXECUTOR=1`,
2026-11-02), so sessions on the Mac raise question and command cards directly with `tools/ask_run.py` and wait with
`tools/ask_run.py wait <id>`. winbox has had the same token since 18 Nov (RUN-20261117-2034-6e3f; CEO: "การส่ง Card RUN PH สามารถ ส่งได้ ไม่ต้องผ่าน CTO เลย เพราะ ฉันเป็นคนอนุมัติ"), so a session there raises its own question cards and its own command cards. A PH on any host raises its cards itself and never routes them through CTO Main. winbox still has no peer executor, so a command for winbox goes on a `--host contabo` card whose line runs over `ssh winbox`. Never leave a question waiting in chat.
[SUPERSEDED 2026-11-18] "winbox has no run-inbox token yet, so a session there sends the question as one `blocker` letter to a Contabo C-level" (CEO 2026-10-29).

## Secrets — Infisical rules in force (CEO 2026-09-25/26, every role, every machine)

- Every secret lives in Infisical (org `MoonieX`, one project per repo, envs `dev`/`prod`; org-wide
  credentials in `Org-Infra`, whose values only the CEO enters). Do not create or extend a `.env`. Since
  2026-10-26 (CEO, Q-20261026-0814-e94a) a C-level creates or deletes a provider key itself through
  `CTO_Procedure_KeyFetch`, in the key's own repo project. That project is the wall: on Infisical's free plan
  nothing moves into Org-Infra (CEO 2026-10-26, Q-20261026-1118-4d3d), the tools refuse Org-Infra, and nobody
  routes around that.
  A service reads its secrets through `infisical run` with its machine identity
  (`/etc/infisical/<host>.env`, root-only) — never read, copy or echo that file.
- A secret value never appears in chat, a screenshot, a log, a commit or a Run Inbox card. One that
  did is `leaked`: tag it in Infisical and rotate it (new key at the provider → Infisical → verify →
  revoke the old one).
- New key: provider-page name `<brand>-<project>-<env>-<access>-exp<YYYY-MM-DD>` (≤40 chars),
  variable `<PROVIDER>_[<WHICH>_]<KIND>[_<ACCESS>]` (no project/env/date/machine in it), required
  metadata (purpose, console_url, scope, expires, owner, created). Full rules, permissions and
  phases: `docs/design/secrets-infisical/PLAN.md` §3b–§6.
- Migration runs project by project starting on Contabo (P2 = MoonieX-LineAutomation). The owner of
  a service is told before its process is restarted under `infisical run`.

## Relay + Run cards: raise them, never ask first (CEO 2026-10-02, every role, every machine)

When a blocker needs the CEO's hands — a login (relay request, `relay-login`) or a command he must tap
(Run card, `ALL_Protocol_RunInbox` / `ask_run`) — **raise the request at once**. Do not ask in chat
"may I send a card?" and do not wait for him to say "send it": that costs him a turn. The card IS the
question — he approves or cancels it there. Say in one chat line what you raised (id + link + why).
Every new request also emails him (pass.gob1@gmail.com) as a reminder. What a card may contain is
unchanged (no secret values, exact bytes, red risk for root).


## The key `coo` in code means the COS (CEO 2026-12-27, Q-20261227-0252-9ad7)

The COO post became COS on 26 Dec. The stored key stays `coo` (hub rows, mailbox, units, `coo_*` tools and file names),
and `cos` is accepted as the same role. Write "COS" in text. Do not rename the stored key piece by piece.
Nobody opens a new COO post while the key stands: its letters and rights would land on the COS. The CTO first renames
the key everywhere, in one planned stop on the CEO's card (runbook on Contabo: `docs/plans/cos-rename-phase-c-runbook.md`).

## Emailing the CEO: one tool, four kinds (CEO 2026-10-02, C-level only)

The only way to email the CEO is the org MCP tool `email_ceo` (CLI `tools/email_ceo.py`). Read skill
`ALL_Protocol_EmailCEO` before the first send. The four kinds:

- `action`: a decision only he can make that blocks work. Buzzes his phone.
- `alert`: money, a customer or security is being hurt now. Buzzes.
- `done`: an order he gave is finished. Silent.
- `deadline`: one of his to-dos is due within 24 h. Goes in the 08:00 digest only.

Never send progress, FYI, or anything he can read in this chat now. The hub enforces the caps: 3 mails
per session per Thai day (an alert is exempt), 20 for the org, and a duplicate within 6 h is refused.
A worker never mails him; it reports to its C-level.
