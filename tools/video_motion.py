"""VIDEO-283133 V2 (PR 2): per-layer motion over time, entrance/exit windows, and SFX onsets.

Pure OpenCV + NumPy + ffmpeg (-threads 1). Zero scipy dependency, zero paid APIs, $0.
  - Slow zoom (e.g. V14 S08: 100.5% -> 104.0%) MUST NOT read as `static`.
  - Reports per-layer `scale`, `x`, `y`, `rotation_deg`, and active `window`.
  - Detects layer entrance/exit times inside a shot (source SIFT presence or region diff).
  - Enriches on-screen text items with `shot_id`, `enter_s`, `exit_s`, `hold_s`.
  - Detects SFX onsets via NumPy log-energy flux, explicitly marking `measured` or `not measured`.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "video_motion_layers.v1"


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
    clip: Path, start_s: float, end_s: float, *, sample_fps: float = 1.0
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
            step = 1.0 / max(0.2, float(sample_fps))
            ts_list = [round(s0 + 0.02, 3)]
            cur = s0 + step
            while cur < s1 - 0.05:
                ts_list.append(round(cur, 3))
                cur += step
            end_t = round(max(s0 + 0.02, s1 - 0.05), 3)
            if end_t > ts_list[-1] + 0.02:
                ts_list.append(end_t)
        seen_idx: set[int] = set()
        for ts in ts_list:
            fidx = max(0, int(round(ts * fps)))
            if max_idx is not None:
                fidx = min(fidx, max_idx)
            if fidx in seen_idx:
                continue
            seen_idx.add(fidx)
            cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
            ok, bgr = cap.read()
            if ok and bgr is not None:
                out.append((round(fidx / fps, 3), bgr))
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
    scale_thresh_pct: float = 1.0,
    pan_thresh_norm: float = 0.01,
    rot_thresh_deg: float = 0.5,
) -> dict[str, Any]:
    """Track layer/shot `scale`, `x`, `y`, `rotation_deg` over `[start_s, end_s]`.

    A slow zoom (>= `scale_thresh_pct`, default 1.0%) is classified as `zoom_in` or
    `zoom_out`, never `static`.
    """
    import cv2

    cv2.setNumThreads(1)
    frames = _sample_shot_frames(clip, start_s, end_s, sample_fps=sample_fps)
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

    if len(samples) < 2:
        return {
            "move_type": "not_measured" if not samples else "static",
            "is_static": bool(samples),
            "window": None,
            "samples": samples,
        }

    first, last = samples[0], samples[-1]
    scale_delta_pct = round(last["scale_pct"] - first["scale_pct"], 2)
    dx = round(last["x"] - first["x"], 4)
    dy = round(last["y"] - first["y"], 4)
    drot = round(last["rotation_deg"] - first["rotation_deg"], 3)

    kinds: list[str] = []
    if abs(scale_delta_pct) >= scale_thresh_pct:
        kinds.append("zoom_in" if scale_delta_pct > 0 else "zoom_out")
    if math.hypot(dx, dy) >= pan_thresh_norm:
        kinds.append("pan")
    if abs(drot) >= rot_thresh_deg:
        kinds.append("rotate")

    if not kinds:
        move_type = "static"
        window = None
    else:
        move_type = kinds[0] if len(kinds) == 1 else "compound"
        # Find active motion window (first sample differing from start -> last sample changing).
        active_ts = [samples[0]["t_s"], samples[-1]["t_s"]]
        changed = [
            s["t_s"]
            for a, s in zip(samples, samples[1:])
            if abs(s["scale_pct"] - a["scale_pct"]) >= 0.15
            or math.hypot(s["x"] - a["x"], s["y"] - a["y"]) >= 0.002
            or abs(s["rotation_deg"] - a["rotation_deg"]) >= 0.15
        ]
        if changed:
            # First moving step starts at previous sample; keep within [start_s, end_s].
            first_moving = changed[0]
            prev_t = max([s["t_s"] for s in samples if s["t_s"] < first_moving], default=samples[0]["t_s"])
            active_ts = [prev_t, changed[-1]]
        window = {"start_s": round(active_ts[0], 3), "end_s": round(active_ts[1], 3)}

    return {
        "move_type": move_type,
        "kinds": kinds,
        "is_static": move_type == "static",
        "window": window,
        "scale_start_pct": first["scale_pct"],
        "scale_end_pct": last["scale_pct"],
        "scale_delta_pct": scale_delta_pct,
        "dx_norm": dx,
        "dy_norm": dy,
        "drot_deg": drot,
        "samples": samples,
    }


def detect_layer_window(
    clip: Path,
    start_s: float,
    end_s: float,
    *,
    region_norm: tuple[float, float, float, float] | None = None,
    source_img_bgr=None,
    sample_fps: float = 4.0,
    diff_thresh: float = 18.0,
    min_inliers: int = 8,
) -> dict[str, Any]:
    """Detect a layer's entrance and exit times inside `[start_s, end_s]`.

    - With `source_img_bgr`: SIFT+RANSAC presence per sampled frame.
    - Without `source_img_bgr`: pixel diff against shot edge baseline inside
      `region_norm` (e.g. glow circle overlay box `[x0, y0, x1, y1]`).
    """
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    frames = _sample_shot_frames(clip, start_s, end_s, sample_fps=sample_fps)
    if not frames:
        return {"status": "not_measured", "enter_s": None, "exit_s": None, "duration_s": 0.0, "method": "none", "peak_diff": 0.0}

    if source_img_bgr is not None:
        ref_gray = cv2.cvtColor(source_img_bgr, cv2.COLOR_BGR2GRAY) if source_img_bgr.ndim == 3 else source_img_bgr
        active_ts = []
        for t_s, bgr in frames:
            fg = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            est = _estimate_similarity(ref_gray, fg, min_inliers=min_inliers)
            if est is not None:
                active_ts.append(t_s)
        if not active_ts:
            return {"status": "not_found", "enter_s": None, "exit_s": None, "duration_s": 0.0, "method": "sift_presence", "peak_diff": 0.0}
        enter_s, exit_s = active_ts[0], active_ts[-1]
        return {
            "status": "measured",
            "enter_s": round(enter_s, 3),
            "exit_s": round(exit_s, 3),
            "duration_s": round(max(0.0, exit_s - enter_s), 3),
            "method": "sift_presence",
            "peak_diff": 0.0,
        }

    # Region / full-frame diff against shot edge baseline (first + last frame median).
    crops: list[tuple[float, np.ndarray]] = []
    for t_s, bgr in frames:
        h, w = bgr.shape[:2]
        if region_norm is not None:
            x0, y0, x1, y1 = region_norm
            px0, py0 = max(0, int(x0 * w)), max(0, int(y0 * h))
            px1, py1 = min(w, int(math.ceil(x1 * w))), min(h, int(math.ceil(y1 * h)))
            crop = bgr[py0:py1, px0:px1]
        else:
            crop = bgr
        if crop.size > 0:
            crops.append((t_s, crop.astype(np.float32)))
    if len(crops) < 3:
        return {"status": "not_measured", "enter_s": None, "exit_s": None, "duration_s": 0.0, "method": "region_diff", "peak_diff": 0.0}

    baseline = 0.5 * (crops[0][1] + crops[-1][1])
    diffs = [(t_s, float(np.mean(np.abs(c - baseline)))) for t_s, c in crops]
    peak_diff = max(d for _, d in diffs)
    active = [t_s for t_s, d in diffs if d >= diff_thresh]
    if not active:
        return {"status": "not_found", "enter_s": None, "exit_s": None, "duration_s": 0.0, "method": "region_diff", "peak_diff": round(peak_diff, 2)}

    # Keep the longest contiguous active run (tolerant to 1 missed sample).
    dt = 1.0 / max(0.2, float(sample_fps))
    runs: list[list[float]] = [[active[0]]]
    for t_s in active[1:]:
        if (t_s - runs[-1][-1]) <= dt * 1.6:
            runs[-1].append(t_s)
        else:
            runs.append([t_s])
    best_run = max(runs, key=len)
    enter_s, exit_s = best_run[0], best_run[-1]
    return {
        "status": "measured",
        "enter_s": round(enter_s, 3),
        "exit_s": round(exit_s, 3),
        "duration_s": round(max(0.0, exit_s - enter_s), 3),
        "method": "region_diff",
        "peak_diff": round(peak_diff, 2),
    }


def text_entrance_exit(
    text_items: list[dict[str, Any]],
    cuts: list[float],
    duration_s: float,
) -> list[dict[str, Any]]:
    """Assign `shot_id`, `enter_s`, `exit_s`, and `hold_s` to each on-screen text item."""
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    out: list[dict[str, Any]] = []
    for item in text_items or []:
        t0 = float(item.get("first_s", item.get("start_s", 0.0)))
        t1 = float(item.get("last_s", item.get("end_s", t0)))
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
        })
    return out


def detect_sfx_onsets(
    clip_path: Path,
    *,
    sample_rate: int = 16000,
    hop_s: float = 0.01,
    z_thresh: float = 4.0,
    min_gap_s: float = 0.12,
    min_rms_floor: float = 0.01,
) -> dict[str, Any]:
    """Detect percussive/SFX onset timestamps via pure-NumPy log-energy flux.

    Returns `status='measured'` with `onsets_s` when the clip has an audio track,
    or `status='not measured'` when audio is absent/unreadable.
    """
    import numpy as np

    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
        "-i", str(clip_path), "-vn", "-ac", "1", "-ar", str(sample_rate),
        "-f", "f32le", "pipe:1",
    ]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    except Exception as exc:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "reason": type(exc).__name__, "onsets_s": [], "count": 0}
    if r.returncode != 0 or not r.stdout:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "reason": "no_audio_stream", "onsets_s": [], "count": 0}

    n = (len(r.stdout) // 4) * 4
    sig = np.frombuffer(r.stdout[:n], dtype=np.float32)
    hop = max(16, int(round(sample_rate * hop_s)))
    n_hops = sig.size // hop
    if n_hops < 4:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "reason": "audio_too_short", "onsets_s": [], "count": 0}

    frames = sig[:n_hops * hop].reshape(n_hops, hop)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    if float(np.max(rms)) < 1e-6:
        return {"status": "not measured", "method": "numpy_energy_flux_v1", "reason": "silent_audio", "onsets_s": [], "count": 0}

    log_e = np.log(rms + 1e-6)
    flux = np.maximum(0.0, np.diff(log_e, prepend=log_e[0]))
    med = float(np.median(flux))
    mad = float(np.median(np.abs(flux - med)))
    sigma = max(0.05, 1.4826 * mad)
    thresh = med + z_thresh * sigma

    onsets: list[float] = []
    last_t = -min_gap_s
    for idx in range(1, n_hops):
        if rms[idx] < min_rms_floor:
            continue
        if flux[idx] > thresh and flux[idx] >= flux[idx - 1]:
            if idx + 1 >= n_hops or flux[idx] >= flux[idx + 1]:
                t_s = round(idx * hop / float(sample_rate), 3)
                if (t_s - last_t) >= min_gap_s:
                    onsets.append(t_s)
                    last_t = t_s

    return {
        "status": "measured",
        "method": "numpy_energy_flux_v1",
        "onsets_s": onsets,
        "count": len(onsets),
    }


def analyze_clip_motion(
    clip: Path,
    cuts: list[float],
    duration_s: float,
    *,
    source_matches: dict[str, Any] | None = None,
    text_items: list[dict[str, Any]] | None = None,
    sample_fps: float = 1.0,
) -> dict[str, Any]:
    """Full V2 PR 2 motion/entrance/exit/SFX analysis for a clip."""
    import cv2

    cv2.setNumThreads(1)
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    matched_by_shot: dict[str, dict[str, Any]] = {}
    for sh in (source_matches or {}).get("shots") or []:
        sid = sh.get("shot_id")
        if sid:
            matched_by_shot[str(sid)] = sh

    shots_out: list[dict[str, Any]] = []
    for idx, (b0, b1) in enumerate(zip(bounds, bounds[1:]), start=1):
        sid = f"S{idx:02d}"
        sm_shot = matched_by_shot.get(sid) or {}
        layers_out: list[dict[str, Any]] = []
        matched_img_path = None
        for ly in sm_shot.get("layers") or []:
            if ly.get("layer") == "image" and ly.get("status") == "matched" and ly.get("file"):
                matched_img_path = Path(ly["file"])
                break
        src_bgr = cv2.imread(str(matched_img_path)) if (matched_img_path and matched_img_path.is_file()) else None
        motion = measure_layer_motion(clip, b0, b1, source_img_bgr=src_bgr, sample_fps=sample_fps)
        layer_win = detect_layer_window(clip, b0, b1, source_img_bgr=src_bgr, sample_fps=max(2.0, sample_fps))
        layers_out.append({
            "layer": "image" if src_bgr is not None else "frame",
            "source_file": str(matched_img_path) if matched_img_path else None,
            "motion": motion,
            "visibility": layer_win,
        })
        shots_out.append({
            "shot_id": sid,
            "start_s": round(float(b0), 3),
            "end_s": round(float(b1), 3),
            "move_type": motion["move_type"],
            "is_static": motion["is_static"],
            "layers": layers_out,
        })

    return {
        "schema": SCHEMA_VERSION,
        "clip": str(clip),
        "duration_s": round(float(duration_s), 3),
        "shots": shots_out,
        "text_events": text_entrance_exit(text_items or [], cuts, duration_s),
        "sfx_onsets": detect_sfx_onsets(clip),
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
    res = analyze_clip_motion(args.clip, cuts, dur_s, source_matches=sm, text_items=text_items, sample_fps=args.sample_fps)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
