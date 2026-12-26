---
name: session-change-model
kind: protocol
owner: CTO
origin: mooniex-org
scope: >-
  Puts a C-level session back on the org standard model (the latest Opus, 1M context —
  CEO 2026-09-23) when it is running on a lighter model, by
  handing the CEO the exact /model and /effort commands to type. No tool lets
  the assistant switch its own model, and /model keeps the full session
  history. Shared by CTO/CFO/CGO/CMO. Tier table in
  decisions/0009-model-routing-policy.md.
description: PROTOCOL — Put a C-level session back on the org standard model (the latest Opus, 1M; effort is the CEO's own call, medium at spawn) when it is running a lighter model, and wait for CEO confirmation. Trigger on /session-change-model, when a C-level notices it is on Sonnet/an older Opus/GLM (old launcher, restart onto a stale default, a /model downgrade), or when a new model ships and the CEO asks to move to it.
created_by: human
audience: [cxo]
---

# Session Change Model — propose, confirm, hand off the exact command

**Always the latest model (CEO 2026-12-24):** "ตอนนี้อยากปรับใหม่เป็น Model ล่าสุดเสมอ". Every C-level
and PH runs the **newest Opus with the 1M context window** (`opus[1m]`, `policies/agents.yaml`; Opus 5.6 that
day). The yaml names the family, never a version, so a new release needs no edit; only Claude Code itself
must be up to date (`claude --version`). A session that is already running keeps its model until `/model` or a
restart. [SUPERSEDED 2026-12-24] "every C-level runs Opus 5.5" (since 2026-09-23). **Effort is not part
of the standard to restore:** every C-level and PH spawns at medium since 2026-10-14
(CEO, replaces xhigh: "ปรับเองด้วยมือ"), and the CEO raises or lowers it by hand. Never
propose an effort change.
The CMO is included again since 2026-10-14 (CEO, Q-20261014-0227-c918); its
2026-09-30 Sonnet 5.5 exception is over. Always read the role's row in
`policies/agents.yaml` before calling a session "below standard".
Workers keep their own tiers: Sonnet workers run `sonnet`; the two Opus workers (security_engineer,
devops_engineer) run `opus` @ xhigh.

So there is nothing to escalate *to* any more. This skill exists for the
cases where a C-level session is **below** the standard and should be put
back, and for the day a newer model ships and the CEO wants to move.

## Hard technical constraint — read this first

**No tool exists for the assistant to switch its own running model.** `/model`
and `/effort` are local commands the Claude Code CLI intercepts before they
ever reach the model as a turn — same mechanism as `/clear`, `/help`. This
skill cannot "execute" a switch on the CEO's behalf. Its entire value is in
the notice → confirm → tell-them-the-keystroke sequence below. Never claim
the switch happened until the CEO has typed it.

## When a session is below the standard — check before proposing

- [ ] Launched before 2026-09-23 on `claude-sonnet-5` (every C-level spawned
      that morning was; `ps -axo command | grep -- '--model'` shows the flag)
- [ ] Came back from `/terminal-restart` or a resume onto an older default
- [ ] Someone switched it down with `/model` for a cheap stretch of work
- [ ] Running on a GLM/other-provider offload (`CXO_MODEL_PROVIDER` set)

One match is enough to mention it. Surfacing it costs one line; the CEO can
decline.

## Propose — exact format

```
session นี้วิ่งอยู่บน <โมเดล/effort ปัจจุบัน> — ต่ำกว่ามาตรฐาน org
(Opus ล่าสุด 1M ตั้งแต่ 24 ธ.ค.)
ต้องการให้เปลี่ยนไหม?
```

Then **stop and wait** for a yes or no.

## On CEO confirm

Hand over the literal commands — this is the one step only the human can do:

```
พิมพ์ตอนนี้ได้เลย:
  /model opus[1m]

(หรือพิมพ์ /model เปล่าๆ แล้วเลือก Opus ตัวล่าสุด (1M context) จาก picker)
```

History carries over in full; only the prompt cache resets, so the first
turn after the switch is slower and costs more — that is expected, not a bug.
`/effort` changes the live effort directly (verified 2026-09-23: the CEO ran
`/effort` → xhigh and it applied to the running session). Effort is the CEO's own
choice since 2026-10-14: leave it out of the handoff unless he asks.

## On CEO decline

Continue at the current model. Say so plainly if it affects confidence in the
output. Don't re-propose on the same task unless its scope changes.

## After the switch lands

One short acknowledgment, then continue:

```
อยู่บน <Opus รุ่นที่วิ่งจริง> (1M) ต่อจากนี้
```

## Output format

```
🔼 MODEL — below org standard
Current : <model> @ <effort>
Standard: latest Opus (1M) (effort: the CEO's call, medium at spawn)
Status  : PROPOSED — waiting for CEO confirm
```

After resolution, append one line: `Resolved: SWITCHED` / `Resolved: DECLINED`.

## Operating rules

- Source of truth: `policies/agents.yaml` (what the launchers actually pass)
  and `decisions/0009-model-routing-policy.md` (why). If they disagree, the
  yaml is what runs — fix the ADR.
- A newer model shipping is **not** a reason to switch on your own: the CEO
  decides the standard; this skill only hands over the command once he has.
- Worker tiers are set per role in `policies/agents.yaml` and apply on the
  next spawn. A worker that feels under-powered says so in its report and the
  CTO re-delegates it at a higher tier (see `roles/_worker_shared.md`) — not
  this skill.
- One proposal per session state. Wait for an explicit yes/no.

## Field notes

- 2026-09-23 [WRONG] whole skill — it assumed C-levels default to Sonnet 5 and escalate to Opus 5; the CEO made Opus 5.5 (1M) @ xhigh the C-level default and moved the Opus workers to Opus 5.5 @ xhigh, Sonnet workers unchanged. Rewritten from "escalate" to "restore the standard" · evidence: CEO order in session cto-a29c7576 (fork 7f03193e); `policies/agents.yaml` now resolves cto/cfo/cgo/cmo → `claude-opus-5-5[1m]` xhigh; `claude -p --model claude-opus-5-5[1m] --effort xhigh` answered OK headless · status: promoted
- 2026-09-23 [MISSING] §On CEO confirm — the old text said effort could not be changed live ("may need a relaunch with --effort"); `/effort` does change it in the running session · evidence: CEO ran `/effort` → "Set effort level to xhigh" in this session · status: promoted
- 2026-09-29 [MISSING] §whole skill — the description fires "when a new model ships and the CEO asks to move to it", but the body only covers C-level sessions; moving a WORKER tier to a new model touched 13 files, and the pins sit outside agents.yaml: `tools/delegate.py` fallback id, `claude-home/settings.json` modelSettings, `tools/token_profile.py` PRICES (exact-key lookup, so a new id prices as None), `scripts/hook-cache-cold-warn.py` label, `scripts/mcp-borrow.sh` + `tools/cookierun_teachers.py` `claude -p` pins, `policies/permissions.md` mirror, `roles/_worker_shared.md` + `roles/cto.md` tier text. `git grep -nE "claude-<old-id>([\"' ]|$)"` minus docs/results finds them all; finished A/Bs (tools/rtk_ab) keep the old id · evidence: af89076a (Sonnet 5 → 5.5, CEO 2026-09-29) · status: pending
- 2026-09-30 [SUPERSEDED] §Standard "every C-level runs Opus 5.5" — CEO ruling: the CMO runs Sonnet 5.5 (1M) @ xhigh because it owns the automation lane; body now carries the CMO exception and the rule to read the role's agents.yaml row before calling a session below standard · evidence: CEO order in session cto-92788a12, commit d8caa8cf (agents.yaml cmo row, roles/cmo.md), claude -p smoke OK · status: promoted
- 2026-10-14 [SUPERSEDED] §Standard "Opus 5.5 with the 1M context window at effort xhigh" — CEO ruling 10:05 TH via SomPong: every new C-level and PH spawns at medium and the CEO sets effort by hand ("ปรับเองด้วยมือ"); the skill no longer treats effort as part of the standard or proposes an /effort change · evidence: policies/agents.yaml cto/cmo/cgo/cfo/coo effort medium, branch cto-c34459eb/ceo-rulings-1000 · status: superseded
- 2026-12-24 [SUPERSEDED] §Standard "Opus 5.5" and the `/model claude-opus-5-5[1m]` line — CEO ruling: "ตอนนี้อยากปรับใหม่เป็น Model ล่าสุดเสมอ". The rows now name the family; `opus[1m]`, `sonnet`, `haiku` ran claude-opus-5-6 (1M), claude-sonnet-5-6, claude-haiku-5-5 on Claude Code 2.1.354, read from `modelUsage` · evidence: cto-c93d9ff5, 2026-12-24 · status: promoted
