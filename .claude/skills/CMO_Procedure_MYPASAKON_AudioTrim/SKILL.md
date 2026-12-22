---
name: CMO_Procedure_MYPASAKON_AudioTrim
kind: procedure
owner: CMO
description: "PROCEDURE — Identify, select, trim, pace with Selective Smart Audio Overlap J-Cut, and master Golf Pasakon's recorded narration from a MYPASAKON episode's Drive Audio/ folder. Use before picture editing, lipsync, or audio review."
audience: [cmo, project_head, video_editor]
---

# MYPASAKON recorded narration

## Source and voice

Use Golf Pasakon's own recording in the episode's Drive `Audio/` folder. It is often the audio track of a phone `.MOV` or `.MP4`. A separate `.m4a` may be a pickup. Match the file to the episode and current script using the CMO handoff, revision history and spoken opening. Confirm the file has a decodable audio stream with `ffprobe`. Distinguish a re-recording from a pickup and from screen-recording audio. File dates alone cannot select the correct take. Log the file ID, basename and source duration. Preserve the originals. Use Golf's natural delivery and polite register, including any ad-lib that retains the intended meaning. A missing spoken line goes in the report for a pickup decision. Use the recorded narration as the master voice.

## Edit the speech before shortening pauses

1. Use `tools/mypasakon_audio_trim.py inspect` to extract lossless 44.1 kHz PCM and inspect speech islands. Prepare a word-timed transcript from the chosen take. If a clean script exists, set aside bracketed visual directions and compare the entire spoken take against it. For an unscripted lesson, use the recorded topic and transcript as the brief. Reuse existing transcripts when they match the source. Paid transcription follows the episode's existing authorization.
2. Do a paper edit. Write start and end phrases for each kept span, with source timestamps. Keep one clear, complete take of each point, often the last complete one. Remove abandoned starts, fillers that interrupt delivery, repeated words, and repeated explanations. Retain complete Thai syllables and natural emphasis. Preserve any required spoken sponsor CTA and disclosure. Mark client wording that was omitted or changed and identify which pickups were used.
3. Check repeated brand names, English features, numbers and stuttered phrases against the recording or waveform around the word. Transcription can merge several attempts into a single word interval. In EP3 this hid repeated “Partial Close.” In EP4 it hid repeated “Bitunix.” Use the source timeline to locate the clean take and keep the mapping to the joined timeline.
4. Build the edit from PCM. Apply light denoise before gain if the source requires it. CMO's EP3/EP4 reference used `arnndn` with the `sh.rnnn` model at mix 0.3 and `afftdn=nf=-25`. Compare a short source sample for voice damage before reusing those settings. Keep safe margins around words and use approximately 40 ms triangular crossfades at joins, shortening a fade when needed to protect speech. The older helper's default render chain is a baseline and does not implement the later CMO crossfade and paper-edit workflow.
5. Tighten dead air and apply **Selective Smart Audio Overlap J-Cut (`Q-20261219-1234-5a11`)** last. Run `tools/mypasakon_voice_master.py pace --input <joined_clean.wav> --output <paced.mp3> --pace-mode smart-overlap --overlap-ms 135 [--hold-ranges "<t0-t1,...>"]` (or `--pace-mode dead-air` on pure step-by-step UI tutorials). This protects `< 115 ms` Thai stop-consonant closures (`พอร์ตแตก`, `กดออเดอร์`, `ตัดขาดทุน`, `เด็ดขาด`), tightens sub-phrase micro-gaps (`115–154 ms`) to `20 ms`, overlaps narrative sentence endings (`155–519 ms`) across 2 checkerboard tracks by `75–135 ms`, and **preserves natural breathing/thinking pauses (`250–800 ms`, zero J-Cut overlap)** on the **6 Protected Hold Zones**: (a) `3... 2... 1...` countdowns & viewer calculation prompts, (b) shock-number / plot-twist reveals, (c) rhetorical viewer questions, (d) live `MT5` / app UI button-tap windows (pass `--hold-ranges`), (e) the Hook-to-Body transition whoosh (`~3.5–5.5 s`), and (f) the closing CTA line. Check every splice by ear (`read_file`) for clipped syllables, clicks, or word collisions.
6. Transcribe the joined cut again and read it through from start to finish on every revision. Spot-check suspect joins by listening when playback is available. If it is unavailable, disclose that and use cut-side transcription plus waveform and silence checks. New timestamps belong to that exact export. When a repeat is found, apply the correction to the EDL and rebuild from PCM instead of chaining lossy MP3 edits.

## Master and handoff

- Master to about **-14 LUFS integrated** with a **-1.5 dBTP** delivery target. Measure the actual encoded export with `ebur128=peak=true` and confirm it decodes through the end. Use transparent dynamics and gain to keep quiet speech intelligible and prevent clipping.
- Deliver a versioned `MYPASAKON_<EP>_Trimmed_Clean` file, the EDL mapping source spans to output times, the joined transcript, and a brief report with source and output duration, LUFS, true peak, removed retakes, missing lines and exceptions. Record the exact version that picture editing and lipsync should use.
- Attach that exact audio file for Gate 1 review in Run Inbox. For revision notes, identify which version the timestamp refers to before finding the phrase in the source. Picture editing and lipsync use the approved version.

CMO references on Contabo: `/opt/MoonieXHQ/Work/bitunix-ep34/AUDIO-BRIEF-EP34-v2.md`, `AUDIO-FIX-v2.md`, `AUDIO-FIX-v3.md`, and `ep5/paper/`. Process decisions: Q-20261210-1900-ef58, Q-20261210-1904-96da and Q-20261210-1935-e31e.
