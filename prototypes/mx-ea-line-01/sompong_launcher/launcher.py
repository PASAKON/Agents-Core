"""Fallback single flat per-user LINE Rich Menu launcher for SomPong CEO private pilot.

Strictly separate from the 2-tab staging specs in ../stage_b_pilot/.
- Single flat compact menu (2500x843)
- ZERO aliases / richmenuswitch
- ZERO message or postback actions (no EA webhook required on SomPong)
- EXACTLY 1 URI action pointing to a validated real HTTPS demo URL
- Fails closed on placeholders, http://, .invalid, example.*, localhost, or IP literals
- Renders crisp Thai typography via Pillow + real Thai font (fails closed if missing)
- Zero raw keys/tokens, zero live HTTP calls in this module
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WIDTH = 2500
HEIGHT = 843
LINE_MAX_BYTES = 1_048_576  # 1 MB

FORBIDDEN_ENDPOINTS: tuple[str, ...] = (
    "/v2/bot/user/all/richmenu",
    "/v2/bot/channel/webhook/endpoint",
    "/v2/bot/richmenu/alias",
    "/v2/bot/message/push",
    "/v2/bot/message/broadcast",
    "/v2/bot/message/multicast",
)

_FORBIDDEN_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "example.com",
        "example.org",
        "example.net",
        "your-domain.com",
        "demo.example",
    }
)
_FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    ".invalid",
    ".local",
    ".test",
    ".localhost",
    ".example",
    ".example.com",
    ".example.org",
    ".example.net",
)
_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "{{",
    "}}",
    "<",
    ">",
    "placeholder",
    "replace_me",
    "replace-me",
    "todo",
    "your-domain",
    "changeme",
)

THAI_FONT_CANDIDATES: tuple[str, ...] = (
    # macOS built-in Thai fonts
    "/System/Library/Fonts/Supplemental/Thonburi.ttc",
    "/System/Library/Fonts/Supplemental/SukhumvitSet.ttc",
    "/System/Library/Fonts/Thonburi.ttc",
    "/System/Library/Fonts/Supplemental/Ayuthaya.ttf",
    "/Library/Fonts/NotoSansThai-Bold.ttf",
    "/Library/Fonts/NotoSansThai-Regular.ttf",
    # Windows built-in Thai fonts
    "C:/Windows/Fonts/LeelaUIb.ttf",
    "C:/Windows/Fonts/LeelawUI.ttf",
    "C:/Windows/Fonts/tahomabd.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
    # Linux Thai font packages (Noto / TLWG)
    "/usr/share/fonts/truetype/noto/NotoSansThai-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansThai-Bold.otf",
    "/usr/share/fonts/truetype/tlwg/Garuda-Bold.ttf",
    "/usr/share/fonts/truetype/tlwg/Loma-Bold.ttf",
    "/usr/share/fonts/truetype/tlwg/Waree-Bold.ttf",
    "/usr/share/fonts/truetype/tlwg/Kinnari-Bold.ttf",
    "/usr/share/fonts/truetype/tlwg/Sawasdee-Bold.ttf",
)


def validate_https_demo_url(url: str | None) -> str:
    """Strictly require a real public HTTPS URL; fail closed on placeholders or insecure URLs."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("demo_https_url is required")
    cleaned = url.strip()
    if len(cleaned) > 1000:
        raise ValueError("demo_https_url exceeds 1000-char LINE API limit")
    lower = cleaned.lower()
    for marker in _PLACEHOLDER_MARKERS:
        if marker in lower:
            raise ValueError(f"demo_https_url contains placeholder marker: {marker!r}")

    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme != "https":
        raise ValueError(f"demo_https_url must use https:// (got {parsed.scheme!r})")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("demo_https_url missing hostname")
    if "." not in host:
        raise ValueError(f"demo_https_url host must be a FQDN: {host!r}")
    if host in _FORBIDDEN_HOSTS or any(host.endswith(sfx) for sfx in _FORBIDDEN_SUFFIXES):
        raise ValueError(f"demo_https_url uses placeholder/reserved host: {host!r}")
    try:
        ipaddress.ip_address(host)
        raise ValueError(f"demo_https_url must not use raw IP address: {host!r}")
    except ValueError as exc:
        if "raw IP address" in str(exc):
            raise
    if parsed.username or parsed.password:
        raise ValueError("demo_https_url must not embed credentials")
    return cleaned


