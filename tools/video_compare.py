#!/usr/bin/env python3
"""R2: Frame-by-frame ORIG vs REBUILD video comparison tool ($0 cash, offline CPU).

Produces:
  - compare.json: probes, duration/fps/frame diff, cut timing alignment (frames @ 30fps),
    per-second & per-shot visual similarity, upper/middle/lower-third band breakdown,
    audio loudness LUFS + per-second RMS envelope diff (missing/extra bursts), worst moments.
  - COMPARE-REPORT.md: concise human/CEO summary with exact timestamps and frame numbers.
  - sheets/side_by_side_overview.jpg: shot midpoints (ORIG | REBUILD | ABS-DIFF HEATMAP)
    with timestamp, F<frame#>, and faint 10%-90% left-edge ruler.
  - sheets/worst_moments_strips.jpg: frame-by-frame (+/-0.5s) ORIG vs REBUILD strips at
    the top worst diff moments for fast CEO eye inspection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib import video_compare_checks as vcc  # noqa: E402


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_video(path: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-show_entries", "format=duration:stream=index,codec_type,width,height,r_frame_rate,avg_frame_rate,nb_frames",
            "-of", "json", str(path),
        ],
        text=True,
    )
    info = json.loads(raw)
    streams = info.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not vstream:
        raise RuntimeError(f"no video stream found in {path}")
    fr = vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "30/1"
    num, den = (int(x) for x in fr.split("/")) if "/" in fr else (int(fr), 1)
    fps = (num / den) if den else 30.0
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    nb_raw = vstream.get("nb_frames")
    frame_count = int(nb_raw) if (nb_raw is not None and str(nb_raw).isdigit()) else int(round(dur * fps))
    return {
        "path": str(path),
        "duration_s": round(dur, 4),
        "fps": round(fps, 3),
        "frame_count": frame_count,
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "source_sha256": _sha256_file(path),
    }


def _load_cuts_json(path: Path | None, clip_id: str = "") -> list[float] | None:
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return sorted(float(x) for x in data)
    if isinstance(data, dict):
        if "cuts" in data and isinstance(data["cuts"], list):
            return sorted(float(x) for x in data["cuts"])
        if "results" in data and isinstance(data["results"], list):
            hit = next((r for r in data["results"] if str(r.get("clip_id") or "") == clip_id), None)
            if hit is None and data["results"]:
                hit = data["results"][0]
            if hit and isinstance(hit.get("cuts"), list):
                return sorted(float(x) for x in hit["cuts"])
    raise ValueError(f"unrecognized cuts JSON format: {path}")


def detect_hard_cuts_fast(video: Path, *, max_s: float | None = None, thresh: float = 28.0, min_gap_s: float = 0.25) -> list[float]:
    """Fast single-pass low-res hard-cut detector at native fps (zero heavy torch dependency)."""
    import cv2

    cv2.setNumThreads(1)
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video: {video}")
    cuts: list[float] = []
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        min_gap_frames = max(1, int(round(min_gap_s * fps)))
        prev: np.ndarray | None = None
        last_cut_idx = -min_gap_frames
        idx = 0
        while True:
            ok, fr = cap.read()
            if not ok:
                break
            t = idx / fps
            if max_s is not None and t > max_s:
                break
            small = cv2.resize(fr, (96, 160), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
            if prev is not None:
                diff = float(np.mean(np.abs(gray - prev)))
                if diff >= thresh and (idx - last_cut_idx) >= min_gap_frames:
                    cuts.append(round(t, 3))
                    last_cut_idx = idx
            prev = gray
            idx += 1
    finally:
        cap.release()
    return cuts


def align_cuts(
    orig_cuts: list[float],
    rebuild_cuts: list[float],
    *,
    tol_s: float = 0.5,
    ref_fps: float = 30.0,
) -> dict[str, Any]:
    """Match original cuts to rebuild cuts within tol_s, reporting offsets in frames."""
    o_sorted = sorted(float(x) for x in orig_cuts)
    r_sorted = sorted(float(x) for x in rebuild_cuts)
    used_r: set[int] = set()
    matched: list[dict[str, Any]] = []
    missed: list[float] = []
    for oc in o_sorted:
        best_j = -1
        best_d = tol_s + 1e-9
        for j, rc in enumerate(r_sorted):
            if j in used_r:
                continue
            d = abs(rc - oc)
            if d < best_d:
                best_d = d
                best_j = j
        if best_j >= 0:
            used_r.add(best_j)
            off_s = r_sorted[best_j] - oc
            matched.append({
                "orig_s": round(oc, 3),
                "rebuild_s": round(r_sorted[best_j], 3),
                "offset_s": round(off_s, 4),
                "offset_frames": round(off_s * ref_fps, 2),
            })
        else:
            missed.append(round(oc, 3))
    extra = [round(r_sorted[j], 3) for j in range(len(r_sorted)) if j not in used_r]
    abs_frames = [abs(m["offset_frames"]) for m in matched]
    signed_frames = [m["offset_frames"] for m in matched]
    return {
        "ref_fps": ref_fps,
        "tol_s": tol_s,
        "orig_count": len(o_sorted),
        "rebuild_count": len(r_sorted),
        "matched_count": len(matched),
        "matched": matched,
        "missed_orig_cuts": missed,
        "extra_rebuild_cuts": extra,
        "median_offset_frames": round(float(np.median(signed_frames)), 2) if signed_frames else None,
        "mean_abs_offset_frames": round(float(np.mean(abs_frames)), 2) if abs_frames else None,
        "max_abs_offset_frames": round(float(max(abs_frames)), 2) if abs_frames else None,
    }


def _safe_pearson(a: np.ndarray, b: np.ndarray) -> float:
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


def _read_exact(stream: Any, nbytes: int) -> bytes:
    buf = bytearray()
    while len(buf) < nbytes:
        chunk = stream.read(nbytes - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _open_ffmpeg_raw_pipe(path: Path, *, fps: float, tw: int, th: int) -> subprocess.Popen:
    return subprocess.Popen(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(path),
            "-vf", f"fps={fps:.4f},scale={tw}:{th}:flags=area",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


def _stream_pair_metrics(
    orig: Path,
    rebuild: Path,
    *,
    stream_fps: float = 30.0,
    sample_fps: float = 10.0,
    tw: int = 180,
    th: int = 320,
    chunk_frames: int = 64,
    detect_cuts: bool = True,
    cut_thresh: float = 28.0,
    min_gap_s: float = 0.25,
    profile: str = "same_source",
) -> tuple[list[dict[str, Any]], list[float], list[float], list[np.ndarray], list[np.ndarray]]:
    """Lockstep two-pipe ffmpeg streaming pass in float32 chunks (<150 MB RSS).

    Detects hard cuts with ONE detector & settings on both sides at stream_fps,
    computes visual/band/edge/tile-SSIM/text-region metrics at sample_fps, and
    keeps compact 90x160 uint8 grayscale frames for per-shot fast/slow motion checks.
    """
    frame_bytes = tw * th * 3
    stride = max(1, int(round(stream_fps / max(0.5, sample_fps))))
    min_gap_frames = max(1, int(round(min_gap_s * stream_fps)))
    last_o_cut = -min_gap_frames
    last_r_cut = -min_gap_frames
    prev_o_gray: np.ndarray | None = None
    prev_r_gray: np.ndarray | None = None
    o_cuts: list[float] = []
    r_cuts: list[float] = []
    per_sample: list[dict[str, Any]] = []
    o_motion_grays: list[np.ndarray] = []
    r_motion_grays: list[np.ndarray] = []

    p_o = _open_ffmpeg_raw_pipe(orig, fps=stream_fps, tw=tw, th=th)
    p_r = _open_ffmpeg_raw_pipe(rebuild, fps=stream_fps, tw=tw, th=th)
    fidx = 0
    try:
        assert p_o.stdout is not None and p_r.stdout is not None
        batch_bytes = frame_bytes * max(1, chunk_frames)
        while True:
            raw_o = _read_exact(p_o.stdout, batch_bytes)
            raw_r = _read_exact(p_r.stdout, batch_bytes)
            n_o = len(raw_o) // frame_bytes
            n_r = len(raw_r) // frame_bytes
            n = min(n_o, n_r)
            if n == 0:
                break
            o_chunk = np.frombuffer(raw_o, dtype=np.uint8, count=n * frame_bytes).reshape(n, th, tw, 3)
            r_chunk = np.frombuffer(raw_r, dtype=np.uint8, count=n * frame_bytes).reshape(n, th, tw, 3)
            for i in range(n):
                idx = fidx + i
                t_s = idx / stream_fps
                ofr = o_chunk[i]
                rfr = r_chunk[i]
                if detect_cuts:
                    og_cut = (
                        0.299 * ofr[::2, ::2, 0].astype(np.float32)
                        + 0.587 * ofr[::2, ::2, 1].astype(np.float32)
                        + 0.114 * ofr[::2, ::2, 2].astype(np.float32)
                    )
                    rg_cut = (
                        0.299 * rfr[::2, ::2, 0].astype(np.float32)
                        + 0.587 * rfr[::2, ::2, 1].astype(np.float32)
                        + 0.114 * rfr[::2, ::2, 2].astype(np.float32)
                    )
                    if prev_o_gray is not None and (idx - last_o_cut) >= min_gap_frames:
                        if float(np.mean(np.abs(og_cut - prev_o_gray))) >= cut_thresh:
                            o_cuts.append(round(t_s, 3))
                            last_o_cut = idx
                    if prev_r_gray is not None and (idx - last_r_cut) >= min_gap_frames:
                        if float(np.mean(np.abs(rg_cut - prev_r_gray))) >= cut_thresh:
                            r_cuts.append(round(t_s, 3))
                            last_r_cut = idx
                    prev_o_gray = og_cut
                    prev_r_gray = rg_cut
                if idx % stride == 0:
                    m, og_full, rg_full = _frame_metrics_full(
                        ofr, rfr,
                        check_text=(profile == "same_source" and len(per_sample) % 2 == 0),
                        profile=profile,
                    )
                    m["t_s"] = round(t_s, 3)
                    m["frame_30fps"] = int(round(t_s * 30.0))
                    per_sample.append(m)
                    o_motion_grays.append(og_full[::2, ::2].clip(0, 255).astype(np.uint8))
                    r_motion_grays.append(rg_full[::2, ::2].clip(0, 255).astype(np.uint8))
            fidx += n
    finally:
        for p in (p_o, p_r):
            try:
                if p.stdout is not None:
                    p.stdout.close()
                p.terminate()
                p.wait(timeout=5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
    return per_sample, o_cuts, r_cuts, o_motion_grays, r_motion_grays


def _frame_metrics_full(
    orig_rgb: np.ndarray,
    reb_rgb: np.ndarray,
    *,
    check_text: bool = False,
    profile: str = "same_source",
) -> tuple[dict[str, Any], np.ndarray, np.ndarray]:
    diff = np.abs(orig_rgb.astype(np.float32) - reb_rgb.astype(np.float32))
    l1 = float(diff.mean() / 255.0)
    h = orig_rgb.shape[0]
    y1, y2 = h // 3, (2 * h) // 3
    up = float(diff[:y1].mean() / 255.0) if y1 > 0 else l1
    mid = float(diff[y1:y2].mean() / 255.0) if y2 > y1 else l1
    low = float(diff[y2:].mean() / 255.0) if h > y2 else l1
    bands = {"upper": up, "middle": mid, "lower": low}
    dom = max(bands, key=bands.get)

    of = orig_rgb.astype(np.float32)
    rf = reb_rgb.astype(np.float32)
    og = 0.299 * of[:, :, 0] + 0.587 * of[:, :, 1] + 0.114 * of[:, :, 2]
    rg = 0.299 * rf[:, :, 0] + 0.587 * rf[:, :, 1] + 0.114 * rf[:, :, 2]
    luma_corr = _safe_pearson(og, rg)

    oe = np.abs(og[:-1, 1:] - og[:-1, :-1]) + np.abs(og[1:, :-1] - og[:-1, :-1])
    re_ = np.abs(rg[:-1, 1:] - rg[:-1, :-1]) + np.abs(rg[1:, :-1] - rg[:-1, :-1])
    edge_corr = _safe_pearson(oe, re_)
    tile = vcc.content_tile_structure(og, rg)
    text = vcc.check_text_regions_frame(og, rg, profile=profile) if check_text else None
    metrics = {
        "l1_diff": l1,
        "similarity_pct": 100.0 * (1.0 - l1),
        "upper_diff": up,
        "middle_diff": mid,
        "lower_diff": low,
        "dominant_band": dom,
        "luma_corr": luma_corr,
        "edge_corr": edge_corr,
        "content_tile_count": tile["content_tile_count"],
        "tile_ssim_mean": tile["tile_ssim_mean"],
        "tile_ssim_p10": tile["tile_ssim_p10"],
        "tile_edge_corr": tile["tile_edge_corr"],
        "text_status": text["status"] if text is not None else None,
        "text_orig_boxes": text["orig_boxes"] if text is not None else None,
        "text_missing_boxes": text["missing_boxes"] if text is not None else None,
    }
    return metrics, og, rg


def _read_shot_window_grays(
    orig: Path,
    rebuild: Path,
    s0: float,
    s1: float,
    *,
    stream_fps: float = 30.0,
    tw: int = 90,
    th: int = 160,
    max_frames: int = 30,
) -> tuple[list[float], list[np.ndarray], list[np.ndarray]]:
    """Re-sample a short shot window at stream_fps when sample_fps yielded < 2 frames."""
    dur = max(0.05, min(1.0, float(s1) - float(s0)))
    frame_bytes = tw * th
    def _grab(path: Path) -> list[np.ndarray]:
        res = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
                "-protocol_whitelist", "file,pipe", "-ss", f"{max(0.0, s0):.4f}", "-t", f"{dur:.4f}",
                "-i", str(path), "-vf", f"fps={stream_fps:.4f},scale={tw}:{th}:flags=area",
                "-frames:v", str(max_frames), "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
            ],
            capture_output=True, check=False,
        )
        if res.returncode != 0 or not res.stdout:
            return []
        n = len(res.stdout) // frame_bytes
        if n <= 0:
            return []
        arr = np.frombuffer(res.stdout, dtype=np.uint8, count=n * frame_bytes).reshape(n, th, tw)
        return [arr[i].copy() for i in range(n)]

    og = _grab(orig)
    rg = _grab(rebuild)
    n = min(len(og), len(rg))
    ts = [round(s0 + i / max(1.0, stream_fps), 4) for i in range(n)]
    return ts, og[:n], rg[:n]


def _frame_metrics(orig_rgb: np.ndarray, reb_rgb: np.ndarray) -> dict[str, Any]:
    m, _, _ = _frame_metrics_full(orig_rgb, reb_rgb, check_text=False)
    return m


def _read_sampled_frames(video: Path, sample_times: list[float], tw: int, th: int) -> list[np.ndarray]:
    """Read target timestamps sequentially in ONE OpenCV decode pass (cv2.setNumThreads(1))."""
    import cv2

    cv2.setNumThreads(1)
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video: {video}")
    out: list[np.ndarray] = []
    blank = np.zeros((th, tw, 3), dtype=np.uint8)
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_idx = (n_frames - 1) if n_frames > 0 else None

        targets: dict[int, list[int]] = {}
        max_needed = 0
        for pos, ts in enumerate(sample_times):
            fidx = max(0, int(round(ts * fps)))
            if max_idx is not None:
                fidx = min(fidx, max_idx)
            targets.setdefault(fidx, []).append(pos)
            max_needed = max(max_needed, fidx)

        grabbed: dict[int, np.ndarray] = {}
        last_rgb: np.ndarray | None = None
        idx = 0
        while idx <= max_needed:
            ok = cap.grab()
            if not ok:
                break
            if idx in targets or idx == 0:
                rok, bgr = cap.retrieve()
                if rok and bgr is not None:
                    small = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
                    rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                    last_rgb = rgb
                    for pos in targets.get(idx, ()):
                        grabbed[pos] = rgb
            idx += 1
        for pos in range(len(sample_times)):
            out.append(grabbed.get(pos, last_rgb if last_rgb is not None else blank))
    finally:
        cap.release()
    return out


def _audio_lufs_and_rms(video: Path) -> tuple[float | None, list[float]]:
    eb = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    m = re.search(r"I:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*LUFS", eb.stderr or "")
    lufs = float(m.group(1)) if m else None

    pcm = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(video),
            "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
        ],
        capture_output=True, check=False,
    ).stdout
    if len(pcm) < 3200:
        return lufs, []
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    sr = 16000
    n_sec = max(1, int(math.ceil(len(samples) / sr)))
    rms_db: list[float] = []
    for s in range(n_sec):
        seg = samples[s * sr : (s + 1) * sr]
        if seg.size == 0:
            rms_db.append(-80.0)
            continue
        rms = float(np.sqrt(np.mean(seg ** 2)))
        rms_db.append(round(20.0 * math.log10(max(rms, 1e-4)), 2))
    return lufs, rms_db


def _compare_audio(orig: Path, rebuild: Path, orig_has_audio: bool, reb_has_audio: bool, *, burst_db_thresh: float = 10.0) -> dict[str, Any]:
    if not orig_has_audio and not reb_has_audio:
        return {
            "status": "not_present_both",
            "orig_lufs": "not measured",
            "rebuild_lufs": "not measured",
            "lufs_diff": "not measured",
            "waveform_corr": None,
            "best_lag_s": None,
            "best_lag_frames_30fps": None,
            "missing_bursts": [],
            "extra_bursts": [],
            "per_second": [],
        }
    if orig_has_audio and not reb_has_audio:
        return {
            "status": "missing_rebuild_audio",
            "orig_lufs": "not measured",
            "rebuild_lufs": "not measured",
            "lufs_diff": "not measured",
            "waveform_corr": 0.0,
            "best_lag_s": None,
            "best_lag_frames_30fps": None,
            "missing_bursts": [],
            "extra_bursts": [],
            "per_second": [],
        }
    if not orig_has_audio and reb_has_audio:
        return {
            "status": "extra_rebuild_audio",
            "orig_lufs": "not measured",
            "rebuild_lufs": "not measured",
            "lufs_diff": "not measured",
            "waveform_corr": 0.0,
            "best_lag_s": None,
            "best_lag_frames_30fps": None,
            "missing_bursts": [],
            "extra_bursts": [],
            "per_second": [],
        }
    ol, o_db = _audio_lufs_and_rms(orig)
    rl, r_db = _audio_lufs_and_rms(rebuild)
    o_pcm, o_ok, o_err = vcc.extract_pcm_mono_checked(orig, sample_rate=8000)
    r_pcm, r_ok, r_err = vcc.extract_pcm_mono_checked(rebuild, sample_rate=8000)
    if not o_ok or not r_ok:
        return {
            "status": "not_measured",
            "error": f"orig={o_err or 'ok'};rebuild={r_err or 'ok'}",
            "orig_lufs": round(ol, 2) if ol is not None else "not measured",
            "rebuild_lufs": round(rl, 2) if rl is not None else "not measured",
            "lufs_diff": "not measured",
            "waveform_corr": None,
            "best_lag_s": None,
            "best_lag_frames_30fps": None,
            "speech_timing": {"status": "not_measured", "start_diff_s": None, "end_diff_s": None, "overlap": None},
            "missing_bursts": [],
            "extra_bursts": [],
            "per_second": [],
        }
    wf = vcc.waveform_best_corr(o_pcm, r_pcm, sample_rate=8000, max_lag_s=2.0)
    speech = vcc.speech_timing_comparison(o_pcm, r_pcm, sample_rate=8000)

    n = max(len(o_db), len(r_db))
    per_sec = []
    missing_bursts = []
    extra_bursts = []
    abs_diffs = []
    for t in range(n):
        ov = o_db[t] if t < len(o_db) else -80.0
        rv = r_db[t] if t < len(r_db) else -80.0
        df = round(rv - ov, 2)
        abs_diffs.append(abs(df))
        per_sec.append({"t_s": t, "orig_db": ov, "rebuild_db": rv, "diff_db": df})
        if ov > -35.0 and df <= -burst_db_thresh:
            missing_bursts.append({"t_s": t, "orig_db": ov, "rebuild_db": rv, "diff_db": df})
        elif rv > -35.0 and df >= burst_db_thresh:
            extra_bursts.append({"t_s": t, "orig_db": ov, "rebuild_db": rv, "diff_db": df})

    if wf["status"] == "not_measured":
        status = "not_measured"
    elif wf["orig_rms"] >= 1e-3 and wf["reb_rms"] < 1e-4:
        status = "silent_rebuild_audio"
    elif wf["orig_rms"] < 1e-4 and wf["reb_rms"] < 1e-4:
        status = "silent_both"
    else:
        status = "measured"

    return {
        "status": status,
        "orig_lufs": round(ol, 2) if ol is not None else "not measured",
        "rebuild_lufs": round(rl, 2) if rl is not None else "not measured",
        "lufs_diff": round(rl - ol, 2) if (ol is not None and rl is not None) else "not measured",
        "waveform_corr": wf["waveform_corr"] if status != "silent_both" else 1.0,
        "best_lag_s": wf["best_lag_s"],
        "best_lag_frames_30fps": round(wf["best_lag_s"] * 30.0, 2) if wf["best_lag_s"] is not None else None,
        "speech_timing": speech,
        "orig_rms": wf["orig_rms"],
        "reb_rms": wf["reb_rms"],
        "mean_abs_db_diff": round(float(np.mean(abs_diffs)), 2) if abs_diffs else 0.0,
        "max_abs_db_diff": round(float(max(abs_diffs)), 2) if abs_diffs else 0.0,
        "missing_bursts": missing_bursts,
        "extra_bursts": extra_bursts,
        "per_second": per_sec,
    }


def _draw_left_ruler(img: Any) -> Any:
    from PIL import Image, ImageDraw, ImageFont

    base = img.convert("RGBA")
    w, h = base.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dr = ImageDraw.Draw(overlay)
    fnt = ImageFont.load_default()
    color = (215, 220, 225, 115)
    for pct in range(10, 100, 10):
        y = int(round(h * pct / 100.0))
        dr.line([(0, y), (12, y)], fill=color, width=1)
        dr.text((14, max(0, min(h - 10, y - 5))), str(pct), fill=color, font=fnt)
    return Image.alpha_composite(base, overlay).convert("RGB")


def _heatmap_rgb(orig_rgb: np.ndarray, reb_rgb: np.ndarray) -> np.ndarray:
    import cv2

    d = np.mean(np.abs(orig_rgb.astype(np.float32) - reb_rgb.astype(np.float32)), axis=2)
    amp = np.clip(d * 3.0, 0, 255).astype(np.uint8)
    bgr = cv2.applyColorMap(amp, cv2.COLORMAP_INFERNO)
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def _render_overview_sheet(
    orig_frames: list[np.ndarray],
    reb_frames: list[np.ndarray],
    per_shot: list[dict[str, Any]],
    mids: list[float],
    out_path: Path,
    *,
    tw: int = 216,
    th: int = 384,
) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    shots = per_shot[:40]
    fnt = ImageFont.load_default()
    pad, lbl_h = 8, 22
    cols = 3  # ORIG | REBUILD | HEATMAP
    row_w = cols * tw + (cols - 1) * pad
    row_h = lbl_h + th + pad
    canvas = Image.new("RGB", (row_w + 2 * pad, len(shots) * (row_h + pad) + pad), (18, 18, 22))
    dr = ImageDraw.Draw(canvas)
    for i, (sh, ofr, rfr) in enumerate(zip(shots, orig_frames, reb_frames)):
        oy = pad + i * (row_h + pad)
        t_mid = mids[i]
        fr30 = int(round(t_mid * 30.0))
        dr.text(
            (pad + 2, oy + 4),
            f"S{sh['shot']:02d} {sh['start_s']:.2f}-{sh['end_s']:.2f}s mid={t_mid:.2f}s (F{fr30}) sim={sh['similarity_pct']:.1f}% dom={sh['dominant_band']} [ORIG | REBUILD | DIFF]",
            fill=(255, 225, 110), font=fnt,
        )
        o_im = _draw_left_ruler(Image.fromarray(ofr))
        r_im = Image.fromarray(rfr)
        h_im = Image.fromarray(_heatmap_rgb(ofr, rfr))
        canvas.paste(o_im, (pad, oy + lbl_h))
        canvas.paste(r_im, (pad + tw + pad, oy + lbl_h))
        canvas.paste(h_im, (pad + 2 * (tw + pad), oy + lbl_h))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, quality=85)
    return out_path


def _render_worst_strips_sheet(
    o_all: list[np.ndarray],
    r_all: list[np.ndarray],
    worst_moments: list[dict[str, Any]],
    all_ts: list[float],
    slices: list[tuple[int, int]],
    offsets: list[float],
    out_path: Path,
    *,
    tw: int = 126,
    th: int = 224,
) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    moments = worst_moments[:8]
    if not moments:
        im = Image.new("RGB", (640, 120), (18, 18, 22))
        ImageDraw.Draw(im).text((16, 48), "No worst moments recorded", fill=(220, 220, 220))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        im.save(out_path, quality=85)
        return out_path

    fnt = ImageFont.load_default()
    pad, lbl_h = 6, 20
    n_cols = len(offsets)
    strip_w = n_cols * (tw + pad) + pad
    strip_h = lbl_h + th * 2 + pad * 2 + 14
    canvas = Image.new("RGB", (strip_w, len(moments) * (strip_h + pad) + pad), (18, 18, 22))
    dr = ImageDraw.Draw(canvas)
    peak_col = n_cols // 2
    for mi, (wm, (s0, s1)) in enumerate(zip(moments, slices)):
        oy = pad + mi * (strip_h + pad)
        reason_tag = f" fail={','.join(wm['failed_checks'])}" if wm.get("failed_checks") else ""
        dr.text(
            (pad, oy + 2),
            f"#{mi + 1} WORST t={wm['t_s']:.2f}s (F{wm['frame_30fps']}) sim={wm['similarity_pct']:.1f}% band={wm['dominant_band']}{reason_tag} (top=ORIG, bottom=REBUILD)",
            fill=(255, 190, 90), font=fnt,
        )
        for col, (idx, off) in enumerate(zip(range(s0, s1), offsets)):
            ox = pad + col * (tw + pad)
            ofr, rfr = o_all[idx], r_all[idx]
            d_pct = 100.0 * float(np.mean(np.abs(ofr.astype(np.float32) - rfr.astype(np.float32))) / 255.0)
            canvas.paste(Image.fromarray(ofr), (ox, oy + lbl_h))
            canvas.paste(Image.fromarray(rfr), (ox, oy + lbl_h + th + pad))
            t_lbl = all_ts[idx]
            dr.text((ox + 2, oy + lbl_h + th * 2 + pad + 1), f"F{int(round(t_lbl * 30))} {d_pct:.0f}%", fill=(180, 225, 255), font=fnt)
            if col == peak_col:
                dr.rectangle([ox - 2, oy + lbl_h - 2, ox + tw + 1, oy + lbl_h + th * 2 + pad + 1], outline=(255, 70, 70), width=2)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, quality=85)
    return out_path


SKILL_AB_COLUMNS = (
    "ts", "clip_id", "channel", "skill_name", "skill_version", "arm", "round",
    "visual_similarity_pct", "visual_error_pct", "cut_match_pct", "edge_corr",
    "worst_moment_min_sim_pct", "lufs_diff_db", "gate_passed", "compare_json_path",
)


def evaluate_quality_gate(
    *,
    visual_similarity_pct: float,
    orig_cuts: int,
    matched_cuts: int,
    edge_corr: float,
    worst_moment_min_sim_pct: float,
    round_num: int = 1,
    max_rounds: int = 3,
    target_similarity: float = 95.0,
) -> dict[str, Any]:
    """Anti-gaming 3-round self-audit gate (CEO Q-20261228-0827-2937)."""
    sim = round(float(visual_similarity_pct), 2)
    err = round(100.0 - sim, 2)
    cut_pct = round(100.0 * matched_cuts / orig_cuts, 2) if orig_cuts > 0 else 100.0
    ec = round(float(edge_corr), 4)
    worst_sim = round(float(worst_moment_min_sim_pct), 2)

    check_sim = sim >= float(target_similarity)
    check_cut = (orig_cuts < 3) or (cut_pct >= 80.0)
    check_edge = ec >= 0.55
    check_worst = worst_sim >= 75.0
    passed = bool(check_sim and check_cut and check_edge and check_worst)

    if passed:
        next_action = "PASS_SHIP"
    elif round_num < max_rounds:
        next_action = "FIX_NEXT_ROUND"
    else:
        next_action = "STOP_MAX_3_ROUNDS_ESCALATE_SKILL"

    return {
        "round": int(round_num),
        "max_rounds": int(max_rounds),
        "target_similarity": round(float(target_similarity), 2),
        "visual_similarity_pct": sim,
        "visual_error_pct": err,
        "orig_cuts": int(orig_cuts),
        "matched_cuts": int(matched_cuts),
        "cut_match_pct": cut_pct,
        "edge_corr": ec,
        "worst_moment_min_sim_pct": worst_sim,
        "floors": {
            "visual_similarity_pct": round(float(target_similarity), 2),
            "cut_match_pct": 80.0,
            "edge_corr": 0.55,
            "worst_moment_min_sim_pct": 75.0,
        },
        "checks": {
            "visual_similarity_pct": check_sim,
            "cut_match_pct": check_cut,
            "edge_corr": check_edge,
            "worst_moment_min_sim_pct": check_worst,
        },
        "gate_passed": passed,
        "next_action": next_action,
    }


def _append_skill_ab_csv(
    csv_path: Path,
    *,
    clip_id: str,
    channel: str,
    skill_name: str,
    skill_version: str,
    arm: str,
    gate: dict[str, Any],
    lufs_diff_db: Any,
    compare_json_path: Path,
) -> Path:
    import csv
    import datetime as dt
    import io
    import os

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    existing = csv_path.read_text(encoding="utf-8") if csv_path.is_file() else ""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    if not existing.strip():
        writer.writerow(SKILL_AB_COLUMNS)
    ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    lufs_val = "" if lufs_diff_db in (None, "not measured") else lufs_diff_db
    writer.writerow([
        ts,
        clip_id,
        channel,
        skill_name,
        skill_version,
        arm,
        gate["round"],
        gate["visual_similarity_pct"],
        gate["visual_error_pct"],
        gate["cut_match_pct"],
        gate["edge_corr"],
        gate["worst_moment_min_sim_pct"],
        lufs_val,
        str(bool(gate["gate_passed"])).lower(),
        str(compare_json_path),
    ])
    tmp = csv_path.with_suffix(csv_path.suffix + ".tmp")
    prefix = existing if (not existing or existing.endswith("\n")) else (existing + "\n")
    tmp.write_text(prefix + buf.getvalue(), encoding="utf-8")
    os.replace(tmp, csv_path)
    return csv_path


def render_compare_report_md(report: dict[str, Any]) -> str:
    op = report["orig_probe"]
    rp = report["rebuild_probe"]
    ca = report["cut_alignment"]
    vd = report["visual_diff"]
    ad = report["audio_diff"]
    profile = str(report.get("profile") or "same_source")
    lines: list[str] = []
    if profile == "licensed_remake":
        lines.append("> **NOTE (`licensed_remake`):** Pictures were NOT judged by the machine; manual eye review is required.")
        lines.append("")
    lines += [
        f"# COMPARE-REPORT — ORIG vs REBUILD (`{profile}`)",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Orig duration / fps / frames | `{op['duration_s']:.3f}s` · `{op['fps']} fps` · `{op['frame_count']}` frames |",
        f"| Rebuild duration / fps / frames | `{rp['duration_s']:.3f}s` · `{rp['fps']} fps` · `{rp['frame_count']}` frames |",
        f"| Duration diff | `{report['duration_diff_s']:+.3f}s` (`{report['duration_diff_frames_30fps']:+.1f}` frames @ 30fps) |",
        f"| Overall visual similarity | **`{vd['overall_similarity_pct']:.2f}%`** (luma corr `{vd['overall_luma_corr']:.3f}`, edge corr `{vd['overall_edge_corr']:.3f}`) |",
        f"| Band similarity (upper / mid / lower) | `{vd['band_similarity_pct']['upper']:.2f}%` / `{vd['band_similarity_pct']['middle']:.2f}%` / `{vd['band_similarity_pct']['lower']:.2f}%` |",
        f"| Cut alignment (matched / orig / rebuild) | `{ca['matched_count']}/{ca['orig_count']}` orig, `{ca['extra_rebuild_cuts'].__len__()}` extra, median offset `{ca['median_offset_frames']}` frames, max abs `{ca['max_abs_offset_frames']}` frames |",
        f"| Loudness LUFS (orig / rebuild / diff) | `{ad['orig_lufs']}` / `{ad['rebuild_lufs']}` / `{ad['lufs_diff']}` |",
        f"| Audio missing / extra bursts (>=10 dB) | `{len(ad['missing_bursts'])}` missing / `{len(ad['extra_bursts'])}` extra |",
        "",
    ]
    qg = report.get("quality_gate")
    if isinstance(qg, dict):
        fl = qg["floors"]
        ck = qg["checks"]
        cut_floor_lbl = f"`>={fl['cut_match_pct']:.1f}%`" if qg["orig_cuts"] >= 3 else "`n/a (<3 cuts)`"
        lines += [
            f"## Self-Audit Gate (Round {qg['round']}/{qg['max_rounds']}, `{qg.get('gate_version', 'legacy')}`, `{profile}`)",
            "| Metric | Value | Floor | Pass |",
            "| --- | --- | --- | --- |",
            f"| `visual_similarity_pct` | `{qg['visual_similarity_pct']:.2f}%` (err `{qg['visual_error_pct']:.2f}%`) | `>={fl['visual_similarity_pct']:.2f}%` | `{'PASS' if ck['visual_similarity_pct'] else 'FAIL'}` |"
            if "visual_similarity_pct" in ck
            else f"| `visual_similarity_pct` *(info)* | `{qg['visual_similarity_pct']:.2f}%` | `info only` | `INFO` |",
            f"| `cut_match_pct` (recall / prec) | `{qg['cut_match_pct']:.2f}%` / `{qg.get('cut_precision_pct', 100.0):.2f}%` (`{qg['matched_cuts']}/{qg['orig_cuts']}`, extra `{qg.get('extra_cuts', 0)}`) | {cut_floor_lbl} | `{'PASS' if ck['cut_match_pct'] else 'FAIL'}` |",
        ]
        if "edge_corr" in ck:
            lines += [
                f"| `edge_corr` | `{qg['edge_corr']:.4f}` | `>={fl['edge_corr']:.2f}` | `{'PASS' if ck['edge_corr'] else 'FAIL'}` |",
                f"| `worst_moment_min_sim_pct` | `{qg['worst_moment_min_sim_pct']:.2f}%` | `>={fl['worst_moment_min_sim_pct']:.2f}%` | `{'PASS' if ck['worst_moment_min_sim_pct'] else 'FAIL'}` |",
            ]
        else:
            lines += [
                f"| `edge_corr` *(info)* | `{qg['edge_corr']:.4f}` | `info only` | `INFO` |",
                f"| `worst_moment_min_sim_pct` *(info)* | `{qg['worst_moment_min_sim_pct']:.2f}%` | `info only` | `INFO` |",
            ]
        if "tile_ssim_mean" in qg:
            tile_lbl = (
                f"`{'PASS' if (ck['tile_ssim_mean'] and ck['tile_ssim_p10']) else 'FAIL'}`"
                if "tile_ssim_mean" in ck else "`INFO`"
            )
            te_lbl = f"`{'PASS' if ck['tile_edge_corr'] else 'FAIL'}`" if "tile_edge_corr" in ck else "`INFO`"
            audio_ok = all(ck.get(k, True) for k in ("audio_present", "audio_waveform", "audio_loudness", "audio_bursts", "speech_timing"))
            lines += [
                f"| `tile_ssim_mean` / `p10` | `{qg['tile_ssim_mean']:.4f}` / `{qg['tile_ssim_p10']:.4f}` | `>={fl['tile_ssim_mean']:.2f}` / `>={fl['tile_ssim_p10']:.2f}` | {tile_lbl} |",
                f"| `tile_edge_corr` | `{qg['tile_edge_corr']:.4f}` | `>={fl['tile_edge_corr']:.2f}` | {te_lbl} |",
                f"| `motion` (frozen / wrong / unmeasured) | `{qg['frozen_shots']}` / `{qg['wrong_motion_shots']}` / `{qg.get('unmeasured_motion_shots', 0)}` | `0 / 0 / 0` | `{'PASS' if (ck['motion_not_frozen'] and ck['motion_window'] and ck.get('motion_measured', True)) else 'FAIL'}` |",
                f"| `text_regions` (missing / unmeasured) | `{qg['missing_text_shots']}` / `{qg.get('unmeasured_text_shots', 0)}` | `0 / 0` | `{'PASS' if ck['text_regions'] else 'FAIL'}` |",
                f"| `audio` (`{qg['audio_status']}`, wf corr) | `{qg['waveform_corr']}` | `{'info only' if 'audio_waveform' not in ck else '>=' + format(fl['waveform_corr'], '.2f')}` | `{'PASS' if audio_ok else 'FAIL'}` |",
                f"| `duration_diff_abs_s` | `{qg['duration_diff_abs_s']:.3f}s` | `<={fl['duration_diff_max_s']:.2f}s` | `{'PASS' if ck['duration_match'] else 'FAIL'}` |",
            ]
        lines += [
            f"",
            f"- **gate_passed:** `{qg['gate_passed']}` · **failed_checks:** `{', '.join(qg.get('failed_checks') or []) or 'none'}` · **next_action:** `{qg['next_action']}`",
            "",
        ]
    failed_shots = [sh for sh in vd["per_shot"] if sh.get("failed_checks")]
    if failed_shots:
        lines += [
            "## Failed Shots & Checks",
            "| Shot | Range | Sim % | Tile SSIM | Motion | Text | Failed Checks |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for sh in failed_shots:
            lines.append(
                f"| S{sh['shot']:02d} | `{sh['start_s']:.2f}-{sh['end_s']:.2f}s` | `{sh['similarity_pct']:.1f}%` | "
                f"`{sh.get('tile_ssim_mean', 0):.3f}` | `{sh.get('motion_status', '-')}` | "
                f"`{sh.get('text_status', '-')}` | `{','.join(sh['failed_checks'])}` |"
            )
        lines.append("")
    lines += [
        "## Sheets for Eye Inspection",
        "- `sheets/side_by_side_overview.jpg` — shot midpoints: `ORIG | REBUILD | ABS-DIFF HEATMAP` (with 10% left ruler)",
        "- `sheets/worst_moments_strips.jpg` — frame-by-frame (+/-0.5s) `ORIG vs REBUILD` at top worst diff moments",
        "",
        "## Worst Moments",
        "| # | t_s | Frame @30fps | Similarity | Upper / Mid / Lower diff | Dominant band |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for i, wm in enumerate(vd["worst_moments"], start=1):
        lines.append(
            f"| {i} | `{wm['t_s']:.2f}s` | `F{wm['frame_30fps']}` | `{wm['similarity_pct']:.1f}%` | "
            f"`{wm['upper_diff']*100:.1f}% / {wm['middle_diff']*100:.1f}% / {wm['lower_diff']*100:.1f}%` | `{wm['dominant_band']}` |"
        )
    if ca["matched"]:
        lines += ["", "## Cut Timing Offsets (frames @ 30fps)"]
        for m in ca["matched"]:
            lines.append(f"- orig `{m['orig_s']:.3f}s` -> rebuild `{m['rebuild_s']:.3f}s` (`{m['offset_frames']:+.2f}` frames)")
    if ad["missing_bursts"]:
        lines += ["", "## Missing Audio Bursts (in ORIG, missing/quiet in REBUILD)"]
        for b in ad["missing_bursts"]:
            lines.append(f"- `t={b['t_s']}s`: orig `{b['orig_db']:.1f} dB` vs rebuild `{b['rebuild_db']:.1f} dB` (`{b['diff_db']:+.1f} dB`)")
    lines += [
        "",
        "## Per-Shot Similarity",
        "| Shot | Range | Sim % | Upper / Mid / Lower diff | Dominant band |",
        "| --- | --- | --- | --- | --- |",
    ]
    for sh in vd["per_shot"]:
        lines.append(
            f"| S{sh['shot']:02d} | `{sh['start_s']:.2f}-{sh['end_s']:.2f}s` | `{sh['similarity_pct']:.1f}%` | "
            f"`{sh['upper_diff']*100:.1f}% / {sh['middle_diff']*100:.1f}% / {sh['lower_diff']*100:.1f}%` | `{sh['dominant_band']}` |"
        )
    return "\n".join(lines) + "\n"


def _render_orig_text_boxes_sheet(
    orig_frames: list[np.ndarray],
    per_shot: list[dict[str, Any]],
    text_boxes_map: dict[str, list[dict[str, Any]]],
    out_path: Path,
    *,
    tw: int = 216,
    th: int = 384,
) -> Path:
    """Write one eye-inspection sheet showing the original frame with declared text boxes drawn."""
    from PIL import Image, ImageDraw, ImageFont

    shots = per_shot
    fnt = ImageFont.load_default()
    pad, lbl_h, cols = 8, 22, 4
    n_rows = max(1, (len(shots) + cols - 1) // cols)
    canvas = Image.new("RGB", (cols * (tw + pad) + pad, n_rows * (lbl_h + th + pad) + pad), (18, 18, 22))
    dr = ImageDraw.Draw(canvas)
    for i, (sh, ofr) in enumerate(zip(shots, orig_frames)):
        r, c = divmod(i, cols)
        ox = pad + c * (tw + pad)
        oy = pad + r * (lbl_h + th + pad)
        sk = f"S{sh['shot']:02d}"
        entries = text_boxes_map.get(sk) or []
        dr.text((ox + 2, oy + 4), f"{sk} ({len(entries)} box)", fill=(255, 225, 110), font=fnt)
        im = Image.fromarray(ofr)
        idr = ImageDraw.Draw(im)
        for e in entries:
            bx, by, bw, bh = e["box"]
            col = (80, 220, 255) if e.get("is_credit") else (255, 80, 80)
            idr.rectangle([int(bx * tw), int(by * th), int((bx + bw) * tw), int((by + bh) * th)], outline=col, width=2)
            lbl = (e.get("text") or "")[:18]
            if lbl:
                idr.text((int(bx * tw) + 2, max(0, int(by * th) - 11)), lbl, fill=col, font=fnt)
        canvas.paste(im, (ox, oy + lbl_h))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, quality=85)
    return out_path


def _load_layer_rgba(path: Path) -> np.ndarray | None:
    if not path.is_file():
        return None
    try:
        import cv2

        cv2.setNumThreads(1)
        im = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if im is None or im.ndim != 3 or im.shape[2] < 4:
            return None
        return im
    except Exception:
        return None


def compare_videos(
    orig: Path,
    rebuild: Path,
    out_dir: Path,
    *,
    cuts_json: Path | None = None,
    sample_fps: float = 10.0,
    strip_fps: float = 10.0,
    max_worst: int = 8,
    write_sheets: bool = True,
    round_num: int = 1,
    max_rounds: int = 3,
    target_similarity: float = 95.0,
    clip_id: str | None = None,
    channel: str = "external",
    skill_name: str = "",
    skill_version: str = "",
    arm: str = "",
    skill_ab_csv: Path | None = None,
    profile: str = "same_source",
    text_boxes_json: Path | None = None,
    text_layers_dir: Path | None = None,
    draw_boxes: bool = False,
) -> dict[str, Any]:
    if profile not in vcc.VALID_PROFILES:
        raise ValueError(f"unknown profile {profile!r}; expected one of {vcc.VALID_PROFILES}")
    out_dir.mkdir(parents=True, exist_ok=True)
    op = probe_video(orig)
    rp = probe_video(rebuild)
    dur = min(op["duration_s"], rp["duration_s"]) if (op["duration_s"] > 0 and rp["duration_s"] > 0) else max(op["duration_s"], rp["duration_s"])
    stream_fps = float(op["fps"]) if (1.0 <= float(op["fps"]) <= 30.0) else 30.0
    preset_orig_cuts = _load_cuts_json(cuts_json, clip_id=orig.stem)

    # Single lockstep two-pipe streaming pass (180x320 rgb24 float32 chunks, <150 MB RSS).
    # Same cut detector and settings run on BOTH orig and rebuild (preset cuts JSON only bounds shots).
    per_sample, det_o_cuts, det_r_cuts, o_motion_grays, r_motion_grays = _stream_pair_metrics(
        orig,
        rebuild,
        stream_fps=stream_fps,
        sample_fps=sample_fps,
        tw=180,
        th=320,
        chunk_frames=64,
        detect_cuts=True,
        profile=profile,
    )
    if not per_sample:
        raise RuntimeError(f"no frames streamed from {orig} / {rebuild}")
    shot_bounds_cuts = preset_orig_cuts if preset_orig_cuts is not None else det_o_cuts
    shot_bounds_source = "preset_cuts_json" if preset_orig_cuts is not None else "detected_orig_cuts"
    cut_align = align_cuts(det_o_cuts, det_r_cuts, tol_s=0.5, ref_fps=30.0)
    cut_align["detector"] = "stream_luma_diff_v1"
    cut_align["shot_bounds_source"] = shot_bounds_source

    # Per-second aggregation
    by_sec: dict[int, list[dict[str, Any]]] = {}
    for m in per_sample:
        by_sec.setdefault(int(math.floor(m["t_s"])), []).append(m)
    per_second = []
    for s in sorted(by_sec):
        grp = by_sec[s]
        up = float(np.mean([x["upper_diff"] for x in grp]))
        md = float(np.mean([x["middle_diff"] for x in grp]))
        lo = float(np.mean([x["lower_diff"] for x in grp]))
        dom = max({"upper": up, "middle": md, "lower": lo}, key=lambda k: {"upper": up, "middle": md, "lower": lo}[k])
        per_second.append({
            "t_s": s,
            "l1_diff": round(float(np.mean([x["l1_diff"] for x in grp])), 4),
            "similarity_pct": round(float(np.mean([x["similarity_pct"] for x in grp])), 2),
            "upper_diff": round(up, 4),
            "middle_diff": round(md, 4),
            "lower_diff": round(lo, 4),
            "dominant_band": dom,
        })

    # Per-shot aggregation using shot_bounds_cuts (preset cuts JSON only names/bounds shots)
    bounds = [0.0, *sorted(c for c in shot_bounds_cuts if 0.0 < c < op["duration_s"]), op["duration_s"]] if op["duration_s"] > 0 else [0.0, 0.0]
    per_shot = []
    frozen_shots = 0
    wrong_motion_shots = 0
    unmeasured_motion_shots = 0
    missing_text_shots = 0
    unmeasured_text_shots = 0
    # V1b: for licensed_remake, never auto-detect text; read declared --text-boxes and --text-layers.
    text_boxes_map: dict[str, list[dict[str, Any]]] | None = None
    if profile == "licensed_remake" and text_boxes_json is not None and text_boxes_json.is_file():
        text_boxes_map = vcc.load_text_boxes_json(text_boxes_json)
    shot_hold_ts: list[float] = []
    entry_check_ts_by_shot: dict[str, list[float]] = {}
    unique_check_ts: list[float] = []
    ts_to_frame_idx: dict[float, int] = {}
    for idx, (s0, s1) in enumerate(zip(bounds, bounds[1:]), start=1):
        sk = f"S{idx:02d}"
        entries = (text_boxes_map or {}).get(sk) or []
        per_entry_ts: list[float] = []
        for ei, e in enumerate(entries):
            hold_s = e.get("hold_s")
            t_in = e.get("t_in")
            if hold_s is not None:
                ts_val = max(0.0, min(max(0.0, dur - 0.03), float(hold_s)))
            elif t_in is not None:
                if float(t_in) < s0 - 1e-3 or float(t_in) > s1 + 1e-3:
                    raise ValueError(f"{sk} row {ei}: t_in={t_in} is outside shot bounds [{s0:.3f}, {s1:.3f}]")
                ts_val = max(s0, min(max(s0, s1 - 0.10), float(t_in) + 0.40))
                ts_val = max(0.0, min(max(0.0, dur - 0.03), ts_val))
            else:
                ts_val = max(0.0, min(max(0.0, dur - 0.03), 0.5 * (s0 + s1)))
            ts_q = round(ts_val, 3)
            per_entry_ts.append(ts_q)
            if ts_q not in ts_to_frame_idx:
                ts_to_frame_idx[ts_q] = len(unique_check_ts)
                unique_check_ts.append(ts_q)
        entry_check_ts_by_shot[sk] = per_entry_ts
        default_mid = max(0.0, min(max(0.0, dur - 0.03), 0.5 * (s0 + s1)))
        shot_hold_ts.append(max(per_entry_ts) if per_entry_ts else default_mid)
    licensed_reb_frames: list[np.ndarray] | None = None
    if profile == "licensed_remake" and text_boxes_map is not None and text_layers_dir is not None and text_layers_dir.is_dir():
        try:
            read_ts = unique_check_ts if unique_check_ts else shot_hold_ts
            licensed_reb_frames = _read_sampled_frames(rebuild, read_ts, 360, 640)
        except Exception:
            licensed_reb_frames = None

    for idx, (s0, s1) in enumerate(zip(bounds, bounds[1:]), start=1):
        idxs = [k for k, x in enumerate(per_sample) if s0 <= x["t_s"] < s1]
        grp = [per_sample[k] for k in idxs]
        if grp:
            up = float(np.mean([x["upper_diff"] for x in grp]))
            md = float(np.mean([x["middle_diff"] for x in grp]))
            lo = float(np.mean([x["lower_diff"] for x in grp]))
            dom = max({"upper": up, "middle": md, "lower": lo}, key=lambda k: {"upper": up, "middle": md, "lower": lo}[k])
            t_ssim_mean = float(np.mean([x["tile_ssim_mean"] for x in grp]))
            t_ssim_p10 = float(np.percentile([x["tile_ssim_p10"] for x in grp], 10))
            t_edge_mean = float(np.mean([x["tile_edge_corr"] for x in grp]))
            c_tiles_mean = round(float(np.mean([x["content_tile_count"] for x in grp])), 1)
            sim_pct = round(float(np.mean([x["similarity_pct"] for x in grp])), 2)
            l1_m = round(float(np.mean([x["l1_diff"] for x in grp])), 4)
        else:
            up = md = lo = 0.0
            dom = "not_measured"
            t_ssim_mean = t_ssim_p10 = t_edge_mean = 0.0
            c_tiles_mean = 0.0
            sim_pct = 0.0
            l1_m = 0.0

        # Motion: if < 2 samples in shot, re-sample the shot window at stream_fps (never borrow frame 0).
        if len(idxs) >= 2:
            mot_ts = [per_sample[k]["t_s"] for k in idxs]
            mot_o = [o_motion_grays[k] for k in idxs]
            mot_r = [r_motion_grays[k] for k in idxs]
        else:
            mot_ts, mot_o, mot_r = _read_shot_window_grays(orig, rebuild, s0, s1, stream_fps=stream_fps)
        mot = vcc.evaluate_shot_motion(mot_ts, mot_o, mot_r)

        text_issues: list[dict[str, Any]] = []
        if profile == "licensed_remake":
            sk = f"S{idx:02d}"
            if text_boxes_map is None or text_layers_dir is None or not text_layers_dir.is_dir() or licensed_reb_frames is None:
                text_status = "not_measured"
                text_orig_frames = 0
                text_miss_frames = 0
            elif sk not in text_boxes_map:
                text_status = "not_measured"
                text_orig_frames = 0
                text_miss_frames = 0
                text_issues = [{"reason": "shot_missing_from_text_boxes", "shot": sk}]
            else:
                exp_boxes = text_boxes_map[sk]
                per_ts = entry_check_ts_by_shot.get(sk) or []
                if not exp_boxes:
                    layer_rgba = _load_layer_rgba(text_layers_dir / sk / "text.png")
                    shot_frame = licensed_reb_frames[min(idx - 1, len(licensed_reb_frames) - 1)]
                    tr = vcc.check_licensed_text_shot(shot_frame, layer_rgba, [])
                    text_status = str(tr["status"])
                    text_orig_frames = 0
                    text_miss_frames = int(tr.get("missing_count") or 0)
                    text_issues = list(tr.get("issues") or [])
                else:
                    # Group entries by declared layer filename (default "text.png").
                    by_layer: dict[str, list[tuple[int, dict[str, Any]]]] = {}
                    for ei, e in enumerate(exp_boxes):
                        ln = str(e.get("layer") or "text.png")
                        by_layer.setdefault(ln, []).append((ei, e))
                    statuses: list[str] = []
                    text_issues = []
                    text_miss_frames = 0
                    for ln, grp_entries in by_layer.items():
                        layer_rgba = _load_layer_rgba(text_layers_dir / sk / ln)
                        sub_boxes = [e for _, e in grp_entries]
                        if unique_check_ts and per_ts:
                            entry_frames = [licensed_reb_frames[ts_to_frame_idx[per_ts[ei]]] for ei, _ in grp_entries]
                            shot_frame = entry_frames[0]
                        else:
                            entry_frames = None
                            shot_frame = licensed_reb_frames[min(idx - 1, len(licensed_reb_frames) - 1)]
                        tr = vcc.check_licensed_text_shot(shot_frame, layer_rgba, sub_boxes, entry_frames=entry_frames)
                        statuses.append(str(tr["status"]))
                        text_miss_frames += int(tr.get("missing_count") or 0)
                        text_issues.extend(list(tr.get("issues") or []))
                    if "not_measured" in statuses:
                        text_status = "not_measured"
                    elif "missing_text" in statuses:
                        text_status = "missing_text"
                    else:
                        text_status = "ok"
                    text_orig_frames = len(exp_boxes)
        else:
            # Persistent text region check (same_source only; ignore 1-frame transition flashes).
            text_checked = [x for x in grp if x.get("text_status") is not None]
            if not text_checked or any(x.get("text_status") == "not_measured" for x in text_checked):
                text_status = "not_measured"
                text_orig_frames = 0
                text_miss_frames = 0
            else:
                text_orig_frames = sum(1 for x in text_checked if (x["text_orig_boxes"] or 0) > 0)
                text_miss_frames = sum(1 for x in text_checked if (x["text_missing_boxes"] or 0) > 0)
                if text_orig_frames == 0:
                    text_status = "no_text"
                elif text_miss_frames >= 2 or (len(text_checked) <= 2 and text_orig_frames == len(text_checked) and text_miss_frames >= 1):
                    text_status = "missing_text"
                else:
                    text_status = "ok"

        failed_checks: list[str] = []
        if profile == "same_source" and c_tiles_mean > 0 and (
            t_ssim_mean < vcc.FROZEN_FLOORS["tile_ssim_mean"]
            or t_edge_mean < vcc.FROZEN_FLOORS["tile_edge_corr"]
        ):
            failed_checks.append("structure_tiles")
        if mot.get("not_measured"):
            failed_checks.append("motion_not_measured")
            unmeasured_motion_shots += 1
        elif mot["frozen"]:
            failed_checks.append("motion_frozen")
            frozen_shots += 1
        elif mot.get("wrong_direction"):
            failed_checks.append("motion_direction")
            wrong_motion_shots += 1
        elif mot.get("wrong_amount"):
            failed_checks.append("motion_amount")
            wrong_motion_shots += 1
        elif mot["wrong_window"]:
            failed_checks.append("motion_window")
            wrong_motion_shots += 1
        if text_status == "not_measured":
            failed_checks.append("text_not_measured")
            unmeasured_text_shots += 1
        elif text_status == "missing_text":
            failed_checks.append("text_missing")
            missing_text_shots += 1

        per_shot.append({
            "shot": idx,
            "start_s": round(s0, 2),
            "end_s": round(s1, 2),
            "dur_s": round(s1 - s0, 2),
            "l1_diff": l1_m,
            "similarity_pct": sim_pct,
            "upper_diff": round(up, 4),
            "middle_diff": round(md, 4),
            "lower_diff": round(lo, 4),
            "dominant_band": dom,
            "content_tile_count": c_tiles_mean,
            "tile_ssim_mean": round(t_ssim_mean, 4),
            "tile_ssim_p10": round(t_ssim_p10, 4),
            "tile_edge_corr": round(t_edge_mean, 4),
            "motion_status": mot["motion_status"],
            "motion_fast_corr": mot["motion_fast_corr"],
            "motion_slow_corr": mot["motion_slow_corr"],
            "motion_best_lag_samples": mot.get("best_lag_samples", 0),
            "orig_scale": mot.get("orig_scale"),
            "reb_scale": mot.get("reb_scale"),
            "orig_motion_peak": mot["orig_motion_peak"],
            "reb_motion_peak": mot["reb_motion_peak"],
            "text_status": text_status,
            "text_frames_with_orig": text_orig_frames,
            "text_frames_missing": text_miss_frames,
            "text_issues": text_issues,
            "failed_checks": failed_checks,
            "shot_passed": not failed_checks,
        })

    # Worst moments: failed structural/motion/text shots first (even at high colour sim), then pixel diff.
    worst: list[dict[str, Any]] = []
    for sh in per_shot:
        if not sh["failed_checks"]:
            continue
        t_mid = round(0.5 * (sh["start_s"] + sh["end_s"]), 3)
        near = min(per_sample, key=lambda x: abs(x["t_s"] - t_mid))
        if all(abs(near["t_s"] - w["t_s"]) >= 1.0 for w in worst):
            worst.append({
                "t_s": near["t_s"],
                "frame_30fps": near["frame_30fps"],
                "l1_diff": round(near["l1_diff"], 4),
                "similarity_pct": round(near["similarity_pct"], 2),
                "upper_diff": round(near["upper_diff"], 4),
                "middle_diff": round(near["middle_diff"], 4),
                "lower_diff": round(near["lower_diff"], 4),
                "dominant_band": near["dominant_band"],
                "failed_checks": list(sh["failed_checks"]),
            })
        if len(worst) >= max_worst:
            break
    if len(worst) < max_worst:
        for cand in sorted(per_sample, key=lambda x: -x["l1_diff"]):
            if cand["l1_diff"] <= 0.0:
                break
            if all(abs(cand["t_s"] - w["t_s"]) >= 1.0 for w in worst):
                worst.append({
                    "t_s": cand["t_s"],
                    "frame_30fps": cand["frame_30fps"],
                    "l1_diff": round(cand["l1_diff"], 4),
                    "similarity_pct": round(cand["similarity_pct"], 2),
                    "upper_diff": round(cand["upper_diff"], 4),
                    "middle_diff": round(cand["middle_diff"], 4),
                    "lower_diff": round(cand["lower_diff"], 4),
                    "dominant_band": cand["dominant_band"],
                    "failed_checks": [],
                })
            if len(worst) >= max_worst:
                break

    audio_diff = _compare_audio(orig, rebuild, op["has_audio"], rp["has_audio"])

    sheets_written: dict[str, str] = {}
    if write_sheets:
        import cv2

        sheets_dir = out_dir / "sheets"
        ov_shots = per_shot[:40]
        mids = [0.5 * (s["start_s"] + s["end_s"]) for s in ov_shots]
        wm_list = worst[:8]
        step = 1.0 / max(1.0, strip_fps)
        offsets = [round(-0.5 + i * step, 4) for i in range(int(round(1.0 / step)) + 1)]
        strip_ts: list[float] = []
        slices: list[tuple[int, int]] = []
        for wm in wm_list:
            s0 = len(strip_ts)
            for off in offsets:
                strip_ts.append(max(0.0, min(max(0.0, dur - 0.03), wm["t_s"] + off)))
            slices.append((s0, len(strip_ts)))
        # ONE sequential pass per video extracts both overview midpoints and worst-moment strips.
        combined_ts = mids + strip_ts
        o_comb = _read_sampled_frames(orig, combined_ts, 216, 384)
        r_comb = _read_sampled_frames(rebuild, combined_ts, 216, 384)
        n_m = len(mids)
        o_ov, r_ov = o_comb[:n_m], r_comb[:n_m]
        o_st = [cv2.resize(f, (126, 224), interpolation=cv2.INTER_AREA) for f in o_comb[n_m:]]
        r_st = [cv2.resize(f, (126, 224), interpolation=cv2.INTER_AREA) for f in r_comb[n_m:]]
        ov = _render_overview_sheet(o_ov, r_ov, ov_shots, mids, sheets_dir / "side_by_side_overview.jpg")
        ws = _render_worst_strips_sheet(o_st, r_st, wm_list, strip_ts, slices, offsets, sheets_dir / "worst_moments_strips.jpg")
        sheets_written = {"overview": str(ov), "worst_strips": str(ws)}

    if draw_boxes and text_boxes_map is not None:
        sheets_dir = out_dir / "sheets"
        o_bx = _read_sampled_frames(orig, shot_hold_ts, 216, 384)
        bx_path = _render_orig_text_boxes_sheet(o_bx, per_shot, text_boxes_map, sheets_dir / "orig_text_boxes.jpg")
        sheets_written["orig_text_boxes"] = str(bx_path)

    up_mean = float(np.mean([x["upper_diff"] for x in per_sample]))
    md_mean = float(np.mean([x["middle_diff"] for x in per_sample]))
    lo_mean = float(np.mean([x["lower_diff"] for x in per_sample]))
    overall_sim = round(float(np.mean([x["similarity_pct"] for x in per_sample])), 2)
    overall_edge = round(float(np.mean([x["edge_corr"] for x in per_sample])), 4)
    overall_tile_ssim = round(float(np.mean([x["tile_ssim_mean"] for x in per_sample])), 4)
    overall_tile_p10 = round(float(np.percentile([x["tile_ssim_p10"] for x in per_sample], 10)), 4)
    overall_tile_edge = round(float(np.mean([x["tile_edge_corr"] for x in per_sample])), 4)
    worst_sec_sim = round(min(x["similarity_pct"] for x in per_second), 2) if per_second else overall_sim
    eff_clip_id = (clip_id or orig.stem).strip() or orig.stem
    dur_diff_s = rp["duration_s"] - op["duration_s"]
    quality_gate = vcc.evaluate_honest_gate(
        profile=profile,
        visual_similarity_pct=overall_sim,
        orig_cuts=int(cut_align["orig_count"]),
        reb_cuts=int(cut_align["rebuild_count"]),
        matched_cuts=int(cut_align["matched_count"]),
        edge_corr=overall_edge,
        worst_moment_min_sim_pct=worst_sec_sim,
        tile_ssim_mean=overall_tile_ssim,
        tile_ssim_p10=overall_tile_p10,
        tile_edge_corr=overall_tile_edge,
        frozen_shots=frozen_shots,
        wrong_motion_shots=wrong_motion_shots,
        unmeasured_motion_shots=unmeasured_motion_shots,
        missing_text_shots=missing_text_shots,
        unmeasured_text_shots=unmeasured_text_shots,
        audio_status=str(audio_diff.get("status") or "not_present_both"),
        waveform_corr=audio_diff.get("waveform_corr"),
        lufs_diff=audio_diff.get("lufs_diff"),
        rebuild_lufs=audio_diff.get("rebuild_lufs"),
        missing_bursts=len(audio_diff.get("missing_bursts") or []),
        extra_bursts=len(audio_diff.get("extra_bursts") or []),
        speech_timing=audio_diff.get("speech_timing"),
        duration_diff_s=dur_diff_s,
        round_num=round_num,
        max_rounds=max_rounds,
        target_similarity=target_similarity,
    )
    report: dict[str, Any] = {
        "schema_version": "r2.compare.v1",
        "gate_version": vcc.GATE_VERSION,
        "profile": profile,
        "clip_id": eff_clip_id,
        "channel": channel,
        "orig_probe": op,
        "rebuild_probe": rp,
        "duration_diff_s": round(dur_diff_s, 4),
        "duration_diff_frames_30fps": round(dur_diff_s * 30.0, 2),
        "cut_alignment": cut_align,
        "quality_gate": quality_gate,
        "visual_diff": {
            "sample_fps": sample_fps,
            "sample_count": len(per_sample),
            "overall_similarity_pct": overall_sim,
            "overall_luma_corr": round(float(np.mean([x["luma_corr"] for x in per_sample])), 4),
            "overall_edge_corr": overall_edge,
            "tile_ssim_mean": overall_tile_ssim,
            "tile_ssim_p10": overall_tile_p10,
            "tile_edge_corr": overall_tile_edge,
            "band_similarity_pct": {
                "upper": round(100.0 * (1.0 - up_mean), 2),
                "middle": round(100.0 * (1.0 - md_mean), 2),
                "lower": round(100.0 * (1.0 - lo_mean), 2),
            },
            "worst_moments": worst,
            "per_second": per_second,
            "per_shot": per_shot,
        },
        "audio_diff": audio_diff,
        "sheets": sheets_written,
    }
    compare_json_path = out_dir / "compare.json"
    compare_json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "COMPARE-REPORT.md").write_text(render_compare_report_md(report), encoding="utf-8")
    if skill_ab_csv is not None:
        _append_skill_ab_csv(
            skill_ab_csv,
            clip_id=eff_clip_id,
            channel=channel,
            skill_name=skill_name,
            skill_version=skill_version,
            arm=arm,
            gate=quality_gate,
            lufs_diff_db=audio_diff.get("lufs_diff"),
            compare_json_path=compare_json_path,
        )
    return report


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--orig", type=Path, required=True)
    ap.add_argument("--rebuild", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cuts-json", type=Path, default=None)
    ap.add_argument("--sample-fps", type=float, default=10.0)
    ap.add_argument("--strip-fps", type=float, default=10.0)
    ap.add_argument("--max-worst", type=int, default=8)
    ap.add_argument("--no-sheets", action="store_true")
    ap.add_argument("--round", dest="round_num", type=int, choices=(1, 2, 3), default=1)
    ap.add_argument("--max-rounds", type=int, default=3)
    ap.add_argument("--target-similarity", type=float, default=95.0)
    ap.add_argument("--clip-id", default=None)
    ap.add_argument("--channel", default="external")
    ap.add_argument("--skill-name", default="")
    ap.add_argument("--skill-version", default="")
    ap.add_argument("--arm", default="")
    ap.add_argument("--skill-ab-csv", type=Path, default=None)
    ap.add_argument("--profile", choices=vcc.VALID_PROFILES, default="same_source",
                    help="Comparison profile: same_source (default) or licensed_remake")
    ap.add_argument("--text-boxes", type=Path, default=None,
                    help="Declared per-shot original text boxes JSON (required for licensed_remake)")
    ap.add_argument("--text-layers", type=Path, default=None,
                    help="Rebuild text layers folder containing S##/text.png (required for licensed_remake)")
    ap.add_argument("--draw-boxes", action="store_true",
                    help="Write sheets/orig_text_boxes.jpg with declared boxes drawn on original frames")
    args = ap.parse_args(argv)
    rep = compare_videos(
        args.orig, args.rebuild, args.out,
        cuts_json=args.cuts_json,
        sample_fps=args.sample_fps,
        strip_fps=args.strip_fps,
        max_worst=args.max_worst,
        write_sheets=not args.no_sheets,
        round_num=args.round_num,
        max_rounds=args.max_rounds,
        target_similarity=args.target_similarity,
        clip_id=args.clip_id,
        channel=args.channel,
        skill_name=args.skill_name,
        skill_version=args.skill_version,
        arm=args.arm,
        skill_ab_csv=args.skill_ab_csv,
        profile=args.profile,
        text_boxes_json=args.text_boxes,
        text_layers_dir=args.text_layers,
        draw_boxes=bool(args.draw_boxes),
    )
    print(json.dumps({
        "gate_version": rep["gate_version"],
        "profile": rep["profile"],
        "overall_similarity_pct": rep["visual_diff"]["overall_similarity_pct"],
        "band_similarity_pct": rep["visual_diff"]["band_similarity_pct"],
        "tile_ssim_mean": rep["visual_diff"]["tile_ssim_mean"],
        "tile_ssim_p10": rep["visual_diff"]["tile_ssim_p10"],
        "tile_edge_corr": rep["visual_diff"]["tile_edge_corr"],
        "cut_median_offset_frames": rep["cut_alignment"]["median_offset_frames"],
        "missing_audio_bursts": len(rep["audio_diff"]["missing_bursts"]),
        "waveform_corr": rep["audio_diff"]["waveform_corr"],
        "gate_passed": rep["quality_gate"]["gate_passed"],
        "failed_checks": rep["quality_gate"]["failed_checks"],
        "next_action": rep["quality_gate"]["next_action"],
        "out": str(args.out),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
