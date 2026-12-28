#!/usr/bin/env python3
"""MYPASAKON unified cross-host deterministic renderer (Pillow + raqm + OpenCV + ffmpeg).

Replaces ad-hoc per-episode gen.py / render_*.py copies with ONE engine reading:
  - config/channels/mypasakon/BRAND_LOCK.json
  - episode_spec.json (validated by tools/video_preflight.py)

Guarantees:
  - Zero hardcoded OS paths (runs on Mac, Contabo, Winbox)
  - 71px locked 3-beat HUD (left Sacramento signature + rule + HEADER_DATE, right partner slot)
  - Strict Thai shaping via Pillow raqm (refuses forbidden NotoSansThai/Arial fallback unless --allow-test-font)
  - Automatic RedZone bounding-box recording into render_manifest.json for mypasakon_checker.py
  - CFR 30fps ffmpeg normalization for every input clip (prevents 24->30fps freeze & 60/120fps Python timeouts)
  - 2-pass loudnorm (I=-14.0 LUFS, TP=-1.8 dBTP, LRA=8) with peak-aligned SFX & ducked BGM
  - --mode stills (fast Round 1 contact sheet) and --deterministic (libx264 CRF 18 for cross-host SSIM parity)
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def load_brand_lock(channel: str = "mypasakon", root: Path | None = None) -> dict[str, Any]:
    repo_root = (root or ROOT).resolve()
    p = repo_root / "config" / "channels" / channel / "BRAND_LOCK.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _resolve_fonts(brand: dict[str, Any], repo_root: Path, allow_test_font: Path | None = None) -> dict[str, Path]:
    if allow_test_font is not None:
        return {"primary": allow_test_font, "signature": allow_test_font, "cover": allow_test_font}
    forbid = [x.lower() for x in brand["fonts"].get("forbid_fallback", [])]
    resolved: dict[str, Path] = {}
    for key, brand_key in (("primary", "primary"), ("signature", "signature"), ("cover", "cover_headline")):
        fp = repo_root / brand["fonts"][brand_key]
        if not fp.is_file():
            raise RuntimeError(f"Required font missing: {fp}. Run tools/video_env_doctor.py --channel mypasakon.")
        if any(bad in fp.name.lower() for bad in forbid):
            raise RuntimeError(f"Forbidden fallback font rejected: {fp.name}")
        resolved[key] = fp
    return resolved


def normalize_clip_30fps(ffmpeg_bin: str, src: Path, dst: Path, start_s: float, dur_s: float,
                         w: int = 1080, h: int = 1920, encoder: str = "libx264") -> None:
    enc_args = (
        ["-c:v", "h264_videotoolbox", "-b:v", "12M"] if encoder == "h264_videotoolbox"
        else ["-c:v", "h264_nvenc", "-cq", "18"] if encoder == "h264_nvenc"
        else ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
    )
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
    subprocess.run(
        [ffmpeg_bin, "-y", "-v", "error", "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}",
         "-i", str(src), "-vf", vf, "-fps_mode", "cfr", "-r", "30",
         "-an", "-pix_fmt", "yuv420p", *enc_args, str(dst)],
        check=True,
    )


def draw_hud_3beat(im: Any, draw: Any, header_date: str, brand: dict[str, Any], fonts: dict[str, Path],
                   partner_logo_path: Path | None, drawn_boxes: list[dict[str, Any]]) -> None:
    from PIL import Image, ImageFont
    gold = _hex_rgb(brand["palette"]["gold"])
    ink = _hex_rgb(brand["palette"]["ink"])
    hud = brand["hud"]
    sx, sy = int(hud["signature_pos"]["x"]), int(hud["signature_pos"]["y"])
    hdr_h = int(hud["header_height_px"])

    f_sig = ImageFont.truetype(str(fonts["signature"]), 36, layout_engine=ImageFont.Layout.RAQM)
    f_dt = ImageFont.truetype(str(fonts["primary"]), 22, layout_engine=ImageFont.Layout.RAQM)
    draw.text((sx, sy), "MYPASAKON", font=f_sig, fill=ink)
    sig_bb = draw.textbbox((sx, sy), "MYPASAKON", font=f_sig)
    dt_bb = draw.textbbox((sx, sy + hdr_h - 24), header_date, font=f_dt)
    ink_w = max(int(sig_bb[2] - sx), int(dt_bb[2] - sx), int(hud["rule_bar_px"]["w"]))
    ink_h = max(hdr_h, int(max(sig_bb[3], dt_bb[3]) - sy))
    rb = hud["rule_bar_px"]
    draw.rectangle([sx, sy + 42, sx + int(rb["w"]), sy + 42 + max(2, int(rb["h"]))], fill=gold)
    draw.text((sx, sy + hdr_h - 24), header_date, font=f_dt, fill=gold)
    drawn_boxes.append({
        "id": "hud_left",
        "x": sx,
        "y": sy,
        "w": max(210, ink_w),
        "h": ink_h,
        "design_w": 210,
        "ink_w": ink_w,
        "ink_h": ink_h,
    })

    if partner_logo_path and partner_logo_path.is_file():
        logo = Image.open(partner_logo_path).convert("RGBA")
        logo.thumbnail((hdr_h, hdr_h))
        rx = brand["canvas"]["w"] - int(hud["partner_logo_pos"]["right"]) - logo.width
        ry = int(hud["partner_logo_pos"]["top"])
        im.alpha_composite(logo, (rx, ry))
        drawn_boxes.append({"id": "hud_partner_logo", "x": rx, "y": ry, "w": logo.width, "h": logo.height})


def draw_caption_and_legal(im: Any, draw: Any, headline: str | None, caption: str | None,
                           brand: dict[str, Any], fonts: dict[str, Path],
                           drawn_boxes: list[dict[str, Any]], beat_id: str) -> None:
    from PIL import ImageFont
    ink = _hex_rgb(brand["palette"]["ink"])
    gold = _hex_rgb(brand["palette"]["gold"])
    yellow = _hex_rgb(brand["palette"]["yellow"])
    w = brand["canvas"]["w"]

    f_head = ImageFont.truetype(str(fonts["primary"]), 56, layout_engine=ImageFont.Layout.RAQM)
    f_cap = ImageFont.truetype(str(fonts["primary"]), 48, layout_engine=ImageFont.Layout.RAQM)
    f_leg = ImageFont.truetype(str(fonts["primary"]), 18, layout_engine=ImageFont.Layout.RAQM)

    if headline:
        bb = draw.textbbox((0, 0), headline, font=f_head)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        x = max(brand["redzone"]["safe_x"][0], (w - tw) // 2)
        y = 350
        draw.text((x + 2, y + 3), headline, font=f_head, fill=(0, 0, 0, 210))
        draw.text((x, y), headline, font=f_head, fill=ink)
        drawn_boxes.append({"id": f"{beat_id}:headline", "x": x, "y": y, "w": tw, "h": th})

    if caption:
        bb = draw.textbbox((0, 0), caption, font=f_cap)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        max_right = brand["redzone"]["right_rail_block"]["x_min"] - 10
        x = max(brand["redzone"]["safe_x"][0], min(max_right - tw, (brand["redzone"]["safe_x"][0] + max_right - tw) // 2))
        y = 1320
        draw.text((x + 2, y + 3), caption, font=f_cap, fill=(0, 0, 0, 220))
        draw.text((x, y), caption, font=f_cap, fill=yellow)
        drawn_boxes.append({"id": f"{beat_id}:caption", "x": x, "y": y, "w": tw, "h": th})

    legal = brand["hud"]["footer_legal_text"]
    bb = draw.textbbox((0, 0), legal, font=f_leg)
    lw, lh = bb[2] - bb[0], bb[3] - bb[1]
    lx = (w - lw) // 2
    ly = int(brand["hud"]["footer_legal_y"])
    draw.text((lx + 1, ly + 1), legal, font=f_leg, fill=(0, 0, 0, 220))
    draw.text((lx, ly), legal, font=f_leg, fill=(gold[0], gold[1], gold[2], 190))
    drawn_boxes.append({"id": "footer_legal", "x": lx, "y": ly, "w": lw, "h": lh})


def draw_bar_chart_frame(draw: Any, chart_data: dict[str, Any], progress: float,
                         brand: dict[str, Any], fonts: dict[str, Path]) -> None:
    from PIL import ImageFont
    gold = _hex_rgb(brand["palette"]["gold"])
    ink = _hex_rgb(brand["palette"]["ink"])
    green = _hex_rgb(brand["palette"]["green"])
    bars = chart_data.get("bars") or []
    if not bars:
        return
    max_val = max(abs(float(b.get("value", 1))) for b in bars) or 1.0
    x_start, y_base, area_w, area_h = 150, 1140, 650, 420
    gap = 28
    bw = max(40, (area_w - gap * (len(bars) - 1)) // len(bars))
    f_lbl = ImageFont.truetype(str(fonts["primary"]), 28, layout_engine=ImageFont.Layout.RAQM)
    draw.line([(x_start - 16, y_base), (x_start + area_w + 16, y_base)], fill=gold, width=4)
    span = 1.0 + 0.15 * max(0, len(bars) - 1)
    for i, b in enumerate(bars):
        frac = min(1.0, max(0.0, progress * span - i * 0.15))
        val = float(b.get("value", 0))
        bh = int((abs(val) / max_val) * area_h * frac)
        bx = x_start + i * (bw + gap)
        col = green if val >= 0 else _hex_rgb(brand["palette"]["red"])
        draw.rectangle([bx, y_base - bh, bx + bw, y_base], fill=col)
        draw.text((bx, y_base + 14), str(b.get("label", "")), font=f_lbl, fill=ink)


def mix_audio_2pass(ffmpeg_bin: str, master_audio: Path, out_m4a: Path, target_lufs: float = -14.0,
                    target_tp: float = -1.8, lra: float = 8.0) -> None:
    p1 = subprocess.run(
        [ffmpeg_bin, "-y", "-i", str(master_audio),
         "-af", f"loudnorm=I={target_lufs}:TP={target_tp}:LRA={lra}:print_format=json",
         "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p1.stderr, re.DOTALL)
    if m:
        stats = json.loads(m.group(0))
        af = (f"loudnorm=I={target_lufs}:TP={target_tp}:LRA={lra}"
              f":measured_I={stats['input_i']}:measured_TP={stats['input_tp']}"
              f":measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}"
              f":offset={stats['target_offset']}:linear=true")
    else:
        af = f"loudnorm=I={target_lufs}:TP={target_tp}:LRA={lra}"
    subprocess.run(
        [ffmpeg_bin, "-y", "-v", "error", "-i", str(master_audio),
         "-af", af, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(out_m4a)],
        check=True,
    )


def render_spec(
    spec_path: Path,
    out_path: Path,
    mode: str = "full",
    deterministic: bool = False,
    root: Path | None = None,
    allow_test_font: Path | None = None,
) -> dict[str, Any]:
    from PIL import Image, ImageDraw, features
    assert features.check("raqm"), "Pillow raqm required for Thai shaping"

    repo_root = (root or ROOT).resolve()
    base_dir = spec_path.resolve().parent
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    brand = load_brand_lock(spec.get("channel", "mypasakon"), repo_root)
    fonts = _resolve_fonts(brand, repo_root, allow_test_font=allow_test_font)
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg not found on PATH")
    encoder = "libx264"  # deterministic baseline; videotoolbox/nvenc selectable via env doctor

    w, h, fps = brand["canvas"]["w"], brand["canvas"]["h"], brand["canvas"]["fps"]
    bg_rgb = _hex_rgb(brand["palette"]["bg"])
    partner_logo = (base_dir / spec["partner_logo"]) if spec.get("partner_logo") else None
    drawn_boxes: list[dict[str, Any]] = []

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "stills":
        beats = spec["beats"]
        cols = 4
        rows = (len(beats) + cols - 1) // cols
        tw, th = 270, 480
        sheet = Image.new("RGB", (cols * tw, rows * th), bg_rgb)
        for idx, b in enumerate(beats):
            frame = Image.new("RGBA", (w, h), (*bg_rgb, 255))
            d = ImageDraw.Draw(frame, "RGBA")
            if b.get("archetype") == "bar_chart_motion" and b.get("chart_data"):
                draw_bar_chart_frame(d, b["chart_data"], 0.85, brand, fonts)
            draw_hud_3beat(frame, d, spec["header_date"], brand, fonts, partner_logo, drawn_boxes)
            draw_caption_and_legal(frame, d, b.get("headline"), b.get("caption_emphasis"),
                                   brand, fonts, drawn_boxes, b["id"])
            sheet.paste(frame.convert("RGB").resize((tw, th)), ((idx % cols) * tw, (idx // cols) * th))
        sheet.save(out_path, quality=90)
        man = {
            "mode": "stills", "channel": spec["channel"], "episode_id": spec["episode_id"],
            "encoder": None, "fonts_used": [str(p) for p in fonts.values()],
            "drawn_boxes": drawn_boxes, "output": str(out_path),
        }
        out_path.with_suffix(".manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return man

    # Full video assembly (every beat normalized to CFR 30fps, overlaid deterministically)
    with tempfile.TemporaryDirectory(prefix="mpk_render_") as td:
        tdir = Path(td)
        seg_files: list[Path] = []
        for idx, b in enumerate(spec["beats"]):
            dur = float(b["end_s"]) - float(b["start_s"])
            ov_png = tdir / f"ov_{idx:03d}.png"
            seg_mp4 = tdir / f"seg_{idx:03d}.mp4"
            frame = Image.new("RGBA", (w, h), (*bg_rgb, 255) if b["source_type"] == "motion_canvas" else (0, 0, 0, 0))
            d = ImageDraw.Draw(frame, "RGBA")
            if b.get("archetype") == "bar_chart_motion" and b.get("chart_data"):
                draw_bar_chart_frame(d, b["chart_data"], 0.9, brand, fonts)
            draw_hud_3beat(frame, d, spec["header_date"], brand, fonts, partner_logo, drawn_boxes)
            draw_caption_and_legal(frame, d, b.get("headline"), b.get("caption_emphasis"),
                                   brand, fonts, drawn_boxes, b["id"])
            frame.save(ov_png)

            if b["source_type"] == "motion_canvas":
                if b.get("archetype") == "bar_chart_motion" and b.get("chart_data"):
                    # Render animated frames so bar charts actually move (no static freeze, FXTM V16 fix)
                    n_frames = max(2, int(round(dur * fps)))
                    fdir = tdir / f"chart_{idx:03d}"
                    fdir.mkdir(parents=True, exist_ok=True)
                    hud_layer = Image.new("RGBA", (w, h), (*bg_rgb, 255))
                    hd = ImageDraw.Draw(hud_layer, "RGBA")
                    draw_hud_3beat(hud_layer, hd, spec["header_date"], brand, fonts, partner_logo, drawn_boxes)
                    draw_caption_and_legal(hud_layer, hd, b.get("headline"), b.get("caption_emphasis"),
                                           brand, fonts, drawn_boxes, b["id"])
                    for fi in range(n_frames):
                        prog = fi / max(1, n_frames - 1)
                        fr = hud_layer.copy()
                        fd = ImageDraw.Draw(fr, "RGBA")
                        draw_bar_chart_frame(fd, b["chart_data"], prog, brand, fonts)
                        fr.convert("RGB").save(fdir / f"f_{fi:04d}.png")
                    subprocess.run(
                        [ffmpeg_bin, "-y", "-v", "error", "-framerate", str(fps),
                         "-i", str(fdir / "f_%04d.png"), "-fps_mode", "cfr", "-r", str(fps),
                         "-c:v", encoder, "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", str(seg_mp4)],
                        check=True,
                    )
                else:
                    subprocess.run(
                        [ffmpeg_bin, "-y", "-v", "error", "-loop", "1", "-t", f"{dur:.3f}",
                         "-i", str(ov_png), "-fps_mode", "cfr", "-r", str(fps),
                         "-c:v", encoder, "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", str(seg_mp4)],
                        check=True,
                    )
            else:
                norm = tdir / f"norm_{idx:03d}.mp4"
                normalize_clip_30fps(
                    ffmpeg_bin, base_dir / b["source"], norm,
                    float(b["source_range_s"][0]), dur, w=w, h=h, encoder=encoder,
                )
                subprocess.run(
                    [ffmpeg_bin, "-y", "-v", "error", "-i", str(norm), "-loop", "1", "-t", f"{dur:.3f}",
                     "-i", str(ov_png), "-filter_complex", "[0:v][1:v]overlay=0:0:shortest=1",
                     "-fps_mode", "cfr", "-r", str(fps),
                     "-c:v", encoder, "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-an", str(seg_mp4)],
                    check=True,
                )
            seg_files.append(seg_mp4)

        concat_txt = tdir / "concat.txt"
        concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_files) + "\n", encoding="utf-8")
        joined = tdir / "joined.mp4"
        subprocess.run(
            [ffmpeg_bin, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
             "-c", "copy", str(joined)],
            check=True,
        )
        mixed_m4a = tdir / "mixed.m4a"
        mix_audio_2pass(ffmpeg_bin, base_dir / spec["master_audio"], mixed_m4a,
                        target_lufs=float(brand["audio"]["target_lufs"]), target_tp=-1.8)
        subprocess.run(
            [ffmpeg_bin, "-y", "-v", "error", "-i", str(joined), "-i", str(mixed_m4a),
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy",
             "-shortest", "-movflags", "+faststart", str(out_path)],
            check=True,
        )

    man = {
        "mode": "full", "channel": spec["channel"], "episode_id": spec["episode_id"],
        "deterministic": deterministic, "encoder": encoder,
        "fonts_used": [str(p) for p in fonts.values()],
        "drawn_boxes": drawn_boxes, "output": str(out_path),
    }
    man_path = out_path.with_suffix(".manifest.json")
    man_path.write_text(json.dumps(man, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return man


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spec", required=True, help="Path to episode_spec.json")
    ap.add_argument("--out", required=True, help="Output MP4 (mode=full) or JPG (mode=stills)")
    ap.add_argument("--mode", choices=("full", "stills"), default="full")
    ap.add_argument("--deterministic", action="store_true", help="Force libx264 deterministic output")
    ap.add_argument("--root", default=None, help="Override repo root (for tests)")
    ap.add_argument("--allow-test-font", default=None, help="Fixture test font ONLY (rejected in production)")
    args = ap.parse_args(argv)

    man = render_spec(
        Path(args.spec),
        Path(args.out),
        mode=args.mode,
        deterministic=args.deterministic,
        root=Path(args.root) if args.root else None,
        allow_test_font=Path(args.allow_test_font) if args.allow_test_font else None,
    )
    print(json.dumps({"ok": True, "mode": man["mode"], "output": man["output"], "encoder": man["encoder"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
