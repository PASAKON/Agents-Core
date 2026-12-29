"""VIDEO-283133 V2 (PR 1, Review 1): recursive source finder & editor rebuild pack builder.

Searches subfolders of a raw-assets directory for video, image, and audio files:
  - Pictures: SIFT + RANSAC homography with convex/area/overlap/aspect sanity check
    (ORB fallback only if SIFT is unavailable). Keeps EVERY matching picture per shot
    (collages supported!), scanning at least 3 frames per shot (20%, 50%, 80%).
  - Video clips: recursive subfolder scan processed one file at a time (bounded RAM).
    SIFT + RANSAC hits are `status: "matched"`; gray L1 hits are ONLY `status: "candidate"`
    hints (never `matched`, never given a SIFT-comparable score).
  - Voice / audio: pure-NumPy FFT normalized waveform cross-correlation (zero scipy,
    ffmpeg -threads 1).

Outputs `source_matches.json` recording per-shot and per-layer `file`, `sha256`,
`score`, or explicit `"status": "missing"`.

`build_rebuild_pack()` refuses loudly if on-screen text was not measured
(`--skip-ocr` / `"not ready for rebuild"`), if `source_matches.json` is missing,
or if zero picture/video sources matched any shot.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v"})
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
AUDIO_EXTS = frozenset({".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac"})
SCHEMA_VERSION = "video_source_match.v1"
SHOT_SAMPLE_FRACS = (0.2, 0.5, 0.8)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def discover_sources(raw_dir: Path) -> dict[str, list[Path]]:
    """Recursively discover video, image, and audio files under `raw_dir`.
    Skips hidden entries and symlinks."""
    out: dict[str, list[Path]] = {"video": [], "image": [], "audio": []}
    if not raw_dir or not Path(raw_dir).is_dir():
        return out
    root = Path(raw_dir).resolve()
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        ext = p.suffix.lower()
        if ext in VIDEO_EXTS:
            out["video"].append(p)
        elif ext in IMAGE_EXTS:
            out["image"].append(p)
        elif ext in AUDIO_EXTS:
            out["audio"].append(p)
    return out


def _create_feature_detector():
    import cv2

    if hasattr(cv2, "SIFT_create"):
        return "sift_ransac", cv2.SIFT_create(nfeatures=800), cv2.NORM_L2
    return "orb_ransac", cv2.ORB_create(nfeatures=1000), cv2.NORM_HAMMING


def _fit_max_side(gray, max_side: int = 960):
    import cv2

    h, w = gray.shape[:2]
    m = max(h, w)
    if m <= max_side or m <= 0:
        return gray, 1.0
    scale = float(max_side) / float(m)
    nh = max(2, int(round(h * scale)))
    nw = max(2, int(round(w * scale)))
    return cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_AREA), scale


def _is_sane_homography_box(
    proj_pts,
    src_w: int,
    src_h: int,
    frm_w: int,
    frm_h: int,
) -> tuple[bool, list[float] | None]:
    """Validate that a homography-projected quad is convex, non-degenerate, sane size,
    aspect-consistent, and overlaps the frame meaningfully."""
    import cv2
    import numpy as np

    pts = np.asarray(proj_pts, dtype=np.float32).reshape(4, 2)
    if not np.all(np.isfinite(pts)):
        return False, None
    quad_i = np.round(pts).astype(np.int32)
    if not cv2.isContourConvex(quad_i):
        return False, None
    area = float(abs(cv2.contourArea(pts)))
    frm_area = float(max(1, frm_w * frm_h))
    if area < 0.005 * frm_area or area > 4.0 * frm_area:
        return False, None

    xs, ys = pts[:, 0], pts[:, 1]
    x0, x1 = float(xs.min()), float(xs.max())
    y0, y1 = float(ys.min()), float(ys.max())
    bw, bh = x1 - x0, y1 - y0
    if bw < 4.0 or bh < 4.0:
        return False, None

    # Aspect ratio consistency against source image.
    src_ar = float(src_w) / max(1.0, float(src_h))
    box_ar = bw / max(1.0, bh)
    ar_drift = max(src_ar / max(1e-6, box_ar), box_ar / max(1e-6, src_ar))
    if ar_drift > 4.0:
        return False, None

    # Frame overlap check (bounding box intersection >= 25% of box area and > 0).
    ix0, iy0 = max(0.0, x0), max(0.0, y0)
    ix1, iy1 = min(float(frm_w), x1), min(float(frm_h), y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return False, None
    inter_area = (ix1 - ix0) * (iy1 - iy0)
    if inter_area / max(1.0, bw * bh) < 0.25:
        return False, None

    # Edge-ratio check: reject extreme keystone/skew collapse.
    edges = [float(np.linalg.norm(pts[(i + 1) % 4] - pts[i])) for i in range(4)]
    if min(edges) < 4.0 or (max(edges) / max(1e-6, min(edges))) > 6.0:
        return False, None

    bbox_norm = [
        round(x0 / max(1.0, float(frm_w)), 4),
        round(y0 / max(1.0, float(frm_h)), 4),
        round(x1 / max(1.0, float(frm_w)), 4),
        round(y1 / max(1.0, float(frm_h)), 4),
    ]
    return True, bbox_norm


def _warped_ncc(g_src, g_frm, H) -> float | None:
    """Normalized cross-correlation between `g_src` and `g_frm` warped into source space.

    Rejects false SIFT homographies that share only a small logo/header text (e.g. 'CHART 10x').
    Runs on a <=160px grid (negligible RAM/CPU). Linear brightness/contrast invariant.
    """
    import cv2
    import numpy as np

    sh, sw = g_src.shape[:2]
    fh, fw = g_frm.shape[:2]
    sc = min(1.0, 160.0 / max(1, sh, sw))
    tw, th = max(16, int(round(sw * sc))), max(16, int(round(sh * sc)))
    S = np.diag([1.0 / sc, 1.0 / sc, 1.0])
    try:
        M = np.linalg.inv(H @ S)
    except np.linalg.LinAlgError:
        return None
    warped = cv2.warpPerspective(g_frm, M, (tw, th), flags=cv2.INTER_LINEAR)
    mask = cv2.warpPerspective(np.full((fh, fw), 255, dtype=np.uint8), M, (tw, th), flags=cv2.INTER_NEAREST) > 0
    if int(mask.sum()) < 64:
        return None
    src_t = cv2.resize(g_src, (tw, th), interpolation=cv2.INTER_AREA)
    a = src_t[mask].astype(np.float64)
    b = warped[mask].astype(np.float64)
    a -= float(a.mean())
    b -= float(b.mean())
    da, db = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if da < 1e-6 or db < 1e-6:
        return None
    return float(np.dot(a, b) / (da * db))


def match_image_to_frame(
    img_bgr,
    frame_bgr,
    *,
    ratio: float = 0.75,
    min_inliers: int = 8,
    min_score: float = 0.25,
    min_ncc: float = 0.35,
    ransac_thresh: float = 5.0,
) -> dict[str, Any]:
    """Match a candidate source image against a video frame using SIFT + RANSAC.

    Rejects non-convex, collapsed, extreme-skew, or non-overlapping homographies.
    Accepts grayscale or BGR images (downsizes to max side 960).
    """
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    if img_bgr is None or frame_bgr is None:
        return {"matched": False, "score": 0.0, "inliers": 0, "good_matches": 0, "method": "none", "bbox_norm": None, "scale_est": None}

    method, det, norm = _create_feature_detector()
    g_src = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
    g_frm = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if frame_bgr.ndim == 3 else frame_bgr
    g_src, s_src = _fit_max_side(g_src)
    g_frm, s_frm = _fit_max_side(g_frm)

    kp1, des1 = det.detectAndCompute(g_src, None)
    kp2, des2 = det.detectAndCompute(g_frm, None)
    if des1 is None or des2 is None or len(kp1) < 4 or len(kp2) < 4:
        return {"matched": False, "score": 0.0, "inliers": 0, "good_matches": 0, "method": method, "bbox_norm": None, "scale_est": None}

    matcher = cv2.BFMatcher(norm)
    raw_matches = matcher.knnMatch(des1, des2, k=2)
    good = [pair[0] for pair in raw_matches if len(pair) == 2 and pair[0].distance < ratio * pair[1].distance]
    if len(good) < 4:
        return {"matched": False, "score": 0.0, "inliers": 0, "good_matches": len(good), "method": method, "bbox_norm": None, "scale_est": None}

    src_pts = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst_pts = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, ransac_thresh)
    if H is None or mask is None:
        return {"matched": False, "score": 0.0, "inliers": 0, "good_matches": len(good), "method": method, "bbox_norm": None, "scale_est": None}

    inliers = int(mask.ravel().sum())
    if inliers < min_inliers:
        return {"matched": False, "score": 0.0, "inliers": inliers, "good_matches": len(good), "method": method, "bbox_norm": None, "scale_est": None}

    sh, sw = g_src.shape[:2]
    fh, fw = g_frm.shape[:2]
    corners = np.float32([[0, 0], [sw, 0], [sw, sh], [0, sh]]).reshape(-1, 1, 2)
    proj = cv2.perspectiveTransform(corners, H).reshape(-1, 2)
    sane, bbox_norm = _is_sane_homography_box(proj, sw, sh, fw, fh)
    if not sane:
        return {"matched": False, "score": 0.0, "inliers": inliers, "good_matches": len(good), "method": method, "bbox_norm": None, "scale_est": None}

    ncc = _warped_ncc(g_src, g_frm, H)
    if ncc is None or ncc < min_ncc:
        return {"matched": False, "score": 0.0, "inliers": inliers, "good_matches": len(good), "method": method, "bbox_norm": None, "scale_est": None, "ncc": round(ncc, 4) if ncc is not None else None}

    inlier_ratio = float(inliers) / float(len(good)) if good else 0.0
    count_factor = min(1.0, float(inliers) / 20.0)
    score = round(min(1.0, max(0.0, 0.6 * inlier_ratio + 0.4 * count_factor)), 4)

    scale_est = None
    try:
        det_h = abs(float(H[0, 0] * H[1, 1] - H[0, 1] * H[1, 0]))
        if det_h > 0 and s_src > 0 and s_frm > 0:
            scale_est = round(math.sqrt(det_h) * (s_src / s_frm), 4)
    except Exception:
        pass

    matched = score >= min_score
    return {
        "matched": matched,
        "score": score,
        "ncc": round(ncc, 4),
        "inliers": inliers,
        "good_matches": len(good),
        "method": method,
        "bbox_norm": bbox_norm,
        "scale_est": scale_est,
    }


def _decode_audio_f32(path: Path, *, sample_rate: int = 16000) -> Any:
    """Decode audio track to mono float32 PCM via ffmpeg -threads 1."""
    import numpy as np

    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
        "-i", str(path), "-vn", "-ac", "1", "-ar", str(sample_rate),
        "-f", "f32le", "pipe:1",
    ]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if r.returncode != 0 or not r.stdout:
        return None
    n = (len(r.stdout) // 4) * 4
    if n < 4:
        return None
    return np.frombuffer(r.stdout[:n], dtype=np.float32).copy()


def waveform_correlation(sig_a, sig_b, *, sample_rate: int = 16000) -> tuple[float, float]:
    """Pure-NumPy FFT normalized cross-correlation between two mono signals."""
    import numpy as np

    a = np.asarray(sig_a, dtype=np.float64)
    b = np.asarray(sig_b, dtype=np.float64)
    if a.size < 16 or b.size < 16:
        return 0.0, 0.0
    a = a - float(np.mean(a))
    b = b - float(np.mean(b))
    norm_a = float(np.linalg.norm(a))
    norm_b = float(np.linalg.norm(b))
    if norm_a < 1e-8 or norm_b < 1e-8:
        return 0.0, 0.0

    n_total = a.size + b.size - 1
    n_fft = 1 << (n_total - 1).bit_length()
    fa = np.fft.rfft(a, n=n_fft)
    fb = np.fft.rfft(b, n=n_fft)
    corr = np.fft.irfft(fa * np.conj(fb), n=n_fft)
    full = np.concatenate([corr[n_fft - (b.size - 1):], corr[:a.size]])
    peak_idx = int(np.argmax(full))
    peak_val = float(full[peak_idx])
    lag = peak_idx - (b.size - 1)

    if lag >= 0:
        a_ov = a[lag:lag + min(a.size - lag, b.size)]
        b_ov = b[:a_ov.size]
    else:
        b_ov = b[-lag:-lag + min(b.size + lag, a.size)]
        a_ov = a[:b_ov.size]
    if a_ov.size < min(a.size, b.size) // 4:
        denom = norm_a * norm_b
    else:
        denom = float(np.linalg.norm(a_ov) * np.linalg.norm(b_ov))
    if denom < 1e-8:
        return 0.0, 0.0
    score = max(0.0, min(1.0, peak_val / denom))
    return round(score, 4), round(float(lag) / float(sample_rate), 3)


def match_audio_to_clip(
    clip_path: Path,
    audio_files: list[Path],
    raw_dir: Path,
    *,
    sample_rate: int = 16000,
    min_score: float = 0.35,
) -> dict[str, Any]:
    """Compare all discovered audio takes against the clip's audio track via waveform correlation."""
    root = raw_dir.resolve()
    if not audio_files:
        return {"status": "missing", "file": None, "rel_path": None, "sha256": None, "score": 0.0, "offset_s": 0.0, "candidates": []}
    clip_sig = _decode_audio_f32(clip_path, sample_rate=sample_rate)
    if clip_sig is None:
        return {"status": "missing", "file": None, "rel_path": None, "sha256": None, "score": 0.0, "offset_s": 0.0, "reason": "clip_has_no_audio", "candidates": []}

    candidates: list[dict[str, Any]] = []
    for ap in audio_files:
        sig = _decode_audio_f32(ap, sample_rate=sample_rate)
        if sig is None:
            continue
        score, offset_s = waveform_correlation(clip_sig, sig, sample_rate=sample_rate)
        candidates.append({
            "file": str(ap),
            "rel_path": str(ap.resolve().relative_to(root)),
            "sha256": sha256_file(ap),
            "score": score,
            "offset_s": offset_s,
            "method": "waveform_corr",
        })
    candidates.sort(key=lambda c: c["score"], reverse=True)
    if not candidates or candidates[0]["score"] < min_score:
        return {
            "status": "missing",
            "file": None,
            "rel_path": None,
            "sha256": None,
            "score": candidates[0]["score"] if candidates else 0.0,
            "offset_s": candidates[0]["offset_s"] if candidates else 0.0,
            "candidates": candidates,
        }
    return {"status": "matched", **candidates[0], "candidates": candidates}


