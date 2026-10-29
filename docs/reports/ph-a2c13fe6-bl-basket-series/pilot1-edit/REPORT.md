# Pilot 1 edit (BL basket) - Remotion, arms A and B

Task task-b9a532b7. Code: `prototypes/bl-basket-remotion/`. Media is not in git.

## Deliverables

| arm | file | duration (ffprobe) | voice |
|---|---|---|---|
| A | `~/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1/A.mp4` | 31.339 s (video 31.333 s, 940 frames) | `A_pilot1_no6.wav`, 26.92 s |
| B | `~/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1/B.mp4` | 26.581 s (video 26.567 s, 797 frames) | `B_pilot1_no6.wav`, 22.16 s |

Both: 1080x1920, h264, AAC 48 kHz, 30 fps. Same component, same shots, same graphics. Only `timings/A.json` vs `timings/B.json` differ (voice wav and where the words fall).
Contact sheets (24 frames each, 6x4): `contact-sheet-A.jpg`, `contact-sheet-B.jpg` in this folder.
Render command: `BL_MEDIA=~/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1 npm run render:A` (and `:B`).

## Timings

- Tool: `whisper-cli` with `ggml-large-v3-turbo-q5_0` (downloaded from Hugging Face, 574 MB, kept in `~/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1-work/`, not in the public dir, not in git). Only a test tiny model was on the Mac.
- Whisper gave phrase-level segments, not words, and misspelled Thai (`ตาหลา`, `ผิดฟัง`, `อยู่ในแต่กล้าแล้ว`, `ปิดจ้อ`). Wording is taken from the script, not whisper.
- Whisper segment ends ran loose (A `ข้อแรก` 4.54 vs speech onset 4.65). Phrase edges are the speech spans from ffmpeg `silencedetect` (-35 dB, 0.1 s), matched to the script phrases by order and checked against the whisper segments.
- Word times inside a phrase are spread by grapheme count, so they are interpolated. In arm B three spans hold two or three script phrases with no pause between them (`ถ้าคุณเทรดถึงตีสอง ทุกคืน ติดกันหนึ่งปี`, `เพราะห้องสว่าง หัวยัง…`, `ตัวที่ผมแนะนำ อยู่ในตะกร้าแล้ว`); those split points are estimates (`interpolated: true` in the JSON).
- Files: `prototypes/bl-basket-remotion/timings/A.json`, `B.json` (script phrases, words, voice clock `vs/ve`, output clock `start/end`, shot list, raw whisper segments). Rebuild with `npm run timings`.

## Beats (output clock, seconds)

| shot | A | B | clip |
|---|---|---|---|
| hook + title "เทรดถึงตี 2 ทุกคืน 1 ปี" | 0 - 4.33 | 0 - 3.52 | clip67 |
| point 1 + red card 1 | 4.33 - 9.77 | 3.52 - 7.83 | clip70 (A plays at 0.93x, clip is 5.04 s) |
| point 2 + red card 2 | 9.77 - 14.71 | 7.83 - 11.96 | clip15, muted |
| point 3 + red card 3 (PLACEHOLDER) | 14.71 - 19.92 | 11.96 - 16.33 | clip70 re-used, zoom on screen, dark blue grade |
| turn + title "คนที่รอด ไม่ได้เก่งกว่า" | 19.92 - 24.62 | 16.33 - 20.43 | clip77 |
| PRODUCT SLOT, black card "PRODUCT" | 24.62 - 28.62 | 20.43 - 24.43 | none |
| CTA + "อยู่ในตะกร้า" + basket arrow | 28.62 - 31.34 | 24.43 - 26.57 | clip69 |

Cuts sit in the pause before the next beat. clip84 not used. All clip audio is muted; the only sound is the voice wav.

## Voice gap

The wav is cut at 24.62 s (A) / 20.43 s (B), inside the pause before `ตัวที่ผมแนะนำ`. The second part starts 4.0 s later. `ffmpeg silencedetect` on the rendered files finds one silence of 4.59 s (A, 24.32 - 28.91) and 4.54 s (B, 20.15 - 24.69): the 4.0 s gap plus the natural pauses either side. Line 6 can be spliced into that gap, which sits fully under the PRODUCT card.

## Graphics

- Captions: Kanit 800 (`@remotion/google-fonts`), 80 px, white `#F4F6F7`, active word `#F4DF14`, ink stroke 16 px. Whole phrase shows, the active word turns yellow with a small pop. Box x 120-840, bottom at y 1500 (bottom 20% starts at y 1536). Words are `nowrap`, so a line only breaks between words.
- Number cards: red `#E0202F`, neon glow, pop in at `ข้อแรก/ข้อสอง/ข้อสาม` (centre, y 700), then shrink to a badge under the AI label until the shot ends.
- Label "เนื้อหานี้สร้างด้วย AI": top-left, x 120, y 262, whole clip including the PRODUCT card.
- Background ink `#07080A`. No em dash and no « » in on-screen text.
- Titles wipe in left to right (expo out). Titles sit below the chin (y 890 hook/turn). The CTA title (y 1060) overlaps the pointing hand in clip69.

## Checks

- ffprobe: see table.
- No black gaps: 1 frame per 0.5 s, mean luma per frame. A: 63 frames, minimum 13 (at 14.5 s, the dark placeholder shot). B: 53 frames, minimum 14 (at 12.0 s, same shot). The PRODUCT card reads 17 (text on ink). Pure ink would read about 8, and none of the samples is near it.
- Contact sheets read as words: no word is cut across a line. Seen on the sheets: `ถ้าคุณ เทรด ถึง / ตีสอง`, `ปิดจอ แล้วก็ ยัง / หลับยาก`, `ขาดทุน แล้ว / อยากเอาคืน`, `เทรดเดอร์ ที่อยู่รอด / ในตลาด`, `แต่เขา จัดเวลา / นอนเป็น`.
- Defect found and fixed while checking: the title wipe used `clip-path: inset(0 …)`, which cut the vowel and tone mark off `อยู่`. It now insets -40% vertically; checked at full size on a CTA still.
- Loudness (not changed, same treatment on both arms): A -19.5 LUFS, B -20.1 LUFS.

## Placeholder

- Point 3 is clip70 re-used (zoomed on the laptop screen, dark blue grade). A Veo bedroom shot replaces it. It reads as the same laptop, which is wrong for "ปิดจอแล้ว ห้องสว่าง" until replaced.
- PRODUCT slot is a text card; line 6 and the product photo come later.
- No product, brand bug or legal label is in this cut (the task did not list them).

## Not checked / risk

- Never viewed on a phone with TikTok's own UI over it. Safe areas are taken from the `CMO_Procedure_BlackLiquidity_Cut` numbers, not measured on this cut.
- Word-by-word highlight is interpolated by character count, not aligned per word; the yellow can lead or lag a word by a few tenths of a second, most in arm B where phrases run together. Not played back against the audio frame by frame.
- Black-gap check samples 2 frames per second; a one-frame black flash at a cut would not show. No seam frames were inspected.
- Loudness is -19.5 / -20.1 LUFS, below the -16..-12 range the BL skill gates on. Left alone so the arms differ only in the voice; normalise both the same way if TikTok needs it.
- Kanit is loaded from Google Fonts at render time (needs network). The first render also downloaded the Remotion headless Chrome.
- A shot that is longer than its clip plays slowed (A point 1 at 0.93x); I did not check that it looks smooth.
