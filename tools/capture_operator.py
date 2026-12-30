"""Capture Operator Playwright wrapper extending tools/bl_realfootage.py.

Adds:
- Smooth cubic-eased cursor trajectory + Pillow cursor overlay drawing scaled from CSS
  viewport coordinates to device-scale image pixels.
- Structured shots.yaml support with fill_then_clear and safety guards (normalised EN + TH
  words and live-element inspection) refusing final Submit, KYC, money, and credential controls.
- Fail-closed censoring: any censor rule missing a box aborts the shot, deletes its frames,
  and reports censor_target_missing:<label>.
- Dual-format 30 fps CFR H.264 output:
    vertical:   360x640 CSS @ DPR 3   -> 1080x1920
    horizontal: 1280x720 CSS @ DPR 1.5 -> 1920x1080
- Wait/hold/duration frame expansion and padding so clips honour requested timings.
- Contact-sheet PNG with at least 6 keyframes per clip (including after every click and fill).
- Zero secrets in manifest/output: never prints or stores fill values or URL query strings.

Pure helpers work without Playwright installed. Reuses censor/hash helpers from
tools/bl_realfootage.py.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from io import BytesIO
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from typing import Any, Callable, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import urllib.error
import urllib.request

from PIL import Image, ImageDraw, ImageFilter, ImageFont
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

VIEWPORTS: dict[str, dict[str, Any]] = {
    "vertical": {"css": (360, 640), "device_scale_factor": 3, "output": (1080, 1920)},
    "horizontal": {"css": (1280, 720), "device_scale_factor": 1.5, "output": (1920, 1080)},
}

# English tokens matched against normalised words (camelCase, '_', '-' split).
FORBIDDEN_EN_WORDS: frozenset[str] = frozenset({
    "submit", "confirm", "save", "register", "signup", "send", "post", "publish",
    "delete", "remove", "checkout", "pay", "payment", "purchase", "deposit",
    "withdraw", "payout", "transfer", "wallet", "card", "cvv", "iban",
    "kyc", "passport", "selfie", "password", "passwd", "otp", "2fa", "token",
    "secret", "apikey",
})

# Multi-word English phrases matched against space-joined normalised text.
FORBIDDEN_EN_PHRASES: tuple[str, ...] = (
    "final submit",
    "sign up",
    "id card",
    "verify identity",
    "api key",
)

# Thai words matched as substrings (Thai script has no word spaces).
FORBIDDEN_TH_WORDS: tuple[str, ...] = (
    "ยืนยัน",
    "สมัคร",
    "ฝากเงิน",
    "ถอนเงิน",
    "ส่ง",
    "บันทึก",
    "ชำระ",
    "โอนเงิน",
    "จ่ายเงิน",
    "ยืนยันตัวตน",
    "รหัสผ่าน",
    "พาสเวิร์ด",
    "บัตรประชาชน",
    "พาสปอร์ต",
)

_CAMEL_BOUNDARY_1_RE = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_BOUNDARY_2_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_SEP_RE = re.compile(r"[_\-\./:#\[\]=(),;'\"]+")
_WS_RE = re.compile(r"\s+")

LIVE_ELEMENT_JS = """el => {
  if (!el) return null;
  const readOne = node => {
    if (!node) return null;
    const form = node.closest ? node.closest('form') : null;
    const tag = (node.tagName || '').toLowerCase();
    const domType = (node.type !== undefined && node.type !== null && String(node.type) !== '')
      ? String(node.type)
      : ((node.getAttribute && node.getAttribute('type')) || '');
    return {
      tag,
      type: domType.toLowerCase(),
      autocomplete: (node.getAttribute && node.getAttribute('autocomplete')) || '',
      text: (node.innerText || node.textContent || '').trim().slice(0, 200),
      aria_label: (node.getAttribute && node.getAttribute('aria-label')) || '',
      value: (node.value !== undefined && node.value !== null ? String(node.value) : '').slice(0, 200),
      name: (node.getAttribute && node.getAttribute('name')) || '',
      id: node.id || '',
      form_id: form ? (form.id || '') : '',
      form_name: form ? ((form.getAttribute && form.getAttribute('name')) || '') : '',
      form_aria_label: form ? ((form.getAttribute && form.getAttribute('aria-label')) || '') : '',
      form_action: form ? ((form.getAttribute && form.getAttribute('action')) || '') : '',
      form_text: form ? ((form.innerText || form.textContent || '').trim().slice(0, 200)) : '',
    };
  };
  const target = (el.closest && el.closest('button, input, a, label, [role=button], [onclick]')) || el;
  const info = readOne(target);
  const r = target.getBoundingClientRect ? target.getBoundingClientRect() : null;
  info.has_box = Boolean(r && r.width > 0 && r.height > 0);
  // A click bubbles: `target` may be a plain [onclick] node inside a submit button or a label.
  const button = el.closest ? el.closest('button, input') : null;
  const label = el.closest ? el.closest('label') : null;
  const control = (button && button !== target) ? button : (label && label.control);
  if (control && control !== target) {
    info.control = readOne(control);
  }
  return info;
}"""


class ActionRefused(ValueError):
    """Raised when a shot step or live element touches a forbidden control."""


class CensorTargetMissing(RuntimeError):
    """Raised when a censor rule finds no box on a captured frame (fail-closed)."""


def strip_url_query(url: str) -> str:
    """Return URL without query string or fragment so tokens/PII never leak to logs."""
    raw = str(url or "")
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw.split("?", 1)[0].split("#", 1)[0]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def sanitize_step_for_log(step: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a step without any fill `value` or URL query string."""
    clean: dict[str, Any] = {}
    for k, v in step.items():
        if k == "value":
            continue
        if k == "url" and isinstance(v, str):
            clean[k] = strip_url_query(v)
        else:
            clean[k] = v
    return clean


def normalize_guard_text(text: str) -> str:
    """Split camelCase, underscores, hyphens, and punctuation into space-separated lowercase."""
    s = str(text or "")
    s = _CAMEL_BOUNDARY_1_RE.sub(r"\1 \2", s)
    s = _CAMEL_BOUNDARY_2_RE.sub(r"\1 \2", s)
    s = _SEP_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip().lower()
    return s


def find_forbidden_word(text: str) -> str | None:
    """Return the matched forbidden EN/TH word or phrase, or None if clean."""
    raw = str(text or "")
    if not raw:
        return None
    for th in FORBIDDEN_TH_WORDS:
        if th in raw:
            return th
    norm = normalize_guard_text(raw)
    if not norm:
        return None
    tokens = norm.split()
    for tok in tokens:
        if tok in FORBIDDEN_EN_WORDS:
            return tok
    joined = f" {norm} "
    for phrase in FORBIDDEN_EN_PHRASES:
        if f" {phrase} " in joined:
            return phrase
    return None


def check_step_allowed(step: dict[str, Any]) -> None:
    """Refuse steps whose static metadata or action touches forbidden controls."""
    if not isinstance(step, dict):
        raise ActionRefused("invalid_step")
    action = str(step.get("action") or "").strip().lower()
    if action not in ("move", "click", "fill_then_clear", "wait", "scroll"):
        raise ActionRefused(f"unsupported_action:{action or 'empty'}")

    for field_name in ("label", "selector", "text"):
        val = str(step.get(field_name) or "")
        hit = find_forbidden_word(val)
        if hit:
            raise ActionRefused(f"forbidden_control:{action}:{hit}")


def check_live_element_allowed(action: str, el: dict[str, Any] | None) -> None:
    """Inspect a live DOM element snapshot right before click/fill and fail closed."""
    act = str(action or "").strip().lower()
    if not isinstance(el, dict) or not el:
        raise ActionRefused(f"unreadable_element:{act}")

    el_type = str(el.get("type") or "").strip().lower()
    if el_type in ("submit", "image"):
        raise ActionRefused(f"forbidden_type:{el_type}:{act}")

    if act == "fill_then_clear":
        if el_type == "password":
            raise ActionRefused("forbidden_type:password:fill_then_clear")
        ac_tokens = str(el.get("autocomplete") or "").strip().lower().split()
        for tok in ac_tokens:
            if tok == "one-time-code" or tok.startswith("cc-"):
                raise ActionRefused(f"forbidden_autocomplete:{tok}:fill_then_clear")

    for key in ("text", "aria_label", "value", "name", "id",
                "form_id", "form_name", "form_aria_label", "form_action", "form_text"):
        val = str(el.get(key) or "")
        hit = find_forbidden_word(val)
        if hit:
            raise ActionRefused(f"forbidden_live_element:{act}:{key}:{hit}")

    control = el.get("control")
    if isinstance(control, dict) and control:
        check_live_element_allowed(act, control)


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


