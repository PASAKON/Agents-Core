# task-15d79605: `--backend gemini` (Google direct) with a one-shot fallback to OpenRouter

CEO order of 2026-12-16 (Q-20261216-0128-d227 and the 08:35 chat override): default to Gemini 3.8 Flash
called direct on Google's OpenAI-compatible endpoint, and fall back to OpenRouter on the same model when
Google fails. Only numbers are here: no post text, no approved example, no key material (this folder is in
a public repo).

## What changed

`scripts/line_autopost/gen_week.py` gained `--backend gemini|openrouter` (default `gemini`).

- `gemini`: `POST https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`, key from
  `GEMINI_API_KEY` (injected per run, never written down), a bare model id (default `gemini-3.8-flash`), no
  provider pin and no `/endpoints` read. Priced from a table in the file (read from
  ai.google.dev/gemini-api/docs/pricing on 2026-12-16: $0.75 in / $3.75 out per MTok), because Google's
  OpenAI-compatible reply carries tokens and no `usage.cost`; a model absent from the table stops the run
  before the first paid call.
- One-shot fallback: a 402, 429, 5xx or no answer at all (a timeout) retries the call once on OpenRouter
  with `google/gemini-3.8-flash` pinned to `google-ai-studio`, priced from that endpoint's own prices. It
  logs `fallback: google 402 -> openrouter` and every row records the route it used (`backend_used`).
- A JSON or schema failure does **not** fall back: the same route retries once (the normal retry), then the
  slot goes `malformed`. A 400/401/403 stays fatal, as before.
- One `--max-usd` covers both routes; each route's reserve is priced at its own rates and its own reply
  budget. Non-Google status codes are unchanged.
- `--backend openrouter` is unchanged: same payload, same provider pin, `max_tokens` 900, reasoning switch,
  `usage.cost` pricing.

The real run then found a second defect, fixed in the same branch: the reply budget. Gemini 3.8 Flash's
reasoning is mandatory (OpenRouter's model metadata: `"reasoning": {"mandatory": true}`; Google's endpoint
has no way to switch thinking off) and its thinking tokens are billed and counted as output, so the
900-token budget inherited from the DeepSeek path is spent thinking and the JSON never closes. Both Gemini
routes now carry `GEMINI_MAX_TOKENS` 8192 and send no reasoning switch (`as_gemini_route()`); the
`openrouter` backend keeps 900 and its switch. `summary.json` now records `reply_budget` per route.

## The real run (numbers only)

| | |
|---|---|
| window | 2026-12-16 to 2026-12-20 |
| why not 21 to 27 Dec | those days cannot be planned today: `ff_calendar_nextweek.json` answers HTTP 404 (the week is unpublished), so the slot plan is empty. 16 to 20 Dec overlaps the DeepSeek baseline most |
| command | `tools/infisical_setup.py run Agents-Core prod -- <venv>/python scripts/line_autopost/gen_week.py --start 2026-12-16 --end 2026-12-20 --rooms VIP,TradeTech --dry-run --max-usd 1 --out /opt/MoonieXHQ/Work/line-autopost-gemini-2026-12-16/week` |
| slots | 22 |
| calls | 44 (2 per slot: one attempt, one retry) |
| routes | `{"openrouter": 44}`, 0 on Google: Google answered 402 (prepay credits 0) on every call |
| fallbacks | 44 — every call, logged as `fallback: google 402 -> openrouter`, `backend_used=openrouter` on all 22 rows |
| spend | $0.326971 of the $1 cap |
| statuses | `{"malformed": 22}` |
| malformed rate | first reply 22/22 = 1.0, after the retry 22/22 = 1.0 |
| gate | 0 slots reached the gate (it runs only on a valid post) |
| wall clock | 336 s (09:15:27 to 09:21:03 CET) |
| latency per slot | min 12 s, mean 15.3 s, max 18 s (21 of 22 slots measured; ceil to 1 s) |
| exit code | 0 |

Every reply was cut off mid-JSON: `rejected_reply_tail` is 44 to 81 characters on all 22 slots while the
schema allows up to 3 bubbles of 200 characters. Nothing was posted or queued (`dry_run: true`, `posted: 0`).

