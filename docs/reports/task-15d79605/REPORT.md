# task-15d79605 — the `--backend gemini` fallback is DeepSeek, not Gemini

CEO 2026-12-16 (Q-20261216-0128-d227, and the chat order of 08:35 that first asked for the fallback): no
Gemini top-up, so a Google failure retries the call once on OpenRouter with DeepSeek, not with Gemini. This
report holds numbers only: no post text, no approved example, no key material (this folder is in a public repo).

## The totals line (the one the CTO asked for)

```
spent $0.0065 of $0.4 over 30 calls; slots {'ok': 22}; wrote /opt/MoonieXHQ/Work/line-autopost-gemini-run2-2026-12-16/week/week.jsonl compare.md summary.json
```

Every acceptance point in the feedback holds on that run: **22 of 22 rows `ok`, 0 malformed** (first reply
1/22 malformed, after the retry 0/22), every row `backend_used=openrouter` and
`model_used=deepseek/deepseek-v4.1-flash`, Google answering 402 on all 30 calls as predicted.

## What changed

`scripts/line_autopost/gen_week.py`:

- `DEFAULT_FALLBACK_MODEL = "deepseek/deepseek-v4.1-flash"` and
  `DEFAULT_FALLBACK_PROVIDER = DEFAULT_PROVIDER` (`wafer/us`) — the model and the provider the
  `openrouter` route already pins. `--fallback-model` / `--fallback-provider` still override both.
- The fallback endpoint is now `resolve_endpoint(...)` alone. `as_gemini_route()` — which forced the Gemini
  reply budget (8192) and dropped the reasoning switch — is deleted; `resolve_endpoint()` already returns
  the endpoint's own prices, its own `max_tokens` and its own reasoning capability.
- So the fallback route keeps the **DeepSeek reply budget (`MAX_TOKENS` 900)** and the reasoning switch, and
  is priced at DeepSeek's own prices under the same `--max-usd` cap. Only the Google-direct route carries
  `GEMINI_MAX_TOKENS` 8192, which exists because Gemini's thinking is mandatory and billed as output.
- Rows gained `model_used` (the model of the route that answered), `summary.json` gained
  `routing.rows_by_model_used` beside `rows_by_backend_used`, and `compare.md`'s per-slot marker now names
  the model as well as the route. Without it a row from `--backend gemini` read `model: gemini-3.8-flash`
  next to `backend_used: openrouter`, i.e. as if Gemini had written a post DeepSeek wrote.
- The startup line now prints each route's own `max_tokens` and the fallback's prices, so a run's log says
  which budget and rate each route ran at.

`--backend openrouter` is unchanged in behaviour: same payload, same provider pin, `max_tokens` 900,
reasoning switch, `usage.cost` pricing, no `/endpoints` read for a fallback (there is none).

## The real dry run (numbers only)

| | |
|---|---|
| command | `tools/infisical_setup.py run Agents-Core prod -- <venv>/python scripts/line_autopost/gen_week.py --start 2026-12-16 --end 2026-12-20 --rooms VIP,TradeTech --dry-run --max-usd 0.40 --calendar-file <out>/ff_thisweek.json --out /opt/MoonieXHQ/Work/line-autopost-gemini-run2-2026-12-16/week` |
| window | 2026-12-16 to 2026-12-20 (see the note on 21–27 Dec below) |
| slots | 22 (6 daily, 4 weekend, 12 pre-news) |
| calls | 30 — 22 first replies, 1 schema retry, 7 rewrites |
| routes | `{"openrouter": 30}`; 0 answered on Google (402, prepay credits 0, on every call) |
| fallbacks | 30, i.e. every call, each logged `fallback: google 402 -> openrouter`; per row 15 rows fell back once, 6 twice, 1 three times |
| `backend_used` | `{"openrouter": 22}` — every row |
| `model_used` | `{"deepseek/deepseek-v4.1-flash": 22}` — every row |
| statuses | `{"ok": 22}` |
| malformed rate | first reply 1/22 = 0.0455; after the retry 0/22 = 0.0 |
| gate | 0 rows rejected (`gate_rejected: 0`), 7 slots flagged and rewritten (6 `repeat_phrase`, 2 `too_similar`) |
| spend | **$0.006515 of the $0.40 cap** (per-row costs sum to the same $0.00651541) |
| spend per call | $0.000217; per slot $0.000296 |
| reply budget | `{"google": 8192, "fallback": 900}` |
| wall clock | ~53 s (10:06:58 to 10:07:51 CET), about 2.4 s per slot |
| exit code | 0 |
| posted / queued | `dry_run: true`, `posted: 0` — nothing was posted or queued |