def css_to_image_pos(
    x: float,
    y: float,
    css_size: tuple[int, int],
    img_size: tuple[int, int],
) -> tuple[float, float]:
    """Scale CSS viewport coordinates to rendered image pixel coordinates."""
    cw, ch = float(css_size[0]), float(css_size[1])
    iw, ih = float(img_size[0]), float(img_size[1])
    sx = iw / cw if cw > 0 else 1.0
    sy = ih / ch if ch > 0 else 1.0
    return (x * sx, y * sy)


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

    draw.ellipse((ix - r, iy - r, ix + r, iy + r), fill=(255, 255, 255, 235), outline=(20, 20, 20, 240), width=3)
    inner = max(2, r // 3)
    draw.ellipse((ix - inner, iy - inner, ix + inner, iy + inner), fill=(255, 90, 40, 255))
    return Image.alpha_composite(out, overlay).convert("RGB")


def frames_for_ms(ms: int | float, in_fps: int) -> int:
    """Number of captured frames needed to span `ms` milliseconds at `in_fps`."""
    if ms <= 0:
        return 1
    return max(1, int(math.ceil((float(ms) / 1000.0) * float(in_fps))))


def frames_to_pad_duration(current_frames: int, duration_s: float, in_fps: int) -> int:
    """Additional frames needed so the clip reaches `duration_s` seconds at `in_fps`."""
    if duration_s <= 0:
        return 0
    want = int(math.ceil(float(duration_s) * float(in_fps)))
    return max(0, want - int(current_frames))


def select_contact_keyframes(
    total_frames: int,
    event_frames: list[int] | tuple[int, ...] = (),
    *,
    min_frames: int = 6,
) -> list[int]:
    """Select sorted unique keyframe indices covering frame 0, last, every event, and >= min_frames."""
    n = int(total_frames)
    if n <= 0:
        return []
    chosen: set[int] = {0, n - 1}
    for idx in event_frames:
        if 0 <= int(idx) < n:
            chosen.add(int(idx))
    target = min(n, max(1, int(min_frames)))
    if len(chosen) < target:
        for slot in range(target):
            pos = round(slot * (n - 1) / max(1, target - 1))
            chosen.add(int(pos))
    if len(chosen) < target:
        for idx in range(n):
            chosen.add(idx)
            if len(chosen) >= target:
                break
    return sorted(chosen)


def resolve_censor_boxes_strict(
    helper: Any,
    measured: dict[str, Any],
    shot: br.Shot,
    img_w: int,
    img_h: int,
) -> list[tuple[br.CensorRule, tuple[int, int, int, int], tuple[int, int, int, int]]]:
    """Resolve censor boxes fail-closed: raise CensorTargetMissing if any rule finds no box."""
    targets = measured.get("targets") or []
    scroll = {"x": measured.get("scrollX", 0), "y": measured.get("scrollY", 0)}
    dpr = measured.get("dpr", 1)
    boxes: list[tuple[br.CensorRule, tuple[int, int, int, int], tuple[int, int, int, int]]] = []

    for i, rule in enumerate(shot.censor):
        if i >= len(targets):
            raise CensorTargetMissing(f"censor_target_missing:{rule.label}")
        t = targets[i]
        if not t.get("ok"):
            raise CensorTargetMissing(f"censor_target_missing:{rule.label}")
        rule_boxes: list[tuple[br.CensorRule, tuple[int, int, int, int], tuple[int, int, int, int]]] = []
        for raw in t.get("boxes", []):
            pixel_box = br.compute_censor_pixel_box(
                {"x": raw["x"], "y": raw["y"], "width": raw["width"], "height": raw["height"]},
                scroll,
                dpr,
            )
            if rule.kind == "partial":
                pixel_box = br.partial_box(pixel_box, rule.fraction, rule.side)
            elif rule.kind == "region" and rule.region:
                pixel_box = br.region_box(pixel_box, **rule.region)
            clamped = br.clamp_box(pixel_box, img_w, img_h)
            if clamped is not None:
                rule_boxes.append((rule, pixel_box, clamped))
        if not rule_boxes:
            raise CensorTargetMissing(f"censor_target_missing:{rule.label}")
        boxes.extend(rule_boxes)
    return boxes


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
        "-fps_mode", "cfr",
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
            "url": strip_url_query(self.url),
            "formats": self.formats,
            "duration": self.duration,
            "covers": self.covers,
            "steps": [sanitize_step_for_log(s) for s in self.steps],
            "censor": [vars(r) for r in self.censor],
        }


