"""VIDEO-283133 V2 (PR 2, Review 1): per-layer motion over time, entrance/exit windows,
text timing refinement, and mixed audio onsets.

Pure OpenCV + NumPy + ffmpeg (-threads 1). Zero scipy dependency, zero paid APIs, $0.
  - Slow zoom AND zoom-out-and-back pulses NEVER read as `static` (uses full-shot
    excursion across >=8 samples/shot, never just first-vs-last).
  - Fewer than 2 matched samples => `move_type: "not_measured"`, `is_static: None`.
  - Layer entrance/exit compares against the pre-change start frame (so a layer that
    enters and stays to the cut reports the real `enter_s` and `exit: "at cut"`).
  - `analyze_clip_motion()` tracks EVERY matched layer per shot (not just one).
  - `text_entrance_exit()` refines times to `precision_s: 0.05` on frames when a clip
    is provided, or explicitly reports `precision_s: 1.0` otherwise.
  - `audio_onsets` clearly notes "mixed with voice" and flags onsets within 0.1 s of
    a cut or entrance as `likely_effect: True`.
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
ONSET_EFFECT_TOL_S = 0.10


def _create_detector():
    import cv2

    if hasattr(cv2, "SIFT_create"):
        return cv2.SIFT_create(nfeatures=800), cv2.NORM_L2
    return cv2.ORB_create(nfeatures=1000), cv2.NORM_HAMMING


def _estimate_similarity(ref_gray, frm_gray, *, ratio: float = 0.75, min_inliers: int = 8) -> dict[str, Any] | None:
    """Estimate isotropic scale, center (x, y), and rotation from `ref_gray` -> `frm_gray`."""
    import cv2
    import numpy as np

    det, norm = _create_detector()
    kp1, des1 = det.detectAndCompute(ref_gray, None)
    kp2, des2 = det.detectAndCompute(frm_gray, None)
    if des1 is None or des2 is None or len(kp1) < 4 or len(kp2) < 4:
        return None
    matcher = cv2.BFMatcher(norm)
    raw = matcher.knnMatch(des1, des2, k=2)
    good = [pair[0] for pair in raw if len(pair) == 2 and pair[0].distance < ratio * pair[1].distance]
    if len(good) < 4:
        return None
    pts1 = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    M, inliers_mask = cv2.estimateAffinePartial2D(
        pts1, pts2, method=cv2.RANSAC, ransacReprojThreshold=4.0, maxIters=2000, confidence=0.99,
    )
    if M is None or inliers_mask is None:
        return None
    inliers = int(inliers_mask.ravel().sum())
    if inliers < min_inliers:
        return None

    a, b, tx = float(M[0, 0]), float(M[0, 1]), float(M[0, 2])
    c, d, ty = float(M[1, 0]), float(M[1, 1]), float(M[1, 2])
    scale = math.sqrt(max(1e-12, a * a + c * c))
    rot_deg = math.degrees(math.atan2(c, a))
    rh, rw = ref_gray.shape[:2]
    fh, fw = frm_gray.shape[:2]
    cx = (a * (rw * 0.5) + b * (rh * 0.5) + tx) / max(1.0, float(fw))
    cy = (c * (rw * 0.5) + d * (rh * 0.5) + ty) / max(1.0, float(fh))
    return {
        "scale": round(scale, 5),
        "scale_pct": round(scale * 100.0, 2),
        "x": round(cx, 4),
        "y": round(cy, 4),
        "rotation_deg": round(rot_deg, 3),
        "inliers": inliers,
    }


def _sample_shot_frames(
    clip: Path,
    start_s: float,
    end_s: float,
    *,
    sample_fps: float = 1.0,
    min_samples: int = 1,
) -> list[tuple[float, Any]]:
    """Return `[(t_s, bgr_frame), ...]` covering `[start_s, end_s]` including both edges."""
    import cv2

    cv2.setNumThreads(1)
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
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
            eff_end = max(s0 + 0.01, s1 - 0.05)
            if n_target <= 1:
                ts_list = [round(s0 + 0.01, 3)]
            else:
                ts_list = [
                    round(s0 + 0.01 + (eff_end - (s0 + 0.01)) * (i / (n_target - 1)), 3)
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
        max_needed = max(target_map)
        cur = 0
        while cur <= max_needed:
            if not cap.grab():
                break
            if cur in target_map:
                ok, bgr = cap.retrieve()
                if ok and bgr is not None:
                    out.append((target_map[cur], bgr))
            cur += 1
    finally:
        cap.release()
    return out


def measure_layer_motion(
    clip: Path,
    start_s: float,
    end_s: float,
    *,
    source_img_bgr=None,
    sample_fps: float = 1.0,
    min_samples: int = MIN_SHOT_SAMPLES,
    scale_thresh_pct: float = 1.0,
    pan_thresh_norm: float = 0.01,
    rot_thresh_deg: float = 0.5,
) -> dict[str, Any]:
    """Track layer/shot `scale`, `x`, `y`, `rotation_deg` over `[start_s, end_s]`.

    Review 1 #8 & #9:
      - Samples at least `min_samples` (default 8) frames per shot.
      - Uses full-shot excursion (so zoom-to-112%-and-back reads as `zoom_pulse`, never `static`).
      - Fewer than 2 matched samples returns `move_type: "not_measured"`, `is_static: None`.
    """
    import cv2

    cv2.setNumThreads(1)
    frames = _sample_shot_frames(clip, start_s, end_s, sample_fps=sample_fps, min_samples=min_samples)
    if not frames:
        return {"move_type": "not_measured", "is_static": None, "window": None, "samples": []}

    ref_gray = (
        cv2.cvtColor(source_img_bgr, cv2.COLOR_BGR2GRAY)
        if (source_img_bgr is not None and source_img_bgr.ndim == 3)
        else (source_img_bgr if source_img_bgr is not None else cv2.cvtColor(frames[0][1], cv2.COLOR_BGR2GRAY))
    )

    samples: list[dict[str, Any]] = []
    for t_s, bgr in frames:
        fg = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        est = _estimate_similarity(ref_gray, fg)
        if est is not None:
            samples.append({"t_s": t_s, **est})

    # Review 1 #9 (P5): fewer than 2 matched samples is NOT `static` — it is `not_measured`!
    if len(samples) < 2:
        return {
            "move_type": "not_measured",
            "is_static": None,
            "window": None,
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
    sample_fps: float = 10.0,
    diff_thresh: float = 18.0,
    min_inliers: int = 8,
) -> dict[str, Any]:
    """Detect a layer's entrance and exit times inside `[start_s, end_s]`.

    Review 1 #7 (P3): compares each frame against the PRE-CHANGE start frame (`crops[0]`),
    NEVER the mean of first+last (which hid layers that enter and stay until the cut!).
    Reports `exit: "at cut"` when still present at the end of the shot.
    """
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    frames = _sample_shot_frames(clip, start_s, end_s, sample_fps=sample_fps, min_samples=max(8, int((end_s - start_s) * 4)))
    if not frames:
        return {"status": "not_measured", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "none", "peak_diff": 0.0}

    if source_img_bgr is not None:
        ref_gray = cv2.cvtColor(source_img_bgr, cv2.COLOR_BGR2GRAY) if source_img_bgr.ndim == 3 else source_img_bgr
        active_ts = []
        last_present = False
        for idx, (t_s, bgr) in enumerate(frames):
            fg = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            est = _estimate_similarity(ref_gray, fg, min_inliers=min_inliers)
            if est is not None:
                active_ts.append(t_s)
                if idx == len(frames) - 1:
                    last_present = True
        if not active_ts:
            return {"status": "not_found", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "sift_presence", "peak_diff": 0.0}
        enter_s = active_ts[0]
        exit_s = end_s if last_present else active_ts[-1]
        return {
            "status": "measured",
            "enter_s": round(enter_s, 3),
            "exit_s": round(exit_s, 3),
            "exit": "at cut" if last_present else "before cut",
            "duration_s": round(max(0.0, exit_s - enter_s), 3),
            "method": "sift_presence",
            "peak_diff": 0.0,
        }

    crops: list[tuple[float, np.ndarray]] = []
    for t_s, bgr in frames:
        h, w = bgr.shape[:2]
        if region_norm is not None:
            x0, y0, x1, y1 = region_norm
            px0, py0 = max(0, int(x0 * w)), max(0, int(y0 * h))
            px1, py1 = min(w, int(math.ceil(x1 * w))), min(h, int(math.ceil(y1 * h)))
            crop = bgr[py0:py1, px0:px1]
        else:
            m = max(h, w)
            if m > 320:
                sc = 320.0 / float(m)
                crop = cv2.resize(bgr, (max(2, int(round(w * sc))), max(2, int(round(h * sc)))), interpolation=cv2.INTER_AREA)
            else:
                crop = bgr
        if crop.size > 0:
            crops.append((t_s, crop.astype(np.float32)))
    if len(crops) < 3:
        return {"status": "not_measured", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "region_diff", "peak_diff": 0.0}

    # Pre-change baseline = start frame ONLY (so a layer entering and staying to the cut is caught!).
    baseline = crops[0][1]
    if region_norm is not None:
        diffs = [(t_s, float(np.mean(np.abs(c - baseline)))) for t_s, c in crops]
        active_idx = [i for i, (_, d) in enumerate(diffs) if i > 0 and d >= diff_thresh]
        peak_diff = max(d for _, d in diffs)
        peak_frac = None
        if peak_diff < diff_thresh or not active_idx:
            return {"status": "not_found", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "start_ref_diff", "peak_diff": round(peak_diff, 2)}
    else:
        # Whole frame: a layer covering 10-25% of the frame dilutes the mean diff, so also
        # trigger when >=3% of pixels change strongly (>=20 grey levels in any channel).
        metrics = []
        for t_s, c in crops:
            ad = np.abs(c - baseline)
            mean_d = float(np.mean(ad))
            frac_c = float(np.mean(np.max(ad, axis=2) >= 20.0)) if ad.ndim == 3 else float(np.mean(ad >= 20.0))
            metrics.append((t_s, mean_d, frac_c))
        diffs = [(t_s, mean_d) for t_s, mean_d, _ in metrics]
        peak_diff = max(mean_d for _, mean_d, _ in metrics)
        peak_frac = max(frac_c for _, _, frac_c in metrics)
        active_idx = [
            i for i, (_, mean_d, frac_c) in enumerate(metrics)
            if i > 0 and (mean_d >= diff_thresh or frac_c >= 0.03)
        ]
        if not active_idx:
            return {"status": "not_found", "enter_s": None, "exit_s": None, "exit": None, "duration_s": 0.0, "method": "start_ref_diff", "peak_diff": round(peak_diff, 2), "peak_frac_changed": round(peak_frac, 4)}

    # Group contiguous runs and take the longest run.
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
    out_win = {
        "status": "measured",
        "enter_s": round(enter_s, 3),
        "exit_s": round(exit_s, 3),
        "exit": "at cut" if stays_to_cut else "before cut",
        "duration_s": round(max(0.0, exit_s - enter_s), 3),
        "method": "start_ref_diff",
        "peak_diff": round(peak_diff, 2),
    }
    if peak_frac is not None:
        out_win["peak_frac_changed"] = round(peak_frac, 4)
    return out_win


def _refine_box_time(
    clip_path: Path,
    box_norm: list[float],
    t_center: float,
    *,
    is_enter: bool,
    window_s: float = 0.8,
    step_s: float = 0.05,
    diff_thresh: float = 12.0,
) -> float | None:
    """Refine a text box's entrance or exit time to ~0.05 s using frame region diffs."""
    import cv2
    import numpy as np

    s0 = max(0.0, t_center - window_s) if is_enter else max(0.0, t_center - 0.1)
    s1 = (t_center + 0.15) if is_enter else (t_center + window_s)
    fps_sample = max(5.0, 1.0 / max(0.02, step_s))
    frames = _sample_shot_frames(clip_path, s0, s1, sample_fps=fps_sample, min_samples=6)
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
    # Reference frame: earliest frame when refining entrance, latest frame when refining exit.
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
) -> list[dict[str, Any]]:
    """Assign `shot_id`, `enter_s`, `exit_s`, `hold_s`, and `precision_s` to text items.

    When `clip_path` is provided and an item has a box, refines enter/exit to ~0.05 s;
    otherwise reports `precision_s: 1.0` explicitly (Review 1 #11).
    """
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    out: list[dict[str, Any]] = []
    for item in text_items or []:
        t0 = float(item.get("first_s", item.get("start_s", 0.0)))
        t1 = float(item.get("last_s", item.get("end_s", t0)))
        precision_s = 1.0
        box = item.get("box")
        if clip_path is not None and Path(clip_path).is_file() and isinstance(box, list) and len(box) == 4:
            ref_in = _refine_box_time(clip_path, box, t0, is_enter=True)
            ref_out = _refine_box_time(clip_path, box, t1, is_enter=False)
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
    """Detect audio onset timestamps (mixed with voice!) via pure-NumPy log-energy flux.

    Review 1 #12: explicitly labeled `mixed with voice`; onsets within `effect_tol_s` (0.1 s)
    of a cut or entrance are tagged `likely_effect: True`.
    """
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
    sample_fps: float = 1.0,
) -> dict[str, Any]:
    """Full V2 PR 2 analysis: tracks EVERY matched layer per shot (Review 1 #10)."""
    import cv2

    cv2.setNumThreads(1)
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    matched_by_shot: dict[str, dict[str, Any]] = {
        str(sh["shot_id"]): sh
        for sh in ((source_matches or {}).get("shots") or [])
        if sh.get("shot_id")
    }

    text_events = text_entrance_exit(text_items or [], cuts, duration_s, clip_path=clip)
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
            # Review 1 #10: measure EVERY matched layer in the shot!
            for ly in matched_layers:
                src_path = Path(ly["file"]) if ly.get("file") else None
                src_bgr = (
                    cv2.imread(str(src_path))
                    if (ly.get("layer") == "image" and src_path is not None and src_path.is_file())
                    else None
                )
                reg = tuple(ly["bbox_norm"]) if (isinstance(ly.get("bbox_norm"), list) and len(ly["bbox_norm"]) == 4) else None
                motion = measure_layer_motion(clip, b0, b1, source_img_bgr=src_bgr, sample_fps=sample_fps)
                vis = detect_layer_window(clip, b0, b1, region_norm=reg, source_img_bgr=src_bgr, sample_fps=max(4.0, sample_fps))
                if vis.get("enter_s") is not None:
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
            motion = measure_layer_motion(clip, b0, b1, source_img_bgr=None, sample_fps=sample_fps)
            vis = detect_layer_window(clip, b0, b1, sample_fps=max(4.0, sample_fps))
            if vis.get("enter_s") is not None:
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
            "layers": layers_out,
        })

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
    ap.add_argument("--sample-fps", type=float, default=1.0)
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
