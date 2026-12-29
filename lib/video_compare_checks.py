"""Independent honest video-comparison checks (VIDEO-283133 V1, v2.honest.2).

All checks are pure numpy (+ optional cv2 for text boxes & scale tracking),
float32, single-threaded, offline CPU ($0). Zero averaging across checks can
hide a single failing check, and any check that could not be measured fails.
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

GATE_VERSION = "v2.honest.3"
VALID_PROFILES: tuple[str, ...] = ("same_source", "licensed_remake")

# Frozen floors (v2.honest.3, tightened licensed_remake text box size to 0.90-1.10 + layer-frame edge >= 0.35).
FROZEN_FLOORS: dict[str, float] = {
    "visual_similarity_pct": 95.0,
    "cut_match_pct": 80.0,
    "cut_precision_pct": 80.0,
    "edge_corr": 0.55,
    "worst_moment_min_sim_pct": 75.0,
    "tile_ssim_mean": 0.72,
    "tile_ssim_p10": 0.45,
    "tile_edge_corr": 0.55,
    "motion_corr": 0.40,
    "motion_energy_min_ratio": 0.50,
    "motion_energy_max_ratio": 1.80,
    "motion_lag_tol_samples": 1.0,
    "motion_direction_min_scale_delta": 0.015,
    "motion_scale_min_ratio": 0.50,
    "motion_scale_max_ratio": 1.80,
    "text_box_center_shift_max": 0.08,
    "text_box_size_min_ratio": 0.90,
    "text_box_size_max_ratio": 1.10,
    # Height is wider than width on purpose: the same word in the same width can only
    # differ in height through font or tag padding, and declared heights are read from
    # a 720p still. A 25% smaller text is still caught by its width (0.90-1.10).
    "text_box_height_min_ratio": 0.75,
    "text_box_height_max_ratio": 1.25,
    "text_layer_frame_edge_min_corr": 0.35,
    "waveform_corr": 0.50,
    "lufs_diff_max_abs": 3.0,
    "licensed_target_lufs": -14.0,
    "licensed_target_lufs_tol": 2.0,
    "speech_timing_tol_s": 0.50,
    "speech_overlap_min": 0.80,
    "duration_diff_max_s": 0.25,
}

# Tile grid & thresholds
TILE_ROWS = 10
TILE_COLS = 6
CONTENT_EDGE_THRESH = 4.0
CONTENT_STD_THRESH = 8.0

# Motion thresholds (0-255 uint8 gray scale)
FAST_MOTION_TILE_THRESH = 1.5
FAST_MOTION_PEAK_MIN = 3.0
SLOW_MOTION_TILE_THRESH = 2.0
SLOW_MOTION_PEAK_MIN = 3.5
EXTRA_MOTION_PEAK_MIN = 8.0

# Text region detection & missing thresholds
TEXT_GX_THRESH = 24.0
TEXT_STROKE_MIN_RATIO = 0.45
TEXT_EDGE_MIN_CORR = 0.35

# Speech activity threshold for licensed_remake
SPEECH_RMS_DB_THRESH = -40.0


def safe_pearson(a: np.ndarray, b: np.ndarray) -> float:
    """Fast float32 Pearson correlation (zero float64 promotion)."""
    af = a.astype(np.float32, copy=False).ravel()
    bf = b.astype(np.float32, copy=False).ravel()
    if af.size < 2:
        return 1.0
    ma = float(af.mean())
    mb = float(bf.mean())
    da = af - ma
    db = bf - mb
    va = float(np.dot(da, da))
    vb = float(np.dot(db, db))
    n = float(af.size)
    sa = math.sqrt(max(0.0, va / n))
    sb = math.sqrt(max(0.0, vb / n))
    if sa < 1e-5 and sb < 1e-5:
        return 1.0 if abs(ma - mb) < 1.0 else 0.0
    if sa < 1e-5 or sb < 1e-5:
        return 0.0
    denom = math.sqrt(va * vb)
    return float(np.clip(float(np.dot(da, db)) / denom, -1.0, 1.0)) if denom > 0.0 else 0.0


def tile_ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Global-window SSIM for one tile (0-255 float32 arrays, range [-1, 1])."""
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    af = a.astype(np.float32, copy=False)
    bf = b.astype(np.float32, copy=False)
    ma = float(af.mean())
    mb = float(bf.mean())
    da = af - ma
    db = bf - mb
    va = float(np.mean(da * da))
    vb = float(np.mean(db * db))
    cov = float(np.mean(da * db))
    num = (2.0 * ma * mb + c1) * (2.0 * cov + c2)
    den = (ma * ma + mb * mb + c1) * (va + vb + c2)
    if den <= 0.0:
        return 1.0
    return float(np.clip(num / den, -1.0, 1.0))


def _edge_mag(gray: np.ndarray) -> np.ndarray:
    gx = np.abs(gray[:, 1:] - gray[:, :-1])[:-1, :]
    gy = np.abs(gray[1:, :] - gray[:-1, :])[:, :-1]
    return gx + gy


def content_tile_structure(
    orig_gray: np.ndarray,
    reb_gray: np.ndarray,
    *,
    rows: int = TILE_ROWS,
    cols: int = TILE_COLS,
) -> dict[str, Any]:
    """Compare SSIM and edge magnitude correlation on tiles that hold content in ORIG."""
    h, w = orig_gray.shape[:2]
    ys = np.linspace(0, h, rows + 1, dtype=int)
    xs = np.linspace(0, w, cols + 1, dtype=int)
    ssims: list[float] = []
    edges: list[float] = []
    for r in range(rows):
        y0, y1 = int(ys[r]), int(ys[r + 1])
        if y1 - y0 < 4:
            continue
        for c in range(cols):
            x0, x1 = int(xs[c]), int(xs[c + 1])
            if x1 - x0 < 4:
                continue
            ot = orig_gray[y0:y1, x0:x1]
            rt = reb_gray[y0:y1, x0:x1]
            oe = _edge_mag(ot)
            o_std = float(ot.std())
            o_edge_mean = float(oe.mean())
            if o_std < CONTENT_STD_THRESH and o_edge_mean < CONTENT_EDGE_THRESH:
                continue
            re_ = _edge_mag(rt)
            ssims.append(tile_ssim(ot, rt))
            edges.append(safe_pearson(oe, re_))
    if not ssims:
        flat_ok = float(np.mean(np.abs(orig_gray - reb_gray))) < 8.0
        val = 1.0 if flat_ok else 0.0
        return {
            "content_tile_count": 0,
            "tile_ssim_mean": val,
            "tile_ssim_p10": val,
            "tile_edge_corr": val,
        }
    return {
        "content_tile_count": len(ssims),
        "tile_ssim_mean": float(np.mean(ssims)),
        "tile_ssim_p10": float(np.percentile(ssims, 10)),
        "tile_edge_corr": float(np.mean(edges)),
    }


def _import_cv2() -> Any | None:
    try:
        import cv2

        if cv2 is None:
            return None
        cv2.setNumThreads(1)
        return cv2
    except Exception:
        return None


