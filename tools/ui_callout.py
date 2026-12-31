#!/usr/bin/env python3
"""Deterministic UI highlight box auto-centering + 4x supersampled vector pointer pipe.

Built for O-20261231-1245-df34 (Q-20261231-0535-b44a): eliminates eye-guessed off-center
highlight boxes (e.g., gear icon shifted inside a frame) and crooked 1x-aliased arrows
crossing over target UI elements.

Capabilities:
  - `detect_centered_target_box`: pure numpy + Pillow ink/blob detection inside an ROI with
    exact 0.00px bbox-centered (or <=0.5px centroid-centered) symmetric padding.
  - `compute_pointer_geometry`: facing-edge midpoint anchoring with clean start/end gaps and
    either `orthogonal_elbow` (smooth rounded corners) or `cubic_bezier` S-curve tangents
    aligned flush with the proportional vector arrowhead.
  - `render_vector_pointer` / `compose_callout`: 4x supersampled RGBA rendering (LANCZOS
    downscale) plus `to_svg_overlay()` SVG path markup for HyperFrames HTML / Remotion.
  - `verify_callout_spec`: deterministic QC returning PASS/BLOCK with exact pixel errors
    (centering error, pad symmetry, pointer anchor gap, interior overlap, TikTok safe zones).

CLI subcommands:
  measure  Measure exact ink bbox and auto-centered highlight box in an image ROI.
  render   Render a centered box + vector pointer overlay (PNG, optional SVG & manifest JSON).
  verify   Verify a callout manifest / spec JSON (exit 0 PASS, exit 1 BLOCK).
"""
from __future__ import annotations

import argparse
from collections import deque
import json
import math
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Any, Mapping, Sequence

if TYPE_CHECKING:
    import numpy as np
    from PIL import Image

SCHEMA_VERSION = "callout_manifest.v1"
DEFAULT_PAD_X = 14
DEFAULT_PAD_Y = 14
DEFAULT_STROKE_PX = 4
DEFAULT_START_GAP_PX = 6.0
DEFAULT_END_GAP_PX = 6.0
DEFAULT_CORNER_RADIUS_PX = 18.0
DEFAULT_ARROW_SIZE_PX = 14.0
DEFAULT_SUPERSAMPLE = 4

# TikTok 9:16 (1080x1920) safe-zone exclusions.
TIKTOK_TOP_BAR_Y = 110.0
TIKTOK_BOTTOM_CAPTION_Y = 1680.0
TIKTOK_RIGHT_RAIL_X = 936.0
TIKTOK_RIGHT_RAIL_Y_MIN = 780.0
TIKTOK_RIGHT_RAIL_Y_MAX = 1720.0


def _load_rgb_array(image_or_path: Path | str | Image.Image | np.ndarray) -> np.ndarray:
    import numpy as np
    from PIL import Image

    if isinstance(image_or_path, np.ndarray):
        arr = image_or_path
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr], axis=2)
        elif arr.shape[2] == 4:
            arr = arr[:, :, :3]
        return arr.astype(np.uint8, copy=False)
    if isinstance(image_or_path, Image.Image):
        return np.asarray(image_or_path.convert("RGB"), dtype=np.uint8)
    with Image.open(Path(image_or_path)) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8)


def _parse_hex_rgba(color: str | tuple[int, ...], alpha: int = 255) -> tuple[int, int, int, int]:
    if isinstance(color, tuple):
        if len(color) == 4:
            return tuple(int(c) for c in color)  # type: ignore[return-value]
        return (int(color[0]), int(color[1]), int(color[2]), alpha)
    raw = str(color or "").strip().lstrip("#")
    if len(raw) == 6:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), alpha)
    if len(raw) == 8:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), int(raw[6:8], 16))
    raise ValueError(f"invalid hex color: {color!r}")


def _to_hex(color: str | tuple[int, ...]) -> str:
    r, g, b, _ = _parse_hex_rgba(color)
    return f"#{r:02x}{g:02x}{b:02x}"


