#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BLACK LIQUIDITY V5 Hybrid Evidence, DOM-Exact Highlight & Human Camera Module.

Codifies the CEO-approved EP69 V5 cutting architecture (2026-12-13):
1. Frameless 100% Transparent Brand Logo (`frameless_transparent_bug_css`):
   No rectangular box, pocket, or border behind `BLACK LIQUIDITY` or the date stamp.
2. Zero Repeated Footage (`validate_ep_shot_plan`):
   Each source/footage asset (`asset_id`) appears in at most ONE contiguous spot per clip.
3. Smart 9:16 vs 16:9 Aspect Routing (`render_full_9x16_page` vs `wrap_16x9_with_reflection`):
   - PC web articles, official statements, and GitHub source code/specs zoom/crop directly
     to native 9:16 (`540x960 @ 2x = 1080x1920`) phone proportions with ZERO reflection/blur bars.
   - Vertical mirror reflection (`cv2.flip`) + slight Gaussian blur (`sigma=5.6`) is reserved
     STRICTLY for genuine 16:9 landscape moving videos and wide horizontal dashboards that do
     not fill the 9:16 vertical screen.
4. Browser-Exact Per-Line Highlights (`dom_line_rects_js` + `paint_dom_line_highlights`):
   Uses `document.createRange().getClientRects()` in Chromium at capture time so multi-line
   highlights hug each wrapped line's exact ending word with 0.0px misalignment.
5. Varied Human Camera Grammar (`CAMERA_MODES` + `apply_human_camera`):
   Mixes `STILL`, `PUNCH_HOLD`, `PAN_HOLD`, `SLOW_ZOOM_IN`, `ZOOM_OUT`, `STEP_HOLD`, and
   `SCROLL` (`<= 25%` of shots), forbidding consecutive identical camera motions and
   interleaving real moving `16:9` subject/hardware video clips with primary documents.
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from typing import Sequence

import cv2
import numpy as np

CANVAS_W, CANVAS_H, FPS = 1080, 1920, 30
LAND_TOP_DEFAULT = 472
LAND_H_DEFAULT = 620

CAMERA_MODES: frozenset[str] = frozenset({
    "STILL",
    "PUNCH_HOLD",
    "PAN_HOLD",
    "SLOW_ZOOM_IN",
    "ZOOM_OUT",
    "STEP_HOLD",
    "SCROLL",
})


@dataclass(frozen=True)
class ShotSpec:
    shot_id: str
    asset_id: str
    aspect: str                  # "9:16" | "16:9"
    camera_mode: str             # one of CAMERA_MODES
    is_moving_video: bool = False
    use_reflection: bool = False


def validate_ep_shot_plan(
    shots: Sequence[ShotSpec],
    max_scroll_ratio: float = 0.25,
    max_consecutive_stills: int = 4,
    require_moving_video: bool = True,
) -> tuple[bool, list[str]]:
    """Pre-render mechanical gate for EP69-V5+ Black Liquidity cuts."""
    errors: list[str] = []
    if not shots:
        return False, ["Shot plan is empty."]

    # 1. Zero repeated footage across non-contiguous spots (1 asset = max 1 contiguous run)
    asset_runs: list[str] = []
    for sh in shots:
        if not asset_runs or asset_runs[-1] != sh.asset_id:
            asset_runs.append(sh.asset_id)
    seen: set[str] = set()
    for aid in asset_runs:
        if aid in seen:
            errors.append(f"Duplicate footage asset across multiple spots: '{aid}' (max 1 spot per clip)")
        seen.add(aid)

    # 2. Valid camera modes & zero consecutive identical camera motions on still/web plates
    for idx, sh in enumerate(shots):
        if sh.camera_mode not in CAMERA_MODES:
            errors.append(f"Invalid camera_mode '{sh.camera_mode}' on shot '{sh.shot_id}'")
        if sh.aspect not in ("9:16", "16:9"):
            errors.append(f"Invalid aspect '{sh.aspect}' on shot '{sh.shot_id}' (expected '9:16' or '16:9')")
        if sh.aspect == "9:16" and sh.use_reflection:
            errors.append(
                f"Shot '{sh.shot_id}' is 9:16 full-screen but sets use_reflection=True; "
                "reflection/blur is reserved strictly for non-full-frame 16:9 sources."
            )
        if idx > 0 and not sh.is_moving_video and not shots[idx - 1].is_moving_video:
            if sh.camera_mode == shots[idx - 1].camera_mode:
                errors.append(
                    f"Consecutive identical camera_mode '{sh.camera_mode}' at "
                    f"'{shots[idx - 1].shot_id}' -> '{sh.shot_id}'"
                )

    # 3. Cap vertical SCROLL ratio and ensure steady reading beats exist
    non_video = [s for s in shots if not s.is_moving_video]
    if non_video:
        scroll_count = sum(1 for s in non_video if s.camera_mode == "SCROLL")
        ratio = scroll_count / len(non_video)
        if ratio > max_scroll_ratio + 1e-6:
            errors.append(
                f"Too many SCROLL shots ({scroll_count}/{len(non_video)} = {ratio:.0%} > {max_scroll_ratio:.0%}); "
                "mix STILL, PUNCH_HOLD, PAN_HOLD, SLOW_ZOOM_IN, ZOOM_OUT, and STEP_HOLD."
            )
        steady_count = sum(1 for s in non_video if s.camera_mode in ("STILL", "PUNCH_HOLD", "STEP_HOLD"))
        if steady_count == 0:
            errors.append("Shot plan has 0 steady reading shots (STILL / PUNCH_HOLD / STEP_HOLD).")

    # 4. Require real moving subject video interleaved so static web captures never run monotonically
    if require_moving_video and not any(s.is_moving_video for s in shots):
        errors.append("Shot plan contains 0 moving video shots; interleave real 16:9 subject/hardware video footage.")

    streak = 0
    for sh in shots:
        if sh.is_moving_video:
            streak = 0
        else:
            streak += 1
            if streak > max_consecutive_stills:
                errors.append(
                    f"More than {max_consecutive_stills} consecutive non-video plates ending at '{sh.shot_id}'; "
                    "interleave moving footage to keep visual rhythm alive."
                )

    return (len(errors) == 0), errors


