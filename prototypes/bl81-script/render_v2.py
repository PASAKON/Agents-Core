#!/usr/bin/env python3
"""BL EP81 renderer: 1080x1920@30 from the approved script, voice, cues and footage. Mac only for full renders."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

W, H, FPS = 1080, 1920, 30
COVER_F, WIPE_F = 42, 10
HERE = Path(__file__).resolve().parent
ASSETS = Path.home() / "MoonieXHQ/Assets/BlackLiquidity"
# clips made by cut_footage.py from the real MT5 recordings
CLIPS = ("wipe", "against", "ladder", "history", "big", "formula", "size", "compare", "news", "recap", "quiz")

# (first line, background, darken factor, card state list as (line that reveals it, card name))
SHOTS = [
    ("HOOK-1", "wipe", 1.0, []),
    ("HOOK-3", "against", 1.0, []),
    ("PATTERN-1", "ladder", 1.0, [("PATTERN-3", "oz"), ("PATTERN-4", "tenth")]),
    ("CONTEXT-1", "history", 1.0, []),
    ("CONTEXT-2", "esma", 1.0, [("CONTEXT-2", "src"), ("CONTEXT-4", "cap")]),
    ("MAIN-1", "big", 1.0, []),
    ("MAIN-3", "formula", 0.22, [("MAIN-3", "f1a"), ("MAIN-4", "f1"), ("MAIN-5", "f2a"), ("MAIN-6", "f2"),
                                 ("MAIN-7", "f3a"), ("MAIN-8", "f3")]),
    ("MAIN-9", "size", 1.0, [("MAIN-9", "contract")]),
    ("CURIOSITY-1", "compare", 0.14, [("CURIOSITY-1", "m0"), ("CURIOSITY-2", "m1"), ("CURIOSITY-3", "m2"),
                                      ("CURIOSITY-4", "m3")]),
    ("CURIOSITY-5", "news", 1.0, [("CURIOSITY-5", "gap")]),
    ("SUMMARY-1", "recap", 0.2, [("SUMMARY-1", "c1"), ("SUMMARY-2", "c2"), ("SUMMARY-3", "c3")]),
    ("SUMMARY-4", "quiz", 0.18, [("SUMMARY-4", "quiz"), ("SUMMARY-5", "quiz2")]),
]


def y(t): return f"<b class='y'>{t}</b>"
def r(t): return f"<b class='r'>{t}</b>"
def g(t): return f"<b class='g'>{t}</b>"


# line -> [(spoken fragment that starts the chunk, subtitle html)]
SUBS = {
    "HOOK-1": [("มึงเคยเจอ", "มึงเคยเจอไหม"), ("กราฟทอง", "กราฟทองสวนมึงนิดเดียว"), ("เงินหาย", "เงินหายไป" + r("ครึ่งพอร์ต"))],
    "HOOK-2": [("รอบนี้", "อย่าเพิ่งโทษโบรก"), ("อย่าเพิ่งโทษดวง", "อย่าเพิ่งโทษดวง")],
    "HOOK-3": [("เพราะมึง", "มึงอาจกด" + y("ล็อตใหญ่เกินพอร์ต")), ("ตั้งแต่", "ตั้งแต่วินาทีแรก")],
    "HOOK-4": [("พอร์ตร้อย", "พอร์ต $100 ออก " + y("0.1 ล็อต")), ("ราคาสวน", "ราคาสวน $5 " + r("หาย $50 ทันที"))],
    "PATTERN-1": [("เดี๋ยว", "เดี๋ยวกูอธิบายแบบบ้านๆ")],
    "PATTERN-2": [("ล็อตก็คือ", y("ล็อต") + " = ขนาดของที่มึงถืออยู่")],
    "PATTERN-3": [("ทองหนึ่ง", "ทอง 1 ล็อต ส่วนใหญ่"), ("เท่ากับ", "= ทอง " + y("100 ออนซ์"))],
    "PATTERN-4": [("ศูนย์จุด", "0.1 ล็อต = " + y("10 ออนซ์")), ("ราคาขยับ", "ราคาขยับ $1 เงินขยับ " + r("$10"))],
    "CONTEXT-1": [("เรื่องพอร์ต", "พอร์ตพังไม่ได้เกิดกับมึงคนเดียว")],
    "CONTEXT-2": [("หน่วยงาน", "หน่วยงานการเงินยุโรปเคยตรวจ"), ("ที่เทรด", "บัญชีรายย่อยที่ใช้เลเวอเรจ")],
    "CONTEXT-3": [("เจ็ดสิบสี่", y("74-89% ขาดทุน"))],
    "CONTEXT-4": [("เขาเลย", "เลยจำกัดเลเวอเรจทองรายย่อย"), ("ไว้ที่", "ไว้ที่ " + y("1:20"))],
    "MAIN-1": [("คนส่วนใหญ่", "คนส่วนใหญ่เลือกล็อตจากความรู้สึก"), ("วันไหน", "วันไหนมั่นใจก็" + r("กดใหญ่"))],
    "MAIN-2": [("ทั้งที่", "ทั้งที่คิดได้ก่อนกด"), ("ใช้แค่", "ใช้แค่ " + y("3 ขั้น"))],
    "MAIN-3": [("ขั้นหนึ่ง", "ขั้น 1 ไม้นี้" + y("ยอมเสียเท่าไหร่"))],
    "MAIN-4": [("สมมติหนึ่ง", "สมมติ 1% ของพอร์ต $1,000"), ("ก็คือ", "ก็คือ " + y("$10"))],
    "MAIN-5": [("ขั้นสอง", "ขั้น 2 จุดตัดขาดทุน"), ("ห่างจาก", "ห่างจากราคาเข้ากี่ดอลลาร์")],
    "MAIN-6": [("สมมติว่า", "สมมติ " + y("$5"))],
    "MAIN-7": [("ขั้นสาม", "ขั้น 3 เงินที่ยอมเสีย"), ("หารด้วย", "÷ (ระยะ × 100)")],
    "MAIN-8": [("สิบหาร", "$10 ÷ 500"), ("ได้ศูนย์", "= " + g("0.02 ล็อต"))],
    "MAIN-9": [("ก่อนใช้", "ก่อนใช้สูตร เช็กขนาดสัญญาในแอป"), ("บางบัญชี", "บางบัญชี" + y("ไม่เท่ากัน"))],
    "CURIOSITY-1": [("ทีนี้", "เทียบให้ดู พอร์ต $1,000 เท่ากัน")],
    "CURIOSITY-2": [("คนออก", "ออก 0.1 ล็อต โดนตัดทีเดียว"), ("เสียห้าสิบ", "เสีย " + r("$50"))],
    "CURIOSITY-3": [("คนออก", "ออก 0.02 ล็อต เสียแค่ " + g("$10"))],
    "CURIOSITY-4": [("คนแรก", "คนแรกผิด " + r("20 ไม้ติด") + " พอร์ตหมด"), ("คนหลัง", "คนหลังต้องผิดถึง " + g("100 ไม้"))],
    "CURIOSITY-5": [("แต่ระวัง", "แต่ระวังช่วง" + y("ข่าวแรง")), ("ราคากระโดด", "ราคากระโดดข้ามจุดตัดได้"), ("เสียเกิน", "เสีย" + r("เกินที่คิด"))],
    "SUMMARY-1": [("จำไว้", "จำไว้ 3 ข้อ ยอมเสียเท่าไหร่"), ("ตัดตรงไหน", "ตัดตรงไหน แล้วค่อย" + y("คิดล็อต"))],
    "SUMMARY-2": [("ห้ามคิด", r("ห้าม") + "กดล็อตก่อนแล้วค่อยลุ้น")],
    "SUMMARY-3": [("เซฟ", y("เซฟคลิปนี้") + " แล้วลองคิดเอง")],
    "SUMMARY-4": [("พอร์ตห้าร้อย", "พอร์ต $500 เสี่ยง 1%"), ("ตัดขาดทุน", "ตัดขาดทุน $5")],
    "SUMMARY-5": [("ควรออก", "ควรออกกี่ล็อต? " + y("ตอบในคอมเมนต์"))],
    "SUMMARY-6": [("คลิปนี้", "เพื่อการศึกษา ไม่ใช่คำแนะนำการลงทุน")],
}


def css(kit: Path) -> str:
    fonts = sorted((kit / "assets/fonts").glob("kanit-800-*.woff2"))
    faces = "".join(f"@font-face{{font-family:K{i};src:url('{f.as_uri()}')}}" for i, f in enumerate(fonts))
    family = ",".join(f"K{i}" for i in range(len(fonts))) + ",sans-serif"
    f6 = sorted((kit / "assets/fonts").glob("kanit-600-*.woff2"))
    faces += "".join(f"@font-face{{font-family:S{i};src:url('{f.as_uri()}')}}" for i, f in enumerate(f6))
    faces += COVER_CSS.replace("SFAM", ",".join(f"S{i}" for i in range(len(f6))) + ",sans-serif")
    return faces + f"""*{{box-sizing:border-box}}html,body{{background:transparent}}