def detect_text_boxes(
    orig_gray: np.ndarray,
    *,
    gx_thresh: float = TEXT_GX_THRESH,
) -> tuple[list[tuple[int, int, int, int]] | None, str]:
    """Detect horizontal high-contrast stroke bands (text-like boxes).

    Returns (boxes, status) where status is 'ok' or 'not_measured' (when cv2 is missing).
    """
    h, w = orig_gray.shape[:2]
    if h < 20 or w < 20:
        return [], "ok"
    cv2 = _import_cv2()
    if cv2 is None:
        return None, "not_measured"

    gx = np.abs(orig_gray[:, 1:] - orig_gray[:, :-1])
    gx_pad = np.zeros_like(orig_gray, dtype=np.uint8)
    gx_pad[:, :-1] = (gx >= gx_thresh).astype(np.uint8) * 255

    kernel_h = max(7, w // 20)
    kernel_v = 3
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_h, kernel_v))
    closed = cv2.morphologyEx(gx_pad, cv2.MORPH_CLOSE, k)
    n_lbl, _labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    boxes: list[tuple[int, int, int, int]] = []
    for i in range(1, n_lbl):
        bx, by, bw, bh, area = (int(stats[i, j]) for j in range(5))
        if bw < max(16, int(w * 0.12)) or bh < 5 or bh > int(h * 0.16):
            continue
        if bw / max(1, bh) < 1.5:
            continue
        fill = area / max(1, bw * bh)
        if fill < 0.30:
            continue
        patch_gx = gx[by : by + bh, bx : min(bx + bw, gx.shape[1])]
        if patch_gx.size == 0 or float(patch_gx.mean()) < 10.0:
            continue
        patch_luma = orig_gray[by : by + bh, bx : bx + bw]
        if float(patch_luma.std()) < 18.0:
            continue
        boxes.append((bx, by, bw, bh))
    return boxes, "ok"


def _norm_shot_key(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    if s.startswith("S") and s[1:].isdigit():
        return f"S{int(s[1:]):02d}"
    if s.isdigit():
        return f"S{int(s):02d}"
    return s


def _norm_box(item: Any) -> tuple[float, float, float, float] | None:
    if isinstance(item, dict):
        b = item.get("box", item)
    else:
        b = item
    if isinstance(b, dict):
        try:
            x, y, w, h = float(b["x"]), float(b["y"]), float(b["w"]), float(b["h"])
        except (KeyError, TypeError, ValueError):
            return None
    elif isinstance(b, (list, tuple)) and len(b) == 4:
        try:
            x, y, w, h = (float(v) for v in b)
        except (TypeError, ValueError):
            return None
    else:
        return None
    if not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0.0 or h <= 0.0:
        return None
    return (x, y, w, h)


def _parse_optional_time(raw: Any, *, field: str, sk: str, row_idx: int) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{sk} row {row_idx}: {field} must be a number, got {raw!r}")
    val = float(raw)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{sk} row {row_idx}: {field} must be finite and >= 0, got {raw!r}")
    return val


def load_text_boxes_json(path: Path) -> dict[str, list[dict[str, Any]]]:
    """Load declared per-shot text boxes JSON for licensed_remake (V1b).

    Strict: any malformed shot value, bad row, invalid box, or invalid t_in/hold_s
    raises ValueError naming the shot (never silently drops bad entries).
    """
    import json

    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"text boxes JSON must be an object: {path}")
    if "shots" in raw:
        if not isinstance(raw["shots"], dict):
            raise ValueError(f"text boxes JSON 'shots' must be an object: {path}")
        src = raw["shots"]
    else:
        src = raw
    out: dict[str, list[dict[str, Any]]] = {}
    for k, val in src.items():
        sk = _norm_shot_key(k)
        if not sk:
            raise ValueError(f"invalid shot key {k!r} in {path}")
        if isinstance(val, dict):
            if "texts" not in val or not isinstance(val["texts"], list):
                raise ValueError(f"{sk}: shot object must contain a 'texts' list")
            items_raw = val["texts"]
        elif isinstance(val, list):
            items_raw = val
        else:
            raise ValueError(f"{sk}: shot value must be a list or {{'texts': [...]}}, got {type(val).__name__}")
        parsed: list[dict[str, Any]] = []
        for row_idx, entry in enumerate(items_raw):
            if not isinstance(entry, dict):
                raise ValueError(f"{sk} row {row_idx}: entry must be an object, got {type(entry).__name__}")
            box = _norm_box(entry)
            if box is None:
                raise ValueError(f"{sk} row {row_idx}: invalid box {entry.get('box')!r}")
            kind = str(entry.get("kind") or entry.get("role") or "text").strip().lower()
            is_credit = bool(entry.get("is_credit") is True or kind == "credit")
            hold_s = _parse_optional_time(entry.get("hold_s"), field="hold_s", sk=sk, row_idx=row_idx)
            t_in = _parse_optional_time(entry.get("t_in"), field="t_in", sk=sk, row_idx=row_idx)
            layer_raw = entry.get("layer")
            if layer_raw is None or layer_raw == "":
                layer_name = "text.png"
            elif isinstance(layer_raw, str):
                layer_name = layer_raw.strip()
                if not layer_name or "/" in layer_name or "\\" in layer_name or ".." in layer_name:
                    raise ValueError(f"{sk} row {row_idx}: invalid layer filename {layer_raw!r}")
            else:
                raise ValueError(f"{sk} row {row_idx}: layer must be a filename string, got {layer_raw!r}")
            parsed.append({
                "text": str(entry.get("text") or ""),
                "box": box,
                "hold_s": hold_s,
                "t_in": t_in,
                "is_credit": is_credit,
                "layer": layer_name,
            })
        out[sk] = parsed
    return out


def alpha_bbox_norm(layer_rgba: np.ndarray | None, *, alpha_thresh: int = 16) -> tuple[float, float, float, float] | None:
    """Return normalized (x, y, w, h) bounding box of visible alpha pixels."""
    if layer_rgba is None or layer_rgba.ndim != 3 or layer_rgba.shape[2] < 4:
        return None
    h, w = layer_rgba.shape[:2]
    if h == 0 or w == 0:
        return None
    ys, xs = np.where(layer_rgba[:, :, 3] > alpha_thresh)
    if xs.size == 0:
        return None
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    return (x0 / float(w), y0 / float(h), (x1 - x0) / float(w), (y1 - y0) / float(h))


def _layer_word_boxes_px(alpha_u8: np.ndarray, *, alpha_thresh: int = 16) -> list[tuple[int, int, int, int]]:
    """Find word/token bounding boxes strictly from the transparent layer's alpha channel."""
    cv2 = _import_cv2()
    h, w = alpha_u8.shape[:2]
    mask = (alpha_u8 > alpha_thresh).astype(np.uint8) * 255
    if cv2 is None or mask.max() == 0:
        return []
    kw = max(2, int(round(w * 0.012)))
    kh = max(2, int(round(h * 0.008)))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, kh))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    n_lbl, _lbl, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    out: list[tuple[int, int, int, int]] = []
    for i in range(1, n_lbl):
        bx, by, bw, bh, _area = (int(stats[i, j]) for j in range(5))
        if bw < 3 or bh < 3:
            continue
        out.append((bx, by, bw, bh))
    return out


def _extract_layer_text_bboxes_norm(
    layer_rgba: np.ndarray,
    *,
    expected_count: int,
    alpha_thresh: int = 16,
) -> list[tuple[float, float, float, float]]:
    if expected_count <= 1:
        bb = alpha_bbox_norm(layer_rgba, alpha_thresh=alpha_thresh)
        return [bb] if bb is not None else []
    cv2 = _import_cv2()
    h, w = layer_rgba.shape[:2]
    if cv2 is None:
        bb = alpha_bbox_norm(layer_rgba, alpha_thresh=alpha_thresh)
        return [bb] if bb is not None else []
    mask = (layer_rgba[:, :, 3] > alpha_thresh).astype(np.uint8) * 255
    if mask.max() == 0:
        return []
    kw = max(9, int(round(w * 0.07)))
    kh = max(3, int(round(h * 0.012)))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, kh))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    n_lbl, _lbl, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    boxes: list[tuple[float, float, float, float]] = []
    for i in range(1, n_lbl):
        bx, by, bw, bh, _area = (int(stats[i, j]) for j in range(5))
        if bw < 4 or bh < 4:
            continue
        boxes.append((bx / float(w), by / float(h), bw / float(w), bh / float(h)))
    if not boxes:
        bb = alpha_bbox_norm(layer_rgba, alpha_thresh=alpha_thresh)
        return [bb] if bb is not None else []
    return boxes


