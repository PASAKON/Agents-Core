# Jade Tally (@JadeTally) — BRAND truth

Owner: CMO. Written 27 Oct 2026 from PH CnDrama #3511068d's EP01 (v2 26 Oct, v3 27 Oct) and its upload pack
(`/opt/MoonieXHQ/Work/cn-series/publish/ep01_v3/`). Channel: https://www.youtube.com/@JadeTally (id
`UCR_-P9I4Cyp5iDCltw7fk5w`), created 27 Oct 10:25 TH as a Brand Account under the CEO's own Google account.

## What it is
- A YouTube channel, **Jade Tally** (handle `@JadeTally`), for Thai-narrated long-form serials. The first serial is
  **ลูกคิดประเมินฟ้า**, an original story and not a re-dub of anyone's drama.
- **One channel, many audio languages (CEO 2026-10-27, Q-20261027-0246-806d: "ช่องเดียว Jade Tally (@JadeTally): ไทยหลัก
  อังกฤษเป็นเสียงเพิ่ม").** Thai is the main audio. English is an added audio track on the same video, never a second
  channel or a second upload, so subscribers and watch hours gather in one place. Multi-language audio reached all
  creators in Sep 2025, but YouTube's help page still lists it under Advanced features; not yet checked on this
  channel (Agents-Wikis `research/2026-10-24-youtube-multilang-audio-thumbnail.md`).
- **The job for the viewer:** an evening of Chinese fantasy told in Thai by one narrator. **Real competitors:** the
  Thai channels that narrate official donghua over its own footage, Chinese subtitles left on and some shots mirrored
  to dodge claims (verified, Agents-Wikis `research/2026-10-23-thai-dub-chinese-drama-teardown.md`); the TikTok scroll
  and doing nothing (assumed, not measured). **Where we win:** the same narrated format on an original story and our
  own footage, so no claims, no mirrored shots and no subtitles in someone else's language.
- **The premise of ลูกคิดประเมินฟ้า:** หลัวอี้, a tea server at the Qinglan auction house, carries a cracked jade abacus
  that appraises anything. Every appraisal costs him something from his own life.

## The picture & Channel UI/UX (Updated 2026-12-06, CEO ruling)
- 3D donghua-style animation: clearly animated, never photoreal; **100% literal clause-synced moving 3D video** (`CMO_Rules_JadeTally_Production` rule 4).
- **Channel UI/UX Color Lock = 100% Signature Emerald-Jade Green (`#0D6B50` / `#00C875` / `#8CE0BD` + Gold `#D4A237`), NEVER Blue (CEO 2026-12-06, modeled on `@iQIYIAnimeThailand`, `CMO_Standard_JadeTally_ChannelDNA`).** All channel UI overlays — top-left `พากย์ไทย` pill, top-right `JT` seal, `EP01` Opening Prologue (`บทนำปฐมบท`) letterbox pill, `EP02+` Recap (`ความเดิมตอนที่แล้ว`) letterbox pill, once-per-series Character Introduction Nameplates, `FULL` compilation badge, and `8s` Endframe — use Emerald-Jade Green + Gold across every series.
- **Spoken dialogue captions are never burned into video frames:** captions, titles, and descriptions live in YouTube's 6 per-language tracks (`TH, VI, EN, ZH-TW, ZH-CN, ES`). `[SUPERSEDED 2026-12-06 for Channel UI Kit only]` "No text is burned into an episode (CEO 2026-10-26, Q-20261026-0804-62e3: no on-screen text at all)" — superseded strictly for the CEO-ordered Jade Tally UI/UX Kit (`บทนำปฐมบท`, `ความเดิมตอนที่แล้ว`, and Emerald Character Nameplates); dialogue subtitles remain 0% burned-in.
- **Every rendered shot (`ทุก Shot`) is backed up to Google Drive (`ALL DRAFT/YT: คลิปจีน/EP<nn>/All Scene/`) with `md5Checksum` verification immediately upon render completion**, and local media staging is cleared once verified (`CMO_Rules_JadeTally_Production` rule 1).
- Loudness: -14 LUFS for the master and for every audio track.

## The voice
- **Narrator (CEO 2026-10-27 ~15:35 TH, in chat: "voice2.mp3 ดีมาก เคาะอันนี้"):** Gemini 3.8 Flash TTS on fal
  (`fal-ai/gemini-3.8-flash-tts`, run through `tools/fal_tts.py` on a spend card), preset voice `Algenib`, Thai. The
  persona lives in `style_instructions`: "Speak as a Thai grandfather in his sixties telling an old legend at night.
  Slightly gravelly, deep, warm voice, close to the mic, never bright. Calm low melody." plus one pace sentence and
  "Native central Thai accent." The reference take is
  `/opt/MoonieXHQ/Work/jade-tally-brand/voice/out/deliver/voice2.mp3`; the measurements are in `voices_vs_dodi.jpg`
  in the same `out/` folder.
- **Pace (CEO, same chat ~15:40 TH: "เอาให้พอๆ กับที่เขาเล่า ไม่เร็วไม่ช้าเกินไป" and "ไม่เร่งสปีด mp3 นะ ให้ generate
  ใหม่"):** DODI ดูดิ's pace, about 10 Thai characters a second with pauses of about one breath. The pace comes from
  the prompt. A take is never time-stretched afterwards; a take at the wrong pace is generated again. The pace
  sentence comes from job5 (RUN-20261027-0915-f4ce, take C: 9.6 chars/s, median pitch 115 Hz, the voice of
  voice2.mp3 kept): "Pick up the pace: tell it fluently and fairly quickly, the way a practiced Thai storyteller
  reads to a live audience. Do not pause inside a sentence; take only a quick breath between sentences." It goes
  between "Calm low melody." and "Native central Thai accent." The exact call is `v2p_C_a` in
  `/opt/MoonieXHQ/Work/jade-tally-brand/voice/job5.json`; the reference take is `out/deliver/voice2_paceC.mp3`. The
  CEO got takes C and D at 16:21 TH; C stands unless he picks D.
  - Take D, used only if he picks it: "Tell it at a quick, confident pace, a little faster than everyday speech but
    always clear. Join the phrases smoothly with almost no gaps, and take only a very short breath between
    sentences." 10.0 chars/s, but the pitch rose to 124 Hz and it sounds brighter.
  - Too slow, never reuse: "slow short phrases" (voice2.mp3, 7.7 chars/s), "a natural, steady storytelling pace"
    (8.3) and "a lively, flowing storytelling pace, a little brisker than everyday speech" (8.8).
  - Check every take before the cut: 9 to 11 chars/s (the script's characters over the take's length, silence at
    both ends trimmed) and a median pitch within about 10 Hz of 115 Hz. Outside that, generate it again. The
    measuring scripts are in `/opt/MoonieXHQ/Work/jade-tally-brand/voice/tools/`.
- It is the same voice on every EP, EP01 included: EP01 v3, narrated by `Brian`, is re-voiced before it goes public.
- `[SUPERSEDED 2026-10-27]` "Narrator: ElevenLabs v4 on fal (`elevenlabs/tts/eleven-v4`), voice `Brian`, `stability`
  0.5, Thai". The CEO found it not natural (27 Oct ~12:20 TH) and picked from three Gemini 3.8 voices.
- English: from EP02 on, the EN script is written to the TH shot timing. EP01's EN track is re-fitted to the TH picture
  in a job of its own (fal, on a spend card).

## Packaging (one EP)
- **Title:** the hook first, then `| ลูกคิดประเมินฟ้า EPxx`. A new viewer knows no series name yet (CMO 2026-10-27).
- **Thumbnail:** 1280x720, a frame from our own render: the strongest face or object, plus the hook in two lines of big
  text (white, then yellow, with a dark outline). No logo. Font and hex values: PENDING, to be measured from the
  thumbnail script.
- **Description:** the premise with no spoilers past arc 1, then the line "เรื่องต้นฉบับ สร้างเป็นแอนิเมชันด้วย AI".
  No links, no handles.
- **YouTube settings:** Altered or synthetic content is Yes on every upload. This is our rule, even though clearly
  animated work is exempt; YouTube says the label does not limit reach. Made for kids: No. Language: Thai.
  Category: Film & Animation.
- **Channel features:** a video over 15 minutes and a custom thumbnail both need Intermediate features (phone
  verification), so the channel is verified before its first upload.
- Channel avatar and banner: PENDING. The jade abacus is the mark.

## Hard rules
1. One upload per EP. Only the current cut goes up, and a re-cut never goes up beside a version that is already public.
2. The words blush, หน้าแดง and หูแดง never appear in a prompt, script, title or description.
3. No `« »` and no em dash in any public text. Run `scripts/check-post-text.sh` before every upload.
4. Every frame comes from our own renders. Another channel's footage is never the base we cut from.
5. The narrator is never a clone of a real person's voice. DODI ดูดิ is a target in numbers only (pitch, range,
   pace, pauses, loudness range); its audio is never fed to any TTS or voice tool.
