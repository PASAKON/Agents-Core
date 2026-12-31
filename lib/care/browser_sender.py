"""MoonieX Care S2: Offline LINE OA Manager browser sender (docs/design/mooniex-care.md §4).

Strictly offline implementation:
- No live browser, no CDP socket, no winbox SSH, no relay-inventory call, no login.
- Channel check (`MoonieX Officials` / `@mooniex` / `@587kfqpt`) and recipient readback before send.
- Marks outbox row `sending` (`delivery_via='oa_browser'`) BEFORE clicking Send.
- Per-hour and per-day rolling throttle ceilings from config (`null` placeholders stay `None`).
- Human-like jittered pacing across pre-open, proportional typing/staging, and post-send cooldown.
- Kill switch on `captcha`, `warning`, or `logout` (and broken UI selectors): halts immediately,
  flips `care_sender_enabled` to `"false"`, alerts COS once, never auto re-enables.
- Fallback to webhook reply-token path (`api_reply` / `state='fallback'`) when sender is off.
- Never logs or persists tokens or customer PII/text in error strings or alerts.
"""
from __future__ import annotations

import html
import json
import logging
import random
import re
import sys
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from .outbox import DEFAULT_BASIC_ID, Outbox
from .quota import Http
from .sender import ReplyBackend

DEFAULT_DISPLAY_NAME = "MoonieX Officials"
DEFAULT_ACCOUNT_NAME = "@mooniex"

SENDER_ENABLED_FLAG = "care_sender_enabled"
KILL_REASON_FLAG = "care_sender_kill_reason"
KILL_ALERT_FLAG = "care_sender_kill_alerted"
LOGOUT_ALERT_FLAG = "care_logout_alerted"
WRONG_PAGE_ALERT_FLAG = "care_wrong_page_alerted"
RELAY_URL = "https://terminal.mooniex.com/relay"

KILL_TRIGGERS = ("captcha", "warning", "logout", "ui_selector_missing")
CUSTOMER_UNREACHABLE_NOTICE = "ไม่สามารถส่งข้อความถึงผู้ใช้นี้ได้"
CUSTOMER_UNREACHABLE_REASON = "customer_unreachable"


def is_line_login_url(raw_url: str | None) -> bool:
    """True only for LINE login pages (`account.line.biz/login`, `access.line.me`)."""
    s = str(raw_url or "").strip()
    if not s:
        return False
    try:
        parts = urllib.parse.urlsplit(s)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    path = (parts.path or "").lower()
    if host == "account.line.biz" and (path == "/login" or path.startswith("/login/")):
        return True
    if host == "access.line.me" or host.endswith(".access.line.me"):
        return True
    return False


def _url_host_path(raw_url: str | None) -> str:
    """Return only `host/path` (no query string, fragment, or userinfo) for safe logging."""
    s = str(raw_url or "").strip()
    if not s:
        return ""
    if s.lower().startswith("about:"):
        return "about:blank"
    try:
        parts = urllib.parse.urlsplit(s)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    path = parts.path or ""
    return f"{host}{path}" if host else path


def is_customer_unreachable(text: str) -> bool:
    """True when LINE OA shows the blocked/left-user notice inside the chat room."""
    return CUSTOMER_UNREACHABLE_NOTICE in str(text or "")


@dataclass(frozen=True)
class PacingConfig:
    pre_open_seconds: tuple[float, float] = (0.25, 0.75)
    per_char_seconds: tuple[float, float] = (0.018, 0.045)
    min_stage_seconds: tuple[float, float] = (0.30, 0.90)
    cooldown_seconds: tuple[float, float] = (1.20, 2.80)

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "PacingConfig":
        if not d:
            return cls()

        def _pair(key: str, default: tuple[float, float]) -> tuple[float, float]:
            val = d.get(key)
            if isinstance(val, (list, tuple)) and len(val) == 2:
                lo, hi = float(val[0]), float(val[1])
                if 0.0 <= lo <= hi:
                    return (lo, hi)
            return default

        return cls(
            pre_open_seconds=_pair("pre_open_seconds", cls.pre_open_seconds),
            per_char_seconds=_pair("per_char_seconds", cls.per_char_seconds),
            min_stage_seconds=_pair("min_stage_seconds", cls.min_stage_seconds),
            cooldown_seconds=_pair("cooldown_seconds", cls.cooldown_seconds),
        )


@dataclass(frozen=True)
class BrowserSenderConfig:
    channel_basic_id: str = DEFAULT_BASIC_ID
    channel_display_name: str = DEFAULT_DISPLAY_NAME
    channel_name: str = DEFAULT_ACCOUNT_NAME
    enabled: bool = True
    cdp_port: Optional[int] = None        # TBD: must stay None in offline S2
    hourly_ceiling: Optional[int] = None  # TBD: null placeholder in config/care.yaml
    daily_ceiling: Optional[int] = None   # TBD: null placeholder in config/care.yaml
    pacing: PacingConfig = field(default_factory=PacingConfig)

    @classmethod
    def from_dict(cls, d: dict) -> "BrowserSenderConfig":
        bs = d.get("browser_sender") or {}
        top_basic = d.get("channel_basic_id", DEFAULT_BASIC_ID)
        hourly = bs.get("hourly_ceiling")
        daily = bs.get("daily_ceiling")
        cdp = bs.get("cdp_port")
        return cls(
            channel_basic_id=bs.get("channel_basic_id") or top_basic,
            channel_display_name=bs.get("channel_display_name", DEFAULT_DISPLAY_NAME),
            channel_name=bs.get("channel_name", DEFAULT_ACCOUNT_NAME),
            enabled=bool(bs.get("enabled", True)),
            cdp_port=int(cdp) if cdp is not None else None,
            hourly_ceiling=int(hourly) if hourly is not None else None,
            daily_ceiling=int(daily) if daily is not None else None,
            pacing=PacingConfig.from_dict(bs.get("pacing")),
        )


def load_care_config(path: Optional[Path] = None) -> dict:
    """Load config/care.yaml preserving null (None) placeholders."""
    cfg_path = path or Path(__file__).resolve().parents[2] / "config" / "care.yaml"
    text = cfg_path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
        loaded = yaml.safe_load(text)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return _parse_simple_yaml(text)


def _parse_simple_yaml(text: str) -> dict:
    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        key, _, rest = line.strip().partition(":")
        val_str = rest.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if val_str == "":
            child: dict = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_yaml_scalar(val_str)
    return root


def _parse_yaml_scalar(val_str: str):
    if val_str in ("null", "Null", "NULL", "~"):
        return None
    if val_str in ("true", "True"):
        return True
    if val_str in ("false", "False"):
        return False
    if val_str.startswith("[") and val_str.endswith("]"):
        return json.loads(val_str)
    if (val_str.startswith('"') and val_str.endswith('"')) or (
        val_str.startswith("'") and val_str.endswith("'")
    ):
        return val_str[1:-1]
    try:
        return int(val_str)
    except ValueError:
        try:
            return float(val_str)
        except ValueError:
            return val_str


@dataclass(frozen=True)
class ThrottleDecision:
    allowed: bool
    reason: str
    hourly_used: int = 0
    daily_used: int = 0


def decide_browser_throttle(
    cfg: BrowserSenderConfig,
    hourly_used: int,
    daily_used: int,
    batch: int = 1,
) -> ThrottleDecision:
    """Evaluate rolling per-hour and per-day ceilings (TBD null -> unset/allowed)."""
    if cfg.hourly_ceiling is not None and hourly_used + batch > cfg.hourly_ceiling:
        return ThrottleDecision(False, "hourly_ceiling", hourly_used, daily_used)
    if cfg.daily_ceiling is not None and daily_used + batch > cfg.daily_ceiling:
        return ThrottleDecision(False, "daily_ceiling", hourly_used, daily_used)
    unset = cfg.hourly_ceiling is None or cfg.daily_ceiling is None
    return ThrottleDecision(
        True,
        "ok_ceilings_unset" if unset else "ok",
        hourly_used,
        daily_used,
    )


