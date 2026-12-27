#!/usr/bin/env python3
"""G1 free ($0) Winbox CPU TransNetV2 runner for S2 then S1 (dissolves), zero setting changes.

Uses the exact same TransNetV2 default call as tools/g1_t4_runner.py (which scored 90.0 on S2),
running on winbox CPU inside the existing venv at C:\\Users\\passg\\g1-cpu-proof.
  - NEVER touches terminal64.exe, ea-live, or mt5-bt.
  - Runs at BELOW_NORMAL priority, OMP_NUM_THREADS=4, one clip at a time.
  - Writes only inside C:\\Users\\passg\\g1-cpu-proof\\transnet_bench\\ and deletes its
    own copied MP4s before exiting.
  - NEVER deletes C:\\Users\\passg\\g1-cpu-proof.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

WINBOX_HOST = "winbox"
WINBOX_PY = r"C:\Users\passg\g1-cpu-proof\venv\Scripts\python.exe"
WINBOX_BENCH = r"C:\Users\passg\g1-cpu-proof\transnet_bench"

REMOTE_WORKER = r'''
import ctypes, gc, json, os, shutil, sys, time
from pathlib import Path

ROOT = Path(r"C:\Users\passg\g1-cpu-proof")
BENCH = Path(__file__).resolve().parent
LOW = 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS

os.environ.update({
    "PYTHONUTF8": "1",
    "OMP_NUM_THREADS": "4",
    "MKL_NUM_THREADS": "4",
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


def run_clip(tn, clip_id: str, path: Path):
    import cv2
    gate(clip_id)
    cap = cv2.VideoCapture(str(path))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur_s = (n_frames / fps) if fps > 0 else 0.0
    cap.release()
    t0 = time.monotonic()
    print(f"[start {clip_id}] fps={fps:.3f} frames={n_frames} dur={dur_s:.2f}s", flush=True)
    _, single, _ = tn.predict_video(str(path))
    if hasattr(single, "cpu"):
        single_np = single.cpu().detach().numpy()
    else:
        single_np = single
    scenes = tn.predictions_to_scenes(single_np)
    cuts = [round(float(s[0]) / fps, 3) for s in scenes[1:]]
    elapsed_min = (time.monotonic() - t0) / 60.0
    print(f"[done {clip_id}] cuts={len(cuts)} min={elapsed_min:.2f}", flush=True)
    gc.collect()
    return {
        "clip_id": clip_id,
        "fps": round(fps, 3),
        "duration_s": round(dur_s, 3),
        "cut_count": len(cuts),
        "cuts": cuts,
        "runtime_min": round(elapsed_min, 3),
    }


def main():
    import torch
    from transnetv2_pytorch import TransNetV2
    torch.set_num_threads(4)
    t_load = time.monotonic()
    tn = TransNetV2().cpu().eval()
    load_min = (time.monotonic() - t_load) / 60.0
    print(f"[model] TransNetV2 CPU loaded in {load_min:.2f}m", flush=True)

    results = []
    # Fixed order: S2 first, then S1 (dissolves), zero setting changes.
    for cid in ("S2", "S1"):
        p = BENCH / f"{cid}.mp4"
        if p.is_file():
            results.append(run_clip(tn, cid, p))
    out = BENCH / "transnet_results.json"
    out.write_text(json.dumps({"load_min": round(load_min, 3), "results": results}, indent=2) + "\n", encoding="utf-8")
    print(f"[saved] {out}", flush=True)


if __name__ == "__main__":
    main()
'''


def _run_ssh(cmd: str, *, timeout: int = 2400) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30", WINBOX_HOST, cmd],
        text=True, check=False, timeout=timeout,
    )


def _run_scp(src: str, dst: str, *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["scp", "-q", src, dst], text=True, check=False, timeout=timeout)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--s2", type=Path, required=True)
    ap.add_argument("--s1", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        worker_py = Path(td) / "transnet_worker.py"
        worker_py.write_text(REMOTE_WORKER, encoding="utf-8")
        if _run_ssh(f'if not exist "{WINBOX_BENCH}" mkdir "{WINBOX_BENCH}"', timeout=60).returncode != 0:
            sys.exit(f"STOP: mkdir {WINBOX_BENCH} failed")
        win_dir_scp = f"{WINBOX_HOST}:C:/Users/passg/g1-cpu-proof/transnet_bench/"
        for src, name in [(worker_py, "transnet_worker.py"), (args.s2, "S2.mp4"), (args.s1, "S1.mp4")]:
            if _run_scp(str(src), win_dir_scp + name).returncode != 0:
                sys.exit(f"STOP: scp {name} failed")
        try:
            r = _run_ssh(f'set PYTHONUTF8=1&& "{WINBOX_PY}" "{WINBOX_BENCH}\\transnet_worker.py"', timeout=2400)
            if r.returncode != 0:
                sys.exit(f"STOP: winbox transnet failed rc={r.returncode}")
            out_file = args.out / "transnet_results.json"
            if _run_scp(win_dir_scp + "transnet_results.json", str(out_file)).returncode != 0:
                sys.exit("STOP: scp transnet_results.json failed")
        finally:
            _run_ssh(f'del /Q "{WINBOX_BENCH}\\S2.mp4" "{WINBOX_BENCH}\\S1.mp4" 2>nul', timeout=60)
    print(f"Saved: {args.out / 'transnet_results.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
