"""VIDEO-283133 V2 (PR 1): recursive source finder & editor rebuild pack builder.

Searches subfolders of a raw-assets directory for video, image, and audio files:
  - Pictures / frames: SIFT + RANSAC homography/inlier matching (ORB fallback only
    if SIFT is unavailable).
  - Video clips: recursive subfolder scan with SIFT + RANSAC verification and
    64x64 gray L1 fallback for low-texture solid frames.
  - Voice / audio: pure-NumPy FFT normalized waveform cross-correlation (zero
    scipy dependency, ffmpeg -threads 1).

Outputs `source_matches.json` recording per-shot and per-layer `file`, `sha256`,
`score`, or explicit `"status": "missing"`.

`build_rebuild_pack()` refuses loudly if on-screen text was not measured
(`--skip-ocr` / `"not ready for rebuild"`) or if `source_matches.json` is missing.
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


def match_image_to_frame(
    img_bgr,
    frame_bgr,
    *,
    ratio: float = 0.75,
    min_inliers: int = 8,
    min_score: float = 0.25,
    ransac_thresh: float = 5.0,
) -> dict[str, Any]:
    """Match a candidate source image against a video frame using SIFT + RANSAC.

    Returns dict with `matched`, `score` (0..1), `inliers`, `good_matches`,
    `method`, `bbox_norm`, `scale_est`.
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
    good = []
    for pair in raw_matches:
        if len(pair) == 2 and pair[0].distance < ratio * pair[1].distance:
            good.append(pair[0])

    if len(good) < 4:
        return {"matched": False, "score": 0.0, "inliers": 0, "good_matches": len(good), "method": method, "bbox_norm": None, "scale_est": None}

    src_pts = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst_pts = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, ransac_thresh)
    if H is None or mask is None:
        return {"matched": False, "score": 0.0, "inliers": 0, "good_matches": len(good), "method": method, "bbox_norm": None, "scale_est": None}

    inliers = int(mask.ravel().sum())
    inlier_ratio = float(inliers) / float(len(good)) if good else 0.0
    # Combine geometric inlier consistency with inlier count saturation (20+ inliers = full weight).
    count_factor = min(1.0, float(inliers) / 20.0)
    score = round(min(1.0, max(0.0, 0.6 * inlier_ratio + 0.4 * count_factor)), 4)

    bbox_norm = None
    scale_est = None
    try:
        sh, sw = g_src.shape[:2]
        fh, fw = g_frm.shape[:2]
        corners = np.float32([[0, 0], [sw, 0], [sw, sh], [0, sh]]).reshape(-1, 1, 2)
        proj = cv2.perspectiveTransform(corners, H).reshape(-1, 2)
        xs = proj[:, 0] / max(1.0, float(fw))
        ys = proj[:, 1] / max(1.0, float(fh))
        bbox_norm = [round(float(xs.min()), 4), round(float(ys.min()), 4), round(float(xs.max()), 4), round(float(ys.max()), 4)]
        # Estimate isotropic scale from homography top-left 2x2 determinant (corrected for resize factors).
        det_h = abs(float(H[0, 0] * H[1, 1] - H[0, 1] * H[1, 0]))
        if det_h > 0 and s_src > 0 and s_frm > 0:
            scale_est = round(math.sqrt(det_h) * (s_src / s_frm), 4)
    except Exception:
        pass

    matched = inliers >= min_inliers and score >= min_score
    return {
        "matched": matched,
        "score": score,
        "inliers": inliers,
        "good_matches": len(good),
        "method": method,
        "bbox_norm": bbox_norm,
        "scale_est": scale_est,
    }


