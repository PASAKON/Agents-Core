#!/usr/bin/env python3
"""SHA-256-pinned Winbox Session-1 helper for tools/line_group_post.py (#167).

Shipped into:
  C:\\Users\\passg\\MoonieXHQ\\Projects\\MoonieX\\LineAutomation\\state\\pipe_helpers\\line_keep_memo_and_relay.py

Modes:
  - peek: inspect LINE.exe state (logged_in_ready / login_required / not_running), capture shot-peek.png.
  - open-relay: refresh expired LoginWindow QR if needed, serve live QR on 127.0.0.1:18985 (bounded
    900s or 5s after login succeeds), launch Browser Home `line-desktop-win` via Console relay-home.mjs,
    and open a /relay request so the CEO scans QR from phone.
  - keep-memo-drytest: verify LINE.exe search -> header ("Keep Memo", hard-refusing MoonieX / BLACK
    LIQUIDITY) -> composer paste -> optional image clipboard staging (no Enter) -> optional canary send
    -> transcript movement -> clean search box clear (Ctrl+A + Delete; never Escape).

Windows UI/COM modules are imported lazily so pure helper logic stays testable on Linux.
"""
from __future__ import annotations

import argparse
import html
import http.server
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WIN_LINE_REPO = r"C:\Users\passg\MoonieXHQ\Projects\MoonieX\LineAutomation"
WIN_CONSOLE_REPO = r"C:\Users\passg\MoonieXHQ\Projects\MoonieX\Console"
DEFAULT_RELAY_HOME = "line-desktop-win"
DEFAULT_RELAY_PORT = 18985
DEFAULT_RELAY_TTL_S = 900
DEFAULT_QR_REFRESH_S = 2.0
DEFAULT_ACCOUNT_LABEL = "G. (Mentor.G)"
DEFAULT_RELAY_WHY = "LINE บน Winbox หลุด Login - สแกน QR เพื่อโพสต์กลุ่ม"

WINDOW_CLASS_MAIN = "AllInOneWindow"
WINDOW_CLASS_LOGIN = "LoginWindow"
SEARCH_FIELD_CLASS = "LcTextField"
CHAT_LIST_CLASS = "LcListView"
MSG_INPUT_CLASS = "AutoSuggestTextArea"

MIN_CHAT_ROW_HEIGHT_PX = 50
MIN_SEARCH_DIFF_PX = 6.0
MIN_COMPOSER_DIFF_PX = 10.0
MIN_CHAT_DIFF_PX = 20.0
MAX_IMAGE_DIM_PX = 2048

DEFAULT_TESSERACT_EXE = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
MAX_UIA_DEPTH = 4
MAX_UIA_NODES = 80
HEAVY_UIA_CONTAINERS = frozenset({
    "ListControl",
    "ListItemControl",
    "TableControl",
    "DataGridControl",
    "DocumentControl",
    "TreeControl",
})
FORBIDDEN_KEEP_MEMO_TOKENS = ("mooniex", "black liquidity", "tttm", "tradetothemoon")
EXPIRED_QR_PHRASES = ("no longer valid", "update the qr", "qr code expired", "ไม่สามารถใช้ได้", "อัปเดต qr")
_CODE_4_RE = re.compile(r"\b(\d{4})\b")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def needs_qr_refresh(texts: list[str]) -> bool:
    """Return True when LoginWindow texts indicate an expired QR code."""
    joined = " ".join(str(t or "") for t in texts).lower()
    return any(p in joined for p in EXPIRED_QR_PHRASES)


def extract_verification_code(texts: list[str]) -> str:
    """Extract a 4-digit smartphone verification code if shown in LoginWindow UIA text."""
    for raw in texts:
        t = str(raw or "").strip()
        if not t or len(t) > 64:
            continue
        m = _CODE_4_RE.search(t)
        if m:
            code = m.group(1)
            # Skip common year tokens like 2025..2035.
            if 2020 <= int(code) <= 2039:
                continue
            return code
    return ""


def is_keep_memo_header_safe(candidates: list[str]) -> tuple[bool, str]:
    """Verify shallow-UIA header candidates strictly match Keep Memo and NEVER a real group."""
    cleaned = [str(c or "").strip() for c in candidates if str(c or "").strip()]
    lows = [c.lower() for c in cleaned]
    for c, low in zip(cleaned, lows):
        if any(bad in low for bad in FORBIDDEN_KEEP_MEMO_TOKENS):
            return False, f"forbidden_room_detected:{c[:40]}"
    for c, low in zip(cleaned, lows):
        if "keep memo" in low:
            return True, c
    return False, "keep_memo_header_not_found"


