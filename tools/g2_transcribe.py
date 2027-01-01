#!/usr/bin/env python3
"""Host-only URL -> video_grab -> faster-whisper turbo (th, int8, vad off) -> Drive REST -> md5 verify -> delete mp4.

Non-root rooms (e.g. sompong/coo) MUST NEVER call this module directly or hold Drive tokens;
they enqueue a `type=transcribe` job via `tools/g2_queue.py add --by coo --url <url>`.

Safety invariants:
  - Allowed URLs: HTTPS on YouTube / TikTok domains only (no userinfo, IPs, or arbitrary paths).
  - Free disk space < min_free_gb (default 5.0 GB) refuses to download.
  - Drive folder ID comes from config/video-transcripts.yaml; empty stops BEFORE upload.
  - Drive REST OAuth helper (ilag_rest) is lazy-imported ONLY inside upload_and_verify_drive().
  - Local downloaded .mp4 is deleted ONLY AFTER every uploaded file's md5Checksum read back
    directly by Drive file ID matches the local MD5, and ONLY if the file lives inside this
    job's download folder. On any mismatch, keep the .mp4 and exit non-zero (FAILED).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_CONFIG_PATH = Path(os.environ.get("VIDEO_TRANSCRIPTS_CONFIG", str(REPO_ROOT / "config" / "video-transcripts.yaml")))
DEFAULT_TRIGGERS_CONFIG_PATH = Path(
    os.environ.get("KNOWLEDGE_VISUAL_TRIGGERS_CONFIG", str(REPO_ROOT / "config" / "knowledge-visual-triggers.yaml"))
)
DEFAULT_ALLOWED_DOMAINS = ("youtube.com", "youtu.be", "tiktok.com")
DEFAULT_YOUTUBE_SLIDE_HOSTS = ("youtube.com", "youtu.be")
SLIDES_MODES = ("off", "auto", "force")
ALLOWED_VIDEO_EXTENSIONS = (".mp4", ".mov", ".webm", ".mkv")
DEFAULT_CLIP_ROOTS = (
    Path("/opt/MoonieXHQ/Work"),
    Path("/opt/MoonieXHQ/Projects/MoonieX/SomPong/work/media"),
    Path(tempfile.gettempdir()),
)
_SECRET_PATH_PARTS = frozenset({".ssh", ".gnupg", ".aws", ".config", ".infisical", "secrets", "credentials"})
_SECRET_NAME_PREFIXES = (".env", "id_rsa", "id_ed25519", "credentials", "secret")
LOCAL_LOCK = "/opt/MoonieXHQ/Work/video-breakdown-g2/heavy.lock"
LOCAL_MAX_MEM = "2500M"


def default_clip_roots() -> list[Path]:
    """Return allowed local clip roots for transcribe --clip (honours G2_TRANSCRIBE_CLIP_ROOTS)."""
    env_raw = os.environ.get("G2_TRANSCRIBE_CLIP_ROOTS", "").strip()
    if env_raw:
        return [Path(p) for p in env_raw.split(os.pathsep) if p.strip()]
    return list(DEFAULT_CLIP_ROOTS)


def _default_youtube_slides_config() -> dict[str, Any]:
    return {
        "allowed_hosts": list(DEFAULT_YOUTUBE_SLIDE_HOSTS),
        "probe_fractions": [0.15, 0.40, 0.65, 0.85],
        "min_duration_s": 20.0,
        "probe_width": 320,
        "probe_min_flat_block_ratio": 0.40,
        "probe_min_sharp_edge_ratio": 0.022,
        "probe_min_matching_frames": 2,
        "sample_fps": 0.5,
        "scene_threshold": 0.08,
        "min_slide_gap_s": 4.0,
        "dhash_roi_x_frac": [0.04, 0.78],
        "dhash_roi_y_frac": [0.04, 0.88],
        "dhash_min_hamming": 7,
        "dhash_history_window": 3,
        "max_slides_per_video": 20,
    }


def _parse_frac_pair(raw: Any, default: list[float]) -> list[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return list(default)
    lo = max(0.0, min(1.0, float(raw[0])))
    hi = max(0.0, min(1.0, float(raw[1])))
    if hi <= lo:
        return list(default)
    return [lo, hi]


def _parse_youtube_slides_config(raw: Any) -> dict[str, Any]:
    cfg = _default_youtube_slides_config()
    if not isinstance(raw, dict):
        return cfg
    hosts = [str(h).strip().lower().lstrip(".").rstrip(".") for h in (raw.get("allowed_hosts") or []) if str(h).strip()]
    if hosts:
        cfg["allowed_hosts"] = hosts
    fracs = [max(0.0, min(0.99, float(x))) for x in (raw.get("probe_fractions") or [])]
    if fracs:
        cfg["probe_fractions"] = fracs
    if raw.get("min_duration_s") is not None:
        cfg["min_duration_s"] = max(0.0, float(raw["min_duration_s"]))
    if raw.get("probe_width") is not None:
        cfg["probe_width"] = max(64, int(raw["probe_width"]))
    if raw.get("probe_min_flat_block_ratio") is not None:
        cfg["probe_min_flat_block_ratio"] = max(0.0, min(1.0, float(raw["probe_min_flat_block_ratio"])))
    if raw.get("probe_min_sharp_edge_ratio") is not None:
        cfg["probe_min_sharp_edge_ratio"] = max(0.0, min(1.0, float(raw["probe_min_sharp_edge_ratio"])))
    if raw.get("probe_min_matching_frames") is not None:
        cfg["probe_min_matching_frames"] = max(1, int(raw["probe_min_matching_frames"]))
    if raw.get("sample_fps") is not None:
        cfg["sample_fps"] = max(0.01, float(raw["sample_fps"]))
    if raw.get("scene_threshold") is not None:
        cfg["scene_threshold"] = max(0.0, min(1.0, float(raw["scene_threshold"])))
    if raw.get("min_slide_gap_s") is not None:
        cfg["min_slide_gap_s"] = max(0.0, float(raw["min_slide_gap_s"]))
    cfg["dhash_roi_x_frac"] = _parse_frac_pair(raw.get("dhash_roi_x_frac"), cfg["dhash_roi_x_frac"])
    cfg["dhash_roi_y_frac"] = _parse_frac_pair(raw.get("dhash_roi_y_frac"), cfg["dhash_roi_y_frac"])
    if raw.get("dhash_min_hamming") is not None:
        cfg["dhash_min_hamming"] = max(0, min(64, int(raw["dhash_min_hamming"])))
    if raw.get("dhash_history_window") is not None:
        cfg["dhash_history_window"] = max(1, int(raw["dhash_history_window"]))
    if raw.get("max_slides_per_video") is not None:
        cfg["max_slides_per_video"] = max(1, int(raw["max_slides_per_video"]))
    return cfg


def normalize_slides_mode(value: Any) -> str:
    """Normalize --slides flag to one of: 'off', 'auto', 'force'."""
    if value is True:
        return "auto"
    if value is False or value is None:
        return "off"
    text = str(value).strip().lower()
    if text == "":
        return "off"
    if text == "true":
        return "auto"
    if text == "false":
        return "off"
    if text not in SLIDES_MODES:
        raise ValueError(f"invalid --slides mode {value!r}; expected one of {', '.join(SLIDES_MODES)}")
    return text


def is_youtube_url(url: str, allowed_hosts: Sequence[str] = DEFAULT_YOUTUBE_SLIDE_HOSTS) -> bool:
    """Return True only when url's hostname matches an allowed YouTube host (exact or subdomain)."""
    u = (url or "").strip()
    if not u or any(ch.isspace() or ord(ch) < 32 for ch in u):
        return False
    try:
        parsed = urlsplit(u)
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    norm_hosts = tuple(str(h).strip().lower().lstrip(".").rstrip(".") for h in allowed_hosts if str(h).strip())
    return any(host == h or host.endswith("." + h) for h in norm_hosts)


