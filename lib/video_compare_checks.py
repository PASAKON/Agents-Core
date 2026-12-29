"""Independent honest video-comparison checks (VIDEO-283133 V1).

All checks are pure numpy (+ optional cv2 morphology for text boxes), float32,
single-threaded, offline CPU ($0). Zero averaging across checks can hide a
single failing check.
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

GATE_VERSION = "v2.honest.1"

# Frozen floors (frozen BEFORE running on real clips V14 and #114 R1).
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
    "motion_energy_min_ratio": 0.25,
    "waveform_corr": 0.50,
    "lufs_diff_max_abs": 3.0,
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
        # Flat/solid frame with zero content tiles: neutral if rebuild is also flat with same luma.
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


def detect_text_boxes(
    orig_gray: np.ndarray,
    *,
    gx_thresh: float = TEXT_GX_THRESH,
) -> list[tuple[int, int, int, int]]:
    """Detect horizontal high-contrast stroke bands (text-like boxes) on orig_gray.

    Returns (x, y, w, h) boxes in orig_gray coordinates. Zero paid models / $0 CPU.
    """
    h, w = orig_gray.shape[:2]
    if h < 20 or w < 20:
        return []
    gx = np.abs(orig_gray[:, 1:] - orig_gray[:, :-1])
    gx_pad = np.zeros_like(orig_gray, dtype=np.uint8)
    gx_pad[:, :-1] = (gx >= gx_thresh).astype(np.uint8) * 255

    try:
        import cv2

        cv2.setNumThreads(1)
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
            # Require real vertical-stroke density (rejects solid horizontal borders/gradients)
            patch_gx = gx[by : by + bh, bx : min(bx + bw, gx.shape[1])]
            if patch_gx.size == 0 or float(patch_gx.mean()) < 10.0:
                continue
            patch_luma = orig_gray[by : by + bh, bx : bx + bw]
            if float(patch_luma.std()) < 18.0:
                continue
            boxes.append((bx, by, bw, bh))
        return boxes
    except ImportError:
        return []


def check_text_regions_frame(
    orig_gray: np.ndarray,
    reb_gray: np.ndarray,
) -> dict[str, Any]:
    """Check whether text-like regions present in ORIG survive in REBUILD on one frame."""
    boxes = detect_text_boxes(orig_gray)
    if not boxes:
        return {"orig_boxes": 0, "missing_boxes": 0, "missing_regions": []}
    missing: list[dict[str, Any]] = []
    for (bx, by, bw, bh) in boxes:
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
        "orig_boxes": len(boxes),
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


def _eval_motion_pairs(
    orig_pairs: list[np.ndarray],
    reb_pairs: list[np.ndarray],
    *,
    tile_thresh: float,
    peak_min: float,
) -> dict[str, Any]:
    if not orig_pairs:
        return {
            "active": False,
            "orig_peak": 0.0,
            "reb_peak": 0.0,
            "energy_ratio": 1.0,
            "motion_corr": 1.0,
            "frozen": False,
            "wrong_window": False,
        }
    o_arr = np.stack(orig_pairs, axis=0)
    r_arr = np.stack(reb_pairs, axis=0)
    orig_peak = float(o_arr.max())
    reb_peak = float(r_arr.max())
    orig_active_mask = o_arr >= tile_thresh
    reb_active_mask = r_arr >= tile_thresh
    union_mask = orig_active_mask | reb_active_mask

    orig_active = bool(orig_peak >= peak_min and orig_active_mask.any())
    if not orig_active:
        extra = bool(reb_peak >= EXTRA_MOTION_PEAK_MIN and reb_active_mask.any())
        return {
            "active": False,
            "orig_peak": round(orig_peak, 3),
            "reb_peak": round(reb_peak, 3),
            "energy_ratio": 1.0 if not extra else 0.0,
            "motion_corr": 0.0 if extra else 1.0,
            "frozen": False,
            "wrong_window": extra,
        }

    o_energy = float(o_arr[orig_active_mask].sum())
    r_on_orig = float(r_arr[orig_active_mask].sum())
    energy_ratio = r_on_orig / max(o_energy, 1e-5)
    r_total_energy = float(r_arr[reb_active_mask].sum()) if reb_active_mask.any() else 0.0

    # Frozen: original moves clearly, rebuild shows almost no motion anywhere.
    if r_total_energy < FROZEN_FLOORS["motion_energy_min_ratio"] * o_energy:
        return {
            "active": True,
            "orig_peak": round(orig_peak, 3),
            "reb_peak": round(reb_peak, 3),
            "energy_ratio": round(energy_ratio, 3),
            "motion_corr": 0.0,
            "frozen": True,
            "wrong_window": False,
        }

    # Spatial+temporal correlation on union of active (step, tile) cells.
    ov = o_arr[union_mask]
    rv = r_arr[union_mask]
    if ov.size < 2:
        corr = 1.0 if energy_ratio >= FROZEN_FLOORS["motion_energy_min_ratio"] else 0.0
    else:
        corr = safe_pearson(ov, rv)
    wrong = bool(corr < FROZEN_FLOORS["motion_corr"])
    return {
        "active": True,
        "orig_peak": round(orig_peak, 3),
        "reb_peak": round(reb_peak, 3),
        "energy_ratio": round(energy_ratio, 3),
        "motion_corr": round(corr, 3),
        "frozen": False,
        "wrong_window": wrong,
    }


def evaluate_shot_motion(
    ts_list: list[float],
    o_grays: list[np.ndarray],
    r_grays: list[np.ndarray],
) -> dict[str, Any]:
    """Evaluate fast (step ~0.1-0.2s) AND slow/drift (lag ~1.0s + start-vs-end) motion inside one shot."""
    n = len(ts_list)
    if n < 2:
        return {
            "motion_status": "static_both",
            "motion_fast_corr": 1.0,
            "motion_slow_corr": 1.0,
            "orig_motion_peak": 0.0,
            "reb_motion_peak": 0.0,
            "frozen": False,
            "wrong_window": False,
            "fast_active": False,
            "slow_active": False,
        }

    o_fast: list[np.ndarray] = []
    r_fast: list[np.ndarray] = []
    for i in range(n - 1):
        dt = ts_list[i + 1] - ts_list[i]
        if 0.05 <= dt <= 0.35:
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

    fast = _eval_motion_pairs(o_fast, r_fast, tile_thresh=FAST_MOTION_TILE_THRESH, peak_min=FAST_MOTION_PEAK_MIN)
    slow = _eval_motion_pairs(o_slow, r_slow, tile_thresh=SLOW_MOTION_TILE_THRESH, peak_min=SLOW_MOTION_PEAK_MIN)

    frozen = bool(fast["frozen"] or slow["frozen"])
    wrong_window = bool(fast["wrong_window"] or slow["wrong_window"])
    if frozen:
        status = "frozen"
    elif wrong_window:
        status = "wrong_window"
    elif fast["active"] or slow["active"]:
        status = "ok"
    else:
        status = "static_both"

    return {
        "motion_status": status,
        "motion_fast_corr": fast["motion_corr"],
        "motion_slow_corr": slow["motion_corr"],
        "orig_motion_peak": round(max(fast["orig_peak"], slow["orig_peak"]), 3),
        "reb_motion_peak": round(max(fast["reb_peak"], slow["reb_peak"]), 3),
        "frozen": frozen,
        "wrong_window": wrong_window,
        "fast_active": fast["active"],
        "slow_active": slow["active"],
        "fast": fast,
        "slow": slow,
    }


def extract_pcm_mono(video: Path, *, sample_rate: int = 8000) -> np.ndarray:
    """Decode mono float32 PCM using ffmpeg -threads 1."""
    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "-",
        ],
        capture_output=True, check=False,
    ).stdout
    if len(raw) < 2:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def waveform_best_corr(
    orig_pcm: np.ndarray,
    reb_pcm: np.ndarray,
    *,
    sample_rate: int = 8000,
    max_lag_s: float = 2.0,
) -> dict[str, Any]:
    """FFT normalized waveform cross-correlation within +/-max_lag_s."""
    no = int(orig_pcm.size)
    nr = int(reb_pcm.size)
    if no < 16 or nr < 16:
        return {"waveform_corr": 0.0, "best_lag_s": 0.0, "orig_rms": 0.0, "reb_rms": 0.0}
    orig_rms = float(np.sqrt(np.mean(orig_pcm * orig_pcm)))
    reb_rms = float(np.sqrt(np.mean(reb_pcm * reb_pcm)))
    if orig_rms < 1e-4 or reb_rms < 1e-4:
        return {
            "waveform_corr": 0.0,
            "best_lag_s": 0.0,
            "orig_rms": round(orig_rms, 6),
            "reb_rms": round(reb_rms, 6),
        }

    # Zero-mean, normalized by full L2 norm (penalizes truncated/wrong takes honestly).
    a = orig_pcm - float(orig_pcm.mean())
    b = reb_pcm - float(reb_pcm.mean())
    norm_denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if norm_denom <= 1e-9:
        return {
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
    # Positive lag k means rebuild is delayed by k samples relative to orig.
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
        "waveform_corr": round(corr, 4),
        "best_lag_s": round(best_lag / float(sample_rate), 4),
        "orig_rms": round(orig_rms, 6),
        "reb_rms": round(reb_rms, 6),
    }


def evaluate_honest_gate(
    *,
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
    missing_text_shots: int,
    audio_status: str,
    waveform_corr: float | None,
    lufs_diff: Any,
    missing_bursts: int,
    extra_bursts: int,
    duration_diff_s: float,
    round_num: int = 1,
    max_rounds: int = 3,
    target_similarity: float = 95.0,
) -> dict[str, Any]:
    """Independent-floor verdict: NO average can hide a failing check."""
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

    # Cuts BOTH ways: missed AND extra!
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

    # Audio checks
    if audio_status == "not_present_both":
        check_audio_present = True
        check_waveform = True
        check_lufs = True
        check_bursts = True
    elif audio_status in ("missing_rebuild_audio", "silent_rebuild_audio", "extra_rebuild_audio"):
        check_audio_present = False
        check_waveform = False
        check_lufs = False
        check_bursts = (missing_bursts == 0 and extra_bursts == 0)
    else:
        check_audio_present = True
        check_waveform = (waveform_corr is not None and float(waveform_corr) >= fl["waveform_corr"])
        if isinstance(lufs_diff, (int, float)):
            check_lufs = abs(float(lufs_diff)) <= fl["lufs_diff_max_abs"]
        else:
            check_lufs = True
        check_bursts = (missing_bursts == 0 and extra_bursts == 0)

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
        "text_regions": missing_text_shots == 0,
        "audio_present": check_audio_present,
        "audio_waveform": check_waveform,
        "audio_loudness": check_lufs,
        "audio_bursts": check_bursts,
        "duration_match": dur_abs <= fl["duration_diff_max_s"],
    }
    passed = all(checks.values())
    failed_checks = [k for k, ok in checks.items() if not ok]

    if passed:
        next_action = "PASS_SHIP"
    elif round_num < max_rounds:
        next_action = "FIX_NEXT_ROUND"
    else:
        next_action = "STOP_MAX_3_ROUNDS_ESCALATE_SKILL"

    return {
        "gate_version": GATE_VERSION,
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
        "missing_text_shots": int(missing_text_shots),
        "audio_status": audio_status,
        "waveform_corr": waveform_corr,
        "duration_diff_abs_s": dur_abs,
        "floors": fl,
        "checks": checks,
        "failed_checks": failed_checks,
        "gate_passed": passed,
        "next_action": next_action,
    }
