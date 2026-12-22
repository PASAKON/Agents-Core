# Spoken PASAKON Voice DNA, Dynamic Volume Envelope & 6-Band Studio Mic EQ

Measured on **2026-12-19** from **16 viral `@mypasakon` TikTok episodes** (`39.58 min` / `2,374.9 s` of active speech, `148` full breath units, `885` pauses transcribed word-for-word with millisecond timestamps via ElevenLabs **`scribe_v2`**) paired against their original written Google Docs scripts and **6 pure BGM-free raw studio mic recordings** of Golf Pasakon (`48 kHz`, `SNR 30.5–62.6 dB`).

---

## 1. Why "AI-Written Dialogue" Sounds Fake vs How Golf Actually Speaks Live

When Golf reads a script in front of the camera, he **never recites written prose verbatim**. Across the 16 viral clips, his spoken word count expands **`1.25x–2.07x`** over the written draft because he unpacks compressed written sentences into **live conversational thought-steps**.

### Measured Cadence & Millisecond Pause Architecture (`885` pauses)
- **Median speaking rate:** **`5.02 syllables/sec`** (conversational, never rushed newsreader speed).
- **Short sub-phrase breath (`120–250 ms`, `31.4%` of all pauses, median `160 ms`):** Splits speech every **`~17 syllables` (`~3.3 s`)**.
- **Full thought unit (`>= 280 ms`, `148` units):** Median **`26.5 syllables` (`86.5` Thai chars, `5.38 s`)**.
- **Mid-clause pivot (`251–349 ms`, `8.7%`, median `300 ms`):** Separates setup from explanation.
- **Pre-emphasis dramatic pause (`350–650 ms`, `5.6%`, median `400 ms`):** Placed **immediately before** a crucial number, rule, warning, or UI action so the next word punches `+2.09 dB` louder:
  - `[540 ms] -> "อันนี้สำคัญมาก Server..."`
  - `[380 ms] -> "ทันทีครับ โดยการ..."`
  - `[620 ms] -> "เฉพาะบัญชีนี้เท่านั้น..."`
- **Topic reset (`> 650 ms`, `0.6%`, median `900 ms`):** Used only once or twice per video at major act transitions.

---

## 2. The 7 Linguistic Laws of Real Spoken PASAKON Voice