def _build_mask(roi_rgb: np.ndarray, rule: str) -> tuple[np.ndarray, str]:
    import numpy as np

    roi = roi_rgb.astype(np.float32)
    gray = 0.299 * roi[:, :, 0] + 0.587 * roi[:, :, 1] + 0.114 * roi[:, :, 2]
    r_clean = str(rule or "auto").strip().lower()

    if r_clean in ("auto", "color_diff") or r_clean.startswith("perim_"):
        th = int(r_clean.split("_", 1)[1]) if r_clean.startswith("perim_") else 35
        h, w = roi.shape[:2]
        band = 2 if (h >= 4 and w >= 4) else 1
        perim = np.concatenate([
            roi[:band, :, :].reshape(-1, 3),
            roi[-band:, :, :].reshape(-1, 3),
            roi[:, :band, :].reshape(-1, 3),
            roi[:, -band:, :].reshape(-1, 3),
        ], axis=0)
        bg = np.median(perim, axis=0)
        diff = np.max(np.abs(roi - bg), axis=2)
        mask = diff > th
        if r_clean == "auto" and not np.any(mask):
            mask = diff > 20
            return mask, "perim_20"
        return mask, f"perim_{th}"
    if r_clean.startswith("white_"):
        th = int(r_clean.split("_", 1)[1])
        return gray > th, r_clean
    if r_clean.startswith("dark_"):
        th = int(r_clean.split("_", 1)[1])
        return gray < th, r_clean
    if r_clean.startswith("notwhite_"):
        th = int(r_clean.split("_", 1)[1])
        diff = np.max(np.abs(roi - np.array([248.0, 248.0, 248.0], dtype=np.float32)), axis=2)
        return diff > th, r_clean
    if r_clean == "canny":
        # Pure-numpy Sobel gradient magnitude (zero OpenCV runtime dependency).
        gx = np.zeros_like(gray)
        gy = np.zeros_like(gray)
        if gray.shape[0] >= 3 and gray.shape[1] >= 3:
            gx[1:-1, 1:-1] = (
                -gray[:-2, :-2] + gray[:-2, 2:]
                - 2 * gray[1:-1, :-2] + 2 * gray[1:-1, 2:]
                - gray[2:, :-2] + gray[2:, 2:]
            )
            gy[1:-1, 1:-1] = (
                -gray[:-2, :-2] - 2 * gray[:-2, 1:-1] - gray[:-2, 2:]
                + gray[2:, :-2] + 2 * gray[2:, 1:-1] + gray[2:, 2:]
            )
        mag = np.hypot(gx, gy)
        th = max(25.0, float(np.percentile(mag, 90)))
        return mag > th, "canny"
    if r_clean in ("largest_blob", "blob_central"):
        base_mask, _ = _build_mask(roi_rgb, "auto")
        comp = _pick_component(base_mask, mode=r_clean)
        return comp, r_clean
    raise ValueError(f"Unknown detection rule: {rule!r}")


def _pick_component(mask: np.ndarray, *, mode: str) -> np.ndarray:
    """Pure-Python 8-connected component selector (`largest_blob` or `blob_central`)."""
    import numpy as np

    h, w = mask.shape
    visited = np.zeros((h, w), dtype=bool)
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    best_score: tuple[float, float] | None = None
    best_pixels: list[tuple[int, int]] = []
    ys, xs = np.where(mask)
    for sy, sx in zip(ys.tolist(), xs.tolist()):
        if visited[sy, sx]:
            continue
        q: deque[tuple[int, int]] = deque([(sy, sx)])
        visited[sy, sx] = True
        pixels: list[tuple[int, int]] = []
        while q:
            y, x = q.popleft()
            pixels.append((y, x))
            for dy in (-1, 0, 1):
                ny = y + dy
                if ny < 0 or ny >= h:
                    continue
                for dx in (-1, 0, 1):
                    nx = x + dx
                    if nx < 0 or nx >= w or visited[ny, nx] or not mask[ny, nx]:
                        continue
                    visited[ny, nx] = True
                    q.append((ny, nx))
        area = float(len(pixels))
        py = sum(p[0] for p in pixels) / area
        px = sum(p[1] for p in pixels) / area
        dist = math.hypot(px - cx, py - cy)
        score = (-dist, area) if mode == "blob_central" else (area, -dist)
        if best_score is None or score > best_score:
            best_score = score
            best_pixels = pixels
    out = np.zeros((h, w), dtype=bool)
    for y, x in best_pixels:
        out[y, x] = True
    return out


