# BLACK LIQUIDITY: YouTube Rebrand, Winbox Facebook Page Binding & Multi-Platform Drip Runbook

Authority: CEO Ruling `Q-20261217-1831-3de6` (2026-12-18 01:36 TH) and `ALL_Rules_HumanVoice` (Rules 1, 4, 7).

Rebrands the existing `TRADER UNCUT` YouTube Brand Account (`UCOAepnUB9kmEj75ofIrbgjg`, under `pass.gob1@gmail.com`) into **`BLACK LIQUIDITY` (`@black-liquidity`)**, binds the clean **`BLACK LIQUIDITY`** Facebook Page on Winbox (`Dorsine Gobb` Chrome `:9230`), and launches the 0-AI-token 2-3 clips/day Drip Queue (`tools/bl_multi_drip.py`) using the staged Launch Kit at `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/`.

---

## 1. One-Time YouTube PKCE OAuth Grant (`YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW`)

Reuses `YOUTUBE_JADETALLY_CLIENT_ID_RW` and `YOUTUBE_JADETALLY_CLIENT_SECRET_RW` from Infisical `Agents-Core/prod`, verifies `channels.list?mine=true` strictly equals **`UCOAepnUB9kmEj75ofIrbgjg`**, and pipes the refresh token directly into `Agents-Core/prod` as `YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW` via `--stdin` (zero tokens/secrets printed to stdout or logs).

Run inside a Contabo `--expects-input` Run Inbox card (timeout `1800` s):

```bash
cd /opt/MoonieXHQ/Agents/Core && python3 scripts/youtube-jadetally-auth.py --channel blackliquidity
```

1. Open the printed Google OAuth consent URL on mobile.
2. Sign in as **`pass.gob1@gmail.com`** and select the **`TRADER UNCUT`** Brand Account (**`UCOAepnUB9kmEj75ofIrbgjg`**) in the channel chooser.
3. Tap **Allow / Continue** until redirected to `http://localhost:8765/?state=...&code=...` (connection refused on phone is expected).
4. Copy the full `http://localhost:8765/...` address bar URL and paste it into the Run Card input box.
5. Verify identity lock after storage:

```bash
python3 tools/infisical_setup.py run Agents-Core prod --as contabo -- \
  python3 tools/yt_jadetally.py --channel blackliquidity whoami
```

---

## 2. Automated YouTube Channel Branding via Data API v3

Once `YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW` is stored in Infisical, apply the three API-writable branding surfaces from `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/` on Contabo (each verb enforces the `UCOAepnUB9kmEj75ofIrbgjg` lock and preserves existing `brandingSettings.channel` fields):

```bash
# 2.1 Upload Channel Banner (2560x1440 PNG, 1.36 MB <= 6 MB limit)
python3 tools/infisical_setup.py run Agents-Core prod --as contabo -- \
  python3 tools/yt_jadetally.py set-banner \
  --channel blackliquidity \
  --file /opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/02_youtube_banner_2560x1440.png

# 2.2 Update Channel About Description (991/1000 chars) & Keywords
python3 tools/infisical_setup.py run Agents-Core prod --as contabo -- \
  python3 tools/yt_jadetally.py update-channel \
  --channel blackliquidity \
  --description-file /opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/youtube_channel_description.txt \
  --keywords "BLACKLIQUIDITY ตลาดการเงิน เตือนภัยการลงทุน ความรู้เทรดเดอร์ รีเบตค่าสเปรด"

# 2.3 Set 150x150 PNG Corner Watermark
python3 tools/infisical_setup.py run Agents-Core prod --as contabo -- \
  python3 tools/yt_jadetally.py set-watermark \
  --channel blackliquidity \
  --file /opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/03_youtube_watermark_150x150.png \
  --timing-type fromStart \
  --offset-ms 0
```

---

## 3. Four Manual YouTube Studio Customization Items (Not Writable via YouTube API)

YouTube Data API v3 forbids mutating Channel Name, `@handle`, Avatar/Profile Picture, and Channel Profile Links via API. Set these 4 items once in **YouTube Studio -> Customization -> Profile** while switched to `UCOAepnUB9kmEj75ofIrbgjg`:

1. **Name:** `BLACK LIQUIDITY`
2. **Handle:** `@black-liquidity`
3. **Profile Picture (Logo):** Upload `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/01_profile_logo_800x800.png` (`800x800` PNG).
4. **Single Channel Bio Link:** `https://mooniex.com/c/@blackliquidity` (sole public link surface; every video Title, Description, Tag, and Comment carries **zero links and zero partner codes** per `ALL_Rules_HumanVoice` Rule 7).

