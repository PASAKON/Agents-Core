# Video Breakdown Pipeline (G1 Approved Stack) — How To Run (CMO / CGO)

> **G1 test tools; the one-command version for any clip is G2.** (The winbox runners below take `--s2`/`--s1`/`--s3` and `--script-tsv` for the G1 benchmark harness; G2 is COS's call.)

Locked decisions from G1 (`Q-20261227-1840-31bb`, `$0` cash / `0` Colab CU / `0` paid API calls):

| Part | Approved Engine | Measured Score | Host |
| --- | --- | --- | --- |
| Cuts | **TransNetV2** (default settings, unchanged from `g1_t4_runner.py`) | `S2 = 90.0 F1` (`0.40m`) · `S1 dissolves = 81.2 F1 ±0.1s / 84.1 ±0.2s` (`0.90m`) | `winbox` CPU (`g1-cpu-proof` venv, `BELOW_NORMAL`) |
| Speech | **faster-whisper `large-v3 int8 vad_filter=False` (NO `initial_prompt`)** | `S2 CER_norm = 11.3%`, `99.7%` cov · `S3 = 96.3%` cov (`3.66m`) | `winbox` CPU (`g1-cpu-proof` venv, `BELOW_NORMAL`) |
| On-screen text | **EasyOCR `1 fps` + locked `subtitle-band` v2** (no 2 fps OCR) | `S1` un-tuned vs frozen source key (`band_65_75`): `@1.0s = 52.8`, `ov = 59.7` | `winbox` CPU (`g1-cpu-proof` venv, `BELOW_NORMAL`) |
| Compact Read file | **`shot_summary.tsv`** (`±2.0s duration_match` guard + `drop_pts`) | 1 row per shot (`~9 KB` for 23 shots vs `~68 KB` raw JSON) | Contabo (pure code, 0 tokens) |

Not adopted: `initial_prompt` glossary (dropped `S3` outro & hallucinated `"โปรดติดตามตอนต่อไป"`, `128.4%` cov), `rea-video`, 2 fps OCR, SFX beat-subtraction filter.

## Commands (run via one Run card when touching `winbox`; `$0`)

### 1. Cuts (TransNetV2 on winbox CPU)
```bash
bash scripts/hub/org-python.sh tools/g1_transnet_winbox.py \
  --s2 /path/to/clip_a.mp4 \
  --s1 /path/to/clip_b.mp4 \
  --out /opt/MoonieXHQ/Work/<job>/transnet
```

### 2. Speech (faster-whisper `large-v3 int8 vad=False`, NO prompt)
```bash
bash scripts/hub/org-python.sh tools/g1_whisper_winbox.py \
  --s2 /path/to/S2.mp4 \
  --s3 /path/to/S3.mp4 \
  --script-tsv /path/to/SCRIPT_v2.tsv \
  --out /opt/MoonieXHQ/Work/<job>/whisper
```

### 3. Subtitle-band extraction (1 fps EasyOCR JSON → locked v2 band)
```bash
.venv/bin/python tools/video_breakdown_g1.py subtitle-band \
  --ocr /path/to/<clip>.ocr.json \
  --out /opt/MoonieXHQ/Work/<job>/subtitle_band.json
```

### 4. Wire Whisper transcript into breakdown JSON + build `shot_summary.tsv`
```bash
.venv/bin/python tools/video_breakdown_g1.py merge-speech \
  --breakdown /path/to/breakdown.json \
  --transcript /path/to/whisper_entry.json \
  --out /path/to/breakdown_merged.json

.venv/bin/python tools/video_breakdown_g1.py shot-summary \
  --breakdown /path/to/breakdown_merged.json \
  --expected-duration 78.40 \
  --retention-json /path/to/retention_by_sec.json \
  --out /path/to/shot_summary.tsv
```
- `--expected-duration` enforces the **`±2.0 s duration_match` guard** (raises `ValueError` loudly and refuses to write a table on mismatch).
- `--retention-json` is optional (`{"0": 100.0, "1": 96.5, ...}`); when omitted, `drop_pts` prints **`not measured`** (never `0`).
- **Rule:** Never commit clips, frames, answer keys, or third-party repos into git. Keep everything under `/opt/MoonieXHQ/Work/`.
