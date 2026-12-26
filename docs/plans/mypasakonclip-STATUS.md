# MyPasakonClip — STATUS (PH#e4149a4c, owner CTO Main #c34459eb)

Progress: 2/3 (round 4: M8 done, M9 blocked) · next: M9 generate on winbox Higgsfield · waits on: the CEO's Higgsfield sign-in on winbox (22 Oct relay not done) · due: none · PARKED 26 Oct by CTO Main

Brief: state/ph-briefs/project_head-e4149a4c.md. CEO GO job 1 $0.41 (21 Oct ~01:35 TH, relayed by CTO Main).
Job 2: ONE free Higgsfield Generate; prepare only, CEO approves exact settings, never pressed by us.

## Milestones (2/3)
- [ ] M1 Job 1 voice clip on Drive (mp3 + mp4 + script) — worker task-18e3ab26 (Claude; codex task-a523240d cancelled: sandbox has no network)
- [x] M2 Job 2 research + per-second shot list — task-67579503; wiki research/2026-10-21-higgsfield-genjutsu-video-car-swap.md (uncommitted) + Work/task-67579503/out/GENERATE-PACKAGE.md
- [x] M3 GENERATE-PACKAGE.md sent to CTO Main 21 Oct ~02:30 TH (reviewed by PH; 2 open CEO calls: 9:16 vs 16:9, free use covers ~265 cr?)

## Round 2 (CEO 21 Oct ~12:30 TH via CTO Main: Q-20261021-0312-8205 9:16 first; Q-20261021-0312-61b6 Drive UNKNOWN yes)
- [ ] M4 clip + refs on Drive UNKNOWN, md5 by id — task-67579503 round 2
- [x] M5 (GENERATE-PACKAGE_v2.md §11–13; recommended D shadow-only lift) brighten method tested (free ffmpeg) + per-second camera/prompt plan + realism table — task-67579503
- [x] M6 4 refs via ChatGPT image (gen1 belt, gen2 white roof-down, gen3_v2 red cabin, gen4 headrest) accepted by PH 21 Oct ~14:3x TH — task-3bae2e59
- [x] M6b round 3 done 21 Oct (n1_v2 red wheel, n2 black wheel, e1/e2/e3 recolours, g4b headrest; worker task-3bae2e59) — page v3 colour-match table, AW wheel pick; was: CEO red/black style (992 IG screenshot = style only, never uploaded) in a 718 cabin; wheel red AND black options; recolour edits of ref1/ref4; colour-match column on the page
- [~] M7 review page v3 (round-3 refs, colour match, AW wheel pick; 390px=390) (v2 mobile fix, 390px scrollWidth=390 measured) https://claude.ai/artifact/NpoVPWteLYYeoMSZgkYMao (source: scratchpad porsche-718-review.html, build.py) sent to CTO Main 21 Oct ~14:0x TH; waiting for the CEO's A1–A7. A7 added once task-3bae2e59 delivers

## to CEO (videos; CTO Main sends them to his app; each ≤60 MB)
- FINAL /opt/MoonieXHQ/Work/task-67579503/out/IMG_6014_bright_D_toCEO_1080x1920_le60MB.mp4 — brightened input, variant D, 2-pass 15.5 Mb/s, 53.7 MB, 27.23 s, md5 3e53dac8b6d41a5380723e63228313fe

