---
name: CMO_Procedure_FootageCaptureOperator
kind: procedure
owner: CMO
description: 'PROCEDURE — Build, censor and archive a per-sentence real-footage pack (capture_pack.v2) from a locked script via tools/capture_operator.py. Trigger on /CMO_Procedure_FootageCaptureOperator and on "หาฟุตเทจไว้ก่อน", "เตรียม footage จริง", "Cap หน้าจอเตรียมไว้", "capture_operator", "assets_pack.yaml". Do NOT use for AI B-roll or cutting.'
audience: [cmo, project_head, capture_operator, browser_operator, video_editor]
created_by: agent
author: {role: cmo, date: "2026-12-29"}
improved_by: []
aka: []
---

# Unified Pre-Edit Footage & Capture Operator (`capture_pack.v2`)

Input: A locked episode script (`SCRIPT.tsv` or approved text) + per-sentence capture plan (`<plan.yaml>`) · Output: Censored, MD5-verified `capture_pack.v2` directory (`assets_pack.yaml`, `manifest.json`, `pack_contact_sheet.jpg`, `items/*`) archived to an owner-only Drive folder · Tool: `tools/capture_operator.py`

One pre-edit operator (`roles/capture_operator.md`, CEO ruling 2026-12-28 `#101`) reads the locked script ahead of editing (`หาไว้ก่อน`), maps each spoken sentence (`line_id`) to the real proof it needs (`screen_video`, `real_photo`, `news_clip`, `chart_capture`, `logo_icon`, or `none`), captures/downloads and censors every asset with `tools/capture_operator.py`, eye-audits both `pack_contact_sheet.jpg` and every full-resolution frame, archives the pack to Drive with MD5 read-back verification, and hands the optional `assets_pack.yaml` menu to the Mac Video Editor. The Editor retains creative freedom to cut or skip items, while `hint: recommended` flags primary proof (e.g. CEO-supplied screenshots, regulator registers, WikiFX pages) that must be shown directly rather than redrawn as fake HTML replicas.

## When to invoke

- Preparing real web screen recordings, public chart/watchdog captures, verified news/archival stills, or official app icons ahead of a `BLACK LIQUIDITY`, `MYPASAKON`, or sibling short-video edit.
- Running `tools/capture_operator.py` (`pack`, `censor`, `archive`, `pull`, or `run`) to produce or consume `assets_pack.yaml` / `manifest.json`.
- The CEO or CMO asks to `"หาฟุตเทจไว้ก่อน"`, `"เตรียม footage จริง"`, `"Cap หน้าจอเตรียมไว้"`, or spin up a `capture_operator` pack for an episode.

## When NOT to invoke

- Generating synthetic AI B-roll (`CMO_Knowledge_Flow_Omni1.1`, `CMO_Knowledge_Seedance2.5_Higgsfield`, `CMO_Procedure_Colab_DirectRender`).
- Cutting or rendering the episode timeline (`CMO_Procedure_BlackLiquidity_Cut`, `CMO_Procedure_MYPASAKON_Cut`).
- Interacting with logged-in customer dashboards, pressing final Submit/KYC/money controls, or touching live MT5 (`roles/capture_operator.md`).

## Steps

1. **Lock the script and fact-check claims first (Script-First Gate).**
   - Break the locked script into numbered `line_id` rows. Verify current officeholders, dates, tickers, and regulator URLs before capturing. For downloaded video clips, run `ffprobe` to confirm upload/creation year and on-screen broadcast chyrons match current facts.
   - *Refusal condition:* If no locked script exists, or if a factual claim has no verifiable public source behind it, list the missing script/sources and stop. Do not hunt random clips.