def detect_centered_target_box(
    image_or_path: Path | str | Image.Image | np.ndarray,
    roi: Sequence[int],
    *,
    pad_x: int = DEFAULT_PAD_X,
    pad_y: int = DEFAULT_PAD_Y,
    stroke_px: int = DEFAULT_STROKE_PX,
    rule: str = "auto",
    center_mode: str = "bbox",
) -> dict[str, Any]:
    """Detect foreground ink bbox + centroid inside `roi=(rx0,ry0,rx1,ry1)` and compute centered box."""
    import numpy as np

    if len(roi) != 4:
        raise ValueError("roi must be (rx0, ry0, rx1, ry1)")
    if center_mode not in ("bbox", "centroid"):
        raise ValueError(f"center_mode must be 'bbox' or 'centroid', got {center_mode!r}")
    rgb = _load_rgb_array(image_or_path)
    h, w = rgb.shape[:2]
    rx0 = max(0, int(roi[0]))
    ry0 = max(0, int(roi[1]))
    rx1 = min(w, int(roi[2]))
    ry1 = min(h, int(roi[3]))
    if rx1 <= rx0 or ry1 <= ry0:
        raise ValueError(f"Empty ROI after clipping to {w}x{h}: ({rx0}, {ry0}, {rx1}, {ry1})")

    mask, rule_used = _build_mask(rgb[ry0:ry1, rx0:rx1], rule)
    ys, xs = np.where(mask)
    if len(xs) == 0:
        raise ValueError(f"No foreground pixels found in ROI ({rx0}, {ry0}, {rx1}, {ry1}) with rule={rule!r}")

    ix0 = rx0 + int(xs.min())
    ix1 = rx0 + int(xs.max())
    iy0 = ry0 + int(ys.min())
    iy1 = ry0 + int(ys.max())
    ink_w = ix1 - ix0 + 1
    ink_h = iy1 - iy0 + 1
    ink_cx = rx0 + float(xs.mean())
    ink_cy = ry0 + float(ys.mean())
    bbox_cx = (ix0 + ix1) / 2.0
    bbox_cy = (iy0 + iy1) / 2.0

    c_left = ix0 - rx0
    c_right = (rx1 - 1) - ix1
    c_top = iy0 - ry0
    c_bot = (ry1 - 1) - iy1
    roi_clipped = min(c_left, c_right, c_top, c_bot) < 1

    px = max(0, int(pad_x))
    py = max(0, int(pad_y))
    st = max(0, int(stroke_px))

    if center_mode == "bbox":
        bx = ix0 - px - st
        by = iy0 - py - st
        bw = ink_w + 2 * (px + st)
        bh = ink_h + 2 * (py + st)
        ref_cx, ref_cy = bbox_cx, bbox_cy
    else:
        hx = int(math.ceil(max(ink_cx - ix0, ix1 - ink_cx))) + px + st
        hy = int(math.ceil(max(ink_cy - iy0, iy1 - ink_cy))) + py + st
        bw = 2 * hx + 1
        bh = 2 * hy + 1
        bx = int(round(ink_cx - (bw - 1) / 2.0))
        by = int(round(ink_cy - (bh - 1) / 2.0))
        ref_cx, ref_cy = ink_cx, ink_cy

    pad_l = ix0 - (bx + st)
    pad_r = (bx + bw - 1 - st) - ix1
    pad_t = iy0 - (by + st)
    pad_b = (by + bh - 1 - st) - iy1
    box_cx = bx + (bw - 1) / 2.0
    box_cy = by + (bh - 1) / 2.0
    err_x = abs(box_cx - ref_cx)
    err_y = abs(box_cy - ref_cy)

    return {
        "canvas_size": [w, h],
        "roi": [rx0, ry0, rx1, ry1],
        "rule_used": rule_used,
        "center_mode": center_mode,
        "stroke_px": st,
        "target_ink": [ix0, iy0, ix1, iy1],
        "ink_size": [ink_w, ink_h],
        "ink_bbox_center": [round(bbox_cx, 3), round(bbox_cy, 3)],
        "ink_centroid": [round(ink_cx, 3), round(ink_cy, 3)],
        "target_box": [bx, by, bw, bh],
        "pad_L": int(pad_l),
        "pad_R": int(pad_r),
        "pad_T": int(pad_t),
        "pad_B": int(pad_b),
        "clearance": [int(c_left), int(c_right), int(c_top), int(c_bot)],
        "roi_clipped": bool(roi_clipped),
        "err_x": round(err_x, 4),
        "err_y": round(err_y, 4),
    }


def _sample_quad_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    steps: int = 12,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0]
        y = mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]
        pts.append((round(x, 3), round(y, 3)))
    return pts


def _sample_cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 48,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3) * p0[0] + 3 * (mt**2) * t * p1[0] + 3 * mt * (t**2) * p2[0] + (t**3) * p3[0]
        y = (mt**3) * p0[1] + 3 * (mt**2) * t * p1[1] + 3 * mt * (t**2) * p2[1] + (t**3) * p3[1]
        pts.append((round(x, 3), round(y, 3)))
    return pts