def render_qr_html(*, verification_code: str = "", status_text: str = "สแกน QR เพื่อเข้าสู่ระบบ LINE (G. / Mentor.G)") -> str:
    """Render minimal loopback HTML page consumed by Console /relay jsQR scanner."""
    safe_status = html.escape(status_text)
    safe_code = html.escape(verification_code)
    code_block = (
        f'<div class="code">รหัสยืนยันบนมือถือ: <strong>{safe_code}</strong></div>'
        if safe_code
        else ""
    )
    return (
        "<!doctype html><html lang='th'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>LINE QR Code Login</title>"
        "<style>"
        "body{margin:0;background:#0d1419;color:#f1f5f9;font-family:sans-serif;"
        "display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:100vh;padding:16px;text-align:center}"
        ".card{background:#16222c;border:1px solid #2b3d4c;border-radius:16px;padding:16px;max-width:420px;width:100%}"
        "img{max-width:100%;border-radius:10px;background:#fff;margin:10px 0}"
        ".code{margin:8px 0;padding:8px 12px;border-radius:10px;background:#1e3a5f;font-size:18px;letter-spacing:0.12em}"
        "button{margin-top:8px;padding:10px 18px;border:0;border-radius:10px;background:#06c755;color:#fff;font-weight:700;font-size:15px;cursor:pointer}"
        "</style></head><body><div class='card'>"
        f"<div id='status'>{safe_status}</div>"
        f"{code_block}"
        "<img id='qr' src='/qr.png?t=0' alt='LINE Login QR'>"
        "<div><button type='button' onclick=\"fetch('/refresh',{method:'POST'}).then(()=>setTimeout(reloadQr,600))\">รีเฟรช QR Code</button></div>"
        "</div><script>"
        "function reloadQr(){document.getElementById('qr').src='/qr.png?t='+Date.now();}"
        "setInterval(reloadQr,2000);"
        "</script></body></html>"
    )


def _norm_relay_by_session(by_session: str) -> str:
    raw = str(by_session or "").strip()
    if re.fullmatch(r"(?:cto|cmo|coo|cfo|cgo)-[0-9a-f]{4,}", raw, re.IGNORECASE):
        return raw
    return "cto-pipe167"


def build_relay_home_create_cmd(
    *,
    console_repo: str = WIN_CONSOLE_REPO,
    home: str = DEFAULT_RELAY_HOME,
    port: int = DEFAULT_RELAY_PORT,
) -> list[str]:
    return [
        "node",
        str(Path(console_repo) / "scripts" / "relay-home.mjs"),
        "create",
        home,
        "--label", "LINE Desktop Winbox (G. / Mentor.G)",
        "--url", f"http://127.0.0.1:{int(port)}/login/qrcode",
    ]


def build_relay_home_launch_cmd(
    *,
    console_repo: str = WIN_CONSOLE_REPO,
    home: str = DEFAULT_RELAY_HOME,
) -> list[str]:
    return [
        "node",
        str(Path(console_repo) / "scripts" / "relay-home.mjs"),
        "launch",
        home,
    ]


def build_relay_home_cmds(
    *,
    console_repo: str = WIN_CONSOLE_REPO,
    home: str = DEFAULT_RELAY_HOME,
    port: int = DEFAULT_RELAY_PORT,
) -> list[list[str]]:
    return [
        build_relay_home_create_cmd(console_repo=console_repo, home=home, port=port),
        build_relay_home_launch_cmd(console_repo=console_repo, home=home),
    ]


def build_relay_open_cmd(
    *,
    console_repo: str = WIN_CONSOLE_REPO,
    home: str = DEFAULT_RELAY_HOME,
    port: int = DEFAULT_RELAY_PORT,
    account: str = DEFAULT_ACCOUNT_LABEL,
    why: str = DEFAULT_RELAY_WHY,
    by_session: str = "cto-pipe167",
) -> list[str]:
    return [
        "node",
        str(Path(console_repo) / "scripts" / "relay-request.mjs"),
        "open",
        "--home", home,
        "--site", f"http://127.0.0.1:{int(port)}/login/qrcode",
        "--account", account,
        "--why", why,
        "--by", _norm_relay_by_session(by_session),
    ]


def line_ui_coords(bbox: tuple[int, int, int, int]) -> dict[str, tuple[int, int]]:
    """Proven Winbox LINE.exe v26.3 (Qt6) relative coordinates from window bbox."""
    x0, y0, x1, y1 = bbox
    w = max(1, x1 - x0)
    h = max(1, y1 - y0)
    composer = (x0 + 650, y1 - 88) if (w >= 1400 and h >= 700) else (x0 + int(w * 0.55), y0 + int(h * 0.86))
    return {
        "chats_tab": (x0 + 31, y0 + 104),
        "all_subtab": (x0 + 76, y0 + 24),
        "search_box": (x0 + 195, y0 + 82),
        "first_result": (x0 + 210, y0 + 166),
        "composer": composer,
    }


