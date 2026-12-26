#!/usr/bin/env python3
"""Shared pure video-inspection helpers reused by preflight, mypasakon_checker, and bl_checker.

Centralizes the exact empty-frame + single-frame-dip logic from tools/bl_checker.py so
MYPASAKON and BLACK LIQUIDITY cannot drift on mechanical video gates.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

CANVAS_W, CANVAS_H = 1080, 1920
EMPTY_FRAME_W, EMPTY_FRAME_H, EMPTY_FRAME_FPS = 270, 480, 30
EMPTY_FRAME_STD_THRESHOLD = 12.0
EMPTY_FRAME_IGNORE_BEFORE = 0.25
DIP_MIN_GAP = 40.0
DIP_MAX_RATIO = 0.5
END_MOTION_DIFF_THRESHOLD = 0.3
END_MOTION_PIXEL_DELTA = 8.0
END_MOTION_MIN_CHANGED_PCT = 0.0004  # >=0.04% moving pixels counts as active UI/chart motion on solid bg
END_MOTION_MIN_FROZEN_RUN = 5  # >=5 consecutive frames (~0.17s @30fps) triggers freeze flag
FREEZE_DETECT_NOISE_DB = "-50dB"
FREEZE_DETECT_MIN_DURATION_S = 1.5

_FREEZE_START_RE = re.compile(r"(?:lavfi\.freezedetect\.)?freeze_start[:=]\s*([0-9]+(?:\.[0-9]+)?)")
_FREEZE_END_RE = re.compile(r"(?:lavfi\.freezedetect\.)?freeze_end[:=]\s*([0-9]+(?:\.[0-9]+)?)")
_FREEZE_DUR_RE = re.compile(r"(?:lavfi\.freezedetect\.)?freeze_duration[:=]\s*([0-9]+(?:\.[0-9]+)?)")


def parse_freezedetect_output(
    stderr: str,
    *,
    duration_s: float = 0.0,
    min_duration_s: float = FREEZE_DETECT_MIN_DURATION_S,
) -> list[dict[str, float]]:
    """Parse ffmpeg ``freezedetect`` stderr into ``[{start_s, end_s, duration_s}, ...]``.

    Catches both closed freeze spans (``freeze_duration >= min_duration_s``) and trailing open
    ``freeze_start`` intervals running to ``duration_s``.
    """
    freezes: list[dict[str, float]] = []
    cur_start: float | None = None
    cur_dur: float | None = None
    for line in (stderr or "").splitlines():
        ms = _FREEZE_START_RE.search(line)
        if ms:
            cur_start = float(ms.group(1))
            cur_dur = None
            continue
        md = _FREEZE_DUR_RE.search(line)
        if md:
            cur_dur = float(md.group(1))
            if cur_start is not None:
                end_s = cur_start + cur_dur
                if cur_dur >= min_duration_s:
                    freezes.append({
                        "start_s": round(cur_start, 3),
                        "end_s": round(end_s, 3),
                        "duration_s": round(cur_dur, 3),
                    })
                cur_start = None
                cur_dur = None
            continue
        me = _FREEZE_END_RE.search(line)
        if me and cur_start is not None:
            end_s = float(me.group(1))
            dur = cur_dur if cur_dur is not None else max(0.0, end_s - cur_start)
            if dur >= min_duration_s:
                freezes.append({
                    "start_s": round(cur_start, 3),
                    "end_s": round(end_s, 3),
                    "duration_s": round(dur, 3),
                })
            cur_start = None
            cur_dur = None
    # Trailing open freeze_start running until the end of the clip.
    if cur_start is not None and duration_s > cur_start:
        dur = duration_s - cur_start
        if dur >= min_duration_s:
            freezes.append({
                "start_s": round(cur_start, 3),
                "end_s": round(duration_s, 3),
                "duration_s": round(dur, 3),
            })
    return freezes


def detect_fullclip_freezes(
    video_path: Path,
    *,
    duration_s: float | None = None,
    noise_db: str = FREEZE_DETECT_NOISE_DB,
    min_duration_s: float = FREEZE_DETECT_MIN_DURATION_S,
    runner: Any = None,
) -> list[dict[str, float]]:
    """Run full-clip ``ffmpeg -vf freezedetect=n=<noise_db>:d=<min_duration_s> -an -f null -``.

    Fails closed (raises RuntimeError) if ffmpeg fails to run or returns non-zero.
    """
    dur = float(duration_s) if duration_s is not None else ffprobe_media(video_path)["duration_s"]
    cmd = [
        "ffmpeg", "-nostats", "-i", str(video_path),
        "-vf", f"freezedetect=n={noise_db}:d={min_duration_s}",
        "-an", "-f", "null", "-",
    ]
    run_fn = runner or subprocess.run
    proc = run_fn(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "ffmpeg freezedetect failed").strip().splitlines()
        raise RuntimeError(f"freezedetect failed on {video_path.name}: {tail[-1] if tail else 'unknown'}")
    return parse_freezedetect_output(proc.stderr or "", duration_s=dur, min_duration_s=min_duration_s)


def format_freeze_error(freezes: list[dict[str, float]]) -> str:
    spans = ", ".join(
        f"[{f['start_s']:.2f}s..{f['end_s']:.2f}s ({f['duration_s']:.2f}s)]"
        for f in freezes[:10]
    )
    extra = f" (+{len(freezes) - 10} more)" if len(freezes) > 10 else ""
    return f"fullclip_freeze: {spans}{extra}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_fps(rate: str | None) -> float:
    if not rate or rate in ("0/0", "N/A"):
        return 0.0
    if "/" in rate:
        num, den = rate.split("/", 1)
        try:
            d = float(den)
            return float(num) / d if d else 0.0
        except ValueError:
            return 0.0
    try:
        return float(rate)
    except ValueError:
        return 0.0


def ffprobe_media(path: Path) -> dict[str, Any]:
    """Return structured probe info or raise ValueError on corrupt/0-byte/missing-moov files."""
    if not path.is_file():
        raise ValueError(f"missing file: {path}")
    size = path.stat().st_size
    if size == 0:
        raise ValueError(f"0-byte file: {path}")
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "ffprobe failed").strip().splitlines()
        raise ValueError(f"ffprobe failed on {path.name}: {msg[-1] if msg else 'unknown'}")
    info = json.loads(proc.stdout or "{}")
    streams = info.get("streams") or []
    fmt = info.get("format") or {}
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur = float(fmt.get("duration") or (vstream or {}).get("duration") or (astream or {}).get("duration") or 0.0)
    return {
        "bytes": size,
        "duration_s": dur,
        "has_video": vstream is not None,
        "has_audio": astream is not None,
        "width": int(vstream["width"]) if vstream and vstream.get("width") else 0,
        "height": int(vstream["height"]) if vstream and vstream.get("height") else 0,
        "fps": round(parse_fps((vstream or {}).get("r_frame_rate") or (vstream or {}).get("avg_frame_rate")), 3),
        "raw": info,
    }


def measure_loudness(video_or_audio: Path) -> tuple[float, float]:
    """Return (integrated_lufs, true_peak_dbtp) using ffmpeg ebur128."""
    proc = subprocess.run(
        ["ffmpeg", "-nostats", "-i", str(video_or_audio),
         "-filter_complex", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, timeout=120,
    )
    m_i = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr)
    m_tp = re.findall(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", proc.stderr)
    lufs = float(m_i[-1]) if m_i else -99.0
    tp = float(m_tp[-1]) if m_tp else 99.0
    return lufs, tp


def detect_empty_and_dip_frames(
    means: list[float],
    stds: list[float],
    fps: int = EMPTY_FRAME_FPS,
    ignore_before: float = EMPTY_FRAME_IGNORE_BEFORE,
) -> list[float]:
    """Pure detector for flat/dark frames and single-frame dips (bl_checker.py §1 parity)."""
    flagged: set[float] = set()
    times = [round(i / fps, 3) for i in range(len(stds))]
    for t, s in zip(times, stds):
        if t >= ignore_before and s < EMPTY_FRAME_STD_THRESHOLD:
            flagged.add(t)
    for i in range(1, len(means) - 1):
        if times[i] < ignore_before:
            continue
        left, cur, right = means[i - 1], means[i], means[i + 1]
        darker = min(left, right)
        if darker - cur >= DIP_MIN_GAP and (darker <= 0 or cur <= darker * DIP_MAX_RATIO):
            flagged.add(times[i])
    return sorted(flagged)


def detect_end_freeze(
    frame_diffs: list[float],
    threshold: float = END_MOTION_DIFF_THRESHOLD,
    min_run: int = END_MOTION_MIN_FROZEN_RUN,
    changed_pcts: list[float] | None = None,
    min_changed_pct: float = END_MOTION_MIN_CHANGED_PCT,
) -> int:
    """Return length of the longest consecutive near-zero motion run in the tail window."""
    longest = 0
    cur = 0
    for idx, d in enumerate(frame_diffs):
        localized_motion = (
            changed_pcts is not None
            and idx < len(changed_pcts)
            and changed_pcts[idx] >= min_changed_pct
        )
        if d < threshold and not localized_motion:
            cur += 1
            if cur > longest:
                longest = cur
        else:
            cur = 0
    return longest if longest >= min_run else 0


def check_redzone_box(box: dict[str, float], redzone: dict[str, Any]) -> list[str]:
    """Return violation messages if a drawn text/logo box enters TikTok RedZone bounds."""
    errs: list[str] = []
    x0 = float(box.get("x", 0))
    y0 = float(box.get("y", 0))
    x1 = x0 + float(box.get("w", 0))
    y1 = y0 + float(box.get("h", 0))
    label = str(box.get("id") or "box")

    sx0, sx1 = redzone["safe_x"]
    if x0 < sx0 or x1 > sx1:
        errs.append(f"{label}: horizontal bounds [{x0:.0f},{x1:.0f}] outside safe_x [{sx0},{sx1}]")
    if y0 < redzone["safe_y_top"]:
        errs.append(f"{label}: top {y0:.0f} above safe_y_top {redzone['safe_y_top']}")

    rail = redzone["right_rail_block"]
    ry0, ry1 = rail["y_range"]
    if y1 > ry0 and y0 < ry1 and x1 > rail["x_min"]:
        errs.append(f"{label}: right edge {x1:.0f} enters right_rail x>{rail['x_min']} during y={ry0}..{ry1}")

    by0, by1 = redzone["bottom_block_y"]
    if y1 > by0 and y0 < by1:
        errs.append(f"{label}: vertical bounds [{y0:.0f},{y1:.0f}] collide bottom_block_y [{by0},{by1}]")
    return errs
