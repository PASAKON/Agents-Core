---
name: CXO_Knowledge_GDrive_FolderMap
kind: knowledge
owner: COS
description: KNOWLEDGE — The CEO's Google Drive folder tree and the ID table every Drive action resolves against (IDs are the truth, names are labels). Trigger on /CXO_Knowledge_GDrive_FolderMap, "folder id", "หา folder", "Drive อยู่ตรงไหน", "folder map". Read CXO_Rules_GDrive_Filing first; it owns every rule.
created_by: agent
author: {role: cto, date: "2026-09-27"}
aka: [gdrive-filing]
audience: [cxo, worker]
---

# Google Drive — folder tree and ID table

Split out of `gdrive-filing` on 2026-09-27 (CEO-approved rename plan, Phase 2): this part changes every week, the
rules almost never. The rules, including rule 6 (tree and table change together, in the same turn), live in
`CXO_Rules_GDrive_Filing`; read it before any Drive action. Resolve by ID, and re-list a folder from Drive when
a row says INCOMPLETE.

## Folder tree (down to the deepest level worth tracking by name)

Checked/updated 2026-08-04. Names below are for humans to scan — **the table
further down (with Drive IDs) is what you actually resolve against.**

```
Google Drive (root) — pass.gob1@gmail.com
├── winbox-bootstrap.ps1          TWO LOOSE FILES AT THE ROOT ON PURPOSE (CEO 2026-09-24:
├── winbox-reinstall-README-th.md "เอา Script เก็บไว้ใน Google Drive … เอาไว้ที่ Root ได้เลย"): the
│                                 first thing the freshly reset winbox downloads (OpenSSH + keys +
│                                 Tailscale bootstrap, and the Thai reinstall sheet). ids
│                                 1ddHBrrk1ptF_imJLAaKS0xAEVORzFa-O / 1MCO2BV-goQgEHsVQXpTjgTvtfkBgLBkY.
│                                 Source of truth: Agents-Core windows/winbox-reinstall/. Copies also
│                                 sit in BACKUP/Winbox Reinstall 2026-09-24/. Remove from the root
│                                 only when the CEO says the reinstall is over.
├── (--help/)                     an empty rclone-typo folder seen 2026-09-24 09:47 UTC; the CEO said
│                                 "ลบได้เลย" the same day → re-verified empty, `rclone rmdir` (Drive trash).
│                                 DRIFT 2026-09-26: the bridge's `list root` still shows `--help` at the
│                                 root. Recorded only; not re-deleted (rule 2 wants a fresh confirm).
├── SomPong Share/                NEW 2026-09-26 — path and definition from the CEO: "root/SomPong Share/
│                                 {SomPong เอาไฟล์มาใส่ไว้ที่นี่ได้ก่อนแชร์}", created on his "อนุมัติทั้ง 2".
│                                 The ONE folder SomPong (the EA) shares files out of Drive from: it puts a
│                                 file here, then posts an anyone-with-the-link view link in LINE. Only the
│                                 CEO may ask for a share (CEO 2026-09-26). The EA reaches it through a
│                                 broker locked to this id and holds no Drive token itself.
│                                 id 1Qn7B0e6Pa7y8gS5bjUfs-f5ewMIERUsR.
├── MoonieX-Advisor-Bridge/       NEW 2026-12-30 (#135, owner_only, NOT inside SomPong Share/) — 2-way
│   ├── to_cos/                   External Advisor (จจ / Jorjor on gemini.google.com) -> COS inbox
│   ├── to_advisor/               COS facts/outbox -> External Advisor (native Google Docs)
│   ├── org_knowledge/            Shared org knowledge (holds MOONIE_ORG_BRIEF.md Google Doc)
│   └── archive/                  Processed to_cos/ items moved here after local ingest
│                                 ids root 1q3xQPdHTf2gcGq6Cy95I5D9QcHqEl_89 · to_cos 1BfuTQnx8LrQvSK7GW4HK5-gmB0vK6Chu ·
│                                 to_advisor 1DT8834o8gdSOeoEfooTyZhoVt5IXv3WZ · org_knowledge 1QQPUqdOyqBLyK6wQEkfdoyzrcPfTQnOj ·
│                                 archive 1r4v-iTk6PFOW_akdSeHFeYFZzyVpqTZh.
├── Archive/                      DEFINED BY THE CEO 2026-09-24: "สำรองเหมือนกัน แต่เป็นสำรองแบบยกเลิกไปแล้ว
│   ├── Agents-output/            … ใช้แต่ BACKUP อย่างเดียวก็พอ" — an earlier, ABANDONED backup scheme.
│   └── Backups/                  Nothing new is filed here; `BACKUP/` is the only backup root. Contents
│                                 untouched until the CEO says what to do with them (not asked yet). ids
│                                 Archive 1uQo4YCdxVlYLFjD-6LQIBcNAVMoyXdC_ · Agents-output
│                                 1uILo8ZPrsEwi2wonrsgdZsg0ugYj4siG · Backups 1KD8ZQ-fXg7pjklTgOetidJFhSpLjGZGz.
├── UNKNOWN/                      fallback, nothing fits / no folder yet
│   ├── claudeflow-media-archive/ org auto-backup (moved in 2026-08-04)
│   ├── Media (สื่อ)/              turned out non-empty, moved in 2026-08-04
│   └── _Review (ไม่มีชื่อ)/       turned out non-empty, moved in 2026-08-04
├── PROJECT/                      non-video per-project stuff (docs/images/billing)
│   ├── MOONIEX/                  merged from old root MoonieX — 19 pre-existing
│   │   │                         category folders below, NONE individually
│   │   │                         defined yet (names only, ask CEO for each).
│   │   │                         Depth-audited 2026-08-05 against the L1/L2/L3
│   │   │                         cap: 2 real violations found + flattened
│   │   │                         (EA File/MoonX Farm, Employee File/Employee
│   │   │                         Image — see their rows below); User Files/
│   │   │                         LINE stays exempt (auto-gen, not real
│   │   │                         taxonomy). Everything else already ≤3 levels:
│   │   ├── Rate Cards & Profile/
│   │   ├── Content Scripts/
│   │   ├── Tools & Sheets/
│   │   ├── Company & Legal/
│   │   ├── Project Backup/       → WarpClip/, LungNote/, MoonieX/ (1 more level)
│   │   ├── Broker Info & Data/
│   │   ├── Proposals/
│   │   ├── Mooniex Finance/      → Contracts/, Invoices/, Marketing/,
│   │   │                           Quotations/, Company Docs/, Payslips/,
│   │   │                           Receipts/, Payment Slips/, Billing &
│   │   │                           Expenses/, Financial Reports/ (NEW 2026-12-31)
│   │   ├── Mooniex Operations/   → Operations Reports/, Audit & SLA Logs/
│   │   │                           (NEW 2026-12-31, COS lane, owner only)
│   │   ├── Logos/
│   │   ├── Images/               → 📰 Economic calendar/, 📈 Pivot Points/,
│   │   │                           📊 iDeaTrade/
│   │   ├── User Files/           → LINE/ ⚠ auto-generated LINE backup,
│   │   │                           50+ opaque folders, leave alone —
│   │   │                           User Images./
│   │   ├── EA File/              → Hub Semi & Full Auto/, MoonX Settings/,
│   │   │                           MoonX Farm/ (flattened 2026-08-05 — was
│   │   │                           4-5 levels via V3.2/Settings/, now all 5
│   │   │                           files sit directly in MoonX Farm/),
│   │   │                           การติดตั้ง EA MoonX Farm. (Video)/
│   │   ├── Moonez/
│   │   ├── Poster/
│   │   ├── Fastwork/             → MoonieX Company/, MoonieX Box/,
│   │   │                           MoonFlow SMC Slide/
│   │   ├── เอกสารประกอบการเรียน BASIC FOREX (2024) by mooniex/
│   │   ├── Employee File./       → Employee Image./ (flattened 2026-08-05 —
│   │   │                           was 4 levels via ID Card/, now 6 ID photos
│   │   │                           sit directly in Employee Image., each
│   │   │                           renamed "ID Card - <Full Name>.jpeg" to
│   │   │                           avoid all colliding as "line_item.jpeg")
│   │   ├── Banners/              → Economic Calendar/
│   │   ├── Policy .PDF File/     → Thai Version./, English Version./
│   │   ├── Bedrock Builds/       NEW 2026-10-13 (CEO picked "สร้าง Bedrock Builds" — session
│   │                             cto-f39cb080): MoonieX Minecraft Bedrock add-on builds (.mcaddon)
│   │                             handed to testers, one file per V (lumina_skies_V2.5.mcaddon …),
│   │                             flat, each shared anyone-with-the-link view. No sub-folders.
│   │   ├── LINE Sticker/         NEW 2026-10-30 (CEO Q-20261030-0525-ac9c via CMO, PH#254a2152):
│   │   │                         MoonieX LINE sticker sets. V1 (สำเนา)/ = flat copy of the shared
│   │   │                         Moon/ V1 (66 files, original untouched); V2/ V3/ V4/ = new sets.
│   │   └── CUSTOMERS/            APPROVED 2026-12-02 (PM-20261227-039; not created yet):
│   │                             private to CEO Drive, zero sharing links. Written ONLY by
│   │                             care_send / ingest (`tools/care_drive_file.py`). Per customer:
│   │                             `<display name> · <LINE id last 6>/{Media,Payments}/`.
│   │                             Never list real customer names or IDs in this public repo.
│   ├── LUNGNOTE/
│   ├── BRAND PROMPT/
│   ├── WARPCLIP/
│   ├── LINKREED/
│   ├── CHATUDO/                  created 2026-09-28 (CEO approved)
│   │   └── Sales & Outreach/     Chatudo sales + shop outreach (tracker Sheet)
│   └── DUNGEONRUNNER/            NEW 2026-11-14 (CEO Q-20261114-1515-a947, PH#d384bcb5)
│       └── Mockups/              every round of DungeonRunner UI/art mockups, flat (r1–r5…)
├── ALL DRAFT/                    video projects, per channel · invited editors only (CEO Q-20261231-1028-77e9)
│   ├── ASSETS/                   shared across every channel · limited access: invited editors only (CEO Q-20261231-1004-5c0d)
│   │   ├── ALL Assets/           cross-project general assets (image or
│   │   │   │                     video), named for subject — not tied to
│   │   │   │                     one channel or broker (`1GGow7ah2IGPymXC1Tz31Aqifdsi8NGNm`)
│   │   │   └── iOS App Icons/    NEW 2026-12-17 (CEO Q-20261217-1500-3f68, id `1K-_F6j-2MobWCBYL9F8aBWiLu7thUmPD`):
│   │   │                         trademark-safe official 512px iOS App Store icons shared across every channel,
│   │   │                         named `(<AppName>-iOS-512)_(DD-MM-YYYY).jpg` + `IOS_ICONS_MANIFEST.json`,
│   │   │                         checked every 30 days via `tools/ios_app_icons.py check` (local mirror `Assets/MoonieX/IOSAppIcons/`)
│   │   ├── AI Assets/            AI-generated B-roll, VIDEO ONLY —
│   │   │                     id 14uc0nxq0ZmaS0GZuCq7hZOl1ROeUYRbV (added 2026-09-18).
│   │   │                     2026-09-18: +65 Seedance 2.0 B-roll into BL (9:16), each
│   │   │                     named (purpose) (date) (Seedance 2.0); catalogue + drive ids in
│   │   │                     Agents/prototypes/bl-broll-catalog/ — workers grep that, not this tree
│   │   │   ├── BLACK LIQUIDITY (9:16)/   ← naming order CONFIRMED as
│   │   │   └── BLACK LIQUIDITY (16:9)/     "CHANNEL (ratio)", not "ratio
│   │   │                                   CHANNEL" (reverted 2026-08-04).
│   │   │                                   Every clip: (scene) (date)
│   │   │                                   (model) — 21 BLACK LIQUIDITY
│   │   │                                   clips renamed 2026-08-04; +10 Champa Veo 3.1
│   │   │                                   gap-fill clips added 2026-12-18 (174 items total).
│   │   │   MYPASAKON (9:16)/, MYPASAKON (16:9)/ — same pattern, currently
│   │   │   empty, created 2026-08-04 ready for future footage
│   │   ├── Audio/                NEW 2026-09-18 (CEO). Audio shared across channels —
│   │   │   │                     CEO: "Audio อาจจะมี /SFX หรืออื่นๆ ได้อีก เป็น
│   │   │   │                     Sound Effect ที่ใช้รวมกัน". 2026-11-18: holds 10 BL_BGM_01..10 .m4a + BL_BGM_MANIFEST.json
│   │   │   ├── Voice Library/    TTS sample voice library for auditioning and selecting narrators before actual recording
│   │   │   └── SFX/              Defined as stated by the CEO, not created yet —
│   │   │                         create when a real first file exists (Rule 3)
│   │   ├── Dot Raw Staging/      NEW 2026-12-31 (CEO Q-20261231-0602-8264): raw footage collected by Dot (D003),
│   │   │                         kept here until it is picked; holds MYPASAKON/, BLACK LIQUIDITY/, SHARED/, manifests/
│   │   ├── XM Assets/            → sub-folder per real-world EVENT (e.g.
│   │   │                         "XM GALA DINER 2024"), holding every
│   │   │                         photo/video shot during that event —
│   │   │                         ALREADY matched this pattern, no fix needed
│   │   └── Exness Assets/        same event-folder pattern — ALREADY matched,
│   │                             no fix needed
│   ├── BLACK LIQUIDITY/          ~20 numbered clip folders — each one has
│   │   ├── 00_PRODUCT_LIBRARY/   NEW 2026-11-16 (CEO Q-20261116-0603-73a1): reusable TikTok Shop product library
│   │   │   └── PROD-01_ผ้าปิดตา3D-ตัดแสง100%/  → REFF/ (1-3 real product photos) + FOOTAGE/ (2-4 Veo 3.1 / Flow Omni 1.2 clips)
│   │   ├── <clip title>/         AI Drafts (or Final Draft) / Audio / Rawcut /
│   │   │   │                     Thumbnail / Convert to .mp3 inside
│   │   │   └── real/             NEW 2026-10-14 (CEO, Q-20261014-0226-6ec3): raw
│   │   │                         Tickmill stills for the real-footage step;
│   │   │                         first one in BL EP61 (12m_nlbLZ2zp…)
│   │   ├── BLACK LIQUIDITY [62] | BL Basket EP1 — เทรดตี 2 พอร์ตแตกเพราะแสงจอ/  NEW 2026-11-09 (CEO Q-20261108-1948-6be1): Finals/ (EP1..EP10 V6.3 Final + BGM cuts), Audio/ (VO + 10 BL_BGM_01..10 .wav/.m4a + BGM_MANIFEST.json)
│   │   ├── BLACK LIQUIDITY [63] | BL Basket EP2 — ไม่ตั้ง SL ล้างพอร์ตซ้ำๆ/     NEW 2026-11-09 (CEO Q-20261108-1948-6be1): Finals/, Audio/
│   │   ├── BLACK LIQUIDITY [64] | BL Basket EP3 — เทรดจอเดียวสลับหน้าต่าง/       NEW 2026-11-09 (CEO Q-20261108-1948-6be1): Finals/, Audio/
│   │   ├── BLACK LIQUIDITY [75] | BL ผ่าแก๊งโบรกเถื่อน 17,000 ล้าน DSI บุกค้น 24 จุด (17 Dec 2026)/ NEW 2026-12-18 (CEO Q-20261217-1807-91ac): Finals/, Audio/, Edit Kit/, AI Drafts/
│   │   ├── BLACK LIQUIDITY [76] | BL ตรุษจีนทองต้องขึ้น? ระวังขาใหญ่ทุบพอร์ตแตก! (18 Dec 2026)/ NEW 2026-12-18 (CEO Q-20261217-2131-160d): Finals/, Audio/, Edit Kit/ (20/20 MD5s)
│   │   ├── BLACK LIQUIDITY [77] | BL ปากบอกส่งตลาดจริง แอบตั้งโต๊ะผีแทงสวนกิน 2,600 ล้าน! (18 Dec 2026)/ NEW 2026-12-18 (CEO Q-20261218-0706-eac2): Finals/, Audio/, Edit Kit/ (20/20 MD5s)
│   │   ├── BLACK LIQUIDITY [78] | BL เสกกราฟเขียวหลอกโอน สั่งล้างพอร์ตในคลิกเดียว! โรงงานโบรกผี 5 ประเทศ (19 Dec 2026)/ NEW 2026-12-18 (CEO Q-20261218-0706-eac2 + V2 4-chunk TTS Q-20261218-0954-f8b9): Finals/, Audio/, Edit Kit/ (30/30 MD5s, V1 kept)
│   │   ├── BLACK LIQUIDITY [81] | BL คำนวณ lot size ก่อนพอร์ตแตก (23 Dec 2026)/ NEW 2026-12-23 (CEO Q-20261223-0921-1856): Finals/, Audio/, Edit Kit/
│   │   ├── BLACK LIQUIDITY [83]/  NEW 2026-12-26 (CMO verified)
│   │   ├── BLACK LIQUIDITY [Tutorial 01] | สอนโอนเงินคืนสเปรด XM MyWallet เข้า MT5 (17 Dec 2026)/ NEW 2026-12-18 (CEO Q-20261217-1807-91ac): Finals/, Audio/, Edit Kit/, AI Drafts/
│   │   ├── BLACK LIQUIDITY [Tutorial 02] | สอนย้ายพาร์ทเนอร์ Exness รับรีเบตเข้า MT5 อัตโนมัติ (18 Dec 2026)/ NEW 2026-12-18 (CEO Q-20261217-1807-91ac): Finals/, Audio/, Edit Kit/, AI Drafts/
│   │   └── BLACK LIQUIDITY [Tutorial 03] | สอนเปิดบัญชีเทรดเพิ่ม XM ใส่รหัสพันธมิตรรับรีเบท (18 Dec 2026)/ NEW 2026-12-18 (CEO Q-20261217-1807-91ac): Finals/, Audio/, Edit Kit/, AI Drafts/
│   ├── MYPASAKON/                50-90+ clip folders — same production-stage
│   │   ├── <clip title>/         pattern (AI Drafts / Audio / Finals) inside.
│   │   │                         14 folders here had "myPasakon" casing
│   │   │                         fixed to "MYPASAKON" 2026-08-04.
│   │   ├── MYPASAKON | EP1 — ผมติด Claude Code มาก/  NEW 2026-11-09 (CEO Q-20261108-1958-03e6): Finals/, Audio/, AI Drafts/, _MANIFEST.json
│   │   ├── BITUNIX [1] | ทำไมคนเทรดกำไรหลักแสน ถึงตกม้าตายตอนกดถอนเงิน?/     NEW 2026-11-23 (CEO Q-20261122-1840-ddae): Script (Doc), Audio/, AI Drafts/, Finals/, _MANIFEST.json
│   │   ├── BITUNIX [2] | เมื่อหุ้นสหรัฐร่วงหนัก ทำไมทองคำถึงโดนทุบตาม?/       NEW 2026-11-23 (CEO Q-20261122-1840-ddae): Script (Doc), Audio/, AI Drafts/, Finals/, _MANIFEST.json
│   │   ├── BITUNIX [3] | 2 ความพลาดบนมือถือ ที่ทำนักเทรดทองขายหมูและเสียจุดเข้าสวยๆ/  NEW 2026-11-23 (CEO Q-20261122-1840-ddae): Script (Doc), Audio/, AI Drafts/, Finals/, _MANIFEST.json
│   │   ├── BITUNIX [4] | ทำไมเทรดได้กำไรแต่ไม่เคยเห็นเงินจริง? กฎเหล็กเปลี่ยนแต้มในจอสู่ชีวิตจริง/  NEW 2026-11-23 (CEO Q-20261122-1840-ddae): Script (Doc), Audio/, AI Drafts/, Finals/, _MANIFEST.json
│   │   ├── Satoshi | เงินที่ไม่มีใครแตะได้/  NEW 2026-12-02 (CEO Q-20261201-1829-be62): Script (Doc), Audio/, AI Drafts/, Finals/, _MANIFEST.json
│   │   ├── Buffett | 3 บทเรียนจากบัฟเฟตต์/   NEW 2026-12-02 (CEO Q-20261202-0712-6628): Script (Doc), Audio/, AI Drafts/, Finals/, _MANIFEST.json
│   │   ├── MYPASAKON | 3 เทคนิครอดตายสำหรับมือใหม่ Forex/  NEW 2026-12-19 (CEO Q-20261218-2139-5083): Script (Doc), Audio/, AI Drafts/, Edit Kit/, Finals/, _MANIFEST.json
│   │   ├── MYPASAKON | สอนมือใหม่อ่านกราฟและตั้ง Stop Loss บน MT5/  NEW 2026-12-19 (CEO Q-20261218-2139-5083): Script (Doc), Audio/, AI Drafts/, Edit Kit/, Finals/, _MANIFEST.json
│   │   ├── MYPASAKON | 3 กับดักมือใหม่เทรดทอง XAUUSD/  NEW 2026-12-19 (CEO Q-20261218-2139-5083): Script (Doc), Audio/, AI Drafts/, Edit Kit/, Finals/, _MANIFEST.json
│   │   ├── MPK MT5-TrustCheck/  NEW 2026-12-26 (CMO verified)
│   │   ├── BITUNIX [6] … BITUNIX [9] | Bitunix Card series/  NEW 2026-12-21 (CEO chat order "สร้าง Folder และ เขียน Script", CMO e785343f): Script (Doc), Audio/, AI Drafts/, Edit Kit/, Finals/, _MANIFEST.json
│   │   └── FXTM [1] | แกะกล่องของขวัญ FXTM + กระแส IPO Anthropic/  NEW 2026-12-21 (CEO via COO 164a50c1): same 5-entry layout
│   ├── YT: MYPASAKON/             YouTube cut of MYPASAKON — same per-clip
│   │                              / production-stage pattern as BLACK LIQUIDITY
│   ├── LUNGNOTE/                  video side of LungNote — same pattern; has
│   │   └── DAY0/, BRAND/          DAY0 already shows the Audio/Finals structure
│   ├── TRADE TO THE MOON/         same pattern, several TTTM-titled clips
│   ├── YT: คลิปจีน/               NEW 2026-10-23 (CEO "OK ตามนั้นได้เลย", session cto-c34459eb). Chinese AI clips
│   │   │                          for YouTube (@JadeTally), NOT 18+, rendered on Colab/Flow. Name is a placeholder
│   │   │                          until the CEO names the channel (rename keeps the id). Rules: CXO_Rules_GDrive_Filing §YT: คลิปจีน.
│   │   ├── 00 พักงาน (Colab)/     staging: every take lands here first as `<YYYY-MM-DD>_<take>/` (NN.mp4 + timings.json),
│   │   │                          md5 by id (scripts/gdrive-bridge/colab_stage.py); emptied only by MOVING clips out
│   │   ├── EP<nn> <ชื่อเรื่อง>/   one per story, the CMO creates it without asking (CEO 2026-10-23): All Scene/,
│   │   │                          Final Draft/, logs.txt
│   │   ├── EP01 ลูกคิดประเมินฟ้า/  Series 1 EP01 (created 2026-10-25): All Scene/, Final Draft/ (v1–v5 + 5-lang audio + V3 covers), logs.txt
│   │   ├── EP02 ไข่ที่ไม่มีราคา/    Series 1 EP02: All Scene/, Final Draft/ (full + 5-lang audio + V3 covers), logs.txt
│   │   ├── EP03 สัญญาหนึ่งพันศิลา/   Series 1 EP03: All Scene/, Final Draft/ (28m master + 5-lang audio + V3 covers), logs.txt
│   │   ├── EP04 เมฆดำหน้าโรงจำนำ/   Series 1 EP04: All Scene/, Final Draft/ (36m master + 5-lang audio + V3 covers), logs.txt
│   │   ├── EP05 ประมูลลับใต้ดิน/     Series 1 EP05 (created 2026-12-06): All Scene/ (120 vsegs + 24 stills), Final Draft/ (30m + 5-lang + V3 covers), logs.txt
│   │   ├── EP06 ศึกตัดสินหอประมูลร้อยปี/  Series 1 EP06 Finale (created 2026-12-06): All Scene/ (72 clips + 120 vsegs + 51 stills), Final Draft/, logs.txt
│   │   ├── EP01-06 ลูกคิดประเมินฟ้า (เต็มเรื่อง)/  Series 1 Full Movie 3h22m (created 2026-12-06): All Scene/, Final Draft/ (3h22m + 5-lang + V3 covers), logs.txt
│   │   ├── EP01 มหาศึกคืนบัลลังก์สุริยัน/  Series 2 EP01 (`F_JwTxYMXZA`): All Scene/ (388 clips), Element/ (58 plates), Soundtrack/ (6-lang 1.0x), Final Draft/ (V6 Global 1080p24 + 6-lang + V3 kit), logs.txt
│   │   └── EP02 หุบเขายักษ์ศิลาตาเดียว/  Series 2 EP02 (created 2026-12-06, Q-20261206-1511-bc7e): All Scene/, Final Draft/, Soundtrack/, logs.txt
│   ├── YT: TRADER UNCUT/          NEW 2026-08-05. New YouTube+TikTok channel
│   │   ├── EP1 | .../             (Jadoodoo/KOSPI crash) → Final Draft/,
│   │   │                          Audio/, Rawcut/, Thumbnail/, Script (doc)
│   │   ├── EP2 | .../             (Leopold Aschenbrenner) same 4 sub-folders
│   │   │                          + Script (doc)
│   │   └── EP3 | .../             (Nick Pinto/TRUMP memecoin) same 4
│   │                              sub-folders + Script (doc)
│   └── YT: ILAG/                  NEW 2026-08-12. AI-generated short-film
│       │                          channel on YouTube (ILAG Studio). Does NOT
│       │                          use the per-clip production-stage layout the
│       │                          other channels use — see the "YT: ILAG"
│       │                          section below; this branch has its own rules.
│       │                          PROJECT NAMING (CEO 2026-09-24): `<film title> (<competition> <year>)`,
│       │                          so the three projects read alike. DND and Sorry, Sir were renamed
│       │                          that day (ids unchanged, a RENAME line in each logs.txt).
│       │                          (`The Valder Collection No.7/`, an unmapped old project with 3 hf_ mp4s from
│       │                          19-20 Aug, TRASHED 2026-09-24 on the CEO's word: "โปรเจคเก่า ลบออกได้เลย")
│       └── Do Not Disturb (Higgsfield Global Film Festival 2026)/   one PROJECT = one film/episode
│           ├── logs.txt           MANDATORY, one per project. See below.
│           ├── All Scene/         AI-generated footage, one folder per scene
│           │   ├── S1/ … S16/     renamed from "1".."6" on 2026-08-12;
│           │   │                  S7–S16 created the same day (16 scenes)
│           │   └── (S1-A, S1-B…)  sub-shots / repair takes, siblings of S1
│           ├── Element/           reference plates fed to the generator
│           │   ├── Character/     one plate per character
│           │   ├── Location/      one plate per location
│           │   └── Prop/          one plate per prop
│           ├── Soundtrack/        music + SFX + voice for this film
│           ├── Meta (Higgsfield)/ NEW 2026-09-12 — 21:9 ONLY (this film is
│           │                      1470×630). Server-side copy from Sorry, Sir
│           └── StoryBoard (Doc)   synopsis + link to the director's notebook
│       └── Sorry, Sir (The Valder Collection) (Higgsfield Global Film Festival 2026)/   the second ILAG film, in
│           │                      production Sept 2026, festival deadline 9 Sep
│           ├── logs.txt           append-only, same 9-field contract
│           ├── All Scene/         → Fix-1/ every take up to 2026-09-08 morning, named
│           │                      for its scene · Fix-2/ NEW 2026-09-08 (CEO) — the
│           │                      SECOND EDIT. In the CEO's words: "ฉากที่สร้างในวันนี้
│           │                      จนถึงจบโปรเจคใส่ Fix-2 … เป็นการ Edit ครั้งที่ 2" — every
│           │                      clip generated from 2026-09-08 to the end of the
│           │                      project files HERE. Fix-1 takes nothing new. Seeded
│           │                      by moving the five 2026-09-08 clips out of Fix-1.
│           ├── Element/           the @Element plates
│           ├── Plates (raw source)/  raw hf_ generations behind those plates
│           ├── Previz/            NEW 2026-09-08 on the CEO's instruction — grey
│           │                      previz clips, each named for the SCENE that used
│           │                      it (S2C-Previz.MP4). If the scene is unknown the
│           │                      CEO's named fallback is Previz/Unknow/ — not
│           │                      created yet, nothing has needed it
│           ├── Soundtrack/        music stems, 9 unique files
│           ├── Poster/            NEW 2026-09-12 (CEO approved in chat). Key art for
│           │                      the film and the YouTube thumbnail
│           ├── Meta (Higgsfield)/ NEW 2026-09-12 (CEO: "ใส่ Upload Drive ไว้เลย
│           │                      ตั้ง folder ไว้ด้วย"). Festival-mandated Higgsfield
│           │                      branding: watermark PNG + packshot ProRes.
│           │                      16:9 ONLY — this film is 1280×720. The 21:9 pair
│           │                      lives under Do Not Disturb, which is 1470×630
│           └── Final Draft/       the editor's cut comes back here
│       └── THE SHADOW BELOW (Topview Wan3 Challenge 2026)/   NEW 2026-09-24 (CEO: "Create New
│           │                      Project Folder ... ไว้ข้างๆ Do not disturb + Sorry sir ... สร้างเลียนแบบ").
│           │                      The alien-ocean trailer for the TopView Wan3 Challenge. RENAMED
│           │                      2026-09-27 from "รอตั้งชื่อ (…)" when the CEO chose the title (id kept,
│           │                      RENAME line in logs.txt). Layout = Sorry, Sir's.
│           ├── logs.txt           append-only, 9-field contract
│           ├── All Scene/         Wan3 clips, S<n> per storyboard shot
│           ├── Element/           → Character/ (char_*, villagers, creature), Location/ (loc_*,
│           │                      colour script, crt_* stills), Prop/ — the ChatGPT reference images
│           ├── Previz/            NEW 2026-09-25, same as Sorry, Sir's: the MiniMax H3 360p previz takes,
│           │                      named M<n>-H3-take<N>.mp4 (prompts: Agents-Core docs/prompts/ilag-topview/)
│           ├── Soundtrack/
│           ├── Poster/            NEW 2026-09-27 (CEO: "Create Project ... โครงสร้างให้เหมือน Sorry Sir"),
│           │                      as Sorry, Sir's Poster/: the 16:9 covers A-D (TSB-Cover-*-v2), form + A/B test
│           ├── Meta (TopView)/    NEW 2026-09-27, as Sorry, Sir's Meta (Higgsfield)/: the challenge watermark
│           ├── Final Draft/       the CEO uploads his CapCut export here (27-9-2026); end credits roll too
│           └── StoryBoard (Doc)   snapshot of Agents-Core docs/promo/topview-trailer/ (the living copy)
│       └── The Old Telling EP1 Orpheus/   NEW 2026-10-11 (CEO approved in chat: "สร้างโฟลเดอร์ Drive: ALL DRAFT/YT:
│           │                      ILAG/The Old Telling EP1 Orpheus/ พร้อม All Scene/ACT1 ถึง ACT6/, Soundtrack/, Final
│           │                      Draft/, logs.txt"). Dark-mythology series «The Old Telling by ILAG Studio», episode 1
│           │                      (Orpheus). Rules = YT: ILAG branch; footage is split per ACT (not S<n>), same as FB drama.
│           ├── logs.txt           append-only, 9-field contract
│           ├── All Scene/         → ACT1/ … ACT6/ : every take, superseded ones as `_v1`, `_v2` (current = no suffix)
│           ├── Soundtrack/        Thai voice files (flat, TH_ prefix); no sub-folder asked for yet
│           └── Final Draft/       the CMO's full Thai cuts for CEO review
├── FB: เอาชีวิตรอดกับข้าวหอม/   NEW 2026-10-30 (CEO Q-20261029-1654-b65e "สร้างตาม path นี้", PH project_head-b2ff34d1). FB Page + IG
│   ├── Channel Kit/             + YouTube of the KhaoHom survival cartoon series: avatar, covers, banner, captions
│   ├── EP01 น้ำมาแล้ว/            one folder per episode, EP<nn> <title>
│   │   └── Final Draft/         the CEO-approved cut
│   ├── EP02 ลุยน้ำ/
│   │   └── Final Draft/         final, cover, TEXT.md (2026-10-30)
│   └── EP03 ควันพิษในบ้าน/
│       └── Final Draft/         final, cover, TEXT.md (2026-10-31)
├── FB: ละครสั้นคุณธรรม/          NEW 2026-09-18 (CEO approved in chat, "ตามนั้น
│   │                          Approve"). Facebook page «ละครสั้นคุณธรรม by ILAG
│   │                          Studio» (id 61594116376333). Thai moral short
│   │                          dramas, ONE COMPLETE STORY PER EPISODE (ฟ้ามีตา
│   │                          format) — not a serial. Same brand as YT: ILAG,
│   │                          different platform and different show, so it is a
│   │                          sibling channel, not a folder inside it.
│   │                          ⚠ RUNS ON THE YT: ILAG BRANCH RULES — read that
│   │                          section: mandatory per-project logs.txt, S<n>
│   │                          scene naming, append-only, nothing ever deleted,
│   │                          and plate names belong to the director not to us.
│   └── เรื่องจุดจบของเจ้าหนี้นอกระบบ/   ONE STORY = ONE FOLDER, named `เรื่อง<ชื่อเรื่อง>` —
│       │                      always the word เรื่อง first (CEO 2026-09-19, e.g.
│       │                      the CEO named this one 2026-09-19). Was `EP1 บัญชี`,
│       │                      then `เรื่องบัญชี`, same day; the id never changed.
│       │                      Repo files keep the working name `banchi`.
│       ├── logs.txt           append-only, 9-field contract (YT: ILAG rules)
│       ├── All Scene/         split by ACT, one sub-folder per act: `ACT1/`,
│       │   └── ACT1/          `ACT2/` … — every take of that act, good, failed
│       │                      and test alike, named `shot-NN.mp4`. ACT1 approved
│       │                      2026-09-19; the next acts follow the same pattern
│       │                      without asking again.
│       ├── Element/           → Character/, Location/, Prop/
│       ├── Soundtrack/
│       ├── Final Draft/       the assembled cuts (`<เรื่อง>-ตอนที่N-cutK-<date>.mp4`)
│       └── StoryBoard (Doc)
│   └── เรื่องตาชั่งของเสี่ย/         NEW 2026-09-25 (CEO "Ok go"). The second story, repo name
│       │                      `taachang`. Same layout as the first story.
│       ├── logs.txt           append-only, 9-field contract; seeded with the 64 files below
│       ├── All Scene/ACT1/    every take: shot-NN.mp4 (take 1), shot-NN-take2.mp4 (QC re-shoot),
│       │                      shot-NN-test360p.mp4 (the 360p emotion test)
│       ├── All Scene/ACT2/    NEW 2026-09-26 (act pattern, pre-approved). S24–53 takes, shot-32/37/51
│       │                      -take2.mp4 (QC re-shoots, in the cut), ACT2-review-540p.mp4 (34 files)
│       ├── All Scene/ACT3/    NEW 2026-09-26 (act pattern). S54–75 takes, shot-70-take2, shot-71-take2
│       │                      (+ -fixed: caption erased), shot-75-muted, ACT3-review-540p.mp4 (27 files)
│       ├── Element/           → Character/ (18 state plates, `<who>__<state>.png`), Location/ (6),
│       │                      Prop/ (11). The CEO-approved ChatGPT plates only (the rejected needle
│       │                      scale and the teak house stay in Work/)
│       ├── Soundtrack/
│       └── Final Draft/
│   └── เรื่องน้ำไม่เลือกบ้าน/        NEW 2026-09-27 (CEO "สร้างได้เลย"). The third story, repo name `ep3`.
│       │                      Created at clean-up time, after the film was posted; see rule 3.
│       ├── logs.txt           append-only, 9-field contract; seeded with 126 lines
│       ├── All Scene/ACT1-3/  S1–S80 takes `shot-NN.mp4` (the S76–S80 inserts filed in the act
│       │                      they are cut into) + `shot-07-take1-silent.mp4` (failed take)
│       ├── Element/           → Character/ (17), Location/ (5), Prop/ (4)
│       ├── Soundtrack/        empty: the cut has no narrator or music
│       └── Final Draft/       `น้ำไม่เลือกบ้าน-FINAL-1080p.mp4` (the posted Reel), `-cover-FINAL.png`
│                              (the published cover) and the cover options. Stories 2 and 3 both keep
│                              their covers in Final Draft/; the pattern has no cover folder.
│   └── เรื่องขายฝากนาแม่/          NEW 2026-09-27 (CEO "อณุมัติสร้าง folder"). The fourth story, repo name
│       │                      `ep4` (the Isan land-mortgage film). Asked for when the shoot finished,
│       │                      per rule 3; same layout as stories 1-3.
│       ├── logs.txt           append-only, 9-field contract
│       ├── All Scene/ACT1-3/  every take: `shot-NN.mp4` = the take in the cut, `shot-NN-takeK.mp4` =
│       │                      superseded takes (refusal and QC re-fires), plus `ACT<n>-review-v1.mp4`
│       │                      (the act cut sent to the CEO, -c copy 1080p), the acting and voice tests
│       ├── Element/           → Character/, Location/, Prop/ (the ChatGPT plates)
│       ├── Soundtrack/
│       └── Final Draft/
│   ├── เรื่องขายชื่อ/              NEW 2026-10-01 (CEO "อนุมัติสร้างโฟลเดอร์ Drive ALL DRAFT/FB: ละครสั้นคุณธรรม/
│   │   │                      เรื่องขายชื่อ/EP1/ โครงเดียวกับเรื่อง 4"). The fifth story, repo name `ep5`, the
│   │   │                      first SERIAL (3 EPs planned, CEO allowed hooks into the next EP). One
│   │   │                      project = one EP, so each EP folder carries the full story-4 layout.
│   │   └── EP1/
│   │       ├── logs.txt       append-only, 9-field contract
│   │       ├── All Scene/ACT1-3/
│   │       ├── Element/       → Character/, Location/, Prop/
│   │       ├── Soundtrack/
│   │       └── Final Draft/
│   ├── เรื่องตลาดนี้มีกรรม/         NEW 2026-10-26 (CEO Q-20261026-1017-d56e "สร้างทั้งสอง: ชุดกราฟิกช่อง/ และ
│   │   │                      เรื่องตลาดนี้มีกรรม/EP1/ (โครงเดียวกับขายชื่อ)"). Season 1 of the Chinese-series format
│   │   │                      (10-20 min EPs, same soi and cast as ขายชื่อ). One project = one EP, same layout.
│   │   └── EP1/                 logs.txt · All Scene/ (ACT<n>) · Element/ → Character/, Location/, Prop/ ·
│   │                            Soundtrack/ · Final Draft/. EP2+ need the CEO's yes when each starts (rule 3).
│   └── ชุดกราฟิกช่อง/             NEW 2026-10-26 (same card). The channel graphics kit masters, FLAT: contact
│                                sheets, numbered tiles, transparent overlays, demos; v1 kept beside v2 (rule 11).
├── FB: บ้านนี้มีมีมี่/           NEW 2026-09-30 (CEO: "อนุญาตสร้าง folder", and he chose the page name «บ้านนี้มีมีมี่»
│   │                          the same day). Sits in ALL DRAFT beside `FB: ละครสั้นคุณธรรม`. Facebook page of the
│   │                          3D-cartoon series about the CEO's real family and real dog Mimi — a DIFFERENT page and show
│   │                          from the moral dramas, and NOT on the YT: ILAG branch rules. Sub-folders and logs.txt below
│   │                          are the CMO's proposal, shown to the CEO in chat before creating [CEO to confirm].
│   ├── logs.txt               append-only, 9-field contract (same as YT: ILAG), every upload has a line
│   ├── Character Sheets/      the approved cast sheets — every version kept (v1 … v4), the contact sheets,
│   │                          and `sheet-mother-2d-v3.png` (dropped design, kept as history)
│   ├── Page Art/              profile-picture and cover options; the chosen ones stay here too
│   ├── Real Photos/           NEW 2026-10-14 (CEO, Run card Q-20261013-2105-cc66: "สร้างโฟลเดอร์ แล้วอัปโหลดรูปต้นฉบับทั้ง 6 ใบ").
│   │                          Definition in his words: every photo he sends is kept here *"เวลาหามาอ้างอิงจะได้หาเจอ"*. FLAT, files named
│   │                          `IMG_<what>_<date>.jpg`. A real photo here is NEVER posted on Facebook without asking him first (HARD).
│   └── EP1/ … EP5/            NEW 2026-10-02 (CEO "สร้างโฟลเดอร์ Drive ALL DRAFT/FB: บ้านนี้มีมีมี่/EP<N>/"). One folder per
│                              episode, FLAT: `shot-NN.mp4` (every take in the cut, superseded ones as `-takeK`), the cut,
│                              the cards and the cover options. Sub-folders only if the CEO asks.
├── BACKUP/                       NEW 2026-08-04. Important data that doesn't
│   │                             fit any other folder / can't be categorized,
│   │                             or redundant copies the CEO wants kept in
│   │                             2-3 places — temporary or permanent, either
│   │                             is fine.
│   ├── MoonieX HQ/               NEW 2026-09-24 (CEO: "ใส่ไว้ใน BACKUP/MoonieX HQ/{สิ่งที่จะเก็บ}
│   │   │                         ได้เลย เพิ่มนิยามให้ด้วย"). The org's Machine Contract store
│   │   │                         (ADR 0031, IRON §58): everything a machine keeps that is not
│   │   │                         in git, one sub-folder per KIND of thing, each defined here so
│   │   │                         an agent cleaning up or searching knows where it lives. Every
│   │   │                         item = tar (or .jsonl.gz) + manifest, md5 verified before the
│   │   │                         local copy goes. CREATED 2026-09-24 17:47 by rclone on winbox
│   │   │                         (right after the CEO's re-consent); parent id
│   │   │                         1NqyT7TjUHVBuOCo0bw3dRy8niXLcLawK, children in the ID table.
│   │   │                         Registry rows point here: Agents-Core config/machine-contract.yaml.
│   │   │                         Contabo reaches it through scripts/rclone_via_winbox.sh (token stays
│   │   │                         on winbox, rule 6); the Mac through the same relay or its bridge.
│   │   ├── skill-reference-images/<skill>/   NEW 2026-12-23 (CEO Q-20261222-2118-53c8): reference
│   │   │                         images and icons a skill reads that stay out of git; same relative
│   │   │                         path as under .claude/skills/, md5 verified. Copy only.
│   │   ├── Video-Transcripts/<YYYY-MM>/   NEW 2026-12-28 (CEO Q-20261227-2358-32e6): YouTube/TikTok
│   │   │                         clips the org transcribed: video, transcript (.md/.json) and clip
│   │   │                         metadata. md5 read back by id before the local video is deleted.
│   │   ├── Runner-State/<machine>/<runner>/   Codex sessions and AGY conversations/brain older
│   │   │                         than 7 days, archived daily (DiskSteward plan, CEO 2026-10-28).
│   │   │                         One tar + manifest (member path, size, md5); verify both on Drive
│   │   │                         before local deletion. Secrets excluded; AGY log is discarded locally.
│   │   ├── Archive/contabo/       DiskSteward P2: mooniex-vps/20260613T193125Z and mac-delta,
│   │   │                         excluding secrets and traefik_data; dated tar + manifest.
│   │   ├── Projects/contabo/LinePoster/   Weekly upload-only backup of the nongit LinePoster
│   │   │                         project; dated tar + manifest, excluding secrets/login state.
│   │   ├── Claude-Transcripts/<machine>/<project-slug>/   every Claude Code session .jsonl,
│   │   │                         all machines, archived after 7 days on the box, KEPT FOREVER
│   │   │                         (CEO 2026-09-24). `contabo/` id 1d7mVpwFy4bY56u2t30f9nUfmhbqa11Xt
│   │   │                         (29 day-tars, 370 MB, 2026-09-24); `mac/` id 1FqUUq9CdwL7AvMnPzlui3kgUtKTMU4ZP
│   │   │                         = the old `BACKUP/Claude-Transcripts` folder moved in whole (Mac's
│   │   │                         `prune_transcripts.py` layout `<slug>/<uuid>.tar.gz`, 112 files).
│   │   │                         Packing: one `<YYYY-MM-DD>.tar.gz` per slug per
│   │   │                         day (sessions inside as `<uuid>.jsonl` + their sub-agent dirs) +
│   │   │                         `<YYYY-MM-DD>.manifest.json` listing every uuid — Contabo alone has
│   │   │                         ~5,900 session files, most a few KB, so per-file objects would be
│   │   │                         thousands of Drive calls. Restore one session by uuid:
│   │   │                         `tools/drive_leg.py restore-transcript <uuid>` (reads the manifests)
│   │   ├── Claude-Uploads/<machine>/<date>.tar   files people attached in chat (~/.claude/uploads)
│   │   ├── Work-Archive/         Agents-Work-<task-id>-<date>.tar + manifest from
│   │   │                         `workdir.py close --archive` — NEW tars go here; the ones at the
│   │   │                         BACKUP root (2026-09-23) move here server-side once
│   │   ├── Assets-Archive/<area>/   NEW 2026-10-12 (CEO picked "สร้างเลย" for the path
│   │   │                         BACKUP/MoonieX HQ/Assets-Archive/Bedrock-sky/, session cto-f39cb080).
│   │   │                         Media pulled off the Mac's HQ `Assets/` to free disk: test captures,
│   │   │                         game clips, review renders. One `<name>.tar` + `<name>.manifest.json`
│   │   │                         per batch, md5 read back by id before the local copy goes.
│   │   │                         Restore: download, untar into `Assets/` at the manifest's base.
│   │   │                         `Bedrock-sky/` = MoonieX/Bedrock/sky (Lumina Skies sky pack work).
│   │   ├── Docker-Volumes/<machine>/<volume>/<date>.tar|.sql.gz   sole-copy Docker data:
│   │   │                         contabo n8n_data (n8n workflows+creds), org-pgdata (pg_dump), weekly
│   │   ├── Machine-Blueprints/<machine>/<date>/   copy of each capture (installed software,
│   │   │                         scheduled jobs, unit files, settings, public keys; NO secrets);
│   │   │                         the primary copy is git Agents-Core state/<machine>-blueprint-<date>/
│   │   │                         Secrets are never on Drive: another machine's HQ Archive/ at 0600.
│   │   ├── State-DB/<machine>/tasks-<date>.sqlite.gz   NEW 2026-09-24 (CEO "อนุมัติ"). Each box's org
│   │   │                         task ledger (`Agents/Core/state/tasks.db`, SQLite, gitignored — the
│   │   │                         Postgres hub is still empty), taken with sqlite's online backup API
│   │   │                         (never cp of a live DB), gzip + manifest, weekly by
│   │   │                         `tools/drive_leg.py state-db`. id 15xudjmiHK6MfSCxM48cqwjPOKOWgoNzO.
│   │   └── SomPong-LINE/<YYYY-MM>/   NEW 2026-09-26 (CEO "อนุมัติทั้ง 2", session cto-aa2e4242).
│   │                             SomPong's LINE memory past its 30 days on the box: the chat text
│   │                             (`log-<YYYY-MM>.jsonl.gz`) and the files from the CEO's 1:1 chat with
│   │                             SomPong, one month per folder + manifest. Family-group photos/files do
│   │                             NOT come here — they already go to `My Picture & Videos.` at once (F2).
│   │                             Uploaded only by the host-side archive job, never by the EA itself.
│   │                             id 162JgquLAznKpw_UPL4fHKry4VjU5hQPd.
│   ├── (Claude-Transcripts/)     MOVED 2026-09-24 on the CEO's "Yes go": the pre-existing Mac archive
│   │                             folder (112 `<uuid>.tar.gz`, 1.27 GiB, 40 Mac project-slug folders) is now
│   │                             `MoonieX HQ/Claude-Transcripts/mac/` — one server-side DirMove, same id
│   │                             1FqUUq9CdwL7AvMnPzlui3kgUtKTMU4ZP, every file id unchanged.
│   ├── FaceBook Backup/          Meta "Download Your Information" auto-export
│       ├── meta-2025-Jun.../     bundles — rarely actually used. Moved here
│       ├── ... (10 total)        from root 2026-08-04. New meta-* exports
│       └── meta-2026-Jun-18.../  land at Drive ROOT (Meta gives no destination
│                                 control) — move each one in here manually.
│   ├── CookieRun Backup/         NEW 2026-09-06 (CEO-approved). Raw copies of the
│       │                     Cookie Run bot's data from the Windows box (winbox),
│       │                     uploaded by rclone as one tar per take + a sha256
│       │                     manifest — never loose frames. Steward brief:
│       │                     cookierun-bot/docs/DATA-STEWARD.md; gate row in
│       │                     playbooks/drive-archive-gate.md.
│       ├── play_rec/         <take>.tar + <take>.manifest.json (CEO's recorded takes)
│       ├── bot_sessions/     NEW 2026-09-08 (CEO-approved). The bot's own play: per
│       │                     session one tar of the rounds NOT in the top 20% by coins
│       │                     + manifest; rounds.jsonl/hits never leave the box
│       ├── jumpsweeps/       NEW 2026-09-08 (CEO-approved). Jump-physics sweeps: per
│       │                     sweep one tar of the bursts without a human label + manifest
│       ├── hits/             NEW 2026-09-24 (CEO "อนุมัติ"). Hit frames (`modelplay/session-*/run-*/hit_NN/`)
│       │                     beyond the 500 MB/day that stays on the box: one `hits-<YYYY-MM-DD>.tar`
│       │                     per day + manifest, streamed by the bot's archive runner (queue item 5,
│       │                     opened by the gate file `archive/hits_archive_enabled`, written 2026-09-24),
│       │                     deleted locally only after md5 verify. id 1e-TGFYiEecMKIu34dOhJeZMw1PREd2__
│       └── from_pod-mac-only-2026-09-13.tar (+ .manifest.json)   NEW 2026-09-13
│                             (CEO-approved). The 27 trained models that existed ONLY on
│                             the Mac, backed up when cookierun-bot was split into
│                             code-on-GitHub / data-on-winbox. Filed at this folder's
│                             root — a models/ sub-folder is PROPOSED, not approved
│   ├── iPhone14Pro_Backup/       seen 2026-09-10 (created 2026-08-05) — UNDEFINED,
│   │                             ask the CEO what it is for (Rule 7); do not file into it
│   ├── Agents-worktrees-2026-09-10.tar (+ .manifest.json)   NEW 2026-09-10, CEO-approved
│   │                             in chat ("สำรองถ้าไม่มั่นใจ ใน Skill google drive filling").
│   │                             Restore packages of the 38 Agents task worktrees removed
│   │                             in the Mac disk reclaim: per worktree a git bundle of the
│   │                             unmerged commits + dirty patch + untracked files + TASK.md.
│   │                             Filed at the BACKUP root on purpose — a `BACKUP/Agents
│   │                             Backup/` sub-folder is PROPOSED, not yet approved; move it
│   │                             there (server-side) once the CEO OKs the name. Gate row in
│   │                             org:playbooks/drive-archive-gate.md.
│   ├── Agents-Work-<task-id>-<YYYY-MM-DD>.tar (+ .manifest.json)   NEW 2026-09-23, CEO-approved in
│   │                             chat ("ส่งไฟล์ขึ้น Drive ครั้งแรก (workdir.py close --archive) … จัดการได้เลย").
│   │                             A closed task's unfiled Work/ files (IRON §55): `tools/workdir.py close
│   │                             <task> --archive`, chunked REST upload, md5 checked by id before the local
│   │                             delete. First: task-95439aa8 (HQ step 4b rollback manifests), id
│   │                             1uPnam5aoLWqZEgQH7kFOpBMmCkhU_STr, 51,200 B, md5 731889bf…. Gate row in
│   │                             org:playbooks/drive-archive-gate.md.
│   ├── Winbox Reinstall 2026-09-24/   NEW 2026-09-24, CEO-approved in chat ("อณุมัติ"). Everything NOT Cookie Run
│   │                             that winbox held before its Windows reinstall: code not on GitHub (bundles +
│   │                             patches), Downloads leftovers (Sorry Sir frame sequences, personal clips),
│   │                             C:\mooniex data folders, Desktop/Pictures. One tar per group + .manifest.json,
│   │                             md5 read back from Drive before any local delete. Id 12LWNL3LwEYcfqQWtvnV_KZeKegDt5Ic8.
│   │                             Filled 2026-09-24 (8 tars, 15.9 GB): downloads-sorrysir-frames, downloads-other,
│   │                             mooniex-data (these 3 deleted from the box), userfiles, mooniex-live, code-agents,
│   │                             code-agents-core, code-misc (backup only). Ids + what each holds: table row below.
│   ├── Mac-Reinstall-2026-09-24-{claude-home,MoonieXHQ-code,MoonieXHQ-data}.tar (+ .manifest.json)   NEW
│   │                             2026-09-24, CEO in chat ("สำรองให้เลย" — Claude sessions + MoonieXHQ before the Mac
│   │                             wipe). At the BACKUP root, same precedent as Agents-worktrees-*/Contabo-*; 5.55 GB,
│   │                             md5 read back by id, code tar restore-tested. Secrets are NOT here (Contabo, see row).
│   │                             The broken `…MoonieXHQ-code.PARTIAL-DO-NOT-USE-truncated-859MB.tar` was trashed on CEO OK.
│   │                             + `Mac-Reinstall-2026-09-24-Photos-p00-library…p19.tar` (20 tars, 52.76 GB): the Mac Photos
│   │                             library (iPhone camera roll 2021-01…2026-07-09; iCloud Photos was OFF on this Mac).
│   │                             + `…-final-delta-0837.tar` (changes 06:47→08:37) and `…-home-media.tar` (Movies/Music/Desktop/…, 1.18 GB).
│   ├── Mac-Reinstall-2026-09-25-iCloudLeftovers-p01…p08.tar (+ .manifest.json) + `…-p09-f786.mov`   NEW 2026-09-25,
│   │                             CEO in chat ("สำรองด้วย ระหว่างสำรองลบ ข้อมูลที่ยืนยันได้ว่าสำรองแล้ว"). The Mac's orphaned
│   │                             iCloud Drive store (CloudDocs/session/i) minus what was already on Drive by md5. Table row below.
│   ├── Contabo-mooniex-agents-pre-20260807.tar (+ .manifest.json)   NEW 2026-09-23, CEO-approved
│   │                             in chat ("ถ้าไม่ชัวร์ สำรองก่อน"). Two 2026-08-07 self-backups of
│   │                             Contabo's /opt/mooniex-agents (pre git swap/sync), deleted from the
│   │                             box after the md5 check by id. Gate row in org:playbooks/drive-archive-gate.md.
│   ├── ILAG-trailer-plates-2026-09-24.tar (+ .manifest.json)   NEW 2026-09-24, CEO in chat
│   │                             ("สำรองงานคุณลง Drive ก่อนนะ ฉันจะ Reinstall window ใหม่"). The 8 ChatGPT
│   │                             reference plates of the TopView trailer, whose only home was winbox. Parked
│   │                             here because the trailer has no YT: ILAG project folder yet; move them into
│   │                             its Element/ once the CEO approves that folder. DONE 2026-09-24: the 8 PNGs were
│   │                             COPIED (md5 checked by id) into `YT: ILAG/รอตั้งชื่อ (Topview Wan3 Challenge 2026)/
│   │                             Element/`; the tar stays here as the backup (nothing deleted).
│   └── PARKED-<repo>-ignored.tar.gz (+ .manifest.json)   NEW 2026-09-10, same approval.
│                                 Gitignored data of the two PARKED repos (moonx backtest
│                                 data/out_*, video-engine renders); the code itself lives
│                                 on GitHub PASAKON/PARKED-* (archived) — local clones deleted.
├── Desktop Cloud/                cross-device sync — AI never auto-files here
└── My Picture & Videos./         personal, filed by month
```