def build_manifest_entry(
    shot: CaptureShot,
    fmt: str,
    clip_path: Path,
    keyframes: list[Path],
    *,
    frame_count: int,
    in_fps: int = 15,
    captured_at: str | None = None,
) -> dict[str, Any]:
    """Build a manifest row with zero fill values and no URL query string."""
    width, height = FORMATS[fmt]
    return {
        "id": shot.id,
        "url": strip_url_query(shot.url),
        "format": fmt,
        "resolution": f"{width}x{height}",
        "fps": FPS,
        "cfr": True,
        "codec": "h264",
        "duration_s": round(frame_count / max(1, in_fps), 3),
        "clip": str(clip_path),
        "keyframes": [str(p) for p in keyframes],
        "hash": br.shot_content_hash(shot.hashable()),
        "captured_at": captured_at or datetime.now(TH_TZ).isoformat(timespec="seconds"),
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


def _read_live_element(loc: Any) -> dict[str, Any] | None:
    try:
        data = loc.evaluate(LIVE_ELEMENT_JS)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _execute_shot_on_page(page: Any, shot: CaptureShot, out_dir: Path, fmt: str, in_fps: int = 15) -> dict[str, Any]:
    """Drive Playwright page through safe steps with DPR-scaled cursor, strict censor, and timed frames."""
    vp = VIEWPORTS[fmt]
    css_w, css_h = vp["css"]
    out_w, out_h = vp["output"]

    shot_dir = out_dir / shot.id / fmt
    frame_dir = shot_dir / "frames"
    kf_dir = shot_dir / "keyframes"
    if frame_dir.exists():
        shutil.rmtree(frame_dir)
    if kf_dir.exists():
        shutil.rmtree(kf_dir)
    frame_dir.mkdir(parents=True)
    kf_dir.mkdir(parents=True)

    clip_path = shot_dir / f"{shot.id}_{fmt}.mp4"
    cur_pos = (css_w * 0.5, css_h * 0.5)
    frame_idx = 0
    event_frames: list[int] = []
    last_frame_path: Path | None = None

    def save_frame(img: Image.Image) -> int:
        nonlocal frame_idx, last_frame_path
        idx = frame_idx
        p = frame_dir / f"f_{idx:04d}.png"
        img.save(p)
        last_frame_path = p
        frame_idx += 1
        return idx

    def snap(x: float, y: float, clicked: bool = False) -> int:
        png = page.screenshot(type="png")
        img = Image.open(BytesIO(png)).convert("RGB")
        if shot.censor:
            helper = br.RealFootageRunner(shot.id, shot_dir)
            br_shot = br.Shot(id=shot.id, url=strip_url_query(shot.url), covers=shot.covers, censor=shot.censor)
            targets = [helper._rule_target(r, br_shot) for r in shot.censor]
            measured = helper._measure(page, targets)
            boxes = resolve_censor_boxes_strict(helper, measured, br_shot, img.width, img.height)
            img, _ = helper._censor_image(img, boxes)
        if img.size != (out_w, out_h):
            img = img.resize((out_w, out_h), Image.LANCZOS)
        ix, iy = css_to_image_pos(x, y, (css_w, css_h), img.size)
        img = overlay_cursor_on_frame(img, ix, iy, clicked=clicked)
        return save_frame(img)

    def repeat_last(count: int) -> None:
        nonlocal frame_idx, last_frame_path
        if last_frame_path is None:
            return
        for _ in range(max(0, int(count))):
            p = frame_dir / f"f_{frame_idx:04d}.png"
            shutil.copyfile(last_frame_path, p)
            last_frame_path = p
            frame_idx += 1

    try:
        page.set_viewport_size({"width": css_w, "height": css_h})
        page.goto(shot.url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(shot.settle_ms)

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
                el = _read_live_element(loc)
                check_live_element_allowed(action, el)
                box = loc.bounding_box()
                if box:
                    target = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    for px, py in cursor_path(cur_pos, target, steps=8):
                        page.mouse.move(px, py)
                        snap(px, py)
                    cur_pos = target
                loc.click()
                page.wait_for_timeout(200)
                idx = snap(cur_pos[0], cur_pos[1], clicked=True)
                event_frames.append(idx)
                repeat_last(frames_for_ms(200, in_fps) - 1)
            elif action == "fill_then_clear":
                loc = page.locator(step["selector"]).first
                el = _read_live_element(loc)
                check_live_element_allowed(action, el)
                box = loc.bounding_box()
                if box:
                    target = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    for px, py in cursor_path(cur_pos, target, steps=8):
                        page.mouse.move(px, py)
                        snap(px, py)
                    cur_pos = target
                loc.fill(str(step.get("value") or ""))
                hold_ms = int(step.get("hold_ms", 600))
                page.wait_for_timeout(hold_ms)
                filled_idx = snap(cur_pos[0], cur_pos[1])
                event_frames.append(filled_idx)
                repeat_last(frames_for_ms(hold_ms, in_fps) - 1)
                loc.fill("")
                page.wait_for_timeout(150)
                cleared_idx = snap(cur_pos[0], cur_pos[1])
                event_frames.append(cleared_idx)
                repeat_last(frames_for_ms(150, in_fps) - 1)
            elif action == "scroll":
                page_h = page.evaluate("document.body.scrollHeight")
                y = max(0, int((page_h - css_h) * float(step.get("to_frac", 0.5))))
                page.evaluate(f"window.scrollTo(0, {y})")
                page.wait_for_timeout(250)
                snap(cur_pos[0], cur_pos[1])
                repeat_last(frames_for_ms(250, in_fps) - 1)
            elif action == "wait":
                wait_ms = int(step.get("ms", 500))
                page.wait_for_timeout(wait_ms)
                snap(cur_pos[0], cur_pos[1])
                repeat_last(frames_for_ms(wait_ms, in_fps) - 1)

        if frame_idx == 0:
            snap(cur_pos[0], cur_pos[1])

        pad = frames_to_pad_duration(frame_idx, shot.duration, in_fps)
        if pad > 0:
            repeat_last(pad)

        encode_cfr_mp4(frame_dir / "f_%04d.png", in_fps, clip_path, fmt=fmt, out_fps=FPS)
        kf_indices = select_contact_keyframes(frame_idx, event_frames, min_frames=6)
        keyframes: list[Path] = []
        for idx in kf_indices:
            src = frame_dir / f"f_{idx:04d}.png"
            if src.exists():
                dst = kf_dir / f"kf_{idx:04d}.png"
                shutil.copyfile(src, dst)
                keyframes.append(dst)
        return build_manifest_entry(shot, fmt, clip_path, keyframes, frame_count=frame_idx, in_fps=in_fps)
    except Exception:
        if clip_path.exists():
            clip_path.unlink(missing_ok=True)
        if kf_dir.exists():
            shutil.rmtree(kf_dir, ignore_errors=True)
        raise
    finally:
        if frame_dir.exists():
            shutil.rmtree(frame_dir, ignore_errors=True)


def launch_browser(pw):
    """Playwright headless shell, then full bundled Chromium, then installed Chrome where neither is downloaded.

    On Linux/Contabo, strips DBUS_SESSION_BUS_ADDRESS and passes --disable-dbus so headless Chromium
    never aborts on a dead session bus (SIGABRT dbus/bus.cc:1245).
    """
    last_missing: Exception | None = None
    extra_kw: dict[str, Any] = {}
    if sys.platform.startswith("linux"):
        extra_kw = {
            "args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-dbus"],
            "env": {k: v for k, v in os.environ.items() if k != "DBUS_SESSION_BUS_ADDRESS"},
        }
    for base in ({"headless": True}, {"headless": True, "channel": "chromium"}, {"headless": True, "channel": "chrome"}):
        kwargs = {**base, **extra_kw}
        try:
            return pw.chromium.launch(**kwargs)
        except TypeError:
            if not extra_kw:
                raise
            try:
                return pw.chromium.launch(**base)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                if "Executable doesn't exist" not in msg and "is not found" not in msg:
                    raise
                last_missing = exc
        except Exception as exc:  # noqa: BLE001 -- playwright's Error type is only importable when it is installed
            msg = str(exc)
            if "Executable doesn't exist" not in msg and "is not found" not in msg:
                raise
            last_missing = exc
    raise last_missing  # type: ignore[misc]


def cmd_run(args: argparse.Namespace) -> int:
    shots = load_capture_shots(Path(args.shots))
    selected_formats = resolve_formats(args.format) if args.format else None
    if args.dry_run:
        for s in shots:
            fmts = selected_formats or s.formats
            print(f"[{s.id}] url={strip_url_query(s.url)} formats={fmts} steps={len(s.steps)}")
        return 0

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    keyframes: list[Path] = []

    from playwright.sync_api import sync_playwright  # lazy: offline tests need no browser
    with sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            for s in shots:
                fmts = selected_formats or s.formats
                for fmt in fmts:
                    vp = VIEWPORTS[fmt]
                    css_w, css_h = vp["css"]
                    ctx = browser.new_context(
                        viewport={"width": css_w, "height": css_h},
                        device_scale_factor=vp["device_scale_factor"],
                        locale="th-TH",
                    )
                    page = ctx.new_page()
                    try:
                        entry = _execute_shot_on_page(page, s, out_dir, fmt)
                        results.append(entry)
                        keyframes.extend(Path(p) for p in entry["keyframes"])
                    except CensorTargetMissing as exc:
                        print(str(exc), file=sys.stderr)
                        return 2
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

    pack = sub.add_parser("pack", help="build unified capture_pack.v2 asset pack from plan.yaml")
    pack.add_argument("--plan", required=True)
    pack.add_argument("--out", required=True)
    pack.add_argument("--script", default=None)
    pack.add_argument("--dry-run", action="store_true")
    pack.set_defaults(func=cmd_pack)

    censor = sub.add_parser("censor", help="apply positional censor boxes and optional credit pill")
    censor.add_argument("--input", required=True)
    censor.add_argument("--out", required=True)
    censor.add_argument("--box", action="append", default=[], help="x,y,w,h (normalized 0..1 or pixels >1)")
    censor.add_argument("--mode", choices=["blur", "pixelate", "black"], default="blur")
    censor.add_argument("--credit-pill", default=None)
    censor.add_argument("--pack-dir", default=None)
    censor.add_argument("--line-id", default=None)
    censor.add_argument("--notes", default=None)
    censor.set_defaults(func=cmd_censor)

    archive = sub.add_parser("archive", help="upload asset pack to Drive with MD5 read-back verification")
    archive.add_argument("--pack-dir", required=True)
    archive.add_argument("--drive-parent", required=True)
    archive.add_argument("--subfolder", default=None)
    archive.add_argument("--clean-local", action="store_true")
    archive.set_defaults(func=cmd_archive)

    pull = sub.add_parser("pull", help="download asset pack items from Drive with MD5 verification")
    pull.add_argument("--manifest", required=True)
    pull.add_argument("--dest", required=True)
    pull.add_argument("--line-id", action="append", default=None)
    pull.set_defaults(func=cmd_pull)
    return ap


# ═══════════════════════════════════════════════════════════════════════════
# Unified Pre-Edit Asset Pack v2 (capture_pack.v2) — CEO #101
# ═══════════════════════════════════════════════════════════════════════════

PACK_SCHEMA_VERSION = "capture_pack.v2"
PACK_CONTACT_SHEET_NAME = "pack_contact_sheet.jpg"
PACK_MANIFEST_JSON_NAME = "manifest.json"
PACK_MANIFEST_YAML_NAME = "assets_pack.yaml"

CHOSEN_TYPES: tuple[str, ...] = (
    "screen_video",
    "real_photo",
    "news_clip",
    "chart_capture",
    "logo_icon",
    "none",
)
PACK_HINTS: tuple[str, ...] = ("recommended", "optional")
CREDIT_PILL_TYPES: tuple[str, ...] = ("news_clip", "real_photo")
VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".webm", ".mkv"})
IMAGE_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp"})
CENSOR_MODES: tuple[str, ...] = ("blur", "pixelate", "black")
_MD5_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_FOLDER_MIME = "application/vnd.google-apps.folder"
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")

PACK_TOP_KEYS: tuple[str, ...] = (
    "schema_version",
    "episode_id",
    "channel",
    "date_th",
    "script_sha256",
    "drive_folder_id",
    "contact_sheet",
    "items",
)
PACK_ITEM_KEYS: tuple[str, ...] = (
    "line_id",
    "sentence",
    "chosen_type",
    "hint",
    "file_path",
    "drive_id",
    "md5",
    "width",
    "height",
    "duration_s",
    "source_url",
    "source_name",
    "captured_at_utc",
    "credit_pill",
    "censored",
    "censor_notes",
    "focus_hint",
)