## Against the DeepSeek run

Baseline `/opt/MoonieXHQ/Work/line-autopost-2026-12-16/` (same tool, older pipeline: no rewrite pass and no
per-slot timing), 2026-12-16 to 12-21, `deepseek/deepseek-v4.1-flash` pinned to `wafer/us`:

| | DeepSeek | Gemini (all calls on the fallback route) |
|---|---|---|
| slots | 24 | 22 |
| statuses | `{"ok": 24}` | `{"malformed": 22}` |
| gate pass | 24 | 0 (never reached) |
| calls | 24 (1 per slot) | 44 (2 per slot) |
| spend | $0.004508 | $0.326971 |
| spend per slot | $0.000188 | $0.014862 |
| latency | not recorded | mean 15.3 s per slot |

Full per-slot table and three sample slots side by side: `/opt/MoonieXHQ/Work/line-autopost-gemini-2026-12-16/compare.md`.

## Branch, PR, deliverables

- Branch `agent/developer-task-15d79605`, pushed to origin, up to date with `origin/main` (merged `origin/main`
  at `3ab34565` in, no conflicts). Commits: `11947d5b` (the switch and the fallback), `8dbaa03f` (the reply
  budget), `35201900` + this one (the report).
- **The PR is not open.** `gh pr create` is refused by the auto-mode classifier as [External System Writes]
  (three attempts: heredoc body, one-line body, `--body-file`; the first also came back [Excess Sensitive
  Detail]). Reported to CTO Main with the exact command; not retried by another route. Nothing else is
  waiting on it: `gh run list --branch agent/developer-task-15d79605` is empty, so the branch has no CI run.
- Run artifacts (outside the repo, as the brief requires): `/opt/MoonieXHQ/Work/line-autopost-gemini-2026-12-16/`
  — `week/{week.jsonl,summary.json,compare.md}` (compare.md there is the tool's own real-post comparison),
  `compare.md` (the model-vs-model comparison) and `compare_build.py` (the script that builds it).

## If a second run is approved

`--plan-only` on today's calendar, with the fix in place: 22 slots, worst case (every slot using both
attempts and a rewrite) $3.6872 against the $1 cap — the budget of 8192 is what raises it, and the cap still
holds, the tool stops before it and exits 3. The run's own spend should stay near the first run's: 8192 is a
ceiling on the reply, not a reservation.

## Tests

`/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_line_autopost.py` — 142 passed, 0 failed,
0 skipped, 32 s, offline (urlopen and sockets refuse, HTTP is a fake).

New coverage: the default backend is Gemini and its body carries no OpenRouter fields; a 402, a 429, a 5xx
and a timeout each fall back exactly once per call and are charged once; per-row `backend_used`; a schema
failure does **not** fall back (6 calls on Google, 0 on OpenRouter); a 400 stays fatal; the price table and
the reserve math on both routes; one cap covering both routes; a cap that fits Google but not the fallback;
a missing `GEMINI_API_KEY`; the key never printed; `--backend openrouter` byte-identical to before; the
Gemini reply budget and the absent reasoning switch on both Gemini routes.

## Not checked / risk

- The fix for the reply budget is verified offline (payload, reserve, summary) but not by a live call: this
  run was made before it, and a second run is a spend the brief did not name. Asked CTO Main; until it
  answers, treat "8192 is enough for Gemini 3.8 Flash's thinking plus the JSON" as unproven. It is the only
  open question in this task.
- No Gemini slot produced a post, so nothing here says whether Gemini's Thai voice beats DeepSeek's — the
  comparison above is cost, attempts, latency and the failure mode only.
- The baseline's rows have no rewrite pass and no latency, and its window is one day longer (24 vs 22
  slots): the two columns are not like-for-like beyond per-slot cost.
- `backend_used` is exercised live only on the fallback route (44 of 44 calls); no call reached Google, so
  the Google-direct body and price path are proven by tests only.
- The 21 to 27 Dec window is unproven end to end: it needs the next-week feed, which is 404 today.
