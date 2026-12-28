#!/usr/bin/env python3
"""R1: Free key-moment frame picker + consecutive-frame strip sheets ($0 cash, offline CPU).

Cell-excess frame picker ported from the org prototype (Work/video-reverse-design/pick.py).
Consecutive-frame strip layout (frame number, timestamp, diff_prev label) adapted from:
  reav (https://github.com/kunchenguid/reav) skills/reav/scripts/window.py
  Copyright (c) 2026 reav contributors — MIT License.

No GPL code is included or copied.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

DEFAULT_W = 96
DEFAULT_H = 192
DEFAULT_GX = 8
DEFAULT_GY = 16
DEFAULT_FPS = 30


def load_gray_frames(
    video: Path,
    *,
    width: int = DEFAULT_W,
    height: int = DEFAULT_H,
    fps: int = DEFAULT_FPS,
    max_s: float | None = None,
) -> np.ndarray:
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
        "-protocol_whitelist", "file,pipe", "-i", str(video),
    ]
    if max_s is not None:
        cmd += ["-t", str(max_s)]
    cmd += ["-vf", f"fps={fps},scale={width}:{height}:flags=area,format=gray", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout
    if not raw:
        return np.zeros((0, height, width), dtype=np.uint8)
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, height, width)


def score_frame_changes(
    gray_frames: np.ndarray,
    *,
    fps: int = DEFAULT_FPS,
    gx: int = DEFAULT_GX,
    gy: int = DEFAULT_GY,
    top_cells: int = 12,
) -> np.ndarray:
    """Compute per-frame excess change over local +/-1s median motion per grid cell."""
    n_fr = len(gray_frames)
    if n_fr < 2:
        return np.zeros(n_fr, dtype=np.float32)
    h, w = gray_frames.shape[1], gray_frames.shape[2]
    diff = np.abs(gray_frames[1:].astype(np.int16) - gray_frames[:-1].astype(np.int16)).astype(np.float32)
    cells = diff.reshape(len(diff), gy, h // gy, gx, w // gx).mean(axis=(2, 4)).reshape(len(diff), -1)
    n = len(cells)
    out = np.zeros(n + 1, dtype=np.float32)
    k = min(top_cells, cells.shape[1])
    for i in range(n):
        lo, hi = max(0, i - fps), min(n, i + fps + 1)
        ref = np.median(cells[lo:hi], axis=0)
        ex = np.clip(cells[i] - 3.0 * ref - 2.0, 0.0, None)
        out[i + 1] = float(np.sort(ex)[-k:].mean())
    return out


def pick_peaks(scores: np.ndarray, *, gap: int = 6) -> list[int]:
    """Non-max suppression returning peak frame indices sorted highest score first."""
    order = np.argsort(-scores)
    keep: list[int] = []
    for i in order:
        if scores[i] <= 0:
            break
        if all(abs(int(i) - k) >= gap for k in keep):
            keep.append(int(i))
    return keep


def detect_sfx_onsets(video: Path, *, max_s: float | None = None, min_gap_s: float = 0.25) -> list[float]:
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
        "-protocol_whitelist", "file,pipe", "-i", str(video),
    ]
    if max_s is not None:
        cmd += ["-t", str(max_s)]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]
    pcm = subprocess.run(cmd, capture_output=True, check=False).stdout
    if len(pcm) < 3200:
        return []
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    hop = 800  # 50 ms
    n_frames = len(samples) // hop
    if n_frames < 3:
        return []
    rms = np.sqrt(np.mean(samples[: n_frames * hop].reshape((n_frames, hop)) ** 2, axis=1))
    diff = np.maximum(0.0, np.diff(rms))
    thresh = float(np.mean(diff) + 1.5 * np.std(diff))
    onsets: list[float] = []
    last = -1.0
    for idx, val in enumerate(diff):
        t = (idx + 1) * (hop / 16000.0)
        if val > max(thresh, 0.02) and (t - last) >= min_gap_s:
            onsets.append(round(t, 3))
            last = t
    return onsets


def allocate_moments(
    peaks: list[int],
    scores: np.ndarray,
    duration_s: float,
    *,
    fps: int = DEFAULT_FPS,
    sfx_onsets: list[float] | None = None,
    budget: int | None = None,
    hook_s: float = 3.0,
    hook_quota_frac: float = 0.35,
) -> list[dict[str, Any]]:
    """Rank visual peaks + optional SFX onsets, giving the 0-3s hook the densest quota."""
    sfx = list(sfx_onsets or [])
    items: list[dict[str, Any]] = []
    for fidx in peaks:
        t_s = round(fidx / float(fps), 3)
        near_sfx = any(abs(t_s - s) <= 0.15 for s in sfx)
        items.append({
            "t_s": t_s,
            "frame": int(fidx),
            "score": round(float(scores[fidx]), 4),
            "kind": "visual+sfx" if near_sfx else "visual",
            "in_hook": t_s <= hook_s,
        })
    # Add standalone SFX onsets inside hook or when not near any visual peak
    for st in sfx:
        if st <= duration_s and all(abs(st - it["t_s"]) > 0.2 for it in items):
            items.append({
                "t_s": round(float(st), 3),
                "frame": int(round(st * fps)),
                "score": 0.0,
                "kind": "sfx_onset",
                "in_hook": st <= hook_s,
            })

    hook_items = [x for x in items if x["in_hook"]]
    body_items = [x for x in items if not x["in_hook"]]
    if budget is not None and budget > 0:
        hook_cap = min(len(hook_items), max(1 if hook_items else 0, int(math.ceil(budget * hook_quota_frac))))
        chosen = hook_items[:hook_cap]
        rem = max(0, budget - len(chosen))
        chosen.extend(body_items[:rem])
        if len(chosen) < budget:
            used = {x["frame"] for x in chosen}
            extra = [x for x in hook_items[hook_cap:] if x["frame"] not in used]
            chosen.extend(extra[: budget - len(chosen)])
    else:
        chosen = hook_items + body_items

    chosen.sort(key=lambda x: (-x["score"], x["t_s"]))
    return [{"rank": idx + 1, **x} for idx, x in enumerate(chosen)]


def evaluate_recall(picked_times: list[float], key_events: list[float], *, tol_s: float = 0.1001) -> dict[str, Any]:
    hits = sum(1 for e in key_events if any(abs(pt - e) <= tol_s for pt in picked_times))
    total = len(key_events)
    return {
        "hits": hits,
        "total": total,
        "recall_pct": round((100.0 * hits / total) if total else 100.0, 2),
        "tol_s": tol_s,
    }


def _tc(t_s: float) -> str:
    ms = int(round(max(0.0, t_s) * 1000.0))
    return f"{ms // 60000}:{(ms // 1000) % 60:02d}.{ms % 1000:03d}"


def _read_frames_by_index(video: Path, indices: list[int], tw: int, th: int) -> dict[int, Any]:
    import cv2
    from PIL import Image

    cv2.setNumThreads(1)
    want = set(i for i in indices if i >= 0)
    if not want:
        return {}
    max_idx = max(want)
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video: {video}")
    got: dict[int, Any] = {}
    try:
        idx = 0
        while idx <= max_idx:
            if not cap.grab():
                break
            if idx in want:
                ok, bgr = cap.retrieve()
                if ok and bgr is not None:
                    small = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
                    rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                    got[idx] = Image.fromarray(rgb)
            idx += 1
    finally:
        cap.release()
    return got


def render_hook_and_moment_strips(
    video: Path,
    moments: list[dict[str, Any]],
    duration_s: float,
    out_dir: Path,
    *,
    fps: int = DEFAULT_FPS,
    hook_s: float = 3.0,
    hook_fps: float = 10.0,
    max_moments: int = 8,
    half_window_s: float = 0.2,
    strip_step_frames: int = 2,
    tw: int = 144,
    th: int = 256,
) -> dict[str, str]:
    """Render hook_strip.jpg (dense 0-3s) and moment_strips.jpg (consecutive frames per top moment) in ONE pass."""
    from PIL import Image, ImageDraw, ImageFont

    out_dir.mkdir(parents=True, exist_ok=True)
    # Hook frame indices (0..3s at hook_fps)
    hook_step = max(1, int(round(fps / max(1.0, hook_fps))))
    hook_end_idx = min(max(0, int(round(duration_s * fps)) - 1), int(round(hook_s * fps)))
    hook_indices = list(range(0, hook_end_idx + 1, hook_step))

    top_m = [m for m in moments if m["score"] > 0][:max_moments]
    half_f = max(1, int(round(half_window_s * fps)))
    moment_ranges: list[list[int]] = []
    for m in top_m:
        center = int(m["frame"])
        idxs = [max(0, min(max(0, int(round(duration_s * fps)) - 1), center + d)) for d in range(-half_f, half_f + 1, max(1, strip_step_frames))]
        moment_ranges.append(idxs)

    all_want = hook_indices + [i for r in moment_ranges for i in r]
    frames = _read_frames_by_index(video, all_want, tw, th)
    blank = Image.new("RGB", (tw, th), (20, 20, 24))
    fnt = ImageFont.load_default()
    pad, lab = 4, 20

    # 1. hook_strip.jpg (6 columns)
    h_cols = 6
    h_rows = max(1, math.ceil(len(hook_indices) / h_cols))
    h_img = Image.new("RGB", (h_cols * (tw + pad) + pad, h_rows * (th + lab + pad) + pad), (20, 20, 24))
    hd = ImageDraw.Draw(h_img)
    for k, fi in enumerate(hook_indices):
        r, c = divmod(k, h_cols)
        ox, oy = pad + c * (tw + pad), pad + r * (th + lab + pad)
        hd.text((ox + 2, oy + 3), f"F{fi} {_tc(fi / float(fps))}", fill=(159, 231, 255), font=fnt)
        h_img.paste(frames.get(fi, blank), (ox, oy + lab))
    hook_path = out_dir / "hook_strip.jpg"
    h_img.save(hook_path, quality=85)

    # 2. moment_strips.jpg (one row per top moment, peak frame highlighted red)
    m_cols = max((len(r) for r in moment_ranges), default=1)
    m_h = max(1, len(top_m)) * (th + lab * 2 + pad) + pad
    m_img = Image.new("RGB", (m_cols * (tw + pad) + pad, max(120, m_h)), (20, 20, 24))
    md = ImageDraw.Draw(m_img)
    for mi, (m, idxs) in enumerate(zip(top_m, moment_ranges)):
        oy = pad + mi * (th + lab * 2 + pad)
        md.text(
            (pad, oy + 2),
            f"#{m['rank']} t={m['t_s']:.2f}s (F{m['frame']}) score={m['score']:.1f} kind={m['kind']}" + (" [HOOK]" if m["in_hook"] else ""),
            fill=(255, 220, 110), font=fnt,
        )
        for ci, fi in enumerate(idxs):
            ox = pad + ci * (tw + pad)
            md.text((ox + 2, oy + lab + 2), f"F{fi} {_tc(fi / float(fps))}", fill=(159, 231, 255), font=fnt)
            m_img.paste(frames.get(fi, blank), (ox, oy + lab * 2))
            if abs(fi - int(m["frame"])) <= max(1, strip_step_frames // 2):
                md.rectangle([ox - 1, oy + lab * 2 - 1, ox + tw, oy + lab * 2 + th], outline=(255, 70, 70), width=2)
    moments_path = out_dir / "moment_strips.jpg"
    m_img.save(moments_path, quality=85)
    return {"hook_strip": str(hook_path), "moment_strips": str(moments_path)}


def _load_key_events(key_cuts: Path | None, key_text: Path | None, max_s: float) -> list[float]:
    ev: set[float] = set()
    if key_cuts and key_cuts.is_file():
        for x in (json.loads(key_cuts.read_text(encoding="utf-8")).get("cuts") or []):
            ev.add(round(float(x), 2))
    if key_text and key_text.is_file():
        tx = json.loads(key_text.read_text(encoding="utf-8"))
        for x in (tx.get("all_text") or tx.get("text") or []):
            if "start_s" in x:
                ev.add(round(float(x["start_s"]), 2))
        for x in (tx.get("layers") or []):
            if "start_s" in x:
                ev.add(round(float(x["start_s"]), 2))
    filtered = sorted(e for e in ev if 0.1 < e < max_s - 0.1)
    dedup: list[float] = []
    for e in filtered:
        if not dedup or e - dedup[-1] > 0.1:
            dedup.append(e)
    return dedup


def run_picker(
    clip: Path,
    out_dir: Path,
    *,
    fps: int = DEFAULT_FPS,
    max_s: float | None = None,
    budget: int | None = None,
    key_cuts: Path | None = None,
    key_text: Path | None = None,
    write_strips: bool = True,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    gray = load_gray_frames(clip, fps=fps, max_s=max_s)
    dur = len(gray) / float(fps) if len(gray) else 0.0
    scores = score_frame_changes(gray, fps=fps)
    peaks = pick_peaks(scores, gap=max(1, int(round(0.2 * fps))))
    onsets = detect_sfx_onsets(clip, max_s=max_s)
    moments = allocate_moments(peaks, scores, dur, fps=fps, sfx_onsets=onsets, budget=budget)

    recall: dict[str, Any] = {}
    if key_cuts or key_text:
        events = _load_key_events(key_cuts, key_text, dur)
        picked_t = [m["t_s"] for m in moments if m["score"] > 0]
        recall = {
            "all": evaluate_recall(picked_t, events),
            "at_2x_events": evaluate_recall(picked_t[: max(1, 2 * len(events))], events),
            "at_3x_events": evaluate_recall(picked_t[: max(1, 3 * len(events))], events),
        }

    strips: dict[str, str] = {}
    if write_strips and len(gray) > 0:
        strips = render_hook_and_moment_strips(clip, moments, dur, out_dir, fps=fps)

    payload = {
        "schema_version": "r1.moments.v1",
        "clip": str(clip),
        "duration_s": round(dur, 3),
        "total_frames": int(len(gray)),
        "fps": fps,
        "moments_count": len(moments),
        "recall": recall,
        "strips": strips,
        "moments": moments,
    }
    (out_dir / "moments.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clip", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--fps", type=int, default=DEFAULT_FPS)
    ap.add_argument("--max-s", type=float, default=None)
    ap.add_argument("--budget", type=int, default=None)
    ap.add_argument("--key-cuts", type=Path, default=None)
    ap.add_argument("--key-text", type=Path, default=None)
    ap.add_argument("--no-strips", action="store_true")
    args = ap.parse_args(argv)
    res = run_picker(
        args.clip, args.out,
        fps=args.fps, max_s=args.max_s, budget=args.budget,
        key_cuts=args.key_cuts, key_text=args.key_text,
        write_strips=not args.no_strips,
    )
    print(json.dumps({
        "moments_count": res["moments_count"],
        "total_frames": res["total_frames"],
        "recall": res["recall"],
        "out": str(args.out),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