| Feature | Written Script Drafts (16 Docs) | Real On-Camera Speech (`scribe_v2`) | Mandatory Rule When Writing Spoken PASAKON Scripts |
|---|---|---|---|
| **`"เนี่ย"` (Topic Pointer)** | **`0` times** | **`113` times (`2.85/min`)** | Place `"เนี่ย"` right after the topic noun or condition 2–3 times per minute (*"ปกติเนี่ย เวลาผมดูกราฟ..."*, *"ทำไมกราฟเนี่ย มันถึงกระโดดเป็นกบเลย"*, *"ในปี 2026 เนี่ย..."*). |
| **Where `"นะครับ"` Goes** | Placed mechanically at the end of every sentence | **`91.3%` (`492/539`) MID-BREATH** right after a noun/topic; **`62.2%` of breath units end NAKED** | **Stop using `"นะครับ"` as an AI full-stop!** Tag the topic mid-sentence (*"ห้าอันดับโบรกเกอร์นะครับ ที่ฝากขั้นต่ำ..."*, *"ชายผู้นี้นะครับ มีชื่อว่า..."*) and let **`~60%` of sentences land naked on the punch word** (*"...ราคาพุ่งเกือบสามเท่า"*, *"...เปลี่ยนเป็นสีตรงข้ามเด็ดขาด"*). |
| **`"นะฮะ"` Softener** | **`0` times** | **`22` times** | Sprinkle 1 `"นะฮะ"` in explanatory/story episodes to keep consecutive `"นะครับ"` tags from sounding robotic (*"ห้าอันดับแรกเนี่ยที่ราคาขึ้นแรงที่สุดในโลกนะฮะ มีอะไรบ้าง"*). |
| **Viewer Addressing** | `"คุณ"` `34`, `"เรา"` `19`, `"เพื่อนๆ"` `6`, `"ทุกคน"` `3` | **`"เรา"` `83` (`4.4x`), `"คุณ"` `56`, `"ทุกคน"` `16` (`5.3x`), `"เพื่อนๆ"` `14` (`<1/clip`)** | Open hooks with **`"ทุกคนเชื่อไหมว่า..."` / `"ทุกคนเคยคิดแบบนี้ไหมว่า..."` / `"ทุกคนรู้หรือเปล่าว่า..."`** or a sharp claim; reason together using **`"เรา"`**; coach 1-on-1 with **`"คุณ"`** (*"ให้คุณทำตามแค่นี้"*); use **`"เพื่อนๆ"` at most ONCE per clip** (never every paragraph!). |
| **`"ผม"` Density & Ellipsis** | `40` | **`91` (`2.3/min`)** | Use `"ผม"` only for personal proof, testing, or honesty (*"ผมเรียกมันว่า..."*, *"ผมพูดตรงๆ นะครับว่า..."*, *"ผมทำ Research มาแล้ว"*). **Drop `"ผม"` (`0`)** during step-by-step chart/app instructions. |
| **Thinking-Aloud Bridges** | `"ก็คือ"` `2`, `"เพราะฉะนั้น"` `0`, `"แน่นอนว่า"` `1`, `"ใช่ครับ"` `1` | **`"ก็คือ"` `28` (`14x`!), `"เพราะฉะนั้นแล้ว"` `9`, `"แน่นอนว่า"` `8`, `"หรือเปล่า"` `7`, `"ใช่ครับ/ถูกไหมครับ"` `3`** | Bridge cause-and-effect with **`"ก็คือ"`**, **`"เอาจริงๆ แล้ว"`**, **`"ผมพูดตรงๆ นะครับว่า"`**, **`"เพราะฉะนั้นแล้ว"`**, and validate what the viewer is thinking with **`"ใช่ครับ"`** or **`"ถูกไหมครับ"`**. |
| **Natural Self-Repair / Micro-Pause** | `0` (polished essay) | **1–2 subtle live human clarifies per clip** | Add **1 natural human mid-thought narrow/clarify** per 45–60s script (*"คนที่เทรดแพ้มาจำนวนมาก... บางคนนะครับ อาจจะไม่ได้แพ้เพราะกราฟไม่แม่น แต่แพ้ตั้งแต่..."*). Never write cartoonish fake stutters (`"เอ่อ... อ่า..."`). |

### Real Side-by-Side `Written Draft -> Spoken Live on Camera` Examples

1. **Clip #1 (`228.9K views` — M15 เปลี่ยนสี):**
   - **AI/Written style:** *"นี่อาจจะเป็นเทคนิคที่ผมใช้หากินง่ายที่สุด ขั้นที่ 1 ปรับ Timeframe เป็น 15 นาที ไม่ต้องใส่ Indicator"*
   - **Golf Real Spoken (`scribe_v2`):** *"นี่เป็นเทคนิคที่ผมหากินง่ายที่สุด และใช้บ่อยที่สุดในปีนี้ครับ... ผมเรียกมันว่า M15 เปลี่ยนสี... ใช่ครับ ชื่อมันอาจจะฟังดูบ้านๆ ที่ผมเอามาสอนในช่องของผมมากกว่าห้าครั้งแล้ว เพราะผมอยากให้คุณได้ลองใช้มันจริงๆ... โดยขั้นที่หนึ่ง คุณไม่ต้องติดตั้ง Indicator ใดๆ ทั้งสิ้น ให้คุณทำตามแค่นี้ ปรับ Time Frame ของกราฟของคุณเป็นสิบห้านาที"*
2. **Clip #5 (`84.6K views` — 3 ข้อได้เปรียบ):**
   - **AI/Written style:** *"ทุกคนเชื่อไหมว่าผมได้เปรียบกว่าคนอื่นเมื่อรู้ 3 ข้อนี้ หลายคนเทรดแพ้เพราะเลือกโบรกเกอร์ผิด"*
   - **Golf Real Spoken (`scribe_v2`):** *"ผมได้เปรียบจากการเทรดมากกว่าคนอื่น ถ้าผมใช้สามสิ่งนี้นะครับ... ผมพูดตรงๆ นะครับว่า คนที่เทรดแพ้มาจำนวนมาก บางคนนะครับ อาจจะไม่ได้แพ้เพราะการเทรดไม่เป็นนะครับ แต่แพ้ตั้งแต่เริ่มต้นแล้ว ก็คือการเลือกโบรกเกอร์นะครับ"*
