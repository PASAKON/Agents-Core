#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bl_modular_palette.py — BLACK LIQUIDITY 3-Zone Non-Linear Visual Skill Palette (V8.0).

Implements the CEO-approved Modular Skill Architecture (2026-11-28, Q-20261127-1634-86ea &
Q-20261128-1838-47ed):
  - Zone 1 (Hook Cover, 0..10s): Real-Object / Real-Subject / Product-Macro / Shock-Number hooks
  - Zone 2 (Middle Body, Non-Linear Selection from 9 Distinct Modules — NEVER 1->2->3->4 cookie-cutter):
      * M1_real_news_footage   : Real broadcast footage (@CNBC, @Bloomberg, trading floor)
      * M2_web_smart_zoom      : Real regulatory/news web page (1:1 establish -> cubic Smart-Zoom + live highlighter)
      * M3_real_mt5_chart      : Real moving MT5 chart, Stop-Loss lines, or live red drawdown screen
      * M4_tangible_scale_grid : Easy-Thai jargon analogy + tangible physical comparison grid (e.g. 8 armored gold trucks)
      * M5_bl_narrator_ring    : Reusable BL character lipsync inside Crimson-Gold Ring (Center-Top or Top-Left)
      * M6_bl_action_montage   : Full-body or over-the-shoulder BL character non-speaking cutaways + dark cinema
      * M7_vs_split_battle     : [Approved Q-20261128-1838-47ed] VS Split-Screen Battle (รายย่อย 95% vs สถาบัน 5%)
      * M8_margin_call_alert   : [Approved Q-20261128-1838-47ed] iOS Margin-Call / Stop-Out Push Alert Stack (haptic shake)
      * M9_xray_candle_anatomy : [Approved Q-20261128-1838-47ed] X-Ray Single Candle Anatomy (3 institutional zones)
  - Zone 3 (Ending + CTA): Standard Save+Follow, Rebate Keyword CTA, or TikTok Shop Basket CTA
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Measured BL Character Head Geometry on 1080x1920 reusable_lipsync clips:
# Horizontal head center = 505px (hat_left=270, hat_right=740); vertical span: beanie=285..chin=975.
# Square crop [y=245:1065, x=95:915] (820x820 centered at (505, 655)) gives 40px headroom above RICH beanie.
BL_LIP_CROP_Y0, BL_LIP_CROP_Y1 = 245, 1065
BL_LIP_CROP_X0, BL_LIP_CROP_X1 = 95, 915


@dataclass(frozen=True)
class RingPlacement:
    name: str
    cx: int
    cy: int
    diameter: int
    use_when: str


RING_CENTER_TOP = RingPlacement(
    name="center_top",
    cx=540,
    cy=408,
    diameter=336,
    use_when="Default narrator beat above compact analogy, order-book, or summary rule cards (y >= 610px).",
)

RING_TOP_LEFT = RingPlacement(
    name="top_left",
    cx=232,
    cy=390,
    diameter=284,
    use_when="Paired with a short right header (left=392, width=376) above a full-width Smart-Zoomed web page (y=560..1214px).",
)

ZONE1_HOOKS: dict[str, str] = {
    "H1_real_object_cover": "Full-bleed upper-half real object (y=0..840px, zero top black void) + @stockrichter 1:1 Big-Type Hook (1A White+Gold #EFBE3D or 1B Pure-White Giant Scale, y=858..1445px, Kanit 600 96-122px, sharp 0px #D6292D bars — CEO Q-20261129-0436-1a3d).",
    "H2_real_person_institution": "Full-bleed upper-half real public figure / trader / courtroom press photo (y=0..840px) + @stockrichter 1:1 Big-Type Hook (1A or 1B, y=858..1445px).",
    "H3_product_macro_pain": "Full-bleed upper-half real product close-up or 02:00 AM trader pain shot (y=0..840px) + @stockrichter 1:1 Big-Type Hook (for TikTok Shop episodes).",
    "H4_shock_number_scale": "Full-bleed upper-half hero visual + 1B Pure-White Giant Scale Line 2 (120-126px baht loss/fine) locked at Frame 0 (t=0.00s).",
}

ZONE2_MODULES: dict[str, str] = {
    "M1_real_news_footage": "Real @CNBC / @Bloomberg / trading-floor video cut (2-shot pace) when describing market panic or macro shock.",
    "M2_web_smart_zoom": "Real regulatory/news web page (justice.gov, cftc.gov, sec.gov, wikifx) 1:1 establish -> cubic Smart-Zoom + live highlighter sweep.",
    "M3_real_mt5_chart": "Real moving MT4/MT5 mobile screen centered inside a 2x-supersampled Titanium iPhone 16 Pro Mockup (cx=540, Dynamic Island, 02:14 status bar, zero red rectangle border — CEO Q-20261128-1838-eb00).",
    "M4_tangible_scale_grid": "Plain-Thai jargon translation or tangible SVG unit grid turning huge numbers into everyday physical objects.",
    "M5_bl_narrator_ring": "Reusable BL avatar lipsync inside Crimson-Gold Ring (RING_CENTER_TOP or RING_TOP_LEFT) for insider commentary.",
    "M6_bl_action_montage": "Full-body or over-the-shoulder BL character action cutaway (hands off mouse, desk verdict, closed-mouth poses).",
    "M7_vs_split_battle": "Side-by-side VS Split-Screen Battle comparing Retail 95% (left crimson) vs Institution 5% (right emerald) on the same candle.",
    "M8_margin_call_alert": "Dark-glass iOS Margin-Call & Stop-Out push notifications dropping with haptic shake over blurred 02:00 AM chart.",
    "M9_xray_candle_anatomy": "Single candlestick X-Ray SVG dissecting upper trap wick, body lock-in, and lower stop-hunt wick.",
    "M10_rumor_truth_flip": "Breaking-rumor vs truth-flip timeline: SVG price drop & rebound curve synced to 3 stacked padded step cards (rumor -> correction -> after), cx=540, padding 34x36px.",
}

ZONE3_CTAS: dict[str, str] = {
    "Z3_save_follow": "Summary rules + CMO_Procedure_TikTok_CTAMotion Save bookmark + Follow plus button.",
    "Z3_rebate_keyword": "Spread/commission math recap + Comment keyword live-typing + bio funnel.",
    "Z3_shop_basket": "Real product footage + benefit checklist + lower-left yellow TikTok Shop basket pointer.",
}


def validate_nonlinear_plan(zone2_sequence: Sequence[str], min_distinct: int = 5) -> tuple[bool, list[str]]:
    """Verifies that a Zone 2 edit plan uses valid modules, never repeats back-to-back, and has high variety."""
    errors: list[str] = []
    unknown = [m for m in zone2_sequence if m not in ZONE2_MODULES]
    if unknown:
        errors.append(f"Unknown Zone 2 module(s): {unknown}")
    for i in range(1, len(zone2_sequence)):
        if zone2_sequence[i] == zone2_sequence[i - 1]:
            errors.append(f"Back-to-back duplicate module at index {i - 1}->{i}: {zone2_sequence[i]}")
    distinct = len(set(zone2_sequence))
    if distinct < min_distinct:
        errors.append(f"Insufficient visual variety: got {distinct} distinct modules, need >= {min_distinct}")
    return (len(errors) == 0), errors