def _clamp_crop(box: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    w = max(2, int(width))
    h = max(2, int(height))
    left = max(0, min(w - 1, int(box[0])))
    top = max(0, min(h - 1, int(box[1])))
    right = max(left + 1, min(w, int(box[2])))
    bottom = max(top + 1, min(h, int(box[3])))
    return (left, top, right, bottom)


def line_ui_crops(width: int, height: int) -> dict[str, tuple[int, int, int, int]]:
    """Cropped regions so Qt6 pixel diffs stay strong even on 1920x1040 maximized windows."""
    w = max(2, int(width))
    h = max(2, int(height))
    return {
        "search": _clamp_crop((70, 56, min(w, 360), 112), w, h),
        "composer": _clamp_crop((365, max(0, h - 150), w - 10, h - 20), w, h),
        "chat": _clamp_crop((365, 65, w - 10, max(120, h - 160)), w, h),
        "header": _clamp_crop((375, 8, min(w, 1050), 60), w, h),
    }


def discover_line_exe(candidates: list[Path] | None = None) -> Path | None:
    """Locate LINE.exe on Winbox for cold-start launch when closed."""
    import glob as _glob

    if candidates is not None:
        for p in candidates:
            if p.is_file():
                return p
        return None
    fixed = [
        Path(r"C:\Users\passg\AppData\Local\LINE\bin\current\LINE.exe"),
        Path(r"C:\Program Files (x86)\LINE\bin\LINE.exe"),
        Path(r"C:\Program Files\LINE\bin\LINE.exe"),
    ]
    for p in fixed:
        if p.is_file():
            return p
    globbed = sorted(_glob.glob(r"C:\Users\passg\AppData\Local\LINE\bin\*\LINE.exe"), reverse=True)
    for g in globbed:
        gp = Path(g)
        if gp.is_file():
            return gp
    return None


def _run_header_ocr_crop(
    im: Any,
    box: tuple[int, int, int, int],
    tmp_crop: Path,
    *,
    tesseract_exe: str,
    runner: Any,
    image_cls: Any,
) -> str:
    crop = im.crop(box).convert("L")
    up = crop.resize((crop.width * 2, crop.height * 2), image_cls.LANCZOS)
    up.save(tmp_crop, "PNG")
    cp = runner(
        [tesseract_exe, str(tmp_crop), "stdout", "-l", "eng+tha", "--psm", "7"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    if getattr(cp, "returncode", 1) != 0:
        return ""
    return " ".join(str(getattr(cp, "stdout", "") or "").split()).strip()


def ocr_header_from_window_image(
    img_path: Path,
    *,
    tesseract_exe: str = DEFAULT_TESSERACT_EXE,
    run_fn: Any = None,
) -> str:
    """OCR the Qt6 chat header crop upscaled 2x, with an icon-trimmed fallback pass."""
    if not img_path.is_file():
        return ""
    if run_fn is None and not Path(tesseract_exe).is_file():
        return ""
    from PIL import Image

    tmp_crop = img_path.with_name(f".{img_path.stem}-hdr-ocr.png")
    try:
        runner = run_fn or subprocess.run
        with Image.open(img_path) as im:
            primary_box = line_ui_crops(im.width, im.height)["header"]
            text = _run_header_ocr_crop(
                im,
                primary_box,
                tmp_crop,
                tesseract_exe=tesseract_exe,
                runner=runner,
                image_cls=Image,
            )
            if not text or not any(ch.isalnum() for ch in text):
                toolbar = text == "="
                fallback_box = _clamp_crop((398, 12, min(im.width, 900), 52), im.width, im.height)
                text = _run_header_ocr_crop(
                    im,
                    fallback_box,
                    tmp_crop,
                    tesseract_exe=tesseract_exe,
                    runner=runner,
                    image_cls=Image,
                )
                if toolbar and text == "=" and im.height >= 97:
                    text = _run_header_ocr_crop(
                        im, (395, 66, min(im.width, 875), 97), tmp_crop,
                        tesseract_exe=tesseract_exe, runner=runner, image_cls=Image,
                    )
            return text
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            tmp_crop.unlink(missing_ok=True)
        except OSError:
            pass


def pixel_diff_score(
    img_a: Any,
    img_b: Any,
    *,
    step: int = 3,
    channel_tolerance: int = 8,
) -> float:
    """Count sampled RGB pixels whose max channel delta exceeds channel_tolerance."""
    a = img_a.convert("RGB")
    b = img_b.convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size)
    stride = max(1, int(step))
    tol = max(0, int(channel_tolerance))
    w, h = a.size
    pa = a.load()
    pb = b.load()
    changed = 0
    for y in range(0, h, stride):
        for x in range(0, w, stride):
            ra, ga, ba = pa[x, y][:3]
            rb, gb, bb = pb[x, y][:3]
            if abs(ra - rb) > tol or abs(ga - gb) > tol or abs(ba - bb) > tol:
                changed += 1
    return float(changed)


def _capture_bbox(bbox: tuple[int, int, int, int] | None, out_path: Path | None = None) -> Any:
    from PIL import ImageGrab

    img = ImageGrab.grab(bbox=bbox) if bbox else ImageGrab.grab()
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_path, "PNG")
    return img


def _win_rect_tuple(ctrl: Any) -> tuple[int, int, int, int] | None:
    try:
        r = ctrl.BoundingRectangle
        if r.right > r.left and r.bottom > r.top:
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        return None
    return None


def _read_account_sentinel(state_dir: Path) -> str:
    p = state_dir / "account_confirmed.txt"
    if not p.is_file():
        return ""
    return p.read_text(encoding="utf-8", errors="ignore").strip()


def _find_top_window(auto: Any, class_name: str) -> Any | None:
    try:
        for w in auto.GetRootControl().GetChildren():
            try:
                if (w.ClassName or "") == class_name:
                    return w
            except Exception:
                continue
    except Exception:
        return None
    return None


def _is_main_logged_in_window(auto: Any) -> Any | None:
    win = _find_top_window(auto, WINDOW_CLASS_MAIN)
    if win is None:
        return None
    # Verify it is not a collapsed/zero-size login stub.
    bbox = _win_rect_tuple(win)
    if bbox and (bbox[2] - bbox[0]) >= 300 and (bbox[3] - bbox[1]) >= 300:
        return win
    return None


def _shallow_texts(
    root: Any,
    max_depth: int = MAX_UIA_DEPTH,
    max_items: int = MAX_UIA_NODES,
    max_nodes: int = MAX_UIA_NODES,
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    stack = [(root, 0)]
    nodes_seen = 0
    while stack and len(out) < max_items and nodes_seen < max_nodes:
        node, depth = stack.pop(0)
        nodes_seen += 1
        if depth > max_depth:
            continue
        ctype = ""
        try:
            ctype = str(node.ControlTypeName or "")
            name = (node.Name or "").strip()
            if name and name not in seen and len(name) <= 120:
                seen.add(name)
                out.append(name)
        except Exception:
            pass
        if depth >= max_depth or (depth > 0 and ctype in HEAVY_UIA_CONTAINERS):
            continue
        try:
            for ch in node.GetChildren():
                stack.append((ch, depth + 1))
        except Exception:
            continue
    return out


def _find_descendant_by_class(
    parent: Any,
    class_name: str,
    max_depth: int = MAX_UIA_DEPTH,
    max_nodes: int = MAX_UIA_NODES,
) -> Any | None:
    stack = [(parent, 0)]
    nodes_seen = 0
    while stack and nodes_seen < max_nodes:
        node, depth = stack.pop(0)
        nodes_seen += 1
        if depth > max_depth:
            continue
        ctype = ""
        try:
            if (node.ClassName or "") == class_name:
                return node
            ctype = str(node.ControlTypeName or "")
        except Exception:
            pass
        if depth >= max_depth or (depth > 0 and ctype in HEAVY_UIA_CONTAINERS):
            continue
        try:
            for ch in node.GetChildren():
                stack.append((ch, depth + 1))
        except Exception:
            continue
    return None


def _iter_bounded_children(ctrl: Any, max_siblings: int = 10) -> list[Any]:
    """Walk at most max_siblings children without forcing Qt6 to enumerate a long list."""
    limit = max(0, int(max_siblings))
    if ctrl is None or limit == 0:
        return []
    out: list[Any] = []
    first_fn = getattr(ctrl, "GetFirstChildControl", None)
    if callable(first_fn):
        try:
            node = first_fn()
            while node is not None and len(out) < limit:
                out.append(node)
                next_fn = getattr(node, "GetNextSiblingControl", None)
                if not callable(next_fn):
                    break
                node = next_fn()
            return out
        except Exception:
            pass
    try:
        return list(ctrl.GetChildren())[:limit]
    except Exception:
        return []


def _activate_window(win: Any) -> None:
    try:
        win.SetActive()
    except Exception:
        pass
    try:
        win.SetTopmost(True)
        win.SetTopmost(False)
    except Exception:
        pass
    time.sleep(0.2)


def _click_center(auto: Any, rect: Any) -> None:
    auto.Click((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)


def _set_clipboard_image(image_path: Path) -> None:
    import win32clipboard
    from PIL import Image

    img = Image.open(image_path)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.convert("RGBA").split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    w, h = img.size
    if max(w, h) > MAX_IMAGE_DIM_PX:
        scale = MAX_IMAGE_DIM_PX / max(w, h)
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "BMP")
    dib = buf.getvalue()[14:]
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib)
    finally:
        win32clipboard.CloseClipboard()


def _preserve_clipboard_all(auto: Any):
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        import win32clipboard

        saved_text = None
        saved_image = None
        try:
            saved_text = auto.GetClipboardText()
        except Exception:
            pass
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_DIB):
                    saved_image = win32clipboard.GetClipboardData(win32clipboard.CF_DIB)
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
        try:
            yield
        finally:
            time.sleep(0.05)
            try:
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    if saved_image is not None:
                        win32clipboard.SetClipboardData(win32clipboard.CF_DIB, saved_image)
                    if saved_text:
                        win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, saved_text)
                finally:
                    win32clipboard.CloseClipboard()
            except Exception:
                pass

    return _ctx()