3. **Clip #11 (`15.4K views` — เทรดใน TradingView):**
   - **AI/Written style:** *"ทุกคนเคยคิดไหม ถ้าเราเทรดใน TradingView ได้ ความสะดวกมันจะขนาดไหน"*
   - **Golf Real Spoken (`scribe_v2`):** *"ปกติเนี่ย เวลาผมดูกราฟ ก็จะดูที่ TradingView ถูกไหมครับ... ทุกคนเคยคิดแบบนี้ไหมว่า ถ้าเราสามารถที่จะดูกราฟใน TradingView ไปด้วย แล้วก็ Trade ใน TradingView ไปด้วยเนี่ย มันจะสะดวกสบายกับเราขนาดไหน... เอาจริงๆ แล้ว ผมก็มี Indicator ที่ผมใช้ประจำนะครับ"*

---

## 3. ElevenLabs `eleven_v4_turbo` Synthesis & Punctuation-to-Pause Grammar

### Canonical API Payload (`JsGBqUZeHzHwzdyan0af`)
Query anytime via `.venv/bin/python tools/mypasakon_voice_master.py voice-settings`:
```json
{
  "voice_id": "JsGBqUZeHzHwzdyan0af",
  "model_id": "eleven_v4_turbo",
  "output_format": "mp3_44100_128",
  "voice_settings": {
    "stability": 0.40,
    "similarity_boost": 0.85,
    "speed": 1.02
  }
}
```
*(Measured note: `eleven_v4_turbo` ignores/forbids `style` and `use_speaker_boost`. Dropping `stability` from the flat `0.50` default to **`0.40`** while raising `similarity_boost` to **`0.85`** at `speed: 1.02` unlocks Golf's real pitch inflection and mid-sentence `"นะครับ / เนี่ย"` bounce.)*

### How to Encode Golf's Exact Millisecond Pauses in Thai Text for `eleven_v4_turbo`
- **Single space (` `)** between `14–20` syllable sub-phrases -> generates Golf's **`140–220 ms` short breath** (`median 160 ms`). Do **not** put spaces between every 3–4 Thai words (causes choppy AI staccato).
- **Comma + space (`, `) or newline** -> generates Golf's **`270–330 ms` clause pivot** (`median 300 ms`).
- **Ellipsis (`... `)** right before a key number, rule, or `"ใช่ครับ"` / `"ก็คือ"` punch -> generates Golf's **`380–450 ms` pre-emphasis pause**, which `tools/mypasakon_voice_master.py` detects automatically to trigger a **`+1.55 dB` post-pause attack surge**!
- **Chunking:** Keep each API call `<= 650` spoken chars (`<= 42 s`) aligned to dramatic beat breaks so vocal energy never droops.

---

## 4. Dynamic Volume Envelope & 6-Band Golf Studio Mic EQ Preset

### Measured Acoustic Gap (`6` Pure Raw Golf Studio Mic Files vs Raw `eleven_v4_turbo`)
Normalized so `600–2,000 Hz` Core Vowel band = `0.00 dB`:

| Band | Frequency Range | Golf Real Studio Mic | Raw `eleven_v4_turbo` | Raw Error | After `mypasakon_voice_master.py` | Residual Error |
|---|---|---:|---:|---:|---:|---:|
| **Sub / Proximity** | `40–90 Hz` | `-9.40 dB` | `-21.45 dB` | `-12.05 dB` | `-11.52 dB` | `-2.12 dB` |
| **Chest Resonance** | `90–250 Hz` | **`+7.48 dB`** | `+1.70 dB` | **`-5.78 dB` (thin!)** | **`+7.58 dB`** | **`+0.10 dB`** |
| **Low-Mid Warmth** | `250–600 Hz` | `+6.78 dB` | `+5.62 dB` | `-1.16 dB` | `+7.09 dB` | **`+0.31 dB`** |
| **Core Vowel (Anchor)** | `600–2,000 Hz` | `0.00 dB` | `0.00 dB` | `0.00 dB` | `0.00 dB` | **`0.00 dB`** |
| **Upper-Mid Presence** | `2,000–5,500 Hz` | `-17.82 dB` | `-17.03 dB` | `+0.79 dB` (hard) | `-17.55 dB` | **`+0.27 dB`** |
| **Top Air / Synthetic Sheen** | `5,500–12,000 Hz` | **`-28.06 dB`** | `-25.12 dB` | **`+2.94 dB` (AI hiss!)** | **`-27.38 dB`** | **`+0.68 dB`** |

### Dynamic Volume Envelope Profile (Measured across 16 Clips)
1. **Opening Hook (`0–5.5 s`):** Crisp forward presence (`+0.45 dB` envelope focus).
2. **Post-Pause / Number Emphasis (`after >= 350 ms pause`):** Golf hits the first `420 ms` of post-pause emphasis phrases **`+2.09 dB` mean (`+4.83 dB` P75)** above his narrative baseline.
3. **Human Subglottal Tail Decay:** Across breath units `>= 1.25 s`, Golf's volume naturally tapers **`-2.34 dB`** over the final `22–25%` of the breath (whereas raw TTS stays flat right up to the last syllable).
4. **Close-Mic Micro-Dynamics:** Golf's real studio mic active `50 ms` std is **`5.80 dB`** (`crest 18.38 dB`) vs raw `eleven_v4_turbo` `7.12 dB` (`crest 19.85 dB`).

### Mandatory Mastering Command (Every Track 2 Episode)
Never ship raw ElevenLabs output or the old `highpass=f=70` chain (which stripped Golf's `90–250 Hz` chest fundamental!). Always run **`--pace-mode smart-overlap`** (`Q-20261219-1234-5a11` default across `MYPASAKON` & `BLACK LIQUIDITY`):
```bash
/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python \
  /Users/gob/MoonieXHQ/Agents/Core/tools/mypasakon_voice_master.py master \
  --chunks chunk_01.mp3 chunk_02.mp3 chunk_03.mp3 \
  --pauses-ms "300,400" \
  --pace-mode smart-overlap --overlap-ms 135 \
  --output voice_master_14lufs.mp3 \
  --json-report voice_master_eq_report.json
```
Dialogue-pacing modes (`--pace-mode {smart-overlap,overlap,dead-air,natural}`, available on both `master` and standalone `pace` for `BL` & `MPK`):
- **`--pace-mode smart-overlap --overlap-ms 135 [--hold-ranges "t0-t1,..."]` (DEFAULT — CEO `Q-20261219-1234-5a11` + Thinking-Pause Rule):** 2-Track Checkerboard Dialogue Overlap (Audio J-Cut `75–135 ms` over `>= 155 ms` narrative sentence breaks, `20 ms` tight gap on `115–154 ms` sub-phrases, `< 115 ms` Thai stop-consonant guard) **WHILE AUTOMATICALLY PROTECTING (`0` overlap, `220–800 ms` hold)** the **6 Protected Hold Zones**: (1) `3... 2... 1...` countdowns & viewer calculation prompts, (2) intentional dramatic/shock-number pauses (`>= 520 ms`, `--dramatic-pause-ms`), (3) rhetorical viewer questions, (4) explicit `--hold-ranges` UI button-tap / callout windows, (5) the Hook-to-Body transition reset (`~3.2–5.5 s`), and (6) the final closing CTA line.
- **`--pace-mode dead-air --dead-air-gap-ms 25`:** Tight Butt-Cut removing `>= 115 ms` inter-phrase Dead Air down to `25 ms` micro-breaths (use on step-by-step App Tutorials like `BL Module M15` paired with `250–400 ms` UI-tap step holds).
- **`--pace-mode overlap --overlap-ms 135`:** Full J-Cut overlap across all `>= 155 ms` phrase breaks without automatic hold-zone exemptions.

Verify any finished voice track (`mean_abs_tonal_error_db` must be **`<= 1.0 dB`**):
```bash
/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python \
  /Users/gob/MoonieXHQ/Agents/Core/tools/mypasakon_voice_master.py verify-eq voice_master_14lufs.mp3
```
