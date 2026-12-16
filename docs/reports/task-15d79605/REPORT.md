# task-15d79605: `--backend gemini` (Google direct) with a one-shot fallback to OpenRouter

CEO 2026-12-16 (Q-20261216-0128-d227 and his chat order of 08:35): no Gemini top-up; the fallback
is DeepSeek-style OpenRouter, not OpenRouter-Gemini. Only the numbers are here: no post text, no
approved example, no key material (the reports folder is in a public repo).

## What changed

`scripts/line_autopost/gen_week.py` gained `--backend gemini|openrouter` (default `gemini`).

- `gemini`: `POST https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`, the key
  from `GEMINI_API_KEY` (the spend card injects it), a bare model id (default `gemini-3.8-flash`), no
  provider pin and no `/endpoints` read. Priced from a table in the file, read from
  ai.google.dev/gemini-api/docs/pricing on 2026-12-16 ($0.75 in / $3.75 out per MTok), because the
  OpenAI-compatible reply carries tokens and no cost.
- A Google 402, 429, 5xx or no answer at all (a timeout) retries the call once on OpenRouter with the
  same model (`google/gemini-3.8-flash`, provider pinned to `google-ai-studio`). Every fallback prints
  `fallback: google 402 -> openrouter`, and every row records `backend_used`.
- `--backend openrouter`: unchanged (same payload, same provider pin, same `usage.cost` pricing).
- One `--max-usd` cap covers both routes; the reserve of each route is priced at that route's rates.

## The real run (numbers only)

| | |
|---|---|
| window | WINDOW |
| reasons for the window | REASONS |
| command | COMMAND |
| slots | SLOTS |
| calls | CALLS |
| routes | ROUTES |
| fallbacks | FALLBACKS |
| spend | SPEND |
| statuses | STATUSES |
| gate | GATE |
| malformed | MALFORMED |
| wall clock | WALL |

## Tests

`/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_line_autopost.py` — TESTS.

## Not checked / risk

RISK