def _layer_rgb_gray(layer_rgba: np.ndarray, *, cv2_mod: Any) -> np.ndarray:
    """Return alpha-weighted grayscale luminance of an RGBA layer (matches composited text strokes)."""
    rgb_u8 = np.clip(layer_rgba[:, :, :3], 0, 255).astype(np.uint8)
    gray = cv2_mod.cvtColor(rgb_u8, cv2_mod.COLOR_BGR2GRAY).astype(np.float32)
    alpha = layer_rgba[:, :, 3].astype(np.float32) / 255.0
    return gray * alpha


def _masked_layer_frame_edge_corr(
    layer_luma_crop: np.ndarray,
    alpha_crop: np.ndarray,
    frame_gray_crop: np.ndarray,
    *,
    cv2_mod: Any,
) -> float:
    """Edge correlation between layer RGB luminance and rendered frame, masked to visible strokes."""
    if layer_luma_crop.shape[0] < 3 or layer_luma_crop.shape[1] < 3:
        return 0.0
    k3 = np.ones((3, 3), dtype=np.uint8)
    stroke_mask = cv2_mod.dilate((alpha_crop >= 96.0).astype(np.uint8), k3)[:-1, :-1] > 0
    le = _edge_mag(layer_luma_crop)
    fe = _edge_mag(frame_gray_crop)
    if int(stroke_mask.sum()) >= 16:
        return safe_pearson(le[stroke_mask], fe[stroke_mask])
    return safe_pearson(le, fe)


