#!/usr/bin/env python3
"""G1 free ($0) Winbox CPU faster-whisper benchmark orchestrator.

Runs on Contabo (via one CEO-approved Run card) and dispatches a self-contained
Python worker to winbox using the existing venv at C:\\Users\\passg\\g1-cpu-proof.
  - NEVER touches MT5, terminal64, or ea-live.
  - NEVER deletes C:\\Users\\passg\\g1-cpu-proof (CTO deletes it at the end).
  - Writes only inside C:\\Users\\passg\\g1-cpu-proof\\speech_bench\\ and cleans
    its own copied clip files before exiting.
  - Decodes audio via ffmpeg to 16 kHz mono float32 PCM (avoids PyAV bugs).
  - Runs 3 settings on S2:
      1) small / int8 / vad_filter=True
      2) small / int8 / vad_filter=False
      3) large-v3 / int8 / vad_filter=False
  - Picks the best setting on S2 (lowest CER vs SCRIPT_v2.tsv, tie-break higher
    coverage, faster), then runs S3 with the EXACT SAME setting (no tuning on S3).
  - Pulls results JSON back to --out on Contabo.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

WINBOX_HOST = "winbox"
WINBOX_ROOT = r"C:\Users\passg\g1-cpu-proof"
WINBOX_PY = r"C:\Users\passg\g1-cpu-proof\venv\Scripts\python.exe"
WINBOX_BENCH = r"C:\Users\passg\g1-cpu-proof\speech_bench"

# Self-contained remote worker executed on winbox CPU.
REMOTE_WORKER = r'''
import ctypes, gc, json, os, shutil, subprocess, sys, time
from pathlib import Path
import numpy as np

ROOT = Path(r"C:\Users\passg\g1-cpu-proof")
BENCH = Path(__file__).resolve().parent
LOW = 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS

os.environ.update({
    "PYTHONUTF8": "1",
    "OMP_NUM_THREADS": "4",
    "MKL_NUM_THREADS": "4",
    "HF_HOME": str(ROOT / "cache" / "hf"),
    "TORCH_HOME": str(ROOT / "cache" / "torch"),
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


def host_gate(label, min_ram_gb=3.0, max_disk_pct=88.0):
    m = MEM()
    m.len = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    d = shutil.disk_usage(ROOT)
    ram_gb = m.avail / 2**30
    disk_pct = 100.0 * d.used / d.total
    print(f"[gate {label}] ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%", flush=True)
    if ram_gb < min_ram_gb or disk_pct > max_disk_pct:
        return False, f"ram_free={ram_gb:.2f} GB (<{min_ram_gb}) or disk={disk_pct:.1f}% (>{max_disk_pct})"
    return True, f"ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%"


def decode_audio(video_path: Path):
    dur_out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
        text=True,
    ).strip()
    dur_s = float(dur_out) if dur_out else 0.0
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-threads", "4", "-i", str(video_path),
         "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout
    audio = np.frombuffer(raw, dtype=np.float32).copy()
    return audio, dur_s


def union_duration(segs):
    ivs = sorted((float(s["start_s"]), float(s["end_s"])) for s in segs if float(s["end_s"]) > float(s["start_s"]))
    if not ivs:
        return 0.0
    cur0, cur1 = ivs[0]
    total = 0.0
    for a, b in ivs[1:]:
        if a <= cur1:
            cur1 = max(cur1, b)
        else:
            total += cur1 - cur0
            cur0, cur1 = a, b
    return total + (cur1 - cur0)


def run_one(model_name, compute_type, vad_filter, audio, dur_s, label, initial_prompt=None):
    from faster_whisper import WhisperModel
    min_ram = 4.0 if "large" in model_name else 3.0
    ok, note = host_gate(label, min_ram_gb=min_ram)
    if not ok:
        return {"label": label, "model": model_name, "compute_type": compute_type,
                "vad_filter": vad_filter, "initial_prompt": initial_prompt,
                "ok": False, "error": f"gate_blocked: {note}"}
    t0 = time.monotonic()
    print(f"[start {label}] model={model_name} compute={compute_type} vad={vad_filter} prompt={bool(initial_prompt)}", flush=True)
    model = WhisperModel(model_name, device="cpu", compute_type=compute_type, cpu_threads=4)
    load_min = (time.monotonic() - t0) / 60.0
    t1 = time.monotonic()
    kwargs = dict(
        language="th",
        vad_filter=vad_filter,
        beam_size=5,
        word_timestamps=False,
    )
    if initial_prompt:
        kwargs["initial_prompt"] = initial_prompt
    segments, _info = model.transcribe(audio, **kwargs)
    segs = []
    for s in segments:
        txt = (s.text or "").strip()
        segs.append({"start_s": round(float(s.start), 3), "end_s": round(float(s.end), 3), "text": txt})
    transcribe_min = (time.monotonic() - t1) / 60.0
    total_min = (time.monotonic() - t0) / 60.0
    cov_s = union_duration(segs)
    cov_pct = (100.0 * cov_s / dur_s) if dur_s > 0 else 0.0
    print(f"[done {label}] segs={len(segs)} cov={cov_pct:.1f}% ({cov_s:.2f}/{dur_s:.2f}s) "
          f"load={load_min:.2f}m trans={transcribe_min:.2f}m total={total_min:.2f}m", flush=True)
    del model
    gc.collect()
    return {
        "label": label,
        "model": model_name,
        "compute_type": compute_type,
        "vad_filter": vad_filter,
        "initial_prompt": initial_prompt,
        "ok": True,
        "duration_s": round(dur_s, 3),
        "speech_s": round(cov_s, 3),
        "coverage_pct": round(cov_pct, 2),
        "load_min": round(load_min, 3),
        "transcribe_min": round(transcribe_min, 3),
        "runtime_min": round(total_min, 3),
        "seg_count": len(segs),
        "segs": segs,
    }


def main():
    if not (ROOT / "venv" / "Scripts" / "python.exe").is_file():
        sys.exit("STOP: existing venv missing")
    s2 = BENCH / "S2.mp4"
    s3 = BENCH / "S3.mp4"
    a2, d2 = decode_audio(s2)
    a3, d3 = decode_audio(s3)
    print(f"[audio] S2={d2:.2f}s ({a2.size} samples) | S3={d3:.2f}s ({a3.size} samples)", flush=True)

    # Read optional winner override or evaluate all 3 on S2
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    prompt_file = BENCH / "initial_prompt.txt"
    initial_prompt = prompt_file.read_text(encoding="utf-8").strip() if prompt_file.is_file() else None
    out_path = BENCH / f"out_{mode}.json"
    if mode == "s2":
        configs = [
            ("small_vad_on", "small", "int8", True),
            ("small_vad_off", "small", "int8", False),
            ("large_v3_int8_vad_off", "large-v3", "int8", False),
        ]
        results = []
        for label, mname, ctype, vad in configs:
            try:
                results.append(run_one(mname, ctype, vad, a2, d2, label, initial_prompt=initial_prompt))
            except Exception as exc:
                results.append({"label": label, "model": mname, "compute_type": ctype,
                                "vad_filter": vad, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        out_path.write_text(json.dumps({"s2": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    elif mode == "s3":
        mname, ctype, vad = sys.argv[2], sys.argv[3], sys.argv[4].lower() == "true"
        res = run_one(mname, ctype, vad, a3, d3, f"s3_{mname}_{'vad_on' if vad else 'vad_off'}", initial_prompt=initial_prompt)
        out_path.write_text(json.dumps({"s3": res}, ensure_ascii=False, indent=2), encoding="utf-8")
    elif mode == "glossary":
        mname, ctype, vad = sys.argv[2], sys.argv[3], sys.argv[4].lower() == "true"
        s2_res = run_one(mname, ctype, vad, a2, d2, f"s2_{mname}_prompt", initial_prompt=initial_prompt)
        s3_res = run_one(mname, ctype, vad, a3, d3, f"s3_{mname}_prompt", initial_prompt=initial_prompt)
        out_path.write_text(json.dumps({"s2": s2_res, "s3": s3_res}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[saved] {out_path}", flush=True)


if __name__ == "__main__":
    main()
'''


def _thai_norm(s: str) -> str:
    digits = {
        "0": "ศูนย์", "1": "หนึ่ง", "2": "สอง", "3": "สาม", "4": "สี่",
        "5": "ห้า", "6": "หก", "7": "เจ็ด", "8": "แปด", "9": "เก้า",
    }
    s = re.sub(r"\d", lambda m: digits[m.group()], s or "")
    return re.sub(r"[\s.,!?…\"'“”‘’()\[\]{}\-_/]+", "", s).lower()


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = curr
    return prev[-1]


def load_script_tsv_text(tsv_path: Path) -> str:
    with tsv_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    return " ".join((r.get("spoken_th") or "").strip() for r in rows if (r.get("spoken_th") or "").strip())


def score_s2_speech(entry: dict[str, Any], ref_raw: str) -> dict[str, Any]:
    if not entry.get("ok"):
        return entry
    pred_raw = " ".join((s.get("text") or "").strip() for s in (entry.get("segs") or []))
    ref_n = _thai_norm(ref_raw)
    pred_n = _thai_norm(pred_raw)
    cer_n = (100.0 * _levenshtein(pred_n, ref_n) / max(1, len(ref_n)))
    ref_ws = re.sub(r"\s+", "", ref_raw)
    pred_ws = re.sub(r"\s+", "", pred_raw)
    cer_raw = (100.0 * _levenshtein(pred_ws, ref_ws) / max(1, len(ref_ws)))
    seq_pct = 100.0 * difflib.SequenceMatcher(None, ref_n, pred_n).ratio() if (ref_n and pred_n) else 0.0
    out = dict(entry)
    out.update({
        "cer_norm_pct": round(cer_n, 2),
        "cer_raw_pct": round(cer_raw, 2),
        "seq_score_pct": round(seq_pct, 2),
        "ref_norm_chars": len(ref_n),
        "pred_norm_chars": len(pred_n),
    })
    return out


def pick_best_s2(s2_results: list[dict[str, Any]]) -> dict[str, Any] | None:
    good = [r for r in s2_results if r.get("ok")]
    if not good:
        return None
    return min(good, key=lambda r: (float(r["cer_norm_pct"]), -float(r["coverage_pct"]), float(r["runtime_min"])))


def _run_ssh(cmd: str, *, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30", WINBOX_HOST, cmd],
        text=True, check=False, timeout=timeout,
    )


def _run_scp(src: str, dst: str, *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["scp", "-q", src, dst], text=True, check=False, timeout=timeout)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--s2", type=Path, required=True)
    ap.add_argument("--s3", type=Path, required=True)
    ap.add_argument("--script-tsv", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--initial-prompt", type=str, default=None, help="Optional Whisper initial_prompt glossary")
    ap.add_argument("--glossary-only", action="store_true", help="Run only large-v3 int8 vad=False with initial_prompt on S2 + S3")
    args = ap.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    ref_raw = load_script_tsv_text(args.script_tsv)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        worker_py = tmp / "worker.py"
        worker_py.write_text(REMOTE_WORKER, encoding="utf-8")
        prompt_file = tmp / "initial_prompt.txt"

        # 1) Create isolated speech_bench subfolder inside existing g1-cpu-proof (leave venv/caches untouched).
        r = _run_ssh(f'if not exist "{WINBOX_BENCH}" mkdir "{WINBOX_BENCH}"', timeout=60)
        if r.returncode != 0:
            sys.exit(f"STOP: failed to mkdir {WINBOX_BENCH}")

        # 2) Copy worker + S2/S3 clips (and optional initial_prompt.txt) into speech_bench
        win_dir_scp = f"{WINBOX_HOST}:C:/Users/passg/g1-cpu-proof/speech_bench/"
        uploads = [(worker_py, "worker.py"), (args.s2, "S2.mp4"), (args.s3, "S3.mp4")]
        if args.initial_prompt:
            prompt_file.write_text(args.initial_prompt.strip(), encoding="utf-8")
            uploads.append((prompt_file, "initial_prompt.txt"))
        else:
            _run_ssh(f'del /Q "{WINBOX_BENCH}\\initial_prompt.txt" 2>nul', timeout=60)
        for src, dst_name in uploads:
            rc = _run_scp(str(src), win_dir_scp + dst_name)
            if rc.returncode != 0:
                sys.exit(f"STOP: scp failed for {dst_name}")

        if args.glossary_only:
            rg = _run_ssh(
                f'set PYTHONUTF8=1&& "{WINBOX_PY}" "{WINBOX_BENCH}\\worker.py" glossary large-v3 int8 false',
                timeout=2400,
            )
            _run_ssh(f'del /Q "{WINBOX_BENCH}\\S2.mp4" "{WINBOX_BENCH}\\S3.mp4" "{WINBOX_BENCH}\\initial_prompt.txt" 2>nul', timeout=60)
            if rg.returncode != 0:
                sys.exit(f"STOP: winbox glossary run failed rc={rg.returncode}")
            local_g = tmp / "out_glossary.json"
            if _run_scp(win_dir_scp + "out_glossary.json", str(local_g)).returncode != 0:
                sys.exit("STOP: scp out_glossary.json failed")
            raw_g = json.loads(local_g.read_text(encoding="utf-8"))
            s2_scored_g = score_s2_speech(raw_g["s2"], ref_raw)
            s3_res_g = raw_g["s3"]
            report = {
                "winbox_venv": WINBOX_PY,
                "initial_prompt": args.initial_prompt,
                "s2_glossary": s2_scored_g,
                "s3_glossary": s3_res_g,
            }
            out_file = args.out / "glossary_results.json"
            out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"S2 glossary: cov={s2_scored_g.get('coverage_pct')}% CER_norm={s2_scored_g.get('cer_norm_pct')}% CER_raw={s2_scored_g.get('cer_raw_pct')}% seq={s2_scored_g.get('seq_score_pct')}% time={s2_scored_g.get('runtime_min')}m", flush=True)
            print(f"S3 glossary: cov={s3_res_g.get('coverage_pct')}% time={s3_res_g.get('runtime_min')}m segs={s3_res_g.get('seg_count')}", flush=True)
            print(f"Saved: {out_file}", flush=True)
            return 0

        # 3) Run S2 3-setting benchmark on winbox CPU
        r2 = _run_ssh(f'set PYTHONUTF8=1&& "{WINBOX_PY}" "{WINBOX_BENCH}\\worker.py" s2', timeout=1500)
        if r2.returncode != 0:
            sys.exit(f"STOP: winbox S2 bench failed rc={r2.returncode}")

        local_s2 = tmp / "out_s2.json"
        if _run_scp(win_dir_scp + "out_s2.json", str(local_s2)).returncode != 0:
            sys.exit("STOP: scp out_s2.json failed")
        s2_raw = json.loads(local_s2.read_text(encoding="utf-8"))["s2"]
        s2_scored = [score_s2_speech(item, ref_raw) for item in s2_raw]
        winner = pick_best_s2(s2_scored)

        # 4) Run S3 with EXACT SAME winning setting (no tuning on S3)
        s3_res: dict[str, Any] = {"ok": False, "error": "no_s2_winner"}
        if winner:
            vad_s = "true" if winner["vad_filter"] else "false"
            r3 = _run_ssh(
                f'set PYTHONUTF8=1&& "{WINBOX_PY}" "{WINBOX_BENCH}\\worker.py" s3 {winner["model"]} {winner["compute_type"]} {vad_s}',
                timeout=1200,
            )
            if r3.returncode == 0:
                local_s3 = tmp / "out_s3.json"
                if _run_scp(win_dir_scp + "out_s3.json", str(local_s3)).returncode == 0:
                    s3_res = json.loads(local_s3.read_text(encoding="utf-8"))["s3"]
            else:
                s3_res = {"ok": False, "error": f"winbox S3 rc={r3.returncode}"}

        # 5) Clean up only our temporary copied MP4s (NEVER touch venv, cache, or g1-cpu-proof).
        _run_ssh(f'del /Q "{WINBOX_BENCH}\\S2.mp4" "{WINBOX_BENCH}\\S3.mp4" 2>nul', timeout=60)

    report = {
        "winbox_venv": WINBOX_PY,
        "s2_results": s2_scored,
        "winner": None if not winner else {
            "label": winner["label"],
            "model": winner["model"],
            "compute_type": winner["compute_type"],
            "vad_filter": winner["vad_filter"],
            "cer_norm_pct": winner["cer_norm_pct"],
            "coverage_pct": winner["coverage_pct"],
            "runtime_min": winner["runtime_min"],
        },
        "s3_result": s3_res,
    }
    out_file = args.out / "results.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\n=== G1 WINBOX WHISPER SUMMARY ===", flush=True)
    for row in s2_scored:
        if row.get("ok"):
            print(f"S2 {row['label']:22s}: cov={row['coverage_pct']:5.1f}% ({row['speech_s']:.2f}/{row['duration_s']:.2f}s) "
                  f"CER_norm={row['cer_norm_pct']:5.1f}% CER_raw={row['cer_raw_pct']:5.1f}% "
                  f"seq={row['seq_score_pct']:5.1f}% time={row['runtime_min']:.2f}m segs={row['seg_count']}", flush=True)
        else:
            print(f"S2 {row['label']:22s}: FAILED ({row.get('error')})", flush=True)
    if winner:
        print(f"WINNER: {winner['label']} (model={winner['model']}, vad={winner['vad_filter']})", flush=True)
    if s3_res.get("ok"):
        print(f"S3 {s3_res['label']:22s}: cov={s3_res['coverage_pct']:5.1f}% ({s3_res['speech_s']:.2f}/{s3_res['duration_s']:.2f}s) "
              f"time={s3_res['runtime_min']:.2f}m segs={s3_res['seg_count']}", flush=True)
    else:
        print(f"S3 FAILED: {s3_res.get('error')}", flush=True)
    print(f"Saved: {out_file}", flush=True)
    return 0 if winner else 1


if __name__ == "__main__":
    raise SystemExit(main())