COOKIE_BANNER_CLEANUP_JS = """() => {
  const styleId = '__mx_capture_cleanup_style';
  if (!document.getElementById(styleId)) {
    const style = document.createElement('style');
    style.id = styleId;
    style.textContent = [
      '#onetrust-banner-sdk',
      '#onetrust-consent-sdk',
      '.qc-cmp2-container',
      '[id*="cookie" i][class*="banner" i]',
      '[id*="cookie" i][class*="consent" i]',
      '[class*="cookie-banner" i]',
      '[class*="cookie-consent" i]',
      '[class*="consent" i][role="dialog"]',
      '[id*="consent" i][role="dialog"]',
      '[aria-label*="cookie" i][role="dialog"]',
      '[class*="ad-banner" i]',
      '[class*="sticky-ad" i]',
      '[data-testid*="cookie" i]',
    ].join(', ') + ' { display: none !important; visibility: hidden !important; pointer-events: none !important; }';
    (document.head || document.documentElement).appendChild(style);
  }
  const vh = window.innerHeight || 0;
  for (const el of document.querySelectorAll('div, section, aside')) {
    const st = window.getComputedStyle(el);
    if (st.position !== 'fixed' && st.position !== 'sticky') continue;
    if (el.closest('header, nav')) continue;
    const r = el.getBoundingClientRect();
    if (vh > 0 && r.height > 0 && r.height <= vh * 0.28 && r.bottom >= vh - 8 && r.top >= vh * 0.55) {
      const txt = (el.innerText || '').toLowerCase();
      if (/(cookie|consent|privacy|accept all|manage preferences|advertisement|sponsored|โฆษณา|คุกกี้)/.test(txt)) {
        el.style.setProperty('display', 'none', 'important');
      }
    }
  }
}"""


class PackDriveClient(Protocol):
    def list_children(self, parent_id: str) -> list[dict[str, Any]]: ...
    def create_folder(self, parent_id: str, name: str) -> str: ...
    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict[str, Any]: ...
    def get_file_meta(self, file_id: str) -> dict[str, Any]: ...
    def download_file(self, file_id: str, dest: Path) -> None: ...


class _IlagRestDriveAdapter:
    """Lazy wrapper around scripts/gdrive-bridge/ilag_rest.py for live Drive archive/pull."""

    def __init__(self) -> None:
        bridge_dir = Path(__file__).resolve().parent.parent / "scripts" / "gdrive-bridge"
        for env_candidate in (
            os.environ.get("MOONIEX_CLAUDEFLOW_ENV", ""),
            "/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow/.env",
            "/Users/gob/MoonieXHQ/Projects/MoonieX/ClaudeFlow/.env",
        ):
            if env_candidate and Path(env_candidate).exists():
                os.environ.setdefault("MOONIEX_CLAUDEFLOW_ENV", env_candidate)
                break
        if str(bridge_dir) not in sys.path:
            sys.path.insert(0, str(bridge_dir))
        import ilag_rest  # noqa: PLC0415

        self._rest = ilag_rest

    def list_children(self, parent_id: str) -> list[dict[str, Any]]:
        return self._rest.ls(parent_id)

    def create_folder(self, parent_id: str, name: str) -> str:
        fid, _ = self._rest.mkfolder(parent_id, name)
        return fid

    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict[str, Any]:
        info, _ = self._rest.upload_stream(str(local_path), name, parent_id)
        return info

    def get_file_meta(self, file_id: str) -> dict[str, Any]:
        return self._rest.s.api(
            f"{self._rest.s.DRIVE_FILES}/{file_id}",
            params={"fields": "id,name,mimeType,size,md5Checksum"},
        )

    def download_file(self, file_id: str, dest: Path) -> None:
        req = urllib.request.Request(
            f"{self._rest.s.DRIVE_FILES}/{file_id}?alt=media",
            headers={"Authorization": "Bearer " + self._rest.s.access_token()},
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(req, timeout=300) as resp, dest.open("wb") as out:
            shutil.copyfileobj(resp, out, length=1024 * 1024)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_filename_segment(raw: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", str(raw or "").strip()).strip("_.")
    return cleaned or "item"


def file_md5(path: Path) -> str:
    """Return lowercase 32-hex MD5 digest of a local file."""
    h = hashlib.md5()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def sanitize_source_url(
    url: str | None,
    keep_query_keys: list[str] | tuple[str, ...] | None = None,
) -> str | None:
    """Strip query string/fragment unless explicit keep_query_keys are allow-listed."""
    if url is None or str(url).strip() == "":
        return None
    raw = str(url).strip()
    if not keep_query_keys:
        return strip_url_query(raw)
    try:
        parts = urlsplit(raw)
    except ValueError:
        return strip_url_query(raw)
    allow = {str(k) for k in keep_query_keys}
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if k in allow]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), ""))


def coerce_credit_pill(chosen_type: str, credit_pill: str | None) -> str | None:
    """Hard rule: credit pills are allowed ONLY on news_clip and real_photo."""
    if chosen_type not in CREDIT_PILL_TYPES:
        return None
    if credit_pill is None:
        return None
    text = str(credit_pill).strip()
    return text or None