def load_visual_triggers_config(path: Path | None = None) -> dict[str, Any]:
    """Load config/knowledge-visual-triggers.yaml (phrases and caps live in YAML only)."""
    cfg_path = path or DEFAULT_TRIGGERS_CONFIG_PATH
    if not cfg_path.is_file():
        return {
            "version": 1,
            "strong_phrases": [],
            "weak_words": [],
            "frame_offsets_s": [0.5, 2.0],
            "merge_window_s": 10.0,
            "max_frames_per_video": 6,
            "youtube_slides": _default_youtube_slides_config(),
        }
    import yaml

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"visual triggers config must be a YAML mapping: {cfg_path}")
    strong = [str(p).strip() for p in (raw.get("strong_phrases") or []) if str(p).strip()]
    weak = [str(w).strip() for w in (raw.get("weak_words") or []) if str(w).strip()]
    offsets = [float(x) for x in (raw.get("frame_offsets_s") or [0.5, 2.0])]
    merge_window = max(0.0, float(raw.get("merge_window_s") if raw.get("merge_window_s") is not None else 10.0))
    max_frames = max(0, int(raw.get("max_frames_per_video") if raw.get("max_frames_per_video") is not None else 6))
    return {
        "version": int(raw.get("version") or 1),
        "strong_phrases": strong,
        "weak_words": weak,
        "frame_offsets_s": offsets,
        "merge_window_s": merge_window,
        "max_frames_per_video": max_frames,
        "youtube_slides": _parse_youtube_slides_config(raw.get("youtube_slides")),
    }


def _has_secret_path_component(path: Path) -> bool:
    for part in path.parts:
        low = part.lower()
        if low in _SECRET_PATH_PARTS:
            return True
    name_low = path.name.lower()
    if any(name_low == p or name_low.startswith(p + ".") or name_low.startswith(p + "_") for p in _SECRET_NAME_PREFIXES):
        return True
    return False


def validate_transcribe_clip(raw_path: str | Path, allowed_roots: tuple[Path, ...] | list[Path] | None = None) -> Path:
    """Strictly validate a local --clip path inside CLIP_ROOTS; reject symlinks, secrets, and escapes."""
    text = str(raw_path or "").strip()
    if not text:
        raise ValueError("empty clip path")
    if "\x00" in text or any(ord(ch) < 32 for ch in text):
        raise ValueError("clip path contains control characters")

    p = Path(text)
    if p.is_symlink():
        raise ValueError(f"symlinks are refused for --clip: {p}")

    roots = list(allowed_roots) if allowed_roots is not None else default_clip_roots()
    if not roots:
        raise ValueError("no allowed CLIP_ROOTS configured")
    resolved_roots = [r.resolve() for r in roots]

    # Reject if any component inside the caller-supplied path below an allowed root is a symlink.
    for root, root_res in zip(roots, resolved_roots):
        for cand_root in (root, root_res):
            try:
                rel = p.relative_to(cand_root)
            except ValueError:
                continue
            cur = cand_root
            for part in rel.parts:
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError(f"symlink component refused for --clip: {cur}")

    try:
        resolved = p.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"clip file does not exist or is unreadable: {p}") from exc

    matched_root: Path | None = None
    for root_res in resolved_roots:
        if resolved.is_relative_to(root_res):
            matched_root = root_res
            break
    if matched_root is None:
        raise ValueError(f"clip must be under {' or '.join(str(r) for r in resolved_roots)}: {resolved}")

    rel_final = resolved.relative_to(matched_root)
    if _has_secret_path_component(rel_final):
        raise ValueError(f"secret-like path refused for --clip: {rel_final}")

    if resolved.suffix.lower() not in ALLOWED_VIDEO_EXTENSIONS:
        raise ValueError(f"unsupported video extension {resolved.suffix!r}; allowed: {', '.join(ALLOWED_VIDEO_EXTENSIONS)}")

    st = os.lstat(resolved)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f"clip must be a regular non-symlink file: {resolved}")
    return resolved