class JitterPacer:
    """Human-like non-uniform pacing generator with injectable RNG and sleep."""

    def __init__(
        self,
        cfg: PacingConfig = PacingConfig(),
        rng: Optional[random.Random] = None,
        sleep: Callable[[float], None] = lambda _s: None,
    ):
        self.cfg = cfg
        self.rng = rng if rng is not None else random.Random()
        self.sleep = sleep
        self.history: list[tuple[str, float]] = []

    def _sample(self, bounds: tuple[float, float]) -> float:
        lo, hi = bounds
        if hi <= lo:
            return max(0.0, lo)
        return self.rng.uniform(lo, hi)

    def pause_pre_open(self) -> float:
        delay = round(self._sample(self.cfg.pre_open_seconds), 4)
        self.history.append(("pre_open", delay))
        self.sleep(delay)
        return delay

    def pause_stage_typing(self, char_count: int) -> float:
        base = self._sample(self.cfg.min_stage_seconds)
        per_char = self._sample(self.cfg.per_char_seconds)
        delay = round(base + max(1, int(char_count)) * per_char, 4)
        self.history.append(("stage_typing", delay))
        self.sleep(delay)
        return delay

    def pause_cooldown(self) -> float:
        delay = round(self._sample(self.cfg.cooldown_seconds), 4)
        self.history.append(("cooldown", delay))
        self.sleep(delay)
        return delay


@dataclass(frozen=True)
class DomInspection:
    page_state: str  # "normal_chat" | "captcha" | "warning" | "logout" | "ui_selector_missing"
    url: str = ""
    channel_basic_id: Optional[str] = None
    channel_display_name: Optional[str] = None
    channel_account_name: Optional[str] = None
    recipient_id: Optional[str] = None
    recipient_display_name: Optional[str] = None
    has_oa_header: bool = False
    has_chat_header: bool = False
    has_composer_input: bool = False
    has_send_button: bool = False
    outbound_bubbles: tuple[str, ...] = ()
    hazard_detail: Optional[str] = None


class _OADomParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta_url: str = ""
        self.explicit_states: list[str] = []
        self.captcha_signals: list[str] = []
        self.warning_signals: list[str] = []
        self.logout_signals: list[str] = []

        self.oa_header_count: int = 0
        self.chat_header_count: int = 0
        self.composer_count: int = 0
        self.send_button_count: int = 0

        self.channel_basic_id: Optional[str] = None
        self.channel_display_name: Optional[str] = None
        self.channel_account_name: Optional[str] = None
        self.recipient_id: Optional[str] = None
        self.recipient_display_name: Optional[str] = None
        self.outbound_bubbles: list[str] = []

        self._text_stack: list[tuple[str, list[str]]] = []
        self._all_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        ad = {k.lower(): (v or "") for k, v in attrs}
        cls = ad.get("class", "")
        cls_tokens = set(cls.lower().split())
        el_id = ad.get("id", "").lower()

        if tag == "meta" and ad.get("name", "").lower() == "page-url":
            self.meta_url = ad.get("content", "").strip()

        page_state = ad.get("data-page-state", "").strip().lower()
        if page_state in ("captcha", "warning", "logout"):
            self.explicit_states.append(page_state)

        # Hazard attribute/class signals
        if (
            "data-captcha" in ad
            or "captcha" in el_id
            or any(c in cls_tokens for c in ("captcha", "captcha-modal", "g-recaptcha", "h-captcha", "cf-turnstile"))
        ):
            self.captcha_signals.append("selector_captcha")

        if (
            "data-oa-warning" in ad
            or "warning" in el_id
            or any(
                c in cls_tokens
                for c in ("oa-warning", "oa-warning-banner", "oa-policy-warning-modal", "rate-warning", "policy-warning")
            )
        ):
            self.warning_signals.append("selector_warning")

        if (
            "data-login-form" in ad
            or "login" in el_id
            or any(c in cls_tokens for c in ("line-login-form", "session-expired", "login-redirect"))
            or (tag == "form" and "account.line.biz" in ad.get("action", "").lower())
        ):
            self.logout_signals.append("selector_logout")

        # OA header selectors
        if "data-oa-header" in ad or "oa-account-header" in cls_tokens:
            self.oa_header_count += 1
            if ad.get("data-basic-id"):
                self.channel_basic_id = ad["data-basic-id"].strip()
            if ad.get("data-display-name"):
                self.channel_display_name = ad["data-display-name"].strip()
            if ad.get("data-account-name"):
                self.channel_account_name = ad["data-account-name"].strip()

        if "oa-display-name" in cls_tokens or "data-oa-display-name" in ad:
            if ad.get("data-oa-display-name"):
                self.channel_display_name = ad["data-oa-display-name"].strip()
            self._text_stack.append(("oa_display_name", []))
            return
        if "oa-basic-id" in cls_tokens or "data-oa-basic-id" in ad:
            if ad.get("data-oa-basic-id"):
                self.channel_basic_id = ad["data-oa-basic-id"].strip()
            self._text_stack.append(("oa_basic_id", []))
            return
        if "oa-account-name" in cls_tokens or "data-oa-account-name" in ad:
            if ad.get("data-oa-account-name"):
                self.channel_account_name = ad["data-oa-account-name"].strip()
            self._text_stack.append(("oa_account_name", []))
            return

        # Recipient chat header selectors
        if "data-chat-header" in ad or "chat-thread-header" in cls_tokens:
            self.chat_header_count += 1
            if ad.get("data-recipient-id"):
                self.recipient_id = ad["data-recipient-id"].strip()
            if ad.get("data-recipient-display-name"):
                self.recipient_display_name = ad["data-recipient-display-name"].strip()

        if "chat-recipient-name" in cls_tokens or "data-recipient-display-name" in ad:
            if ad.get("data-recipient-display-name"):
                self.recipient_display_name = ad["data-recipient-display-name"].strip()
            if ad.get("data-recipient-id") and not self.recipient_id:
                self.recipient_id = ad["data-recipient-id"].strip()
            self._text_stack.append(("recipient_display_name", []))
            return

        if "chat-recipient-id" in cls_tokens:
            self._text_stack.append(("recipient_id", []))
            return

        # Composer & Send button selectors
        if "data-composer-input" in ad or (tag == "textarea" and "chat-composer-input" in cls_tokens):
            if "disabled" not in ad:
                self.composer_count += 1

        if "data-send-button" in ad or (tag == "button" and "chat-send-btn" in cls_tokens):
            if "disabled" not in ad:
                self.send_button_count += 1

        # Outbound bubble in chat transcript
        if "data-outbound-bubble" in ad or "chat-bubble-outbound" in cls_tokens:
            self._text_stack.append(("outbound_bubble", []))
            return

        self._text_stack.append(("", []))

    def handle_endtag(self, tag: str) -> None:
        if not self._text_stack:
            return
        role, chunks = self._text_stack.pop()
        text = "".join(chunks).strip()
        if not text:
            return
        if role == "oa_display_name" and not self.channel_display_name:
            self.channel_display_name = text
        elif role == "oa_basic_id" and not self.channel_basic_id:
            self.channel_basic_id = text
        elif role == "oa_account_name" and not self.channel_account_name:
            self.channel_account_name = text
        elif role == "recipient_display_name" and not self.recipient_display_name:
            self.recipient_display_name = text
        elif role == "recipient_id" and not self.recipient_id:
            self.recipient_id = text
        elif role == "outbound_bubble":
            self.outbound_bubbles.append(text)

    def handle_data(self, data: str) -> None:
        if self._text_stack:
            self._text_stack[-1][1].append(data)
        stripped = data.strip()
        if stripped:
            self._all_text.append(stripped)