class LazyClip:
    """Streams video frames on demand via OpenCV (<30 MB RAM safe on 8 GB Mac; never preloads full arrays)."""

    def __init__(self, path: Path, target_wh: tuple[int, int] | None = None):
        self.cap = cv2.VideoCapture(str(path))
        self.count = max(1, int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.target_wh = target_wh
        self._last_idx = -1
        self._last_frm: np.ndarray | None = None

    def get_at(self, sec: float) -> np.ndarray:
        idx = max(0, int(round(sec * self.fps))) % self.count
        if idx == self._last_idx and self._last_frm is not None:
            return self._last_frm
        if idx != self._last_idx + 1:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frm = self.cap.read()
        if not ok or frm is None:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frm = self.cap.read()
        assert frm is not None
        if self.target_wh is not None and (frm.shape[1], frm.shape[0]) != self.target_wh:
            frm = cv2.resize(frm, self.target_wh, interpolation=cv2.INTER_LINEAR)
        self._last_idx = idx
        self._last_frm = frm
        return frm

    def close(self) -> None:
        self.cap.release()


def draw_bl_ring(canvas: np.ndarray, lip_frame: np.ndarray, placement: RingPlacement = RING_CENTER_TOP) -> None:
    """Draws the mathematically centered BL character crop inside a glowing Crimson-Gold narrator ring."""
    cx, cy, diameter = placement.cx, placement.cy, placement.diameter
    sq = lip_frame[BL_LIP_CROP_Y0:BL_LIP_CROP_Y1, BL_LIP_CROP_X0:BL_LIP_CROP_X1]
    sq_res = cv2.resize(sq, (diameter, diameter), interpolation=cv2.INTER_AREA).astype(np.float32)
    sq_res = np.clip((sq_res - 24.0) * 1.07 + 28.0, 0, 255)

    r = diameter // 2
    halo_r = r + 24
    hy0, hy1 = max(0, cy - halo_r), min(1920, cy + halo_r)
    hx0, hx1 = max(0, cx - halo_r), min(1080, cx + halo_r)
    hyy, hxx = np.ogrid[hy0:hy1, hx0:hx1]
    hdist = np.sqrt((hxx - cx) ** 2 + (hyy - cy) ** 2)
    halo = np.clip(1.0 - np.maximum(0.0, hdist - (r - 4)) / 28.0, 0.0, 1.0)[..., None] * 0.34
    canvas[hy0:hy1, hx0:hx1] = np.clip(
        canvas[hy0:hy1, hx0:hx1].astype(np.float32) * (1.0 - halo) + np.array([32.0, 28.0, 195.0]) * halo, 0, 255
    ).astype(np.uint8)

    yy, xx = np.ogrid[:diameter, :diameter]
    dist = np.sqrt((xx - r + 0.5) ** 2 + (yy - r + 0.5) ** 2)
    x0, y0 = cx - r, cy - r
    roi = canvas[y0:y0 + diameter, x0:x0 + diameter].astype(np.float32)
    alpha = np.clip(r - 3.5 - dist, 0.0, 1.0)[..., None]
    canvas[y0:y0 + diameter, x0:x0 + diameter] = (roi * (1.0 - alpha) + sq_res * alpha).astype(np.uint8)

    cv2.circle(canvas, (cx, cy), r - 3, (45, 40, 212), 7, cv2.LINE_AA)
    cv2.circle(canvas, (cx, cy), r - 8, (65, 184, 245), 2, cv2.LINE_AA)


class TitaniumIPhoneMockup:
    """
    2x-supersampled Photorealistic Titanium iPhone 16 Pro Mockup centered at cx=540
    (x=282..798, y=404..1184 -> 516x780px; CEO ruling Q-20261128-1838-eb00):
      - Replaces red rectangle borders around mobile MT4/MT5 / mobile app footage.
      - Clears BLACK LIQUIDITY top-right watermark (y=310..396) and TikTok right rail (x>=873).
    """

    def __init__(self, px: int = 282, py: int = 404, pw: int = 516, ph: int = 780):
        self.px, self.py, self.pw, self.ph = px, py, pw, ph
        S = 2
        W, H = 1080 * S, 1920 * S
        X, Y, BW, BH = px * S, py * S, pw * S, ph * S

        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle([X - 12, Y + 20, X + BW + 12, Y + BH + 38], radius=68 * S, fill=(0, 0, 0, 225))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=30 * S))

        body = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bd = ImageDraw.Draw(body)
        btn_fill, btn_hi = (142, 148, 160, 255), (205, 212, 224, 255)
        for by0, by1 in [(120, 152), (180, 236), (252, 308)]:
            bd.rounded_rectangle([X - 5 * S, Y + by0 * S, X + 4 * S, Y + by1 * S], radius=3 * S, fill=btn_fill, outline=btn_hi, width=S)
        bd.rounded_rectangle([X + BW - 4 * S, Y + 194 * S, X + BW + 5 * S, Y + 280 * S], radius=3 * S, fill=btn_fill, outline=btn_hi, width=S)

        bd.rounded_rectangle([X, Y, X + BW, Y + BH], radius=64 * S, fill=(176, 183, 196, 255))
        bd.rounded_rectangle([X + 2 * S, Y + 2 * S, X + BW - 2 * S, Y + BH - 2 * S], radius=62 * S, fill=(60, 64, 72, 255))
        bd.rounded_rectangle([X + 6 * S, Y + 6 * S, X + BW - 6 * S, Y + BH - 6 * S], radius=58 * S, fill=(102, 108, 120, 255))
        bd.rounded_rectangle([X + 8 * S, Y + 8 * S, X + BW - 8 * S, Y + BH - 8 * S], radius=56 * S, fill=(9, 11, 15, 255))

        SX, SY = X + 18 * S, Y + 18 * S
        SW, SH = BW - 36 * S, BH - 36 * S
        SR = 46 * S

        screen_mask_2x = Image.new("L", (W, H), 0)
        ImageDraw.Draw(screen_mask_2x).rounded_rectangle([SX, SY, SX + SW, SY + SH], radius=SR, fill=255)
        mask_np = np.array(screen_mask_2x)

        outer = Image.alpha_composite(shadow, body)
        outer_np = np.array(outer)
        outer_np[:, :, 3] = np.where(mask_np > 128, 0, outer_np[:, :, 3])
        chrome = Image.fromarray(outer_np)

        ios_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        idraw = ImageDraw.Draw(ios_layer)
        idraw.rectangle([SX, SY, SX + SW, SY + 48 * S], fill=(12, 14, 20, 252))
        idraw.rectangle([SX, SY + SH - 24 * S, SX + SW, SY + SH], fill=(12, 14, 20, 252))
        di_w, di_h = 134 * S, 31 * S
        di_x, di_y = SX + (SW - di_w) // 2, SY + 9 * S
        idraw.rounded_rectangle([di_x, di_y, di_x + di_w, di_y + di_h], radius=16 * S, fill=(0, 0, 0, 255), outline=(52, 58, 72, 235), width=S)
        hi_w, hi_h = 160 * S, 5 * S
        idraw.rounded_rectangle([SX + (SW - hi_w) // 2, SY + SH - 13 * S, SX + (SW + hi_w) // 2, SY + SH - 8 * S], radius=3 * S, fill=(242, 245, 250, 235))

        ios_np = np.array(ios_layer)
        ios_np[:, :, 3] = (ios_np[:, :, 3].astype(np.uint16) * mask_np.astype(np.uint16) // 255).astype(np.uint8)
        full = Image.alpha_composite(chrome, Image.fromarray(ios_np))
        ImageDraw.Draw(full).rounded_rectangle([SX, SY, SX + SW, SY + SH], radius=SR, outline=(255, 255, 255, 55), width=S)

        full_1x = np.array(full.resize((1080, 1920), Image.Resampling.LANCZOS))
        mask_1x = np.array(screen_mask_2x.resize((1080, 1920), Image.Resampling.LANCZOS))
        self.overlay_bgr = cv2.cvtColor(full_1x[:, :, :3], cv2.COLOR_RGB2BGR).astype(np.float32)
        self.overlay_a = full_1x[:, :, 3:4].astype(np.float32) / 255.0
        self.mask_f = mask_1x[:, :, None].astype(np.float32) / 255.0
        self.content_rect = (px + 18, py + 18 + 48, pw - 36, ph - 36 - 72)

    def render_mt5(self, raw_mt5_1080x1920: np.ndarray) -> np.ndarray:
        inner = raw_mt5_1080x1920[464:1188, 264:815]
        bg = cv2.GaussianBlur(cv2.resize(inner, (1080, 1920)), (65, 65), 0).astype(np.float32)
        bg = np.clip(bg * 0.22 + np.array([16.0, 12.0, 10.0]), 0, 255)
        cx0, cy0, cw, ch = self.content_rect
        fg_lin = cv2.resize(inner, (cw, ch), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255.0
        fg = np.power(np.clip(fg_lin * 1.36, 0.0, 1.0), 0.78) * 255.0
        scr = np.full((1920, 1080, 3), (14.0, 16.0, 22.0), dtype=np.float32)
        scr[cy0:cy0 + ch, cx0:cx0 + cw] = fg
        comp = bg * (1.0 - self.mask_f) + scr * self.mask_f
        comp = comp * (1.0 - self.overlay_a) + self.overlay_bgr * self.overlay_a
        return np.clip(comp, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------------------
# HyperFrames JS Generators for the 3 Newly Approved Modules (Q-20261128-1838-47ed)
# Safe-zone verified on iPhone TikTok viewer overlay (x=64..880, y=254..1280, clear of right rail & top nav)
# ---------------------------------------------------------------------------

def vs_split_battle_js(
    scene_id: str,
    t_in: float,
    t_out: float,
    pill_text: str,
    headline: str,
    left_badge: str,
    left_main_html: str,
    left_sub_html: str,
    right_badge: str,
    right_main_html: str,
    right_sub_html: str,
) -> str:
    """Module M7 — VS Split-Screen Battle (`รายย่อย 95%` vs `สถาบัน 5%`)."""
    return f"""
      mountScene("{scene_id}", {t_in:.2f}, {t_out:.2f},
        '<div style="position:absolute;left:110px;width:860px;top:270px;text-align:center;">' +
          '<span class="sr-red-pill" style="font-size:21px;padding:6px 16px;border-radius:8px;">{pill_text}</span>' +
          '<div style="font-size:32px;color:#FFFFFF;font-weight:900;margin-top:10px;">{headline}</div>' +
        '</div>' +
        '<div style="position:absolute;left:110px;width:860px;top:455px;display:grid;grid-template-columns:1fr 1fr;gap:20px;">' +
          '<div style="background:rgba(212,40,45,0.20);border:2.5px solid #FF2D40;border-radius:20px;padding:28px 36px;text-align:center;">' +
            '<div style="background:#FF2D40;color:#FFF;font-size:23px;font-weight:900;padding:8px 20px;border-radius:999px;display:inline-block;margin-bottom:16px;">{left_badge}</div>' +
            '<div style="font-size:30px;color:#FFFFFF;font-weight:900;line-height:1.25;margin-bottom:16px;">{left_main_html}</div>' +
            '<div style="background:#140B0E;border-radius:12px;padding:16px 20px;font-size:23px;color:#FF8080;font-weight:800;">{left_sub_html}</div>' +
          '</div>' +
          '<div style="background:rgba(46,229,125,0.14);border:2.5px solid #2EE57D;border-radius:20px;padding:28px 36px;text-align:center;">' +
            '<div style="background:#2EE57D;color:#041A0E;font-size:23px;font-weight:900;padding:8px 20px;border-radius:999px;display:inline-block;margin-bottom:16px;">{right_badge}</div>' +
            '<div style="font-size:30px;color:#FFFFFF;font-weight:900;line-height:1.25;margin-bottom:16px;">{right_main_html}</div>' +
            '<div style="background:#081911;border-radius:12px;padding:16px 20px;font-size:23px;color:#2EE57D;font-weight:800;">{right_sub_html}</div>' +
          '</div>' +
        '</div>' +
        '<div style="position:absolute;left:502px;top:625px;width:76px;height:76px;border-radius:50%;background:#F5B841;color:#111;display:flex;align-items:center;justify-content:center;font-size:32px;font-weight:900;box-shadow:0 0 28px rgba(245,184,65,0.7);">VS</div>'
      , true);
    """.strip()


def margin_call_alert_js(
    scene_id: str,
    t_in: float,
    t_out: float,
    pill_text: str,
    headline: str,
    warn_time: str,
    warn_title: str,
    warn_body: str,
    liq_time: str,
    liq_amount: str,
    liq_body: str,
) -> str:
    """Module M8 — iOS Margin-Call / Stop-Out Push Alert Stack locked to cx = 540px."""
    al1 = f"{scene_id}_al1"
    al2 = f"{scene_id}_al2"
    return f"""
      mountScene("{scene_id}", {t_in:.2f}, {t_out:.2f},
        '<div style="position:absolute;left:110px;width:860px;top:270px;text-align:center;">' +
          '<span class="sr-red-pill" style="font-size:21px;padding:6px 16px;border-radius:8px;">{pill_text}</span>' +
          '<div style="font-size:32px;color:#FFFFFF;font-weight:900;margin-top:10px;">{headline}</div>' +
        '</div>' +
        '<div style="position:absolute;left:110px;width:860px;top:465px;display:flex;flex-direction:column;gap:22px;">' +
          '<div id="{al1}" style="background:rgba(22,26,36,0.92);backdrop-filter:blur(16px);border:2px solid rgba(245,184,65,0.75);border-radius:26px;padding:28px 36px;box-shadow:0 22px 50px rgba(0,0,0,0.88);">' +
            '<div style="display:flex;justify-content:space-between;font-size:21px;color:#F5B841;font-weight:900;margin-bottom:10px;"><span>TRADING TERMINAL · ALERT</span><span>{warn_time}</span></div>' +
            '<div style="font-size:30px;color:#FFFFFF;font-weight:900;">{warn_title}</div>' +
            '<div style="font-size:23px;color:#B8C2D4;font-weight:700;margin-top:6px;">{warn_body}</div>' +
          '</div>' +
          '<div id="{al2}" style="background:rgba(48,12,18,0.95);border:3px solid #FF2D40;border-radius:26px;padding:28px 36px;box-shadow:0 24px 55px rgba(255,45,64,0.35);opacity:0;">' +
            '<div style="display:flex;justify-content:space-between;font-size:21px;color:#FF8080;font-weight:900;margin-bottom:10px;"><span>SYSTEM LIQUIDATION · STOP OUT</span><span>{liq_time}</span></div>' +
            '<div style="font-family:JetBrains Mono,monospace;font-size:40px;color:#FF3B47;font-weight:900;">{liq_amount}</div>' +
            '<div style="font-size:24px;color:#FFFFFF;font-weight:800;margin-top:8px;">{liq_body}</div>' +
          '</div>' +
        '</div>'
      , true);
      tl.fromTo("#{al1}", {{ y: -40, opacity: 0 }}, {{ y: 0, opacity: 1, duration: 0.32, ease: "back.out(1.8)" }}, {t_in + 0.30:.2f});
      tl.fromTo("#{al2}", {{ scale: 0.88, opacity: 0 }}, {{ scale: 1.0, opacity: 1, duration: 0.28, ease: "back.out(2.2)" }}, {t_in + 1.40:.2f});
      tl.to("#{al2}", {{ x: -10, duration: 0.06, yoyo: true, repeat: 5 }}, {t_in + 1.70:.2f});
    """.strip()


def xray_candle_anatomy_js(
    scene_id: str,
    t_in: float,
    t_out: float,
    pill_text: str,
    headline: str,
    z1_title: str,
    z1_desc: str,
    z2_title: str,
    z2_desc: str,
    z3_title: str,
    z3_desc: str,
) -> str:
    """Module M9 — X-Ray Single Candle Anatomy locked to cx = 540px (y=445..1025 < right rail)."""
    z1, z2, z3 = f"{scene_id}_z1", f"{scene_id}_z2", f"{scene_id}_z3"
    return f"""
      mountScene("{scene_id}", {t_in:.2f}, {t_out:.2f},
        '<div style="position:absolute;left:110px;width:860px;top:270px;text-align:center;">' +
          '<span class="sr-red-pill" style="font-size:21px;padding:6px 16px;border-radius:8px;">{pill_text}</span>' +
          '<div style="font-size:32px;color:#FFFFFF;font-weight:900;margin-top:10px;">{headline}</div>' +
        '</div>' +
        '<div style="position:absolute;left:110px;width:860px;top:445px;background:#0E131D;border:2px solid rgba(255,255,255,0.16);border-radius:22px;padding:24px;height:580px;">' +
          '<svg width="810" height="532" viewBox="0 0 810 532">' +
            '<line x1="160" y1="35" x2="160" y2="185" stroke="#2EE57D" stroke-width="10" stroke-linecap="round"/>' +
            '<rect x="110" y="185" width="100" height="125" rx="8" fill="#FF2D40" stroke="#FFF" stroke-width="3"/>' +
            '<line x1="160" y1="310" x2="160" y2="495" stroke="#F5B841" stroke-width="10" stroke-linecap="round"/>' +
            '<line x1="210" y1="100" x2="295" y2="100" stroke="#2EE57D" stroke-width="4" stroke-dasharray="8 6"/>' +
            '<line x1="225" y1="248" x2="295" y2="248" stroke="#FF2D40" stroke-width="4" stroke-dasharray="8 6"/>' +
            '<line x1="210" y1="415" x2="295" y2="415" stroke="#F5B841" stroke-width="4" stroke-dasharray="8 6"/>' +
          '</svg>' +
          '<div id="{z1}" style="position:absolute;left:315px;top:46px;width:515px;background:rgba(46,229,125,0.16);border-left:6px solid #2EE57D;border-radius:12px;padding:14px 20px;">' +
            '<div style="font-size:21px;color:#2EE57D;font-weight:900;">{z1_title}</div>' +
            '<div style="font-size:25px;color:#FFFFFF;font-weight:800;">{z1_desc}</div>' +
          '</div>' +
          '<div id="{z2}" style="position:absolute;left:315px;top:206px;width:515px;background:rgba(255,45,64,0.18);border-left:6px solid #FF2D40;border-radius:12px;padding:14px 20px;">' +
            '<div style="font-size:21px;color:#FF8080;font-weight:900;">{z2_title}</div>' +
            '<div style="font-size:25px;color:#FFFFFF;font-weight:800;">{z2_desc}</div>' +
          '</div>' +
          '<div id="{z3}" style="position:absolute;left:315px;top:368px;width:515px;background:rgba(245,184,65,0.18);border-left:6px solid #F5B841;border-radius:12px;padding:14px 20px;">' +
            '<div style="font-size:21px;color:#F5B841;font-weight:900;">{z3_title}</div>' +
            '<div style="font-size:25px;color:#FFFFFF;font-weight:800;">{z3_desc}</div>' +
          '</div>' +
        '</div>'
      , true);
      tl.fromTo("#{z1}", {{ x: 25, opacity: 0 }}, {{ x: 0, opacity: 1, duration: 0.28 }}, {t_in + 0.40:.2f});
      tl.fromTo("#{z2}", {{ x: 25, opacity: 0 }}, {{ x: 0, opacity: 1, duration: 0.28 }}, {t_in + 1.15:.2f});
      tl.fromTo("#{z3}", {{ x: 25, opacity: 0 }}, {{ x: 0, opacity: 1, duration: 0.28 }}, {t_in + 1.90:.2f});
    """.strip()


def grade_upper_half_cover_bg(raw_bgr: np.ndarray, y_scrim_start: int = 720) -> np.ndarray:
    """
    Grades a Full-Bleed Upper-Half Cover BG (CEO Q-20261129-0436-1a3d):
    - Keeps the upper half (y = 0..840px) vivid & full-bleed right to the top border (no empty black ceiling)
    - Smoothly fades y = y_scrim_start..1920px into deep editorial black (#020203) so the 102-122px Zone 1
      typography at y = 858..1445px never covers the hero subject and achieves >=15:1 contrast.
    """
    out = cv2.resize(raw_bgr, (1080, 1920), interpolation=cv2.INTER_CUBIC).astype(np.float32)
    h_grad = 1920 - y_scrim_start
    t = np.linspace(0.0, 1.0, h_grad, dtype=np.float32)
    alpha = np.clip((t / 0.42) ** 1.25, 0.0, 0.996).reshape(h_grad, 1, 1)
    ink = np.array([3.0, 2.0, 2.0], dtype=np.float32).reshape(1, 1, 3)
    out[y_scrim_start:] = out[y_scrim_start:] * (1.0 - alpha) + ink * alpha
    return np.clip(out, 0, 255).astype(np.uint8)


# True horizontal center of 1080x1920 (and of the 19.5:9 iPhone viewport x=54..1026) is cx = 540px.
# Above y = 1040px there is ZERO TikTok right-rail icon overlap, so EVERY stage frame, card, and cover
# stack MUST lock to cx = 540px (CEO rulings Q-20261202-1459-e4c6 & Q-20261202-1501-e928).
CANVAS_CX = 540
CENTERED_STAGE_RECT = (110, 468, 860, 560)  # (sx, sy, sw, sh): x=110..970 (cx=540.0), y=468..1028 (<1045 right rail!)


def find_document_ink_lines(
    img_bgr: np.ndarray,
    ink_thresh: int = 215,
    min_ink_px: int = 8,
    min_line_h: int = 6,
) -> list[tuple[int, int, int, int]]:
    """
    Measures exact pixel bounding boxes (x0, y0, x1, y1) of text lines on a light-paper document
    directly from grayscale ink projection — eliminating manual coordinate guessing forever.
    """
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
    ink = gray < ink_thresh
    row_counts = ink.sum(axis=1)
    boxes: list[tuple[int, int, int, int]] = []
    in_line = False
    y0 = 0
    for y, cnt in enumerate(row_counts):
        if cnt >= min_ink_px and not in_line:
            in_line = True
            y0 = y
        elif cnt < min_ink_px and in_line:
            in_line = False
            if y - y0 >= min_line_h:
                cols = np.where(ink[y0:y, :].sum(axis=0) > 0)[0]
                if len(cols) > 0:
                    boxes.append((int(cols.min()), int(y0), int(cols.max()), int(y)))
    return boxes


def merge_line_boxes(
    boxes: Sequence[tuple[int, int, int, int]],
    pad_x: int = 8,
    pad_y: int = 4,
) -> tuple[int, int, int, int]:
    """Combines one or more measured line boxes into a tight, padded highlight rectangle."""
    assert len(boxes) > 0, "merge_line_boxes requires at least 1 box"
    return (
        min(b[0] for b in boxes) - pad_x,
        min(b[1] for b in boxes) - pad_y,
        max(b[2] for b in boxes) + pad_x,
        max(b[3] for b in boxes) + pad_y,
    )


def render_centered_smart_zoom(
    canvas: np.ndarray,
    board_bgr: np.ndarray,
    rel_t: float,
    highlights: Sequence[tuple[float, tuple[int, int, int, int]]],
    content_bounds: tuple[int, int, int, int],
    zoom_dur: float = 1.8,
    dark_theme: bool = False,
    stage_rect: tuple[int, int, int, int] = CENTERED_STAGE_RECT,
    accent_bgr: tuple[int, int, int] = (45, 40, 212),
) -> np.ndarray:
    """
    Renders a Smart-Zoom evidence board inside a mathematically center-locked stage (cx == 540px):
      1. Asserts `sx + sw / 2 == 540` so no box can ever appear shifted left or right on the phone screen.
      2. Sweeps pixel-measured highlight boxes directly onto `board_bgr` before cropping so highlights
         stay 100% locked to the exact glyphs at every zoom frame.
      3. Automatically computes zoom camera `(cx_end, cy_end, vw_end)` from `content_bounds` with symmetrical
         horizontal padding so ZERO letters on the left or right edge are ever clipped.
    """
    sx, sy, sw, sh = stage_rect
    assert abs((sx + sw / 2.0) - CANVAS_CX) < 0.6, f"Stage not centered at {CANVAS_CX}: rect={stage_rect}"

    work = board_bgr.copy()
    wh, ww = work.shape[:2]
    bx0, by0, bx1, by1 = content_bounds

    # Verify every highlight sits inside content_bounds (never clipped!)
    for _, (hx0, hy0, hx1, hy1) in highlights:
        assert hx0 >= bx0 - 4 and hx1 <= bx1 + 4, (
            f"Highlight {(hx0, hy0, hx1, hy1)} exceeds content_bounds {content_bounds} — widen content_bounds!"
        )

    for t_start, (hx0, hy0, hx1, hy1) in highlights:
        p = max(0.0, min(1.0, (rel_t - t_start) / 0.70))
        if p > 0.0:
            x0c, y0c = max(0, hx0), max(0, hy0)
            x1c = min(ww, int(round(hx0 + (hx1 - hx0) * p)))
            y1c = min(wh, hy1)
            if x1c > x0c and y1c > y0c:
                ov = work.copy()
                if dark_theme:
                    # Warm gold-amber translucent glow + crisp border on dark UI screenshots
                    cv2.rectangle(ov, (x0c, y0c), (x1c, y1c), (45, 190, 255), -1)
                    work = cv2.addWeighted(ov, 0.24, work, 0.76, 0)
                    cv2.rectangle(work, (x0c, y0c), (x1c, y1c), (65, 205, 255), 3, cv2.LINE_AA)
                else:
                    # Multiply-style warm highlighter on white paper so black serif text stays 100% crisp!
                    roi = work[y0c:y1c, x0c:x1c].astype(np.float32)
                    # Tint white (255,255,255) -> warm marker yellow BGR (120, 238, 255) while keeping black ink (0,0,0) dark!
                    tint = np.array([120.0 / 255.0, 238.0 / 255.0, 1.0], dtype=np.float32).reshape(1, 1, 3)
                    work[y0c:y1c, x0c:x1c] = np.clip(roi * tint, 0, 255).astype(np.uint8)

    u = max(0.0, min(1.0, (rel_t - 0.35) / max(0.2, zoom_dur)))
    e = 3.0 * u * u - 2.0 * u * u * u

    aspect = float(sh) / float(sw)
    # Start slightly wider around center, ease smoothly into exact centered content_bounds + symmetrical 36px margin
    target_cx = 0.5 * (bx0 + bx1)
    target_cy = 0.5 * (by0 + by1)
    min_vw_for_height = int(round(((by1 - by0) + 56) / aspect))
    vw1 = min(ww, max((bx1 - bx0) + 72, min_vw_for_height, 520))
    vw0 = min(ww, max(vw1 + 140, int(round(ww * 0.92))))

    vw = int(round(vw0 + (vw1 - vw0) * e))
    vh = min(wh, int(round(vw * aspect)))
    cx = int(round((ww * 0.5) * (1.0 - e) + target_cx * e))
    cy = int(round(target_cy))

    x0 = max(0, min(ww - vw, cx - vw // 2))
    y0 = max(0, min(wh - vh, cy - vh // 2))
    assert x0 <= bx0 + 2 and x0 + vw >= bx1 - 2, f"Horizontal clip detected: crop={x0}..{x0+vw} vs bounds={bx0}..{bx1}"

    crop = work[y0:y0 + vh, x0:x0 + vw]
    interp = cv2.INTER_AREA if vw > sw else cv2.INTER_CUBIC
    vp = cv2.resize(crop, (sw, sh), interpolation=interp)

    # Symmetrical soft drop shadow + crisp centered border
    canvas[sy + 12:sy + sh + 16, sx + 10:sx + sw + 10] = (canvas[sy + 12:sy + sh + 16, sx + 10:sx + sw + 10] * 0.25).astype(np.uint8)
    canvas[sy:sy + sh, sx:sx + sw] = vp
    cv2.rectangle(canvas, (sx, sy), (sx + sw, sy + sh), accent_bgr, 4, cv2.LINE_AA)
    cv2.rectangle(canvas, (sx - 1, sy - 1), (sx + sw + 1, sy + sh + 1), (255, 255, 255), 1, cv2.LINE_AA)
    return canvas


# ---------------------------------------------------------------------------
# §6i Frame Geometry (HARD, CEO 2026-12-06, Q-20261206-1451-1942 -> Q-20261206-1521-eb55):
#   1. Image frames keep 36px inner matte padding on all 4 sides; text cards 28px top/bottom x 36px left/right.
#   2. Highlight boxes are measured directly from final 1080x1920 glyph pixels with EQUAL 4-side padding
#      (default 12px) and stroke drawn strictly OUTSIDE the padding (dx=0.0, dy=0.0).
#   3. BL head frame replaces the face-cropped M5 circle: 460x505px rounded rect at cx=540 with >=72px headroom
#      above cap and >=128px clearance each side.
#   4. Module M10 (rumor_truth_flip_m10_js): Breaking-rumor vs truth-flip animated SVG timeline.
# ---------------------------------------------------------------------------

SECTION_6I_IMAGE_INNER_PAD = 36
SECTION_6I_HIGHLIGHT_PAD = 12
SECTION_6I_HEAD_FRAME = (310, 340, 460, 505, 30)  # (px, py, pw, ph, radius), cx = 540.0


def make_centered_padded_stage(
    canvas: np.ndarray,
    board_bgr: np.ndarray,
    content_crop: tuple[int, int, int, int],
    stage_rect: tuple[int, int, int, int] = CENTERED_STAGE_RECT,
    inner_pad: int = SECTION_6I_IMAGE_INNER_PAD,
    accent_bgr: tuple[int, int, int] = (45, 40, 212),
) -> tuple[np.ndarray, dict]:
    """
    Renders `board_bgr[by0:by1, bx0:bx1]` inside a mathematically centered stage (`cx == 540.0px`)
    with generous equal `inner_pad` (36px) matte padding on all 4 sides so image content never hugs
    the frame border. Returns `(canvas, transform_info)` for exact coordinate mapping.
    """
    sx, sy, sw, sh = stage_rect
    assert abs((sx + sw / 2.0) - CANVAS_CX) < 0.6, f"Stage not centered at {CANVAS_CX}: {stage_rect}"
    assert inner_pad >= 24, f"inner_pad must be >=24px (§6i recommends 36px), got {inner_pad}"

    bx0, by0, bx1, by1 = content_crop
    src = board_bgr[by0:by1, bx0:bx1]
    matte_bgr = tuple(int(v) for v in np.median(src[:8, :8].reshape(-1, 3), axis=0))

    canvas[sy + 12:sy + sh + 16, sx + 10:sx + sw + 10] = (
        canvas[sy + 12:sy + sh + 16, sx + 10:sx + sw + 10] * 0.25
    ).astype(np.uint8)
    canvas[sy:sy + sh, sx:sx + sw] = matte_bgr

    avail_w = sw - 2 * inner_pad
    avail_h = sh - 2 * inner_pad
    scale = min(avail_w / float(src.shape[1]), avail_h / float(src.shape[0]))
    nw, nh = int(round(src.shape[1] * scale)), int(round(src.shape[0] * scale))
    rs = cv2.resize(src, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC)
    ox = sx + (sw - nw) // 2
    oy = sy + (sh - nh) // 2
    canvas[oy:oy + nh, ox:ox + nw] = rs

    cv2.rectangle(canvas, (sx, sy), (sx + sw, sy + sh), accent_bgr, 4, cv2.LINE_AA)
    cv2.rectangle(canvas, (sx - 1, sy - 1), (sx + sw + 1, sy + sh + 1), (220, 225, 235), 1, cv2.LINE_AA)
    return canvas, {"bx0": bx0, "by0": by0, "ox": ox, "oy": oy, "scale": scale, "stage_rect": list(stage_rect), "inner_pad": inner_pad}


def measure_glyph_bbox_1080(
    rendered_1080_bgr: np.ndarray,
    roi: tuple[int, int, int, int],
    dark_ui: bool = True,
    thresh: int = 40,
) -> tuple[int, int, int, int]:
    """
    Measures the exact tight glyph pixel bounding box `(gx0, gy0, gx1, gy1)` directly on the
    final rendered 1080x1920 image inside `roi=(rx0, ry0, rx1, ry1)` (§6i rule 2).
    """
    rx0, ry0, rx1, ry1 = roi
    patch = rendered_1080_bgr[ry0:ry1, rx0:rx1].astype(np.float32)
    if dark_ui:
        bg = np.median(patch.reshape(-1, 3), axis=0)
        fg = np.max(np.abs(patch - bg), axis=2) > thresh
    else:
        gray = cv2.cvtColor(rendered_1080_bgr[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)
        fg = gray < (255 - thresh)
    ys, xs = np.where(fg)
    assert len(xs) > 6 and len(ys) > 4, f"No glyphs found in roi={roi}"
    return (rx0 + int(xs.min()), ry0 + int(ys.min()), rx0 + int(xs.max()), ry0 + int(ys.max()))


def draw_symmetrical_highlight(
    canvas: np.ndarray,
    glyph_bbox: tuple[int, int, int, int],
    pad_px: int = SECTION_6I_HIGHLIGHT_PAD,
    progress: float = 1.0,
    stroke_px: int = 2,
    border_bgr: tuple[int, int, int] = (65, 205, 255),
    fill_bgr: tuple[int, int, int] = (45, 190, 255),
    dark_ui: bool = True,
) -> dict:
    """
    Draws a §6i-compliant highlight box with STRICTLY EQUAL padding on all 4 sides (`pad_px`)
    and `stroke_px` drawn strictly OUTSIDE the inner padding box (`dx == 0.0, dy == 0.0`).
    Raises AssertionError if any side differs or center drifts.
    """
    gx0, gy0, gx1, gy1 = glyph_bbox
    ix0, iy0 = gx0 - pad_px, gy0 - pad_px
    ix1, iy1 = gx1 + pad_px, gy1 + pad_px
    cur_ix1 = int(round(ix0 + (ix1 - ix0) * max(0.0, min(1.0, progress))))
    if cur_ix1 > ix0:
        if dark_ui:
            ov = canvas.copy()
            cv2.rectangle(ov, (ix0, iy0), (cur_ix1, iy1), fill_bgr, -1)
            canvas[iy0:iy1 + 1, ix0:cur_ix1 + 1] = cv2.addWeighted(
                ov[iy0:iy1 + 1, ix0:cur_ix1 + 1], 0.20,
                canvas[iy0:iy1 + 1, ix0:cur_ix1 + 1], 0.80, 0,
            )
            s = stroke_px
            canvas[iy0 - s:iy0, ix0 - s:cur_ix1 + s + 1] = border_bgr
            canvas[iy1 + 1:iy1 + 1 + s, ix0 - s:cur_ix1 + s + 1] = border_bgr
            canvas[iy0 - s:iy1 + 1 + s, ix0 - s:ix0] = border_bgr
            canvas[iy0 - s:iy1 + 1 + s, cur_ix1 + 1:cur_ix1 + 1 + s] = border_bgr
        else:
            roi = canvas[iy0:iy1 + 1, ix0:cur_ix1 + 1].astype(np.float32)
            tint = np.array([120.0 / 255.0, 238.0 / 255.0, 1.0], dtype=np.float32).reshape(1, 1, 3)
            canvas[iy0:iy1 + 1, ix0:cur_ix1 + 1] = np.clip(roi * tint, 0, 255).astype(np.uint8)

    pad_top, pad_bottom = gy0 - iy0, iy1 - gy1
    pad_left, pad_right = gx0 - ix0, ix1 - gx1
    dx = round(0.5 * (ix0 + ix1) - 0.5 * (gx0 + gx1), 3)
    dy = round(0.5 * (iy0 + iy1) - 0.5 * (gy0 + gy1), 3)
    assert pad_top == pad_bottom == pad_left == pad_right == pad_px, (
        f"Unequal highlight padding: {(pad_top, pad_bottom, pad_left, pad_right)}"
    )
    assert abs(dx) < 0.01 and abs(dy) < 0.01, f"Highlight off-center: dx={dx}, dy={dy}"
    return {
        "glyph_bbox": [gx0, gy0, gx1, gy1],
        "inner_box": [ix0, iy0, ix1, iy1],
        "outer_box": [ix0 - stroke_px, iy0 - stroke_px, ix1 + stroke_px, iy1 + stroke_px],
        "padding_px": {"top": pad_top, "bottom": pad_bottom, "left": pad_left, "right": pad_right},
        "dx": dx,
        "dy": dy,
    }


class BLHeadFrameRenderer:
    """
    §6i Rule 3 — Replaces the face-cropped M5 circle with a rounded editorial portrait frame
    (460x505px centered at cx=540) showing full head + cap + shoulders with >=72px headroom
    above the cap and >=128px side clearance so head motion never touches the border.
    """

    def __init__(self, px: int = 310, py: int = 340, pw: int = 460, ph: int = 505, radius: int = 30):
        assert abs((px + pw / 2.0) - CANVAS_CX) < 0.6, f"Head frame not centered: px={px}, pw={pw}"
        self.px, self.py, self.pw, self.ph, self.radius = px, py, pw, ph, radius
        S = 2
        m_im = Image.new("L", (pw * S, ph * S), 0)
        ImageDraw.Draw(m_im).rounded_rectangle([0, 0, pw * S - 1, ph * S - 1], radius=radius * S, fill=255)
        self.mask_f = np.array(m_im.resize((pw, ph), Image.Resampling.LANCZOS), dtype=np.float32)[:, :, None] / 255.0

        b_im = Image.new("RGBA", (pw * S, ph * S), (0, 0, 0, 0))
        bdr = ImageDraw.Draw(b_im)
        bdr.rounded_rectangle([2, 2, pw * S - 3, ph * S - 3], radius=radius * S, outline=(212, 40, 45, 255), width=6 * S)
        bdr.rounded_rectangle(
            [7 * S, 7 * S, pw * S - 7 * S - 1, ph * S - 7 * S - 1],
            radius=max(6, radius - 5) * S,
            outline=(239, 190, 61, 185),
            width=2 * S,
        )
        b_1x = np.array(b_im.resize((pw, ph), Image.Resampling.LANCZOS))
        self.b_bgr = cv2.cvtColor(b_1x[:, :, :3], cv2.COLOR_RGB2BGR).astype(np.float32)
        self.b_a = b_1x[:, :, 3:4].astype(np.float32) / 255.0

    def draw(self, canvas: np.ndarray, raw_lip_frame: np.ndarray, py_override: int | None = None) -> None:
        h, w = raw_lip_frame.shape[:2]
        # Scale proportionally to width 640 so 640x1024 and 1080x1920 lipsync clips get identical generous headroom!
        if w != 640:
            s = 640.0 / float(w)
            raw_lip_frame = cv2.resize(raw_lip_frame, (640, int(round(h * s))), interpolation=cv2.INTER_AREA)
        top_strip = cv2.resize(raw_lip_frame[0:18, :], (640, 42), interpolation=cv2.INTER_CUBIC)
        ext = np.vstack([top_strip, raw_lip_frame[0:min(raw_lip_frame.shape[0], 660), :]])
        card = cv2.resize(ext, (self.pw, self.ph), interpolation=cv2.INTER_AREA).astype(np.float32)

        px = self.px
        py = self.py if py_override is None else py_override
        pw, ph = self.pw, self.ph
        canvas[py + 14:py + ph + 18, px + 10:px + pw + 10] = (
            canvas[py + 14:py + ph + 18, px + 10:px + pw + 10] * 0.30
        ).astype(np.uint8)
        roi = canvas[py:py + ph, px:px + pw].astype(np.float32)
        blended = roi * (1.0 - self.mask_f) + card * self.mask_f
        blended = blended * (1.0 - self.b_a) + self.b_bgr * self.b_a
        canvas[py:py + ph, px:px + pw] = np.clip(blended, 0, 255).astype(np.uint8)


def rumor_truth_flip_m10_js(
    scene_id: str,
    t_in: float,
    t_out: float,
    pill_text: str,
    headline: str,
    chart_label: str,
    chart_stat: str,
    s1_tag: str,
    s1_body: str,
    s1_badge: str,
    s2_tag: str,
    s2_strike: str,
    s2_flip: str,
    s2_badge: str,
    s3_tag: str,
    s3_body: str,
    s3_badge: str,
) -> str:
    """
    Module M10 (Approved Q-20261206-1521-eb55, EP65) — Breaking-Rumor vs Truth-Flip Timeline:
    Animated SVG price-drop + rebound sparkline synced to 3 generously padded step cards (cx=540, 34x36px).
    """
    inner = (
        '<div style="position:absolute;left:110px;width:860px;top:290px;text-align:center;">'
        f'<span class="sr-red-pill" style="font-size:21px;padding:8px 22px;border-radius:10px;">{pill_text}</span>'
        f'<div style="font-size:32px;font-weight:900;color:#FFF;margin-top:12px;">{headline}</div>'
        '</div>'
        '<div style="position:absolute;left:110px;width:860px;top:430px;background:rgba(14,18,27,0.96);border:2px solid rgba(255,255,255,0.16);border-radius:24px;padding:34px 36px;box-shadow:0 26px 60px rgba(0,0,0,0.85);">'
        '  <div style="background:#090C12;border:1.5px solid rgba(255,255,255,0.10);border-radius:16px;padding:22px 24px;margin-bottom:26px;">'
        '    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">'
        f'      <span style="font-size:20px;font-weight:800;color:#A6B0BE;">{chart_label}</span>'
        f'      <span style="font-size:26px;font-weight:900;color:#FF3B47;">{chart_stat}</span>'
        '    </div>'
        '    <svg width="738" height="170" viewBox="0 0 738 170">'
        '      <line x1="0" y1="32" x2="738" y2="32" stroke="rgba(255,255,255,0.12)" stroke-dasharray="6 6" stroke-width="2"/>'
        '      <line x1="0" y1="142" x2="738" y2="142" stroke="rgba(255,59,71,0.22)" stroke-dasharray="6 6" stroke-width="2"/>'
        f'      <path id="{scene_id}_drop" d="M 14 34 L 130 42 L 210 56 L 285 112 L 355 142 L 420 134" fill="none" stroke="#FF2D40" stroke-width="6" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="520" stroke-dashoffset="520"/>'
        f'      <path id="{scene_id}_bounce" d="M 420 134 L 505 116 L 590 88 L 722 72" fill="none" stroke="#2EE57D" stroke-width="6" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="360" stroke-dashoffset="360"/>'
        f'      <circle id="{scene_id}_d1" cx="130" cy="42" r="9" fill="#EFBE3D" opacity="0"/>'
        f'      <circle id="{scene_id}_d2" cx="420" cy="134" r="10" fill="#FF2D40" opacity="0"/>'
        f'      <circle id="{scene_id}_d3" cx="722" cy="72" r="10" fill="#2EE57D" opacity="0"/>'
        '    </svg>'
        '  </div>'
        '  <div style="display:flex;flex-direction:column;gap:16px;">'
        f'    <div id="{scene_id}_n1" style="opacity:0;background:rgba(36,28,12,0.92);border-left:8px solid #EFBE3D;border-radius:14px;padding:20px 28px;display:flex;justify-content:space-between;align-items:center;">'
        f'      <div><div style="font-size:19px;font-weight:900;color:#EFBE3D;">{s1_tag}</div>'
        f'      <div style="font-size:25px;font-weight:800;color:#FFF;margin-top:4px;">{s1_body}</div></div>'
        f'      <div style="font-size:24px;font-weight:900;color:#FF6B70;white-space:nowrap;">{s1_badge}</div>'
        '    </div>'
        f'    <div id="{scene_id}_n2" style="opacity:0;background:rgba(56,14,20,0.95);border:2px solid #FF2D40;border-left:8px solid #FF2D40;border-radius:14px;padding:20px 28px;display:flex;justify-content:space-between;align-items:center;">'
        f'      <div><div style="font-size:19px;font-weight:900;color:#FF8080;">{s2_tag}</div>'
        f'      <div style="font-size:25px;font-weight:800;color:#FFF;margin-top:4px;"><span style="text-decoration:line-through;color:#FF8080;margin-right:10px;">{s2_strike}</span>{s2_flip}</div></div>'
        f'      <div style="background:#FF2D40;color:#FFF;font-size:18px;font-weight:900;padding:6px 14px;border-radius:8px;white-space:nowrap;">{s2_badge}</div>'
        '    </div>'
        f'    <div id="{scene_id}_n3" style="opacity:0;background:rgba(14,34,24,0.94);border-left:8px solid #2EE57D;border-radius:14px;padding:20px 28px;display:flex;justify-content:space-between;align-items:center;">'
        f'      <div><div style="font-size:19px;font-weight:900;color:#2EE57D;">{s3_tag}</div>'
        f'      <div style="font-size:25px;font-weight:800;color:#FFF;margin-top:4px;">{s3_body}</div></div>'
        f'      <div style="font-size:22px;font-weight:900;color:#2EE57D;white-space:nowrap;">{s3_badge}</div>'
        '    </div>'
        '  </div>'
        '</div>'
    )
    return (
        f"mountScene({json.dumps(scene_id)}, {t_in:.2f}, {t_out:.2f}, {json.dumps(inner)}, true);\n"
        f'tl.to("#{scene_id}_n1", {{opacity:1, duration:0.30, ease:"power2.out"}}, {t_in + 0.25:.2f});\n'
        f'tl.to("#{scene_id}_d1", {{opacity:1, duration:0.18}}, {t_in + 0.35:.2f});\n'
        f'tl.to("#{scene_id}_drop", {{strokeDashoffset:0, duration:1.10, ease:"power2.inOut"}}, {t_in + 0.45:.2f});\n'
        f'tl.to("#{scene_id}_d2", {{opacity:1, duration:0.18}}, {t_in + 1.50:.2f});\n'
        f'tl.fromTo("#{scene_id}_n2", {{scale:0.93, opacity:0}}, {{scale:1.0, opacity:1, duration:0.32, ease:"back.out(1.8)"}}, {t_in + 1.65:.2f});\n'
        f'tl.to("#{scene_id}_n2", {{x:-8, duration:0.05, yoyo:true, repeat:5}}, {t_in + 1.98:.2f});\n'
        f'tl.to("#{scene_id}_bounce", {{strokeDashoffset:0, duration:0.95, ease:"power2.out"}}, {t_in + 2.45:.2f});\n'
        f'tl.to("#{scene_id}_d3", {{opacity:1, duration:0.18}}, {t_in + 3.35:.2f});\n'
        f'tl.fromTo("#{scene_id}_n3", {{y:18, opacity:0}}, {{y:0, opacity:1, duration:0.32, ease:"power2.out"}}, {t_in + 2.60:.2f});'
    )


def stockrichter_hook_cover_css() -> str:
    """
    Returns the exact @stockrichter 1:1 Zone 1 Hook Cover CSS locked to TRUE horizontal center cx = 540px:
    - Normalizes `.sr-scene` to `left:0px; width:1080px;` so every child coordinate is true 0..1080 canvas px!
    - `.sr1-stack` sits at `left:110px; width:860px;` -> exact mathematical center cx = 540.0px!
    """
    return """
      .sr-scene { left:0px !important; width:1080px !important; }
      .cap { left:214px !important; right:214px !important; font-size:27px !important; line-height:1.34 !important; padding:14px 22px !important; }
      .bl-legal { left:110px !important; right:110px !important; }
      .sr1-stack { position:absolute; left:110px; width:860px; top:858px; display:flex; flex-direction:column; align-items:center; text-align:center; }
      .sr1-top-bar { height:71px; padding:0 30px; background:#D6292D; border-radius:0px; display:inline-flex; align-items:center; justify-content:center; font-family:'Kanit',sans-serif !important; font-weight:600; font-size:39px; line-height:1; color:#FFFFFF; letter-spacing:0.01em; white-space:nowrap; }
      .sr1-h1 { margin-top:26px; font-family:'Kanit',sans-serif !important; font-weight:600; line-height:1.07; color:#FFFFFF; text-shadow:0 4px 20px rgba(0,0,0,0.88); white-space:nowrap; }
      .sr1-h2-gold { margin-top:4px; font-family:'Kanit',sans-serif !important; font-weight:600; line-height:1.07; color:#EFBE3D; text-shadow:0 4px 20px rgba(0,0,0,0.88); white-space:nowrap; }
      .sr1-h2-white { margin-top:2px; font-family:'Kanit',sans-serif !important; font-weight:600; line-height:1.05; color:#FFFFFF; text-shadow:0 4px 20px rgba(0,0,0,0.88); white-space:nowrap; }
      .sr1-rule { width:598px; height:14px; background:#D6292D; border-radius:0px; margin-top:32px; }
      .sr1-bot-box { margin-top:42px; height:99px; padding:0 40px; background:#D6292D; border-radius:0px; display:inline-flex; align-items:center; justify-content:center; font-family:'Kanit',sans-serif !important; font-weight:600; font-size:48px; line-height:1; color:#FFFFFF; white-space:nowrap; }
    """.strip()


def stockrichter_hook_cover_js(
    scene_id: str,
    t_in: float,
    t_out: float,
    top_bar: str,
    line1: str,
    line2: str,
    bot_box: str,
    variant: str = "1A",
    line1_px: int | None = None,
    line2_px: int | None = None,
) -> str:
    """
    Emits HyperFrames JS for the CEO-approved @stockrichter 1:1 Zone 1 Hook Cover (Q-20261129-0436-1a3d).
    - variant='1A': White Line 1 (default 112px) + Warm Gold #EFBE3D Line 2 (default 104px)
    - variant='1B': White Setup Line 1 (default 96px) + Giant Pure-White Scale Line 2 (default 122px)
    - Locked 100% visible at t=0.00s (Frame 0) when t_in == 0 so FYP scroll-stop & thumbnail show full text instantly.
    """
    is_1b = variant.upper() == "1B"
    s1 = line1_px or (96 if is_1b else 112)
    s2 = line2_px or (122 if is_1b else 104)
    cls2 = "sr1-h2-white" if is_1b else "sr1-h2-gold"
    init_js = (
        f'tl.set("#{scene_id}", {{ opacity: 1 }}, 0);'
        if t_in <= 0.001
        else f'tl.set("#{scene_id}", {{ opacity: 0 }}, 0); tl.set("#{scene_id}", {{ opacity: 1 }}, {t_in:.2f});'
    )
    return f"""
      stage.appendChild(el(
        '<div class="sr-scene" id="{scene_id}" style="opacity:0;">' +
          '<div class="sr1-stack">' +
            '<div class="sr1-top-bar">{top_bar}</div>' +
            '<div class="sr1-h1" style="font-size:{s1}px;">{line1}</div>' +
            '<div class="{cls2}" style="font-size:{s2}px;">{line2}</div>' +
            '<div class="sr1-rule"></div>' +
            '<div class="sr1-bot-box">{bot_box}</div>' +
          '</div>' +
        '</div>'
      ));
      {init_js}
      tl.to("#{scene_id}", {{ opacity: 0, duration: 0.12 }}, {t_out - 0.12:.2f});
    """.strip()


def _self_test() -> int:
    ep30_plan = [
        "M2_web_smart_zoom",
        "M1_real_news_footage",
        "M5_bl_narrator_ring",
        "M3_real_mt5_chart",
        "M4_tangible_scale_grid",
        "M6_bl_action_montage",
    ]
    ok, errs = validate_nonlinear_plan(ep30_plan)
    assert ok, f"EP.30 plan failed: {errs}"

    next_ep_plan = [
        "M7_vs_split_battle",
        "M2_web_smart_zoom",
        "M8_margin_call_alert",
        "M9_xray_candle_anatomy",
        "M4_tangible_scale_grid",
    ]
    ok2, errs2 = validate_nonlinear_plan(next_ep_plan)
    assert ok2, f"New 9-module plan failed: {errs2}"

    bad_plan = ["M1_real_news_footage", "M1_real_news_footage", "M2_web_smart_zoom"]
    ok_bad, _ = validate_nonlinear_plan(bad_plan)
    assert not ok_bad, "Expected duplicate rejection"

    assert "VS" in vs_split_battle_js("t1", 0.0, 5.0, "PILL", "HEAD", "95%", "A", "B", "5%", "C", "D")
    assert "MARGIN" in margin_call_alert_js("t2", 5.0, 10.0, "PILL", "HEAD", "02:14", "MARGIN", "BODY", "02:15", "-$3,480", "STOP")
    assert "svg" in xray_candle_anatomy_js("t3", 10.0, 15.0, "PILL", "HEAD", "Z1", "D1", "Z2", "D2", "Z3", "D3")
    assert "sr1-h2-gold" in stockrichter_hook_cover_js("hk1", 0.0, 5.5, "TOP", "ปั่นทองคำ 8 ปี", "ปรับ 32,200 ล้าน", "ต้นเหตุกราฟทุบกิน SL?", variant="1A")
    assert "sr1-h2-white" in stockrichter_hook_cover_js("hk2", 0.0, 5.5, "TOP", "วางออเดอร์ผี 8 ปี", "32,200 ล้าน", "กด Buy ปุ๊บ โดนทุบทันที", variant="1B")
    assert "#D6292D" in stockrichter_hook_cover_css()
    assert "strokeDashoffset" in rumor_truth_flip_m10_js("m10", 0.0, 5.0, "P", "H", "L", "-20%", "S1", "B1", "-20%", "S2", "X", "Y", "FLIP", "S3", "B3", "UP")
    print(json.dumps({
        "ok": True,
        "zone1_hooks": len(ZONE1_HOOKS),
        "zone2_modules": len(ZONE2_MODULES),
        "zone3_ctas": len(ZONE3_CTAS),
        "newly_approved_q_ids": ["Q-20261128-1838-47ed", "Q-20261129-0436-1a3d", "Q-20261206-1521-eb55"],
    }, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="BLACK LIQUIDITY V8.0 3-Zone Modular Skill Palette")
    ap.add_argument("--list", action="store_true", help="Print all Zone 1 / Zone 2 / Zone 3 modules as JSON")
    ap.add_argument("--self-test", action="store_true", help="Run non-linear validator and JS generator self-tests")
    args = ap.parse_args()
    if args.self_test:
        return _self_test()
    print(json.dumps({"zone1": ZONE1_HOOKS, "zone2": ZONE2_MODULES, "zone3": ZONE3_CTAS}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
