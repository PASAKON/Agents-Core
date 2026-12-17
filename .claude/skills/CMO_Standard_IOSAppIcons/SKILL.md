---
name: CMO_Standard_IOSAppIcons
kind: standard
description: 'STANDARD — Render trademark-safe official iOS App Store squircle icons (XM, Exness, Bitunix, MT5, TikTok, LINE, Facebook, TradingView) in MYPASAKON and BLACK LIQUIDITY cuts with 30-day freshness checks. Trigger on /CMO_Standard_IOSAppIcons, "LOGO ในรูปแบบ APPLICATION IOS", "iOS App Icon", "โลโก้แอป", "เช็คโลโก้เปลี่ยน".'
owner: CMO
audience: [cmo, cto, project_head, video_editor, developer]
created_by: agent
author: {role: project_head, date: "2026-12-17"}
improved_by: []
aka: []
---

# What a good iOS App Store Brand Icon treatment is (`MYPASAKON` & `BLACK LIQUIDITY`)

Defines how `MYPASAKON` (`@mypasakon`) and `BLACK LIQUIDITY` (`@black_liquidity`) display third-party app, tool, broker, and social-platform marks (`XM`, `Exness`, `Bitunix`, `MT5`, `MT4`, `TradingView`, `TikTok`, `LINE`, `Facebook`, `Instagram`, `YouTube`, `Telegram`, `ChatGPT`, `Claude`) as official unmodified iOS App Store squircle icons (CEO ruling 2026-12-17: *"เวลาเราพูดถึง Application หรือ Brand ของเครื่องมือต่างๆ ... เราสามารถใช้ LOGO ในรูปแบบ APPLICATION IOS ได้นะ ... เอาเฉพาะ Logo ที่ใส่แล้วไม่ผิดกฎเครื่องหมายการค้านะ"*), backed by a shared dated icon library and a mandatory 30-day freshness check (`tools/ios_app_icons.py`).

## When to invoke / when NOT to

- **Invoke** whenever an episode, tutorial, Hook Cover, or motion graphic on `MYPASAKON` or `BLACK LIQUIDITY` names or demonstrates an actual software app, trading terminal, broker app, or social platform (`XM → MT5`, `Exness → MT5`, `Bitunix`, `TradingView`, `Comment on TikTok`, `LINE OA`, `ChatGPT`, `Claude`).
- **Do NOT invoke** when depicting a scam company, unlicensed scheme, or criminal/watchdog allegation: never put a clean glossy iOS App Store icon on an accusation graphic — use censored public web evidence with `partial_logo` (`~40%` pixelation) under `CMO_Procedure_RealFootageCapture` instead.

## Shared library & 30-day freshness contract

- **Google Drive shelf (shared across all channels, approved `Q-20261217-1500-3f68`):** `ALL DRAFT/ASSETS/ALL Assets/iOS App Icons/` (**Drive ID `1K-_F6j-2MobWCBYL9F8aBWiLu7thUmPD`**, under `ALL Assets` `1GGow7ah2IGPymXC1Tz31Aqifdsi8NGNm`; manifest ID `1r00xbiBpq84L-174951hGsyQomqkVxP7`, recorded in `CXO_Knowledge_GDrive_FolderMap`).
- **Local HQ cache (approved `Q-20261217-1500-3f68`):** `Assets/MoonieX/IOSAppIcons/` (`hq.yaml` row `Assets/MoonieX/IOSAppIcons`), managed by `tools/ios_app_icons.py` and `IOS_ICONS_MANIFEST.json`.
- **Dated file naming:** `(<AppName>-iOS-512)_(<DD-MM-YYYY>).jpg` — e.g. `(XM-iOS-512)_(17-12-2026).jpg`, `(MT5-iOS-512)_(17-12-2026).jpg`, `(TikTok-iOS-512)_(17-12-2026).jpg`.
- **30-day freshness check (`tools/ios_app_icons.py check`):** before rendering any cut, run `check` on the apps used in that episode. If `today - verified_date >= 30` days, the tool queries Apple's live Lookup API (`https://itunes.apple.com/lookup?id=<trackId>&country=th`):
  - Same MD5 → updates `verified_date` and `refresh_after` (`+30` days) with zero re-upload.
  - Changed MD5 (the brand shipped a new App Store icon) → writes a **new** dated file `(<AppName>-iOS-512)_(<DD-MM-YYYY>).jpg` while keeping prior dated files intact (`CXO_Rules_GDrive_Filing` Rule 11), updates `current_file` in `IOS_ICONS_MANIFEST.json`, and flags `needs_drive_sync: true` for upload + MD5 read-back to Drive.

