---
name: CMO_Procedure_LeadMagnet_Ebook
kind: procedure
description: PROCEDURE — Build a 12-page branded Free E-Book PDF (real charts, watermarks, homework + answer key, Rebate & Community QR ads) paired with a 10-slide giveaway Carousel for SomPong Auto-DM. Trigger on /CMO_Procedure_LeadMagnet_Ebook, "ทำ Ebook", "ทำ E-Book", "แจก Ebook", "สร้าง EBook ฟรี", "Lead Magnet PDF". Not for video cuts.
owner: CMO
audience: [cxo, worker]
created_by: agent
author: {role: cmo, date: "2026-12-30"}
improved_by: []
aka: []
---

# Free E-Book Lead Magnet & 10-Slide Giveaway Carousel (`0 USD` HTML-to-PDF Workflow)

Input: Channel slug (`mypasakon`, `black_liquidity`, or `+N` active channel), lesson topic (`N` traps/mistakes + `M` counter-techniques), unique Auto-DM keyword (e.g. `ชีททอง1`), and real captured platform/chart screenshots · Output: 12-page print-ready customer `.pdf` (`A4` or `3:4` portrait), 10-slide `1080x1350` (`4:5`) or `1080x1920` (`9:16`) TikTok/Social Carousel `.png` pack, clean `desc.txt`, and `12-page` + `10-slide` full-res QC contact sheets · Tool: `HTML5 + CSS @page + Playwright Chromium` (`Path.resolve().as_uri()`) + `tools/capture_operator.py` + `scripts/check-post-text.sh` + `tools/tiktok_post.py`.

Proven gold-standard prototype: **`MYPASAKON` v3 (`ชีททอง1`, CEO approved `Q-20261230-0351-2247` after `Q-20261229-2246-a947` & `Q-20261230-0122-9087`)**.

## When to invoke / when NOT to

- **Invoke** whenever creating, updating, or auditing a free educational E-Book / Playbook / Cheat-Sheet PDF used as a comment-keyword lead magnet, together with its public teaser Carousel post.
- **Do NOT invoke** for vertical talking-head video editing (`CMO_Procedure_MYPASAKON_Cut`, `CMO_Procedure_BlackLiquidity_Cut`), client video scripts (`CMO_Procedure_ClientScript_Handoff`), or Lakorn episode covers (`CMO_Procedure_ChatGPTImage_LakornCover`).
- **Precondition refusal:** If real captured charts/screenshots for the lesson pages are missing, or if the channel's locked `.ttf` font files are missing locally, **stop and capture/fetch them first** — never ship a teaching E-Book with AI-hallucinated candlesticks or system fallback fonts.

---

## 1 · Brand Typography & Watermark Placement (`ใส่ลายน้ำตรงไหน`)

Every page of the PDF and every slide of the Carousel must carry unmistakable brand ownership so forwarded PDFs and cropped chart screenshots always advertise our channel:

| Zone | Exact Placement & Opacity | Channel Font & Visual Lock | Why |
|---|---|---|---|
| **1. Top Brand Header (`ทุกหน้า / ทุกสไลด์`)** | Top-left (`x=56px, y=44px`), `100%` opacity + `2px` accent rule bar (`#E4C68B` gold on `MYPASAKON`; `#E50914` crimson on `BLACK LIQUIDITY`) + page badge (`02 / 12`) top-right | **`MYPASAKON`:** `Sacramento-Regular.ttf` cursive `MyPasakon` + `Kanit` (`400–800`) on `#191410` / `#FFF9ED`. **`BLACK LIQUIDITY`:** circular `BLACK LIQUIDITY` badge + `Chakra Petch` + `Kanit` on `#0A0A0C`. | Locks instant visual recall from the first glance (`Q-20261230-0122-9087`). |
| **2. In-Chart Subtle Watermark (`ลายน้ำในกรอบกราฟจริง`)** | Inside every real `TradingView` / `MT5` chart container, anchored in **empty dark/light negative space** (typically bottom-right or top-left clear of candlesticks, wicks, and the right-hand price axis) at **`18%–22%` opacity** (e.g. `MyPasakon · MoonieX Study` or `@black_liquidity`) | Same locked channel signature font, semi-transparent pill or crisp vector text with zero overlap on price candles or annotations | Readers frequently screenshot single chart lessons or cheat-sheet matrices to share in chat groups; in-chart watermarks keep attribution intact without obscuring price action. |
| **3. Bottom Running Footer (`ท้ายหน้า PDF`)** | Bottom bar (`height 36px`), `70%` opacity: left = E-Book title, right = `เพื่อการศึกษาเท่านั้น · MoonieX Community` | `Kanit` `400/500`, `11pt`, subtle divider line above | Frames every page like an institutional western research playbook and carries compliance context on every spread. |

