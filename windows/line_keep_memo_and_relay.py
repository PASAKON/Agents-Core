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
MIN_COMPOSER_DIFF_PX = 4.0
MIN_CHAT_DIFF_PX = 4.0
MAX_IMAGE_DIM_PX = 2048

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
        "<title>LINE Desktop Winbox QR</title>"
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


def build_relay_home_cmd(
    *,
    console_repo: str = WIN_CONSOLE_REPO,
    home: str = DEFAULT_RELAY_HOME,
    port: int = DEFAULT_RELAY_PORT,
) -> list[str]:
    return [
        "node",
        str(Path(console_repo) / "scripts" / "relay-home.mjs"),
        "--name", home,
        "--label", "LINE Desktop Winbox (G. / Mentor.G)",
        "--url", f"http://127.0.0.1:{int(port)}/",
    ]


def build_relay_open_cmd(
    *,
    console_repo: str = WIN_CONSOLE_REPO,
    home: str = DEFAULT_RELAY_HOME,
    account: str = DEFAULT_ACCOUNT_LABEL,
    why: str = DEFAULT_RELAY_WHY,
    by_session: str = "coo-pipe",
) -> list[str]:
    return [
        "node",
        str(Path(console_repo) / "scripts" / "relay-request.mjs"),
        "open",
        "--home", home,
        "--account", account,
        "--why", why,
        "--by", by_session,
    ]


def pixel_diff_score(img_a: Any, img_b: Any) -> float:
    """Mean absolute grayscale difference (0..255) between two PIL images of equal size."""
    from PIL import ImageChops, ImageStat

    a = img_a.convert("L")
    b = img_b.convert("L")
    if a.size != b.size:
        b = b.resize(a.size)
    diff = ImageChops.difference(a, b)
    stat = ImageStat.Stat(diff)
    return float(stat.mean[0]) if stat.mean else 0.0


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


def _shallow_texts(root: Any, max_depth: int = 5, max_items: int = 80) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    stack = [(root, 0)]
    while stack and len(out) < max_items:
        node, depth = stack.pop(0)
        if depth > max_depth:
            continue
        try:
            name = (node.Name or "").strip()
            if name and name not in seen and len(name) <= 120:
                seen.add(name)
                out.append(name)
        except Exception:
            pass
        try:
            for ch in node.GetChildren():
                stack.append((ch, depth + 1))
        except Exception:
            continue
    return out