def _extract_shot_sample_frames(
    clip: Path,
    cuts: list[float],
    duration_s: float,
    *,
    fracs: tuple[float, ...] = SHOT_SAMPLE_FRACS,
) -> list[dict[str, Any]]:
    """Extract >=3 downsized grayscale frames (20%, 50%, 80%) per shot in ONE sequential pass."""
    import cv2

    cv2.setNumThreads(1)
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    shot_meta = [(i + 1, b0, b1) for i, (b0, b1) in enumerate(zip(bounds, bounds[1:]))]
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        return []
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_idx = (n_frames - 1) if n_frames > 0 else None
        targets: dict[int, list[tuple[int, float]]] = {}
        max_needed = 0
        for sid, b0, b1 in shot_meta:
            span = max(0.0, b1 - b0)
            for fr in fracs:
                ts = max(0.0, min(max(0.0, duration_s - 0.05), b0 + span * fr))
                fidx = max(0, int(round(ts * fps)))
                if max_idx is not None:
                    fidx = min(fidx, max_idx)
                targets.setdefault(fidx, []).append((sid, round(ts, 3)))
                max_needed = max(max_needed, fidx)
        by_sid: dict[int, dict[int, tuple[float, Any, Any]]] = {}
        idx = 0
        while idx <= max_needed:
            if not cap.grab():
                break
            if idx in targets:
                rok, bgr = cap.retrieve()
                if rok and bgr is not None:
                    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                    gray_960, _ = _fit_max_side(gray, 960)
                    thumb_64 = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype("float32")
                    for sid, ts in targets[idx]:
                        by_sid.setdefault(sid, {})[idx] = (ts, gray_960, thumb_64)
            idx += 1
        out: list[dict[str, Any]] = []
        for sid, b0, b1 in shot_meta:
            samples = [by_sid[sid][k] for k in sorted(by_sid.get(sid, {}))]
            if samples:
                out.append({"sid": sid, "start_s": b0, "end_s": b1, "samples": samples})
        return out
    finally:
        cap.release()