---

## 2 · Real Captures vs AI Images — What Is Suitable Where (`ต้องใช้ภาพจริงใช่ไหม แบบไหนเหมาะสม`)

Teaching credibility depends on real market evidence (`CEO ruling Q-20261230-0122-9087: "การสอนควรเอามาจากกราฟจริงที่แคปมาจริงๆ จาก TradingView ดีกว่านะ คนดูจะได้เห็นภาพจริงๆ เลย ไม่ใช่แท่งเทียนจาก AI"`):

| Page / Asset Type | Required Image Source | Suitable Format & Censor Rules | Forbidden |
|---|---|---|---|
| **Core Teaching Lessons, Trap Breakdowns, Spread Proofs & Homework Problems (Pages 2–7, 9)** | **100% Real Captured Screens** (`TradingView` `XAUUSD` / `FX` / `Crypto`, `MT5 Bid/Ask` terminal, or real regulator registries via `tools/capture_operator.py` / `CMO_Procedure_RealFootageCapture`) | Crisp PNG capture (`>= 1400px` wide) overlaid with clean HTML/SVG callout boxes, Liquidity Sweep zones, Entry/SL lines, and our `18–22%` in-chart watermark. Censor 100% of personal account numbers, third-party usernames, ads, and non-partner broker promos. | AI-generated candlestick charts (AI invents impossible wicks, fake price scales, and garbled tickers that destroy trader trust). |
| **Cover Art, Section Dividers & Atmospheric Metaphors (Pages 1, 12 & Slide 1 BG)** | **`0 USD` AI `No-Text` 3D Art Plates** (`image-generator` Nano Banana) or dark studio photography | High-contrast 3:4 luxury `no-text` plates (e.g. gold bullion vault, institutional desk, dark obsidian glass) with all Thai/English typography rendered in HTML/CSS on top (`CMO_Standard_ChannelVisualKit`). | Baking any Thai or English words inside the AI image generator prompt. |
| **Concept Diagrams & Risk/Lot Tables (Pages 2, 6, 8)** | **Deterministic HTML/CSS Tables & Inline SVG Schematics** paired beside real charts | Clean schematic vector diagram (e.g. idealised Sweep & Reclaim pattern) placed as a small inset *next to* the real TradingView chart so beginners grasp the shape first and immediately verify it on real candles. | Standalone fake AI infographics with unreadable numbers. |

---

## 3 · Locked 12-Page Free E-Book Content Anatomy (`เนื้อหามีอะไรบ้าง`)

Every MoonieX free E-Book teaches a complete, self-contained skill (`สอนจริง + มีการบ้าน + มีเฉลยท้ายเล่ม + มีโฆษณาท้ายเล่ม`):

1. **Page 1 — Theatrical Brand Cover:** Channel brand signature (`Sacramento` / `Chakra Petch`), 3D `no-text` hero plate, concrete numeric hook (`5 อันดับ... + 3 เทคนิค...`), and subtitle naming the real-chart workbook inside.
2. **Page 2 — Big-Picture Mechanism (`บทปูพื้นกลไกตลาดบนกราฟจริง`):** One real `TradingView` overview chart explaining *why* the problem happens (e.g. Institutional Liquidity Cycle: Accumulation -> Retail Stop Hunt -> Real Trend).
3. **Pages 3–5 — The Core Traps / Mistakes (`ผ่าจุดพลาดจริงบนกราฟจริง`):** `5` concrete mistakes mapped onto real `TradingView` / `MT5` screenshots (`1–2` traps per page), each showing `จุดที่รายย่อยโดนกวาด` (red) vs `สิ่งที่เกิดขึ้นจริงในตลาด` (gold/green).
4. **Page 6 — Counter-Techniques & Entry Rules (`เทคนิคแก้มือทีละขั้น`):** `3` actionable rules on a real chart with exact invalidation / Stop-Loss placement and `Risk:Reward` criteria.
5. **Page 7 — Real-Chart Homework (`การบ้านฝึกทำจริง 3 ข้อ`):** Three practical exercises using real captured chart crops and a capital/risk scenario (e.g. identify the sweep zone, decide wait-vs-enter, and compute exact `Lot` size for `1%` risk). Do **not** print answers on this page; point readers to Page 9.
6. **Page 8 — Saveable Cheat-Sheet Matrix & Pre-Trade Checklist (`ตารางคำนวณข้างจอ`):** Ready-to-use reference table (e.g. Portfolio Equity vs Stop-Loss distance -> exact `Lot` size) + `5-point Pre-Trade Checklist`.
7. **Page 9 — Step-by-Step Back-of-Book Answer Key (`เฉลยการบ้านละเอียดท้ายเล่ม`):** Full worked solutions and formulas for all `3` homework problems so readers can self-grade immediately.
8. **Page 10 — Sponsor Ad 1: `XM & Exness Auto-Rebate` (`หน้าโฆษณารับรีเบต + QR Code`):** Explains automatic spread cashback on every winning and losing trade for new and existing `XM` & `Exness` accounts, directs to **`LINE Official: @mooniex`**, and displays a **live-verified High-ECC QR Code**. (Zero `%` or `$` per-lot rebate numbers — `CARE_Rules_MoonieX`.)
9. **Page 11 — Sponsor Ad 2: `MoonieX Community` (`หน้าโฆษณากลุ่มคอมมูนิตี้ + QR Code`):** Invites readers into the free `MoonieX` trader community & indicator/study room with a **live-verified High-ECC QR Code**.
10. **Page 12 — Brand Back Cover & Educational Disclaimer:** Closing takeaway rule, channel signature, and full educational risk disclaimer (`เนื้อหาจัดทำเพื่อการศึกษาเท่านั้น ไม่ใช่คำแนะนำหรือการชักชวนลงทุน`).

