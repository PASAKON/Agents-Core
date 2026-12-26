---
name: CMO_Procedure_TikTok_CTAMotion
kind: procedure
description: PROCEDURE — Add pixel-locked 1080x1920 TikTok CTA animations (Follow +, Comment + live keyword typing, Save bookmark, Share arrow) with SVG ring draw, bouncing pointer arrows and SFX via scripts/tiktok_cta_motion.py. Trigger on /CMO_Procedure_TikTok_CTAMotion, "กดติดตาม motion", "CTA motion", "วงจุดกดติดตาม", "คอมเม้น เซฟ แชร์ motion".
owner: CMO
audience: [cmo, cto, developer, video_editor]
created_by: agent
author: {role: project_head, date: "2026-11-25"}
improved_by: []
aka: [tiktok-cta-motion]
---

# TikTok CTA Motion — Pixel-Locked Ending Animations (`Follow`, `Comment`, `Save`, `Share`)

Input: Any vertical `9:16` (`1080×1920`, `30fps`) HyperFrames TikTok composition (`Black Liquidity`, `MyPasakon`, `Trader Uncut`, `ILAG`, `KhaoHom`) and target ending timestamps · Output: Animated hand-drawn neon SVG rings, bouncing directional arrows, tap-ripple confirmations, live keyword-typing comment box, and synchronized Mass-SFX locked to TikTok's real iPhone viewer UI coordinates · Tool: `scripts/tiktok_cta_motion.py`.

## When to invoke

- Adding closing Call-to-Action motion graphics (`กดติดตาม +`, `กดคอมเมนต์ 💬 + พิมพ์คำว่า "..."`, `กดเซฟเก็บไว้ 🔖`, `กดแชร์ส่งต่อ ↗`) to the ending beat of any `1080×1920` TikTok video.
- Rendering a short ending-only QA preview (`show_tiktok_ghost_ui=True`) so the CEO can verify exact icon alignment inside `/run` before full-episode rendering.

## When NOT to invoke

- Horizontal `16:9` YouTube videos (`CMO_Rules_YouTube_MultiLangAB`) or Facebook `4:5` static posters (`CTO_ILAG_LakornTheme`), whose UI chrome sits in completely different positions.

## Measured iPhone TikTok Viewer Coordinates (`1080×1920` Canvas)

Measured directly against real iPhone TikTok viewer feed captures (`scale = 933 / 1920`, `54.34px` left/right full-screen crop, visible X-band `54..1026px`):

| TikTok UI Control | Exact Center `(x, y)` | Ring Radius | Callout Card Safe Band |
| :--- | :---: | :---: | :--- |
| **Follow (`+` badge / Profile)** | `(955, 1122)` / `(955, 1098)` | `58px` | `left: 84px, width: 736px, top: 1022px` |
| **Like (`♥` heart)** | `(955, 1225)` | `48px` | `left: 84px, width: 736px, top: 1155px` |
| **Comment (`💬` bubble)** | `(955, 1385)` | `50px` | `left: 84px, width: 736px, top: 1255px` (with live typing row) |
| **Save (`🔖` bookmark)** | `(955, 1538)` | `50px` | `left: 84px, width: 736px, top: 1458px` |
| **Share (`↗` arrow)** | `(955, 1692)` | `50px` | `left: 84px, width: 736px, top: 1590px` |

## Steps

1. **Import CSS, JS helpers, and SFX events from `scripts/tiktok_cta_motion.py`.**
   - Inject `get_cta_motion_css()` before `</style>` in the episode's HyperFrames `index.html`.
   - Inject `get_cta_motion_js_helpers(show_tiktok_ghost_ui=False)` into the `<script>` timeline block (`True` only when rendering a standalone `/run` alignment preview; **always `False`** for final TikTok uploads).
   - Append `get_cta_sfx_events(kind, t_start)` into the episode's `EVENTS` list before running `mix_track_with_17sfx`.
   - *Stop if* the composition resolution is not `1080×1920`.

2. **Schedule the ending CTA call(s) on the GSAP timeline (`tl`) to match spoken words.**
   - **Follow CTA** (standard channel close):
     ```javascript
     ctaFollow("cta_fol", 94.00, 99.60, 'กดปุ่ม "+" ติดตามช่องไว้เลย!', 'ไม่พลาดความลับการเงินวงในตอนต่อไป');
     ```
   - **Comment + Keyword Typing CTA** (Rebate / Checklist / Lead magnet):
     ```javascript
     ctaComment("cta_com", 74.50, 83.50, "รีเบท", "รับเรตคืนต้นทุนดีลตรง");
     ```
   - **Save / Share CTA** (Checklist or warning episodes):
     ```javascript
     ctaSave("cta_sav", 88.00, 93.80, 'กดปุ่ม "เซฟ" เก็บกฎเหล็กไว้!', 'เปิดทวนก่อนกดเทรดจริงทุกครั้ง');
     ctaShare("cta_shr", 93.80, 99.50, 'กด "แชร์" เตือนเพื่อนสายเทรด!', 'ส่งต่อให้เพื่อนดูก่อนพอร์ตแตกซ้ำรอย');
     ```
   - *Stop if* two right-rail CTA cards overlap at the exact same timestamp; stagger them sequentially (`3–6s` each) so the viewer's eye tracks one target at a time.

3. **Verify alignment on the iPhone TikTok UI simulation sheet.**
   - Render a sample frame during each CTA window (`tIn + 1.1s`) composited onto the real iPhone TikTok viewer overlay (`media_1795111500115_31325166.jpg`) and inspect with `read_file` to confirm the neon ring wraps cleanly around the target TikTok icon and `left: 84..820px` stays clear of right-rail icons and `x < 54px` edge crop.

## Rules

1. **HARD — Never leave `show_tiktok_ghost_ui=True` enabled on a production MP4 submitted to `tools/mooniex_poster.py`.**
   **Why hard:** irreversible once published — `show_tiktok_ghost_ui=True` draws dashed calibration icons for `/run` previewing where TikTok's chrome is absent; leaving it on a live TikTok post causes double-icon ghosting underneath TikTok's real buttons.

2. Keep every callout card within `x = 84..820px` (`width ≤ 736px`) so iPhone's `54px` full-screen side crop never clips the left border and the `x = 895..1015px` ring zone never collides with the card.

3. On Comment CTAs, always pass the exact Thai/English keyword spoken in the voiceover (`ctaComment(..., "รีเบท", ...)`) so the live typewriter animation reinforces the exact word viewers should type.

## Verify

```bash
/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python -c "import sys; sys.path.insert(0, '/Users/gob/MoonieXHQ/Agents/Core/scripts'); import tiktok_cta_motion as m; assert 'ctaFollow' in m.get_cta_motion_js_helpers() and 'ctaComment' in m.get_cta_motion_js_helpers(); print('OK')"
/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/scripts/skill-lint.py check
```
Done looks like: prints `OK`, and `skill-lint.py check` reports zero errors on `CMO_Procedure_TikTok_CTAMotion`.

## Failure modes seen

- 2026-11-25 — Measuring right-rail icon Y-positions from Creator Analytics view (`ข้อมูลเชิงลึกเพิ่มเติม` banner at bottom) puts every icon `~215px` higher than what real viewers see (`Follow +` at `y=905` instead of `y=1122`). Always calibrate against the real viewer feed screenshot (`เพิ่มความคิดเห็น...` bar below `y=1920`).

## Field notes