def _read_video_frame_gray(path: Path, t_s: float) -> Any:
    import cv2

    cv2.setNumThreads(1)
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return None
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(max(0.0, t_s) * fps))))
        ok, bgr = cap.read()
        if not ok or bgr is None:
            return None
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        gray_960, _ = _fit_max_side(gray, 960)
        return gray_960
    finally:
        cap.release()


def match_sources_for_clip(
    clip: Path,
    cuts: list[float],
    duration_s: float,
    raw_dir: Path,
    *,
    video_sample_fps: float = 1.0,
    min_image_inliers: int = 8,
    min_image_score: float = 0.25,
    l1_hint_thresh: float = 22.0,
    min_audio_score: float = 0.35,
    include_audio: bool = True,
    sample_fracs: tuple[float, ...] = SHOT_SAMPLE_FRACS,
) -> dict[str, Any]:
    """Full recursive V2 source matching (bounded RAM, multi-frame per shot, all matches kept)."""
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    raw_root = Path(raw_dir).resolve()
    discovered = discover_sources(raw_root)
    shots = _extract_shot_sample_frames(clip, cuts, duration_s, fracs=sample_fracs)

    # Per-shot dicts keyed by rel_path so we merge hits across the 3 sampled frames.
    image_hits: dict[int, dict[str, dict[str, Any]]] = {sh["sid"]: {} for sh in shots}
    video_hits: dict[int, dict[str, dict[str, Any]]] = {sh["sid"]: {} for sh in shots}
    video_hints: dict[int, dict[str, dict[str, Any]]] = {sh["sid"]: {} for sh in shots}

    # 1. Pictures: stream ONE picture file at a time (downsized grey <= 960), keep EVERY match per shot!
    for ip in discovered["image"]:
        raw_gray = cv2.imread(str(ip), cv2.IMREAD_GRAYSCALE)
        if raw_gray is None:
            continue
        src_gray, _ = _fit_max_side(raw_gray, 960)
        rel = str(ip.resolve().relative_to(raw_root))
        isha = None
        for sh in shots:
            sid = sh["sid"]
            best_for_shot = None
            seen_times: list[float] = []
            for ts, frm_gray, _thumb in sh["samples"]:
                res = match_image_to_frame(src_gray, frm_gray, min_inliers=min_image_inliers, min_score=min_image_score)
                if res["matched"]:
                    seen_times.append(ts)
                    if best_for_shot is None or res["score"] > best_for_shot["score"]:
                        best_for_shot = res
            if best_for_shot is not None:
                if isha is None:
                    isha = sha256_file(ip)
                image_hits[sid][rel] = {
                    "layer": "image",
                    "status": "matched",
                    "file": str(ip),
                    "rel_path": rel,
                    "sha256": isha,
                    "score": best_for_shot["score"],
                    "inliers": best_for_shot["inliers"],
                    "method": best_for_shot["method"],
                    "bbox_norm": best_for_shot["bbox_norm"],
                    "scale_est": best_for_shot["scale_est"],
                    "seen_at_s": seen_times,
                }

    # 2. Videos: process ONE video file at a time, store ONLY 64x64 gray thumbs (zero full frames in RAM!).
    #    Re-read a single gray frame only for SIFT+RANSAC verification.
    for vp in discovered["video"]:
        v_rel = str(vp.resolve().relative_to(raw_root))
        v_sha = None
        thumbs: list[np.ndarray] = []
        thumb_ts: list[float] = []
        cap = cv2.VideoCapture(str(vp))
        if not cap.isOpened():
            continue
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if not math.isfinite(fps) or fps <= 0.0:
                fps = 30.0
            step = max(1, int(round(fps / max(0.25, video_sample_fps))))
            idx = 0
            while True:
                if not cap.grab():
                    break
                if idx % step == 0:
                    rok, bgr = cap.retrieve()
                    if rok and bgr is not None:
                        small = cv2.resize(bgr, (64, 64), interpolation=cv2.INTER_AREA)
                        thumbs.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
                        thumb_ts.append(idx / fps)
                idx += 1
        finally:
            cap.release()
        if not thumbs:
            continue
        bank = np.stack(thumbs, axis=0).astype(np.float32)

        for sh in shots:
            sid = sh["sid"]
            best_sift = None
            best_l1_pair = None
            for _ts, frm_gray, frm_thumb in sh["samples"]:
                diffs = np.mean(np.abs(bank - frm_thumb), axis=(1, 2))
                best_idx = int(np.argmin(diffs))
                best_diff = float(diffs[best_idx])
                in_s = float(thumb_ts[best_idx])
                if best_l1_pair is None or best_diff < best_l1_pair[0]:
                    best_l1_pair = (best_diff, in_s)
                if best_diff < max(45.0, l1_hint_thresh * 2.0):
                    cand_gray = _read_video_frame_gray(vp, in_s)
                    if cand_gray is not None:
                        fres = match_image_to_frame(cand_gray, frm_gray, min_inliers=min_image_inliers, min_score=min_image_score)
                        if fres["matched"] and (best_sift is None or fres["score"] > best_sift["score"]):
                            best_sift = (fres, in_s, best_diff)
            if best_sift is not None:
                fres, in_s, best_diff = best_sift
                if v_sha is None:
                    v_sha = sha256_file(vp)
                video_hits[sid][v_rel] = {
                    "layer": "video",
                    "status": "matched",
                    "file": str(vp),
                    "rel_path": v_rel,
                    "sha256": v_sha,
                    "score": fres["score"],
                    "inliers": fres["inliers"],
                    "source_in_s": round(in_s, 2),
                    "asset_match_diff": round(best_diff, 2),
                    "method": fres["method"],
                    "bbox_norm": fres["bbox_norm"],
                    "scale_est": fres["scale_est"],
                }
            elif best_l1_pair is not None and best_l1_pair[0] < l1_hint_thresh:
                # Review 1 #2: gray_l1 is ONLY a hint (`status: candidate`), NEVER `matched`,
                # and never carries a SIFT-comparable score!
                best_diff, in_s = best_l1_pair
                if v_sha is None:
                    v_sha = sha256_file(vp)
                video_hints[sid][v_rel] = {
                    "layer": "video",
                    "status": "candidate",
                    "file": str(vp),
                    "rel_path": v_rel,
                    "sha256": v_sha,
                    "score": None,
                    "l1_diff": round(best_diff, 2),
                    "source_in_s": round(in_s, 2),
                    "method": "gray_l1",
                }

    shots_out: list[dict[str, Any]] = []
    for sh in shots:
        sid = sh["sid"]
        layers: list[dict[str, Any]] = []
        layers.extend(sorted(image_hits[sid].values(), key=lambda x: x["score"], reverse=True))
        layers.extend(sorted(video_hits[sid].values(), key=lambda x: x["score"], reverse=True))
        if not layers:
            # No SIFT+RANSAC match: keep any gray_l1 candidate hints separately from matched,
            # and keep an explicit `missing` marker when nothing matched at all.
            layers.extend(sorted(video_hints[sid].values(), key=lambda x: float(x.get("l1_diff") or 999.0)))
            layers.append({
                "layer": "visual",
                "status": "missing",
                "file": None,
                "rel_path": None,
                "sha256": None,
                "score": 0.0,
            })
        shots_out.append({
            "shot_id": f"S{sid:02d}",
            "shot_index": sid,
            "start_s": round(float(sh["start_s"]), 3),
            "end_s": round(float(sh["end_s"]), 3),
            "layers": layers,
        })

    audio_match = (
        match_audio_to_clip(clip, discovered["audio"], raw_root, min_score=min_audio_score)
        if include_audio
        else {"status": "not_measured", "file": None, "rel_path": None, "sha256": None, "score": 0.0, "offset_s": 0.0, "candidates": []}
    )

    return {
        "schema": SCHEMA_VERSION,
        "clip": str(clip),
        "clip_sha256": sha256_file(clip) if clip.is_file() else None,
        "raw_dir": str(raw_root),
        "discovered_counts": {k: len(v) for k, v in discovered.items()},
        "audio_match": audio_match,
        "shots": shots_out,
    }


