#!/usr/bin/env python3
"""G1 free ($0) Winbox CPU EasyOCR box extractor for un-tuned subtitle-band verification.

Runs on Contabo (via one CEO-approved Run card) and dispatches a lightweight
EasyOCR (th+en, 1 fps, width=540px preserving aspect ratio for normalized 0..1 boxes)
worker to winbox using the existing venv at C:\\Users\\passg\\g1-cpu-proof.
  - NEVER touches MT5, terminal64, or ea-live.
  - NEVER deletes C:\\Users\\passg\\g1-cpu-proof.
  - Writes only inside C:\\Users\\passg\\g1-cpu-proof\\ocr_bench\\ and removes its
    own copied video file before exiting.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

WINBOX_HOST = "winbox"
WINBOX_PY = r"C:\Users\passg\g1-cpu-proof\venv\Scripts\python.exe"
WINBOX_BENCH = r"C:\Users\passg\g1-cpu-proof\ocr_bench"

REMOTE_WORKER = r'''
import ctypes, json, os, shutil, subprocess, sys, time
from pathlib import Path
import cv2
import easyocr

ROOT = Path(r"C:\Users\passg\g1-cpu-proof")
BENCH = Path(__file__).resolve().parent
LOW = 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS

os.environ.update({
    "PYTHONUTF8": "1",
    "OMP_NUM_THREADS": "4",
    "MKL_NUM_THREADS": "4",
    "EASYOCR_MODULE_PATH": str(ROOT / "cache" / "ocr"),
    "TORCH_HOME": str(ROOT / "cache" / "torch"),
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


def gate():
    m = MEM()
    m.len = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    d = shutil.disk_usage(ROOT)
    ram_gb = m.avail / 2**30
    disk_pct = 100.0 * d.used / d.total
    print(f"[gate ocr] ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%", flush=True)
    if ram_gb < 3.0 or disk_pct > 88.0:
        sys.exit(f"STOP: host too full ram={ram_gb:.2f} GB disk={disk_pct:.1f}%")


def main():
    gate()
    clip = BENCH / "clip.mp4"
    sample_fps = float(sys.argv[1]) if len(sys.argv) > 1 else 1.0
    out_json = BENCH / "clip.ocr.json"
    t0 = time.monotonic()

    cap = cv2.VideoCapture(str(clip))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    step = max(1, int(round(fps / sample_fps)))
    ocr = easyocr.Reader(["th", "en"], gpu=False)
    boxes = []
    idx = 0
    n_sampled = 0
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
            res = ocr.readtext(fr, detail=1)
            for box, txt, conf in res:
                s = txt.strip()
                if s:
                    xs = [float(q[0]) / w for q in box]
                    ys = [float(q[1]) / h for q in box]
                    boxes.append({
                        "t": t,
                        "box": [round(v, 3) for v in (min(xs), min(ys), max(xs), max(ys))],
                        "text": s[:200],
                        "conf": round(float(conf), 3),
                    })
            n_sampled += 1
            if n_sampled % 30 == 0:
                print(f"[ocr] frames={n_sampled} t={t:.1f}s boxes={len(boxes)} elapsed={(time.monotonic()-t0)/60:.2f}m", flush=True)
        idx += 1
    cap.release()
    out_json.write_text(json.dumps(boxes, ensure_ascii=False), encoding="utf-8")
    print(f"[done] frames={n_sampled} boxes={len(boxes)} min={(time.monotonic()-t0)/60:.2f}", flush=True)


if __name__ == "__main__":
    main()
'''


def _run_ssh(cmd: str, *, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30", WINBOX_HOST, cmd],
        text=True, check=False, timeout=timeout,
    )


def _run_scp(src: str, dst: str, *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["scp", "-q", src, dst], text=True, check=False, timeout=timeout)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--clip", type=Path, required=True)
    ap.add_argument("--fps", type=float, default=1.0)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        worker_py = Path(td) / "ocr_worker.py"
        worker_py.write_text(REMOTE_WORKER, encoding="utf-8")
        if _run_ssh(f'if not exist "{WINBOX_BENCH}" mkdir "{WINBOX_BENCH}"', timeout=60).returncode != 0:
            sys.exit(f"STOP: mkdir {WINBOX_BENCH} failed")
        win_dir_scp = f"{WINBOX_HOST}:C:/Users/passg/g1-cpu-proof/ocr_bench/"
        for src, name in [(worker_py, "ocr_worker.py"), (args.clip, "clip.mp4")]:
            if _run_scp(str(src), win_dir_scp + name).returncode != 0:
                sys.exit(f"STOP: scp {name} failed")
        r = _run_ssh(f'set PYTHONUTF8=1&& "{WINBOX_PY}" "{WINBOX_BENCH}\\ocr_worker.py" {args.fps}', timeout=1800)
        if r.returncode != 0:
            _run_ssh(f'del /Q "{WINBOX_BENCH}\\clip.mp4" 2>nul', timeout=60)
            sys.exit(f"STOP: winbox ocr failed rc={r.returncode}")
        if _run_scp(win_dir_scp + "clip.ocr.json", str(args.out)).returncode != 0:
            sys.exit("STOP: scp clip.ocr.json failed")
        _run_ssh(f'del /Q "{WINBOX_BENCH}\\clip.mp4" 2>nul', timeout=60)
    print(f"Saved: {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