## Folder map (living — update this table as the CEO defines more)

| Folder | Drive ID | Definition |
|---|---|---|
| `BACKUP/MoonieX HQ/Runner-State/<machine>/<runner>/` | Under family `1NqyT7TjUHVBuOCo0bw3dRy8niXLcLawK`; child ID not yet recorded (no upload in P1) | DiskSteward plan approved 2026-10-28: daily archive of Codex sessions and AGY conversations/brain older than 7 days. One tar + member path/size/md5 manifest, both verified before unchanged local sources are deleted. `tools/drive_leg.py runner-state`; Contabo uses winbox relay. Secrets excluded; old AGY logs deleted locally without upload. |
| `BACKUP/MoonieX HQ/Archive/contabo/` | Under family `1NqyT7TjUHVBuOCo0bw3dRy8niXLcLawK`; child ID pending CEO P2 card (no upload by worker) | DiskSteward approved plan, P2: one-time backup of mooniex-vps/20260613T193125Z and mac-delta. Excludes secret-named files, login state and traefik_data. Dated tar plus per-file md5 manifest; both Drive object IDs reverified before guarded local reclamation. |
| `BACKUP/MoonieX HQ/Projects/contabo/LinePoster/` | Under family `1NqyT7TjUHVBuOCo0bw3dRy8niXLcLawK`; child ID pending CEO P2 card (no upload by worker) | DiskSteward approved plan: weekly backup of /opt/MoonieXHQ/Projects/MoonieX/LinePoster, which has no git repository. Dated tar plus per-file md5 manifest, excluding secrets/login state, verified by Drive IDs. Upload only; live project is never deleted. |
| `UNKNOWN` (root) | `1PIha6ByPigaVZQG89qZI9uCGW_Lw6ePA` | Fallback — file here when nothing else fits, or no folder exists yet. Max 1 sub-folder level (existing folders moved in wholesale are exempt — see Rule 5). Same-batch files from CEO can be filed without asking (Rule-1 exception) — see "UNKNOWN — filing protocol" above for the required `(name) (D-M-YYYY) (SID:xxxx)` tag. Contains (moved 2026-08-04): `claudeflow-media-archive`, `Media (สื่อ)`, `_Review (ไม่มีชื่อ)`. |
| `PROJECT` (root) | `1HVLTPS09R4WvhYyOPW_0HHrfWxWGF-hQ` | Important-but-not-video stuff per project: images, ideas, text/svg, government docs, company data, billing. **No video ever.** Max depth 4 (see Rule 8): project-name folder → category folder → optional bundle folder. One sub-folder per project, name = PROJECT NAME IN CAPS. |
| `PROJECT/MOONIEX` | `1NjXdmQM2Fx0Payd-rqL5hW7B1DDQJSXY` | Merged 2026-08-04 from the old root-level `MoonieX` folder (renamed in place, so its ~19 pre-existing sub-folders like Company & Legal, Broker Info & Data, Mooniex Finance, Proposals, etc. came along and are NOT yet individually re-defined). |
| `PROJECT/MOONIEX/Bedrock Builds` | `1Jqme99Pu-Jp5FgqiupeKllWZhwRJFlu1` | NEW 2026-10-13, created by Drive REST from the Mac (session cto-f39cb080) after the CEO picked "สร้าง Bedrock Builds (Recommended)", offered as: MoonieX Minecraft add-on files (.mcaddon) sent to testers, one file per version (V2.5, V2.6 …), no sub-folders. Each file is shared anyone-with-the-link view. First file: `lumina_skies_V2.5.mcaddon` (id `1U_4l… (full id: Drive, not in this public repo)`, md5 `d0ac0401…` read back by id), for the tester Champ. |
| `PROJECT/MOONIEX/LINE Sticker` | `1Th7vh9S9BxdUo0JxUi5sz8DaXxKbnlOq` | NEW 2026-10-30, CEO Q-20261030-0525-ac9c (relayed by CMO e785343f), created by Drive REST from Contabo on card RUN-20261030-0536-b99c (PH project_head-254a2152). MoonieX LINE sticker sets, one sub-folder per version. |
| `PROJECT/MOONIEX/LINE Sticker/V1 (สำเนา)` | `1ytiJUzUJsnUXDgMCprspdkKdw7luqwIc` | Copy of V1 from the shared-with-me `Moon/` folder (left untouched), flattened to stay within the L3 cap: 32 stickers 370x320, 32 large 2296x2000, Main.png, Tab.png; 66/66 md5 read back by id. |
| `PROJECT/MOONIEX/LINE Sticker/V2` | `1JZiF40NZjX1zqBimIESBKJG1qpnDvXcG` | V2 set (40), CEO-picked, flat. |
| `PROJECT/MOONIEX/LINE Sticker/V3` | `1_CqaW38LpnY6ln-z4UE0KLLQepns4je9` | V3 set, flat. |
| `PROJECT/MOONIEX/LINE Sticker/V4` | `1rzkgB5qT9Xl2DOxOsrSOIbaqZgqEuxwE` | V4 set, flat. |
| `PROJECT/MOONIEX/Mooniex Finance` | `1zYrN-qNvlZRU5lXQr-Z4JKY47sj7xfah` | Finance root, owner only. Holds the six older folders plus the four below (CEO Q-20261231-1229-4fbc, order O-20261231-1928-35e6, created 2026-12-31 by Drive REST from Contabo, cto-c93d9ff5). No level below these. |
| `PROJECT/MOONIEX/Mooniex Finance/Receipts (ใบเสร็จรับเงิน)` | `1zLPkH0rBXu7X5GI38yG4nA-3XP2RPYzO` | Receipts issued to sponsors, each paired with one quotation, made only after the payment proof is in: `REC<YYYYMM><NNNN>_QT<…>_<Client>.pdf`. Owner only, never a sharing link. |
| `PROJECT/MOONIEX/Mooniex Finance/Payment Slips (หลักฐานโอน)` | `1irw7MZGFINUD_C6PbmWkHJa7l8_w1J5z` | Proof of money received: transfer slips, Binance TH, 50 ทวิ: `SLIP_<YYYY-MM-DD>_QT<…>_<Client>.jpg`. Owner only, never a sharing link. |
| `PROJECT/MOONIEX/Mooniex Finance/Billing & Expenses (บิลรายจ่าย)` | `1ZylJaKS-Xmskm8QbH0R08Halx3XActGH` | Every expense bill, from Gmail or sent in by the CEO: `<YYYY-MM>_<Vendor>_<amount>.pdf`. Owner only, never a sharing link. |
| `PROJECT/MOONIEX/Mooniex Finance/Financial Reports (รายงานการเงิน)` | `156Iv885P4jcfpquKkoiH7WHgO18hw2h_` | The five report PDFs (daily, weekly, monthly, quarterly, annual), date and type first in the name: `2027-01-01_DAILY_MoonieX_Finance.pdf`. Owner only, never a sharing link. |
| `PROJECT/MOONIEX/Mooniex Operations` | `12UzJwWCkunJUOFMhO6FMqKR-fqKGURM7` | COS lane root, owner only. NEW 2026-12-31, CEO Q-20261231-1321-2c0a, created by Drive REST from Contabo (cto-c93d9ff5). |
| `PROJECT/MOONIEX/Mooniex Operations/Operations Reports (รายงานปฏิบัติการและดูแลลูกค้า)` | `1rgD2lh8pK9Wkjhh560JcoqZ8WPbMKY34` | The five COS report PDFs (daily, weekly, monthly, quarterly, annual). Owner only, never a sharing link. |
| `PROJECT/MOONIEX/Mooniex Operations/Audit & SLA Logs (บันทึกตรวจสอบแชทและ SLA)` | `1jWlZwppZVq0UfNILgOKuZTxdoFv2lB3X` | Chat audit and reply-time (SLA) records of the COS lane. Owner only, never a sharing link. |
| `PROJECT/MOONIEX/CUSTOMERS` | *(pending first real run)* | APPROVED 2026-12-02 (PM-20261227-039): MoonieX Care customer folders `<display name> · <LINE id last 6>/` with `Media/` and `Payments/`. Private to CEO Drive, no sharing links; written only by `care_send` / `ingest` (`tools/care_drive_file.py`, `--dry-run` default, md5 read back by id, never deletes). Fill real Drive ID on the first live run. |
| `PROJECT/LUNGNOTE` | `113iaRrHorZ7Z8be2bAGbw59tIPbdoWjB` | Empty, awaiting first files. |
| `PROJECT/BRAND PROMPT` | `1A306O59m-X20MrqCsT_bZocAJ73RNAWT` | Empty, awaiting first files. |
| `PROJECT/WARPCLIP` | `1K4d6daPrWr_IGiqMYM8KIEE4X8lOMueF` | Empty, awaiting first files. |
| `PROJECT/LINKREED` | `1bHC9Zmtg3M_M8I-cwV8Dvmlxl17FVPjh` | Empty, awaiting first files. |
| `PROJECT/CHATUDO` | `1Vwqr-D2tXd2Y0k2IT0Wm4v6SmA5Bv9lA` | Created 2026-09-28 by CTO session cto-4bb20df8. The CEO picked the path `PROJECT/CHATUDO/Sales & Outreach` from the options offered in chat. Chatudo.com's non-video material. |
| `PROJECT/CHATUDO/Sales & Outreach` | `1iRfg8ZQjJnNTPUSR_jBblBEZVAdLCrRL` | Created 2026-09-28 with the same approval. The option the CEO picked read "เก็บงานขายและทักร้านของ Chatudo". Holds the Google Sheet `Chatudo ตารางทักร้าน` (`1kqCYwXOJ2rdnOwAtitICTtoZ3WW01aBuz1cMP6Ta7e0`, plan O1): ~450 shops, day-3/day-7 follow-ups and the Monday 10:00 funnel, built by `scripts/chatudo_outreach_sheet.py` and checked by `scripts/chatudo_outreach_drive.py verify`. |
| `PROJECT/DUNGEONRUNNER` | `1iWXvUYCrTX2I7tWXifTZGxZaUCXYvGaS` | NEW 2026-11-14, CEO Q-20261114-1515-a947 ("สร้างตามนี้", card raised by CTO Main for PH project_head-d384bcb5), created by rclone on winbox. DungeonRunner (2D mobile dungeon game, repo PASAKON/MoonieX-Game) non-video material. |
| `PROJECT/DUNGEONRUNNER/Mockups` | `1-dr_Uu68qM0m7tjSCyGOGdeA1Gixgoly` | Same approval. Every round of UI/art mockups (ChatGPT r1–r4, champa r5 + contact sheet), flat, file names as generated. First upload 20 files, 20/20 md5 read back. |
| `ALL DRAFT` (root) | `138qB8fRfv6Yo_2mBY2aObDcw1A1IRZ7q` | Video projects for every channel: AI-generated footage + b-roll. **Video lives here, never in `PROJECT`.** **Invited editors only since 2026-12-31 (CEO `Q-20261231-1028-77e9`):** a new folder here is private. A folder a client must review gets its own view-only link at delivery (`CMO_Procedure_ClientScript_Handoff` step 2); a new editor is invited by email on this folder. |
| `ALL DRAFT/ASSETS` | `1LJreOD8H3jUNzypxTnPwvq-pS7jkQNRd` | **Limited access since 2026-12-31 (CEO `Q-20261231-1004-5c0d`):** no public link; a new editor is invited by email on this folder. A tool that needs a file from here signs in, never uses a public URL. Shared assets usable across every channel. `ALL Assets` = general cross-project media, named for subject, image or video. `AI Assets` = AI-generated B-roll, VIDEO ONLY, sub-folders named `<CHANNEL> (ratio)` e.g. `BLACK LIQUIDITY (9:16)` (always both ratios per channel), files named `(scene/purpose) (D-M-YYYY) (AI model)` — see "AI Assets footage naming" above. `XM Assets` / `Exness Assets` = one sub-folder per real-world event (e.g. "XM GALA DINER 2024"), holding every photo/video shot during that event — both already matched this pattern before any fix was needed. | **Drift found 2026-09-18 (recorded per Rule 6, definitions NOT invented — ask the CEO):** six more broker folders exist here that this map never listed — `FXGT Assets` `1ZrNp0P-0oCBF549KrLtuP46hLgAnTFEC`, `FXPro Assets` `1ra1DDwzMEOi1EyvLoW6hLB0jeFjHzgFa`, `IQ Option Assets` `10x4nDVx0nkBkT92ReU_l4Ho_mRE3cJQs`, `Infinox Assets` `1xz0GZfT0VxxeD0-0Loz0i8o81q_4nd--`, `KCMTrade Assets` `1kKJkiTlKcCHyWF4Nmpzb9qYSccoWDAcP`, `OANDA Assets` `15b0xPW_e8gFMK4W-3Xvutp_Z8MRgNsgq`, plus `Cover Example.` `19lXq1c40za6V3A8E5PcHoJrdvuqvQ1_I`. They look like the same per-broker pattern as XM/Exness but nobody has said so — no definition is written here until the CEO gives one. Also note: **there is no audio folder anywhere under ASSETS**, which is why a shared TTS voice library has nowhere to live yet.
| `ALL DRAFT/ASSETS/Dot Raw Staging` | *(ids kept off this public repo: `/opt/MoonieXHQ/Work/d003-dot-staging-ids.json`)* | Created 2026-12-31 (CEO `Q-20261231-0602-8264`, 7-day trial). Raw footage collected by Dot (D003): `MYPASAKON`, `BLACK LIQUIDITY`, `SHARED`, and `manifests` (the `SILENT_DOT_*` lists). Only the owner and the editors invited on `ALL DRAFT/ASSETS` can open it. |
| `ALL DRAFT/ASSETS/ALL Assets` | `1GGow7ah2IGPymXC1Tz31Aqifdsi8NGNm` | General cross-project media shared across every channel, named for subject (includes `MT4/MT5 APP.` `1kH_g7CtodO-gFR0_pkvbsisRf-sptBDK`, `Image&Video from MoonieX Group.` `127Ob2zRZDJIE9nECzfCv9D0y-X9t6nsW`, `In-Bar (จ.เลย)` `1Fv1XIpFqfUWLFRY9vEDy9u9CmhBoxXfT`, `Porsche` `1d6_WteR_3_hKa3dXjEtnw8juKUD6jyC6`, and **`iOS App Icons`** `1K-_F6j-2MobWCBYL9F8aBWiLu7thUmPD`). |
| `ALL DRAFT/ASSETS/ALL Assets/iOS App Icons` | `1K-_F6j-2MobWCBYL9F8aBWiLu7thUmPD` | **NEW 2026-12-17 (CEO `Q-20261217-1500-3f68`, `project_head-bl-autoqueue`):** Shared shelf of trademark-safe official `512×512` iOS App Store icons (`CMO_Standard_IOSAppIcons`, `tools/ios_app_icons.py`, local HQ cache `Assets/MoonieX/IOSAppIcons/`) so agents never scrape the web repeatedly. Every icon is named `(<AppName>-iOS-512)_(<DD-MM-YYYY>).jpg` and checked every 30 days against Apple's live Lookup API (`country=th`); when a brand updates its icon, the new dated file is uploaded alongside the old one (Rule 11). Initial 15/15 objects MD5-verified by ID on 2026-12-17: `(XM-iOS-512)_(17-12-2026).jpg` `1e6n757_xc_AyKrIe-i23goshXycDbxdL` (`4c2a6abf…`), `(Exness-iOS-512)_(17-12-2026).jpg` `1njEb_XQ3MqFJ2Rf1iCAazAsMTdjW0F5U` (`d737260f…`), `(Bitunix-iOS-512)_(17-12-2026).jpg` `1fipJPfbx5IuroQxeL49fZ8JlHku_Gr-7` (`2082be0c…`), `(MT5-iOS-512)_(17-12-2026).jpg` `19Kk81Km96t6HOgUpw9ZQLcVaABFx3YMW` (`521a5dc5…`), `(MT4-iOS-512)_(17-12-2026).jpg` `1CwJmdVbpu3nluEGicXyHUiItyO0rZYeb` (`3ffe6ad3…`), `(TradingView-iOS-512)_(17-12-2026).jpg` `1qNfK4n4EpaupEnTLmytyVH4q5ZtCNCoD` (`9d9e5772…`), `(TikTok-iOS-512)_(17-12-2026).jpg` `13XMWwBZ6_9L0JDSTPYsJb_gQknwUt5s1` (`363f873a…`), `(LINE-iOS-512)_(17-12-2026).jpg` `1wc1u62gJpcZxKAzcNro232gxHD40-8yt` (`d439f371…`), `(Facebook-iOS-512)_(17-12-2026).jpg` `1U3llmC3LRaBOAQppIEzra7zvF-BZef4R` (`0a086010…`), `(Instagram-iOS-512)_(17-12-2026).jpg` `1pp9QTf-jLr6NHjmj2l0HGeKNjQo441AL` (`e0eaa62e…`), `(YouTube-iOS-512)_(17-12-2026).jpg` `1nX58eJzwCmWgAIM5Z8jKS5-GhM5zF9w-` (`f8e81724…`), `(Telegram-iOS-512)_(17-12-2026).jpg` `1lZIuJzNolj2ReyvN0UtUpgxvIzwA6bTv` (`ccc58875…`), `(ChatGPT-iOS-512)_(17-12-2026).jpg` `1p7Xrlg4Wpicb4CmKFv55XTLWMhGD6mTf` (`2080cbc8…`), `(Claude-iOS-512)_(17-12-2026).jpg` `162fzz_Oypl5p3olX9JG37ue2AgI7eDG3` (`ed02c2d5…`), and `IOS_ICONS_MANIFEST.json` `1r00xbiBpq84L-174951hGsyQomqkVxP7`. |
| `ALL DRAFT/ASSETS/AI Assets` | `14uc0nxq0ZmaS0GZuCq7hZOl1ROeUYRbV` | The parent of the four `<CHANNEL> (ratio)` folders. Id recorded 2026-09-18 — it had been missing from this table, and the CEO pointed at it by link when asked where B-roll belongs ("ในนี้มีอยู่แล้ว"). Definition is on the `ALL DRAFT/ASSETS` row above. |
| `ALL DRAFT/ASSETS/Audio` | `1QxYqKsn2AqwujTH4It9NXKAsQvXmAOXH` | Created 2026-09-18 on the CEO's instruction, who gave both the path and the definition in the same breath: **"Audio อาจจะมี /SFX หรืออื่นๆ ได้อีก เป็น Sound Effect ที่ใช้รวมกัน"** — i.e. audio shared across channels, not tied to one clip. Per-clip audio still lives in that clip's own `Audio/` under its channel folder; this one is the shared shelf. Children are named for the kind of sound they hold. **2026-11-18 (CEO Q-20261118-1120-5270):** also holds the 10 full-length (`2:28–3:03`) Google Flow Music (`Lyria 3.5`) channel BGM tracks (`BL_BGM_01..10_(<Title-EN>)_(<สถานการณ์ที่ใช้-TH>)_(<BPM>BPM)_(<MMmSSs>)_(18-11-2026)_(FlowMusic-Lyria3.5).m4a`, ids `17DrkYgvci8XeNcKVSPnXlEEVU8SQ0kVe`, `1TLleal7RfvYoDB6BNS5Ay2IyVAa9qwPv`, `1fort0eNHHwsM2Avcm3jsZMTx2cjamK67`, `1MqmpWk7zopbBSyMjCTOnWTxhSo1qHfYo`, `1IxxXgYL7HO9bJFNiguYlyLsTdguuuHKX`, `1fABmsm0LH6WpmI0iwpEHGV5WXTmpyvx6`, `1R2zAIRXzkHI53IMZJQYOIzw0CdkgV-zL`, `13RlNWxRJJu6vU6Tg6J2v5cGEb6cMeZ5G`, `1uD8bIqwGVVGX76ln4JywQkOyeDwZ0ZND`, `19jY1RGdWvB1jQn5-lnYoNmpwqL8SrVYW`) + `BL_BGM_MANIFEST.json` (`1_QDyIeuhct_WVPzgJzjf7PZ1mA8pYRdF`), all 11/11 MD5-verified by ID. |
| `ALL DRAFT/ASSETS/Audio/Voice Library` | `1WIsUFqcsHY_PQpFX3kzLI_qZOWZxcsMF` | Created 2026-09-18, CEO-named ("ALL DRAFT/ASSETS/Audio/Voice Library/ Drop file here"). TTS voice samples kept so a narrator can be chosen **by listening, without generating anything again**. First contents: 30 Gemini 3.1 Flash TTS Thai takes of one BL50 excerpt named `Gemini31-Thai-<NN>-<Voice>-<GoogleLabel>.mp3`, one 19-minute audition reel, `INDEX.md` giving each voice's timestamp in that reel, plus the losing engines kept for comparison (Chirp 3 HD, Gemini 2.5 Pro, MiniMax) and `_script-that-was-spoken.txt`. 60 files, 85.3 MB, every one md5-verified. |
| `ALL DRAFT/ASSETS/Audio/SFX` | *(not created yet)* | Defined by the CEO on 2026-09-18 in the same message as `Audio/` — shared sound effects. **Do not create it until a real file needs filing** (Rule 3). |
| `ALL DRAFT/AI Assets/BLACK LIQUIDITY (9:16)` | `1vg8j7DY_hPE-X3yyTsp6ZrM8Gf72cfVG` | 21 real Kling V3 Pro clips renamed 2026-08-04 to `(scene) (date) (Kling V3 Pro)` pattern; `CHARACTER+THEME.png` left untouched (reference asset, not footage). **2026-09-18:** +65 Seedance 2.0 clips (Higgsfield Unlimited, 3–7 Aug 2026) named `(purpose) (D-M-YYYY) (Seedance 2.0).mp4`, purpose in English kebab; ~17 % of them are general-use rather than red/black and are kept here anyway, told apart by the `fit` column in `Agents/prototypes/bl-broll-catalog/CATALOG.md` (CEO chose one folder + tags over a new GENERAL folder). One clip (#48 chat bubbles) carries baked-in Thai text and is tagged `caution`. Gate row in `playbooks/drive-archive-gate.md`. **2026-09-18 (later that day):** +5 **Wan 3.0** clips named `(purpose) (D-M-YYYY) (Wan 3.0).mp4` — the keepers from the Kling-vs-Wan bake-off; three of them carry legible baked-in ENGLISH text (a phone 'RETURN 35% / MONTH', a court 'NOTICE OF SEIZURE', a bank 'TRANSFER FAILED'), which is why Wan won that test and why each has a `caution` row in the catalogue. **2026-11-16 (CEO Q-20261116-0603-73a1):** New semantic naming standard for all newly generated B-roll clips: `{BEAT}_{SUBJECT}_{SCREEN_VIEW}_({action-en})_({คำพูดไทยที่เข้ากับภาพ})_({DD-MM-YYYY})_({Model}).mp4` (e.g. `PAIN_CHAR_OTS_(watch-chart-02am-clock)_(จ้องจอถึงตีสอง-เฝ้ากราฟดึก)_(16-11-2026)_(Veo 3.1).mp4`). First 4 Google Veo 3.1 screen-orientation-locked clips (`1lyPyXdjkzZBKfhohhvT_tMI-nm_xekzC`, `1wtGIRIeeP5bBjCw1gPbLElISQ813pIBm`, `1-Zwgz7w2Fh2xEo0e2ist7SxXq-O19kFU`, `1kMhpmnXr-LYMX12evmKlPYTBi7eiMslf`) uploaded and MD5-verified 2026-11-16. **2026-12-18 (CEO Q-20261218-0808-1f62, `project_head-bl-autoqueue`):** +10 missing core dark-broker/rebate B-roll clips generated on `Champa.io` `Google Veo 3.1` (`Lite`, `9:16` `720×1280`, `8.0s`, `70 จำปา` total), named with the 6-part semantic convention, catalogued as rows `95–104` in `Agents/Core/prototypes/bl-broll-catalog/CATALOG.md`, and `10/10` MD5-verified by ID (`174` items in folder): `1U-fLtZZRZcUzCEszELyOIeZjuhIaRhYS` (`8bc644ea…`), `1j25jcTetFTzXquI89YNpSrwG7tfXltgk` (`87120a6f…`), `1YYkgeM6Lnwf6AXmxFG6bwsj4cuViK9p-` (`75717c94…`), `1hIxsjdd1aN9zovr57grRDKvGVHXMqElQ` (`9e79198e…`), `1tnl_137KnVXqmp5WBFtOjXciQEMsYFyq` (`000f51d6…`), `1Mm1b-b-wMLH8oL3XO68kAE6Y04ZY4u_b` (`c9e4ff20…`), `10BFLZeHPStAUqCSgsFqfRSEaHxvfkwM5` (`f4eeac56…`), `1tHO-Z1p6nxFywW3e7ysQrHi6YgSDO0PU` (`0a6fab00…`), `1vK2eMCYajmBTmmSwo5qp88FjWUkYZHlS` (`62cf6c36…`), and `1fs51YH7kXOaJ4Nk8NYw3QTw9admvBISV` (`2447a293…`). |
| `ALL DRAFT/AI Assets/BLACK LIQUIDITY (16:9)` | `1Fad43yAblQvTrqAv07-16VugdStbMg0f` | Created 2026-08-04; **first used 2026-09-18** — 4 Seedance 2.0 clips (1280x720, 15 s, generated 1–2 Aug 2026) moved here out of a `Mooniex B-Roll Library` folder that had been sitting inside the `ALL DRAFT/BLACK LIQUIDITY` channel root, where b-roll does not belong. Renamed to the convention; the CEO confirmed the model by hand after the move went in as `(model TBC)` — **do not guess a model, ask** (Rule 7). The empty `Mooniex B-Roll Library/01_trading-finance` folders were trashed on the CEO's word ("ลบออกได้เลย เพราะมันคือแกะดำ") after re-verifying both were empty. |
| `ALL DRAFT/AI Assets/MYPASAKON (9:16)` | `1TYQbXsEduH-gWMtfpwrMZq2r6x0PiU51` | Empty, awaiting first footage. |
| `ALL DRAFT/AI Assets/MYPASAKON (16:9)` | `1jpsoZi11u9WVZmmR0UxBQDCRKvATolRE` | Empty, created 2026-08-04, ready for future 16:9 footage. |
| `ALL DRAFT/BLACK LIQUIDITY` | `1nH2aZ6B8wuI9KoxMSS4hAk77cGq0Z1WY` | AI-Avatar short-video channel (TikTok @black_liquidity). **Two files sit at this root on purpose and are not clip folders:** the lipsync reference videos the claudeflow pipeline feeds to Sync Labs — `main.mp4` (640x1024, the original, and the reason every episode before 2026-09-18 has a soft face) and `(BL-avatar-lipsync-reference) (18-9-2026) (OmniHuman 1.5).mp4` `1jTFDDm3f8MLVGubSo9xubIyX8AYJCR47` (1080x1920, 20 s, the one `VIDEO_REFERENCE_FILE_ID` now points at). The CEO chose this location — "ข้างๆ อันเก่า". The channel logo lives here too, on the same instruction: `(BL-logo-cropped-transparent) (18-9-2026).png` `1UcCowYlq3OyV-pj-SrAYjNUunmyraxdw` (698x256, already transparent — the one the cut template uses) and `(BL-logo-source) (18-9-2026) (CEO).png` `1-09cf5YQJy5s1-IhBzvZPHs_UVv92YIr` (1080x603 uncropped original). Inside: **one sub-folder per clip** — docs, script, footage/b-roll, MANIFEST — the editor/script-writer's workspace for that clip. |
| `ALL DRAFT/MYPASAKON` | `10L6KFHfi-rOnTqh9F1PRJDTGYh603Ajg` | Main channel, CEO's own trading content, 80K+ followers. Same per-clip sub-folder structure as above. Renamed 2026-08-04 from `MY PASAKON` to match the CEO's no-space PROJECT-naming convention; 14 sub-folders/clip-titles with "myPasakon" casing also fixed to "MYPASAKON" the same day. |
| `ALL DRAFT/MYPASAKON/MYPASAKON \| EP1 — ผมติด Claude Code มาก` | `10VlqrPUYlSqXrNjO3b9C50X5J_nUJOIz` (`Finals` `1H-UkSCG7_l9KmSoMke1N65I-Jg30hWGf`, `Audio` `15geDyOTrQJWQy5Z3Q7onCIC6omzhUsQx`, `AI Drafts` `1Ao0-R8DjQzeoA2fR_v8E0k2J-KtP6ZZA`) | Created 2026-11-09 on CEO Q-20261108-1958-03e6 ("เอาลงไปก่อน EP หน้าจะต้อง ดีกว่านี้ ส่งลิ้ง Drive มาได้เลย"). Holds the approved 105.72s 1080x1920 single-reference `@mypasakon` cut (`MYPASAKON-EP1-ClaudeCode-v5.3-1080p.mp4` `1psVM-pupAArYCKj-rbuymAMuiqvFpFAR`, md5 `72e21030f87b63a3e110dd0654e0bcce`) and cloned voice track (`mypasakon-ep1-voice-tight.mp3` `1b3vA8MtDPfoH3_b9uRe2vBHQlkR51nUT`, md5 `1174ee3b9ff415854cb8c7fe7d4613cc`), both md5-verified by ID, plus `_MANIFEST.json` (`1OgvChxslXt8M5hZbcwyfsSKSPcSRlQtF`). |
| `ALL DRAFT/MYPASAKON/BITUNIX [1]` … `BITUNIX [4]` (Bitunix CFD Client Campaign) | `[1]` `1xQZaxGKmqeFufVUt7-rCdaW1fSDLlfC4` (`Script` Doc `1SA4BtnM83unDSx6UNMnJ86605-Y5KZk_LhlHSEDbCKQ`, `Audio` `1L5M_zL4FB5qi0nU_dxebiLFqRcPfCfCm`, `AI Drafts` `1nyQ-8X8WHiv0c7PPtfbNjR_f1gEHI_DZ`, `Finals` `1wiLEmQ-FULsVqWU3IqsTtExrVYo_whsC`, `_MANIFEST.json` `1yoYtvMSyNDZCmhEpeaW2z4KvUu3GDAKv`) · `[2]` `1crEcdmZo75oC1c6tYWWZAnM9gTmURSCO` (`Script` Doc `1SBKp17ngGxV_UoJF7r2vZUbZ3zaEkdTEpA7jP-Jy45o`, `Audio` `18uynSd5T9RDNZqMxnF36OpBqJxI8iyxx`, `AI Drafts` `1s0BBgnI5wNMOVV8PfBZ3EJhIKpWZ8Kaw`, `Finals` `13_q-gwl3P1GEUGDSW328TEQtC7b5bKWu`, `_MANIFEST.json` `1pDKka8Godhi_m6nWg-EE1TJGGBHFHh-g`) · `[3]` `1o9QaAXNyq40BLgdB1Wdk4KgxU-grDwFH` (`Script` Doc `1RgKvXtcj6o6u9gMNt4c9H8e73Nx08YlAZqrWsl-T0KM`, `Audio` `1XOu2wB6YrFkMrQa3cHCzTGN2BkJ2r9CP`, `AI Drafts` `1CuLthJXo2U-cRoptejwVAxYGW3DEouRQ`, `Finals` `1lyRVZFGrsUBh38AqsH1uJjfqZMdFpMiv`, `_MANIFEST.json` `1gn2GEbshZfpcGqqvMSkgotKf0sC1Nqa7`) · `[4]` `1bFLMvkFVpzseXXIgCv5G5inzriPC1pY1` (`Script` Doc `1NgteKy6A01iPNIVoH69XzDALUXG0tR1_Pedd-d_umWE`, `Audio` `1p2Luty8IGfgZX2-b1QhozsMmZ5wmAqiB`, `AI Drafts` `1l3UgE49UIljaInEYJvBwiRMQoie_B6u8`, `Finals` `1UHwgrWVeNChNMmUipqRewHsC-zLZEbHB`, `_MANIFEST.json` `1iIzoeLIzl3g24bvdws1u-aaBVu0mqosu`) | Created 2026-11-23 on CEO Q-20261122-1840-ddae ("ผ่าน อนุมัติสร้าง 4 โฟลเดอร์ BITUNIX [1..4] ใน ALL DRAFT/MYPASAKON เลย"). Four sponsored CFD videos for Bitunix (`@mypasakon` channel), each following the canonical 5-entry layout (`IRON-RULES §27.2`: `Script` Google Doc shared anyone-with-link reader, `Audio/`, `AI Drafts/`, `Finals/`, and MD5-verified `_MANIFEST.json`). |
| `ALL DRAFT/MYPASAKON/Satoshi \| เงินที่ไม่มีใครแตะได้` & `Buffett \| 3 บทเรียนจากบัฟเฟตต์` | `Satoshi` `1HZxqHALNqb0ngC6v0J7xKpSP9I8aaQEg` (`Script` Doc `1AlPV6t8LLGPmHikPB20J7C8ve4vFRGooZAZF-TAX-mY`, `Audio` `1aVxtHtIkv9TRNfcxljdIa7rTI-gpUBU7`, `AI Drafts` `1GFl647He3Ct1mAlaiedvOjjXl5e_HnAv`, `Finals` `1FvAaSYFmVOeajE_oaJnrRxoWJojk5JbV`) · `Buffett` `1bMBvHBOpL_PGyRIkojZJrrlkTUSjnkel` (`Script` Doc `160YgJM3PG8yW7iyzEQ5-cPucy98-jIqWQxyBTyGa0Bg`, `Audio` `1ARWeNH3DCU8E0I4wZbY54X4NTdCQFCrs`, `AI Drafts` `1-XPpskPjA4nILDL4H_utcIYC4EQ6EA1v`, `Finals` `1HdxjAg7n9Iy6OL5ilgM0EVlED00bW3Ez`) | Created 2026-12-02 on CEO `Q-20261201-1829-be62` (`Satoshi`) and `Q-20261202-0712-6628` (`Buffett`). Organic non-sponsored (`@mypasakon`) finance episodes, upgraded 2026-12-19 (`Q-20261218-2126-f1e1`) to Viral BL 6-beat spoken pacing + ElevenLabs `eleven_v4_turbo` AI cloned voice narration. |
| `ALL DRAFT/MYPASAKON/MYPASAKON \| 3 เทคนิครอดตายสำหรับมือใหม่ Forex` … `3 กับดักมือใหม่เทรดทอง XAUUSD` (Beginner Forex Series) | `[1] 3 เทคนิครอดตายสำหรับมือใหม่ Forex` `1L6yRDKa5lfYJGSPe2oZdswxE0LO4KOmf` (`Script` Doc `1-LWCIg81QqoFepca-Ab7pcM8WXPB9oevUM6kkh5F7J4`, `Audio` `1qCaaAAy0l5vIFZW5DXinBbSY46_71To7`, `AI Drafts` `13mps9Kt6QBQWsinaY6FR4hjKJkwDkedV`, `Edit Kit` `18K_58jbfRNiz9dlaOrShBxY0eN9ELTZ9`, `Finals` `1NdHKKWKPYFm63t7vzWfLb8uV8LzIDuH2`, `_MANIFEST.json` `1jUzbPLdq8AY2kY-V7y2JiN1FHlsAcLyt` md5 `0ac492aa…`) · `[2] สอนมือใหม่อ่านกราฟและตั้ง Stop Loss บน MT5` `1DPh6SoZ9HVVCKH5qdITzq1vZJdY7lhZk` (`Script` Doc `1bS6VYvj2IQ1cTwo1mQeTxPyDPnsGOEMj5ycA0drpwq4`, `Audio` `1T0s6Y7fuf3jeId8AoGM8RoEYP0wcAmpf`, `AI Drafts` `1FKwwaPG_gyb57Ge2MgI2eRi902aSmF4R`, `Edit Kit` `18pM45BP1oSg-K1N47R5DLDmvFt_preIg`, `Finals` `1-xignS0e_Jgy4tU4sGd_yVvE5XetaX7t`, `_MANIFEST.json` `19Oz1pMA8UixmkgyUUDjgz5t9OXyrbSIW` md5 `e1662b99…`) · `[3] 3 กับดักมือใหม่เทรดทอง XAUUSD` `1WKNTS4LkTUqo9WIB_urJSYEAbtFbQul4` (`Script` Doc `1Syenm8KgMGxM987J5chfimX-NfvpmabhdMw7XmdDMcs`, `Audio` `1ftBwibp2_Np59DaF20akAUc96HQ8leLt`, `AI Drafts` `1hOLvRSdLKsd3C-gkVIHqGJ8yYNITwJto`, `Edit Kit` `1lqwwb_KJpc6dD9i6cgzAYkhEX0IVa5V3`, `Finals` `137PB3-PamWoEuRkEAmhXLGnPaGCkpE3M`, `_MANIFEST.json` `1tr6M52IpSfU40ZzutQtQ9EkqYPFf-fyg` md5 `617fb6a3…`) | **NEW 2026-12-19 (CEO `Q-20261218-2139-5083`, `project_head-e785343f`):** Three organic Beginner Forex episodes for `@mypasakon` on Track 2 AI Voice (`eleven_v4_turbo`), with CEO visual mandate: `"ใช้ footage จริงเยอะๆ และ motion ที่เหมือนเขาเทรดจริงๆ ใน MT5"` (`CMO_Procedure_MYPASAKON_Cut` Rule 8). All 3 `_MANIFEST.json` files MD5-verified by Drive ID. |
| `ALL DRAFT/MYPASAKON/MPK MT5-TrustCheck` | `1kzkxmLRlvW-eRQcvl6KEgWoQNOuFp4Na` | Added 2026-12-26 (CMO verified ID, synced by CtoDesk per Rule 6). |
| `ALL DRAFT/BLACK LIQUIDITY/<clip>/real` | `12m_nlbLZ2zpfacdzjRIqSJq0ZzFCoNfj` (in `BLACK LIQUIDITY [60] \| BL EP61 — Tickmill 1 ล็อต จ่ายจริงเท่าไหร่` `1gHdCEl7HBs1ztN25keagz9UXZLPTp43e`) | Defined by the CEO 2026-10-14 on question card Q-20261014-0226-6ec3: «กำหนดเป็น real/ = ภาพนิ่ง Tickmill ดิบสำหรับขั้นฟุตเทจจริง แล้วเพิ่มในแผนผัง» — raw Tickmill stills for the real-footage step of a BL clip. Created 2026-10-13 by CMO c4432bad before it had a definition (rules 3 and 7), recorded here once he ruled. EP61's holds 7 PNG stills (tm-classic, tm-classic-para, tm-formula, tm-header, tm-raw, tm-raw-example, tm-swaps) + `REAL_MANIFEST.json` + `shots.yaml` (listed 2026-10-14). |
| `ALL DRAFT/BLACK LIQUIDITY/00_PRODUCT_LIBRARY` | `1n9PuChyLcl4_Sh88jvYJLGKHwVGcu5ZK` | Created 2026-11-16 on CEO Q-20261116-0603-73a1 ("อนุมัติโครงสร้าง 00_PRODUCT_LIBRARY + รูปแบบตั้งชื่อใหม่"). Reusable TikTok Shop product asset library for BLACK LIQUIDITY. Each product has one sub-folder `PROD-<NN>_<ชื่อสินค้า>/` containing `REFF/` (1–3 real product reference photos sourced from TikTok Shop) and `FOOTAGE/` (2–4 generated BL-themed product B-roll clips named `PROD<NN>_<SUBJECT>_<SCREEN_VIEW>_(<action-en>)_(<คำพูดไทย>)_(<DD-MM-YYYY>)_(<Model>).mp4`). First product: `PROD-01_ผ้าปิดตา3D-ตัดแสง100%` `1hT4mBmBHmlm2v7GiCjp2qu3JHYvpRVaF` → `REFF` `1fGrCDweYekZT46g9k1adDOKOctgHjOfj` (3 real photos: `1lS-dyrTDo9YG6lFy1LwVt62DkXVMm2Gk`, `1rMk63j4EP7HrWX21dRbg_Wo54KtkZhST`, `11-U0wCU60eFQ6B0e31QJXeBOzqgc8fz2`) and `FOOTAGE` `1eeCROOS-Nz2NcMGHNwEbSTGmoSPigzwR` (3 Google Veo 3.1 clips: `105zyw260eAeuhxOU2ysMe0vIhdN7qOtU`, `1u003xchmAlOSrwWzoq-RpO-2IxrX9QyG`, `1VUpv42WUxJZ7ERneQD_X_vbqpmYusCVu`, all MD5-verified). |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [62]` … `[64]` (BL Basket & Pure Knowledge Series) | `[62]` `18c-YNRDl_mwcrvfCmCZIpf-Q1TkFZ17E` (`Finals` `1vRS6BwEktpxS6GYXxTS3TPloVp_EZ3Fw`, `Audio` `1kpG9wATvy0i3mGWz0pmcPCLaWv6xHWjO`) · `[63]` `1VXoFtJBQrgLSvMDDTJJoX7OD-msE2cCe` (`Finals` `1lZonyNA2zqbIjAVfVXyhCm9SaNyYGdtm`, `Audio` `1zd2r_bKMUfgobbWy9xiTEwkGNTarqxmf`) · `[64]` `1-hyVvPIj7LzZi31v1BPPsdigHd77ZEg6` (`Finals` `1JtOcHUJ_U0mVnS6CrBEJmzf03v_TWWfO`, `Audio` `1avPt0uSPp6rwJyd-bZ__SCqdFggDUCwV`) | Created 2026-11-09 on CEO Q-20261108-1948-6be1 & Q-20261109-0516-eb40; updated 2026-11-16 on CEO Q-20261116-0652-5463 & Q-20261116-0708-33ff; updated 2026-11-18 on CEO Q-20261117-1039-fa0a, Q-20261118-0857-cd08 & Q-20261118-1120-5270. `[62]/Finals` holds the CEO-approved V6/V6.1/V6.3 cuts including `BL-EP10-V6.3-Final-67s-DarkForex.mp4` (`1LW9OhjyogM-ZkA0hFT3FFEd_yEnZVK2q`, md5 `b7fe8d8d7f5edc13368178033bdf7078`), `BL-EP10-V6.3-Final-WithBGM-67s-DarkForex.mp4` (`1T8WDMoADGNGp89eMGZWsZkwZmbAhbKg3`, md5 `2da0baf33643b06e9699ec77ad0ca6e6`), and the 5-Style Icon Comparison sheet (`1sL6DMi_182L8-4FrCcZthffouQozxbnd`). `[62]/Audio` (`1kpG9wATvy0i3mGWz0pmcPCLaWv6xHWjO`) holds the 10 full-length (`2:28–3:03`) Google Flow Music (`Lyria 3.5`) BLACK LIQUIDITY BGM tracks in both 48kHz stereo `.wav` (`1aqLqR9MLOduIeaOIvbfd1vVBB8AsCMZB` .. `1hKDmepKbux5gal_ZCclwdpsIQGoMru8H`) and 192kbps `.m4a` (`1ExxuA-0BHOvxcQnf7tsUggAlZWKM6n-F` .. `1RLPLwqik4gsrQ_j2WHsCC_DysvBC3iV9`) named `BL_BGM_{01..10}_(<Title-EN>)_(<สถานการณ์ที่ใช้-TH>)_(<BPM>BPM)_(<MMmSSs>)_(18-11-2026)_(FlowMusic-Lyria3.5).{wav|m4a}` plus `BGM_MANIFEST.json` (`1kTIABrsSbYPP7ukO4UpuaoKfgCbHfjBI`), all 21/21 MD5-verified by ID. |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [75] \| BL ผ่าแก๊งโบรกเถื่อน 17,000 ล้าน DSI บุกค้น 24 จุด (17 Dec 2026)` | `1j3sBbW6gAXVfBVCTpC1G5snJkf7-AS25` (`Finals` `1QyjbRuy7z4AiGbiNdByqpN0FZkDIshes`, `Audio` `1wGfCGsD8f1bUyc-11g7KOzW2JBw4UYdG`, `Edit Kit` `1CFu0eUXtbFW_Jr1puFinDtZvDEtWW4o8`, `AI Drafts` `1zC318HeWBtj_AoZoFu2JBvg-Sysfkity`) | Created 2026-12-18 on CEO `Q-20261217-1807-91ac` (`project_head-bl-autoqueue`); TikTok Draft `v_inbox_file~v2.7719967656853604360`. Holds `EP75-Review-V4.mp4` (`1NBRGJGvjt3_-UyKjJYAfEhsF6JNynZrM`, md5 `84bd7bd91b1f29390aa8faefdd5f52ca`), `EP75-Hook-Cover.jpg` (`1LMScr7ga04xr_SXWzYLfzQXucELUPl7I`), `desc-ep75.txt` (`1e2oBI_O1Qia_nFHLroPoISBXxqEzH83_`), `SCRIPT-EP75.txt` (`1P3nFZALr0KfhnF45lSxCL7DNEZdFpc2J`), `Audio/EP75-voice-master.mp3` (`1wWgijYTiGF6lbUE-T8X_KAcHJ8A7Ss1y`), `Audio/EP75-master-mix.m4a` (`12vkDc95quhCeZGQR4QDcBI9tABqMpLaR`), and `Edit Kit/edit_kit.tar.gz` (`10oz2KfqILRMOHSsUD42God4CiCuDAfHN`, md5 `633b003bc523e1345e97b899c3359610`) + manifest (`1gTbLDTU6sAsi8Br4K0I18JaYx4budB7Q`), 8/8 MD5-verified by ID. |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [76] \| BL ตรุษจีนทองต้องขึ้น? ระวังขาใหญ่ทุบพอร์ตแตก! (18 Dec 2026)` | `1YVyY8mVc3mq9WbxltSITE2fStFkrSPEF` (`Finals` `1MMbNJh7H7c5wUfJORV1OK8W0G8ABRO4q`, `Audio` `1z9gQ9dgNBzODaFj7SRBzobKCvDRO0H0H`, `Edit Kit` `10A2x3LEXJ_ab45FlMbD2FgMLzDCZQDKd`) | Created 2026-12-18 on CEO `Q-20261217-2131-160d` (`project_head-bl-autoqueue`); approved `Q-20261217-2121-eac1`, TikTok Draft `v_inbox_file~v2.7720386277383849992`. 28-shot Real-Footage V4 cut (`131.0s`, classic BL cover, `18 DEC 26`): holds `BL-EP76-Final-V4.mp4` (`19uGJciJ285yFLreFMo2NBzqrHvdvxLf4`, md5 `80481a6607f342899348354c1c27a2ca`), `BL-EP76-Cover.jpg` (`1J7zY2UGsGjbeBG2C5xJ9F0YM7iFxZwPH`), `description-tiktok-4tags.txt` (`1s_i30Irqt8bUn5GA3iIalls9aimyTSXC`), `description-yt-fb-5tags.txt` (`1N789YUDxc5SYFetdHzMWkcDjP0_SIQyo`), `Audio/ep76_mixed_master_14lufs.m4a` (`1jD5jmZPCrdd3j2HLEIn4pQRZjejoU00-`), `ep76_part1_Achird.mp3` (`1uYhU4hnPNVq9TkM0tSI2bjFJNOVsVVma`), `ep76_part2_Achird.mp3` (`1S7fVg1Q1zlCv7v6pnJ6LjfJ4fsibwGc2`), `cues_ep76.json` (`1BpYUn9AHXb26os0WcVg0P4EMBAkq3ft-`), `SCRIPT-EP76.txt` (`1xLQ2nwmNmt_7BEFbQtNQUhpNAOXHal1_`), and `Edit Kit/plates.tar.gz` (`1Fr3anuTqBhMV9rRbRxUImNoe5vlNVcQ3`, md5 `eb22d2356e971a55ecad627a0d2e3ff6`) + manifest (`1g8Ud3zQ_RtUXKFnI3czvThEabLgT-SEP`) + portable scripts, 20/20 MD5-verified by ID. |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [77] \| BL ปากบอกส่งตลาดจริง แอบตั้งโต๊ะผีแทงสวนกิน 2,600 ล้าน! (18 Dec 2026)` | `1CDe_Gw_0paao-SoxdTo26w0Cp25zTlK2` (`Finals` `1S2pwSubn6Du551-KlzCzukaTdz5lJW43`, `Audio` `1RlC7Dt5n5UUNnj7xqqsSByqEzHiKJn4f`, `Edit Kit` `1uhrRaOHEeEWjUu9kOAKfjQmu0fFKcwSF`) | Created 2026-12-18 on CEO `Q-20261218-0706-eac2` (`project_head-bl-autoqueue`); approved `Q-20261218-0408-6f39`, `$0` `HEADER_DATE` synced to `18 DEC 26`, TikTok Draft `v_inbox_file~v2.7720536233637742599`. 31-shot Dark-Broker CFTC/FXCM/Effex Real-Footage cut (`133.0s`, `-14.0 LUFS`, classic BL cover): holds `BL-EP77-Final.mp4` (`1XBr2EGCxM4z0KzyUT2j5uHhagjVVZrPa`, md5 `17b68e4d2767f7fb203c22cb8ca664c6`), `BL-EP77-Cover.jpg` (`1eCTJzXukbHd4M_dM7z0M1hpwHxHkCB7x`), `description-tiktok-4tags.txt` (`1fZUjvlY80fb6u3l5sGaYrJ74dMXTblSE`), `description-yt-fb-5tags.txt` (`1hdw21DNIAbKle3F5jJd6ua-ISuyKz8M5`), `Audio/ep77_mixed_master_14lufs.m4a` (`1ESQ0SeZQI21_hiIO5vViGbJOT90PA8k4`), `ep77_full_Achird.mp3` (`111S5H-9OJeTWEFi9qk52khWhkULvZKIi`), `cues_ep77.json` (`14ge5e3TDhqvB9LHnaG_S1Q_8hMLxl8ke`), `SCRIPT-EP77.tsv` (`18QEtefMIrIFndZmTHb8ZkopiXjkvxv2U`), and `Edit Kit/plates.tar.gz` (`11QaiGg0T3tY6mVTBiGNjsEXTbs80Epy9`, md5 `b48f6cb68fed00f03b465185e7a67f26`) + manifest (`16ydY120fiU_j7ahKduEb4ZpAq3oSny1Z`) + `EP77-Pure-Art.jpg` (`1v_nLrGDX5j9k-myu8k4JF8CKiEB1c_OZ`) + portable scripts, 20/20 MD5-verified by ID. |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [78] \| BL เสกกราฟเขียวหลอกโอน สั่งล้างพอร์ตในคลิกเดียว! โรงงานโบรกผี 5 ประเทศ (19 Dec 2026)` | `1AotG6ZBtiE2JJ-KVnV3yqxdNTb9IePSV` (`Finals` `1q09XZAAhMXhrcobeIt99ZCsQDNTc-mUL`, `Audio` `1bb8mFFTkcMfeG9B4a3kW3jukECf1-oic`, `Edit Kit` `1bcJiL7-Gr3wWmXRVqsxag5VP3JFpvIWA`) | Created 2026-12-18 on CEO `Q-20261218-0706-eac2` (`project_head-bl-autoqueue`); approved `Q-20261218-0410-530a`, `$0` `HEADER_DATE` synced to `19 DEC 26`, scheduled `19 Dec 2026 @ 16:00 น.`. **V2 audio upgrade (`Q-20261218-0954-f8b9`, 2026-12-18):** 4-chunk `Achird` TTS re-synthesis (`146.50s`, `-14.06 LUFS`, `0.0 dB` late-clip HF drop, V1 kept per Rule 11) -> `Finals/BL-EP78-Final_v2.mp4` (`1XB3sNwPPNYylKq51IYqdo-arK2ri_p7B`, md5 `2bdd9d8061fbc47dce39cf312d18be50`), `ep78_qc_rendered_v2.jpg`, `Audio/ep78_v2_part1..4_Achird.mp3`, `ep78_mixed_master_14lufs_v2.m4a`, `cues_ep78_v2.json` (+8/8 MD5s). Original V1 (`30/30` total MD5s): `BL-EP78-Final.mp4` (`1VjAzkSs9zrmnElrz9_fq1Ls4Gs8ELZSl`, md5 `771b98bea0f31dfb2da84c079500781d`), `BL-EP78-Cover.jpg` (`18q7T3m7pJsrvzAFg70v2KRsWXRuXX2Li`), `description-tiktok-4tags.txt` (`1jvWRya8FXjHWbisljkDlBmFFqE4a95hT`), `description-yt-fb-5tags.txt` (`16xnmQdLiSQHSoRbjG8BANIGTSmuA6nZQ`), `Audio/ep78_mixed_master_14lufs.m4a` (`1HAFVNzEi4U37M-LI_6boK9C3UPHeVrWc`), `ep78_full_Achird.mp3` (`1WctcTKO5oYZ0alLXe_Kud6L1UC5a9E8D`), `cues_ep78.json` (`1NKi7ZWovusmqn4EyTrH-hGGcOzJf8jQZ`), `SCRIPT-EP78.tsv` (`1d5Y1P9K8y2PMHLo2hfkXeNTip-pNj4DE`), and `Edit Kit/plates.tar.gz` (`1mcTEDZGqYyx0Cjn5lDCO1AHXs2Vup2Vv`, md5 `44b13945030bf4e8d16927f2a559564d`) + manifest (`1GJES76Ym3Bf1lVHxZN67Ufy_qjnpKROl`) + `EP78-Pure-Art.jpg` (`1I7h3p_F_jNycBo9QYLFCu43nS-bw5OeY`) + portable scripts. |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [81] \| BL คำนวณ lot size ก่อนพอร์ตแตก (23 Dec 2026)` | `1QVHaOXu-HBRa9i8ZnsZVO0R26HfN4hiX` (`Finals` `1BCl7wg-bQnnkQRklCcQoY0MIAw0PfsMm`, `Audio` `1rpE-oXZX13EJ-O0wmybuSC0H2WRA2uBH`, `Edit Kit` `1f3mQ135byP-H-DxgNiPTYsLJuEg5aSjx`) | Created 2026-12-23 on CEO `Q-20261223-0921-1856` for the EP81 redo (lot size). |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [83]` | `15Up5V8zbabRzfNI7FNnmtw1QyOHqVR7q` | Added 2026-12-26 (CMO verified ID, synced by CtoDesk per Rule 6). |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [Tutorial 01] \| สอนโอนเงินคืนสเปรด XM MyWallet เข้า MT5 (17 Dec 2026)` | `1nRAxsieWAINNhoQ_GiJCYlgOvof_-f5_` (`Finals` `1BXbvXJ9xmYpbLUy0LWI_fDtZIn0e0QuG`, `Audio` `1tYZ8hXUv9mD0mjKKA4APbDgSKcQD_YWc`, `Edit Kit` `1UoPdG5HqlhCn5DchCK-WW163aVIqR50E`, `AI Drafts` `1KK4N7Kci_N6UGD9XwBdEAcsN8RsxKZbt`) | Created 2026-12-18 on CEO `Q-20261217-1807-91ac` (`project_head-bl-autoqueue`); approved `Q-20261217-1533-2ce2`, TikTok Draft `v_inbox_file~v2.7720298560423495681`. Customer-Care Tutorial #1 (`Module M15`, `87.5s`): holds `XM-Carbon-V4.mp4` (`1FnJdPoX83uFGpM0ie-KPO8BpG110QY1n`, md5 `af09572c2c8899970a3c4517277b03e2`), `qc_sheet_v4.jpg` (`1sCR78TXflIZo7w2ds6t3o9TB-gx9c_Ld`), `XM-Tutorial01-Cover.jpg` (`1up4Ez_bI_nfWlCemPhOjrzj_Ii-lYlwx`), `desc-xm-tutorial01.txt` (`1ZCyr6xbmrhdZWRCXTfofhumV5GEHnTo7`), scripts (`1b4TROwMPkyPFbHWxOGtr6IWaVs_2hs3c`, `1jaRA7NzKi7nTDI3gM7CUFFGKWEGifNtC`), `Audio/XM-Tutorial01-MasterMix-14LUFS.m4a` (`1H78uRsqZ9EYQZU_dntQIMC2HEu7-cXXG`), and `Edit Kit/edit_kit.tar.gz` (`1uolTmzLdCYOcPP6E0gdUEkfwan3pBEn1`, md5 `df0285d225db979c908d9829118d53c3`) + manifest (`15k3T-HFSiD8vnILq6ysT1fIsTIgxdRLV`), 9/9 MD5-verified by ID. |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [Tutorial 02] \| สอนย้ายพาร์ทเนอร์ Exness รับรีเบตเข้า MT5 อัตโนมัติ (18 Dec 2026)` | `1RKEPPZ92VagIWDpoaCDXOo9XLv69-OJz` (`Finals` `1bCuA2-XpLj8dkVmGni_P6mqoDrLPxAhI`, `Audio` `1FtXOWvUGDMC790rvhjKyh8CjMjIgpjPl`, `Edit Kit` `11XH0kYcOnnQUrVoODsPlXBU-_FaO153G`, `AI Drafts` `1jupC5UnoM0i-eC6S05JRbaB9xvJGCguq`) | Created 2026-12-18 on CEO `Q-20261217-1807-91ac` (`project_head-bl-autoqueue`); approved `Q-20261217-1727-0361`, TikTok Draft `v_inbox_file~v2.7720328226606614536`. Customer-Care Tutorial #2 (`Module M15`, `95.0s`): holds `Exness-Carbon-V4.mp4` (`1zApW7k0JvO6OKQnWi6PJ4r9OFMqucAhi`, md5 `555cad1ca7ce3fa15771158e6813b2df`), `qc_sheet_v4.jpg` (`196ekjVdd6eRlAY-zLwuI69Ynwcy5J9yP`), `Exness-Tutorial02-Cover.jpg` (`13dRMUvASYov52InFacpkSVDj3NVLtQnd`), `desc-exness-tutorial02.txt` (`1wqf7KA4ScFFL8T7DwFZWaZeT8-VwGWai`), scripts (`1IpmFL5XpnNSfVPe0fJzCrGPGEC2Ta0EC`, `1ssjEKXb8ztlnBVF6BzD971vWMHsuATcp`), `Audio/Exness-Tutorial02-MasterMix-14LUFS.m4a` (`1CbQH6Ovf74rBTeZZ_iZQWl_5IrsvWFul`), and `Edit Kit/edit_kit.tar.gz` (`1melpX9_BMujVzXQs07jBhhfOJSfnwF-V`, md5 `c5b6d4945ff98cb750d4bceb1cd75ea3`) + manifest (`1XXcsoIRHuCcIXKCQAKn8D4ljhWyGtlkH`), 9/9 MD5-verified by ID. |
| `ALL DRAFT/BLACK LIQUIDITY/BLACK LIQUIDITY [Tutorial 03] \| สอนเปิดบัญชีเทรดเพิ่ม XM ใส่รหัสพันธมิตรรับรีเบท (18 Dec 2026)` | `1vAmgcs7baOdWBORCVHeItpEbwBGWN4lr` (`Finals` `1BhdFQbAUHofuo4UsolDNfQk460WnZJQ9`, `Audio` `1T9QI-z67g5Z83I5wwxRcIoHapCm3cLLO`, `Edit Kit` `1mM_S6llPQBBDHlMPdI_1hKb1rAhkFqDb`, `AI Drafts` `1MRVmwcxVFwTIljT6tBzb5NeCYqhqJoSq`) | Created 2026-12-18 on CEO `Q-20261217-1807-91ac` (`project_head-bl-autoqueue`); approved `Q-20261217-1755-583f`, TikTok Draft `v_inbox_file~v2.7720333818368690184`. Customer-Care Tutorial #3 (`Module M15`, `73.7s`): holds `XM-AddAccount-Carbon-V1.mp4` (`1JucaHvSV-FtoCNzDp-3OcZOpjvAr6sh3`, md5 `3e916815b9370359fbe558338f06d64c`), `qc_sheet_v1.jpg` (`1qBRC_uGThp4fNDFq3AHiRyilha0jTbKq`), `XM-Tutorial03-Cover.jpg` (`131CywzdStfPm5bBo2K5nSVTY5MV42WmM`), `desc-xm-tutorial03.txt` (`1HVDt3ScABoHASSNW2PDFp3EOct3sfTF1`), `SCRIPT-XM-Tutorial03.txt` (`1wX0XJZOEONXkIKGqoleXGNE3U_Mtp0Nf`), `Audio/XM-Tutorial03-Voice-Charon.mp3` (`13rAczsSdDEY1sJP6zpjoc2GIeUx0K8Kj`), and `Edit Kit/edit_kit.tar.gz` (`1no4tymUZPeOylOJbB33gInwHF0D7D_75`, md5 `4f317b00842495144502f82decd6f791`) + manifest (`1D5bxGbBI8pfjA1kkuXggsszc4T360HFF`), 8/8 MD5-verified by ID. |
| `ALL DRAFT/MYPASAKON/BITUNIX [6]` … `[9]` (Bitunix Card series) + `FXTM [1]` | `[6]` `1uJrf7TZLFpP0fMSRMsD0bpW5qt3roB-w` (Script `1yV4XV_O5cFF_9Q_XLH0agieQ-Mrs3EClsoSN-xAFMCw`) · `[7]` `17tkYNxtrA5JACn8HoNybNcA35MyWCkzZ` (Script `1r3qongXDWrzUvp6cfKUJltbEK6aebd5d4TheZmR1YVs`) · `[8]` `1Nm0fmithcSS5GS_NkVPkJWjXoO5fo0ou` (Script `1cJxk2GX1HIBysCGEwpAdJRygGXCY1zKJ_dFcJXExKG0`) · `[9]` `1MsokDjM8hqnxWCUSxexM-JZ2TPqTnLLT` (Script `17gVBMUy6DuafF-sL3V8Pwh0bIQxbH1HFKMvhb1SfRNM`) · `FXTM [1]` `1DplXZnJDPRh5yXubo5SUc_opihplW-1Q` (Script `1tYoZD6z2cZ41q7OXadUCah1B11CpIZfNRl101NHpmn4`); every folder has Audio/, AI Drafts/, Edit Kit/, Finals/ ids in `Work/bitunix-card-4ep/drive_folders.json` and an MD5-verified `_MANIFEST.json` | NEW 2026-12-21 on CEO's chat order ("สร้าง Folder และ เขียน Script มาส่งมาให้ฉันในนี้ ฉันจะเอาส่งลูกค้า"). Sponsored Bitunix Card episodes [6] Starbucks midnight card review, [7] 3 techniques 2026-2027, [8] 2 Dec event recap, [9] 3 no-screen-watching techniques; FXTM [1] gift-set unboxing (brief relayed by COO). Numbering continues after the existing `BITUNIX [5]`. |
| `ALL DRAFT/YT: MYPASAKON` | `1YnVptu-1dhwblIf3nojXu7Fnn24X353a` | Confirmed 2026-08-05 — same pattern as `BLACK LIQUIDITY` (below), just a different channel: YouTube-specific cut of MYPASAKON content. One sub-folder per clip, named for the clip's topic; inside each, production-stage sub-folders (AI Drafts/Final Draft, Audio, Rawcut, Thumbnail, Convert to .mp3). Renamed 2026-08-04 (was "YT: MY PASAKON"). |
| `ALL DRAFT/LUNGNOTE` | `1luO-_NW1eKmT7gfbQbKMDSrcpoG9iyKG` | Video project folder for LungNote (real Mooniex project name — was misspelled `LUNENOTE`, fixed 2026-08-04). Same name as `PROJECT/LUNGNOTE` on purpose: that one holds LungNote's non-video docs/images/billing, this one holds its video/footage — same split pattern as MOONIEX. Confirmed 2026-08-05 — same per-clip / production-stage pattern as `BLACK LIQUIDITY`; `DAY0/` already shows the Audio/Finals structure. |
| `ALL DRAFT/TRADE TO THE MOON` | `11YGzdDAtKyJVSS9VkKyX9on8_AmQ6A18` | Confirmed 2026-08-05 — same pattern as `BLACK LIQUIDITY`: one sub-folder per clip (TTTM-titled), production-stage sub-folders inside each. |
| `ALL DRAFT/YT: คลิปจีน` | `1fnB7jNkOWf-nJj9VrELEC-4iL8sR1C5c` | Created 2026-10-23 (CEO "OK ตามนั้นได้เลย"). Chinese AI clips for YouTube, not 18+, rendered on Colab by the CMO. Placeholder name until the CEO names the channel. Rules: CXO_Rules_GDrive_Filing §YT: คลิปจีน. |
| `YT: คลิปจีน/00 พักงาน (Colab)` | `1An6wwRjpawETXztPUerdsMJ6aWMtYEzW` | Created 2026-10-23. Staging: every Colab take lands here first, one `<YYYY-MM-DD>_<take>/` folder each; clips leave only by a Drive move into an EP folder. |
| `YT: คลิปจีน/EP01 ลูกคิดประเมินฟ้า` | `1JsNrQ_MW22wX1GRwc9NyfZ6N9n_b8MJZ` | Created 2026-10-25 by the CMO (channel rule 3). Jade Tally Series 1 EP01 (*The Heaven-Appraising Abacus*). `All Scene` `1t5mf1PzTAOjs9Ase4QRb-tiWAnQm9ieL`, `Final Draft` `1wFiHe0nBpqQ7V7HgXKUTAOOebkYeD--P` (incl. v5 master + 5-lang audio + V3 Emerald-Gold covers + brand kit), `logs.txt` `14pmoqOZySh7Bz6lJmSh5kkZWEYsNQkv5`. |
| `YT: คลิปจีน/EP02 ไข่ที่ไม่มีราคา` | `1eXwukcQ9a6rmyJQZqrSsvqs7MuEpGVoU` | Jade Tally Series 1 EP02. `All Scene` `1dtYgS-GttDgcADRNBKjcfbI3MPxd9rIZ`, `Final Draft` `1BzQNzxc8dI5XzedDwUYy3vRfOjhPNk1j` (full master + 5-lang audio + V3 covers), `logs.txt` `1lDOFDu3EZavePabXgHJ5sXwR8fgmYlKe`. |
| `YT: คลิปจีน/EP03 สัญญาหนึ่งพันศิลา` | `1T_nnNgP9nikFtf9M0mZZGjLrXEzowWqf` | Jade Tally Series 1 EP03. `All Scene` `1ELQWu3ENAlJGdexoUcoud2BMQzZG5wur`, `Final Draft` `1knikjuQUdFQi7p5GYsADcCOas5176SUW` (28m master + 5-lang audio + V3 covers), `logs.txt` `1yNWjakmTRLw3H_phByS4lBM1OP5S4Y6F`. |
| `YT: คลิปจีน/EP04 เมฆดำหน้าโรงจำนำ` | `1TCxbUYcRv8FgYE7BBkGC4z_HrUgdn0od` | Jade Tally Series 1 EP04. `All Scene` `1xPZbgagqTRqstiXJGy-PoYKg-WLbFdtx`, `Final Draft` `1WdbEVvbL4sxAvcHoPwDP1ZsivwCHQIdy` (36m master + 5-lang audio + V3 covers), `logs.txt` `10mwUD91MVH_5f0vczB5wvYeOYUd2KccK`. |
| `YT: คลิปจีน/EP05 ประมูลลับใต้ดิน` | `1oZlMCv1SYEH44B3a6r7lEKY6WuuDzmaO` | Created 2026-12-06 (channel rule 3 + CEO backfill instruction). Jade Tally Series 1 EP05. `All Scene` `1qX_-tyLB4f52Fl7RyOsebaslbLcy9O_-` (120 vsegs + 24 stills + FX plates), `Final Draft` `11FuuI1BYApGAQ0abasWiha6UOYkGZz8Y` (30m master + 5-lang audio + V2/V3 covers + pack), `logs.txt` `1VWd2pgmnsN-S5Bo80kxaGzP1WtwdInR0`. |
| `YT: คลิปจีน/EP06 ศึกตัดสินหอประมูลร้อยปี` | `1Sxoslcvn3ed8IgGrm1WEzqYEsEsf6Rin` | Created 2026-12-06 (channel rule 3 + CEO backfill instruction). Jade Tally Series 1 EP06 Grand Finale. `All Scene` `1MHfDp5H3h9xSlT6S9KuElW9F3w1YKBnz` (72 Colab clips + 120 vsegs + 51 stills), `Final Draft` `1s6GIqaoZBnLr_aWaI4Ew6GNJuJUlU541` (30m master + 5-lang audio + V2/V3 covers + analytics), `logs.txt` `1g6DGVM66-x6fjEgr0iI_iJpg_pQqKeUu`. |
| `YT: คลิปจีน/EP01-06 ลูกคิดประเมินฟ้า (เต็มเรื่อง)` | `1ImsWOjWrFGFqrDFhAsGIIIbFt3xA_1du` | Created 2026-12-06 (channel rule 3 + CEO backfill instruction). Jade Tally Series 1 Full Compilation Movie (`3h22m`). `All Scene` `1TEpEr7JkslRPdqLXXxY7eElzVaLm5kz0`, `Final Draft` `1V-jjnjgyNJeNrY8THscrmppa-z2kFkMH` (`epfull_full3h22m_th.mp4` 6.19 GB + 4 foreign 3h22m `.m4a` tracks + V2/V3 covers + pack), `logs.txt` `1ermEpJS3uqu_SG4QfJt_P1lLQgP-h38G`. |
| `YT: คลิปจีน/EP01 มหาศึกคืนบัลลังก์สุริยัน` | `15aoBGlSOzgWYgNEoEU8ZAmcf-9JMazKW` | Jade Tally Series 2 (*The Celestial Odyssey*) EP01 (`F_JwTxYMXZA`). `All Scene` `1nmIY4EZjNv2SFwHXvUN1jQ15GBVMTejJ` (388 clips), `Element` `1nw7KIWLMHXXtvGAYwNH5v4DqRy0MT93w` (58 plates), `Soundtrack` `1-BUIl9BOyAj6HiE2BTg7oWa4r_bMfgVd` (6-lang 1.0x `.m4a`), `Final Draft` `1sXUA2fMqJLWepUCpcbZqp3BZNLDNCDFF` (`JADE_TALLY_S2_EP01_V6_GLOBAL_1080p24_TH_MASTER.mp4` `1nOhCorQGpT6eOl81-rvUaSIBKuk3GF6E` + 6-lang Global covers + A/B covers + `jade_tally_global_v3_kit.tgz` `1XzfIgPKfzva9ABY84jzOMa_f3dFzJnEq`), `logs.txt` `1RF7Wc_L9NzWFP2AZsIj31xPDkiiwNla5`. |
| `YT: คลิปจีน/EP02 หุบเขายักษ์ศิลาตาเดียว` | `1vbhxEX5d7If7_3WIwgPL4sZb3wdWzKhw` | Created 2026-12-06 (CEO approved `Q-20261206-1511-bc7e`). Jade Tally Series 2 (*The Celestial Odyssey*) EP02. `All Scene` `1PTfFc7CgPTu1D6Vv__tXxWCZx27qwU1D`, `Final Draft` `1KUaDlULaAozcuyah7tk8uUmb-MDAza2X`, `Soundtrack` `1sOon3TkcZFyyA4siKS_wcfzUNhB2RtMr`, `logs.txt` `182f8ZCOI69ll2YWyV1OKdDKSnX4Qzsi0`. |
| `ALL DRAFT/YT: ILAG` | `1Pczc2QfRilB2DoGUVl7ZPPSwy-cbF6KN` | Defined 2026-08-12. YouTube channel of **AI-generated short films**, ILAG Studio brand. "ILAG" is not an acronym. Does NOT use the per-clip production-stage layout of the other channels — see the "YT: ILAG" section above for its own layout, `S<n>` scene naming, and the mandatory per-project `logs.txt`. |
| `YT: ILAG/Do Not Disturb (Higgsfield Global Film Festival 2026)` | `1GT_h_D6pMMpPuspoP7d_lXz9dzZQAt6w` | Renamed 2026-09-24 from `Do Not Disturb` (CEO: add the competition name; id unchanged, RENAME line in its logs.txt). Defined 2026-08-12. One **project** = one film/episode; `Do Not Disturb` is the episode title (horror short for the Higgsfield Global Film Festival, deadline 2026-09-03). Holds everything needed to hand the film to an editor: `All Scene/`, `Element/`, `Soundtrack/`, the `StoryBoard` doc, and its own `logs.txt`. |
| `Do Not Disturb/All Scene` | `159zXCuZ3AJylUQdgQu5O6fvzclXa4KHa` | Defined 2026-08-12. AI-generated footage for this film, **one sub-folder per scene**. Renamed from the misspelled `All Sence` on 2026-08-12 (CEO approved). |
| `All Scene/S1` … `All Scene/S16` ⚠️ **INCOMPLETE — resolve ids fresh from Drive, never from this row** | S1 `1h6mB9hyrpWqEJ4OnneBY5R1BpGb3CMRr` · S2 `1ca-56TDlBa9UiKVIlwi3Wmk7X-spaFQ5` · S3 `1z-lE7kh1fQVwZGw9W6mSnST1ftPAt6RT` · S4 `11YIz4-mByH5qj0jAhl8st2bLoFTOkjZX` · S5 `1jHvoTrzrR0hywHVop0YubQuzUIUpbWWL` · S6 `1Bkm4vVYe4SAK1IjpWo7ciba8oWe5-TI6` · S7 `1xu3FF6CNOLUEjxALAJVo5lUf_lruL8so` · S8 `16W65_TjjmSDxJfQfO1kqh-RRJ9rH0h1e` · S9 `1C46LZWjVgimtPEBobFzuPHnifHNlxqMl` · S10 `1JhIOGMNiWERLAI8NNqYYD9Ktg8itulcZ` · S11 `1UUr-xoemX6WAFVF-ziIkU2Qwlvbamb8P` · S12 `1Vxsi_fJPHJjGeWvz32orHjYQTxP2St7I` · S13 `1ajLMdhz0UovCONTX45gxmP3hsekGj7dr` · S14 `1cFrb9DsVK5eCZoti3Kvd_cyaKR3oov7x` · S15 `1YaN2Wrr_3BScYxj5EIZr5bkvYbVxzsNz` · S16 `1dDHOHkxojnvfJYPg6DWt7aOFYd7trWqu` | One folder per generated scene; the film runs to **16 scenes**. Renamed from bare numbers `1`–`6` to `S1`–`S6` on 2026-08-12 so `S1-A`/`S1-B` sub-shots read unambiguously; S7–S16 created the same day. Counts at 2026-08-12: S1 3, S2 7, S3 5, S4 9, S5 5, S6 4, S7–S16 empty. Clips keep their raw Higgsfield names (`hf_<timestamp>_<uuid>.mp4`) — the `AI Assets` renaming convention does **not** apply here. **⚠️ NAMING CHANGED 2026-08-13 (CEO) — Drive and Higgsfield organise on different axes. Read before filing anything.**

| | Higgsfield | Google Drive |
|---|---|---|
| Split by | **shot** — `Sence 9-A`, `9-D-B`, `10-A` | **resolution** |
| A/B/C sub-folders | **yes, keep** | **none — flattened** |
| 720p vs 1080p | not separated | **separated** |

Drive uses exactly two folder families, both directly under `All Scene/`:

- **`S1` … `S15`** — older clips: Seedance 2.5, 720p, 20s
- **`S1-1080P` … `S15-1080P`** — newer: Seedance 2.0, 1080p, 15s, 21:9. **No `-Fix` suffix.**

A clip from `Sence 9-D-B` files into `S9`, or `S9-1080P` if it is a 1080p take.
**Never create a letter-suffixed folder in Drive again.** The reason for the
split: Higgsfield is the working view, where an operator must tell shots apart;
Drive is the editor's view, where he wants every take of a scene together and
needs to see at a glance which are the sharp ones.

**Note:** S9 was originally a duplicate `S7` created by a retry after a 404 that had already succeeded; it was repurposed rather than deleted, so its id looks out of sequence. **⚠️ THIS ROW IS INCOMPLETE AND WILL STAY THAT WAY.** It lists only the sixteen bare scene folders. It does NOT list the sibling sub-shot folders operators create as the film is split — `S9-A`, `S9-B`, `S9-C`, `S9-D-A`, `S9-D-B`, `S9-D-C`, `S10-A`, `S10-B`, `S10-C`, `S10-D` and whatever comes next. An operator reading this row will find a plausible `S9` or `S10` id and file sub-shot clips into the wrong folder — the exact shape of GH #58, but sourced from our own documentation instead of a bad argument. **Always resolve the target folder id fresh from Drive by name immediately before uploading, and confirm the resolved folder's real name matches where you intend to file.** A static table cannot track folders that agents create at runtime; treat these ids as a convenience for the sixteen that predate the split, never as authority. |
| `Do Not Disturb/Element` | `1PcujKkvTageWpoF-k8yY2jV7T_jLIX3i` | Created 2026-08-12. The `@Element` plates the generator, script writer and director reference by name. **Exactly one `Element` folder per project**; its sub-folders are named by the director, not by us — currently `Character` (`1R5GbLTEsUYFHWuageqoPON0rCP5LJhx1`), `Location` (`1zsNiTRunPKJloU8U8BLwzx-KEwk3qgTI`), `Prop` (`1rQ736mfLQUYsY8KUul29AVPjMWHb0spa`). Never rename a plate or a sub-folder here for consistency; a prompt may resolve against that exact string. |
| `Do Not Disturb/Final Draft` | `1LReMlLCM2KhSjjQ1PDWCBatt9Tba_pao` | Created 2026-08-12. Where the editor returns the finished cut, matching the `Final Draft` production-stage folder the MYPASAKON project already uses. Empty until the first cut comes back. |
| `Do Not Disturb/logs.txt` | `1GVmc1Cqg-97YMcCd303_1EbNFhaiIfiO` | The project log. Append-only, 9 pipe-separated fields — see the YT: ILAG section above for the contract and the reconcile-on-entry rule. |
| `Do Not Disturb/StoryBoard` | `18nykJSEtNPstN7-gB1VmGTjs8HAovFcivhBhAVgqdRw` | Google Doc. Short synopsis, the locked story facts, the festival constraints, and a link to the director's-notebook artifact where the volatile detail lives. |
| `Do Not Disturb/Soundtrack` | `1BcwtvPSSGN4kQwuYnerWYyPrLF3iAwjQ` | Defined 2026-08-12 — **everything audio** for this film — music, SFX, ambience, voice. Sub-folders are split by whatever kind makes it easy for the editor to grab (`SFX`, `Ambient`, `Audio`, …), named by the director rather than by us (CEO 2026-08-12). Empty as of that date. |
| `ALL DRAFT/FB: ละครสั้นคุณธรรม` | `1zu3azrqtw22X0n72fJfREDWQb_kjLm4K` | Created 2026-09-18, CEO approved the whole tree in chat ("ตามนั้น Approve") after being shown it. The Facebook channel «ละครสั้นคุณธรรม by ILAG Studio» (page id 61594116376333, which lives on the **Dorsine Gobb** profile — see the two-Facebook-accounts note). Thai moral short dramas in the ฟ้ามีตา format: **one complete story per episode**, villain punished, family visibly comes through. Named `<platform>: <channel>` like every other channel row. **Inside it, one story = one folder named `เรื่อง<ชื่อเรื่อง>`** (CEO 2026-09-19 — the word เรื่อง always first; not `EP<n>`), each holding `All Scene/ACT<n>/`. **Follows the YT: ILAG branch rules in full** — the CEO pointed at `YT: ILAG` by link when asked for a pattern — so: one `logs.txt` per project, append-only, `S<n>` scene folders, exactly one `Element/`, nothing in the branch ever deleted, and plate/sub-folder names are the director's to choose. |
| `FB: ละครสั้นคุณธรรม/เรื่องจุดจบของเจ้าหนี้นอกระบบ` | `1TqUWgJuvrLsePuhFqFsj35NtdDQdoVLy` | The first story, working title «บัญชี» in the repo (was `EP1 บัญชี`, then `เรื่องบัญชี`, both 2026-09-19 — CEO: one story = one folder named `เรื่อง<ชื่อเรื่อง>`, the word เรื่อง always first; the show is made story by story and each story already carries its acts under `All Scene/`). Children: `All Scene` `1N4VfSl4ZUtCi2bNf4BOfNrSLOA2BlyHY` (→ `ACT1` `1JXwe8zap26f8YPXKPvFAAcB_6ZVBLtyn`, approved 2026-09-19; `ACT<n>` per act, same pattern, no re-ask), `Element` `1atBkEGmvH-EAIUgRUxNEEyQcPPXDGDN9` (→ `Character` `1mQ5HxUwPS-bNqT7d7bgTLMhxGBayeEGM`, `Location` `1DlzY-QJ3QnGk_EEwIrIOb8gRckOt15JS`, `Prop` `1ZgN1FS-tWrxFVVhIIEQrFDbkHOLzARLP`), `Soundtrack` `1XBQ_P4gdYqtgEjDUH1RMpRwMz6vaexzv`, `Final Draft` `1aq3B9g8NQyAhgXlim-WywmtZmGrWQ7dy`, `logs.txt` `1bbSIUxnVoM7V5492dBW1vcoUYrp-ibNE`, `StoryBoard` (Doc) `1jGDHb4RAJxtwN6U8Hu7N5D9kNtRYrboSJoGKrlTxzrk`. Episodes are numbered `EP<n> <title>` because this is a recurring show and bare titles stop sorting once there are twenty. **Exception to the branch's delete-local-after-upload rule, stated by the CTO and approved in the same message:** the `Element/` plates stay on the Mac as well as on Drive. `tools/build_shotsheet.py` refuses to render a shot sheet whose handles have no local plate, so deleting them would break the build; the rule exists for 500 MB of renders, and all 20 plates together are ~12 MB. |
| `FB: ละครสั้นคุณธรรม/เรื่องตาชั่งของเสี่ย` | `1GBZivD3J3kgpBYiNuOe8TRrWWjOeh2sn` | The second story (repo name `taachang`), created 2026-09-25 on the CEO's "Ok go" after being asked "สร้างตาม pattern เรื่องแรก". Children: `All Scene` `1EY2525NRGP6wxR0Ed2TUGS9K5mQRn1vh` (→ `ACT1` `1__mUC5382-Ou0XhAybFotvvL8ID20mD-`, `ACT2` `1_gWS966sPLNx4gZv_tYwFSEEEl2mAMo0` (2026-09-26, 34 files, md5-verified), `ACT3` `1hTiHBCIQ587fNk2obIyBE3_NJVV6bHuR` (2026-09-26, 27 files, md5-verified); `ACT<n>` per act, same pattern), `Element` `1Cuk8_y4UxH3YWXWbSPl3qYOhnXGzJrMR` (→ `Character` `1BhErdoWaOH4siLp9dSdsfxQnggREaYyH`, `Location` `1d6mJDPAD38--zgpqg3kG9Lb3sLSBqcGL`, `Prop` `1_afRsEkgF6awd4y0qPqwGXMEXiPHtiVW`), `Soundtrack` `1mKB8vpyavAklsyee9KJEwAXSrSzdHQ7j`, `Final Draft` `1TCytBfA8DFznVDSZuxLnZYI5g7i_PZxM`, `logs.txt` `1MIB39c1KbpAQr9R25waFwxfF5R2PzbWw`. Plates are named `<who>__<state>` (the state system, CMO_Gate_Flow_Omni1.1_Continuity rule 8) and stay on the Mac too (build_shotsheet needs them). Uploaded through winbox rclone by folder id, md5-verified (64/64). |
| `ALL DRAFT/FB: เอาชีวิตรอดกับข้าวหอม` | `106KWJeGRd4iiTO5x6XSIzp8pWhNdElXO` | KhaoHom survival cartoon series (FB Page + IG + YouTube), created 2026-10-30 on CEO Q-20261029-1654-b65e (path asked in full). Children: `Channel Kit` `1YUoLIjAm41ArvbGvOKes5UTrsA9pGoUr` (profile, covers, banner, watermark, caption text), `EP01 น้ำมาแล้ว` `1BFFqrA0AWoRANdmiHQMXA4vdOsfubcpN` (→ `Final Draft` `1c_Qq9s0ulUqg4EbRR3RGiWWuDsvrXOJM`), `EP02 ลุยน้ำ` `1KJEOrmnDll6VC_tHl-1KAhX5tx_QudNV` (→ `Final Draft` `1v9oT1-FN4PcM9GKS99kI9LG0DyujNkow`), `EP03 ควันพิษในบ้าน` `1m0MiX_PkB0lpehAdaSHpINTa-AMuAYwT` (→ `Final Draft` `18URP8NsAbzD9CmD4JWPDYWwC5EFG9jD-`). New episodes follow `EP<nn> <title>/Final Draft/`. |
| `FB: ละครสั้นคุณธรรม/เรื่องน้ำไม่เลือกบ้าน` | `15cGRMSGUdpn-K_PAw0823lQ-eTpLB8Ur` | The third story (repo name `ep3`, the Bangkok flood / food-hoarding film), created 2026-09-27 on the CEO's "สร้างได้เลย" at Desktop clean-up time, after the Reel was posted. Children: `All Scene` `1YWHSEd0zIyzliZPjQNJtfmjXz2CCUpp_` (→ `ACT1` `1xJs3GK5XmAWPaVhTLyJ3UpWojTa2zCRU`, `ACT2` `1lkiCmSkVTyT3EyE53HVoXRT2ihee5ToG`, `ACT3` `1Ny4iMV0wBVecp8z0CPV9KPoQr_J6AKIK`), `Element` `1sqQWIAuzitz1u2TWgLH1naXZnNj2XYFN` (→ `Character` `1XjItEFs4Cj8jxU8CEe6vJn-VMuPVTWfU`, `Location` `1tEXszk5Uv3NATKcJ5PN2Qb1TW_5Tivf0`, `Prop` `1av_OwsPFI7iZL1nqHhivIdce2D_wOqDF`), `Soundtrack` `1eJPJjrWJpejDzjHhyJ1THeCgaUkFXDRG`, `Final Draft` `1PwsC2_dQDFp3ctSLaGPPchvwZaO-wQhd`, `logs.txt` `1Ygpl3HkoOsq_NY7tsg_gLVQuj1pRil_S`. 115 files, every one md5-verified against the Drive listing before the Mac Desktop and winbox `C:\mooniex\ep3` copies were sent to the Trash. |
| `FB: ละครสั้นคุณธรรม/เรื่องขายฝากนาแม่` | `1Q01dLMFG6xrC5coLzhWIngfRspdYoWr7` | The fourth story (repo name `ep4`, the Isan film about a son who lost his mother's rice field to a land-mortgage broker), created 2026-09-27 on the CEO's "อณุมัติสร้าง folder", answering a proposal that named this path and its sub-folders. Children: `All Scene` `1CgvC-Snimm5mNELYyZ1a-Wkq-UuOGB1Q` (→ `ACT1` `1VrEJEN6xyxHeMv-zBzhH93lNh5524ftD`, `ACT2` `1T93xaZiDkIMxWgSrbQgXoqT1Jkrm1kT3`, `ACT3` `1vTJT0qAQHrgTkf3DdG1ijd8IGjZ41PCw`), `Element` `1kG2XCTvdqm5uIROdQeYyePa2ePk1plEe` (→ `Character` `1uRtplIP0EwGToXKEHIs6JHPIVhJRJkcm`, `Location` `1jaSLDGAdjbp_oMpWnME6SeMDA1ysra_z`, `Prop` `1flS9Quz4EAQOJ8LiBx9e4EJwMH1Bppke`), `Soundtrack` `1kAgp2UKJjk2LN70b44CiIRUcsCpNagxn`, `Final Draft` `1Xf2Ppm2trYqmmlqGkebBXDtyEJZRjcS3`, `logs.txt` `1Rz16D81xPiF944b0tNDb_oykNObQFzT6`. First files: the three act review cuts `ACT<n>-review-v1.mp4` (md5 verified by the Drive listing). Take naming: `shot-NN.mp4` is the take in the cut (Work/task-c816fbc0/out/manifest.tsv), older takes are `shot-NN-takeK.mp4` in shooting order. Uploaded from the Mac over Drive REST (ClaudeFlow OAuth, 16 MB resumable chunks). |
| `ALL DRAFT/FB: บ้านนี้มีมีมี่` | `1nom68grEx-aKMcEB1-Jaqebd74gsiMW3` | Created 2026-09-30 after the CEO said "อนุญาตสร้าง folder" and chose the page name. Facebook page of the 3D family-dog series (Mimi, the black dog, and the imagined mother, brother, sister). **Definition is the CMO's wording, not the CEO's — [to confirm].** |
| `FB: บ้านนี้มีมีมี่/Character Sheets` | `1N4LjTDPk9XVCFzjEpgqEoAushRWgOyKU` | 13 sheets + 2 contact sheets uploaded 2026-09-30, md5 checked by id, each with a `logs.txt` line. Nothing is deleted or replaced (rule 11). |
| `FB: บ้านนี้มีมีมี่/Page Art` | `1h7VLuZSatGdg3cssz75dPw6JaxQW-B6v` | 3 profile + 3 cover options and their contact sheet, 2026-09-30. |
| `FB: บ้านนี้มีมีมี่/Real Photos` | `151hIbsOQksYbI-9JMtO3pg_1pV7LE_C9` | Created 2026-10-14 on the CEO's yes (Run card Q-20261013-2105-cc66). The real photos he sends, kept unedited for reference. 6 files, md5 checked by id, one `logs.txt` line each: `IMG_4405_small.jpg` `15Eik6ZD6euKI7enUNgMUQN1mCTan6XTn` · `IMG_4406_small.jpg` `1xVqL7GU8Oe1UHRkq20EGTs4XlFY_vbGo` (both 1600 px copies, the Mac originals are not on this box) · `IMG_mimi-bed_2026-10-14.jpg` `1OX-KVtcDfaw4mPS4m6OvNsmvO7y7IQV3` · `IMG_mimi-puppies_2026-10-14.jpg` `1dc6Cw91FsQ0ePnRHXVFD-e76WhemP--N` · `IMG_father_2026-10-14.jpg` `111MFMQHZ_xh-QO2kvFnkWMspostS3s2c` · `IMG_riao-cat_2026-10-14.jpg` `1ryoHmquPqhp6LdO_cK3gzwLxN2RFJVaM`. The bed photo shows a real person's legs in a mirror; the father photo is a real face. Never posted without asking the CEO. |
| `FB: บ้านนี้มีมีมี่/logs.txt` | `1vwQKVcVdMCz_aS1z46RGnOfjPr8x3Mls` | Append-only upload log, 20 lines on 2026-09-30. |
| `FB: บ้านนี้มีมีมี่/EP1` … `EP5` | EP1 `1zBtNsiU0b0hMqiJl40b-6cysNPAhEIj1` · EP2 `1vdAnk1GaleBdf8v1pn1aaZOW0ekYqKkf` · EP3 `1zVhEL_NVELYWPfmxvLsekoOkSa-IlKLe` · EP4 `1m-xwGQt32f9o0d7xd9S3OVm380cfkidG` · EP5 `1TJ6VZseKo3jdXApmQ8Q4TMhXW9vViSY_` | Created 2026-10-02 on the CEO's yes ("สร้างโฟลเดอร์ Drive ALL DRAFT/FB: บ้านนี้มีมีมี่/EP<N>/"); one per episode of the family-dog series, flat (clips, cut, cards, covers), each with a `logs.txt` line at the page folder's root. The Sunday recap reel and the Mon–Thu posters have NO folder yet — ask before creating one. |
| `FB: ละครสั้นคุณธรรม/เรื่องขายชื่อ` | `1kJeOlfR_0XYvZ4hK5ZH3_xfxHpoQclCh` | The fifth story (repo name `ep5`, a young man lends his name and bank account to a 'job' and becomes a mule account), created 2026-10-01 on the CEO's "อนุมัติสร้างโฟลเดอร์ Drive ALL DRAFT/FB: ละครสั้นคุณธรรม/เรื่องขายชื่อ/EP1/ โครงเดียวกับเรื่อง 4", answering a proposal that named the path. The first serial: 3 EPs planned, one `EP<n>` folder per EP, each a full project with its own `logs.txt`. `EP1` `1BX2fb54QXYYLxV4piO2G_6r6GcbGwVaZ` → `All Scene` `1Oweg9V0VIqjTCzXp2pTRvYNaO268bvmx` (→ `ACT1` `1qfR-Nfd1C61TcRO7x9EE7areRzKUz6os`, `ACT2` `1Xd_0RmSwK7H6hwitRDVfbRyrYHzeldKS`, `ACT3` `1E9ifcG-wuDZQ5UaNUr8NnvFQSYbYk8md`), `Element` `1LgzpDEVYqwt5kj6UMoeVbSzuqibE_Q8E` (→ `Character` `1Odevzf2CwOYtx4jidQtJA19Gat7Wkoxh`, `Location` `1TMkuqp1R0_-axBBlN_DjardluVPCX2P_`, `Prop` `15_40qWRq9XK2NxlzKuMEl4_e-U1M1t9q`), `Soundtrack` `1mQHl8Swos5ztd9nReF8Z7PJnnisojrCJ`, `Final Draft` `1g6jVWDWkwuWTvcbvtEkJkda-BlUHwOH7`, `logs.txt` `1UBVQG9hl6bNE_2Kos11RsyBPAlVGhm96`. `EP2`/`EP3` need the CEO's yes when each starts (rule 3). |
| `FB: ละครสั้นคุณธรรม/เรื่องตลาดนี้มีกรรม` | `1b8NOpzbfuZ-1MsSHtGCr5QoFWoNpeyVa` | Season 1 "ตลาดนี้มีกรรม" of the ILAG lakorn Page in the 26 Oct Chinese-series format, created 2026-10-26 on CEO card Q-20261026-1017-d56e ("สร้างทั้งสอง: ชุดกราฟิกช่อง/ และ เรื่องตลาดนี้มีกรรม/EP1/ (โครงเดียวกับขายชื่อ)"). One `EP<n>` folder per EP, each a full project. `EP1` `1UwlgBPwNCWIN3KlNpbyNYZANQFdL6Tqi` → `All Scene` `1zHFZGo2w82qLVZSqKrceAv4Ldulu44zF` (`ACT<n>` per act, no re-ask), `Element` `1noJS4FrofHwWKFP4aqy7kUXpbKcko2M5` (→ `Character` `1CK-ZgGVvTUGQ-wrO1mmrbkVmwbEf98pJ`, `Location` `1vwTb_GnvaqrFr6i7st-SQgyWL7AKE3g-`, `Prop` `1jPvLeRMF_I-XKpf6hjWCV8kHPRZHEO4E`), `Soundtrack` `1jDbxXppnLHTG43bRIbsHNkZVv02p0cvl`, `Final Draft` `1AEjXTtGTxyVvZyjg55L08WMmhZGL2WVE`, `logs.txt` `1Z5mGmyP2vXJV-zGS4XAZ9Dcw_XrwzB1f`. EP2+ need the CEO's yes when each starts (rule 3). |
| `FB: ละครสั้นคุณธรรม/ชุดกราฟิกช่อง` | `1B0Dcu-ED5GWQTqSwHPb6p2nK7rgPtCSx` | The ILAG channel graphics kit masters (BRAND.md), created 2026-10-26 on the same card. FLAT: contact sheets, the numbered tiles sent to the CEO, transparent 1080x1920 overlays (`ilag-v2-overlay-<el>.png`), demos and check crops; v1 files stay beside v2 as history (rule 11). Own `logs.txt` `1uVo-OW-QBQMqJn9pVUFBb-ryatkEqeLs`. First filing 2026-10-26: 54 files, md5 matched by id (PH IlagLakorn #d5e4d1fd). |
| `BACKUP` (root) | `1vU9GvMZdMXUV60_kTIkMR1aTwZcEHdlq` | NEW 2026-08-04. Important data that doesn't belong to / can't be categorized into any other folder, specifically related to backing up or redundantly storing data in 2-3 places. Can be temporary or permanent. **2026-09-10:** holds, directly at this root, `Agents-worktrees-2026-09-10.tar` (id `1yWF1ArtjxYyhkNNUuICskv00X1h52A4k`, 48.8 MB) and `PARKED-mooniex-moonx-ignored.tar.gz` (`1BPEG1mazutBiF2Utlx8zGXq3joJ6DQQ8`, 248 MB) + `PARKED-mooniex-video-engine-ignored.tar.gz` (`1zvbnsoHwxXvQoSTJ5-i3vckCGgukDgeN`, 7 MB), each with a `.manifest.json` beside it (sha256/md5, source, restore line) — CEO-approved in chat ("สำรองถ้าไม่มั่นใจ ใน Skill google drive filling"); gate rows in `org:playbooks/drive-archive-gate.md`; log lines in `~/.claude/logs/drive-archive.log`. A `BACKUP/Agents Backup/` sub-folder is proposed for these, not yet approved. **2026-09-23:** also `Agents-Work-task-95439aa8-2026-09-23.tar` (`1uPnam5aoLWqZEgQH7kFOpBMmCkhU_STr`, 51,200 B, md5 `731889bf277119fa89b8042f9fb9a831`) + `.manifest.json` — the first Work/ archive (`tools/workdir.py close --archive`), CEO-approved in chat; every later closed task with unfiled Work files lands here as `Agents-Work-<task>-<date>.tar`. **2026-09-24:** also `ILAG-trailer-plates-2026-09-24.tar` (`1Sd19nC5PaGyN9DU-L2Ao-1AHwWoku8Ah`, 20,930,560 B, md5 `1bdbe13cd6f4dcff6701238acfae7e5c`, 8 PNG) + `.manifest.json` (`1piIia4EVhCgBdHCANaUljCSVK34FpA20`), the TopView trailer's reference plates backed up before winbox's Windows reinstall on the CEO's instruction; md5 read back by id. Temporary home: they belong in the trailer's own `YT: ILAG` project `Element/` once that folder is approved. Also contains `iPhone14Pro_Backup` (id `1L4G227DG8Tf0AQUE0iozhyAycc1JTnpk`, created 2026-08-05) with NO definition yet — ask the CEO before filing anything into it (Rule 7). |
| `BACKUP/FaceBook Backup` | `1cNHt6bg7-ggXf8ec6DChzouUrw3nUGig` | Meta "Download Your Information" auto-export bundles — rarely actually used. Moved here from Drive root 2026-08-04 (was a root-level folder). Meta's export flow has no destination-folder setting, so new `meta-*` exports will keep landing at Drive root — move each one into this folder manually/by AI when found. The old stray `meta-2026-Jun-18-22-41-35` was merged in here 2026-08-04. |
| `BACKUP/CookieRun Backup` | `1a5I-YVpeLelju2EY5Ey-jqDmRymfgQEl` | NEW 2026-09-06, CEO-approved in chat. Raw copies of the Cookie Run bot's data from the Windows box: the CEO's recorded takes, later the bot's own sessions and training sets. Uploaded from the box by rclone (remote `gdrive:`, scope drive.file) as one tar per item + sha256 manifest, verified with `rclone check`. Rules and lifecycle: `cookierun-bot/docs/DATA-STEWARD.md`; the move row lives in `playbooks/drive-archive-gate.md`. Created by rclone (not the bridge) so the drive.file token can still see it. **2026-09-13:** also holds, at this root, `from_pod-mac-only-2026-09-13.tar` (486,183,936 B, 27 models, sha256 `d2052f85…`, Drive md5 `cf692c4e…`, `rclone check --one-way` → 0 differences) + its `.manifest.json` — the models that existed only on the Mac when `cookierun-bot` was split into code-on-GitHub (`PASAKON/MoonieX-CookieRun`) and data-on-winbox. The other 31 files in that directory were byte-identical to winbox's own copies and were not uploaded: **compare by md5 before uploading a model directory**, or you ship 763 MB to preserve 464 MB. The Mac could not upload it itself — the rclone token is confined to winbox by rule 6 above — so the tar was scp'd to the box and copied from there. **2026-09-24:** child `hits` `1e-TGFYiEecMKIu34dOhJeZMw1PREd2__` (CEO "อนุมัติ"; hit frames beyond the 500 MB/day that stays on the box, one tar per day — definition in the tree; gate file `archive/hits_archive_enabled` on winbox written the same day). |
| `BACKUP/CookieRun Backup/play_rec` | `1U_-pog8MCHrvpVbLLbwe_sMJKDRbZphH` | `<take>.tar` + `<take>.manifest.json` per recorded take. First item 2026-09-06: `1788525250.tar` (3,494,379,520 B, 14,000 frames). 2026-09-08: `1788654527` streamed as `.part1of3.tar` … `.part3of3.tar` (19.6 GB total, split because a single 19.5 GB rcat died on `rateLimitExceeded` on 2026-09-06). |
| `BACKUP/CookieRun Backup/bot_sessions` | `1awbqSHkw9UdXUDOM8lqQ-8QnOmqPM2ND` | Created 2026-09-08 by rclone, CEO-approved in chat ("อนุมัติ"). The bot's own play recordings: per `bot_session-<stamp>` one tar of the round folders NOT in the top 20% by coins (`cookierun-bot/tools/rank_bot_sessions.py` decides) + `<session>.manifest.json`. `rounds.jsonl` and hit frames are tier A and stay on the box. |
| `BACKUP/CookieRun Backup/jumpsweeps` | `1XeGI2SJTU3hIA44t8NBn2BSDDVCO9YSJ` | Created 2026-09-08 by rclone, CEO-approved in chat. Jump-physics sweeps (`play_rec/jumpsweep*-<stamp>`): per sweep one tar of the bursts that carry no human landing click + manifest; bursts the CEO clicked stay on the box with their frames. |
| `BACKUP/Winbox Reinstall 2026-09-24` | `12LWNL3LwEYcfqQWtvnV_KZeKegDt5Ic8` | NEW 2026-09-24, CEO-approved in chat ("อณุมัติ"). The non-Cookie-Run backup of winbox before its Windows reinstall (Cookie Run data goes to `CookieRun Backup/` sub-folders by type, created by the Cookie Run CTO under the same approval). One tar per group + `.manifest.json`; each verified by Drive md5 before the local copy is deleted. **Contents 2026-09-24** (streamed by `scripts/stream_backup_to_drive.py`, each re-listed by `rclone lsjson --hash`: size + md5 + id match; restore line inside each manifest): `downloads-sorrysir-frames.tar` `1DVIRq7jw8lJbQnHGk53VDXtetN2RqK1-` 9.69 GB, 26 Blender/previz `*_seq` PNG folders, md5 `7a866b53…` — deleted from the box · `downloads-other.tar` `1POHYDM7N31_eu3sR9HHyggmKc3r0W8Sw` 3.15 GB, the rest of Downloads minus `.exe`/`.msi`, md5 `ac66aa81…` — deleted · `mooniex-data.tar` `1YlCfyZUEMm2fkH9nYtrF73o6OtXdH8b1` 1.67 GB, `C:\mooniex\{out,sub,astra-workspace,harvest-20260911,line,desktop,brand,youtube,dnd,meta-dnd,meta-sorrysir,poster-20260912}`, md5 `a5c8f9c5…` — deleted · `userfiles.tar` `13f1SOXzPqwGiLJL0RCN4D54V3t9RUNMK` 1.03 GB, Desktop/Pictures/Videos/Music + Documents minus CookieRunScript (game saves, Codex) · `mooniex-live.tar` `1OcA8CLBPufO-VN42FKWLBRdKAoCSqJ27` 0.35 GB, live `C:\mooniex` dirs kept on the box (pclease, coordination, ilag-trailer, tools, runtime, …) · `code-agents.tar` `1jjw_lQAKxxEbn3-UuQQCWvC0mMwjWuD_` (bundle of the 39 branches of `C:\mooniex\agents` not in origin/main — MVP feature/* + worker/* — plus patches + untracked; restore-tested: bundle verifies) · `code-agents-core.tar` `1YK4du_x4l3Em8wEEUWAj55PDXy3tg6ld` (bundle of `~\mooniex` Agents-Core worktree branches not in origin/main + worker scaffolding) · `code-misc.tar` `1dDjV2daqq_narqQYiSsITJW6QnaYAZJL` (hermes-agent diff, LungNote design/handoff, autopull, `.buzz` minus models). Bundles are thin: every prerequisite commit (19) is on Agents-Core `origin/main`, so `git fetch <bundle>` into any clone restores them. |
| `BACKUP/MoonieX HQ` | `1NqyT7TjUHVBuOCo0bw3dRy8niXLcLawK` | NEW 2026-09-24 17:47, created by rclone on winbox minutes after the CEO's re-consent; the family the CEO approved the same day ("ใส่ไว้ใน BACKUP/MoonieX HQ/{สิ่งที่จะเก็บ} ได้เลย เพิ่มนิยามให้ด้วย") for the Machine Contract (ADR 0031, IRON §58). One child per KIND of kept thing, definitions in the tree above; every object = tar/tar.gz + `.manifest.json`, md5 read back by id before any local delete; Contabo uploads through `scripts/rclone_via_winbox.sh`. Children: `Claude-Transcripts` `1l5Up71pZWBHKwOQ5A6XNoKLYqICixyxP` (per machine / project slug / day tar.gz + manifest, kept forever) · `Claude-Uploads` `1t-5xXXx6VNP78Ewj1fd7mwcjk1oO_vyl` (`<machine>/<date>.tar` of `~/.claude/uploads`) · `Work-Archive` `1xu8hXdUZGBino913lCr2zdUz8kTd8tqA` (new `Agents-Work-<task>-<date>.tar` from `workdir.py close --archive`; the 2026-09-23 one at the BACKUP root moves here server-side on the CEO's yes) · `Docker-Volumes` `1bODM090gcAhlusA8g_6Jp-w_bzsDINwC` (`contabo/n8n_data/<date>.tar` WITHOUT the n8n encryption-key file, `contabo/org-pgdata/<date>.sql.gz`, weekly) · `Machine-Blueprints` `12yjlX_MvhjmJlwuhqFEqVFcQkNR0M7r0` (`<machine>/<date>/` copy of each capture; git `state/` is primary) · `State-DB` `15xudjmiHK6MfSCxM48cqwjPOKOWgoNzO` (CEO "อนุมัติ" 2026-09-24; `<machine>/tasks-<date>.sqlite.gz`, sqlite online backup of `state/tasks.db`, weekly) · `SomPong-LINE` `162JgquLAznKpw_UPL4fHKry4VjU5hQPd` (CEO "อนุมัติทั้ง 2" 2026-09-26; `<YYYY-MM>/` of SomPong's LINE chat text + CEO-1:1 files past 30 days, host archive job only; created by the bridge). Inside Claude-Transcripts: `contabo` `1d7mVpwFy4bY56u2t30f9nUfmhbqa11Xt`, `mac` `1FqUUq9CdwL7AvMnPzlui3kgUtKTMU4ZP` (the old `BACKUP/Claude-Transcripts` folder, moved whole 2026-09-24). **First objects 2026-09-24** (all from Contabo through the winbox relay, md5 read back by id, ledger `~/.claude/logs/drive-archive.log`): 29 transcript day-tars (370 MB), `Claude-Uploads/contabo/2026-09-24.tar`, `Docker-Volumes/contabo/n8n_data/2026-09-24.tar` (1.55 GB, id `1vvQ9NAJ81giQJwxBNQ_AhF8ElG1EjsGl`) + `org-pgdata/2026-09-24.sql.gz` (1.1 KB — the cluster is empty), `Machine-Blueprints/{contabo,winbox}/2026-09-24/`, `State-DB/contabo/tasks-2026-09-24.sqlite.gz`. |
| `BACKUP/MoonieX HQ/Assets-Archive` | `1u21gwJcgCT7--KNzOU7a6WqN025McKqH` | NEW 2026-10-12, created by Drive REST from the Mac (session cto-f39cb080) after the CEO picked "สร้างเลย" for `BACKUP/MoonieX HQ/Assets-Archive/Bedrock-sky/`. Media from the Mac's HQ `Assets/` taken off disk: `<area>/<name>.tar` + `.manifest.json`, md5 read back by id before the local delete. Children: `Bedrock-sky` `1L4BTJ57HHtZBxsOus6PyxEAw89BHAU8-` (Lumina Skies captures, game clips and test renders from `Assets/MoonieX/Bedrock/sky/`). |
| `BACKUP/MoonieX HQ/Video-Transcripts` | `1723qLGz5wAOTmmpumuLLsp2RVuTQZ3JJ` | NEW 2026-12-28, created by Drive REST after the CEO picked "สร้างตามนี้" on card Q-20261227-2358-32e6. YouTube/TikTok clips the org transcribed, one sub-folder per month (`2026-12` = `1oW2ItaJt8W4ouyuz_dVclQmbjpa5GEdZ`): video, transcript and metadata. |
| `BACKUP/MoonieX HQ/skill-reference-images` | `1e_5OdkvMvN9vkIVl-Vkbw5GQKcGBVRYC` | NEW 2026-12-23, created by Drive REST after the CEO picked it on card Q-20261222-2118-53c8. Skill reference images that stay out of git, as `<skill>/{assets,reference,references}/`. First: `CMO_Procedure_BlackLiquidity_Cut` `1LZtaw9aHdG8yB1TtJiU2dXvZAYNaZSK9` (14 files, md5 verified); `CMO_Procedure_MYPASAKON_Cut` `1xWSUpKYz_QGwuvjZssLjUS_vRTh32L2y` (`references/`, 2 files, md5 verified). Copy only; local files stay. |
| `BACKUP/Mac-Reinstall-2026-09-24-*.tar` (BACKUP root) | claude-home `1GMBZeR4sQkcEQ3iJCmXORA_z35rqu8Et` · MoonieXHQ-code `1t8LzRXb53wzHuHkgxZ3dahueAhGyJ0-z` · MoonieXHQ-data `1bT-nFkwwqRBtJr_QKYDoS9g3HDni5Iur` | NEW 2026-09-24, CEO in chat ("session ของ Claude และ MoonXHQ … ของ MAC สำรองให้เลย") before the Mac wipe. **claude-home** 1.77 GB, md5 `50b14e71…`: all of `~/.claude` minus plugins/cache (every transcript; the symlinked config/skills/memory live in Agents-Core / Agents-Memory git). **MoonieXHQ-code** 0.92 GB, md5 `19a45797…`: thin bundles of the 10 repos with unpushed branches (prerequisites on their remotes; ClaudeSign's remotes are `mooniex`/`upstream`, not `origin`), 13 stash patches (ClaudeFlow stash0 alone is 886 MB with untracked files), dirty patches, untracked files; **restore-tested** (downloaded, extracted, Agents-Core + ClaudeSign bundles verify, stash patch applies). **MoonieXHQ-data** 2.87 GB, md5 `8625c45b…`: gitignored data — Agents/Core state (tasks.db etc. plus consistent `sqlite3 .backup` copies under `_extra/sqlite`) + output, ComfyRunpod studio/data, WebDesign/archive, CookierunBot shots/vision, Work/, UNKNOWN/. Regenerable dirs (node_modules, .venv, .next, worktree checkouts, ClaudeSign/.tmp) skipped. **Secrets never went to Drive:** `.env*`, certs, `~/.ssh`, `~/.config/mooniex`, `~/.claude.json`, launchd plists, dotfiles and shell history are in `contabo:/opt/MoonieXHQ/Archive/mac-secrets-20260924/` (root 0600, sha256 checked both ends). The broken `Mac-Reinstall-2026-09-24-MoonieXHQ-code.PARTIAL-DO-NOT-USE-truncated-859MB.tar` `1vaZ9ywNjgjxs_VCUyEAGzLnx7-lL5C-E` was trashed on the CEO's OK ("ลบทิ้ง"), see the field note. **Photos:** `Mac-Reinstall-2026-09-24-Photos-p00-library.tar` (library database + resources, derivatives/caches skipped) and `-p01`…`-p19.tar` (the 8,792 originals in ≤3 GB parts, sorted by path) — 20 tars, 52.76 GB, 11,222 files, every one md5-checked by id, 0 skipped, 0 changed; `Photos.sqlite` was last written 03:48, before the upload, and the Photos app was closed. It is the CEO's iPhone camera roll 2021-01-15…2026-07-09 (8,654 items: 7,931 photos, 723 videos; screenshots, bank slips, a passport page — treat as private). iCloud Photos was OFF on this Mac, so this was the only copy the Mac held. Restore: download all 20, `tar xf` each into `~/Pictures/`, open the library in Photos. Ids per part in `~/.claude/logs/drive-archive.log`. |
| `BACKUP/Mac-Reinstall-2026-09-25-iCloudLeftovers-*` (BACKUP root) | p01 `12qrIIjmUeIB0n_Lye12h-i51Ba1ePjEi` · p02 `1oWLinIEHnVSQgpv9SSOWzIcdGOO79MzL` · p03 `10JjQvCISeeWuCVmPApOkcPx1MDj_nmer` · p04 `1pJODmO1AlDNde3hyh9zTL1iOHvUZnuKs` · p05 `1xxBUjDbv1pfMZsVAoaspAKYa-HIJ9bTS` · p06 `1EzRRV8RG6J3awW4je2IbAS1vGdqWLxcG` · p07 `1C3CR-tiwU5WnLOz_VKE9723M8MtcmQXw` · p08 `183Oi3Zxfygy8-wsdbz6rjNUmW3iT7xbV` · p09 (raw .mov) `1JLxWnny9i1hZpqyHGjHuoiEkW4M9kPET` | NEW 2026-09-25, CEO in chat ("สำรองด้วย ระหว่างสำรองลบ ข้อมูลที่ยืนยันได้ว่าสำรองแล้ว ออกให้เลยเป็นระยะ ๆ"). The Mac's **orphaned iCloud Drive store** `~/Library/Application Support/CloudDocs/session/i` (1,050 files / 43.3 GB, not in client.db, invisible in Finder). Files whose md5 was already on Drive were not re-uploaded; the other 491 went up as p01–p08 (490 files, 19.65 GiB, tars with `.manifest.json`, size+md5 read back by id) plus **p09 = one 7.0 GB .mov uploaded raw, not tarred** (`Mac-Reinstall-2026-09-25-iCloudLeftovers-p09-f786.mov`, md5 `edbd272a…`; the disk was too full to spool a tar). Proven media went to the Trash and the CEO emptied it; the ~15 **documents were backed up but left on the Mac** for the CEO to review himself. Per-part ids, md5 and file counts in `~/.claude/logs/drive-archive.log`. |
| `BACKUP/CookieRun Backup/colab_packs` | `1dHtISY1PRVyT5tEP4kr3SqK7zIAJFjpT` | Created 2026-09-18 by rclone, CEO-approved in chat ("เครื่องว่างแล้วลุยเลย", answering a request that named this destination and its size). **Derived working data, not an archive** — the Cookie Run IDM training corpus packed into `.npz` shards (`x` uint8 80x192 frames, `y` jump/slide labels, `t` timestamps) so Colab can read it; Colab cannot reach winbox, which is the only reason these bytes are on Drive at all. First upload 2026-09-18: 799,300 frames, 0 skipped, **47 shards / 11.45 GiB**, `--transfers 1 --drive-chunk-size 64M` (the bot was playing), `rclone check --one-way` → **0 differences**. Every shard is re-creatable from `BACKUP/CookieRun Backup/play_rec` with `windows/cookierun_pack_for_colab.py`, so **deleting this folder costs a repack, not data** — unlike its sibling folders, whose retention rules must not be read onto it. Gate row recorded in `mooniex-agents/docs/ops/drive-gate-row-colab-packs.md`; it still needs mirroring into `org:playbooks/drive-archive-gate.md` **from the Mac**, because Contabo's wiki is an rsync snapshot and a write there is overwritten by the next sync. |
| `YT: ILAG/THE SHADOW BELOW (Topview Wan3 Challenge 2026)` (was `รอตั้งชื่อ (…)` until 2026-09-27) | `1fdS2YrDWrEF_trd4YzgoyxOBsH3e2oon` | **2026-09-27:** + `Poster` `1eKjQzM3i5h7og7kQv_IOBt9nEcXYUENt` (covers A-D) and `Meta (TopView)` `1k-XPcQrNyEt7aPCh5urJcw_soKaBwqmY` (the challenge watermark), both mirroring Sorry, Sir; the CEO puts his final export in `Final Draft`. Created 2026-09-24, CEO in chat: "Create New Project Folder ใน google Drive ไว้ข้างๆ Do not disturb + Sorry sir ... สร้าง Path Folder ตามกฏ และสร้างเลียนแบบ Sorry Sir + DND ได้ ... ชื่อเรื่องยังไม่มี ใส่ {รอตั้งชื่อ} (Topview Wan3 Challenge 2026)". The third ILAG film: the alien-ocean trailer for the TopView Wan3 Challenge (submit by 28 Sep 06:59 Thai). Rename in place once the title exists. Same branch rules; `logs.txt` `1asL3Woa5f1Lz3qhdHHTRrB-krpSRXDBY`. Children: `All Scene` `1LTme3KAdrsQgYv_F6J7pf9cq8BYp7NPD`, `Element` `1AglGrsH_4PXPYXuRog9Gkfbjaa6gYNYX` (→ `Character` `1IXrrVe0WcdSNVjFxQHh5APm3Sr-8NsXa`, `Location` `1mrnHtqYNcqUa5lyw_vVxxh0tvu-CJf71`, `Prop` `1FUwd7qPAsBtrVjFxoOZpcHlbnK1fkjPf`: the ChatGPT reference images, filed by their name prefix), `Soundtrack` `1eETTWwzOY3u5z_mcmhv4Ln-NsuuOdmVD`, `Final Draft` `1NkLTYnK4kRCZbeaZePLTO4hp0LihZDNP`, `Previz` `1UAxdGydQWpV7-tb9vcEoRj3Ue_EKN4bp` (2026-09-25, mirrors Sorry, Sir's Previz/: the H3 360p previz takes), `StoryBoard` Doc `1H9S-CG0YFunegyIctWrJSyM68b-xq2tGd0_dML4NEC0` (a snapshot; the living copy is Agents-Core `docs/promo/topview-trailer/`). |
| `YT: ILAG/The Old Telling EP1 Orpheus` | `1BZXkoq3w53FVJ0p6OPXXCEdlfaon4fgm` | Created 2026-10-11 on the CEO's approval in chat (path + sub-folders named by him). Episode 1 (Orpheus) of the series «The Old Telling by ILAG Studio». YT: ILAG branch rules apply. |
| `YT: ILAG/The Old Telling EP1 Orpheus/logs.txt` | `1UjUq_FKXISaJg96nuKTFwu9512GQxrqH` | Append-only, 9-field contract. First line = project creation. Actor `AI:cmo-f76492bf`. |
| `YT: ILAG/The Old Telling EP1 Orpheus/All Scene` | `1p7HWMrUtrlG8nV28E9T9AWP7wJy2cvVD` | Footage split per ACT, not per scene (CEO tree 2026-10-11). |
| `YT: ILAG/The Old Telling EP1 Orpheus/All Scene/ACT1` | `1fFBIi6SeAjL1o3ZELU6Md1Xg6rnCtJYI` | ACT 1 takes, named `ACT1_<shot>.mp4`; superseded takes `_v1`, `_v2`, the current one has no suffix. |
| `YT: ILAG/The Old Telling EP1 Orpheus/All Scene/ACT2` | `17KVu6a-0UBW-w90GjE-4TTfkXpRzW0Eo` | ACT 2 takes, named `ACT2_<shot>.mp4`; superseded takes `_v1`, `_v2`, the current one has no suffix. |
| `YT: ILAG/The Old Telling EP1 Orpheus/All Scene/ACT3` | `1XOJe1QlIPvmE25IYgRxrBqVg6yjdDcgf` | ACT 3 takes, named `ACT3_<shot>.mp4`; superseded takes `_v1`, `_v2`, the current one has no suffix. |
| `YT: ILAG/The Old Telling EP1 Orpheus/All Scene/ACT4` | `1SXtSBj4E5SBN0SACU0Jj9yPMVH3q6lgZ` | ACT 4 takes, named `ACT4_<shot>.mp4`; superseded takes `_v1`, `_v2`, the current one has no suffix. |
| `YT: ILAG/The Old Telling EP1 Orpheus/All Scene/ACT5` | `1Belf0k5BT_4Ym9db0QHzo2cAdqmrxF6z` | ACT 5 takes, named `ACT5_<shot>.mp4`; superseded takes `_v1`, `_v2`, the current one has no suffix. |
| `YT: ILAG/The Old Telling EP1 Orpheus/All Scene/ACT6` | `1_8Os3zL4ljWk5qLAkj3um-NeedpoW3sv` | ACT 6 takes, named `ACT6_<shot>.mp4`; superseded takes `_v1`, `_v2`, the current one has no suffix. |
| `YT: ILAG/The Old Telling EP1 Orpheus/Soundtrack` | `1bo9reHXh6P6udHq5PGt_SFDj-iijV5At` | Thai voice files, flat, `TH_` prefix. No sub-folder has been asked for. |
| `YT: ILAG/The Old Telling EP1 Orpheus/Final Draft` | `1_zs6j9UU3UL7VydVtYYBOPKMPER3mUyu` | The CMO's full Thai cuts for CEO review (CEO 2026-10-11: "เอาลง Final Google Drive ได้เลย"). |
| `YT: ILAG/The Valder Collection No.7` (TRASHED) | `1Sh5qcE_NPwsb7QS1Fv-xT2qpNavkRAe1` | Found 2026-09-24 (created 2026-08-20, never mapped). CEO the same day: "โปรเจคเก่า ลบออกได้เลย". Re-listed right before: 3 mp4s, 55.3 MB (`hf_20260819_231613_72417b15…` md5 bd77ac95…, `hf_20260820_113545_8da554d3…` md5 7605d7e4…, `hf_20260820_212856_6ad23888…` md5 3673e189…), found nowhere else under Sorry, Sir or DND by md5. Moved to Drive Trash (restorable until ~2026-10-24), not permanently deleted. |
| `YT: ILAG/Sorry, Sir (The Valder Collection) (Higgsfield Global Film Festival 2026)` | `1eJH1p789LLfufpSgWF47KeHziUxOHxPh` | Renamed 2026-09-24 from `Sorry, Sir (The Valder Collection)` (CEO: add the competition name; id unchanged, RENAME line in its logs.txt). Second ILAG film, in production Sept 2026 (Higgsfield Global Film Festival, deadline 9 Sep). Same branch rules as `Do Not Disturb` — its own `logs.txt` (`1bSH4v-E8PLkUtZVACum_O2nW1_FlsBuW`), append-only, reconcile on entry. Children: `All Scene` `1KMD0xsVe691SSh5eCAWM_QDOJMbzRNyJ` (holds `Fix-1` `1WBk3uts8UaJQwBZuLwWjTFf6mcCMoidc`, every take up to the morning of 2026-09-08 filed under its scene name, and `Fix-2` `1rkCQ5SSZeOvyX-0UZXe3OvBtFhObHrkw`, created 2026-09-08 on the CEO's instruction as the SECOND EDIT — "ฉากที่สร้างในวันนี้จนถึงจบโปรเจคใส่ Fix-2 … เป็นการ Edit ครั้งที่ 2": every clip generated from 2026-09-08 to the end of the project files here and Fix-1 takes nothing new; seeded by moving the five 2026-09-08 clips S14a/S14b/S15b1/S16/S15c out of Fix-1, DECIDE line in logs.txt), `Element` `1AD-nNuvJc_Z25qot7zATWzY2ZZtI_BX3`, `Plates (raw source)` `1GocR7uHiG2VNqjqu42JdbSMvCnSG6QYJ`, `Previz` `1mMSvWzzp4WoQK31N_Th3kPptQ1VkljB2`, `Soundtrack` `1CN5ceI34pxKfAf6b9UkIK1DcgB08BvfC`, `Final Draft` `1YBTampuEPWbwHPzRzlO3PRLtqAqNDa4A`. |
| `Sorry, Sir/Previz` | `1mMSvWzzp4WoQK31N_Th3kPptQ1VkljB2` | Created 2026-09-08 on the CEO's explicit instruction, which also named the path. Holds the grey previz clips fed to the generator as camera/blocking references. Each is named for the SCENE that used it — `S2C-Previz.MP4`, `S2D-Previz.MP4`. When the scene a previz belongs to is not known, the CEO's fallback is a `Unknow` sub-folder here; it does not exist yet because nothing has needed it, and it should only be created when something does. |
| `Sorry, Sir/Meta (Higgsfield)` | `1cV5SkpAd5xrargbiyF4wmL2Y_rEoy6CS` | Created 2026-09-12 by rclone on winbox, CEO-approved in chat ("เอา ใส่ Upload Drive ไว้เลยตั้ง folder ไว้ด้วย"). The branding the festival **requires** on the delivered film. **This film is 16:9 (1280×720), so only the 16:9 pair lives here** (CEO, same day, after the first upload put all four in both folders): `higgsfield_watermark_16_9.png` (3840×2160, `1SCmNdnlTfVMgDt1xxoSx850dk4Zos_wv`) and `higgsfield_packshot_16_9.mov` (ProRes 4444 **with a real alpha channel**, 3840×2160, 9.13s @30, `1hlzWomoKIb70EyTXr2k-1yIlhXk_Pm4N`). Uploaded from winbox `Downloads` with `rclone copy --transfers 1 --drive-chunk-size 64M`, verified `rclone check --one-way` → 0 differences. The 21:9 pair was trashed from here in the split, logged with an `EXCEPTION:` note per the branch's no-delete rule. Not footage and not a generation plate, which is why no existing folder fitted. **The 1080p watermarks winbox also holds are deliberately NOT here** — the 4K ones downscale cleanly to a 720p master and there is no reason to ship the smaller pair. |
| `Do Not Disturb/Meta (Higgsfield)` | `1uNBmXIh7RukK4auf2T0juFD_cG9Z9Quq` | Created 2026-09-12, same approval, filled by a **server-side** `rclone copy` from the Sorry, Sir folder (seconds, no second upload), verified `rclone check` → 0 differences. **This film is 21:9 — verified as 1470×630 from its own Final Draft rather than taken on trust — so only the 21:9 pair stays**: `higgsfield_packshot_21_9.mov` (3840×1646, `1zPHdGxOGH370nBoOkPutIY67mA6ca80l`) and `higgsfield_watermark_21_9.png` (5120×2160, `1v2Ga4qJIK_MbVAyFqOIMojW9mAPOpP4h`). The 16:9 pair was trashed here in the same split. **Why the split matters:** giving an editor both ratios invites the wrong one being burned into a delivery, and that is not visible until someone watches the export. |
| `Sorry, Sir/Poster` | `1p1_DwQSG6Z9zyRdJpNFrU9umIDOUsBae` | Created 2026-09-12, CEO approved in chat (he answered "Poster" when asked where the key art should go). Holds the film's key art and the YouTube thumbnail — not footage, not a generation plate, which is why none of the existing folders fitted. First contents: `SorrySir-Poster-A-Lineup-16x9-2K.png` (the fifteen-character line-up outside the museum) and `SorrySir-Poster-B-TheWall-16x9-2K.png` (the empty wall with one small figure), both GPT Image 2.5 Sunburst, 16:9 2K, titles rendered by the model and checked letter by letter. |
| `Desktop Cloud` (root) | `115w-UxOvdmPIc5X8nq_oV42EEsrVMRtR` | Cross-device sync (Desktop/Windows/Drive). Expect duplicates and off-taxonomy files — that's normal. **AI never auto-files in or out — ONE exception, below.** Search/read is fine anytime; delete only on direct CEO command. **EXCEPTION (CEO 2026-08-24): SomPong's video grabber files here automatically.** The CEO was shown the "AI never auto-files here" rule, asked where a clip grabbed from a pasted link should land, and chose this folder over `ALL DRAFT/ASSETS/ALL Assets` and over a new folder — granting the carve-out explicitly. Scope: uploads only, by that one feature, of clips the CEO asked for by sending a link. Nothing else about this folder changes, and the no-delete rule is untouched. Target id lives in `DRIVE_SOMPONG_GRAB_FOLDER_ID`. **Do NOT reuse `DRIVE_VIDEO_PARENT_FOLDER_ID` for this** — that one is `ALL DRAFT/BLACK LIQUIDITY` and is load-bearing for `mooniex-claudeflow/src/video/videodrive.js` and `scripts/higgsfield/gen_loop.py`; repointing it breaks both. (`scripts/video_to_drive.py` was built on it and would have created a `desktop cloud` folder *inside* the BLACK LIQUIDITY channel, beside 53 real clip folders. Caught before it ever ran.) |
| `My Picture & Videos.` (root) | `1Fwir7lXpgRmMjU6hbynI-4BsQH92L6wy` | Personal photos/videos — memories, family, travel. Very personal. File by month (e.g. `2026-08/`) so timeline browsing works. **EXCEPTION (CEO 2026-09-10): SomPong's family-group archive files here automatically.** The CEO asked SomPong to keep every photo/video/file sent in the family LINE group "เอาไว้เป็นความทรงจำ" and approved both carve-outs explicitly: uploads happen without asking each time (Rule 1), and the `YYYY-MM` month folder is created by the filer when the month turns (Rule 3). Scope: uploads only, by that one feature, into `YYYY-MM/` only. Nothing else about this folder changes and the no-delete rule is untouched. Names: `(sender) (D-M-YYYY) (HHMM) <lineMessageId><ext>`. The credential lives in a second broker (`runners/drive_photo_broker.py`, `DRIVE_PHOTO_BROKER_FOLDER_ID`) locked to THIS folder id — the claudeflow container never holds it and cannot reach it; it only drops files in an outbox on disk. Do NOT repoint `DRIVE_BROKER_FOLDER_ID` (that one is `Desktop Cloud`, for the video grabber). Design: `mooniex-agents/docs/design/sompong-photos.md`, wiki `mooniex:projects/sompong-line.md` F2. |
| `SomPong Share` (root) | `1Qn7B0e6Pa7y8gS5bjUfs-f5ewMIERUsR` | NEW 2026-09-26. Path and definition from the CEO: "root/SomPong Share/{SomPong เอาไฟล์มาใส่ไว้ที่นี่ได้ก่อนแชร์}", created on his "อนุมัติทั้ง 2" (session cto-aa2e4242, bridge `create_folder`). The one folder the EA shares files out of Drive from, as anyone-with-the-link view links posted in LINE. Only the CEO may ask for a share. Reached through a broker locked to this id; the EA holds no Drive token. |
| `MoonieX-Advisor-Bridge` (root) | `1q3xQPdHTf2gcGq6Cy95I5D9QcHqEl_89` | NEW 2026-12-30 (`#135`, owner_only, NOT inside `SomPong Share/`). Two-way data-only bridge between External Advisor (จจ / Jorjor on `gemini.google.com`) and COS via `tools/advisor_bridge.py`. Zero sharing links permitted (`drive_privacy` fail-closed). |
| `MoonieX-Advisor-Bridge/to_cos` | `1BfuTQnx8LrQvSK7GW4HK5-gmB0vK6Chu` | Inbound queue from External Advisor (`WAKE_` / `[WAKE]` wakes COS; `SILENT_` / default saves silently). Polled every 60s and archived to `archive/`. |
| `MoonieX-Advisor-Bridge/to_advisor` | `1DT8834o8gdSOeoEfooTyZhoVt5IXv3WZ` | Outbound native Google Docs pushed from `SomPong/work/advisor-outbox` (local copies moved to sibling `advisor-outbox-sent/`). |
| `MoonieX-Advisor-Bridge/org_knowledge` | `1QQPUqdOyqBLyK6wQEkfdoyzrcPfTQnOj` | Shared `owner_only` org context folder for External Advisor; holds `MOONIE_ORG_BRIEF.md` Doc (`17j3LHD-8XPiJ-yVetOsEHPK77cSbzEMXtXsabZW1qPQ`). |
| `MoonieX-Advisor-Bridge/archive` | `1r4v-iTk6PFOW_akdSeHFeYFZzyVpqTZh` | Processed inbound docs moved out of `to_cos/` after local ingest + dedupe. |
| `MoonieX-Advisor-Bridge/org_knowledge/MOONIE_ORG_BRIEF.md` | `17j3LHD-8XPiJ-yVetOsEHPK77cSbzEMXtXsabZW1qPQ` | Native Google Doc (`application/vnd.google-apps.document`), updated in place by `tools/advisor_bridge.py sync-brief` / `push-outbox` with pre/post `owner_only` checks. |

## Field notes
- 2026-10-13 [MISSING] §tree — no folder held builds sent to outside testers; the CEO picked the offered `PROJECT/MOONIEX/Bedrock Builds/` (row + tree line added in 13c41cf4) · evidence: Drive 1Jqme99Pu-Jp5FgqiupeKllWZhwRJFlu1 · status: promoted
- 2026-10-14 [MISSING] §Folder map — a Drive folder name that contains " | " (BL EP61: `BLACK LIQUIDITY [60] | BL EP61 — …`) splits the ID-table row into extra cells unless the pipe is escaped as `\|`; escape it whenever a folder name is quoted inside the table (n=1) · evidence: caf094bd · status: pending
- 2026-11-16 [MISSING] §Folder map — CEO approved (`Q-20261116-0603-73a1`) `ALL DRAFT/BLACK LIQUIDITY/00_PRODUCT_LIBRARY` (`1n9PuChyLcl4_Sh88jvYJLGKHwVGcu5ZK`) with per-product `REFF/` (`1fGrCDweYekZT46g9k1adDOKOctgHjOfj`) and `FOOTAGE/` (`1eeCROOS-Nz2NcMGHNwEbSTGmoSPigzwR`) under `PROD-01_ผ้าปิดตา3D-ตัดแสง100%` (`1hT4mBmBHmlm2v7GiCjp2qu3JHYvpRVaF`), plus the 6-part semantic B-roll naming standard in `ALL DRAFT/AI Assets/BLACK LIQUIDITY (9:16)` (`1vg8j7DY_hPE-X3yyTsp6ZrM8Gf72cfVG`) · evidence: Q-20261116-0603-73a1, Q-20261116-0708-33ff → §Folder tree, §Folder map · status: promoted
- 2026-12-06 [MISSING] §Folder tree, §Folder map — backfilled all missing `ALL DRAFT/YT: คลิปจีน` (@JadeTally) folders (`EP05 ประมูลลับใต้ดิน` `1oZlMCv1SYEH44B3a6r7lEKY6WuuDzmaO`, `EP06 ศึกตัดสินหอประมูลร้อยปี` `1Sxoslcvn3ed8IgGrm1WEzqYEsEsf6Rin`, `EP01-06 ลูกคิดประเมินฟ้า (เต็มเรื่อง)` `1ImsWOjWrFGFqrDFhAsGIIIbFt3xA_1du`) plus Series #2 `EP01 มหาศึกคืนบัลลังก์สุริยัน` (`15aoBGlSOzgWYgNEoEU8ZAmcf-9JMazKW`) and `logs.txt` on all 8 EP folders with 100% MD5 verification before reclaiming 33.25 GB on winbox · evidence: ~/.claude/logs/drive-archive.log, Q-20261206-0806-a941 · status: promoted
- 2026-12-17 [MISSING] §Folder map — CEO approved (`Q-20261217-1500-3f68`) `ALL DRAFT/ASSETS/ALL Assets/iOS App Icons` (`1K-_F6j-2MobWCBYL9F8aBWiLu7thUmPD`, under `ALL Assets` `1GGow7ah2IGPymXC1Tz31Aqifdsi8NGNm`) + local HQ `Assets/MoonieX/IOSAppIcons` for shared dated official `512×512` iOS App Store icons (`(<AppName>-iOS-512)_(DD-MM-YYYY).jpg`, 15/15 objects MD5-verified) with 30-day freshness checks · evidence: Q-20261217-1500-3f68, Drive 1K-_F6j-2MobWCBYL9F8aBWiLu7thUmPD → §Folder tree, §Folder map · status: promoted
- 2026-12-18 [MISSING] §Folder tree, §Folder map — CEO approved (`Q-20261217-1807-91ac`) creating `BLACK LIQUIDITY [75]` (`1j3sBbW6gAXVfBVCTpC1G5snJkf7-AS25`) and `BLACK LIQUIDITY [Tutorial 01..03]` (`1nRAxsieWAINNhoQ_GiJCYlgOvof_-f5_`, `1RKEPPZ92VagIWDpoaCDXOo9XLv69-OJz`, `1vAmgcs7baOdWBORCVHeItpEbwBGWN4lr`) under `ALL DRAFT/BLACK LIQUIDITY` (`1nH2aZ6B8wuI9KoxMSS4hAk77cGq0Z1WY`), archiving 34/34 MD5-verified objects (`Finals/`, `Audio/`, `Edit Kit/`) before clearing 2.21 GB of local `Work/BL-*` directories (`91% -> 83%` Mac disk) · evidence: Q-20261217-1807-91ac, ~/.claude/logs/drive-archive.log → §Folder tree, §Folder map · status: promoted
- 2026-12-18 [MISSING] §Folder tree, §Folder map — CEO approved (`Q-20261217-2131-160d`) creating `BLACK LIQUIDITY [76] | BL ตรุษจีนทองต้องขึ้น? ระวังขาใหญ่ทุบพอร์ตแตก! (18 Dec 2026)` (`1YVyY8mVc3mq9WbxltSITE2fStFkrSPEF`) under `ALL DRAFT/BLACK LIQUIDITY` (`1nH2aZ6B8wuI9KoxMSS4hAk77cGq0Z1WY`), archiving 20/20 MD5-verified objects (`Finals/`, `Audio/`, `Edit Kit/`) before clearing 745 MB across Mac & Contabo `Work/BL-EP76` · evidence: Q-20261217-2131-160d, ~/.claude/logs/drive-archive.log → §Folder tree, §Folder map · status: promoted
- 2026-12-18 [MISSING] §Folder tree, §Folder map — CEO approved (`Q-20261218-0706-eac2`) creating `BLACK LIQUIDITY [77]` (`1CDe_Gw_0paao-SoxdTo26w0Cp25zTlK2`, `18 Dec 2026`) and `BLACK LIQUIDITY [78]` (`1AotG6ZBtiE2JJ-KVnV3yqxdNTb9IePSV`, `19 Dec 2026`) under `ALL DRAFT/BLACK LIQUIDITY` (`1nH2aZ6B8wuI9KoxMSS4hAk77cGq0Z1WY`), archiving 42/42 MD5-verified objects (`Finals/`, `Audio/`, `Edit Kit/`) before clearing local `Work/BL-EP77` & `Work/BL-EP78` · evidence: Q-20261218-0706-eac2, ~/.claude/logs/drive-archive.log → §Folder tree, §Folder map · status: promoted
- 2026-12-23 [MISSING] skill reference images that are not in git had no second copy; Drive home BACKUP/MoonieX HQ/skill-reference-images/<skill>/ added (CEO ruling) · evidence: Q-20261222-2118-53c8 · status: promoted
- 2026-12-23 [MISSING] skill-reference-images row lacked the MYPASAKON_Cut sub-folder (2 files) · evidence: Q-20261222-2118-53c8 · status: promoted
- 2026-12-31 [MISSING] §Folder tree, §Folder map — `ALL DRAFT/ASSETS/Dot Raw Staging` and its 4 sub-folders created; sharing is set on `ALL DRAFT/ASSETS`, not on the children (a child refuses it, HTTP 403) · evidence: Q-20261231-0602-8264, RUN-20261231-0716-e535 · status: promoted