---

## 4 · 10-Slide Public Carousel Pairing & `SomPong` Auto-DM Loop

The public TikTok / Facebook / IG Carousel (`10` slides) exists to deliver instant standalone value while converting readers into 1-on-1 DM leads:

- **Slide 1 (Visual Giveaway Hook — `สำคัญที่สุด`):** Must show **both** the bold numeric problem hook (`5 อันดับ... + 3 เทคนิค...`) **and** a tilted 3D visual mockup of the E-Book cover with a high-contrast gold/crimson badge (`อ่านจบแจกฟรี! E-Book กราฟจริง + การบ้านท้ายเล่ม`) so viewers immediately know why to swipe to Slide 10 (`Q-20261230-0122-9087`).
- **Slides 2–8 (Distilled Real-Chart Teasers):** One crisp trap or counter-technique per slide using real `TradingView`/`MT5` crops, `<= 25` Thai words per slide, locked channel fonts, and top/in-chart brand watermarks.
- **Slide 9 (Homework & Cheat-Sheet Sneak Peek):** Shows a preview crop of the Page 7 Homework & Page 8 Lot Matrix to build desire for the full PDF.
- **Slide 10 (`SomPong` Keyword Trigger CTA):** Displays a real open-spread preview of the actual 12-page PDF alongside one unmistakable keyword box (`คอมเมนต์หรือทักแชทพิมพ์คำว่า "ชีททอง1" รับไฟล์ PDF ฟรีทันที`) — zero URLs and zero QR codes on any public slide.

---

## Steps (Execution & Stop Conditions)

1. **Lock Fonts, Brand Tokens & Keyword:** Verify local `.ttf` files (`Sacramento-Regular.ttf` + `Kanit` for `MYPASAKON`; `Chakra Petch` + `Kanit` for `BLACK LIQUIDITY`), confirm the unique keyword has no collision with active campaigns, and confirm target `LINE @mooniex` + `MoonieX Community` URLs for the private PDF's Page 10–11 QR codes.
2. **Capture & Censor Real Charts (`0 USD`):** Capture real `TradingView` / `MT5` frames via `tools/capture_operator.py` (or verified real chart archive), censor personal/third-party identifiers (`CMO_Procedure_RealFootageCapture`), and verify resolution by eye. *Stop if any teaching chart is AI-generated or uncensored.*
3. **Generate High-ECC QR PNGs & Local `file://` HTML:** Generate Page 10 (`@mooniex`) and Page 11 (`MoonieX Community`) QR codes with `segno` (`error="h"`, high contrast dark-on-white quiet zone), embed all fonts and images via `Path.resolve().as_uri()` (`file://`), and render both `ebook_12pages.pdf` (plus per-page PNGs) and `carousel_01..10.png` via Playwright Chromium.
4. **Run Deterministic Gates (Fail-Closed):**
   - **Text & Human-Voice Gate:** Run `bash scripts/check-post-text.sh --mode social` on the HTML text strings and `desc.txt` (zero banned glyphs `· — – … “ ” ‘ ’ × →`, zero raw backticks, zero broken Thai words, max `4` TikTok hashtags in `desc.txt` per `CMO_Rules_TikTok_Hashtags`).
   - **Live QR Decode Gate:** Run `cv2.QRCodeDetector().detectAndDecode()` (or `pyzbar`) directly on the **rendered Page 10 and Page 11 PNGs** (not the raw QR snippet) and assert `100%` exact URL decode. *Stop if either rendered page fails QR decode.*
   - **Full-Res Eye-QC:** Build `12-page` and `10-slide` contact sheets and inspect every page/slide at readable resolution for text clipping, watermark collision with candles, or Thai line-wrap breaks.