def compute_pointer_geometry(
    card_box: Sequence[float],
    target_box: Sequence[float],
    *,
    style: str = "orthogonal_elbow",
    start_gap_px: float = DEFAULT_START_GAP_PX,
    end_gap_px: float = DEFAULT_END_GAP_PX,
    corner_radius_px: float = DEFAULT_CORNER_RADIUS_PX,
    arrow_size_px: float = DEFAULT_ARROW_SIZE_PX,
) -> dict[str, Any]:
    """Compute facing-edge vector pointer anchors, shaft polyline/SVG, and flush arrowhead."""
    if style not in ("orthogonal_elbow", "cubic_bezier"):
        raise ValueError(f"Unknown pointer style {style!r} (expected 'orthogonal_elbow' or 'cubic_bezier')")
    cx, cy, cw, ch = (float(v) for v in card_box)
    bx, by, bw, bh = (float(v) for v in target_box)
    ccx, ccy = cx + cw / 2.0, cy + ch / 2.0
    tcx, tcy = bx + bw / 2.0, by + bh / 2.0
    dx_c, dy_c = tcx - ccx, tcy - ccy

    horiz = abs(dx_c) * max(1.0, bh) >= abs(dy_c) * max(1.0, bw)
    if horiz:
        if dx_c >= 0:
            start = (cx + cw + start_gap_px, ccy)
            tip = (bx - end_gap_px, tcy)
            end_dir = (1.0, 0.0)
        else:
            start = (cx - start_gap_px, ccy)
            tip = (bx + bw + end_gap_px, tcy)
            end_dir = (-1.0, 0.0)
    else:
        if dy_c >= 0:
            start = (ccx, cy + ch + start_gap_px)
            tip = (tcx, by - end_gap_px)
            end_dir = (0.0, 1.0)
        else:
            start = (ccx, cy - start_gap_px)
            tip = (tcx, by + bh + end_gap_px)
            end_dir = (0.0, -1.0)

    ux, uy = end_dir
    shaft_end = (tip[0] - ux * arrow_size_px, tip[1] - uy * arrow_size_px)
    wing_half = arrow_size_px * 0.52
    px_perp, py_perp = -uy, ux
    arrowhead = [
        [round(tip[0], 3), round(tip[1], 3)],
        [round(shaft_end[0] + px_perp * wing_half, 3), round(shaft_end[1] + py_perp * wing_half, 3)],
        [round(shaft_end[0] - px_perp * wing_half, 3), round(shaft_end[1] - py_perp * wing_half, 3)],
    ]

    sx, sy = start
    ex, ey = shaft_end
    if style == "cubic_bezier":
        if horiz:
            mid_x = (sx + ex) / 2.0
            cp1, cp2 = (mid_x, sy), (mid_x, ey)
        else:
            mid_y = (sy + ey) / 2.0
            cp1, cp2 = (sx, mid_y), (ex, mid_y)
        pts = _sample_cubic_bezier(start, cp1, cp2, shaft_end, steps=48)
        svg_d = (
            f"M {sx:.2f} {sy:.2f} C {cp1[0]:.2f} {cp1[1]:.2f}, "
            f"{cp2[0]:.2f} {cp2[1]:.2f}, {ex:.2f} {ey:.2f}"
        )
    else:
        if horiz:
            mid = (sx + ex) / 2.0
            dy = ey - sy
            r = min(float(corner_radius_px), abs(mid - sx), abs(ex - mid), abs(dy) / 2.0)
            if abs(dy) < 1.0 or r < 1.0:
                pts = [(round(sx, 3), round(sy, 3)), (round(mid, 3), round(sy, 3)), (round(mid, 3), round(ey, 3)), (round(ex, 3), round(ey, 3))]
                svg_d = f"M {sx:.2f} {sy:.2f} L {mid:.2f} {sy:.2f} L {mid:.2f} {ey:.2f} L {ex:.2f} {ey:.2f}"
            else:
                sgn_x1 = 1.0 if mid >= sx else -1.0
                sgn_y = 1.0 if dy >= 0 else -1.0
                sgn_x2 = 1.0 if ex >= mid else -1.0
                a1 = (mid - sgn_x1 * r, sy)
                c1 = (mid, sy)
                b1 = (mid, sy + sgn_y * r)
                a2 = (mid, ey - sgn_y * r)
                c2 = (mid, ey)
                b2 = (mid + sgn_x2 * r, ey)
                pts = [(round(sx, 3), round(sy, 3)), (round(a1[0], 3), round(a1[1], 3))]
                pts.extend(_sample_quad_bezier(a1, c1, b1))
                pts.append((round(a2[0], 3), round(a2[1], 3)))
                pts.extend(_sample_quad_bezier(a2, c2, b2))
                pts.append((round(ex, 3), round(ey, 3)))
                svg_d = (
                    f"M {sx:.2f} {sy:.2f} L {a1[0]:.2f} {a1[1]:.2f} "
                    f"Q {c1[0]:.2f} {c1[1]:.2f} {b1[0]:.2f} {b1[1]:.2f} "
                    f"L {a2[0]:.2f} {a2[1]:.2f} "
                    f"Q {c2[0]:.2f} {c2[1]:.2f} {b2[0]:.2f} {b2[1]:.2f} "
                    f"L {ex:.2f} {ey:.2f}"
                )
        else:
            mid = (sy + ey) / 2.0
            dx = ex - sx
            r = min(float(corner_radius_px), abs(mid - sy), abs(ey - mid), abs(dx) / 2.0)
            if abs(dx) < 1.0 or r < 1.0:
                pts = [(round(sx, 3), round(sy, 3)), (round(sx, 3), round(mid, 3)), (round(ex, 3), round(mid, 3)), (round(ex, 3), round(ey, 3))]
                svg_d = f"M {sx:.2f} {sy:.2f} L {sx:.2f} {mid:.2f} L {ex:.2f} {mid:.2f} L {ex:.2f} {ey:.2f}"
            else:
                sgn_y1 = 1.0 if mid >= sy else -1.0
                sgn_x = 1.0 if dx >= 0 else -1.0
                sgn_y2 = 1.0 if ey >= mid else -1.0
                a1 = (sx, mid - sgn_y1 * r)
                c1 = (sx, mid)
                b1 = (sx + sgn_x * r, mid)
                a2 = (ex - sgn_x * r, mid)
                c2 = (ex, mid)
                b2 = (ex, mid + sgn_y2 * r)
                pts = [(round(sx, 3), round(sy, 3)), (round(a1[0], 3), round(a1[1], 3))]
                pts.extend(_sample_quad_bezier(a1, c1, b1))
                pts.append((round(a2[0], 3), round(a2[1], 3)))
                pts.extend(_sample_quad_bezier(a2, c2, b2))
                pts.append((round(ex, 3), round(ey, 3)))
                svg_d = (
                    f"M {sx:.2f} {sy:.2f} L {a1[0]:.2f} {a1[1]:.2f} "
                    f"Q {c1[0]:.2f} {c1[1]:.2f} {b1[0]:.2f} {b1[1]:.2f} "
                    f"L {a2[0]:.2f} {a2[1]:.2f} "
                    f"Q {c2[0]:.2f} {c2[1]:.2f} {b2[0]:.2f} {b2[1]:.2f} "
                    f"L {ex:.2f} {ey:.2f}"
                )

    return {
        "style": style,
        "start": [round(start[0], 3), round(start[1], 3)],
        "tip": [round(tip[0], 3), round(tip[1], 3)],
        "end_dir": [round(ux, 4), round(uy, 4)],
        "arrow_size_px": float(arrow_size_px),
        "start_gap_px": float(start_gap_px),
        "end_gap_px": float(end_gap_px),
        "points": [[p[0], p[1]] for p in pts],
        "arrowhead": arrowhead,
        "svg_d": svg_d,
    }