## The spec (numbered, each checkable)

1. **HARD — Trademark-Safe Nominative Fair Use Only (Unmodified Official Icon, Referential Context Only).**
   - Use an app's icon **only** to identify that exact app/platform when speaking about, teaching, or demonstrating it (`[XM] → [MT5]` wallet transfer, `TradingView` chart setup, `พิมพ์ XM ในคอมเมนต์ TikTok`).
   - Render the `512×512` artwork **100% unmodified**: never recolour, stretch, crop into the mark, stamp text across the face of the icon, or combine a third-party mark with our channel logo to look like a joint brand.
   - Never write or imply official sponsorship, endorsement, or certification (`"Official Partner"`, `"Certified by..."`) unless explicitly authorised by a written sponsor brief (`CMO_Procedure_ClientScript_Handoff`). Keep our own channel identity clear (`BLACK LIQUIDITY` top-right `#bug` or `MYPASAKON` presenter/theme).
   - **Why hard:** legal & platform safety — altering a registered trademark, implying false endorsement, or placing a clean trademarked app icon onto a scam/defamation accusation exceeds nominative fair use and triggers trademark takedowns or legal liability.

2. **HARD — Never Place Clean iOS App Icons on Scam / Criminal Accusation Graphics, and Never Use Apple Inc.'s Logo.**
   - In fraud/scam exposés, never render a glossy iOS App Store icon next to words like `"โกง"`, `"ฟอกเงิน"`, `"แก๊งมิจฉาชีพ"`; follow `CMO_Procedure_RealFootageCapture` (`partial_logo` pixelation on real web/news captures).
   - Never render Apple Inc.'s bitten-apple corporate mark or `"Download on the App Store"` badge — render only the third-party app's square artwork inside CSS rounded corners.
   - On public posts naming a broker we earn from (`XM`, `Exness`, `Bitunix`), obey Thai BOT/SEC rules (`CMO_Standard_BlackLiquidity_Script`): educational/tutorial framing + standing `.footer-legal` / `.bl-legal` risk disclaimer, zero public affiliate links, zero promised `%` or `$` per-lot rebate numbers.
   - **Why hard:** legal & regulatory scope — Thai BOT/SEC compliance and Apple/broker trademark guidelines prohibit false affiliation badges, defamatory mark misuse, and public FX solicitation.

3. **HARD — Fetch Only by Pinned Official Apple `trackId` + Verified `sellerName` (`country=th` Default).**
   - Always resolve icons through `tools/ios_app_icons.py` (`OFFICIAL_REGISTRY` pinned `track_id` + `expected_seller`), never an unverified `country=us` keyword search or random Google Images PNG.
   - If adding a new app (`tools/ios_app_icons.py fetch <App> --track-id <id> --country th --expected-seller "<Publisher>"`), inspect `sellerName` and `bundleId` first; if uncertain whether the app is official, stop and raise a CEO Question Card (`ALL_Protocol_RunInbox`).
   - **Why hard:** safety & brand credibility — on 2026-12-17, querying Apple's US storefront (`country=us`) for `"Exness"` returned fake Cyrillic clone apps (`6814601244 Eхnеs· Trace` by `BRAMWELL AINSWORTH`) because `Exness Global Limited` (`1359763701`) publishes on `country=th`, not `us`.

