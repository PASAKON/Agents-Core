#!/usr/bin/env python3
"""Contabo RAM-capped faster-whisper turbo (large-v3-turbo) int8 fallback (winbox offline).

Gates enforced before running:
  1. Available RAM >= 2800 MB and disk used < 90%.
  2. Scores turbo on S2 against the reference script first.
     If CER_norm > 20.0%, stops immediately (exit 4) WITHOUT running S1.
  3. Run under: systemd-run --scope -p MemoryMax=2500M -p MemorySwapMax=0 -p CPUQuota=200% nice -n 15
"""
from __future__ import annotations

import argparse
import gc
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import g1_whisper_winbox as ww  # noqa: E402


def _mem_available_mb() -> int:
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return 0


def _host_gate(min_ram_mb: int = 2800, max_disk_pct: float = 90.0) -> None:
    ram_mb = _mem_available_mb()
    du = shutil.disk_usage("/opt/MoonieXHQ")
    disk_pct = 100.0 * du.used / du.total
    print(f"[gate] ram_avail={ram_mb} MB (need >={min_ram_mb}) disk={disk_pct:.1f}% (stop >={max_disk_pct}%)", flush=True)
    if ram_mb < min_ram_mb:
        sys.exit(f"STOP: ram_avail={ram_mb} MB < {min_ram_mb} MB")
    if disk_pct >= max_disk_pct:
        sys.exit(f"STOP: disk={disk_pct:.1f}% >= {max_disk_pct}%")


def _decode_audio(clip: Path) -> tuple[np.ndarray, float]:
    dur_s = float(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(clip)],
            text=True,
        ).strip()
    )
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-i", str(clip),
         "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32).copy(), dur_s


def _transcribe(model, audio: np.ndarray, dur_s: float, label: str) -> dict:
    t0 = time.monotonic()
    print(f"[start {label}] turbo int8 vad=False no_prompt dur={dur_s:.2f}s", flush=True)
    segments, _info = model.transcribe(
        audio, language="th", vad_filter=False, beam_size=5, word_timestamps=False,
    )
    segs = [
        {"start_s": round(float(s.start), 3), "end_s": round(float(s.end), 3), "text": (s.text or "").strip()}
        for s in segments
    ]
    cov_s = 0.0
    ivs = sorted((s["start_s"], s["end_s"]) for s in segs if s["end_s"] > s["start_s"])
    if ivs:
        c0, c1 = ivs[0]
        for a, b in ivs[1:]:
            if a <= c1:
                c1 = max(c1, b)
            else:
                cov_s += c1 - c0
                c0, c1 = a, b
        cov_s += c1 - c0
    rmin = (time.monotonic() - t0) / 60.0
    cov_pct = (100.0 * cov_s / dur_s) if dur_s > 0 else 0.0
    print(f"[done {label}] segs={len(segs)} cov={cov_pct:.1f}% ({cov_s:.2f}/{dur_s:.2f}s) min={rmin:.2f}", flush=True)
    return {
        "label": label,
        "model": "turbo",
        "compute_type": "int8",
        "vad_filter": False,
        "ok": True,
        "duration_s": round(dur_s, 3),
        "speech_s": round(cov_s, 3),
        "coverage_pct": round(cov_pct, 2),
        "runtime_min": round(rmin, 3),
        "seg_count": len(segs),
        "segs": segs,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--s2", type=Path, required=True)
    ap.add_argument("--s2-tsv", type=Path, required=True)
    ap.add_argument("--s1", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--max-cer", type=float, default=20.0)
    args = ap.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    _host_gate()

    from faster_whisper import WhisperModel
    t_load = time.monotonic()
    print("[load] WhisperModel('turbo', cpu, int8, cpu_threads=2)", flush=True)
    model = WhisperModel("turbo", device="cpu", compute_type="int8", cpu_threads=2)
    load_min = round((time.monotonic() - t_load) / 60.0, 3)
    print(f"[load] ready in {load_min:.2f}m (ram_avail={_mem_available_mb()} MB)", flush=True)

    # 1. Gate on S2 first (ref: large-v3 CER_norm = 11.3%).
    ref_raw = ww.load_script_tsv_text(args.s2_tsv)
    a2, d2 = _decode_audio(args.s2)
    s2_res = _transcribe(model, a2, d2, "S2_turbo_int8_vad_off")
    del a2
    gc.collect()
    s2_scored = ww.score_s2_speech(s2_res, ref_raw)
    s2_scored["load_min"] = load_min
    (args.out / "S2_turbo.json").write_text(json.dumps(s2_scored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cer = float(s2_scored["cer_norm_pct"])
    print(f"[gate S2] CER_norm={cer:.2f}% CER_raw={s2_scored['cer_raw_pct']:.2f}% seq={s2_scored['seq_score_pct']:.2f}% cov={s2_scored['coverage_pct']:.1f}%", flush=True)
    if cer > args.max_cer:
        print(f"STOP: S2 turbo CER_norm={cer:.2f}% > {args.max_cer:.1f}% — report to CTO before running S1", file=sys.stderr, flush=True)
        return 4

    # 2. Run S1
    _host_gate(min_ram_mb=1200)  # model already resident in RAM
    a1, d1 = _decode_audio(args.s1)
    s1_res = _transcribe(model, a1, d1, "S1_turbo_int8_vad_off")
    s1_res["load_min"] = 0.0
    (args.out / "S1_turbo.json").write_text(json.dumps(s1_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"SAVED {args.out / 'S2_turbo.json'} and {args.out / 'S1_turbo.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
