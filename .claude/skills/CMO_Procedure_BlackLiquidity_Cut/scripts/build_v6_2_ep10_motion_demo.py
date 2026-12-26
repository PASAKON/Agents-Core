#!/usr/bin/env python3
"""
process_5_icon_styles_and_render_v6_2_1.py:
  1. Slices all 5 generated 3x3 icon sheets into 45 individual transparent-background 256x256 PNG icons
     in `/Users/gob/MoonieXHQ/Assets/BlackLiquidity/icons-5styles/<style_01..05>/`.
  2. Builds a labeled high-res 5-Style Comparison Board (`BL_5_Icon_Styles_Comparison.jpg`).
  3. Re-renders `EP.10 (V6.2.1 Minimal Motion)` with:
     - 100% True Optical Centering (`display:flex; align-items:center; justify-content:center;`) and
       generous, symmetrical Top/Bottom/Left/Right padding inside `.mm-card` and `.mm-pill` (zero border crowding).
     - ZERO Unicode Emojis (`🎯`, `💥`, `🚀`, `✕` replaced by the real sliced BLACK LIQUIDITY PNG icons!).
"""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, "/Users/gob/MoonieXHQ/Agents/Core/scripts")
import build_bl_v4_lungtep_style as v4

BRAIN_DIR = Path("/Users/gob/.gemini/antigravity/brain/1ec08f78-528c-484f-be60-038384d3be35")
sys.path.insert(0, str(BRAIN_DIR / "scratch"))
import build_v5_batch as b5
import build_v6_1_ep7_chart_hierarchy as v61
import build_v6_2_ep10_motion_demo as v62

ICONS_DIR = Path("/Users/gob/MoonieXHQ/Assets/BlackLiquidity/icons-5styles")
WORK_DIR = Path("/Users/gob/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1-work")
SRC_TEMPLATE_DIR = WORK_DIR / "cut_pilot1_A_v5_58s_pure"

SHEET_FILES = [
    ("style_01_neon_wireframe",         "STYLE 1: Neon Wireframe",         BRAIN_DIR / "icon_sheet_style1_neon_wireframe_1794991705912.jpg"),
    ("style_02_3d_obsidian_ruby",       "STYLE 2: 3D Obsidian & Ruby",     BRAIN_DIR / "icon_sheet_style2_obsidian_ruby_glass_1794991714896.jpg"),
    ("style_03_flat_duotone_geometric", "STYLE 3: Minimal Flat Geometric", BRAIN_DIR / "icon_sheet_style3_flat_duotone_1794991728375.jpg"),
    ("style_04_cyber_hud_tactical",     "STYLE 4: Tactical HUD Stencil",   BRAIN_DIR / "icon_sheet_style4_tactical_hud_1794991741799.jpg"),
    ("style_05_chrome_liquid_metal",    "STYLE 5: Dark Chrome & Red Neon", BRAIN_DIR / "icon_sheet_style5_dark_chrome_red_neon_1794991749233.jpg"),
]

ICON_NAMES = [
    "01_target",
    "02_shield_break",
    "03_blocked_x",
    "04_reversal_arrow",
    "05_vault",
    "06_rebate_coin",
    "07_warning",
    "08_brain_spark",
    "09_padlock",
]