def frameless_transparent_bug_css() -> str:
    """100% transparent frameless BLACK LIQUIDITY logo & date override (CEO ruling 2026-12-13)."""
    return """
.bug .logo {
  height: 60px; width: auto; display: block;
  filter: drop-shadow(0 1px 2px rgba(0,0,0,1))
          drop-shadow(0 2px 7px rgba(0,0,0,.95))
          drop-shadow(0 6px 16px rgba(0,0,0,.75));
}
.bug .dt2 {
  background: transparent !important;
  padding: 0 !important;
  border-radius: 0 !important;
  border: none !important;
  text-shadow: 0 1px 3px rgba(0,0,0,1), 0 2px 8px rgba(0,0,0,.95), 0 0 14px rgba(0,0,0,.85);
}
""".strip()


def dom_line_rects_js() -> str:
    """Browser JS helper returning exact per-line [x1, y1, x2, y2] retina pixel boxes via Range.getClientRects()."""
    return """
function extractDomLineRects(phrase, dpr = 2) {
  const norm = s => (s || '').replace(/[\\u2018\\u2019]/g, "'");
  const target = norm(phrase);
  const candidates = [...document.querySelectorAll('p, pre, li, blockquote, div, span')]
    .filter(el => el.textContent && norm(el.textContent).includes(target));
  candidates.sort((a, b) => a.textContent.length - b.textContent.length);
  const container = candidates[0];
  if (!container) return [];
  const nodes = [];
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  let cur, full = '';
  while ((cur = walker.nextNode())) {
    const txt = norm(cur.nodeValue || '');
    nodes.push({ node: cur, start: full.length, end: full.length + txt.length });
    full += txt;
  }
  const idx = full.indexOf(target);
  if (idx < 0) return [];
  const endIdx = idx + target.length;
  const sEntry = nodes.find(t => idx >= t.start && idx < t.end);
  const eEntry = nodes.find(t => endIdx > t.start && endIdx <= t.end);
  if (!sEntry || !eEntry) return [];
  const range = document.createRange();
  range.setStart(sEntry.node, idx - sEntry.start);
  range.setEnd(eEntry.node, endIdx - eEntry.start);
  return [...range.getClientRects()]
    .filter(r => r.width > 4 && r.height > 6)
    .map(r => [
      Math.round(r.left * dpr),
      Math.round(r.top * dpr),
      Math.round(r.right * dpr),
      Math.round(r.bottom * dpr)
    ]);
}
""".strip()


