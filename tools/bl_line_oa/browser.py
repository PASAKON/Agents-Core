"""Dedicated `winbox:9285` (`chat.line.biz`) Playwright CDP driver for BLACK LIQUIDITY (`@484hmkqs`).

Safety & Isolation Guarantees:
1. Tab Isolation: NEVER touches, navigates, or closes `@mooniex`'s tab
   (`U1434fa89bc696a8ba3e84e6fd6f8e70b`) or any tab belonging to another `botId`.
2. Short-lived `home_lock('home:winbox:9285')`: held ONLY during active DOM read/send ticks
   (~2-6s) and released during Gear-2 15-20s standby sleeps so `org-care-mooniex` is never starved.
3. Live Gate: sending requires `dry_run=False`, `BL_LINE_OA_LIVE=1` in env, and
   `<state_dir>/LIVE_APPROVED` holding a `Q-...` approval ID.
4. Zero Login / Zero CAPTCHA: refuses immediately on `account.line.biz`, `/login`, CAPTCHA, or
   OA warning banners without attempting login or clicking challenges.
5. Pre-Send Readback: verifies `BL_BOT_ID` in URL, `BLACK LIQUIDITY` in header, `#content-secondary h4`
   exact match on recipient display name, and latest message `direction == 'in'` right before sending.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import random
import re
import subprocess
import time
from typing import Any, Callable, Mapping, Sequence
import urllib.request

from lib.brand_isolation import brand_leaks
from tools.bl_line_oa import (
    BL_BASIC_ID,
    BL_BOT_ID,
    BL_DISPLAY_NAME,
    BL_OA_CHAT_URL,
    MOONIEX_BOT_ID,
)
from tools.bl_line_oa.engine import LineOaMessage
from tools.bl_line_oa.ledger import DEFAULT_STATE_DIR

_APPROVAL_RE = re.compile(r"^Q-\d{8}-\d{4}-[0-9a-f]{4,8}$", re.IGNORECASE)
_CHAT_ID_URL_RE = re.compile(r"/chat/(U[0-9a-f]{32})\b", re.IGNORECASE)
_OTHER_BOT_URL_RE = re.compile(r"chat\.line\.biz/(U[0-9a-f]{32})\b", re.IGNORECASE)


class LineOaLiveGateBlocked(RuntimeError):
    """Raised when live send is attempted without BL_LINE_OA_LIVE=1 and <state_dir>/LIVE_APPROVED."""


class LineOaHazardError(RuntimeError):
    """Raised when chat.line.biz shows logout, CAPTCHA, policy warning, or channel mismatch."""


class LineOaRefused(RuntimeError):
    """Raised when a send is refused (e.g. already_replied, recipient_mismatch, thread_not_found)."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}".strip(": "))
        self.kind = kind
        self.detail = detail


@dataclass
class LineOaThreadState:
    display_name: str
    chat_id: str = ""
    exists: bool = False
    unread: int = 0
    messages: list[LineOaMessage] = field(default_factory=list)
    detail: str = ""

    @property
    def chat_key(self) -> str:
        return self.chat_id or f"name:{self.display_name.strip()}"

    @property
    def last_message(self) -> LineOaMessage | None:
        return self.messages[-1] if self.messages else None

    @property
    def newest_peer_turn(self) -> list[LineOaMessage]:
        turn: list[LineOaMessage] = []
        for m in reversed(self.messages):
            if m.direction != "in":
                break
            turn.append(m)
        turn.reverse()
        return turn

    @property
    def newest_peer_text(self) -> str:
        return "\n".join(m.text.strip() for m in self.newest_peer_turn if m.text and m.text.strip()).strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "display_name": self.display_name,
            "chat_id": self.chat_id,
            "chat_key": self.chat_key,
            "exists": self.exists,
            "unread": self.unread,
            "detail": self.detail,
            "message_count": len(self.messages),
            "last_direction": self.messages[-1].direction if self.messages else "",
            "messages": [m.to_dict() for m in self.messages],
        }