4. **iOS Squircle Visual Geometry (`1080×1920` Canvas).**
   - Replace plain text boxes (`[MT5]`, `[XM]`, `[TikTok]`) with the official `512×512` artwork styled as an iOS squircle:
     ```css
     .ios-app-icon {
       width: var(--icon-px, 124px);
       height: var(--icon-px, 124px);
       border-radius: 22.5%;
       object-fit: cover;
       display: block;
       box-shadow:
         0 14px 34px rgba(0, 0, 0, 0.55),
         0 0 0 1.5px rgba(255, 255, 255, 0.24);
     }
     ```
   - Standard sizes on `1080×1920`:
     - **Tier A `น้อย` Hero Transfer / Pair (`[App A] → [App B]` or `[App] → ฿`):** `128–156px` (`gap: 34–44px`, crisp vector arrow between icons, zero outer card box).
     - **Hook Cover Floating Badge / Headroom Pill:** `88–116px` (`-4°..+4°` subtle tilt optional on Hook Covers only, never distorting `1:1` aspect ratio).
     - **Closing Comment / Action CTA (`พิมพ์ XM ที่คอมเมนต์`):** `84–108px` paired with `1–2` short floating pills (`<= 6` words total).
   - Channel adaptation:
     - `BLACK LIQUIDITY`: dark studio canvas or full-bleed real screen footage, subtle neutral/white `rgba(255,255,255,0.24)` rim shadow (or `#D4282D` / `#F5C84B` arrow accent outside the icon — never recolouring the icon itself).
     - `MYPASAKON`: `#191410` warm brown studio canvas or real screen footage, muted-gold `#E4C68B` vector arrow/connector outside the icon while keeping the iOS icon's own brand colours 100% intact.

5. **HARD — Embed as `data:image/jpeg;base64,...` (or `page.goto("file://...")`), Never `file://` Inside `page.set_content()`.**
   - Chromium `page.set_content(html)` runs on `about:blank` and silently blocks `<img src="file:///...">`, rendering a broken-image icon (`ep75_v4_end_120s.jpg` incident, 2026-12-16). Always inline the output of `tools/ios_app_icons.py data-uri <AppName>` (or navigate via `page.goto("file:///.../scene.html")`) and verify every rendered icon frame by eye via `read_file`.
   - **Why hard:** render correctness — a broken-image glyph on a 150px hero app icon ruins the frame while headless Chromium exits `0` without throwing an error.

## Pinned Official App Store Registry (verified 2026-12-17, `country=th`)

| App key | Apple `trackId` | Official `sellerName` | Current Drive file (`1K-_F6j-2MobWCBYL9F8aBWiLu7thUmPD`) | Drive File ID |
|---|---:|---|---|---|
| `XM` | `1072084799` | `Trading Point Holdings Ltd` | `(XM-iOS-512)_(17-12-2026).jpg` | `1e6n757_xc_AyKrIe-i23goshXycDbxdL` |
| `Exness` | `1359763701` | `Exness Global Limited` | `(Exness-iOS-512)_(17-12-2026).jpg` | `1njEb_XQ3MqFJ2Rf1iCAazAsMTdjW0F5U` |
| `Bitunix` | `6446243957` | `UCC Technologies LLC` | `(Bitunix-iOS-512)_(17-12-2026).jpg` | `1fipJPfbx5IuroQxeL49fZ8JlHku_Gr-7` |
| `MT5` | `413251709` | `MetaQuotes Software Corp.` | `(MT5-iOS-512)_(17-12-2026).jpg` | `19Kk81Km96t6HOgUpw9ZQLcVaABFx3YMW` |
| `MT4` | `496212596` | `MetaQuotes Software Corp.` | `(MT4-iOS-512)_(17-12-2026).jpg` | `1CwJmdVbpu3nluEGicXyHUiItyO0rZYeb` |
| `TradingView` | `1205990992` | `TradingView, Inc.` | `(TradingView-iOS-512)_(17-12-2026).jpg` | `1qNfK4n4EpaupEnTLmytyVH4q5ZtCNCoD` |
| `TikTok` | `1235601864` | `TIKTOK PTE. LTD.` | `(TikTok-iOS-512)_(17-12-2026).jpg` | `13XMWwBZ6_9L0JDSTPYsJb_gQknwUt5s1` |
| `LINE` | `443904275` | `LY Corporation` | `(LINE-iOS-512)_(17-12-2026).jpg` | `1wc1u62gJpcZxKAzcNro232gxHD40-8yt` |
| `Facebook` | `284882215` | `Meta Platforms, Inc.` | `(Facebook-iOS-512)_(17-12-2026).jpg` | `1U3llmC3LRaBOAQppIEzra7zvF-BZef4R` |
| `Instagram` | `389801252` | `Instagram, Inc.` | `(Instagram-iOS-512)_(17-12-2026).jpg` | `1pp9QTf-jLr6NHjmj2l0HGeKNjQo441AL` |
| `YouTube` | `544007664` | `Google LLC` | `(YouTube-iOS-512)_(17-12-2026).jpg` | `1nX58eJzwCmWgAIM5Z8jKS5-GhM5zF9w-` |
| `Telegram` | `686449807` | `Telegram FZ-LLC` | `(Telegram-iOS-512)_(17-12-2026).jpg` | `1lZIuJzNolj2ReyvN0UtUpgxvIzwA6bTv` |
| `ChatGPT` | `6448311069` | `OpenAI OpCo, LLC` | `(ChatGPT-iOS-512)_(17-12-2026).jpg` | `1p7Xrlg4Wpicb4CmKFv55XTLWMhGD6mTf` |
| `Claude` | `6473753684` | `Anthropic PBC` | `(Claude-iOS-512)_(17-12-2026).jpg` | `162fzz_Oypl5p3olX9JG37ue2AgI7eDG3` |