def paint_dom_line_highlights(
    img: np.ndarray,
    rects: Sequence[Sequence[int]],
    progress: float,
    fill_bgr: tuple[int, int, int] = (38, 196, 252),
    line_bgr: tuple[int, int, int] = (26, 108, 248),
) -> np.ndarray:
    """Sweeps browser-measured getClientRects() per-line highlight across exact wrapped words (0px misalignment)."""
    if not rects or progress <= 0.0:
        return img
    h, w = img.shape[:2]
    out = img.copy()
    total_w = sum(max(1, int(r[2]) - int(r[0])) for r in rects)
    rem_w = total_w * min(1.0, max(0.0, progress))
    for r in rects:
        if rem_w <= 0:
            break
        x1, y1, x2, y2 = int(r[0]), int(r[1]), int(r[2]), int(r[3])
        lw = max(1, x2 - x1)
        draw_w = round(min(lw, rem_w))
        rem_w -= lw
        if draw_w <= 2:
            continue
        ax1, ay1 = max(0, x1 - 4), max(0, y1 - 2)
        ax2, ay2 = min(w, x1 + draw_w + 4), min(h, y2 + 3)
        ov = out.copy()
        cv2.rectangle(ov, (ax1, ay1), (ax2, ay2), fill_bgr, -1)
        out = cv2.addWeighted(out, 0.72, ov, 0.28, 0)
        cv2.line(out, (ax1, ay2), (ax2, ay2), line_bgr, 4, cv2.LINE_AA)
    return out


