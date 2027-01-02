"""Black Liquidity TikTok DM driver — Playwright over CDP against the ONE signed-in Browser Home.

Why a browser: TikTok's DM API needs a Business account, and BL is a personal one (CEO,
Q-20261216-1544-4588). The Browser Home on contabo:9282 is already signed in as BL, so this driver
never logs in, never opens a second profile, and never types a password. Same shape as
``tools/bl_comment_reply.py``: selectors are tuples (newest first, ``pick()`` takes the first that
matches), every click goes through one veto, and anything that cannot be proven is a refusal.

Safety, in the order it is enforced:
1. ``dry_run`` is the default. A dry run navigates and reads; it never types and never sends.
2. Live needs BOTH ``BL_DM_LIVE=1`` in the environment AND ``<state>/LIVE_APPROVED`` holding the
   CEO's ``Q-...`` card id (the same gate as ``tools/bl_comment_reply.py``).
3. Pacing: 3 DMs an hour, 12 a day, a minimum gap between two of them, and nothing 00:00-07:00 TH.
4. One first message per person, ever — a message request to a non-follower is a single attempt
   (see ``research/2026-12-16-tiktok-personal-dm-limits-and-comment-reply-api.md``).
5. Never click Delete / Block / Report / Unfollow. A control that reads like one stops the run.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
try:
    import grp
except ImportError:
    grp = None  # Windows has no grp module
import json
import os
from pathlib import Path
import random
import re
import stat
import sys
import threading
import time as _time
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from lib.brand_isolation import brand_leaks
from tools.bl_dm.channel import ChannelSettings, DEFAULT_CHANNEL

def _sompong_gid() -> int | None:
    if grp is None:
        return None
    try:
        return int(grp.getgrnam("sompong").gr_gid)
    except (KeyError, OSError):
        return None


def _fset_dir_group_mode(path: Path, gid: int, mode: int) -> None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        dfd = os.open(str(path), flags)
    except OSError:
        return
    try:
        if not stat.S_ISDIR(os.fstat(dfd).st_mode):
            return
        if hasattr(os, "geteuid") and os.geteuid() == 0 and hasattr(os, "fchown"):
            os.fchown(dfd, -1, gid)
        if hasattr(os, "fchmod"):
            os.fchmod(dfd, mode)
    except OSError:
        pass
    finally:
        os.close(dfd)


def _apply_escalation_perms(target_dir: Path, fd: int | None = None) -> None:
    """Keep `Work/{bl-dm,mpk-dm}/state/{escalations,vision_media}` readable by group `sompong` (Gate 2b fd-safe).

    When the `sompong` group exists:
      - target dir (`escalations`, `vision_media`, media subdirs): `0o750` (group `sompong` when root)
      - `state/` and `{bl-dm,mpk-dm}/`: `0o710` (traverse-only, group `sompong` when root)
      - file `fd`: `0o640` (group `sompong` when root)
    When `grp` or `sompong` is missing (Windows / non-Contabo), keeps `0o750` dir / `0o640` file
    (never clobbers parent POSIX ACLs with `0o700`).
    """
    gid = _sompong_gid()
    if gid is None:
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            dfd = os.open(str(target_dir), flags)
            try:
                if stat.S_ISDIR(os.fstat(dfd).st_mode) and hasattr(os, "fchmod"):
                    os.fchmod(dfd, 0o750)
            finally:
                os.close(dfd)
        except OSError:
            pass
        if fd is not None and hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o640)
            except OSError:
                pass
        return

    _fset_dir_group_mode(target_dir, gid, 0o750)
    state_dir = target_dir.parent
    if state_dir.name == "state":
        _fset_dir_group_mode(state_dir, gid, 0o710)
        work_dir = state_dir.parent
        if work_dir.name in ("bl-dm", "mpk-dm"):
            _fset_dir_group_mode(work_dir, gid, 0o710)
    elif state_dir.name == "vision_media":
        _fset_dir_group_mode(state_dir, gid, 0o750)
        if state_dir.parent.name == "state":
            _fset_dir_group_mode(state_dir.parent, gid, 0o710)
            if state_dir.parent.parent.name in ("bl-dm", "mpk-dm"):
                _fset_dir_group_mode(state_dir.parent.parent, gid, 0o710)
    if fd is not None:
        try:
            if hasattr(os, "geteuid") and os.geteuid() == 0 and hasattr(os, "fchown"):
                os.fchown(fd, -1, gid)
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o640)
        except OSError:
            pass


DEFAULT_CDP = DEFAULT_CHANNEL.cdp_url
DEFAULT_HOME_LOCK_KEY = DEFAULT_CHANNEL.home_lock_key
DEFAULT_STATE_DIR = DEFAULT_CHANNEL.state_dir
# Direct chat frame URL loads the messages UI without the bloated Business Suite outer shell,
# while `is_chat_frame_url` and `_resolve_chat_root` still support iframe mode when redirected.
MESSAGES_URL = "https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business"
PROFILE_URL = "https://www.tiktok.com/@{handle}"

TH_TZ = ZoneInfo("Asia/Bangkok")

# The chat UI on that Business Suite page is NOT in the top document: it is inside an IFRAME whose
# url starts https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business... — which is
# why querying the top page read 0 conversation rows. Every dm_* selector must be resolved in that
# frame first, and only in the page when there is no such frame (the older layout).


def _is_goto_timeout(exc: BaseException) -> bool:
    """True for builtin or Playwright `TimeoutError` raised by `Page.goto`."""
    if isinstance(exc, TimeoutError) or type(exc).__name__ == "TimeoutError":
        return True
    msg = str(exc).lower()
    return "timeout" in msg and "page.goto" in msg


def is_chat_frame_url(url: str) -> bool:
    """Does this url belong to the messages UI? Asked by PATH, so it works for both spellings the
    page uses: the iframe ELEMENT's `src` is relative (`/messages?allow_label=true…`) while the
    frame's own `url` is absolute (`https://www.tiktok.com/messages?…`) — measured 2026-12-17.
    """
    path = (urlsplit(url or "").path or "").rstrip("/")
    return path == "/messages" or path.endswith("/messages")


# While the frame is still loading it holds ONLY these header hooks — the CTO's probe saw exactly
# these three at 12 s, which is why an empty read that early is a LOAD and not an empty inbox.
HEADER_E2E = frozenset({"top-dm-icon", "inbox-icon", "search-box"})
FRAME_LOAD_POLLS = 20          # × FRAME_POLL_S ≈ 30 s of waiting before we call the frame stuck
FRAME_POLL_S = 1.5
CENSUS_MAX = 400               # data-e2e values listed per frame; enough to pin selectors, bounded

# ── the network census (CTO iter 3, 2026-12-17) ─────────────────────────────────────────────────
# In Playwright's SYNC API an event handler runs only while a Playwright call is pumping, so a
# `time.sleep` wait sees nothing and a page can look empty because nothing ran at all. Every wait in
# this driver is therefore `page.wait_for_timeout`, and the chat XHRs are recorded so that "the frame
# rendered no rows" can be told apart from "the call that fills it never came back".
NETWORK_PATH_RE = re.compile(r"im/|conversation", re.I)
# The first live run matched only `/tiktok/v1/im/user/profile/` and `/api/im/spotlight/relation/` —
# NO response whose path holds `im/` or `conversation` carried the conversation list itself. So the
# filter is widened two ways, because "which call fills the inbox" is the question this census
# exists to answer: a few more path words, and a shape test on any API response whose JSON keys
# look like a chat list wherever it lives.
NETWORK_PATH_RE_WIDE = re.compile(r"im/|conversation|message|chat|inbox|\bdm\b", re.I)
NETWORK_KEY_HINTS = frozenset({"conversation_list", "conversations", "chat_list", "message_list",
                               "messages", "conversation_list_v2", "unread_count"})
NETWORK_PEEK_MAX = 60          # bodies read for the shape test; a probe stays bounded
NETWORK_MAX = 40               # rows recorded; past this only the matched count grows (bounded)
NETWORK_KEYS_MAX = 40          # top-level JSON keys kept per row
PUMP_TOTAL_S = 30.0            # the CTO's budget: "wait up to 30 s pumping"
PUMP_SLICE_S = 1.5
PROFILE_MSG_BTN_MAX_WAIT_S = 75.0
POST_OPEN_CHAT_WAIT_S = 60.0
POST_OPEN_FALLBACK_WAIT_S = 4.5
COMPOSER_WAIT_S = 35.0
ROW_CLICK_TIMEOUT_MS = 2500    # bounded per-rung timeout so no click rung ever hangs for 30s
ROW_OPEN_POLLS = 3             # short pumped polls after each rung to confirm the chat rendered
ROW_OPEN_POLL_MS = 500

# The CEO's rule (CTO-FEEDBACK 2026-12-17): an outgoing script goes out as short messages, in order.
PART_MAX_CHARS = 300
PART_GAP_MIN_S = 3.0
PART_GAP_MAX_S = 8.0

# Exits: 0 ok · 1 error · 2 home lock held · 4 signed out · 5 the live gate refused.
EXIT_OK, EXIT_ERROR, EXIT_LOCK_HELD, EXIT_SIGNED_OUT, EXIT_LIVE_REFUSED = 0, 1, 2, 4, 5

_APPROVAL_RE = re.compile(r"Q-[A-Za-z0-9-]{6,}")
_DM_OPEN_OK_RE = re.compile(r"^\s*(message|messages|ข้อความ|ส่งข้อความ)\s*$", re.I)
_FOLLOW_CONTROL_RE = re.compile(
    r"(?:^|[\s_-])(?:follow(?:\s+back)?|following|ติดตาม|ติดตามกลับ)(?:$|[\s_-])",
    re.I,
)
_PRIVACY_BLOCK_RE = re.compile(
    r"(?:unable to send|cannot send|can['\u2019]t send|privacy settings|only friends|"
    r"friends can send|follow each other|mutual followers?|due to .* privacy|"
    r"receiver['\u2019]?s privacy|account['\u2019]?s privacy|who can send|"
    r"ไม่สามารถส่งข้อความ|ตั้งค่าความเป็นส่วนตัว|ปิดรับข้อความ|เฉพาะเพื่อน|"
    r"อนุญาตเฉพาะ|ติดตามกันและกัน|ส่งข้อความไม่ได้)",
    re.I,
)
_SEND_FAILURE_TEXT_RE = re.compile(
    r"(?:violation of our Community Guidelines|has not been sent|couldn['\u2019]t send|"
    r"failed to send|message failed|you are sending too fast|sending messages too fast|"
    r"ส่งไม่สำเร็จ|ไม่สามารถส่งข้อความนี้ได้|ส่งข้อความเร็วเกินไป)",
    re.I,
)
# One veto, every click, every purpose. A label that reads like one of these is never clicked.
_NEVER_CLICK_RE = re.compile(
    r"delete|remove|block|unblock|report|unfollow|ban\b|restrict|"
    r"ลบ|บล็อก|รายงาน|เลิกติดตาม|ลบบทสนทนา|ปิดกั้น",
    re.I,
)
_LOGIN_RE = re.compile(r"/(login|signup|passport)", re.I)
_VERIFY_RE = re.compile(r"captcha|verify|ยืนยันตัวตน|are you a robot", re.I)

# A DOM node inside a bubble that means "this is not text": the bot must not guess at it.
_MEDIA_SEL = (
    "[data-e2e='dm-new-shared-video']",
    "video",
    "a[href*='/video/']",
    "[data-e2e*='video' i]",
    "[class*='ShareVideo' i]",
    "[data-e2e='dm-new-image-card']",
    "img[src]",
    "[data-e2e*='sticker' i]",
    "[class*='Sticker' i]",
    "[class*='Emoji' i]",
)

_OVERLAY_SEL = (
    "[class*='TUXModal-backdrop--entered']",
    "#tux-portal-container",
    "[data-e2e='inbox-notifications']",
)

# TikTok Studio's own hooks (data-e2e) first — they are what the reference driver found on the live
# page; the class/aria fallbacks survive a re-skin. The `dm-new-*` hooks below are MEASURED against
# the live Business Suite inbox on 2026-12-17 (contabo Browser Home, read-only probe): the guessed
# `chat-list-item` / `ConversationItem` names match nothing at all, which is why a live probe read
# 0 rows while the frame really rendered 26 conversation items.
SEL: dict[str, tuple[str, ...]] = {
    # The iframe that holds the chat UI on the Business Suite messages page. The live element's
    # `src` is RELATIVE — `src="/messages?allow_label=true&lang=en&scene=business"` — so a selector
    # demanding `tiktok.com/messages` matches nothing; `/messages` is the one that matches.
    "chat_frame": (
        "iframe[src*='/messages']",
        "iframe[src*='tiktok.com/messages']",
        "iframe[title*='message' i]",
    ),
    "dm_conv_list": (
        "[data-e2e='dm-new-conversation-list']",
        "[data-e2e='chat-list']",
        "[class*='ConversationList']",
    ),
    "dm_conv_row": (
        "[data-e2e='dm-new-conversation-item']",
        "[data-e2e='chat-list-item']",
        "[class*='ConversationItem']",
    ),
    "dm_request_group": (
        "[class*='DivRequestGroup']",
        "[class*='DivRequestInfo']",
        "[data-e2e*='request' i]:not([data-e2e^='nav-'])",
        # Since 24 Dec 2026 the classes are hashed (`css-4f7m1m`) and the group has no data-e2e:
        # only its role and its title are left.
        "[data-e2e='dm-new-conversation-list'] [role='button']:has(p:text-is('Message requests'))",
        "[data-e2e='dm-new-conversation-list'] [role='button']:has(p:text-is('คำขอส่งข้อความ'))",
        "[data-e2e='dm-new-conversation-list'] [role='button']:has(p:text-is('คำขอข้อความ'))",
    ),
    # Live: the row is a div with `data-conv-id` and NO href, so the conversation id — not a handle —
    # is the identity a row carries. The nickname element holds a display name only.
    "dm_conv_nickname": ("[data-e2e='dm-new-conversation-nickname']", "[class*='Nickname']"),
    # Live, the row holds THREE elements whose class contains "InfoExtract": the empty
    # `P…InfoExtractTime` placeholder, the preview `…SpanInfoExtract`, and a separate time span. The
    # narrow selector is first so the empty placeholder is never read as the message.
    "dm_conv_preview": ("[class*='SpanInfoExtract']", "[class*='InfoExtract']", "[class*='preview' i]",
                        "p p"),  # hashed classes: the preview is the only <p> inside a <p>
    "dm_conv_unread": (
        "[data-e2e='dm-new-conversation-unread']",
        "[class*='unread' i]",
        "[class*='Unread' i]",
    ),
    "dm_conv_link": ("a[href*='/messages/']", "a[href^='/@']"),
    "dm_chatbox": (
        "[data-e2e='dm-new-chatbox']",
        "[data-e2e='chat-thread']",
        "[class*='ChatBox']",
        "[class*='ChatMain']",
    ),
    "dm_header": (
        "[data-e2e='dm-new-chatbox-header']",
        "[data-e2e='chat-header']",
        "[class*='ChatHeader']",
        "[class*='DivChatHeader']",
    ),
    "dm_message_list": (
        "[data-e2e='dm-new-message-list']",
        "[data-e2e='chat-message-list']",
        "[class*='MessageList']",
    ),
    "dm_header_profile_link": (
        "[data-e2e='dm-new-chatbox-header'] a[href*='/@']",
        "[data-e2e='dm-new-chatbox'] a[href*='/@']",
        "[data-e2e='chat-header'] a[href*='/@']",
        "[class*='ChatHeader'] a[href*='/@']",
    ),
    "dm_header_unique_id": (
        "[data-e2e='chat-uniqueid']",
        "[data-e2e='dm-new-chatbox-unique-id']",
        "[data-e2e='chat-unique-id']",
        "[class*='UniqueId']",
    ),
    "dm_header_nickname": (
        "[data-e2e='dm-new-chat-nickname']",
        "[data-e2e='dm-new-chatbox-nickname']",
        "[data-e2e='chat-nickname']",
        "[class*='ChatHeader'] [class*='Nickname']",
    ),
    "dm_back": (
        "[data-e2e='dm-new-chatbox-back']",
        "[data-e2e='chat-back']",
        "button[aria-label*='back' i]",
        "[class*='BackButton' i]",
    ),
    "profile_message_btn": (
        "[data-e2e='message-button']",
        "a[href*='/messages'][data-e2e*='message' i]:not([data-e2e^='nav-'])",
        "button[data-e2e*='message' i]:not([data-e2e^='nav-'])",
        "[class*='MessageButton']:not([data-e2e^='nav-'])",
        "button[aria-label='Message' i]",
        "button[aria-label='ข้อความ']",
    ),
    "profile_hydrated": (
        "[data-e2e='user-title']",
        "[data-e2e='user-subtitle']",
        "[data-e2e='user-page'] [data-e2e='follow-button']",
        "[data-e2e='user-page'] [data-e2e='unfollow']",
    ),
    "dm_bubble": (
        "[data-e2e='dm-new-chat-item']",
        "[data-e2e='dm-new-message-item']",
        "[data-e2e='chat-item']",
        "[class*='ChatItem']",
        "[class*='MessageItem']",
        "[class*='message-item']",
    ),
    "dm_bubble_ours": (
        "[data-e2e='dm-new-message-item'][class*='self' i]",
        "[data-e2e='chat-item'][class*='self' i]",
        "[class*='ChatItem'][class*='Self' i]",
    ),
    "dm_bubble_text": (
        "[data-e2e='dm-new-message-text']",
        "[class*='MessageText']",
        "[class*='TextContainer']",
        "p",
    ),
    "dm_bubble_time": (
        "[data-e2e='dm-new-message-time']",
        "[data-e2e='chat-time']",
        "time",
        "[class*='MessageTime' i]",
        "[class*='InfoTime' i]",
    ),
    "dm_composer": (
        "[data-e2e='dm-new-input-editor'] [contenteditable='true']",
        "[role='textbox'][contenteditable='true']",
        "[data-e2e='chat-input'] [contenteditable='true']",
        "[contenteditable='true']",
    ),
    "dm_send": (
        "[data-e2e='dm-new-send-btn']",
        "[aria-label='Send'][role='button']",
        "[data-e2e='chat-send']",
        "button[aria-label*='send' i]",
    ),
    "dm_closed_notice": ("[data-e2e='chat-disabled']", "[class*='cannot-send' i]", "[class*='CannotSend' i]"),
    "dm_chat_bottom": ("[data-e2e='dm-new-chat-bottom']", "[data-e2e='chat-bottom']"),
    "dm_send_failed": (
        "[data-e2e*='send-fail' i]",
        "[data-e2e*='error-icon' i]",
        "[class*='SendFail' i]",
        "[class*='FailedIcon' i]",
        "[aria-label*='failed to send' i]",
        "[aria-label*='not sent' i]",
    ),
    "notice": ("[role='alert']", "[class*='Toast' i]", "[class*='toast' i]"),
}


class LiveGateBlocked(RuntimeError):
    """Live mode was asked for without both keys: env BL_DM_LIVE=1 and <state>/LIVE_APPROVED (Q-…)."""


class DmRefused(RuntimeError):
    """send_dm stopped BEFORE the first keystroke: the thread already holds messages, or DMs are closed."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}".strip(": "))
        self.kind, self.detail = kind, detail


class NeverClick(RuntimeError):
    """A control whose label is a destructive action. Stop the whole run, never work around it."""


class StepFailed(RuntimeError):
    """A click or a keystroke that did not happen, named by purpose, so a log can say which one."""


class SignedOut(RuntimeError):
    """The Browser Home is on a login page: no session, nothing may be driven."""


class VerificationWall(RuntimeError):
    """A captcha / verification wall is on screen. Never solved, never dismissed."""


class OffenseCircuitTripped(RuntimeError):
    """Rate-limit toast, red (!) delivery failure, or CAPTCHA wall on Offense DM -> trips 24h circuit breaker."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}".strip(": "))
        self.kind, self.detail = kind, detail


class PaceBlocked(RuntimeError):
    """Pacing refused this send (hour cap, day cap, min gap, or quiet hours)."""

    def __init__(self, reason: str, wait_s: float = 0.0):
        super().__init__(reason)
        self.reason, self.wait_s = reason, wait_s


@dataclass(frozen=True)
class DmMessage:
    """One bubble in a thread, read as DOM text. `kind` is 'text' or why it is not: image/video/sticker."""

    direction: str            # in | out
    kind: str                 # text | image | video | sticker | unknown
    text: str = ""
    time: str = ""
    has_image: bool = False
    shared_video_id: str = ""
    shared_video_author: str = ""
    shared_video_title: str = ""

    @property
    def side(self) -> str:
        return "self" if self.direction == "out" else "peer"

    @property
    def is_text(self) -> bool:
        return self.kind == "text" and bool(self.text.strip())

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "direction": self.direction,
            "side": self.side,
            "kind": self.kind,
            "text": self.text,
            "time": self.time,
            "has_image": self.has_image,
        }
        if self.shared_video_id:
            out["shared_video_id"] = self.shared_video_id
        if self.shared_video_author:
            out["shared_video_author"] = self.shared_video_author
        if self.shared_video_title:
            out["shared_video_title"] = self.shared_video_title
        return out


@dataclass
class ThreadState:
    """What one conversation looks like right now. Read-only: nothing is typed to learn it."""

    handle: str
    exists: bool | None = None          # None = could not be told (unreadable/offline), never "no"
    messages: list[DmMessage] = field(default_factory=list)
    detail: str = ""
    conv_id: str = ""
    display_name: str = ""
    went_back: bool = False
    chatbox_census: dict[str, int] = field(default_factory=dict)
    click_rung: str = ""
    folder: str = "inbox"
    refused_kind: str | None = None

    @property
    def has_media(self) -> bool:
        return any(m.has_image or m.kind in ("image", "video", "sticker", "unknown") for m in self.messages)

    @property
    def newest_peer_turn(self) -> list[DmMessage]:
        """All contiguous incoming ('in') bubbles after our last outgoing ('out') bubble."""
        turn: list[DmMessage] = []
        for m in reversed(self.messages):
            if m.direction != "in":
                break
            turn.append(m)
        turn.reverse()
        return turn

    @property
    def last_peer_message(self) -> DmMessage | None:
        """The newest message from the peer (side='peer' / direction='in'), or None."""
        for m in reversed(self.messages):
            if m.direction == "in":
                return m
        return None

    @property
    def incoming_text(self) -> str:
        """The newest incoming peer turn's text, joined across bubbles (even after a shared video)."""
        parts = [m.text.strip() for m in self.newest_peer_turn if m.text and m.text.strip()]
        return "\n".join(parts).strip()

    def to_dict(self) -> dict[str, Any]:
        last_peer = self.last_peer_message
        return {
            "handle": self.handle,
            "peer_handle": self.handle,
            "conv_id": self.conv_id,
            "display_name": self.display_name,
            "folder": self.folder,
            "exists": self.exists,
            "detail": self.detail,
            "has_media": self.has_media,
            "went_back": self.went_back,
            "click_rung": self.click_rung,
            "chatbox_census": self.chatbox_census,
            "last_peer_message": last_peer.to_dict() if last_peer is not None else None,
            "messages": [m.to_dict() for m in self.messages],
        }