def slice_all_5_styles() -> Path:
    ICONS_DIR.mkdir(parents=True, exist_ok=True)
    cards = []
    for style_id, label, src_path in SHEET_FILES:
        assert src_path.exists(), f"Missing sheet: {src_path}"
        shutil.copy2(src_path, ICONS_DIR / f"{style_id}.jpg")
        im = Image.open(src_path).convert("RGBA")
        w, h = im.size
        out_sub = ICONS_DIR / style_id
        out_sub.mkdir(parents=True, exist_ok=True)

        cw, ch = w // 3, h // 3
        for idx, ic_name in enumerate(ICON_NAMES):
            r, c = idx // 3, idx % 3
            mx, my = int(cw * 0.05), int(ch * 0.05)
            cell = im.crop((c * cw + mx, r * ch + my, (c + 1) * cw - mx, (r + 1) * ch - my))

            arr = np.array(cell).astype(np.float32)
            rgb_max = np.max(arr[:, :, :3], axis=2)
            alpha = np.clip((rgb_max - 10.0) / 26.0, 0.0, 1.0)
            arr[:, :, 3] = alpha * 255.0
            rgba_out = Image.fromarray(arr.astype(np.uint8), "RGBA")

            bbox = rgba_out.getbbox()
            cropped = rgba_out.crop(bbox) if bbox else rgba_out
            sq = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
            cropped.thumbnail((220, 220), Image.Resampling.LANCZOS)
            sq.paste(cropped, ((256 - cropped.width) // 2, (256 - cropped.height) // 2), cropped)
            sq.save(out_sub / f"{ic_name}.png")

        # Build a 640x700 preview card for the 5-Style Comparison Board
        card = Image.new("RGB", (640, 700), (10, 12, 16))
        d = ImageDraw.Draw(card)
        d.rectangle([0, 0, 639, 699], outline=(255, 45, 64), width=3)
        d.rectangle([0, 0, 639, 64], fill=(224, 32, 47))
        try:
            fnt = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 28)
        except Exception:
            fnt = ImageFont.load_default()
        d.text((22, 16), label, fill=(255, 255, 255), font=fnt)
        thumb = Image.open(src_path).convert("RGB").resize((616, 616), Image.Resampling.LANCZOS)
        card.paste(thumb, (12, 74))
        cards.append(card)
        print(f"[SLICED] {style_id}: 9 transparent PNG icons saved to {out_sub}", flush=True)

    # Arrange the 5 cards into a 3x2 showcase board (1980 x 1460)
    board = Image.new("RGB", (3 * 640 + 4 * 15, 2 * 700 + 3 * 15), (5, 6, 8))
    for i, c_im in enumerate(cards):
        col, row = i % 3, i // 3
        x = 15 + col * (640 + 15)
        y = 15 + row * (700 + 15)
        board.paste(c_im, (x, y))

    # In the 6th cell (bottom-right), place a legend of the 9 icon slots
    leg = Image.new("RGB", (640, 700), (12, 14, 20))
    dl = ImageDraw.Draw(leg)
    dl.rectangle([0, 0, 639, 699], outline=(244, 223, 20), width=3)
    dl.rectangle([0, 0, 639, 64], fill=(30, 34, 44))
    try:
        f_hd = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 26)
        f_bd = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 23)
    except Exception:
        f_hd = ImageFont.load_default()
        f_bd = f_hd
    dl.text((22, 18), "9 CORE ICONS IN EACH 3x3 PACK", fill=(244, 223, 20), font=f_hd)
    lines = [
        "[1] Crosshair Target   (Stop-Loss Target)",
        "[2] Shattered Shield   (Stop-Loss Broken!)",
        "[3] Blocked X-Mark     (A-Book Rejected)",
        "[4] Bullish Surge      (Instant Reversal)",
        "[5] Broker Vault       (B-Book Dealing Desk)",
        "[6] Cashback Coin      (Rebate Return)",
        "[7] Warning Triangle   (Spread Widening)",
        "[8] Brain + Spark      (Cortisol / Tilt)",
        "[9] Security Padlock   (Survival Rule Lock)",
    ]
    for idx, ln in enumerate(lines):
        dl.text((28, 96 + idx * 62), ln, fill=(235, 240, 245), font=f_bd)
    board.paste(leg, (15 + 2 * (640 + 15), 15 + 1 * (700 + 15)))

    comp_path = BRAIN_DIR / "BL_5_Icon_Styles_Comparison.jpg"
    board.save(comp_path, quality=93)
    shutil.copy2(comp_path, ICONS_DIR / "BL_5_Icon_Styles_Comparison.jpg")
    print(f"[BOARD] Saved {comp_path} ({comp_path.stat().st_size:,} bytes)", flush=True)
    return comp_path


