---
name: CMO_Standard_ChannelVisualKit
kind: standard
description: 'STANDARD — Multi-platform channel visual kit (Linktree, YouTube, Facebook, LINE OA, OpenChat 9:16 cover, dual-admin avatars, clip grid safe-zone, naming & bio) for BL, MYPASAKON, Jade Tally, and TradeToTheMoon. Trigger on /CMO_Standard_ChannelVisualKit, "ทำรูปช่อง", "ทำ Cover ช่อง", "ทำปก LINE", "สร้างชุดภาพช่องใหม่". Not for lakorn covers.'
owner: CMO
audience: [cmo, project_head, video_editor, web_designer, browser_operator]
created_by: agent
author: {role: cmo, date: "2026-12-18"}
improved_by:
  - {role: cmo, date: "2026-12-18", what: "CEO Q-20261218-1219-178f ruling: Dupe hair is clean-cropped 100% inside the RICH beanie with zero hair locks/curls sticking out behind the ears or neck; approved assigning distinct winning styles across Linktree (Style B Vault Chair), YouTube (Style A Red Neon Frame), and Facebook (Style C Editorial Noir)"}
aka: []
---

# What a good multi-platform channel visual kit, cover suite, and LINE setup look like

Defines the complete **7-surface visual brand kit, pixel safe-zone geometry, Nano Banana Pro 3 character-cover workflow, LINE OpenChat dual-crop & anti-ban dual-admin architecture, clip grid-cover safe-zone, and channel naming/bio contract** for every MoonieX HQ content channel — live on **BLACK LIQUIDITY**, **MYPASAKON**, **Jade Tally**, and ready as the turnkey launch blueprint for **TradeToTheMoon (`TTTM`)** (TikTok + Facebook + YouTube + LINE Community + Linktree) and any future channel.

## When to invoke / when NOT to

- **Invoke** whenever launching a new channel (such as `TradeToTheMoon`), redesigning or auditing covers/avatars across **Linktree (`mooniex.com/c/@<channel>`)**, **YouTube**, **Facebook**, **LINE Official Account (`LINE OA`)**, or **LINE OpenChat**, creating **Silent Owner vs Active Co-Admin avatars**, or checking **video clip covers** against profile-grid safe zones.
- **Do NOT invoke** for:
  - `ละครสั้นคุณธรรม` / ILAG drama episode covers (`CMO_Procedure_ChatGPTImage_LakornCover`) or daily knowledge cards (`CTO_ILAG_LakornTheme`).
  - Rendering inside-video iOS squircle app icons (`CMO_Standard_IOSAppIcons` owns the icon asset generator; this skill specifies where Linktree/covers use them).
  - Prose/script anti-AI-slop rules (`ALL_Rules_HumanVoice`, `CMO_Standard_HumanVoice_BrandMatrix`).
- **Refusal precondition:** Refuse to generate any character or founder cover with `Nano Banana Pro 3` (`image-generator`) until you have **opened and verified by eye (`read_file`) the channel's canonical character/founder reference plates (`CAST.md` or verified DSLR portraits)**. Never guess or use unverified benchmark frames.

## The spec

### 1. Canonical Channel Personas & Character Reference Gate

