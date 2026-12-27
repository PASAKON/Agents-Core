"""Capture Operator Playwright wrapper extending tools/bl_realfootage.py.

Adds:
- Smooth cubic-eased cursor trajectory + Pillow cursor overlay drawing.
- Structured shots.yaml support with fill_then_clear and safety guards refusing
  final Submit, KYC, money, and credential controls.
- Dual-format 30 fps CFR H.264 output: 1080x1920 (vertical) and 1920x1080 (horizontal).
- Contact-sheet PNG generation for human inspection.

Pure helpers (cursor math, action guard, ffmpeg args, contact sheet, YAML loader)
work without Playwright installed. Reuses censor/hash helpers from tools/bl_realfootage.py.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from PIL import Image, ImageDraw
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import bl_realfootage as br  # noqa: E402

FPS = 30
TH_TZ = timezone(timedelta(hours=7))

FORMATS: dict[str, tuple[int, int]] = {
    "vertical": (1080, 1920),
    "horizontal": (1920, 1080),
}

FORBIDDEN_ACTION_RE = re.compile(
    r"(?i)\b("
    r"submit|final[-_ ]?submit|confirm|save|register|signup|sign[-_ ]?up|"
    r"send|post|publish|delete|remove|checkout|pay|payment|purchase|"
    r"deposit|withdraw|payout|transfer|wallet|card|cvv|iban|"
    r"kyc|passport|id[-_ ]?card|selfie|verify[-_ ]?identity|"
    r"password|passwd|otp|2fa|token|secret|api[-_ ]?key"
    r")\b"
)


class ActionRefused(ValueError):
    """Raised when a shot step attempts a forbidden Submit/KYC/money/credential control."""


def ease_in_out_cubic(t: float) -> float:
    x = max(0.0, min(1.0, float(t)))
    if x < 0.5:
        return 4.0 * x * x * x
    return 1.0 - ((-2.0 * x + 2.0) ** 3) / 2.0


def cursor_path(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    steps: int = 24,
    arc_px: float = 0.0,
) -> list[tuple[float, float]]:
    """Generate smooth cubic-eased cursor points from start to end (optional quadratic arc)."""
    n = max(2, int(steps))
    x0, y0 = float(start[0]), float(start[1])
    x2, y2 = float(end[0]), float(end[1])
    dx, dy = x2 - x0, y2 - y0
    dist = math.hypot(dx, dy)
    if dist > 1e-6 and abs(arc_px) > 1e-6:
        nx, ny = -dy / dist, dx / dist
        cx, cy = (x0 + x2) / 2.0 + nx * arc_px, (y0 + y2) / 2.0 + ny * arc_px
    else:
        cx, cy = (x0 + x2) / 2.0, (y0 + y2) / 2.0

    pts: list[tuple[float, float]] = []
    for i in range(n):
        u = ease_in_out_cubic(i / (n - 1))
        inv = 1.0 - u
        x = inv * inv * x0 + 2.0 * inv * u * cx + u * u * x2
        y = inv * inv * y0 + 2.0 * inv * u * cy + u * u * y2
        pts.append((round(x, 2), round(y, 2)))
    return pts


def overlay_cursor_on_frame(
    img: Image.Image,
    x: float,
    y: float,
    *,
    radius: int = 12,
    clicked: bool = False,
) -> Image.Image:
    """Draw a smooth cursor pointer/ring onto a copy of `img`."""
    out = img.copy().convert("RGBA")
    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    ix, iy = round(x), round(y)
    r = max(4, int(radius))

    if clicked:
        ring = r + 10
        draw.ellipse((ix - ring, iy - ring, ix + ring, iy + ring), outline=(255, 200, 40, 220), width=4)

    # Subtle outer ring + white fill pointer dot for visibility on light or dark UIs.
    draw.ellipse((ix - r, iy - r, ix + r, iy + r), fill=(255, 255, 255, 235), outline=(20, 20, 20, 240), width=3)
    inner = max(2, r // 3)
    draw.ellipse((ix - inner, iy - inner, ix + inner, iy + inner), fill=(255, 90, 40, 255))
    return Image.alpha_composite(out, overlay).convert("RGB")


def check_step_allowed(step: dict[str, Any]) -> None:
    """Refuse steps that touch final Submit, KYC, money, post, or credential controls."""
    if not isinstance(step, dict):
        raise ActionRefused("invalid_step")
    action = str(step.get("action") or "").strip().lower()
    if action not in ("move", "click", "fill_then_clear", "wait", "scroll"):
        raise ActionRefused(f"unsupported_action:{action or 'empty'}")

    fields_to_check = [
        str(step.get("label") or ""),
        str(step.get("selector") or ""),
        str(step.get("text") or ""),
    ]
    for text in fields_to_check:
        if text and FORBIDDEN_ACTION_RE.search(text):
            raise ActionRefused(f"forbidden_control:{action}")


def resolve_formats(selected: str | list[str] | None) -> list[str]:
    """Normalize format selection to a unique ordered list of FORMATS keys."""
    if not selected or selected == "both":
        return ["vertical", "horizontal"]
    items = [selected] if isinstance(selected, str) else list(selected)
    out: list[str] = []
    for raw in items:
        key = str(raw).strip().lower()
        if key == "both":
            for k in ("vertical", "horizontal"):
                if k not in out:
                    out.append(k)
            continue
        if key not in FORMATS:
            raise ValueError(f"unknown format: {key!r} (expected vertical, horizontal, or both)")
        if key not in out:
            out.append(key)
    return out or ["vertical", "horizontal"]


def build_ffmpeg_args(
    frame_glob: Path,
    in_fps: int,
    out_path: Path,
    *,
    width: int,
    height: int,
    out_fps: int = FPS,
    crf: int = 20,
) -> list[str]:
    """Build ffmpeg argv for strict CFR H.264 MP4 output at width x height and out_fps."""
    vf = (
        f"fps={out_fps},"
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    )
    return [
        "ffmpeg", "-y",
        "-framerate", str(int(in_fps)),
        "-i", str(frame_glob),
        "-vf", vf,
        "-vsync", "cfr",
        "-r", str(int(out_fps)),
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-crf", str(int(crf)),
        "-movflags", "+faststart",
        "-an",
        str(out_path),
    ]


def encode_cfr_mp4(
    frame_glob: Path,
    in_fps: int,
    out_path: Path,
    *,
    fmt: str = "vertical",
    out_fps: int = FPS,
) -> list[str]:
    """Encode PNG frame sequence into 30 fps CFR H.264 MP4 at the requested format."""
    width, height = FORMATS[fmt]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_ffmpeg_args(frame_glob, in_fps, out_path, width=width, height=height, out_fps=out_fps)
    subprocess.run(cmd, check=True, capture_output=True)
    return cmd


def build_contact_sheet(
    image_paths: list[Path],
    out_path: Path,
    *,
    cols: int = 3,
    thumb_size: tuple[int, int] = (320, 320),
) -> Path:
    """Arrange keyframe images into a single PNG contact sheet for eye review."""
    if not image_paths:
        raise ValueError("contact sheet requires at least one image")
    c = max(1, int(cols))
    tw, th = int(thumb_size[0]), int(thumb_size[1])
    rows = math.ceil(len(image_paths) / c)
    pad = 12
    sheet_w = c * tw + (c + 1) * pad
    sheet_h = rows * th + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (24, 24, 28))

    for idx, p in enumerate(image_paths):
        r, col = divmod(idx, c)
        x = pad + col * (tw + pad)
        y = pad + r * (th + pad)
        with Image.open(p) as im:
            thumb = im.convert("RGB")
            thumb.thumbnail((tw, th), Image.LANCZOS)
            ox = x + (tw - thumb.width) // 2
            oy = y + (th - thumb.height) // 2
            sheet.paste(thumb, (ox, oy))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return out_path


@dataclass
class CaptureShot:
    id: str
    url: str
    formats: list[str] = field(default_factory=lambda: ["vertical", "horizontal"])
    duration: float = 3.0
    covers: list[str] = field(default_factory=list)
    censor: list[br.CensorRule] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    settle_ms: int = 600

    def hashable(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "formats": self.formats,
            "duration": self.duration,
            "covers": self.covers,
            "steps": self.steps,
            "censor": [vars(r) for r in self.censor],
        }


def load_capture_shots(path: Path) -> list[CaptureShot]:
    """Load and validate a capture shots.yaml (refusing forbidden actions upfront)."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("shots"), list):
        raise ValueError("shots.yaml must contain a top-level 'shots' list")
    profiles = data.get("censor_profiles") or {}
    default_formats = resolve_formats(data.get("formats"))
    shots: list[CaptureShot] = []
    for raw in data["shots"]:
        if not isinstance(raw, dict):
            raise ValueError("each shot must be a mapping")
        steps = list(raw.get("steps") or [])
        for step in steps:
            check_step_allowed(step)
        censor_rules: list[br.CensorRule] = []
        for item in raw.get("censor") or []:
            if isinstance(item, str) and item in profiles:
                for p in profiles[item]:
                    censor_rules.append(br.CensorRule.from_dict(p))
            elif isinstance(item, dict):
                censor_rules.append(br.CensorRule.from_dict(item))
        shots.append(CaptureShot(
            id=str(raw["id"]),
            url=str(raw["url"]),
            formats=resolve_formats(raw.get("formats") or default_formats),
            duration=float(raw.get("duration", 3.0)),
            covers=[str(c) for c in (raw.get("covers") or [])],
            censor=censor_rules,
            steps=steps,
            settle_ms=int(raw.get("settle_ms", 600)),
        ))
    return shots