def _click_qr_refresh(auto: Any, login_win: Any) -> None:
    # Bounded UIA walk; fallback to LoginWindow center ratio.
    stack = [(login_win, 0)]
    nodes_seen = 0
    while stack and nodes_seen < MAX_UIA_NODES:
        node, depth = stack.pop(0)
        nodes_seen += 1
        if depth > MAX_UIA_DEPTH:
            continue
        ctype = ""
        try:
            ctype = str(node.ControlTypeName or "")
            if ctype == "ButtonControl":
                low = (node.Name or "").lower()
                if any(k in low for k in ("update", "refresh", "reload", "อัปเดต", "รีเฟรช")):
                    _click_center(auto, node.BoundingRectangle)
                    time.sleep(0.8)
                    return
        except Exception:
            pass
        if depth >= MAX_UIA_DEPTH or (depth > 0 and ctype in HEAVY_UIA_CONTAINERS):
            continue
        try:
            for ch in node.GetChildren():
                stack.append((ch, depth + 1))
        except Exception:
            continue
    bbox = _win_rect_tuple(login_win)
    if bbox:
        cx = (bbox[0] + bbox[2]) // 2
        cy = bbox[1] + int((bbox[3] - bbox[1]) * 0.56)
        auto.Click(cx, cy)
        time.sleep(0.8)


