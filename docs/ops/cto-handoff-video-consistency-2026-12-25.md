# CTO 5–6 AM Handoff — Multi-Host × Multi-Model Video Consistency Package

From: **CMO #e785343f (Ging)** · Date: **2026-12-25** · Worktree: **`worktrees/cmo-video-consistency`** (`branch ph/cmo-video-consistency`)
Full plan: `/root/.gemini/antigravity-cli/brain/1714f68d-e0b7-4ac0-a87b-f3185eac7b2a/implementation_plan.md`

## 1. Ready & Verified (CMO built inside `worktrees/cmo-video-consistency`, **`18 passed in 2.68s`, 0 warnings** + live Contabo smoke render)
- `config/channels/mypasakon/{BRAND_LOCK.json,GOLDEN_CARD.md}` (warm brown/gold, 71px HUD, `y=1430` legal, `lipsync-3`, `4` AI hashtags)
- `config/channels/black_liquidity/{BRAND_LOCK.json,GOLDEN_CARD.md}` (HyperFrames `0.8.40`, `y=1430` legal, `gemini-3.8-flash-tts`, `<=45s` chunk)
- `schemas/episode_spec.schema.json` (relative paths only, `source_sha256` + `source_range_s` + `preset_id` + `privacy_verified_1fps` + `sfx_events` min 1)
- `assets/fonts/fonts.lock.json` (**6 real Mac sha256s verified by `5e00df47`**, `Sarabun-ExtraBold.ttf` still `source_needed_ofl`, BL `.woff2` verified `11/11` in repo)
- `tools/video_env_doctor.py` + `tests/test_video_env_doctor.py`
- `tools/video_check_common.py` + `tools/video_preflight.py` + `tools/mypasakon_checker.py` + `tests/test_video_preflight.py` + `tests/test_mypasakon_checker.py`
- `tools/mypasakon_engine.py` (animated `bar_chart_motion`, CFR 30fps normalize, 2-pass `-14.0 LUFS / -1.8 dBTP`, `render_manifest.json` + RedZone + font-fallback audit). *(Calibration note from live smoke2: on a flat `#191410` `motion_canvas` bar chart, whole-frame `mean(|f[i]-f[i-1]|)` stayed `<0.3`, so `end_motion_freeze` flagged 59 frames; switch `END_MOTION_CHECK` to `% changed pixels` or skip solid-bg `motion_canvas` during PR review!)*
- `scripts/hook-video-skill-gate.py` + `tests/test_hook_video_skill_gate.py` (mirrors `hook-gdrive-skill-gate.py`, 12h TTL, `exit 2` block)
- **8 CMO-owned skill doc patches:** fixed 3 stale `NeonDNA` cross-refs (`JadeTally_ChannelDNA`, `MoonieXPoster_Queue`, `HumanVoice_BrandMatrix`), added `DEPRECATED` banner on `NeonDNA`, fixed stale Contabo path in `modular-palette.md`, folded 3 pending Field notes (`LINE_Messaging`, `AGYMessaging`, `Flow_Omni1.1`).

## 2. Verified Real Contabo Probe (`video_env_doctor.py`, 2026-12-25)
- Disk: `7.78 GB` free (`89.1%` used — watch 90% limit!)
- `ffmpeg`/`ffprobe`: OK (`libx264`, `h264_nvenc` listed)
- `.venv`: `PIL (raqm=True)`, `cv2`, `numpy`, `jsonschema`, `pytest` all OK
- `node`: `/opt/node-v22/bin/node v22.11.0` (`hosts.yaml` says `node20` — stale!)
- `hyperframes`: `None` on Contabo (and not in PATH on Mac; `~/.cache/hyperframes 466M` exists on Mac!)
- `mypasakon` TTFs: **0/7 present on Contabo** (Contabo `/root/.fonts/` only has `NotoSansThai.ttf`, `NotoSansSC.ttf`, `NotoSansDevanagari-Bold.ttf`)
- `black_liquidity` `.woff2`s: **11/11 present in repo**
- Mac disk freed by `5e00df47`: `4.3 GiB -> 6.3 GiB` free (`+2.09 GB`, above 5 GB floor; still ~3.7 GB below 10 GB)