def _execute_shot_on_page(page: Any, shot: CaptureShot, out_dir: Path, fmt: str, in_fps: int = 15) -> dict[str, Any]:
    """Drive Playwright page through safe steps with smooth cursor overlay and censor boxes."""
    width, height = FORMATS[fmt]
    page.set_viewport_size({"width": width, "height": height})
    page.goto(shot.url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(shot.settle_ms)

    shot_dir = out_dir / shot.id / fmt
    frame_dir = shot_dir / "frames"
    if frame_dir.exists():
        shutil.rmtree(frame_dir)
    frame_dir.mkdir(parents=True)

    cur_pos = (width * 0.5, height * 0.5)
    frame_idx = 0

    def snap(x: float, y: float, clicked: bool = False) -> None:
        nonlocal frame_idx
        png = page.screenshot(type="png")
        from io import BytesIO
        img = Image.open(BytesIO(png)).convert("RGB")
        # Reuse bl_realfootage DOM censoring helpers when censor rules are set.
        if shot.censor:
            helper = br.RealFootageRunner(shot.id, shot_dir)
            targets = [helper._rule_target(r, br.Shot(id=shot.id, url=shot.url, censor=shot.censor)) for r in shot.censor]
            measured = helper._measure(page, targets)
            boxes, _ = helper._resolve_censor_boxes(
                measured,
                br.Shot(id=shot.id, url=shot.url, censor=shot.censor),
                None,
                img.width,
                img.height,
            )
            img, _ = helper._censor_image(img, boxes)
        img = img.resize((width, height), Image.LANCZOS)
        img = overlay_cursor_on_frame(img, x, y, clicked=clicked)
        img.save(frame_dir / f"f_{frame_idx:04d}.png")
        frame_idx += 1

    for step in shot.steps:
        check_step_allowed(step)
        action = step["action"]
        if action == "move":
            to = step.get("to")
            if isinstance(to, (list, tuple)) and len(to) == 2:
                target = (float(to[0]), float(to[1]))
            elif step.get("selector"):
                box = page.locator(step["selector"]).first.bounding_box()
                target = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2) if box else cur_pos
            else:
                target = cur_pos
            pts = cursor_path(cur_pos, target, steps=int(step.get("frames", 12)), arc_px=float(step.get("arc_px", 24.0)))
            for px, py in pts:
                page.mouse.move(px, py)
                snap(px, py)
            cur_pos = target
        elif action == "click":
            loc = page.locator(step["selector"]).first
            box = loc.bounding_box()
            if box:
                target = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                for px, py in cursor_path(cur_pos, target, steps=8):
                    page.mouse.move(px, py)
                    snap(px, py)
                cur_pos = target
            loc.click()
            page.wait_for_timeout(200)
            snap(cur_pos[0], cur_pos[1], clicked=True)
        elif action == "fill_then_clear":
            loc = page.locator(step["selector"]).first
            box = loc.bounding_box()
            if box:
                target = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                for px, py in cursor_path(cur_pos, target, steps=8):
                    page.mouse.move(px, py)
                    snap(px, py)
                cur_pos = target
            loc.fill(str(step.get("value") or ""))
            page.wait_for_timeout(int(step.get("hold_ms", 600)))
            snap(cur_pos[0], cur_pos[1])
            loc.fill("")
            page.wait_for_timeout(150)
            snap(cur_pos[0], cur_pos[1])
        elif action == "scroll":
            page_h = page.evaluate("document.body.scrollHeight")
            y = max(0, int((page_h - height) * float(step.get("to_frac", 0.5))))
            page.evaluate(f"window.scrollTo(0, {y})")
            page.wait_for_timeout(250)
            snap(cur_pos[0], cur_pos[1])
        elif action == "wait":
            page.wait_for_timeout(int(step.get("ms", 500)))
            snap(cur_pos[0], cur_pos[1])

    if frame_idx == 0:
        snap(cur_pos[0], cur_pos[1])

    clip_path = shot_dir / f"{shot.id}_{fmt}.mp4"
    encode_cfr_mp4(frame_dir / "f_%04d.png", in_fps, clip_path, fmt=fmt, out_fps=FPS)
    keyframe = shot_dir / f"{shot.id}_{fmt}.png"
    first_frame = frame_dir / "f_0000.png"
    if first_frame.exists():
        shutil.copyfile(first_frame, keyframe)
    shutil.rmtree(frame_dir)
    return {
        "id": shot.id,
        "format": fmt,
        "resolution": f"{width}x{height}",
        "fps": FPS,
        "cfr": True,
        "codec": "h264",
        "clip": str(clip_path),
        "keyframe": str(keyframe),
        "hash": br.shot_content_hash(shot.hashable()),
        "captured_at": datetime.now(TH_TZ).isoformat(timespec="seconds"),
    }