2. **Author `<plan.yaml>` (`capture_pack.v2` input) and run `--dry-run`.**
   - Top-level keys: `episode_id`, `channel`, `date_th` (`YYYY-MM-DD`), `items[]`.
   - Each item specifies `line_id`, `sentence`, `chosen_type` (`screen_video | real_photo | news_clip | chart_capture | logo_icon | none`), `hint` (`recommended | optional`), source (`local_file`, `image_url` public HTTPS only, or `url` + optional safe Playwright `steps: [move | click | fill_then_clear | scroll | wait]`), `source_name`, optional `keep_query_keys`, `censor_boxes` (`x,y,w,h` normalized `0..1` or pixels `>1`), `censor_mode` (`blur | pixelate | black`), `censor_notes`, `credit_pill`, and `focus_hint`.
   - Run dry-run validation first:
     ```bash
     python3 tools/capture_operator.py pack --plan <plan.yaml> --out <pack_dir> [--script <SCRIPT.tsv>] --dry-run
     ```
   - *Refusal condition:* Stop if `check_step_allowed` raises `ActionRefused` (any step touching Submit, Confirm, Register, KYC, password, OTP, card, deposit/withdraw, or Thai equivalents `ยืนยัน/สมัคร/ฝากเงิน/ถอนเงิน/รหัสผ่าน`).

3. **Execute capture & pack build (`pack`) or multi-format shot list (`run`).**
   - On winbox screen/emulator jobs, acquire the winbox PC lease first (`ALL_Procedure_UseALease`) and verify host fill `< 90%`. For MT5 demo captures, use only the isolated portable demo copy (`never` `ea-live` or `Program Files`).
   - Run `pack` (auto-strips cookie/ad banners via `COOKIE_BANNER_CLEANUP_JS`, strips URL query strings unless allow-listed in `keep_query_keys`, enforces SSRF checks on `image_url`, and renders `30 fps` CFR H.264 `1080x1920` MP4s or PNG/JPG stills):
     ```bash
     python3 tools/capture_operator.py pack --plan <plan.yaml> --out <pack_dir> [--script <SCRIPT.tsv>]
     ```
   - When standalone dual-format (`1080x1920` vertical + `1920x1080` horizontal) Playwright cursor capture is needed from `shots.yaml`, run:
     ```bash
     python3 tools/capture_operator.py run --shots <shots.yaml> --out <out_dir> [--format vertical|horizontal|both]
     ```
   - *Refusal condition:* `resolve_censor_boxes_strict` is fail-closed — if any DOM censor selector misses (`CensorTargetMissing`, exit `2`), fix the selector/box before continuing.

4. **Apply or refine positional censoring & credit pills (`censor`) and inspect at full resolution.**
   - Open `<pack_dir>/pack_contact_sheet.jpg` for a 5-second layout scan, **then inspect every captured still and keyframe at full `1080x1920` resolution** (contact sheets alone miss small sharp reviewer IDs or account numbers).
   - Censor any remaining PII, bystander/minor faces, banner ads, bonus/promo buttons, affiliate codes, or non-subject brokers, and attach `credit_pill` where required:
     ```bash
     python3 tools/capture_operator.py censor \
       --input <pack_dir>/items/L03_news_clip.mp4 \
       --out <pack_dir>/items/L03_news_clip.mp4 \
       --box 0.08,0.14,0.35,0.06 --mode pixelate \
       --credit-pill "ขอบคุณภาพจาก @BloombergTV" \
       --pack-dir <pack_dir> --line-id L03 --notes "pixelated user handle"
     ```
   - *Refusal condition:* Never leave an uncensored reference file inside `<pack_dir>/items/` or in `manifest.json` / `assets_pack.yaml`.

5. **Archive to owner-only Google Drive (`archive`) and pull on Mac Editor (`pull`).**
   - Read `CXO_Rules_GDrive_Filing` before the first Drive call. Archive to an owner-only episode/pack folder (outside shared `ALL DRAFT` when private pre-release assets are staged):
     ```bash
     python3 tools/capture_operator.py archive --pack-dir <pack_dir> --drive-parent <drive_folder_id> [--subfolder <name>] [--clean-local]
     ```
   - On the Mac Editor Shadow Tab, pull selected lines or the full pack by Drive ID with mandatory MD5 verification (zero manual copy):
     ```bash
     python3 tools/capture_operator.py pull --manifest <assets_pack.yaml|manifest.json> --dest <work_dir> [--line-id L01 --line-id L03]
     ```