def icon_data_uri(style_id: str, icon_name: str) -> str:
    p = ICONS_DIR / style_id / f"{icon_name}.png"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def build_v6_2_1_centered_custom_icons() -> None:
    """Re-render EP.10 (V6.2.1 Minimal Motion) with:
       - True Optical Centering & Equal Top/Bottom/Left/Right Padding inside every box/pill
       - Official Locked BLACK LIQUIDITY Icon Pack: STYLE 1 (Neon Wireframe, CEO Q-20261118-0857-cd08)
    """
    ic_block   = icon_data_uri("style_01_neon_wireframe", "03_blocked_x")
    ic_target  = icon_data_uri("style_01_neon_wireframe", "01_target")
    ic_shatter = icon_data_uri("style_01_neon_wireframe", "02_shield_break")
    ic_up      = icon_data_uri("style_01_neon_wireframe", "04_reversal_arrow")
    ic_warn    = icon_data_uri("style_01_neon_wireframe", "07_warning")
    ic_coin    = icon_data_uri("style_01_neon_wireframe", "06_rebate_coin")

    centered_css = """
      /* ================= V6.2.1 TRUE OPTICAL CENTER & CUSTOM ICON KIT =================
         CEO Ruling (Q-20261118-0829-d794):
         1. Text inside every box/pill must sit in the TRUE optical center with generous,
            symmetrical Top / Bottom / Left / Right padding (never crowded against the border).
         2. Zero Unicode Emojis — use custom BLACK LIQUIDITY brand icons (`img.bl-ic`). */
      .mm-canvas {
        position: absolute;
        left: 90px;
        width: 900px;
        top: 465px;
        height: 710px;
        pointer-events: none;
        opacity: 0;
      }
      .mm-card {
        background: rgba(10, 12, 16, 0.90);
        border: 3px solid rgba(255, 255, 255, 0.22);
        border-radius: 30px;
        /* Generous, balanced Top/Bottom (42px) and Left/Right (48px) padding + flexbox true center */
        padding: 42px 48px !important;
        min-height: 224px;
        display: flex !important;
        flex-direction: column !important;
        align-items: center !important;
        justify-content: center !important;
        text-align: center !important;
         gap: 14px !important;
        box-shadow: 0 24px 60px rgba(0, 0, 0, 0.85);
      }
      .mm-card .lbl {
        font-size: 29px !important;
        font-weight: 600 !important;
        line-height: 1.15 !important;
        color: #D7DCE0 !important;
        margin: 0 !important;
        padding: 0 !important;
        white-space: nowrap !important;
        text-align: center !important;
      }
      .mm-card .val {
        font-size: 62px !important;
        font-weight: 800 !important;
        line-height: 1.05 !important;
        margin: 0 !important;
        padding: 0 !important;
        white-space: nowrap !important;
        text-align: center !important;
      }
      .mm-card.red {
        border-color: var(--neon);
        box-shadow: 0 0 42px rgba(255, 45, 64, 0.35), 0 24px 60px rgba(0, 0, 0, 0.85);
      }
      .mm-card.green {
        border-color: #2EEA7A;
        box-shadow: 0 0 42px rgba(46, 234, 122, 0.32), 0 24px 60px rgba(0, 0, 0, 0.85);
      }
      .mm-pill {
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        gap: 18px !important;
        /* Symmetrical Top/Bottom (22px) and Left/Right (44px) breathing room */
        padding: 22px 44px !important;
        border-radius: 999px !important;
        font-weight: 800 !important;
        font-size: 30px !important;
        line-height: 1.10 !important;
        white-space: nowrap !important;
        text-align: center !important;
      }
      .mm-pill span {
        display: inline-block;
        line-height: 1.10 !important;
        transform: translateY(-1px); /* Optical baseline centering for Thai Kanit */
      }
      img.bl-ic {
        width: 44px;
        height: 44px;
        object-fit: contain;
        display: inline-block;
        flex-shrink: 0;
        filter: drop-shadow(0 2px 8px rgba(0,0,0,0.75));
      }
    """

    centered_js = f"""
      var IC_BLOCK   = "{ic_block}";
      var IC_TARGET  = "{ic_target}";
      var IC_SHATTER = "{ic_shatter}";
      var IC_UP      = "{ic_up}";
      var IC_WARN    = "{ic_warn}";
      var IC_COIN    = "{ic_coin}";

      function minimalMotionBBook(at, out) {{
        var id = "mm_bb_" + (++B);
        var html =
          '<div class="mm-canvas" id="' + id + '">' +
            '<!-- 1. Top Muted A-Book Pill with Custom Blocked Icon (Zero Emoji) -->' +
            '<div id="' + id + '_top" style="position:absolute;left:50%;top:28px;transform:translateX(-50%);opacity:0">' +
              '<div class="mm-pill" style="background:rgba(14,16,22,0.92);border:2.5px dashed rgba(255,255,255,0.28);color:#B0B8C0">' +
                '<img class="bl-ic" id="' + id + '_x" src="' + IC_BLOCK + '" style="opacity:0" />' +
                '<span>ตลาดโลก A-BOOK · ไม่ส่งออก</span>' +
              '</div>' +
            '</div>' +

            '<!-- 2. Center Minimalist Flow Line + Glowing Orb -->' +
            '<svg width="900" height="360" viewBox="0 0 900 360" style="position:absolute;left:0;top:185px;overflow:visible">' +
              '<line x1="335" y1="145" x2="565" y2="145" stroke="rgba(255,255,255,0.16)" stroke-width="8" stroke-linecap="round" />' +
              '<line id="' + id + '_line" x1="335" y1="145" x2="565" y2="145" stroke="#FF2D40" stroke-width="8" stroke-linecap="round" stroke-dasharray="230" stroke-dashoffset="230" filter="drop-shadow(0 0 16px #FF2D40)" />' +
              '<polygon id="' + id + '_arr" points="570,145 544,129 544,161" fill="#FF2D40" opacity="0" filter="drop-shadow(0 0 12px #FF2D40)" />' +
              '<circle id="' + id + '_orb" cx="335" cy="145" r="16" fill="#F4DF14" filter="drop-shadow(0 0 20px #F4DF14)" opacity="0" />' +
            '</svg>' +

            '<!-- 3. Left Node (YOU) & Right Node (B-BOOK) — True Optical Center + Balanced 42x48px Padding -->' +
            '<div class="mm-card red" id="' + id + '_left" style="position:absolute;left:0;top:218px;width:330px;opacity:0">' +
              '<div class="lbl">พอร์ตคุณ</div>' +
              '<div class="val" id="' + id + '_valL" style="color:var(--neon)">-$1,000</div>' +
            '</div>' +

            '<div class="mm-card green" id="' + id + '_right" style="position:absolute;right:0;top:218px;width:330px;opacity:0">' +
              '<div class="lbl">โบรก B-BOOK</div>' +
              '<div class="val" id="' + id + '_valR" style="color:#2EEA7A">+$1,000</div>' +
            '</div>' +

            '<!-- 4. Bottom Minimal Tag with Custom Coin Icon -->' +
            '<div id="' + id + '_tag" style="position:absolute;left:50%;top:518px;transform:translateX(-50%);opacity:0">' +
              '<div class="mm-pill" style="background:rgba(244,223,20,0.14);border:2.5px solid var(--yellow);color:var(--yellow)">' +
                '<img class="bl-ic" src="' + IC_COIN + '" />' +
                '<span>คุณเสียเท่าไหร่ = โบรกได้ 100%</span>' +
              '</div>' +
            '</div>' +
          '</div>';

        var node = el(html);
        stage.appendChild(node);
        show("#" + id, at);
        tl.fromTo("#" + id + "_top",   {{ opacity: 0, y: -20 }}, {{ opacity: 1, y: 0, duration: 0.40, ease: "expo.out" }}, at + 0.10);
        tl.fromTo("#" + id + "_x",     {{ opacity: 0, scale: 1.8 }}, {{ opacity: 1, scale: 1.0, duration: 0.30, ease: "back.out(2.0)" }}, at + 0.65);
        tl.fromTo("#" + id + "_left",  {{ opacity: 0, x: -40, scale: 0.9 }}, {{ opacity: 1, x: 0, scale: 1, duration: 0.45, ease: "back.out(1.6)" }}, at + 1.15);
        tl.fromTo("#" + id + "_line",  {{ strokeDashoffset: 230 }}, {{ strokeDashoffset: 0, duration: 0.55, ease: "power2.inOut" }}, at + 1.60);
        tl.to("#" + id + "_arr",       {{ opacity: 1, duration: 0.2 }}, at + 2.05);
        tl.fromTo("#" + id + "_right", {{ opacity: 0, x: 40, scale: 0.9 }}, {{ opacity: 1, x: 0, scale: 1, duration: 0.45, ease: "back.out(1.6)" }}, at + 2.00);
        tl.fromTo("#" + id + "_orb",   {{ opacity: 1, attr: {{ cx: 335 }} }}, {{ attr: {{ cx: 565 }}, duration: 0.65, ease: "power2.inOut", repeat: 4 }}, at + 2.30);

        tl.fromTo("#" + id + "_valL", {{ scale: 0.85 }}, {{ scale: 1.08, duration: 0.30, yoyo: true, repeat: 1, ease: "back.out(2)" }}, at + 3.20);
        tl.fromTo("#" + id + "_valR", {{ scale: 0.85 }}, {{ scale: 1.08, duration: 0.30, yoyo: true, repeat: 1, ease: "back.out(2)" }}, at + 3.45);
        tl.fromTo("#" + id + "_tag",  {{ opacity: 0, y: 24 }}, {{ opacity: 1, y: 0, duration: 0.45, ease: "expo.out" }}, at + 3.30);

        hide("#" + id, out - 0.18);
      }}

      function minimalMotionStopHunt(at, out) {{
        var id = "mm_sh_" + (++B);
        var html =
          '<div class="mm-canvas" id="' + id + '">' +
            '<!-- Top Floating Status Pill with Custom Icons (Zero Emoji) -->' +
            '<div id="' + id + '_p1" style="position:absolute;left:50%;top:18px;transform:translateX(-50%);opacity:0">' +
              '<div class="mm-pill" style="background:rgba(255,45,64,0.18);border:2.5px solid var(--neon);color:#fff">' +
                '<img class="bl-ic" src="' + IC_WARN + '" />' +
                '<span>ถ่างสเปรด กว้างขึ้น 5 เท่า</span>' +
              '</div>' +
            '</div>' +
            '<div id="' + id + '_p2" style="position:absolute;left:50%;top:18px;transform:translateX(-50%);opacity:0">' +
              '<div class="mm-pill" style="background:rgba(46,234,122,0.18);border:2.5px solid #2EEA7A;color:#2EEA7A">' +
                '<img class="bl-ic" src="' + IC_UP + '" />' +
                '<span>กวาด SL เสร็จ · ดีดกลับทันที!</span>' +
              '</div>' +
            '</div>' +

            '<!-- Pure Minimalist SVG Stage (900 x 560) -->' +
            '<svg width="900" height="560" viewBox="0 0 900 560" style="position:absolute;left:0;top:105px;overflow:visible">' +
              '<line x1="80" y1="275" x2="820" y2="275" stroke="#F4DF14" stroke-width="4" stroke-dasharray="14 10" />' +
              '<text x="90" y="254" fill="#F4DF14" font-family="Kanit" font-weight="800" font-size="30">แนวรับ</text>' +

              '<line id="' + id + '_ask" x1="240" y1="190" x2="650" y2="190" stroke="#38BDF8" stroke-width="3.5" stroke-dasharray="8 6" opacity="0" />' +
              '<line id="' + id + '_bid" x1="240" y1="210" x2="650" y2="210" stroke="#FF2D40" stroke-width="4.5" opacity="0" />' +
              '<text id="' + id + '_bidTxt" x="665" y="344" fill="#FF2D40" font-family="Kanit" font-weight="800" font-size="26" opacity="0">เส้นสเปรดถ่างลงมา</text>' +

              '<g opacity="0.55">' +
                '<line x1="275" y1="145" x2="275" y2="260" stroke="#2EEA7A" stroke-width="5" />' +
                '<rect x="253" y="170" width="44" height="70" rx="6" fill="#2EEA7A" />' +
                '<line x1="365" y1="170" x2="365" y2="270" stroke="#2EEA7A" stroke-width="5" />' +
                '<rect x="343" y="190" width="44" height="65" rx="6" fill="#2EEA7A" />' +
              '</g>' +

              '<line id="' + id + '_wick" x1="475" y1="190" x2="475" y2="190" stroke="#FF2D40" stroke-width="10" stroke-linecap="round" filter="drop-shadow(0 0 18px #FF2D40)" />' +
              '<rect id="' + id + '_bRed" x="441" y="190" width="68" height="14" rx="8" fill="#FF2D40" filter="drop-shadow(0 0 24px #FF2D40)" />' +
              '<rect id="' + id + '_bGrn" x="441" y="70" width="68" height="120" rx="8" fill="#2EEA7A" filter="drop-shadow(0 0 28px #2EEA7A)" opacity="0" />' +
            '</svg>' +

            '<!-- Single Clean STOP LOSS Pill below Support Line with Custom Target -> Shattered Shield Icon -->' +
            '<div id="' + id + '_sl" style="position:absolute;left:475px;top:515px;transform:translateX(-50%)">' +
              '<div id="' + id + '_slBox" class="mm-pill" style="background:rgba(14,16,22,0.92);border:3px solid rgba(255,255,255,0.38);color:#fff">' +
                '<img class="bl-ic" id="' + id + '_slIc" src="' + IC_TARGET + '" />' +
                '<span id="' + id + '_slTxt">จุดตั้ง STOP LOSS</span>' +
              '</div>' +
            '</div>' +
          '</div>';

        var node = el(html);
        stage.appendChild(node);
        show("#" + id, at);

        tl.fromTo("#" + id + "_p1",  {{ opacity: 0, y: -16 }}, {{ opacity: 1, y: 0, duration: 0.35, ease: "expo.out" }}, at + 0.25);
        tl.to("#" + id + "_ask",     {{ opacity: 0.85, attr: {{ y1: 150, y2: 150 }}, duration: 1.1, ease: "power2.out" }}, at + 0.65);
        tl.to("#" + id + "_bid",     {{ opacity: 1.00, attr: {{ y1: 335, y2: 335 }}, duration: 1.2, ease: "power2.inOut" }}, at + 0.65);
        tl.to("#" + id + "_bidTxt",  {{ opacity: 1.00, duration: 0.4 }}, at + 1.40);

        var stabAt = at + 4.30;
        tl.to("#" + id + "_wick", {{ attr: {{ y2: 420 }}, duration: 0.36, ease: "power4.in" }}, stabAt);
        tl.to("#" + id + "_bRed", {{ attr: {{ height: 210 }}, duration: 0.36, ease: "power4.in" }}, stabAt);
        tl.to("#" + id + "_slBox", {{
          background: "rgba(224,32,47,0.92)",
          borderColor: "#FFFFFF",
          boxShadow: "0 0 42px #FF2D40",
          scale: 1.10,
          duration: 0.24,
          ease: "back.out(2.2)",
          onStart: function() {{
            var ic = document.getElementById(id + "_slIc");
            var tx = document.getElementById(id + "_slTxt");
            if (ic) ic.src = IC_SHATTER;
            if (tx) tx.textContent = "STOP LOSS แตก!";
          }}
        }}, stabAt + 0.32);

        var snapAt = at + 6.80;
        tl.to("#" + id + "_p1",     {{ opacity: 0, duration: 0.2 }}, snapAt);
        tl.to("#" + id + "_bidTxt", {{ opacity: 0, duration: 0.2 }}, snapAt);
        tl.fromTo("#" + id + "_p2", {{ opacity: 0, scale: 0.88 }}, {{ opacity: 1, scale: 1.0, duration: 0.38, ease: "back.out(1.8)" }}, snapAt + 0.15);
        tl.to("#" + id + "_bRed",   {{ attr: {{ height: 10 }}, opacity: 0, duration: 0.25, ease: "power3.in" }}, snapAt);
        tl.to("#" + id + "_bGrn",   {{ opacity: 1, duration: 0.32, ease: "back.out(1.8)" }}, snapAt + 0.12);

        hide("#" + id, out - 0.18);
      }}
    """

    js_ep10_v6_2_1 = centered_js + """
      // Beat 1 (0.00 - 8.29s)
      caption(0.14, 3.36, 'เคยสงสัยป่ะ? ทำไมตั้ง <span class="n nb">Stop Loss</span> ไว้ทีไร', 1315);
      caption(3.44, 8.22, 'กราฟชอบ<span class="n nb">ทิ้งไส้มาแตะจุดคัดลอสเป๊ะ</span> แล้วดีดกลับต่อหน้าต่อตา!', 1315);

      // Beat 2 (8.29 - 21.27s)
      caption(8.34, 13.92, 'คนเทรด 90% โทษว่าตัวเอง<span class="y nb">วาง SL แคบไป</span> หรือคิดว่าดวงซวย', 1315);
      kinetic(660, 14.02, 21.20, [
        { c: "bl-md", h: 'ความจริงที่<span class="n nb">โบรกไม่อยากบอก</span>คือ', d: 0.38, g: 0.42 },
        { c: "bl-lg", h: 'ออเดอร์มึง<span class="y nb">ไม่ได้ส่งเข้าตลาดจริง!</span>', d: 0.42, g: 0.45 }
      ], 440);

      // Beat 3 (21.27 - 42.63s): Minimal Core Motion with Custom Icons & Centered Boxes
      minimalMotionBBook(21.27, 28.38);
      caption(21.32, 28.32, 'หลังบ้านโบรกสาย <span class="n nb">B-Book</span> คือคน<span class="y nb">รับแทงสวนกับมึงโดยตรง</span> (มึงเสีย = โบรกได้)', 1315);

      caption(28.42, 32.84, 'แถมระบบหลังบ้าน<span class="n nb">เห็นกระจุก Stop Loss</span> นับหมื่นพอร์ตว่าตั้งไว้ที่ราคาไหน', 1315);

      minimalMotionStopHunt(32.90, 42.63);
      caption(32.94, 38.96, 'พอสภาพคล่องบาง ก็แค่<span class="n nb">ถ่างสเปรดออกนิดเดียว</span>', 1315);
      caption(39.05, 42.56, 'ให้ไส้เทียนกระชากไป<span class="n nb">กวาด Stop Loss คนทั้งกลุ่ม</span> แล้วดีดกลับทันที!', 1315);

      // Beat 4 (42.63 - 61.04s)
      caption(42.68, 46.28, 'ถ้าไม่อยากตกเป็นเหยื่อ ต้องใช้<span class="y nb">กฎเอาตัวรอด 3 ข้อ</span>นี้เว้ย', 1315);
      caption(46.38, 52.52, 'ข้อ 1: <span class="y nb">อย่าวาง SL ที่แนวรับแนวต้านเป๊ะๆ</span> ให้เผื่อระยะสเปรดออกไปอีก 1 เท่าตัว', 1315);
      caption(52.62, 56.42, 'ข้อ 2: เลือกใช้<span class="y nb">บัญชี Raw Spread</span> ที่คิดค่าคอมตรงๆ แทนบัญชีบวกสเปรดแฝง', 1315);
      caption(56.52, 60.96, 'ข้อ 3: ดึง<span class="y nb">เงิน Rebate คืนทุกไม้</span> เพราะนั่นคือเงินมึงที่รั่วออกทุกวัน', 1315);

      // Beat 5 (61.04 - 67.09s)
      cards(540, 61.10, 66.98, 'สรุป 3 กฎรอด<span class="n nb">เกมหลังบ้านโบรกเกอร์</span>', [
        { b: "01 · BUFFER SL", n: "วาง SL เผื่อระยะสเปรด 1 เท่าตัว", c: "หนีจุดกระจุก Stop Loss ที่คนทั้งตลาดมองเห็น", t: 61.25 },
        { b: "02 · RAW + REBATE", n: "ใช้บัญชี Raw Spread & ดึงเงิน Rebate", c: "ลดต้นทุนสเปรดถ่าง และเอาเงินคืนทุกออเดอร์ที่กด", t: 64.25 }
      ], 2);
    """

    dur = 67.09
    plate_mp4 = WORK_DIR / "clips" / "v6_2_plate_EP10_minimal_motion.mp4"
    mixed_wav = WORK_DIR / "audio" / "EP10_v6_2_min_67s_14lufs.wav"
    workdir = WORK_DIR / "cut_ep10_v6_2_1_centered_icons"

    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    for fn in ["hyperframes.json", "package.json"]:
        shutil.copy2(SRC_TEMPLATE_DIR / fn, workdir / fn)
    for sym in ["node_modules", "assets"]:
        s = SRC_TEMPLATE_DIR / sym
        if s.exists():
            os.symlink(s.resolve(), workdir / sym)
    (workdir / "clips").mkdir(exist_ok=True)
    (workdir / "audio").mkdir(exist_ok=True)
    os.symlink(plate_mp4.resolve(), workdir / "clips" / "v4_plate_track.mp4")
    shutil.copy2(mixed_wav, workdir / "audio" / mixed_wav.name)
    shutil.copy2(mixed_wav, workdir / "audio.wav")

    html = (SRC_TEMPLATE_DIR / "index.html").read_text(encoding="utf-8")
    html = re.sub(r'\s*<div class="bl-ai-pill">[^<]*</div>', "", html)
    html = html.replace("9 พ.ย. 69", "18 พ.ย. 69")
    html = html.replace("font-family: Archivo, sans-serif;", "font-family: 'Kanit', sans-serif;")
    html = html.replace("overflow:hidden", "overflow:visible")
    html = html.replace('wrap.style.height = (pitch * visible) + "px";', '// wrap height unlocked')
    html = html.replace("</style>", v61.CUSTOM_CSS_PATCH + "\n" + centered_css + "\n    </style>")
    html = re.sub(r'data-duration="[0-9.]+"', f'data-duration="{dur:.2f}"', html)
    html = re.sub(r'src="clips/[^"]+"', 'src="clips/v4_plate_track.mp4"', html)
    html = re.sub(r'src="audio/[^"]+"', f'src="audio/{mixed_wav.name}"', html)

    marker_start = "      calloutBox("
    marker_end = '      window.__timelines["main"] = tl;'
    idx0 = html.find(marker_start)
    idx1 = html.find(marker_end)
    html = html[:idx0] + js_ep10_v6_2_1.strip("\n") + "\n\n" + html[idx1:]
    (workdir / "index.html").write_text(html, encoding="utf-8")

    out_mp4 = WORK_DIR / "finals_v5_mass_sfx" / "BL-EP10-V6.2.1-MinimalMotion-CenteredIcons-67s.mp4"
    print(f"[HyperFrames] Rendering {out_mp4.name}...", flush=True)
    subprocess.run(
        ["npx", "--yes", "hyperframes", "render", "--output", str(out_mp4), "--fps", "30", "--quality", "standard"],
        cwd=str(workdir),
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    motion_only_mp4 = BRAIN_DIR / "EP10_V6.2.1_MinimalMotion_CenteredIcons_21s.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y",
            "-ss", "21.20", "-to", "42.65",
            "-i", str(out_mp4),
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            str(motion_only_mp4),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    shutil.copy2(out_mp4, BRAIN_DIR / "EP10_V6.2.1_MinimalMotion_CenteredIcons_67s.mp4")

    motion_timestamps = [
        (22.40, "MinMotion 1A: Custom Blocked Icon + True Center"),
        (25.80, "MinMotion 1B: Centered Boxes (-$1,000 -> +$1,000)"),
        (30.50, "Real Chart (28.4-32.9s): Exness Trapped Orders"),
        (35.00, "MinMotion 2A: Custom Warning Icon + Spread Widen"),
        (38.10, "MinMotion 2B: Custom Shattered Shield Icon (SL Break)"),
        (41.20, "MinMotion 2C: Custom Bullish Arrow Icon (Reversal)"),
    ]
    tiles = []
    for idx, (ts, label) in enumerate(motion_timestamps):
        jpg = workdir / f"c_minmot_{idx:02d}.jpg"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-ss", f"{ts:.2f}", "-i", str(out_mp4), "-frames:v", "1", "-vf", "scale=540:960", str(jpg)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        im = Image.open(jpg).convert("RGB")
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, 540, 44], fill=(0, 0, 0))
        d.text((12, 12), f"@{ts:.1f}s | {label}", fill=(255, 230, 0))
        tiles.append(im)

    cols, rows = 3, 2
    grid = Image.new("RGB", (cols * 540, rows * 960), (10, 10, 14))
    for i, im in enumerate(tiles):
        grid.paste(im, ((i % cols) * 540, (i // cols) * 960))
    sheet_path = BRAIN_DIR / "sheet_EP10_v6_2_1_centered_custom_icons.jpg"
    grid.save(sheet_path, quality=92)
    print(f"[DONE] {out_mp4.name} ({out_mp4.stat().st_size:,} bytes) + {sheet_path.name}", flush=True)


if __name__ == "__main__":
    slice_all_5_styles()
    build_v6_2_1_centered_custom_icons()