def build_flat_launcher_menu(demo_https_url: str) -> dict[str, Any]:
    """Build valid LINE Messaging API single flat compact per-user Rich Menu (1 URI action only)."""
    valid_url = validate_https_demo_url(demo_https_url)
    spec: dict[str, Any] = {
        "size": {"width": WIDTH, "height": HEIGHT},
        "selected": True,
        "name": "mxea-sompong-flat-launcher",
        "chatBarText": "เปิด EA DEMO",
        "areas": [
            {
                "bounds": {"x": 0, "y": 0, "width": WIDTH, "height": HEIGHT},
                "action": {
                    "type": "uri",
                    "label": "เปิดแดชบอร์ด DEMO",
                    "uri": valid_url,
                },
            }
        ],
    }
    if len(spec["chatBarText"]) > 14:
        raise ValueError("chatBarText exceeds LINE 14-char limit")
    if len(spec["areas"]) != 1:
        raise ValueError("fallback launcher must contain exactly 1 area")
    action = spec["areas"][0]["action"]
    if action["type"] != "uri":
        raise ValueError("fallback launcher action must be uri")
    if len(action["label"]) > 20:
        raise ValueError("action.label exceeds LINE 20-char limit")
    return spec


def find_thai_font(explicit_path: str | Path | None = None) -> Path:
    """Locate a real Thai font file. Fails closed if none exists on host."""
    candidates: list[Path] = []
    if explicit_path is not None:
        p = Path(explicit_path)
        if not p.is_file():
            raise RuntimeError(f"Explicit Thai font not found: {p}")
        candidates.append(p)
    env_font = os.environ.get("MXEA_THAI_FONT", "").strip()
    if env_font:
        candidates.append(Path(env_font))
    candidates.extend(Path(p) for p in THAI_FONT_CANDIDATES)
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError(
        "No Thai font found for rendering launcher PNG. "
        "Install Noto Sans Thai / TLWG on Linux or pass --font <path-to-thai-ttf>."
    )