def _find_descendant_by_class(parent: Any, class_name: str, max_depth: int = 12) -> Any | None:
    stack = [(parent, 0)]
    while stack:
        node, depth = stack.pop(0)
        if depth > max_depth:
            continue
        try:
            if (node.ClassName or "") == class_name:
                return node
        except Exception:
            pass
        try:
            for ch in node.GetChildren():
                stack.append((ch, depth + 1))
        except Exception:
            continue
    return None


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
    # Prefer a UIA ButtonControl whose Name hints refresh/update; fallback to LoginWindow center ratio.
    stack = [(login_win, 0)]
    while stack:
        node, depth = stack.pop(0)
        if depth > 6:
            continue
        try:
            if node.ControlTypeName == "ButtonControl":
                low = (node.Name or "").lower()
                if any(k in low for k in ("update", "refresh", "reload", "อัปเดต", "รีเฟรช")):
                    _click_center(auto, node.BoundingRectangle)
                    time.sleep(0.8)
                    return
        except Exception:
            pass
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

    _write_json_atomic(result_path, {
        "ok": True,
        "line_state": "not_running",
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
            if self.path.startswith("/qr.png"):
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

    # Register/launch Browser Home & open /relay request before entering bounded capture loop.
    subprocess.run(
        build_relay_home_cmd(console_repo=console_repo, home=home, port=relay_port),
        check=False,
        timeout=45,
        capture_output=True,
        text=True,
    )
    open_cp = subprocess.run(
        build_relay_open_cmd(console_repo=console_repo, home=home, by_session=by_session),
        check=False,
        timeout=45,
        capture_output=True,
        text=True,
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
    if search is None:
        _write_json_atomic(result_path, {
            "ok": False,
            "error": "search_field_missing",
            "ts": _utc_now_iso(),
        })
        return 1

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
            win_bbox = _win_rect_tuple(win)
            before_search = _capture_bbox(win_bbox)

            _click_center(auto, search.BoundingRectangle)
            time.sleep(0.2)
            auto.SendKeys("{Ctrl}a")
            auto.SendKeys("{Delete}")
            auto.SetClipboardText("Keep Memo")
            time.sleep(0.25)
            auto.SendKeys("{Ctrl}v")
            time.sleep(1.2)

            after_search = _capture_bbox(win_bbox)
            search_diff = pixel_diff_score(before_search, after_search)
            if search_diff < MIN_SEARCH_DIFF_PX:
                raise RuntimeError(f"search_diff_too_low:{search_diff:.2f}")

            fresh = _find_top_window(auto, WINDOW_CLASS_MAIN) or win
            chat_list = _find_descendant_by_class(fresh, CHAT_LIST_CLASS)
            if chat_list is None:
                raise RuntimeError("chat_list_missing")

            chat_rows = []
            for ch in chat_list.GetChildren():
                if ch.ControlTypeName != "ListItemControl":
                    continue
                rect = ch.BoundingRectangle
                if (rect.bottom - rect.top) >= MIN_CHAT_ROW_HEIGHT_PX and rect.right > rect.left:
                    chat_rows.append(ch)
            if not chat_rows:
                raise RuntimeError("keep_memo_row_not_found")

            _click_center(auto, chat_rows[0].BoundingRectangle)
            time.sleep(1.0)

            fresh = _find_top_window(auto, WINDOW_CLASS_MAIN) or win
            _capture_bbox(_win_rect_tuple(fresh), shot_open)
            candidates = _shallow_texts(fresh, max_depth=6, max_items=60)
            ok_hdr, hdr_or_err = is_keep_memo_header_safe(candidates)
            if not ok_hdr:
                raise RuntimeError(hdr_or_err)
            header_text = hdr_or_err

            msg_input = _find_descendant_by_class(fresh, MSG_INPUT_CLASS)
            if msg_input is None:
                raise RuntimeError("composer_missing")
            comp_bbox = _win_rect_tuple(msg_input)
            win_bbox = _win_rect_tuple(fresh)

            before_comp = _capture_bbox(comp_bbox or win_bbox)
            _click_center(auto, msg_input.BoundingRectangle)
            time.sleep(0.2)
            auto.SendKeys("{Ctrl}a")
            auto.SendKeys("{Delete}")
            canary = f"[UIUX-CHECK-{post_key}]"
            auto.SetClipboardText(canary)
            time.sleep(0.25)
            auto.SendKeys("{Ctrl}v")
            time.sleep(0.4)
            after_comp = _capture_bbox(comp_bbox or win_bbox)
            composer_diff = pixel_diff_score(before_comp, after_comp)
            if composer_diff < MIN_COMPOSER_DIFF_PX:
                raise RuntimeError(f"composer_diff_too_low:{composer_diff:.2f}")

            if image_path is not None and image_path.is_file():
                # Validate decode + CF_DIB clipboard staging without pressing Enter on the image.
                _set_clipboard_image(image_path)
                image_staged = True

            if no_send:
                auto.SendKeys("{Ctrl}a")
                auto.SendKeys("{Delete}")
                _capture_bbox(win_bbox, shot_km)
            else:
                before_chat = _capture_bbox(win_bbox)
                auto.SendKeys("{Enter}")
                time.sleep(1.0)
                after_chat = _capture_bbox(win_bbox, shot_km)
                chat_diff = pixel_diff_score(before_chat, after_chat)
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
                srch = _find_descendant_by_class(fresh, SEARCH_FIELD_CLASS)
                if srch is not None:
                    _click_center(auto, srch.BoundingRectangle)
                    time.sleep(0.15)
                    auto.SendKeys("{Ctrl}a")
                    auto.SendKeys("{Delete}")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", required=True, choices=("peek", "open-relay", "keep-memo-drytest"))
    ap.add_argument("--job-json", required=True)
    args = ap.parse_args(argv)
    job = json.loads(Path(args.job_json).read_text(encoding="utf-8-sig"))
    if args.mode == "peek":
        return run_peek(job)
    if args.mode == "open-relay":
        return run_open_relay(job)
    return run_keep_memo_drytest(job)


if __name__ == "__main__":
    raise SystemExit(main())
