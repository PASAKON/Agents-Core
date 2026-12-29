"""VIDEO-283133 V2 (PR 2, Review 2): per-layer motion over time, camera-compensated
entrance/exit windows, fast seeking + cached SIFT, text timing refinement, and mixed audio onsets.

Pure OpenCV + NumPy + ffmpeg (-threads 1). Zero scipy dependency, zero paid APIs, $0.
  - Review 2 #1: 10 fps small-gray pre-scan + SIFT on grid & change peaks (catches 0.3 s punches).
    Reports `sample_gap_s`; never reports `static` when `sample_gap_s > 0.15` (reports `not_measured`).
  - Review 2 #2: Whole-frame `detect_layer_window` compensates camera similarity motion
    (zoom/pan/rotate) before diffing, so slow zoom with no new layer reports `no_change`,
    while a layer entering during a zoom is caught. Uncompensatable motion -> `not_measured`.
  - Review 2 #3: Seeks directly to just before `start_s` (verifies `CAP_PROP_POS_FRAMES`),
    caches reference SIFT features once per call, and shares one `cv2.VideoCapture` in
    `analyze_clip_motion()`.
  - Review 2 #4: Uses `present_from_start` when a matched layer is present from frame 0
    without changing, and `no_change` for a whole frame with no entrance (`not_found` only
    when a searched source image never matches).
  - CLI fails honestly (`status: "not_measured"`, exit 2) when `cv2` is unavailable.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "video_motion_layers.v2"
MIN_SHOT_SAMPLES = 8
DEFAULT_SCAN_FPS = 10.0
MAX_STATIC_GAP_S = 0.15
ONSET_EFFECT_TOL_S = 0.10

_DETECTOR_CACHE: dict[str, Any] = {}


def _get_detector():
    """Return a cached `(detector, norm)` pair (SIFT preferred, ORB fallback)."""
    import cv2

    if "pair" not in _DETECTOR_CACHE:
        if hasattr(cv2, "SIFT_create"):
            _DETECTOR_CACHE["pair"] = (cv2.SIFT_create(nfeatures=600), cv2.NORM_L2)
        else:
            _DETECTOR_CACHE["pair"] = (cv2.ORB_create(nfeatures=900), cv2.NORM_HAMMING)
    return _DETECTOR_CACHE["pair"]


def _fit_max_side(gray, max_side: int):
    import cv2

    h, w = gray.shape[:2]
    m = max(h, w)
    if m <= max_side or m <= 0:
        return gray, 1.0
    sc = float(max_side) / float(m)
    nh = max(2, int(round(h * sc)))
    nw = max(2, int(round(w * sc)))
    return cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_AREA), sc


def _extract_features(gray, *, max_side: int = 480) -> dict[str, Any]:
    """Extract and cache SIFT/ORB keypoints + descriptors ONCE for a reference image."""
    import cv2

    g, sc = _fit_max_side(gray, max_side) if max_side else (gray, 1.0)
    det, norm = _get_detector()
    kp, des = det.detectAndCompute(g, None)
    return {"gray": g, "scale": sc, "kp": kp or (), "des": des, "norm": norm, "h": g.shape[0], "w": g.shape[1]}


def _estimate_similarity_cached(
    ref: dict[str, Any],
    frm_gray,
    *,
    frm_max_side: int = 480,
    ratio: float = 0.75,
    min_inliers: int = 8,
) -> tuple[Any, dict[str, Any]] | None:
    """Estimate similarity transform `ref` -> `frm_gray` using cached reference features."""
    import cv2
    import numpy as np

    kp1, des1 = ref["kp"], ref["des"]
    if des1 is None or len(kp1) < 4:
        return None
    fg, s_frm = _fit_max_side(frm_gray, frm_max_side) if frm_max_side else (frm_gray, 1.0)
    det, norm = _get_detector()
    kp2, des2 = det.detectAndCompute(fg, None)
    if des2 is None or len(kp2) < 4:
        return None
    matcher = cv2.BFMatcher(norm)
    raw = matcher.knnMatch(des1, des2, k=2)
    good = [pair[0] for pair in raw if len(pair) == 2 and pair[0].distance < ratio * pair[1].distance]
    if len(good) < 4:
        return None
    pts1 = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    M, inliers_mask = cv2.estimateAffinePartial2D(
        pts1, pts2, method=cv2.RANSAC, ransacReprojThreshold=4.0, maxIters=1500, confidence=0.99,
    )
    if M is None or inliers_mask is None:
        return None
    inliers = int(inliers_mask.ravel().sum())
    if inliers < min_inliers:
        return None

    a, b, tx = float(M[0, 0]), float(M[0, 1]), float(M[0, 2])
    c, d, ty = float(M[1, 0]), float(M[1, 1]), float(M[1, 2])
    raw_scale = math.sqrt(max(1e-12, a * a + c * c))
    if raw_scale < 0.05 or raw_scale > 20.0:
        return None
    # Adjust scale when ref and frame were downsized by different factors.
    s_ref = float(ref["scale"])
    scale = raw_scale * (s_ref / max(1e-6, float(s_frm)))
    rot_deg = math.degrees(math.atan2(c, a))
    rh, rw = float(ref["h"]), float(ref["w"])
    fh, fw = fg.shape[:2]
    cx = (a * (rw * 0.5) + b * (rh * 0.5) + tx) / max(1.0, float(fw))
    cy = (c * (rw * 0.5) + d * (rh * 0.5) + ty) / max(1.0, float(fh))
    info = {
        "scale": round(scale, 5),
        "scale_pct": round(scale * 100.0, 2),
        "x": round(cx, 4),
        "y": round(cy, 4),
        "rotation_deg": round(rot_deg, 3),
        "inliers": inliers,
    }
    return M, info


def _estimate_similarity(ref_gray, frm_gray, *, ratio: float = 0.75, min_inliers: int = 8) -> dict[str, Any] | None:
    """Convenience wrapper matching `ref_gray` -> `frm_gray`."""
    ref = _extract_features(ref_gray)
    res = _estimate_similarity_cached(ref, frm_gray, ratio=ratio, min_inliers=min_inliers)
    return res[1] if res is not None else None


def _seek_to_frame(cap, target_idx: int) -> int:
    """Seek just before `target_idx`, verify `CAP_PROP_POS_FRAMES`, and retry earlier if overshot."""
    import cv2

    if target_idx <= 2:
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        return 0
    for back in (2, 45, target_idx):
        seek_to = max(0, target_idx - back)
        cap.set(cv2.CAP_PROP_POS_FRAMES, seek_to)
        cur = int(round(cap.get(cv2.CAP_PROP_POS_FRAMES) or 0))
        if cur <= target_idx:
            return cur
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    return 0


def _sample_shot_frames(
    clip: Path,
    start_s: float,
    end_s: float,
    *,
    sample_fps: float = DEFAULT_SCAN_FPS,
    min_samples: int = 1,
    cap=None,
    max_side: int | None = None,
) -> list[tuple[float, Any]]:
    """Return `[(t_s, bgr_frame), ...]` covering `[start_s, end_s]` with fast start-seeking."""
    import cv2

    cv2.setNumThreads(1)
    owns_cap = cap is None
    if owns_cap:
        cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        if owns_cap:
            cap.release()
        return []
    out: list[tuple[float, Any]] = []
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_idx = max(0, n_frames - 1) if n_frames > 0 else None
        s0 = max(0.0, float(start_s))
        s1 = max(s0, float(end_s))
        if s1 <= s0:
            ts_list = [s0]
        else:
            span = s1 - s0
            n_by_fps = int(math.ceil(span * max(0.2, float(sample_fps)))) + 1
            n_target = max(int(min_samples), n_by_fps)
            eff_end = max(s0 + 0.01, s1 - 0.02)
            if n_target <= 1:
                ts_list = [round(s0, 3)]
            else:
                ts_list = [
                    round(s0 + (eff_end - s0) * (i / (n_target - 1)), 3)
                    for i in range(n_target)
                ]
        target_map: dict[int, float] = {}
        for ts in ts_list:
            fidx = max(0, int(round(ts * fps)))
            if max_idx is not None:
                fidx = min(fidx, max_idx)
            if fidx not in target_map:
                target_map[fidx] = round(fidx / fps, 3)
        if not target_map:
            return []
        min_needed = min(target_map)
        max_needed = max(target_map)
        cur = _seek_to_frame(cap, min_needed)
        while cur <= max_needed:
            if not cap.grab():
                break
            if cur in target_map:
                ok, bgr = cap.retrieve()
                if ok and bgr is not None:
                    if max_side is not None:
                        h, w = bgr.shape[:2]
                        m = max(h, w)
                        if m > max_side:
                            sc = float(max_side) / float(m)
                            bgr = cv2.resize(bgr, (max(2, int(round(w * sc))), max(2, int(round(h * sc)))), interpolation=cv2.INTER_AREA)
                    out.append((target_map[cur], bgr))
            cur += 1
    finally:
        if owns_cap:
            cap.release()
    return out


def _max_time_gap(ts_list: list[float]) -> float:
    if len(ts_list) < 2:
        return float("inf")
    return round(max(b - a for a, b in zip(ts_list, ts_list[1:])), 3)


def _select_motion_indices(thumbs: list[Any], *, min_samples: int = MIN_SHOT_SAMPLES) -> list[int]:
    """Select evenly-spaced baseline indices PLUS every frame-diff change peak & its neighbors."""
    import numpy as np

    n = len(thumbs)
    if n <= max(min_samples, 12):
        return list(range(n))

    keep: set[int] = set()
    # Even baseline grid covering start..end.
    n_grid = max(min_samples, min(n, 10))
    for i in range(n_grid):
        keep.add(int(round((n - 1) * (i / max(1, n_grid - 1)))))

    # Cheap frame-to-frame diff pass on tiny 160px grayscale thumbnails.
    diffs = np.array(
        [0.0] + [float(np.mean(np.abs(thumbs[i].astype(np.float32) - thumbs[i - 1].astype(np.float32)))) for i in range(1, n)],
        dtype=np.float32,
    )
    med = float(np.median(diffs[1:])) if n > 1 else 0.0
    mad = float(np.median(np.abs(diffs[1:] - med))) if n > 1 else 0.0
    thresh = max(1.0, med + 2.0 * 1.4826 * mad)

    # Mark every local peak above threshold AND any sharp burst neighborhood so a 0.3 s punch is hit!
    for i in range(1, n):
        if diffs[i] >= thresh:
            for j in (i - 1, i, i + 1):
                if 0 <= j < n:
                    keep.add(j)

    # Also ensure we sample the single largest cumulative excursion from frame 0.
    start_diffs = [float(np.mean(np.abs(thumbs[i].astype(np.float32) - thumbs[0].astype(np.float32)))) for i in range(n)]
    peak_cum = int(np.argmax(start_diffs))
    if start_diffs[peak_cum] >= 1.0:
        for j in (peak_cum - 1, peak_cum, peak_cum + 1):
            if 0 <= j < n:
                keep.add(j)

    # Also sample local peaks in cumulative diff from frame 0 (catches slow-to-fast pulses cleanly).
    for i in range(1, n - 1):
        if start_diffs[i] >= 1.5 and start_diffs[i] >= start_diffs[i - 1] and start_diffs[i] >= start_diffs[i + 1]:
            keep.add(i)

    return sorted(keep)


def measure_layer_motion(
    clip: Path,
    start_s: float,
    end_s: float,
    *,
    source_img_bgr=None,
    sample_fps: float = DEFAULT_SCAN_FPS,
    min_samples: int = MIN_SHOT_SAMPLES,
    scale_thresh_pct: float = 1.0,
    pan_thresh_norm: float = 0.01,
    rot_thresh_deg: float = 0.5,
    cap=None,
) -> dict[str, Any]:
    """Track layer/shot `scale`, `x`, `y`, `rotation_deg` over `[start_s, end_s]`.

    Review 2 #1 & #3:
      - Fast start-seek decode at `sample_fps` (default 10 fps = 0.1 s gap).
      - Cheap 160px grayscale pre-scan selects baseline grid + every change peak (catches 0.3 s punches).
      - Reference SIFT features are extracted ONCE per call.
      - Never reports `static` when `sample_gap_s > 0.15` (returns `not_measured`).
      - Fewer than 2 matched samples returns `not_measured`, `is_static: None`.
    """
    import cv2

    cv2.setNumThreads(1)
    eff_fps = float(sample_fps)
    frames = _sample_shot_frames(
        clip, start_s, end_s,
        sample_fps=eff_fps, min_samples=min_samples, cap=cap, max_side=480,
    )
    if not frames:
        return {"move_type": "not_measured", "is_static": None, "window": None, "sample_gap_s": None, "samples": []}

    scan_ts = [t_s for t_s, _ in frames]
    sample_gap_s = _max_time_gap(scan_ts)

    # Small grayscale thumbs for cheap change-peak selection.
    thumbs = []
    grays = []
    for _, bgr in frames:
        g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
        grays.append(g)
        tg, _ = _fit_max_side(g, 160)
        thumbs.append(tg)

    sel_idx = _select_motion_indices(thumbs, min_samples=min_samples)

    if source_img_bgr is not None:
        ref_gray = cv2.cvtColor(source_img_bgr, cv2.COLOR_BGR2GRAY) if source_img_bgr.ndim == 3 else source_img_bgr
        # For P5 (single matched frame when source image is supplied), check all scanned frames if <= 20, else selected.
        if len(frames) <= 20:
            sel_idx = list(range(len(frames)))
    else:
        ref_gray = grays[0]

    ref_feats = _extract_features(ref_gray, max_side=480)
    samples: list[dict[str, Any]] = []
    for idx in sel_idx:
        t_s = frames[idx][0]
        res = _estimate_similarity_cached(ref_feats, grays[idx], frm_max_side=480)
        if res is not None:
            samples.append({"t_s": t_s, **res[1]})

    if len(samples) < 2:
        return {
            "move_type": "not_measured",
            "is_static": None,
            "window": None,
            "sample_gap_s": None if not math.isfinite(sample_gap_s) else sample_gap_s,
            "samples": samples,
        }

    first, last = samples[0], samples[-1]
    scales = [s["scale_pct"] for s in samples]
    scale_min, scale_max = min(scales), max(scales)
    scale_excursion_pct = round(scale_max - scale_min, 2)
    scale_delta_pct = round(last["scale_pct"] - first["scale_pct"], 2)
    peak_up = scale_max - first["scale_pct"]
    peak_down = first["scale_pct"] - scale_min

    dx_end = round(last["x"] - first["x"], 4)
    dy_end = round(last["y"] - first["y"], 4)
    max_pan = max(math.hypot(s["x"] - first["x"], s["y"] - first["y"]) for s in samples)
    drot_end = round(last["rotation_deg"] - first["rotation_deg"], 3)
    max_rot = max(abs(s["rotation_deg"] - first["rotation_deg"]) for s in samples)

    kinds: list[str] = []
    if scale_excursion_pct >= scale_thresh_pct:
        return_up = scale_max - last["scale_pct"]
        return_down = last["scale_pct"] - scale_min
        net_small = abs(scale_delta_pct) <= max(scale_thresh_pct * 0.5, scale_excursion_pct * 0.25)
        if peak_up >= scale_thresh_pct and return_up >= scale_thresh_pct and net_small:
            kinds.append("zoom_pulse")
        elif peak_down >= scale_thresh_pct and return_down >= scale_thresh_pct and net_small:
            kinds.append("zoom_pulse")
        elif scale_delta_pct >= 0:
            kinds.append("zoom_in")
        else:
            kinds.append("zoom_out")
    if max_pan >= pan_thresh_norm:
        kinds.append("pan")
    if max_rot >= rot_thresh_deg:
        kinds.append("rotate")

    if not kinds:
        # Review 2 #1: NEVER claim `static` if the scan gap exceeds 0.15 s!
        if (not math.isfinite(sample_gap_s)) or sample_gap_s > MAX_STATIC_GAP_S:
            return {
                "move_type": "not_measured",
                "reason": "sample_gap_too_wide",
                "is_static": None,
                "window": None,
                "sample_gap_s": None if not math.isfinite(sample_gap_s) else sample_gap_s,
                "scale_start_pct": first["scale_pct"],
                "scale_end_pct": last["scale_pct"],
                "scale_min_pct": round(scale_min, 2),
                "scale_max_pct": round(scale_max, 2),
                "scale_excursion_pct": scale_excursion_pct,
                "samples": samples,
            }
        move_type = "static"
        window = None
    else:
        move_type = kinds[0] if len(kinds) == 1 else "compound"
        changed = [
            s["t_s"]
            for a, s in zip(samples, samples[1:])
            if abs(s["scale_pct"] - a["scale_pct"]) >= 0.15
            or math.hypot(s["x"] - a["x"], s["y"] - a["y"]) >= 0.002
            or abs(s["rotation_deg"] - a["rotation_deg"]) >= 0.15
        ]
        if changed:
            first_moving = changed[0]
            prev_t = max([s["t_s"] for s in samples if s["t_s"] < first_moving], default=samples[0]["t_s"])
            active_ts = [prev_t, changed[-1]]
        else:
            active_ts = [samples[0]["t_s"], samples[-1]["t_s"]]
        window = {"start_s": round(active_ts[0], 3), "end_s": round(active_ts[1], 3)}

    return {
        "move_type": move_type,
        "kinds": kinds,
        "is_static": move_type == "static",
        "window": window,
        "sample_gap_s": None if not math.isfinite(sample_gap_s) else sample_gap_s,
        "sift_samples": len(samples),
        "scale_start_pct": first["scale_pct"],
        "scale_end_pct": last["scale_pct"],
        "scale_min_pct": round(scale_min, 2),
        "scale_max_pct": round(scale_max, 2),
        "scale_delta_pct": scale_delta_pct,
        "scale_excursion_pct": scale_excursion_pct,
        "dx_norm": dx_end,
        "dy_norm": dy_end,
        "max_pan_norm": round(max_pan, 4),
        "drot_deg": drot_end,
        "max_rot_deg": round(max_rot, 3),
        "samples": samples,
    }


def detect_layer_window(
    clip: Path,
    start_s: float,
    end_s: float,
    *,
    region_norm: tuple[float, float, float, float] | None = None,
    source_img_bgr=None,
    sample_fps: float = DEFAULT_SCAN_FPS,
    diff_thresh: float = 18.0,
    min_inliers: int = 8,
    layer_matched: bool = False,
    cap=None,
) -> dict[str, Any]:
    """Detect a layer's entrance and exit times inside `[start_s, end_s]`.

    Review 2 #2 & #4:
      - Whole-frame mode (no `region_norm`, no `source_img_bgr`) compensates camera
        similarity motion (zoom/pan/rotate) before diffing, so a slow zoom with no
        new layer returns `status: "no_change"`, while a layer entering during a zoom
        is caught. Uncompensatable textured motion returns `status: "not_measured"`.
      - When a matched layer is present from frame 0 and never changes, returns
        `status: "present_from_start"` (never misleading `not_found`).
      - Returns `status: "not_found"` ONLY when a searched `source_img_bgr` never matches.
    """
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    frames = _sample_shot_frames(
        clip, start_s, end_s,
        sample_fps=sample_fps, min_samples=max(8, int((end_s - start_s) * 4)), cap=cap,
    )
    if not frames:
        return {"status": "not_measured", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "none", "peak_diff": 0.0}

    if source_img_bgr is not None:
        ref_gray = cv2.cvtColor(source_img_bgr, cv2.COLOR_BGR2GRAY) if source_img_bgr.ndim == 3 else source_img_bgr
        ref_feats = _extract_features(ref_gray, max_side=480)
        active_idx = []
        for idx, (_, bgr) in enumerate(frames):
            fg = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            if _estimate_similarity_cached(ref_feats, fg, frm_max_side=480, min_inliers=min_inliers) is not None:
                active_idx.append(idx)
        if not active_idx:
            return {"status": "not_found", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "sift_presence", "peak_diff": 0.0}
        present_start = active_idx[0] == 0
        stays_to_cut = active_idx[-1] >= len(frames) - 1
        enter_s = frames[active_idx[0]][0]
        exit_s = end_s if stays_to_cut else frames[active_idx[-1]][0]
        status = "present_from_start" if (present_start and stays_to_cut) else "measured"
        return {
            "status": status,
            "enter_s": round(start_s if present_start else enter_s, 3),
            "exit_s": round(exit_s, 3),
            "exit": "at cut" if stays_to_cut else "before cut",
            "duration_s": round(max(0.0, exit_s - (start_s if present_start else enter_s)), 3),
            "method": "sift_presence",
            "peak_diff": 0.0,
        }

    if region_norm is not None:
        crops: list[tuple[float, np.ndarray]] = []
        for t_s, bgr in frames:
            h, w = bgr.shape[:2]
            x0, y0, x1, y1 = region_norm
            px0, py0 = max(0, int(x0 * w)), max(0, int(y0 * h))
            px1, py1 = min(w, int(math.ceil(x1 * w))), min(h, int(math.ceil(y1 * h)))
            crop = bgr[py0:py1, px0:px1]
            if crop.size > 0:
                crops.append((t_s, crop.astype(np.float32)))
        if len(crops) < 3:
            return {"status": "not_measured", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "region_diff", "peak_diff": 0.0}
        baseline = crops[0][1]
        diffs = [(t_s, float(np.mean(np.abs(c - baseline)))) for t_s, c in crops]
        active_idx = [i for i, (_, d) in enumerate(diffs) if i > 0 and d >= diff_thresh]
        peak_diff = max(d for _, d in diffs)
        if peak_diff < diff_thresh or not active_idx:
            return {
                "status": "present_from_start" if layer_matched else "no_change",
                "enter_s": round(start_s, 3) if layer_matched else None,
                "exit_s": round(end_s, 3) if layer_matched else None,
                "exit": "at cut" if layer_matched else None,
                "duration_s": round(max(0.0, end_s - start_s), 3) if layer_matched else 0.0,
                "method": "start_ref_diff",
                "peak_diff": round(peak_diff, 2),
            }
        runs: list[list[int]] = [[active_idx[0]]]
        for i in active_idx[1:]:
            if i - runs[-1][-1] <= 2:
                runs[-1].append(i)
            else:
                runs.append([i])
        best_run = max(runs, key=len)
        enter_s = diffs[best_run[0]][0]
        stays_to_cut = best_run[-1] >= len(diffs) - 2
        exit_s = end_s if stays_to_cut else diffs[best_run[-1]][0]
        return {
            "status": "measured",
            "enter_s": round(enter_s, 3),
            "exit_s": round(exit_s, 3),
            "exit": "at cut" if stays_to_cut else "before cut",
            "duration_s": round(max(0.0, exit_s - enter_s), 3),
            "method": "start_ref_diff",
            "peak_diff": round(peak_diff, 2),
        }

    # Whole-frame mode: compensate camera similarity motion before diffing!
    small_grays: list[tuple[float, np.ndarray]] = []
    for t_s, bgr in frames:
        g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
        gs, _ = _fit_max_side(g, 320)
        small_grays.append((t_s, gs))
    if len(small_grays) < 3:
        return {"status": "not_measured", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "compensated_diff", "peak_diff": 0.0}

    base_g = small_grays[0][1]
    base_feats = _extract_features(base_g, max_side=320)
    textured = base_feats["des"] is not None and len(base_feats["kp"]) >= 8

    metrics: list[tuple[float, float, float]] = [(small_grays[0][0], 0.0, 0.0)]
    uncompensated = 0
    fh, fw = base_g.shape[:2]
    full_mask_src = np.full((fh, fw), 255, dtype=np.uint8)
    erode_k = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    base_blur = cv2.GaussianBlur(base_g, (3, 3), 0)
    pix_thresh = 28.0 if textured else 20.0

    for t_s, fg in small_grays[1:]:
        if textured:
            est = _estimate_similarity_cached(base_feats, fg, frm_max_side=320, min_inliers=min_inliers)
            if est is None:
                uncompensated += 1
                continue
            M, _ = est
            warped_base = cv2.warpAffine(base_blur, M, (fw, fh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            valid = cv2.warpAffine(full_mask_src, M, (fw, fh), flags=cv2.INTER_NEAREST, borderValue=0)
            valid = cv2.erode(valid, erode_k) > 0
            if int(valid.sum()) < max(64, int(0.15 * fw * fh)):
                uncompensated += 1
                continue
            fg_blur = cv2.GaussianBlur(fg, (3, 3), 0)
            ad = np.abs(fg_blur.astype(np.float32) - warped_base.astype(np.float32))[valid]
            mean_d = float(np.mean(ad))
            frac_c = float(np.mean(ad >= pix_thresh))
        else:
            ad = np.abs(fg.astype(np.float32) - base_g.astype(np.float32))
            mean_d = float(np.mean(ad))
            frac_c = float(np.mean(ad >= pix_thresh))
        metrics.append((t_s, mean_d, frac_c))

    if textured and uncompensated > (len(small_grays) - 1) * 0.5:
        return {
            "status": "not_measured",
            "reason": "camera_motion_uncompensated",
            "enter_s": None,
            "exit_s": None,
            "exit": None,
            "duration_s": 0.0,
            "method": "compensated_diff",
            "peak_diff": 0.0,
        }

    peak_diff = max(m[1] for m in metrics)
    peak_frac = max(m[2] for m in metrics)
    active_idx = [
        i for i, (_, mean_d, frac_c) in enumerate(metrics)
        if i > 0 and (mean_d >= diff_thresh or frac_c >= 0.03)
    ]
    method = "compensated_diff" if textured else "start_ref_diff"
    if not active_idx:
        return {
            "status": "present_from_start" if layer_matched else "no_change",
            "enter_s": round(start_s, 3) if layer_matched else None,
            "exit_s": round(end_s, 3) if layer_matched else None,
            "exit": "at cut" if layer_matched else None,
            "duration_s": round(max(0.0, end_s - start_s), 3) if layer_matched else 0.0,
            "method": method,
            "peak_diff": round(peak_diff, 2),
            "peak_frac_changed": round(peak_frac, 4),
        }

    runs = [[active_idx[0]]]
    for i in active_idx[1:]:
        if i - runs[-1][-1] <= 2:
            runs[-1].append(i)
        else:
            runs.append([i])
    best_run = max(runs, key=len)
    enter_s = metrics[best_run[0]][0]
    stays_to_cut = best_run[-1] >= len(metrics) - 2
    exit_s = end_s if stays_to_cut else metrics[best_run[-1]][0]
    return {
        "status": "measured",
        "enter_s": round(enter_s, 3),
        "exit_s": round(exit_s, 3),
        "exit": "at cut" if stays_to_cut else "before cut",
        "duration_s": round(max(0.0, exit_s - enter_s), 3),
        "method": method,
        "peak_diff": round(peak_diff, 2),
        "peak_frac_changed": round(peak_frac, 4),
    }


def _refine_box_time(
    clip_path: Path,
    box_norm: list[float],
    t_center: float,
    *,
    is_enter: bool,
    window_s: float = 0.8,
    step_s: float = 0.05,
    diff_thresh: float = 12.0,
    cap=None,
) -> float | None:
    """Refine a text box's entrance or exit time to ~0.05 s using frame region diffs."""
    import numpy as np

    s0 = max(0.0, t_center - window_s) if is_enter else max(0.0, t_center - 0.1)
    s1 = (t_center + 0.15) if is_enter else (t_center + window_s)
    fps_sample = max(5.0, 1.0 / max(0.02, step_s))
    frames = _sample_shot_frames(clip_path, s0, s1, sample_fps=fps_sample, min_samples=6, cap=cap)
    if len(frames) < 3:
        return None
    x0, y0, x1, y1 = box_norm
    crops = []
    for t_s, bgr in frames:
        h, w = bgr.shape[:2]
        px0, py0 = max(0, int(x0 * w)), max(0, int(y0 * h))
        px1, py1 = min(w, int(math.ceil(x1 * w))), min(h, int(math.ceil(y1 * h)))
        crop = bgr[py0:py1, px0:px1]
        if crop.size > 0:
            crops.append((t_s, crop.astype(np.float32)))
    if len(crops) < 3:
        return None
    ref = crops[0][1] if is_enter else crops[-1][1]
    diffs = [(t_s, float(np.mean(np.abs(c - ref)))) for t_s, c in crops]
    if max(d for _, d in diffs) < diff_thresh:
        return None
    if is_enter:
        for t_s, d in diffs[1:]:
            if d >= diff_thresh:
                return round(t_s, 3)
    else:
        for t_s, d in reversed(diffs[:-1]):
            if d >= diff_thresh:
                return round(t_s, 3)
    return None