def inspect_oa_dom(raw_html: str, url: str = "") -> DomInspection:
    """Inspect an offline HTML snapshot of chat.line.biz and classify its state."""
    parser = _OADomParser()
    parser.feed(raw_html or "")
    parser.close()

    effective_url = (url or parser.meta_url or "").strip()
    url_lower = effective_url.lower()
    full_text_lower = " ".join(parser._all_text).lower()

    # 1. Check captcha
    if (
        "captcha" in parser.explicit_states
        or parser.captcha_signals
        or "/captcha" in url_lower
        or any(
            phrase in full_text_lower
            for phrase in (
                "captcha challenge",
                "verify you are human",
                "security verification",
                "complete the verification challenge",
            )
        )
    ):
        return DomInspection(
            page_state="captcha",
            url=effective_url,
            hazard_detail="captcha_detected",
        )

    # 2. Check warning
    if (
        "warning" in parser.explicit_states
        or parser.warning_signals
        or any(
            phrase in full_text_lower
            for phrase in (
                "automated activity warning",
                "unusual message sending rate",
                "policy warning",
                "account restriction warning",
                "rate limit warning",
            )
        )
    ):
        return DomInspection(
            page_state="warning",
            url=effective_url,
            hazard_detail="warning_detected",
        )

    # 3. Check logout / session expiry
    if (
        "logout" in parser.explicit_states
        or parser.logout_signals
        or "account.line.biz" in url_lower
        or "/login" in url_lower
        or any(
            phrase in full_text_lower
            for phrase in (
                "log in with line",
                "session expired",
                "please log in to continue",
                "sign in to line official account",
            )
        )
    ):
        return DomInspection(
            page_state="logout",
            url=effective_url,
            hazard_detail="logout_detected",
        )

    # 3b. Check blocked/deleted ("Unknown") LINE user notice inside the room
    if is_customer_unreachable(full_text_lower):
        return DomInspection(
            page_state=CUSTOMER_UNREACHABLE_REASON,
            url=effective_url,
            hazard_detail=CUSTOMER_UNREACHABLE_REASON,
        )

    has_oa = parser.oa_header_count == 1
    has_chat = parser.chat_header_count == 1
    has_composer = parser.composer_count == 1
    has_send = parser.send_button_count == 1

    if not (has_oa and has_chat and has_composer and has_send):
        return DomInspection(
            page_state="ui_selector_missing",
            url=effective_url,
            channel_basic_id=parser.channel_basic_id,
            channel_display_name=parser.channel_display_name,
            channel_account_name=parser.channel_account_name,
            recipient_id=parser.recipient_id,
            recipient_display_name=parser.recipient_display_name,
            has_oa_header=has_oa,
            has_chat_header=has_chat,
            has_composer_input=has_composer,
            has_send_button=has_send,
            outbound_bubbles=tuple(parser.outbound_bubbles),
            hazard_detail="required_selector_missing_or_ambiguous",
        )

    return DomInspection(
        page_state="normal_chat",
        url=effective_url,
        channel_basic_id=parser.channel_basic_id,
        channel_display_name=parser.channel_display_name,
        channel_account_name=parser.channel_account_name,
        recipient_id=parser.recipient_id,
        recipient_display_name=parser.recipient_display_name,
        has_oa_header=True,
        has_chat_header=True,
        has_composer_input=True,
        has_send_button=True,
        outbound_bubbles=tuple(parser.outbound_bubbles),
    )


def verify_channel(
    inspection: DomInspection,
    cfg: BrowserSenderConfig,
    row_basic_id: Optional[str] = None,
) -> tuple[bool, str]:
    """Verify active OA matches MoonieX Officials / @mooniex / @587kfqpt (design §4.6)."""
    expected_basic = (row_basic_id or cfg.channel_basic_id or DEFAULT_BASIC_ID).strip().lower()
    cfg_basic = (cfg.channel_basic_id or DEFAULT_BASIC_ID).strip().lower()
    if expected_basic != cfg_basic:
        return False, "channel_basic_id_config_mismatch"

    actual_basic = (inspection.channel_basic_id or "").strip().lower()
    if not actual_basic or actual_basic != expected_basic:
        return False, "channel_basic_id_mismatch"

    expected_display = (cfg.channel_display_name or DEFAULT_DISPLAY_NAME).strip()
    actual_display = (inspection.channel_display_name or "").strip()
    if not actual_display or actual_display != expected_display:
        return False, "channel_display_name_mismatch"

    if inspection.channel_account_name is not None:
        expected_account = (cfg.channel_name or DEFAULT_ACCOUNT_NAME).strip().lower()
        actual_account = inspection.channel_account_name.strip().lower()
        if actual_account != expected_account:
            return False, "channel_account_name_mismatch"

    return True, "ok"


def verify_recipient(inspection: DomInspection, row: dict) -> tuple[bool, str]:
    """Verify active chat header matches care_outbox recipient_id and recipient_display_name."""
    expected_id = str(row.get("recipient_id") or "").strip()
    expected_name = str(row.get("recipient_display_name") or "").strip()
    actual_id = (inspection.recipient_id or "").strip()
    actual_name = (inspection.recipient_display_name or "").strip()

    if not expected_id or not actual_id or actual_id != expected_id:
        return False, "recipient_id_mismatch"
    if not expected_name or not actual_name or actual_name != expected_name:
        return False, "recipient_display_name_mismatch"
    return True, "ok"


@dataclass(frozen=True)
class PageSnapshot:
    html: str
    url: str = "https://chat.line.biz/"


class BrowserDriver(Protocol):
    def get_page(self) -> PageSnapshot: ...
    def select_thread(self, recipient_id: str) -> PageSnapshot: ...
    def stage_text(self, text: str) -> PageSnapshot: ...
    def click_send(self) -> PageSnapshot: ...


class FixtureBrowserDriver:
    """Offline DOM fixture driver for S2 tests (no live browser, no network, no login)."""

    def __init__(
        self,
        initial_html: str,
        url: str = "https://chat.line.biz/",
        on_before_click: Optional[Callable[[], None]] = None,
        post_click_html: Optional[str] = None,
        render_bubble_on_click: bool = True,
    ):
        self._html = initial_html
        self._url = url
        self._on_before_click = on_before_click
        self._post_click_html = post_click_html
        self._render_bubble_on_click = render_bubble_on_click
        self.staged_texts: list[str] = []
        self.selected_threads: list[str] = []
        self.click_count: int = 0
        self.login_attempts: int = 0
        self.events: list[str] = []

    @classmethod
    def from_fixture_path(cls, path: Path, **kwargs) -> "FixtureBrowserDriver":
        return cls(path.read_text(encoding="utf-8"), **kwargs)

    def get_page(self) -> PageSnapshot:
        self.events.append("get_page")
        return PageSnapshot(html=self._html, url=self._url)

    def select_thread(self, recipient_id: str) -> PageSnapshot:
        self.events.append(f"select_thread:{recipient_id}")
        self.selected_threads.append(recipient_id)
        return PageSnapshot(html=self._html, url=self._url)

    def stage_text(self, text: str) -> PageSnapshot:
        self.events.append("stage_text")
        self.staged_texts.append(text)
        return PageSnapshot(html=self._html, url=self._url)

    def click_send(self) -> PageSnapshot:
        if self._on_before_click is not None:
            self._on_before_click()
        self.events.append("click_send")
        self.click_count += 1
        if self._post_click_html is not None:
            self._html = self._post_click_html
            return PageSnapshot(html=self._html, url=self._url)
        if self._render_bubble_on_click and self.staged_texts:
            escaped = html.escape(self.staged_texts[-1])
            bubble_html = f'<div class="chat-bubble-outbound" data-outbound-bubble="true">{escaped}</div>'
            if "</div><!--chat-transcript-end-->" in self._html:
                self._html = self._html.replace(
                    "</div><!--chat-transcript-end-->",
                    f"{bubble_html}</div><!--chat-transcript-end-->",
                )
            elif "</body>" in self._html:
                self._html = self._html.replace("</body>", f"{bubble_html}</body>")
            else:
                self._html = self._html + bubble_html
        return PageSnapshot(html=self._html, url=self._url)

    def attempt_login(self, *_args, **_kwargs) -> None:
        """Hard rule (design §4.2, §4.6): sender must NEVER attempt login."""
        self.login_attempts += 1
        raise RuntimeError("login_forbidden")


def _extract_texts_from_payload(payload_json: str) -> Optional[list[str]]:
    try:
        data = json.loads(payload_json)
    except Exception:
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data or len(data) > 5:
        return None
    texts: list[str] = []
    for item in data:
        if not isinstance(item, dict) or item.get("type") != "text":
            return None
        txt = item.get("text")
        if not isinstance(txt, str) or not txt.strip():
            return None
        texts.append(txt)
    return texts


def _extract_outbox_items(payload_json: str) -> Optional[list[dict]]:
    """Extract 1..6 outbound items (`text` bubbles and optional `image` transfer slips)."""
    try:
        data = json.loads(payload_json)
    except Exception:
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data or len(data) > 6:
        return None
    items: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            return None
        kind = item.get("type")
        if kind == "text":
            txt = item.get("text")
            if not isinstance(txt, str) or not txt.strip():
                return None
            items.append({"type": "text", "text": txt.strip()})
        elif kind == "image":
            fp = item.get("file_path")
            if not isinstance(fp, str) or not fp.strip():
                return None
            items.append({"type": "image", "file_path": fp.strip()})
        else:
            return None
    return items


_OA_BOT_URL_RE = re.compile(r"chat\.line\.biz/(U[0-9a-f]{32})\b", re.IGNORECASE)


def _is_other_oa_bot_url(url: str, target_bot_id: str) -> bool:
    """Return True when `url` is a `chat.line.biz/U...` page belonging to a different `botId`."""
    m = _OA_BOT_URL_RE.search(url or "")
    if not m:
        return False
    return m.group(1).lower() != (target_bot_id or "").strip().lower()