## The check

Run before cutting or re-cutting any episode that renders app icons:

```bash
/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/ios_app_icons.py check XM Exness MT5 TikTok
```

60-second eye check on the rendered QC sheet (`read_file`):
1. Every named app/tool uses its crisp `1:1` iOS squircle (`border-radius: 22.5%`) — zero plain `[MT5]` text boxes, zero broken-image icons.
2. Icon colours and proportions are 100% unmodified official App Store artwork.
3. No clean app icon sits on a scam/criminal accusation card, no `"Official Partner"` claim is added without sponsor approval, and `.footer-legal` / `.bl-legal` is present when a broker icon appears.

## Good vs bad

- **Good (`XM-Carbon-V2` & `MYPASAKON` Tier A `น้อย`):** `tools/ios_app_icons.py check XM MT5 TikTok` confirms both icons are `< 30` days fresh; the transfer beat renders `[XM iOS Squircle 140px] → [MT5 iOS Squircle 140px]` via base64 data URIs with `+$14.63` and `เข้าพอร์ตทันที` (`4` words, zero outer card box, unmodified official icons).
- **Bad (3 real defects caught 2026-12-16..17):**
  1. Rendering `[XM Icon] → [MT5]` where `MT5` is a plain CSS text rectangle instead of `(MT5-iOS-512)_(17-12-2026).jpg`.
  2. Passing `<img src="file:///.../xm_appstore_512.jpg">` to Playwright `page.set_content()`, producing Chromium's broken-image placeholder (`ep75_v4_end_120s.jpg`, 2026-12-16).
  3. Searching `itunes.apple.com/search?term=Exness&country=us` without checking `sellerName`, which returns fake Cyrillic clone app `6814601244 Eхnеs· Trace` instead of `1359763701 Exness Global Limited`.

## Related

- `CMO_Procedure_BlackLiquidity_Cut` (§5a.4 item 2 & item 7 — Tier A `น้อย` motion & rebate CTA)
- `CMO_Procedure_MYPASAKON_Cut` (§Channel-Specific Rules item 4 & Archetype 5 — Brown/Gold motion graphics)
- `CMO_Procedure_RealFootageCapture` (`partial_logo` ~40% censoring for scam/watchdog subjects where clean iOS icons are forbidden)
- `CMO_Standard_BlackLiquidity_Script` (Thai BOT/SEC compliance when naming brokers)
- `CXO_Rules_GDrive_Filing` & `CXO_Knowledge_GDrive_FolderMap` (`ALL DRAFT/ASSETS/ALL Assets/iOS App Icons/` filing & Rule 11 version retention)

## Field notes

- 2026-12-16 [WRONG] §Spec 5 — Playwright `page.set_content()` runs under `about:blank` and silently blocks `<img src="file:///...">`, rendering broken-image placeholders in `EP75 V3` closing XM/Exness badges while exiting 0; embedding `data:image/jpeg;base64,...` via `tools/ios_app_icons.py data-uri` fixed all frames · evidence: artifact ep75_v3_end_120s.jpg vs ep75_v4_end_120s.jpg → §Spec 5 · status: promoted
- 2026-12-17 [WRONG] §Spec 3 — unpinned iTunes Search API query `term=Exness&country=us` returned fake Cyrillic clone app `6814601244` (`Eхnеs· Trace` by `BRAMWELL AINSWORTH`) at rank #1 because `Exness Global Limited` (`1359763701`) publishes on `country=th`, not `us`; pinned `trackId` + `expected_seller` check in `tools/ios_app_icons.py` blocks clone results · evidence: tools/ios_app_icons.py verification 2026-12-17 → §Spec 3 · status: promoted