## Round 4 (CEO approved generate 21 Oct ~17:xx TH via CTO Main: AW red = n1, red leads, sharpest free setting, 9:16 then 16:9, deliver <30 MiB H.264 to CTO Main + full file on Contabo)
- [x] M8 route: Contabo home fal CDP 9290 (CEO signed in). winbox 9224 signed out (task-af009b5f). Staged by PH in own tab: clip uploaded (CDP DOM.setFileInputFiles, >50MB), 6 refs (n1,e2,g4b,gen2,ref6,ref2), final_prompt.txt, free toggle ON → 720p max, button 'Generate 196' crossed out + Free (1080p = 560 cr). Account banner: Payment failed / credits >90% used
- [ ] M9 BLOCKED 21 Oct ~17:0x TH: card RUN-20261021-0951-61ae pressed once → POST fnf/jobs/v2/hf_mult_replace_object 403. Cause (GET fnf/user/free-gens/v2): free gens = hf_mult_motion_control 1, ai_influencer_replace_object 1, NO hf_mult_replace_object; account plus, 6.27 credits, plan_ends_at 2026-10-07 (payment failed). UI 'Free' badge on Objects swap is misleading. CEO picks: renew/buy (~196 cr 720p) / motion transfer (rebuilds people, not advised) / stop. Was: PH press refused [Real-World Transactions]; Run card RUN-20261021-0937-6948 runs scratchpad/hf29.py (re-checks Free, presses once), expires 22:37 TH. (button must show free use; any credit cost → stop + report the number)
- [ ] M9b BLOCKED 21 Oct ~18:15 TH: Motion transfer staged on home fal (clip + 8 refs + prompt, free ON, 720p, "Generate 189 Free"). RUN-20261021-1036-58d2 stopped by my gate bug (missed free-gens read → 0; fixed: expect_response 45 s, miss = STOP). RUN-20261021-1114-fd63: gate GO, POST hf_mult_motion_control → 403 DataDome ("enable JS / disable ad blocker"); free gen still 1. CTO order: Higgsfield automation on Contabo stopped, tab closed. Next = CEO generates himself in his own browser: manual on review page https://claude.ai/artifact/NpoVPWteLYYeoMSZgkYMao §manual; refs + PROMPT.txt in /opt/MoonieXHQ/Work/task-af009b5f/out/refs_for_ceo/ (8 files, 9.4 MB, order = @image1..8) → CTO Main sends to his app.
- [ ] M9c BLOCKED 22 Oct 01:1x TH (CEO "ใช้ winbox ได้"): winbox Higgsfield home CDP 9281 signed out (Login btn, no CAPTCHA). CTO opened relay rq-b5431ffc (winbox Console) for CEO Google sign-in, not done yet. Staged on winbox: C:\Users\UsEr\MoonieXHQ\Work\task-af009b5f-mt\ (bright D clip 53.7 MB + refs 01-08 + PROMPT.txt). Press card script ready: /opt/MoonieXHQ/Work/task-af009b5f/tmp/mt_press_wb.sh (own ssh -L 9381->winbox 9281, same gates). Next: CEO signs in -> stage Motion transfer in my own tab -> one card. Worker task-af009b5f moved to review + closed (SafeRestart window), runner_fit logged; my tunnel closed.
- [ ] M10 free sharpen if needed (ffmpeg/realesrgan, one render) → <30 MiB H.264 to CTO Main, full file kept
- [ ] M11 16:9 version (free)
- prompt for the generate: scratchpad/final_prompt.txt (red wheel, red leads)

## Blocker
- Drive: CEO order 21 Oct: do NOT use Drive, no retry, until CTO Main says the plan is back (payment this evening). Was 403 storageQuotaExceeded, 15 GiB limit / ~655 GB used. Uploader kept ready: Work/task-67579503/tmp/drive_up.py + manifest_all.json. Images and text go on the review page meanwhile.
- Job 1: fal balance $0.00 (spend_guard status, hub refused card spend_cap_over_balance), waiting on CEO top-up via CTO Main, since 21 Oct ~02:25 TH. Script, still, fal-client venv ready in Work/task-18e3ab26; card command ready.

## Spend
- job 1: cap $0.41 (label MyPasakonClip-job1)
- job 2: fal whisper cents (label MyPasakonClip-job2-whisper); Higgsfield 0 until CEO tap

## Next step (for a resume after the SafeRestart test, updated 22 Oct 01:4x TH)
No worker in progress. Job 2 waits on the CEO's Higgsfield sign-in on winbox (relay rq-b5431ffc, opened by CTO Main);
checked 22 Oct 01:40 TH: still signed out (Login button), no CAPTCHA. 23 Oct 01:00 TH (SafeRestart resume): winbox Higgsfield Chrome 9281 not listening (home closed); the CEO sign-in must reopen it.
1. On CTO Main "signed in": pc-lease.sh status; ssh -o ControlPath=none -f -N -L 127.0.0.1:9381:127.0.0.1:9281 winbox;
   check sign-in + no captcha (node --experimental-websocket CDP check; Playwright connect_over_cdp hangs on 9381).
2. Stage Motion transfer in my own tab: clip + refs 01..08 + PROMPT.txt from C:\Users\UsEr\MoonieXHQ\Work\task-af009b5f-mt\,
   Prompt ON, free ON, 720p, button "Generate … Free".
3. Close my tunnel; ONE ask_run card: bash /opt/MoonieXHQ/Work/task-af009b5f/tmp/mt_press_wb.sh (no_spend, amber).
   DataDome 403 on winbox too → stop, report.
4. Then M10 (free sharpen, <30 MiB H.264 to CTO Main + full kept) and M11 (16:9).
5. Job 1 waits for the fal top-up ($0.41 approved); then raise the tts_clone.py card (cap $0.41).