def text_entrance_exit(
    text_items: list[dict[str, Any]],
    cuts: list[float],
    duration_s: float,
    *,
    clip_path: Path | None = None,
    cap=None,
) -> list[dict[str, Any]]:
    """Assign `shot_id`, `enter_s`, `exit_s`, `hold_s`, and `precision_s` to text items."""
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    out: list[dict[str, Any]] = []
    for item in text_items or []:
        t0 = float(item.get("first_s", item.get("start_s", 0.0)))
        t1 = float(item.get("last_s", item.get("end_s", t0)))
        precision_s = 1.0
        box = item.get("box")
        if clip_path is not None and Path(clip_path).is_file() and isinstance(box, list) and len(box) == 4:
            ref_in = _refine_box_time(clip_path, box, t0, is_enter=True, cap=cap)
            ref_out = _refine_box_time(clip_path, box, t1, is_enter=False, cap=cap)
            if ref_in is not None:
                t0 = ref_in
                precision_s = 0.05
            if ref_out is not None and ref_out >= t0:
                t1 = ref_out
                precision_s = 0.05
        mid = 0.5 * (t0 + t1)
        sid = 1
        for i, (b0, b1) in enumerate(zip(bounds, bounds[1:]), start=1):
            if b0 <= mid <= b1 or i == len(bounds) - 1:
                sid = i
                break
        out.append({
            **item,
            "shot_id": f"S{sid:02d}",
            "enter_s": round(t0, 3),
            "exit_s": round(t1, 3),
            "hold_s": round(max(0.0, t1 - t0), 3),
            "precision_s": precision_s,
        })
    return out