5. **Archive to Drive (`owner_only` + MD5) & Raise Review Card:** Upload the `.pdf`, `.tar.gz` slide pack, `desc.txt`, build script, and QC sheets to Google Drive `Work-Archive` (`CXO_Rules_GDrive_Filing` Rule 11 `_vN` versioning + Rule 12 MD5 read-back), then raise one `/run` review card (`tools/ask_run.py ask`) attaching the QC sheets so the CEO inspects both the Carousel and all 12 E-Book pages in one tap.
6. **Post-Approval Delivery:** Once the CEO approves on `/run`:
   - Push the 10-slide Carousel to TikTok Inbox Draft via `tools/tiktok_post.py post-photo --account <slug> --draft` (which auto-raises the `--quiet` Stage 3 `copy_post` card).
   - Hand the approved Drive PDF ID + MD5 + exact keyword (`ชีททอง1`) to `COS` / `CTO` to bind into `SomPong / LuNar` auto-reply delivery.

---

## Rules

1. **HARD — Public Carousel slides and captions carry ZERO external URLs, ZERO partner codes, and ZERO QR codes; Sponsor QR codes live strictly inside Pages 10–11 of the private PDF delivered in 1-on-1 chat.**
   **Why hard:** safety & platform compliance — TikTok suppresses or strikes public photo posts containing off-platform QR codes or affiliate links, and public partner links break the CEO Iron Rule (`2026-12-18 00:24 TH`, `ALL_Rules_HumanVoice` Rule 7).
2. **HARD — Sponsor Ad Page 10 (`XM & Exness Auto-Rebate`) must NEVER state a `%` or `$` per-lot rebate figure.**
   **Why hard:** compliance & broker rules — quoting public/printed rebate percentages violates `CARE_Rules_MoonieX` §1 and Thai derivatives-solicitation guardrails; describe the benefit as automatic spread cashback on every trade and route inquiries to `LINE Official: @mooniex`.
3. **HARD — Every teaching chart and homework chart (Pages 2–7, 9) must be a real captured market/platform screen, never an AI-generated candlestick image.**
   **Why hard:** scope & brand trust (`CEO ruling Q-20261230-0122-9087`) — traders immediately spot fake AI candles and fabricated price axes, destroying authority.
4. Embed local `.ttf` fonts via `file://` URI (`@font-face`) rather than remote Google Fonts CDN links so headless offline renders never silently drop back to DejaVu/Noto sans.

---

## Verify

```bash
# 1. Human Voice & banned-glyph check on caption + slide copy
bash scripts/check-post-text.sh --mode social <carousel_desc.txt>

# 2. Verify rendered Page 10 & Page 11 Sponsor QR codes actually scan from the final page PNGs
python3 -c '
import cv2
for p in ("page_10.png", "page_11.png"):
    val, _, _ = cv2.QRCodeDetector().detectAndDecode(cv2.imread(p))
    assert val, f"QR decode FAILED on {p}"
    print(p, "QR OK ->", val)
'
```

Done = `12-page` PDF + `10-slide` Carousel pass `check-post-text.sh`, both rendered Sponsor QR pages decode `100%`, Drive `Work-Archive` MD5 matches local bytes, CEO approves the `/run` card, Carousel enters TikTok Draft, and the keyword-to-PDF binding is active in `SomPong`.

## Failure modes seen

- **2026-12-30 (`v1 -> v2`, `Q-20261229-2246-a947`):** Early draft lacked a real multi-page customer PDF behind the keyword and missed the concrete numeric hook (`5 อันดับ + 3 เทคนิค`) on Slide 1 + real inner-spread preview on Slide 10. Fixed by building the real multi-page PDF first and compositing its actual rendered spreads onto Slide 1 and Slide 10.
- **2026-12-30 (`v2 -> v3`, `Q-20261230-0122-9087`):** `v2` used AI illustrative charts, lacked homework + answer key, missed `Sacramento-Regular` locked signature font, and lacked back-of-book Rebate + Community QR ads. Fixed in `v3` (`12` pages: real censored `TradingView`/`MT5` captures, `3` homework problems + Page 9 answer key, Page 10 `@mooniex` Rebate QR + Page 11 Community QR live-decoded, Slide 1 visual giveaway badge); approved on first `v3` review (`Q-20261230-0351-2247`).

## Field notes
