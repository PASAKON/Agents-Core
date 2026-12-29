#!/usr/bin/env python3
"""G2-S1: One-command, resumable video breakdown pipe (approved G1 stack, $0 cash).

Wraps the G1-approved engines without touching third-party repos or paid APIs:
  - Cuts: TransNetV2 on winbox CPU (BELOW_NORMAL, unchanged G1 settings).
  - Speech: faster-whisper large-v3 int8 vad_filter=False, NO initial_prompt.
  - Camera move + loudness: lightweight single-threaded OpenCV Farneback + ffmpeg ebur128.
  - Text: EasyOCR 1 fps + locked subtitle-band v2 (always flagged "unverified").
  - SFX / layers: explicitly printed "not measured" (never 0, never guessed).
  - Outputs: breakdown.json, shot_summary.tsv, retention_map.csv (21 cols),
    retention_summary.json, EDIT-BRIEF.md (measured facts only, usable blind).

Failure & resume contract:
  - Each stage records status in <out>/state.json keyed by source_sha256.
  - Re-running skips every stage already marked ok for the same clip hash.
  - Any stage that fails prints "PART <name>: FAILED (<reason>)" and exits non-zero.
    There are never silent gaps or fabricated fallbacks.
  - Duration guard (+-2.0 s) across probe, cuts, speech, and retention fails loudly
    before writing retention_map.csv or shot_summary.tsv.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import video_breakdown_g1 as g1  # noqa: E402

SCHEMA_VERSION = "g2.s1"
DURATION_TOL_S = 2.0
ALL_STAGES = ("probe", "cuts", "contact_sheets", "camera_loudness", "speech", "subtitle_band", "duration_guard", "outputs")

LOCAL_VENV_PY = Path("/opt/MoonieXHQ/Work/video-breakdown-g2/venv/bin/python")
LOCAL_LOCK = "/opt/MoonieXHQ/Work/video-breakdown-g2/heavy.lock"
LOCAL_MAX_MEM = "2500M"

# Exact 21 columns: 17 CGO (RETENTION-MAP-SPEC-92.md) + 4 CMO (plan v3.3 §4).
RETENTION_MAP_COLS = (
    "platform",
    "channel",
    "video_id",
    "duration_s",
    "t_s",
    "retention_pct",
    "delta_1s_pct",
    "rel_retention",
    "retention_source",
    "drop_flag",
    "transcript_text",
    "audio_event",
    "visual_beat",
    "edit_event",
    "shot_id",
    "on_screen_text",
    "ab_zone",
    "preset_id",
    "layout_template",
    "sfx_name",
    "hook_type",
)

WINBOX_HOST = "winbox"
WINBOX_PY = r"C:\Users\passg\g1-cpu-proof\venv\Scripts\python.exe"
WINBOX_JOB = r"C:\Users\passg\g1-cpu-proof\g2_job"

# Self-contained single-clip winbox worker (BELOW_NORMAL, OMP_NUM_THREADS=4, zero MT5 touch).
REMOTE_SINGLE_WORKER = r'''
import ctypes, gc, json, os, shutil, subprocess, sys, time
from pathlib import Path
import numpy as np

ROOT = Path(r"C:\Users\passg\g1-cpu-proof")
JOB = Path(__file__).resolve().parent
LOW = 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS

os.environ.update({
    "PYTHONUTF8": "1",
    "OMP_NUM_THREADS": "4",
    "MKL_NUM_THREADS": "4",
    "HF_HOME": str(ROOT / "cache" / "hf"),
    "TORCH_HOME": str(ROOT / "cache" / "torch"),
    "EASYOCR_MODULE_PATH": str(ROOT / "cache" / "ocr"),
    "NUMBA_CACHE_DIR": str(ROOT / "cache" / "numba"),
    "PATH": str(ROOT / "venv" / "Scripts") + os.pathsep + os.environ.get("PATH", ""),
})
try:
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), LOW)
except Exception:
    pass


class MEM(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (n, ctypes.c_ulonglong) for n in ("tot", "avail", "tp", "ap", "tv", "av", "ae")
    ]


def gate(label, min_ram_gb=3.0, max_disk_pct=88.0):
    m = MEM()
    m.len = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    d = shutil.disk_usage(ROOT)
    ram_gb = m.avail / 2**30
    disk_pct = 100.0 * d.used / d.total
    print(f"[gate {label}] ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%", flush=True)
    if ram_gb < min_ram_gb or disk_pct > max_disk_pct:
        sys.exit(f"STOP: host too full ram={ram_gb:.2f} GB disk={disk_pct:.1f}%")


def run_cuts(clip: Path, out: Path):
    import cv2, torch
    from transnetv2_pytorch import TransNetV2
    gate("cuts")
    torch.set_num_threads(4)
    cap = cv2.VideoCapture(str(clip))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur_s = (n_frames / fps) if fps > 0 else 0.0
    cap.release()
    t0 = time.monotonic()
    tn = TransNetV2().cpu().eval()
    _, single, _ = tn.predict_video(str(clip))
    single_np = single.cpu().detach().numpy() if hasattr(single, "cpu") else single
    scenes = tn.predictions_to_scenes(single_np)
    cuts = [round(float(s[0]) / fps, 3) for s in scenes[1:]]
    res = {"ok": True, "engine": "transnetv2_cpu", "fps": round(fps, 3), "duration_s": round(dur_s, 3), "cuts": cuts, "runtime_min": round((time.monotonic() - t0) / 60.0, 3)}
    out.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    del tn
    gc.collect()


def run_speech(clip: Path, out: Path):
    from faster_whisper import WhisperModel
    gate("speech", min_ram_gb=4.0)
    dur_out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(clip)],
        text=True,
    ).strip()
    dur_s = float(dur_out) if dur_out else 0.0
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-threads", "4", "-i", str(clip),
         "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout
    audio = np.frombuffer(raw, dtype=np.float32).copy()
    t0 = time.monotonic()
    model = WhisperModel("large-v3", device="cpu", compute_type="int8", cpu_threads=4)
    segments, _info = model.transcribe(audio, language="th", vad_filter=False, beam_size=5, word_timestamps=False)
    segs = [{"start_s": round(float(s.start), 3), "end_s": round(float(s.end), 3), "text": (s.text or "").strip()} for s in segments]
    res = {"ok": True, "model": "large-v3", "compute_type": "int8", "vad_filter": False, "duration_s": round(dur_s, 3), "segs": segs, "runtime_min": round((time.monotonic() - t0) / 60.0, 3)}
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    del model
    gc.collect()


def run_ocr(clip: Path, out: Path, sample_fps: float = 1.0):
    import cv2, easyocr
    gate("ocr")
    t0 = time.monotonic()
    cap = cv2.VideoCapture(str(clip))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    step = max(1, int(round(fps / sample_fps)))
    ocr = easyocr.Reader(["th", "en"], gpu=False)
    boxes = []
    idx = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        if idx % step == 0:
            t = round(idx / fps, 3)
            h, w = fr.shape[:2]
            if w > 540:
                nh = max(2, int(round(h * 540.0 / w)))
                fr = cv2.resize(fr, (540, nh))
                h, w = fr.shape[:2]
            for box, txt, conf in ocr.readtext(fr, detail=1):
                s = txt.strip()
                if s:
                    xs = [float(q[0]) / w for q in box]
                    ys = [float(q[1]) / h for q in box]
                    boxes.append({"t": t, "box": [round(v, 3) for v in (min(xs), min(ys), max(xs), max(ys))], "text": s[:200], "conf": round(float(conf), 3)})
        idx += 1
    cap.release()
    out.write_text(json.dumps({"boxes": boxes, "runtime_min": round((time.monotonic() - t0) / 60.0, 3)}, ensure_ascii=False), encoding="utf-8")


def run_reenc_cuts(clip: Path, out: Path):
    gate("reenc_cuts")
    reenc = JOB / "clip_reenc.mp4"
    t0 = time.monotonic()
    subprocess.run(
        [
            "ffmpeg", "-y", "-nostdin", "-hide_banner", "-v", "error",
            "-threads", "4", "-filter_threads", "4",
            "-protocol_whitelist", "file,pipe",
            "-i", str(clip),
            "-vf", "fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-fps_mode", "cfr",
            "-c:v", "libx264", "-preset", "medium", "-crf", "28", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
            "-movflags", "+faststart",
            str(reenc),
        ],
        check=True,
    )
    reenc_min = round((time.monotonic() - t0) / 60.0, 3)
    run_cuts(reenc, out)
    res = json.loads(out.read_text(encoding="utf-8"))
    res["reencode_min"] = reenc_min
    res["reencode_crf"] = 28
    out.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    reenc.unlink(missing_ok=True)


def main():
    mode = sys.argv[1]
    clip = JOB / "clip.mp4"
    out = JOB / f"{mode}.json"
    if mode == "cuts":
        run_cuts(clip, out)
    elif mode == "reenc_cuts":
        run_reenc_cuts(clip, out)
    elif mode == "speech":
        run_speech(clip, out)
    elif mode == "ocr":
        run_ocr(clip, out, float(sys.argv[2]) if len(sys.argv) > 2 else 1.0)
    else:
        sys.exit(f"unknown mode: {mode}")


if __name__ == "__main__":
    main()
'''


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _probe_video(clip: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-show_entries", "format=duration:stream=index,codec_type,width,height,r_frame_rate,avg_frame_rate",
            "-of", "json", str(clip),
        ],
        text=True,
    )
    info = json.loads(raw)
    streams = info.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not vstream:
        raise RuntimeError("no video stream found")
    fr = vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "30/1"
    num, den = (int(x) for x in fr.split("/")) if "/" in fr else (int(fr), 1)
    fps = (num / den) if den else 30.0
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    if dur <= 0:
        raise RuntimeError("invalid video duration <= 0")
    return {
        "duration_s": round(dur, 3),
        "fps": round(fps, 3),
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "source_sha256": g1.sha256_file(clip),
    }


def _load_state(state_path: Path, source_sha256: str) -> dict[str, Any]:
    if state_path.is_file():
        st = _load_json(state_path)
        if st.get("source_sha256") == source_sha256:
            return st
    return {"schema_version": SCHEMA_VERSION, "source_sha256": source_sha256, "parts": {}}


def _part_ok(
    state: dict[str, Any],
    name: str,
    required_file: Path | None = None,
    *,
    allow_skipped: bool = True,
) -> bool:
    info = (state.get("parts") or {}).get(name) or {}
    if info.get("status") != "ok":
        return False
    detail = str(info.get("detail") or "")
    if not allow_skipped and (info.get("skipped") or "--skip-ocr" in detail or "--skip-speech" in detail):
        return False
    if required_file is not None and not required_file.is_file():
        return False
    return True


def _mark_part(
    state: dict[str, Any],
    state_path: Path,
    name: str,
    status: str,
    *,
    runtime_min: float = 0.0,
    detail: str = "",
    skipped: bool = False,
) -> None:
    rec: dict[str, Any] = {
        "status": status,
        "runtime_min": round(float(runtime_min), 4),
        "detail": detail,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if skipped:
        rec["skipped"] = True
    state.setdefault("parts", {})[name] = rec
    _save_json(state_path, state)


def _run_local_guarded(cmd: list[str], *, timeout: int = 1800) -> None:
    """Run one heavy local part under flock + systemd-run MemoryMax=2500M + nice -n 15."""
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
        raise RuntimeError(f"local guarded command failed rc={r.returncode}: {' '.join(cmd[:4])}")


def _run_local_speech_turbo(clip: Path, dst_json: Path) -> dict[str, Any]:
    """Run faster-whisper turbo (large-v3-turbo) int8 vad=False no-prompt under flock + MemoryMax=2500M."""
    code = (
        "import json, subprocess, sys, time, numpy as np\n"
        "from pathlib import Path\n"
        "from faster_whisper import WhisperModel\n"
        "clip, out = Path(sys.argv[1]), Path(sys.argv[2])\n"
        "dur = float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=noprint_wrappers=1:nokey=1',str(clip)], text=True).strip())\n"
        "raw = subprocess.run(['ffmpeg','-v','error','-nostdin','-threads','1','-i',str(clip),'-vn','-ac','1','-ar','16000','-f','f32le','-'], capture_output=True, check=True).stdout\n"
        "audio = np.frombuffer(raw, dtype=np.float32).copy()\n"
        "t0 = time.monotonic()\n"
        "m = WhisperModel('turbo', device='cpu', compute_type='int8', cpu_threads=3)\n"
        "segs, _ = m.transcribe(audio, language='th', vad_filter=False, beam_size=1, temperature=0.0, condition_on_previous_text=False, word_timestamps=False)\n"
        "items = [{'start_s': round(float(s.start),3), 'end_s': round(float(s.end),3), 'text': (s.text or '').strip()} for s in segs]\n"
        "res = {'ok': True, 'engine': 'faster-whisper turbo int8 vad=False (local, beam=1, temp=0)', 'model': 'turbo', 'compute_type': 'int8', 'vad_filter': False, 'duration_s': round(dur,3), 'segs': items, 'runtime_min': round((time.monotonic()-t0)/60.0,3)}\n"
        "out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\\n', encoding='utf-8')\n"
    )
    _run_local_guarded([sys.executable, "-c", code, str(clip), str(dst_json)], timeout=1800)
    return _load_json(dst_json)


def _run_local_worker(mode: str, clip: Path, dst_json: Path, *, venv_py: Path = LOCAL_VENV_PY) -> dict[str, Any]:
    worker = REPO_ROOT / "tools" / "g2_local_worker.py"
    if not venv_py.is_file():
        raise RuntimeError(f"local venv missing: {venv_py}")
    if not worker.is_file():
        raise RuntimeError(f"local worker missing: {worker}")
    _run_local_guarded([str(venv_py), str(worker), "--mode", mode, "--clip", str(clip), "--out", str(dst_json)], timeout=1800)
    return _load_json(dst_json)


def shot_sample_times(s0: float, s1: float) -> list[float]:
    """Return frame timestamps for one shot: 3 frames if <=4s; else 1 every ~2s (max 6)."""
    d = max(0.0, s1 - s0)
    eps = min(0.15, max(0.02, d * 0.15))
    lo = s0 + eps
    hi = s1 - eps
    if hi <= lo:
        mid = 0.5 * (s0 + s1)
        return [mid, mid, mid]
    if d > 4.0:
        n = min(6, max(3, int(math.floor(d / 2.0)) + 1))
        return [lo + (hi - lo) * i / (n - 1) for i in range(n)]
    return [lo, 0.5 * (s0 + s1), hi]


def saturated_accent_hex(img: Any) -> str | None:
    """Pick one dominant saturated accent colour (#RRGGBB) from an RGB PIL image, or None if grayscale."""
    import numpy as np

    hsv = np.asarray(img.convert("HSV"), dtype=np.uint8)
    rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
    s_ch = hsv[:, :, 1]
    v_ch = hsv[:, :, 2]
    mask = (s_ch >= 90) & (v_ch >= 60)
    if not np.any(mask):
        return None
    h_vals = hsv[:, :, 0][mask].astype(np.int32)
    weights = s_ch[mask].astype(np.float64) * v_ch[mask].astype(np.float64)
    bins = (h_vals * 24) // 256
    bin_weights = np.bincount(bins, weights=weights, minlength=24)
    best_bin = int(np.argmax(bin_weights))
    sel = bins == best_bin
    med_rgb = np.median(rgb[mask][sel], axis=0).astype(int)
    return f"#{med_rgb[0]:02X}{med_rgb[1]:02X}{med_rgb[2]:02X}"


def draw_left_ruler(img: Any) -> Any:
    """Draw a faint 10% vertical grid ruler on the left edge of a frame copy."""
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


def compute_band_luma(img: Any) -> dict[str, float]:
    """Compute mean Rec.601 luma (0..255) per vertical third: upper, middle, lower."""
    import numpy as np

    rgb = np.asarray(img.convert("RGB"), dtype=np.float32)
    h = rgb.shape[0]
    if h <= 0:
        return {"upper": 0.0, "middle": 0.0, "lower": 0.0}
    luma = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
    t1 = max(1, h // 3)
    t2 = max(t1 + 1, (2 * h) // 3) if h >= 3 else h
    u = float(np.mean(luma[:t1]))
    m = float(np.mean(luma[t1:t2])) if t2 > t1 else u
    lo = float(np.mean(luma[t2:])) if h > t2 else m
    return {"upper": round(u, 1), "middle": round(m, 1), "lower": round(lo, 1)}


def detect_layout_events(
    prev_band: dict[str, float] | None,
    cur_band: dict[str, float],
    *,
    delta_thresh: float = 35.0,
    dark_exit_prev: float = 55.0,
    dark_exit_floor: float = 28.0,
) -> list[str]:
    """Detect persistent upper/lower layer enter/exit and full-plate transitions across adjacent shots."""
    if not prev_band:
        return []
    events: list[str] = []
    du = cur_band["upper"] - prev_band["upper"]
    dm = cur_band["middle"] - prev_band["middle"]
    dl = cur_band["lower"] - prev_band["lower"]

    if abs(dl) >= delta_thresh or (prev_band["lower"] >= dark_exit_prev and cur_band["lower"] < dark_exit_floor):
        events.append("LOWER_BG_EXIT" if dl < 0 else "LOWER_BG_ENTER")
    if abs(du) >= delta_thresh or (prev_band["upper"] >= dark_exit_prev and cur_band["upper"] < dark_exit_floor):
        events.append("UPPER_BG_EXIT" if du < 0 else "UPPER_BG_ENTER")
    if abs(du) >= delta_thresh and abs(dm) >= delta_thresh and abs(dl) >= delta_thresh:
        events.append("FULL_PLATE_CHANGE")
    return events


def compute_hero_bbox_pct(
    img: Any,
    *,
    border_margin_px: int = 0,
    l1_thresh: float = 38.0,
) -> dict[str, float]:
    """Find largest salient foreground region relative to frame median background RGB.

    Returns center `(x_pct, y_pct)`, oriented box `(w_pct, h_pct)` in 0..100%,
    and `tilt_deg` normalized to [-45.0, +45.0] (0.0 if |tilt| < 2.0 or area < 4%).
    """
    import cv2
    import numpy as np

    rgb = np.asarray(img.convert("RGB"), dtype=np.float32)
    h, w, _ = rgb.shape
    zero = {"x_pct": 0.0, "y_pct": 0.0, "w_pct": 0.0, "h_pct": 0.0, "tilt_deg": 0.0}
    if h < 12 or w < 12:
        return zero

    m = max(0, min(int(border_margin_px), min(w, h) // 6))
    inner = rgb[m : h - m, m : w - m, :] if m > 0 else rgb
    ih, iw, _ = inner.shape
    if ih < 8 or iw < 8:
        return zero

    strip = max(2, int(round(0.03 * min(iw, ih))))
    edges = np.concatenate([
        inner[:strip, :, :].reshape(-1, 3),
        inner[ih - strip :, :, :].reshape(-1, 3),
        inner[:, :strip, :].reshape(-1, 3),
        inner[:, iw - strip :, :].reshape(-1, 3),
    ], axis=0)
    bg_med = np.median(edges, axis=0)
    dist = np.sum(np.abs(inner - bg_med), axis=2)
    mask = (dist > l1_thresh).astype(np.uint8) * 255
    kern = np.ones((3, 3), dtype=np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kern)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kern)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return zero
    cnt = max(contours, key=cv2.contourArea)
    area = float(cv2.contourArea(cnt))
    frame_area = float(w * h)
    if area < 0.005 * frame_area:
        return zero

    (cx_i, cy_i), (rw, rh), _angle = cv2.minAreaRect(cnt)
    box = cv2.boxPoints(((cx_i, cy_i), (rw, rh), _angle))
    # Derive tilt & horizontal/vertical extents directly from box edges (OpenCV version-independent).
    v01 = box[1] - box[0]
    v12 = box[2] - box[1]
    len01 = float(math.hypot(float(v01[0]), float(v01[1])))
    len12 = float(math.hypot(float(v12[0]), float(v12[1])))
    if abs(float(v01[0])) >= abs(float(v12[0])):
        horiz_v, horiz_len, vert_len = v01, len01, len12
    else:
        horiz_v, horiz_len, vert_len = v12, len12, len01
    hx, hy = float(horiz_v[0]), float(horiz_v[1])
    if hx < 0:
        hx, hy = -hx, -hy
    tilt = math.degrees(math.atan2(hy, hx))
    while tilt > 45.0:
        tilt -= 90.0
    while tilt < -45.0:
        tilt += 90.0
    if abs(tilt) < 2.0 or area < 0.04 * frame_area:
        tilt = 0.0

    cx = cx_i + m
    cy = cy_i + m
    return {
        "x_pct": round(100.0 * cx / w, 1),
        "y_pct": round(100.0 * cy / h, 1),
        "w_pct": round(100.0 * horiz_len / w, 1),
        "h_pct": round(100.0 * vert_len / h, 1),
        "tilt_deg": round(float(tilt), 1),
    }


def _format_shot_layout_tag(entry: dict[str, Any] | None) -> str:
    """Compact EDIT-BRIEF string: bands(U/M/L)=18/42/112 · hero=56%w×28%h@(50%,41%) tilt=-6.0° · [LOWER_BG_EXIT]."""
    if not entry:
        return ""
    parts: list[str] = []
    bl = entry.get("band_luma")
    if isinstance(bl, dict) and {"upper", "middle", "lower"} <= set(bl):
        parts.append(f"bands(U/M/L)={bl['upper']:.0f}/{bl['middle']:.0f}/{bl['lower']:.0f}")
    hb = entry.get("hero_bbox_pct")
    if isinstance(hb, dict) and hb.get("w_pct", 0.0) > 0:
        tilt_val = float(hb.get("tilt_deg") or 0.0)
        parts.append(
            f"hero={hb['w_pct']:.0f}%w×{hb['h_pct']:.0f}%h@({hb['x_pct']:.0f}%,{hb['y_pct']:.0f}%) tilt={tilt_val:.1f}°"
        )
    ev = entry.get("layout_events") or []
    if ev:
        parts.append(f"[{', '.join(str(x) for x in ev)}]")
    return " · ".join(parts)


def detect_outer_border_frame(
    mid_frames: list[Any],
    *,
    width_1080p: int = 1080,
    min_share: float = 0.60,
) -> dict[str, Any]:
    """Detect a persistent outer border / chamfer frame across >=60% of non-flash shots."""
    import numpy as np

    if not mid_frames:
        return {"border_frame_detected": False, "border_hex": None, "border_px_est_1080p": 0}
    candidates: list[tuple[np.ndarray, int]] = []
    for im in mid_frames:
        arr = np.asarray(im.convert("RGB"), dtype=np.float32)
        h, w, _ = arr.shape
        if h < 20 or w < 20:
            continue
        band = max(2, int(round(w * 12.0 / max(1, width_1080p))))
        top = arr[:band, :, :].reshape(-1, 3)
        bot = arr[h - band :, :, :].reshape(-1, 3)
        lft = arr[:, :band, :].reshape(-1, 3)
        rgt = arr[:, w - band :, :].reshape(-1, 3)
        edge = np.concatenate([top, bot, lft, rgt], axis=0)
        corner_sz = max(4, band * 2)
        corners = np.concatenate([
            arr[:corner_sz, :corner_sz, :].reshape(-1, 3),
            arr[:corner_sz, w - corner_sz :, :].reshape(-1, 3),
            arr[h - corner_sz :, :corner_sz, :].reshape(-1, 3),
            arr[h - corner_sz :, w - corner_sz :, :].reshape(-1, 3),
        ], axis=0)
        edge_std = float(np.std(edge))
        edge_med = np.median(edge, axis=0)
        corner_med = np.median(corners, axis=0)
        inner = arr[band * 3 : h - band * 3, band * 3 : w - band * 3, :]
        if inner.size == 0:
            continue
        inner_diff = float(np.mean(np.abs(inner - edge_med)))
        corner_diff = float(np.sum(np.abs(corner_med - edge_med)))
        if edge_std <= 28.0 and corner_diff <= 45.0 and inner_diff >= 18.0:
            # Estimate border thickness in pixels by marching inward along left/right edges.
            thick = 1
            for k in range(1, min(w // 8, 12)):
                col_l = arr[:, k, :]
                col_r = arr[:, w - 1 - k, :]
                row_t = arr[k, :, :]
                row_b = arr[h - 1 - k, :, :]
                d_l = float(np.mean(np.sum(np.abs(col_l - edge_med), axis=1)))
                d_r = float(np.mean(np.sum(np.abs(col_r - edge_med), axis=1)))
                d_t = float(np.mean(np.sum(np.abs(row_t - edge_med), axis=1)))
                d_b = float(np.mean(np.sum(np.abs(row_b - edge_med), axis=1)))
                if max(d_l, d_r, d_t, d_b) <= 45.0:
                    thick = k + 1
                else:
                    break
            candidates.append((edge_med, thick))
    if not candidates or (len(candidates) / len(mid_frames)) < min_share:
        return {"border_frame_detected": False, "border_hex": None, "border_px_est_1080p": 0}
    med_rgb = np.median(np.stack([c[0] for c in candidates], axis=0), axis=0)
    agree = [c for c in candidates if float(np.sum(np.abs(c[0] - med_rgb))) <= 45.0]
    if (len(agree) / len(mid_frames)) < min_share:
        return {"border_frame_detected": False, "border_hex": None, "border_px_est_1080p": 0}
    tw_ref = float(mid_frames[0].size[0]) or 216.0
    px_est = max(1, int(round(float(np.median([c[1] for c in agree])) * (width_1080p / tw_ref))))
    rgb_i = [int(max(0, min(255, round(float(v))))) for v in med_rgb]
    return {
        "border_frame_detected": True,
        "border_hex": f"#{rgb_i[0]:02X}{rgb_i[1]:02X}{rgb_i[2]:02X}",
        "border_px_est_1080p": px_est,
    }


def classify_cut_transitions(
    clip: Path,
    cuts: list[float],
    *,
    window_frames: int = 8,
) -> dict[int, dict[str, Any]]:
    """Classify each cut (keyed by incoming shot number S02..SN) in ONE sequential OpenCV pass.

    Returns {shot_num: {'cut_s', 'transition_kind': 'hard_cut'|'white_flash'|'dissolve',
                        'flash_frames': int, 'transition_frames': int}}.
    """
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    sorted_cuts = sorted(float(c) for c in cuts if float(c) > 0.0)
    if not sorted_cuts:
        return {}
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video for transition classification: {clip}")
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_idx = (n_frames - 1) if n_frames > 0 else None
        cut_ranges: list[tuple[int, float, int, int]] = []
        needed: set[int] = set()
        max_needed = 0
        for ci, cut_s in enumerate(sorted_cuts, start=2):
            cidx = max(0, int(round(cut_s * fps)))
            lo = max(0, cidx - window_frames)
            hi = cidx + window_frames
            if max_idx is not None:
                hi = min(hi, max_idx)
            cut_ranges.append((ci, cut_s, lo, hi))
            for k in range(lo, hi + 1):
                needed.add(k)
            if hi > max_needed:
                max_needed = hi

        grays: dict[int, np.ndarray] = {}
        idx = 0
        while idx <= max_needed:
            ok = cap.grab()
            if not ok:
                break
            if idx in needed:
                rok, bgr = cap.retrieve()
                if rok and bgr is not None:
                    small = cv2.resize(bgr, (96, 160), interpolation=cv2.INTER_AREA)
                    grays[idx] = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
            idx += 1
    finally:
        cap.release()

    out: dict[int, dict[str, Any]] = {}
    for shot_num, cut_s, lo, hi in cut_ranges:
        frames = [grays[k] for k in range(lo, hi + 1) if k in grays]
        if len(frames) < 4:
            out[shot_num] = {
                "cut_s": round(cut_s, 3),
                "transition_kind": "hard_cut",
                "flash_frames": 0,
                "transition_frames": 1,
            }
            continue
        f_a, f_b = frames[0], frames[-1]
        base_luma = max(float(f_a.mean()), float(f_b.mean()))
        lumas = [float(f.mean()) for f in frames]
        flash_count = sum(1 for lm in lumas if lm >= 205.0 and (lm - base_luma) >= 45.0)
        if flash_count >= 1:
            out[shot_num] = {
                "cut_s": round(cut_s, 3),
                "transition_kind": "white_flash",
                "flash_frames": flash_count,
                "transition_frames": flash_count,
            }
            continue
        # Cross-dissolve alpha projection check: frame ≈ (1 - a) * f_a + a * f_b
        diff_ab = f_b - f_a
        denom = float(np.sum(diff_ab * diff_ab))
        if denom > 1e-3 * diff_ab.size:
            mid_alphas: list[float] = []
            for f in frames[1:-1]:
                a = float(np.sum((f - f_a) * diff_ab) / denom)
                pred = f_a + a * diff_ab
                err = float(np.mean(np.abs(f - pred)))
                if 0.15 < a < 0.85 and err <= 18.0:
                    mid_alphas.append(a)
            if len(mid_alphas) >= 2:
                out[shot_num] = {
                    "cut_s": round(cut_s, 3),
                    "transition_kind": "dissolve",
                    "flash_frames": 0,
                    "transition_frames": len(mid_alphas),
                }
                continue
        out[shot_num] = {
            "cut_s": round(cut_s, 3),
            "transition_kind": "hard_cut",
            "flash_frames": 0,
            "transition_frames": 1,
        }
    return out


def extract_onscreen_text_items(
    boxes: list[dict[str, Any]],
    *,
    clip_path: Path | None = None,
    min_conf: float = 0.3,
) -> list[dict[str, Any]]:
    """Aggregate OCR boxes into per-text entries with words, box, first_s, last_s,
    color (hex sampled from video frame when available), and size_pct_height."""
    valid = [
        b for b in (boxes or [])
        if isinstance(b, dict)
        and str(b.get("text") or "").strip()
        and isinstance(b.get("box"), list)
        and len(b["box"]) == 4
        and float(b.get("conf", 1.0)) >= min_conf
    ]
    if not valid:
        return []

    # Group contiguous/same-line text observations (exact normalized text + overlapping box).
    clusters: list[dict[str, Any]] = []
    for b in sorted(valid, key=lambda x: float(x.get("t", 0.0))):
        txt = " ".join(str(b["text"]).split())
        t = round(float(b.get("t", 0.0)), 3)
        x0, y0, x1, y1 = (round(float(v), 4) for v in b["box"])
        yc = 0.5 * (y0 + y1)
        matched = None
        for cl in clusters:
            if cl["words"] == txt and abs(cl["yc"] - yc) <= 0.08 and (t - cl["last_s"]) <= 1.5:
                matched = cl
                break
        if matched is None:
            clusters.append({
                "words": txt,
                "box": [x0, y0, x1, y1],
                "yc": yc,
                "first_s": t,
                "last_s": t,
                "sample_t": t,
            })
        else:
            matched["last_s"] = max(matched["last_s"], t)
            bx = matched["box"]
            matched["box"] = [min(bx[0], x0), min(bx[1], y0), max(bx[2], x1), max(bx[3], y1)]

    # Measure foreground text hex color from the clip frame when OpenCV and clip are available.
    colors: dict[int, str] = {}
    if clip_path is not None and Path(clip_path).is_file():
        try:
            import cv2
            import numpy as np

            cv2.setNumThreads(1)
            cap = cv2.VideoCapture(str(clip_path))
            if cap.isOpened():
                try:
                    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
                    if not math.isfinite(fps) or fps <= 0.0:
                        fps = 30.0
                    for idx, cl in enumerate(clusters):
                        fidx = max(0, int(round(cl["sample_t"] * fps)))
                        cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
                        ok, bgr = cap.read()
                        if not ok or bgr is None:
                            continue
                        h, w = bgr.shape[:2]
                        x0, y0, x1, y1 = cl["box"]
                        px0, py0 = max(0, int(x0 * w)), max(0, int(y0 * h))
                        px1, py1 = min(w, int(math.ceil(x1 * w))), min(h, int(math.ceil(y1 * h)))
                        crop = bgr[py0:py1, px0:px1]
                        if crop.size == 0:
                            continue
                        # Border pixels estimate background; foreground = pixels farthest from bg mean.
                        border = np.concatenate([crop[0, :], crop[-1, :], crop[:, 0], crop[:, -1]], axis=0).astype(np.float32)
                        bg_mean = np.median(border, axis=0)
                        dists = np.linalg.norm(crop.astype(np.float32) - bg_mean, axis=2)
                        thresh = float(np.percentile(dists, 80))
                        fg = crop[dists >= max(15.0, thresh)]
                        if fg.size == 0:
                            fg = crop.reshape(-1, 3)
                        med_bgr = np.median(fg.reshape(-1, 3), axis=0)
                        b_v, g_v, r_v = (max(0, min(255, int(round(float(v))))) for v in med_bgr)
                        colors[idx] = f"#{r_v:02x}{g_v:02x}{b_v:02x}"
                finally:
                    cap.release()
        except Exception:
            pass

    out: list[dict[str, Any]] = []
    for idx, cl in enumerate(clusters):
        x0, y0, x1, y1 = cl["box"]
        out.append({
            "words": cl["words"],
            "text": cl["words"],
            "box": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
            "first_s": round(cl["first_s"], 3),
            "last_s": round(cl["last_s"], 3),
            "start_s": round(cl["first_s"], 3),
            "end_s": round(cl["last_s"], 3),
            "color": colors.get(idx, "not measured"),
            "size_pct_height": round(max(0.0, (y1 - y0) * 100.0), 2),
        })
    return out


def match_shots_to_raw_assets(
    clip: Path,
    cuts: list[float],
    duration_s: float,
    raw_assets_dir: Path,
    *,
    sample_fps: float = 2.0,
    thresh: float = 22.0,
    thumb_sz: int = 64,
) -> dict[int, dict[str, Any]]:
    """Match each shot's mid-frame to .mp4/.mov clips in raw_assets_dir via 64x64 gray L1."""
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    if not raw_assets_dir.is_dir():
        return {}
    asset_files = sorted(
        p for p in raw_assets_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".mp4", ".mov")
    )
    if not asset_files:
        return {}

    # 1. Index raw-asset thumbnails at sample_fps
    thumbs: list[np.ndarray] = []
    meta: list[tuple[str, float]] = []
    for ap in asset_files:
        cap = cv2.VideoCapture(str(ap))
        if not cap.isOpened():
            continue
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if not math.isfinite(fps) or fps <= 0.0:
                fps = 30.0
            step = max(1, int(round(fps / max(0.5, sample_fps))))
            idx = 0
            while True:
                ok = cap.grab()
                if not ok:
                    break
                if idx % step == 0:
                    rok, bgr = cap.retrieve()
                    if rok and bgr is not None:
                        small = cv2.resize(bgr, (thumb_sz, thumb_sz), interpolation=cv2.INTER_AREA)
                        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                        thumbs.append(gray)
                        meta.append((ap.name, idx / fps))
                idx += 1
        finally:
            cap.release()
    if not thumbs:
        return {}
    bank = np.stack(thumbs, axis=0).astype(np.float32)

    # 2. Extract each shot's mid-frame from clip in ONE sequential pass
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    mids = [(i + 1, 0.5 * (b0 + b1)) for i, (b0, b1) in enumerate(zip(bounds, bounds[1:]))]
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        return {}
    matches: dict[int, dict[str, Any]] = {}
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_idx = (n_frames - 1) if n_frames > 0 else None
        targets: dict[int, list[int]] = {}
        max_needed = 0
        for sid, ts in mids:
            fidx = max(0, int(round(max(0.0, min(max(0.0, duration_s - 0.05), ts)) * fps)))
            if max_idx is not None:
                fidx = min(fidx, max_idx)
            targets.setdefault(fidx, []).append(sid)
            if fidx > max_needed:
                max_needed = fidx
        idx = 0
        while idx <= max_needed:
            ok = cap.grab()
            if not ok:
                break
            if idx in targets:
                rok, bgr = cap.retrieve()
                if rok and bgr is not None:
                    small = cv2.resize(bgr, (thumb_sz, thumb_sz), interpolation=cv2.INTER_AREA)
                    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
                    diffs = np.mean(np.abs(bank - gray), axis=(1, 2))
                    best_i = int(np.argmin(diffs))
                    best_d = float(diffs[best_i])
                    if best_d < thresh:
                        fname, in_s = meta[best_i]
                        for sid in targets[idx]:
                            matches[sid] = {
                                "matched_asset": fname,
                                "source_in_s": round(in_s, 2),
                                "asset_match_diff": round(best_d, 2),
                            }
            idx += 1
    finally:
        cap.release()
    return matches


def generate_contact_sheets(
    clip: Path,
    cuts: list[float],
    duration_s: float,
    out_dir: Path,
    *,
    clip_id: str = "clip",
    shots_per_sheet: int = 12,
    tw: int = 216,
    th: int = 384,
    transitions_by_shot: dict[int, dict[str, Any]] | None = None,
    asset_matches_by_shot: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build numbered contact sheets (3 frames if <=4s, else 1 every ~2s max 6; 12 shots/sheet) in ONE decode pass at 216x384."""
    from collections import Counter
    import cv2
    from PIL import Image, ImageDraw, ImageFont

    cv2.setNumThreads(1)

    out_dir.mkdir(parents=True, exist_ok=True)
    bounds = [0.0, *sorted(c for c in cuts if 0.0 < c < duration_s), duration_s] if duration_s > 0 else [0.0, 0.0]
    shots = [(i + 1, b0, b1) for i, (b0, b1) in enumerate(zip(bounds, bounds[1:]))]
    shot_ts: dict[int, list[float]] = {sid: shot_sample_times(s0, s1) for sid, s0, s1 in shots}

    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video for contact sheets: {clip}")
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if not math.isfinite(fps) or fps <= 0.0:
            fps = 30.0
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_idx = (n_frames - 1) if n_frames > 0 else None

        targets: dict[int, list[tuple[int, int]]] = {}
        max_needed = 0
        for sid, _s0, _s1 in shots:
            for slot, ts in enumerate(shot_ts[sid]):
                ts_c = max(0.0, min(max(0.0, duration_s - 0.05), ts))
                fidx = max(0, int(round(ts_c * fps)))
                if max_idx is not None:
                    fidx = min(fidx, max_idx)
                targets.setdefault(fidx, []).append((sid, slot))
                if fidx > max_needed:
                    max_needed = fidx

        grabbed: dict[tuple[int, int], Image.Image] = {}
        last_img: Image.Image | None = None
        idx = 0
        while idx <= max_needed or not grabbed:
            ok = cap.grab()
            if not ok:
                break
            if idx in targets or idx == 0:
                ret_ok, bgr = cap.retrieve()
                if ret_ok and bgr is not None:
                    small = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
                    rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                    im = Image.fromarray(rgb)
                    last_img = im
                    for key in targets.get(idx, ()):
                        grabbed[key] = im
            idx += 1
            if idx > max_needed and len(grabbed) > 0:
                break
    finally:
        cap.release()

    blank = Image.new("RGB", (tw, th), (20, 20, 24))

    def frame_for(sid: int, slot: int, n_slots: int) -> Image.Image:
        if (sid, slot) in grabbed:
            return grabbed[(sid, slot)]
        mid = n_slots // 2
        for alt in (mid, 0, n_slots - 1):
            if (sid, alt) in grabbed:
                return grabbed[(sid, alt)]
        return last_img if last_img is not None else blank

    def dom_hex(img: Image.Image, k: int = 4) -> list[str]:
        q = img.quantize(colors=k, method=Image.Quantize.MEDIANCUT)
        pal = q.getpalette()[: k * 3]
        counts = sorted(q.getcolors() or [], reverse=True)
        return [f"#{pal[idx*3]:02X}{pal[idx*3+1]:02X}{pal[idx*3+2]:02X}" for _c, idx in counts[:k]]

    fnt = ImageFont.load_default()
    per_row = 2
    cols_per_shot = 3
    pad, lbl_h = 8, 24
    cell_w = tw * cols_per_shot + pad * (cols_per_shot - 1)
    palettes: dict[str, Any] = {}
    non_flash_mids: list[Image.Image] = []
    shot_mids: dict[int, Image.Image] = {}
    sheet_files: list[str] = []

    for si in range(0, len(shots), shots_per_sheet):
        chunk = shots[si : si + shots_per_sheet]
        row_groups = [chunk[i : i + per_row] for i in range(0, len(chunk), per_row)]
        row_heights = []
        for rg in row_groups:
            max_sub = max((len(shot_ts[sid]) + cols_per_shot - 1) // cols_per_shot for sid, _s0, _s1 in rg)
            row_heights.append(lbl_h + max_sub * th + (max_sub - 1) * pad + pad)
        canvas_w = per_row * (cell_w + pad) + pad
        canvas_h = sum(row_heights) + pad * (len(row_heights) + 1)
        canvas = Image.new("RGB", (canvas_w, canvas_h), (18, 18, 22))
        draw = ImageDraw.Draw(canvas)
        oy = pad
        for rg, rh in zip(row_groups, row_heights):
            for c, (sid, s0, s1) in enumerate(rg):
                ox = pad + c * (cell_w + pad)
                ts_list = shot_ts[sid]
                frames = [frame_for(sid, slot, len(ts_list)) for slot in range(len(ts_list))]
                mid_frame = frames[len(frames) // 2]
                shot_mids[sid] = mid_frame
                pal = dom_hex(mid_frame, 4)
                accent = saturated_accent_hex(mid_frame)
                is_flash = (s1 - s0) < 0.4
                if not is_flash:
                    non_flash_mids.append(mid_frame)
                entry: dict[str, Any] = {
                    "start_s": round(s0, 2),
                    "end_s": round(s1, 2),
                    "dur_s": round(s1 - s0, 2),
                    "palette": pal,
                    "accent": accent if accent is not None else "none",
                    "sample_times_s": [round(t, 2) for t in ts_list],
                    **({"tag": "flash/fade"} if is_flash else {}),
                }
                if transitions_by_shot and sid in transitions_by_shot:
                    entry["transition_in"] = transitions_by_shot[sid]
                if asset_matches_by_shot and sid in asset_matches_by_shot:
                    entry.update(asset_matches_by_shot[sid])
                palettes[f"S{sid:02d}"] = entry
                acc_lbl = f" acc:{accent}" if accent else ""
                flash_lbl = " [flash/fade]" if is_flash else ""
                draw.text((ox + 4, oy + 4), f"S{sid:02d} {s0:.2f}-{s1:.2f}s ({s1-s0:.2f}s){flash_lbl} {' '.join(pal[:3])}{acc_lbl}", fill=(255, 225, 110), font=fnt)
                for slot, fr in enumerate(frames):
                    sr, sc = divmod(slot, cols_per_shot)
                    tile = draw_left_ruler(fr) if slot == 0 else fr
                    canvas.paste(tile, (ox + sc * (tw + pad), oy + lbl_h + sr * (th + pad)))
                draw.rectangle([ox, oy, ox + cell_w, oy + rh - 2], outline=(90, 90, 100), width=1)
            oy += rh + pad
        sp = out_dir / f"{clip_id}_sheet_{si // shots_per_sheet + 1:02d}.jpg"
        canvas.save(sp, quality=85)
        sheet_files.append(str(sp))

    border_info = detect_outer_border_frame(non_flash_mids)
    border_margin_px = 0
    if border_info.get("border_frame_detected") and tw > 0:
        border_margin_px = max(1, int(round(float(border_info.get("border_px_est_1080p") or 0) * (tw / 1080.0))))

    prev_band: dict[str, float] | None = None
    for sid, _s0, _s1 in shots:
        key = f"S{sid:02d}"
        mid_fr = shot_mids.get(sid)
        if mid_fr is None:
            continue
        bl = compute_band_luma(mid_fr)
        ev = detect_layout_events(prev_band, bl)
        hb = compute_hero_bbox_pct(mid_fr, border_margin_px=border_margin_px)
        palettes[key]["band_luma"] = bl
        palettes[key]["layout_events"] = ev
        palettes[key]["hero_bbox_pct"] = hb
        prev_band = bl

    top_hex = [h for h, _n in Counter(hx for v in palettes.values() for hx in v["palette"][:2]).most_common(10)]
    pal_file = out_dir / "shot_palettes.json"
    _save_json(pal_file, palettes)
    return {
        "sheets": sheet_files,
        "palettes_file": str(pal_file),
        "top_palette_hex": top_hex,
        "shots": len(shots),
        **border_info,
    }


def _run_winbox_mode(clip: Path, mode: str, dst_json: Path, *, extra_arg: str = "") -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        worker_py = Path(td) / "g2_worker.py"
        worker_py.write_text(REMOTE_SINGLE_WORKER, encoding="utf-8")
        if subprocess.run(["ssh", "-o", "ConnectTimeout=15", WINBOX_HOST, f'if not exist "{WINBOX_JOB}" mkdir "{WINBOX_JOB}"'], check=False).returncode != 0:
            raise RuntimeError(f"ssh mkdir {WINBOX_JOB} failed")
        scp_dir = f"{WINBOX_HOST}:C:/Users/passg/g1-cpu-proof/g2_job/"
        for src, name in [(worker_py, "g2_worker.py"), (clip, "clip.mp4")]:
            if subprocess.run(["scp", "-q", str(src), scp_dir + name], check=False).returncode != 0:
                raise RuntimeError(f"scp {name} failed")
        try:
            arg_tail = f" {extra_arg}" if extra_arg else ""
            r = subprocess.run(
                ["ssh", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30", WINBOX_HOST,
                 f'set PYTHONUTF8=1&& "{WINBOX_PY}" "{WINBOX_JOB}\\g2_worker.py" {mode}{arg_tail}'],
                check=False, timeout=1800,
            )
            if r.returncode != 0:
                raise RuntimeError(f"winbox {mode} failed rc={r.returncode}")
            if subprocess.run(["scp", "-q", scp_dir + f"{mode}.json", str(dst_json)], check=False).returncode != 0:
                raise RuntimeError(f"scp {mode}.json failed")
        finally:
            subprocess.run(["ssh", "-o", "ConnectTimeout=15", WINBOX_HOST, f'del /Q "{WINBOX_JOB}\\clip.mp4" 2>nul'], check=False)
    return _load_json(dst_json)


def _ab_zone(t_s: int, duration_s: float) -> str:
    if t_s < 3:
        return "hook_0_3s"
    if t_s < 6:
        return "bridge_3_5s"
    if t_s < 11:
        return "prove_6_10s"
    if duration_s > 0 and t_s >= max(11, int(math.floor(duration_s)) - 15):
        return "close_tail"
    if t_s < 46:
        return "body_11_45s"
    if t_s < 76:
        return "mid_46_75s"
    return "body_76_plus"


def _drop_flag(t_s: int, delta_1s: float | None) -> str:
    if delta_1s is None:
        return ""
    if 1 <= t_s <= 3 and delta_1s <= -15.0:
        return "KILL_DROP"
    if 4 <= t_s <= 10 and delta_1s <= -5.0:
        return "KILL_DROP"
    if delta_1s <= -5.0:
        return "WARN_DROP"
    return "STEADY"


def _load_retention_entry(
    retention_pull: Path | None,
    video_id: str,
) -> dict[str, Any] | None:
    if retention_pull is None:
        return None
    data = _load_json(retention_pull)
    if isinstance(data, dict) and "videos" in data:
        vids = data.get("videos") or []
        hit = next((v for v in vids if str(v.get("video_id") or v.get("id") or "") == str(video_id)), None)
        if hit is None:
            raise ValueError(f"video_id {video_id!r} not found in {retention_pull}")
        return hit
    if isinstance(data, dict) and "retention_curve" in data:
        return data
    raise ValueError(f"unrecognized retention pull shape in {retention_pull}")


def build_retention_outputs(
    *,
    breakdown: dict[str, Any],
    platform: str,
    channel: str,
    video_id: str,
    retention_entry: dict[str, Any] | None,
    retention_source: str,
) -> tuple[str, dict[str, Any], dict[int, float] | None]:
    """Build exact 21-column retention_map.csv and retention_summary.json.

    Outside clips use retention_source='none_external' and empty retention columns (never estimated).
    """
    dur = float(breakdown.get("duration_s") or 0.0)
    n_secs = max(0, int(math.floor(dur)) + 1)
    cuts = sorted(float(c) for c in (breakdown.get("cuts") or []))
    speech = breakdown.get("speech") or []
    text_segs = breakdown.get("text") or []
    bounds = [0.0, *cuts, dur] if dur > 0 else [0.0, 0.0]

    ret_map: dict[int, float] | None = None
    if retention_entry is not None and retention_entry.get("retention_curve"):
        ret_map = {}
        for pt in retention_entry["retention_curve"]:
            if "t_s" in pt and pt.get("pct") is not None:
                ret_map[int(pt["t_s"])] = float(pt["pct"])
        if not ret_map:
            ret_map = None

    eff_source = retention_source if ret_map is not None else ("none_external" if channel == "external" else "not_available")

    def _clean(s: str) -> str:
        return re.sub(r"[\t\r\n]+", " ", s or "").strip()

    has_mp = "measured_parts" in breakdown
    mp = set(breakdown.get("measured_parts") or ())
    cuts_measured = ("cuts" in mp) if has_mp else ("cuts" in breakdown)
    speech_measured = ("speech" in mp) if has_mp else ("speech" in breakdown)
    text_measured = ("text" in mp) if has_mp else ("text" in breakdown)
    cam_measured = ("camera_move" in mp) if has_mp else ("camera_move" in breakdown)

    rows: list[dict[str, Any]] = []
    drop_candidates: list[dict[str, Any]] = []
    for t_s in range(n_secs):
        t0, t1 = float(t_s), float(t_s + 1)
        if ret_map is not None and t_s in ret_map:
            rp = ret_map[t_s]
            prev = ret_map.get(t_s - 1)
            d1 = 0.0 if t_s == 0 else (round(rp - prev, 2) if prev is not None else None)
            rp_s = f"{rp:.2f}"
            d1_s = f"{d1:.2f}" if d1 is not None else ""
            df = _drop_flag(t_s, d1)
        else:
            d1 = None
            rp_s = ""
            d1_s = ""
            df = ""

        if speech_measured:
            sp_hits = [_clean(str(s.get("text") or "")) for s in speech if float(s["end_s"]) > t0 and float(s["start_s"]) < t1]
            sp_txt = " ".join(x for x in sp_hits if x)
            audio_ev = "speech" if sp_txt else "silence"
        else:
            sp_txt = g1.NOT_MEASURED
            audio_ev = g1.NOT_MEASURED

        if cuts_measured:
            has_cut = any(t0 <= c < t1 for c in cuts)
            edit_ev = "cut" if has_cut else "none"
        else:
            edit_ev = g1.NOT_MEASURED

        shot_idx = 1
        for i, (b0, b1) in enumerate(zip(bounds, bounds[1:]), start=1):
            if b0 <= t0 < b1 or (i == len(bounds) - 1 and t0 >= b0):
                shot_idx = i
                break

        if text_measured:
            tx_hits = [_clean(str(x.get("text") or "")) for x in text_segs if float(x["end_s"]) > t0 and float(x["start_s"]) < t1]
            tx_txt = " | ".join(x for x in tx_hits if x)
        else:
            tx_txt = g1.NOT_MEASURED

        row = {
            "platform": platform,
            "channel": channel,
            "video_id": video_id,
            "duration_s": f"{dur:.3f}",
            "t_s": str(t_s),
            "retention_pct": rp_s,
            "delta_1s_pct": d1_s,
            "rel_retention": "",
            "retention_source": eff_source,
            "drop_flag": df,
            "transcript_text": sp_txt,
            "audio_event": audio_ev,
            "visual_beat": ("" if cam_measured else g1.NOT_MEASURED),
            "edit_event": edit_ev,
            "shot_id": f"S{shot_idx:02d}",
            "on_screen_text": tx_txt,
            "ab_zone": _ab_zone(t_s, dur),
            "preset_id": "",
            "layout_template": "",
            "sfx_name": "",
            "hook_type": "",
        }
        rows.append(row)
        if d1 is not None and t_s >= 1:
            drop_candidates.append({
                "t_s": t_s,
                "delta_1s_pct": d1,
                "transcript_text": sp_txt,
                "edit_event": edit_ev,
            })

    import io
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(RETENTION_MAP_COLS), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)

    def _hold(k: int) -> float | str:
        return round(ret_map[k], 2) if (ret_map is not None and k in ret_map) else g1.NOT_MEASURED

    views = int(retention_entry["views"]) if (retention_entry and retention_entry.get("views") is not None) else None
    saves = int(retention_entry["saves"]) if (retention_entry and retention_entry.get("saves") is not None) else None
    shares = int(retention_entry["shares"]) if (retention_entry and retention_entry.get("shares") is not None) else None
    follows = int(retention_entry["new_followers"]) if (retention_entry and retention_entry.get("new_followers") is not None) else None
    traffic = (retention_entry or {}).get("traffic_sources") or {}

    def _traffic_val(key: str) -> float | str:
        if not isinstance(traffic, dict):
            return g1.NOT_MEASURED
        val = traffic.get(key)
        return float(val) if val is not None else g1.NOT_MEASURED

    search_pct = _traffic_val("search")
    for_you_pct = _traffic_val("for_you")
    following_pct = _traffic_val("following")
    top_3 = sorted(drop_candidates, key=lambda x: x["delta_1s_pct"])[:3]

    h3 = ret_map.get(3) if ret_map is not None else None
    h5 = ret_map.get(5) if ret_map is not None else None
    summary: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "platform": platform,
        "channel": channel,
        "video_id": video_id,
        "retention_source": eff_source,
        "duration_s": round(dur, 3),
        "views": views if views is not None else g1.NOT_MEASURED,
        "pass_3d_1k": (views >= 1000) if views is not None else g1.NOT_MEASURED,
        "hold_1s": _hold(1),
        "hold_3s": _hold(3),
        "hold_5s": _hold(5),
        "hold_10s": _hold(10),
        "hold_30s": _hold(30),
        "drop_3s_to_5s": round(h5 - h3, 2) if (h3 is not None and h5 is not None) else g1.NOT_MEASURED,
        "avg_watch_s": retention_entry.get("avg_watch_time_s") if (retention_entry and retention_entry.get("avg_watch_time_s") is not None) else g1.NOT_MEASURED,
        "search_pct": search_pct,
        "for_you_pct": for_you_pct,
        "following_pct": following_pct,
        "saves_1k": round(1000.0 * saves / views, 2) if (saves is not None and views and views > 0) else g1.NOT_MEASURED,
        "shares_1k": round(1000.0 * shares / views, 2) if (shares is not None and views and views > 0) else g1.NOT_MEASURED,
        "follows_1k": round(1000.0 * follows / views, 2) if (follows is not None and views and views > 0) else g1.NOT_MEASURED,
        "top_3_drop_seconds": top_3,
    }
    return buf.getvalue(), summary, ret_map


def _append_asset_cols_to_tsv(shot_tsv: str, asset_matches: dict[int, dict[str, Any]] | None) -> str:
    if not asset_matches:
        return shot_tsv
    lines = shot_tsv.rstrip("\n").splitlines()
    if not lines:
        return shot_tsv
    out = [lines[0] + "\tmatched_asset\tsource_in_s"]
    for idx, line in enumerate(lines[1:], start=1):
        m = asset_matches.get(idx)
        if m:
            out.append(f"{line}\t{m['matched_asset']}\t{m['source_in_s']:.2f}")
        else:
            out.append(f"{line}\t\t")
    return "\n".join(out) + "\n"


def render_edit_brief_md(
    *,
    breakdown: dict[str, Any],
    shot_summary_tsv: str,
    retention_summary: dict[str, Any],
    text_status: str,
    tuning_note: str,
    part_minutes: dict[str, float],
    speech_status: str = "measured (unverified transcript; verify brand names)",
    cuts_engine: str = "TransNetV2 (unspecified host)",
    speech_engine: str = "faster-whisper (unspecified model/host)",
    text_engine: str = "EasyOCR 1 fps + locked subtitle-band v2",
    camera_status: str | None = None,
    border_info: dict[str, Any] | None = None,
    transitions: dict[int, dict[str, Any]] | None = None,
    asset_matches: dict[int, dict[str, Any]] | None = None,
    shot_palettes: dict[str, Any] | None = None,
    missing_shots: list[str] | None = None,
) -> str:
    """Render EDIT-BRIEF.md strictly from measured facts (zero answer-key or render-script leaks)."""
    dur = float(breakdown.get("duration_s") or 0.0)
    cuts = breakdown.get("cuts") or []
    cam = breakdown.get("camera_move") or []
    subj = breakdown.get("subject_motion") or []
    mp = set(breakdown.get("measured_parts") or ())
    has_mp = "measured_parts" in breakdown
    cam_measured = ("camera_move" in mp) if has_mp else bool(cam)
    subj_measured = ("subject_motion" in mp) if has_mp else bool(subj)
    lufs = (breakdown.get("sfx_beats") or {}).get("loudness_lufs")
    freezes_measured = cam_measured or ("freezes_s" in breakdown)
    freezes = breakdown.get("freezes_s") or []
    n_shots = len(cuts) + 1
    avg_shot = (dur / n_shots) if n_shots else 0.0
    cam_status = camera_status or (
        "measured (coarse move class, inferred from pixel flow)"
        if cam_measured
        else (f"loudness measured; camera_move/subject_motion {g1.NOT_MEASURED}" if lufs is not None else g1.NOT_MEASURED)
    )
    freezes_line = (
        f"- **Freezes (>=1.5 s detected):** `{len(freezes)}`"
        + (f" ({', '.join(f'{f['start_s']:.2f}-{f['end_s']:.2f}s' for f in freezes)})" if freezes else "")
        if freezes_measured
        else f"- **Freezes (>=1.5 s detected):** `{g1.NOT_MEASURED}`"
    )

    text_not_ready = "not measured" in text_status.lower() or "skip" in text_status.lower()
    lines = [
        f"# EDIT-BRIEF — `{breakdown['clip_id']}` (Measured Facts Only)",
        "",
        *(
            ["> **REBUILD STATUS: not ready for rebuild** — on-screen text was not measured (`--skip-ocr`). Re-run with OCR before packing for an editor.", ""]
            if text_not_ready
            else []
        ),
        *(
            [f"> **MISSING SOURCES ({len(missing_shots)} shot(s)):** `{', '.join(missing_shots)}` — no matched picture or video source found.", ""]
            if missing_shots
            else []
        ),
        f"- **Duration:** `{dur:.3f} s` · **Clock:** `30 fps` · **Shots:** `{n_shots}` (`{len(cuts)}` cuts, avg `{avg_shot:.2f} s/shot`)",
        f"- **Source SHA-256:** `{breakdown['source_sha256']}`",
        f"- **Setting note:** {tuning_note}",
        f"- **Loudness (integrated):** `{lufs:.1f} LUFS`" if lufs is not None else "- **Loudness (integrated):** `not measured`",
        *(
            [f"- **Clone loudness target:** 1:1 Blind Rebuild target: match source `{lufs:.1f} LUFS` (±0.5 dB); Production channel cut: `-14.0 LUFS`"]
            if lufs is not None
            else []
        ),
        freezes_line,
        f"- **Retention source:** `{retention_summary['retention_source']}` · **Views:** `{retention_summary['views']}` · **Hold 3s/5s/10s:** `{retention_summary['hold_3s']} / {retention_summary['hold_5s']} / {retention_summary['hold_10s']}`",
        "",
        "## Measurement Status & Confidence",
        "| Part | Engine | Status / Confidence | Minutes |",
        "| --- | --- | --- | --- |",
        f"| Cuts | {cuts_engine} | measured (high on hard cuts; dissolves may drift +-0.1–0.2s) | {part_minutes.get('cuts', 0.0):.2f} |",
        f"| Speech | {speech_engine} | {speech_status} | {part_minutes.get('speech', 0.0):.2f} |",
        f"| Camera move / loudness | Farneback 160px optical flow + ffmpeg ebur128 | {cam_status} | {part_minutes.get('camera_loudness', 0.0):.2f} |",
        f"| On-screen text | {text_engine} | **{text_status}** | {part_minutes.get('subtitle_band', 0.0):.2f} |",
        "| SFX hits | — | **not measured** | — |",
        "| Layers (S3-style cutouts/tilt/blur) | — | **not measured** | — |",
        "",
        "## Camera & Motion Summary (per shot, optical flow)",
    ]
    if cam_measured and cam:
        for idx, c in enumerate(cam, start=1):
            lv = subj[idx - 1]["level"] if (subj_measured and (idx - 1) < len(subj)) else g1.NOT_MEASURED
            tag = " `flash/fade`" if (float(c["end_s"]) - float(c["start_s"])) < 0.4 else ""
            layout_txt = _format_shot_layout_tag((shot_palettes or {}).get(f"S{idx:02d}"))
            suffix = f" · {layout_txt}" if layout_txt else ""
            lines.append(f"- `S{idx:02d}` `{c['start_s']:.2f}–{c['end_s']:.2f}s`{tag}: camera=`{c['move_type']}` (speed={c.get('speed', 0.0):.2f}), subject_motion=`{lv}`{suffix}")
    else:
        lines.append(f"- `{g1.NOT_MEASURED}` (subject_motion=`{g1.NOT_MEASURED}`)")

    if border_info and border_info.get("border_frame_detected"):
        lines.append(
            f"- **Outer border / chamfer frame:** detected `border_hex={border_info.get('border_hex')}` "
            f"`border_px_est_1080p={border_info.get('border_px_est_1080p')}px` (global canvas wrapper across >=60% of shots)"
        )

    if retention_summary.get("top_3_drop_seconds"):
        lines += ["", "## Top 3 Retention Drop Seconds"]
        for d in retention_summary["top_3_drop_seconds"]:
            lines.append(f"- `t={d['t_s']}s` (`delta={d['delta_1s_pct']:+.2f}%`, edit=`{d['edit_event']}`): {d['transcript_text']}")

    non_hard = {
        sid: tr for sid, tr in sorted((transitions or {}).items())
        if int(tr.get("transition_frames", 1)) > 1
    }
    if non_hard:
        lines += ["", "## Transitions (non-hard cuts)"]
        for sid, tr in non_hard.items():
            lines.append(
                f"- `S{sid:02d}` cut `t={tr['cut_s']:.2f}s`: kind=`{tr['transition_kind']}`, "
                f"transition_frames=`{tr['transition_frames']}`, flash_frames=`{tr['flash_frames']}`"
            )

    if asset_matches:
        lines += ["", "## Raw Asset Matches (`--raw-assets-dir`)"]
        for sid, m in sorted(asset_matches.items()):
            lines.append(
                f"- `S{sid:02d}`: `{m['matched_asset']}` @ `source_in_s={m['source_in_s']:.2f}s` (mean L1={m['asset_match_diff']:.2f})"
            )

    lines += [
        "",
        "## Shot-by-Shot Table (`shot_summary.tsv`)",
        "```tsv",
        shot_summary_tsv.rstrip("\n"),
        "```",
        "",
        "## Pictures: fill in from sheets/",
    ]
    for idx, c in enumerate(cam, start=1):
        tag = " `flash/fade`" if (float(c["end_s"]) - float(c["start_s"])) < 0.4 else ""
        layout_txt = _format_shot_layout_tag((shot_palettes or {}).get(f"S{idx:02d}"))
        lines.append(f"- `S{idx:02d}` `{c['start_s']:.2f}–{c['end_s']:.2f}s`{tag}: {layout_txt}")
    if not cam:
        bounds = [0.0, *sorted(float(x) for x in cuts), dur] if dur > 0 else [0.0, 0.0]
        for idx, (b0, b1) in enumerate(zip(bounds, bounds[1:]), start=1):
            tag = " `flash/fade`" if (b1 - b0) < 0.4 else ""
            layout_txt = _format_shot_layout_tag((shot_palettes or {}).get(f"S{idx:02d}"))
            lines.append(f"- `S{idx:02d}` `{b0:.2f}–{b1:.2f}s`{tag}: {layout_txt}")

    lines += [
        "",
        "## What the Editor Still Has to Guess",
        "- Exact SFX cues, BGM ducking/drop points, and beat alignment (`SFX = not measured`).",
        "- Per-layer composition, z-order, 3D tilt, easing curves, and motion blur (`Layers = not measured`).",
        "- Exact font family, colours, outline/shadow, and animation style (`Text = unverified`).",
        "- Exact spoken brand/term spelling where Whisper transcribed phonetically.",
    ]
    return "\n".join(lines) + "\n"


def _write_early_brief(
    *,
    out: Path,
    clip_id: str,
    dur: float,
    probe: dict[str, Any],
    cuts_data: dict[str, Any],
    cam_data: dict[str, Any],
    state: dict[str, Any],
    args: argparse.Namespace,
    speech_data: dict[str, Any] | None = None,
    text_status: str = "still running",
    speech_status_override: str | None = None,
    cuts_engine: str = "TransNetV2 (unspecified host)",
    speech_engine: str = "—",
    text_engine: str = "EasyOCR 1 fps + locked subtitle-band v2",
) -> None:
    """Write EDIT-BRIEF.md + shot_summary.tsv early (speech marked 'still running' until speech finishes)."""
    measured = ["cuts", "camera_move", "subject_motion", "color_framing"]
    if cam_data.get("loudness_lufs") is not None:
        measured.append("sfx_beats")
    bd: dict[str, Any] = {
        "schema_version": "g1.v1",
        "clip_id": clip_id,
        "tool": SCHEMA_VERSION,
        "result": "test",
        "clock_fps": 30,
        "duration_s": round(dur, 3),
        "source_duration_s": round(dur, 3),
        "source_sha256": probe["source_sha256"],
        "runtime_min": round(sum(float(v.get("runtime_min") or 0.0) for v in (state.get("parts") or {}).values()), 4),
        "measured_parts": measured,
        "cuts": [round(float(c), 3) for c in (cuts_data.get("cuts") or [])],
        "camera_move": cam_data["camera_move"],
        "subject_motion": cam_data["subject_motion"],
        "color_framing": {"mean_rgb": cam_data["mean_rgb"]},
        "freezes_s": cam_data["freezes_s"],
        "notes": f"G2-S1 early brief; speech={'measured' if speech_data is not None else (speech_status_override or 'still running')}; text={text_status}.",
    }
    if cam_data.get("loudness_lufs") is not None:
        bd["sfx_beats"] = {"loudness_lufs": cam_data["loudness_lufs"]}
    if speech_data is not None:
        bd = g1.merge_whisper_transcript(
            bd,
            speech_data.get("segs") or [],
            source_duration_s=speech_data.get("duration_s"),
            duration_tol_s=DURATION_TOL_S,
        )
        speech_status = speech_status_override or "measured (unverified transcript; verify brand names)"
    else:
        speech_status = speech_status_override or "still running"
    eff_source = args.retention_source if args.video_id and args.channel != "external" else ("none_external" if args.channel == "external" else "not_available")
    placeholder_summary = {
        "retention_source": eff_source,
        "views": g1.NOT_MEASURED,
        "hold_3s": g1.NOT_MEASURED,
        "hold_5s": g1.NOT_MEASURED,
        "hold_10s": g1.NOT_MEASURED,
        "top_3_drop_seconds": [],
    }
    shot_tsv = g1.render_shot_summary_tsv(
        bd,
        clean_text=False,
        expected_duration_s=dur,
        duration_tol_s=DURATION_TOL_S,
        retention_by_sec=None,
    )
    part_minutes = {k: float((state.get("parts") or {}).get(k, {}).get("runtime_min") or 0.0) for k in ALL_STAGES}
    brief = render_edit_brief_md(
        breakdown=bd,
        shot_summary_tsv=shot_tsv,
        retention_summary=placeholder_summary,
        text_status=text_status,
        tuning_note=args.tuning_note,
        part_minutes=part_minutes,
        speech_status=speech_status,
        cuts_engine=cuts_engine,
        speech_engine=speech_engine,
        text_engine=text_engine,
    )
    (out / "shot_summary.tsv").write_text(shot_tsv, encoding="utf-8")
    (out / "EDIT-BRIEF.md").write_text(brief, encoding="utf-8")


def run_pipeline(args: argparse.Namespace) -> int:
    t_total = time.monotonic()
    clip: Path = args.clip
    out: Path = args.out
    if not clip.is_file():
        print(f"PART probe: FAILED (clip not found: {clip})", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    state_path = out / "state.json"
    part_dir = out / "parts"
    part_dir.mkdir(exist_ok=True)

    # 1. probe
    try:
        probe = _probe_video(clip)
    except Exception as exc:
        print(f"PART probe: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    state = _load_state(state_path, probe["source_sha256"])
    probe_file = part_dir / "probe.json"
    if _part_ok(state, "probe", probe_file):
        print("PART probe: SKIP (already ok)", flush=True)
        probe = _load_json(probe_file)
    else:
        _save_json(probe_file, probe)
        _mark_part(state, state_path, "probe", "ok")
        print(f"PART probe: OK dur={probe['duration_s']}s fps={probe['fps']}", flush=True)

    clip_id = args.clip_id or clip.stem
    dur = float(probe["duration_s"])

    # 2. cuts (TransNetV2)
    cuts_file = part_dir / "cuts.json"
    if _part_ok(state, "cuts", cuts_file):
        print("PART cuts: SKIP (already ok)", flush=True)
        cuts_data = _load_json(cuts_file)
    else:
        t0 = time.monotonic()
        try:
            if args.cuts_json:
                raw_c = _load_json(args.cuts_json)
                if "results" in raw_c:
                    hit = next((r for r in raw_c["results"] if r.get("clip_id") == clip_id), None)
                    if not hit:
                        raise ValueError(f"clip_id {clip_id!r} not in {args.cuts_json}")
                    cuts_data = {"engine": "transnetv2 (winbox CPU, cached)", "duration_s": hit["duration_s"], "cuts": hit["cuts"], "runtime_min": hit.get("runtime_min", 0.0)}
                else:
                    cuts_data = dict(raw_c)
                    cuts_data.setdefault("engine", "transnetv2 (cuts-json)")
            elif args.local:
                cuts_data = _run_local_worker("cuts", clip, cuts_file, venv_py=args.local_venv_py)
                cuts_data.setdefault("engine", "TransNetV2 (local CPU)")
            elif args.winbox:
                cuts_data = _run_winbox_mode(clip, "cuts", cuts_file)
                cuts_data.setdefault("engine", "TransNetV2 (winbox CPU)")
            else:
                raise RuntimeError("pass --local, --winbox, or --cuts-json (refusing silent fallback)")
            _save_json(cuts_file, cuts_data)
            rmin = float(cuts_data.get("runtime_min") or (time.monotonic() - t0) / 60.0)
            _mark_part(state, state_path, "cuts", "ok", runtime_min=rmin)
            print(f"PART cuts: OK count={len(cuts_data.get('cuts') or [])} min={rmin:.2f}", flush=True)
        except Exception as exc:
            _mark_part(state, state_path, "cuts", "failed", detail=str(exc))
            print(f"PART cuts: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
            return 1

    # 3. contact_sheets (single decode pass at 216x384; 3 frames/shot; 12 shots/sheet)
    sheets_meta_file = part_dir / "contact_sheets.json"
    if _part_ok(state, "contact_sheets", sheets_meta_file):
        print("PART contact_sheets: SKIP (already ok)", flush=True)
        sheets_meta = _load_json(sheets_meta_file)
    elif args.skip_sheets:
        sheets_meta = {"sheets": [], "top_palette_hex": [], "status": "skipped"}
    else:
        t0 = time.monotonic()
        try:
            cuts_list = cuts_data.get("cuts") or []
            transitions_map = classify_cut_transitions(clip, cuts_list)
            raw_assets_dir = getattr(args, "raw_assets_dir", None)
            asset_matches_map = (
                match_shots_to_raw_assets(clip, cuts_list, dur, raw_assets_dir)
                if raw_assets_dir
                else {}
            )
            sheets_meta = generate_contact_sheets(
                clip, cuts_list, dur, out / "sheets", clip_id=clip_id,
                transitions_by_shot=transitions_map,
                asset_matches_by_shot=asset_matches_map,
            )
            sheets_meta["transitions"] = {str(k): v for k, v in transitions_map.items()}
            sheets_meta["asset_matches"] = {str(k): v for k, v in asset_matches_map.items()}
            _save_json(sheets_meta_file, sheets_meta)
            rmin = (time.monotonic() - t0) / 60.0
            _mark_part(state, state_path, "contact_sheets", "ok", runtime_min=rmin)
            print(f"PART contact_sheets: OK sheets={len(sheets_meta['sheets'])} shots={sheets_meta['shots']} min={rmin:.2f}", flush=True)
        except Exception as exc:
            _mark_part(state, state_path, "contact_sheets", "failed", detail=str(exc))
            print(f"PART contact_sheets: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr, flush=True)
            return 1

    # 4. camera_loudness (local lightweight Farneback + ebur128)
    cam_file = part_dir / "camera_loudness.json"
    if _part_ok(state, "camera_loudness", cam_file):
        print("PART camera_loudness: SKIP (already ok)", flush=True)
        cam_data = _load_json(cam_file)
    else:
        t0 = time.monotonic()
        try:
            cam, subj, freezes, mean_rgb = g1._classify_camera_and_motion(clip, cuts_data.get("cuts") or [], dur)
            audio_info = g1._audio_onsets_and_lufs(clip)
            cam_data = {
                "camera_move": cam,
                "subject_motion": subj,
                "freezes_s": freezes,
                "mean_rgb": mean_rgb,
                "loudness_lufs": audio_info.get("loudness_lufs"),
                "runtime_min": round((time.monotonic() - t0) / 60.0, 4),
            }
            _save_json(cam_file, cam_data)
            _mark_part(state, state_path, "camera_loudness", "ok", runtime_min=cam_data["runtime_min"])
            print(f"PART camera_loudness: OK lufs={cam_data['loudness_lufs']} min={cam_data['runtime_min']:.2f}", flush=True)
        except Exception as exc:
            _mark_part(state, state_path, "camera_loudness", "failed", detail=str(exc))
            print(f"PART camera_loudness: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
            return 1

    # 4b. Early EDIT-BRIEF.md + shot_summary.tsv (speech shown as 'still running' or 'not measured (skipped)')
    cuts_engine = str(cuts_data.get("engine") or "TransNetV2 (unspecified host)")
    speech_file = part_dir / "speech.json"
    sb_file = part_dir / "subtitle_band.json"
    speech_already_done = _part_ok(state, "speech", speech_file, allow_skipped=bool(args.skip_speech))
    sb_already_done = _part_ok(state, "subtitle_band", sb_file, allow_skipped=bool(args.skip_ocr))
    if not speech_already_done:
        try:
            if cuts_data.get("duration_s") is not None:
                g1.check_duration_match(dur, float(cuts_data["duration_s"]), tol_s=DURATION_TOL_S, label="cuts duration_match")
            _write_early_brief(
                out=out,
                clip_id=clip_id,
                dur=dur,
                probe=probe,
                cuts_data=cuts_data,
                cam_data=cam_data,
                state=state,
                args=args,
                speech_data=None,
                text_status=("not measured (skipped by --skip-ocr)" if args.skip_ocr else "still running"),
                speech_status_override=("not measured (skipped)" if args.skip_speech else "still running"),
                cuts_engine=cuts_engine,
                speech_engine=("—" if args.skip_speech else "faster-whisper (pending)"),
                text_engine=("—" if args.skip_ocr else "EasyOCR 1 fps + locked subtitle-band v2"),
            )
            print(f"PART early_brief: OK (speech={'not measured (skipped)' if args.skip_speech else 'still running'}) -> {out / 'EDIT-BRIEF.md'}", flush=True)
        except Exception as exc:
            print(f"PART early_brief: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
            return 1

    # 5. speech (faster-whisper int8 vad=False, no prompt; skipped ok re-runs when --skip-speech is absent)
    speech_rerun = False
    if speech_already_done:
        print("PART speech: SKIP (already ok)", flush=True)
        speech_data = _load_json(speech_file)
    else:
        speech_rerun = True
        t0 = time.monotonic()
        try:
            was_sp_skipped = False
            if args.whisper_json:
                raw_w = _load_json(args.whisper_json)
                if "s2_results" in raw_w and clip_id == "S2":
                    speech_data = dict(next(r for r in raw_w["s2_results"] if r.get("label") == "large_v3_int8_vad_off"))
                    speech_data.setdefault("engine", "faster-whisper large-v3 int8 vad=False (winbox, cached)")
                elif "s3_result" in raw_w and clip_id == "S3":
                    speech_data = dict(raw_w["s3_result"])
                    speech_data.setdefault("engine", "faster-whisper large-v3 int8 vad=False (winbox, cached)")
                elif "segs" in raw_w:
                    speech_data = dict(raw_w)
                    model_lbl = str(speech_data.get("model") or "whisper-json")
                    speech_data.setdefault("engine", f"faster-whisper {model_lbl} (whisper-json)")
                else:
                    raise ValueError(f"cannot locate speech segments for {clip_id!r} in {args.whisper_json}")
            elif args.skip_speech:
                speech_data = {"segs": [], "duration_s": None, "status": "not measured (skipped)", "engine": "—", "skipped": True, "runtime_min": 0.0}
                was_sp_skipped = True
            elif args.local:
                speech_data = _run_local_speech_turbo(clip, speech_file)
                speech_data.setdefault("engine", "faster-whisper turbo int8 vad=False (local, beam=1, temp=0)")
            elif args.winbox:
                speech_data = _run_winbox_mode(clip, "speech", speech_file)
                speech_data.setdefault("engine", "faster-whisper large-v3 int8 vad=False (winbox CPU)")
            else:
                raise RuntimeError("pass --local, --winbox, --whisper-json, or explicit --skip-speech")
            _save_json(speech_file, speech_data)
            rmin = float(speech_data.get("runtime_min") or (time.monotonic() - t0) / 60.0)
            _mark_part(
                state,
                state_path,
                "speech",
                "ok",
                runtime_min=rmin,
                detail=("skipped (--skip-speech)" if was_sp_skipped else ""),
                skipped=was_sp_skipped,
            )
            print(f"PART speech: OK segs={len(speech_data.get('segs') or [])} min={rmin:.2f} ({speech_data.get('status') or 'measured'})", flush=True)
        except Exception as exc:
            _mark_part(state, state_path, "speech", "failed", detail=str(exc))
            print(f"PART speech: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
            return 1

        # Rewrite EDIT-BRIEF.md + shot_summary.tsv right after speech ends (before potentially slow OCR)
        if not sb_already_done and not speech_data.get("skipped"):
            try:
                _write_early_brief(
                    out=out,
                    clip_id=clip_id,
                    dur=dur,
                    probe=probe,
                    cuts_data=cuts_data,
                    cam_data=cam_data,
                    state=state,
                    args=args,
                    speech_data=speech_data,
                    text_status=("not measured (skipped by --skip-ocr)" if args.skip_ocr else "still running"),
                    cuts_engine=cuts_engine,
                    speech_engine=str(speech_data.get("engine") or "faster-whisper (unspecified model/host)"),
                    text_engine=("—" if args.skip_ocr else "EasyOCR 1 fps + locked subtitle-band v2"),
                )
            except ValueError as exc:
                _mark_part(state, state_path, "duration_guard", "failed", detail=str(exc))
                print(f"PART duration_guard: FAILED ({exc})", file=sys.stderr)
                return 1

    # 6. subtitle_band (EasyOCR 1 fps + locked v2; always flagged unverified; skipped ok re-runs when --skip-ocr is absent)
    ocr_rerun = False
    if sb_already_done:
        print("PART subtitle_band: SKIP (already ok)", flush=True)
        sb_data = _load_json(sb_file)
    else:
        ocr_rerun = True
        t0 = time.monotonic()
        try:
            if args.ocr_json:
                raw_o = _load_json(args.ocr_json)
                boxes = raw_o["boxes"] if isinstance(raw_o, dict) and "boxes" in raw_o else raw_o
                sb_data = g1.detect_subtitle_band(boxes)
                sb_data["text_items"] = extract_onscreen_text_items(boxes, clip_path=clip)
                sb_data["status"] = "unverified (EasyOCR 1 fps, locked subtitle-band v2)"
                sb_data["engine"] = "EasyOCR 1 fps + locked subtitle-band v2 (ocr-json)"
                sb_data["runtime_min"] = float(raw_o.get("runtime_min") or 0.0) if isinstance(raw_o, dict) else 0.0
                was_skipped = False
            elif args.skip_ocr:
                sb_data = {"band": None, "text": [], "text_items": [], "status": "not measured (skipped by --skip-ocr)", "engine": "—", "skipped": True, "runtime_min": 0.0}
                was_skipped = True
            elif args.local:
                raw_o = _run_local_worker("ocr", clip, part_dir / "ocr_raw.json", venv_py=args.local_venv_py)
                boxes = raw_o["boxes"] if isinstance(raw_o, dict) and "boxes" in raw_o else raw_o
                sb_data = g1.detect_subtitle_band(boxes)
                sb_data["text_items"] = extract_onscreen_text_items(boxes, clip_path=clip)
                sb_data["status"] = "unverified (EasyOCR 1 fps, locked subtitle-band v2)"
                sb_data["engine"] = "EasyOCR 1 fps + locked subtitle-band v2 (local CPU)"
                sb_data["runtime_min"] = float(raw_o.get("runtime_min") or 0.0) if isinstance(raw_o, dict) else 0.0
                was_skipped = False
            elif args.winbox:
                raw_o = _run_winbox_mode(clip, "ocr", part_dir / "ocr_raw.json", extra_arg="1.0")
                sb_data = g1.detect_subtitle_band(raw_o["boxes"])
                sb_data["text_items"] = extract_onscreen_text_items(raw_o["boxes"], clip_path=clip)
                sb_data["status"] = "unverified (EasyOCR 1 fps, locked subtitle-band v2)"
                sb_data["engine"] = "EasyOCR 1 fps + locked subtitle-band v2 (winbox CPU)"
                sb_data["runtime_min"] = float(raw_o.get("runtime_min") or 0.0)
                was_skipped = False
            else:
                raise RuntimeError("pass --local, --winbox, --ocr-json, or explicit --skip-ocr")
            _save_json(sb_file, sb_data)
            rmin = float(sb_data.get("runtime_min") or (time.monotonic() - t0) / 60.0)
            _mark_part(
                state,
                state_path,
                "subtitle_band",
                "ok",
                runtime_min=rmin,
                detail=("skipped (--skip-ocr)" if was_skipped else ""),
                skipped=was_skipped,
            )
            print(f"PART subtitle_band: OK band={sb_data.get('band')} segs={len(sb_data.get('text') or [])} ({sb_data['status']})", flush=True)
        except Exception as exc:
            _mark_part(state, state_path, "subtitle_band", "failed", detail=str(exc))
            print(f"PART subtitle_band: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
            return 1

    # 7. duration_guard (+-2.0 s across probe, cuts, speech, retention)
    try:
        if cuts_data.get("duration_s") is not None:
            g1.check_duration_match(dur, float(cuts_data["duration_s"]), tol_s=DURATION_TOL_S, label="cuts duration_match")
        if speech_data.get("duration_s") is not None:
            g1.check_duration_match(dur, float(speech_data["duration_s"]), tol_s=DURATION_TOL_S, label="speech duration_match")
        retention_entry = _load_retention_entry(args.retention_pull, args.video_id)
        if retention_entry and retention_entry.get("duration_s") is not None:
            g1.check_duration_match(dur, float(retention_entry["duration_s"]), tol_s=DURATION_TOL_S, label="retention duration_match")
        _mark_part(state, state_path, "duration_guard", "ok")
        print("PART duration_guard: OK (+-2.0s)", flush=True)
    except Exception as exc:
        _mark_part(state, state_path, "duration_guard", "failed", detail=str(exc))
        print(f"PART duration_guard: FAILED ({exc})", file=sys.stderr)
        return 1

    # 8. outputs (breakdown.json, shot_summary.tsv, retention_map.csv, retention_summary.json, EDIT-BRIEF.md)
    out_files = [
        out / "breakdown.json",
        out / "shot_summary.tsv",
        out / "retention_map.csv",
        out / "retention_summary.json",
        out / "EDIT-BRIEF.md",
    ]
    if not speech_rerun and not ocr_rerun and _part_ok(state, "outputs") and all(p.is_file() for p in out_files):
        print("PART outputs: SKIP (already ok)", flush=True)
        return 0

    try:
        speech_skipped = bool(speech_data.get("skipped")) or str(speech_data.get("status") or "").startswith("not measured")
        text_skipped = bool(sb_data.get("skipped")) or str(sb_data.get("status") or "").startswith("not measured")
        measured = ["cuts", "camera_move", "subject_motion", "color_framing"]
        if cam_data.get("loudness_lufs") is not None:
            measured.append("sfx_beats")
        if not text_skipped:
            measured.append("text")

        rebuild_blockers = ["text_not_measured"] if text_skipped else []
        breakdown: dict[str, Any] = {
            "schema_version": "g1.v1",
            "clip_id": clip_id,
            "tool": SCHEMA_VERSION,
            "result": "test",
            "clock_fps": 30,
            "duration_s": round(dur, 3),
            "source_duration_s": round(dur, 3),
            "source_sha256": probe["source_sha256"],
            "runtime_min": round(sum(float(v.get("runtime_min") or 0.0) for v in (state.get("parts") or {}).values()), 4),
            "measured_parts": measured,
            "cuts": [round(float(c), 3) for c in (cuts_data.get("cuts") or [])],
            "camera_move": cam_data["camera_move"],
            "subject_motion": cam_data["subject_motion"],
            "color_framing": {"mean_rgb": cam_data["mean_rgb"]},
            "freezes_s": cam_data["freezes_s"],
            "notes": f"G2-S1 measured-only breakdown; speech={'not measured (skipped)' if speech_skipped else 'measured'}; text={sb_data['status']}; SFX hits and layers=not measured.",
        }
        if cam_data.get("loudness_lufs") is not None:
            breakdown["sfx_beats"] = {"loudness_lufs": cam_data["loudness_lufs"]}
        if not text_skipped and sb_data.get("text"):
            breakdown["text"] = [{"start_s": float(x["start_s"]), "end_s": float(x["end_s"]), "text": str(x["text"])} for x in sb_data["text"]]
        # Keep breakdown.json strictly valid against g1.v1 (additionalProperties: false);
        # store enriched per-text fields and rebuild readiness in onscreen_text.json.
        onscreen_text_payload = {
            "schema": "onscreen_text.v1",
            "clip_id": clip_id,
            "source_sha256": probe["source_sha256"],
            "ready_for_rebuild": not rebuild_blockers,
            "rebuild_blockers": rebuild_blockers,
            "status": sb_data["status"],
            "items": [] if text_skipped else list(sb_data.get("text_items") or []),
        }

        if not speech_skipped:
            breakdown = g1.merge_whisper_transcript(
                breakdown,
                speech_data.get("segs") or [],
                source_duration_s=speech_data.get("duration_s"),
                duration_tol_s=DURATION_TOL_S,
            )
            speech_status_out = "measured (unverified transcript; verify brand names)"
        else:
            speech_status_out = "not measured (skipped)"
        g1.validate_record(breakdown)

        ret_csv, ret_summary, ret_map = build_retention_outputs(
            breakdown=breakdown,
            platform=args.platform,
            channel=args.channel,
            video_id=args.video_id,
            retention_entry=retention_entry,
            retention_source=args.retention_source,
        )
        raw_tr = sheets_meta.get("transitions") or {}
        transitions_map_out = {int(k): v for k, v in raw_tr.items() if str(k).isdigit()}
        raw_am = sheets_meta.get("asset_matches") or {}
        asset_matches_out = {int(k): v for k, v in raw_am.items() if str(k).isdigit()}
        # V2 PR 1: run recursive video/image/audio source matching when --raw-assets-dir is given.
        missing_shots_out: list[str] | None = None
        if getattr(args, "raw_assets_dir", None):
            from tools import video_source_match as vsm
            sm_data = vsm.match_sources_for_clip(
                clip,
                [float(c) for c in (cuts_data.get("cuts") or [])],
                dur,
                args.raw_assets_dir,
            )
            _save_json(out / "source_matches.json", sm_data)
            missing_shots_out = vsm.missing_shot_ids(sm_data)
            for shot in sm_data.get("shots") or []:
                sid = int(shot["shot_index"])
                matched = [
                    ly for ly in (shot.get("layers") or [])
                    if ly.get("status") == "matched" and ly.get("layer") in ("image", "video")
                ]
                if matched and sid not in asset_matches_out:
                    top = sorted(matched, key=lambda x: float(x.get("score") or 0.0), reverse=True)[0]
                    asset_matches_out[sid] = {
                        "matched_asset": top.get("rel_path") or Path(top["file"]).name,
                        "source_in_s": float(top.get("source_in_s") or 0.0),
                        "asset_match_diff": float(top.get("asset_match_diff") or 0.0),
                        "sha256": top.get("sha256"),
                        "score": top.get("score"),
                    }
        shot_tsv = _append_asset_cols_to_tsv(
            g1.render_shot_summary_tsv(
                breakdown,
                clean_text=False,
                expected_duration_s=dur,
                duration_tol_s=DURATION_TOL_S,
                retention_by_sec=ret_map,
            ),
            asset_matches_out if getattr(args, "raw_assets_dir", None) else None,
        )
        part_minutes = {k: float((state.get("parts") or {}).get(k, {}).get("runtime_min") or 0.0) for k in ALL_STAGES}
        pal_path_raw = sheets_meta.get("palettes_file")
        shot_palettes_out = _load_json(Path(pal_path_raw)) if (pal_path_raw and Path(pal_path_raw).is_file()) else None
        edit_brief = render_edit_brief_md(
            breakdown=breakdown,
            shot_summary_tsv=shot_tsv,
            retention_summary=ret_summary,
            text_status=sb_data["status"],
            tuning_note=args.tuning_note,
            part_minutes=part_minutes,
            speech_status=speech_status_out,
            cuts_engine=cuts_engine,
            speech_engine=("—" if speech_skipped else str(speech_data.get("engine") or "faster-whisper (unspecified model/host)")),
            text_engine=("—" if text_skipped else str(sb_data.get("engine") or "EasyOCR 1 fps + locked subtitle-band v2")),
            border_info=sheets_meta,
            transitions=transitions_map_out,
            asset_matches=asset_matches_out if getattr(args, "raw_assets_dir", None) else None,
            shot_palettes=shot_palettes_out,
            missing_shots=missing_shots_out,
        )

        _save_json(out / "breakdown.json", breakdown)
        _save_json(out / "onscreen_text.json", onscreen_text_payload)
        (out / "shot_summary.tsv").write_text(shot_tsv, encoding="utf-8")
        (out / "retention_map.csv").write_text(ret_csv, encoding="utf-8")
        _save_json(out / "retention_summary.json", ret_summary)
        (out / "EDIT-BRIEF.md").write_text(edit_brief, encoding="utf-8")
        if getattr(args, "pack_out", None):
            from tools import video_source_match as vsm
            vsm.build_rebuild_pack(out, args.pack_out)
        _mark_part(state, state_path, "outputs", "ok", runtime_min=(time.monotonic() - t_total) / 60.0)
        print(f"PART outputs: OK -> {out}", flush=True)
    except Exception as exc:
        _mark_part(state, state_path, "outputs", "failed", detail=str(exc))
        print(f"PART outputs: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    return 0


def run_winbox_jobs(spec_path: Path) -> int:
    """Run a sequential JSON list of winbox CPU jobs (BELOW_NORMAL, one at a time, resumable)."""
    jobs = _load_json(spec_path)
    failed = 0
    for job in jobs:
        jid = job["id"]
        mode = job["mode"]
        clip = Path(job["clip"])
        dst = Path(job["out"])
        extra = str(job.get("extra_arg") or "")
        if dst.is_file() and dst.stat().st_size > 10:
            print(f"JOB {jid}: SKIP (already exists: {dst})", flush=True)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        print(f"JOB {jid}: START mode={mode}", flush=True)
        try:
            res = _run_winbox_mode(clip, mode, dst, extra_arg=extra)
            print(f"JOB {jid}: OK min={res.get('runtime_min', 0.0)} -> {dst}", flush=True)
        except Exception as exc:
            failed += 1
            print(f"JOB {jid}: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr, flush=True)
    return 1 if failed else 0


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("clip", type=Path, nargs="?", help="Input video file (.mp4)")
    ap.add_argument("--winbox-jobs", type=Path, help="Run a sequential JSON list of winbox CPU jobs")
    ap.add_argument("--out", type=Path, help="Output directory (resumable)")
    ap.add_argument("--clip-id", default="", help="Short clip ID (default: file stem)")
    ap.add_argument("--platform", default="tiktok", choices=("tiktok", "youtube"))
    ap.add_argument("--channel", default="external", help="mypasakon | black_liquidity | jadetally | external")
    ap.add_argument("--video-id", default="", help="Platform video ID for retention join")
    ap.add_argument("--retention-pull", type=Path, help="Pull JSON (bl_studio_pull.py format)")
    ap.add_argument("--retention-source", default="tiktok_studio_cdp", choices=("tiktok_studio_cdp", "yt_analytics_api", "none_external"))
    ap.add_argument("--cuts-json", type=Path, help="Precomputed TransNetV2 cuts JSON")
    ap.add_argument("--whisper-json", type=Path, help="Precomputed Whisper large-v3 int8 vad=False JSON")
    ap.add_argument("--ocr-json", type=Path, help="Precomputed EasyOCR 1 fps JSON")
    ap.add_argument("--skip-speech", action="store_true", help="Explicitly mark speech as not measured (never silent)")
    ap.add_argument("--skip-ocr", action="store_true", help="Explicitly mark text as not measured (never silent)")
    ap.add_argument("--skip-sheets", action="store_true", help="Skip contact sheet generation")
    ap.add_argument("--raw-assets-dir", type=Path, default=None, help="Optional folder of raw assets (searched recursively: video, image, audio)")
    ap.add_argument("--pack-out", type=Path, default=None, help="Optional editor rebuild pack output directory (refuses missing OCR or source_matches.json)")
    ap.add_argument("--local", action="store_true", help="Run missing speech (turbo int8) and cuts/ocr (g2_local_worker.py) on Contabo under flock + MemoryMax=2500M")
    ap.add_argument("--local-venv-py", type=Path, default=LOCAL_VENV_PY, help="Python executable inside local torch/easyocr venv")
    ap.add_argument("--winbox", action="store_true", help="Run missing cuts/speech/ocr parts on winbox CPU (BELOW_NORMAL)")
    ap.add_argument("--tuning-note", default="un-tuned (G1 locked defaults)")
    args = ap.parse_args(argv)
    if args.winbox_jobs:
        return run_winbox_jobs(args.winbox_jobs)
    if not args.clip or not args.out:
        ap.error("clip and --out are required unless --winbox-jobs is set")
    return run_pipeline(args)


if __name__ == "__main__":
    raise SystemExit(_cli())