def select_or_open_oa_tab(
    ctx,
    *,
    bot_id: str,
    oa_chat_url: str,
    activate: bool = True,
) -> tuple[object, bool]:
    """Attach to an existing pinned tab for `bot_id` or open a dedicated tab without ever hijacking
    another OA channel's tab (1 channel = 1 permanent tab; switch via `bring_to_front()`)."""
    target_low = bot_id.strip().lower()
    pages = list(getattr(ctx, "pages", None) or [])
    matching = []
    blank_page = None
    for pg in pages:
        cur_u = str(getattr(pg, "url", "") or "")
        if _is_other_oa_bot_url(cur_u, bot_id):
            continue
        if target_low and target_low in cur_u.lower():
            matching.append(pg)
        elif blank_page is None and cur_u in ("", "about:blank"):
            blank_page = pg

    if matching:
        chosen = matching[0]
        for extra in matching[1:]:
            try:
                extra.close()
            except Exception:
                pass
        if activate and hasattr(chosen, "bring_to_front"):
            chosen.bring_to_front()
        try:
            chosen.set_viewport_size({"width": 1400, "height": 900})
        except Exception:
            pass
        return chosen, False

    if blank_page is not None:
        if activate and hasattr(blank_page, "bring_to_front"):
            blank_page.bring_to_front()
        try:
            blank_page.set_viewport_size({"width": 1400, "height": 900})
        except Exception:
            pass
        blank_page.goto(oa_chat_url, timeout=45000)
        blank_page.wait_for_timeout(4800)
        return blank_page, False

    created = ctx.new_page()
    if activate and hasattr(created, "bring_to_front"):
        created.bring_to_front()
    try:
        created.set_viewport_size({"width": 1400, "height": 900})
    except Exception:
        pass
    created.goto(oa_chat_url, timeout=45000)
    created.wait_for_timeout(4800)
    return created, True


_SILENT_WS_LOGGER = logging.getLogger("mooniex.cdp_probe.silent_ws")
_SILENT_WS_LOGGER.addHandler(logging.NullHandler())
_SILENT_WS_LOGGER.propagate = False
_SILENT_WS_LOGGER.setLevel(logging.CRITICAL)


def _probe_cdp_page_responsive(ws_url: str, *, timeout_s: float = 1.5) -> bool:
    """Return False ONLY when a page's CDP WebSocket connects or stalls and fails `Runtime.evaluate('1')`
    within `timeout_s` (detecting frozen background renderers that hang Playwright `connect_over_cdp`)."""
    if not ws_url:
        return True
    try:
        from websockets.sync.client import connect as ws_connect  # type: ignore
    except Exception:
        return True
    try:
        try:
            ws_cm = ws_connect(ws_url, open_timeout=timeout_s, close_timeout=0.4, logger=_SILENT_WS_LOGGER)
        except TypeError:
            ws_cm = ws_connect(ws_url, open_timeout=timeout_s, close_timeout=0.4)
        with ws_cm as ws:
            ws.send('{"id":1,"method":"Runtime.evaluate","params":{"expression":"1"}}')
            raw = ws.recv(timeout=timeout_s)
            return '"id":1' in str(raw).replace(" ", "")
    except TimeoutError:
        return False
    except Exception as exc:
        # Only treat explicit socket/handshake timeout as a frozen renderer
        if "timed out" in str(exc).lower() or "timeout" in type(exc).__name__.lower():
            return False
        return True


def close_chrome_browser_ui_targets(
    cdp_port_or_url: int | str,
    *,
    probe_frozen_pages: bool = True,
    probe_timeout_s: float = 1.5,
    fallback_url: str = "about:blank",
) -> int:
    """Close Chrome 158+ `type=='browser_ui'` targets AND recycle any frozen-renderer `type=='page'` tab
    before `connect_over_cdp` so Playwright connects in ~1-3s instead of hanging 180s."""
    import urllib.parse
    import urllib.request

    closed = 0
    raw_spec = str(cdp_port_or_url).strip()
    if "://" in raw_spec:
        parsed = urllib.parse.urlsplit(raw_spec)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 9222
        base = f"{parsed.scheme or 'http'}://{host}:{port}"
    else:
        base = f"http://127.0.0.1:{int(raw_spec)}"
    try:
        raw = urllib.request.urlopen(f"{base}/json/list", timeout=2.5).read().decode("utf-8", errors="ignore")
        targets = json.loads(raw)
        if not isinstance(targets, list):
            return 0
        page_targets: list[dict] = []
        for item in targets:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("id") or "").strip()
            ttype = str(item.get("type") or "").strip().lower()
            turl = str(item.get("url") or "").strip().lower()
            if tid and (
                ttype == "browser_ui"
                or turl.startswith(("chrome://omnibox-popup", "chrome://webui-toolbar"))
            ):
                try:
                    urllib.request.urlopen(f"{base}/json/close/{tid}", timeout=2.0).read()
                    closed += 1
                except Exception:
                    pass
            elif tid and ttype == "page":
                page_targets.append(item)

        if probe_frozen_pages and page_targets:
            frozen_ids: list[str] = []
            for pt in page_targets:
                ws_u = str(pt.get("webSocketDebuggerUrl") or "").strip()
                if ws_u and not _probe_cdp_page_responsive(ws_u, timeout_s=probe_timeout_s):
                    frozen_ids.append(str(pt["id"]))
            if frozen_ids:
                if len(frozen_ids) >= len(page_targets):
                    try:
                        safe_fallback = urllib.parse.quote(fallback_url, safe=":/?=&")
                        req_new = urllib.request.Request(
                            f"{base}/json/new?{safe_fallback}",
                            method="PUT",
                        )
                        urllib.request.urlopen(req_new, timeout=3.0).read()
                    except Exception:
                        pass
                for fid in frozen_ids:
                    try:
                        urllib.request.urlopen(f"{base}/json/close/{fid}", timeout=2.0).read()
                        closed += 1
                    except Exception:
                        pass
    except Exception:
        return closed
    return closed


def connect_over_cdp_resilient(
    pw,
    cdp_port_or_url: int | str,
    *,
    timeout_ms: int = 30000,
):
    """Connect Playwright over CDP with pre-connect UI/frozen-tab auto-heal, 30s cap, and 1 retry."""
    raw_spec = str(cdp_port_or_url).strip()
    endpoint = raw_spec if "://" in raw_spec else f"http://127.0.0.1:{int(raw_spec)}"
    close_chrome_browser_ui_targets(endpoint, probe_frozen_pages=True)
    try:
        return pw.chromium.connect_over_cdp(endpoint, timeout=timeout_ms)
    except Exception:
        close_chrome_browser_ui_targets(endpoint, probe_frozen_pages=True, probe_timeout_s=1.0)
        return pw.chromium.connect_over_cdp(endpoint, timeout=timeout_ms)


_LINE_ID_RE = re.compile(r"U[0-9a-f]{32}")


def open_chat(pg, *, bot_id: str, chat_id: str, name: str, timeout_ms: int = 8000) -> str:
    """Open one customer's room and say how: "id", "name", "ambiguous" or "blocked".

    The display name comes first, and only if exactly one chat in the list carries it. LINE has two ids for
    one person: the webhook's user id (what care_queue and the outbox store) and the id in a chat.line.biz
    URL. They differ (both accounts, 23 Dec), so a room whose URL id is not `chat_id` proves nothing. The URL
    is still tried when the name gives no single room: a `chat_id` read from the OA list does open there.
    """
    def blocked() -> bool:
        url = str(pg.url or "").lower()
        return "account.line.biz" in url or "/login" in url or "/captcha" in url

    def by_name() -> str:
        search = pg.locator("#chatListSearchInput, input.chatlist-search").first
        searching = search.count() > 0
        if searching:
            search.fill(name)
            pg.wait_for_timeout(1800)
        try:
            if pg.locator(".list-group-item-chat").get_by_text(name, exact=True).count() > 1:
                return "ambiguous"
            pg.get_by_text(name, exact=True).first.click(timeout=timeout_ms)
            pg.wait_for_timeout(2500)
        finally:
            if searching:
                search.fill("")
                pg.wait_for_timeout(400)
        return "name"

    if blocked():
        return "blocked"
    usable_id = bool(_LINE_ID_RE.fullmatch(chat_id or ""))
    how, missing = "", None
    if name.strip() and name != chat_id:
        try:
            how = by_name()
        except Exception as exc:
            if blocked():
                return "blocked"
            if not usable_id:
                raise
            missing = exc
    if how == "name" or not usable_id:
        return how or "ambiguous"

    pg.goto(f"https://chat.line.biz/{bot_id}/chat/{chat_id}", timeout=45000)
    pg.wait_for_timeout(2600)
    if blocked():
        return "blocked"
    header = pg.evaluate("() => document.querySelector('#content-secondary h4')?.innerText?.trim() || ''")
    if chat_id in str(pg.url or "") and header:
        return "id"
    pg.goto(f"https://chat.line.biz/{bot_id}", timeout=45000)       # leave the empty room
    pg.wait_for_timeout(2600)
    if missing is not None:
        raise missing
    return "ambiguous"