| Channel | Visual Persona / Anchor | Canonical Reference Source | Palette & Lighting DNA | Clip Cover Owner Skill |
|---|---|---|---|---|
| **BLACK LIQUIDITY** (`@black_liquidity` / `@blackliquidityth`) | **`Dupe`** (`dupe`) — official AI Character Influencer: sharp-featured young Western man in black ribbed knit `RICH` beanie (**short hair 100% tucked inside beanie — ZERO hair locks or curls sticking out behind ears/neck**), dark Wayfarer sunglasses, tailored black blazer over crisp white polo | HQ workspace `Assets/BlackLiquidity/character-refs/` (`CAST.md`, `ref_01`..`ref_08`, `bl_character_refs_sheet.jpg`) | Matte Obsidian (`#07070A`), Investigative Crimson (`#DC2626`), Sovereign Champagne Gold (`#D4AF37`) | `CMO_Procedure_BlackLiquidity_HookCover` |
| **MYPASAKON** (`@mypasakon`) | **Golf Pasakon** — real CEO founder & beginner-friendly trading mentor (true DSLR likeness) | Google Drive `XM GALA DINER 2023` (`1jd5g8gwRU1fhoe6bGJh5jkzj5CPswXy2`: `IMG_1326`, `IMG_1325`, `IMG_1316`, `IMG_1318`, `IMG_1357`) | `3000K` Warm Studio Brown & Gold (`#1A1410`, `#D4AF37`, `#F5E6C8` — `CMO_Standard_MYPASAKON_BrownGold`) | `CMO_Procedure_MYPASAKON_Cut` |
| **Jade Tally** (`@JadeTally`) | Per-series Donghua protagonists locked in series `CAST.md` | Series `CAST.md` plates (`CMO_Standard_JadeTally_ChannelDNA`) | Emerald-Jade (`#00C875`) + Imperial Gold (`#D4A237`), zero blue | `CMO_Procedure_JadeTally_ViralShorts` |
| **TradeToTheMoon** (`TTTM` — upcoming TikTok + FB + YT + LINE Community) | Charter `CAST.md` character/mascot anchor + palette before Post #1 | Lock 6–8 multi-angle plates in `Assets/TradeToTheMoon/character-refs/CAST.md` before cover generation | Lock primary dark/light canvas hex + 2 accent tokens before rendering Surfaces 1–7 | Charter or bind to channel cut skill at launch |

1. **HARD — Inspect the verified character/founder reference plates by eye (`read_file`) before calling `Nano Banana Pro 3` (`image-generator`).**
   **Why hard:** brand identity & rework waste — on 2026-12-18 `MYPASAKON` Cover Pass 1 passed `viral_measured_8frames.jpg` (a dissected competitor TikTok video) instead of CEO Golf Pasakon's real DSLR photos, rendering a stranger's face and requiring a full re-shoot (`Q-20261218-1010-352b`).
2. **Nano Banana Pro 3 (`image-generator`) 3-Style Selection Workflow:**
   - Run **1–2 generations sequentially** via `send_message` to an existing `image-generator` subagent rather than launching 3 parallel subagents simultaneously (3 parallel calls triggered `HTTP 503 UNAVAILABLE` capacity errors on 2026-12-18).
   - Deliver **3 clearly distinct art-directed styles** (e.g., Style 1: Signature Studio/Trading Floor; Style 2: Architectural/Vault Cinema; Style 3: Minimalist Editorial Monograph) with consistent 1:1 character likeness, build a `Desktop vs Mobile` responsive comparison sheet, and raise a `/run` Question Card (`tools/ask_run.py ask --pick one`) as `role=project_head --lane cmo`.

### 2. The 7-Surface Pixel & Safe-Zone Matrix (Measured on Real iOS & Desktop)