def check_live_gate(
    state_dir: str | Path = DEFAULT_STATE_DIR,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    eff_env = os.environ if env is None else env
    if eff_env.get("BL_LINE_OA_LIVE") != "1":
        return False, "BL_LINE_OA_LIVE=1 is not set (dry-run is default)"
    gate_file = Path(state_dir) / "LIVE_APPROVED"
    try:
        qid = gate_file.read_text(encoding="utf-8").strip()
    except OSError:
        return False, f"{gate_file} is missing"
    if not _APPROVAL_RE.fullmatch(qid):
        return False, f"{gate_file} must hold a Q-... approval ID, got {qid[:24]!r}"
    return True, ""


def ensure_winbox_cdp_tunnel(local_port: int = 19285, winbox_port: int = 9285) -> bool:
    """Ensure SSH tunnel `127.0.0.1:<local_port> -> winbox:<winbox_port>` is reachable."""
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{local_port}/json/version", timeout=2).read()
        return True
    except Exception:
        pass
    subprocess.run(
        [
            "ssh",
            "-n",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "ExitOnForwardFailure=yes",
            "-f",
            "-N",
            "-L",
            f"127.0.0.1:{local_port}:127.0.0.1:{winbox_port}",
            "winbox",
        ],
        capture_output=True,
        text=True,
    )
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{local_port}/json/version", timeout=3).read()
        return True
    except Exception:
        return False


def is_protected_other_oa_url(url: str, *, target_bot_id: str = BL_BOT_ID) -> bool:
    """True when `url` belongs to `@mooniex` (`U1434fa89bc696a8ba3e84e6fd6f8e70b`) or any other OA `botId`."""
    u = (url or "").strip()
    if MOONIEX_BOT_ID.lower() in u.lower():
        return True
    m = _OTHER_BOT_URL_RE.search(u)
    if m and m.group(1).lower() != target_bot_id.lower():
        return True
    return False


def select_or_create_bl_tab(
    ctx: Any,
    *,
    target_bot_id: str = BL_BOT_ID,
    target_url: str = BL_OA_CHAT_URL,
) -> tuple[Any, bool]:
    """Attach to an existing `target_bot_id` tab or open a dedicated new tab without ever touching
    `ctx.pages[0]` (`@mooniex`) or any other `botId` tab."""
    pages = list(getattr(ctx, "pages", None) or [])
    matching: list[Any] = []
    for pg in pages:
        try:
            u = str(pg.url or "")
        except Exception:
            continue
        if is_protected_other_oa_url(u, target_bot_id=target_bot_id):
            continue
        if target_bot_id.lower() in u.lower():
            matching.append(pg)

    if matching:
        chosen = matching[0]
        # Close accidental extra duplicate BL tabs (>1), never touching other botId tabs
        for dup in matching[1:]:
            try:
                dup.close()
            except Exception:
                pass
        try:
            chosen.set_viewport_size({"width": 1400, "height": 900})
        except Exception:
            pass
        return chosen, False

    created = ctx.new_page()
    created.set_viewport_size({"width": 1400, "height": 900})
    created.goto(target_url, timeout=45000)
    created.wait_for_timeout(4800)
    return created, True


class BlLineOaBrowser:
    """Tab-isolated Playwright CDP driver for `BLACK LIQUIDITY` LINE OA (`@484hmkqs`) on `winbox:9285`."""

    def __init__(
        self,
        *,
        local_cdp_port: int = 19285,
        winbox_cdp_port: int = 9285,
        state_dir: str | Path = DEFAULT_STATE_DIR,
        dry_run: bool = True,
        bot_id: str = BL_BOT_ID,
        basic_id: str = BL_BASIC_ID,
        channel_display_name: str = BL_DISPLAY_NAME,
        env: Mapping[str, str] | None = None,
        rng: random.Random | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        lock_wait_s: float = 30.0,
        keep_tab_warm: bool = False,
        page: Any = None,
    ) -> None:
        self.local_cdp_port = int(local_cdp_port)
        self.winbox_cdp_port = int(winbox_cdp_port)
        self.state_dir = Path(state_dir)
        self.dry_run = bool(dry_run)
        self.bot_id = bot_id
        self.basic_id = basic_id
        self.channel_display_name = channel_display_name
        self.oa_url = f"https://chat.line.biz/{self.bot_id}"
        self.env = os.environ if env is None else env
        self.rng = rng or random.Random()
        self.sleep_fn = sleep_fn
        self.lock_wait_s = float(lock_wait_s)
        self.keep_tab_warm = bool(keep_tab_warm)

        self.page = page
        self._injected_page = page is not None
        self._created_tab = False
        self._pw = None
        self._browser = None
        self._lock_cm = None

    def open(self) -> "BlLineOaBrowser":
        if self._injected_page:
            return self
        if not ensure_winbox_cdp_tunnel(self.local_cdp_port, self.winbox_cdp_port):
            raise LineOaHazardError("winbox_9285_tunnel_unreachable")

        from tools.home_lock import home_lock

        self._lock_cm = home_lock(
            f"home:winbox:{self.winbox_cdp_port}",
            purpose="bl_line_oa",
            wait_s=self.lock_wait_s,
        )
        self._lock_cm.__enter__()
        try:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.local_cdp_port}")
            ctx = self._browser.contexts[0]
            self.page, self._created_tab = select_or_create_bl_tab(
                ctx,
                target_bot_id=self.bot_id,
                target_url=self.oa_url,
            )
            self.verify_channel_ready()
            return self
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        try:
            if (
                not self._injected_page
                and self.page is not None
                and not self.keep_tab_warm
            ):
                try:
                    u = str(self.page.url or "")
                except Exception:
                    u = ""
                if not is_protected_other_oa_url(u, target_bot_id=self.bot_id):
                    try:
                        self.page.close()
                    except Exception:
                        pass
            self.page = None if not self._injected_page else self.page
        finally:
            try:
                if self._pw is not None:
                    self._pw.stop()
            except Exception:
                pass
            self._pw = None
            if self._lock_cm is not None:
                try:
                    self._lock_cm.__exit__(None, None, None)
                except Exception:
                    pass
                self._lock_cm = None

    def __enter__(self) -> "BlLineOaBrowser":
        return self.open()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def verify_channel_ready(self) -> None:
        """Refuse immediately on CAPTCHA, logout, policy warning, or wrong OA channel."""
        pg = self.page
        if pg is None:
            raise LineOaHazardError("page_not_open")
        cur_url = str(pg.url or "")
        url_low = cur_url.lower()
        if is_protected_other_oa_url(cur_url, target_bot_id=self.bot_id):
            raise LineOaHazardError(f"forbidden_other_oa_tab:{cur_url}")
        if "/captcha" in url_low or pg.locator(
            "iframe[src*='captcha'], iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .h-captcha"
        ).count() > 0:
            raise LineOaHazardError("captcha_detected")
        if "account.line.biz" in url_low or "/login" in url_low:
            raise LineOaHazardError("logout_detected")

        body_txt = pg.locator("body").inner_text(timeout=5000)
        body_low = body_txt.lower()
        if "line business id" in body_low or "log in with line" in body_low:
            raise LineOaHazardError("logout_detected")
        if any(
            w in body_low
            for w in ("automated activity warning", "policy warning", "account restriction warning")
        ):
            raise LineOaHazardError("oa_policy_warning_detected")
        if self.bot_id.lower() not in url_low or self.channel_display_name.lower() not in body_low:
            raise LineOaHazardError(
                f"channel_mismatch:expected {self.channel_display_name!r} ({self.bot_id}), url={cur_url!r}"
            )

    def list_threads(self, limit: int = 20) -> list[dict[str, Any]]:
        """Read-only sidebar scan of `.list-group-item-chat` items on `BLACK LIQUIDITY`."""
        self.verify_channel_ready()
        assert self.page is not None
        rows = self.page.evaluate(
            """(maxItems) => {
                const items = [...document.querySelectorAll('.list-group-item-chat')].slice(0, maxItems);
                return items.map((el, idx) => {
                    const lines = (el.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
                    const badge = el.querySelector('.badge, [class*="badge"]');
                    let unread = 0;
                    if (badge) {
                        const n = parseInt((badge.innerText || '').trim(), 10);
                        unread = Number.isFinite(n) && n > 0 ? n : 1;
                    }
                    return {
                        index: idx,
                        display_name: lines[0] || '',
                        time: lines.length > 2 ? lines[lines.length - 1] : (lines[1] || ''),
                        preview: lines.length > 2 ? lines.slice(1, -1).join(' ') : (lines[1] || ''),
                        unread: unread,
                        active: el.classList.contains('active'),
                    };
                });
            }""",
            max(1, int(limit)),
        )
        return [dict(r) for r in (rows or []) if str(r.get("display_name") or "").strip()]

    def _select_sidebar_thread(self, display_name: str) -> bool:
        assert self.page is not None
        target = display_name.strip()
        if not target:
            return False
        cur_h4 = (
            self.page.evaluate("() => document.querySelector('#content-secondary h4')?.innerText?.trim() || ''")
            or ""
        )
        if cur_h4 != target:
            item = self.page.locator(".list-group-item-chat").filter(has_text=target)
            if item.count() == 0:
                return False
            self.page.get_by_text(target, exact=True).first.click(timeout=8000)
            self.page.wait_for_timeout(2200)
            cur_h4 = (
                self.page.evaluate("() => document.querySelector('#content-secondary h4')?.innerText?.trim() || ''")
                or ""
            )
        return cur_h4 == target

    def read_thread(self, display_name: str, *, unread_hint: int = 0) -> LineOaThreadState:
        """Open `display_name` in `#content-secondary` and parse all message bubbles cleanly."""
        self.verify_channel_ready()
        assert self.page is not None
        target = display_name.strip()
        if not self._select_sidebar_thread(target):
            return LineOaThreadState(
                display_name=target,
                exists=False,
                unread=unread_hint,
                detail="thread_not_found_or_header_mismatch",
            )

        cur_url = str(self.page.url or "")
        m_cid = _CHAT_ID_URL_RE.search(cur_url)
        chat_id = m_cid.group(1) if m_cid else ""

        raw_bubbles = self.page.evaluate(
            """() => {
                const container = document.querySelector('#content-secondary') || document.body;
                const bodies = [...container.querySelectorAll('.chat-body')];
                return bodies.map((el) => {
                    const chatWrap = el.closest('.chat');
                    const isOut = !!(chatWrap && chatWrap.classList.contains('chat-reverse'));
                    const msgId = el.getAttribute('data-id') || '';
                    const txtEl = el.querySelector('.chat-item-text');
                    const text = txtEl ? (txtEl.innerText || '').trim() : '';
                    const subEl = el.querySelector('.chat-sub');
                    const time = subEl ? (subEl.innerText || '').replace(/\\u00a0/g, ' ').trim() : '';
                    const main = el.querySelector('.chat-main, .chat-item') || el;
                    let kind = 'text';
                    if (!text) {
                        if (main.querySelector('[class*="sticker"]')) kind = 'sticker';
                        else if (main.querySelector('video, [class*="video"]')) kind = 'video';
                        else if (main.querySelector('audio, [class*="audio"], [class*="voice"]')) kind = 'audio';
                        else if (main.querySelector('[class*="file"]')) kind = 'file';
                        else if (main.querySelector('img')) kind = 'image';
                        else kind = 'unknown';
                    }
                    return {
                        direction: isOut ? 'out' : 'in',
                        msg_id: msgId,
                        kind: kind,
                        text: text,
                        time: time,
                    };
                });
            }"""
        )
        messages = [
            LineOaMessage(
                direction=str(b.get("direction") or "in"),
                text=str(b.get("text") or ""),
                kind=str(b.get("kind") or "text"),
                msg_id=str(b.get("msg_id") or ""),
                time=str(b.get("time") or ""),
            )
            for b in (raw_bubbles or [])
            if str(b.get("text") or "").strip() or str(b.get("kind") or "text") != "unknown"
        ]
        return LineOaThreadState(
            display_name=target,
            chat_id=chat_id,
            exists=True,
            unread=unread_hint,
            messages=messages,
        )

    def _fill_composer(self, text: str) -> None:
        assert self.page is not None
        comp = self.page.locator("textarea-ex#editor textarea, textarea:not([disabled])").first
        if comp.count() > 0:
            comp.fill(text)
            return
        ok = self.page.evaluate(
            """(val) => {
                const host = document.querySelector('textarea-ex#editor');
                const ta = (host && host.shadowRoot && host.shadowRoot.querySelector('textarea'))
                    || document.querySelector('textarea:not([disabled])');
                if (!ta) return false;
                ta.focus();
                ta.value = val;
                ta.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
                ta.dispatchEvent(new Event('change', {bubbles: true, composed: true}));
                return true;
            }""",
            text,
        )
        if not ok:
            raise LineOaHazardError("composer_textarea_missing")

    def _composer_value(self) -> str:
        assert self.page is not None
        comp = self.page.locator("textarea-ex#editor textarea, textarea:not([disabled])").first
        if comp.count() > 0:
            return str(comp.input_value() or "")
        return str(
            self.page.evaluate(
                """() => {
                    const host = document.querySelector('textarea-ex#editor');
                    const ta = (host && host.shadowRoot && host.shadowRoot.querySelector('textarea'))
                        || document.querySelector('textarea:not([disabled])');
                    return ta ? (ta.value || '') : '';
                }"""
            )
            or ""
        )

    def send_bubbles(
        self,
        display_name: str,
        bubbles: Sequence[str],
    ) -> dict[str, Any]:
        """Re-verify channel + recipient + `last.direction == 'in'`, then send 1..3 bubbles sequentially."""
        clean = [str(b or "").strip() for b in bubbles if str(b or "").strip()]
        if not clean:
            raise ValueError("bubbles must be non-empty")
        leaked = brand_leaks("black_liquidity", clean)
        if leaked:
            raise LineOaRefused("brand_leak", f"message names {', '.join(leaked)}")

        if not self.dry_run:
            ok, refusal = check_live_gate(self.state_dir, self.env)
            if not ok:
                raise LineOaLiveGateBlocked(refusal)

        state = self.read_thread(display_name)
        if not state.exists:
            raise LineOaRefused("thread_not_found", state.detail)
        if state.messages and state.messages[-1].direction == "out":
            raise LineOaRefused("already_replied", "latest message in thread is already from OA admin")

        if self.dry_run:
            return {
                "display_name": display_name,
                "chat_id": state.chat_id,
                "dry_run": True,
                "bubbles": clean,
                "sent_count": 0,
                "status": "dry_run",
            }

        assert self.page is not None
        sent_count = 0
        for idx, bubble in enumerate(clean):
            self.verify_channel_ready()
            cur_h4 = (
                self.page.evaluate("() => document.querySelector('#content-secondary h4')?.innerText?.trim() || ''")
                or ""
            )
            if cur_h4 != display_name.strip():
                raise LineOaRefused("recipient_mismatch", f"expected {display_name!r}, got {cur_h4!r}")

            typing_pause = min(1.8, 0.25 + len(bubble) * 0.012)
            self.sleep_fn(round(self.rng.uniform(0.2, 0.45) + typing_pause, 3))
            self._fill_composer(bubble)
            self.page.wait_for_timeout(450)

            send_btn = self.page.locator(
                ".send-group input.btn-primary:not([disabled]), "
                "input.btn-primary[type='submit']:not([disabled]), "
                "button[type='submit']:not([disabled])"
            ).first
            if send_btn.count() == 0:
                raise LineOaHazardError("send_button_missing_or_disabled")
            send_btn.click(timeout=8000)
            self.page.wait_for_timeout(2400)

            sec_txt = self.page.locator("#content-secondary").inner_text(timeout=5000)
            probe = bubble[:24]
            if self._composer_value().strip() != "" or (probe and probe not in sec_txt):
                raise LineOaHazardError(f"bubble_{idx + 1}_send_unconfirmed")
            sent_count += 1

            if idx + 1 < len(clean):
                self.sleep_fn(round(self.rng.uniform(1.1, 2.2), 3))

        return {
            "display_name": display_name,
            "chat_id": state.chat_id,
            "dry_run": False,
            "bubbles": clean,
            "sent_count": sent_count,
            "status": "sent",
        }