def render_vector_pointer(
    canvas_size: Sequence[int],
    pointer: Mapping[str, Any],
    *,
    accent_color: str = "#00E676",
    keyline_color: str = "#0B1218",
    stroke_px: int = DEFAULT_STROKE_PX,
    supersample: int = DEFAULT_SUPERSAMPLE,
) -> Image.Image:
    """Render a crisp 4x-supersampled anti-aliased RGBA vector pointer overlay."""
    from PIL import Image, ImageDraw

    w, h = int(canvas_size[0]), int(canvas_size[1])
    ss = max(1, int(supersample))
    hi = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)

    pts = [(float(p[0]) * ss, float(p[1]) * ss) for p in (pointer.get("points") or ())]
    head = [(float(p[0]) * ss, float(p[1]) * ss) for p in (pointer.get("arrowhead") or ())]
    if len(pts) >= 2:
        draw.line(pts, fill=_parse_hex_rgba(keyline_color, 210), width=(stroke_px + 4) * ss, joint="curve")
        draw.line(pts, fill=_parse_hex_rgba(accent_color, 255), width=max(1, stroke_px) * ss, joint="curve")
    if len(head) == 3:
        draw.polygon(head, fill=_parse_hex_rgba(accent_color, 255), outline=_parse_hex_rgba(keyline_color, 210))
    return hi.resize((w, h), resample=Image.Resampling.LANCZOS)


def to_svg_overlay(spec: Mapping[str, Any], canvas_w: int, canvas_h: int) -> str:
    """Export clean vector SVG overlay markup for HyperFrames HTML / Remotion."""
    bx, by, bw, bh = (float(v) for v in spec["target_box"])
    st = float(spec.get("stroke_px", DEFAULT_STROKE_PX))
    accent = _to_hex(spec.get("accent_color", "#00E676"))
    keyline = _to_hex(spec.get("keyline_color", "#0B1218"))
    radius = float(spec.get("box_radius_px", 14))
    ptr = spec.get("pointer") or {}
    svg_d = str(ptr.get("svg_d") or "")
    head = ptr.get("arrowhead") or []
    head_pts = " ".join(f"{float(p[0]):.2f},{float(p[1]):.2f}" for p in head)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {int(canvas_w)} {int(canvas_h)}" width="{int(canvas_w)}" height="{int(canvas_h)}">',
        f'  <rect x="{bx:.2f}" y="{by:.2f}" width="{bw:.2f}" height="{bh:.2f}" rx="{radius:.2f}" fill="none" stroke="{keyline}" stroke-width="{st + 4:.2f}" stroke-opacity="0.82"/>',
        f'  <rect x="{bx:.2f}" y="{by:.2f}" width="{bw:.2f}" height="{bh:.2f}" rx="{radius:.2f}" fill="none" stroke="{accent}" stroke-width="{st:.2f}"/>',
    ]
    if svg_d:
        parts.append(
            f'  <path d="{svg_d}" fill="none" stroke="{keyline}" stroke-width="{st + 4:.2f}" stroke-linecap="round" stroke-linejoin="round" stroke-opacity="0.82"/>'
        )
        parts.append(
            f'  <path d="{svg_d}" fill="none" stroke="{accent}" stroke-width="{st:.2f}" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    if head_pts:
        parts.append(f'  <polygon points="{head_pts}" fill="{accent}" stroke="{keyline}" stroke-width="1.5"/>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def compose_callout(
    image_or_path: Path | str | Image.Image | np.ndarray,
    roi: Sequence[int],
    card_box: Sequence[int | float],
    *,
    pad_x: int = DEFAULT_PAD_X,
    pad_y: int = DEFAULT_PAD_Y,
    stroke_px: int = DEFAULT_STROKE_PX,
    rule: str = "auto",
    center_mode: str = "bbox",
    style: str = "orthogonal_elbow",
    accent_color: str = "#00E676",
    keyline_color: str = "#0B1218",
    start_gap_px: float = DEFAULT_START_GAP_PX,
    end_gap_px: float = DEFAULT_END_GAP_PX,
    corner_radius_px: float = DEFAULT_CORNER_RADIUS_PX,
    arrow_size_px: float = DEFAULT_ARROW_SIZE_PX,
    box_radius_px: int = 14,
    supersample: int = DEFAULT_SUPERSAMPLE,
) -> tuple[Image.Image, dict[str, Any]]:
    """Measure target ink, build vector pointer, render 4x-supersampled callout over base image."""
    from PIL import Image, ImageDraw

    rgb = _load_rgb_array(image_or_path)
    base = Image.fromarray(rgb, mode="RGB").convert("RGBA")
    measured = detect_centered_target_box(
        rgb, roi, pad_x=pad_x, pad_y=pad_y, stroke_px=stroke_px, rule=rule, center_mode=center_mode
    )
    pointer = compute_pointer_geometry(
        card_box,
        measured["target_box"],
        style=style,
        start_gap_px=start_gap_px,
        end_gap_px=end_gap_px,
        corner_radius_px=corner_radius_px,
        arrow_size_px=arrow_size_px,
    )
    w, h = measured["canvas_size"]
    ss = max(1, int(supersample))
    box_layer_hi = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(box_layer_hi)
    bx, by, bw, bh = measured["target_box"]
    rect_hi = [bx * ss, by * ss, (bx + bw - 1) * ss, (by + bh - 1) * ss]
    # Subtle outer glow + dark keyline + crisp accent stroke (zero fill inside target ink).
    draw.rounded_rectangle(
        [rect_hi[0] - 4 * ss, rect_hi[1] - 4 * ss, rect_hi[2] + 4 * ss, rect_hi[3] + 4 * ss],
        radius=(box_radius_px + 4) * ss,
        outline=_parse_hex_rgba(accent_color, 65),
        width=6 * ss,
    )
    draw.rounded_rectangle(
        rect_hi,
        radius=box_radius_px * ss,
        outline=_parse_hex_rgba(keyline_color, 210),
        width=(stroke_px + 3) * ss,
    )
    draw.rounded_rectangle(
        rect_hi,
        radius=box_radius_px * ss,
        outline=_parse_hex_rgba(accent_color, 255),
        width=max(1, stroke_px) * ss,
    )
    box_layer = box_layer_hi.resize((w, h), resample=Image.Resampling.LANCZOS)
    ptr_layer = render_vector_pointer(
        (w, h),
        pointer,
        accent_color=accent_color,
        keyline_color=keyline_color,
        stroke_px=stroke_px,
        supersample=ss,
    )
    composed = Image.alpha_composite(Image.alpha_composite(base, box_layer), ptr_layer).convert("RGB")
    spec: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        **measured,
        "card_box": [round(float(v), 2) for v in card_box],
        "accent_color": _to_hex(accent_color),
        "keyline_color": _to_hex(keyline_color),
        "box_radius_px": int(box_radius_px),
        "pointer": pointer,
    }
    return composed, spec