def missing_shot_ids(source_matches: dict[str, Any] | None) -> list[str]:
    """Return shot_ids (e.g. ['S02', 'S05']) that have zero `matched` picture/video layers."""
    if not isinstance(source_matches, dict):
        return []
    out: list[str] = []
    for shot in source_matches.get("shots") or []:
        layers = shot.get("layers") or []
        has_matched_visual = any(
            ly.get("status") == "matched" and ly.get("layer") in ("image", "video")
            for ly in layers
        )
        if not has_matched_visual:
            out.append(str(shot.get("shot_id") or "?"))
    return out


def _check_rebuild_ready(breakdown_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate that a breakdown directory is ready to pack for an editor rebuild."""
    bd_path = breakdown_dir / "breakdown.json"
    sm_path = breakdown_dir / "source_matches.json"
    brief_path = breakdown_dir / "EDIT-BRIEF.md"

    if not bd_path.is_file():
        raise ValueError(f"rebuild pack refused: missing {bd_path.name}")
    breakdown = json.loads(bd_path.read_text(encoding="utf-8"))

    # 1. Text / OCR must be measured.
    ot_path = breakdown_dir / "onscreen_text.json"
    if ot_path.is_file():
        ot = json.loads(ot_path.read_text(encoding="utf-8"))
        if ot.get("ready_for_rebuild") is False:
            reasons = ", ".join(ot.get("rebuild_blockers") or ["not ready for rebuild"])
            raise ValueError(f"rebuild pack refused: not ready for rebuild ({reasons})")
    if breakdown.get("ready_for_rebuild") is False:
        reasons = ", ".join(breakdown.get("rebuild_blockers") or ["not ready for rebuild"])
        raise ValueError(f"rebuild pack refused: not ready for rebuild ({reasons})")
    measured = set(breakdown.get("measured_parts") or ())
    notes = str(breakdown.get("notes") or "")
    if ("--skip-ocr" in notes) or ("not measured (skipped by --skip-ocr)" in notes):
        raise ValueError("rebuild pack refused: on-screen text was skipped (--skip-ocr)")
    if brief_path.is_file() and "not ready for rebuild" in brief_path.read_text(encoding="utf-8").lower():
        raise ValueError("rebuild pack refused: EDIT-BRIEF.md says not ready for rebuild")
    if "text" not in measured:
        raise ValueError("rebuild pack refused: on-screen text is not measured")

    # 2. Source match list must exist and contain at least one matched picture or video!
    if not sm_path.is_file():
        raise ValueError(f"rebuild pack refused: missing {sm_path.name}")
    source_matches = json.loads(sm_path.read_text(encoding="utf-8"))
    shots = source_matches.get("shots") if isinstance(source_matches, dict) else None
    if not isinstance(shots, list) or not shots:
        raise ValueError("rebuild pack refused: source_matches.json has no shot entries")
    matched_visuals = sum(
        1
        for sh in shots
        for ly in (sh.get("layers") or [])
        if ly.get("status") == "matched" and ly.get("layer") in ("image", "video")
    )
    if matched_visuals == 0:
        raise ValueError("rebuild pack refused: no picture or video source matched any shot")

    return breakdown, source_matches


def build_rebuild_pack(breakdown_dir: Path, pack_dir: Path) -> dict[str, Any]:
    """Build the editor rebuild pack containing brief, breakdown, source_matches.json,
    and every matched source file (SHA-256 verified on copy)."""
    bd_dir = Path(breakdown_dir)
    out_dir = Path(pack_dir)
    breakdown, source_matches = _check_rebuild_ready(bd_dir)

    sources_out = out_dir / "sources"
    sources_out.mkdir(parents=True, exist_ok=True)

    for name in ("EDIT-BRIEF.md", "breakdown.json", "onscreen_text.json", "shot_summary.tsv", "source_matches.json"):
        src = bd_dir / name
        if src.is_file():
            shutil.copy2(src, out_dir / name)

    copied: dict[str, dict[str, Any]] = {}
    missing: list[dict[str, Any]] = []

    def _copy_entry(entry: dict[str, Any], tag: str) -> None:
        if entry.get("status") != "matched" or not entry.get("file"):
            missing.append({"where": tag, "layer": entry.get("layer", "audio"), "status": entry.get("status", "missing")})
            return
        src = Path(entry["file"])
        if not src.is_file():
            missing.append({"where": tag, "layer": entry.get("layer", "audio"), "status": "missing_on_disk", "file": str(src)})
            return
        rel = Path(entry.get("rel_path") or src.name)
        if rel.is_absolute() or ".." in rel.parts:
            rel = Path(src.name)
        dst = sources_out / rel
        if str(rel) not in copied:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            dst_sha = sha256_file(dst)
            if entry.get("sha256") and dst_sha != entry["sha256"]:
                raise ValueError(f"rebuild pack refused: sha256 mismatch copying {src}")
            copied[str(rel)] = {"src": str(src), "dst": str(dst), "sha256": dst_sha, "score": entry.get("score")}

    audio = source_matches.get("audio_match") or {}
    if isinstance(audio, dict):
        _copy_entry(audio, "audio")
    for shot in source_matches.get("shots") or []:
        sid = shot.get("shot_id") or "?"
        for layer in shot.get("layers") or []:
            _copy_entry(layer, sid)

    manifest = {
        "schema": "video_rebuild_pack.v1",
        "clip_id": breakdown.get("clip_id"),
        "source_sha256": breakdown.get("source_sha256"),
        "copied_files": copied,
        "missing": missing,
        "missing_shots": missing_shot_ids(source_matches),
    }
    (out_dir / "pack_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    pm = sub.add_parser("match", help="Recursively match video, image, and audio sources for a clip")
    pm.add_argument("clip", type=Path)
    pm.add_argument("--raw-dir", type=Path, required=True)
    pm.add_argument("--out", type=Path, required=True)
    pm.add_argument("--cuts-json", type=Path, default=None)
    pm.add_argument("--no-audio", action="store_true")

    pp = sub.add_parser("pack", help="Build editor rebuild pack (refuses missing OCR, source list, or zero matches)")
    pp.add_argument("breakdown_dir", type=Path)
    pp.add_argument("--out", type=Path, required=True)

    args = ap.parse_args(argv)
    if args.cmd == "match":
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
        res = match_sources_for_clip(args.clip, cuts, dur_s, args.raw_dir, include_audio=not args.no_audio)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 0
    if args.cmd == "pack":
        try:
            manifest = build_rebuild_pack(args.breakdown_dir, args.out)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps({"ok": True, "copied": len(manifest["copied_files"]), "missing": len(manifest["missing"])}))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