## Rules (Tiered)

1. **HARD — Never leave personal data (user names, reviewer IDs, emails, phone numbers, account IDs, QR codes), minors' faces, or uninvolved bystanders identifiable in any packed file (`CEO 2026-09-23`).**
   **Why hard:** safety, legal, and irreversible — personal-data exposure violates privacy/consent, and a published clip cannot be recalled once shared.

2. **HARD — Censor every non-subject broker (logo, name, regulated badge), every signup/bonus/promo offer (`$5,000,000!`, `สมัคร`), and 100% of affiliate links or partner codes in screen captures (`CEO 2026-09-23 & 2026-12-18`).**
   **Why hard:** legal and platform ban safety — BOT's 25 Jun 2026 statement treats Forex ads/solicitations as offences, and visible partner links/codes trigger TikTok link/promo suppression or account strikes.

3. **HARD — Never click final Submit/Confirm/Save/Register, never touch KYC or money/card/password/OTP controls, and never log into customer accounts (`Q-20261227-0459-1343`, `roles/capture_operator.md`).**
   **Why hard:** safety and scope of authorization — acts on third-party systems or live money/identity outside read-only demo capture; `tools/capture_operator.py` enforces `ActionRefused` both statically and on live DOM elements (`LIVE_ELEMENT_JS`).

4. **HARD — Eye-audit every captured still and video keyframe at full `1080x1920` resolution; `pack_contact_sheet.jpg` or exit code `0` alone is not verification (`CEO/CTO 2026-09-23`).**
   **Why hard:** safety — `320px` contact-sheet thumbnails hide `14px` sharp reviewer IDs (`FX3090996564`) and small promo badges that only appear at full resolution.

5. **HARD — Credit pills (`credit_pill`, e.g. `ขอบคุณภาพจาก @BloombergTV + @Reuters`, using `+` never `·`) are allowed ONLY on `news_clip` and third-party `real_photo`; `coerce_credit_pill()` strips them on `screen_video`, `chart_capture`, `logo_icon`, and `none` (`CEO 2026-11-19 & 2026-12-28`).**
   **Why hard:** brand/compliance rule enforced in code — public web tools anyone can open (`TradingView`, `ForexFactory`, `Investing.com`) carry no photo credit, whereas third-party news broadcasts/photos require attribution without banned social glyphs (`·`).

6. **HARD — Never commit MP4s, PNG/JPG packs, fill values, or URL query tokens into git; media travels strictly via Drive (`archive` / `pull`) with MD5 read-back verification (`CXO_Rules_GDrive_Filing`).**
   **Why hard:** secret hygiene and repo bloat — URL query strings can carry session tokens, and binary media bloats git clones across all hosts.

7. **Editor Menu vs Real-Proof Rule (Advice / Fact):** `assets_pack.yaml` is an optional menu — the Editor chooses pacing and whether a beat needs B-roll or presenter A-roll. However, when the Editor includes a beat flagged `hint: recommended` (such as a CEO-sent X post or regulator page), show the real captured image/clip from the pack rather than drawing a synthetic HTML replica, and use `CMO_Standard_IOSAppIcons` for official squircle app icons.

8. **Dead-Site Evidence Fact:** Playwright `page.goto()` throws on `NXDOMAIN` when a scam domain goes dark. Capture the browser error page (`ERR_NAME_NOT_RESOLVED`) directly via headless Chrome `--screenshot` at `540x960 --force-device-scale-factor=2` into a fresh temporary profile, then pass it as `local_file` in `<plan.yaml>`.

