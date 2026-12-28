"""Find cuts (TransNetV2) and read on-screen text (EasyOCR) on this machine's CPU, $0.

Runs inside the G2 venv, not the Core venv:
  <venv>/bin/python tools/g2_local_worker.py --mode cuts|ocr --clip X.mp4 --out Y.json
The JSON matches the winbox worker in tools/video_breakdown_g2.py.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

WORK = Path(os.environ.get("G2_WORK", "/opt/MoonieXHQ/Work/video-breakdown-g2"))
os.environ.setdefault("TORCH_HOME", str(WORK / "cache" / "torch"))
os.environ.setdefault("EASYOCR_MODULE_PATH", str(WORK / "cache" / "ocr"))
MAX_DISK_PCT = 90.0
# Mean absolute difference (0-255) under which two sampled frames count as the same picture.
SAME_FRAME_DIFF = 1.0


def gate(min_ram_gb: float) -> None:
    d = shutil.disk_usage(WORK)
    disk_pct = 100.0 * d.used / d.total
    kb = next(int(x.split()[1]) for x in Path("/proc/meminfo").read_text().splitlines() if x.startswith("MemAvailable"))
    ram_gb = kb / 2**20
    print(f"[gate] ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%", flush=True)
    if ram_gb < min_ram_gb or disk_pct >= MAX_DISK_PCT:
        sys.exit(f"STOP: host too full ram={ram_gb:.2f} GB disk={disk_pct:.1f}%")


def write(out: Path, data: dict) -> None:
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out)


def open_clip(clip: Path):
    import cv2

    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        sys.exit(f"cannot open {clip}")
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
    if fps <= 0:
        sys.exit(f"no frame rate in {clip}")
    return cap, fps, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)


def run_cuts(clip: Path, out: Path, threads: int) -> None:
    import numpy as np
    import torch
    from transnetv2_pytorch import TransNetV2

    cap, fps, n = open_clip(clip)
    cap.release()
    torch.set_num_threads(threads)
    t0 = time.monotonic()
    tn = TransNetV2().cpu().eval()
    # predict_video() starts ffmpeg with an open stdin, which hangs in a background job.
    # Force single-thread decode: FFmpeg 6.1 HEVC (bytevc1) frame-threading deadlocks when -threads > 1.
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-filter_threads", "1", "-i", str(clip),
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "48x27", "pipe:"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=600,
    ).stdout
    frames = torch.from_numpy(np.frombuffer(raw, np.uint8).reshape([-1, 27, 48, 3]).copy())
    print(f"[cuts] {len(frames)} frames in {time.monotonic() - t0:.0f}s", flush=True)
    with torch.inference_mode():
        single, _ = tn.predict_frames(frames, quiet=True)
    single = single.cpu().detach().numpy() if hasattr(single, "cpu") else single
    scenes = tn.predictions_to_scenes(single)
    write(out, {
        "ok": True, "engine": "transnetv2_cpu", "host": "local", "fps": round(fps, 3),
        "duration_s": round(n / fps, 3), "cuts": [round(float(s[0]) / fps, 3) for s in scenes[1:]],
        "runtime_min": round((time.monotonic() - t0) / 60.0, 3),
    })


def run_ocr(clip: Path, out: Path, threads: int, sample_fps: float) -> None:
    import cv2
    import easyocr
    import numpy as np
    import torch

    cap, fps, _ = open_clip(clip)
    torch.set_num_threads(threads)
    t0 = time.monotonic()
    step = max(1, int(round(fps / sample_fps)))
    reader = easyocr.Reader(["th", "en"], gpu=False, verbose=False)
    boxes: list[dict] = []
    prev, prev_boxes, idx, read, reused = None, [], 0, 0, 0
    while cap.grab():
        if idx % step == 0:
            ok, fr = cap.retrieve()
            if not ok:
                break
            t = round(idx / fps, 3)
            h, w = fr.shape[:2]
            if w > 540:
                fr = cv2.resize(fr, (540, max(2, int(round(h * 540.0 / w)))))
                h, w = fr.shape[:2]
            if prev is not None and float(np.mean(cv2.absdiff(fr, prev))) < SAME_FRAME_DIFF:
                reused += 1
            else:
                prev, prev_boxes = fr, []
                for box, txt, conf in reader.readtext(fr, detail=1):
                    if not txt.strip():
                        continue
                    xs, ys = [float(q[0]) / w for q in box], [float(q[1]) / h for q in box]
                    prev_boxes.append({
                        "box": [round(v, 3) for v in (min(xs), min(ys), max(xs), max(ys))],
                        "text": txt.strip()[:200], "conf": round(float(conf), 3),
                    })
                read += 1
            boxes += [{"t": t, **b} for b in prev_boxes]
        idx += 1
    cap.release()
    if not read:
        sys.exit("no frame could be read")
    write(out, {
        "ok": True, "engine": "easyocr_cpu", "host": "local", "sample_fps": sample_fps, "frames_read": read,
        "frames_reused": reused, "boxes": boxes, "runtime_min": round((time.monotonic() - t0) / 60.0, 3),
    })


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("cuts", "ocr"), required=True)
    ap.add_argument("--clip", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--sample-fps", type=float, default=1.0)
    ap.add_argument("--threads", type=int, default=3)
    a = ap.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    gate(1.8)
    if a.mode == "cuts":
        run_cuts(a.clip.resolve(), a.out, a.threads)
    else:
        run_ocr(a.clip.resolve(), a.out, a.threads, a.sample_fps)
    print(f"DONE {a.out}", flush=True)


if __name__ == "__main__":
    main()