def run_peek(job: dict[str, Any]) -> int:
    import uiautomation as auto

    shot_dir = Path(job["shot_dir"])
    shot_dir.mkdir(parents=True, exist_ok=True)
    result_path = Path(job["result_json"])
    state_dir = Path(job.get("state_dir") or Path(WIN_LINE_REPO) / "state")
    sentinel = _read_account_sentinel(state_dir)

    main_win = _is_main_logged_in_window(auto)
    if main_win is not None:
        _activate_window(main_win)
        time.sleep(0.25)
        bbox = _win_rect_tuple(main_win)
        shot_peek = shot_dir / "shot-peek.png"
        _capture_bbox(bbox, shot_peek)
        _write_json_atomic(result_path, {
            "ok": True,
            "line_state": "logged_in_ready",
            "account_sentinel": sentinel,
            "detected_texts": [],
            "verification_code": "",
            "shot_peek": str(shot_peek),
            "ts": _utc_now_iso(),
        })
        return 0

    login_win = _find_top_window(auto, WINDOW_CLASS_LOGIN)
    if login_win is not None:
        texts = _shallow_texts(login_win)
        bbox = _win_rect_tuple(login_win)
        shot_peek = shot_dir / "shot-peek.png"
        _capture_bbox(bbox, shot_peek)
        _write_json_atomic(result_path, {
            "ok": True,
            "line_state": "login_required",
            "account_sentinel": sentinel,
            "detected_texts": texts[:40],
            "verification_code": extract_verification_code(texts),
            "needs_refresh": needs_qr_refresh(texts),
            "shot_peek": str(shot_peek),
            "ts": _utc_now_iso(),
        })
        return 0

    launched = False
    exe_path_str = ""
    if job.get("launch_if_closed", True):
        exe = discover_line_exe()
        if exe is not None:
            exe_path_str = str(exe)
            try:
                subprocess.Popen([str(exe)], creationflags=0x00000008)
                launched = True
            except OSError:
                launched = False

    _write_json_atomic(result_path, {
        "ok": True,
        "line_state": "not_running",
        "launched": launched,
        "exe_path": exe_path_str,
        "account_sentinel": sentinel,
        "detected_texts": [],
        "verification_code": "",
        "shot_peek": "",
        "ts": _utc_now_iso(),
    })
    return 0