def render_launcher_png(
    out_path: Path | str,
    *,
    font_path: str | Path | None = None,
    headline: str = "เปิดแดชบอร์ด MoonieX EA",
    subtitle: str = "ข้อมูลจำลองเท่านั้น · ไม่มีคำสั่งเทรดจริง · ไม่ขอรหัสผ่าน MT5",
    cta_label: str = "แตะเพื่อเปิดเดโม HTTPS",
) -> dict[str, Any]:
    """Render actual labeled 2500x843 PNG with real Thai typography via Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError("Pillow is required to render Thai-labeled launcher PNG") from exc

    resolved_font = find_thai_font(font_path)
    # MoonieX Matte Obsidian + Sovereign Champagne Gold palette (CMO_Standard_ChannelVisualKit)
    img = Image.new("RGB", (WIDTH, HEIGHT), (7, 7, 10))  # #07070A matte obsidian
    draw = ImageDraw.Draw(img)

    # Subtle outer card with Champagne Gold accent border
    draw.rounded_rectangle([36, 36, WIDTH - 36, HEIGHT - 36], radius=44, fill=(18, 19, 24), outline=(212, 175, 55), width=6)

    font_badge = ImageFont.truetype(str(resolved_font), 42)
    font_title = ImageFont.truetype(str(resolved_font), 108)
    font_sub = ImageFont.truetype(str(resolved_font), 52)
    font_cta = ImageFont.truetype(str(resolved_font), 62)

    # Check font produces non-empty ink for Thai characters
    if font_title.getbbox(headline) is None:
        raise RuntimeError(f"Font {resolved_font} cannot render Thai headline glyphs")

    # Top DEMO badge
    badge_box = [110, 95, 670, 175]
    draw.rounded_rectangle(badge_box, radius=40, fill=(212, 175, 55))
    draw.text((390, 135), "DEMO · ข้อมูลจำลอง", fill=(7, 7, 10), font=font_badge, anchor="mm")

    # Headline & subtitle
    draw.text((110, 290), headline, fill=(245, 230, 200), font=font_title, anchor="lm")
    draw.text((110, 420), subtitle, fill=(203, 213, 225), font=font_sub, anchor="lm")

    # Prominent bottom CTA button graphic
    cta_box = [110, 540, WIDTH - 110, 725]
    draw.rounded_rectangle(cta_box, radius=36, fill=(212, 175, 55))
    draw.text((WIDTH // 2, 632), cta_label, fill=(7, 7, 10), font=font_cta, anchor="mm")

    # Verify text ink is visibly distinct from background (never emit blank/unlabeled PNG)
    title_crop = img.crop((110, 210, 1900, 380))
    colors = title_crop.getcolors(maxcolors=256)
    if colors is not None and len(colors) < 2:
        raise RuntimeError("Rendered PNG headline region appears blank; refusing unlabeled image")

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    img.save(target, format="PNG", optimize=True)
    size_bytes = target.stat().st_size
    if size_bytes > LINE_MAX_BYTES:
        raise ValueError(f"Rendered launcher PNG exceeds 1MB LINE limit: {size_bytes} bytes")
    return {
        "path": str(target),
        "width": WIDTH,
        "height": HEIGHT,
        "bytes": size_bytes,
        "font_used": str(resolved_font),
        "has_visible_text_ink": True,
    }


@dataclass(frozen=True)
class FlatLauncherPlan:
    mode: str
    tester_user_id_masked: str
    previous_menu_id: str | None
    demo_https_url: str
    menu_spec: dict[str, Any]
    apply_steps: list[dict[str, Any]]
    rollback_steps: list[dict[str, Any]]


def _mask_uid(uid: str) -> str:
    s = uid.strip()
    return f"{s[:4]}...{s[-4:]}" if len(s) >= 8 else "****"


def build_flat_launcher_plan(
    *,
    tester_user_id: str,
    previous_menu_id: str | None,
    demo_https_url: str,
) -> FlatLauncherPlan:
    if not tester_user_id or not tester_user_id.strip():
        raise ValueError("tester_user_id is required")
    uid = tester_user_id.strip()
    spec = build_flat_launcher_menu(demo_https_url)

    apply_steps = [
        {
            "step": 1,
            "op": "snapshot_previous_menu",
            "method": "GET",
            "endpoint": f"/v2/bot/user/{uid}/richmenu",
        },
        {
            "step": 2,
            "op": "create_flat_launcher_menu",
            "method": "POST",
            "endpoint": "/v2/bot/richmenu",
            "spec": spec,
        },
        {
            "step": 3,
            "op": "upload_labeled_thai_png",
            "method": "POST",
            "endpoint": "/v2/bot/richmenu/{menu_id}/content",
            "content_type": "image/png",
            "expected_size": "2500x843",
        },
        {
            "step": 4,
            "op": "link_single_ceo_pilot_user",
            "method": "POST",
            "endpoint": f"/v2/bot/user/{uid}/richmenu/{{menu_id}}",
            "scope": "single_user_only",
        },
    ]

    if previous_menu_id:
        rollback_steps = [
            {
                "step": 1,
                "op": "restore_previous_per_user_menu",
                "method": "POST",
                "endpoint": f"/v2/bot/user/{uid}/richmenu/{previous_menu_id}",
            }
        ]
    else:
        rollback_steps = [
            {
                "step": 1,
                "op": "unlink_to_channel_default",
                "method": "DELETE",
                "endpoint": f"/v2/bot/user/{uid}/richmenu",
            }
        ]

    for step in apply_steps + rollback_steps:
        ep = step["endpoint"]
        for bad in FORBIDDEN_ENDPOINTS:
            if bad in ep:
                raise RuntimeError(f"forbidden endpoint detected: {ep}")

    return FlatLauncherPlan(
        mode="DRY_RUN_ONLY",
        tester_user_id_masked=_mask_uid(uid),
        previous_menu_id=previous_menu_id,
        demo_https_url=spec["areas"][0]["action"]["uri"],
        menu_spec=spec,
        apply_steps=apply_steps,
        rollback_steps=rollback_steps,
    )


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Build & render fallback single flat per-user LINE launcher (dry-run only).")
    ap.add_argument("--demo-url", required=True, help="Actual public HTTPS demo URL (rejects placeholders).")
    ap.add_argument("--tester-user-id", default="U_CEO_PILOT_PLACEHOLDER")
    ap.add_argument("--previous-menu-id", default=None)
    ap.add_argument("--out-json", default=None)
    ap.add_argument("--out-png", default=None)
    ap.add_argument("--font", default=None, help="Explicit path to Thai TTF/TTC font.")
    args = ap.parse_args()

    plan = build_flat_launcher_plan(
        tester_user_id=args.tester_user_id,
        previous_menu_id=args.previous_menu_id,
        demo_https_url=args.demo_url,
    )
    out: dict[str, Any] = {
        "mode": plan.mode,
        "demo_https_url": plan.demo_https_url,
        "menu_spec": plan.menu_spec,
        "apply_steps": plan.apply_steps,
        "rollback_steps": plan.rollback_steps,
    }
    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(plan.menu_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.out_png:
        out["png"] = render_launcher_png(args.out_png, font_path=args.font)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
