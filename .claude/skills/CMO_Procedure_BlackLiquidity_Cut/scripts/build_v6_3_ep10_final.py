#!/usr/bin/env python3
"""
build_v6_3_ep10_final.py — Build BLACK LIQUIDITY EP.10 (V6.3 FINAL · 67.09s)
CEO Instruction (2026-11-18T16:28+07:00):
  "ใช่ๆ แบบนี้เลย แก้ EP.10 ได้เลยนะ เป็น V6.3 น่าจะ Final แล้ว"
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
from PIL import Image, ImageDraw

sys.path.insert(0, "/Users/gob/MoonieXHQ/Agents/Core/scripts")
import build_bl_v4_lungtep_style as v4

BRAIN_DIR = Path("/Users/gob/.gemini/antigravity/brain/1ec08f78-528c-484f-be60-038384d3be35")
sys.path.insert(0, str(BRAIN_DIR / "scratch"))
import build_v5_batch as b5
import build_v6_1_ep7_chart_hierarchy as v61
import build_v6_2_ep10_motion_demo as v62

ICONS_DIR = Path("/Users/gob/MoonieXHQ/Assets/BlackLiquidity/icons-5styles")
SKILL_ICONS_DIR = Path("/Users/gob/MoonieXHQ/Agents/Core/.claude/skills/CMO_Procedure_BlackLiquidity_Cut/assets/icons")
WORK_DIR = Path("/Users/gob/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1-work")
SRC_TEMPLATE_DIR = WORK_DIR / "cut_pilot1_A_v5_58s_pure"


def icon_uri(icon_name: str) -> str:
    p = SKILL_ICONS_DIR / f"{icon_name}.png"
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def build_ep10_v6_3_final() -> int:
    ic_target  = icon_uri("01_target")
    ic_shatter = icon_uri("02_shield_break")
    ic_block   = icon_uri("03_blocked_x")
    ic_up      = icon_uri("04_reversal_arrow")
    ic_vault   = icon_uri("05_vault")
    ic_coin    = icon_uri("06_rebate_coin")
    ic_warn    = icon_uri("07_warning")
    ic_brain   = icon_uri("08_brain_spark")
    ic_lock    = icon_uri("09_padlock")

    v6_3_css = """
      /* ================= V6.3 FINAL: TRUE OPTICAL CENTER + STYLE 1 NEON ICONS ================= */
      /* 1. Subtitle pill (.cap): block display so inline <span> tags stay on the same line (max 2 lines) */
      .cap {
        display: block !important;
        text-align: center !important;
        font-size: 44px !important;
        line-height: 1.28 !important;
        background: rgba(6, 7, 10, 0.93) !important;
        border: 2px solid rgba(255, 255, 255, 0.16) !important;
        padding: 22px 36px !important;
        border-radius: 22px !important;
        box-shadow: 0 14px 36px rgba(0, 0, 0, 0.75) !important;
      }

      /* 2. Summary cards (.bl-card) upgraded to V6.3 True Optical Center + STYLE 1 Icon Header */
      .bl-card {
        position: relative !important;
        background: rgba(10, 12, 16, 0.92) !important;
        border: 2.5px solid rgba(255, 255, 255, 0.18) !important;
        border-top: 6px solid var(--neon) !important;
        border-left: 2.5px solid rgba(255, 255, 255, 0.18) !important;
        border-radius: 26px !important;
        padding: 34px 44px !important;
        text-align: center !important;
        display: flex !important;
        flex-direction: column !important;
        align-items: center !important;
        justify-content: center !important;
        gap: 12px !important;
        box-shadow: 0 22px 54px rgba(0, 0, 0, 0.80), 0 0 32px rgba(255, 45, 64, 0.16) !important;
      }
      .bl-card .badge {
        position: static !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        gap: 12px !important;
        background: rgba(224, 32, 47, 0.22) !important;
        border: 1.5px solid var(--neon) !important;
        color: #FFFFFF !important;
        font-weight: 800 !important;
        font-size: 22px !important;
        padding: 8px 22px !important;
        border-radius: 999px !important;
        letter-spacing: 0.04em !important;
        margin-bottom: 2px !important;
      }
      .bl-card .nm {
        font-weight: 800 !important;
        font-size: 40px !important;
        line-height: 1.20 !important;
        color: #FFFFFF !important;
        text-align: center !important;
        white-space: nowrap !important;
        width: 100% !important;
      }
      .bl-card .cl {
        font-weight: 600 !important;
        font-size: 31px !important;
        line-height: 1.24 !important;
        color: #D7DCE0 !important;
        text-align: center !important;
        white-space: nowrap !important;
        margin-top: 2px !important;
        width: 100% !important;
      }

      /* 3. Minimal Core Motion Canvas & Centered Cards/Pills */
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
        background: rgba(10, 12, 16, 0.92);
        border: 3px solid rgba(255, 255, 255, 0.22);
        border-radius: 30px;
        padding: 42px 48px !important;
        min-height: 228px;
        display: flex !important;
        flex-direction: column !important;
        align-items: center !important;
        justify-content: center !important;
        text-align: center !important;
        gap: 14px !important;
        box-shadow: 0 24px 60px rgba(0, 0, 0, 0.85);
      }
      .mm-card .lbl {
        font-size: 30px !important;
        font-weight: 600 !important;
        line-height: 1.15 !important;
        color: #D7DCE0 !important;
        margin: 0 !important;
        padding: 0 !important;
        white-space: nowrap !important;
        text-align: center !important;
      }
      .mm-card .val {
        font-size: 64px !important;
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
        padding: 22px 44px !important;
        border-radius: 999px !important;
        font-weight: 800 !important;
        font-size: 31px !important;
        line-height: 1.10 !important;
        white-space: nowrap !important;
        text-align: center !important;
      }
      .mm-pill span {
        display: inline-block;
        line-height: 1.10 !important;
        transform: translateY(-1px);
      }
      img.bl-ic {
        width: 54px;
        height: 54px;
        object-fit: contain;
        display: inline-block;
        flex-shrink: 0;
        filter: drop-shadow(0 0 10px rgba(255, 45, 64, 0.55));
      }
      img.bl-ic-lg {
        width: 104px;
        height: 104px;
        object-fit: contain;
        display: block;
        margin: 0 auto 14px;
        filter: drop-shadow(0 0 18px rgba(255, 45, 64, 0.65));
      }
    """

    v6_3_js = f"""
      var IC_TARGET  = "{ic_target}";
      var IC_SHATTER = "{ic_shatter}";
      var IC_BLOCK   = "{ic_block}";
      var IC_UP      = "{ic_up}";
      var IC_VAULT   = "{ic_vault}";
      var IC_COIN    = "{ic_coin}";
      var IC_WARN    = "{ic_warn}";
      var IC_BRAIN   = "{ic_brain}";
      var IC_LOCK    = "{ic_lock}";

      // Centered Reveal Card with Hero STYLE 1 Neon Icon (for Beat 2: 14.02 - 21.20s)
      function revealHeroCard(top, at, out, iconSrc, line1, line2) {{
        var id = "rv_" + (++B);
        var html =
          '<div class="blk" id="' + id + '" style="top:' + top + 'px;left:90px;right:90px">' +
            '<div class="mm-card red" style="width:900px;margin:0 auto;padding:54px 56px !important;gap:18px !important">' +
              '<img class="bl-ic-lg" id="' + id + '_ic" src="' + iconSrc + '" />' +
              '<div style="font-size:48px;font-weight:800;line-height:1.22;white-space:nowrap;text-shadow:var(--outline)">' +
                '<span class="wipe" id="' + id + '_l1">' + line1 + '</span>' +
              '</div>' +
              '<div style="font-size:58px;font-weight:800;line-height:1.22;white-space:nowrap;text-shadow:var(--outline)">' +
                '<span class="wipe" id="' + id + '_l2">' + line2 + '</span>' +
              '</div>' +
            '</div>' +
          '</div>';
        stage.appendChild(el(html));
        tl.fromTo("#" + id, {{ opacity: 0, y: 34, scale: 0.95 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.40, ease: "expo.out" }}, at);
        tl.fromTo("#" + id + "_ic", {{ opacity: 0, scale: 0.6 }}, {{ opacity: 1, scale: 1, duration: 0.45, ease: "back.out(1.8)" }}, at + 0.08);
        wipe("#" + id + "_l1", at + 0.18, 0.50);
        wipe("#" + id + "_l2", at + 0.55, 0.55);
        hide("#" + id, out - 0.18);
      }}

      // Minimal Motion #1 (21.27 - 28.38s): B-Book Zero-Sum Flow with STYLE 1 Neon Icons
      function minimalMotionBBook(at, out) {{
        var id = "mm_bb_" + (++B);
        var html =
          '<div class="mm-canvas" id="' + id + '">' +
            '<div id="' + id + '_top" style="position:absolute;left:50%;top:24px;transform:translateX(-50%);opacity:0">' +
              '<div class="mm-pill" style="background:rgba(14,16,22,0.92);border:2.5px dashed rgba(255,255,255,0.28);color:#D7DCE0">' +
                '<img class="bl-ic" id="' + id + '_x" src="' + IC_BLOCK + '" style="opacity:0" />' +
                '<span>ตลาดโลก A-BOOK · ไม่ส่งออก</span>' +
              '</div>' +
            '</div>' +

            '<svg width="900" height="360" viewBox="0 0 900 360" style="position:absolute;left:0;top:185px;overflow:visible">' +
              '<line x1="335" y1="145" x2="565" y2="145" stroke="rgba(255,255,255,0.16)" stroke-width="8" stroke-linecap="round" />' +
              '<line id="' + id + '_line" x1="335" y1="145" x2="565" y2="145" stroke="#FF2D40" stroke-width="8" stroke-linecap="round" stroke-dasharray="230" stroke-dashoffset="230" filter="drop-shadow(0 0 16px #FF2D40)" />' +
              '<polygon id="' + id + '_arr" points="570,145 544,129 544,161" fill="#FF2D40" opacity="0" filter="drop-shadow(0 0 12px #FF2D40)" />' +
              '<circle id="' + id + '_orb" cx="335" cy="145" r="16" fill="#F4DF14" filter="drop-shadow(0 0 20px #F4DF14)" opacity="0" />' +
            '</svg>' +

            '<div class="mm-card red" id="' + id + '_left" style="position:absolute;left:0;top:216px;width:330px;opacity:0">' +
              '<div class="lbl">พอร์ตคุณ</div>' +
              '<div class="val" id="' + id + '_valL" style="color:var(--neon)">-$1,000</div>' +
            '</div>' +

            '<div class="mm-card green" id="' + id + '_right" style="position:absolute;right:0;top:216px;width:330px;opacity:0">' +
              '<div class="lbl">โบรก B-BOOK</div>' +
              '<div class="val" id="' + id + '_valR" style="color:#2EEA7A">+$1,000</div>' +
            '</div>' +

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

      // Minimal Motion #2 (32.90 - 42.63s): Single Hero Stop-Hunt Candle with STYLE 1 Neon Icons
      function minimalMotionStopHunt(at, out) {{
        var id = "mm_sh_" + (++B);
        var html =
          '<div class="mm-canvas" id="' + id + '">' +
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

    js_ep10_v6_3 = v6_3_js + """
      // Beat 1 (0.00 - 8.29s): Dark Insider Hook
      caption(0.14, 3.36, 'เคยสงสัยป่ะ? ทำไมตั้ง <span class="n nb">Stop Loss</span> ไว้ทีไร', 1315);
      caption(3.44, 8.22, 'กราฟชอบ<span class="n nb">ทิ้งไส้มาแตะจุดคัดลอสเป๊ะ</span> แล้วดีดกลับต่อหน้าต่อตา!', 1315);

      // Beat 2 (8.29 - 21.27s): Mirror Pain & Centered Hero Reveal Card with STYLE 1 Vault Icon
      caption(8.34, 13.92, 'คนเทรด 90% โทษว่าตัวเอง<span class="y nb">วาง SL แคบไป</span> หรือคิดว่าดวงซวย', 1315);
      revealHeroCard(
        575, 14.02, 21.20, IC_VAULT,
        'ความจริงที่ <span class="n nb">โบรกไม่อยากบอก</span> คือ',
        'ออเดอร์มึง <span class="y nb">ไม่ได้ส่งเข้าตลาดจริง!</span>'
      );

      // Beat 3 (21.27 - 42.63s): Minimal Core Motion with STYLE 1 Neon Icons & True Optical Center
      minimalMotionBBook(21.27, 28.38);
      caption(21.32, 28.32, 'หลังบ้านโบรกสาย <span class="n nb">B-Book</span> คือคน<span class="y nb">รับแทงสวนกับมึงโดยตรง</span> (มึงเสีย = โบรกได้)', 1315);

      caption(28.42, 32.84, 'แถมระบบหลังบ้าน<span class="n nb">เห็นกระจุก Stop Loss</span> นับหมื่นพอร์ตว่าตั้งไว้ที่ราคาไหน', 1315);

      minimalMotionStopHunt(32.90, 42.63);
      caption(32.94, 38.96, 'พอสภาพคล่องบาง ก็แค่<span class="n nb">ถ่างสเปรดออกนิดเดียว</span>', 1315);
      caption(39.05, 42.56, 'ให้ไส้เทียนกระชากไป<span class="n nb">กวาด Stop Loss คนทั้งกลุ่ม</span> แล้วดีดกลับทันที!', 1315);

      // Beat 4 (42.63 - 61.04s): 3 Insider Survival Rules
      caption(42.68, 46.28, 'ถ้าไม่อยากตกเป็นเหยื่อ ต้องใช้<span class="y nb">กฎเอาตัวรอด 3 ข้อ</span>นี้เว้ย', 1315);
      caption(46.38, 52.52, 'ข้อ 1: <span class="y nb">อย่าวาง SL ที่แนวรับแนวต้านเป๊ะๆ</span> ให้เผื่อระยะสเปรดออกไปอีก 1 เท่าตัว', 1315);
      caption(52.62, 56.42, 'ข้อ 2: เลือกใช้<span class="y nb">บัญชี Raw Spread</span> ที่คิดค่าคอมตรงๆ แทนบัญชีบวกสเปรดแฝง', 1315);
      caption(56.52, 60.96, 'ข้อ 3: ดึง<span class="y nb">เงิน Rebate คืนทุกไม้</span> เพราะนั่นคือเงินมึงที่รั่วออกทุกวัน', 1315);

      // Beat 5 (61.04 - 67.09s): Final Takeaway Summary Cards (Centered + STYLE 1 Icons)
      cards(485, 61.10, 66.98, 'สรุป 3 กฎรอด <span class="n nb">เกมหลังบ้านโบรก</span>', [
        { b: '<img src="' + IC_LOCK + '" style="width:30px;height:30px;vertical-align:middle" /><span>01 · BUFFER SL</span>', n: "วาง SL เผื่อระยะสเปรด 1 เท่าตัว", c: "หนีจุดกระจุก Stop Loss ที่คนทั้งตลาดมองเห็น", t: 61.25 },
        { b: '<img src="' + IC_COIN + '" style="width:30px;height:30px;vertical-align:middle" /><span>02 · RAW + REBATE</span>', n: "ใช้บัญชี Raw Spread + ดึง Rebate", c: "ลดต้นทุนสเปรดถ่าง และรับเงินคืนทุกไม้ที่เทรด", t: 64.25 }
      ], 2);
    """

    dur = 67.09
    plate_mp4 = WORK_DIR / "clips" / "v6_3_plate_EP10_final.mp4"
    sched_v63 = [dict(s, mode=("motion" if s["mode"] == "text_bg" else s["mode"])) for s in v62.SCHED_EP10_V6_2_MINIMAL]
    v62.render_v6_2_minimal_plate_track(plate_mp4, sched_v63, dur)
    mixed_wav = WORK_DIR / "audio" / "EP10_v6_2_min_67s_14lufs.wav"
    workdir = WORK_DIR / "cut_ep10_v6_3_final"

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
    html = html.replace("</style>", v61.CUSTOM_CSS_PATCH + "\n" + v6_3_css + "\n    </style>")
    html = re.sub(r'data-duration="[0-9.]+"', f'data-duration="{dur:.2f}"', html)
    html = re.sub(r'src="clips/[^"]+"', 'src="clips/v4_plate_track.mp4"', html)
    html = re.sub(r'src="audio/[^"]+"', f'src="audio/{mixed_wav.name}"', html)

    marker_start = "      calloutBox("
    marker_end = '      window.__timelines["main"] = tl;'
    idx0 = html.find(marker_start)
    idx1 = html.find(marker_end)
    html = html[:idx0] + js_ep10_v6_3.strip("\n") + "\n\n" + html[idx1:]
    (workdir / "index.html").write_text(html, encoding="utf-8")

    out_mp4 = WORK_DIR / "finals_v5_mass_sfx" / "BL-EP10-V6.3-Final-67s-DarkForex.mp4"
    print(f"[HyperFrames] Rendering {out_mp4.name}...", flush=True)
    subprocess.run(
        ["npx", "--yes", "hyperframes", "render", "--output", str(out_mp4), "--fps", "30", "--quality", "standard"],
        cwd=str(workdir),
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    shutil.copy2(out_mp4, BRAIN_DIR / "BL-EP10-V6.3-Final-67s-DarkForex.mp4")

    highlights = [
        (17.50, "Beat 2: Hero Vault Icon + Centered Reveal Card"),
        (25.80, "Beat 3 (Motion 1): พอร์ตคุณ -$1,000 -> โบรก +$1,000"),
        (30.50, "Beat 3 (Chart): Exness Mobile Trapped Orders"),
        (35.00, "Beat 3 (Motion 2A): ถ่างสเปรด กว้างขึ้น 5 เท่า"),
        (38.10, "Beat 3 (Motion 2B): ไส้เทียนตบทะลุแนวรับ -> SL แตก!"),
        (65.20, "Beat 5: Centered Takeaway Summary Cards + Icons"),
    ]
    tiles = []
    for idx, (ts, label) in enumerate(highlights):
        jpg = workdir / f"v63_hi_{idx:02d}.jpg"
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
    sheet_path = BRAIN_DIR / "sheet_EP10_v6_3_final_highlights.jpg"
    grid.save(sheet_path, quality=92)
    print(f"[DONE] {out_mp4.name} ({out_mp4.stat().st_size:,} bytes) + {sheet_path.name}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(build_ep10_v6_3_final())
