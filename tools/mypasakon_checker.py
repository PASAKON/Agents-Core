#!/usr/bin/env python3
"""Post-render automated checker for MYPASAKON MP4 cuts (partner to tools/bl_checker.py).

Produces checker_report.json with video_sha256 (consumed by tools/ask_run.py Gate 2 receipt lock)
plus eye-audit sheets: tiktok_ui_4x2.jpg, privacy_1fps.jpg (screen_record beats), and
flow_sidebyside.jpg (whenever spec.flow_edits is non-empty).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.video_check_common import (
    CANVAS_H,
    CANVAS_W,
    EMPTY_FRAME_FPS,
    EMPTY_FRAME_H,
    EMPTY_FRAME_W,
    END_MOTION_PIXEL_DELTA,
    FREEZE_DETECT_MIN_DURATION_S,
    check_redzone_box,
    detect_empty_and_dip_frames,
    detect_end_freeze,
    detect_fullclip_freezes,
    ffprobe_media,
    format_freeze_error,
    measure_loudness,
    sha256_file,
)

ROOT = Path(__file__).resolve().parents[1]


def _read_gray_frames(video_path: Path, vf: str, w: int, h: int, ss: float | None = None):
    import numpy as np
    cmd = ["ffmpeg", "-v", "error"]
    if ss is not None:
        cmd += ["-ss", f"{max(0.0, ss):.3f}"]
    cmd += ["-i", str(video_path), "-vf", vf, "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, timeout=120).stdout
    if not raw:
        return None
    frame_bytes = w * h
    n = len(raw) // frame_bytes
    if n <= 0:
        return None
    return np.frombuffer(raw[: n * frame_bytes], dtype=np.uint8).reshape(n, h, w).astype(np.float32)


def _extract_frame_pil(video_path: Path, t_s: float, size: tuple[int, int]):
    from PIL import Image
    import io
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t_s):.3f}", "-i", str(video_path),
         "-frames:v", "1", "-vf", f"scale={size[0]}:{size[1]}", "-f", "image2pipe", "-vcodec", "png", "-"],
        capture_output=True, timeout=30,
    ).stdout
    if not raw:
        return Image.new("RGB", size, (25, 20, 16))
    return Image.open(io.BytesIO(raw)).convert("RGB")


def build_tiktok_ui_sheet(video_path: Path, duration_s: float, out_path: Path, brand: dict[str, Any]) -> None:
    from PIL import Image, ImageDraw
    cols, rows = 4, 2
    tw, th = 270, 480
    sheet = Image.new("RGB", (cols * tw, rows * th), (25, 20, 16))
    draw = ImageDraw.Draw(sheet)
    by0, by1 = brand["redzone"]["bottom_block_y"]
    scale_y = th / CANVAS_H
    for i in range(8):
        ts = round(max(0.0, min(duration_s - 0.1, duration_s * (0.04 + 0.125 * i))), 2)
        tile = _extract_frame_pil(video_path, ts, (tw, th))
        ox, oy = (i % cols) * tw, (i // cols) * th
        sheet.paste(tile, (ox, oy))
        # Subtle TikTok RedZone overlay guides (bottom caption band + right rail)
        draw.rectangle([ox, oy + int(by0 * scale_y), ox + tw, oy + int(by1 * scale_y)], outline=(232, 84, 72), width=1)
        draw.rectangle([ox + int(845 * tw / CANVAS_W), oy + int(940 * scale_y), ox + tw - 1, oy + int(1710 * scale_y)],
                       outline=(228, 198, 139), width=1)
        draw.rectangle([ox + 4, oy + 4, ox + 86, oy + 24], fill=(0, 0, 0))
        draw.text((ox + 8, oy + 8), f"t={ts:.1f}s", fill=(228, 198, 139))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, quality=90)


def build_flow_sidebyside_sheet(spec: dict[str, Any], base_dir: Path, out_path: Path) -> bool:
    edits = spec.get("flow_edits") or []
    if not edits:
        return False
    from PIL import Image, ImageDraw
    tw, th = 270, 480
    sheet = Image.new("RGB", (6 * tw, len(edits) * th), (18, 14, 10))
    draw = ImageDraw.Draw(sheet)
    for r, fe in enumerate(edits):
        orig = base_dir / fe["orig"]
        edited = base_dir / fe["edited"]
        if not orig.is_file() or not edited.is_file():
            continue
        dur = min(ffprobe_media(orig)["duration_s"], ffprobe_media(edited)["duration_s"])
        times = [min(0.5, dur * 0.1), dur * 0.5, max(0.0, dur - 0.5)]
        for ci, ts in enumerate(times):
            left_im = _extract_frame_pil(orig, ts, (tw, th))
            right_im = _extract_frame_pil(edited, ts, (tw, th))
            ox, oy = ci * 2 * tw, r * th
            sheet.paste(left_im, (ox, oy))
            sheet.paste(right_im, (ox + tw, oy))
            draw.rectangle([ox, oy, ox + 76, oy + 20], fill=(0, 0, 0))
            draw.text((ox + 4, oy + 4), f"ORIG {ts:.1f}s", fill=(110, 200, 120))
            draw.rectangle([ox + tw, oy, ox + tw + 76, oy + 20], fill=(0, 0, 0))
            draw.text((ox + tw + 4, oy + 4), f"EDIT {ts:.1f}s", fill=(232, 84, 72))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, quality=90)
    return True


def build_privacy_1fps_sheet(spec: dict[str, Any], base_dir: Path, out_path: Path, max_tiles: int = 24) -> bool:
    recs = [b for b in (spec.get("beats") or []) if b.get("source_type") == "screen_record"]
    if not recs:
        return False
    from PIL import Image, ImageDraw
    tiles = []
    for b in recs:
        src = base_dir / b["source"]
        if not src.is_file():
            continue
        t0, t1 = float(b["source_range_s"][0]), float(b["source_range_s"][1])
        t = t0
        while t < t1 and len(tiles) < max_tiles:
            tiles.append((b["id"], src, t))
            t += 1.0
    if not tiles:
        return False
    cols = 6
    rows = (len(tiles) + cols - 1) // cols
    tw, th = 180, 320
    sheet = Image.new("RGB", (cols * tw, rows * th), (18, 14, 10))
    draw = ImageDraw.Draw(sheet)
    for idx, (bid, src, ts) in enumerate(tiles):
        im = _extract_frame_pil(src, ts, (tw, th))
        ox, oy = (idx % cols) * tw, (idx // cols) * th
        sheet.paste(im, (ox, oy))
        draw.rectangle([ox, oy, ox + 120, oy + 18], fill=(0, 0, 0))
        draw.text((ox + 4, oy + 3), f"{bid[:8]} {ts:.0f}s", fill=(255, 219, 86))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, quality=88)
    return True


def check_rendered_video(
    video_path: Path,
    audio_path: Path | None = None,
    manifest_path: Path | None = None,
    spec_path: Path | None = None,
    out_dir: Path | None = None,
    root: Path | None = None,
    make_sheets: bool = True,
) -> dict[str, Any]:
    import numpy as np
    repo_root = (root or ROOT).resolve()
    brand = json.loads((repo_root / "config" / "channels" / "mypasakon" / "BRAND_LOCK.json").read_text(encoding="utf-8"))
    errors: list[str] = []

    info = ffprobe_media(video_path)
    if not info["has_video"]:
        errors.append("missing video stream")
    if not info["has_audio"]:
        errors.append("missing audio stream")
    if (info["width"], info["height"]) != (CANVAS_W, CANVAS_H):
        errors.append(f"resolution {info['width']}x{info['height']} != {CANVAS_W}x{CANVAS_H}")
    if abs(info["fps"] - 30.0) > 0.15:
        errors.append(f"fps {info['fps']} != 30.0")

    audio_dur = None
    if audio_path and audio_path.is_file():
        audio_dur = ffprobe_media(audio_path)["duration_s"]
        if abs(info["duration_s"] - audio_dur) > 0.15:
            errors.append(f"duration drift video={info['duration_s']:.3f}s vs audio={audio_dur:.3f}s")

    lufs, tp = measure_loudness(video_path)
    lo_lufs, hi_lufs = brand["audio"]["lufs_range"]
    if not (lo_lufs <= lufs <= hi_lufs):
        errors.append(f"loudness {lufs:.2f} LUFS outside [{lo_lufs}, {hi_lufs}]")
    if tp > brand["audio"]["max_true_peak_dbtp"] + 0.5:
        errors.append(f"true peak {tp:.2f} dBTP > {brand['audio']['max_true_peak_dbtp'] + 0.5:.1f}")

    # Empty & dip frames
    frames = _read_gray_frames(
        video_path,
        f"fps={EMPTY_FRAME_FPS},scale={EMPTY_FRAME_W}:{EMPTY_FRAME_H},format=gray",
        EMPTY_FRAME_W, EMPTY_FRAME_H,
    )
    empty_frames: list[float] = []
    if frames is not None:
        means = [float(f.mean()) for f in frames]
        stds = [float(f.std()) for f in frames]
        empty_frames = detect_empty_and_dip_frames(means, stds, fps=EMPTY_FRAME_FPS)
        if empty_frames:
            errors.append(f"empty_or_dip_frames: {empty_frames[:10]}")

    # END_MOTION_CHECK (last 2.0s)
    tail_ss = max(0.0, info["duration_s"] - 2.0)
    tail = _read_gray_frames(
        video_path,
        f"fps=30,scale={EMPTY_FRAME_W}:{EMPTY_FRAME_H},format=gray",
        EMPTY_FRAME_W, EMPTY_FRAME_H,
        ss=tail_ss,
    )
    end_freeze_run = 0
    if tail is not None and len(tail) > 1:
        deltas = [np.abs(tail[i] - tail[i - 1]) for i in range(1, len(tail))]
        diffs = [float(d.mean()) for d in deltas]
        changed_pcts = [float((d >= END_MOTION_PIXEL_DELTA).mean()) for d in deltas]
        end_freeze_run = detect_end_freeze(diffs, changed_pcts=changed_pcts)
        if end_freeze_run:
            errors.append(f"end_motion_freeze: {end_freeze_run} consecutive frames < 0.3 diff in last 2s")

    # Full-clip freezedetect gate (CEO Q-20261226-0113-1107): fail closed on any >=1.5s freeze anywhere
    fullclip_freezes: list[dict[str, float]] = []
    try:
        fullclip_freezes = detect_fullclip_freezes(
            video_path,
            duration_s=info["duration_s"],
            min_duration_s=FREEZE_DETECT_MIN_DURATION_S,
        )
        if fullclip_freezes:
            errors.append(format_freeze_error(fullclip_freezes))
    except Exception as exc:
        errors.append(f"fullclip_freeze_error: {exc}")

    # Manifest checks (RedZone + Font Fallbacks)
    redzone_violations: list[str] = []
    font_fallbacks: list[str] = []
    forbid = [f.lower() for f in brand["fonts"].get("forbid_fallback", [])]
    if manifest_path and manifest_path.is_file():
        man = json.loads(manifest_path.read_text(encoding="utf-8"))
        for fpath in man.get("fonts_used") or []:
            if any(bad in str(fpath).lower() for bad in forbid):
                font_fallbacks.append(str(fpath))
        for box in man.get("drawn_boxes") or []:
            redzone_violations.extend(check_redzone_box(box, brand["redzone"]))
        if font_fallbacks:
            errors.append(f"forbidden_font_fallback: {font_fallbacks}")
        if redzone_violations:
            errors.append(f"redzone_violations: {redzone_violations[:10]}")

    sheets: dict[str, str] = {}
    if make_sheets:
        sdir = out_dir or video_path.parent
        ui_sheet = sdir / "tiktok_ui_4x2.jpg"
        build_tiktok_ui_sheet(video_path, info["duration_s"], ui_sheet, brand)
        sheets["tiktok_ui_4x2"] = str(ui_sheet)
        if spec_path and spec_path.is_file():
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
            fs = sdir / "flow_sidebyside.jpg"
            if build_flow_sidebyside_sheet(spec, spec_path.resolve().parent, fs):
                sheets["flow_sidebyside"] = str(fs)
            ps = sdir / "privacy_1fps.jpg"
            if build_privacy_1fps_sheet(spec, spec_path.resolve().parent, ps):
                sheets["privacy_1fps"] = str(ps)

    return {
        "ok": not errors,
        "channel": "mypasakon",
        "video_path": str(video_path),
        "video_sha256": sha256_file(video_path),
        "width": info["width"],
        "height": info["height"],
        "fps": info["fps"],
        "video_dur_s": round(info["duration_s"], 3),
        "audio_dur_s": round(audio_dur, 3) if audio_dur is not None else None,
        "lufs": round(lufs, 2),
        "true_peak_dbtp": round(tp, 2),
        "empty_frames": empty_frames,
        "end_motion_frozen_frames": end_freeze_run,
        "fullclip_freezes": fullclip_freezes,
        "redzone_violations": redzone_violations,
        "font_fallbacks": font_fallbacks,
        "sheets": sheets,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--video", required=True)
    ap.add_argument("--audio", default=None)
    ap.add_argument("--manifest", default=None)
    ap.add_argument("--spec", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--out", default=None, help="Write checker_report.json path")
    ap.add_argument("--no-sheets", action="store_true")
    args = ap.parse_args(argv)

    rep = check_rendered_video(
        Path(args.video),
        audio_path=Path(args.audio) if args.audio else None,
        manifest_path=Path(args.manifest) if args.manifest else None,
        spec_path=Path(args.spec) if args.spec else None,
        out_dir=Path(args.out_dir) if args.out_dir else None,
        make_sheets=not args.no_sheets,
    )
    text = json.dumps(rep, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