def _dist_point_to_rect(px: float, py: float, rect: Sequence[float]) -> float:
    rx, ry, rw, rh = (float(v) for v in rect)
    dx = max(rx - px, 0.0, px - (rx + rw - 1.0))
    dy = max(ry - py, 0.0, py - (ry + rh - 1.0))
    if dx == 0.0 and dy == 0.0:
        # Inside rect: return distance to nearest edge.
        return min(px - rx, (rx + rw - 1.0) - px, py - ry, (ry + rh - 1.0) - py)
    return math.hypot(dx, dy)


def _point_strictly_inside(px: float, py: float, rect: Sequence[float], inset: float) -> bool:
    rx, ry, rw, rh = (float(v) for v in rect)
    x0 = rx + inset
    y0 = ry + inset
    x1 = rx + rw - 1.0 - inset
    y1 = ry + rh - 1.0 - inset
    if x1 <= x0 or y1 <= y0:
        return False
    return x0 < px < x1 and y0 < py < y1


def _segment_intrudes_rect(
    p0: Sequence[float],
    p1: Sequence[float],
    rect: Sequence[float],
    inset: float,
) -> bool:
    x0, y0 = float(p0[0]), float(p0[1])
    x1, y1 = float(p1[0]), float(p1[1])
    dist = math.hypot(x1 - x0, y1 - y0)
    steps = max(2, int(math.ceil(dist / 2.0)))
    for i in range(steps + 1):
        t = i / steps
        px = x0 + (x1 - x0) * t
        py = y0 + (y1 - y0) * t
        if _point_strictly_inside(px, py, rect, inset):
            return True
    return False


def _check_tiktok_safe_zone(rect: Sequence[float], label: str) -> list[str]:
    rx, ry, rw, rh = (float(v) for v in rect)
    errs: list[str] = []
    if ry < TIKTOK_TOP_BAR_Y:
        errs.append(f"{label} enters TikTok top bar (y={ry:.1f} < {TIKTOK_TOP_BAR_Y:.0f})")
    if ry + rh > TIKTOK_BOTTOM_CAPTION_Y:
        errs.append(f"{label} enters TikTok bottom caption zone (y+h={ry + rh:.1f} > {TIKTOK_BOTTOM_CAPTION_Y:.0f})")
    overlaps_rail_y = (ry + rh > TIKTOK_RIGHT_RAIL_Y_MIN) and (ry < TIKTOK_RIGHT_RAIL_Y_MAX)
    if overlaps_rail_y and (rx + rw > TIKTOK_RIGHT_RAIL_X):
        errs.append(f"{label} enters TikTok right rail (x+w={rx + rw:.1f} > {TIKTOK_RIGHT_RAIL_X:.0f})")
    return errs