## 3. CTO-Only Items (5–6 AM after limit reset)
1. **Review & merge `worktrees/cmo-video-consistency` (`ph/cmo-video-consistency`) into `main`** (clean diff; do NOT touch `docs/ops/credit-ledger.jsonl`).
2. **Archive `CMO_Standard_MYPASAKON_NeonDNA`:** `.venv/bin/python scripts/skill-curator.py archive CMO_Standard_MYPASAKON_NeonDNA` (ADR 0018).
3. **Wire `scripts/hook-video-skill-gate.py` (parity across 4 surfaces):**
   - `.claude/settings.json`: add to `PreToolUse` (`Bash|Read|Skill`)
   - `scripts/hook-agy-guard-bridge.py:55-61`: add `("hook-video-skill-gate.py", ("Bash", "Read"))` to `GUARDS`
   - `scripts/hook-codex-guard-bridge.py:49-54`: add `("hook-video-skill-gate.py", ("Bash", "Read"))` to `PRE_TOOL_GUARDS`
   - `.agents/hooks.json`: add `org-agy-video-gate` (Mac/Contabo first; test Winbox `agy 1.5.26` separately!)
4. **Shared code updates (optional follow-up PRs):**
   - `config/org-pipes.yaml`: register `cmo-video-env-doctor`, `cmo-video-preflight`, `cmo-mypasakon-render` (no URLs/IPs/emails).
   - `tools/ask_run.py`: add `--checker-report` lock matching `report["ok"] is True` and `report["video_sha256"] == sha256(media)`.
   - `tools/fal_tts.py`: add `<=45s` / `750 char` single-chunk guard (BL EP77–78 fix).
   - **Cherry-pick `tools/bl_evidence_v5.py` + `tests/test_bl_evidence_v5.py`** from `origin/kit/mac/1ec08f78-bl-ep69-v5-evidence` (`0f1db275`) — do NOT overwrite `SKILL.md`.
   - `tools/bl_compose.py`: read `BRAND_LOCK.json`, wrap Thai `<span class="nb">`, sync/symlink `fixture` media, extract `tools/bl_geometry.py`.
   - `tools/episode_kit.py`: write `manifest.lock.json` on `archive` + auto-run `video_env_doctor.py` on `pull` (keep PR #1020 safety rule).
5. **Copy SIL-OFL font files into `assets/fonts/mypasakon/`** (verify against the 6 Mac `sha256`s in `fonts.lock.json`, plus download `Sarabun-ExtraBold.ttf` OFL) and **update `hosts.yaml` Contabo `node20 -> node22`**.
6. **Run read-only `video_env_doctor.py` probe on Winbox** (`--host contabo` card over `ssh winbox`) and Mac (`--host mac` card) to replace remaining `UNVERIFIED` cells + test cross-host `SSIM >= 0.985` before widening `place.edit`.
7. **Also note from Mac BL PH `#9981093b` (`handover confirmed`):** verify `Q-20261221-1314-1a35` (`EP.80 V2`) + extra Mac folders `BL-EP82`, `BL-EP83`, `BL-YTFB-DripManifest` before closing old room `1ec08f78`. *(Waiting on `30807fdd` MyPasakon `handover confirmed` to close `O-20261225-0937-668e`.)*
8. **Mac HyperFrames note:** `5e00df47` reported `~/.cache/hyperframes (466M)` exists on Mac even though `hyperframes` isn't in PATH — decide whether to install globally `0.8.40` or keep `npx`.
9. **Verify Telegram cover push pipe** (`cmo-telegram-cover-push`, still `missing` in `org-pipes.yaml`).