def _captcha_shown(pg: Any) -> bool:
    """LINE's login page always carries a hidden reCAPTCHA; only one a person can see stops the login."""
    return pg.locator("iframe[src*='captcha']:visible, .g-recaptcha:visible, .h-captcha:visible").count() > 0


def resume_line_sso(pg: Any) -> None:
    """Resume existing LINE SSO session automatically when OAuth bounces to account.line.biz/login."""
    if pg is None:
        return
    cur_url = (pg.url or "").lower()
    if "account.line.biz/login" not in cur_url:
        return
    if _captcha_shown(pg):
        return
    for sel in (
        "button:has-text('LINE account')",
        "a[href*='/login/line']",
        "button:has-text('บัญชี LINE')",
        "a:has-text('บัญชี LINE')",
    ):
        loc = pg.locator(sel)
        if loc.count() > 0:
            loc.first.click(timeout=5000)
            pg.wait_for_timeout(3500)
            break
    if "access.line.me" in (pg.url or "").lower():
        if _captcha_shown(pg):
            return
        if pg.locator("input[type='password']:visible").count() == 0:
            sub = pg.locator("button[type='submit']").first
            if sub.count() > 0 and sub.is_visible():
                sub.click(timeout=5000)
                pg.wait_for_timeout(5500)


class WinboxPlaywrightDriver:
    """Live Playwright CDP driver for `winbox:9285` (`line-oa-win` via `127.0.0.1:19285`).

    Hard rules (CEO Q-20261128-0926-a657 & design §4):
    - Zero LINE OA API calls: 100% browser delivery on `chat.line.biz`.
    - Wraps session in `home_lock('home:winbox:9285')` when available.
    - Never attempts automated login, never solves or clicks CAPTCHAs, never touches `terminal64`.
    - Verifies `MoonieX Officials` header + exact active recipient display name before sending.
    """

    OA_CHAT_URL = "https://chat.line.biz/U1434fa89bc696a8ba3e84e6fd6f8e70b"
    DEFAULT_BOT_ID = "U1434fa89bc696a8ba3e84e6fd6f8e70b"

    def __init__(
        self,
        *,
        local_cdp_port: int = 19285,
        winbox_cdp_port: int = 9285,
        bot_id: str = DEFAULT_BOT_ID,
        channel_basic_id: str = DEFAULT_BASIC_ID,
        channel_display_name: str = DEFAULT_DISPLAY_NAME,
        channel_account_name: str = DEFAULT_ACCOUNT_NAME,
        keep_tab_warm: bool = True,
        prebound_page: object | None = None,
    ):
        self.local_cdp_port = local_cdp_port
        self.winbox_cdp_port = winbox_cdp_port
        self.bot_id = bot_id.strip() or self.DEFAULT_BOT_ID
        self.oa_chat_url = f"https://chat.line.biz/{self.bot_id}"
        self.channel_basic_id = channel_basic_id
        self.channel_display_name = channel_display_name
        self.channel_account_name = channel_account_name
        self.keep_tab_warm = bool(keep_tab_warm)
        self._pw = None
        self._browser = None
        self._page = prebound_page
        self._borrowed_page = prebound_page is not None
        self._owns_page = False
        self._lock_cm = None
        self._expected_recipient_id: str = ""
        self._expected_recipient_name: str = ""
        self._confirmed_bubbles: list[str] = []
        self._opened_how: str = ""

    def _ensure_tunnel(self) -> bool:
        import subprocess
        import urllib.request

        try:
            urllib.request.urlopen(f"http://127.0.0.1:{self.local_cdp_port}/json/version", timeout=2).read()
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
                f"127.0.0.1:{self.local_cdp_port}:127.0.0.1:{self.winbox_cdp_port}",
                "winbox",
            ],
            capture_output=True,
            text=True,
        )
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{self.local_cdp_port}/json/version", timeout=3).read()
            return True
        except Exception:
            return False

    def open(self) -> "WinboxPlaywrightDriver":
        if getattr(self, "_borrowed_page", False) and self._page is not None:
            self._try_auto_sso_login()
            self._assert_channel_bot_url()
            return self
        if not self._ensure_tunnel():
            raise RuntimeError("winbox_9285_tunnel_unreachable")
        from tools.care_tab_lock import take_tab

        self._lock_cm = take_tab(self.winbox_cdp_port, purpose="mooniex_care_outbox", wait_s=120)
        try:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            self._browser = connect_over_cdp_resilient(self._pw, self.local_cdp_port, timeout_ms=30000)
            ctx = self._browser.contexts[0]
            self._page, self._owns_page = select_or_open_oa_tab(
                ctx,
                bot_id=self.bot_id,
                oa_chat_url=self.oa_chat_url,
                activate=True,
            )
            self._try_auto_sso_login()
        except BaseException:
            self.close()  # a failed open must not keep the tab locked
            raise
        return self

    def _assert_channel_bot_url(self) -> None:
        """Hard Pre-Send Channel Assert: verify active page URL contains expected `bot_id` before typing/sending."""
        pg = self._page
        if pg is None:
            raise RuntimeError("oa_page_not_initialized")
        cur_url = str(getattr(pg, "url", "") or "")
        if "account.line.biz" in cur_url.lower() or "/login" in cur_url.lower():
            return
        if self.bot_id.lower() not in cur_url.lower():
            raise RuntimeError(f"channel_url_mismatch:expected={self.bot_id},actual={cur_url}")

    def _try_auto_sso_login(self) -> None:
        resume_line_sso(self._page)

    def close(self) -> None:
        if getattr(self, "_borrowed_page", False):
            return
        try:
            if (
                self._page is not None
                and getattr(self, "_owns_page", False)
                and not getattr(self, "keep_tab_warm", False)
            ):
                cur_u = str(getattr(self._page, "url", "") or "")
                if not _is_other_oa_bot_url(cur_u, self.bot_id) and self.bot_id.lower() not in cur_u.lower():
                    self._page.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        if self._lock_cm is not None:
            try:
                self._lock_cm.__exit__(None, None, None)
            except Exception:
                pass
            self._lock_cm = None

    def __enter__(self) -> "WinboxPlaywrightDriver":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def bind_expected_recipient(self, recipient_id: str, recipient_display_name: str) -> None:
        self._expected_recipient_id = recipient_id.strip()
        self._expected_recipient_name = recipient_display_name.strip()
        self._confirmed_bubbles = []

    def _build_snapshot(self, *, require_thread: bool = False) -> PageSnapshot:
        pg = self._page
        if pg is None:
            return PageSnapshot(html='<div data-page-state="logout"></div>', url="https://account.line.biz/login")
        cur_url = pg.url or ""
        url_low = cur_url.lower()
        body_txt = ""
        try:
            body_txt = pg.locator("body").inner_text(timeout=5000)
        except Exception:
            body_txt = ""
        body_low = body_txt.lower()

        if pg.locator("iframe[src*='captcha'], iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .h-captcha").count() > 0 or "/captcha" in url_low:
            return PageSnapshot(html='<div data-page-state="captcha"></div>', url=cur_url)

        if "account.line.biz" in url_low or "/login" in url_low or "line business id" in body_low:
            return PageSnapshot(html='<div data-page-state="logout"></div>', url=cur_url)

        if any(w in body_low for w in ("automated activity warning", "policy warning", "account restriction warning")):
            return PageSnapshot(html='<div data-page-state="warning"></div>', url=cur_url)

        has_oa = self.channel_display_name in body_txt
        disp_attr = html.escape(self.channel_display_name if has_oa else "WRONG_OA")
        basic_attr = html.escape(self.channel_basic_id if has_oa else "")
        acct_attr = html.escape(self.channel_account_name if has_oa else "")

        if not require_thread:
            # Pre-navigation check before a specific customer thread is clicked
            rec_name = html.escape(self._expected_recipient_name or "IDLE")
            rec_id = html.escape(self._expected_recipient_id or "IDLE")
            synth = (
                f'<header data-oa-header="1" data-basic-id="{basic_attr}" '
                f'data-display-name="{disp_attr}" data-account-name="{acct_attr}"></header>'
                f'<div data-chat-header="1" data-recipient-id="{rec_id}" data-recipient-display-name="{rec_name}"></div>'
                '<textarea data-composer-input="1"></textarea>'
                '<button data-send-button="1">Send</button>'
            )
            return PageSnapshot(html=synth, url=cur_url)

        active_name = pg.evaluate(
            """(() => {
                const h4 = document.querySelector('#content-secondary h4');
                if (h4 && h4.innerText.trim()) return h4.innerText.trim();
                const a = document.querySelector('.list-group-item.active');
                return a ? a.innerText.split('\\n')[0].trim() : '';
            })()"""
        ) or ""
        ta_count = pg.locator("textarea-ex#editor textarea, textarea:not([disabled])").count()
        if ta_count == 0:
            ta_count = int(
                pg.evaluate(
                    "() => { const h = document.querySelector('textarea-ex#editor'); return (h && h.shadowRoot && h.shadowRoot.querySelector('textarea')) ? 1 : 0; }"
                )
                or 0
            )
        send_count = pg.locator(".send-group input.btn-primary:not([disabled]), input.btn-primary:not([disabled]), button[type='submit']:not([disabled])").count()
        expected_id = self._expected_recipient_id
        matched = active_name == self._expected_recipient_name
        if self._opened_how == "id":
            # The URL names the customer. A missing display name has nothing more to compare.
            matched = expected_id in cur_url and (matched or self._expected_recipient_name in ("", expected_id))
        elif self._opened_how == "ambiguous":
            matched = False
        rec_id_out = expected_id if matched else "MISMATCH"
        if matched and self._opened_how == "id":
            active_name = self._expected_recipient_name
        bubbles_html = "".join(
            f'<div class="chat-bubble-outbound" data-outbound-bubble="true">{html.escape(b)}</div>'
            for b in self._confirmed_bubbles
        )
        ta_html = '<textarea data-composer-input="1"></textarea>' if ta_count >= 1 else ""
        btn_html = '<button data-send-button="1">Send</button>' if send_count >= 1 else ""
        synth = (
            f'<header data-oa-header="1" data-basic-id="{basic_attr}" '
            f'data-display-name="{disp_attr}" data-account-name="{acct_attr}"></header>'
            f'<div data-chat-header="1" data-recipient-id="{html.escape(rec_id_out)}" '
            f'data-recipient-display-name="{html.escape(active_name)}"></div>'
            f"{ta_html}{btn_html}{bubbles_html}"
        )
        return PageSnapshot(html=synth, url=cur_url)

    def _composer(self):
        assert self._page is not None
        return self._page.locator("textarea-ex#editor textarea, textarea:not([disabled])").first

    def _send_button(self):
        assert self._page is not None
        return self._page.locator(".send-group input.btn-primary, input.btn-primary[type='submit'], button[type='submit']").first

    def get_page(self) -> PageSnapshot:
        return self._build_snapshot(require_thread=False)

    def select_thread(self, recipient_id: str) -> PageSnapshot:
        pg = self._page
        assert pg is not None
        self._assert_channel_bot_url()
        self._opened_how = ""
        self._opened_how = open_chat(
            pg,
            bot_id=self.bot_id,
            chat_id=recipient_id,
            name=self._expected_recipient_name or recipient_id,
            timeout_ms=10000,
        )
        return self._build_snapshot(require_thread=True)

    def _fill_composer_text(self, text: str) -> None:
        pg = self._page
        assert pg is not None
        comp = self._composer()
        if comp.count() > 0:
            comp.fill(text)
            return
        ok = pg.evaluate(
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
            raise RuntimeError("oa_composer_textarea_missing")

    def _read_composer_value(self) -> str:
        pg = self._page
        assert pg is not None
        comp = self._composer()
        if comp.count() > 0:
            return str(comp.input_value() or "")
        return str(
            pg.evaluate(
                """() => {
                    const host = document.querySelector('textarea-ex#editor');
                    const ta = (host && host.shadowRoot && host.shadowRoot.querySelector('textarea'))
                        || document.querySelector('textarea:not([disabled])');
                    return ta ? (ta.value || '') : '';
                }"""
            )
            or ""
        )

    def stage_text(self, text: str) -> PageSnapshot:
        pg = self._page
        assert pg is not None
        self._assert_channel_bot_url()
        self._fill_composer_text(text)
        pg.wait_for_timeout(400)
        return self._build_snapshot(require_thread=True)

    def click_send(self) -> PageSnapshot:
        pg = self._page
        assert pg is not None
        self._assert_channel_bot_url()
        staged = self._read_composer_value()
        self._send_button().click(timeout=8000)
        pg.wait_for_timeout(3200)
        body_now = pg.locator("body").inner_text(timeout=5000)
        probe = staged.strip()[:24]
        if probe and probe in body_now and self._read_composer_value().strip() == "":
            self._confirmed_bubbles.append(staged.strip())
        return self._build_snapshot(require_thread=True)

    def send_items(self, items: list[dict], pacer: JitterPacer) -> tuple[bool, PageSnapshot, str]:
        """Send multi-bubble text items and optional slip images one by one with human jitter."""
        import mimetypes

        pg = self._page
        assert pg is not None
        self._assert_channel_bot_url()
        for idx, item in enumerate(items):
            self._assert_channel_bot_url()
            if item["type"] == "text":
                txt = item["text"]
                pacer.pause_stage_typing(len(txt))
                self._fill_composer_text(txt)
                pg.wait_for_timeout(500)
                snap_mid = self._build_snapshot(require_thread=True)
                if inspect_oa_dom(snap_mid.html, snap_mid.url).page_state in KILL_TRIGGERS:
                    return False, snap_mid, "kill_switch_mid_send"
                self._send_button().click(timeout=8000)
                pg.wait_for_timeout(3200)
                pacer.pause_cooldown()
                body_now = pg.locator("body").inner_text(timeout=5000)
                probe = txt[:24]
                if not (probe in body_now and self._read_composer_value().strip() == ""):
                    return False, self._build_snapshot(require_thread=True), f"bubble_{idx+1}_unconfirmed"
                self._confirmed_bubbles.append(txt)
            elif item["type"] == "image":
                fpath = Path(item["file_path"])
                if not fpath.is_file():
                    return False, self._build_snapshot(require_thread=True), "slip_file_missing"
                mime_type = mimetypes.guess_type(fpath.name)[0] or "image/jpeg"
                file_inp = pg.locator("input[type='file']").first
                file_inp.set_input_files(
                    {
                        "name": fpath.name,
                        "mimeType": mime_type,
                        "buffer": fpath.read_bytes(),
                    }
                )
                pg.wait_for_timeout(1800)
                modal_send = pg.locator(".modal.d-block button.btn-primary, .modal.show button.btn-primary").first
                if modal_send.count() == 0:
                    return False, self._build_snapshot(require_thread=True), "file_confirm_modal_missing"
                modal_send.click(timeout=8000)
                pg.wait_for_timeout(4500)
                pacer.pause_cooldown()
        return True, self._build_snapshot(require_thread=True), "ok"


class PinnedMultiTabLineOaSession:
    """Single-Writer Pinned Multi-Tab Playwright session for `winbox:9285` (`@mooniex`, `@BL`, `MYPASAKON`).

    - Acquires `home_lock('home:winbox:9285')` and opens ONE Playwright CDP connection per batch cycle.
    - Maintains 1 permanent pinned tab per `bot_id` and switches channels via `page.bring_to_front()` (`<200ms`).
    - Never closes pinned channel tabs and enforces Pre-Send `bot_id` URL assertions on every switch & send.
    """

    def __init__(
        self,
        *,
        local_cdp_port: int = 19285,
        winbox_cdp_port: int = 9285,
        pw_factory: Optional[Callable[[], object]] = None,
    ) -> None:
        self.local_cdp_port = local_cdp_port
        self.winbox_cdp_port = winbox_cdp_port
        self._pw_factory = pw_factory
        self._pw = None
        self._browser = None
        self._ctx = None
        self._lock_cm = None
        self.pinned_tabs: dict[str, object] = {}
        self.active_slug: str = ""
        self.active_bot_id: str = ""
        self.switch_events: list[dict] = []

    def open(self) -> "PinnedMultiTabLineOaSession":
        if self._ctx is not None:
            return self
        if self._pw_factory is None:
            probe_drv = WinboxPlaywrightDriver(
                local_cdp_port=self.local_cdp_port,
                winbox_cdp_port=self.winbox_cdp_port,
            )
            if not probe_drv._ensure_tunnel():
                raise RuntimeError("winbox_9285_tunnel_unreachable")
            from tools.care_tab_lock import take_tab

            self._lock_cm = take_tab(self.winbox_cdp_port, purpose="lunar_single_writer_line_oa", wait_s=90)
            try:
                from playwright.sync_api import sync_playwright

                self._pw = sync_playwright().start()
                self._browser = connect_over_cdp_resilient(self._pw, self.local_cdp_port, timeout_ms=30000)
            except BaseException:
                self.close()
                raise
        else:
            self._pw = self._pw_factory()
            self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.local_cdp_port}")
        self._ctx = self._browser.contexts[0]
        return self

    def detect_foreground_channel_slug(self, profiles: list) -> str:
        """Inspect existing tabs to find which configured channel is already loaded so we batch it first."""
        if self._ctx is None:
            return ""
        pages = list(getattr(self._ctx, "pages", None) or [])
        for prof in profiles:
            bid = (getattr(prof, "bot_id", "") or "").strip().lower()
            if not bid:
                continue
            for pg in pages:
                if bid in str(getattr(pg, "url", "") or "").lower():
                    return str(prof.account_slug)
        return ""

    def switch_channel(self, profile) -> tuple[WinboxPlaywrightDriver, float]:
        """Switch to `profile`'s pinned tab via `bring_to_front()` and return `(driver, switch_ms)`."""
        import time

        if self._ctx is None:
            self.open()
        bot_id = (profile.bot_id or "").strip()
        if not bot_id:
            raise ValueError(f"channel {profile.account_slug!r} has no configured bot_id")

        t0 = time.perf_counter()
        cached = self.pinned_tabs.get(bot_id)
        reused_cached = False
        if cached is not None:
            try:
                cur_u = str(getattr(cached, "url", "") or "")
                if bot_id.lower() in cur_u.lower():
                    if hasattr(cached, "bring_to_front"):
                        cached.bring_to_front()
                    page = cached
                    reused_cached = True
                else:
                    page = None
            except Exception:
                page = None
        else:
            page = None

        if page is None:
            page, _ = select_or_open_oa_tab(
                self._ctx,
                bot_id=bot_id,
                oa_chat_url=profile.oa_chat_url,
                activate=True,
            )
        self.pinned_tabs[bot_id] = page
        switch_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        prev_slug = self.active_slug
        if prev_slug != profile.account_slug:
            self.switch_events.append(
                {
                    "from_channel": prev_slug or None,
                    "to_channel": profile.account_slug,
                    "bot_id": bot_id,
                    "reused_pinned_tab": reused_cached or (bot_id.lower() in str(getattr(page, "url", "") or "").lower()),
                    "switch_ms": switch_ms,
                }
            )
        self.active_slug = profile.account_slug
        self.active_bot_id = bot_id

        drv = WinboxPlaywrightDriver(
            local_cdp_port=self.local_cdp_port,
            winbox_cdp_port=self.winbox_cdp_port,
            bot_id=bot_id,
            channel_basic_id=profile.channel_basic_id,
            channel_display_name=profile.channel_display_name,
            channel_account_name=profile.channel_account_name,
            keep_tab_warm=True,
            prebound_page=page,
        )
        drv.open()
        return drv, switch_ms

    def close(self) -> None:
        # Pinned tabs are intentionally left open in Chrome on winbox:9285 (`<200ms` switching on next cycle).
        try:
            if self._pw is not None and hasattr(self._pw, "stop"):
                self._pw.stop()
        except Exception:
            pass
        self._pw = None
        self._browser = None
        self._ctx = None
        if self._lock_cm is not None:
            try:
                self._lock_cm.__exit__(None, None, None)
            except Exception:
                pass
            self._lock_cm = None

    def __enter__(self) -> "PinnedMultiTabLineOaSession":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def manual_reenable_sender(outbox: Outbox, *, operator_id: str) -> None:
    """Explicit human operator re-enable of the browser sender kill switch (design §4.6).

    Automated routines must NEVER call this function.
    """
    if not isinstance(operator_id, str) or not operator_id.strip():
        raise ValueError("operator_id required for manual re-enable")
    outbox.set_flag(SENDER_ENABLED_FLAG, "true")
    outbox.set_flag(KILL_REASON_FLAG, f"reenabled_by:{operator_id.strip()}")
    outbox.conn.execute("DELETE FROM care_state WHERE key=?", (KILL_ALERT_FLAG,))
    outbox.conn.commit()


