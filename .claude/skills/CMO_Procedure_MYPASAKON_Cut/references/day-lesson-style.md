# Day lesson style (7-day beginner series)

Source: Day 1 "ชื่อกราฟบอกอะไร ก่อนดูราคา", approved by the CEO on card `Q-20261221-1714-cae0`:
"ชอบมาก เซฟ ไว้เป็น สกอลหน่อยนะ เวลา AGY Editor ทำตามจะได้ เหมือนแบบที่คุณทำ คิดแบบคุณได้เลย
สี text การจัดวาง motion การสอน อธิบายยังไงให้คนเข้าใจ" (spelling tidied).

Use it for every Day lesson. Where it differs from the general rules in `SKILL.md` (large two-tone
text instead of pill subtitles, series badge top right), this file wins for this series only.

Renderer and cue list: Drive `Day1` Edit Kit, `DAY1_EditKit_v2.zip` `1NyAjaMd0SaN7Yk3XwXGp4IATRV5J2Kmy`
(`day1v2.py`, `edit.tsv`, `spot_chart.py`, `mix2.py`). `v3` `1l1J5o8xAn6ytJSxYwu59WNWLw8ZaZjV6` adds only the motion cover.
Copy `day1v2.py` as the starting point of the next Day; do not rebuild the look from memory.

## 1. How to teach (decide this before any design)

The viewer has never traded. One idea per episode. Order:

| Step | Do | Day 1 example |
|---|---|---|
| 1 Hook | Name who it is for, then what to look at first | "ใครกำลังหัดเทรด Forex" / "ก่อนดูกราฟ ดูตรงนี้ก่อน" |
| 2 Point | Show the real screen and box the exact spot | real EUR/USD chart, box on the pair name |
| 3 Split | Break the thing into parts; each part lights when spoken, plain Thai name under it | EUR = ยูโร, USD = ดอลลาร์ |
| 4 Money example | Real object, small numbers, change ONE thing only | 1 EUR coin: $1.10 yesterday, $1.20 today, "=" then +$0.10 |
| 5 Name it | Only now give the term | FOREX = เทียบค่าเงินสองสกุล |
| 6 Transfer | Same reading on two new cases | XAU/USD (MT5 + gold bar), BTC/USD (MT5) |
| 7 Recap | All cases side by side, entering 0.34 s apart | EUR, XAU, BTC with Thai names |
| 8 Prove | Real dated data with source and the caveat | Coinbase 17:52 then 18:00, "ยังไม่รวมค่าธรรมเนียม" |
| 9 Homework | One question, two choices said aloud, ask for a comment | more or fewer dollars |

- Say it so a child follows: short words, no undefined term, repeat the same sentence shape.
- A made-up number carries "ตัวอย่างสมมติ" or "กราฟสมมติ" on screen the whole time it is visible.
- Picture follows voice: nothing appears before it is said, and it stays long enough to read.

## 2. Colour

| Use | Value |
|---|---|
| Normal text | `#FFF8E9` |
| The new or key word | `#FFDB56` |
| Up candle / down or wrong line | `#58EDAC` / `#FF725F` |
| Text outline / drop shadow | `#311E10` / `#241509` |

One line is white plus gold: white carries the context, gold carries what is new ("หนึ่งดอลลาร์ **สิบเซนต์**").
Backgrounds behind diagrams: a related photo, blurred, 26% brown `rgb(99,61,27)`, darkened top and bottom.
Real screens and charts stay sharp; only the darkening gradient lies over them.

## 3. Type and layout (1080x1920)

- Kanit Bold (labels SemiBold, source lines Regular). Outline 3 px plus a shadow 5 px lower.
- Header left: "Mypasakon" Sacramento 46 at x=204 y=317, gold rule y=354, date 21 px y=399.
- Header right: series badge at x=876 y=318, "DAY1 | อ่านชื่อกราฟ" 20 px under it.
- Source / credit line y about 480-550, 22-37 px. Hero object or diagram y about 650-1100.
- Big keyword 115-140 px (y about 1150-1270). Spoken phrase 90 px at y=1382, 2-4 words.
- Legal footer at y=1885. Nothing important below y=1455 and nothing near the right icon rail.
- Much empty space: one object plus one phrase at a time. No boxes around the whole screen, no cards, no emoji, no fake buttons.

## 4. Motion (small, and only to point)

| Event | Motion |
|---|---|
| Text in | 0.27 s: rises 24 px (ease-out cubic), scale 0.86 to 1 with a 4% overshoot |
| Part being spoken | white turns gold, then an underline draws across in 0.33 s |
| Spot on a screen | gold outline box; for a moving price a ring pulsing 13-31 px |
| Video shot / still | slow push-in 5% / 14% over the shot |
| Section change | gold diagonal wipe, 0.28 s, used twice only (hook to body, examples to "read it yourself") |
| Chart | the same chart stays, the new candles arrive one by one; no re-entry animation |

## 5. Sound

Music bed 0.072 with a 2 s fade out, light room ambience, one SFX per visual event at 0.39,
aligned on its peak (41 in 87 s). The voice stays in front and the last word stays audible after the chime.

## 6. Later CEO feedback (Day 2 and 3)

- Phone steps use real full-screen recordings the viewer can tap along with; box the button being named.
- The hook states what the viewer will be able to do. Close each step with a child-level summary.
- Never reuse footage already shown in an earlier Day.
- Thai TTS must read เดโม่ / บัญชีทดลอง correctly; listen before rendering.
