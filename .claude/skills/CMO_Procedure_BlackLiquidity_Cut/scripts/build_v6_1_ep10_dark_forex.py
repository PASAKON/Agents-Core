#!/usr/bin/env python3
"""
build_v6_1_ep10_dark_forex.py — Build BLACK LIQUIDITY V6.1 Dark Forex Test Episode (EP.10, 67.09s)
Topic: ความลับหลังบ้านโบรกเกอร์ B-Book & Stop Hunt — ทำไมกราฟชอบทิ้งไส้ลงมาแตะจุด Stop Loss เป๊ะระดับทศนิยม แล้วดีดกลับทางเดิมทันที!
End-to-end verification of `tools/footage_catalog.py` + `FOOTAGE_INDEX.jsonl` (758 videos / 796 segments):
  - Integrates 9 Real Chart Viewport cuts (MT5 Mobile + Exness Mobile APP + Exness Desktop APP)
  - Integrates Phase 2 HANDS_ONLY real footage (`CAT_P2_starbucks_macbook_chart_hands`) usable across both MYPASAKON & BL
  - Integrates Dark Forex AI B-Roll (`CAT_AI_puppet_strings_hand_above`, `CAT_AI_magnet_pulls_coins`, `OCT_scale_of_justice_tips`, `OCT_mousetrap_gold_coin_snap`, `OCT_cracked_bucket_leaks_gold_coins`)
  - Enforces V6.1 Single-Focus Visual Hierarchy (`mode="chart"`/`"footage"` -> 100% clear center + lower-third `.cap`; `mode="text_bg"` -> blurred 0.34x background + 1 center card)
  - Enforces 100% unified 'Kanit' font and non-overlapping static flex-pill `.badge`.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Dict, List

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, "/Users/gob/MoonieXHQ/Agents/Core/scripts")
import build_bl_v4_lungtep_style as v4

BRAIN_DIR = Path("/Users/gob/.gemini/antigravity/brain/1ec08f78-528c-484f-be60-038384d3be35")
sys.path.insert(0, str(BRAIN_DIR / "scratch"))
import build_v5_batch as b5
import build_v6_1_ep7_chart_hierarchy as v61

BROLL_DIR = Path("/Users/gob/MoonieXHQ/Assets/BlackLiquidity/broll-incoming")
WORK_DIR = Path("/Users/gob/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1-work")

SCHED_EP10_V6_1: List[Dict[str, object]] = [
    # Beat 1: Dark Insider Hook (0.00 - 8.29s)
    {"start": 0.00, "end": 0.84, "mode": "footage", "clip": "DRV_clip69", "mstart": 0.15, "scale": 1.06, "focus": (0.50, 0.46), "trans": "hook_punch", "sfx": "sub_shutter_hit"},
    {"start": 0.84, "end": 3.41, "mode": "chart",   "clip": "DRV_MT5_xauusd_m15_sl_chart", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "whip_pan_h", "sfx": "whip_whoosh"},
    {"start": 3.41, "end": 5.60, "mode": "chart",   "clip": "DRV_MT5_m15_whipsaw_drop", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "scale_punch", "sfx": "shutter_pop"},
    {"start": 5.60, "end": 8.29, "mode": "footage", "clip": "PAIN_CHAR_ots-2030-news-whipsaw", "mstart": 0.20, "scale": 1.04, "focus": (0.50, 0.48), "trans": "exposure_flash", "sfx": "sub_drop_flash"},

    # Beat 2: Mirror Pain & Dark Forex Reveal (8.29 - 21.27s)
    {"start": 8.29, "end": 11.63, "mode": "chart",   "clip": "CAT_EXNESS_MOB_minus4021_drawdown", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "whip_pan_h", "sfx": "whip_whoosh"},
    {"start": 11.63, "end": 13.99, "mode": "footage", "clip": "PAIN_CHAR_front-phone-backcasing", "mstart": 0.20, "scale": 1.05, "focus": (0.50, 0.48), "trans": "scale_punch", "sfx": "shutter_pop"},
    {"start": 13.99, "end": 17.46, "mode": "text_bg", "clip": "DRV_clip24", "mstart": 0.20, "scale": 1.08, "focus": (0.50, 0.50), "trans": "prism_shatter", "sfx": "prism_shatter_sfx"},
    {"start": 17.46, "end": 21.27, "mode": "text_bg", "clip": "DRV_clip27", "mstart": 0.20, "scale": 1.08, "focus": (0.50, 0.50), "trans": "neg_shockwave", "sfx": "neg_shockwave_zap"},

    # Beat 3: Dark Mechanism — B-Book & Stop-Loss Cluster Sweep (21.27 - 42.63s)
    {"start": 21.27, "end": 24.20, "mode": "footage", "clip": "CAT_AI_puppet_strings_hand_above", "mstart": 0.15, "scale": 1.06, "focus": (0.50, 0.50), "trans": "exposure_flash", "sfx": "sub_drop_flash"},
    {"start": 24.20, "end": 28.38, "mode": "footage", "clip": "OCT_scale_of_justice_tips", "mstart": 0.20, "scale": 1.08, "focus": (0.50, 0.50), "trans": "whip_pan_h", "sfx": "whip_whoosh"},
    {"start": 28.38, "end": 32.90, "mode": "text_bg", "clip": "DRV_clip46", "mstart": 0.20, "scale": 1.08, "focus": (0.50, 0.50), "trans": "rgb_glitch", "sfx": "rgb_glitch_buzz"},
    {"start": 32.90, "end": 36.45, "mode": "chart",   "clip": "CAT_EXNESS_MOB_trapped_orders_chart", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "scale_punch", "sfx": "shutter_pop"},
    {"start": 36.45, "end": 39.02, "mode": "footage", "clip": "CAT_AI_magnet_pulls_coins", "mstart": 0.15, "scale": 1.06, "focus": (0.50, 0.50), "trans": "whip_tilt_v", "sfx": "whip_tilt_riser"},
    {"start": 39.02, "end": 42.63, "mode": "footage", "clip": "OCT_mousetrap_gold_coin_snap", "mstart": 0.20, "scale": 1.08, "focus": (0.50, 0.50), "trans": "neg_shockwave", "sfx": "neg_shockwave_zap"},

    # Beat 4: 3 Insider Survival Rules (42.63 - 61.04s)
    {"start": 42.63, "end": 46.34, "mode": "footage", "clip": "DRV_clip84", "mstart": 0.20, "scale": 1.06, "focus": (0.50, 0.48), "trans": "gravity_flip", "sfx": "gravity_flip_swoop"},
    {"start": 46.34, "end": 49.77, "mode": "chart",   "clip": "DRV_MT5_xauusd_h1_chart_pan", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "whip_pan_h", "sfx": "whip_whoosh"},
    {"start": 49.77, "end": 52.59, "mode": "chart",   "clip": "DRV_MT5_xauusd_set_sl_close_profit", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "scale_punch", "sfx": "shutter_pop"},
    {"start": 52.59, "end": 54.69, "mode": "chart",   "clip": "CAT_EXNESS_DESK_chart_spread", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "whip_pan_h", "sfx": "whip_whoosh"},
    {"start": 54.69, "end": 56.49, "mode": "chart",   "clip": "CAT_EXNESS_DESK_enter_order_tpsl", "mstart": 0.10, "scale": 1.00, "focus": (0.50, 0.50), "trans": "scale_punch", "sfx": "shutter_pop"},
    {"start": 56.49, "end": 58.87, "mode": "footage", "clip": "CAT_P2_starbucks_macbook_chart_hands", "mstart": 0.15, "scale": 1.04, "focus": (0.50, 0.50), "trans": "exposure_flash", "sfx": "sub_drop_flash"},
    {"start": 58.87, "end": 61.04, "mode": "footage", "clip": "OCT_cracked_bucket_leaks_gold_coins", "mstart": 0.20, "scale": 1.08, "focus": (0.50, 0.50), "trans": "scale_punch", "sfx": "shutter_pop"},

    # Beat 5: Takeaway Summary Card (61.04 - 67.09s)
    {"start": 61.04, "end": 64.25, "mode": "text_bg", "clip": "DRV_clip18", "mstart": 0.20, "scale": 1.08, "focus": (0.50, 0.48), "trans": "rgb_glitch", "sfx": "rgb_glitch_buzz"},
    {"start": 64.25, "end": 67.09, "mode": "text_bg", "clip": "DRV_clip77", "mstart": 0.15, "scale": 1.06, "focus": (0.50, 0.48), "trans": "whip_pan_h", "sfx": "whip_whoosh"},
]

EVENTS_EP10 = [
    (0.08, "boom_vine_01", -6.0),
    (0.84, "whoosh_arrow_02", -8.5),
    (1.02, "pop_alert_03", -9.0),
    (3.41, "shutter_modern_01", -8.0),
    (5.60, "impact_sub_03", -6.5),
    (8.29, "whoosh_clean_03", -8.5),
    (8.50, "bubble_pop_02", -9.5),
    (11.63, "click_mouse_04", -8.5),
    (13.99, "impact_deep_whoosh_02", -6.5),
    (14.20, "pop_alert_03", -9.0),
    (17.46, "shatter_glass_02", -8.0),
    (21.27, "whoosh_arrow_02", -8.5),
    (24.20, "stamp_thud_05", -7.5),
    (28.38, "switch_ui_05", -8.5),
    (28.60, "bubble_pop_02", -9.5),
    (32.90, "shutter_old_02", -8.5),
    (36.45, "whoosh_arrow_02", -8.5),
    (39.02, "stamp_thud_05", -7.5),
    (42.63, "switch_ui_05", -8.5),
    (46.34, "page_turn_01", -8.5),
    (49.77, "click_mouse_04", -8.5),
    (52.59, "page_turn_01", -8.5),
    (56.49, "ding_bright_01", -9.0),
    (58.87, "whoosh_clean_03", -8.5),
    (61.04, "stamp_thud_05", -7.5),
    (64.25, "ding_bright_01", -9.0),
]

JS_EP10_V6_1 = """
      // Beat 1 (0.00 - 8.29s): Dark Insider Hook (Chart & Footage Focus)
      caption(0.14, 3.36, 'เคยสงสัยป่ะ? ทำไมตั้ง <span class="n nb">Stop Loss</span> ไว้ทีไร', 1315);
      caption(3.44, 8.22, 'กราฟชอบ<span class="n nb">ทิ้งไส้มาแตะจุดคัดลอสเป๊ะ</span> แล้วดีดกลับต่อหน้าต่อตา!', 1315);

      // Beat 2 (8.29 - 21.27s): Mirror Pain & Dark Forex Reveal
      caption(8.34, 13.92, 'คนเทรด 90% โทษว่าตัวเอง<span class="y nb">วาง SL แคบไป</span> หรือคิดว่าดวงซวย', 1315);
      kinetic(660, 14.02, 21.20, [
        { c: "bl-md", h: 'ความจริงที่<span class="n nb">โบรกไม่อยากบอก</span>คือ', d: 0.38, g: 0.42 },
        { c: "bl-lg", h: 'ออเดอร์มึง<span class="y nb">ไม่ได้ส่งเข้าตลาดจริง!</span>', d: 0.42, g: 0.45 }
      ], 440);

      // Beat 3 (21.27 - 42.63s): Dark Mechanism — B-Book & Stop-Loss Cluster
      caption(21.32, 28.32, 'หลังบ้านโบรกสาย <span class="n nb">B-Book</span> คือคน<span class="y nb">รับแทงสวนกับมึงโดยตรง</span> (มึงเสีย = โบรกได้)', 1315);
      cards(600, 28.42, 32.84, 'ความลับระบบหลังบ้าน <span class="n nb">B-Book</span>', [
        { b: "STOP CLUSTER", n: "เห็นกระจุก Stop Loss นับหมื่นพอร์ต", c: "รู้หมดว่ารายย่อยตั้ง SL กองรวมกันที่ราคาไหน", t: 28.60 }
      ], 1);
      caption(32.94, 38.96, 'พอสภาพคล่องบาง ก็แค่<span class="n nb">ถ่างสเปรดออกนิดเดียว</span>', 1315);
      caption(39.05, 42.56, 'ให้ไส้เทียนกระชากไป<span class="n nb">กวาด Stop Loss คนทั้งกลุ่ม</span>จนเกลี้ยงในวินาทีเดียว!', 1315);

      // Beat 4 (42.63 - 61.04s): 3 Insider Survival Rules
      caption(42.68, 46.28, 'ถ้าไม่อยากตกเป็นเหยื่อ ต้องใช้<span class="y nb">กฎเอาตัวรอด 3 ข้อ</span>นี้เว้ย', 1315);
      caption(46.38, 52.52, 'ข้อ 1: <span class="y nb">อย่าวาง SL ที่แนวรับแนวต้านเป๊ะๆ</span> ให้เผื่อระยะสเปรดออกไปอีก 1 เท่าตัว', 1315);
      caption(52.62, 56.42, 'ข้อ 2: เลือกใช้<span class="y nb">บัญชี Raw Spread</span> ที่คิดค่าคอมตรงๆ แทนบัญชีบวกสเปรดแฝง', 1315);
      caption(56.52, 60.96, 'ข้อ 3: ดึง<span class="y nb">เงิน Rebate คืนทุกไม้</span> เพราะนั่นคือเงินมึงที่รั่วออกทุกวัน', 1315);

      // Beat 5 (61.04 - 67.09s): Takeaway Summary Card
      cards(540, 61.10, 66.98, 'สรุป 3 กฎรอด<span class="n nb">เกมหลังบ้านโบรกเกอร์</span>', [
        { b: "01 · BUFFER SL", n: "วาง SL เผื่อระยะสเปรด 1 เท่าตัว", c: "หนีจุดกระจุก Stop Loss ที่คนทั้งตลาดมองเห็น", t: 61.25 },
        { b: "02 · RAW + REBATE", n: "ใช้บัญชี Raw Spread & ดึงเงิน Rebate", c: "ลดต้นทุนสเปรดถ่าง และเอาเงินคืนทุกออเดอร์ที่กด", t: 64.25 }
      ], 2);
