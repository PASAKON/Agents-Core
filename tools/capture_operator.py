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
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit, urlunsplit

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
    """Playwright headless shell, then full bundled Chromium, then installed Chrome where neither is downloaded."""
    last_missing: Exception | None = None
    for kwargs in ({"headless": True}, {"headless": True, "channel": "chromium"}, {"headless": True, "channel": "chrome"}):
        try:
            return pw.chromium.launch(**kwargs)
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
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