def detect_audio_onsets(
    clip_path: Path,
    *,
    cuts: list[float] | None = None,
    entrances: list[float] | None = None,
    effect_tol_s: float = ONSET_EFFECT_TOL_S,
    sample_rate: int = 16000,
    hop_s: float = 0.01,
    z_thresh: float = 4.0,
    min_gap_s: float = 0.12,
    min_rms_floor: float = 0.01,
) -> dict[str, Any]:
    """Detect audio onset timestamps (mixed with voice!) via pure-NumPy log-energy flux."""
    import numpy as np

    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
        "-i", str(clip_path), "-vn", "-ac", "1", "-ar", str(sample_rate),
        "-f", "f32le", "pipe:1",
    ]
    note = "mixed with voice; likely_effect=true marks onsets within 0.1 s of a cut or entrance"
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    except Exception as exc:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "note": note, "reason": type(exc).__name__, "onsets_s": [], "events": [], "count": 0}
    if r.returncode != 0 or not r.stdout:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "note": note, "reason": "no_audio_stream", "onsets_s": [], "events": [], "count": 0}

    n = (len(r.stdout) // 4) * 4
    sig = np.frombuffer(r.stdout[:n], dtype=np.float32)
    hop = max(16, int(round(sample_rate * hop_s)))
    n_hops = sig.size // hop
    if n_hops < 4:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "note": note, "reason": "audio_too_short", "onsets_s": [], "events": [], "count": 0}

    frames = sig[:n_hops * hop].reshape(n_hops, hop)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    if float(np.max(rms)) < 1e-6:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "note": note, "reason": "silent_audio", "onsets_s": [], "events": [], "count": 0}

    log_e = np.log(rms + 1e-6)
    flux = np.maximum(0.0, np.diff(log_e, prepend=log_e[0]))
    med = float(np.median(flux))
    mad = float(np.median(np.abs(flux - med)))
    sigma = max(0.05, 1.4826 * mad)
    thresh = med + z_thresh * sigma

    cut_ts = [float(c) for c in (cuts or [])]
    ent_ts = [float(e) for e in (entrances or [])]
    onsets: list[float] = []
    events: list[dict[str, Any]] = []
    last_t = -min_gap_s
    for idx in range(1, n_hops):
        if rms[idx] < min_rms_floor:
            continue
        if flux[idx] > thresh and flux[idx] >= flux[idx - 1]:
            if idx + 1 >= n_hops or flux[idx] >= flux[idx + 1]:
                t_s = round(idx * hop / float(sample_rate), 3)
                if (t_s - last_t) >= min_gap_s:
                    near_cut = any(abs(t_s - c) <= effect_tol_s for c in cut_ts)
                    near_ent = any(abs(t_s - e) <= effect_tol_s for e in ent_ts)
                    near = "cut" if near_cut else ("entrance" if near_ent else None)
                    onsets.append(t_s)
                    events.append({"t_s": t_s, "likely_effect": bool(near), "near": near})
                    last_t = t_s

    return {
        "status": "measured",
        "method": "numpy_energy_flux_v1",
        "note": note,
        "onsets_s": onsets,
        "events": events,
        "count": len(onsets),
    }