body{{margin:0;width:1080px;height:1920px;overflow:hidden;font-family:{family};color:#fff}}
.a{{position:absolute}}.t{{left:0;width:1080px;text-align:center}}
.bug{{position:absolute;right:125px;top:310px;display:flex;flex-direction:column;align-items:flex-end;gap:10px}}
.bug .logo{{height:60px;width:auto;filter:drop-shadow(0 1px 2px #000) drop-shadow(0 2px 7px rgba(0,0,0,.95)) drop-shadow(0 6px 16px rgba(0,0,0,.75))}}
.bug .rl{{width:74px;height:5px;background:#ff2d40;border-radius:3px}}
.bug .dt2{{font-size:24px;line-height:1.2;color:#E8EAEC;letter-spacing:.02em;text-shadow:0 1px 3px #000,0 2px 8px rgba(0,0,0,.95),0 0 14px rgba(0,0,0,.85)}}
.foot{{left:50%;transform:translateX(-50%);white-space:nowrap;bottom:34px;font-size:19px;color:#E8EAEC;background:rgba(6,8,12,.86);padding:4px 16px;border-radius:10px}}
.sub{{left:0;width:1080px;top:1392px;text-align:center}}
.sub span{{display:inline-block;white-space:nowrap;font-size:50px;line-height:1.3;background:rgba(6,8,12,.86);padding:8px 26px;border-radius:16px;border:1px solid rgba(255,255,255,.12)}}
b{{font-weight:inherit}}.y{{color:#ffcf48}}.r{{color:#ff3b4e}}.g{{color:#34f58c}}
.chip{{left:128px;top:260px;font-size:24px;background:rgba(6,8,12,.9);padding:6px 16px;border-radius:8px}}
.card{{left:90px;width:900px;text-align:center;background:rgba(8,11,17,.9);border-radius:28px;padding:30px 36px;border:2px solid rgba(255,255,255,.14)}}
.card strong{{display:block;font-size:72px;font-weight:inherit;line-height:1.3}}.card small{{display:block;font-size:38px;color:#c8cfdc}}
.row{{left:80px;width:920px;padding:30px 40px;border-radius:20px;background:rgba(10,13,19,.9);border-left:9px solid #ff3b4e}}
.row em{{display:block;font-size:52px;font-style:normal}}.row i{{display:block;min-height:52px;font-style:normal;font-size:34px;color:#c8cfdc}}"""


def card_html(name: str) -> str:
    def card(top, big, small):
        return f"<div class='a card' style='top:{top}px'><strong>{big}</strong><small>{small}</small></div>"

    if name == "src":
        return "<div class='a chip'>ESMA, EU, 2018</div>"
    if name == "cap":
        return card_html("src") + card(1040, y("สูงสุด 1:20"), "เลเวอเรจทองของบัญชีรายย่อยใน EU")
    if name == "oz":
        return card(520, "1 ล็อต = " + y("100 ออนซ์"), "ทอง (บัญชีส่วนใหญ่)")
    if name == "tenth":
        return card(520, "0.1 ล็อต = " + y("10 ออนซ์"), "ราคา $1 = เงิน $10")
    if name == "contract":
        return card(560, "เช็ก " + y("Contract Size"), "ในรายละเอียดสัญลักษณ์ของแอป")
    if name == "gap":
        return card(520, "ข่าวแรง: " + r("ราคากระโดด"), "ข้ามจุดตัดขาดทุนได้")
    if name.startswith("f"):
        step, full = int(name[1]), not name.endswith("a")
        steps = [("1. เงินที่ยอมเสีย", "พอร์ต $1,000 × 1% = $10"), ("2. ระยะถึงจุดตัดขาดทุน", "ทองสวน $5"),
                 ("3. ล็อต = เสียได้ ÷ (ระยะ × 100)", "$10 ÷ ($5 × 100) = 0.02 ล็อต")]
        rows = "".join(
            f"<div class='a row' style='top:{640 + i * 220}px;border-color:{'#34f58c' if i == 2 else '#ff3b4e'}'>"
            f"<em>{a}</em><i>{b if (i + 1 < step or full) else ''}</i></div>"
            for i, (a, b) in enumerate(steps[:step])
        )
        return "<div class='a t' style='top:480px;font-size:76px'>คิดล็อต <b class='y'>3 ขั้น</b></div>" + rows
    if name.startswith("m"):
        level = int(name[1])

        def port(x, n, title, col, lost, lit):
            cells = "".join(
                f"<div style='width:28px;height:28px;margin:3px;border-radius:6px;background:{'#ff2d40' if (i < n and lit) else '#1d8f5a'};"
                f"{'box-shadow:0 0 16px #ff2d40' if (i < n and lit) else ''}'></div>" for i in range(100))
            tail = f"<div class='a t' style='left:{x}px;width:420px;top:1310px;font-size:42px;color:{col}'>{lost}</div>" if lit else ""
            return (f"<div class='a t' style='left:{x}px;width:420px;top:890px;font-size:54px;color:{col}'>{title}</div>"
                    f"<div class='a' style='left:{x + 40}px;width:340px;top:975px;display:flex;flex-wrap:wrap'>{cells}</div>{tail}")

        out = ("<div class='a t' style='top:450px;font-size:62px'>เครื่องคิดล็อตสด</div>"
               "<div class='a' style='left:80px;width:920px;top:560px;height:290px;background:#05070b;border:3px solid #2a3244;border-radius:30px'></div>"
               "<div class='a t' style='top:580px;font-size:66px;color:#aab4c8'>$10 ÷ ($5 × 100)</div>"
               "<div class='a t' style='top:690px;font-size:110px;color:#34f58c'>= 0.02 ล็อต</div>")
        out += port(90, 5, "ล็อต 0.1", "#ff3b4e", "เสีย $50 = 5 ช่อง", level >= 1)
        out += port(570, 1, "ล็อต 0.02", "#34f58c", "เสีย $10 = 1 ช่อง", level >= 2)
        if level >= 3:
            out += "<div class='a t' style='top:1250px;font-size:34px'></div>"
        return out
    if name.startswith("c"):
        n = int(name[1])
        items = ["ยอมเสียเท่าไหร่", "ตัดตรงไหน", "ค่อยคิดล็อต"]
        shown = 3 if n >= 1 else 0
        rows = "".join(
            f"<div class='a row' style='top:{640 + i * 200}px;border-color:#34f58c'><em>{i + 1}. {t}</em></div>"
            for i, t in enumerate(items[:shown]))
        extra = ""
        if n == 2:
            extra = card(1240 - 40, r("ห้ามกดล็อตก่อน"), "แล้วค่อยมาลุ้น")
        if n == 3:
            extra = card(1240 - 40, y("เซฟคลิปนี้ไว้"), "แล้วลองคิดเอง")
        return "<div class='a t' style='top:480px;font-size:76px'>จำไว้ <b class='y'>3 ข้อ</b></div>" + rows + extra
    if name.startswith("quiz"):
        out = ("<div class='a t' style='top:520px;font-size:80px'>ลองคิดเอง</div>"
               "<div class='a card' style='top:660px'><strong>พอร์ต $500</strong><strong>เสี่ยง 1%</strong>"
               "<strong>ตัดขาดทุน $5</strong><strong class='y' style='color:#ffcf48'>= ? ล็อต</strong></div>")
        if name == "quiz2":
            out += "<div class='a t' style='top:1190px;font-size:56px;color:#34f58c'>พิมพ์คำตอบในคอมเมนต์ ↓</div>"
        return out
    raise KeyError(name)


# Classic BL Hook Cover (Cut skill: stockrichter 1A stack, CEO Q-20261129-0436-1a3d, EP72-76 layout locked)
COVER_CSS = """.sr-scene{position:absolute;left:80px;top:0;width:824px;height:1920px}
.sr1-stack{position:absolute;left:0;width:824px;top:858px;display:flex;flex-direction:column;align-items:center;text-align:center;font-family:SFAM}
.sr1-top-bar{height:71px;padding:0 30px;background:#D6292D;display:inline-flex;align-items:center;font-weight:600;font-size:39px;line-height:1;color:#fff;white-space:nowrap}
.sr1-h1{margin-top:26px;font-weight:600;font-size:104px;line-height:1.07;color:#fff;text-shadow:0 4px 20px rgba(0,0,0,.88);white-space:nowrap}
.sr1-h2{margin-top:4px;font-weight:600;font-size:104px;line-height:1.07;color:#EFBE3D;text-shadow:0 4px 20px rgba(0,0,0,.88);white-space:nowrap}
.sr1-rule{width:598px;height:14px;background:#D6292D;margin-top:32px}
.sr1-bot{margin-top:42px;height:99px;padding:0 40px;background:#D6292D;display:inline-flex;align-items:center;font-weight:600;font-size:48px;line-height:1;color:#fff;white-space:nowrap}"""


def cover_html() -> str:
    return ("<div class='sr-scene'><div class='sr1-stack'><div class='sr1-top-bar'>ทอง XAUUSD</div>"
            "<div class='sr1-h1'>กราฟสวนนิดเดียว</div><div class='sr1-h2'>หายครึ่งพอร์ต</div>"
            "<div class='sr1-rule'></div><div class='sr1-bot'>คิดล็อตก่อนกด 3 ขั้น</div></div></div>")


def cover_base(img: np.ndarray, y0: int = 560) -> np.ndarray:
    """Real MT5 frame as the full-bleed hero: soften, dim, fade into near-black under the stack."""
    out = cv2.GaussianBlur(img, (0, 0), 3.2).astype(np.float32)
    t = np.linspace(0.0, 1.0, H - y0, dtype=np.float32)
    alpha = np.clip((t / 0.42) ** 1.25, 0.0, 0.996).reshape(-1, 1, 1)
    out[y0:] = out[y0:] * (1.0 - alpha) + np.array([3.0, 2.0, 2.0], np.float32) * alpha
    return np.clip(out * 0.52, 0, 255).astype(np.uint8)


class Layer:
    """RGBA PNG cropped to its content, blended onto a BGR frame."""

    def __init__(self, png: bytes):
        img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
        x, yy, w, h = cv2.boundingRect(img[:, :, 3])
        if not w:
            raise ValueError("empty overlay")
        self.x, self.y, self.patch = x, yy, img[yy:yy + h, x:x + w].copy()

    def paint(self, frame: np.ndarray, alpha: float = 1.0, dy: float = 0.0, scale: float = 1.0) -> None:
        patch, x, top = self.patch, self.x, self.y
        h, w = patch.shape[:2]
        if scale != 1.0:
            nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
            patch = cv2.resize(patch, (nw, nh), interpolation=cv2.INTER_LINEAR)
            x, top, w, h = x + (w - nw) // 2, top + (h - nh) // 2, nw, nh
        top += round(dy)
        x0, y0, x1, y1 = max(0, x), max(0, top), min(W, x + w), min(H, top + h)
        part = patch[y0 - top:y1 - top, x0 - x:x1 - x]
        a = part[:, :, 3:4].astype(np.float32) * (alpha / 255.0)
        roi = frame[y0:y1, x0:x1]
        roi[:] = (roi * (1.0 - a) + part[:, :, :3] * a).astype(np.uint8)


def render_layers(kit: Path, work: Path, date: str, chromium: str | None, names: list[str], subs: list[str]):
    style = css(kit)
    logo = (kit / "assets/bl-logo.png").as_uri()
    hud = (f"<div class='bug'><img class='logo' src='{logo}'><div class='rl'></div><div class='dt2'>{date}</div></div>"
           "<div class='a foot'>เนื้อหาเพื่อการศึกษา · การลงทุนมีความเสี่ยงสูง ไม่ใช่คำแนะนำการลงทุน</div>")
    pages = {"hud": hud, "cover": cover_html()}
    pages.update({n: card_html(n) for n in names})
    pages.update({f"sub{i}": f"<div class='a sub'><span>{h}</span></div>" for i, h in enumerate(subs)})
    out, wide = {}, []
    work.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        page = browser.new_page(viewport={"width": W, "height": H})
        for name, body in pages.items():
            f = work / f"{name}.html"
            f.write_text(f"<!doctype html><meta charset='utf-8'><style>{style}</style><body>{body}", encoding="utf-8")
            page.goto(f.as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready.then(()=>true)")
            page.wait_for_timeout(60)
            box = page.evaluate("(()=>{const s=document.querySelector('.sub span');return s?s.getBoundingClientRect().width:0})()")
            if box > 960:
                wide.append((name, round(box)))
            out[name] = Layer(page.screenshot(omit_background=True))
        browser.close()
    if wide:
        raise SystemExit(f"subtitle wider than 960px: {wide}")
    return out


class Clip:
    def __init__(self, path: Path):
        cap = cv2.VideoCapture(str(path))
        self.fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.frames = []
        while True:
            ok, f = cap.read()
            if not ok:
                break
            self.frames.append(cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 97])[1])
        cap.release()
        if not self.frames:
            raise SystemExit(f"cannot read {path}")

    def get(self, f_rel: int, dur: int) -> np.ndarray:
        n = len(self.frames)
        need = dur * self.fps / FPS
        i = round(f_rel * self.fps / FPS) if n >= need else round(f_rel / max(1, dur - 1) * (n - 1))
        return self.frame(min(n - 1, i))

    def frame(self, i: int) -> np.ndarray:
        return cv2.imdecode(self.frames[i], cv2.IMREAD_COLOR)


def cover_resize(img: np.ndarray) -> np.ndarray:
    s = max(W / img.shape[1], H / img.shape[0])
    img = cv2.resize(img, (round(img.shape[1] * s), round(img.shape[0] * s)), interpolation=cv2.INTER_LANCZOS4)
    x, yy = (img.shape[1] - W) // 2, (img.shape[0] - H) // 2
    return img[yy:yy + H, x:x + W]


def zoom(frame: np.ndarray, z: float) -> np.ndarray:
    m = cv2.getRotationMatrix2D((W / 2, H / 2), 0, z)
    return cv2.warpAffine(frame, m, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def ffprobe_dur(path: Path) -> float:
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], text=True))


def mix_audio(voice: Path, bgm: Path | None, sfx_dir: Path | None, hits: list, out: Path, dur: float) -> None:
    inputs, filters, labels = ["-i", str(voice)], ["[0:a]aresample=48000,apad[v]"], ["[v]"]
    if bgm:
        inputs += ["-stream_loop", "-1", "-i", str(bgm)]
        filters.append("[1:a]aresample=48000,volume=0.060,afade=t=in:st=0:d=0.8[bgm]")
        labels.append("[bgm]")
    for t, name, vol in hits if sfx_dir else []:
        wav = sfx_dir / name
        if not wav.exists():
            raise SystemExit(f"missing SFX {wav}")
        i = len(labels)
        inputs += ["-i", str(wav)]
        ms = max(0, round(t * 1000))
        filters.append(f"[{i}:a]aresample=48000,volume={vol},adelay={ms}|{ms}[s{i}]")
        labels.append(f"[s{i}]")
    pre = out.with_name("_pre.wav")
    graph = ";".join(filters) + f";{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0,atrim=0:{dur:.3f}[m]"
    ff = ["ffmpeg", "-hide_banner", "-y"]
    subprocess.run([*ff, "-loglevel", "error", *inputs, "-filter_complex", graph, "-map", "[m]", "-ar", "48000", "-ac", "2", str(pre)], check=True)
    target = "loudnorm=I=-14.0:TP=-1.5:LRA=9"
    first = subprocess.run([*ff, "-i", str(pre), "-af", target + ":print_format=json", "-f", "null", "-"], capture_output=True, text=True, check=True)
    st = json.loads(re.search(r"\{\s*\"input_i\".*?\}", first.stderr, re.S).group(0))
    second = (f"{target}:measured_I={st['input_i']}:measured_TP={st['input_tp']}:measured_LRA={st['input_lra']}:"
              f"measured_thresh={st['input_thresh']}:offset={st['target_offset']}:linear=true")
    subprocess.run([*ff, "-loglevel", "error", "-i", str(pre), "-af", second, "-ar", "48000", "-c:a", "aac", "-b:a", "192k", str(out)], check=True)
    pre.unlink()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kit", type=Path, required=True, help="folder with assets/")
    ap.add_argument("--footage", type=Path, required=True, help="folder of clips made by cut_footage.py")
    ap.add_argument("--voice", type=Path, required=True)
    ap.add_argument("--esma", type=Path, required=True, help="ESMA page screenshot")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cues", type=Path, default=HERE / "cues.json")
    ap.add_argument("--bgm", type=Path, default=ASSETS / "channel-music-10/full_tracks_m4a/BL10_Obsidian_Gold_Signature_Full.m4a")
    ap.add_argument("--sfx-dir", type=Path, default=ASSETS / "sfx-mass-pack/curated-48k")
    ap.add_argument("--no-audio-extras", action="store_true", help="voice only (layout tests)")
    ap.add_argument("--chromium")
    ap.add_argument("--date", default="24 DEC 26")
    ap.add_argument("--stills", type=float, nargs="*", help="write single frames at these seconds instead of a video")
    a = ap.parse_args()
    a.kit, a.voice, a.out, a.footage = a.kit.resolve(), a.voice.resolve(), a.out.resolve(), a.footage.resolve()
    if a.no_audio_extras:
        a.bgm = a.sfx_dir = None
    elif not (a.bgm.exists() and a.sfx_dir.is_dir()):
        raise SystemExit("BGM or SFX folder missing; pass --bgm/--sfx-dir or --no-audio-extras")

    cues = json.loads(a.cues.read_text())  # {line: [chunk start seconds, ...]}
    order = list(SUBS)
    line_t = {k: cues[k][0] for k in order}
    total = ffprobe_dur(a.voice) + 0.6
    nframes = round(total * FPS)

    chunks = []  # (start frame, html)
    for k in order:
        chunks += [(round(t * FPS), html) for t, (_, html) in zip(cues[k], SUBS[k], strict=True)]
    names = sorted({c for s in SHOTS for _, c in s[3]})
    layers = render_layers(a.kit, a.out / "layers", a.date, a.chromium, names, [h for _, h in chunks])

    clips = {k: Clip(a.footage / f"{k}.mp4") for k in CLIPS}
    stills = {"red": clips["wipe"].frame(0), "esma": cover_resize(cv2.imread(str(a.esma)))}
    shot_f = [0 if i == 0 else round(line_t[s[0]] * FPS) for i, s in enumerate(SHOTS)] + [nframes]
    state_f = [[(round(line_t[line] * FPS), c) for line, c in s[3]] for s in SHOTS]

    def background(i: int, f: int) -> np.ndarray:
        _, bg, dark, _ = SHOTS[i]
        dur, rel = shot_f[i + 1] - shot_f[i], f - shot_f[i]
        if bg in stills:
            frame = zoom(stills[bg], 1.0 + 0.04 * rel / max(1, dur))
        else:
            frame = clips[bg].get(rel, dur)
        return frame if dark == 1.0 else cv2.convertScaleAbs(frame, alpha=dark)

    def compose(f: int) -> np.ndarray:
        if f < COVER_F:
            frame = cover_base(zoom(stills["red"], 1.0 + 0.05 * f / COVER_F))
            layers["cover"].paint(frame)
            layers["hud"].paint(frame)
            return frame
        i = max(j for j in range(len(SHOTS)) if shot_f[j] <= f)
        frame = background(i, f)
        state = [(t, c) for t, c in state_f[i] if t <= f]
        if state:
            t, c = state[-1]
            u = min(1.0, (f - t + 1) / 7)
            if c.startswith(("f", "m", "c", "quiz")):
                layers[c].paint(frame, alpha=u if len(state) == 1 else 1.0, dy=(1 - u) * 24 if len(state) == 1 else 0)
            else:
                layers[c].paint(frame, alpha=u, dy=(1 - u) * 30)
        layers["hud"].paint(frame)
        live = [n for n, (t, _) in enumerate(chunks) if t <= f]
        if live:
            u = min(1.0, (f - chunks[live[-1]][0] + 1) / 6)
            layers[f"sub{live[-1]}"].paint(frame, alpha=u, scale=0.86 + 0.14 * u)
        if f < COVER_F + WIPE_F:
            u = (f - COVER_F + 1) / WIPE_F
            xs, ys = np.meshgrid(np.arange(W), np.arange(H))
            keep = (xs + ys * 0.35) > u * (W + H * 0.35)
            old = compose(COVER_F - 1)
            frame[keep] = old[keep]
        return frame

    cv2.imwrite(str(a.out / "EP81_cover.jpg"), compose(COVER_F - 1), [cv2.IMWRITE_JPEG_QUALITY, 92])
    if a.stills is not None:
        for t in a.stills:
            cv2.imwrite(str(a.out / f"still_{t:05.1f}.jpg"), compose(min(nframes - 1, round(t * FPS))), [cv2.IMWRITE_JPEG_QUALITY, 90])
        return

    audio = a.out / "EP81_audio.m4a"
    hits = [(0.1, "whoosh_clean_03.wav", 0.42), (COVER_F / FPS, "impact_deep_whoosh_02.wav", 0.38),
            (line_t["PATTERN-3"], "pop_alert_03.wav", 0.45), (line_t["CONTEXT-2"], "shutter_modern_01.wav", 0.44),
            (line_t["CONTEXT-3"], "stamp_thud_05.wav", 0.46), (line_t["MAIN-3"], "switch_ui_05.wav", 0.45),
            (line_t["MAIN-8"], "ding_bright_01.wav", 0.48), (line_t["CURIOSITY-2"], "impact_sub_03.wav", 0.40),
            (line_t["CURIOSITY-3"], "click_mouse_04.wav", 0.48), (line_t["SUMMARY-4"], "pop_alert_03.wav", 0.45)]
    mix_audio(a.voice, a.bgm, a.sfx_dir, hits, audio, nframes / FPS)

    mp4 = a.out / "EP81_BL_lot-size.mp4"
    enc = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
         "-r", str(FPS), "-i", "-", "-i", str(audio), "-vf", "scale=out_color_matrix=bt709,format=yuv420p",
         "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-colorspace", "bt709", "-color_primaries", "bt709",
         "-color_trc", "bt709", "-c:a", "copy", "-movflags", "+faststart", str(mp4)],
        stdin=subprocess.PIPE)
    sheet, marks = [], {min(nframes - 1, t + 20) for t in shot_f[:-1] for t in [t]} | {COVER_F - 1}
    marks |= {min(nframes - 1, t + 12) for states in state_f for t, _ in states}
    for f in range(nframes):
        frame = compose(f)
        enc.stdin.write(frame.tobytes())
        if f in marks:
            sheet.append(cv2.resize(frame, (270, 480), interpolation=cv2.INTER_AREA))
    enc.stdin.close()
    if enc.wait():
        raise SystemExit("ffmpeg encode failed")
    cols = 8
    sheet += [np.zeros((480, 270, 3), np.uint8)] * (-len(sheet) % cols)
    cv2.imwrite(str(a.out / "EP81_qc.jpg"), np.vstack([np.hstack(sheet[i:i + cols]) for i in range(0, len(sheet), cols)]))
    print(f"OK {mp4} {ffprobe_dur(mp4):.2f}s")


if __name__ == "__main__":
    main()