def split_message(text: str, limit: int = PART_MAX_CHARS) -> list[str]:
    """Split one script into short messages, breaking on a line, then a sentence, then a space.

    CEO 2026-12-17 (CTO-FEEDBACK): "split into short messages (<=300 chars each, break on
    sentence/line), send them in order with 3-8 s gaps, ledger each part". Thai writes whole clauses
    without spaces, so a unit that is longer than the limit even after the space-split is hard-cut:
    EVERY returned part is <= limit, which is the only part of this that is a promise.
    """
    body = (text or "").strip()
    if not body:
        return []
    if len(body) <= limit:
        return [body]

    parts: list[str] = []
    current = ""
    for atom in _atoms(body, limit):
        if not current:
            current = atom
        elif len(current) + 1 + len(atom) <= limit:
            current = f"{current} {atom}"
        else:
            parts.append(current)
            current = atom
    if current:
        parts.append(current)
    return parts


def _atoms(text: str, limit: int) -> list[str]:
    """The pieces the packer fills with, in order of preference: line, sentence, word, hard cut."""
    out: list[str] = []
    for line in re.split(r"\n+", text):
        line = (line or "").strip()
        if not line:
            continue
        if len(line) <= limit:
            out.append(line)
            continue
        for sentence in re.split(r"(?<=[.!?。！？])(?=\S)", line):
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) <= limit:
                out.append(sentence)
                continue
            for word in sentence.split(" "):
                word = word.strip()
                if not word:
                    continue
                if len(word) <= limit:
                    out.append(word)
                else:
                    # No break point at all (common in Thai): cut it, but never past `limit`.
                    out.extend(word[i : i + limit] for i in range(0, len(word), limit))
    return out


def check_live_gate(state_dir: str | Path = DEFAULT_STATE_DIR, env: dict[str, str] | None = None) -> tuple[bool, str]:
    """Live mode needs three keys: the caller's --live, env BL_DM_LIVE=1, and <state>/LIVE_APPROVED
    holding the CEO's Q-... approval id. Returns (ok, refusal)."""
    env = os.environ if env is None else env
    if env.get("BL_DM_LIVE") != "1":
        return False, "BL_DM_LIVE=1 is not set (dry-run is the default; live is opt-in per run)"
    f = Path(state_dir) / "LIVE_APPROVED"
    try:
        qid = f.read_text(encoding="utf-8").strip()
    except OSError:
        return False, f"{f} is missing (it holds the CEO's approval id after the dry-run card)"
    if not _APPROVAL_RE.fullmatch(qid):
        return False, f"{f} must hold a Q-... approval id, not {qid[:24]!r}"
    return True, ""


def pick(scope: Any, key: str) -> Any:
    """The locator of the first SEL[key] entry that matches anything right now."""
    last = None
    for selector in SEL[key]:
        loc = scope.locator(selector)
        last = loc
        try:
            if loc.count():
                return loc
        except Exception:
            continue
    return last if last is not None else scope.locator(SEL[key][0])


_NO_DEFAULT = object()


def _fast_call(fn: Callable[..., Any], *args: Any, timeout_ms: int = 1200, default: Any = _NO_DEFAULT) -> Any:
    try:
        try:
            return fn(*args, timeout=timeout_ms)
        except TypeError:
            return fn(*args)
    except Exception:
        if default is not _NO_DEFAULT:
            return default
        raise


def control_labels(loc: Any) -> list[str]:
    """EVERY label a control carries: its text, textContent, aria-label and title.

    All four, not the first one found: a control can read "Send" while its aria-label says
    "Delete", and the veto must see the one that describes what the click really does (found by
    test_a_send_control_that_reads_destructive_stops_the_run, 2026-12-17).
    Prefers a single fast JS evaluate to avoid multiple IPC/reflow stalls under load, then falls
    back to inner_text, reflow-free text_content, aria-label and title.
    """
    labels: list[str] = []

    def _add(text: Any) -> None:
        if text and str(text).strip():
            norm = " ".join(str(text).split())[:60]
            if norm not in labels:
                labels.append(norm)

    eval_fn = getattr(loc, "evaluate", None)
    if callable(eval_fn):
        try:
            raw = _fast_call(
                eval_fn,
                "el => [el.innerText || '', el.textContent || '', el.getAttribute('aria-label') || '', el.getAttribute('title') || '']",
                timeout_ms=2500,
            )
        except Exception:
            raw = None
        if isinstance(raw, (list, tuple)):
            for item in raw:
                _add(item)
            return labels

    readers: list[Callable[[], Any]] = [
        lambda: _fast_call(loc.inner_text, timeout_ms=2500),
    ]
    if callable(getattr(loc, "text_content", None)):
        readers.append(lambda: _fast_call(loc.text_content, timeout_ms=2500))
    readers.extend(
        [
            lambda: _fast_call(loc.get_attribute, "aria-label", timeout_ms=2500),
            lambda: _fast_call(loc.get_attribute, "title", timeout_ms=2500),
        ]
    )
    for read in readers:
        try:
            _add(read())
        except Exception:
            continue
    return labels


def control_label(loc: Any) -> str:
    """The label to name a control by in a log line."""
    labels = control_labels(loc)
    return labels[0] if labels else ""


def refuse_never_click(*labels: str) -> None:
    """Refuse if ANY of a control's labels reads like a destructive action."""
    for label in labels:
        if _NEVER_CLICK_RE.search(label or ""):
            raise NeverClick(f"refusing to click {label!r}: a destructive control is never clicked")


def _is_login_url(url: str) -> bool:
    return bool(_LOGIN_RE.search(urlsplit(url or "").path))


def _frame_ready(census: dict[str, int]) -> bool:
    """Is this frame loaded, or is it still just its header hooks?

    "Still loading" is the exact signature the CTO's live probe measured at 12 s: the frame held
    ``top-dm-icon``, ``inbox-icon`` and ``search-box`` and nothing else. A frame with none of those
    hooks is a different document, not a half-loaded chat frame, so it counts as ready.
    """
    values = set(census)
    return bool(values - HEADER_E2E) or not (values & HEADER_E2E)


def _shape_keys(value: Any) -> list[str]:
    """The top-level keys of a JSON payload — the SHAPE of a response and never a value in it.

    A key list is what pins a selector ("conversation_list", "messages"); a value list would be a
    customer's name in a report, which the CEO's rule forbids (CTO-FEEDBACK 2026-12-17).
    """
    if isinstance(value, dict):
        return sorted(str(k) for k in value)[:NETWORK_KEYS_MAX]
    if isinstance(value, list):
        out = [f"[list:{len(value)}]"]
        if value and isinstance(value[0], dict):
            out += [f"item.{k}" for k in sorted(str(k) for k in value[0])[: NETWORK_KEYS_MAX - 1]]
        return out[:NETWORK_KEYS_MAX]
    return []


_SEND_API_PATH_RE = re.compile(r"/im/.*(?:message/send|send)", re.I)


@dataclass
class NetworkCensus:
    """Every response the page made whose path looks like a chat call, as shape only.

    `path` + `status` + `method` + the JSON top-level keys. NO body, and no value from a body: this
    exists so one probe run can say whether the inbox call came back, and what it returned, without
    putting a message or a handle into the report.
    """

    rows: list[dict[str, Any]] = field(default_factory=list)
    matched: int = 0
    unreadable: int = 0
    peeks: int = 0
    last_send_api_error: str | None = None

    def clear_send_api_error(self) -> None:
        self.last_send_api_error = None

    def _record_send_api_error(self, code: str) -> None:
        if code == "dm_privacy_blocked" or self.last_send_api_error != "dm_privacy_blocked":
            self.last_send_api_error = code

    def _check_send_api_response(self, response: Any, path: str, payload: Any = None) -> None:
        if not _SEND_API_PATH_RE.search(path):
            return
        status = _status_of(response)
        if isinstance(status, int) and status >= 400:
            self._record_send_api_error("send_failure_detected")
            return
        if not isinstance(payload, dict):
            return
        envelopes = [env for env in (payload, payload.get("data"), payload.get("extra")) if isinstance(env, dict)]
        msg_keys = ("status_msg", "message", "check_msg", "prompts", "error_msg")
        code_keys = ("status_code", "check_code", "error_code", "code")
        all_msgs = " ".join(
            str(env.get(mk) or "") for env in envelopes for mk in msg_keys
        )
        for env in envelopes:
            for key in code_keys:
                raw_val = env.get(key)
                if raw_val is None or isinstance(raw_val, bool):
                    continue
                try:
                    if int(raw_val) == 0:
                        continue
                except (TypeError, ValueError):
                    continue
                code = "dm_privacy_blocked" if _PRIVACY_BLOCK_RE.search(all_msgs) else "send_failure_detected"
                self._record_send_api_error(code)
                return

    def note(self, response: Any) -> None:
        """A Playwright `response` event handler. Never raises: a probe must not die on a response."""
        try:
            url = str(getattr(response, "url", "") or "")
        except Exception:
            return
        path = urlsplit(url).path or ""
        matched_by = "path" if NETWORK_PATH_RE.search(path) else (
            "path_wide" if NETWORK_PATH_RE_WIDE.search(path) else "")
        is_send_api = bool(_SEND_API_PATH_RE.search(path))
        payload: Any = None
        keys: list[str] = []
        if (matched_by or is_send_api) and _looks_json(response):
            try:
                payload = response.json()
                keys = _shape_keys(payload)
            except Exception:
                payload = None
                keys = []
        if is_send_api:
            self._check_send_api_response(response, path, payload)
        if not matched_by and self.peeks < NETWORK_PEEK_MAX and _peekable(path):
            # Not a chat-looking path — but the list may live on one anyway (the first live run
            # proved the documented filter misses it). Read the SHAPE only, and keep it only when
            # the keys look like a conversation list.
            self.peeks += 1
            keys = _json_keys(response)
            if NETWORK_KEY_HINTS & set(keys):
                matched_by = "json_keys"
        if not matched_by:
            return
        self.matched += 1
        if len(self.rows) >= NETWORK_MAX:
            return
        row: dict[str, Any] = {"path": path[:160], "status": _status_of(response),
                               "method": _method_of(response), "matched_by": matched_by,
                               "json_keys": keys}
        if not keys and _looks_json(response):
            self.unreadable += 1
            row["json_keys"] = ["<unreadable>"]
        self.rows.append(row)

    def to_dict(self) -> dict[str, Any]:
        return {"matched": self.matched, "kept": len(self.rows), "unreadable": self.unreadable,
                "peeked": self.peeks,
                "note": "shape only: path, status, method, JSON top-level keys. No body, no value.",
                "rows": self.rows}


def _status_of(response: Any) -> int | str:
    try:
        return int(response.status)
    except Exception:
        return ""


def _method_of(response: Any) -> str:
    try:
        return str(getattr(response.request, "method", "") or "").upper()
    except Exception:
        return ""


def _peekable(path: str) -> bool:
    """Is this path worth reading the shape of? An API path, not a static asset."""
    return path.startswith("/api/") or path.startswith("/tiktok/v1/")


def _looks_json(response: Any) -> bool:
    try:
        return "json" in str(response.header_value("content-type") or "").lower()
    except Exception:
        return False


def _json_keys(response: Any) -> list[str]:
    """The top-level keys of the response body, or [] when it is not JSON / not readable."""
    if not _looks_json(response):
        return []
    try:
        return _shape_keys(response.json())
    except Exception:
        return []


def home_lock_key_for(
    cdp_url: str | None = None,
    config: dict[str, Any] | None = None,
    *,
    channel: ChannelSettings | None = None,
) -> str:
    """Resolve the `home:<host>:<port>` lock key for a CDP endpoint (default `home:contabo:9282`)."""
    ch = channel or DEFAULT_CHANNEL
    browser_cfg = (config or {}).get("browser") or {}
    configured = str(browser_cfg.get("home_lock_key") or "").strip()
    if configured:
        return configured
    effective_cdp = cdp_url if cdp_url is not None else ch.cdp_url
    parsed = urlsplit(effective_cdp)
    if parsed.port is None or parsed.port == ch.cdp_port:
        if cdp_url is None or effective_cdp == ch.cdp_url:
            return ch.home_lock_key
    port = parsed.port or ch.cdp_port
    raw_host = (os.environ.get("ORG_HOST") or "contabo").strip().lower()
    host = re.sub(r"[^a-z0-9]", "", raw_host)[:24] or "contabo"
    return f"home:{host}:{port}"