def detect_sfx_onsets(clip_path: Path, **kwargs: Any) -> dict[str, Any]:
    """Back-compat alias for `detect_audio_onsets` (mixed with voice)."""
    return detect_audio_onsets(clip_path, **kwargs)


def analyze_clip_motion(
    clip: Path,
    cuts: list[float],
    duration_s: float,
    *,
    source_matches: dict[str, Any] | None = None,
    text_items: list[dict[str, Any]] | None = None,
    sample_fps: float = DEFAULT_SCAN_FPS,
) -> dict[str, Any]:
    """Full V2 PR 2 analysis: tracks EVERY matched layer per shot using ONE shared VideoCapture."""
    import cv2

    cv2.setNumThreads(1)
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    matched_by_shot: dict[str, dict[str, Any]] = {
        str(sh["shot_id"]): sh
        for sh in ((source_matches or {}).get("shots") or [])
        if sh.get("shot_id")
    }

    cap = cv2.VideoCapture(str(clip))
    try:
        text_events = text_entrance_exit(text_items or [], cuts, duration_s, clip_path=clip, cap=cap)
        entrances: list[float] = [float(te["enter_s"]) for te in text_events if te.get("enter_s") is not None]

        shots_out: list[dict[str, Any]] = []
        for idx, (b0, b1) in enumerate(zip(bounds, bounds[1:]), start=1):
            sid = f"S{idx:02d}"
            sm_shot = matched_by_shot.get(sid) or {}
            matched_layers = [
                ly for ly in (sm_shot.get("layers") or [])
                if ly.get("status") == "matched" and ly.get("layer") in ("image", "video")
            ]
            layers_out: list[dict[str, Any]] = []
            if matched_layers:
                for ly in matched_layers:
                    src_path = Path(ly["file"]) if ly.get("file") else None
                    src_bgr = (
                        cv2.imread(str(src_path))
                        if (ly.get("layer") == "image" and src_path is not None and src_path.is_file())
                        else None
                    )
                    reg = tuple(ly["bbox_norm"]) if (isinstance(ly.get("bbox_norm"), list) and len(ly["bbox_norm"]) == 4) else None
                    motion = measure_layer_motion(clip, b0, b1, source_img_bgr=src_bgr, sample_fps=sample_fps, cap=cap)
                    vis = detect_layer_window(
                        clip, b0, b1,
                        region_norm=reg, source_img_bgr=src_bgr,
                        sample_fps=sample_fps, layer_matched=True, cap=cap,
                    )
                    if vis.get("status") == "measured" and vis.get("enter_s") is not None:
                        entrances.append(float(vis["enter_s"]))
                    layers_out.append({
                        "layer": ly.get("layer"),
                        "source_file": ly.get("file"),
                        "rel_path": ly.get("rel_path"),
                        "sha256": ly.get("sha256"),
                        "bbox_norm": ly.get("bbox_norm"),
                        "motion": motion,
                        "visibility": vis,
                    })
            else:
                motion = measure_layer_motion(clip, b0, b1, source_img_bgr=None, sample_fps=sample_fps, cap=cap)
                vis = detect_layer_window(clip, b0, b1, sample_fps=sample_fps, cap=cap)
                if vis.get("status") == "measured" and vis.get("enter_s") is not None:
                    entrances.append(float(vis["enter_s"]))
                layers_out.append({
                    "layer": "frame",
                    "source_file": None,
                    "motion": motion,
                    "visibility": vis,
                })

            primary = layers_out[0]["motion"]
            shots_out.append({
                "shot_id": sid,
                "start_s": round(float(b0), 3),
                "end_s": round(float(b1), 3),
                "move_type": primary["move_type"],
                "is_static": primary["is_static"],
                "sample_gap_s": primary.get("sample_gap_s"),
                "layers": layers_out,
            })
    finally:
        cap.release()

    return {
        "schema": SCHEMA_VERSION,
        "clip": str(clip),
        "duration_s": round(float(duration_s), 3),
        "shots": shots_out,
        "text_events": text_events,
        "audio_onsets": detect_audio_onsets(clip, cuts=cuts, entrances=entrances),
    }


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("clip", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cuts-json", type=Path, default=None)
    ap.add_argument("--source-matches", type=Path, default=None)
    ap.add_argument("--onscreen-text", type=Path, default=None)
    ap.add_argument("--sample-fps", type=float, default=DEFAULT_SCAN_FPS)
    args = ap.parse_args(argv)

    cuts: list[float] = []
    dur_s = 0.0
    if args.cuts_json and args.cuts_json.is_file():
        cj = json.loads(args.cuts_json.read_text(encoding="utf-8"))
        cuts = [float(x) for x in (cj.get("cuts") or [])]
        dur_s = float(cj.get("duration_s") or 0.0)
    if dur_s <= 0.0:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(args.clip)],
            capture_output=True, text=True, check=True,
        )
        dur_s = float(r.stdout.strip() or 0.0)
    sm = json.loads(args.source_matches.read_text(encoding="utf-8")) if (args.source_matches and args.source_matches.is_file()) else None
    ot = json.loads(args.onscreen_text.read_text(encoding="utf-8")) if (args.onscreen_text and args.onscreen_text.is_file()) else None
    text_items = (ot.get("items") if isinstance(ot, dict) else ot) if ot else []
    try:
        import cv2  # noqa: F401
    except ImportError:
        payload = {"schema": SCHEMA_VERSION, "clip": str(args.clip), "status": "not_measured", "reason": "cv2_not_installed"}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"ERROR: video_motion not measured (cv2 not installed): {args.clip}", file=sys.stderr)
        return 2
    res = analyze_clip_motion(args.clip, cuts, dur_s, source_matches=sm, text_items=text_items, sample_fps=args.sample_fps)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