| # | Surface | Master Canvas | Critical Safe Zone / Dual-Crop Box | Mandatory Layout & Exclusion Rules |
|---|---|---|---|---|
| **1** | **Linktree Hero Cover** (`mooniex.com/c/@<channel>`) | `1600 x 900` (`16:9` JPG `< 450 KB`) | **Mobile:** full `16:9` (`1600 x 900`) · **Desktop:** center `5:2` band **`y = 180..720`** (`1600 x 640`) | Place character (`Dupe` / `Golf Pasakon`) on right third (`x = 64%..88%`) with top of head/beanie/hair and chin strictly inside **`y = 170..730`** so Desktop `5:2` never decapitates hair or hats. Left poster headline sits in `x = 8%..56%, y = 240..600`, clearing the bottom-left circular channel avatar (`x < 260, y > 620`) and bottom fade. Page buttons use light/medium font weight + official iOS Squircle icons (`CMO_Standard_IOSAppIcons`). |
| **2** | **YouTube Channel Banner** (+ Profile & Watermark) | `2560 x 1440` (`16:9` PNG/JPG `< 6 MB`) | **All-Device Safe Strip:** center **`1546 x 423`** (**`x = 507..2053, y = 508..931`**) | Can share visual concept with Facebook Cover, re-framed so **100% of character head/face, brand title, tagline, and educational disclaimer live inside `x = 507..2053, y = 508..931`**. Pair with `800 x 800` circular-safe profile logo (`r <= 355px`) and `150 x 150` transparent corner watermark. *(Note: unverified new YouTube channels reject custom video `thumbnails.set` with `HTTP 403`; keep non-fatal warning so uploads never loop-duplicate.)* |
| **3** | **Facebook Page Cover** | `1640 x 624` (PNG/JPG) | **Mobile Safe Crop:** center **`1120 x 540`** (`x = 260..1380, y = 42..582`) | Adapt from the YouTube master art while keeping **0 text and 0 faces inside the bottom-left circular profile avatar exclusion zone (`x < 420, y > 320`)** on both Desktop and Mobile. |
| **4** | **LINE OpenChat Cover** *(Dual Wallpaper + List Circle)* | **`1080 x 1920` (`9:16` Vertical JPG `< 500 KB`)** | **Mobile Chat Room:** full `9:16` (`y = 0..410` covered by top bar/ad/pin) · **Circular List Icon:** `r = 540px` circle auto-cropped at **`Center = (540, 915)`** (`47.6%` from top) | **Solid matte dark background (`#08090D` / `#0B121A`), ZERO card frames, ZERO long Thai/EN sentences on wallpaper.** Place **stacked vertical Emblem (top) + Brand Wordmark (bottom) ONLY**, bounding box **`600–640 px` wide x `600–660 px` tall (`56%–60%` of circle width)** centered at **`(540, 915)`** in muted metallic luminance so chat bubbles remain readable and the `64 x 64` list circle sits dead-center like `MoonieX VIP`. In LINE Desktop cropper drag zoom slider all the way left (`-` full `9:16` 1:1) and set `Category = Finance & business`. |
| **5** | **LINE OpenChat Dual-Admin Avatars** *(Anti-Ban Crown Split)* | `640 x 640` (`1:1` JPG `< 400 KB` x 2 files) | **LINE Circle Crop:** `r = 320px` · **Inner Safe Ring:** **`r <= 284px`** | Always produce **2 tier-separated avatars** distinguishable at `40 x 40 px`: **(a) Silent Master Crown Owner** (`05_<ch>_owner_avatar_640x640.jpg`, Sovereign Champagne Gold `#D4AF37`, pill `• <CH> OWNER •` / `• OFFICIAL OWNER •`) sent to CEO's LINE; **(b) Active Operational Co-Admin** (`04_<ch>_admin_avatar_640x640.jpg`, channel accent e.g. Crimson `#DC2626`, pill `• INSIDER ADMIN •`). |
| **6** | **LINE Official Account (`LINE OA`) Profile & Cover** | Profile `640 x 640` · Cover **`1080 x 878`** | **OA Cover Upper Safe Band:** **`x = 90..990, y = 90..480`** | LINE OA's circular profile avatar and white bottom info sheet cover **`y > 520`** and bottom-left of the `1080 x 878` cover; keep 100% of emblem, title, and subtitle inside `y = 90..480`. |
| **7** | **Video Clip Cover** *(TikTok / Reels / Shorts)* | `1080 x 1920` (`9:16` JPG) | **Profile Grid `3:4` Center Crop:** `1080 x 1440` (**`y = 240..1680`**) | Keep hook headline, character/protagonist faces, and top-right brand/date stamp inside `y = 240..1680` so the `3:4` profile grid never clips titles. On news-dated channels (`BLACK LIQUIDITY`), top-right `HEADER_DATE` (`DD MMM YY`) follows the **`03:00 น.` post-midnight cutoff rule** (auto re-rendered if queued to a later publish day). |

3. **HARD — Never upload a horizontal `16:9` (`1280 x 720`) or boxed-sentence banner as a LINE OpenChat Cover.**
   **Why hard:** UX breakage across every member's phone — measured on CEO's iPhone on 2026-12-18 (`BLACK LIQUIDITY` OpenChat v1): LINE stretches/crops OpenChat covers into a `9:16` portrait chat wallpaper (`237 x 421` cropper window) AND auto-cuts the circular OpenChat list icon slightly above center at `(540, 915)`. A horizontal card gets sliced on both sides (`BLACK LIQUIDIT`), collides directly behind white chat text, and shrinks into an unreadable strip inside the `64 x 64` list circle.