def plan_visual_triggers(
    segs: list[dict[str, Any]],
    *,
    duration_s: float | None = None,
    triggers_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Zero-LLM word-match visual trigger planner (strong phrases -> frames, weak words -> markers only)."""
    cfg = triggers_cfg if triggers_cfg is not None else load_visual_triggers_config()
    strong_phrases = list(cfg.get("strong_phrases") or [])
    weak_words = list(cfg.get("weak_words") or [])
    offsets = [float(x) for x in (cfg.get("frame_offsets_s") or [0.5, 2.0])]
    merge_window = float(cfg.get("merge_window_s") if cfg.get("merge_window_s") is not None else 10.0)
    max_frames = int(cfg.get("max_frames_per_video") if cfg.get("max_frames_per_video") is not None else 6)

    raw_strong: list[dict[str, Any]] = []
    weak_markers: list[dict[str, Any]] = []
    ordered_segs = sorted(segs or [], key=lambda s: float(s.get("start_s") or 0.0))

    for seg in ordered_segs:
        txt = str(seg.get("text") or "")
        if not txt:
            continue
        t0 = max(0.0, float(seg.get("start_s") or 0.0))
        t1 = max(t0, float(seg.get("end_s") if seg.get("end_s") is not None else t0))
        matched_strong = [p for p in strong_phrases if p and p in txt]
        if matched_strong:
            raw_strong.append({
                "timestamp_s": round(t0, 3),
                "end_s": round(t1, 3),
                "matched_phrases": matched_strong,
                "text": txt.strip(),
            })
        for w in weak_words:
            if w and w in txt:
                weak_markers.append({
                    "timestamp_s": round(t0, 3),
                    "word": w,
                    "text": txt.strip(),
                    "frames_cut": 0,
                })

    # Merge strong hits within merge_window_s of the cluster start.
    merged_hits: list[dict[str, Any]] = []
    for hit in raw_strong:
        if merged_hits and (hit["timestamp_s"] - merged_hits[-1]["timestamp_s"]) <= merge_window:
            cur = merged_hits[-1]
            for ph in hit["matched_phrases"]:
                if ph not in cur["matched_phrases"]:
                    cur["matched_phrases"].append(ph)
            cur["merged_timestamps_s"].append(hit["timestamp_s"])
            cur["end_s"] = max(cur["end_s"], hit["end_s"])
        else:
            merged_hits.append({
                "timestamp_s": hit["timestamp_s"],
                "end_s": hit["end_s"],
                "matched_phrases": list(hit["matched_phrases"]),
                "merged_timestamps_s": [hit["timestamp_s"]],
                "text": hit["text"],
            })

    dur_limit: float | None = None
    if duration_s is not None and float(duration_s) >= 0.0:
        d = float(duration_s)
        dur_limit = round(max(0.0, d - 0.05), 3) if d > 0.1 else round(d, 3)

    planned_frames: list[dict[str, Any]] = []
    capped = False
    for hit_idx, hit in enumerate(merged_hits, start=1):
        for off in offsets:
            if len(planned_frames) >= max_frames:
                capped = True
                break
            ts = max(0.0, hit["timestamp_s"] + off)
            if dur_limit is not None:
                ts = min(ts, dur_limit)
            ts = round(ts, 3)
            frame_idx = len(planned_frames) + 1
            ms = int(round(ts * 1000))
            planned_frames.append({
                "index": frame_idx,
                "hit_index": hit_idx,
                "offset_s": off,
                "timestamp_s": ts,
                "phrases": list(hit["matched_phrases"]),
                "filename": f"frame_{frame_idx:02d}_{ms:06d}ms.jpg",
            })
        if len(planned_frames) >= max_frames and hit_idx < len(merged_hits):
            capped = True
            break

    return {
        "config_version": int(cfg.get("version") or 1),
        "merge_window_s": merge_window,
        "max_frames_per_video": max_frames,
        "frame_offsets_s": offsets,
        "raw_strong_count": len(raw_strong),
        "strong_hits": merged_hits,
        "weak_markers": weak_markers,
        "weak_marker_count": len(weak_markers),
        "planned_frames": planned_frames,
        "capped": capped,
        "duration_s": round(float(duration_s), 3) if duration_s is not None else None,
    }


def extract_trigger_frames(
    video_path: Path,
    frames_dir: Path,
    plan: dict[str, Any],
    *,
    runner: Callable[..., Any] = subprocess.run,
    timeout_s: int = 60,
) -> tuple[list[Path], dict[str, Any]]:
    """Cut HEVC-safe single frames (`ffmpeg -threads 1`) for planned strong hits."""
    planned = list(plan.get("planned_frames") or [])
    if not planned:
        return [], {**plan, "frames": [], "frame_count": 0}

    frames_dir.mkdir(parents=True, exist_ok=True)
    extracted_paths: list[Path] = []
    frame_records: list[dict[str, Any]] = []
    for item in planned:
        out_path = frames_dir / str(item["filename"])
        cmd = [
            "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
            "-ss", f"{float(item['timestamp_s']):.3f}",
            "-i", str(video_path),
            "-frames:v", "1", "-q:v", "3", "-y", str(out_path),
        ]
        try:
            proc = runner(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
            ok = proc.returncode == 0 and out_path.is_file()
            err = "" if ok else (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:200]
        except (OSError, subprocess.SubprocessError) as exc:
            ok = False
            err = f"{type(exc).__name__}: {exc}"[:200]
        rec = {**item, "path": str(out_path), "ok": ok, "error": err}
        frame_records.append(rec)
        if ok:
            extracted_paths.append(out_path)

    return extracted_paths, {**plan, "frames": frame_records, "frame_count": len(extracted_paths)}


def score_slide_like_frame(image_path: Path, yt_cfg: dict[str, Any]) -> dict[str, Any]:
    """Score whether a frame looks like a slide/chart/IDE screen (flat canvas + crisp edges)."""
    from PIL import Image

    probe_width = max(64, int(yt_cfg.get("probe_width") or 320))
    min_flat = float(yt_cfg.get("probe_min_flat_block_ratio") if yt_cfg.get("probe_min_flat_block_ratio") is not None else 0.40)
    min_sharp = float(yt_cfg.get("probe_min_sharp_edge_ratio") if yt_cfg.get("probe_min_sharp_edge_ratio") is not None else 0.022)

    with Image.open(image_path) as im:
        gray = im.convert("L")
        w, h = gray.size
        target_w = probe_width
        target_h = max(64, round(h * target_w / max(1, w)))
        if (w, h) != (target_w, target_h):
            gray = gray.resize((target_w, target_h), Image.Resampling.BILINEAR)
        data = gray.tobytes()

    bw = target_w // 8
    bh = target_h // 8
    total_blocks = bw * bh
    flat_blocks = 0
    for by in range(bh):
        row_start = by * 8
        for bx in range(bw):
            x0 = bx * 8
            bmin = 255
            bmax = 0
            for dy in range(8):
                base = (row_start + dy) * target_w + x0
                chunk = data[base : base + 8]
                cmin = min(chunk)
                cmax = max(chunk)
                if cmin < bmin:
                    bmin = cmin
                if cmax > bmax:
                    bmax = cmax
            if (bmax - bmin) <= 12:
                flat_blocks += 1
    flat_block_ratio = flat_blocks / float(max(1, total_blocks))

    sharp_edges = 0
    total_pairs = target_h * (target_w - 1) + (target_h - 1) * target_w
    for y in range(target_h):
        base = y * target_w
        row = data[base : base + target_w]
        for x in range(target_w - 1):
            if abs(row[x + 1] - row[x]) >= 28:
                sharp_edges += 1
        if y < target_h - 1:
            next_base = base + target_w
            next_row = data[next_base : next_base + target_w]
            for x in range(target_w):
                if abs(next_row[x] - row[x]) >= 28:
                    sharp_edges += 1
    sharp_edge_ratio = sharp_edges / float(max(1, total_pairs))

    is_slide = (flat_block_ratio >= min_flat) and (sharp_edge_ratio >= min_sharp)
    return {
        "flat_block_ratio": round(flat_block_ratio, 4),
        "sharp_edge_ratio": round(sharp_edge_ratio, 4),
        "is_slide": bool(is_slide),
    }


def compute_roi_dhash(
    image_path: Path,
    roi_x: tuple[float, float] = (0.04, 0.78),
    roi_y: tuple[float, float] = (0.04, 0.88),
) -> int:
    """Compute a 64-bit horizontal dHash inside the slide ROI (excludes corner webcam PiP zones)."""
    from PIL import Image

    with Image.open(image_path) as im:
        gray = im.convert("L")
        w, h = gray.size
        x0 = max(0, min(w - 1, int(w * float(roi_x[0]))))
        y0 = max(0, min(h - 1, int(h * float(roi_y[0]))))
        x1 = min(w, max(x0 + 9, int(w * float(roi_x[1]))))
        y1 = min(h, max(y0 + 8, int(h * float(roi_y[1]))))
        cropped = gray.crop((x0, y0, x1, y1)).resize((9, 8), Image.Resampling.BILINEAR)
        raw = cropped.tobytes()

    val = 0
    bit = 0
    for y in range(8):
        base = y * 9
        for x in range(8):
            if raw[base + x + 1] > raw[base + x]:
                val |= 1 << bit
            bit += 1
    return val


def hamming_distance_64(a: int, b: int) -> int:
    """Return Hamming distance between two 64-bit dHash integers."""
    return ((int(a) ^ int(b)) & ((1 << 64) - 1)).bit_count()


def probe_youtube_slides(
    video_path: Path,
    out_dir: Path,
    *,
    duration_s: float | None,
    yt_cfg: dict[str, Any],
    slides_mode: str = "auto",
    frame_runner: Callable[..., Any] = subprocess.run,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Stage 1: extract low-res probe frames across a YouTube video to check if slides are present."""
    mode = normalize_slides_mode(slides_mode)
    if mode == "force":
        return {
            "mode": mode,
            "status": "forced",
            "detected": True,
            "reason": "forced",
            "probe_frames": [],
            "matching_count": 0,
        }
    if duration_s is None:
        return {
            "mode": mode,
            "status": "skipped_no_duration",
            "detected": False,
            "reason": "duration_unknown",
            "probe_frames": [],
            "matching_count": 0,
        }
    dur = float(duration_s)
    min_dur = float(yt_cfg.get("min_duration_s") if yt_cfg.get("min_duration_s") is not None else 20.0)
    if dur < min_dur:
        return {
            "mode": mode,
            "status": "skipped_short",
            "detected": False,
            "reason": "duration_below_min",
            "duration_s": round(dur, 3),
            "probe_frames": [],
            "matching_count": 0,
        }

    probe_width = max(64, int(yt_cfg.get("probe_width") or 320))
    fractions = [float(f) for f in (yt_cfg.get("probe_fractions") or [0.15, 0.40, 0.65, 0.85])]
    min_matches = max(1, int(yt_cfg.get("probe_min_matching_frames") or 2))
    dur_limit = max(0.0, dur - 0.05) if dur > 0.1 else max(0.0, dur)
    probe_dir = out_dir / "_slide_probe"
    probe_dir.mkdir(parents=True, exist_ok=True)
    probe_records: list[dict[str, Any]] = []
    matching_count = 0
    try:
        for idx, frac in enumerate(fractions, start=1):
            ts = round(min(dur_limit, max(0.0, dur * frac)), 3)
            probe_jpg = probe_dir / f"probe_{idx:02d}.jpg"
            cmd = [
                "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
                "-ss", f"{ts:.3f}",
                "-i", str(video_path),
                "-frames:v", "1",
                "-vf", f"scale={probe_width}:-2",
                "-q:v", "4", "-y", str(probe_jpg),
            ]
            try:
                proc = frame_runner(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
                ok = proc.returncode == 0 and probe_jpg.is_file()
                err = "" if ok else (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:200]
            except (OSError, subprocess.SubprocessError) as exc:
                ok = False
                err = f"{type(exc).__name__}: {exc}"[:200]
            rec: dict[str, Any] = {"index": idx, "fraction": frac, "timestamp_s": ts, "ok": ok}
            if ok:
                score = score_slide_like_frame(probe_jpg, yt_cfg)
                rec.update(score)
                if score["is_slide"]:
                    matching_count += 1
            else:
                rec["is_slide"] = False
                rec["error"] = err
            probe_records.append(rec)
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)

    detected = matching_count >= min_matches
    return {
        "mode": mode,
        "status": "slides_detected" if detected else "no_slides",
        "detected": detected,
        "reason": "probe_matched" if detected else "probe_no_slides",
        "duration_s": round(dur, 3),
        "probe_min_matching_frames": min_matches,
        "matching_count": matching_count,
        "probe_frames": probe_records,
    }


_SHOWINFO_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


def extract_youtube_slides(
    video_path: Path,
    out_dir: Path,
    *,
    duration_s: float | None,
    yt_cfg: dict[str, Any],
    slides_mode: str = "auto",
    frame_runner: Callable[..., Any] = subprocess.run,
    cand_timeout_s: int = 600,
    cut_timeout_s: int = 60,
) -> tuple[list[Path], dict[str, Any]]:
    """Stage 2: single-pass scene candidate scan + slide filter + ROI dHash dedup + full-res cuts."""
    mode = normalize_slides_mode(slides_mode)
    probe_width = max(64, int(yt_cfg.get("probe_width") or 320))
    sample_fps = max(0.01, float(yt_cfg.get("sample_fps") or 0.5))
    scene_threshold = max(0.0, float(yt_cfg.get("scene_threshold") if yt_cfg.get("scene_threshold") is not None else 0.08))
    min_slide_gap_s = max(0.0, float(yt_cfg.get("min_slide_gap_s") if yt_cfg.get("min_slide_gap_s") is not None else 4.0))
    roi_x_list = yt_cfg.get("dhash_roi_x_frac") or [0.04, 0.78]
    roi_y_list = yt_cfg.get("dhash_roi_y_frac") or [0.04, 0.88]
    roi_x = (float(roi_x_list[0]), float(roi_x_list[1]))
    roi_y = (float(roi_y_list[0]), float(roi_y_list[1]))
    min_hamming = max(0, int(yt_cfg.get("dhash_min_hamming") if yt_cfg.get("dhash_min_hamming") is not None else 7))
    history_window = max(1, int(yt_cfg.get("dhash_history_window") or 3))
    max_slides = max(1, int(yt_cfg.get("max_slides_per_video") or 20))
    dur_limit: float | None = None
    if duration_s is not None and float(duration_s) >= 0.0:
        d = float(duration_s)
        dur_limit = round(max(0.0, d - 0.05), 3) if d > 0.1 else round(d, 3)

    cand_dir = out_dir / "_slide_cands"
    cand_dir.mkdir(parents=True, exist_ok=True)
    selected: list[dict[str, Any]] = []
    recent_hashes: list[int] = []
    candidate_count = 0
    skipped_min_gap = 0
    skipped_non_slide = 0
    skipped_duplicate = 0
    capped = False
    scan_error = ""
    try:
        scan_cmd = [
            "ffmpeg", "-v", "info", "-nostdin", "-threads", "1",
            "-i", str(video_path),
            "-vf", f"fps={sample_fps},scale={probe_width}:-2,select='eq(n,0)+gt(scene,{scene_threshold})',showinfo",
            "-vsync", "vfr", "-q:v", "4", str(cand_dir / "cand_%04d.jpg"),
        ]
        try:
            proc = frame_runner(scan_cmd, capture_output=True, text=True, timeout=cand_timeout_s, check=False)
            if proc.returncode != 0:
                scan_error = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:200]
            stderr_text = proc.stderr or ""
        except (OSError, subprocess.SubprocessError) as exc:
            stderr_text = ""
            scan_error = f"{type(exc).__name__}: {exc}"[:200]

        pts_times = [float(m.group(1)) for m in _SHOWINFO_PTS_RE.finditer(stderr_text)]
        cand_paths = sorted(cand_dir.glob("cand_*.jpg"))
        candidate_count = len(cand_paths)
        for idx, cand_path in enumerate(cand_paths):
            ts = pts_times[idx] if idx < len(pts_times) else (idx / sample_fps)
            ts = max(0.0, ts)
            if dur_limit is not None:
                ts = min(ts, dur_limit)
            ts = round(ts, 3)
            if selected and (ts - selected[-1]["timestamp_s"]) < min_slide_gap_s:
                skipped_min_gap += 1
                continue
            score = score_slide_like_frame(cand_path, yt_cfg)
            if mode == "auto" and not score["is_slide"]:
                skipped_non_slide += 1
                continue
            dhash_val = compute_roi_dhash(cand_path, roi_x, roi_y)
            if any(hamming_distance_64(dhash_val, prev) < min_hamming for prev in recent_hashes[-history_window:]):
                skipped_duplicate += 1
                continue
            if len(selected) >= max_slides:
                capped = True
                break
            slide_idx = len(selected) + 1
            ms = int(round(ts * 1000))
            filename = f"slide_{slide_idx:02d}_{ms:07d}ms.jpg"
            selected.append({
                "index": slide_idx,
                "timestamp_s": ts,
                "filename": filename,
                "dhash": f"{dhash_val:016x}",
                "flat_block_ratio": score["flat_block_ratio"],
                "sharp_edge_ratio": score["sharp_edge_ratio"],
                "is_slide": score["is_slide"],
            })
            recent_hashes.append(dhash_val)
    finally:
        shutil.rmtree(cand_dir, ignore_errors=True)

    extracted_paths: list[Path] = []
    slide_records: list[dict[str, Any]] = []
    if selected:
        slides_dir = out_dir / "slides"
        slides_dir.mkdir(parents=True, exist_ok=True)
        for item in selected:
            out_path = slides_dir / str(item["filename"])
            cut_cmd = [
                "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
                "-ss", f"{float(item['timestamp_s']):.3f}",
                "-i", str(video_path),
                "-frames:v", "1", "-q:v", "3", "-y", str(out_path),
            ]
            try:
                proc = frame_runner(cut_cmd, capture_output=True, text=True, timeout=cut_timeout_s, check=False)
                ok = proc.returncode == 0 and out_path.is_file()
                err = "" if ok else (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:200]
            except (OSError, subprocess.SubprocessError) as exc:
                ok = False
                err = f"{type(exc).__name__}: {exc}"[:200]
            rec = {**item, "path": str(out_path), "ok": ok, "error": err}
            slide_records.append(rec)
            if ok:
                extracted_paths.append(out_path)

    return extracted_paths, {
        "candidate_count": candidate_count,
        "skipped_min_gap": skipped_min_gap,
        "skipped_non_slide": skipped_non_slide,
        "skipped_duplicate": skipped_duplicate,
        "capped": capped,
        "dhash_min_hamming": min_hamming,
        "dhash_history_window": history_window,
        "dhash_roi_x_frac": list(roi_x),
        "dhash_roi_y_frac": list(roi_y),
        "max_slides_per_video": max_slides,
        "scan_error": scan_error,
        "slides": slide_records,
        "slide_count": len(extracted_paths),
    }