def verify_callout_spec(
    image_or_path: Path | str | Image.Image | np.ndarray | None,
    spec: Mapping[str, Any],
    *,
    max_center_offset_px: float = 2.0,
    max_center_offset_pct: float = 3.0,
    max_anchor_gap_px: float = 12.0,
    forbid_interior_overlap: bool = True,
    check_safe_zone: bool = True,
) -> dict[str, Any]:
    """Deterministically verify centering, pad symmetry, pointer anchors, intrusion, and safe zones."""
    errors: list[str] = []
    metrics: dict[str, Any] = {}

    tbox = spec.get("target_box")
    if not isinstance(tbox, (list, tuple)) or len(tbox) != 4:
        return {"ok": False, "status": "BLOCK", "errors": ["missing valid target_box [x,y,w,h]"], "metrics": {}}
    bx, by, bw, bh = (float(v) for v in tbox)
    if bw <= 0 or bh <= 0:
        return {"ok": False, "status": "BLOCK", "errors": ["target_box width/height must be > 0"], "metrics": {}}
    stroke_px = float(spec.get("stroke_px", DEFAULT_STROKE_PX))

    target_ink = spec.get("target_ink")
    ink_centroid = spec.get("ink_centroid")
    center_mode = str(spec.get("center_mode") or "bbox")
    roi = spec.get("roi")
    if image_or_path is not None and isinstance(roi, (list, tuple)) and len(roi) == 4:
        remeasured = detect_centered_target_box(
            image_or_path,
            [int(v) for v in roi],
            pad_x=0,
            pad_y=0,
            stroke_px=0,
            rule=str(spec.get("rule_used") or spec.get("rule") or "auto"),
            center_mode=center_mode,
        )
        target_ink = remeasured["target_ink"]
        ink_centroid = remeasured["ink_centroid"]
        if remeasured["roi_clipped"]:
            errors.append(f"ROI clipped foreground ink (clearance={remeasured['clearance']})")

    if isinstance(target_ink, (list, tuple)) and len(target_ink) == 4:
        ix0, iy0, ix1, iy1 = (float(v) for v in target_ink)
        if center_mode == "centroid" and isinstance(ink_centroid, (list, tuple)) and len(ink_centroid) == 2:
            ref_cx, ref_cy = float(ink_centroid[0]), float(ink_centroid[1])
        else:
            ref_cx, ref_cy = (ix0 + ix1) / 2.0, (iy0 + iy1) / 2.0
        box_cx = bx + (bw - 1.0) / 2.0
        box_cy = by + (bh - 1.0) / 2.0
        err_x = abs(box_cx - ref_cx)
        err_y = abs(box_cy - ref_cy)
        offset_px = max(err_x, err_y)
        offset_pct = max(err_x / max(1.0, bw), err_y / max(1.0, bh)) * 100.0
        pad_l = ix0 - (bx + stroke_px)
        pad_r = (bx + bw - 1.0 - stroke_px) - ix1
        pad_t = iy0 - (by + stroke_px)
        pad_b = (by + bh - 1.0 - stroke_px) - iy1
        metrics.update({
            "center_mode": center_mode,
            "err_x_px": round(err_x, 3),
            "err_y_px": round(err_y, 3),
            "offset_px": round(offset_px, 3),
            "offset_pct": round(offset_pct, 3),
            "pad_L": round(pad_l, 2),
            "pad_R": round(pad_r, 2),
            "pad_T": round(pad_t, 2),
            "pad_B": round(pad_b, 2),
        })
        if offset_px > max_center_offset_px and offset_pct > max_center_offset_pct:
            errors.append(
                f"target_box off-center: offset={offset_px:.2f}px ({offset_pct:.2f}%) exceeds "
                f"limits ({max_center_offset_px:.2f}px and {max_center_offset_pct:.2f}%)"
            )
        if center_mode != "centroid":
            if abs(pad_l - pad_r) > 1.0:
                errors.append(f"asymmetric horizontal padding: pad_L={pad_l:.1f}, pad_R={pad_r:.1f}")
            if abs(pad_t - pad_b) > 1.0:
                errors.append(f"asymmetric vertical padding: pad_T={pad_t:.1f}, pad_B={pad_b:.1f}")

    card_box = spec.get("card_box")
    ptr = spec.get("pointer")
    if isinstance(ptr, Mapping):
        pts = list(ptr.get("points") or ())
        start = ptr.get("start") or (pts[0] if pts else None)
        tip = ptr.get("tip") or (pts[-1] if pts else None)
        if isinstance(start, (list, tuple)) and len(start) == 2 and isinstance(card_box, (list, tuple)) and len(card_box) == 4:
            start_gap = _dist_point_to_rect(float(start[0]), float(start[1]), card_box)
            metrics["start_anchor_gap_px"] = round(start_gap, 2)
            if start_gap > max_anchor_gap_px:
                errors.append(f"pointer start detached from card_box: gap={start_gap:.2f}px > {max_anchor_gap_px:.2f}px")
        if isinstance(tip, (list, tuple)) and len(tip) == 2:
            end_gap = _dist_point_to_rect(float(tip[0]), float(tip[1]), tbox)
            metrics["end_anchor_gap_px"] = round(end_gap, 2)
            if end_gap > max_anchor_gap_px:
                errors.append(f"pointer tip detached from target_box: gap={end_gap:.2f}px > {max_anchor_gap_px:.2f}px")
        if forbid_interior_overlap and len(pts) >= 2:
            target_intrudes = False
            card_intrudes = False
            for a, b in zip(pts, pts[1:]):
                if _segment_intrudes_rect(a, b, tbox, inset=max(1.0, stroke_px)):
                    target_intrudes = True
                if isinstance(card_box, (list, tuple)) and len(card_box) == 4:
                    if _segment_intrudes_rect(a, b, card_box, inset=2.0):
                        card_intrudes = True
            metrics["target_interior_overlap"] = target_intrudes
            metrics["card_interior_overlap"] = card_intrudes
            if target_intrudes:
                errors.append("pointer shaft overlaps interior of target_box")
            if card_intrudes:
                errors.append("pointer shaft overlaps interior of card_box")

    canvas_sz = spec.get("canvas_size")
    if check_safe_zone and isinstance(canvas_sz, (list, tuple)) and len(canvas_sz) == 2:
        cw_sz, ch_sz = int(canvas_sz[0]), int(canvas_sz[1])
        if cw_sz == 1080 and ch_sz == 1920 and isinstance(card_box, (list, tuple)) and len(card_box) == 4:
            errors.extend(_check_tiktok_safe_zone(card_box, "card_box"))

    return {
        "ok": not errors,
        "status": "PASS" if not errors else "BLOCK",
        "errors": errors,
        "metrics": metrics,
    }