def run_open_relay(job: dict[str, Any]) -> int:
    import uiautomation as auto

    shot_dir = Path(job["shot_dir"])
    shot_dir.mkdir(parents=True, exist_ok=True)
    result_path = Path(job["result_json"])
    helper_dir = Path(WIN_LINE_REPO) / "state" / "pipe_helpers"
    helper_dir.mkdir(parents=True, exist_ok=True)
    qr_path = helper_dir / "live_login_qr.png"
    relay_port = int(job.get("relay_port") or DEFAULT_RELAY_PORT)
    relay_ttl_s = int(job.get("relay_ttl_s") or DEFAULT_RELAY_TTL_S)
    by_session = str(job.get("by_session") or "coo-pipe")
    console_repo = str(job.get("console_repo") or WIN_CONSOLE_REPO)
    home = str(job.get("relay_home") or DEFAULT_RELAY_HOME)

    shared: dict[str, Any] = {"code": "", "status": "สแกน QR เพื่อเข้าสู่ระบบ LINE (G. / Mentor.G)", "stop": False}

    def refresh_qr() -> None:
        lw = _find_top_window(auto, WINDOW_CLASS_LOGIN)
        if lw is None:
            return
        _activate_window(lw)
        _click_qr_refresh(auto, lw)
        texts = _shallow_texts(lw)
        shared["code"] = extract_verification_code(texts)
        _capture_bbox(_win_rect_tuple(lw), qr_path)

    login_win = _find_top_window(auto, WINDOW_CLASS_LOGIN)
    if login_win is not None:
        _activate_window(login_win)
        texts = _shallow_texts(login_win)
        if needs_qr_refresh(texts):
            _click_qr_refresh(auto, login_win)
            texts = _shallow_texts(login_win)
        shared["code"] = extract_verification_code(texts)
        _capture_bbox(_win_rect_tuple(login_win), qr_path)
        _capture_bbox(_win_rect_tuple(login_win), shot_dir / "shot-peek.png")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            route = self.path.split("?", 1)[0]
            if route == "/qr.png":
                if not qr_path.is_file():
                    self.send_response(404)
                    self.end_headers()
                    return
                data = qr_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if route not in ("/", "/login/qrcode"):
                self.send_response(404)
                self.end_headers()
                return
            body = render_qr_html(verification_code=shared["code"], status_text=shared["status"]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            if self.path.startswith("/refresh"):
                refresh_qr()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            self.send_response(404)
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", relay_port), Handler)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    norm_by = _norm_relay_by_session(by_session)
    by_role, by_sid = norm_by.split("-", 1)
    relay_env = {**os.environ, "CXO_ROLE": by_role.lower(), "CXO_SESSION_ID": by_sid}
    create_cmd, launch_cmd = build_relay_home_cmds(console_repo=console_repo, home=home, port=relay_port)
    # Ignore non-zero when Browser Home already exists; launch follows unconditionally.
    subprocess.run(create_cmd, check=False, timeout=45, capture_output=True, text=True, env=relay_env)
    subprocess.run(launch_cmd, check=False, timeout=45, capture_output=True, text=True, env=relay_env)
    open_cp = subprocess.run(
        build_relay_open_cmd(console_repo=console_repo, home=home, port=relay_port, by_session=norm_by),
        check=False,
        timeout=45,
        capture_output=True,
        text=True,
        env=relay_env,
    )
    open_out = ((open_cp.stdout or "") + "\n" + (open_cp.stderr or "")).strip()
    m_rq = re.search(r"rq-[A-Za-z0-9-]+", open_out)
    rq_id = m_rq.group(0) if m_rq else ""

    _write_json_atomic(result_path, {
        "ok": open_cp.returncode == 0,
        "rq_id": rq_id,
        "port": relay_port,
        "home": home,
        "account": DEFAULT_ACCOUNT_LABEL,
        "url": "https://terminal.mooniex.com/relay",
        "verification_code": shared["code"],
        "open_exit": open_cp.returncode,
        "ts": _utc_now_iso(),
    })

    # Keep serving live QR up to relay_ttl_s or 5s after LINE becomes logged_in_ready.
    deadline = time.monotonic() + relay_ttl_s
    logged_in_at: float | None = None
    try:
        while time.monotonic() < deadline:
            if _is_main_logged_in_window(auto) is not None:
                shared["status"] = "เข้าสู่ระบบ LINE สำเร็จแล้ว"
                if logged_in_at is None:
                    logged_in_at = time.monotonic()
                if time.monotonic() - logged_in_at >= 5.0:
                    break
            else:
                lw = _find_top_window(auto, WINDOW_CLASS_LOGIN)
                if lw is not None:
                    texts = _shallow_texts(lw)
                    if needs_qr_refresh(texts):
                        _click_qr_refresh(auto, lw)
                        texts = _shallow_texts(lw)
                    shared["code"] = extract_verification_code(texts)
                    _capture_bbox(_win_rect_tuple(lw), qr_path)
            time.sleep(DEFAULT_QR_REFRESH_S)
    finally:
        server.shutdown()
        server.server_close()
    return 0


def run_keep_memo_drytest(job: dict[str, Any]) -> int:
    import uiautomation as auto

    shot_dir = Path(job["shot_dir"])
    shot_dir.mkdir(parents=True, exist_ok=True)
    result_path = Path(job["result_json"])
    post_key = str(job.get("post_key") or "drytest")
    image_path = Path(job["image_path"]) if job.get("image_path") else None
    no_send = bool(job.get("keep_memo_no_send", False))

    win = _is_main_logged_in_window(auto)
    if win is None:
        _write_json_atomic(result_path, {
            "ok": False,
            "error": "line_not_logged_in",
            "ts": _utc_now_iso(),
        })
        return 1

    search = _find_descendant_by_class(win, SEARCH_FIELD_CLASS)
    search_diff = 0.0
    composer_diff = 0.0
    chat_diff = 0.0
    image_staged = False
    canary_sent = False
    header_text = ""
    shot_open = shot_dir / "shot-keep-memo-open.png"
    shot_km = shot_dir / "shot-keep-memo.png"

    with _preserve_clipboard_all(auto):
        try:
            _activate_window(win)
            win_bbox = _win_rect_tuple(win) or (0, 0, 1920, 1040)
            coords = line_ui_coords(win_bbox)
            crops = line_ui_crops(win_bbox[2] - win_bbox[0], win_bbox[3] - win_bbox[1])

            # Navigate to Chats tab -> All sub-tab before searching (Qt6 v26.3 safe).
            auto.Click(*coords["chats_tab"])
            time.sleep(0.25)
            auto.Click(*coords["all_subtab"])
            time.sleep(0.25)

            if search is not None and _win_rect_tuple(search) is not None:
                _click_center(auto, search.BoundingRectangle)
            else:
                auto.Click(*coords["search_box"])
            time.sleep(0.2)
            auto.SendKeys("{Ctrl}a")
            auto.SendKeys("{Delete}")
            time.sleep(0.20)
            before_search = _capture_bbox(win_bbox).crop(crops["search"])
            auto.SetClipboardText("Keep Memo")
            time.sleep(0.25)
            auto.SendKeys("{Ctrl}v")
            time.sleep(1.3)

            after_search = _capture_bbox(win_bbox).crop(crops["search"])
            search_diff = pixel_diff_score(before_search, after_search)
            if search_diff < MIN_SEARCH_DIFF_PX:
                raise RuntimeError(f"search_diff_too_low:{search_diff:.2f}")

            fresh = _find_top_window(auto, WINDOW_CLASS_MAIN) or win
            chat_list = _find_descendant_by_class(fresh, CHAT_LIST_CLASS)
            chat_rows = []
            if chat_list is not None:
                try:
                    for ch in _iter_bounded_children(chat_list, max_siblings=10):
                        if ch.ControlTypeName != "ListItemControl":
                            continue
                        rect = ch.BoundingRectangle
                        if (rect.bottom - rect.top) >= MIN_CHAT_ROW_HEIGHT_PX and rect.right > rect.left:
                            chat_rows.append(ch)
                except Exception:
                    chat_rows = []

            if chat_rows:
                _click_center(auto, chat_rows[0].BoundingRectangle)
            else:
                auto.Click(*coords["first_result"])
            time.sleep(1.0)

            fresh = _find_top_window(auto, WINDOW_CLASS_MAIN) or win
            win_bbox = _win_rect_tuple(fresh) or win_bbox
            coords = line_ui_coords(win_bbox)
            crops = line_ui_crops(win_bbox[2] - win_bbox[0], win_bbox[3] - win_bbox[1])
            _capture_bbox(win_bbox, shot_open)

            candidates = _shallow_texts(fresh)
            ok_hdr, hdr_or_err = is_keep_memo_header_safe(candidates)
            if not ok_hdr and not hdr_or_err.startswith("forbidden_room_detected"):
                ocr_txt = ocr_header_from_window_image(shot_open)
                if ocr_txt:
                    ok_hdr, hdr_or_err = is_keep_memo_header_safe([ocr_txt])
            if not ok_hdr:
                raise RuntimeError(hdr_or_err)
            header_text = hdr_or_err

            # Stage/test image onto clipboard BEFORE pasting text canary so clipboard holds clean text during Enter.
            if image_path is not None and image_path.is_file():
                _set_clipboard_image(image_path)
                image_staged = True

            msg_input = _find_descendant_by_class(fresh, MSG_INPUT_CLASS)
            if msg_input is not None and _win_rect_tuple(msg_input) is not None:
                _click_center(auto, msg_input.BoundingRectangle)
            else:
                auto.Click(*coords["composer"])
            time.sleep(0.2)
            auto.SendKeys("{Ctrl}a")
            auto.SendKeys("{Delete}")
            time.sleep(0.15)
            before_comp = _capture_bbox(win_bbox).crop(crops["composer"])
            canary = f"[UIUX-CHECK-{post_key}]"
            auto.SetClipboardText(canary)
            time.sleep(0.25)
            auto.SendKeys("{Ctrl}v")
            time.sleep(0.4)
            after_comp = _capture_bbox(win_bbox).crop(crops["composer"])
            composer_diff = pixel_diff_score(before_comp, after_comp)
            if composer_diff < MIN_COMPOSER_DIFF_PX:
                raise RuntimeError(f"composer_diff_too_low:{composer_diff:.2f}")

            if no_send:
                auto.SendKeys("{Ctrl}a")
                auto.SendKeys("{Delete}")
                _capture_bbox(win_bbox, shot_km)
            else:
                before_chat = _capture_bbox(win_bbox).crop(crops["chat"])
                auto.SendKeys("{Enter}")
                time.sleep(1.0)
                after_chat_full = _capture_bbox(win_bbox, shot_km)
                chat_diff = pixel_diff_score(before_chat, after_chat_full.crop(crops["chat"]))
                canary_sent = True
                if chat_diff < MIN_CHAT_DIFF_PX:
                    raise RuntimeError(f"chat_diff_too_low:{chat_diff:.2f}")

            _write_json_atomic(result_path, {
                "ok": True,
                "header_text": header_text,
                "search_diff": round(search_diff, 2),
                "composer_diff": round(composer_diff, 2),
                "chat_diff": round(chat_diff, 2),
                "image_staged": image_staged,
                "canary_sent": canary_sent,
                "shot_open": str(shot_open),
                "shot_keep_memo": str(shot_km),
                "ts": _utc_now_iso(),
            })
            return 0
        except Exception as exc:  # noqa: BLE001
            try:
                _capture_bbox(_win_rect_tuple(_find_top_window(auto, WINDOW_CLASS_MAIN) or win), shot_km)
            except Exception:
                pass
            _write_json_atomic(result_path, {
                "ok": False,
                "error": str(exc),
                "header_text": header_text,
                "search_diff": round(search_diff, 2),
                "composer_diff": round(composer_diff, 2),
                "chat_diff": round(chat_diff, 2),
                "image_staged": image_staged,
                "canary_sent": canary_sent,
                "shot_open": str(shot_open) if shot_open.is_file() else "",
                "shot_keep_memo": str(shot_km) if shot_km.is_file() else "",
                "ts": _utc_now_iso(),
            })
            return 1
        finally:
            try:
                fresh = _find_top_window(auto, WINDOW_CLASS_MAIN) or win
                win_bbox = _win_rect_tuple(fresh) or (0, 0, 1920, 1040)
                srch = _find_descendant_by_class(fresh, SEARCH_FIELD_CLASS)
                if srch is not None and _win_rect_tuple(srch) is not None:
                    _click_center(auto, srch.BoundingRectangle)
                else:
                    auto.Click(*line_ui_coords(win_bbox)["search_box"])
                time.sleep(0.15)
                auto.SendKeys("{Ctrl}a")
                auto.SendKeys("{Delete}")
            except Exception:
                pass


def run_ocr_header(job: dict[str, Any]) -> int:
    img_path = Path(job["image_path"])
    result_path = Path(job["result_json"])
    text = ocr_header_from_window_image(
        img_path,
        tesseract_exe=str(job.get("tesseract_exe") or DEFAULT_TESSERACT_EXE),
    )
    _write_json_atomic(result_path, {
        "ok": any(ch.isalnum() for ch in text),
        "header_text": text,
        "image_path": str(img_path),
        "ts": _utc_now_iso(),
    })
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", required=True, choices=("peek", "open-relay", "keep-memo-drytest", "ocr-header"))
    ap.add_argument("--job-json", required=True)
    args = ap.parse_args(argv)
    job = json.loads(Path(args.job_json).read_text(encoding="utf-8-sig"))
    if args.mode == "peek":
        return run_peek(job)
    if args.mode == "open-relay":
        return run_open_relay(job)
    if args.mode == "ocr-header":
        return run_ocr_header(job)
    return run_keep_memo_drytest(job)


if __name__ == "__main__":
    raise SystemExit(main())