def _decode_audio_f32(path: Path, *, sample_rate: int = 16000) -> Any:
    """Decode audio track to mono float32 PCM via ffmpeg -threads 1 (returns 1D numpy array or None)."""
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
    """Pure-NumPy FFT normalized cross-correlation between two mono signals.

    Returns `(max_corr, offset_s)` where `offset_s > 0` means `sig_b` starts later
    inside `sig_a`. `max_corr` is in `[0.0, 1.0]` (absolute peak normalized by energy
    of the overlapping window, clamped at 1.0).
    """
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

    # Zero-pad to power-of-2 >= len(a) + len(b) - 1 for exact linear correlation.
    n_total = a.size + b.size - 1
    n_fft = 1 << (n_total - 1).bit_length()
    fa = np.fft.rfft(a, n=n_fft)
    fb = np.fft.rfft(b, n=n_fft)
    corr = np.fft.irfft(fa * np.conj(fb), n=n_fft)

    # Rearrange into lag order: lag in [-(len(b)-1), +(len(a)-1)].
    lags_pos = corr[:a.size]
    lags_neg = corr[n_fft - (b.size - 1):]
    full = np.concatenate([lags_neg, lags_pos])
    peak_idx = int(np.argmax(full))
    peak_val = float(full[peak_idx])
    lag = peak_idx - (b.size - 1)

    # Normalize by exact overlap energy (handles shorter voice takes inside a longer clip cleanly).
    if lag >= 0:
        a_ov = a[lag:lag + min(a.size - lag, b.size)]
        b_ov = b[:a_ov.size]
    else:
        b_ov = b[-lag:-lag + min(b.size + lag, a.size)]
        a_ov = a[:b_ov.size]
    if a_ov.size < min(a.size, b.size) // 4:
        # Fallback to global norm so tiny edge overlaps never score 1.0 spuriously.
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
    best = candidates[0]
    return {"status": "matched", **best, "candidates": candidates}


def _extract_shot_mid_frames(clip: Path, cuts: list[float], duration_s: float) -> list[tuple[int, float, float, Any]]:
    import cv2

    cv2.setNumThreads(1)
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    shots = [(i + 1, b0, b1, 0.5 * (b0 + b1)) for i, (b0, b1) in enumerate(zip(bounds, bounds[1:]))]
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        return []
    out: list[tuple[int, float, float, Any]] = []
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_idx = (n_frames - 1) if n_frames > 0 else None
        targets: dict[int, list[tuple[int, float, float]]] = {}
        max_needed = 0
        for sid, b0, b1, mid in shots:
            ts = max(0.0, min(max(0.0, duration_s - 0.05), mid))
            fidx = max(0, int(round(ts * fps)))
            if max_idx is not None:
                fidx = min(fidx, max_idx)
            targets.setdefault(fidx, []).append((sid, b0, b1))
            max_needed = max(max_needed, fidx)
        frames_by_sid: dict[int, tuple[float, float, Any]] = {}
        idx = 0
        while idx <= max_needed:
            if not cap.grab():
                break
            if idx in targets:
                rok, bgr = cap.retrieve()
                if rok and bgr is not None:
                    for sid, b0, b1 in targets[idx]:
                        frames_by_sid[sid] = (b0, b1, bgr.copy())
            idx += 1
        for sid, b0, b1, _mid in shots:
            if sid in frames_by_sid:
                out.append((sid, b0, b1, frames_by_sid[sid][2]))
    finally:
        cap.release()
    return out