def probe_video_duration_s(video_path: Path, *, runner: Callable[..., Any] = subprocess.run) -> float | None:
    """Return video duration in seconds via ffprobe, or None on failure."""
    try:
        proc = runner(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            return None
        val = float((proc.stdout or "").strip())
        return val if val >= 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load config/video-transcripts.yaml (safe defaults if YAML missing only for non-upload fields)."""
    cfg_path = path or DEFAULT_CONFIG_PATH
    cfg: dict[str, Any] = {
        "drive_folder_id": "",
        "min_free_gb": 5.0,
        "allowed_domains": list(DEFAULT_ALLOWED_DOMAINS),
        "whisper_model": "turbo",
        "whisper_compute_type": "int8",
        "whisper_language": "th",
        "whisper_cpu_threads": 3,
        "whisper_beam_size": 1,
    }
    if not cfg_path.is_file():
        return cfg
    import yaml

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"config must be a YAML mapping: {cfg_path}")
    cfg.update(raw)
    cfg["drive_folder_id"] = str(cfg.get("drive_folder_id") or "").strip()
    cfg["min_free_gb"] = float(cfg.get("min_free_gb") if cfg.get("min_free_gb") is not None else 5.0)
    domains = cfg.get("allowed_domains") or DEFAULT_ALLOWED_DOMAINS
    cfg["allowed_domains"] = [str(d).strip().lower().lstrip(".") for d in domains if str(d).strip()]
    return cfg


def validate_transcribe_url(url: str, allowed_domains: tuple[str, ...] | list[str] = DEFAULT_ALLOWED_DOMAINS) -> str:
    """Strictly validate an HTTPS YouTube/TikTok URL without touching Drive tokens or network."""
    u = (url or "").strip()
    if not u:
        raise ValueError("empty URL")
    if any(ch.isspace() or ord(ch) < 32 for ch in u):
        raise ValueError("URL contains whitespace or control characters")
    parsed = urlsplit(u)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"only https:// URLs are allowed (got {parsed.scheme!r})")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain userinfo")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL has no hostname")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(f"IP literal URLs are not allowed: {host}")

    norm_allowed = tuple(str(d).strip().lower().lstrip(".") for d in allowed_domains if str(d).strip())
    if not any(host == d or host.endswith("." + d) for d in norm_allowed):
        raise ValueError(f"domain not allowed ({host}); allowed: {', '.join(norm_allowed)}")
    if not parsed.path or parsed.path == "/":
        raise ValueError("URL must point to a video, not a site root")
    return u


def check_free_disk_gb(target_dir: Path, min_free_gb: float = 5.0) -> float:
    """Return free GB on target_dir's filesystem; raise RuntimeError if below min_free_gb."""
    probe = target_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    free_gb = usage.free / float(1024 ** 3)
    if free_gb < min_free_gb:
        raise RuntimeError(f"insufficient disk space: {free_gb:.2f} GB free < {min_free_gb:.2f} GB required")
    return free_gb


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fmt_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60.0)
    return f"{int(m):02d}:{s:04.1f}"