## Verify

```bash
python3 tools/capture_operator.py pack --plan <plan.yaml> --out <pack_dir> --dry-run
```

Done looks like:
- `<pack_dir>/manifest.json` and `<pack_dir>/assets_pack.yaml` validate against `schema_version: "capture_pack.v2"` with all 8 top-level keys (`schema_version`, `episode_id`, `channel`, `date_th`, `script_sha256`, `drive_folder_id`, `contact_sheet`, `items`) and 17 per-item keys.
- Every media item has a lowercase 32-hex `md5`, exact `width`/`height` (`duration_s` on video, `null` on stills), stripped `source_url`, `credit_pill` populated **only** on `news_clip` / `real_photo`, and `drive_id` populated after `archive` read-back MD5 match.
- `<pack_dir>/pack_contact_sheet.jpg` AND every full-size `items/*` file have been inspected by eye with zero PII, zero rival/unapproved broker promos, and zero affiliate codes.

## Output format (`assets_pack.yaml`)

```yaml
schema_version: capture_pack.v2
episode_id: BL-EP87
channel: black_liquidity
date_th: '2026-12-29'
script_sha256: 5a1d8cb6f38605eb8d0569d14e93c96ce880564eee480303293e6153ccbfc575
drive_folder_id: 1AbCdEfGhIjKlMnOpQrStUvWxYz012345
contact_sheet: pack_contact_sheet.jpg
items:
  - line_id: L01
    sentence: เช็กใบอนุญาตจริงบนหน้า FCA Register ก่อนโอนเงินทุกครั้ง
    chosen_type: screen_video
    hint: recommended
    file_path: items/L01_screen_video.mp4
    drive_id: 1ZyXwVuTsRqPoNmLkJiHgFeDcBa987654
    md5: 0123456789abcdef0123456789abcdef
    width: 1080
    height: 1920
    duration_s: 4.0
    source_url: https://register.fca.org.uk/s/
    source_name: FCA Register
    captured_at_utc: '2026-12-29T09:45:00Z'
    credit_pill: null
    censored: true
    censor_notes: blurred unrelated banner row
    focus_hint: Official phone & firm reference row
```

## Failure modes seen

- **2026-09-23 (270px contact sheet missed sharp reviewer ID):** `pack_contact_sheet.jpg` alone hid `FX3090996564` next to a blurred avatar. Always open full-size `1080x1920` assets before `archive`.
- **2026-09-23 (Uncensored copy left in delivery folder):** Leaving a `*-clean.png` reference file inside the pack risks the Editor cutting uncensored promos/PII onto screen. Keep only censored assets inside `<pack_dir>/items/`.
- **2026-11-19 (Outdated search clip & eye-guessed boxes):** Generic search queries returned 2018/2023 clips; always check `ffprobe` creation date + broadcast chyron, and compute highlight boxes from pixel ink bounds (`tools/bl_real_event_refs.py measure`) rather than guessing coordinates.
- **2026-12-28 (`credit_pill` glyph & type drift):** Using middle dot `·` in credit pills trips `check-post-text.sh --mode social`, and putting `ขอบคุณภาพจาก` on public web captures clutters UI screens. Use `+` separator and restrict `credit_pill` strictly to `news_clip` and `real_photo`.

## References

- Tooling: `tools/capture_operator.py` (v2 unified `pack | censor | archive | pull | run`), `tools/bl_realfootage.py` (DOM-anchored censor profiles), `tools/bl_real_event_refs.py` (`0.00px` OpenCV ink-box measurement).
- Operator boundary: `roles/capture_operator.md` (`Q-20261227-0459-1343`).
- Related skills: `CMO_Procedure_RealFootageCapture`, `CMO_Procedure_BlackLiquidity_RealEventFootage`, `CMO_Standard_IOSAppIcons`, `CXO_Rules_GDrive_Filing`.

## Field notes
