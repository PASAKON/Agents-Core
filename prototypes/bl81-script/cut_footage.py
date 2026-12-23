#!/usr/bin/env python3
"""Cut the MT5 recordings into the 1080x1920@30 clips render_v2.py plays."""
import subprocess
import sys
from pathlib import Path

# key -> (recording, from s, to s, rows cut above the frame after scaling to 1080 wide; None = centred)
# Real MT5 screen recordings: Drive ALL Assets/MT4/MT5 APP. Windows avoid ticket pop-ups and the home screen.
CUTS = {
    "wipe": ("r06", 0.0, 7.0, None),
    "against": ("r02", 14.0, 21.0, None),
    "ladder": ("r01", 2.0, 12.5, None),
    "history": ("r11", 0.0, 2.5, None),
    "big": ("r05", 0.0, 2.9, None),
    "formula": ("r04", 0.0, 8.5, None),  # order ticket pop-up from 9 s
    "size": ("r09", 6.0, 10.0, None),
    "compare": ("r08", 0.0, 1.9, None),
    "news": ("r03", 4.4, 9.6, 0),  # top-aligned: a broker ad sits below row 1914
    "recap": ("r07", 0.0, 5.8, None),
    "quiz": ("r02", 40.0, 48.0, None),
}

src, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
for key, (name, t0, t1, top) in CUTS.items():
    final, part = out / f"{key}.mp4", out / f"{key}.part.mp4"
    if final.exists():
        continue
    y = "(ih-1920)/2" if top is None else str(top)
    vf = f"fps=30,scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:1920:(iw-1080)/2:{y}"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", str(t0), "-t", str(t1 - t0),
                    "-i", str(src / f"{name}.mp4"), "-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                    "-pix_fmt", "yuv420p", str(part)], check=True)
    part.rename(final)
    print(key, flush=True)