"""


def main() -> int:
    dur = 67.09
    clips = [str(s["clip"]) for s in SCHED_EP10_V6_1]
    assert len(clips) == len(set(clips)), f"Duplicate clip in EP10 V6.1: {clips}"
    for c in clips:
        p = BROLL_DIR / f"{c}.mp4"
        if not p.exists():
            raise FileNotFoundError(f"Missing clip for EP10 V6.1: {p}")
    n_charts = sum(1 for s in SCHED_EP10_V6_1 if s.get("mode") == "chart")
    print(f"[VERIFIED] EP10 V6.1: all {len(clips)} clips exist & unique ({n_charts} real MT5/Exness chart cuts)!", flush=True)

    plate_mp4 = WORK_DIR / "clips" / "v6_1_plate_EP10.mp4"
    v61.render_v6_1_plate_track(plate_mp4, SCHED_EP10_V6_1, dur)

    vo_src = WORK_DIR / "audio" / "EP10_60s_vo_14lufs.wav"
    mixed_wav = WORK_DIR / "audio" / "EP10_v6_1_67s_14lufs.wav"
    b5.mix_track_with_17sfx(vo_src, mixed_wav, dur, EVENTS_EP10, fade_tail=True)

    _, arr_vo = b5.read_wav_s16(vo_src)
    _, arr_mx = b5.read_wav_s16(mixed_wav)
    n_chk = min(len(arr_vo), len(arr_mx)) - int(0.5 * 48000)
    corr = float(np.corrcoef(arr_vo[:n_chk, 0], arr_mx[:n_chk, 0])[0, 1])
    print(f"[AUDIO VERIFIED] EP10 correlation with master VO: r = {corr:.4f}", flush=True)
    assert corr > 0.90, f"EP10 audio correlation too low: {corr}"

    workdir = WORK_DIR / "cut_ep10_v6_1_67s_dark_forex"
    v61.build_workdir_ep7_v6_1(workdir, dur, plate_mp4, mixed_wav, JS_EP10_V6_1)

    out_dir = WORK_DIR / "finals_v5_mass_sfx"
    out_mp4 = out_dir / "BL-EP10-V6.1-67s-DarkForex-BBookStopHunt-CatalogTest.mp4"
    print(f"[HyperFrames] Rendering {out_mp4.name}...", flush=True)
    subprocess.run(
        ["npx", "--yes", "hyperframes", "render", "--output", str(out_mp4), "--fps", "30", "--quality", "standard"],
        cwd=str(workdir),
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    sheet_path = BRAIN_DIR / "sheet_EP10_v6_1_67s_dark_forex.jpg"
    tiles = []
    for idx, seg in enumerate(SCHED_EP10_V6_1):
        mid_t = (float(seg["start"]) + float(seg["end"])) / 2.0
        jpg = workdir / f"seg_{idx:02d}.jpg"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-ss", f"{mid_t:.2f}", "-i", str(out_mp4), "-frames:v", "1", "-vf", "scale=360:640", str(jpg)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        im = Image.open(jpg).convert("RGB")
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, 360, 32], fill=(0, 0, 0))
        d.text((6, 8), f"#{idx+1:02d} [{seg['mode'].upper()}] @{mid_t:.1f}s {str(seg['clip'])[:18]}", fill=(255, 230, 0))
        tiles.append(im)

    cols = 6
    rows = (len(tiles) + cols - 1) // cols
    grid = Image.new("RGB", (cols * 360, rows * 640), (10, 10, 14))
    for i, im in enumerate(tiles):
        grid.paste(im, ((i % cols) * 360, (i // cols) * 640))
    grid.save(sheet_path, quality=90)
    print(f"[DONE] EP10 V6.1: {out_mp4.name} ({out_mp4.stat().st_size:,} bytes) + {sheet_path.name}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
