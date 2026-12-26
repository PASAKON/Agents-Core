# Credit Balance Snapshot (`tools/credit_balance.py`)

Offline, stdlib-only data pipeline for the CEO's iOS Scriptable credit-balance widget.
It reads local files only (no network calls, no secrets) and writes `/opt/usage/credit-balance.json` atomically (`tmp` + `os.replace`).

Config: `config/credit-balance.yaml` (thresholds, top-up URLs, labels, budget; `deposits: []` stays empty in the public repo).
Local deposit ledger: `state/credits/deposits.jsonl` (never committed).

## Rows

A row is **dropped** whenever its value is `<= 0` or its source reading is missing/invalid.
`total_usd` sums `usd` rows only (`flow` and `colab_cu` are excluded from `total_usd` but still counted in `low_count`).
A row is flagged `"low": true` when `value <= threshold` (rows without a configured threshold are never flagged low).

| Row `id` | Unit | Low threshold | Source | Estimated | Meaning & how it updates |
|---|---|---:|---|---:|---|
| `openrouter` | `usd` | `5` | `state/spend_guard/snapshots.jsonl` (last line, `openrouter.balance`, `ok == true`) | No | Live prepaid OpenRouter balance from `tools/spend_guard.py`. Omitted if the last snapshot line is missing, garbled, or `ok != true`. |
| `fal` | `usd` | `5` | `state/spend_guard/snapshots.jsonl` (last line, `fal.balance`, `ok == true`) | No | Live prepaid fal.ai balance from `tools/spend_guard.py`. Omitted if the last snapshot line is missing, garbled, or `ok != true`. |
| `google_free` | `usd` | _(none)_ | `state/credits/deposits.jsonl` (+ any `deposits` in `config/credit-balance.yaml`) minus `state/credits/google-spend.jsonl` | Yes | Estimated remaining balance of free Gemini credit. Spend draws from `google_free` first before touching `google_paid`. Drops off once drained to `0`. |
| `google_paid` | `usd` | `5` | `state/credits/deposits.jsonl` (+ any `deposits` in `config/credit-balance.yaml`) minus overflow spend in `state/credits/google-spend.jsonl` | Yes | Estimated remaining balance of CEO paid Gemini top-ups. Drawn only after `google_free` reaches `0`. |
| `flow` | `credits` | `1000` | `state/credits/manual.jsonl` (last entry for `id == "flow"`) | No | Remaining Google Flow credits, recorded manually by CEO or agents whenever read from Flow. |
| `colab_cu` | `cu` | `50` | `state/credits/manual.jsonl` (last entry for `id == "colab_cu"`) | No | Remaining Google Colab compute units, recorded manually by CEO or agents whenever read from Colab. |

## Output JSON shape

Written atomically to `/opt/usage/credit-balance.json`:

```json
{
  "at": "2026-12-16T10:00:00+00:00",
  "currency": "USD",
  "total_usd": 74.05,
  "low_count": 1,
  "budget_usd": 80,
  "rows": [
    {
      "id": "openrouter",
      "label": "OpenRouter",
      "value": 12.5,
      "unit": "usd",
      "low": false,
      "topup_url": "https://openrouter.ai/settings/credits",
      "source": "spend_guard",
      "estimated": false,
      "as_of": "2026-12-16T09:45:00+00:00"
    }
  ]
}
```

`max` is included on a row when configured under `max:` in `config/credit-balance.yaml` (and defaults to total `google_free` deposits for `google_free`).

## How to update

### 1. Generate the widget snapshot

```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python tools/credit_balance.py snapshot
```

Optional flags: `--out PATH`, `--config PATH`, `--data-root PATH` (defaults to `$ORG_ROOT` or repo root).

### 2. Record Flow or Colab balances (`set`)

Whenever the CEO or an agent checks Flow or Colab:

```bash
python3 tools/credit_balance.py set flow 2400 --note "Google AI Ultra"
python3 tools/credit_balance.py set colab_cu 120 --note "Colab Pro+"
```

Setting `0` drops the row from the next snapshot.

### 3. Record a Google Gemini deposit (`deposit`)

Appends a JSON line `{"ts","id","usd","thb"?,"date","note"}` to `state/credits/deposits.jsonl` (never edits `config/credit-balance.yaml`):

```bash
python3 tools/credit_balance.py deposit google_free 50 --date 2026-12-16 --note "Free Gemini credit"
python3 tools/credit_balance.py deposit google_paid 10 --thb 350 --note "Top-up"
```

### 4. Record paid Gemini API calls (`spend`)

Other tools call this after a paid Gemini call to append to `state/credits/google-spend.jsonl`:

```bash
python3 tools/credit_balance.py spend google 0.04 --by bl_scripter
```

Spend is deducted from `google_free` first; any overflow beyond `google_free` is deducted from `google_paid`.