def match_sources_for_clip(
    clip: Path,
    cuts: list[float],
    duration_s: float,
    raw_dir: Path,
    *,
    video_sample_fps: float = 1.0,
    min_image_inliers: int = 8,
    min_image_score: float = 0.25,
    l1_thresh: float = 22.0,
    min_audio_score: float = 0.35,
    include_audio: bool = True,
) -> dict[str, Any]:
    """Full recursive V2 source matching (video + image + audio) for a clip."""
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    raw_root = Path(raw_dir).resolve()
    discovered = discover_sources(raw_root)
    shot_frames = _extract_shot_mid_frames(clip, cuts, duration_s)

    # Pre-load image candidates (with sha256 cached once).
    image_items = []
    for ip in discovered["image"]:
        bgr = cv2.imread(str(ip))
        if bgr is not None:
            image_items.append((ip, str(ip.resolve().relative_to(raw_root)), sha256_file(ip), bgr))

    # Index video candidates across subfolders (thumb + sha256 cached once).
    video_thumbs: list[Any] = []
    video_meta: list[tuple[Path, str, str, float, Any]] = []
    for vp in discovered["video"]:
        v_sha = sha256_file(vp)
        v_rel = str(vp.resolve().relative_to(raw_root))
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
                        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                        video_thumbs.append(gray)
                        video_meta.append((vp, v_rel, v_sha, idx / fps, bgr))
                idx += 1
        finally:
            cap.release()
    video_bank = np.stack(video_thumbs, axis=0).astype(np.float32) if video_thumbs else None

    shots_out: list[dict[str, Any]] = []
    for sid, b0, b1, frame_bgr in shot_frames:
        layers: list[dict[str, Any]] = []

        # 1. Image matching (SIFT + RANSAC)
        best_img = None
        for ip, rel, isha, ibgr in image_items:
            res = match_image_to_frame(ibgr, frame_bgr, min_inliers=min_image_inliers, min_score=min_image_score)
            if res["matched"] and (best_img is None or res["score"] > best_img["score"]):
                best_img = {
                    "layer": "image",
                    "status": "matched",
                    "file": str(ip),
                    "rel_path": rel,
                    "sha256": isha,
                    "score": res["score"],
                    "inliers": res["inliers"],
                    "method": res["method"],
                    "bbox_norm": res["bbox_norm"],
                    "scale_est": res["scale_est"],
                }
        if best_img is not None:
            layers.append(best_img)

        # 2. Video matching (SIFT + RANSAC verified on top L1 candidates, L1 fallback for flat shots)
        best_vid = None
        if video_bank is not None:
            small_f = cv2.resize(frame_bgr, (64, 64), interpolation=cv2.INTER_AREA)
            gray_f = cv2.cvtColor(small_f, cv2.COLOR_BGR2GRAY).astype(np.float32)
            diffs = np.mean(np.abs(video_bank - gray_f), axis=(1, 2))
            best_idx = int(np.argmin(diffs))
            best_diff = float(diffs[best_idx])
            vp, v_rel, v_sha, in_s, vbgr = video_meta[best_idx]
            feat_res = match_image_to_frame(vbgr, frame_bgr, min_inliers=min_image_inliers, min_score=min_image_score)
            if feat_res["matched"]:
                best_vid = {
                    "layer": "video",
                    "status": "matched",
                    "file": str(vp),
                    "rel_path": v_rel,
                    "sha256": v_sha,
                    "score": feat_res["score"],
                    "inliers": feat_res["inliers"],
                    "source_in_s": round(in_s, 2),
                    "asset_match_diff": round(best_diff, 2),
                    "method": feat_res["method"],
                }
            elif best_diff < l1_thresh:
                best_vid = {
                    "layer": "video",
                    "status": "matched",
                    "file": str(vp),
                    "rel_path": v_rel,
                    "sha256": v_sha,
                    "score": round(max(0.0, min(1.0, 1.0 - (best_diff / 255.0))), 4),
                    "source_in_s": round(in_s, 2),
                    "asset_match_diff": round(best_diff, 2),
                    "method": "gray_l1",
                }
        if best_vid is not None:
            layers.append(best_vid)

        if not layers:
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
            "start_s": round(float(b0), 3),
            "end_s": round(float(b1), 3),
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


def _check_rebuild_ready(breakdown_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate that a breakdown directory is ready to pack for an editor rebuild.
    Raises ValueError with explicit reasons if text was skipped or source_matches.json is missing."""
    bd_path = breakdown_dir / "breakdown.json"
    sm_path = breakdown_dir / "source_matches.json"
    brief_path = breakdown_dir / "EDIT-BRIEF.md"

    if not bd_path.is_file():
        raise ValueError(f"rebuild pack refused: missing {bd_path.name}")
    breakdown = json.loads(bd_path.read_text(encoding="utf-8"))

    # 1. Text / OCR must be measured (never --skip-ocr / not ready for rebuild).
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

    # 2. Source match list must exist and contain shots.
    if not sm_path.is_file():
        raise ValueError(f"rebuild pack refused: missing {sm_path.name}")
    source_matches = json.loads(sm_path.read_text(encoding="utf-8"))
    if not isinstance(source_matches, dict) or not isinstance(source_matches.get("shots"), list) or not source_matches["shots"]:
        raise ValueError("rebuild pack refused: source_matches.json has no shot entries")

    return breakdown, source_matches


def build_rebuild_pack(breakdown_dir: Path, pack_dir: Path) -> dict[str, Any]:
    """Build the editor rebuild pack containing brief, breakdown, source_matches.json,
    and every matched source file (SHA-256 verified on copy). Refuses if text or source
    match list is missing."""
    bd_dir = Path(breakdown_dir)
    out_dir = Path(pack_dir)
    breakdown, source_matches = _check_rebuild_ready(bd_dir)

    sources_out = out_dir / "sources"
    sources_out.mkdir(parents=True, exist_ok=True)

    # Copy core metadata files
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

    pp = sub.add_parser("pack", help="Build editor rebuild pack (refuses missing OCR or source_matches.json)")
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