def _box_union(boxes: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return (x0, y0, x1 - x0, y1 - y0)


def _overlap_area(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return ix * iy


def _center_dist(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    return math.hypot((a[0] + 0.5 * a[2]) - (b[0] + 0.5 * b[2]), (a[1] + 0.5 * a[3]) - (b[1] + 0.5 * b[3]))


def _box_window_px(
    exp: list[dict[str, Any]],
    idx: int,
    h: int,
    w: int,
) -> tuple[int, int, int, int]:
    """Declared box grown 15% sideways and 30% vertically, cut at the midline to neighbours."""
    X, Y, bw, bh = exp[idx]["box"]
    x0, x1 = X - 0.15 * bw, X + 1.15 * bw
    y0, y1 = Y - 0.30 * bh, Y + 1.30 * bh
    for j, other in enumerate(exp):
        if j == idx:
            continue
        OX, OY, ow, oh = other["box"]
        if min(X + bw, OX + ow) - max(X, OX) > 0.0:
            if OY + 0.5 * oh < Y + 0.5 * bh:
                y0 = max(y0, 0.5 * (OY + oh + Y))
            else:
                y1 = min(y1, 0.5 * (Y + bh + OY))
        elif min(Y + bh, OY + oh) - max(Y, OY) > 0.0:
            if OX + 0.5 * ow < X + 0.5 * bw:
                x0 = max(x0, 0.5 * (OX + ow + X))
            else:
                x1 = min(x1, 0.5 * (X + bw + OX))
    ax0 = max(0, min(w - 1, int(x0 * w)))
    ay0 = max(0, min(h - 1, int(y0 * h)))
    ax1 = max(ax0 + 1, min(w, int(x1 * w) + 1))
    ay1 = max(ay0 + 1, min(h, int(y1 * h) + 1))
    return (ax0, ay0, ax1, ay1)


def _measure_window_bbox_norm(
    alpha_u8: np.ndarray,
    exp: list[dict[str, Any]],
    idx: int,
    *,
    win_alpha_thresh: int = 128,
) -> tuple[tuple[float, float, float, float] | None, tuple[int, int, int, int]]:
    """Measure alpha > 128 bbox inside the midline-clipped window for declared box ``idx``."""
    h, w = alpha_u8.shape[:2]
    ax0, ay0, ax1, ay1 = _box_window_px(exp, idx, h, w)
    crop = alpha_u8[ay0:ay1, ax0:ax1]
    ys, xs = np.where(crop > win_alpha_thresh)
    if xs.size == 0:
        return None, (ax0, ay0, ax1, ay1)
    bx0 = (int(xs.min()) + ax0) / float(w)
    bx1 = (int(xs.max()) + 1 + ax0) / float(w)
    by0 = (int(ys.min()) + ay0) / float(h)
    by1 = (int(ys.max()) + 1 + ay0) / float(h)
    return (bx0, by0, bx1 - bx0, by1 - by0), (ax0, ay0, ax1, ay1)


def check_licensed_text_shot(
    frame_gray_or_bgr: np.ndarray,
    layer_rgba: np.ndarray | None,
    expected_boxes: list[dict[str, Any]] | None,
    *,
    alpha_thresh: int = 16,
    window_alpha_thresh: int = 128,
    entry_frames: list[np.ndarray] | None = None,
) -> dict[str, Any]:
    """V1b honest text check for licensed_remake (ZERO auto text detection on frame!).

    Checks:
      1. Window method (CTO addendum 2026-12-29): per declared box take alpha > 128 inside
         the box grown 15% sideways and 30% up/down, clipped at the midline to neighbouring
         declared boxes; check centre shift <= 0.08, width ratio in [0.90, 1.10], height
         ratio in [0.75, 1.25] (credit lines excluded from size check).
         Meaningful alpha > 128 pixels outside every declared box's window fail as
         ``undeclared_text`` (or ``shifted(...)`` when near an empty declared box).
      2. Rendered frame really shows the layer: masked RGB luminance edge correlation between
         layer and frame inside the box (and per word blob from alpha) >= 0.35.
         When ``entry_frames`` is given (one per entry, e.g. staggered ``t_in``), each entry
         is checked against its own sampled frame.
    Missing cv2, missing json/boxes when layer has text -> status='not_measured'.
    """
    cv2 = _import_cv2()
    if cv2 is None:
        return {"status": "not_measured", "reason": "cv2_unavailable", "missing_count": 0, "issues": []}

    exp = [e for e in (expected_boxes or []) if isinstance(e, dict) and e.get("box") is not None]
    layer_bb = alpha_bbox_norm(layer_rgba, alpha_thresh=alpha_thresh)

    if layer_bb is not None and not exp:
        return {
            "status": "not_measured",
            "reason": "layer_has_text_without_box",
            "missing_count": 0,
            "issues": [],
        }
    if not exp:
        return {"status": "no_text", "reason": None, "missing_count": 0, "issues": []}
    if layer_rgba is None or layer_bb is None:
        return {
            "status": "missing_text",
            "reason": "text_layer_missing_or_empty",
            "missing_count": len(exp),
            "issues": [{"reason": "text_layer_missing_or_empty", "text": e.get("text", "")} for e in exp],
        }

    def _to_gray(fr: np.ndarray) -> np.ndarray:
        if fr.ndim == 3:
            return cv2.cvtColor(np.clip(fr, 0, 255).astype(np.uint8), cv2.COLOR_BGR2GRAY).astype(np.float32)
        return fr.astype(np.float32)

    default_f_gray = _to_gray(frame_gray_or_bgr)
    fh, fw = default_f_gray.shape[:2]

    lh, lw = layer_rgba.shape[:2]
    layer_alpha_u8 = np.clip(layer_rgba[:, :, 3], 0, 255).astype(np.uint8)

    # Align layer RGBA cleanly to rendered frame dimensions for masked RGB edge comparison.
    layer_rs = (
        cv2.resize(layer_rgba.astype(np.float32), (fw, fh), interpolation=cv2.INTER_AREA)
        if layer_rgba.shape[:2] != (fh, fw)
        else layer_rgba.astype(np.float32)
    )
    alpha_rs = layer_rs[:, :, 3]
    alpha_u8 = np.clip(alpha_rs, 0, 255).astype(np.uint8)
    layer_luma = _layer_rgb_gray(layer_rs, cv2_mod=cv2)

    shift_max = FROZEN_FLOORS["text_box_center_shift_max"]
    w_min = FROZEN_FLOORS["text_box_size_min_ratio"]
    w_max = FROZEN_FLOORS["text_box_size_max_ratio"]
    h_min = FROZEN_FLOORS["text_box_height_min_ratio"]
    h_max = FROZEN_FLOORS["text_box_height_max_ratio"]
    edge_min = FROZEN_FLOORS["text_layer_frame_edge_min_corr"]

    covered = np.zeros((lh, lw), dtype=bool)
    measured: list[tuple[float, float, float, float] | None] = []
    for ei in range(len(exp)):
        bb, (ax0, ay0, ax1, ay1) = _measure_window_bbox_norm(
            layer_alpha_u8, exp, ei, win_alpha_thresh=window_alpha_thresh,
        )
        covered[ay0:ay1, ax0:ax1] = True
        measured.append(bb)

    # Detect meaningful alpha > 128 components completely outside all declared windows.
    outside_mask = ((layer_alpha_u8 > window_alpha_thresh) & (~covered)).astype(np.uint8) * 255
    unassigned: list[tuple[float, float, float, float, float]] = []
    if outside_mask.max() > 0:
        n_lbl, _lbl, stats, _ = cv2.connectedComponentsWithStats(outside_mask, connectivity=8)
        for ci in range(1, n_lbl):
            bx, by, bw_px, bh_px, area = (int(stats[ci, j]) for j in range(5))
            if not ((bw_px >= 3 and bh_px >= 3) or area >= 12):
                continue
            ub = (bx / float(lw), by / float(lh), bw_px / float(lw), bh_px / float(lh))
            min_d = min(_center_dist(ub, e["box"]) for e in exp)
            unassigned.append((*ub, min_d))

    empty_idxs = [j for j in range(len(exp)) if measured[j] is None]
    shifted_for_empty: dict[int, list[tuple[float, float, float, float]]] = {}
    truly_undeclared: list[tuple[float, float, float, float, float]] = []
    for u in unassigned:
        ub = u[:4]
        best_e = -1
        best_ed = 999.0
        for ej in empty_idxs:
            ed = _center_dist(ub, exp[ej]["box"])
            if ed < best_ed:
                best_ed = ed
                best_e = ej
        if best_e >= 0 and best_ed <= 0.25:
            shifted_for_empty.setdefault(best_e, []).append(ub)
        else:
            truly_undeclared.append(u)

    issues: list[dict[str, Any]] = []
    for ei, entry in enumerate(exp):
        ox, oy, ow, oh = entry["box"]
        is_credit = bool(entry.get("is_credit", False))
        ocx, ocy = ox + 0.5 * ow, oy + 0.5 * oh
        mb = measured[ei]
        if mb is None:
            if ei in shifted_for_empty:
                rx, ry, rw, rh = _box_union(shifted_for_empty[ei])
                dx = abs((rx + 0.5 * rw) - ocx)
                dy = abs((ry + 0.5 * rh) - ocy)
                issues.append({
                    "text": entry.get("text", ""),
                    "reason": f"shifted(dx={dx:.3f},dy={dy:.3f})",
                    "orig_box": [round(v, 4) for v in (ox, oy, ow, oh)],
                    "layer_box": [round(v, 4) for v in (rx, ry, rw, rh)],
                })
            else:
                issues.append({"text": entry.get("text", ""), "reason": "no_matching_alpha_box"})
            continue

        rx, ry, rw, rh = mb
        dx = abs((rx + 0.5 * rw) - ocx)
        dy = abs((ry + 0.5 * rh) - ocy)
        wr = rw / max(1e-5, ow)
        hr = rh / max(1e-5, oh)

        box_reasons: list[str] = []
        if dx > shift_max or dy > shift_max:
            box_reasons.append(f"shifted(dx={dx:.3f},dy={dy:.3f})")
        if not is_credit and (wr < w_min or wr > w_max or hr < h_min or hr > h_max):
            box_reasons.append(f"size(wr={wr:.3f},hr={hr:.3f})")

        # Rendered-frame presence check inside this entry's measured window box.
        if entry_frames is not None and ei < len(entry_frames):
            f_gray = _to_gray(entry_frames[ei])
            if f_gray.shape[:2] != (fh, fw):
                f_gray = cv2.resize(f_gray, (fw, fh), interpolation=cv2.INTER_AREA)
        else:
            f_gray = default_f_gray

        px0 = max(0, int(math.floor(rx * fw)) - 2)
        py0 = max(0, int(math.floor(ry * fh)) - 2)
        px1 = min(fw, int(math.ceil((rx + rw) * fw)) + 2)
        py1 = min(fh, int(math.ceil((ry + rh) * fh)) + 2)
        if (px1 - px0) >= 4 and (py1 - py0) >= 4:
            a_crop = alpha_rs[py0:py1, px0:px1]
            l_crop = layer_luma[py0:py1, px0:px1]
            f_crop = f_gray[py0:py1, px0:px1]
            whole_ec = _masked_layer_frame_edge_corr(l_crop, a_crop, f_crop, cv2_mod=cv2)
            if whole_ec < edge_min:
                box_reasons.append(f"frame_edge_corr={whole_ec:.3f}<{edge_min:.2f}")
            else:
                word_boxes = _layer_word_boxes_px(alpha_u8[py0:py1, px0:px1], alpha_thresh=alpha_thresh)
                meaningful = [wb for wb in word_boxes if wb[2] >= 6 and wb[3] >= 5]
                if len(meaningful) >= 2:
                    for (wx, wy, ww, wh) in meaningful:
                        wx0, wy0 = max(0, wx - 1), max(0, wy - 1)
                        wx1, wy1 = min(a_crop.shape[1], wx + ww + 1), min(a_crop.shape[0], wy + wh + 1)
                        if (wx1 - wx0) < 6 or (wy1 - wy0) < 5:
                            continue
                        wa = a_crop[wy0:wy1, wx0:wx1]
                        if int((wa >= 96.0).sum()) < 12:
                            continue
                        wec = _masked_layer_frame_edge_corr(
                            l_crop[wy0:wy1, wx0:wx1], wa, f_crop[wy0:wy1, wx0:wx1], cv2_mod=cv2,
                        )
                        if wec < edge_min:
                            box_reasons.append(f"word_missing(ec={wec:.3f}<{edge_min:.2f})")
                            break
        if box_reasons:
            issues.append({
                "text": entry.get("text", ""),
                "reason": ",".join(box_reasons),
                "orig_box": [round(v, 4) for v in (ox, oy, ow, oh)],
                "layer_box": [round(v, 4) for v in (rx, ry, rw, rh)],
            })

    if truly_undeclared:
        u_box = _box_union([u[:4] for u in truly_undeclared])
        min_d = min(u[4] for u in truly_undeclared)
        issues.append({
            "text": "",
            "reason": f"undeclared_text(dist={min_d:.3f})",
            "layer_box": [round(v, 4) for v in u_box],
        })

    return {
        "status": "missing_text" if issues else "ok",
        "reason": issues[0]["reason"] if issues else None,
        "missing_count": len(issues),
        "orig_count": len(exp),
        "issues": issues,
    }


def check_text_regions_frame(
    orig_gray: np.ndarray,
    reb_gray: np.ndarray,
    *,
    profile: str = "same_source",
) -> dict[str, Any]:
    """Check text regions on one frame.

    - same_source: checks stroke & edge preservation inside every ORIG text box.
    - licensed_remake: checks place and size of detected REBUILD boxes against ORIG boxes
      (never compares stroke identity).
    - Missing cv2 returns status='not_measured' (never silently passes).
    """
    o_boxes, status = detect_text_boxes(orig_gray)
    if status != "ok" or o_boxes is None:
        return {
            "status": "not_measured",
            "reason": "cv2_unavailable",
            "orig_boxes": None,
            "missing_boxes": None,
            "missing_regions": [],
        }
    if not o_boxes:
        return {"status": "ok", "orig_boxes": 0, "missing_boxes": 0, "missing_regions": []}

    if profile == "licensed_remake":
        r_boxes, r_status = detect_text_boxes(reb_gray)
        if r_status != "ok" or r_boxes is None:
            return {
                "status": "not_measured",
                "reason": "cv2_unavailable",
                "orig_boxes": None,
                "missing_boxes": None,
                "missing_regions": [],
            }
        fh, fw = orig_gray.shape[:2]
        shift_max = FROZEN_FLOORS["text_box_center_shift_max"]
        size_min = FROZEN_FLOORS["text_box_size_min_ratio"]
        size_max = FROZEN_FLOORS["text_box_size_max_ratio"]
        missing: list[dict[str, Any]] = []
        used: set[int] = set()
        for (ox, oy, ow, oh) in o_boxes:
            ocx = (ox + 0.5 * ow) / max(1, fw)
            ocy = (oy + 0.5 * oh) / max(1, fh)
            best_j = -1
            best_dist = 999.0
            for j, (rx, ry, rw, rh) in enumerate(r_boxes):
                if j in used:
                    continue
                rcx = (rx + 0.5 * rw) / max(1, fw)
                rcy = (ry + 0.5 * rh) / max(1, fh)
                dx = abs(rcx - ocx)
                dy = abs(rcy - ocy)
                wr = rw / max(1.0, float(ow))
                hr = rh / max(1.0, float(oh))
                if dx <= shift_max and dy <= shift_max and size_min <= wr <= size_max and size_min <= hr <= size_max:
                    dist = math.hypot(dx, dy)
                    if dist < best_dist:
                        best_dist = dist
                        best_j = j
            if best_j >= 0:
                used.add(best_j)
            else:
                missing.append({"box": [ox, oy, ow, oh], "reason": "box_missing_or_layout_mismatch"})
        return {
            "status": "ok",
            "orig_boxes": len(o_boxes),
            "missing_boxes": len(missing),
            "missing_regions": missing,
        }

    missing = []
    for (bx, by, bw, bh) in o_boxes:
        og = orig_gray[by : by + bh, bx : bx + bw]
        rg = reb_gray[by : by + bh, bx : bx + bw]
        if og.shape[0] < 3 or og.shape[1] < 3:
            continue
        ogx = np.abs(og[:, 1:] - og[:, :-1])
        rgx = np.abs(rg[:, 1:] - rg[:, :-1])
        o_stroke = float(ogx.mean())
        r_stroke = float(rgx.mean())
        stroke_ratio = r_stroke / max(o_stroke, 1.0)
        oe = _edge_mag(og)
        re_ = _edge_mag(rg)
        ec = safe_pearson(oe, re_)
        if stroke_ratio < TEXT_STROKE_MIN_RATIO or ec < TEXT_EDGE_MIN_CORR:
            missing.append({
                "box": [bx, by, bw, bh],
                "stroke_ratio": round(stroke_ratio, 3),
                "edge_corr": round(ec, 3),
            })
    return {
        "status": "ok",
        "orig_boxes": len(o_boxes),
        "missing_boxes": len(missing),
        "missing_regions": missing,
    }


def _tile_diff_map(a: np.ndarray, b: np.ndarray, rows: int = TILE_ROWS, cols: int = TILE_COLS) -> np.ndarray:
    """Mean abs difference per tile, shape (rows, cols)."""
    diff = np.abs(a.astype(np.float32) - b.astype(np.float32))
    h, w = diff.shape
    rh = max(1, h // rows)
    cw = max(1, w // cols)
    cropped = diff[: rh * rows, : cw * cols]
    return cropped.reshape(rows, rh, cols, cw).mean(axis=(1, 3))


def estimate_scale_change(gray_start: np.ndarray, gray_end: np.ndarray) -> float | None:
    """Estimate isotropic zoom scale from gray_start -> gray_end (1.06 = 6% push-in).

    Masks out static overlays / detected text boxes so fixed captions or logos
    cannot anchor the estimated scale to 1.000. Works independently on each video
    so licensed_remake with a different photo still measures true zoom amount
    and direction. Returns None when untrackable.
    """
    cv2 = _import_cv2()
    if cv2 is None:
        return None
    a = gray_start.astype(np.float32)
    b = gray_end.astype(np.float32)
    if float(a.std()) < 6.0 or float(b.std()) < 6.0:
        return None
    h, w = a.shape[:2]
    cy, cx = h * 0.5, w * 0.5
    y0, y1 = int(h * 0.19), int(h * 0.81)
    x0, x1 = int(w * 0.19), int(w * 0.81)
    if y1 - y0 < 16 or x1 - x0 < 16:
        return None

    # Build a mask excluding static overlays (text banners, logos, watermarks).
    mask = np.ones((h, w), dtype=bool)
    t_boxes, t_st = detect_text_boxes(a)
    if t_st == "ok" and t_boxes:
        for (bx, by, bw, bh) in t_boxes:
            mask[max(0, by - 4) : min(h, by + bh + 4), max(0, bx - 4) : min(w, bx + bw + 4)] = False
    t_boxes_end, t_st_end = detect_text_boxes(b)
    if t_st_end == "ok" and t_boxes_end:
        for (bx, by, bw, bh) in t_boxes_end:
            mask[max(0, by - 4) : min(h, by + bh + 4), max(0, bx - 4) : min(w, bx + bw + 4)] = False
    crop_mask = mask[y0:y1, x0:x1]
    moving_mask = (np.abs(b[y0:y1, x0:x1] - a[y0:y1, x0:x1]) >= 1.5) & crop_mask
    if int(moving_mask.sum()) >= int(0.20 * crop_mask.size):
        use_mask = moving_mask
    elif int(crop_mask.sum()) >= int(0.25 * crop_mask.size):
        use_mask = crop_mask
    else:
        use_mask = np.ones_like(crop_mask, dtype=bool)

    ref = b[y0:y1, x0:x1][use_mask]
    if ref.size < 32 or float(ref.std()) < 4.0:
        return None
    best_s = 1.0
    best_score = -2.0
    for s in np.linspace(0.86, 1.16, 16):
        M = cv2.getRotationMatrix2D((cx, cy), 0.0, float(s))
        warped = cv2.warpAffine(a, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        sc = safe_pearson(warped[y0:y1, x0:x1][use_mask], ref)
        if sc > best_score:
            best_score = sc
            best_s = float(s)
    lo, hi = max(0.84, best_s - 0.02), min(1.18, best_s + 0.02)
    for s in np.linspace(lo, hi, 9):
        M = cv2.getRotationMatrix2D((cx, cy), 0.0, float(s))
        warped = cv2.warpAffine(a, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        sc = safe_pearson(warped[y0:y1, x0:x1][use_mask], ref)
        if sc > best_score:
            best_score = sc
            best_s = float(s)
    if best_score < 0.65:
        return None
    return round(best_s, 4)


def _eval_motion_pairs(
    orig_pairs: list[np.ndarray],
    reb_pairs: list[np.ndarray],
    *,
    tile_thresh: float,
    peak_min: float,
    lag_tol: int = 1,
) -> dict[str, Any]:
    if not orig_pairs:
        return {
            "active": False,
            "orig_peak": 0.0,
            "reb_peak": 0.0,
            "energy_ratio": 1.0,
            "motion_corr": 1.0,
            "best_lag_samples": 0,
            "frozen": False,
            "wrong_amount": False,
            "wrong_window": False,
        }
    o_arr = np.stack(orig_pairs, axis=0)
    r_arr = np.stack(reb_pairs, axis=0)
    orig_peak = float(o_arr.max())
    reb_peak = float(r_arr.max())
    orig_active_mask = o_arr >= tile_thresh
    reb_active_mask = r_arr >= tile_thresh

    orig_active = bool(orig_peak >= peak_min and orig_active_mask.any())
    if not orig_active:
        extra = bool(reb_peak >= EXTRA_MOTION_PEAK_MIN and reb_active_mask.any())
        return {
            "active": False,
            "orig_peak": round(orig_peak, 3),
            "reb_peak": round(reb_peak, 3),
            "energy_ratio": 1.0 if not extra else 0.0,
            "motion_corr": 0.0 if extra else 1.0,
            "best_lag_samples": 0,
            "frozen": False,
            "wrong_amount": False,
            "wrong_window": extra,
        }

    o_energy = float(o_arr[orig_active_mask].sum())
    r_total_energy = float(r_arr[reb_active_mask].sum()) if reb_active_mask.any() else 0.0
    total_energy_ratio = r_total_energy / max(o_energy, 1e-5)

    # Frozen: original moves clearly, rebuild shows almost no motion anywhere.
    if total_energy_ratio < 0.25:
        return {
            "active": True,
            "orig_peak": round(orig_peak, 3),
            "reb_peak": round(reb_peak, 3),
            "energy_ratio": round(total_energy_ratio, 3),
            "motion_corr": 0.0,
            "best_lag_samples": 0,
            "frozen": True,
            "wrong_amount": False,
            "wrong_window": False,
        }

    # Best spatial+temporal correlation within +/-lag_tol samples (1-frame jitter must not fail).
    k = o_arr.shape[0]
    max_lag = min(int(lag_tol), max(0, k - 1))
    best_corr = -2.0
    best_lag = 0
    for lag in range(-max_lag, max_lag + 1):
        if lag == 0:
            os_, rs_ = o_arr, r_arr
        elif lag > 0:
            os_, rs_ = o_arr[:-lag], r_arr[lag:]
        else:
            os_, rs_ = o_arr[-lag:], r_arr[: k + lag]
        mask = (os_ >= tile_thresh) | (rs_ >= tile_thresh)
        ov = os_[mask]
        rv = rs_[mask]
        c = (1.0 if total_energy_ratio >= FROZEN_FLOORS["motion_energy_min_ratio"] else 0.0) if ov.size < 2 else safe_pearson(ov, rv)
        if c > best_corr:
            best_corr = c
            best_lag = lag

    wrong_amount = bool(
        total_energy_ratio < FROZEN_FLOORS["motion_energy_min_ratio"]
        or total_energy_ratio > FROZEN_FLOORS["motion_energy_max_ratio"]
    )
    wrong_window = bool(best_corr < FROZEN_FLOORS["motion_corr"])
    return {
        "active": True,
        "orig_peak": round(orig_peak, 3),
        "reb_peak": round(reb_peak, 3),
        "energy_ratio": round(total_energy_ratio, 3),
        "motion_corr": round(best_corr, 3),
        "best_lag_samples": best_lag,
        "frozen": False,
        "wrong_amount": wrong_amount,
        "wrong_window": wrong_window,
    }


def evaluate_shot_motion(
    ts_list: list[float],
    o_grays: list[np.ndarray],
    r_grays: list[np.ndarray],
) -> dict[str, Any]:
    """Evaluate fast (step ~0.1-0.2s), slow/drift (lag ~1.0s + start-vs-end), amount, and zoom direction."""
    n = len(ts_list)
    if n < 2:
        return {
            "motion_status": "not_measured",
            "motion_fast_corr": None,
            "motion_slow_corr": None,
            "orig_motion_peak": 0.0,
            "reb_motion_peak": 0.0,
            "orig_scale": None,
            "reb_scale": None,
            "best_lag_samples": 0,
            "frozen": False,
            "wrong_amount": False,
            "wrong_direction": False,
            "wrong_window": False,
            "not_measured": True,
            "fast_active": False,
            "slow_active": False,
        }

    o_fast: list[np.ndarray] = []
    r_fast: list[np.ndarray] = []
    for i in range(n - 1):
        dt = ts_list[i + 1] - ts_list[i]
        if 0.02 <= dt <= 0.35:
            o_fast.append(_tile_diff_map(o_grays[i], o_grays[i + 1]))
            r_fast.append(_tile_diff_map(r_grays[i], r_grays[i + 1]))

    o_slow: list[np.ndarray] = []
    r_slow: list[np.ndarray] = []
    for i in range(n - 1):
        target = ts_list[i] + 1.0
        best_j = -1
        best_err = 0.45
        for j in range(i + 1, n):
            dt = ts_list[j] - ts_list[i]
            if dt < 0.6:
                continue
            if dt > 1.6:
                break
            err = abs(ts_list[j] - target)
            if err < best_err:
                best_err = err
                best_j = j
        if best_j > i:
            o_slow.append(_tile_diff_map(o_grays[i], o_grays[best_j]))
            r_slow.append(_tile_diff_map(r_grays[i], r_grays[best_j]))
    if (ts_list[-1] - ts_list[0]) >= 1.5:
        o_slow.append(_tile_diff_map(o_grays[0], o_grays[-1]))
        r_slow.append(_tile_diff_map(r_grays[0], r_grays[-1]))

    lag_tol = int(FROZEN_FLOORS["motion_lag_tol_samples"])
    fast = _eval_motion_pairs(o_fast, r_fast, tile_thresh=FAST_MOTION_TILE_THRESH, peak_min=FAST_MOTION_PEAK_MIN, lag_tol=lag_tol)
    slow = _eval_motion_pairs(o_slow, r_slow, tile_thresh=SLOW_MOTION_TILE_THRESH, peak_min=SLOW_MOTION_PEAK_MIN, lag_tol=lag_tol)

    # Zoom amount & direction via independent scale estimation (start -> end).
    orig_scale = estimate_scale_change(o_grays[0], o_grays[-1]) if (ts_list[-1] - ts_list[0]) >= 0.8 else None
    reb_scale = estimate_scale_change(r_grays[0], r_grays[-1]) if (ts_list[-1] - ts_list[0]) >= 0.8 else None
    wrong_direction = False
    wrong_amount_scale = False
    min_delta = FROZEN_FLOORS["motion_direction_min_scale_delta"]
    if orig_scale is not None and reb_scale is not None:
        od = orig_scale - 1.0
        rd = reb_scale - 1.0
        if abs(od) >= min_delta:
            # Opposite sign or collapsed to static
            if od * rd <= 0.0 and abs(rd) >= min_delta * 0.5:
                wrong_direction = True
            else:
                ratio = rd / od
                if ratio < FROZEN_FLOORS["motion_scale_min_ratio"] or ratio > FROZEN_FLOORS["motion_scale_max_ratio"]:
                    wrong_amount_scale = True

    reb_moved_scale = bool(reb_scale is not None and abs(reb_scale - 1.0) >= min_delta)
    frozen = bool((fast["frozen"] or slow["frozen"]) and not (wrong_amount_scale and reb_moved_scale))
    wrong_amount = bool(fast["wrong_amount"] or slow["wrong_amount"] or wrong_amount_scale)
    wrong_window = bool(fast["wrong_window"] or slow["wrong_window"])
    if frozen:
        status = "frozen"
    elif wrong_direction:
        status = "wrong_direction"
    elif wrong_amount:
        status = "wrong_amount"
    elif wrong_window:
        status = "wrong_window"
    elif fast["active"] or slow["active"]:
        status = "ok"
    else:
        status = "static_both"

    best_lag = fast["best_lag_samples"] if fast["active"] else slow["best_lag_samples"]
    return {
        "motion_status": status,
        "motion_fast_corr": fast["motion_corr"],
        "motion_slow_corr": slow["motion_corr"],
        "orig_motion_peak": round(max(fast["orig_peak"], slow["orig_peak"]), 3),
        "reb_motion_peak": round(max(fast["reb_peak"], slow["reb_peak"]), 3),
        "orig_scale": orig_scale,
        "reb_scale": reb_scale,
        "best_lag_samples": best_lag,
        "frozen": frozen,
        "wrong_amount": wrong_amount,
        "wrong_direction": wrong_direction,
        "wrong_window": wrong_window,
        "not_measured": False,
        "fast_active": fast["active"],
        "slow_active": slow["active"],
        "fast": fast,
        "slow": slow,
    }


def extract_pcm_mono_checked(video: Path, *, sample_rate: int = 8000) -> tuple[np.ndarray, bool, str]:
    """Decode mono float32 PCM using ffmpeg -threads 1, reporting decode success explicitly."""
    res = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "-",
        ],
        capture_output=True, check=False,
    )
    if res.returncode != 0:
        return np.zeros(0, dtype=np.float32), False, f"ffmpeg_rc_{res.returncode}"
    raw = res.stdout or b""
    if len(raw) < 2:
        return np.zeros(0, dtype=np.float32), False, "ffmpeg_empty_pcm"
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, True, ""


def extract_pcm_mono(video: Path, *, sample_rate: int = 8000) -> np.ndarray:
    pcm, ok, _ = extract_pcm_mono_checked(video, sample_rate=sample_rate)
    return pcm if ok else np.zeros(0, dtype=np.float32)


def waveform_best_corr(
    orig_pcm: np.ndarray,
    reb_pcm: np.ndarray,
    *,
    sample_rate: int = 8000,
    max_lag_s: float = 2.0,
) -> dict[str, Any]:
    """FFT normalized waveform cross-correlation within +/-max_lag_s.

    Empty inputs return status='not_measured' and waveform_corr=None (never 1.0).
    """
    no = int(orig_pcm.size)
    nr = int(reb_pcm.size)
    if no < 16 or nr < 16:
        return {
            "status": "not_measured",
            "waveform_corr": None,
            "best_lag_s": None,
            "orig_rms": None,
            "reb_rms": None,
        }
    orig_rms = float(np.sqrt(np.mean(orig_pcm * orig_pcm)))
    reb_rms = float(np.sqrt(np.mean(reb_pcm * reb_pcm)))
    if orig_rms < 1e-4 or reb_rms < 1e-4:
        return {
            "status": "silent",
            "waveform_corr": 0.0,
            "best_lag_s": 0.0,
            "orig_rms": round(orig_rms, 6),
            "reb_rms": round(reb_rms, 6),
        }

    a = orig_pcm - float(orig_pcm.mean())
    b = reb_pcm - float(reb_pcm.mean())
    norm_denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if norm_denom <= 1e-9:
        return {
            "status": "silent",
            "waveform_corr": 0.0,
            "best_lag_s": 0.0,
            "orig_rms": round(orig_rms, 6),
            "reb_rms": round(reb_rms, 6),
        }

    n_fft = 1 << int(math.ceil(math.log2(no + nr - 1)))
    fa = np.fft.rfft(a, n=n_fft)
    fb = np.fft.rfft(b, n=n_fft)
    cc = np.fft.irfft(fb * np.conj(fa), n=n_fft)

    max_lag = min(int(round(max_lag_s * sample_rate)), max(no, nr) - 1)
    pos = cc[: max_lag + 1]
    neg = cc[n_fft - max_lag :] if max_lag > 0 else np.zeros(0, dtype=cc.dtype)
    best_pos_i = int(np.argmax(pos))
    best_pos_v = float(pos[best_pos_i])
    if neg.size > 0:
        best_neg_i = int(np.argmax(neg))
        best_neg_v = float(neg[best_neg_i])
        if best_neg_v > best_pos_v:
            best_v = best_neg_v
            best_lag = best_neg_i - max_lag
        else:
            best_v = best_pos_v
            best_lag = best_pos_i
    else:
        best_v = best_pos_v
        best_lag = best_pos_i

    corr = float(np.clip(best_v / norm_denom, -1.0, 1.0))
    return {
        "status": "measured",
        "waveform_corr": round(corr, 4),
        "best_lag_s": round(best_lag / float(sample_rate), 4),
        "orig_rms": round(orig_rms, 6),
        "reb_rms": round(reb_rms, 6),
    }


def speech_timing_comparison(
    orig_pcm: np.ndarray,
    reb_pcm: np.ndarray,
    *,
    sample_rate: int = 8000,
    bin_s: float = 0.1,
    db_thresh: float = SPEECH_RMS_DB_THRESH,
) -> dict[str, Any]:
    """Compare when speech starts, stops, and overlaps (for licensed_remake)."""
    hop = max(1, int(round(bin_s * sample_rate)))
    if orig_pcm.size < hop or reb_pcm.size < hop:
        return {
            "status": "not_measured",
            "start_diff_s": None,
            "end_diff_s": None,
            "overlap": None,
        }

    def _active_bins(pcm: np.ndarray) -> np.ndarray:
        n_bins = pcm.size // hop
        seg = pcm[: n_bins * hop].reshape(n_bins, hop)
        rms = np.sqrt(np.mean(seg * seg, axis=1))
        db = 20.0 * np.log10(np.maximum(rms, 1e-5))
        return db >= db_thresh

    oa = _active_bins(orig_pcm)
    ra = _active_bins(reb_pcm)
    n = min(oa.size, ra.size)
    if n == 0:
        return {"status": "not_measured", "start_diff_s": None, "end_diff_s": None, "overlap": None}
    oa_n, ra_n = oa[:n], ra[:n]
    overlap = float(np.mean(oa_n == ra_n))
    oi = np.flatnonzero(oa_n)
    ri = np.flatnonzero(ra_n)
    if oi.size == 0 and ri.size == 0:
        return {"status": "ok", "start_diff_s": 0.0, "end_diff_s": 0.0, "overlap": 1.0}
    if oi.size == 0 or ri.size == 0:
        return {"status": "mismatch", "start_diff_s": 99.0, "end_diff_s": 99.0, "overlap": round(overlap, 3)}
    start_diff = abs(int(ri[0]) - int(oi[0])) * bin_s
    end_diff = abs(int(ri[-1]) - int(oi[-1])) * bin_s
    return {
        "status": "ok",
        "orig_start_s": round(int(oi[0]) * bin_s, 2),
        "orig_end_s": round((int(oi[-1]) + 1) * bin_s, 2),
        "reb_start_s": round(int(ri[0]) * bin_s, 2),
        "reb_end_s": round((int(ri[-1]) + 1) * bin_s, 2),
        "start_diff_s": round(start_diff, 3),
        "end_diff_s": round(end_diff, 3),
        "overlap": round(overlap, 3),
    }


def evaluate_honest_gate(
    *,
    profile: str = "same_source",
    visual_similarity_pct: float,
    orig_cuts: int,
    reb_cuts: int,
    matched_cuts: int,
    edge_corr: float,
    worst_moment_min_sim_pct: float,
    tile_ssim_mean: float,
    tile_ssim_p10: float,
    tile_edge_corr: float,
    frozen_shots: int,
    wrong_motion_shots: int,
    unmeasured_motion_shots: int = 0,
    missing_text_shots: int,
    unmeasured_text_shots: int = 0,
    audio_status: str,
    waveform_corr: float | None,
    lufs_diff: Any,
    rebuild_lufs: Any = None,
    missing_bursts: int,
    extra_bursts: int,
    speech_timing: dict[str, Any] | None = None,
    duration_diff_s: float,
    round_num: int = 1,
    max_rounds: int = 3,
    target_similarity: float = 95.0,
) -> dict[str, Any]:
    """Independent-floor verdict for same_source or licensed_remake profile."""
    if profile not in VALID_PROFILES:
        raise ValueError(f"unknown profile {profile!r}; expected one of {VALID_PROFILES}")

    fl = dict(FROZEN_FLOORS)
    fl["visual_similarity_pct"] = round(float(target_similarity), 2)

    sim = round(float(visual_similarity_pct), 2)
    err = round(100.0 - sim, 2)
    cut_pct = round(100.0 * matched_cuts / orig_cuts, 2) if orig_cuts > 0 else 100.0
    extra_cuts = max(0, int(reb_cuts) - int(matched_cuts))
    cut_prec = round(100.0 * matched_cuts / reb_cuts, 2) if reb_cuts > 0 else (100.0 if orig_cuts == 0 else 0.0)
    ec = round(float(edge_corr), 4)
    worst_sim = round(float(worst_moment_min_sim_pct), 2)
    t_ssim = round(float(tile_ssim_mean), 4)
    t_p10 = round(float(tile_ssim_p10), 4)
    t_edge = round(float(tile_edge_corr), 4)
    dur_abs = round(abs(float(duration_diff_s)), 4)

    if orig_cuts == 0:
        check_cut_recall = True
        check_cut_prec = (extra_cuts == 0)
    elif orig_cuts < 3:
        check_cut_recall = (matched_cuts == orig_cuts)
        check_cut_prec = (extra_cuts == 0)
    else:
        check_cut_recall = (cut_pct >= fl["cut_match_pct"])
        check_cut_prec = (cut_prec >= fl["cut_precision_pct"])
    check_cut = bool(check_cut_recall and check_cut_prec)

    # Audio checks (any unmeasured or missing decode FAILS).
    if audio_status == "not_present_both":
        check_audio_present = True
        check_waveform = True
        check_lufs = True
        check_bursts = True
        check_speech = True
    elif audio_status == "not_measured":
        check_audio_present = False
        check_waveform = False
        check_lufs = False
        check_bursts = False
        check_speech = False
    elif audio_status in ("missing_rebuild_audio", "silent_rebuild_audio", "extra_rebuild_audio"):
        check_audio_present = False
        check_waveform = False
        check_lufs = False
        check_bursts = (missing_bursts == 0 and extra_bursts == 0)
        check_speech = False
    elif audio_status == "silent_both":
        check_audio_present = True
        check_waveform = True
        check_lufs = True
        check_bursts = True
        check_speech = True
    else:
        check_audio_present = True
        check_waveform = (waveform_corr is not None and float(waveform_corr) >= fl["waveform_corr"])
        # LUFS missing/not-a-number while both have sound MUST fail.
        # licensed_remake checks rebuild loudness against the -14 +/- 2 LUFS posting standard;
        # other modes keep the relative |rebuild - orig| <= lufs_diff_max_abs rule.
        if profile == "licensed_remake":
            check_lufs = (
                isinstance(rebuild_lufs, (int, float))
                and not isinstance(rebuild_lufs, bool)
                and abs(float(rebuild_lufs) - fl["licensed_target_lufs"]) <= fl["licensed_target_lufs_tol"]
            )
        else:
            check_lufs = (
                isinstance(lufs_diff, (int, float))
                and not isinstance(lufs_diff, bool)
                and abs(float(lufs_diff)) <= fl["lufs_diff_max_abs"]
            )
        check_bursts = (missing_bursts == 0 and extra_bursts == 0)
        if isinstance(speech_timing, dict) and speech_timing.get("status") == "ok":
            check_speech = (
                speech_timing.get("start_diff_s") is not None
                and speech_timing.get("end_diff_s") is not None
                and speech_timing.get("overlap") is not None
                and float(speech_timing["start_diff_s"]) <= fl["speech_timing_tol_s"]
                and float(speech_timing["end_diff_s"]) <= fl["speech_timing_tol_s"]
                and float(speech_timing["overlap"]) >= fl["speech_overlap_min"]
            )
        else:
            check_speech = False

    if profile == "same_source":
        checks = {
            "visual_similarity_pct": sim >= fl["visual_similarity_pct"],
            "cut_match_pct": check_cut,
            "cut_recall_pct": check_cut_recall,
            "cut_precision_pct": check_cut_prec,
            "edge_corr": ec >= fl["edge_corr"],
            "worst_moment_min_sim_pct": worst_sim >= fl["worst_moment_min_sim_pct"],
            "tile_ssim_mean": t_ssim >= fl["tile_ssim_mean"],
            "tile_ssim_p10": t_p10 >= fl["tile_ssim_p10"],
            "tile_edge_corr": t_edge >= fl["tile_edge_corr"],
            "motion_not_frozen": frozen_shots == 0,
            "motion_window": wrong_motion_shots == 0,
            "motion_measured": unmeasured_motion_shots == 0,
            "text_regions": (missing_text_shots == 0 and unmeasured_text_shots == 0),
            "audio_present": check_audio_present,
            "audio_waveform": check_waveform,
            "audio_loudness": check_lufs,
            "audio_bursts": check_bursts,
            "duration_match": dur_abs <= fl["duration_diff_max_s"],
        }
        info_only: dict[str, Any] = {}
        passed = all(checks.values())
        next_action = "PASS_SHIP" if passed else ("FIX_NEXT_ROUND" if round_num < max_rounds else "STOP_MAX_3_ROUNDS_ESCALATE_SKILL")
    else:
        # licensed_remake: picture identity & waveform are info-only (never judged, never PASS_SHIP).
        checks = {
            "cut_match_pct": check_cut,
            "cut_recall_pct": check_cut_recall,
            "cut_precision_pct": check_cut_prec,
            "motion_not_frozen": frozen_shots == 0,
            "motion_window": wrong_motion_shots == 0,
            "motion_measured": unmeasured_motion_shots == 0,
            "text_regions": (missing_text_shots == 0 and unmeasured_text_shots == 0),
            "audio_present": check_audio_present,
            "audio_loudness": check_lufs,
            "speech_timing": check_speech,
            "duration_match": dur_abs <= fl["duration_diff_max_s"],
        }
        info_only = {
            "visual_similarity_pct": sim,
            "worst_moment_min_sim_pct": worst_sim,
            "edge_corr": ec,
            "tile_ssim_mean": t_ssim,
            "tile_ssim_p10": t_p10,
            "tile_edge_corr": t_edge,
            "waveform_corr": waveform_corr,
        }
        passed = all(checks.values())
        next_action = "MACHINE_OK_NEEDS_EYE_REVIEW" if passed else ("FIX_NEXT_ROUND" if round_num < max_rounds else "STOP_MAX_3_ROUNDS_ESCALATE_SKILL")

    failed_checks = [k for k, ok in checks.items() if not ok]
    return {
        "gate_version": GATE_VERSION,
        "profile": profile,
        "round": int(round_num),
        "max_rounds": int(max_rounds),
        "target_similarity": round(float(target_similarity), 2),
        "visual_similarity_pct": sim,
        "visual_error_pct": err,
        "orig_cuts": int(orig_cuts),
        "rebuild_cuts": int(reb_cuts),
        "matched_cuts": int(matched_cuts),
        "extra_cuts": extra_cuts,
        "cut_match_pct": cut_pct,
        "cut_precision_pct": cut_prec,
        "edge_corr": ec,
        "worst_moment_min_sim_pct": worst_sim,
        "tile_ssim_mean": t_ssim,
        "tile_ssim_p10": t_p10,
        "tile_edge_corr": t_edge,
        "frozen_shots": int(frozen_shots),
        "wrong_motion_shots": int(wrong_motion_shots),
        "unmeasured_motion_shots": int(unmeasured_motion_shots),
        "missing_text_shots": int(missing_text_shots),
        "unmeasured_text_shots": int(unmeasured_text_shots),
        "audio_status": audio_status,
        "waveform_corr": waveform_corr,
        "speech_timing": speech_timing,
        "duration_diff_abs_s": dur_abs,
        "floors": fl,
        "checks": checks,
        "info_only": info_only,
        "failed_checks": failed_checks,
        "gate_passed": passed,
        "next_action": next_action,
    }
