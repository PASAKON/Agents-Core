#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
frame_bl_movie_poster_cover.py
Frames a textless 9:16 Hollywood theatrical movie-poster key-art plate into:
  1) --out-pure-bg : 1080x1920 textless framed background plate (for 0.00-2.25s Ken Burns video opening)
  2) --out-cover   : 1080x1920 finished BLACK LIQUIDITY Hook Cover with the locked StockRichter title stack (top: 858px),
                     top-right BLACK LIQUIDITY date bug (top: 248px, right: 110px), and bottom legal disclaimer pill.
"""
from __future__ import annotations

import argparse
import html
import tempfile
from pathlib import Path

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

CHROME_MAC = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

BASE_CSS = """
@import url('https://fonts.googleapis.com/css2?family=Kanit:wght@500;600;700;800&display=swap');
* { box-sizing: border-box; margin: 0; padding: 0; }
body { width: 1080px; height: 1920px; overflow: hidden; background: #000000; font-family: 'Kanit', 'Sukhumvit Set', sans-serif; }
.canvas { position: relative; width: 1080px; height: 1920px; overflow: hidden; background: #000000; }
.plate { position: absolute; inset: 0; width: 1080px; height: 1920px; z-index: 1; }
.bug {
  position: absolute; top: 248px; right: 110px; z-index: 80; text-align: right;
  font-family: 'Inter', 'Helvetica Neue', sans-serif;
}
.bug-l1 { font-size: 32px; font-weight: 900; letter-spacing: 0.05em; color: #FFFFFF; line-height: 0.96; text-shadow: 0 2px 12px rgba(0,0,0,0.85); }
.bug-l2 { font-size: 15px; font-weight: 800; letter-spacing: 0.22em; color: #D6292D; margin-top: 3px; text-shadow: 0 2px 10px rgba(0,0,0,0.90); }
.bug-rule { width: 54px; height: 3px; background: #D6292D; margin: 8px 0 8px auto; }
.bug-date {
  display: inline-block; background: rgba(10,12,16,0.88); border: 1px solid rgba(255,255,255,0.16);
  border-radius: 6px; padding: 4px 10px; font-size: 15px; font-weight: 800; color: #E8ECF4;
}
.sr1-stack {
  position: absolute; left: 110px; width: 860px; top: 858px; z-index: 85;
  display: flex; flex-direction: column; align-items: center; text-align: center;
}
.sr1-top-bar {
  height: 71px; padding: 0 36px; background: #D6292D;
  display: inline-flex; align-items: center; justify-content: center;
  font-family: 'Kanit', sans-serif; font-weight: 600; font-size: 39px; line-height: 1; color: #FFFFFF; white-space: nowrap;
  box-shadow: 0 8px 24px rgba(0,0,0,0.65);
}
.sr1-h1 {
  margin-top: 26px; font-family: 'Kanit', sans-serif; font-weight: 600; font-size: 84px; line-height: 1.07;
  color: #FFFFFF; text-shadow: 0 4px 20px rgba(0,0,0,0.92); white-space: nowrap;
}
.sr1-h2-white {
  margin-top: 2px; font-family: 'Kanit', sans-serif; font-weight: 600; font-size: 78px; line-height: 1.05;
  color: #FFFFFF; text-shadow: 0 4px 20px rgba(0,0,0,0.92); white-space: nowrap;
}
.sr1-rule { width: 598px; height: 14px; background: #D6292D; margin-top: 32px; }
.sr1-bot-box {
  margin-top: 42px; height: 99px; padding: 0 44px; background: #D6292D;
  display: inline-flex; align-items: center; justify-content: center;
  font-family: 'Kanit', sans-serif; font-weight: 600; font-size: 48px; line-height: 1; color: #FFFFFF; white-space: nowrap;
}
.bl-legal {
  position: absolute; bottom: 204px; left: 50%; transform: translateX(-50%); z-index: 90;
  background: rgba(12,14,18,0.82); border: 1px solid rgba(255,255,255,0.16);
  border-radius: 999px; padding: 7px 24px; font-size: 17px; font-weight: 500; color: rgba(235,240,248,0.82);
  white-space: nowrap;
}
"""


def build_framed_plate(
    src_path: Path,
    scale_w: int = 895,
    top_y: int = -18,
    x_shift: int = 0,
    crop_ratio: float = 0.74,
) -> np.ndarray:
    im = cv2.imread(str(src_path))
    if im is None:
        raise FileNotFoundError(f"Cannot read source plate: {src_path}")
    h0, w0 = im.shape[:2]
    im_f = im.astype(np.float32) / 255.0

    canvas = np.zeros((1920, 1080, 3), dtype=np.float32)
    amb_src = cv2.resize(im_f[: max(1, int(h0 * crop_ratio)), :], (1080, 960), interpolation=cv2.INTER_AREA)
    amb_blur = cv2.GaussianBlur(amb_src, (95, 95), 32.0) * 0.42
    yy_a = np.linspace(0.0, 1.0, 960, dtype=np.float32)[:, None, None]
    canvas[:960] = amb_blur * (1.0 - np.clip((yy_a - 0.72) / 0.28, 0.0, 1.0) ** 1.4)

    scale = scale_w / float(w0)
    nw = scale_w
    nh = max(1, int(round(h0 * scale)))
    art = cv2.resize(im_f, (nw, nh), interpolation=cv2.INTER_AREA)

    xs = np.linspace(0.0, 1.0, nw, dtype=np.float32)[None, :]
    left_f = np.clip(xs / 0.11, 0.0, 1.0) ** 0.85
    right_f = np.clip((1.0 - xs) / 0.11, 0.0, 1.0) ** 0.85
    mask = np.broadcast_to((left_f * right_f), (nh, nw))[:, :, None]

    x_off = max(0, min(1080 - nw, (1080 - nw) // 2 + x_shift))
    cy0 = max(0, top_y)
    cy1 = min(1920, top_y + nh)
    sy0 = cy0 - top_y
    sy1 = sy0 + (cy1 - cy0)

    sub_art = art[sy0:sy1]
    sub_m = mask[sy0:sy1]
    dst = canvas[cy0:cy1, x_off : x_off + nw]
    canvas[cy0:cy1, x_off : x_off + nw] = dst * (1.0 - sub_m) + sub_art * sub_m

    yy_full, xx_full = np.mgrid[0:1920, 0:1080].astype(np.float32)
    bot_melt = 1.0 - np.clip((yy_full - 775.0) / 175.0, 0.0, 1.0) ** 1.35
    canvas *= bot_melt[:, :, None]

    bug_d2 = ((xx_full - 885.0) / 115.0) ** 2 + ((yy_full - 290.0) / 72.0) ** 2
    bug_dim = 1.0 - 0.42 * np.exp(-0.5 * bug_d2)
    canvas *= bug_dim[:, :, None]

    return (np.clip(canvas, 0.0, 1.0) * 255.0).astype(np.uint8)


def main() -> None:
    ap = argparse.ArgumentParser(description="Frame a textless 9:16 movie-poster key-art plate into a BL 1080x1920 Hook Cover.")
    ap.add_argument("--plate", type=Path, required=True, help="Input textless 9:16 movie-poster key-art image")
    ap.add_argument("--date", required=True, help="Top-right bug date string, e.g. '7 DEC 2026'")
    ap.add_argument("--eyebrow", required=True, help="Red eyebrow pill text, e.g. 'ข่าวลือใน X - 840,000 BTC'")
    ap.add_argument("--h1", required=True, help="Main white headline line 1 (84px Kanit)")
    ap.add_argument("--h2", required=True, help="Main white headline line 2 (78px Kanit)")
    ap.add_argument("--cta", required=True, help="Bottom red CTA bar text")
    ap.add_argument("--legal", default="เนื้อหาเพื่อการศึกษา ไม่ใช่คำแนะนำหรือการชักชวนลงทุน · การลงทุนมีความเสี่ยง")
    ap.add_argument("--out-pure-bg", type=Path, required=True, help="Output 1080x1920 pure framed plate (no text)")
    ap.add_argument("--out-cover", type=Path, required=True, help="Output 1080x1920 full cover JPEG")
    ap.add_argument("--scale-w", type=int, default=895, help="Scaled width of key-art inside 1080px canvas (default: 895)")
    ap.add_argument("--top-y", type=int, default=-18, help="Vertical offset of key-art top edge (default: -18)")
    ap.add_argument("--x-shift", type=int, default=0, help="Horizontal shift from center in px (default: 0)")
    args = ap.parse_args()

    framed = build_framed_plate(args.plate, scale_w=args.scale_w, top_y=args.top_y, x_shift=args.x_shift)
    args.out_pure_bg.parent.mkdir(parents=True, exist_ok=True)
    args.out_cover.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(args.out_pure_bg), framed, [cv2.IMWRITE_JPEG_QUALITY, 95])

    overlay_html = f"""
      <div class="bug">
        <div class="bug-l1">BLACK</div>
        <div class="bug-l2">LIQUIDITY</div>
        <div class="bug-rule"></div>
        <div class="bug-date">{html.escape(args.date)}</div>
      </div>
      <div class="sr1-stack">
        <div class="sr1-top-bar">{html.escape(args.eyebrow)}</div>
        <div class="sr1-h1">{html.escape(args.h1)}</div>
        <div class="sr1-h2-white">{html.escape(args.h2)}</div>
        <div class="sr1-rule"></div>
        <div class="sr1-bot-box">{html.escape(args.cta)}</div>
      </div>
      <div class="bl-legal">{html.escape(args.legal)}</div>
    """

    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tf:
        plate_uri = args.out_pure_bg.resolve().as_uri()
        tf.write(
            f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{BASE_CSS}</style></head>"
            f"<body><div class='canvas'><img class='plate' src='{plate_uri}'/>{overlay_html}</div></body></html>"
        )
        tmp_html = Path(tf.name)

    try:
        with sync_playwright() as p:
            launch_kwargs = {"executable_path": CHROME_MAC} if Path(CHROME_MAC).exists() else {}
            browser = p.chromium.launch(**launch_kwargs)
            page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
            page.goto(tmp_html.resolve().as_uri(), wait_until="networkidle")
            page.wait_for_timeout(180)
            page.screenshot(path=str(args.out_cover), type="jpeg", quality=95)
            browser.close()
    finally:
        tmp_html.unlink(missing_ok=True)

    print(f"OK pure_bg={args.out_pure_bg} cover={args.out_cover}")


if __name__ == "__main__":
    main()