def render_full_9x16_page(
    img: np.ndarray,
    is_light: bool,
    zoom: float = 1.0,
    fx: float = 540.0,
    fy: float = 760.0,
    y_scroll: float = 0.0,
) -> np.ndarray:
    """Renders a phone-zoomed 9:16 page edge-to-edge (1080x1920) with ZERO blur/reflection bars."""
    cx = fx
    cy = y_scroll + fy
    M = np.array([
        [zoom, 0.0, fx - zoom * cx],
        [0.0, zoom, fy - zoom * cy],
    ], dtype=np.float32)
    frm = cv2.warpAffine(img, M, (CANVAS_W, CANVAS_H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    grade = np.ones((CANVAS_H, 1, 1), dtype=np.float32)
    if is_light:
        grade[:340] = np.linspace(0.84, 1.0, 340, dtype=np.float32)[:, None, None]
        grade[1110:1240] = np.linspace(1.0, 0.20, 130, dtype=np.float32)[:, None, None]
        grade[1240:] = 0.20
    else:
        grade[1120:1250] = np.linspace(1.0, 0.32, 130, dtype=np.float32)[:, None, None]
        grade[1250:] = 0.32
    return np.clip(frm.astype(np.float32) * grade, 0, 255).astype(np.uint8)


def wrap_16x9_with_reflection(
    band_16x9: np.ndarray,
    is_light: bool,
    land_top: int = LAND_TOP_DEFAULT,
    land_h: int = LAND_H_DEFAULT,
) -> np.ndarray:
    """Wraps a genuine 16:9 landscape frame with mirrored + slightly blurred top/bottom reflections."""
    if (band_16x9.shape[1], band_16x9.shape[0]) != (CANVAS_W, land_h):
        band_16x9 = cv2.resize(band_16x9, (CANVAS_W, land_h), interpolation=cv2.INTER_LINEAR)
    land_bot = land_top + land_h
    refl_bot_h = CANVAS_H - land_bot

    top_src = cv2.flip(band_16x9[:min(land_top, land_h)], 0)
    if top_src.shape[0] != land_top:
        top_src = cv2.resize(top_src, (CANVAS_W, land_top), interpolation=cv2.INTER_LINEAR)
    top_blur = cv2.GaussianBlur(top_src, (19, 19), 5.6)

    bot_src = cv2.flip(band_16x9, 0)
    bot_src = cv2.resize(bot_src, (CANVAS_W, refl_bot_h), interpolation=cv2.INTER_LINEAR)
    bot_blur = cv2.GaussianBlur(bot_src, (19, 19), 5.6)

    if is_light:
        tg = np.linspace(0.30, 0.54, land_top, dtype=np.float32)[:, None, None]
        bg = np.linspace(0.54, 0.24, refl_bot_h, dtype=np.float32)[:, None, None]
        seam_col = (185, 195, 205)
    else:
        tg = np.linspace(0.46, 0.78, land_top, dtype=np.float32)[:, None, None]
        bg = np.linspace(0.78, 0.36, refl_bot_h, dtype=np.float32)[:, None, None]
        seam_col = (72, 86, 104)

    canvas = np.empty((CANVAS_H, CANVAS_W, 3), dtype=np.uint8)
    canvas[:land_top] = np.clip(top_blur.astype(np.float32) * tg, 0, 255).astype(np.uint8)
    canvas[land_top:land_bot] = band_16x9
    canvas[land_bot:] = np.clip(bot_blur.astype(np.float32) * bg, 0, 255).astype(np.uint8)
    cv2.line(canvas, (0, land_top), (CANVAS_W, land_top), seam_col, 1)
    cv2.line(canvas, (0, land_bot - 1), (CANVAS_W, land_bot - 1), seam_col, 1)
    return canvas


def apply_human_camera(
    img: np.ndarray,
    mode: str,
    f_rel: int,
    dur_frames: int,
    out_w: int = CANVAS_W,
    out_h: int = CANVAS_H,
    zoom_target: float = 1.08,
    focus: tuple[float, float] = (540.0, 720.0),
    y0: float = 0.0,
    y1: float = 240.0,
    step_frame: int = 45,
) -> np.ndarray:
    """Applies one of the 7 human editorial camera modes smoothly via sub-pixel warpAffine."""
    if mode not in CAMERA_MODES:
        raise ValueError(f"Unknown camera mode: {mode}")
    t = min(1.0, max(0.0, f_rel / max(1.0, float(dur_frames - 1))))
    fx, fy = focus
    z = 1.0
    x_off = 0.0
    y_cur = y0

    if mode == "STILL":
        pass
    elif mode == "PUNCH_HOLD":
        p = min(1.0, max(0.0, f_rel / 15.0))
        z = 1.0 + (zoom_target - 1.0) * (1.0 - (1.0 - p) ** 3)
    elif mode == "PAN_HOLD":
        max_x = max(0.0, float(img.shape[1] - out_w))
        p = min(1.0, t / 0.65)
        ease = 0.5 - 0.5 * math.cos(math.pi * p)
        x_off = max_x * (1.0 - ease)
    elif mode == "SLOW_ZOOM_IN":
        ease = 0.5 - 0.5 * math.cos(math.pi * t)
        z = 1.0 + (zoom_target - 1.0) * ease
    elif mode == "ZOOM_OUT":
        ease = 1.0 - (1.0 - t) ** 2.4
        z = zoom_target - (zoom_target - 1.0) * ease
    elif mode == "STEP_HOLD":
        if f_rel <= step_frame:
            y_cur = y0
        elif f_rel < step_frame + 16:
            p = (f_rel - step_frame) / 16.0
            y_cur = y0 + (y1 - y0) * (0.5 - 0.5 * math.cos(math.pi * p))
        else:
            y_cur = y1
    elif mode == "SCROLL":
        max_y = max(0.0, float(img.shape[0] - out_h))
        ease = 0.5 - 0.5 * math.cos(math.pi * t)
        y_cur = min(max_y, y0 + (y1 - y0) * ease)

    cx = x_off + fx
    cy = y_cur + fy
    M = np.array([
        [z, 0.0, fx - z * cx],
        [0.0, z, fy - z * cy],
    ], dtype=np.float32)
    return cv2.warpAffine(img, M, (out_w, out_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _self_test() -> int:
    plan = [
        ShotSpec("s1", "q1_google_lab.mp4", "16:9", "STILL", is_moving_video=True, use_reflection=True),
        ShotSpec("s2", "btc_chart.jpg", "16:9", "PAN_HOLD", use_reflection=True),
        ShotSpec("s3", "secp256k1.c", "9:16", "PUNCH_HOLD", use_reflection=False),
        ShotSpec("s4", "bips_table", "9:16", "SCROLL", use_reflection=False),
        ShotSpec("s5", "anthropic_joint", "9:16", "STEP_HOLD", use_reflection=False),
        ShotSpec("s6", "ibm_system_two.mp4", "16:9", "STILL", is_moving_video=True, use_reflection=True),
        ShotSpec("s7", "nist_pqc", "9:16", "STILL", use_reflection=False),
        ShotSpec("s8", "bitcoin_cpp", "9:16", "ZOOM_OUT", use_reflection=False),
    ]
    ok, errs = validate_ep_shot_plan(plan)
    assert ok, f"Expected valid V5 plan, got: {errs}"

    dummy_9x16 = np.full((2200, 1080, 3), 240, dtype=np.uint8)
    hi = paint_dom_line_highlights(dummy_9x16[:1920], [[32, 723, 1037, 767], [32, 824, 558, 868]], 0.75)
    assert hi.shape == (1920, 1080, 3)
    full = render_full_9x16_page(hi, is_light=True)
    assert full.shape == (1920, 1080, 3)

    dummy_16x9 = np.full((620, 1080, 3), 40, dtype=np.uint8)
    refl = wrap_16x9_with_reflection(dummy_16x9, is_light=False)
    assert refl.shape == (1920, 1080, 3)

    for m in CAMERA_MODES:
        out = apply_human_camera(dummy_9x16, m, 12, 60)
        assert out.shape == (1920, 1080, 3)

    print(json.dumps({"ok": True, "camera_modes": sorted(CAMERA_MODES)}, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="BLACK LIQUIDITY V5 Hybrid Evidence & Camera Grammar Module")
    ap.add_argument("--self-test", action="store_true", help="Run mechanical self-tests")
    args = ap.parse_args()
    if args.self_test:
        return _self_test()
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
