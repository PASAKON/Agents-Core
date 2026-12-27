# CMO daily production without a card per run (design, CTO 28 Dec 2026)

Request: CMO letter 28 Dec 01:20 TH, relaying the CEO (01:19 TH, QG-20261227-1810-5da9). The relay is not an approval.
The CEO approves the amounts himself on ONE red card, after the code is reviewed. Nothing runs without it.

## Shape
One root service on Contabo with no AI in it. The CMO files a job; the service checks it and runs it, or refuses it.
1. **Three job kinds, nothing else:** `flow_shoot` (tools/flow_shoot_card.py), `bl_tts` (tools/fal_tts.py),
   `drive_archive` (md5 read back by id, two fixed folder ids, never deletes, `_vN` on a name clash; allows only
   `mp4, mov, png, jpg, webp, wav, mp3`, and refuses everything under `Work/MoonieXCare`).
   The service builds the argv itself from checked fields. The job never carries a command, a path outside its work
   folder, a model outside the list, or its own cap.
2. **Grant verification (revised 28 Dec 2026 after CTO review):** C-level rooms on Contabo run as root too, so a
   root-owned file `/etc/org-flags/cmo-daily-grant.yaml` is NOT a security wall by itself. At every run, the service
   also looks up `card_id` in the Run Inbox hub and requires: `risk=red`, `status=done`, `exit_code=0`,
   `approved_by=CEO`, and the card text contains the canonical SHA-256 hex digest of the grant file **WITHOUT the
   `card_id` line** (breaks the circularity between `card_id` and its own hash). `tools/write_cmo_daily_grant.py`
   computes that hash in `--dry-run`, takes `start_date`/`flow_week1_end_date`/`end_date` from arguments, injects
   `card_id` from `RUN_CARD_ID` at apply time, verifies `--expected-sha256`, and writes root-owned `0644` atomically.
   Missing, unreadable, symlink/hardlink, non-root, group/world-writable, past its end date, or unverified in the hub =
   refuse. **What this still does not stop:** a root session that edits the service code itself.
3. **Caps in code (single ledger row per run):** the child (`flow_shoot_card.py` / `fal_tts.py`) owns
   `PipeSpendReservation` and the hub's spend ledger row (receiving `RUN_CARD_ID` + `ORG_PH_LANE=cmo`). The parent
   enforces the grant's daily and weekly caps (Bangkok day/week) and charges the full reservation BEFORE starting the
   child so a crash or timeout (`TimeoutExpired`) never forgets spend; it reconciles to the real reported cost after.
   `process_queue()` runs **at most one paid job per start** (`drive_archive` may follow), checks global preconditions
   once (leaving the whole queue untouched and sending 1 alert/day/reason on failure), leaves transient cap/balance/
   stopped-kind refusals queued, moves only job-level faults to `refused/`, and sends the CMO 1 summary letter per run.
   `maybe_send_cfo_daily()` holds `runner.lock` only for load/check and reload/save — never during network send.
   Flow reserves only the selected-shot estimate from the grant's `flow_credit_per_shot` table (never the whole day's
   remainder). The month caps in `config/spend-budgets.yaml` still apply on top.
4. **Same job twice** (same content hash) is refused; a third redo (by `redo_of` OR `job_id`) needs a normal card.
5. **Stops itself:** 2 failures in a row, **the FIRST timeout** (child runs in its own process group so the whole
   subtree is killed on timeout), a login or captcha, or any cost above its reservation stops that kind for the day
   and sends one urgent alert to the CMO and one to the CTO (exit non-zero if alert delivery fails). It never
   retries a paid call by itself.
6. **Code it runs:** compares every guarded file (service, grant writer, children, spend libs, hub/alert tools
   `spend_ledger.py`, `ask_run.py`, `send_to_cxo.py`, `config/spend-budgets.yaml`, `with-org-db-env.sh`, `ilag_rest.py`,
   and direct project imports) byte-for-byte against `origin/main` with a clean working tree. Does not require
   `HEAD == origin/main` because Contabo's live checkout HEAD may be a local merge commit.
7. **Off switch & CFO digest:** delete the grant file, or one tap on the rollback script. A daily systemd timer
   (`23:30 TH` = `16:30 UTC`) runs `--cfo-report` to send the CFO one line a day: runs, spend, room left.

## CFO ruling (letter 28 Dec 01:22 TH) and what version 1 takes from it
- Flow: 280 credits a day to 3 Jan 2027, then 145; also 1,960 then 1,015 a week. Each run logs its clip id.
- fal: ceilings $1.25 a day, $4.20 a week, $0.95 a call. Version 1 uses $0.50 a day for BL voice, inside $4.20 a week.
  Refuse all fal jobs when the live balance is under $3.00 or cannot be read (no fallback provider).
- Every figure lives in YAML and in the root-owned grant, not in Python.
- Lipsync and ElevenLabs are NOT in version 1; each keeps its card.
- CFO review on 11 Jan 2027.

## Before it goes live
Tests for every refusal above, a dry run with a real job of each kind, CTO review plus a security review, then the CEO's card.