def normalize_pack_item(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one manifest item dict to the exact capture_pack.v2 schema."""
    if not isinstance(raw, dict):
        raise ValueError("pack item must be a mapping")
    line_id = str(raw.get("line_id") or "").strip()
    if not line_id:
        raise ValueError("pack item missing line_id")
    chosen_type = str(raw.get("chosen_type") or "").strip()
    if chosen_type not in CHOSEN_TYPES:
        raise ValueError(f"invalid chosen_type {chosen_type!r} (allowed: {CHOSEN_TYPES})")
    hint = str(raw.get("hint") if raw.get("hint") is not None else "optional").strip()
    if hint not in PACK_HINTS:
        raise ValueError(f"invalid hint {hint!r} (allowed: {PACK_HINTS})")

    md5_val = raw.get("md5")
    if md5_val is not None:
        md5_val = str(md5_val).strip().lower()
        if not _MD5_HEX_RE.fullmatch(md5_val):
            raise ValueError(f"invalid md5 for {line_id}: {md5_val!r}")

    file_path = raw.get("file_path")
    duration_s = raw.get("duration_s")
    width = raw.get("width")
    height = raw.get("height")
    if chosen_type == "none":
        file_path = None
        md5_val = None
        duration_s = None
        width = None
        height = None
    else:
        file_path = str(file_path).replace("\\", "/") if file_path is not None else None
        width = int(width) if width is not None else None
        height = int(height) if height is not None else None
        duration_s = round(float(duration_s), 3) if duration_s is not None else None

    keep_keys = raw.get("keep_query_keys")
    source_url = sanitize_source_url(raw.get("source_url"), keep_keys)
    source_name = str(raw["source_name"]).strip() if raw.get("source_name") else None
    captured_at_utc = str(raw["captured_at_utc"]).strip() if raw.get("captured_at_utc") else None
    censor_notes = str(raw["censor_notes"]).strip() if raw.get("censor_notes") else None
    focus_hint = str(raw["focus_hint"]).strip() if raw.get("focus_hint") else None
    drive_id = str(raw["drive_id"]).strip() if raw.get("drive_id") else None

    return {
        "line_id": line_id,
        "sentence": str(raw.get("sentence") or ""),
        "chosen_type": chosen_type,
        "hint": hint,
        "file_path": file_path,
        "drive_id": drive_id,
        "md5": md5_val,
        "width": width,
        "height": height,
        "duration_s": duration_s,
        "source_url": source_url,
        "source_name": source_name,
        "captured_at_utc": captured_at_utc,
        "credit_pill": coerce_credit_pill(chosen_type, raw.get("credit_pill")),
        "censored": bool(raw.get("censored", False)),
        "censor_notes": censor_notes,
        "focus_hint": focus_hint,
    }


def compute_script_sha256(script_path: Path | None, items: list[dict[str, Any]]) -> str:
    """SHA-256 of --script bytes when given, else SHA-256 of joined line_id:sentence lines."""
    if script_path is not None:
        return hashlib.sha256(Path(script_path).read_bytes()).hexdigest()
    joined = "\n".join(f"{it['line_id']}:{it['sentence']}" for it in items)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def build_pack_manifest(
    *,
    episode_id: str,
    channel: str,
    date_th: str,
    items: list[dict[str, Any]],
    script_sha256: str | None = None,
    drive_folder_id: str | None = None,
    contact_sheet: str = PACK_CONTACT_SHEET_NAME,
) -> dict[str, Any]:
    norm_items = [normalize_pack_item(it) for it in items]
    manifest = {
        "schema_version": PACK_SCHEMA_VERSION,
        "episode_id": str(episode_id).strip(),
        "channel": str(channel).strip(),
        "date_th": str(date_th).strip(),
        "script_sha256": script_sha256 if script_sha256 is not None else compute_script_sha256(None, norm_items),
        "drive_folder_id": str(drive_folder_id).strip() if drive_folder_id else None,
        "contact_sheet": str(contact_sheet or PACK_CONTACT_SHEET_NAME),
        "items": norm_items,
    }
    validate_pack_manifest(manifest)
    return manifest


def validate_pack_manifest(manifest: dict[str, Any]) -> None:
    """Validate a capture_pack.v2 manifest mapping."""
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a mapping")
    if manifest.get("schema_version") != PACK_SCHEMA_VERSION:
        raise ValueError(f"unsupported schema_version: {manifest.get('schema_version')!r}")
    for k in PACK_TOP_KEYS:
        if k not in manifest:
            raise ValueError(f"manifest missing top-level key: {k!r}")
    if not str(manifest.get("episode_id") or "").strip():
        raise ValueError("manifest episode_id must be non-empty")
    if not str(manifest.get("channel") or "").strip():
        raise ValueError("manifest channel must be non-empty")
    if not isinstance(manifest.get("items"), list):
        raise ValueError("manifest items must be a list")
    for it in manifest["items"]:
        if not isinstance(it, dict):
            raise ValueError("each manifest item must be a mapping")
        for k in PACK_ITEM_KEYS:
            if k not in it:
                raise ValueError(f"manifest item missing key: {k!r}")
        if it["chosen_type"] not in CHOSEN_TYPES:
            raise ValueError(f"invalid chosen_type: {it['chosen_type']!r}")
        if it["hint"] not in PACK_HINTS:
            raise ValueError(f"invalid hint: {it['hint']!r}")
        if it["chosen_type"] not in CREDIT_PILL_TYPES and it["credit_pill"] is not None:
            raise ValueError(f"credit_pill forbidden for chosen_type={it['chosen_type']!r}")
        if it["md5"] is not None and not _MD5_HEX_RE.fullmatch(str(it["md5"])):
            raise ValueError(f"invalid md5 hex: {it['md5']!r}")


def write_pack_manifests(pack_dir: Path, manifest: dict[str, Any]) -> tuple[Path, Path]:
    """Atomically write both manifest.json and assets_pack.yaml into pack_dir."""
    validate_pack_manifest(manifest)
    pack_dir = Path(pack_dir)
    json_path = pack_dir / PACK_MANIFEST_JSON_NAME
    yaml_path = pack_dir / PACK_MANIFEST_YAML_NAME
    _atomic_write_text(json_path, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    _atomic_write_text(yaml_path, yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False))
    return json_path, yaml_path


def load_pack_manifest(path: Path) -> dict[str, Any]:
    """Load and validate manifest.json or assets_pack.yaml."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    data = yaml.safe_load(text) if p.suffix.lower() in (".yaml", ".yml") else json.loads(text)
    validate_pack_manifest(data)
    return data


def _load_pack_manifest_from_dir(pack_dir: Path) -> dict[str, Any]:
    p_dir = Path(pack_dir)
    json_p = p_dir / PACK_MANIFEST_JSON_NAME
    if json_p.is_file():
        return load_pack_manifest(json_p)
    yaml_p = p_dir / PACK_MANIFEST_YAML_NAME
    if yaml_p.is_file():
        return load_pack_manifest(yaml_p)
    raise FileNotFoundError(f"no {PACK_MANIFEST_JSON_NAME} or {PACK_MANIFEST_YAML_NAME} in {p_dir}")


def probe_media(path: Path) -> tuple[int | None, int | None, float | None]:
    """Return (width, height, duration_s) for an image or video file."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-show_entries", "format=duration",
                "-of", "json",
                str(p),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        info = json.loads(res.stdout or "{}")
        streams = info.get("streams") or []
        w = int(streams[0]["width"]) if streams and streams[0].get("width") is not None else None
        h = int(streams[0]["height"]) if streams and streams[0].get("height") is not None else None
        dur_raw = (info.get("format") or {}).get("duration")
        dur = round(float(dur_raw), 3) if dur_raw not in (None, "", "N/A") else None
        return w, h, dur
    with Image.open(p) as im:
        return int(im.width), int(im.height), None


def _has_audio_stream(video_path: Path) -> bool:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_type",
            "-of", "csv=p=0",
            str(video_path),
        ],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and bool(res.stdout.strip())


def _is_public_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_https_url(
    url: str,
    *,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
) -> tuple[str, list[str]]:
    """Refuse non-https URLs, embedded credentials, and loopback/private/link-local/IPv6-local IPs."""
    parts = urlsplit(str(url or "").strip())
    if parts.scheme.lower() != "https":
        raise ValueError(f"refused non-https image_url scheme: {parts.scheme!r}")
    if parts.username or parts.password:
        raise ValueError("refused image_url with embedded credentials")
    host = (parts.hostname or "").strip()
    if not host:
        raise ValueError("refused image_url with empty hostname")
    port = parts.port or 443

    # Direct IP literal check before DNS lookup
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not _is_public_ip(host):
            raise ValueError(f"refused non-public image_url IP: {host}")
        return url, [host]

    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"failed to resolve image_url host {host!r}: {exc}") from exc
    if not infos:
        raise ValueError(f"image_url host resolved to no addresses: {host!r}")
    resolved_ips: list[str] = []
    for info in infos:
        ip_str = str(info[4][0])
        if not _is_public_ip(ip_str):
            raise ValueError(f"refused non-public resolved IP for {host!r}: {ip_str}")
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)
    return url, resolved_ips


def download_public_image(
    url: str,
    out_path: Path,
    *,
    max_bytes: int = 20 * 1024 * 1024,
    timeout: float = 20.0,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    opener: Any = None,
) -> Path:
    """Download a public HTTPS image with SSRF checks and PIL magic-byte verification."""
    validate_public_https_url(url, resolver=resolver)

    class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            validate_public_https_url(newurl, resolver=resolver)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    op = opener if opener is not None else urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(url, headers={"User-Agent": "MoonieX-CaptureOperator/2.0"})
    with op.open(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"downloaded image exceeds max_bytes ({max_bytes})")
    try:
        with Image.open(BytesIO(data)) as im:
            im.verify()
    except Exception as exc:
        raise ValueError(f"downloaded bytes are not a valid image: {exc}") from exc

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".tmp", dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def parse_censor_box_arg(raw: str | list[float | int] | tuple[float | int, ...]) -> tuple[float, float, float, float]:
    """Parse 'x,y,w,h' string or 4-sequence into validated floats (w > 0, h > 0)."""
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
    else:
        parts = list(raw)
    if len(parts) != 4:
        raise ValueError(f"censor box must have 4 values (x,y,w,h), got: {raw!r}")
    x, y, w, h = (float(p) for p in parts)
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        raise ValueError(f"censor box contains non-finite value: {raw!r}")
    if w <= 0 or h <= 0:
        raise ValueError(f"censor box width/height must be > 0, got: {raw!r}")
    return (x, y, w, h)


def resolve_box_to_pixels(
    box: tuple[float, float, float, float],
    img_w: int,
    img_h: int,
) -> tuple[int, int, int, int]:
    """Convert normalized (0..1) or pixel (>1) (x, y, w, h) box to clamped (l, t, r, b) pixels."""
    x, y, w, h = box
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        raise ValueError(f"non-finite censor box: {box!r}")
    if w <= 0 or h <= 0:
        raise ValueError(f"censor box width/height must be > 0, got: {box!r}")
    if img_w <= 0 or img_h <= 0:
        raise ValueError(f"invalid target dimensions: {img_w}x{img_h}")

    if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0:
        left = round(x * img_w)
        top = round(y * img_h)
        right = round((x + w) * img_w)
        bottom = round((y + h) * img_h)
    else:
        left = round(x)
        top = round(y)
        right = round(x + w)
        bottom = round(y + h)

    clamped = br.clamp_box((left, top, right, bottom), img_w, img_h)
    if clamped is None:
        raise ValueError(f"censor box lies outside frame {img_w}x{img_h}: {box!r}")
    return clamped


def _load_ui_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in (
        "/usr/share/fonts/truetype/noto/NotoSansThai-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_credit_pill_rgba(text: str, frame_w: int) -> Image.Image:
    """Render a clean dark translucent credit pill as an RGBA image."""
    label = str(text or "").strip()
    font_size = max(14, min(28, round(frame_w * 0.024)))
    font = _load_ui_font(font_size)
    probe = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    d = ImageDraw.Draw(probe)
    bbox = d.textbbox((0, 0), label, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x = max(10, font_size // 2)
    pad_y = max(6, font_size // 3)
    pill_w = tw + pad_x * 2
    pill_h = th + pad_y * 2
    pill = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(pill)
    draw.rounded_rectangle(
        (0, 0, pill_w - 1, pill_h - 1),
        radius=pill_h // 2,
        fill=(12, 14, 18, 215),
        outline=(255, 255, 255, 90),
        width=1,
    )
    draw.text((pad_x - bbox[0], pad_y - bbox[1]), label, font=font, fill=(255, 255, 255, 245))
    return pill


def apply_censor_to_image(
    img: Image.Image,
    pixel_boxes: list[tuple[int, int, int, int]],
    *,
    mode: str = "blur",
    credit_pill: str | None = None,
) -> Image.Image:
    """Apply blur/pixelate/black mask boxes and optional credit pill onto a copy of img."""
    if mode not in CENSOR_MODES:
        raise ValueError(f"unsupported censor mode {mode!r} (expected one of {CENSOR_MODES})")
    out = img.copy().convert("RGB")
    draw = ImageDraw.Draw(out)
    for box in pixel_boxes:
        left, top, right, bottom = box
        if right <= left or bottom <= top:
            raise ValueError(f"invalid pixel censor box: {box!r}")
        if mode == "blur":
            region = out.crop((left, top, right, bottom)).filter(ImageFilter.GaussianBlur(radius=24))
            out.paste(region, (left, top))
        elif mode == "pixelate":
            out = br.pixelate_region(out, (left, top, right, bottom), block=18)
            draw = ImageDraw.Draw(out)
        else:
            draw.rectangle((left, top, right, bottom), fill=(10, 10, 14))

    if credit_pill and str(credit_pill).strip():
        pill = render_credit_pill_rgba(str(credit_pill).strip(), out.width)
        margin = max(12, round(min(out.width, out.height) * 0.03))
        rgba = out.convert("RGBA")
        rgba.alpha_composite(pill, dest=(margin, max(margin, out.height - pill.height - margin)))
        out = rgba.convert("RGB")
    return out


def build_video_censor_filtergraph(
    pixel_boxes: list[tuple[int, int, int, int]],
    *,
    mode: str = "blur",
    credit_pill_input_idx: int | None = None,
    frame_w: int = 1080,
    frame_h: int = 1920,
) -> tuple[str, str]:
    """Return (filter_complex, final_video_label) for deterministic video censoring."""
    if mode not in CENSOR_MODES:
        raise ValueError(f"unsupported censor mode {mode!r} (expected one of {CENSOR_MODES})")
    parts: list[str] = []
    cur = "0:v"
    for idx, (left, top, right, bottom) in enumerate(pixel_boxes):
        w, h = right - left, bottom - top
        if w <= 0 or h <= 0:
            raise ValueError(f"invalid pixel censor box: {(left, top, right, bottom)!r}")
        nxt = f"v{idx}"
        if mode == "black":
            parts.append(f"[{cur}]drawbox=x={left}:y={top}:w={w}:h={h}:color=0x0a0a0e@1:t=fill[{nxt}]")
        elif mode == "blur":
            r = max(1, min(24, w // 4, h // 4))
            parts.append(
                f"[{cur}]split[base{idx}][tmp{idx}];"
                f"[tmp{idx}]crop={w}:{h}:{left}:{top},boxblur=luma_radius={r}:luma_power=2:chroma_radius={r}:chroma_power=2[b{idx}];"
                f"[base{idx}][b{idx}]overlay={left}:{top}[{nxt}]"
            )
        else:
            sw = max(1, w // 18)
            sh = max(1, h // 18)
            parts.append(
                f"[{cur}]split[base{idx}][tmp{idx}];"
                f"[tmp{idx}]crop={w}:{h}:{left}:{top},scale={sw}:{sh}:flags=neighbor,scale={w}:{h}:flags=neighbor[b{idx}];"
                f"[base{idx}][b{idx}]overlay={left}:{top}[{nxt}]"
            )
        cur = nxt

    if credit_pill_input_idx is not None:
        margin = max(12, round(min(frame_w, frame_h) * 0.03))
        nxt = "v_pill"
        parts.append(f"[{cur}][{credit_pill_input_idx}:v]overlay=x={margin}:y=H-h-{margin}[{nxt}]")
        cur = nxt

    if not parts:
        parts.append(f"[{cur}]null[v_out]")
        cur = "v_out"
    return ";".join(parts), f"[{cur}]"


def censor_media_file(
    input_path: Path,
    out_path: Path,
    boxes: list[tuple[float, float, float, float]],
    *,
    mode: str = "blur",
    credit_pill: str | None = None,
) -> dict[str, Any]:
    """Fail-closed positional censor (+ optional credit pill) for still images and MP4 videos."""
    if mode not in CENSOR_MODES:
        raise ValueError(f"unsupported censor mode {mode!r} (expected one of {CENSOR_MODES})")
    in_p = Path(input_path)
    out_p = Path(out_path)
    if not in_p.is_file():
        raise FileNotFoundError(f"input file not found: {in_p}")
    # Validate box syntax/positive dimensions before touching output
    validated_boxes = [parse_censor_box_arg(b) for b in boxes]
    w, h, _ = probe_media(in_p)
    if not w or not h:
        raise ValueError(f"could not determine dimensions of {in_p}")
    pixel_boxes = [resolve_box_to_pixels(b, w, h) for b in validated_boxes]
    pill_text = str(credit_pill).strip() if credit_pill and str(credit_pill).strip() else None

    out_p.parent.mkdir(parents=True, exist_ok=True)
    ext = in_p.suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        has_audio = _has_audio_stream(in_p)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{out_p.stem}.", suffix=out_p.suffix or ".mp4", dir=str(out_p.parent))
        os.close(fd)
        tmp_out = Path(tmp_name)
        pill_path: Path | None = None
        try:
            cmd = ["ffmpeg", "-y", "-i", str(in_p)]
            pill_idx: int | None = None
            if pill_text:
                pill_img = render_credit_pill_rgba(pill_text, w)
                pfd, pill_tmp = tempfile.mkstemp(prefix=".credit_pill.", suffix=".png", dir=str(out_p.parent))
                os.close(pfd)
                pill_path = Path(pill_tmp)
                pill_img.save(pill_path)
                cmd.extend(["-i", str(pill_path)])
                pill_idx = 1

            fc, vlabel = build_video_censor_filtergraph(
                pixel_boxes,
                mode=mode,
                credit_pill_input_idx=pill_idx,
                frame_w=w,
                frame_h=h,
            )
            cmd.extend(["-filter_complex", fc, "-map", vlabel])
            if has_audio:
                cmd.extend(["-map", "0:a:0", "-c:a", "copy"])
            else:
                cmd.append("-an")
            cmd.extend([
                "-fps_mode", "cfr",
                "-r", str(FPS),
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-crf", "20",
                "-movflags", "+faststart",
                str(tmp_out),
            ])
            subprocess.run(cmd, check=True, capture_output=True)
            os.replace(tmp_out, out_p)
        except Exception:
            tmp_out.unlink(missing_ok=True)
            raise
        finally:
            if pill_path is not None:
                pill_path.unlink(missing_ok=True)
    else:
        with Image.open(in_p) as im:
            censored = apply_censor_to_image(im, pixel_boxes, mode=mode, credit_pill=pill_text)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{out_p.stem}.", suffix=out_p.suffix or ".png", dir=str(out_p.parent))
        os.close(fd)
        tmp_out = Path(tmp_name)
        try:
            save_fmt = "JPEG" if out_p.suffix.lower() in (".jpg", ".jpeg") else None
            if save_fmt == "JPEG":
                censored.convert("RGB").save(tmp_out, format="JPEG", quality=92)
            else:
                censored.save(tmp_out)
            os.replace(tmp_out, out_p)
        except Exception:
            tmp_out.unlink(missing_ok=True)
            raise

    out_w, out_h, out_dur = probe_media(out_p)
    return {
        "file_path": str(out_p),
        "md5": file_md5(out_p),
        "width": out_w,
        "height": out_h,
        "duration_s": out_dur,
        "boxes_px": pixel_boxes,
        "mode": mode,
        "credit_pill": pill_text,
    }


def _extract_video_thumb(video_path: Path, dur_s: float | None) -> Image.Image:
    seek_s = 0.0
    if dur_s and dur_s > 0.2:
        seek_s = min(0.5, dur_s / 2.0)
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
        tmp_jpg = Path(tf.name)
    try:
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-ss", f"{seek_s:.3f}",
                "-i", str(video_path),
                "-frames:v", "1",
                "-q:v", "3",
                str(tmp_jpg),
            ],
            check=True,
            capture_output=True,
        )
        with Image.open(tmp_jpg) as im:
            return im.convert("RGB")
    finally:
        tmp_jpg.unlink(missing_ok=True)


def build_pack_contact_sheet(
    pack_dir: Path,
    manifest: dict[str, Any],
    out_path: Path | None = None,
    *,
    cols: int = 3,
    thumb_size: tuple[int, int] = (320, 420),
) -> Path:
    """Generate annotated pack_contact_sheet.jpg for fast 5-second CMO/Editor scan."""
    p_dir = Path(pack_dir)
    dest = Path(out_path) if out_path is not None else p_dir / str(manifest.get("contact_sheet") or PACK_CONTACT_SHEET_NAME)
    dest.parent.mkdir(parents=True, exist_ok=True)

    rows_data: list[tuple[dict[str, Any], Path]] = []
    for it in manifest.get("items") or []:
        if it.get("chosen_type") == "none" or not it.get("file_path"):
            continue
        fp = p_dir / str(it["file_path"])
        if fp.is_file():
            rows_data.append((it, fp))

    tw, th = int(thumb_size[0]), int(thumb_size[1])
    header_h = 44
    pad = 14
    font = _load_ui_font(13)

    if not rows_data:
        canvas = Image.new("RGB", (640, 180), (24, 24, 28))
        draw = ImageDraw.Draw(canvas)
        draw.text((24, 72), f"{manifest.get('episode_id', '')} | No media items (0)", font=_load_ui_font(20), fill=(220, 224, 232))
        canvas.save(dest, format="JPEG", quality=90)
        return dest

    c = max(1, min(int(cols), len(rows_data)))
    num_rows = math.ceil(len(rows_data) / c)
    sheet_w = c * tw + (c + 1) * pad
    sheet_h = num_rows * (th + header_h) + (num_rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (20, 22, 26))
    draw = ImageDraw.Draw(sheet)

    for idx, (it, fp) in enumerate(rows_data):
        r, col = divmod(idx, c)
        x = pad + col * (tw + pad)
        y = pad + r * (th + header_h + pad)
        draw.rectangle((x, y, x + tw, y + header_h), fill=(36, 40, 48))

        w_val = it.get("width") or "?"
        h_val = it.get("height") or "?"
        parts = [
            str(it.get("line_id") or ""),
            str(it.get("chosen_type") or ""),
            str(it.get("hint") or "optional"),
            f"{w_val}x{h_val}",
        ]
        if it.get("duration_s") is not None:
            parts.append(f"{it['duration_s']:.1f}s")
        if it.get("censored"):
            parts.append("CENSORED")
        line1 = " | ".join(parts[:3])
        line2 = " | ".join(parts[3:])
        draw.text((x + 8, y + 6), line1, font=font, fill=(245, 247, 250))
        draw.text((x + 8, y + 23), line2, font=font, fill=(255, 206, 90) if it.get("censored") else (175, 185, 200))

        draw.rectangle((x, y + header_h, x + tw, y + header_h + th), fill=(12, 12, 14))
        try:
            if fp.suffix.lower() in VIDEO_EXTENSIONS:
                thumb = _extract_video_thumb(fp, it.get("duration_s"))
            else:
                with Image.open(fp) as im:
                    thumb = im.convert("RGB")
            thumb.thumbnail((tw, th), Image.LANCZOS)
            ox = x + (tw - thumb.width) // 2
            oy = y + header_h + (th - thumb.height) // 2
            sheet.paste(thumb, (ox, oy))
        except Exception as exc:
            draw.text((x + 12, y + header_h + 24), f"ERR: {str(exc)[:30]}", font=font, fill=(255, 100, 100))

    sheet.save(dest, format="JPEG", quality=90)
    return dest


def _capture_web_item(raw: dict[str, Any], out_path: Path, line_id: str, chosen_type: str) -> Path:
    """Capture a 9:16 Playwright web screenshot or video with cookie/ad banner cleanup."""
    from playwright.sync_api import sync_playwright  # lazy: offline tests need no browser

    strip_banners = bool(raw.get("strip_cookie_banners", True))
    url = str(raw["url"])
    steps = list(raw.get("steps") or [])
    for step in steps:
        check_step_allowed(step)
    is_video = chosen_type == "screen_video" or bool(steps) or raw.get("duration") is not None
    settle_ms = int(raw.get("settle_ms", 600))
    scroll_to_frac = raw.get("scroll_to_frac")

    vp = VIEWPORTS["vertical"]
    css_w, css_h = vp["css"]
    out_w, out_h = vp["output"]

    with tempfile.TemporaryDirectory(prefix="cap_pack_") as td:
        tmp_dir = Path(td)
        with sync_playwright() as pw:
            browser = launch_browser(pw)
            try:
                ctx = browser.new_context(
                    viewport={"width": css_w, "height": css_h},
                    device_scale_factor=vp["device_scale_factor"],
                    locale="th-TH",
                )
                page = ctx.new_page()
                try:
                    if strip_banners:
                        page.add_init_script(f"({COOKIE_BANNER_CLEANUP_JS})()")
                    if is_video:
                        shot = CaptureShot(
                            id=_safe_filename_segment(line_id),
                            url=url,
                            formats=["vertical"],
                            duration=float(raw.get("duration", 3.0)),
                            steps=steps,
                            settle_ms=settle_ms,
                        )
                        entry = _execute_shot_on_page(page, shot, tmp_dir, "vertical")
                        out_path = out_path.with_suffix(".mp4")
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(entry["clip"], out_path)
                        return out_path

                    page.set_viewport_size({"width": css_w, "height": css_h})
                    page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(settle_ms)
                    if strip_banners:
                        page.evaluate(COOKIE_BANNER_CLEANUP_JS)
                        page.wait_for_timeout(150)
                    if scroll_to_frac is not None:
                        page_h = page.evaluate("document.body.scrollHeight")
                        y = max(0, int((page_h - css_h) * float(scroll_to_frac)))
                        page.evaluate(f"window.scrollTo(0, {y})")
                        page.wait_for_timeout(200)
                    png = page.screenshot(type="png")
                    with Image.open(BytesIO(png)) as im:
                        img = im.convert("RGB")
                        if img.size != (out_w, out_h):
                            img = img.resize((out_w, out_h), Image.LANCZOS)
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        if out_path.suffix.lower() in (".jpg", ".jpeg"):
                            img.save(out_path, format="JPEG", quality=92)
                        else:
                            img.save(out_path)
                    return out_path
                finally:
                    ctx.close()
            finally:
                browser.close()


def pack_episode(
    plan_path: Path,
    out_dir: Path,
    *,
    script_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build a unified capture_pack.v2 directory from plan.yaml."""
    plan = yaml.safe_load(Path(plan_path).read_text(encoding="utf-8"))
    if not isinstance(plan, dict) or not isinstance(plan.get("items"), list):
        raise ValueError("plan.yaml must be a mapping with an 'items' list")

    episode_id = str(plan.get("episode_id") or "").strip()
    channel = str(plan.get("channel") or "").strip()
    date_th = str(plan.get("date_th") or datetime.now(TH_TZ).strftime("%Y-%m-%d")).strip()
    if not episode_id or not channel:
        raise ValueError("plan.yaml requires non-empty episode_id and channel")

    pack_dir = Path(out_dir)
    items_dir = pack_dir / "items"
    built_items: list[dict[str, Any]] = []

    if dry_run:
        for raw in plan["items"]:
            norm = normalize_pack_item({**raw, "md5": None, "file_path": None})
            built_items.append(norm)
        return build_pack_manifest(
            episode_id=episode_id,
            channel=channel,
            date_th=date_th,
            items=built_items,
            script_sha256=compute_script_sha256(script_path, built_items),
        )

    pack_dir.mkdir(parents=True, exist_ok=True)
    items_dir.mkdir(parents=True, exist_ok=True)

    for raw in plan["items"]:
        if not isinstance(raw, dict):
            raise ValueError("each plan item must be a mapping")
        line_id = str(raw.get("line_id") or "").strip()
        chosen_type = str(raw.get("chosen_type") or "").strip()
        if chosen_type not in CHOSEN_TYPES:
            raise ValueError(f"invalid chosen_type {chosen_type!r} (allowed: {CHOSEN_TYPES})")
        hint = str(raw.get("hint") if raw.get("hint") is not None else "optional").strip()
        if hint not in PACK_HINTS:
            raise ValueError(f"invalid hint {hint!r} (allowed: {PACK_HINTS})")
        pill = coerce_credit_pill(chosen_type, raw.get("credit_pill"))
        keep_keys = raw.get("keep_query_keys")
        source_url = sanitize_source_url(raw.get("source_url") or raw.get("url") or raw.get("image_url"), keep_keys)
        censor_boxes = [parse_censor_box_arg(b) for b in (raw.get("censor_boxes") or [])]
        censor_mode = str(raw.get("censor_mode") or "blur").strip()
        censor_notes = str(raw["censor_notes"]).strip() if raw.get("censor_notes") else None
        censored = bool(raw.get("censored", False))

        if chosen_type == "none":
            built_items.append(normalize_pack_item({
                "line_id": line_id,
                "sentence": raw.get("sentence") or "",
                "chosen_type": "none",
                "hint": hint,
                "source_url": source_url,
                "source_name": raw.get("source_name"),
                "focus_hint": raw.get("focus_hint"),
            }))
            continue

        safe_stem = f"{_safe_filename_segment(line_id)}_{chosen_type}"
        target_path: Path | None = None
        if raw.get("local_file"):
            src = Path(raw["local_file"])
            if not src.is_file():
                raise FileNotFoundError(f"local_file not found for {line_id}: {src}")
            ext = src.suffix.lower() or (".mp4" if chosen_type == "screen_video" else ".png")
            target_path = items_dir / f"{safe_stem}{ext}"
            shutil.copyfile(src, target_path)
        elif raw.get("image_url"):
            ext = Path(urlsplit(str(raw["image_url"])).path).suffix.lower()
            if ext not in IMAGE_EXTENSIONS:
                ext = ".jpg"
            target_path = items_dir / f"{safe_stem}{ext}"
            download_public_image(str(raw["image_url"]), target_path)
        elif raw.get("url"):
            is_vid = chosen_type == "screen_video" or bool(raw.get("steps")) or raw.get("duration") is not None
            ext = ".mp4" if is_vid else ".png"
            target_path = _capture_web_item(raw, items_dir / f"{safe_stem}{ext}", line_id, chosen_type)
        else:
            raise ValueError(f"plan item {line_id} ({chosen_type}) needs local_file, image_url, or url")

        if censor_boxes or pill:
            censor_media_file(target_path, target_path, censor_boxes, mode=censor_mode, credit_pill=pill)
            if censor_boxes:
                censored = True

        w, h, dur = probe_media(target_path)
        digest = file_md5(target_path)
        rel_path = target_path.relative_to(pack_dir).as_posix()
        built_items.append(normalize_pack_item({
            "line_id": line_id,
            "sentence": raw.get("sentence") or "",
            "chosen_type": chosen_type,
            "hint": hint,
            "file_path": rel_path,
            "drive_id": raw.get("drive_id"),
            "md5": digest,
            "width": w,
            "height": h,
            "duration_s": dur,
            "source_url": source_url,
            "source_name": raw.get("source_name"),
            "captured_at_utc": _utc_now_iso(),
            "credit_pill": pill,
            "censored": censored,
            "censor_notes": censor_notes,
            "focus_hint": raw.get("focus_hint"),
        }))

    manifest = build_pack_manifest(
        episode_id=episode_id,
        channel=channel,
        date_th=date_th,
        items=built_items,
        script_sha256=compute_script_sha256(script_path, built_items),
    )
    write_pack_manifests(pack_dir, manifest)
    build_pack_contact_sheet(pack_dir, manifest)
    return manifest


def _find_or_create_folder(drive: PackDriveClient, parent_id: str, name: str) -> str:
    for item in drive.list_children(parent_id):
        if item.get("mimeType") == _FOLDER_MIME and item.get("name") == name:
            return str(item["id"])
    return str(drive.create_folder(parent_id, name))


def _upload_and_verify_md5(drive: PackDriveClient, local_path: Path, name: str, parent_id: str) -> str:
    local_md5 = file_md5(local_path)
    info = drive.upload_file(local_path, name, parent_id)
    file_id = str(info.get("id") or "")
    if not file_id:
        raise RuntimeError(f"Drive upload returned no file id for {name}")
    meta = drive.get_file_meta(file_id)
    remote_md5 = str(meta.get("md5Checksum") or "").lower()
    if remote_md5 != local_md5.lower():
        raise RuntimeError(f"Drive MD5 mismatch for {name} (id={file_id}): remote={remote_md5!r} != local={local_md5!r}")
    return file_id


def archive_pack(
    pack_dir: Path,
    drive_parent: str,
    *,
    subfolder: str | None = None,
    clean_local: bool = False,
    drive: PackDriveClient | None = None,
) -> dict[str, Any]:
    """Upload pack items, contact sheet, and manifests to Drive with MD5 read-back checks."""
    p_dir = Path(pack_dir)
    manifest = _load_pack_manifest_from_dir(p_dir)
    ops = drive if drive is not None else _IlagRestDriveAdapter()

    folder_name = str(subfolder or f"{manifest['episode_id']}_assets_pack").strip()
    folder_id = _find_or_create_folder(ops, drive_parent, folder_name)

    verified_item_paths: list[Path] = []
    for it in manifest["items"]:
        if it["chosen_type"] == "none" or not it["file_path"]:
            continue
        local_fp = p_dir / str(it["file_path"])
        if not local_fp.is_file():
            raise FileNotFoundError(f"missing local pack item for {it['line_id']}: {local_fp}")
        local_md5 = file_md5(local_fp)
        if it.get("md5") and it["md5"].lower() != local_md5.lower():
            raise RuntimeError(f"local MD5 changed for {it['line_id']}: disk={local_md5} != manifest={it['md5']}")
        file_id = _upload_and_verify_md5(ops, local_fp, local_fp.name, folder_id)
        it["drive_id"] = file_id
        it["md5"] = local_md5
        verified_item_paths.append(local_fp)

    sheet_name = str(manifest.get("contact_sheet") or PACK_CONTACT_SHEET_NAME)
    sheet_fp = p_dir / sheet_name
    if sheet_fp.is_file():
        _upload_and_verify_md5(ops, sheet_fp, sheet_fp.name, folder_id)

    manifest["drive_folder_id"] = folder_id
    json_path, yaml_path = write_pack_manifests(p_dir, manifest)
    _upload_and_verify_md5(ops, json_path, json_path.name, folder_id)
    _upload_and_verify_md5(ops, yaml_path, yaml_path.name, folder_id)

    cleaned: list[str] = []
    if clean_local:
        items_root = (p_dir / "items").resolve()
        for fp in verified_item_paths:
            resolved = fp.resolve()
            if items_root in resolved.parents and resolved.is_file():
                resolved.unlink()
                cleaned.append(fp.relative_to(p_dir).as_posix())

    return {
        "drive_folder_id": folder_id,
        "subfolder": folder_name,
        "uploaded_items": len(verified_item_paths),
        "cleaned_local": cleaned,
    }


def pull_pack(
    manifest_path: Path,
    dest_dir: Path,
    *,
    line_ids: list[str] | tuple[str, ...] | None = None,
    drive: PackDriveClient | None = None,
) -> list[Path]:
    """Download Drive-archived pack items into dest_dir with mandatory MD5 verification."""
    manifest = load_pack_manifest(Path(manifest_path))
    ops = drive if drive is not None else _IlagRestDriveAdapter()
    want_ids = {str(x).strip() for x in line_ids} if line_ids else None
    d_root = Path(dest_dir)
    pulled: list[Path] = []

    for it in manifest["items"]:
        if want_ids is not None and it["line_id"] not in want_ids:
            continue
        if it["chosen_type"] == "none" or not it.get("drive_id") or not it.get("file_path"):
            continue
        expected_md5 = str(it.get("md5") or "").lower()
        target = d_root / str(it["file_path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.part")
        try:
            ops.download_file(str(it["drive_id"]), part)
            got_md5 = file_md5(part).lower()
            if not expected_md5 or got_md5 != expected_md5:
                part.unlink(missing_ok=True)
                raise RuntimeError(
                    f"pulled MD5 mismatch for {it['line_id']} ({target.name}): got={got_md5!r} != expected={expected_md5!r}"
                )
            os.replace(part, target)
            pulled.append(target)
        except Exception:
            part.unlink(missing_ok=True)
            raise
    return pulled


def cmd_pack(args: argparse.Namespace) -> int:
    manifest = pack_episode(
        Path(args.plan),
        Path(args.out),
        script_path=Path(args.script) if args.script else None,
        dry_run=bool(args.dry_run),
    )
    if args.dry_run:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
    else:
        print(f"packed {len(manifest['items'])} items -> {args.out}")
    return 0


def cmd_censor(args: argparse.Namespace) -> int:
    boxes = [parse_censor_box_arg(b) for b in (args.box or [])]
    if not boxes and not args.credit_pill:
        raise ValueError("censor requires at least one --box or --credit-pill")

    effective_pill = args.credit_pill
    pack_manifest: dict[str, Any] | None = None
    pack_item: dict[str, Any] | None = None
    if args.pack_dir or args.line_id:
        if not (args.pack_dir and args.line_id):
            raise ValueError("--pack-dir and --line-id must be passed together")
        pack_manifest = _load_pack_manifest_from_dir(Path(args.pack_dir))
        for it in pack_manifest["items"]:
            if it["line_id"] == args.line_id:
                pack_item = it
                break
        if pack_item is None:
            raise ValueError(f"line_id {args.line_id!r} not found in pack manifest")
        effective_pill = coerce_credit_pill(pack_item["chosen_type"], args.credit_pill)

    result = censor_media_file(
        Path(args.input),
        Path(args.out),
        boxes,
        mode=args.mode,
        credit_pill=effective_pill,
    )

    if pack_manifest is not None and pack_item is not None:
        p_dir = Path(args.pack_dir).resolve()
        out_abs = Path(args.out).resolve()
        try:
            rel_path = out_abs.relative_to(p_dir).as_posix()
        except ValueError:
            rel_path = str(args.out)
        pack_item["file_path"] = rel_path
        pack_item["md5"] = result["md5"]
        pack_item["width"] = result["width"]
        pack_item["height"] = result["height"]
        pack_item["duration_s"] = result["duration_s"]
        if boxes:
            pack_item["censored"] = True
        if args.notes is not None:
            pack_item["censor_notes"] = str(args.notes).strip() or None
        if args.credit_pill is not None:
            pack_item["credit_pill"] = coerce_credit_pill(pack_item["chosen_type"], args.credit_pill)
        validate_pack_manifest(pack_manifest)
        write_pack_manifests(p_dir, pack_manifest)
        build_pack_contact_sheet(p_dir, pack_manifest)

    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    result = archive_pack(
        Path(args.pack_dir),
        args.drive_parent,
        subfolder=args.subfolder,
        clean_local=bool(args.clean_local),
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    pulled = pull_pack(
        Path(args.manifest),
        Path(args.dest),
        line_ids=args.line_id,
    )
    print(json.dumps({"pulled": [str(p) for p in pulled]}, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