_VTT_CUE_RE = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})\.(\d{3})"
)
_VTT_TAG_RE = re.compile(r"<[^>]+>")


def _vtt_sec(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_vtt(text: str) -> list[dict[str, Any]]:
    """Parse WebVTT cues (HH:MM:SS.mmm or MM:SS.mmm), stripping tags and rolling duplicates."""
    segs: list[dict[str, Any]] = []
    last_txt = ""
    for block in re.split(r"\r?\n\r?\n+", text or ""):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        cue_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if cue_idx is None:
            continue
        m = _VTT_CUE_RE.search(lines[cue_idx])
        if not m:
            continue
        t0 = _vtt_sec(m.group(1), m.group(2), m.group(3), m.group(4))
        t1 = _vtt_sec(m.group(5), m.group(6), m.group(7), m.group(8))
        raw_txt = " ".join(lines[cue_idx + 1 :])
        clean = re.sub(r"\s+", " ", _VTT_TAG_RE.sub("", raw_txt)).strip()
        if not clean or clean == last_txt:
            continue
        segs.append({"start_s": round(t0, 3), "end_s": round(t1, 3), "text": clean})
        last_txt = clean
    return segs


def _pick_best_vtt(vtt_files: list[Path], preferred_lang: str = "th") -> Path | None:
    if not vtt_files:
        return None
    pref = (preferred_lang or "th").lower()

    def _rank(p: Path) -> tuple[int, str]:
        name = p.name.lower()
        if f".{pref}-" in name or f".{pref}." in name or ".tha-th." in name:
            return (0, name)
        if "-orig." in name:
            return (1, name)
        if ".en." in name or ".en-" in name:
            return (2, name)
        return (3, name)

    for cand in sorted(vtt_files, key=_rank):
        if parse_vtt(cand.read_text(encoding="utf-8", errors="replace")):
            return cand
    return None


def _lang_from_vtt(path: Path) -> str:
    parts = path.stem.split(".")
    return parts[-1] if len(parts) >= 2 else "unknown"


def fetch_platform_subs(
    url: str,
    sub_dir: Path,
    *,
    preferred_lang: str = "th",
    runner: Callable[..., Any] = subprocess.run,
    timeout_s: int = 90,
) -> dict[str, Any] | None:
    """Try creator/manual subs first, then auto-subs (YouTube/TikTok) via yt-dlp. Returns None if absent."""
    sub_dir.mkdir(parents=True, exist_ok=True)
    for sub_kind, flag in (("manual", "--write-subs"), ("auto", "--write-auto-subs")):
        for old in sub_dir.glob("*.vtt"):
            old.unlink(missing_ok=True)
        cmd = [
            "yt-dlp", "--no-update", "--restrict-filenames", "--skip-download",
            "--no-playlist", "--no-progress",
            flag, "--sub-langs", "all", "--sub-format", "vtt",
            "-P", str(sub_dir), "-o", "%(id)s.%(ext)s", url,
        ]
        try:
            proc = runner(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        best = _pick_best_vtt(list(sub_dir.glob("*.vtt")), preferred_lang=preferred_lang)
        if best is not None:
            segs = parse_vtt(best.read_text(encoding="utf-8", errors="replace"))
            if segs:
                return {
                    "source": "platform_subs",
                    "sub_kind": sub_kind,
                    "sub_lang": _lang_from_vtt(best),
                    "vtt_path": best,
                    "segs": segs,
                }
    return None


def render_transcript_md(meta: dict[str, Any], segs: list[dict[str, Any]]) -> str:
    src = meta.get("source") or "whisper"
    engine_line = (
        f"`platform_subs` (`{meta.get('sub_kind') or 'unknown'}`, `lang={meta.get('sub_lang') or 'unknown'}`)"
        if src == "platform_subs"
        else f"`whisper` (`{meta.get('model') or 'turbo'}`, `{meta.get('compute_type') or 'int8'}`, `vad_filter=False`, `lang={meta.get('language') or 'th'}`)"
    )
    lines = [
        f"# Transcript — {meta.get('name') or meta.get('video_id') or 'video'}",
        "",
        f"- **URL:** {meta.get('url') or ''}",
        f"- **Uploader:** {meta.get('uploader') or 'unknown'}",
        f"- **Upload date:** {meta.get('upload_date') or 'unknown'}",
        f"- **Duration (s):** {meta.get('duration_s') if meta.get('duration_s') is not None else 'unknown'}",
        f"- **Source:** {engine_line}",
    ]
    if meta.get("caption"):
        cap_line = " ".join(str(meta["caption"]).splitlines()).strip()
        lines.append(f"- **Caption:** {cap_line}")
    lines += ["", "## Segments", ""]
    if not segs:
        lines.append("(no speech segments detected)")
    else:
        for seg in segs:
            t0 = _fmt_ts(seg.get("start_s", 0.0))
            t1 = _fmt_ts(seg.get("end_s", 0.0))
            txt = str(seg.get("text") or "").strip()
            lines.append(f"- `[{t0} - {t1}]` {txt}")
    visual = meta.get("visual_triggers") if isinstance(meta.get("visual_triggers"), dict) else None
    if visual and (visual.get("frames") or visual.get("weak_markers")):
        lines += ["", "## Visual Triggers", ""]
        for fr in visual.get("frames") or []:
            if fr.get("ok"):
                ph = ", ".join(fr.get("phrases") or [])
                lines.append(f"- frame `[{_fmt_ts(fr.get('timestamp_s', 0.0))}]` `{fr.get('filename')}` ({ph})")
        for wm in visual.get("weak_markers") or []:
            lines.append(f"- marker `[{_fmt_ts(wm.get('timestamp_s', 0.0))}]` `{wm.get('word')}` (0 frames)")
    yt_slides = meta.get("youtube_slides") if isinstance(meta.get("youtube_slides"), dict) else None
    if yt_slides and yt_slides.get("slides"):
        lines += ["", "## YouTube Slides", ""]
        for sl in yt_slides.get("slides") or []:
            if sl.get("ok"):
                lines.append(
                    f"- slide [{_fmt_ts(sl.get('timestamp_s', 0.0))}] `{sl.get('filename')}` (dhash=`{sl.get('dhash')}`)"
                )
    return "\n".join(lines) + "\n"


def _run_local_guarded(cmd: list[str], *, timeout: int = 3600) -> None:
    wrapped = [
        "flock", LOCAL_LOCK,
        "systemd-run", "--scope", "--quiet",
        "-p", f"MemoryMax={LOCAL_MAX_MEM}",
        "-p", "MemorySwapMax=0",
        "-p", "CPUQuota=200%",
        "--", "nice", "-n", "15",
        *cmd,
    ]
    r = subprocess.run(wrapped, check=False, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"guarded transcribe command failed rc={r.returncode}")


def transcribe_video_turbo(
    video_path: Path,
    dst_json: Path,
    *,
    model: str = "turbo",
    compute_type: str = "int8",
    language: str = "th",
    cpu_threads: int = 3,
    beam_size: int = 1,
) -> dict[str, Any]:
    """Run faster-whisper turbo int8 vad_filter=False under shared lock + MemoryMax=2500M."""
    code = (
        "import json, subprocess, sys, time, numpy as np\n"
        "from pathlib import Path\n"
        "from faster_whisper import WhisperModel\n"
        "clip, out, model, ctype, lang, threads, beam = (\n"
        "    Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], int(sys.argv[6]), int(sys.argv[7])\n"
        ")\n"
        "dur = float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=noprint_wrappers=1:nokey=1',str(clip)], text=True).strip())\n"
        "raw = subprocess.run(['ffmpeg','-v','error','-nostdin','-threads','1','-i',str(clip),'-vn','-ac','1','-ar','16000','-f','f32le','-'], capture_output=True, check=True).stdout\n"
        "audio = np.frombuffer(raw, dtype=np.float32).copy()\n"
        "t0 = time.monotonic()\n"
        "m = WhisperModel(model, device='cpu', compute_type=ctype, cpu_threads=threads)\n"
        "segs, _ = m.transcribe(audio, language=lang, vad_filter=False, beam_size=beam, temperature=0.0, condition_on_previous_text=False, word_timestamps=False)\n"
        "items = [{'start_s': round(float(s.start),3), 'end_s': round(float(s.end),3), 'text': (s.text or '').strip()} for s in segs]\n"
        "res = {'ok': True, 'model': model, 'compute_type': ctype, 'language': lang, 'vad_filter': False, 'duration_s': round(dur,3), 'segs': items, 'runtime_min': round((time.monotonic()-t0)/60.0,3)}\n"
        "out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\\n', encoding='utf-8')\n"
    )
    _run_local_guarded(
        [sys.executable, "-c", code, str(video_path), str(dst_json), model, compute_type, language, str(cpu_threads), str(beam_size)],
        timeout=3600,
    )
    return json.loads(dst_json.read_text(encoding="utf-8"))


def _load_ilag_rest() -> Any:
    """Lazy-import scripts/gdrive-bridge/ilag_rest.py (host only; never called when enqueueing)."""
    path = REPO_ROOT / "scripts" / "gdrive-bridge" / "ilag_rest.py"
    spec = importlib.util.spec_from_file_location("ilag_rest", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load Drive REST helper: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def upload_and_verify_drive(
    files: list[Path],
    *,
    root_folder_id: str,
    month_str: str,
    job_folder_name: str = "",
    name_prefix: str = "",
    rest_mod: Any | None = None,
) -> dict[str, Any]:
    """Upload files (including downloaded mp4) into <root_folder_id>/<YYYY-MM>/[<job_folder_name>/]
    and verify every file's md5Checksum + parents by Drive file ID before caller unlinks local mp4."""
    fid_root = (root_folder_id or "").strip()
    if not fid_root:
        raise RuntimeError("drive_folder_id is empty in config; refusing to upload or create a root folder")
    if not month_str or len(month_str) != 7 or month_str[4] != "-":
        raise ValueError(f"month_str must be YYYY-MM (got {month_str!r})")

    rest = rest_mod if rest_mod is not None else _load_ilag_rest()
    month_id, created = rest.mkfolder(fid_root, month_str)
    target_id = month_id
    job_folder_created = False
    if job_folder_name:
        target_id, job_folder_created = rest.mkfolder(month_id, job_folder_name)

    uploaded: list[dict[str, Any]] = []
    for local_path in files:
        local_md5 = md5_file(local_path)
        remote_name = f"{name_prefix}{local_path.name}" if name_prefix else local_path.name
        uploader = getattr(rest, "upload_stream", None) if local_path.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv") else None
        if uploader is None:
            uploader = rest.upload
        try:
            info, was_created = uploader(local_path, remote_name, target_id)
        except SystemExit as exc:
            raise RuntimeError(f"Drive upload/md5 check failed for {remote_name}: {exc}") from exc
        file_id = str(info.get("id") or "")
        if not file_id:
            raise RuntimeError(f"Drive upload returned no file id for {remote_name}")
        # Always read md5Checksum + parents back directly by file ID (rule 12 + arch.py).
        readback = rest.s.api(rest.s.DRIVE_FILES + "/" + file_id, params={"fields": "id,name,size,md5Checksum,parents"})
        remote_md5 = str(readback.get("md5Checksum") or "")
        if remote_md5 != local_md5:
            raise RuntimeError(f"MD5 mismatch for {remote_name} (id={file_id}): drive={remote_md5!r} local={local_md5!r}")
        parents = readback.get("parents")
        if isinstance(parents, list) and target_id not in parents:
            raise RuntimeError(f"Parent mismatch for {remote_name} (id={file_id}): expected {target_id} in {parents}")
        uploaded.append({
            "name": remote_name,
            "id": file_id,
            "md5": remote_md5,
            "created": bool(was_created),
        })
    return {
        "month_folder": month_str,
        "month_folder_id": month_id,
        "month_created": bool(created),
        "job_folder": job_folder_name or month_str,
        "job_folder_id": target_id,
        "job_folder_created": bool(job_folder_created),
        "files": uploaded,
    }


def run_transcribe_job(
    *,
    url: str = "",
    clip: str | Path | None = None,
    out_dir: Path,
    name: str,
    config_path: Path | None = None,
    triggers_config_path: Path | None = None,
    allowed_clip_roots: tuple[Path, ...] | list[Path] | None = None,
    grab_fn: Callable[..., dict[str, Any]] | None = None,
    subs_fn: Callable[..., dict[str, Any] | None] | None = None,
    transcribe_fn: Callable[..., dict[str, Any]] | None = None,
    frame_runner: Callable[..., Any] = subprocess.run,
    probe_fn: Callable[[Path], float | None] | None = None,
    rest_mod: Any | None = None,
    now_utc: dt.datetime | None = None,
    slides_mode: str = "off",
) -> dict[str, Any]:
    """Run the complete host-side transcribe pipeline safely (URL or safe local --clip)."""
    has_url = bool((url or "").strip())
    has_clip = bool(clip is not None and str(clip).strip())
    if has_url == has_clip:
        raise ValueError("specify exactly one of --url or --clip")

    mode = normalize_slides_mode(slides_mode)
    cfg = load_config(config_path)
    triggers_cfg = load_visual_triggers_config(triggers_config_path)
    yt_cfg = triggers_cfg.get("youtube_slides") if isinstance(triggers_cfg.get("youtube_slides"), dict) else _default_youtube_slides_config()
    allowed_yt_hosts = tuple(yt_cfg.get("allowed_hosts") or DEFAULT_YOUTUBE_SLIDE_HOSTS)

    safe_url = ""
    if has_url:
        safe_url = validate_transcribe_url(url, cfg["allowed_domains"])
    if mode == "force" and (not has_url or not is_youtube_url(safe_url, allowed_yt_hosts)):
        raise ValueError("--slides force requires a YouTube URL (youtube.com / youtu.be)")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dl_dir = out_dir / "dl"
    sub_dir = out_dir / "subs"
    frames_dir = out_dir / "frames"

    # 1. Free-disk guard BEFORE downloading/processing anything.
    free_gb = check_free_disk_gb(out_dir, min_free_gb=float(cfg["min_free_gb"]))

    input_mode = "clip" if has_clip else "url"
    dl_res: dict[str, Any] = {}
    if has_url:
        # 2. Download via lib/video_grab.py into this job's dedicated dl/ folder.
        dl_dir.mkdir(parents=True, exist_ok=True)
        if grab_fn is None:
            from lib.video_grab import grab_video

            grab_fn = grab_video
        dl_res = grab_fn(safe_url, dl_dir)
        if dl_res.get("status") != "ok":
            raise RuntimeError(f"video_grab failed ({dl_res.get('reason_kind')}): {dl_res.get('reason')}")
        video_path = Path(dl_res["path"]).resolve()
        if not video_path.is_file() or not video_path.is_relative_to(dl_dir.resolve()):
            raise RuntimeError(f"downloaded file path outside job dl dir: {video_path}")
    else:
        video_path = validate_transcribe_clip(clip or "", allowed_roots=allowed_clip_roots)

    # 3. Try creator/platform subtitles FIRST for URLs; Whisper for local --clip or URL fallback.
    transcript_json = out_dir / "transcript.json"
    transcript_md = out_dir / "transcript.md"
    meta_json = out_dir / "meta.json"
    frames_manifest_json = out_dir / "frames_manifest.json"
    slides_manifest_json = out_dir / "slides_manifest.json"
    subs_res = None
    if has_url:
        if subs_fn is None:
            subs_fn = fetch_platform_subs
        subs_res = subs_fn(safe_url, sub_dir, preferred_lang=str(cfg["whisper_language"]))
    upload_files = [transcript_md, transcript_json, meta_json]
    sub_kind: str | None = None
    sub_lang: str | None = None
    if subs_res and subs_res.get("segs"):
        source = "platform_subs"
        sub_kind = str(subs_res.get("sub_kind") or "unknown")
        sub_lang = str(subs_res.get("sub_lang") or "unknown")
        segs = list(subs_res["segs"])
        tx_res: dict[str, Any] = {
            "ok": True,
            "source": source,
            "sub_kind": sub_kind,
            "sub_lang": sub_lang,
            "segs": segs,
        }
        transcript_json.write_text(json.dumps(tx_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        vtt_path = subs_res.get("vtt_path")
        if vtt_path and Path(vtt_path).is_file():
            upload_files.append(Path(vtt_path))
    else:
        source = "whisper"
        if transcribe_fn is None:
            transcribe_fn = transcribe_video_turbo
        tx_res = transcribe_fn(
            video_path,
            transcript_json,
            model=str(cfg["whisper_model"]),
            compute_type=str(cfg["whisper_compute_type"]),
            language=str(cfg["whisper_language"]),
            cpu_threads=int(cfg["whisper_cpu_threads"]),
            beam_size=int(cfg["whisper_beam_size"]),
        )
        tx_res = dict(tx_res)
        tx_res.setdefault("source", source)
        segs = list(tx_res.get("segs") or [])
        transcript_json.write_text(json.dumps(tx_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 4. Zero-LLM word-match visual trigger frame extraction BEFORE Drive MD5 upload & local mp4 delete!
    dl_meta = dl_res.get("meta") if isinstance(dl_res.get("meta"), dict) else {}
    duration_s = (
        dl_res.get("duration_s")
        if dl_res.get("duration_s") is not None
        else (dl_meta.get("duration") if dl_meta.get("duration") is not None else tx_res.get("duration_s"))
    )
    if duration_s is None and probe_fn is not None:
        duration_s = probe_fn(video_path)
    elif duration_s is None and (has_clip or mode != "off"):
        duration_s = probe_video_duration_s(video_path, runner=frame_runner)

    trigger_plan = plan_visual_triggers(segs, duration_s=duration_s, triggers_cfg=triggers_cfg)
    extracted_frames, frames_manifest = extract_trigger_frames(
        video_path, frames_dir, trigger_plan, runner=frame_runner
    )
    if frames_manifest.get("frames") or frames_manifest.get("weak_markers"):
        frames_manifest_json.write_text(json.dumps(frames_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        upload_files.append(frames_manifest_json)
    upload_files.extend(extracted_frames)

    # 4b. YouTube-only 2-stage slide probe + deduplicated keyframe extraction (#205).
    youtube_slides: dict[str, Any] | None = None
    slide_paths: list[Path] = []
    if mode != "off":
        if not has_url or not is_youtube_url(safe_url, allowed_yt_hosts):
            youtube_slides = {
                "mode": mode,
                "status": "skipped_non_youtube",
                "detected": False,
                "reason": "non_youtube_url",
                "probe_frames": [],
                "matching_count": 0,
                "slides": [],
                "slide_count": 0,
            }
        else:
            probe_res = probe_youtube_slides(
                video_path,
                out_dir,
                duration_s=duration_s,
                yt_cfg=yt_cfg,
                slides_mode=mode,
                frame_runner=frame_runner,
            )
            if probe_res.get("detected") or mode == "force":
                slide_paths, stage2_res = extract_youtube_slides(
                    video_path,
                    out_dir,
                    duration_s=duration_s,
                    yt_cfg=yt_cfg,
                    slides_mode=mode,
                    frame_runner=frame_runner,
                )
                youtube_slides = {
                    **probe_res,
                    **stage2_res,
                    "status": "extracted" if slide_paths else "no_unique_slides",
                }
            else:
                youtube_slides = {
                    **probe_res,
                    "slides": [],
                    "slide_count": 0,
                }
        slides_manifest_json.write_text(json.dumps(youtube_slides, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        upload_files.append(slides_manifest_json)
        upload_files.extend(slide_paths)

    slide_frame_count = int(youtube_slides.get("slide_count") or 0) if youtube_slides is not None else 0

    # 5. Write meta.json + transcript.md.
    ref_now = now_utc or dt.datetime.now(dt.timezone.utc)
    meta = {
        "name": name,
        "input_mode": input_mode,
        "url": safe_url,
        "clip": str(video_path) if has_clip else None,
        "source": source,
        "sub_kind": sub_kind,
        "sub_lang": sub_lang,
        "via": dl_res.get("via") or ("local_clip" if has_clip else None),
        "uploader": dl_res.get("uploader") or dl_meta.get("uploader") or dl_meta.get("channel"),
        "caption": dl_res.get("caption") or dl_meta.get("caption") or dl_meta.get("title"),
        "upload_date": dl_meta.get("upload_date"),
        "duration_s": duration_s,
        "model": str(cfg["whisper_model"]) if source == "whisper" else None,
        "compute_type": str(cfg["whisper_compute_type"]) if source == "whisper" else None,
        "language": str(cfg["whisper_language"]) if source == "whisper" else sub_lang,
        "vad_filter": False if source == "whisper" else None,
        "seg_count": len(segs),
        "visual_frame_count": int(frames_manifest.get("frame_count") or 0),
        "weak_marker_count": int(frames_manifest.get("weak_marker_count") or 0),
        "visual_triggers": frames_manifest,
        "slide_frame_count": slide_frame_count,
        "youtube_slides": youtube_slides,
        "free_disk_gb_before": round(free_gb, 2),
        "created_at_utc": ref_now.isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    meta_json.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    transcript_md.write_text(render_transcript_md(meta, segs), encoding="utf-8")

    # 6. Upload video + transcript + frames manifest + extracted frames to Drive (<YYYY-MM>/<YYYY-MM-DD>_<name>/).
    # Stops cleanly if drive_folder_id is empty (never creates root folder, never deletes mp4).
    month_str = ref_now.strftime("%Y-%m")
    job_folder_name = f"{ref_now.strftime('%Y-%m-%d')}_{name}"
    upload_res = upload_and_verify_drive(
        [video_path, *upload_files],
        root_folder_id=str(cfg["drive_folder_id"]),
        month_str=month_str,
        job_folder_name=job_folder_name,
        rest_mod=rest_mod,
    )

    # 7. Delete ONLY this job's downloaded mp4 inside dl/ AFTER all MD5 + parent read-backs matched.
    # Never delete a caller's local --clip source file outside dl/.
    deleted_mp4: str | None = None
    if input_mode == "url" and video_path.is_relative_to(dl_dir.resolve()):
        video_path.unlink()
        deleted_mp4 = str(video_path)
        try:
            dl_dir.rmdir()
        except OSError:
            pass

    return {
        "status": "ok",
        "input_mode": input_mode,
        "source": source,
        "name": name,
        "out_dir": str(out_dir),
        "deleted_mp4": deleted_mp4,
        "drive": upload_res,
        "seg_count": len(segs),
        "visual_frame_count": int(frames_manifest.get("frame_count") or 0),
        "weak_marker_count": int(frames_manifest.get("weak_marker_count") or 0),
        "slide_frame_count": slide_frame_count,
        "youtube_slides": youtube_slides,
    }


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="", help="HTTPS YouTube or TikTok URL")
    ap.add_argument("--clip", default="", help="Local video path strictly inside allowed CLIP_ROOTS")
    ap.add_argument("--out", type=Path, required=True, help="Output directory")
    ap.add_argument("--name", required=True, help="Safe job name prefix")
    ap.add_argument("--config", type=Path, default=None, help="Override config/video-transcripts.yaml")
    ap.add_argument("--triggers-config", type=Path, default=None, help="Override config/knowledge-visual-triggers.yaml")
    ap.add_argument(
        "--slides",
        nargs="?",
        const="auto",
        default="off",
        choices=SLIDES_MODES,
        help="YouTube-only 2-stage slide extraction: auto (4-frame probe -> conditional slide extract) or force (YouTube-only, bypass probe)",
    )
    args = ap.parse_args(argv)
    try:
        res = run_transcribe_job(
            url=args.url,
            clip=args.clip or None,
            out_dir=args.out,
            name=args.name,
            config_path=args.config,
            triggers_config_path=args.triggers_config,
            slides_mode=args.slides,
        )
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