---

## 4. One-Time Clean Winbox Facebook Page (`BLACK LIQUIDITY`) Creation & Binding

Facebook Reels publishing runs through the dedicated Chrome profile on Winbox (`~/.fb-automation/chrome-profile`, CDP port `9230`, signed in under the clean operator profile **`Dorsine Gobb`**) via `tools/fb_reel_post.py`.

1. **Create / Open the Page on Winbox Chrome (`:9230`):**
   - Page Name (exact `h2` text): **`BLACK LIQUIDITY`**
   - Category: Financial Service / Media & News Company
   - Website (Bio Link): **`https://mooniex.com/c/@blackliquidity`**
   - Profile Picture: `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/01_profile_logo_800x800.png`
   - Cover Banner: `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/04_facebook_cover_1640x624.png`
   - About / Intro Bio: `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/brand_kit/facebook_page_about.txt`
2. **Hide Creator / Admin Attribution:**
   - In **Page Settings -> Page Setup / Page Transparency / Featured**, ensure personal profile owner attribution (`Dorsine Gobb` or any personal profile) is **hidden / off** on public About & featured surfaces, and verify comment/post identity acts strictly as **`BLACK LIQUIDITY`**.
3. **Record `profile_id` and Business Suite `asset_id` in `config/fb_pages.yaml`:**
   - Copy `profile_id` from `https://www.facebook.com/<profile_id>` (or `profile.php?id=<profile_id>`).
   - Open `https://business.facebook.com/latest/home` for **`BLACK LIQUIDITY`** and copy `asset_id=<asset_id>` from the URL.
   - Replace `PENDING_WINBOX_FB_PAGE_ID` and `PENDING_WINBOX_FB_ASSET_ID` under `pages.blackliquidity` in `config/fb_pages.yaml`.
4. **Verify Composer Gate in `--dry-run` (0 posts published):**

```bash
.venv/bin/python tools/fb_reel_post.py \
  --cdp http://127.0.0.1:9230 \
  --asset-id <ASSET_ID> \
  --page-id <PROFILE_ID> \
  --page-name "BLACK LIQUIDITY" \
  --video C:\MoonieX\bl\sample.mp4 \
  --cover C:\MoonieX\bl\sample_cover.png \
  --caption-file C:\MoonieX\bl\sample_caption.txt \
  --dry-run
```

---

## 5. Zero-Token 2-3 Clips/Day Multi-Platform Drip Queue (`tools/bl_multi_drip.py`)

`tools/bl_multi_drip.py` natively consumes `/opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/manifest/drip_manifest.json` (`queue` schema, 23 audited episodes with `final_mp4_id`, `final_mp4_md5`, and 5 `hashtags` per clip), pre-flight checks every item via `scripts/check-post-text.sh --mode social` + Rule 7 zero-link/zero-code guard, and stages due clips read-only from Google Drive with MD5 verification (`CXO_Rules_GDrive_Filing` Rule 12).

```bash
# Dry-run schedule & pre-flight check across all 23 curated episodes (default mode, mutates nothing)
python3 tools/bl_multi_drip.py \
  --manifest /opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/manifest/drip_manifest.json \
  --state-dir /opt/MoonieXHQ/Work/bl-multi-drip/state \
  --slots "09:30,14:30,19:30" \
  --max-per-day 3 \
  --yt-quota-cap 8250 \
  --dry-run

# Live tick (cron / systemd timer every slot in Asia/Bangkok; idempotent SQLite ledger)
python3 tools/bl_multi_drip.py \
  --manifest /opt/MoonieXHQ/Work/BL-YTFB-LaunchKit/manifest/drip_manifest.json \
  --state-dir /opt/MoonieXHQ/Work/bl-multi-drip/state \
  --slots "09:30,14:30,19:30" \
  --max-per-day 3 \
  --yt-quota-cap 8250 \
  --live
```

- **YouTube Quota Math:** `1,650` units per upload + thumbnail (`1,600` `videos.insert` + `50` `thumbnails.set`). At `3` clips/day = `4,950 / 10,000` units/day, well below `--yt-quota-cap 8250` (`5` uploads max/day).
- **Crash-Safe Idempotency:** `<state-dir>/drip_state.sqlite3` tracks `(episode_id, platform)` status (`published`, `published_unverified`, `failed`, `pending`). Re-running after a partial failure retries only failed/pending platforms and never double-posts an already-published clip.