4. **HARD — Never leave an automated or daily-posting LINE account holding the sole Master Crown of a channel OpenChat.**
   **Why hard:** irreversible community loss — if LINE restricts or bans the active posting admin while it holds the Master Crown, room governance is jeopardized. Always send the Sovereign Gold Owner Avatar directly to the CEO's LINE (`สมพงษ์` + `Keep Memo`), have the CEO's silent personal main account join under an OpenChat-only alias (`<BRAND> (Official)` or `<CH> Master (ผู้ดูแลระบบ)` — **0 posts, 0 links, 0 automation**), transfer the **Master Crown** to that silent account, and demote the active posting account (`<CH> Insider (แอดมิน)`) to **Co-Admin**.
5. **HARD — Never place raw affiliate/partner links, partner codes, or `%` rebate rates on any cover image, clip cover, public bio, Linktree button label, or OpenChat description (`ALL_Rules_HumanVoice` Rule 7).**
   **Why hard:** compliance & evergreen asset durability — partner links change over time and public solicitation triggers platform restrictions. Public surfaces link **only** to `https://mooniex.com/c/@<channel>`; partner links/codes go strictly in 1-on-1 private Inbox only after the user asks.

### 3. Channel Naming, Public OpenChat Funnel & Centered 5-Line Bio

1. **Public OpenChat Credibility Room Naming & Settings:**
   - **Room Name Pattern:** `<BRAND> | <Credibility & Rebate-Proof Value>` (e.g., `BLACK LIQUIDITY | ห้องวงใน & รีวิวคืนสเปรดจริง`).
   - **Access Mode:** **100% Public 24/7 auto-join** (no approval gate, no passcode, searchable under `Category: Finance & business`) so prospects entering from Linktree Button #1 (`กลุ่มสาธารณะ · เข้าดูฟรี 24 ชม.`) can verify real member rebate payout proofs, red-folder news/spread alerts, and broker event updates anytime.
   - **OpenChat Description (`<= 150` chars, zero affiliate links, zero `%`):** state public verification purpose + news/spread alerts + Linktree pointer (`mooniex.com/c/@<channel>`) + 2 brand/topic hashtags.
2. **LINE OA Naming & Trust Profile:**
   - Status message `<= 20` chars (`ดูแลคืนค่าสเปรดทุกไม้`), hours `08:00–22:00`, website `https://mooniex.com/c/@<channel>`, social links (TikTok/YouTube/Facebook), and published `page.line.me/<oa_id>`.
3. **5-Line Visually-Centered Social Bio (`CMO_Standard_HumanVoice_BrandMatrix` §3.5):**
   - Space-indented 5-line layout (Line 1 bookended hook, Line 2 `~14–16` spaces ALL-CAPS brand, Line 3 blank, Line 4 `~4` spaces mandatory `เพื่อการศึกษา ไม่ชักชวนการลงทุน`, Line 5 `~12` spaces `ข้อมูลเพิ่มเติมกดลิงก์ 👇`) over single Website URL `https://mooniex.com/c/@<channel>`.

## The check

Run this 60-second verification gate before uploading any channel visual kit or sending a `/run` pick card:

1. **Pixel & Safe-Zone Simulation Check (`python3` + `read_file` Eye-Audit):**
   - Generate and inspect (`read_file`) composite QC sheets overlaying the exact platform crop masks:
     - Linktree (`1600 x 900` full Mobile + `y = 180..720` Desktop `5:2` band + bottom-left avatar circle).
     - YouTube (`2560 x 1440` with `x = 507..2053, y = 508..931` green box) & Facebook (`1640 x 624` with `x < 420, y > 320` bottom-left avatar circle).
     - LINE OpenChat (`1080 x 1920` iPhone `9:16` chat simulation with `y = 0..410` top bar/ad/pin + `r = 540px` circle cropped at `(540, 915)` rendered at actual `64 x 64 px` next to `MoonieX VIP` scale).
     - OpenChat Avatars (`640 x 640` cropped to `r = 320px` and downsampled to `48 x 48 px` & `40 x 40 px` side-by-side: Gold Silent Owner vs Accent Co-Admin).