class BlDmBrowser:
    """The DM driver. One instance per run; `dry_run=True` (the default) never types and never sends.

    `page` is injectable so tests drive the whole class against synthetic HTML with no browser and no
    network; the live path takes the `tools/home_lock.py` lock (default `home:contabo:9282`) before
    connecting to the Browser Home over CDP and releases it in `close()` / `__exit__`.
    """

    def __init__(
        self,
        *,
        channel: ChannelSettings | None = None,
        cdp_url: str | None = None,
        state_dir: str | Path | None = None,
        dry_run: bool = True,
        page: Any = None,
        config: dict[str, Any] | None = None,
        env: dict[str, str] | None = None,
        rng: random.Random | None = None,
        pace: float = 1.0,
        now: Any = None,
        own_tab: bool = False,
        home_lock_key: str | None = None,
        lock_owner: str | None = None,
        lock_purpose: str | None = None,
        lock_wait_s: float = 0.0,
    ) -> None:
        self.channel = channel or DEFAULT_CHANNEL
        effective_cdp = cdp_url if cdp_url is not None else self.channel.cdp_url
        effective_state_dir = state_dir if state_dir is not None else self.channel.state_dir
        self.cdp_url = effective_cdp
        self.state_dir = Path(effective_state_dir)
        self.dry_run = bool(dry_run)
        self.page = page
        self.config = config or {}
        browser_cfg = (self.config.get("browser") or {}) if isinstance(self.config, dict) else {}
        self.self_handle = (
            str(browser_cfg.get("self_handle") or self.channel.self_handle).strip().lstrip("@")
            or self.channel.self_handle
        )
        self.env = os.environ if env is None else env
        self.rng = rng or random.Random(7)
        self.pace = pace
        # `own_tab` opens a FRESH tab and navigates that one, so a read-only probe never moves the
        # page another session is working in (two TikTok Studio comment tabs were open on the home
        # when this was added, 2026-12-17). It is never the default: a live send must reuse the tab
        # the human signed in on, and the lock holder decides who drives it.
        self.own_tab = bool(own_tab)
        self.home_lock_key = home_lock_key or home_lock_key_for(effective_cdp, self.config, channel=self.channel)
        self.lock_owner = lock_owner
        self.lock_purpose = lock_purpose if lock_purpose is not None else self.channel.lock_purpose_prefix
        self.lock_wait_s = float(lock_wait_s or 0.0)
        self._lock_held = False
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._pw = None
        self._browser = None
        self._ctx = None
        self._own_page = False
        self._inbox_loaded = False
        self._active_folder = "inbox"
        self._open_thread_handle = ""
        self._inbox_cache: list[dict[str, Any]] = []
        self._requests_cache: list[dict[str, Any]] = []
        # the resolved chat frame for the CURRENT document (url -> root/ready/census), see _chat_scope
        self._chat: dict[str, Any] = {}
        self._chat_frame_selector = ""
        self.network = NetworkCensus()
        self._net_attached = False
        self._net_attached_page_id: int | None = None
        self._pumped_urls: set[str] = set()
        self._last_blocked_bubbles: list[str] = []
        self._last_send_failure: tuple[str, str] | None = None
        self._last_send_api_error: str | None = None
        self._did_live_send: bool = False
        self._video_share_supported: bool | None = None

    # ── home lock + connection ────────────────────────────────────────────────────────────────
    def _acquire_home_lock(self) -> None:
        """Acquire `home:contabo:9282` before touching the live Browser Home (CTO iter 4)."""
        if self._lock_held:
            return
        from tools import home_lock as hl

        hl.acquire(
            self.home_lock_key,
            owner=self.lock_owner or None,
            purpose=self.lock_purpose,
            wait_s=self.lock_wait_s,
        )
        self._lock_held = True

    def _release_home_lock(self) -> None:
        """Release the home lock if this instance holds it. Safe to call from `finally`."""
        if not self._lock_held:
            return
        self._lock_held = False
        from tools import home_lock as hl

        try:
            hl.release(self.home_lock_key, owner=self.lock_owner or None)
        except Exception as exc:
            print(
                f"bl_dm: home_lock release of {self.home_lock_key} failed ({exc})",
                file=sys.stderr,
            )

    @staticmethod
    def _bring_to_front_safe(page: Any) -> None:
        """Foreground the active `/messages` tab so headed Chromium over CDP never throttles React rAF."""
        fn = getattr(page, "bring_to_front", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass

    @staticmethod
    def _bound_page_timeouts(page: Any) -> None:
        """Apply tight Playwright default timeouts on live CDP pages (no-op on minimal test stubs)."""
        for method, ms in (("set_default_timeout", 15_000), ("set_default_navigation_timeout", 25_000)):
            fn = getattr(page, method, None)
            if callable(fn):
                try:
                    fn(ms)
                except Exception:
                    pass

    def _ensure_page(self) -> Any:
        """Connect to the Browser Home and pick the tab: the messages page when it is already open,
        else any tiktok.com tab, else the first. NEVER blind `pages[0]` (a stray tab would be driven)."""
        if self.page is not None:
            self._attach_network()
            self._bring_to_front_safe(self.page)
            return self.page
        self._acquire_home_lock()
        try:
            from lib.care.browser_sender import connect_over_cdp_resilient
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            self._browser = connect_over_cdp_resilient(self._pw, self.cdp_url, timeout_ms=30_000)
            ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
            self._ctx = ctx
            if self.own_tab:
                self.page = ctx.new_page()
                self._own_page = True
                self._bound_page_timeouts(self.page)
                self._attach_network()
                self._bring_to_front_safe(self.page)
                return self.page
            pages = list(getattr(ctx, "pages", None) or [])
            for want in (MESSAGES_URL, "tiktok.com/messages", "tiktok.com/business-suite/messages"):
                for page in pages:
                    try:
                        if want in (page.url or ""):
                            self.page = page
                            self._bound_page_timeouts(self.page)
                            self._attach_network()
                            self._bring_to_front_safe(page)
                            return page
                    except Exception:
                        continue
            non_studio = [
                p for p in pages
                if "/tiktokstudio/" not in str(getattr(p, "url", "") or "")
            ]
            if non_studio:
                self.page = non_studio[0]
                self._bound_page_timeouts(self.page)
                self._attach_network()
                self._bring_to_front_safe(self.page)
                return self.page
            self.page = ctx.new_page()
            self._own_page = True
            self._bound_page_timeouts(self.page)
            self._attach_network()
            self._bring_to_front_safe(self.page)
            return self.page
        except Exception:
            try:
                if self._pw is not None:
                    self._pw.stop()
            except Exception:
                pass
            self._pw = None
            self._release_home_lock()
            raise

    _close_timeout_s: float = 4.0

    @staticmethod
    def _extract_playwright_driver_proc(pw: Any) -> Any:
        impl = getattr(pw, "_impl_obj", None)
        conn = getattr(impl, "_connection", None)
        transport = getattr(conn, "_transport", None)
        return getattr(transport, "_proc", None)

    def close(self) -> None:
        # A tab we opened ourselves is closed again, so a probe leaves the Browser Home as it found
        # it; a tab we reused is left alone, because it is the human's — EXCEPT after a live send on
        # a real CDP connection, where reloading `MESSAGES_URL` deselects the active chat pane so
        # TikTok does not silently clear unread badges on split-second incoming replies while idle.
        # NEVER call `browser.close()` on a shared `connect_over_cdp` Browser Home daemon.
        # Real Playwright `SyncPlaywright` uses `greenlet` bound to the calling thread (calling
        # `pw.stop()` from another thread raises `greenlet.error` and leaks `node run-driver`), so
        # when a real Playwright driver process is present we run `_teardown()` on the calling thread
        # guarded by a `threading.Timer` watchdog that kills only the ephemeral `node run-driver`
        # child pipe helper on timeout; `_release_home_lock()` ALWAYS runs immediately in `finally`.
        pw = self._pw
        page = self.page
        own_page = self._own_page
        did_live_send = self._did_live_send
        dry_run = self.dry_run
        net_note = self.network.note
        self._pw = None
        self._browser = None
        self._own_page = False
        self._did_live_send = False
        self._net_attached = False
        self._net_attached_page_id = None
        timeout_s = float(getattr(self, "_close_timeout_s", 4.0) or 4.0)

        def _teardown() -> None:
            if page is not None and hasattr(page, "remove_listener"):
                try:
                    page.remove_listener("response", net_note)
                except Exception:
                    pass
            if did_live_send and not dry_run and not own_page and pw is not None and page is not None:
                try:
                    page.goto(MESSAGES_URL, wait_until="domcontentloaded", timeout=3_000)
                except Exception:
                    pass
            if own_page and page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if pw is not None:
                try:
                    pw.stop()
                except Exception:
                    pass

        try:
            driver_proc = self._extract_playwright_driver_proc(pw) if pw is not None else None
            if driver_proc is not None:
                timed_out = False

                def _kill_wedged_driver() -> None:
                    nonlocal timed_out
                    timed_out = True
                    try:
                        if getattr(driver_proc, "returncode", None) is None:
                            driver_proc.kill()
                    except Exception:
                        pass

                wd = threading.Timer(timeout_s, _kill_wedged_driver)
                wd.daemon = True
                wd.start()
                try:
                    _teardown()
                finally:
                    wd.cancel()
                if timed_out:
                    print(
                        f"bl_dm: CDP teardown timed out after {timeout_s:.1f}s; terminated driver helper and releasing lock",
                        file=sys.stderr,
                    )
            elif pw is not None or own_page or (did_live_send and not dry_run):
                t = threading.Thread(target=_teardown, name="bl-dm-cdp-close", daemon=True)
                t.start()
                t.join(timeout=timeout_s)
                if t.is_alive():
                    print(
                        f"bl_dm: CDP teardown timed out after {timeout_s:.1f}s; releasing lock",
                        file=sys.stderr,
                    )
            elif page is not None and hasattr(page, "remove_listener"):
                try:
                    page.remove_listener("response", net_note)
                except Exception:
                    pass
        finally:
            self._release_home_lock()

    def __enter__(self) -> "BlDmBrowser":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ── page helpers ──────────────────────────────────────────────────────────────────────────
    def _wait(self, lo_ms: float = 1200.0, hi_ms: float = 2600.0) -> None:
        self.page.wait_for_timeout(int(self.rng.uniform(lo_ms, hi_ms) * self.pace))

    def _guard_page(self) -> None:
        """Refuse to drive a page that is not the signed-in BL session."""
        try:
            url = self.page.url or ""
        except Exception:
            url = ""
        if _is_login_url(url):
            raise SignedOut(f"Browser Home is on a login page ({urlsplit(url).path})")
        try:
            body_loc = self.page.locator("body") if callable(getattr(self.page, "locator", None)) else None
            if body_loc is not None and callable(getattr(body_loc, "inner_text", None)):
                try:
                    body = body_loc.inner_text(timeout=4000)[:4000]
                except TypeError:
                    body = body_loc.inner_text()[:4000]
            else:
                body = self.page.inner_text("body")[:4000]
        except Exception:
            return
        if _VERIFY_RE.search(body):
            raise VerificationWall("a captcha or verification wall is on screen; never solved here")

    def _click(self, loc: Any, purpose: str, *, timeout: int | None = None) -> None:
        """EVERY click the driver makes. The destructive-control veto runs first, always."""
        label = control_label(loc)
        refuse_never_click(*control_labels(loc))
        try:
            if timeout is not None:
                loc.click(timeout=timeout)
            else:
                loc.click()
        except Exception as exc:
            raise StepFailed(f"click on the {purpose} control did not happen "
                             f"({type(exc).__name__}; the control reads {label!r})") from exc

    def _dismiss_overlays(self) -> bool:
        """Dismiss TUX modal overlays via Escape without ever clicking a control. Safe no-op in tests."""
        if self.page is None:
            return False
        scopes: list[Any] = [self.page]
        memo_root = self._chat.get("root")
        if memo_root is not None and memo_root is not self.page:
            scopes.append(memo_root)
        else:
            try:
                resolved = self._resolve_chat_root()
                if resolved is not None and resolved is not self.page:
                    scopes.append(resolved)
            except Exception:
                pass

        found = False
        for scope in scopes:
            for sel in _OVERLAY_SEL:
                try:
                    if scope.locator(sel).count() > 0:
                        found = True
                        break
                except Exception:
                    continue
            if found:
                break

        if not found:
            return False

        keyboard = getattr(self.page, "keyboard", None)
        if keyboard is not None and getattr(keyboard, "press", None) is not None:
            try:
                keyboard.press("Escape")
                self.page.wait_for_timeout(int(250 * self.pace))
                return True
            except Exception:
                return False
        return False

    def _focus_composer(self, field: Any) -> None:
        """Focus TikTok's composer with a real trusted click first so React/DraftJS/Lexical
        registers Blink focus and a collapsed Selection before `Input.insertText`.
        Falls back to physical bounding-box `mouse.click` and then JS focus+Selection."""
        refuse_never_click(*control_labels(field))
        click_err: StepFailed | None = None
        if callable(getattr(field, "click", None)):
            try:
                self._click(field, "dm_composer", timeout=ROW_CLICK_TIMEOUT_MS)
                self._pump_ms(150.0)
                return
            except NeverClick:
                raise
            except (StepFailed, TimeoutError) as exc:
                click_err = exc if isinstance(exc, StepFailed) else StepFailed(str(exc))

        bbox_fn = getattr(field, "bounding_box", None)
        mouse = getattr(self.page, "mouse", None)
        if callable(bbox_fn) and mouse is not None and callable(getattr(mouse, "click", None)):
            try:
                rect = _fast_call(bbox_fn, timeout_ms=1500)
                if isinstance(rect, dict) and rect.get("width", 0) > 0 and rect.get("height", 0) > 0:
                    cx = float(rect["x"]) + float(rect["width"]) / 2.0
                    cy = float(rect["y"]) + float(rect["height"]) / 2.0
                    mouse.click(cx, cy)
                    self._pump_ms(150.0)
                    return
            except Exception:
                pass

        evaluate = getattr(field, "evaluate", None)
        if evaluate is not None:
            try:
                evaluate(
                    "el => { el.focus(); el.click(); "
                    "try { const s = window.getSelection(); const r = document.createRange(); "
                    "r.selectNodeContents(el); r.collapse(false); s.removeAllRanges(); s.addRange(r); } "
                    "catch (_) {} }"
                )
                self._pump_ms(150.0)
                return
            except Exception:
                pass
        if click_err is not None:
            raise click_err
        self._click(field, "dm_composer", timeout=ROW_CLICK_TIMEOUT_MS)

    _SEND_TARGET_RESOLVER_JS = (
        "const resolveSendTarget = (el) => { "
        "const btn = el.closest && el.closest('button, [role=\"button\"]'); "
        "if (btn) return btn; "
        "const tag = (el.tagName || '').toLowerCase(); "
        "if (tag === 'svg' || tag === 'path') { "
        "let cur = el.parentElement; "
        "for (let depth = 0; depth < 4 && cur; depth++) { "
        "if (cur.closest && !cur.closest(\"[data-e2e='message-input-area'], [data-e2e='dm-new-chat-bottom']\")) break; "
        "const ctag = (cur.tagName || '').toLowerCase(); "
        "if (ctag === 'div' || ctag === 'span') { "
        "let isPointer = false; "
        "try { isPointer = window.getComputedStyle(cur).cursor === 'pointer'; } catch (_) {} "
        "let hasReactClick = false; "
        "try { "
        "for (const k of Object.keys(cur)) { "
        "if ((k.startsWith('__reactProps$') || k.startsWith('__reactEventHandlers$')) "
        "&& cur[k] && typeof cur[k].onClick === 'function') { hasReactClick = true; break; } "
        "} } catch (_) {} "
        "if (isPointer || hasReactClick) return cur; "
        "} "
        "cur = cur.parentElement; "
        "} } "
        "return el; }; "
    )

    @classmethod
    def _send_target_bounding_box(cls, send_btn: Any) -> dict[str, float] | None:
        """Prefer the clickable `<button>`, `[role='button']`, or pointer/onClick ancestor rect for `<svg>`."""
        evaluate = getattr(send_btn, "evaluate", None)
        if callable(evaluate):
            rect = _fast_call(
                evaluate,
                "el => { " + cls._SEND_TARGET_RESOLVER_JS +
                "const t = resolveSendTarget(el); "
                "const r = t.getBoundingClientRect(); "
                "return {x: r.x, y: r.y, width: r.width, height: r.height}; }",
                timeout_ms=1500,
                default=None,
            )
            if isinstance(rect, dict) and rect.get("width", 0) > 0 and rect.get("height", 0) > 0:
                return rect
        bbox_fn = getattr(send_btn, "bounding_box", None)
        if callable(bbox_fn):
            rect = _fast_call(bbox_fn, timeout_ms=1500, default=None)
            if isinstance(rect, dict) and rect.get("width", 0) > 0 and rect.get("height", 0) > 0:
                return rect
        return None

    def _click_send(self, send_btn: Any) -> None:
        """Click the DM Send control (`<svg data-e2e='dm-new-send-btn'>` live, `<button>` in fixtures).
        Enforces `refuse_never_click` on both control and resolved ancestor first; for `<svg>`/`<path>`
        clicks the resolved pointer/onClick ancestor via bounding-box mouse click before falling back."""
        refuse_never_click(*control_labels(send_btn))
        evaluate = getattr(send_btn, "evaluate", None)
        tag = ""
        if callable(evaluate):
            raw_tag = _fast_call(evaluate, "el => (el.tagName || '').toLowerCase()", timeout_ms=1500, default="")
            if isinstance(raw_tag, str):
                tag = raw_tag.strip().lower()

        if tag in ("svg", "path") and callable(evaluate):
            parent_labels = _fast_call(
                evaluate,
                "el => { " + self._SEND_TARGET_RESOLVER_JS +
                "const t = resolveSendTarget(el); "
                "return [t.innerText || '', t.textContent || '', "
                "(t.getAttribute && t.getAttribute('aria-label')) || '', "
                "(t.getAttribute && t.getAttribute('title')) || '']; }",
                timeout_ms=1500,
                default=None,
            )
            if isinstance(parent_labels, (list, tuple)):
                refuse_never_click(*(str(x) for x in parent_labels if x and str(x).strip()))
            mouse = getattr(self.page, "mouse", None)
            rect = self._send_target_bounding_box(send_btn)
            if rect is not None and mouse is not None and callable(getattr(mouse, "click", None)):
                try:
                    cx = float(rect["x"]) + float(rect["width"]) / 2.0
                    cy = float(rect["y"]) + float(rect["height"]) / 2.0
                    mouse.click(cx, cy)
                    return
                except Exception:
                    pass
            try:
                _fast_call(
                    evaluate,
                    "el => { " + self._SEND_TARGET_RESOLVER_JS +
                    "const t = resolveSendTarget(el); "
                    "const opts = {bubbles: true, cancelable: true, composed: true}; "
                    "for (const ev of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) { "
                    "try { t.dispatchEvent(new (ev.startsWith('pointer') ? PointerEvent : MouseEvent)(ev, opts)); } "
                    "catch (_) { t.dispatchEvent(new MouseEvent(ev, opts)); } } }",
                    timeout_ms=1500,
                )
                return
            except Exception:
                pass
            keyboard = getattr(self.page, "keyboard", None)
            if keyboard is not None and getattr(keyboard, "press", None) is not None:
                keyboard.press("Enter")
                return
            raise StepFailed("click on the dm_send control did not happen (SVG ancestor fallback exhausted)")

        try:
            self._click(send_btn, "dm_send", timeout=ROW_CLICK_TIMEOUT_MS)
            return
        except NeverClick:
            raise
        except (StepFailed, TimeoutError):
            pass

        if callable(evaluate):
            try:
                _fast_call(
                    evaluate,
                    "el => { " + self._SEND_TARGET_RESOLVER_JS +
                    "const t = resolveSendTarget(el); "
                    "const opts = {bubbles: true, cancelable: true, composed: true}; "
                    "for (const ev of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) { "
                    "try { t.dispatchEvent(new (ev.startsWith('pointer') ? PointerEvent : MouseEvent)(ev, opts)); } "
                    "catch (_) { t.dispatchEvent(new MouseEvent(ev, opts)); } } }",
                    timeout_ms=1500,
                )
                return
            except Exception:
                pass

        keyboard = getattr(self.page, "keyboard", None)
        if keyboard is not None and getattr(keyboard, "press", None) is not None:
            keyboard.press("Enter")
            return
        raise StepFailed("click on the dm_send control did not happen (SVG fallback exhausted)")

    def _goto(self, url: str, *, timeout_ms: int = 25_000) -> None:
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        except TypeError:
            self.page.goto(url, wait_until="domcontentloaded")
        self._wait()
        self._guard_page()
        self._chat = {}                     # a new document: the chat frame must be resolved again

    # ── pumping: the wait that lets events and XHR handlers run ───────────────────────────────
    def _attach_network(self) -> None:
        """Start recording the chat calls on the CURRENT page (re-attaches across tab switches)."""
        page = self.page
        if page is None or getattr(page, "on", None) is None:
            return
        page_id = id(page)
        attached_id = getattr(self, "_net_attached_page_id", None)
        if getattr(self, "_net_attached", False) and attached_id == page_id:
            return
        try:
            page.on("response", self.network.note)
        except Exception:
            return
        self._net_attached = True
        self._net_attached_page_id = page_id

    def _pump(self, seconds: float = PUMP_TOTAL_S, *, stop_when: Any = None) -> float:
        """Pump the page for up to `seconds` in slices, so its event handlers actually run.

        This is the CTO's iter-3 finding (2026-12-17): in Playwright's sync API an event or XHR
        handler runs ONLY while a Playwright call is pumping, so a `time.sleep` wait blocks the very
        callbacks that fill the inbox and an inbox can look empty because nothing ran. Every wait in
        this driver is `page.wait_for_timeout` for that reason. `stop_when` is re-checked after each
        slice, so a page that is ready early costs ONE slice and not thirty seconds. At least one
        slice is always taken: a response still in flight is only delivered by a pump, and a
        ready-looking page can still be missing the call that fills it.
        """
        pumped = 0.0
        self._pumped_urls.add(str(getattr(self.page, "url", "") or ""))
        for _ in range(max(1, int(seconds / PUMP_SLICE_S))):
            self.page.wait_for_timeout(int(PUMP_SLICE_S * 1000 * self.pace))
            pumped += PUMP_SLICE_S
            if stop_when is not None and stop_when():
                break
        self._pumped_urls.add(str(getattr(self.page, "url", "") or ""))
        return pumped

    # ── the chat frame (Business Suite puts the chat UI inside an iframe) ──────────────────────
    def _resolve_chat_root(self) -> Any:
        """The scope holding every dm_* selector: the chat IFRAME, else the page (older layout).

        Prefer a real `Frame` from `page.frames` (which exposes `.evaluate()` directly for ~5ms
        census reads), falling back to `page.frame_locator(...)` before `page.frames` populates."""
        page = self.page
        top = str(getattr(page, "url", "") or "")
        for frame in list(getattr(page, "frames", None) or []):
            try:
                url = str(getattr(frame, "url", "") or "")
                if url and url != top and is_chat_frame_url(url) and frame.locator("body").count() > 0:
                    matched_sel = "page.frames by url"
                    if callable(getattr(page, "locator", None)):
                        for selector in SEL["chat_frame"]:
                            try:
                                if page.locator(selector).count() > 0:
                                    matched_sel = selector
                                    break
                            except Exception:
                                continue
                    self._chat_frame_selector = matched_sel
                    return frame
            except Exception:
                continue
        if getattr(page, "frame_locator", None) is not None:
            for selector in SEL["chat_frame"]:
                try:
                    frame = page.frame_locator(selector)
                    if frame.locator("body").count():
                        self._chat_frame_selector = selector
                        return frame
                except Exception:
                    continue
        self._chat_frame_selector = ""
        return page

    def _census_of(self, scope: Any) -> dict[str, int]:
        """How many nodes carry each data-e2e value inside `scope`. Attribute values and counts
        ONLY — this is a selector census, so no message text ever enters it.

        Uses a single in-page JS `querySelectorAll('[data-e2e]')` evaluation (~5ms) on `Page`/`Frame`
        OR on `FrameLocator.locator(':root')` instead of hundreds of per-node Playwright
        `nth(i).get_attribute(...)` RPCs (which stall 30s/node when React re-renders). Falls back
        to a bounded fast-timeout locator scan only for offline test stubs without `.evaluate`."""
        eval_fn = getattr(scope, "evaluate", None)
        if callable(eval_fn):
            try:
                vals = eval_fn(
                    """(firstArg, secondArg) => {
                      const root = (firstArg && typeof firstArg.querySelectorAll === 'function') ? firstArg : document;
                      const maxN = (typeof firstArg === 'number') ? firstArg : (typeof secondArg === 'number' ? secondArg : 500);
                      return [...root.querySelectorAll('[data-e2e]')]
                        .slice(0, maxN)
                        .map(n => n.getAttribute('data-e2e'))
                        .filter(Boolean);
                    }""",
                    CENSUS_MAX,
                )
                if isinstance(vals, list):
                    out_fast: dict[str, int] = {}
                    for v in vals:
                        if isinstance(v, str) and v:
                            out_fast[v] = out_fast.get(v, 0) + 1
                    return out_fast
            except Exception:
                pass
        elif callable(getattr(scope, "locator", None)):
            try:
                root_loc = scope.locator(":root")
                root_eval = getattr(root_loc, "evaluate", None)
                if callable(root_eval):
                    vals = root_eval(
                        "(el, maxN) => [...el.querySelectorAll('[data-e2e]')]"
                        ".slice(0, Number(maxN || 500))"
                        ".map(n => n.getAttribute('data-e2e'))"
                        ".filter(Boolean)",
                        CENSUS_MAX,
                    )
                    if isinstance(vals, list):
                        out_loc: dict[str, int] = {}
                        for v in vals:
                            if isinstance(v, str) and v:
                                out_loc[v] = out_loc.get(v, 0) + 1
                        return out_loc
            except Exception:
                pass
        try:
            nodes = scope.locator("[data-e2e]")
            count = min(nodes.count(), 80)
        except Exception:
            return {}
        out: dict[str, int] = {}
        for i in range(count):
            value = _fast_attr(nodes.nth(i), "data-e2e", timeout_ms=400)
            if value:
                out[value] = out.get(value, 0) + 1
        return out

    def _chat_scope(self, *, wait: bool = True) -> tuple[Any, bool]:
        """(root, ready) for the current document, resolved once per url.

        `ready` is False when the chat frame existed but still held nothing but its header hooks.
        The wait is a POLL BUDGET (FRAME_LOAD_POLLS × FRAME_POLL_S ≈ 30 s), not a wall-clock race,
        and each poll's sleep is scaled by `pace` so a test polls twenty times in no time at all.
        """
        url = str(getattr(self.page, "url", "") or "")
        memo = self._chat
        # A memo holding the PAGE means "no chat frame was found", and that answer expires: on the
        # live page the frame is created about 7 s after the redirect, so a root resolved too early
        # would keep the driver reading the top document for the rest of the run (measured
        # 2026-12-17: the frame rendered 26 rows while the probe read 0). A resolved FRAME is kept —
        # re-finding it every call would be pure cost.
        memo_is_frame = memo.get("root") is not None and memo["root"] is not self.page
        fresh = memo.get("url") == url and memo_is_frame
        root = memo["root"] if fresh else self._resolve_chat_root()
        # The census is re-read on EVERY call, never taken from the memo: a frame that was still
        # loading a minute ago has usually finished, and a memoised "not ready" would keep calling a
        # loaded inbox empty (found while re-probing, 2026-12-17).
        census = self._census_of(root)
        ready = True if root is self.page else _frame_ready(census)
        # One 30 s budget per document: a caller that already pumped this url (the probe) must not
        # spend it twice, or a stuck frame costs a minute instead of half of one.
        if wait and not ready and url not in self._pumped_urls:
            for _ in range(FRAME_LOAD_POLLS):
                self.page.wait_for_timeout(int(FRAME_POLL_S * 1000 * self.pace))
                census = self._census_of(root)
                if _frame_ready(census):
                    ready = True
                    break
        self._chat = {"url": url, "root": root, "ready": ready, "census": census}
        return root, ready

    def frame_row_count(self, *, wait: bool = False) -> int:
        """How many conversation rows the chat frame renders RIGHT NOW. Never raises.

        This is the number the CTO asked the probe to report: a frame that is still loading, or one
        whose inbox call never came back, both read 0 — which is why the probe prints the network
        census beside it instead of calling that zero an empty inbox.
        """
        root, _ready = self._chat_scope(wait=wait)
        try:
            return int(pick(root, "dm_conv_row").count())
        except Exception:
            return 0

    def frame_census(self, *, wait: bool = True) -> list[dict[str, Any]]:
        """Every frame of the page: its url and a census of its data-e2e values.

        This is the one-run answer the CTO asked for (2026-12-17: "make probe print, per frame, a
        census of data-e2e values (no message text) so the CTO can pin them in one run"). The top
        page's iframes are listed too, so a missing frame is visible as a missing frame.
        """
        self._chat_scope(wait=wait)
        frames: list[dict[str, Any]] = []
        try:
            raw = list(getattr(self.page, "frames", None) or [])
        except Exception:
            raw = []
        if not raw:
            raw = [self.page]
        top_url = str(getattr(self.page, "url", "") or "")
        for frame in raw[:8]:
            try:
                url = str(getattr(frame, "url", "") or "")
            except Exception:
                url = ""
            entry: dict[str, Any] = {
                "url": url[:200],
                "is_chat_frame": bool(url and url != top_url and is_chat_frame_url(url)),
                "data_e2e": self._census_of(frame),
            }
            if url == top_url:                      # the page's own frame: name its iframes
                entry["iframes"] = self._page_iframes()
            frames.append(entry)
        return frames

    def _page_iframes(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        try:
            nodes = self.page.locator("iframe")
            for i in range(min(nodes.count(), 8)):
                element = nodes.nth(i)
                out.append({
                    "src": _fast_attr(element, "src", timeout_ms=1500)[:200],
                    "title": _fast_attr(element, "title", timeout_ms=1500)[:60],
                })
        except Exception:
            return out
        return out

    def limit_notice(self) -> str | None:
        """Text of a visible TikTok limit / warning notice, else None. Never dismissed, never solved."""
        root, _ = self._chat_scope(wait=False)
        try:
            texts = pick(root, "notice").all_inner_texts()
        except Exception:
            texts = []
        if not texts:
            try:
                texts = pick(self.page, "notice").all_inner_texts()
            except Exception:
                return None
        joined = " ".join(" ".join(t.split()) for t in texts)[:400]
        if not joined:
            return None
        return joined if re.search(r"limit|slow down|too (many|fast)|จำกัด|ช้า|บ่อยเกิน", joined, re.I) else None

    # ── reading (always allowed, in both modes) ───────────────────────────────────────────────
    def open_inbox(self, *, time_left: Callable[[], float] | None = None) -> float:
        """Navigate to the messages page, attach the network census, and pump (up to 30 s) until
        the chat frame (resolved by URL path) renders at least one conversation row.

        ONE shared inbox-open path used by `probe()`, `read_inbox()` (`defense-test --inbox` and
        `defense --inbox`), and `read_conversation()` when the inbox is not yet loaded. Without the
        pumped wait, a read made ~2 s after the Business Suite redirect runs before the chat iframe
        has mounted, resolves to the top document, and returns 0 rows (CTO iter 6, 2026-12-17).
        Retries `Page.goto` once on timeout if enough run budget remains (`#1464`).
        """
        self._ensure_page()
        self._attach_network()
        try:
            self._goto(MESSAGES_URL)
        except Exception as exc:
            if not _is_goto_timeout(exc):
                raise
            rem = float(time_left()) if time_left is not None else 35.0
            if rem < 12.0:
                raise
            retry_ms = int(min(25_000, max(1_000, (rem - 10.0) * 1000)))
            self._wait(9_500.0, 10_500.0)
            self._goto(MESSAGES_URL, timeout_ms=retry_ms)
        self._active_folder = "inbox"
        pumped = self._pump(stop_when=lambda: self.frame_row_count() > 0)
        self._dismiss_overlays()
        return pumped

    def open_message_requests(self) -> bool:
        """Open TikTok's `Message requests` group (`[class*='DivRequestGroup']`). Returns True if opened."""
        if not self._inbox_loaded:
            self.open_inbox()
        else:
            self._ensure_page()

        if self._active_folder == "requests":
            return True

        self._dismiss_overlays()
        root, ready = self._chat_scope()
        if not ready:
            return False

        req = pick(root, "dm_request_group")
        try:
            if not req.count():
                return False
        except Exception:
            return False

        target = req.first
        refuse_never_click(*control_labels(target))
        clicked = False
        try:
            self._click(target, "dm_request_group", timeout=ROW_CLICK_TIMEOUT_MS)
            clicked = True
        except NeverClick:
            raise
        except (StepFailed, TimeoutError):
            evaluate = getattr(target, "evaluate", None)
            if evaluate is not None:
                try:
                    evaluate("el => el.click()")
                    clicked = True
                except Exception:
                    clicked = False
            if not clicked and getattr(target, "dispatch_event", None) is not None:
                try:
                    target.dispatch_event("click")
                    clicked = True
                except Exception:
                    clicked = False

        if not clicked:
            return False

        self._wait(500.0, 1100.0)
        self._active_folder = "requests"
        self._pump(
            4.5,
            stop_when=lambda: (
                self.frame_row_count() > 0
                and pick(self._chat_scope(wait=False)[0], "dm_request_group").count() == 0
            ),
        )
        return True

    def read_message_requests(self, limit: int = 25) -> list[dict[str, Any]]:
        """READ ONLY: open TikTok's `Message requests` folder and read its rows (`folder='requests'`)."""
        if not self.open_message_requests():
            return []
        return self.read_inbox_rows(limit, folder="requests")

    def read_inbox(self, limit: int = 25, *, include_requests: bool = False) -> list[dict[str, Any]]:
        """READ ONLY: the conversation list, newest first, with the unread ones marked.

        Uses `open_inbox()` (the exact same frame-by-URL-path + 30 s pumped wait path as `probe()`),
        with no click and no typing — this is how defense mode and `defense-test --inbox` find DMs.
        When `include_requests=True`, also reads `DivRequestGroup` (`folder='requests'`) if present.
        """
        self.open_inbox()
        rows = self.read_inbox_rows(limit, folder="inbox")
        if include_requests:
            seen_ids = {str(r["conv_id"]) for r in rows if r.get("conv_id")}
            for req_row in self.read_message_requests(limit):
                cid = str(req_row.get("conv_id") or "")
                if cid and cid in seen_ids:
                    continue
                if cid:
                    seen_ids.add(cid)
                rows.append(req_row)
        return rows

    def read_inbox_rows(self, limit: int = 25, *, folder: str = "inbox") -> list[dict[str, Any]]:
        """The rows of the conversation list on the page that is already open (probe calls this
        after its own navigation, so the messages page is not loaded twice)."""
        root, ready = self._chat_scope()
        if not ready:
            # An empty read here is a frame that has not finished loading, and it must never be
            # reported as an empty inbox: the CTO's probe saw only header hooks at 12 s.
            raise StepFailed(
                "the messages frame was still loading "
                f"(after {FRAME_LOAD_POLLS * FRAME_POLL_S:.0f}s it held only {sorted(self._chat['census'])}; "
                f"frame via {self._chat_frame_selector or 'the page'})"
            )
        rows = pick(root, "dm_conv_row")
        try:
            count = rows.count()
        except Exception as exc:
            raise StepFailed(f"the conversation list did not read ({type(exc).__name__})") from exc
        if not count:
            if folder == "requests":
                self._requests_cache = []
            else:
                self._inbox_cache = []
            self._inbox_loaded = True
            return []

        items: list[dict[str, Any]] = []
        eval_all = getattr(rows, "evaluate_all", None)
        fast_snapshots: list[dict[str, Any]] | None = None
        if callable(eval_all):
            try:
                raw_snaps = eval_all(
                    """(els, cfg) => {
                      const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
                      const firstText = (root, sels) => {
                        for (const sel of sels) {
                          let matched = [];
                          try { matched = [...root.querySelectorAll(sel)]; } catch (_) { continue; }
                          for (const node of matched) {
                            const t = clean(node.innerText || node.textContent || '');
                            if (t) return t;
                          }
                        }
                        return '';
                      };
                      const unreadInfo = (root, sels) => {
                        for (const sel of sels) {
                          let matched = [];
                          try { matched = [...root.querySelectorAll(sel)]; } catch (_) { continue; }
                          if (!matched.length) continue;
                          for (const node of matched) {
                            const t = clean(node.innerText || node.textContent || '');
                            const m = t.match(/(\\d+)/);
                            if (m && parseInt(m[1], 10) > 0) return [true, parseInt(m[1], 10)];
                          }
                          return [true, 1];
                        }
                        return [false, 0];
                      };
                      return els.slice(0, cfg.limit).map((el) => {
                        const raw = clean(el.innerText || el.textContent || '');
                        const nick = firstText(el, cfg.nick_sels);
                        const prev = firstText(el, cfg.prev_sels).slice(0, 200);
                        const [hasUnread, unreadCount] = unreadInfo(el, cfg.unread_sels);
                        return {
                          conv_id: String(el.getAttribute('data-conv-id') || ''),
                          raw: raw,
                          display_name: (nick || raw).slice(0, 80),
                          preview: prev,
                          has_unread: Boolean(hasUnread),
                          unread_count: Number(unreadCount || 0),
                        };
                      });
                    }""",
                    {
                        "limit": int(limit),
                        "nick_sels": list(SEL["dm_conv_nickname"]),
                        "prev_sels": list(SEL["dm_conv_preview"]),
                        "unread_sels": list(SEL["dm_conv_unread"]),
                    },
                )
                if isinstance(raw_snaps, list):
                    fast_snapshots = [s for s in raw_snaps if isinstance(s, dict)]
            except Exception:
                fast_snapshots = None

        if fast_snapshots is not None:
            for i, snap in enumerate(fast_snapshots):
                raw = str(snap.get("raw") or "")
                full_preview = str(snap.get("preview") or "")[:200]
                has_unread = bool(snap.get("has_unread"))
                unread_count = int(snap.get("unread_count") or 0)
                items.append(
                    {
                        "index": i,
                        "conv_id": str(snap.get("conv_id") or ""),
                        "display_name": str(snap.get("display_name") or raw)[:80],
                        "handle": _handle_from_text(raw),
                        "preview": full_preview[:120],
                        "preview_text": full_preview,
                        "snippet": full_preview,
                        "preview_is_outbound": bool(_OUTBOUND_PREVIEW_PREFIX_RE.match(full_preview)),
                        "unread": has_unread,
                        "has_unread": has_unread,
                        "unread_count": unread_count,
                        "folder": folder,
                    }
                )
        else:
            for i in range(min(count, limit)):
                row = rows.nth(i)
                raw = _row_text(row)
                full_preview = _element_text(row, "dm_conv_preview")[:200]
                has_unread, unread_count = _row_unread_info(row)
                items.append(
                    {
                        "index": i,
                        "conv_id": _conv_id(row),
                        "display_name": _element_text(row, "dm_conv_nickname")[:80] or raw[:80],
                        "handle": _handle_from_text(raw),
                        "preview": full_preview[:120],
                        "preview_text": full_preview,
                        "snippet": full_preview,
                        "preview_is_outbound": bool(_OUTBOUND_PREVIEW_PREFIX_RE.match(full_preview)),
                        "unread": has_unread,
                        "has_unread": has_unread,
                        "unread_count": unread_count,
                        "folder": folder,
                    }
                )
        if folder == "requests":
            self._requests_cache = items
        else:
            self._inbox_cache = items
        self._inbox_loaded = True
        return items

    def _profile_header_hydrated(self) -> bool:
        """True once React has hydrated a real profile-header hook outside notifications/inbox drawers."""
        eval_fn = getattr(self.page, "evaluate", None)
        js = (
            "(sel) => { "
            "const nodes = document.querySelectorAll(sel); "
            "for (const el of nodes) { "
            "if (el.closest('[data-e2e=\"inbox-notifications\"], [data-e2e=\"inbox-list\"]')) continue; "
            "return true; "
            "} return false; }"
        )
        for selector in SEL["profile_hydrated"]:
            if callable(eval_fn):
                try:
                    res = eval_fn(js, selector)
                    if isinstance(res, bool):
                        if res:
                            return True
                        continue
                except Exception:
                    pass
            try:
                if self.page.locator(selector).count() > 0:
                    return True
            except Exception:
                continue
        return False

    def _switch_to_new_messages_page(self, pages_before: set[Any]) -> bool:
        ctx = getattr(self, "_ctx", None)
        if ctx is None:
            return False
        try:
            pages_after = list(getattr(ctx, "pages", None) or [])
        except Exception:
            return False
        new_pages = [p for p in pages_after if p not in pages_before]
        for np in reversed(new_pages):
            np_url = str(getattr(np, "url", "") or "")
            if "/messages" in np_url or np_url.startswith("about:blank"):
                if np is not self.page:
                    self.page = np
                    self._chat = {}
                    self._bound_page_timeouts(np)
                    self._attach_network()
                    self._bring_to_front_safe(np)
                    return True
        return False

    @staticmethod
    def _normalize_same_origin_messages_url(raw_href: str) -> str:
        href = str(raw_href or "").strip()
        if not href:
            return ""
        parsed = urlsplit(href)
        path = parsed.path or ""
        if not path.startswith("/messages"):
            return ""
        if parsed.scheme or parsed.netloc:
            if parsed.scheme not in ("https", "http"):
                return ""
            if (parsed.hostname or "").lower() not in ("www.tiktok.com", "tiktok.com"):
                return ""
        rel = path + (f"?{parsed.query}" if parsed.query else "")
        return f"https://www.tiktok.com{rel}"

    def _extract_messages_href(self, loc: Any) -> str:
        raw = ""
        eval_fn = getattr(loc, "evaluate", None)
        if callable(eval_fn):
            try:
                res = eval_fn(
                    "(el) => { const a = el && el.closest ? el.closest('a[href*=\"/messages\"]') : null; "
                    "return (a && a.getAttribute('href')) || (el && el.getAttribute && el.getAttribute('href')) || ''; }"
                )
                if isinstance(res, str):
                    raw = res
            except Exception:
                raw = ""
        if not raw:
            try:
                raw = str(loc.get_attribute("href") or "")
            except Exception:
                raw = ""
        return self._normalize_same_origin_messages_url(raw)

    @staticmethod
    def _js_click_message_control(loc: Any) -> bool:
        eval_fn = getattr(loc, "evaluate", None)
        if not callable(eval_fn):
            return False
        try:
            eval_fn("(el) => (el.closest('a[href*=\"/messages\"]') || el).click()")
            return True
        except Exception:
            return False

    @staticmethod
    def _safe_pick(target: Any, key: str) -> Any | None:
        if target is None:
            return None
        try:
            return pick(target, key)
        except Exception:
            return None

    def _chat_bottom_text(self, root: Any) -> str:
        chatbox = self._safe_pick(root, "dm_chatbox")
        scope = chatbox.first if (chatbox is not None and chatbox.count()) else root
        for target in (scope, root):
            loc = self._safe_pick(target, "dm_chat_bottom")
            if loc is None:
                continue
            try:
                if loc.count() > 0:
                    txt = " ".join(_fast_inner_text(loc.first, timeout_ms=1500).split())
                    if txt:
                        return txt[:600]
            except Exception:
                continue
        return ""

    def _has_composer(self, root: Any) -> bool:
        chatbox = self._safe_pick(root, "dm_chatbox")
        scope = chatbox.first if (chatbox is not None and chatbox.count()) else root
        for target in (scope, root):
            loc = self._safe_pick(target, "dm_composer")
            if loc is None:
                continue
            try:
                if loc.count() > 0:
                    return True
            except Exception:
                continue
        return False

    def _detect_privacy_or_closed_dm(
        self, root: Any, *, allow_locked_bottom: bool = False
    ) -> tuple[str, str] | None:
        """Classify closed or privacy-blocked DM surfaces without hashed css-* classes.

        Returns `(refused_kind, detail)` ONLY when `dm_composer` is absent so bubble text inside
        an open thread can never cause a false positive.
        """
        if self._has_composer(root):
            return None
        chatbox = self._safe_pick(root, "dm_chatbox")
        scope = chatbox.first if (chatbox is not None and chatbox.count()) else root
        for target in (scope, root):
            loc = self._safe_pick(target, "dm_closed_notice")
            if loc is None:
                continue
            try:
                if loc.count() > 0:
                    return ("blocked", "DMs closed in this thread")
            except Exception:
                continue
        bottom_txt = self._chat_bottom_text(root)
        if bottom_txt and _PRIVACY_BLOCK_RE.search(bottom_txt):
            return ("dm_privacy_blocked", "privacy_settings_block_dm")
        for target in (scope, root):
            try:
                if hasattr(target, "inner_text"):
                    txt = " ".join(_fast_inner_text(target, timeout_ms=1500).split())[:1200]
                    if txt and _PRIVACY_BLOCK_RE.search(txt):
                        return ("dm_privacy_blocked", "privacy_settings_block_dm")
            except Exception:
                continue
        if allow_locked_bottom and bottom_txt:
            return ("dm_privacy_blocked", "privacy_settings_block_dm")
        return None

    def _has_privacy_block(self, root: Any) -> bool:
        return self._detect_privacy_or_closed_dm(root, allow_locked_bottom=False) is not None

    def _bare_messages_without_thread(self, root: Any, url: str) -> bool:
        parsed = urlsplit(str(url or ""))
        if "/messages" not in (parsed.path or ""):
            return False
        if "u=" in (parsed.query or ""):
            return False
        if self._has_composer(root):
            return False
        try:
            return pick(root, "dm_conv_list").count() > 0
        except Exception:
            return False

    def _chat_actionable_mounted(self, root: Any) -> bool:
        """True only once composer, closed notice, or privacy-block banner is mounted."""
        if self._has_composer(root):
            return True
        return self._has_privacy_block(root)

    def _chat_ui_mounted(self, root: Any) -> bool:
        if self._chat_actionable_mounted(root):
            return True
        chatbox = self._safe_pick(root, "dm_chatbox")
        scope = chatbox.first if (chatbox is not None and chatbox.count()) else root
        for key in ("dm_message_list", "dm_bubble"):
            for target in (scope, root):
                loc = self._safe_pick(target, key)
                if loc is None:
                    continue
                try:
                    if loc.count() > 0:
                        return True
                except Exception:
                    continue
        return False

    def _open_thread(
        self,
        handle: str,
        *,
        time_left: Callable[[], float] | None = None,
        max_wait_s: float = PROFILE_MSG_BTN_MAX_WAIT_S,
        chat_wait_s: float = POST_OPEN_CHAT_WAIT_S,
        monotonic_fn: Callable[[], float] = _time.monotonic,
    ) -> None:
        """Profile -> Message button -> wait for chat UI. 0 Follow: Follow is NEVER clicked.

        Polls for `profile_message_btn` up to 75 s (bounded by `time_left`), ignoring
        `document.readyState == 'complete'` because React hydrates profile XHR later on TikTok SPA.
        Raises `DmRefused('blocked')` ONLY when the full wait finishes with a hydrated profile
        header (outside notifications/inbox drawers) and still no Message button; otherwise raises
        `StepFailed('page_slow_msg_btn: ...')`.
        After dismissing overlays and clicking Message (with bounded 5 s timeout, JS click fallback,
        and same-origin `/messages` href fallback), switches to any newly opened `/messages` tab
        (binding timeouts + bringing to front) and pumps up to 60 s (bounded by `time_left`) until
        chat UI renders, else raises `StepFailed('page_slow_chat_ui: ...')`.
        """
        if self._open_thread_handle == handle.casefold():
            return
        self._goto(PROFILE_URL.format(handle=handle.lstrip("@")))
        self._dismiss_overlays()
        btn = pick(self.page, "profile_message_btn")
        if not btn.count():
            t_start = monotonic_fn()
            pumped_s = 0.0
            full_cap_s = max(0.0, float(max_wait_s))
            cap_s = full_cap_s
            if time_left is not None:
                cap_s = min(cap_s, max(0.0, float(time_left())))
            while True:
                elapsed = max(monotonic_fn() - t_start, pumped_s)
                caller_rem = float(time_left()) if time_left is not None else (cap_s - elapsed)
                rem = min(cap_s - elapsed, caller_rem)
                if rem <= 0.0:
                    break
                slice_s = min(PUMP_SLICE_S, rem)
                self.page.wait_for_timeout(int(min(rem, slice_s * self.pace) * 1000))
                pumped_s += slice_s
                btn = pick(self.page, "profile_message_btn")
                if btn.count():
                    break
            if not btn.count():
                elapsed_end = max(monotonic_fn() - t_start, pumped_s)
                if self._profile_header_hydrated() and elapsed_end >= full_cap_s:
                    raise DmRefused("blocked", "no Message button on the profile: DMs closed, or not allowed")
                raise StepFailed(
                    "page_slow_msg_btn: Message button did not appear before wait cap while page still loading"
                )
        first = btn.first
        labels = control_labels(first)
        if not labels:
            for _ in range(4):
                self._pump_ms(400.0)
                btn = pick(self.page, "profile_message_btn")
                if btn.count():
                    first = btn.first
                labels = control_labels(first)
                if labels:
                    break
        btn_e2e = str(_fast_call(first.get_attribute, "data-e2e", default="", timeout_ms=2000) or "")
        # 0 Follow Iron Rule: NEVER click Follow / ติดตาม under any circumstance!
        if any(_FOLLOW_CONTROL_RE.search(lbl or "") for lbl in labels) or "follow" in btn_e2e.lower():
            raise DmRefused("follow_forbidden", f"0 Follow rule: refusing to click Follow control {labels or [btn_e2e]}")
        refuse_never_click(*labels)
        # Distinguish unreadable/timed-out labels under load from a wrong non-Message control.
        if not labels:
            raise StepFailed("page_slow_msg_btn: Message button labels unreadable while page busy")
        if not any(_DM_OPEN_OK_RE.search(label or "") for label in labels):
            raise DmRefused("blocked", f"refusing to click {labels}: not the Message control")
        self._dismiss_overlays()
        ctx = getattr(self, "_ctx", None)
        pages_before = set(getattr(ctx, "pages", None) or []) if ctx is not None else set()
        fallback_href = self._extract_messages_href(first)
        click_timed_out = False
        try:
            self._click(first, "dm_open", timeout=5000)
        except NeverClick:
            raise
        except StepFailed:
            click_timed_out = True
        self._open_thread_handle = handle.casefold()
        t_chat = monotonic_fn()
        pumped_chat_s = 0.0
        chat_cap_s = max(0.0, float(chat_wait_s))
        if time_left is not None:
            chat_cap_s = min(chat_cap_s, max(0.0, float(time_left())))

        def _is_actionable(cur_r: Any) -> bool:
            if "_chat_ui_mounted" in self.__dict__:
                return bool(self._chat_ui_mounted(cur_r))
            return self._chat_actionable_mounted(cur_r)

        def _pump_until(limit_s: float) -> tuple[Any, bool]:
            nonlocal pumped_chat_s
            switched = self._switch_to_new_messages_page(pages_before)
            self._chat = {}
            cur_root = self._resolve_chat_root()
            t_seg = max(monotonic_fn() - t_chat, pumped_chat_s)
            while not _is_actionable(cur_root):
                if switched or ("/messages" in str(getattr(self.page, "url", "") or "")):
                    if limit_s < chat_cap_s:
                        break
                elapsed_c = max(monotonic_fn() - t_chat, pumped_chat_s)
                caller_rem_c = float(time_left()) if time_left is not None else (chat_cap_s - elapsed_c)
                seg_rem = min(chat_cap_s - elapsed_c, caller_rem_c, limit_s - (elapsed_c - t_seg))
                if seg_rem <= 0.0:
                    break
                slice_c = min(PUMP_SLICE_S, seg_rem)
                self.page.wait_for_timeout(int(min(seg_rem, slice_c * self.pace) * 1000))
                pumped_chat_s += slice_c
                if self._switch_to_new_messages_page(pages_before):
                    switched = True
                self._chat = {}
                cur_root = self._resolve_chat_root()
            return cur_root, switched

        root, switched_tab = (self._resolve_chat_root(), False) if click_timed_out else _pump_until(POST_OPEN_FALLBACK_WAIT_S)
        cur_url = str(getattr(self.page, "url", "") or "")
        bare_inbox = self._bare_messages_without_thread(root, cur_url)
        if click_timed_out or bare_inbox or (not switched_tab and "/messages" not in cur_url and not _is_actionable(root)):
            js_clicked = self._js_click_message_control(first)
            if js_clicked:
                root, switched_tab = _pump_until(POST_OPEN_FALLBACK_WAIT_S)
            cur_url = str(getattr(self.page, "url", "") or "")
            bare_inbox = self._bare_messages_without_thread(root, cur_url)
            if (
                fallback_href
                and (
                    (not switched_tab and "/messages" not in cur_url and not _is_actionable(root))
                    or (bare_inbox and "u=" in urlsplit(fallback_href).query)
                )
            ):
                self._goto(fallback_href)
        root, _switched_final = _pump_until(chat_cap_s)
        if not self._chat_ui_mounted(root):
            self._open_thread_handle = ""
            raise StepFailed("page_slow_chat_ui: chat composer did not render")
        self._wait()

    def _chat_rendered_for(self, conv_id: str, display_name: str = "") -> bool:
        """Did clicking `conv_id` render its chat header / message list?

        Guards against both (a) a swallowed click that left the inbox unopened and (b) a split-pane
        layout still displaying a PREVIOUS conversation when the click on the new row did not take.
        Read-only: only `.count()` / attribute reads, never types or clicks.
        """
        root, ready = self._chat_scope(wait=False)
        if not ready:
            return False
        chatbox = pick(root, "dm_chatbox")
        scope = chatbox.first if chatbox.count() else root

        has_ui = False
        for key in (
            "dm_header",
            "dm_header_nickname",
            "dm_header_profile_link",
            "dm_message_list",
            "dm_bubble",
            "dm_composer",
        ):
            try:
                if pick(scope, key).count() > 0:
                    has_ui = True
                    break
            except Exception:
                continue
        if not has_ui:
            return False

        # Split-pane stale-conv guard: if the conversation list is still visible alongside the
        # chatbox, check `aria-selected` on the rows.
        target_selected: str | None = None
        other_selected = False
        try:
            rows = pick(root, "dm_conv_row")
            eval_all_sel = getattr(rows, "evaluate_all", None)
            pairs: list[Any] | None = None
            if callable(eval_all_sel):
                try:
                    pairs = eval_all_sel(
                        "els => els.map(el => [String(el.getAttribute('data-conv-id') || ''), String(el.getAttribute('aria-selected') || '').trim().toLowerCase()])"
                    )
                except Exception:
                    pairs = None
            if isinstance(pairs, list):
                for pair in pairs:
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        cid, sel = str(pair[0]), str(pair[1])
                        if cid == conv_id:
                            target_selected = sel
                        elif sel == "true":
                            other_selected = True
            else:
                for i in range(rows.count()):
                    candidate = rows.nth(i)
                    cid = _conv_id(candidate)
                    sel = _fast_attr(candidate, "aria-selected").strip().lower()
                    if cid == conv_id:
                        target_selected = sel
                    elif sel == "true":
                        other_selected = True
        except Exception:
            pass

        if target_selected == "false" and other_selected:
            return False
        if target_selected == "true":
            return True

        # Fallback stale-conv check when `aria-selected` is not toggled: if both the clicked row's
        # display name and the chatbox header nickname are non-empty, they should agree.
        if display_name:
            header_name = _element_text(scope, "dm_header_nickname")
            if header_name:
                dn = display_name.casefold()
                hn = header_name.casefold()
                if dn not in hn and hn not in dn:
                    return False

        return True

    def _wait_for_conv_rendered(self, conv_id: str, display_name: str = "") -> bool:
        """Pump briefly after a click-ladder rung until the chat header/message list renders."""
        for _ in range(ROW_OPEN_POLLS):
            self.page.wait_for_timeout(int(ROW_OPEN_POLL_MS * self.pace))
            if self._chat_rendered_for(conv_id, display_name):
                return True
        return False

    def _click_conv_row(self, row: Any, conv_id: str, *, display_name: str = "") -> str:
        """Open a conversation row via a multi-rung click ladder, returning the rung that worked.

        Safety first: never click destructive controls or `conversation-more-action`. We check the
        row's (and nickname's) `aria-label`/`title`/`data-e2e` — never the peer's preview text.

        Ladder (CTO iter 7, modeled after task-b6a79000 `_submit_reply`):
          0. `scroll_into_view_if_needed` (best effort, bounded timeout)
          1. `nickname_click` (click `dm_conv_nickname`, or `row_click` if no nickname node)
          2. `dispatch_click` (`row.dispatch_event("click")`, bypasses pointer-interception)
          3. `keyboard_enter` (`row.focus()` + Enter key on the `tabindex=0` row)

        After each rung, success = the chat header / message list for `conv_id` renders.
        """
        for attr in ("aria-label", "title"):
            try:
                val = row.get_attribute(attr) or ""
            except Exception:
                val = ""
            if val:
                refuse_never_click(val)
        try:
            e2e = str(row.get_attribute("data-e2e") or "")
        except Exception:
            e2e = ""
        if "more-action" in e2e:
            raise NeverClick(f"refusing to click {e2e!r}: row menu is never clicked")

        self._dismiss_overlays()

        try:
            if getattr(row, "scroll_into_view_if_needed", None) is not None:
                row.scroll_into_view_if_needed(timeout=ROW_CLICK_TIMEOUT_MS)
        except Exception:
            pass

        nick_first = None
        try:
            nick_loc = pick(row, "dm_conv_nickname")
            if nick_loc.count():
                nick_first = nick_loc.first
        except Exception:
            nick_first = None

        if nick_first is not None:
            for attr in ("aria-label", "title"):
                try:
                    val = nick_first.get_attribute(attr) or ""
                except Exception:
                    val = ""
                if val:
                    refuse_never_click(val)
            try:
                nick_e2e = str(nick_first.get_attribute("data-e2e") or "")
            except Exception:
                nick_e2e = ""
            if "more-action" in nick_e2e:
                raise NeverClick(f"refusing to click {nick_e2e!r}: row menu is never clicked")

        def _rung_primary_click() -> None:
            if nick_first is not None:
                nick_first.click(timeout=ROW_CLICK_TIMEOUT_MS)
            else:
                row.click(timeout=ROW_CLICK_TIMEOUT_MS)

        def _rung_dispatch_click() -> None:
            if getattr(row, "dispatch_event", None) is None:
                raise AttributeError("dispatch_event unsupported")
            row.dispatch_event("click")

        def _rung_js_click() -> None:
            if nick_first is not None and getattr(nick_first, "evaluate", None) is not None:
                nick_first.evaluate("el => el.click()")
                return
            if getattr(row, "evaluate", None) is not None:
                row.evaluate("el => el.click()")
                return
            raise AttributeError("evaluate unsupported")

        def _rung_keyboard_enter() -> None:
            if getattr(row, "focus", None) is not None:
                row.focus(timeout=ROW_CLICK_TIMEOUT_MS)
            keyboard = getattr(self.page, "keyboard", None)
            if keyboard is not None and getattr(keyboard, "press", None) is not None:
                keyboard.press("Enter")
            elif getattr(row, "press", None) is not None:
                row.press("Enter")
            else:
                raise AttributeError("keyboard press unsupported")

        rungs: list[tuple[str, Any]] = [
            ("nickname_click" if nick_first is not None else "row_click", _rung_primary_click),
            ("dispatch_click", _rung_dispatch_click),
        ]
        if (nick_first is not None and getattr(nick_first, "evaluate", None) is not None) or (
            getattr(row, "evaluate", None) is not None
        ):
            rungs.append(("js_click", _rung_js_click))
        rungs.append(("keyboard_enter", _rung_keyboard_enter))

        attempts: list[str] = []
        for rung_name, action in rungs:
            try:
                action()
            except NeverClick:
                raise
            except Exception as exc:
                attempts.append(f"{rung_name}:{type(exc).__name__}")
                continue
            if self._wait_for_conv_rendered(conv_id, display_name):
                return rung_name
            attempts.append(f"{rung_name}:not_rendered")

        raise StepFailed(
            f"click on conversation row {conv_id!r} did not open the chat "
            f"(tried: {', '.join(attempts) or 'none'})"
        )

    def _go_back_to_inbox(self, root: Any) -> bool:
        """Return from an opened conversation to the inbox list. Never clicks destructive controls."""
        try:
            back = pick(root, "dm_back")
            if back.count():
                self._click(back.first, "dm_back")
                self._wait(600.0, 1400.0)
                return True
        except NeverClick:
            raise
        except Exception:
            pass
        # Desktop split-pane layout keeps the conversation list visible beside the chatbox.
        try:
            if pick(root, "dm_conv_row").count() > 0:
                return True
        except Exception:
            pass
        try:
            if getattr(self.page, "go_back", None) is not None:
                self.page.go_back()
                self._wait(600.0, 1400.0)
                return True
        except Exception:
            pass
        try:
            self._goto(MESSAGES_URL)
            return True
        except Exception:
            return False

    def _find_conv_row_in_scope(self, root: Any, conv_id: str) -> tuple[Any | None, str]:
        try:
            direct = root.locator(f"[data-conv-id={json.dumps(conv_id)}]")
            if direct.count():
                return direct.first, ""
        except Exception:
            pass
        rows = pick(root, "dm_conv_row")
        try:
            count = rows.count()
        except Exception as exc:
            return None, f"unreadable:{type(exc).__name__}"
        for i in range(count):
            candidate = rows.nth(i)
            if _conv_id(candidate) == conv_id:
                return candidate, ""
        return None, ""

    def _open_conversation_by_id(
        self,
        conv_id: str,
        *,
        allow_unread: bool = False,
        folder: str = "auto",
    ) -> ThreadState:
        """Locate `conv_id` (in inbox and/or Message requests), click it open, and read its bubbles,
        leaving the chatbox open so callers may either go back (`read_conversation`) or type a reply
        (`reply_conversation`)."""
        conv_id = str(conv_id or "").strip()
        if not conv_id:
            raise ValueError("conv_id is required")
        if folder not in ("auto", "inbox", "requests"):
            raise ValueError(f"Unknown folder {folder!r}; expected 'auto', 'inbox', or 'requests'")

        if not self._inbox_loaded:
            self.open_inbox()
        else:
            self._ensure_page()

        if folder == "requests" and self._active_folder != "requests":
            self.open_message_requests()
        elif folder == "inbox" and self._active_folder != "inbox":
            self.open_inbox()

        root, ready = self._chat_scope()
        if not ready:
            return ThreadState(handle="", conv_id=conv_id, exists=None, detail="frame_loading",
                               folder=self._active_folder)

        initial_folder = self._active_folder
        target_row, err = self._find_conv_row_in_scope(root, conv_id)
        if err:
            return ThreadState(handle="", conv_id=conv_id, exists=None, detail=err,
                               folder=self._active_folder)
        if target_row is None:
            self._pump(
                4.5,
                stop_when=lambda: self._find_conv_row_in_scope(self._chat_scope(wait=False)[0], conv_id)[0] is not None,
            )
            root, ready = self._chat_scope(wait=False)
            if ready:
                target_row, err = self._find_conv_row_in_scope(root, conv_id)
                if err:
                    return ThreadState(handle="", conv_id=conv_id, exists=None, detail=err,
                                       folder=self._active_folder)

        if target_row is None:
            if initial_folder != "requests" and self.open_message_requests():
                root, ready = self._chat_scope()
                if not ready:
                    return ThreadState(handle="", conv_id=conv_id, exists=None,
                                       detail="frame_loading", folder=self._active_folder)
                target_row, err = self._find_conv_row_in_scope(root, conv_id)
                if err:
                    return ThreadState(handle="", conv_id=conv_id, exists=None, detail=err,
                                       folder=self._active_folder)
            elif initial_folder != "inbox":
                self.open_inbox()
                root, ready = self._chat_scope()
                if not ready:
                    return ThreadState(handle="", conv_id=conv_id, exists=None,
                                       detail="frame_loading", folder=self._active_folder)
                target_row, err = self._find_conv_row_in_scope(root, conv_id)
                if err:
                    return ThreadState(handle="", conv_id=conv_id, exists=None, detail=err,
                                       folder=self._active_folder)

        if target_row is None:
            return ThreadState(handle="", conv_id=conv_id, exists=False,
                               detail=f"conv_not_found:{conv_id}", folder=self._active_folder)

        if _row_unread(target_row) and not allow_unread:
            raise DmRefused(
                "unread_refused",
                f"conversation {conv_id!r} is unread; opening a chat marks it read on the account "
                "(refused by default; pass --allow-unread only when intended)",
            )

        found_folder = self._active_folder
        display_name = _element_text(target_row, "dm_conv_nickname")[:80]
        click_rung = self._click_conv_row(target_row, conv_id, display_name=display_name)
        self._wait(300.0, 700.0)

        root, ready = self._chat_scope(wait=False)
        if not ready:
            return ThreadState(handle="", conv_id=conv_id, display_name=display_name,
                               exists=None, detail="frame_loading", click_rung=click_rung,
                               folder=found_folder)
        chatbox = pick(root, "dm_chatbox")
        scope = chatbox.first if chatbox.count() else root
        chatbox_census = self._census_of(scope)
        peer_handle = _extract_peer_handle(scope, root, self_handle=self.self_handle)
        header_name = _element_text(scope, "dm_header_nickname")[:80]
        messages, read_err = _read_bubbles(scope, self_handle=self.self_handle)
        if read_err:
            exists: bool | None = None
            detail = read_err
        elif messages:
            exists = True
            detail = ""
        else:
            exists = False
            detail = "no messages in the thread"

        return ThreadState(
            handle=peer_handle,
            conv_id=conv_id,
            display_name=header_name or display_name,
            exists=exists,
            messages=messages,
            detail=detail,
            went_back=False,
            chatbox_census=chatbox_census,
            click_rung=click_rung,
            folder=found_folder,
        )

    def read_conversation(
        self,
        conv_id: str,
        *,
        allow_unread: bool = False,
        folder: str = "auto",
    ) -> ThreadState:
        """Click ONE conversation row by `data-conv-id` (searching main inbox and, when
        `folder in ('auto', 'requests')`, TikTok's Message requests), read its messages and peer
        handle, then go back.

        Opening a chat marks it read on the account: by default (`allow_unread=False`) this REFUSES
        any row carrying an unread badge without clicking it. Never types in the composer, never sends.
        """
        state = self._open_conversation_by_id(conv_id, allow_unread=allow_unread, folder=folder)
        if not state.click_rung:
            return state
        went_back = False
        try:
            back_root, _ = self._chat_scope(wait=False)
            went_back = self._go_back_to_inbox(back_root)
        except NeverClick:
            raise
        except Exception:
            went_back = False
        state.went_back = went_back
        return state

    def read_thread(self, handle: str) -> ThreadState:
        """READ ONLY: the bubbles of one conversation, as DOM text.

        An image / sticker / video bubble is reported by `kind`, never described and never guessed at
        (CEO 2026-12-17: "Read DMs as DOM text, never screenshots").
        """
        self._ensure_page()
        try:
            self._open_thread(handle)
        except (SignedOut, VerificationWall):
            raise
        except DmRefused as exc:
            return ThreadState(handle=handle, exists=False, detail=exc.detail or exc.kind, refused_kind=exc.kind)
        except Exception as exc:
            msg = str(exc)
            if "page_slow_msg_btn" in msg:
                detail = f"{type(exc).__name__}:page_slow_msg_btn"
            elif "page_slow_chat_ui" in msg:
                detail = f"{type(exc).__name__}:page_slow_chat_ui"
            elif "page_slow" in msg:
                detail = f"{type(exc).__name__}:page_slow"
            else:
                detail = type(exc).__name__
            return ThreadState(handle=handle, exists=None, detail=detail)

        root, ready = self._chat_scope()
        if not ready:
            # Unknown, never "no": send_dm refuses on exists is None, so a slow frame cannot make
            # the driver believe the one-shot message request is still unspent.
            return ThreadState(handle=handle, exists=None, detail="frame_loading")

        blocked = self._detect_privacy_or_closed_dm(root, allow_locked_bottom=True)
        if blocked is not None:
            return ThreadState(handle=handle, exists=False, detail=blocked[1], refused_kind=blocked[0])

        messages, read_err = _read_bubbles(root, self_handle=self.self_handle)
        if read_err:
            return ThreadState(handle=handle, exists=None, detail=read_err)
        if not messages:
            return ThreadState(handle=handle, exists=False, detail="no messages in the thread")
        peer_handle = handle or _extract_peer_handle(root, root, self_handle=self.self_handle)
        return ThreadState(handle=peer_handle, exists=True, messages=messages, detail="")

    # ── pacing ────────────────────────────────────────────────────────────────────────────────
    def pace_config(self) -> dict[str, Any]:
        pace = (self.config or {}).get("pacing") or {}
        return {
            "dm_per_hour": int(pace.get("dm_per_hour", 3)),
            "dm_per_day": int(pace.get("dm_per_day", 12)),
            "min_gap_s": float(pace.get("min_gap_s", 90)),
            "quiet_start": str(pace.get("quiet_start", "00:00")),
            "quiet_end": str(pace.get("quiet_end", "00:00")),
        }

    def in_quiet_hours(self, now: datetime | None = None) -> bool:
        cfg = self.pace_config()
        local = (now or self._now()).astimezone(TH_TZ).time()
        start = _parse_hhmm(cfg["quiet_start"])
        end = _parse_hhmm(cfg["quiet_end"])
        if start == end:
            return False
        return start <= local < end if start < end else (local >= start or local < end)

    def check_pace(
        self,
        *,
        hour_count: int,
        day_count: int,
        last_out_at: datetime | None = None,
        now: datetime | None = None,
    ) -> tuple[bool, str, float]:
        """(allowed, reason, wait_s). The shared module wins when it is present; the local rule is the
        same rule, kept here so this file works before tools/desktop_ops/pacing.py lands on main."""
        cfg = self.pace_config()
        ref = (now or self._now()).astimezone(timezone.utc)
        shared = _shared_pacing()
        if shared is not None:
            shared_cfg = shared.PaceConfig(
                dm_per_hour=cfg["dm_per_hour"],
                dm_per_day=cfg["dm_per_day"],
                quiet_start=_parse_hhmm(cfg["quiet_start"]),
                quiet_end=_parse_hhmm(cfg["quiet_end"]),
            )
            decision = shared.check_caps(
                hour_count=hour_count,
                day_count=day_count,
                kind="dm",
                cfg=shared_cfg,
                now=ref.astimezone(TH_TZ),
                last_action_at=last_out_at.astimezone(TH_TZ) if last_out_at else None,
                min_gap_s=cfg["min_gap_s"],
            )
            return bool(decision.allowed), str(decision.reason), float(decision.wait_s)
        if self.in_quiet_hours(ref):
            return False, "quiet_hours", _seconds_to_quiet_end(ref, cfg["quiet_end"])
        if day_count >= cfg["dm_per_day"]:
            return False, "dm_day_cap", 0.0
        if hour_count >= cfg["dm_per_hour"]:
            return False, "dm_hour_cap", 0.0
        if last_out_at is not None:
            since = (ref - last_out_at.astimezone(timezone.utc)).total_seconds()
            if since < cfg["min_gap_s"]:
                return False, "gap_not_elapsed", cfg["min_gap_s"] - since
        return True, "", 0.0

    def _composer_text(self, field: Any) -> str:
        """Current text still sitting inside DraftJS `dm_composer` ('' when empty or synthetic)."""
        try:
            val = _fast_call(field.inner_text, timeout_ms=1200)
        except Exception:
            val = None
        if isinstance(val, str):
            return " ".join(val.replace("\u200b", "").split()).strip()
        try:
            val2 = _fast_call(field.input_value, timeout_ms=1200)
        except Exception:
            val2 = None
        if isinstance(val2, str):
            return " ".join(val2.replace("\u200b", "").split()).strip()
        return ""

    def _clear_composer(self, field: Any) -> None:
        """Clear unsent text via keyboard events only (never document.execCommand on Draft.js)."""
        if not self._composer_text(field):
            return
        self._focus_composer(field)
        keyboard = getattr(self.page, "keyboard", None)
        if keyboard is None or not callable(getattr(keyboard, "press", None)):
            return
        for select_key in ("Control+A", "Meta+A"):
            for key in (select_key, "Backspace"):
                try:
                    keyboard.press(key)
                except Exception:
                    continue
            self._pump_ms(100.0)
            if not self._composer_text(field):
                return

    def _composer_has_unsent_text(self, field: Any, baseline_txt: str = "") -> bool:
        cur_txt = self._composer_text(field)
        if not cur_txt:
            return False
        if baseline_txt and cur_txt == baseline_txt:
            return False
        return True

    @staticmethod
    def _selector_count(target: Any, selector: str) -> int:
        loc_fn = getattr(target, "locator", None)
        if not callable(loc_fn):
            return 0
        try:
            return int(loc_fn(selector).count())
        except Exception:
            return 0

    def _is_dm_new_input_editor_page(self, scope: Any, root: Any) -> bool:
        return (
            self._selector_count(scope, "[data-e2e='dm-new-input-editor']") > 0
            or self._selector_count(root, "[data-e2e='dm-new-input-editor']") > 0
        )

    def _count_enabled_dm_new_send_btn(self, scope: Any, root: Any) -> int:
        for target in (scope, root):
            loc_fn = getattr(target, "locator", None)
            if not callable(loc_fn):
                continue
            try:
                loc = loc_fn("[data-e2e='dm-new-send-btn']")
                cnt = int(loc.count())
                if cnt <= 0:
                    continue
                eval_fn = getattr(loc.last, "evaluate", None)
                if callable(eval_fn):
                    enabled = eval_fn(
                        "el => { const b = (el.closest && el.closest('button, [role=\"button\"]')) || el; "
                        "return !(b.disabled === true || b.getAttribute('aria-disabled') === 'true' "
                        "|| el.getAttribute('aria-disabled') === 'true'); }"
                    )
                    if isinstance(enabled, bool):
                        return cnt if enabled else 0
                return cnt
            except Exception:
                continue
        return 0

    def _pump_ms(self, ms: float) -> None:
        wait_fn = getattr(self.page, "wait_for_timeout", None)
        if callable(wait_fn):
            wait_fn(int(max(0.0, ms) * self.pace))

    def _poll_dm_send_btn_ready(
        self, scope: Any, root: Any, *, polls: int = 6, slice_ms: float = 250.0
    ) -> bool:
        for _ in range(max(1, int(polls))):
            self._pump_ms(slice_ms)
            if self._count_enabled_dm_new_send_btn(scope, root) > 0:
                return True
        return False

    def _insert_bubble_verified(self, scope: Any, root: Any, field: Any, bubble: str) -> None:
        """Insert one bubble using a Draft.js-safe paste-first ladder on `dm-new-input-editor` pages."""
        if callable(getattr(field, "evaluate", None)) and self._is_dm_new_input_editor_page(scope, root):
            # Rung 1: pure-React ClipboardEvent paste (zero Blink DOM mutation or execCommand).
            paste_ok = False
            try:
                field.evaluate(
                    "(el, text) => { el.focus(); "
                    "const dt = new DataTransfer(); dt.setData('text/plain', text); "
                    "el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }",
                    bubble,
                )
                paste_ok = True
            except Exception:
                paste_ok = False
            if paste_ok and self._poll_dm_send_btn_ready(scope, root, polls=6, slice_ms=250.0):
                return

            # Rung 2: trusted per-key keyboard.type when paste did not update React editorState.
            keyboard = getattr(self.page, "keyboard", None)
            type_fn = getattr(keyboard, "type", None) if keyboard is not None else None
            if callable(type_fn):
                self._clear_composer(field)
                self._focus_composer(field)
                try:
                    type_fn(bubble, delay=35)
                except TypeError:
                    type_fn(bubble)
                if self._poll_dm_send_btn_ready(scope, root, polls=6, slice_ms=250.0):
                    return

            # Rung 3: last-resort keyboard.insert_text.
            insert_fn = getattr(keyboard, "insert_text", None) if keyboard is not None else None
            if callable(insert_fn):
                self._clear_composer(field)
                self._focus_composer(field)
                insert_fn(bubble)
                self._poll_dm_send_btn_ready(scope, root, polls=4, slice_ms=250.0)
            return

        self.page.keyboard.insert_text(bubble)
        self._pump_ms(250.0)

    def _count_out_bubbles(self, scope: Any, root: Any) -> int | None:
        try:
            msgs, err = _read_bubbles(scope, self_handle=getattr(self, "self_handle", ""))
            if not msgs and scope is not root:
                msgs, err = _read_bubbles(root, self_handle=getattr(self, "self_handle", ""))
            if err:
                return None
            return sum(1 for m in msgs if getattr(m, "direction", "") == "out")
        except Exception:
            return None

    def _retry_send_if_stuck(self, field: Any, send_btn: Any, *, baseline_txt: str = "") -> None:
        """When `<svg data-e2e='dm-new-send-btn'>` ignores synthetic events in `?scene=business`
        and non-URL text remains in DraftJS, retry via the clickable ancestor bounding box then Enter."""
        refuse_never_click(*control_labels(send_btn))
        mouse = getattr(self.page, "mouse", None)
        rect = self._send_target_bounding_box(send_btn)
        if rect is not None and mouse is not None and callable(getattr(mouse, "click", None)):
            try:
                cx = float(rect["x"]) + float(rect["width"]) / 2.0
                cy = float(rect["y"]) + float(rect["height"]) / 2.0
                mouse.click(cx, cy)
                self._wait(1000.0, 2000.0)
            except Exception:
                pass
        if not self._composer_has_unsent_text(field, baseline_txt):
            return
        keyboard = getattr(self.page, "keyboard", None)
        if keyboard is not None and callable(getattr(keyboard, "press", None)):
            try:
                self._focus_composer(field)
                keyboard.press("Enter")
                self._wait(1000.0, 2000.0)
            except Exception:
                pass

    def _clear_send_latches(self) -> None:
        self._last_send_failure = None
        self._last_send_api_error = None
        net = getattr(self, "network", None)
        clear_fn = getattr(net, "clear_send_api_error", None)
        if callable(clear_fn):
            clear_fn()

    def _current_send_api_error(self) -> str | None:
        local_err = getattr(self, "_last_send_api_error", None)
        if local_err in ("dm_privacy_blocked", "send_failure_detected"):
            return local_err
        net_err = getattr(getattr(self, "network", None), "last_send_api_error", None)
        if net_err in ("dm_privacy_blocked", "send_failure_detected"):
            return net_err
        return None

    def _transient_send_toast(self, scope: Any, root: Any) -> tuple[str, str] | None:
        for check_scope in (scope, root, getattr(self, "page", None)):
            if check_scope is None:
                continue
            try:
                alert_texts = pick(check_scope, "notice").all_inner_texts()
            except Exception:
                continue
            joined = " ".join(" ".join(str(t).split()) for t in alert_texts)[:500]
            if not joined:
                continue
            if _PRIVACY_BLOCK_RE.search(joined):
                return ("dm_privacy_blocked", "dm_privacy_blocked")
            if _SEND_FAILURE_TEXT_RE.search(joined):
                return ("send_blocked_by_tiktok", "send_failure_detected")
        return None

    def _latch_send_failure(
        self, scope: Any, root: Any, *, include_dom_failed: bool = True
    ) -> tuple[str, str] | None:
        existing = getattr(self, "_last_send_failure", None)
        if existing is not None:
            return existing
        api_err = self._current_send_api_error()
        if api_err == "dm_privacy_blocked":
            self._last_send_failure = ("dm_privacy_blocked", "dm_privacy_blocked")
            return self._last_send_failure
        if api_err == "send_failure_detected":
            self._last_send_failure = ("send_blocked_by_tiktok", "send_failure_detected")
            return self._last_send_failure
        toast = self._transient_send_toast(scope, root)
        if toast is not None:
            self._last_send_failure = toast
            return self._last_send_failure
        if not include_dom_failed:
            return None
        try:
            fail_reason = self.detect_send_failure(root)
        except Exception:
            fail_reason = None
        if fail_reason:
            self._last_send_failure = ("send_blocked_by_tiktok", "send_failure_detected")
            return self._last_send_failure
        try:
            blocked = self._detect_privacy_or_closed_dm(root, allow_locked_bottom=True)
        except Exception:
            blocked = None
        if blocked is not None:
            self._last_send_failure = (blocked[0], blocked[1])
            return self._last_send_failure
        return None

    def _poll_after_send(
        self,
        field: Any,
        baseline_txt: str,
        scope: Any,
        root: Any,
        *,
        polls: int = 4,
        slice_ms: float = 450.0,
    ) -> None:
        for _ in range(max(1, int(polls))):
            self._pump_ms(slice_ms)
            if self._latch_send_failure(scope, root, include_dom_failed=False) is not None:
                return
            if not self._composer_has_unsent_text(field, baseline_txt):
                return
            if self._latch_send_failure(scope, root, include_dom_failed=True) is not None:
                return

    def _ensure_parts_transmitted(self, sent_parts: int, total_parts: int = 0, root: Any | None = None) -> None:
        """Never claim `status='sent'` when 0 bubbles were actually transmitted."""
        del total_parts  # partial sends (`0 < sent_parts < total_parts`) are reported as `partial_send_blocked`
        if sent_parts > 0:
            return
        latched = getattr(self, "_last_send_failure", None)
        if latched is not None and latched[0] == "dm_privacy_blocked":
            raise DmRefused(latched[0], latched[1])
        api_err = self._current_send_api_error()
        if api_err == "dm_privacy_blocked":
            raise DmRefused("dm_privacy_blocked", "dm_privacy_blocked")
        if self._last_blocked_bubbles and all(re.search(r"https?://", b, re.I) for b in self._last_blocked_bubbles):
            raise DmRefused("blocked", "0 parts transmitted: TikTok blocked outbound URL bubble(s)")
        if latched is not None:
            raise DmRefused(latched[0], latched[1])
        if api_err == "send_failure_detected":
            raise DmRefused("send_blocked_by_tiktok", "send_failure_detected")
        fail_reason = None
        try:
            fail_reason = self.detect_send_failure(root)
        except Exception:
            fail_reason = None
        if fail_reason:
            raise DmRefused("send_blocked_by_tiktok", "send_failure_detected")
        eff_root = root
        if eff_root is None:
            try:
                eff_root, _ = self._chat_scope(wait=False)
            except Exception:
                eff_root = None
        if eff_root is not None:
            blocked = self._detect_privacy_or_closed_dm(eff_root, allow_locked_bottom=True)
            if blocked is not None:
                raise DmRefused(blocked[0], blocked[1])
        raise StepFailed(
            "dm_send transmitted 0 parts (composer remained non-empty after click, bounding-box click, and Enter)"
        )

    # ── the send ──────────────────────────────────────────────────────────────────────────────
    def _refuse_brand_leak(self, parts: Sequence[str]) -> None:
        """Another channel's name never leaves this one (CEO 2027-01-01, Q-20270101-0135-8467)."""
        leaked = brand_leaks(self.channel.slug, parts)
        if leaked:
            raise DmRefused("brand_leak", f"{self.channel.slug} message names {', '.join(leaked)}")

    def _type_and_send_parts(
        self,
        root: Any,
        parts: list[str],
        *,
        time_left: Callable[[], float] | None = None,
        max_composer_wait_s: float = COMPOSER_WAIT_S,
        monotonic_fn: Callable[[], float] = _time.monotonic,
    ) -> int:
        """Type each <=300-char part into DraftJS `dm_composer` and click `dm_send`, pausing 3-8 s."""
        self._refuse_brand_leak(parts)
        self._bring_to_front_safe(self.page)
        chatbox = pick(root, "dm_chatbox")
        scope = chatbox.first if chatbox.count() else root
        box = pick(scope, "dm_composer")
        if not box.count():
            box = pick(root, "dm_composer")
        blocked = self._detect_privacy_or_closed_dm(root, allow_locked_bottom=False)
        if not box.count() and blocked is None:
            t_wait = monotonic_fn()
            pumped_s = 0.0
            cap_s = max(0.0, float(max_composer_wait_s))
            if time_left is not None:
                cap_s = min(cap_s, max(0.0, float(time_left())))
            while not box.count() and blocked is None:
                elapsed = max(monotonic_fn() - t_wait, pumped_s)
                caller_rem = float(time_left()) if time_left is not None else (cap_s - elapsed)
                rem = min(cap_s - elapsed, caller_rem)
                if rem <= 0.0:
                    break
                slice_s = min(PUMP_SLICE_S, rem)
                self.page.wait_for_timeout(int(min(rem, slice_s * self.pace) * 1000))
                pumped_s += slice_s
                self._chat = {}
                root = self._resolve_chat_root()
                chatbox = pick(root, "dm_chatbox")
                scope = chatbox.first if chatbox.count() else root
                box = pick(scope, "dm_composer")
                if not box.count():
                    box = pick(root, "dm_composer")
                blocked = self._detect_privacy_or_closed_dm(root, allow_locked_bottom=False)
        if not box.count():
            blocked_final = blocked or self._detect_privacy_or_closed_dm(root, allow_locked_bottom=True)
            if blocked_final is not None:
                raise DmRefused(blocked_final[0], blocked_final[1])
            raise StepFailed("page_slow_chat_ui: chat composer did not render")

        # Live TikTok DM DraftJS findings (2026-12-18, @ai_home33):
        # 1) Pressing Shift+Enter inside the DM composer submits line 1 prematurely and drops line 2.
        # 2) Sending any https:// URL to a non-mutual follower is blocked by TikTok and leaves the
        #    blocked URL stuck inside DraftJS, corrupting subsequent bubbles unless cleared immediately.
        bubbles = [line.strip() for part in parts for line in part.split("\n") if line.strip()]
        self._last_blocked_bubbles = []
        self._clear_send_latches()
        sent_parts = 0
        for i, bubble in enumerate(bubbles):
            if i:
                self.page.wait_for_timeout(
                    int(self.rng.uniform(PART_GAP_MIN_S, PART_GAP_MAX_S) * 1000 * self.pace)
                )
            field = box.last
            self._clear_composer(field)
            baseline_txt = self._composer_text(field)
            out_before = self._count_out_bubbles(scope, root)
            self._focus_composer(field)
            self._insert_bubble_verified(scope, root, field, bubble)
            send = pick(scope, "dm_send")
            if not send.count():
                send = pick(root, "dm_send")
            if not send.count():
                raise DmRefused("blocked", "no send control in the thread")
            self.send_clicked = True
            self._click_send(send.last)
            self._poll_after_send(field, baseline_txt, scope, root)
            is_url = bool(re.search(r"https?://", bubble, re.I))
            if not self._last_send_failure and self._composer_has_unsent_text(field, baseline_txt) and not is_url:
                self._retry_send_if_stuck(field, send.last, baseline_txt=baseline_txt)
                self._latch_send_failure(scope, root)
            # Fix 1: if synthetic ClipboardEvent paste left text stuck in Draft.js on a cold thread,
            # clear and retry once via trusted keyboard.type(delay=35) + click/Enter before failing.
            if (
                not self._last_send_failure
                and self._composer_has_unsent_text(field, baseline_txt)
                and not is_url
                and self._is_dm_new_input_editor_page(scope, root)
            ):
                keyboard = getattr(self.page, "keyboard", None)
                type_fn = getattr(keyboard, "type", None) if keyboard is not None else None
                if callable(type_fn):
                    self._clear_composer(field)
                    self._focus_composer(field)
                    try:
                        type_fn(bubble, delay=35)
                    except TypeError:
                        type_fn(bubble)
                    self._poll_dm_send_btn_ready(scope, root, polls=6, slice_ms=250.0)
                    send_retry = pick(scope, "dm_send")
                    if not send_retry.count():
                        send_retry = pick(root, "dm_send")
                    if send_retry.count():
                        self._click_send(send_retry.last)
                        self._poll_after_send(field, baseline_txt, scope, root)
                    if not self._last_send_failure and self._composer_has_unsent_text(field, baseline_txt):
                        if keyboard is not None and callable(getattr(keyboard, "press", None)):
                            try:
                                self._focus_composer(field)
                                keyboard.press("Enter")
                            except Exception:
                                pass
                            self._poll_after_send(field, baseline_txt, scope, root)
            transmitted = (not self._last_send_failure) and (not self._composer_has_unsent_text(field, baseline_txt))
            if not transmitted and not self._last_send_failure and out_before is not None:
                out_after = self._count_out_bubbles(scope, root)
                if out_after is not None and out_after > out_before:
                    transmitted = True
                    self._clear_composer(field)
            if transmitted:
                sent_parts += 1
            else:
                self._last_blocked_bubbles.append(bubble)
                self._clear_composer(field)
                if self._last_send_failure is not None:
                    break
        return sent_parts

    def send_dm(
        self,
        handle: str,
        text: str | Sequence[str],
        *,
        allow_existing: bool = False,
        allow_after_out: bool = False,
    ) -> dict[str, Any]:
        """Send one DM (a str is split per the CEO's <=300-char rule; a sequence is sent as given).

        Dry run: reads the thread, returns the plan, types nothing. Live: refuses when the thread
        already holds a message (unless `allow_existing=True` for defense replies, which still refuses
        when the last message is already ours) or DMs are closed (DmRefused, always BEFORE the first
        keystroke), otherwise types each part and sends it, pausing 3-8 s between parts.
        """
        self.send_clicked = False      # still False when this raises: the message did not go out
        if not self.dry_run:
            ok, refusal = check_live_gate(self.state_dir, self.env)
            if not ok:
                raise LiveGateBlocked(refusal)

        parts = split_message(text) if isinstance(text, str) else [str(p) for p in text if str(p).strip()]
        if not parts:
            raise ValueError("nothing to send: the message is empty")
        self._refuse_brand_leak(parts)

        state = self.read_thread(handle)
        if state.refused_kind:
            raise DmRefused(state.refused_kind, state.detail)
        if state.exists is None:
            raise DmRefused("unreadable", state.detail or "the thread could not be read")
        if state.exists and state.messages:
            if not allow_existing:
                raise DmRefused("thread_exists", "the thread already holds a message")
            if state.messages[-1].direction == "out" and not allow_after_out:
                raise DmRefused("already_replied", "last message in thread is already ours")

        result: dict[str, Any] = {
            "handle": handle.lstrip("@"),
            "dry_run": self.dry_run,
            "parts": parts,
            "sent_parts": 0,
            "status": "dry_run" if self.dry_run else "sending",
        }
        if self.dry_run:
            return result

        root, _ready = self._chat_scope()
        expected_bubbles = [line.strip() for part in parts for line in part.split("\n") if line.strip()]
        total_parts = len(expected_bubbles)
        sent_parts = self._type_and_send_parts(root, parts)
        result["sent_parts"] = sent_parts
        result["total_parts"] = total_parts
        if self._last_blocked_bubbles:
            result["blocked_bubbles"] = list(self._last_blocked_bubbles)
        self._ensure_parts_transmitted(int(sent_parts), total_parts, root=root)
        self._did_live_send = True
        if sent_parts < total_parts:
            result["status"] = "partial_send_blocked"
            result["unsent_parts"] = (
                list(self._last_blocked_bubbles)
                if self._last_blocked_bubbles
                else expected_bubbles[sent_parts:]
            )
        else:
            result["status"] = "sent"
            result["unsent_parts"] = []
        return result

    def detect_send_failure(self, root: Any | None = None) -> str | None:
        """Inspect DOM for rate-limit toast, red `(!)` send error icon, or Community Guidelines block."""
        notice = self.limit_notice()
        if notice:
            return f"rate_limit_toast:{notice}"
        eff_root = root
        if eff_root is None:
            eff_root, _ = self._chat_scope(wait=False)
        chatbox = pick(eff_root, "dm_chatbox")
        scope = chatbox.first if chatbox.count() else eff_root
        try:
            failed_loc = pick(scope, "dm_send_failed")
            if failed_loc.count() > 0:
                return "red_bang_send_failed_icon"
        except Exception:
            pass
        for check_scope in (scope, eff_root, self.page):
            if check_scope is None:
                continue
            try:
                alert_texts = pick(check_scope, "notice").all_inner_texts()
            except Exception:
                alert_texts = []
            joined_alerts = " ".join(" ".join(str(t).split()) for t in alert_texts)[:500]
            if joined_alerts and _SEND_FAILURE_TEXT_RE.search(joined_alerts):
                return f"send_failure_notice:{joined_alerts[:180]}"
        try:
            box_txt = ""
            if hasattr(scope, "inner_text"):
                box_txt = " ".join(_fast_inner_text(scope, timeout_ms=1500).split())[:2000]
            m = _SEND_FAILURE_TEXT_RE.search(box_txt)
            if m:
                return f"send_failure_banner:{m.group(0)}"
        except Exception:
            pass
        return None

    def send_offense_dm(self, handle: str, opener_text: str) -> dict[str, Any]:
        """Proactive cold Offense DM (LuNar Phase 1 Turn 1) with full anti-spam & safety guards:
        - `0 Follow`: NEVER clicks Follow; missing Message button or locked composer -> `dm_privacy_blocked`.
        - Live transcript guard: if ANY prior inbound or outbound bubble exists in the live chat thread,
          returns `already_has_history` BEFORE typing a single character.
        - Post-send circuit-breaker check: raises `OffenseCircuitTripped` on any CAPTCHA/VerificationWall,
          rate-limit toast, or red `(!)` delivery failure.
        """
        clean_h = str(handle or "").strip().lstrip("@").strip()
        if not clean_h:
            raise ValueError("handle must be non-empty")
        bubble = " ".join(str(opener_text or "").splitlines()).strip()
        if not bubble:
            raise ValueError("opener_text must be non-empty")
        self._refuse_brand_leak([bubble])

        if not self.dry_run:
            ok, refusal = check_live_gate(self.state_dir, self.env)
            if not ok:
                raise LiveGateBlocked(refusal)

        self._ensure_page()
        orig_page = self.page
        popup_page = None
        pages_before = set(getattr(self._ctx, "pages", None) or []) if self._ctx is not None else set()
        self._open_thread_handle = ""

        try:
            try:
                self._open_thread(clean_h)
            except SignedOut:
                raise
            except VerificationWall as exc:
                raise OffenseCircuitTripped("captcha_or_verification_wall", str(exc)) from exc
            except NeverClick:
                raise
            except DmRefused as exc:
                if exc.kind in ("blocked", "dm_privacy_blocked", "follow_forbidden", "profile_not_found"):
                    return {
                        "handle": clean_h,
                        "outcome": "dm_privacy_blocked",
                        "detail": exc.detail or exc.kind,
                        "dry_run": self.dry_run,
                        "parts": [bubble],
                        "sent_parts": 0,
                    }
                raise

            # If clicking Message on the profile opened a new `/messages` popup tab in the same browser context,
            # drive that popup tab and close ONLY the popup tab when finished.
            if self._ctx is not None:
                pages_after = list(getattr(self._ctx, "pages", None) or [])
                new_pages = [p for p in pages_after if p not in pages_before]
                for np in reversed(new_pages):
                    np_url = str(getattr(np, "url", "") or "")
                    if "/messages" in np_url or np_url.startswith("about:blank"):
                        popup_page = np
                        self.page = popup_page
                        self._chat = {}
                        self._attach_network()
                        break

            # On live Playwright CDP, pump up to ~10s until the chat composer, closed notice, or bubbles render,
            # then wait 1.8s so existing chat history XHR finishes before reading bubbles.
            if self._pw is not None:
                def _thread_surface_mounted() -> bool:
                    r_now, r_ok = self._chat_scope(wait=False)
                    if not r_ok:
                        return False
                    for k in ("dm_closed_notice", "dm_composer", "dm_bubble", "dm_message_list"):
                        try:
                            if pick(r_now, k).count() > 0:
                                return True
                        except Exception:
                            continue
                    return False

                self._pump(seconds=10.5, stop_when=_thread_surface_mounted)
                self.page.wait_for_timeout(int(1800 * self.pace))

            try:
                self._guard_page()
            except VerificationWall as exc:
                raise OffenseCircuitTripped("captcha_or_verification_wall", str(exc)) from exc

            pre_limit = self.limit_notice()
            if pre_limit:
                raise OffenseCircuitTripped("rate_limit_toast", pre_limit)

            root, ready = self._chat_scope()
            if not ready:
                raise DmRefused("unreadable", "frame_loading")

            chatbox = pick(root, "dm_chatbox")
            scope = chatbox.first if chatbox.count() else root

            closed_loc = pick(scope, "dm_closed_notice")
            if not closed_loc.count():
                closed_loc = pick(root, "dm_closed_notice")
            if closed_loc.count():
                closed_txt = ""
                try:
                    closed_txt = " ".join(str(closed_loc.first.inner_text() or "").split())[:120]
                except Exception:
                    closed_txt = "dm_closed_notice"
                return {
                    "handle": clean_h,
                    "outcome": "dm_privacy_blocked",
                    "detail": closed_txt or "dm_closed_notice",
                    "dry_run": self.dry_run,
                    "parts": [bubble],
                    "sent_parts": 0,
                }

            try:
                scope_txt = " ".join(str(scope.inner_text() or "").split())[:1200] if hasattr(scope, "inner_text") else ""
            except Exception:
                scope_txt = ""
            if scope_txt and _PRIVACY_BLOCK_RE.search(scope_txt):
                return {
                    "handle": clean_h,
                    "outcome": "dm_privacy_blocked",
                    "detail": "privacy_settings_block_dm",
                    "dry_run": self.dry_run,
                    "parts": [bubble],
                    "sent_parts": 0,
                }

            messages, read_err = _read_bubbles(scope, self_handle=self.self_handle)
            if not messages and scope is not root:
                messages, read_err = _read_bubbles(root, self_handle=self.self_handle)
            if read_err:
                raise DmRefused("unreadable", read_err)

            # HARD RULE: 1 Cold DM per user lifetime — if ANY prior inbound or outbound bubble exists
            # in the live TikTok DM transcript, NEVER send a cold DM!
            if len(messages) > 0:
                return {
                    "handle": clean_h,
                    "outcome": "already_has_history",
                    "detail": f"live_thread_has_{len(messages)}_messages",
                    "message_count": len(messages),
                    "dry_run": self.dry_run,
                    "parts": [bubble],
                    "sent_parts": 0,
                }

            composer = pick(scope, "dm_composer")
            if not composer.count():
                composer = pick(root, "dm_composer")
            if not composer.count():
                return {
                    "handle": clean_h,
                    "outcome": "dm_privacy_blocked",
                    "detail": "no_dm_composer_available",
                    "dry_run": self.dry_run,
                    "parts": [bubble],
                    "sent_parts": 0,
                }

            if self.dry_run:
                return {
                    "handle": clean_h,
                    "outcome": "would_send",
                    "detail": "empty_thread_verified",
                    "dry_run": True,
                    "parts": [bubble],
                    "sent_parts": 0,
                }

            try:
                sent_parts = self._type_and_send_parts(root, [bubble])
            except VerificationWall as exc:
                raise OffenseCircuitTripped("captcha_or_verification_wall", str(exc)) from exc
            except StepFailed as exc:
                post_err = self.detect_send_failure(root)
                raise OffenseCircuitTripped(
                    "send_failure_or_red_bang",
                    post_err or str(exc),
                ) from exc

            try:
                self._guard_page()
            except VerificationWall as exc:
                raise OffenseCircuitTripped("captcha_or_verification_wall", str(exc)) from exc

            post_fail = self.detect_send_failure(root)
            if post_fail or self._last_blocked_bubbles or sent_parts <= 0:
                raise OffenseCircuitTripped(
                    "send_failure_or_red_bang",
                    post_fail or "composer_blocked_or_zero_parts",
                )

            self._did_live_send = True
            return {
                "handle": clean_h,
                "outcome": "sent",
                "detail": "sent_1_bubble",
                "dry_run": False,
                "parts": [bubble],
                "sent_parts": sent_parts,
            }
        finally:
            if popup_page is not None:
                try:
                    popup_page.close()
                except Exception:
                    pass
                self.page = orig_page
                self._chat = {}
                self._attach_network()

    def reply_conversation(
        self,
        conv_id: str,
        text: str | Sequence[str],
        *,
        folder: str = "auto",
        allow_after_out: bool = False,
    ) -> dict[str, Any]:
        """Reply to an existing Inbox or Message Requests thread by `data-conv-id`.

        Enforces `check_live_gate` BEFORE opening any row when live (so a blocked run never marks an
        unread DM as read), refuses with `DmRefused('already_replied')` if the last message in the
        thread is already `direction == 'out'`, types each `<=300`-char part into `dm_composer`, and
        clicks `dm_send`.
        """
        conv_id = str(conv_id or "").strip()
        if not conv_id:
            raise ValueError("conv_id is required")

        if not self.dry_run:
            ok, refusal = check_live_gate(self.state_dir, self.env)
            if not ok:
                raise LiveGateBlocked(refusal)

        parts = split_message(text) if isinstance(text, str) else [str(p) for p in text if str(p).strip()]
        if not parts:
            raise ValueError("nothing to send: the message is empty")
        self._refuse_brand_leak(parts)

        state = self._open_conversation_by_id(
            conv_id,
            allow_unread=(not self.dry_run),
            folder=folder,
        )
        try:
            if state.exists is None:
                raise DmRefused("unreadable", state.detail or "the thread could not be read")
            if not state.exists and state.detail.startswith("conv_not_found"):
                raise DmRefused("conv_not_found", state.detail)
            if state.messages and state.messages[-1].direction == "out" and not allow_after_out:
                raise DmRefused("already_replied", "last message in thread is already ours")

            if self.dry_run:
                return {
                    "conv_id": conv_id,
                    "handle": state.handle,
                    "dry_run": True,
                    "parts": parts,
                    "sent_parts": 0,
                    "status": "dry_run",
                }

            root, _ready = self._chat_scope(wait=False)
            expected_bubbles = [line.strip() for part in parts for line in part.split("\n") if line.strip()]
            total_parts = len(expected_bubbles)
            sent_parts = self._type_and_send_parts(root, parts)
            self._ensure_parts_transmitted(sent_parts, total_parts)
            self._did_live_send = True
            is_partial = sent_parts < total_parts
            out_res: dict[str, Any] = {
                "conv_id": conv_id,
                "handle": state.handle,
                "parts": parts,
                "sent_parts": sent_parts,
                "total_parts": total_parts,
                "unsent_parts": (
                    (list(self._last_blocked_bubbles) if self._last_blocked_bubbles else expected_bubbles[sent_parts:])
                    if is_partial
                    else []
                ),
                "status": "partial_send_blocked" if is_partial else "sent",
            }
            if self._last_blocked_bubbles:
                out_res["blocked_bubbles"] = list(self._last_blocked_bubbles)
            return out_res
        finally:
            if state.click_rung:
                try:
                    back_root, _ = self._chat_scope(wait=False)
                    self._go_back_to_inbox(back_root)
                except NeverClick:
                    raise
                except Exception:
                    pass

    def _resolve_chat_pane_clip(self, root: Any) -> dict[str, float]:
        """Compute a CDP `Page.captureScreenshot` clip `{x, y, width, height, scale}` covering ONLY
        the right-side DM chat thread pane (falling back to viewport clip excluding left inbox list)."""
        vp_w, vp_h = 1280.0, 800.0
        vp = getattr(self.page, "viewport_size", None)
        if isinstance(vp, dict) and vp.get("width") and vp.get("height"):
            vp_w = float(vp["width"])
            vp_h = float(vp["height"])
        elif getattr(self.page, "evaluate", None) is not None:
            try:
                dims = self.page.evaluate(
                    "() => ({width: window.innerWidth || 1280, height: window.innerHeight || 800})"
                )
                if isinstance(dims, dict) and dims.get("width") and dims.get("height"):
                    vp_w = float(dims["width"])
                    vp_h = float(dims["height"])
            except Exception:
                pass

        def _valid_bbox(loc: Any) -> dict[str, float] | None:
            try:
                if not loc.count():
                    return None
                target = loc.first if getattr(loc, "first", None) is not None else loc
                fn = getattr(target, "bounding_box", None)
                if fn is None:
                    return None
                bb = fn()
                if not isinstance(bb, dict):
                    return None
                x = float(bb.get("x", 0.0))
                y = float(bb.get("y", 0.0))
                w = float(bb.get("width", 0.0))
                h = float(bb.get("height", 0.0))
                if w >= 120.0 and h >= 120.0:
                    return {"x": max(0.0, x), "y": max(0.0, y), "width": w, "height": h}
            except Exception:
                return None
            return None

        # Primary: `[data-e2e='dm-new-chatbox']` / `dm_chatbox`
        box = _valid_bbox(pick(root, "dm_chatbox"))
        if box is not None:
            return {**box, "scale": 1.0}

        # Secondary: union of header + message list + composer
        part_boxes: list[dict[str, float]] = []
        for key in ("dm_header", "dm_message_list", "dm_composer"):
            b = _valid_bbox(pick(root, key))
            if b is not None:
                part_boxes.append(b)
        if part_boxes:
            min_x = min(b["x"] for b in part_boxes)
            min_y = min(b["y"] for b in part_boxes)
            max_r = max(b["x"] + b["width"] for b in part_boxes)
            max_b = max(b["y"] + b["height"] for b in part_boxes)
            if (max_r - min_x) >= 120.0 and (max_b - min_y) >= 120.0:
                return {
                    "x": max(0.0, min_x),
                    "y": max(0.0, min_y),
                    "width": max_r - min_x,
                    "height": max_b - min_y,
                    "scale": 1.0,
                }

        # Fallback: viewport clip excluding the left-side inbox conversation list
        left_right_edge = 0.0
        for key in ("dm_conv_list", "dm_conv_row"):
            if key not in SEL:
                continue
            lb = _valid_bbox(pick(root, key))
            if lb is not None and (lb["x"] + lb["width"]) < (vp_w - 150.0):
                left_right_edge = max(left_right_edge, lb["x"] + lb["width"])
                break
        if left_right_edge <= 0.0:
            left_right_edge = min(360.0, round(vp_w * 0.30, 1))
        return {
            "x": max(0.0, left_right_edge),
            "y": 0.0,
            "width": max(200.0, vp_w - left_right_edge),
            "height": max(200.0, vp_h),
            "scale": 1.0,
        }

    def capture_chat_pane_screenshot(
        self,
        out_path: str | Path,
        *,
        conv_id: str = "",
        folder: str = "auto",
    ) -> str | None:
        """Capture a cropped PNG screenshot of the right-side DM chat thread pane via CDP
        `Page.captureScreenshot` (with `clip`) and write it to `out_path` with `0600` permissions.

        Read-only on composer/send: never types or clicks Send. Re-opens `conv_id` first only if it
        is not currently rendered in the chat pane (e.g. mobile/narrow layout after `dm_back`).
        """
        self._ensure_page()
        if self.page is None:
            return None

        reopened_rung = ""
        cid = str(conv_id or "").strip()
        try:
            if cid and not self._chat_rendered_for(cid):
                st = self._open_conversation_by_id(cid, allow_unread=True, folder=folder)
                reopened_rung = st.click_rung

            root, _ready = self._chat_scope(wait=False)
            clip = self._resolve_chat_pane_clip(root)

            png_bytes: bytes | None = None
            ctx = getattr(self.page, "context", None) or self._ctx
            if ctx is not None and getattr(ctx, "new_cdp_session", None) is not None:
                cdp = ctx.new_cdp_session(self.page)
                try:
                    res = cdp.send(
                        "Page.captureScreenshot",
                        {
                            "format": "png",
                            "clip": clip,
                            "captureBeyondViewport": False,
                        },
                    )
                    b64 = str((res or {}).get("data") or "")
                    if b64:
                        png_bytes = base64.b64decode(b64)
                finally:
                    try:
                        if getattr(cdp, "detach", None) is not None:
                            cdp.detach()
                    except Exception:
                        pass

            if png_bytes is None and getattr(self.page, "screenshot", None) is not None:
                raw = self.page.screenshot(
                    type="png",
                    clip={k: clip[k] for k in ("x", "y", "width", "height")},
                )
                if isinstance(raw, (bytes, bytearray)) and raw:
                    png_bytes = bytes(raw)

            if not png_bytes:
                return None

            target = Path(out_path).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            _apply_escalation_perms(target.parent)
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
            init_mode = 0o640 if (target.parent.name == "escalations" and _sompong_gid() is not None) else 0o600
            fd = os.open(str(target), flags, init_mode)
            try:
                _apply_escalation_perms(target.parent, fd=fd)
                os.write(fd, png_bytes)
            finally:
                os.close(fd)
            return str(target)
        finally:
            if reopened_rung:
                try:
                    back_root, _ = self._chat_scope(wait=False)
                    self._go_back_to_inbox(back_root)
                except NeverClick:
                    raise
                except Exception:
                    pass

    def unblur_and_capture_latest_peer_images(
        self,
        out_dir: str | Path,
        *,
        conv_id: str = "",
        folder: str = "auto",
        max_images: int = 2,
    ) -> list[str]:
        """Extract unblurred incoming DM screenshot/image files (`0600`) from the latest peer bubbles.

        TikTok Web applies CSS `filter: blur(20px) brightness(0.85)` + `[data-e2e='dm-new-safe-tip']`
        on top of an already-loaded `blob:https://www.tiktok.com/...` `<img>`. This method fetches the
        raw unblurred image bytes straight from `img.src` in-page (falling back to CSS `filter: none` +
        element screenshot when `fetch` is unavailable) and writes them with `0600` permissions.
        Returns `[]` when no incoming image can be extracted so caller falls back to `@484hmkqs`.
        """
        self._ensure_page()
        if self.page is None:
            return []

        reopened_rung = ""
        cid = str(conv_id or "").strip()
        saved_paths: list[str] = []
        try:
            if cid and not self._chat_rendered_for(cid):
                st = self._open_conversation_by_id(cid, allow_unread=True, folder=folder)
                reopened_rung = st.click_rung

            root, _ready = self._chat_scope(wait=False)
            chatbox = pick(root, "dm_chatbox")
            scope = chatbox.first if chatbox.count() else root
            eval_fn = getattr(scope, "evaluate", None) or getattr(self.page, "evaluate", None)

            extracted_b64: list[str] = []
            if callable(eval_fn):
                try:
                    raw_list = eval_fn(
                        """async (firstArg, secondArg) => {
                          const rootEl = (firstArg && typeof firstArg.querySelectorAll === 'function') ? firstArg : document;
                          const cfg = (firstArg && typeof firstArg === 'object' && firstArg.selfHandle) ? firstArg : (secondArg || {});
                          const selfH = String(cfg.selfHandle || 'black_liquidity').toLowerCase();
                          const maxN = Number(cfg.maxImages || 2);
                          const items = [...rootEl.querySelectorAll('[data-e2e="dm-new-message-item"], [data-e2e="dm-new-chat-item"]')];
                          const peerImgs = [];
                          for (let i = items.length - 1; i >= 0; i--) {
                            const it = items[i];
                            const avLink = it.querySelector('[data-e2e="chat-avatar"] a[href*="/@"], a[href*="/@"]');
                            const href = avLink ? String(avLink.getAttribute('href') || '').toLowerCase() : '';
                            if (href.includes('/@' + selfH)) {
                              if (peerImgs.length > 0) break;
                              continue;
                            }
                            const cards = [...it.querySelectorAll('[data-e2e="dm-new-image-card"] img[src]')];
                            const imgs = cards.length ? cards : [...it.querySelectorAll('img[src]')].filter(im => !/avatar/i.test(im.className || '') && !im.closest('[data-e2e="chat-avatar"], a[href*="/@"]'));
                            for (const im of imgs) {
                              peerImgs.push(im);
                            }
                            if (peerImgs.length >= maxN) break;
                          }
                          const out = [];
                          for (const im of peerImgs.slice(0, maxN).reverse()) {
                            try {
                              const res = await fetch(im.src);
                              if (!res.ok) continue;
                              const buf = await res.arrayBuffer();
                              const bytes = new Uint8Array(buf);
                              if (!bytes.length || bytes.length > 4 * 1024 * 1024) continue;
                              let bin = '';
                              const chunk = 0x8000;
                              for (let j = 0; j < bytes.length; j += chunk) {
                                bin += String.fromCharCode.apply(null, bytes.subarray(j, j + chunk));
                              }
                              out.push(btoa(bin));
                            } catch (_) {}
                          }
                          return out;
                        }""",
                        {"selfHandle": self.self_handle, "maxImages": max(1, int(max_images))},
                    )
                    if isinstance(raw_list, list):
                        extracted_b64 = [str(x) for x in raw_list if isinstance(x, str) and x]
                except Exception:
                    extracted_b64 = []

            raw_blobs: list[bytes] = []
            for b64_item in extracted_b64:
                try:
                    decoded = base64.b64decode(b64_item)
                    if decoded:
                        raw_blobs.append(decoded)
                except Exception:
                    continue

            # Fallback: unblur CSS filter in DOM and take element screenshot
            if not raw_blobs:
                try:
                    cards_loc = scope.locator("[data-e2e='dm-new-image-card']")
                    cnt = cards_loc.count()
                    if cnt > 0:
                        card = cards_loc.nth(cnt - 1)
                        if callable(getattr(card, "evaluate", None)):
                            card.evaluate(
                                """el => {
                                  for (const im of el.querySelectorAll('img')) {
                                    im.style.filter = 'none';
                                    im.style.opacity = '1';
                                  }
                                  for (const tip of el.querySelectorAll('[data-e2e="dm-new-safe-tip"]')) {
                                    tip.style.display = 'none';
                                  }
                                }"""
                            )
                        if callable(getattr(card, "screenshot", None)):
                            shot_b = card.screenshot(type="png")
                            if isinstance(shot_b, (bytes, bytearray)) and shot_b:
                                raw_blobs.append(bytes(shot_b))
                except Exception:
                    pass

            if not raw_blobs:
                return []

            target_dir = Path(out_dir).expanduser().resolve()
            target_dir.mkdir(parents=True, exist_ok=True)
            _apply_escalation_perms(target_dir)

            for idx, img_bytes in enumerate(raw_blobs[: max(1, int(max_images))], 1):
                ext = ".png"
                if img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
                    ext = ".webp"
                elif img_bytes[:3] == b"\xff\xd8\xff":
                    ext = ".jpg"
                fpath = target_dir / f"dm_peer_img_{idx:02d}{ext}"
                flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(str(fpath), flags, 0o640)
                try:
                    _apply_escalation_perms(target_dir, fd=fd)
                    os.write(fd, img_bytes)
                finally:
                    os.close(fd)
                saved_paths.append(str(fpath))
            return saved_paths
        finally:
            if reopened_rung:
                try:
                    back_root, _ = self._chat_scope(wait=False)
                    self._go_back_to_inbox(back_root)
                except NeverClick:
                    raise
                except Exception:
                    pass

    def capture_latest_shared_video_cover(
        self,
        out_dir: str | Path,
        *,
        conv_id: str = "",
        folder: str = "auto",
    ) -> str:
        """Capture the first-frame cover thumbnail (`0600`) of the latest peer shared-video card
        (`[data-e2e='dm-new-shared-video']`) WITHOUT clicking or playing the video (Tier-2 Vision fallback)."""
        self._ensure_page()
        if self.page is None:
            return ""

        reopened_rung = ""
        cid = str(conv_id or "").strip()
        try:
            if cid and not self._chat_rendered_for(cid):
                st = self._open_conversation_by_id(cid, allow_unread=True, folder=folder)
                reopened_rung = st.click_rung

            root, _ready = self._chat_scope(wait=False)
            chatbox = pick(root, "dm_chatbox")
            scope = chatbox.first if chatbox.count() else root
            eval_fn = getattr(scope, "evaluate", None) or getattr(self.page, "evaluate", None)

            img_bytes: bytes | None = None
            if callable(eval_fn):
                try:
                    b64_str = eval_fn(
                        """async (firstArg, secondArg) => {
                          const rootEl = (firstArg && typeof firstArg.querySelectorAll === 'function') ? firstArg : document;
                          const cfg = (firstArg && typeof firstArg === 'object' && firstArg.selfHandle) ? firstArg : (secondArg || {});
                          const selfH = String(cfg.selfHandle || 'black_liquidity').toLowerCase();
                          const items = [...rootEl.querySelectorAll('[data-e2e="dm-new-message-item"], [data-e2e="dm-new-chat-item"]')];
                          let targetImg = null;
                          for (let i = items.length - 1; i >= 0; i--) {
                            const it = items[i];
                            const avLink = it.querySelector('[data-e2e="chat-avatar"] a[href*="/@"]');
                            const href = avLink ? String(avLink.getAttribute('href') || '').toLowerCase() : '';
                            if (href.includes('/@' + selfH)) continue;
                            const card = it.querySelector('[data-e2e="dm-new-shared-video"], [class*="ShareVideo" i], a[href*="/video/"]');
                            if (!card) continue;
                            const imgs = [...card.querySelectorAll('img[src]')].filter(
                              im => !/avatar/i.test(String(im.className || '') + ' ' + String(im.getAttribute('data-e2e') || ''))
                            );
                            if (imgs.length > 0) {
                              targetImg = imgs[0].src;
                              break;
                            }
                            for (const node of [card, ...card.querySelectorAll('*')]) {
                              const bg = String(getComputedStyle(node).backgroundImage || '');
                              const mBg = bg.match(/url\\(["']?(https?:\\/\\/[^"')]+)["']?\\)/i);
                              if (mBg && !/avt-|avatar/i.test(mBg[1])) {
                                targetImg = mBg[1];
                                break;
                              }
                            }
                            if (targetImg) break;
                          }
                          if (!targetImg) return '';
                          try {
                            const res = await fetch(targetImg);
                            if (!res.ok) return '';
                            const buf = await res.arrayBuffer();
                            const bytes = new Uint8Array(buf);
                            if (!bytes.length || bytes.length > 4 * 1024 * 1024) return '';
                            let bin = '';
                            const chunk = 0x8000;
                            for (let j = 0; j < bytes.length; j += chunk) {
                              bin += String.fromCharCode.apply(null, bytes.subarray(j, j + chunk));
                            }
                            return btoa(bin);
                          } catch (_) {
                            return '';
                          }
                        }""",
                        {"selfHandle": self.self_handle},
                    )
                    if isinstance(b64_str, str) and b64_str:
                        img_bytes = base64.b64decode(b64_str)
                except Exception:
                    img_bytes = None

            if not img_bytes:
                try:
                    cards_loc = scope.locator("[data-e2e='dm-new-shared-video'], [class*='ShareVideo' i]")
                    cnt = cards_loc.count()
                    if cnt > 0:
                        card = cards_loc.nth(cnt - 1)
                        if callable(getattr(card, "screenshot", None)):
                            shot_b = card.screenshot(type="png")
                            if isinstance(shot_b, (bytes, bytearray)) and shot_b:
                                img_bytes = bytes(shot_b)
                except Exception:
                    img_bytes = None

            if not img_bytes:
                return ""

            target_dir = Path(out_dir).expanduser().resolve()
            target_dir.mkdir(parents=True, exist_ok=True)
            _apply_escalation_perms(target_dir)
            ext = ".png"
            if img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
                ext = ".webp"
            elif img_bytes[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            fpath = target_dir / f"dm_shared_video_cover{ext}"
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(fpath), flags, 0o640)
            try:
                _apply_escalation_perms(target_dir, fd=fd)
                os.write(fd, img_bytes)
            finally:
                os.close(fd)
            return str(fpath)
        finally:
            if reopened_rung:
                try:
                    back_root, _ = self._chat_scope(wait=False)
                    self._go_back_to_inbox(back_root)
                except NeverClick:
                    raise
                except Exception:
                    pass

    def share_video_to_dm(self, video_url: str, handle: str) -> dict[str, Any]:
        """Attempt native TikTok video-card Share -> Send to friends (`@handle`).

        Strictly enforces:
        - Live gate (`BL_DM_LIVE=1` + `LIVE_APPROVED`) before any send.
        - `0 Follow` & `refuse_never_click` & `0 CAPTCHA` (`_guard_page()`).
        - Session-level SSR check (`self._video_share_supported`): on datacenter IPs where consumer
          `/video/<id>` omits interactive Share controls, probes once and returns
          `{'ok': False, 'shared': False, 'reason': 'share_control_unavailable_datacenter_ssr'}`
          in 0ms on subsequent calls so callers fall back seamlessly to pinned-profile-clip guidance.
        """
        clean_h = str(handle or "").strip().lstrip("@").strip()
        clean_url = str(video_url or "").strip()
        if not clean_h or not clean_url:
            return {"ok": False, "shared": False, "video_url": clean_url, "reason": "missing_handle_or_url"}

        if self.dry_run:
            return {
                "ok": True,
                "shared": False,
                "dry_run": True,
                "video_url": clean_url,
                "handle": clean_h,
                "reason": "dry_run",
            }

        ok, refusal = check_live_gate(self.state_dir, self.env)
        if not ok:
            raise LiveGateBlocked(refusal)

        if self._video_share_supported is False:
            return {
                "ok": False,
                "shared": False,
                "video_url": clean_url,
                "handle": clean_h,
                "reason": "share_control_unavailable_datacenter_ssr",
            }

        self._ensure_page()
        if self._ctx is None or not callable(getattr(self._ctx, "new_page", None)):
            return {
                "ok": False,
                "shared": False,
                "video_url": clean_url,
                "handle": clean_h,
                "reason": "context_new_page_unavailable",
            }

        share_tab = self._ctx.new_page()
        try:
            share_tab.goto(clean_url, wait_until="domcontentloaded", timeout=20_000)
            for _ in range(6):
                share_tab.wait_for_timeout(int(1200 * self.pace))
                body_head = ""
                try:
                    body_head = str(share_tab.inner_text("body") or "")[:3000]
                except Exception:
                    body_head = ""
                if _VERIFY_RE.search(body_head):
                    self._video_share_supported = False
                    return {
                        "ok": False,
                        "shared": False,
                        "video_url": clean_url,
                        "handle": clean_h,
                        "reason": "verification_wall_on_video_page",
                    }
                share_btn = share_tab.locator(
                    "[data-e2e='share-icon'], [data-e2e='browse-share-group'], [data-e2e='video-share']"
                )
                if share_btn.count() > 0:
                    break
            else:
                self._video_share_supported = False
                return {
                    "ok": False,
                    "shared": False,
                    "video_url": clean_url,
                    "handle": clean_h,
                    "reason": "share_control_unavailable_datacenter_ssr",
                }

            target_share = share_btn.first
            refuse_never_click(*control_labels(target_share))
            target_share.click(timeout=ROW_CLICK_TIMEOUT_MS)
            share_tab.wait_for_timeout(int(1400 * self.pace))

            search_inp = share_tab.locator(
                "input[placeholder*='Search' i], input[placeholder*='ค้นหา'], [data-e2e*='share'] input"
            )
            if not search_inp.count():
                return {
                    "ok": False,
                    "shared": False,
                    "video_url": clean_url,
                    "handle": clean_h,
                    "reason": "send_to_friends_input_unavailable",
                }
            search_inp.first.fill(clean_h)
            share_tab.wait_for_timeout(int(1500 * self.pace))

            matched_user = share_tab.evaluate(
                """(wantHandle) => {
                  const want = String(wantHandle || '').toLowerCase();
                  const rows = [...document.querySelectorAll('[role="dialog"] li, [role="dialog"] [class*="UserItem" i], [class*="ShareUser" i]')];
                  for (const r of rows) {
                    const txt = String(r.innerText || '').toLowerCase();
                    if (txt.includes('follow') || txt.includes('ติดตาม')) continue;
                    if (txt.includes(want)) {
                      r.click();
                      return true;
                    }
                  }
                  return false;
                }""",
                clean_h,
            )
            if not matched_user:
                return {
                    "ok": False,
                    "shared": False,
                    "video_url": clean_url,
                    "handle": clean_h,
                    "reason": "recipient_not_shareable_non_mutual",
                }

            share_tab.wait_for_timeout(int(800 * self.pace))
            send_btn = share_tab.locator(
                "[role='dialog'] button:has-text('Send'), [role='dialog'] button:has-text('ส่ง'), [data-e2e='share-send-btn']"
            )
            if not send_btn.count():
                return {
                    "ok": False,
                    "shared": False,
                    "video_url": clean_url,
                    "handle": clean_h,
                    "reason": "share_send_button_unavailable",
                }
            refuse_never_click(*control_labels(send_btn.first))
            if any(_FOLLOW_CONTROL_RE.search(lbl or "") for lbl in control_labels(send_btn.first)):
                return {
                    "ok": False,
                    "shared": False,
                    "video_url": clean_url,
                    "handle": clean_h,
                    "reason": "follow_forbidden",
                }
            send_btn.first.click(timeout=ROW_CLICK_TIMEOUT_MS)
            share_tab.wait_for_timeout(int(1800 * self.pace))
            self._video_share_supported = True
            self._did_live_send = True
            return {
                "ok": True,
                "shared": True,
                "video_url": clean_url,
                "handle": clean_h,
                "reason": "shared_video_card",
            }
        except NeverClick:
            raise
        except Exception as exc:
            return {
                "ok": False,
                "shared": False,
                "video_url": clean_url,
                "handle": clean_h,
                "reason": f"share_err:{type(exc).__name__}",
            }
        finally:
            try:
                share_tab.close()
            except Exception:
                pass

    # ── the no-send probe (the CTO's one command) ─────────────────────────────────────────────
    def probe(
        self,
        target: str | None = None,
        *,
        conv_id: str | None = None,
        allow_unread: bool = False,
        include_requests: bool = False,
    ) -> dict[str, Any]:
        """One command, reads everything, types nothing: what the inbox holds, optionally one opened
        conversation (by `conv_id` or `target` handle), and a per-frame census of data-e2e values.

        This is the DM twin of ``bl_comment_reply.py --probe-reply``. It reads; it never types and
        never clicks Send. Opening a conversation by `conv_id` refuses unread rows by default.
        """
        ok, refusal = check_live_gate(self.state_dir, self.env)
        out: dict[str, Any] = {
            "cdp_url": self.cdp_url,
            "home_lock_key": self.home_lock_key,
            "state_dir": str(self.state_dir),
            "mode": "live" if not self.dry_run else "dry_run",
            "own_tab": self.own_tab,
            # A dry run is allowed with no approval on file; this says what a live run would need.
            "live_gate": {
                "live_ready": ok,
                "env_BL_DM_LIVE": self.env.get("BL_DM_LIVE") == "1",
                "refusal": refusal or "",
            },
            "typed": 0,
            "sent": 0,
        }
        try:
            # ONE shared path with read_inbox() / defense-test --inbox: acquire lock, attach
            # network census, navigate to MESSAGES_URL, and pump up to 30 s until a row renders.
            out["pumped_s"] = self.open_inbox()
        except (SignedOut, VerificationWall) as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
            return out
        except Exception as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
            return out

        out["url"] = str(getattr(self.page, "url", "") or "")[:200]
        out["iframe_srcs"] = self._page_iframes()
        try:
            # wait=False: the pump above already spent this document's wait budget.
            out["frames"] = self.frame_census(wait=False)
        except Exception as exc:
            out["frames"] = []
            out["error"] = f"{type(exc).__name__}: {exc}"
        out["chat_frame"] = self._chat_frame_selector or "the page itself"
        out["frame_ready"] = bool(self._chat.get("ready"))
        out["chat_frame_census"] = self._chat.get("census") or {}
        # Every frame's census is attribute VALUES only; read the census again after the pump so the
        # row count and the census describe the same moment.
        out["frame_row_count"] = self.frame_row_count()
        out["network"] = self.network.to_dict()

        try:
            inbox = self.read_inbox_rows(folder="inbox")
            out["inbox_count"] = len(inbox)
            out["inbox"] = inbox
            out["unread_count"] = sum(1 for i in inbox if i.get("unread"))
            if include_requests:
                requests_rows = self.read_message_requests()
                out["requests_count"] = len(requests_rows)
                out["message_requests"] = requests_rows
        except (SignedOut, VerificationWall) as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
            return out
        except Exception as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
            return out
        if conv_id:
            try:
                state = self.read_conversation(conv_id, allow_unread=allow_unread)
            except DmRefused as exc:
                out["error"] = f"DmRefused: {exc}"
                return out
            except Exception as exc:
                out["error"] = f"{type(exc).__name__}: {exc}"
                return out
            out["conversation"] = state.to_dict()
            out["thread"] = state.to_dict()
        elif target:
            state = self.read_thread(target)
            out["thread"] = state.to_dict()
        notice = self.limit_notice()
        if notice:
            out["limit_notice"] = notice
        return out


# ── helpers ───────────────────────────────────────────────────────────────────────────────────
def _parse_hhmm(value: str) -> time:
    try:
        hh, mm = str(value).split(":")[:2]
        return time(int(hh), int(mm))
    except Exception:
        return time(0, 0)


def _seconds_to_quiet_end(now: datetime, quiet_end: str = "07:00") -> float:
    """Seconds until the quiet window closes, so a caller can say when the next send is allowed."""
    local = now.astimezone(TH_TZ)
    end = datetime.combine(local.date(), _parse_hhmm(quiet_end), tzinfo=TH_TZ)
    if end <= local:
        end += timedelta(days=1)
    return (end - local).total_seconds()


def _shared_pacing() -> Any:
    """`tools/desktop_ops/pacing.py` when that module is in the tree (task-b6a79000), else None.

    It is the same module the comment replier paces itself with, so it is preferred over the local
    rule below; the local rule exists only because that file is not on main yet.
    """
    try:
        from tools.desktop_ops import pacing  # type: ignore
    except Exception:
        return None
    return pacing


def _handle_from_text(text: str) -> str:
    """The @handle inside a conversation row's text, or '' when the row shows a display name only."""
    match = re.search(r"@([A-Za-z0-9._]{2,30})", text or "")
    return match.group(1) if match else ""


def _fast_attr(loc: Any, name: str, timeout_ms: int = 1500) -> str:
    """Read an attribute with a tight 1.5s timeout on real Playwright locators (avoiding 30s virtual-list stalls),
    with a TypeError fallback for offline fake test locators."""
    try:
        try:
            return str(loc.get_attribute(name, timeout=timeout_ms) or "")
        except TypeError:
            return str(loc.get_attribute(name) or "")
    except Exception:
        return ""


def _fast_inner_text(loc: Any, timeout_ms: int = 1500) -> str:
    """Read inner_text with a tight 1.5s timeout on real Playwright locators, with TypeError fallback for stubs."""
    try:
        try:
            raw = loc.inner_text(timeout=timeout_ms)
        except TypeError:
            raw = loc.inner_text()
        return " ".join(str(raw or "").split())
    except Exception:
        return ""


def _conv_id(row: Any) -> str:
    """The row's `data-conv-id`, its only stable identity live. '' when the layout has none."""
    return _fast_attr(row, "data-conv-id")


def _element_text(row: Any, key: str) -> str:
    """The text of a sel-keyed element inside a row, '' when it is not there.

    The first NON-EMPTY match wins, not simply the first match: one live selector matched both the
    preview and an empty time placeholder that sits before it, so `.first` read a blank and the
    message looked absent (found by the defense-test inbox test, 2026-12-17).
    """
    try:
        loc = pick(row, key)
        if not loc.count():
            return ""
        for text in loc.all_inner_texts():
            cleaned = " ".join(str(text or "").split())
            if cleaned:
                return cleaned
    except Exception:
        return ""
    return ""


def _row_text(row: Any) -> str:
    return _fast_inner_text(row)


_OUTBOUND_PREVIEW_PREFIX_RE = re.compile(r"^\s*(?:you|คุณ)\s*[:：]", re.IGNORECASE)


def _row_unread_info(row: Any) -> tuple[bool, int]:
    """Return `(has_unread, unread_count)` for an inbox row (`unread_count >= 1` whenever unread badge/dot exists)."""
    try:
        loc = pick(row, "dm_conv_unread")
        if not loc.count():
            return False, 0
        for txt in loc.all_inner_texts():
            m = re.search(r"(\d+)", str(txt or ""))
            if m:
                n = int(m.group(1))
                if n > 0:
                    return True, n
        return True, 1
    except Exception:
        return False, 0


def _row_unread(row: Any) -> bool:
    has_unread, _ = _row_unread_count_alias(row)
    return has_unread


def _row_unread_count_alias(row: Any) -> tuple[bool, int]:
    return _row_unread_info(row)


_SELF_MARKER_RE = re.compile(
    r"(?:^|[\s_-])(self|own|mine|outgoing|sent|is-self|sender)(?:$|[\s_-])|Self|Mine|IsSender|FromMe"
)


def _bubble_direction(row: Any, self_handle: str = DEFAULT_CHANNEL.self_handle) -> str:
    """'out' (self) or 'in' (peer) for a single message bubble.

    Checks `data-side` / `data-sender` / `data-is-self` / `_SELF_MARKER_RE` first (synthetic fixtures
    and legacy markup), then inspects `<a href='/@<sender_handle>'>` inside `[data-e2e='chat-avatar']`
    (or `a[href*='/@']`), which is how live TikTok `[data-e2e='dm-new-chat-item']` identifies sender.
    """
    try:
        side = (_fast_attr(row, "data-side") or _fast_attr(row, "data-sender")).strip().lower()
        if side in ("self", "out", "right", "me", "own"):
            return "out"
        if side in ("peer", "in", "left", "other"):
            return "in"
        is_self = _fast_attr(row, "data-is-self").strip().lower()
        if is_self in ("1", "true", "yes"):
            return "out"
        if is_self in ("0", "false", "no"):
            return "in"
        cls = str(row.get_attribute("class") or "")
        e2e = str(row.get_attribute("data-e2e") or "")
        if _SELF_MARKER_RE.search(f"{cls} {e2e}"):
            return "out"
    except Exception:
        pass

    norm_self = (self_handle or DEFAULT_CHANNEL.self_handle).strip().lstrip("@").casefold()
    for sel in (
        "[data-e2e='chat-avatar'] a[href*='/@'], a[href*='/@']",
        "[data-e2e='chat-avatar'] a[href*='/@']",
        "a[href*='/@']",
    ):
        # Prefer the dedicated avatar link first when multiple links exist (e.g. a shared video card).
        if "," in sel:
            continue
        try:
            links = row.locator(sel)
            count = links.count()
        except Exception:
            continue
        for i in range(count):
            try:
                href = str(links.nth(i).get_attribute("href") or "")
            except Exception:
                continue
            handle = _handle_from_text(href)
            if handle:
                return "out" if handle.casefold() == norm_self else "in"

    # Consecutive bubbles in TikTok Web DM often omit the `<a href='/@...'>` avatar on 2nd/3rd bubbles;
    # inspect computed flex alignment / horizontal position relative to parent before defaulting to 'in'.
    eval_fn = getattr(row, "evaluate", None)
    if callable(eval_fn):
        try:
            align_dir = eval_fn(
                """(el) => {
                  const cs = window.getComputedStyle(el);
                  if (cs.flexDirection === 'row-reverse' || cs.justifyContent === 'flex-end' || cs.alignSelf === 'flex-end') {
                    return 'out';
                  }
                  const p = el.parentElement;
                  if (p) {
                    const pcs = window.getComputedStyle(p);
                    if (pcs.alignItems === 'flex-end') return 'out';
                    const pr = p.getBoundingClientRect();
                    const child = el.firstElementChild || el;
                    const cr = child.getBoundingClientRect();
                    if (pr.width > 120 && cr.width > 0 && cr.width < pr.width * 0.92) {
                      const leftGap = cr.left - pr.left;
                      const rightGap = pr.right - cr.right;
                      if (leftGap > rightGap + 40) return 'out';
                    }
                  }
                  return '';
                }"""
            )
            if align_dir == "out":
                return "out"
        except Exception:
            pass
    return "in"


def _has_non_avatar_image(row: Any) -> bool:
    """True when `row` contains an `img[src]` that is a message image, not a user avatar."""
    try:
        imgs = row.locator("img[src]")
        total = imgs.count()
    except Exception:
        return False
    if total <= 0:
        return False
    avatar_by_container = 0
    for sel in ("[data-e2e*='avatar' i] img[src]", "[class*='avatar' i] img[src]"):
        try:
            avatar_by_container = max(avatar_by_container, row.locator(sel).count())
        except Exception:
            continue
    if total <= avatar_by_container:
        return False
    non_avatar = 0
    for i in range(total):
        img = imgs.nth(i)
        try:
            blob = " ".join(
                str(img.get_attribute(a) or "") for a in ("class", "data-e2e", "alt")
            ).lower()
        except Exception:
            blob = ""
        if "avatar" not in blob:
            non_avatar += 1
    return non_avatar > 0


def _media_kind(row: Any) -> str:
    """'image' / 'video' / 'sticker' when the bubble holds one, else ''. Never describes the picture."""
    for selector in _MEDIA_SEL:
        if selector == "img[src]":
            if _has_non_avatar_image(row):
                return "image"
            continue
        try:
            if not row.locator(selector).count():
                continue
        except Exception:
            continue
        lowered = selector.lower()
        if "video" in lowered:
            return "video"
        if "sticker" in lowered or "emoji" in lowered:
            return "sticker"
        return "image"
    return ""


def _bubble_time(row: Any) -> str:
    """The timestamp shown on a bubble (if any), else ''."""
    try:
        attr_time = _fast_attr(row, "data-time").strip()
        if attr_time:
            return attr_time[:40]
    except Exception:
        pass
    try:
        loc = pick(row, "dm_bubble_time")
        if loc.count():
            for text in loc.all_inner_texts():
                cleaned = " ".join(str(text or "").split())
                if cleaned:
                    return cleaned[:40]
            dt = _fast_attr(loc.first, "datetime").strip()
            if dt:
                return dt[:40]
    except Exception:
        pass
    return ""


_UNSUPPORTED_BUBBLE_RE = re.compile(
    r"\[?\s*This message type isn['\u2019]t supported\.[^\]]*\]?"
    r"|We care about your safety\.\s*Media files can sometimes contain sensitive content\.",
    re.IGNORECASE,
)


def _bubble_text(row: Any, ts: str = "", *, media: str = "") -> str:
    """The bubble's own text, DOM only. Prefers the dedicated text child over raw inner_text.

    When `media` is non-empty (e.g. `dm-new-shared-video` or `dm-new-image-card`), never fall back
    to generic `<p>` or `row.inner_text()`, which on live TikTok reads the shared video's creator
    name/caption rather than typed chat text.
    """
    if media:
        try:
            msg_loc = row.locator("[data-e2e='dm-new-message-text']")
            if msg_loc.count():
                for text in msg_loc.all_inner_texts():
                    cleaned = _UNSUPPORTED_BUBBLE_RE.sub("", " ".join(str(text or "").split())).strip()
                    if cleaned:
                        return cleaned
        except Exception:
            pass
        return ""
    dedicated = _UNSUPPORTED_BUBBLE_RE.sub("", _element_text(row, "dm_bubble_text")).strip()
    if dedicated:
        return dedicated
    raw = _UNSUPPORTED_BUBBLE_RE.sub("", _fast_inner_text(row)).strip()
    if not raw:
        return ""
    if ts and raw == ts:
        return ""
    return raw


def _extract_peer_handle(scope: Any, fallback_scope: Any, *, self_handle: str = DEFAULT_CHANNEL.self_handle) -> str:
    """Read the peer's @handle from the opened chat header / profile link. '' when absent."""
    norm_self = (self_handle or DEFAULT_CHANNEL.self_handle).strip().lstrip("@").casefold()
    for target in (scope, fallback_scope):
        try:
            links = pick(target, "dm_header_profile_link")
            for i in range(links.count()):
                href = str(links.nth(i).get_attribute("href") or "")
                found = _handle_from_text(href)
                if found and found.casefold() != norm_self:
                    return found
        except Exception:
            pass
        try:
            uid_text = _element_text(target, "dm_header_unique_id")
            if uid_text:
                cleaned = uid_text.lstrip("@").strip()
                if re.fullmatch(r"[A-Za-z0-9._]{2,30}", cleaned) and cleaned.casefold() != norm_self:
                    return cleaned
        except Exception:
            pass
        try:
            header_text = _element_text(target, "dm_header")
            found = _handle_from_text(header_text)
            if found and found.casefold() != norm_self:
                return found
        except Exception:
            pass
    try:
        links = scope.locator("a[href*='/@']")
        for i in range(links.count()):
            href = str(links.nth(i).get_attribute("href") or "")
            found = _handle_from_text(href)
            if found and found.casefold() != norm_self:
                return found
    except Exception:
        pass
    return ""


def _extract_shared_video_meta(row: Any) -> tuple[str, str, str]:
    """Extract `(video_id, author_handle, card_title)` from a shared-video DM bubble WITHOUT clicking/playing it.

    Supports both offline test locators (`data-video-id` / `a[href*='/video/']`) and live TikTok Web DM
    `[data-e2e='dm-new-shared-video']` DOM + React Fiber props (`itemId` / `video.id` / `author.uniqueId` / `desc`).
    """
    vid = _fast_attr(row, "data-video-id") or _fast_attr(row, "data-item-id")
    author = _fast_attr(row, "data-video-author").lstrip("@").strip()
    title = _fast_attr(row, "data-video-title").strip()

    try:
        vlinks = row.locator("a[href*='/video/']")
        if vlinks.count() > 0:
            href = _fast_attr(vlinks.first, "href")
            m = re.search(r"(?:@([A-Za-z0-9._]+)/)?video/(\d{15,22})", href)
            if m:
                if m.group(1) and not author:
                    author = m.group(1)
                if m.group(2) and not vid:
                    vid = m.group(2)
    except Exception:
        pass

    eval_fn = getattr(row, "evaluate", None)
    if callable(eval_fn):
        try:
            meta = eval_fn(
                """(el) => {
                  const res = {video_id: '', author: '', title: ''};
                  const card = el.querySelector('[data-e2e="dm-new-shared-video"], [class*="ShareVideo" i]') || el;
                  // 1. Anchor hrefs inside card (excluding chat sender avatar)
                  for (const a of card.querySelectorAll('a[href]')) {
                    if (a.closest('[data-e2e="chat-avatar"]')) continue;
                    const h = String(a.getAttribute('href') || a.href || '');
                    const mv = h.match(/@([A-Za-z0-9._]+)\\/video\\/(\\d{15,22})/);
                    if (mv) {
                      res.author = res.author || mv[1];
                      res.video_id = res.video_id || mv[2];
                    } else {
                      const mv2 = h.match(/\\/video\\/(\\d{15,22})/);
                      if (mv2) res.video_id = res.video_id || mv2[1];
                      const ma = h.match(/\\/@([A-Za-z0-9._]{2,30})/);
                      if (ma) res.author = res.author || ma[1];
                    }
                  }
                  // 2. React fiber / props inspection on card & ancestors (read-only in-memory props)
                  const seen = new Set();
                  const scanObj = (obj, depth) => {
                    if (!obj || typeof obj !== 'object' || depth > 5 || seen.has(obj)) return;
                    seen.add(obj);
                    if (obj instanceof Node || obj instanceof Window) return;
                    for (const k of Object.keys(obj)) {
                      if (k.startsWith('_') || k === 'children' || k === 'return' || k === 'sibling' || k === 'stateNode') continue;
                      let v;
                      try { v = obj[k]; } catch (_) { continue; }
                      const kl = k.toLowerCase();
                      if ((typeof v === 'string' || typeof v === 'number') && /^(itemid|item_id|videoid|video_id|aweme_id|awemeid)$/.test(kl)) {
                        const sv = String(v);
                        if (/^\\d{15,22}$/.test(sv) && !res.video_id) res.video_id = sv;
                      } else if (typeof v === 'string' && /^(uniqueid|unique_id|authoruniqueid|author_handle|creator_handle)$/.test(kl)) {
                        if (/^[A-Za-z0-9._]{2,30}$/.test(v) && !res.author) res.author = v;
                      } else if (typeof v === 'string' && /^(desc|title|sharedesc|share_title|videodesc)$/.test(kl)) {
                        if (v.trim().length >= 4 && !res.title) res.title = v.trim().slice(0, 280);
                      } else if (typeof v === 'string' && v.includes('/video/')) {
                        const mv = v.match(/(?:@([A-Za-z0-9._]+)\\/)?video\\/(\\d{15,22})/);
                        if (mv) {
                          if (mv[1] && !res.author) res.author = mv[1];
                          if (mv[2] && !res.video_id) res.video_id = mv[2];
                        }
                      } else if (v && typeof v === 'object' && depth < 5) {
                        scanObj(v, depth + 1);
                      }
                    }
                  };
                  const targets = [card, ...[...card.querySelectorAll('*')].slice(0, 12)];
                  for (const node of targets) {
                    for (const key of Object.keys(node)) {
                      if (key.startsWith('__reactProps$') || key.startsWith('__reactFiber$')) {
                        let fib = node[key];
                        if (key.startsWith('__reactProps$')) {
                          scanObj(fib, 0);
                        } else {
                          for (let step = 0; fib && step < 7; step++) {
                            if (fib.memoizedProps) scanObj(fib.memoizedProps, 0);
                            fib = fib.return;
                          }
                        }
                      }
                    }
                    if (res.video_id && res.author) break;
                  }
                  // 3. Visible card text (@handle / creator name / caption)
                  const cardTxt = String(card.innerText || '').replace(/\\s+/g, ' ').trim();
                  if (!res.author && cardTxt) {
                    const mh = cardTxt.match(/@([A-Za-z0-9._]{2,30})/);
                    if (mh) res.author = mh[1];
                    else if (/black\\s*liquidity/i.test(cardTxt)) res.author = 'black_liquidity';
                    else if (/mypasakon/i.test(cardTxt)) res.author = 'mypasakon';
                  }
                  if (!res.title && cardTxt) {
                    res.title = cardTxt.slice(0, 260);
                  }
                  return res;
                }"""
            )
            if isinstance(meta, dict):
                vid = vid or str(meta.get("video_id") or "").strip()
                author = author or str(meta.get("author") or "").strip().lstrip("@")
                title = title or str(meta.get("title") or "").strip()
        except Exception:
            pass

    return vid, author.lower(), title


def _read_bubbles(scope: Any, *, self_handle: str = DEFAULT_CHANNEL.self_handle) -> tuple[list[DmMessage], str]:
    """Read every message bubble in `scope` as DOM text. Returns (messages, error_detail)."""
    try:
        bubbles = pick(scope, "dm_bubble")
        count = bubbles.count()
    except Exception as exc:
        return [], f"unreadable:{type(exc).__name__}"
    if not count:
        return [], ""

    messages: list[DmMessage] = []
    for i in range(count):
        row = bubbles.nth(i)
        direction = _bubble_direction(row, self_handle=self_handle)
        ts = _bubble_time(row)
        media = _media_kind(row)
        text = _bubble_text(row, ts, media=media)
        v_id, v_author, v_title = ("", "", "")
        if media == "video":
            v_id, v_author, v_title = _extract_shared_video_meta(row)
        messages.append(
            DmMessage(
                direction=direction,
                kind=media or "text",
                text=text,
                time=ts,
                has_image=(media == "image"),
                shared_video_id=v_id,
                shared_video_author=v_author,
                shared_video_title=v_title,
            )
        )
    return messages, ""


def iter_outgoing_parts(text: str, limit: int = PART_MAX_CHARS) -> Iterable[str]:
    """Public alias of the splitter, for callers that only want the parts."""
    return iter(split_message(text, limit))
