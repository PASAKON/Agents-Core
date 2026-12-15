# task-18e49e05: dry-run LINE OpenChat weekly post generator

CEO order 15 Dec 2026 (relayed by the COO). Brief: `state/ph-briefs/line-autopost-weekly-openrouter.md`.
**This branch only generates text into a folder. It posts nothing, queues nothing and touches neither the live queue nor winbox.
The paid run has NOT been made.** CTO Main merges, raises the spend card, the CEO approves it.

## What `scripts/line_autopost/gen_week.py` does

One stdlib-only Python file, written to the spend-tool contract (`config/spend-tools.txt`, Console `docs/run.md` §Spend label):
no relative imports, absolute paths, `argparse(allow_abbrev=False)`, `--max-usd` once, no argv forwarded to another program,
no cwd needed, so it runs as a labelled script card from `git show <sha>:<path>`.

1. **Calendar.** Fetches the ForexFactory week (`https://nfs.faireconomy.media/ff_calendar_thisweek.json`, text only, no key). Feed times are US Eastern;
   they are converted to Bangkok (UTC+7; +12 h in December). Only `High` (red-folder) events count. `--calendar-file` reads a saved copy instead.
2. **Slot plan** (per room, per day, Bangkok): one `daily` post at 09:05 (VIP) / 09:25 (TradeTech) on market days; one `prenews` post 30 minutes before each red-folder
   event, events within 60 minutes of each other share one post, only inside 08:00 to 23:30; `weekend` posts at 11:05 / 11:25 on Saturday and Sunday (market closed).
3. **Voice.** System prompt = `CMO_Standard_HumanVoice_TH` + `CMO_Standard_GobAndG_LineVoice`, both read with `git show origin/main:<path>` (working-tree fallback; sha256 recorded in `summary.json`).
   Both exist on origin/main today. Platform-safety and Field-notes sections are dropped from the prompt. The 7 golden bursts are kept.
4. **Examples.** Past `posted` messages per room from LineAutomation `queue.db`, opened `file:...?mode=ro`, filtered to the current voice (1 to 3 short lines, no banned glyphs).
5. **Model call.** OpenRouter `chat/completions`, `usage:{include:true}`, `provider:{order:[tag], allow_fallbacks:false}`, `max_tokens` 900, temperature 0.7.
   `response_format` is `json_schema` (strict) when the pinned endpoint lists `structured_outputs`, else `json_object`.
   The endpoint, its prices and its input modalities come from the free keyless `GET /api/v1/models/<model>/endpoints`; an unknown `--provider` tag stops before any paid call (exit 2) and lists the real tags.
6. **Validate, retry once, then mark malformed.** Each reply is checked against the schema below, plus policy flags (URL, buy/sell call, "unlimited" claim, emoji, `**`, formal `20:30` clock) and the repo's `scripts/check-post-text.sh`.
   A bad reply gets one retry that shows the model its rejected text and the errors. A second failure marks the slot `malformed`. A good reply that fails the gate or the flags is `rejected` (text kept for the compare).
   Near-duplicates (>= 85% similar) across rooms or earlier posts are rejected too.
7. **Cost cap.** Before every call the script prices the worst case from the pinned endpoint's own prices: prompt UTF-8 bytes (+64 per message) counted as tokens, plus 900 output tokens.
   The call is sent only if `spent + reserve <= --max-usd`. Otherwise it prints `spend cap reached: spent X of N USD`, writes what it has, marks the rest `skipped_cap` and **exits 3**.
   Spend is the reply's `usage.cost` (else tokens x price, else the whole reserve).
8. **Malformed rate.** Logged to stdout and `summary.json`: first-reply malformed rate and rate after the retry.
9. **Key.** `OPENROUTER_API_KEY` from the environment; fallback is the Infisical project `MoonieX-Option` / `prod` (same as `tools/fal_tts.py`). It is sent only in the Authorization header
   (not on redirects), is redacted from every file and every line printed, and is stripped from the `git` / checker child environment.

Outputs in `--out` (refuses a folder that already holds `week.jsonl`):

- `week.jsonl`: one row per slot (status, bubbles, topic, event_ids, event table, `needs_image`, attempts, flags, gate result, cost, errors).
- `compare.md`: each generated post beside the real queued or posted post of the same room within 3 hours of that slot (one real row per slot).
- `summary.json`: totals, spend, call count, malformed rates, voice sha256s, notes.