Against the same tool's DeepSeek baseline (`/opt/MoonieXHQ/Work/line-autopost-2026-12-16/`, 24 slots,
`deepseek/deepseek-v4.1-flash` pinned to `wafer/us`, `{"ok": 24}`, $0.004508): the fallback route here costs
$0.000217 per call against the baseline's $0.000188, the difference being the 30 calls against 24 and a
system prompt of 21261 characters.

## Two things the run had to work around, neither of them spend

- **21–27 Dec still cannot be planned.** `ff_calendar_nextweek.json` answers **HTTP 404** (the week is
  unpublished), so a run over 21–27 Dec stops at setup with `cannot read the ForexFactory feed ... (HTTP 404)`
  and spends nothing. 16–20 Dec is the same window the first run used, and the last week the feed covers.
- **The week feed rate-limits by IP, hourly.** My own earlier plan-only reads spent the allowance, so the
  first attempt at the real run died at setup with `cannot read the ForexFactory feed ... (HTTP 429)` — exit 2,
  no key used, no call made, no output written. The run above then read the feed **once**, saved it, and ran
  with `--calendar-file` on those exact bytes (the tool's own option; the plan is identical — 22 slots, same
  worst case — to a plan-only run made from the live feed minutes earlier). One saved feed file exists at
  `<out>/ff_thisweek.json` for a re-run.

## Tests

`/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_line_autopost.py` — **144 passed, 0 failed,
0 skipped**, 32 s, offline (`urlopen` and sockets refuse; HTTP is a fake).

New or rewritten coverage:

- the default fallback model is `deepseek/deepseek-v4.1-flash` on `wafer/us`, and it is not a Gemini id;
- a fallback call is **sent** with `max_tokens` 900 and the reasoning switch, and **reserved** at DeepSeek
  prices with the 900 budget — not at 8192 and Gemini's $0.75/$3.75;
- `summary.json` carries `reply_budget {google: 8192, fallback: 900}`, one budget per route;
- a fallback reply with no `usage.cost` is charged at the fallback's prices, never Google's;
- the Google route alone carries `GEMINI_MAX_TOKENS`, and its reserve is priced at its own budget;
- `model_used` / `rows_by_model_used`: DeepSeek on a fallback row, the Gemini id when Google answers, the
  DeepSeek default on `--backend openrouter`.

The new assertions are not vacuous: run against the pre-change bytes from `HEAD`, all three of "the default
fallback model is DeepSeek", "the default fallback provider is wafer/us" and "the fallback budget is
`MAX_TOKENS`, not 8192" **fail**.

## Branch and PR

Branch `agent/developer-task-15d79605`, pushed to origin. Commits: `d3cd049a` (the fallback model, provider
and budget), `67923ad7` (`model_used`), plus this report. **No PR is open** — the CTO asked for it to be left
to them, and the auto-mode classifier refused `gh pr create` in the previous iteration anyway. Nothing is
waiting on a PR: the branch has no CI run of its own.

## Not checked / risk

- The fallback's 900-token budget is proven for DeepSeek on `wafer/us` by the 22/22 `ok` run above; the
  Google-direct route's 8192 budget is **still only proven by tests** — no call has ever reached Google,
  because its prepay has been empty all day (402 on all 30 calls here, 44 of 44 in the first run).
- No slot's post was written by Gemini, so nothing here compares Gemini's Thai voice with DeepSeek's, and
  the CEO's original question (Q-20261215-2037-d843, compare the two on one week of posts) is still open
  until Google's prepay is funded.
- The 21–27 Dec window is unproven end to end: it needs the next-week feed, which is 404 today.
- The run read the week feed from a saved copy rather than fetching it live (`--calendar-file`). The bytes
  are the live feed's own, and a plan-only run from the live feed minutes earlier gave the identical 22-slot
  plan and $3.6872 worst case, but the two paths were not compared byte for byte.