def cmd_run(args: argparse.Namespace) -> int:
    shots = load_capture_shots(Path(args.shots))
    selected_formats = resolve_formats(args.format) if args.format else None
    if args.dry_run:
        for s in shots:
            fmts = selected_formats or s.formats
            print(f"[{s.id}] url={s.url} formats={fmts} steps={len(s.steps)}")
        return 0

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    keyframes: list[Path] = []

    from playwright.sync_api import sync_playwright  # lazy: offline tests need no browser
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for s in shots:
                fmts = selected_formats or s.formats
                for fmt in fmts:
                    w, h = FORMATS[fmt]
                    ctx = browser.new_context(viewport={"width": w, "height": h}, locale="th-TH")
                    page = ctx.new_page()
                    try:
                        entry = _execute_shot_on_page(page, s, out_dir, fmt)
                        results.append(entry)
                        keyframes.append(Path(entry["keyframe"]))
                    finally:
                        ctx.close()
        finally:
            browser.close()

    if keyframes:
        build_contact_sheet(keyframes, out_dir / "contact_sheet.png")
    manifest_path = out_dir / "REAL_MANIFEST.json"
    manifest_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="capture every shot in shots.yaml")
    run.add_argument("--shots", required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--format", choices=["vertical", "horizontal", "both"], default=None)
    run.add_argument("--dry-run", action="store_true")
    run.set_defaults(func=cmd_run)
    return ap


def main(argv: list[str] | None = None) -> int:
    return build_arg_parser().parse_args(argv).func(build_arg_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