Exit codes: 0 done, 2 bad args or setup or three dead slots in a row, 3 cap reached, 4 no key or the key was refused.

## The schema (one post)

```json
{
  "type": "object", "additionalProperties": false,
  "required": ["bubbles", "topic", "event_ids"],
  "properties": {
    "bubbles":   {"type": "array", "minItems": 1, "maxItems": 3,
                  "items": {"type": "string", "minLength": 2, "maxLength": 200}},
    "topic":     {"type": "string", "minLength": 2, "maxLength": 80},
    "event_ids": {"type": "array", "maxItems": 6,
                  "items": {"type": "string", "pattern": "^E[0-9]{1,2}$"}}
  }
}
```

`event_ids` must be ids that appear in that slot's event table (`E1`, `E2`...); `prenews` must cite at least one, `weekend` none. Each bubble is one line (no line break).
The strict wire copy sent to OpenRouter drops `minItems`, `maxItems`, `minLength`, `maxLength` and `pattern` (providers reject them); the script enforces them locally.

## The spend card (for CTO Main to raise; CEO taps)

Merge the branch first, then pin the card to the merged commit on origin/main (`<SHA>`):

```bash
python3 tools/ask_run.py create --host contabo \
  --why "Dry-run the weekly LINE post generator for 16 to 21 Dec: text only, nothing is posted" \
  --expected "24 slots in /opt/MoonieXHQ/Work/line-autopost-2026-12-16, malformed rate printed, spend under 1 USD" \
  --script Agents-Core@<SHA>:scripts/line_autopost/gen_week.py \
  --spend-provider openrouter --spend-estimate 0.03 --spend-cap 1 \
  --spend-how "24 slots x about 1 call x (about 15k prompt tokens x \$0.05/MTok + about 300 out x \$0.48/MTok), wafer/us" \
  --timeout 1800 \
  -- --start 2026-12-16 --end 2026-12-21 --rooms VIP,TradeTech \
     --model deepseek/deepseek-v4.1-flash --max-usd 1 \
     --out /opt/MoonieXHQ/Work/line-autopost-2026-12-16 --dry-run
```

- The card needs `OPENROUTER_API_KEY` in the card's environment or the Infisical fallback working on Contabo (not verified live, see below).
- Worst case the script itself computes before the first call (every slot using both attempts, priced with the byte-count reserve): **$0.084** for this week. Expected about $0.03. The cap of $1 is far above both.
- To see the plan and worst case first, at no cost and with no key: add `--plan-only` and drop nothing else (`--dry-run` is still required).

## What the real week looks like (from `--plan-only` on today's data)

- **24 slots, not 35.** 2 rooms x (6 days of daily/weekend posts) + 12 pre-news. The brief's 35 assumed pre-news posts for days the feed does not cover.
- The feed covers **only 14 to 18 Dec**. 19, 20, 21 Dec have no calendar data: Sat 19 and Sun 20 get weekend posts, Mon 21 gets a `daily` post marked `covered: false` (no events listed).
- 2 pre-news events fall outside the posting window (04:45 NZD GDP, 07:30 AUD Employment) and are listed under `notes`.
- **`queue.db` is a stale snapshot** (61 rows, 21 May to 13 Aug): 0 usable approved examples, and no real post for any 16 to 21 Dec slot. `compare.md` will say "no real queued or posted post for this room within 3 h of this slot" for all 24. The compare table works (proved by a test with a seeded queue), but this week has nothing to compare against. A fresh queue.db copy would fix that; I did not touch the live one.
- `deepseek/deepseek-v4.1-flash` reports `input_modalities: text, image`, so the vision question in the brief is answered from the endpoint metadata. I did not send an image.
- `wafer/us` is the quantized (mxfp4) endpoint at $0.05 in / $0.48 out per MTok. Thai quality on it is for the bake-off to judge.

## Verification

- `tests/test_line_autopost.py`: 87 tests, offline (urlopen and sockets refuse, HTTP is a fake). Covers schema validation, retry, the cost cap, the malformed-rate math, key redaction, read-only queue.db, the argparse rules, slot planning, tz conversion and the real `check-post-text.sh`.
- Guards proven by mutation on a scratch copy, not on the tracked file: removing the cap check fails 4 tests, removing redaction fails 2, setting one attempt fails 3.
- Zero-cost rehearsal (scratch, chat stubbed, real calendar copy + real endpoint metadata + real skills + real checker): 24 slots, 33 calls, the pipeline wrote all three files.
- Not run: any real OpenRouter chat call.