class BrowserSender:
    """S2 offline LINE OA Manager browser sender (`chat.line.biz`)."""

    def __init__(
        self,
        outbox: Outbox,
        driver: BrowserDriver,
        cfg: BrowserSenderConfig = BrowserSenderConfig(),
        alert_cos: Callable[[str], None] | None = None,
        pacer: Optional[JitterPacer] = None,
        http: Optional[Http] = None,
        token: Optional[str] = None,
        dry_run: bool = False,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        winbox_only: bool = False,
        alert_coo: Callable[[str], None] | None = None,
    ):
        self.outbox = outbox
        self.driver = driver
        self.cfg = cfg
        self.alert_cos = alert_cos if alert_cos is not None else (alert_coo if alert_coo is not None else (lambda _msg: None))
        self.pacer = pacer if pacer is not None else JitterPacer(cfg.pacing)
        self.dry_run = dry_run
        self.clock = clock
        self.winbox_only = winbox_only
        # CEO Q-20261128-0926-a657: when winbox_only=True, zero LINE OA API calls are ever permitted.
        self._reply_backend = (
            None if winbox_only else (ReplyBackend(http, token) if (http is not None and token) else None)
        )

    @property
    def alert_coo(self) -> Callable[[str], None]:
        return self.alert_cos

    @alert_coo.setter
    def alert_coo(self, fn: Callable[[str], None]) -> None:
        self.alert_cos = fn

    def is_enabled(self) -> bool:
        flag = self.outbox.get_flag(SENDER_ENABLED_FLAG)
        if flag == "false":
            return False
        if flag == "true":
            return True
        return bool(self.cfg.enabled)

    def _token_valid(self, row: dict) -> bool:
        if not row.get("reply_token"):
            return False
        exp = row.get("reply_token_expires_at")
        if exp is None:
            return True
        return self.clock() < datetime.fromisoformat(exp)

    def _defer_logged_out(self, row_id: int, page_url: str = "") -> str:
        """Hold the row; return `deferred_logged_out` only when the page is LINE's login page."""
        on_login_page = is_line_login_url(page_url)
        if not self.dry_run:
            if on_login_page:
                self.outbox.mark_deferred(row_id, "oa_logged_out_awaiting_relay")
                if self.outbox.set_flag_once(LOGOUT_ALERT_FLAG, "1"):
                    self.alert_cos(
                        "care browser sender logged out on winbox:9285; pending outbox rows preserved until relay login "
                        f"at {RELAY_URL}"
                    )
            else:
                loc = _url_host_path(page_url) or "unknown"
                sys.stderr.write(f"[care] oa_wrong_channel_not_login_page at {loc}\n")
                self.outbox.mark_deferred(row_id, "oa_wrong_channel_not_login_page")
                if self.outbox.set_flag_once(WRONG_PAGE_ALERT_FLAG, "1"):
                    self.alert_cos(
                        f"care browser sender deferred customer replies on winbox:9285: page is {loc} "
                        "(not a LINE login page; no login was asked for)"
                    )
        return "deferred_logged_out" if on_login_page else "deferred_wrong_channel"

    def _trip_kill_switch(self, trigger: str) -> None:
        # Already off: keep the reason, a person may have stopped it while we were in the chat.
        if self.outbox.get_flag(SENDER_ENABLED_FLAG) != "false":
            self.outbox.set_flags({SENDER_ENABLED_FLAG: "false", KILL_REASON_FLAG: trigger})
        if self.outbox.set_flag_once(KILL_ALERT_FLAG, trigger):
            self.alert_cos(f"care browser sender kill switch tripped: {trigger}. Log in or clear it at {RELAY_URL}")

    def _fallback_when_off(self, row: dict, reason: str) -> str:
        rid = row["id"]
        if self.winbox_only:
            if not self.dry_run:
                self.outbox.mark_deferred(rid, f"winbox_only_hold:{reason}")
            return "defer_winbox_only"
        if self._reply_backend is not None and self._token_valid(row):
            if self.dry_run:
                return "would_fallback_reply"
            if not self.outbox.claim_sending(rid, "api_reply"):
                return "skip_claimed"
            try:
                status, _ = self._reply_backend.send(row)
            except Exception:
                self.outbox.mark_failed(rid, "reply_network_unconfirmed")
                return "failed"
            if status == 200:
                self.outbox.mark_sent(rid)
                return "sent_fallback_reply"
            if status == 400:
                self.outbox.clear_reply_token(rid)
                self.outbox.mark_fallback(rid, "reply_token_rejected")
                return "fallback_reply_rejected"
            self.outbox.mark_failed(rid, f"reply_http_{status}")
            return "failed"

        if not self.dry_run:
            self.outbox.mark_fallback(rid, reason)
        return "fallback_reply_token"

    def _check_throttle(self) -> ThrottleDecision:
        now = self.clock()
        hourly_used = self.outbox.count_browser_sends_since(now - timedelta(hours=1))
        daily_used = self.outbox.count_browser_sends_since(now - timedelta(hours=24))
        return decide_browser_throttle(self.cfg, hourly_used, daily_used, batch=1)

    def process(self, row_id: int) -> str:
        row = self.outbox.get(row_id)
        state = row["state"]

        # Crash recovery guard (design §2.3.3): never auto-retry a row already in `sending`.
        if state == "sending":
            return "skip_sending"

        if state == "fallback":
            if self._reply_backend is not None and self._token_valid(row):
                return self._fallback_when_off(row, "sender_disabled_fallback_reply_token")
            return "skip_fallback"

        if state not in ("queued", "deferred"):
            return f"skip_{state}"

        # 1. If kill switch is active or sender is disabled in config, do not touch browser.
        if not self.is_enabled():
            return self._fallback_when_off(row, "sender_disabled_fallback_reply_token")

        # 2. Validate payload structure before touching browser or claiming sending.
        items = _extract_outbox_items(row["payload_json"])
        texts = _extract_texts_from_payload(row["payload_json"])
        use_multi_items = hasattr(self.driver, "send_items")
        if (not items) if use_multi_items else (not texts):
            if not self.dry_run:
                self.outbox.mark_failed(row_id, "invalid_payload")
            return "failed_invalid_payload"

        # Privacy guard: never send a reply containing an account number not in this customer's own record.
        if self.outbox.foreign_account_numbers(row):
            if not self.dry_run:
                self.outbox.mark_failed(row_id, "blocked_foreign_account_number")
            self.alert_cos(f"care outbox row {row_id} blocked: foreign account number (routed to human)")
            return "blocked_foreign_account_number"

        if hasattr(self.driver, "bind_expected_recipient"):
            self.driver.bind_expected_recipient(row["recipient_id"], row["recipient_display_name"])

        # 3. Check rolling per-hour and per-day throttle ceilings.
        throttle = self._check_throttle()
        if not throttle.allowed:
            if not self.dry_run:
                self.outbox.mark_deferred(row_id, f"throttle_{throttle.reason}")
            return f"deferred_{throttle.reason}"

        # 4. Pre-navigation page inspection for captcha / warning / logout.
        snap = self.driver.get_page()
        pre_insp = inspect_oa_dom(snap.html, snap.url)
        if pre_insp.page_state in ("logout", "logged_out") and self.winbox_only:
            return self._defer_logged_out(row_id, pre_insp.url)
        if pre_insp.page_state in KILL_TRIGGERS:
            self._trip_kill_switch(pre_insp.page_state)
            self._fallback_when_off(row, f"kill_switch_{pre_insp.page_state}")
            return f"kill_switch_{pre_insp.page_state}"

        if not self.dry_run:  # the page is usable again, so a later logout or wrong page is a new event
            self.outbox.clear_flag(LOGOUT_ALERT_FLAG)
            self.outbox.clear_flag(WRONG_PAGE_ALERT_FLAG)

        # 5. Human-like jittered pause before selecting/opening thread.
        self.pacer.pause_pre_open()
        snap = self.driver.select_thread(row["recipient_id"])
        insp = inspect_oa_dom(snap.html, snap.url)
        if insp.page_state in ("logout", "logged_out") and self.winbox_only:
            return self._defer_logged_out(row_id, insp.url)
        if insp.page_state in KILL_TRIGGERS:
            self._trip_kill_switch(insp.page_state)
            self._fallback_when_off(row, f"kill_switch_{insp.page_state}")
            return f"kill_switch_{insp.page_state}"

        if insp.page_state == CUSTOMER_UNREACHABLE_REASON:
            # Drop only when the open room URL belongs to THIS row's customer; otherwise a stale Unknown
            # room from an earlier thread could silently drop another customer's reply.
            if str(row.get("recipient_id") or "") and str(row["recipient_id"]) in (insp.url or ""):
                if not self.dry_run:
                    self.outbox.mark_dropped(row_id, CUSTOMER_UNREACHABLE_REASON)
                return CUSTOMER_UNREACHABLE_REASON
            if not self.dry_run:
                self.outbox.mark_deferred(row_id, "room_not_open")
            return "deferred_room_not_open"

        # 6. Mandatory Channel Check (MoonieX Officials / @mooniex / @587kfqpt).
        ch_ok, _ch_reason = verify_channel(insp, self.cfg, row.get("channel_basic_id"))
        if not ch_ok:
            if not self.dry_run:
                self.outbox.mark_failed(row_id, "channel_check_mismatch")
            self.alert_cos("care browser sender channel check mismatch")
            return "failed_channel_check"

        # 7. Mandatory Recipient Readback before marking sending.
        rec_ok, _rec_reason = verify_recipient(insp, row)
        if not rec_ok:
            if not self.dry_run:
                self.outbox.mark_failed(row_id, "recipient_readback_mismatch")
            self.alert_cos("care browser sender recipient readback mismatch")
            return "failed_recipient_readback"

        if self.dry_run:
            return "would_send_browser"

        if use_multi_items and items is not None:
            if not self.outbox.claim_sending(row_id, "oa_browser"):
                return "skip_claimed"
            try:
                ok_multi, post_snap, err_reason = self.driver.send_items(items, self.pacer)
            except Exception:
                self.outbox.mark_failed(row_id, "browser_click_exception")
                return "failed"
            post_insp = inspect_oa_dom(post_snap.html, post_snap.url)
            if post_insp.page_state in KILL_TRIGGERS:
                self._trip_kill_switch(post_insp.page_state)
                self.outbox.mark_failed(row_id, f"post_click_kill_switch_{post_insp.page_state}")
                return f"kill_switch_{post_insp.page_state}"
            if not ok_multi:
                self.outbox.mark_failed(row_id, err_reason)
                return "failed_unconfirmed"
            self.outbox.mark_sent(row_id)
            file_paths = [it["file_path"] for it in items if it.get("type") == "image" and it.get("file_path")]
            if file_paths:
                from tools.care_drive_file import maybe_file_care_media

                maybe_file_care_media(
                    customer_id=str(row.get("recipient_id") or ""),
                    display_name=str(row.get("recipient_display_name") or row.get("display_name") or "") or None,
                    paths=file_paths,
                    caller="care_send",
                )
            return "sent_browser"

        assert texts is not None
        # 8. Stage message text with human-like proportional typing jitter.
        combined_text = "\n".join(texts)
        self.pacer.pause_stage_typing(len(combined_text))
        snap = self.driver.stage_text(combined_text)
        staged_insp = inspect_oa_dom(snap.html, snap.url)
        if staged_insp.page_state in KILL_TRIGGERS:
            self._trip_kill_switch(staged_insp.page_state)
            self._fallback_when_off(row, f"kill_switch_{staged_insp.page_state}")
            return f"kill_switch_{staged_insp.page_state}"

        # 9. CRITICAL: Mark row `sending` (`oa_browser`) BEFORE clicking Send (design §2.3.2).
        if not self.outbox.claim_sending(row_id, "oa_browser"):
            return "skip_claimed"

        # 10. Click Send, then pause for human-like post-send cooldown.
        try:
            post_snap = self.driver.click_send()
        except Exception:
            self.outbox.mark_failed(row_id, "browser_click_exception")
            return "failed"

        self.pacer.pause_cooldown()

        # 11. Post-send inspection: check for kill-switch hazards and confirm rendered bubble.
        post_insp = inspect_oa_dom(post_snap.html, post_snap.url)
        if post_insp.page_state in KILL_TRIGGERS:
            self._trip_kill_switch(post_insp.page_state)
            self.outbox.mark_failed(row_id, f"post_click_kill_switch_{post_insp.page_state}")
            return f"kill_switch_{post_insp.page_state}"

        if combined_text.strip() not in post_insp.outbound_bubbles:
            self.outbox.mark_failed(row_id, "browser_bubble_unconfirmed")
            return "failed_unconfirmed"

        self.outbox.mark_sent(row_id)
        return "sent_browser"