def _parse_int_quad(raw: str) -> list[int]:
    vals = [int(v.strip()) for v in str(raw).split(",")]
    if len(vals) != 4:
        raise ValueError(f"expected 4 comma-separated ints, got {raw!r}")
    return vals


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    pm = sub.add_parser("measure", help="detect ink bbox and centered highlight box inside ROI")
    pm.add_argument("--image", type=Path, required=True)
    pm.add_argument("--roi", required=True, help="rx0,ry0,rx1,ry1")
    pm.add_argument("--pad-x", type=int, default=DEFAULT_PAD_X)
    pm.add_argument("--pad-y", type=int, default=DEFAULT_PAD_Y)
    pm.add_argument("--stroke-px", type=int, default=DEFAULT_STROKE_PX)
    pm.add_argument("--rule", default="auto")
    pm.add_argument("--center-mode", choices=("bbox", "centroid"), default="bbox")
    pm.add_argument("--json", action="store_true")

    pr = sub.add_parser("render", help="render centered highlight box + 4x supersampled vector pointer")
    pr.add_argument("--image", type=Path, required=True)
    pr.add_argument("--roi", required=True, help="rx0,ry0,rx1,ry1")
    pr.add_argument("--card-box", required=True, help="cx,cy,cw,ch")
    pr.add_argument("--out", type=Path, required=True)
    pr.add_argument("--svg-out", type=Path, default=None)
    pr.add_argument("--manifest-out", type=Path, default=None)
    pr.add_argument("--style", choices=("orthogonal_elbow", "cubic_bezier"), default="orthogonal_elbow")
    pr.add_argument("--accent", default="#00E676")
    pr.add_argument("--stroke-px", type=int, default=DEFAULT_STROKE_PX)
    pr.add_argument("--pad-x", type=int, default=DEFAULT_PAD_X)
    pr.add_argument("--pad-y", type=int, default=DEFAULT_PAD_Y)
    pr.add_argument("--rule", default="auto")
    pr.add_argument("--center-mode", choices=("bbox", "centroid"), default="bbox")

    pv = sub.add_parser("verify", help="verify callout spec JSON (exit 0 PASS, exit 1 BLOCK)")
    pv.add_argument("--spec", type=Path, required=True)
    pv.add_argument("--image", type=Path, default=None)
    pv.add_argument("--json", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "measure":
        res = detect_centered_target_box(
            args.image,
            _parse_int_quad(args.roi),
            pad_x=args.pad_x,
            pad_y=args.pad_y,
            stroke_px=args.stroke_px,
            rule=args.rule,
            center_mode=args.center_mode,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "render":
        composed, spec = compose_callout(
            args.image,
            _parse_int_quad(args.roi),
            _parse_int_quad(args.card_box),
            pad_x=args.pad_x,
            pad_y=args.pad_y,
            stroke_px=args.stroke_px,
            rule=args.rule,
            center_mode=args.center_mode,
            style=args.style,
            accent_color=args.accent,
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        composed.save(args.out)
        if args.svg_out is not None:
            args.svg_out.parent.mkdir(parents=True, exist_ok=True)
            args.svg_out.write_text(to_svg_overlay(spec, spec["canvas_size"][0], spec["canvas_size"][1]), encoding="utf-8")
        if args.manifest_out is not None:
            args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
            args.manifest_out.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        qc = verify_callout_spec(args.image, spec)
        print(json.dumps({"out": str(args.out), "qc": qc, "target_box": spec["target_box"]}, ensure_ascii=False, indent=2))
        return 0 if qc["ok"] else 1
    if args.command == "verify":
        spec_obj = json.loads(args.spec.read_text(encoding="utf-8"))
        qc = verify_callout_spec(args.image, spec_obj)
        print(json.dumps(qc, ensure_ascii=False, indent=2))
        return 0 if qc["ok"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