2. **Copy & Compliance Lint:**
   ```bash
   bash scripts/check-post-text.sh <bio_and_descriptions.txt>
   ```
   Confirm `rc = 0`, mandatory `เพื่อการศึกษา ไม่ชักชวนการลงทุน` present, and **0** raw broker affiliate URLs, partner codes, or `%` figures anywhere on graphics or public text.

## Good vs bad

- **Bad (2026-12-18 Failures Caught & Fixed):**
  - *LINE OpenChat Cover:* Uploading a `1280 x 720` horizontal card with border and long Thai subtitle (`ห้องสาธารณะ · เช็กหลักฐานจ่ายรีเบตจริง...`) — clipped left/right into `BLACK LIQUIDIT` on iPhone, clashed behind chat bubbles, and rendered tiny/off-center in the `64 x 64` OpenChat list circle; or locking a `329 px`-wide logo (`30%` of `1080 px`) that looked half the size of `MoonieX VIP`.
  - *Founder/Character Cover:* Generating a `MYPASAKON` cover from `viral_measured_8frames.jpg` without eye-checking true CEO DSLR plates first, or placing character heads above `y = 170` where Desktop `5:2` Linktree crops off the top of the head/beanie.
- **Good (MoonieX HQ Verified Standard — `BLACK LIQUIDITY` & `MYPASAKON` 2026-12-18):**
  - *LINE OpenChat Cover (`03_bl_openchat_cover_1080x1920_v3.jpg`):* `1080 x 1920` matte `#08090D` canvas, zero card frame, zero Thai prose, `610 x 658 px` stacked Crimson Crescent Emblem + `BLACK / LIQUIDITY` centered at `(539.5, 915.5)` — dead-center and full-scale in the `64 x 64` list circle while floating cleanly below the pin bar on iPhone chat.
  - *Dual-Admin OpenChat Safety:* Sovereign Gold `• BL OWNER •` / `• OFFICIAL OWNER •` avatar pushed directly to CEO's LINE (`สมพงษ์` + `Keep Memo`) for his zero-post Crown Owner account, paired with Crimson `• INSIDER ADMIN •` (`BL Insider (แอดมิน)`) as active Co-Admin.
  - *Character Covers:* `MYPASAKON` Cover A2 (`3000K` Warm Studio true-face Golf Pasakon arms-folded blazer) and `BLACK LIQUIDITY` `Dupe` Nano Banana Pro 3 covers passing both `16:9` Mobile and `5:2` Desktop crop checks.

## Field notes

- 2026-12-18 [MISSING] initial multi-channel visual brand kit standard — codified `Dupe` (`BLACK LIQUIDITY` AI Character Influencer), Golf Pasakon true-face reference gate, 7-surface safe-zone matrix (Linktree `16:9`/`5:2`, YouTube `1546x423`, Facebook bottom-left avatar exclusion, LINE OA `1080x878`, LINE OpenChat `1080x1920` `(540, 915)` dual-crop equation & `600-640px` scale, Silent Gold Crown Owner vs Active Co-Admin avatars, and `3:4` clip cover grid safe-zone + `03:00 น.` `HEADER_DATE` rule), plus `TradeToTheMoon` (`TTTM`) launch readiness · evidence: `Q-20261218-1010-352b`, `PASAKON/MoonieX-WebApp` PR `#111` & `#112`, CEO iPhone OpenChat audit 2026-12-18 18:33–18:52 TH, session `project_head-e785343f` (`356efc81`) · status: promoted
- 2026-12-18 [WRONG] §1 — Nano Banana Pro 3 rendered stray wavy hair locks below `Dupe`'s `RICH` beanie behind the ears on `Style B`/`C`; CEO ruled on `Q-20261218-1219-178f` (`"ชอบทั้งหมด นะ แบ่งลง ช่องละ สไตล์ได้นะ อีกอย่าง Charactor dupe ผมสั้นนะ เวลาใส่หมวกไหมพรมจะไม่มีผมยาวออกมาให้เห็นเลย ... โดยเฉพาะ B ติดแค่เส้นผม"`) that `Dupe` has short cropped hair 100% hidden inside the beanie and approved assigning distinct styles per platform (Linktree = Style B Vault Chair, YouTube = Style A Trading Floor, Facebook = Style C Editorial Noir) · evidence: `Q-20261218-1219-178f` → §1 · status: promoted
