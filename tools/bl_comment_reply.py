#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BLACK LIQUIDITY TikTok comment auto-reply (CEO order 2026-12-15; task-b6a79000).

The CEO's split: comments are handled by computer use (a zero-model script drives the
signed-in Browser Home, the way MoonieX-LineAutomation drives LINE); chat / DM goes through the
official TikTok API only. Plan: SomPong docs/plans/2026-12-15-tiktok-comment-reply.md. Design and
evidence: docs/design/bl-comment-reply.md and docs/design/desktop-ops.md.

    python3 tools/bl_comment_reply.py --dry-run --clip-title "โบรกสายมืด กินเงิน 2 ต่อ" [--no-model]
    python3 tools/bl_comment_reply.py --dry-run --from-json comments.json --no-model
    python3 tools/bl_comment_reply.py --live ...        # OFF: needs three keys, see check_live_gate()

Dry run (the default) reads the comments (read-only), classifies each as keyword / general /
skipped (a skip always carries a reason; "already answered" is one: our account already
replied under it, by hand or by the bot) and proposes the replies. It never posts, likes or
sends. Live mode replies and likes through Playwright over CDP and is NOT to be run until the CEO
approves the dry-run card.

Rules the code keeps (plan "Guards", CEO 2026-12-15):
  * keywords load from the COO registry file, never from code; Inbox blocks load from the CMO
    file and appear ONLY in the Inbox column, never in a public comment;
  * the public comment only invites the commenter to the Inbox; no %, amount, promise, link,
    broker name; Admin MoonieX voice, ครับ, at most one emoji;
  * no two replies alike (exact + 0.85 similarity against the ledger and the live page);
  * never twice: lock per account, ledger "sending" before the click, live recheck after a crash;
  * like only when the live heart is KNOWN to be off (a second click would un-like);
  * first DM (CEO ruling 2026-12-15, added by the CTO addendum; DRY RUN ONLY here): a comment that
    matches a registered keyword or clearly shows interest is marked would_dm and gets a drafted
    first DM; a general, negative, troll or skipped comment never does. One first DM per user,
    ever (ledger UNIQUE key + a read of the live DM thread); the dry run only READS the thread
    state, it never types or sends; live DM has its own gate on top of the live gate;
  * the model (DeepSeek v4.1 flash on OpenRouter) writes the text beforehand; `--max-usd` caps
    the spend; `--no-model` uses templates. The key is read from env or Infisical and never printed.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.desktop_ops import daily_card, pacing, yield_guard  # noqa: E402
from tools.desktop_ops.ledger import (  # noqa: E402
    MIN_NEAR_DUP_CHARS, NEAR_DUPLICATE_RATIO, STATUS_SENDING, STATUS_SENT, STATUS_SKIPPED, STATUS_UNSURE,
    DuplicateTextError, Ledger, LockHeld, account_lock, dm_subject, fingerprint, similarity,
)
from tools.desktop_ops.verify import VerifyFailed, prove  # noqa: E402

ACCOUNT = "black_liquidity"
OUR_HANDLES = frozenset({"black_liquidity", "blackliquidity", "black liquidity"})
DEFAULT_KEYWORDS = Path("/opt/MoonieXHQ/Projects/MoonieX/SomPong/docs/coo/tiktok-keywords.md")
_INBOX_REL = "knowledge/brand-knowledge/brands/black-liquidity/inbox-replies.md"
# The CMO file lands in Agents-Core main (236b1334); a worktree cut earlier does not have it yet,
# so fall back to the live Contabo checkout rather than fail.
DEFAULT_INBOX = ROOT / _INBOX_REL if (ROOT / _INBOX_REL).is_file() else Path("/opt/MoonieXHQ/Agents/Core") / _INBOX_REL
DEFAULT_STATE_DIR = ROOT / "state/bl-comment-reply"
DEFAULT_CDP = "http://127.0.0.1:9282"
DEFAULT_LOCK_KEY = "home:contabo:9282"
STUDIO_COMMENT_URL = "https://www.tiktok.com/tiktokstudio/comment"
MODEL = "deepseek/deepseek-v4.1-flash-1017"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
INFISICAL_PROJECT, INFISICAL_ENV = "MoonieX-Option", "prod"
DEFAULT_MAX_USD = 0.05
# Conservative per-million-token rates used only when OpenRouter does not return usage.cost.
EST_USD_PER_M_IN, EST_USD_PER_M_OUT = 0.30, 1.20
EST_CALL_USD = 0.002  # reserved before every call, so the cap can never be crossed by one call

EXIT_OK, EXIT_ERROR, EXIT_LOCK, EXIT_CAPTCHA, EXIT_SIGNED_OUT, EXIT_LIVE_REFUSED = 0, 1, 2, 3, 4, 5

PUBLIC_MAX_CHARS = 140       # TikTok caps a comment at 150; keep a margin
TH_TZ = pacing.TH_TZ


# ═════════════════════════════════════════════════════════════════════════════════════════
# 1. Thai text: normalise, fuzzy-match
# ═════════════════════════════════════════════════════════════════════════════════════════
_STRIP_MARKS = {"่", "้", "๊", "๋",   # tone marks  ่ ้ ๊ ๋
                "็", "์", "ํ"}              # ็ (maitaikhu) ์ (thanthakhat) ํ
_KEEP_RE = re.compile(r"[a-z0-9ก-ฺเ-ๆ]")
_REPEAT_RE = re.compile(r"(.)\1+")
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF☀-➿⭐❤️‍]")
_URL_RE = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(?:com|net|co|th|me|io|ly|link)\b|line\.me|bit\.ly|t\.me", re.I)


def normalize_th(text: str) -> str:
    """Strip tone marks, punctuation, emoji, spaces and repeated characters, lower-case Latin.
    "คืนสเปรดดดด" and ":คืน สเปรด" and "คืนส่เปรด" all become "คืนสเปรด"."""
    t = unicodedata.normalize("NFKC", text or "").casefold()
    t = "".join(ch for ch in t if ch not in _STRIP_MARKS)
    t = "".join(ch for ch in t if _KEEP_RE.match(ch))
    return _REPEAT_RE.sub(r"\1", t)


def osa_distance(a: str, b: str) -> int:
    """Damerau-Levenshtein (optimal string alignment): a swap of two neighbours costs 1, so
    "เสปรด" vs "สเปรด" is one edit."""
    la, lb = len(a), len(b)
    if not la:
        return lb
    if not lb:
        return la
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


def allowed_edits(kw_len: int) -> int:
    """How many edits a keyword of this normalised length tolerates."""
    if kw_len <= 3:
        return 0
    if kw_len <= 6:
        return 1
    return 2


def fuzzy_contains(text_norm: str, kw_norm: str) -> int | None:
    """Smallest edit distance of `kw_norm` to any window of `text_norm`, or None if over the
    tolerance. Windows run from len-1 to len+1, so a dropped or doubled letter still matches."""
    if not kw_norm or not text_norm:
        return None
    if kw_norm in text_norm:
        return 0
    tol = allowed_edits(len(kw_norm))
    if tol == 0:
        return None
    best: int | None = None
    n = len(kw_norm)
    for size in (n - 1, n, n + 1):
        if size <= 0 or size > len(text_norm):
            continue
        for i in range(0, len(text_norm) - size + 1):
            dist = osa_distance(kw_norm, text_norm[i:i + size])
            if dist <= tol and (best is None or dist < best):
                best = dist
                if best == 1:
                    break
        if best == 1:
            break
    return best


# ═════════════════════════════════════════════════════════════════════════════════════════
# 2. Registries: keywords (COO) and Inbox blocks (CMO). Both are data files, never code.
# ═════════════════════════════════════════════════════════════════════════════════════════
@dataclass(frozen=True)
class Intent:
    name: str
    terms: tuple[str, ...]      # every spelling: main keywords and the variants in parentheses
    status: str

    @property
    def live(self) -> bool:
        return self.status.strip().lower().startswith("live rule")

    @property
    def not_live(self) -> bool:
        return "not live" in self.status.lower()

    @property
    def short(self) -> str:
        return self.name.split("/")[-1].strip().lower()


@dataclass(frozen=True)
class Clip:
    ep: int
    title: str
    posted: str
    keyword: str
    intent: str


@dataclass
class Registry:
    intents: list[Intent] = field(default_factory=list)
    clips: list[Clip] = field(default_factory=list)


def split_keywords(cell: str) -> list[str]:
    """"คืนสเปรด (คืนเสปรด, คืนสเปรต, …), รีเบต, rebate" -> every spelling, ellipsis dropped."""
    out: list[str] = []
    depth, buf, tokens = 0, "", []
    for ch in cell:
        if ch in "(（":
            depth += 1
            buf += ch
        elif ch in ")）":
            depth = max(0, depth - 1)
            buf += ch
        elif ch == "," and depth == 0:
            tokens.append(buf)
            buf = ""
        else:
            buf += ch
    tokens.append(buf)
    for tok in tokens:
        tok = tok.strip()
        if not tok or tok in ("—", "-", "…"):
            continue
        m = re.match(r"^(.*?)\s*[(（](.*)[)）]\s*$", tok)
        if m:
            parts = [m.group(1)] + m.group(2).split(",")
        else:
            parts = [tok]
        for p in parts:
            p = p.strip().strip("\"'")
            if p and p not in ("…", "...", "—") and p not in out:
                out.append(p)
    return out


def _table_rows(lines: list[str]) -> list[list[str]]:
    rows = []
    for ln in lines:
        s = ln.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append(cells)
    return rows


def parse_registry(md: str) -> Registry:
    """Read the COO keyword registry (docs/coo/tiktok-keywords.md): the intents table and the
    clips table. Header rows are skipped by their first cell."""
    reg = Registry()
    section = ""
    block: list[str] = []

    def flush() -> None:
        nonlocal block
        rows = _table_rows(block)
        block = []
        if section == "intents":
            for cells in rows:
                if len(cells) < 5 or cells[0].lower() == "intent":
                    continue
                terms = tuple(split_keywords(cells[1]))
                if terms:
                    reg.intents.append(Intent(cells[0], terms, cells[4]))
        elif section == "clips":
            for cells in rows:
                if len(cells) < 5 or not cells[0].strip().isdigit():
                    continue
                kw = cells[3].split("(")[0].strip()
                kw = "" if kw in ("—", "-") or kw.startswith("—") else kw
                reg.clips.append(Clip(int(cells[0]), cells[1], cells[2], kw, cells[4].split("→")[0].strip()))

    for ln in md.splitlines():
        if ln.startswith("## "):
            flush()
            h = ln.lower()
            section = "intents" if "intents" in h else "clips" if "clips" in h else ""
        elif ln.strip().startswith("|"):
            block.append(ln)
        elif block:
            flush()
    flush()
    return reg


def load_registry(path: Path = DEFAULT_KEYWORDS) -> Registry:
    return parse_registry(Path(path).read_text(encoding="utf-8"))


def _intent_for_clip_intent(reg: Registry, intent_label: str) -> Intent | None:
    for it in reg.intents:
        if it.name == intent_label or it.name.split("/")[-1].strip() == intent_label.split("/")[-1].strip():
            return it
    return None


def match_clip(title: str, reg: Registry) -> Clip | None:
    """Match the clip by its title on @black_liquidity (there are no post ids: clips go out as
    Drafts and the CEO posts them). The registry title's lead (before "(") must appear in the
    page title, or the other way round, after Thai normalisation."""
    t = normalize_th(title)
    if not t:
        return None
    best: Clip | None = None
    for c in reg.clips:
        lead = normalize_th(c.title.split("(")[0])
        if lead and (lead in t or (len(t) >= 6 and t in lead)):
            if best is None or len(lead) > len(normalize_th(best.title.split("(")[0])):
                best = c
    return best


def parse_inbox_blocks(md: str) -> list[dict]:
    """Split inbox-replies.md at "## " headings. A block carries the EP numbers named in its
    heading parentheses, e.g. "## คืนสเปรด (EP72, EP73: rebate)"."""
    blocks: list[dict] = []
    cur: dict | None = None
    for ln in md.splitlines():
        if ln.startswith("## "):
            if cur:
                blocks.append(cur)
            heading = ln[3:].strip()
            eps = [int(x) for x in re.findall(r"EP\s*(\d+)", heading)]
            cur = {"heading": heading, "eps": eps, "lines": []}
        elif cur is not None:
            cur["lines"].append(ln)
    if cur:
        blocks.append(cur)
    for b in blocks:
        b["text"] = "\n".join(b.pop("lines")).strip()
    return blocks


def inbox_block_for(clip: Clip | None, blocks: list[dict]) -> dict | None:
    if clip is None:
        return None
    for b in blocks:
        if clip.ep in b["eps"]:
            return b
    return None


# ═════════════════════════════════════════════════════════════════════════════════════════
# 3. Comments: model, adapter, threads
# ═════════════════════════════════════════════════════════════════════════════════════════
@dataclass
class Comment:
    comment_id: str
    author: str
    text: str
    parent_id: str = ""
    is_ours: bool = False
    liked: bool | None = None          # liked by our account; None = could not read
    reply_count: int = 0
    replies: list["Comment"] = field(default_factory=list)
    replies_loaded: bool = True
    status: str = ""                   # PUBLIC / HIDDEN
    created_at: str = ""
    dm_thread: str = ""                # offline fixtures only: the DM thread state to use in a dry run

    @property
    def creator_replied(self) -> bool:
        return any(r.is_ours for r in self.replies)


def _first(d: dict, keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _handle_of(raw: dict) -> str:
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    h = _first(raw, ("handle", "unique_id", "username", "user_name", "author"))
    if isinstance(h, dict):
        h = _first(h, ("unique_id", "handle", "username"))
    return str(h or user.get("unique_id") or user.get("handle") or user.get("username") or "").lstrip("@")


def _is_ours_raw(raw: dict, our_handles: frozenset[str]) -> bool:
    flag = _first(raw, ("is_ours", "is_creator", "from_creator", "is_author", "author_is_creator", "owner"))
    if isinstance(flag, bool):
        return flag
    handle = _handle_of(raw).casefold()
    return bool(handle) and handle in {h.casefold() for h in our_handles}


def _parent_id(raw: dict) -> str:
    """TikTok writes "0" (or nothing) for a top-level comment."""
    p = str(_first(raw, ("parent_comment_id", "parent_id", "reply_id")) or "").strip()
    return "" if p in ("", "0") else p


def _comment_from_raw(raw: dict, our_handles: frozenset[str]) -> Comment:
    cid = _first(raw, ("comment_id", "cid", "id"))
    if cid is None:
        raise ValueError(f"comment without an id; keys={list(raw)[:12]}")
    liked = _first(raw, ("liked", "liked_by_creator", "is_author_digged", "author_digged", "is_liked"))
    reply_list = _first(raw, ("replies", "reply_comment", "reply_list", "children"))
    replies = [_comment_from_raw(r, our_handles) for r in reply_list] if isinstance(reply_list, list) else []
    count = _first(raw, ("reply_count", "reply_comment_total", "reply_total", "children_count"))
    return Comment(
        comment_id=str(cid),
        author=_handle_of(raw),
        text=str(_first(raw, ("text", "comment_text", "content")) or ""),
        parent_id=_parent_id(raw),
        is_ours=_is_ours_raw(raw, our_handles),
        liked=liked if isinstance(liked, bool) else None,
        reply_count=int(count) if isinstance(count, (int, float, str)) and str(count).isdigit() else len(replies),
        replies=replies,
        replies_loaded=bool(replies) or raw.get("replies_loaded", True) is not False,
        status=str(raw.get("status") or ""),
        created_at=str(_first(raw, ("create_time", "created_at", "posted_at", "time")) or ""),
        dm_thread=str(raw.get("dm_thread") or ""),
    )


def extract_comments(raw: Any, our_handles: frozenset[str] = OUR_HANDLES) -> list[Comment]:
    """Normalise a captured comment list into top-level Comments with their replies attached.

    Accepts a bare list or a dict under comments/items/list/data. Replies may be nested
    (`replies`) or flat (`parent_comment_id`). UNVERIFIED against the live Studio JSON: the
    candidate key lists are the first thing to correct once a real capture exists (same
    convention as tools/bl_tiktok_watch.py)."""
    items = None
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        for k in ("comments", "items", "list", "data", "comment_list"):
            v = raw.get(k)
            if isinstance(v, list):
                items = v
                break
            if isinstance(v, dict):
                inner = extract_comments(v, our_handles)
                if inner:
                    return inner
    if items is None:
        raise ValueError(f"no comment list found; top-level keys="
                         f"{list(raw)[:12] if isinstance(raw, dict) else type(raw).__name__}")
    flat = [_comment_from_raw(i, our_handles) for i in items if isinstance(i, dict)]
    by_id = {c.comment_id: c for c in flat}
    top: list[Comment] = []
    for c in flat:
        parent = by_id.get(c.parent_id) if c.parent_id else None
        if parent is not None:
            parent.replies.append(c)
            parent.replies_loaded = True
        else:
            top.append(c)
    for c in top:
        if c.reply_count > len(c.replies):
            c.replies_loaded = False   # the page said more replies exist than we can see
    return top


# ═════════════════════════════════════════════════════════════════════════════════════════
# 4. Classification
# ═════════════════════════════════════════════════════════════════════════════════════════
ABUSE_RE = re.compile(r"ควย|เหี้ย|สัส|ชาติหมา|ไอ้สัตว์|แม่ง|มึง|ไอ้ห่า|fuck|shit|bitch", re.I)
SCAM_RE = re.compile(r"หลอก|โกง|ต้มตุ๋น|ฉ้อโกง|แชร์ลูกโซ่|มิจ|scam|ponzi", re.I)
POLITICAL_RE = re.compile(r"นายก|รัฐบาล|พรรค|ส\.ส\.|รัฐมนตรี|ทักษิณ|ประยุทธ์|ทรัมป์|trump|biden|ก\.ล\.ต|กลต|ตำรวจ|dsi|ดีเอสไอ", re.I)
SPAM_RE = re.compile(r"ทัก\s*line|แอด\s*line|add\s*line|@[a-z0-9._]{4,}\s*(?:ทัก|แอด|ไลน์|line)|สอนเทรด|ขายคอร์ส|ปั้นพอร์ต|"
                     r"รับ(?:ทำ|เทรด|ลงทุน)|ลงทุนกับ(?:เรา|ผม)|กำไรวันละ", re.I)


# "Clearly shows interest" (CEO ruling 2026-12-15): a short, explicit list kept in code on purpose
# so a general comment can never become a DM by a loose match. Keywords still come from the COO
# registry; this list only covers the interest phrases the registry has no row for (the ruling
# names "สนใจครับ"). A negated phrase never counts.
INTEREST_RE = re.compile(r"สนใจ|ขอรายละเอียด|ขอข้อมูล|อยากรู้เพิ่ม|อยากสมัคร|ขอสมัคร|ทักไปแล้ว|ทักได้ไหม|ขอทราบรายละเอียด|interested", re.I)
NEG_INTEREST_RE = re.compile(r"(?:ไม่|ม่าย|ไม่ค่อย|เลิก|หมด)\s*(?:สนใจ|อยาก)|ไม่ได้สนใจ|not interested|ไม่เอา", re.I)


def shows_interest(text: str) -> str | None:
    """The interest phrase when the comment clearly asks for more; None otherwise."""
    t = unicodedata.normalize("NFKC", text or "")
    if NEG_INTEREST_RE.search(t):
        return None
    m = INTEREST_RE.search(t)
    return m.group(0) if m else None


@dataclass
class Decision:
    comment: Comment
    category: str                 # keyword | general | skipped
    reason: str = ""              # always set for skipped
    intent: str = ""              # intent name for keyword
    term: str = ""                # the registry spelling that matched
    edits: int = 0
    unsure: bool = False          # skipped because a human should look: goes on the daily card
    would_dm: bool = False        # a first DM would be sent to this user (keyword or clear interest)
    dm_reason: str = ""           # why: keyword:<term> | interest:<phrase>


def match_keywords(text: str, intents: list[Intent]) -> tuple[Intent, str, int] | None:
    t = normalize_th(text)
    best: tuple[Intent, str, int] | None = None
    for it in intents:
        for term in it.terms:
            k = normalize_th(term)
            d = fuzzy_contains(t, k)
            if d is not None and (best is None or d < best[2]):
                best = (it, term, d)
                if d == 0:
                    return best
    return best


def intents_in_scope(reg: Registry, clip: Clip | None, approved: frozenset[str], *, live: bool) -> list[Intent]:
    """The clip's own intent first, then every intent that is already live (a commenter who
    writes the rebate keyword under any clip wants the rebate). `not live` never matches.
    In live mode an intent still waiting for the CEO's dry-run OK must be named in `approved`."""
    ordered: list[Intent] = []
    if clip and clip.keyword:
        own = _intent_for_clip_intent(reg, clip.intent)
        if own:
            ordered.append(own)
    for it in reg.intents:
        if it not in ordered and it.live:
            ordered.append(it)
    out = []
    for it in ordered:
        if it.not_live:
            continue
        if live and not it.live and it.short not in approved and it.name not in approved:
            continue
        out.append(it)
    return out


def classify(
    c: Comment,
    *,
    reg: Registry,
    clip: Clip | None,
    ledger: Ledger | None = None,
    account: str = ACCOUNT,
    context: str = "",
    approved: frozenset[str] = frozenset(),
    live: bool = False,
) -> Decision:
    def skip(reason: str, unsure: bool = False) -> Decision:
        return Decision(c, "skipped", reason, unsure=unsure)

    if c.parent_id:
        return skip("sub_reply_not_handled")
    if c.is_ours:
        return skip("own_comment")
    if c.status and c.status.upper() == "HIDDEN":
        return skip("hidden_comment")
    if ledger is not None and ledger.is_settled(account, c.comment_id, "reply"):
        row = ledger.get(account, c.comment_id, "reply") or {}
        return skip(f"already_in_ledger:{row.get('status', '?')}")
    if c.creator_replied:
        return skip("already_answered")                       # by hand or by the bot: we cannot tell, both mean skip
    if not c.replies_loaded and c.reply_count > 0:
        return skip("replies_not_loaded", unsure=True)        # cannot prove nobody answered: fail closed
    if ledger is not None and ledger.replied_to_author(account, context, c.author):
        return skip("same_user_same_clip")
    letters = normalize_th(c.text)
    if not letters:
        return skip("no_text")
    if _URL_RE.search(c.text) or SPAM_RE.search(c.text):
        return skip("spam_or_link")
    if ABUSE_RE.search(c.text):
        return skip("abuse")
    hit = match_keywords(c.text, intents_in_scope(reg, clip, approved, live=False))
    risky = None
    if SCAM_RE.search(c.text):
        risky = "scam_accusation"
    elif POLITICAL_RE.search(c.text):
        risky = "political_or_named_official"
    if risky:
        return skip(risky, unsure=True)
    if hit:
        it, term, edits = hit
        if live and not it.live and it.short not in approved and it.name not in approved:
            return skip(f"intent_not_approved:{it.short}")
        return Decision(c, "keyword", f"matched {term!r} (edits={edits})", intent=it.name, term=term, edits=edits,
                        would_dm=True, dm_reason=f"keyword:{term}")
    phrase = shows_interest(c.text)
    if phrase:
        return Decision(c, "general", "no keyword; clear interest", would_dm=True, dm_reason=f"interest:{phrase}")
    return Decision(c, "general", "no keyword")


# ═════════════════════════════════════════════════════════════════════════════════════════
# 5. Public-reply rules (no money words, no links, no inbox block, voice)
# ═════════════════════════════════════════════════════════════════════════════════════════
# Same alternation as tools/care_runner.HOLD_RE (a money word holds a care draft); a test keeps them equal.
MONEY_RE = re.compile(
    r"โอน|เงิน|ยอด|บาท|ดอลลาร์|\$|฿|รีเบต|rebate|back.?pay|ย้อนหลัง|\bQR\b|คิวอาร์|เลขบัญชี|บัญชีธนาคาร|สลิป"
    r"|คอมมิชชั่น|commission|%|เปอร์เซ็นต์|ถอน|ฝาก|usd|thb",
    re.IGNORECASE,
)
PROMISE_RE = re.compile(r"การันตี|รับประกัน|แน่นอน|ชัวร์|ได้แน่|100\s*%|กำไร|ผลตอบแทน|คืนสเปรด|สเปรด|รีเบท|ส่วนลด|โบนัส", re.I)
BROKER_RE = re.compile(r"\bxm\b|exness|ic\s?markets|pepperstone|\bfbs\b|tickmill|\bhfm\b|vantage|octafx|axi\b|fxtm|โบรกเกอร์ชื่อ", re.I)
BAD_VOICE_RE = re.compile(r"(?<![ก-๙])(?:กู|มึง)(?![ก-๙])|ค่ะ|คะ(?![a-zก-๙])|จ้ะ|นะจ๊ะ|ไอ้")
INBOX_RE = re.compile(r"inbox|อินบ็อกซ์|อินบอกซ์|อินบ๊อกซ์", re.I)
MIN_BLOCK_LINE = 12


def public_text_problems(text: str, *, needs_inbox: bool, blocks: list[dict] | None = None) -> list[str]:
    """Every rule a public comment must pass; empty list = fine."""
    probs: list[str] = []
    t = (text or "").strip()
    if not t:
        return ["empty"]
    if len(t) > PUBLIC_MAX_CHARS:
        probs.append(f"too_long:{len(t)}")
    if _URL_RE.search(t):
        probs.append("link")
    m = MONEY_RE.search(t)
    if m:
        probs.append(f"money_word:{m.group(0)}")
    m = PROMISE_RE.search(t)
    if m:
        probs.append(f"promise_word:{m.group(0)}")
    if re.search(r"\d+\s*(?:%|เปอร์เซ็นต์|บาท|ดอลล)", t):
        probs.append("amount")
    if BROKER_RE.search(t):
        probs.append("broker_name")
    if BAD_VOICE_RE.search(t):
        probs.append("voice")
    if "ครับ" not in t:
        probs.append("missing_khrap")
    if len(_EMOJI_RE.findall(t)) > 1:
        probs.append("too_many_emoji")
    if needs_inbox and not INBOX_RE.search(t):
        probs.append("no_inbox_invite")
    for b in blocks or []:
        for ln in b["text"].splitlines():
            ln = ln.strip()
            if len(ln) >= MIN_BLOCK_LINE and ln in t:
                probs.append("leaks_inbox_block")
                break
    return probs


# ═════════════════════════════════════════════════════════════════════════════════════════
# 6. Writers: templates (--no-model) and DeepSeek v4.1 flash on OpenRouter
# ═════════════════════════════════════════════════════════════════════════════════════════
class BudgetExhausted(RuntimeError):
    pass


@dataclass
class Written:
    text: str
    action: str = "reply"          # reply | skip | unsure
    analysis: str = ""
    writer: str = "template"
    cost_usd: float = 0.0


_OPEN = ("ยินดีครับ", "ได้เลยครับ", "ขอบคุณที่สนใจครับ", "ครับผม", "สนใจเรื่องนี้ใช่ไหมครับ")
_END = ("🙏", "😊", "✅", "")
_BODY_BY_INTENT: dict[str, tuple[str, ...]] = {
    "rebate": ("ทัก inbox มาแจ้งโบรกเกอร์ที่เทรดอยู่ได้เลยนะครับ", "ใช้โบรกไหนอยู่ ทัก inbox แจ้งได้เลยครับ",
               "ทัก inbox มาบอกโบรกที่ใช้อยู่ แล้วทีมงานจะดูให้ครับ", "ส่งข้อความมาที่ inbox แจ้งโบรกที่ใช้ได้เลยครับ"),
    "checklist": ("ทัก inbox มา เดี๋ยวส่งเช็กลิสต์ให้ครับ", "ทักมาที่ inbox ได้เลย ส่งให้ในนั้นครับ",
                  "ส่งข้อความมาที่ inbox แล้วเดี๋ยวส่งให้ครับ"),
    "explainer": ("ทัก inbox มา เดี๋ยวสรุปให้แบบสั้นๆ ครับ", "ทักมาที่ inbox ได้เลย เดี๋ยวอธิบายให้ครับ"),
}
_BODY_DEFAULT = ("ทัก inbox มาได้เลยนะครับ", "ส่งข้อความมาที่ inbox ได้เลยครับ")
_GENERAL = ("ขอบคุณที่แชร์มุมมองนะครับ", "ขอบคุณที่ติดตามและคอมเมนต์ครับ", "ขอบคุณที่เข้ามาแลกเปลี่ยนครับ",
            "รับทราบครับ ขอบคุณที่บอกนะครับ", "ขอบคุณที่ดูคลิปครับ ถ้ามีคำถามเพิ่ม คอมเมนต์ไว้ได้เลยครับ")


class TemplateWriter:
    """No model: combine parts, then let the duplicate guard pick a combination not used lately."""

    name = "template"

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()

    def write(self, kind: str, c: Comment, *, intent: str = "", avoid: list[str] | None = None, **_: Any) -> Written:
        avoid = avoid or []
        short = intent.split("/")[-1].strip().lower()
        for _i in range(40):
            if kind == "keyword":
                body = self.rng.choice(_BODY_BY_INTENT.get(short, _BODY_DEFAULT))
                text = f"{self.rng.choice(_OPEN)} {body} {self.rng.choice(_END)}".strip()
            else:
                text = f"{self.rng.choice(_GENERAL)} {self.rng.choice(_END)}".strip()
            if text not in avoid:
                break
        return Written(text, "reply", f"template:{kind}", "template")


SYSTEM_PROMPT = (
    "คุณคือ Admin MoonieX ผู้ดูแลช่อง TikTok BLACK LIQUIDITY ตอบคอมเมนต์สาธารณะภายใต้คลิปด้วยน้ำเสียงสุภาพ เป็นกันเอง "
    "ลงท้าย ครับ เสมอ ห้ามใช้ กู มึง ห้ามเถียง ห้ามเหน็บ ห้ามประชด\n"
    "กฎเหล็กของคอมเมนต์สาธารณะ: ห้ามพูดตัวเลข เปอร์เซ็นต์ จำนวนเงิน หรือคำสัญญา ห้ามมีลิงก์ ห้ามเอ่ยชื่อโบรกเกอร์ "
    "ห้ามพูดเรื่องเงิน การโอน หรือผลตอบแทน ใช้อีโมจิได้ไม่เกิน 1 ตัว ความยาวไม่เกิน 120 ตัวอักษร\n"
    "ถ้า kind=keyword: ชวนให้ทัก inbox (เขียนคำว่า inbox) และบอกขั้นต่อไปของ intent นั้นแบบสั้นๆ ห้ามใส่เนื้อหาที่อยู่ในกล่อง inbox\n"
    "ถ้า kind=general: ตอบสั้นๆ เป็นกลาง มีเหตุผล เห็นอกเห็นใจถ้าเขาขาดทุน ไม่ขายของ ไม่ชวนทัก inbox\n"
    "ถ้าคอมเมนต์เป็นการด่า ข่าวการเมือง/ตัวบุคคล ข้อกล่าวหา หรือคุณไม่แน่ใจ ให้ action=unsure\n"
    "ห้ามเขียนข้อความซ้ำหรือคล้ายกับรายการ avoid\n"
    'ตอบเป็น JSON บรรทัดเดียวเท่านั้น: {"analysis":"เหตุผลสั้นๆ ภายใน","action":"reply|skip|unsure","reply":"ข้อความ"}'
)


def _http_post_json(url: str, headers: dict[str, str], body: dict, timeout: float = 60.0) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode("utf-8"), headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:       # status only: never echo headers or the request
        raise RuntimeError(f"openrouter http {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"openrouter unreachable: {type(exc).__name__}") from None


class ModelWriter:
    """DeepSeek v4.1 flash on OpenRouter. One call returns {analysis, action, reply}: the model
    reasons about the comment first (analysis), then writes. `max_usd` caps the spend; the
    key lives in memory only and is never logged."""

    name = "deepseek-v4.1-flash"

    def __init__(self, api_key: str, *, max_usd: float = DEFAULT_MAX_USD, model: str = MODEL,
                 transport: Callable[[str, dict, dict], dict] = _http_post_json):
        if not api_key:
            raise ValueError("no api key")
        self._key = api_key
        self.model = model
        self.max_usd = float(max_usd)
        self.spent = 0.0
        self.calls = 0
        self.failures = 0              # consecutive transport failures; 3 in a row stops using the model
        self._transport = transport

    def _cost(self, resp: dict) -> float:
        u = resp.get("usage") or {}
        if u.get("cost") is not None:
            try:
                return float(u["cost"])
            except (TypeError, ValueError):
                pass
        return (float(u.get("prompt_tokens") or 0) * EST_USD_PER_M_IN +
                float(u.get("completion_tokens") or 0) * EST_USD_PER_M_OUT) / 1_000_000 or EST_CALL_USD

    def write(self, kind: str, c: Comment, *, intent: str = "", clip_title: str = "", avoid: list[str] | None = None,
              feedback: str = "", **_: Any) -> Written:
        if self.spent + EST_CALL_USD > self.max_usd:
            raise BudgetExhausted(f"model budget ${self.max_usd:.4f} reached (spent ${self.spent:.5f})")
        if self.failures >= 3:
            raise BudgetExhausted("model failed 3 calls in a row; templates take over")
        user = {"kind": kind, "intent": intent, "clip_title": clip_title, "comment": c.text[:300],
                "avoid": (avoid or [])[-8:]}
        if feedback:
            user["fix_these_problems"] = feedback
        body = {"model": self.model, "temperature": 0.9, "max_tokens": 700, "usage": {"include": True},
                "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]}
        try:
            resp = self._transport(OPENROUTER_URL, {"Authorization": "Bearer " + self._key,
                                                    "Content-Type": "application/json"}, body)
        except RuntimeError:
            self.failures += 1
            raise
        self.failures = 0
        self.calls += 1
        cost = self._cost(resp)
        self.spent += cost
        content = ""
        try:
            content = resp["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            pass
        data = parse_model_json(content)
        if data is None:
            return Written("", "unsure", "model_unparseable", self.name, cost)
        action = str(data.get("action", "reply")).lower()
        action = action if action in ("reply", "skip", "unsure") else "unsure"
        return Written(str(data.get("reply", "")).strip(), action, str(data.get("analysis", ""))[:200], self.name, cost)


def parse_model_json(content: str) -> dict | None:
    s = (content or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    m = re.search(r"\{.*\}", s, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def load_api_key(env: dict | None = None) -> str:
    """OPENROUTER_API_KEY from env only. When it is absent the CLI re-executes itself once under
    `tools/infisical_setup.py run MoonieX-Option prod -- ...`, which injects it into the child's
    env (see maybe_reexec_under_infisical); the value is never read from a file or printed."""
    env = os.environ if env is None else env
    return (env.get("OPENROUTER_API_KEY") or "").strip()


def maybe_reexec_under_infisical(argv: list[str]) -> None:  # pragma: no cover - process replacement
    if os.environ.get("BL_REPLY_REEXEC") == "1":
        return
    os.environ["BL_REPLY_REEXEC"] = "1"
    cmd = [sys.executable, str(ROOT / "tools/infisical_setup.py"), "run", INFISICAL_PROJECT, INFISICAL_ENV, "--",
           sys.executable, str(Path(__file__).resolve()), *argv]
    os.execv(sys.executable, cmd)


# ═════════════════════════════════════════════════════════════════════════════════════════
# 7. Proposal: decision -> reply text (guards applied) + like + Inbox block
# ═════════════════════════════════════════════════════════════════════════════════════════
@dataclass
class Proposal:
    decision: Decision
    reply: str = ""
    like: str = "no"               # yes | already_liked | unknown_state | no
    writer: str = ""
    note: str = ""
    inbox: str = ""                # Inbox/DM column text only
    cost_usd: float = 0.0
    dm_parts: list[str] = field(default_factory=list)   # the drafted first DM (1-2 messages)
    dm_state: str = ""             # DmState.kind from the read-only thread look
    dm_note: str = ""

    @property
    def would_dm(self) -> bool:
        return self.decision.would_dm

    @property
    def category(self) -> str:
        return self.decision.category


def make_reply(
    d: Decision,
    *,
    writer: Any,
    fallback: TemplateWriter,
    ledger: Ledger | None,
    account: str,
    blocks: list[dict],
    clip_title: str,
    live_texts: list[str],
    max_attempts: int = 3,
) -> Written:
    """Write one public reply and run every guard. Returns Written(action='unsure'|'skip', ...)
    when no acceptable text exists; never returns a text that breaks a rule."""
    kind = d.category
    needs_inbox = kind == "keyword"
    avoid = list(live_texts)
    if ledger is not None:
        avoid += [r["text"] for r in _recent_reply_rows(ledger, account)]
    feedback = ""
    spent = 0.0
    use = writer
    w = Written("", "unsure", "no_attempt")
    for attempt in range(max_attempts + 3):
        try:
            w = use.write(kind, d.comment, intent=d.intent, clip_title=clip_title, avoid=avoid, feedback=feedback)
        except (BudgetExhausted, RuntimeError):      # budget gone, key refused, network down: templates carry on
            use = fallback
            w = use.write(kind, d.comment, intent=d.intent, clip_title=clip_title, avoid=avoid)
        spent += w.cost_usd
        w.cost_usd = spent
        if w.analysis == "model_unparseable":        # a broken answer is not the model's judgement "unsure"
            use = fallback
            continue
        if w.action != "reply":
            return w
        probs = public_text_problems(w.text, needs_inbox=needs_inbox, blocks=blocks)
        if not probs:
            probs = _duplicate_problems(w.text, ledger, account, avoid)
        if not probs:
            return w
        avoid.append(w.text)
        feedback = "; ".join(probs)
        if use is writer and attempt >= max_attempts - 1:
            use = fallback            # the model had its tries; templates next
    return Written("", "unsure", "no_acceptable_text:" + feedback, w.writer, spent)


def _recent_reply_rows(ledger: Ledger, account: str) -> list[dict]:
    return [r for r in ledger.rows_by_status(account, STATUS_SENT) + ledger.rows_by_status(account, STATUS_SENDING)
            if r["kind"] == "reply" and r["text"]]


def _duplicate_problems(text: str, ledger: Ledger | None, account: str, seen: list[str]) -> list[str]:
    """Exact + 0.85-similarity guard against the ledger (14 days) and every text seen this run or live."""
    if ledger is not None:
        try:
            ledger.assert_text_unique(account, text, extra_recent=seen)
        except DuplicateTextError as exc:
            return [f"duplicate:{exc}"]
        return []
    n1, s1 = fingerprint(text)
    for a in seen:
        n2, s2 = fingerprint(a)
        if s1 == s2 or (len(n1) >= MIN_NEAR_DUP_CHARS and len(n2) >= MIN_NEAR_DUP_CHARS
                        and similarity(n1, n2) >= NEAR_DUPLICATE_RATIO):
            return ["duplicate"]
    return []


def propose(
    decisions: list[Decision],
    *,
    writer: Any,
    ledger: Ledger | None,
    account: str,
    blocks: list[dict],
    clip: Clip | None,
    clip_title: str,
    rng: random.Random | None = None,
) -> list[Proposal]:
    fallback = TemplateWriter(rng)
    live_texts = [r.text for d in decisions for r in d.comment.replies if r.is_ours]
    out: list[Proposal] = []
    block = inbox_block_for(clip, blocks)
    for d in decisions:
        if d.category == "skipped":
            out.append(Proposal(d, note=d.reason))
            continue
        w = make_reply(d, writer=writer, fallback=fallback, ledger=ledger, account=account, blocks=blocks,
                       clip_title=clip_title, live_texts=live_texts)
        if w.action != "reply" or not w.text:
            reason = "model_unsure" if w.action == "unsure" else "model_skip"
            dd = Decision(d.comment, "skipped", f"{reason}: {w.analysis}".strip(": "), unsure=(w.action != "skip"))
            out.append(Proposal(dd, writer=w.writer, note=w.analysis, cost_usd=w.cost_usd))
            continue
        live_texts.append(w.text)       # later proposals in this run must differ from this one too
        if d.comment.liked is True:
            like = "already_liked"
        elif d.comment.liked is False:
            like = "yes"
        else:
            like = "unknown_state"
        inbox = ""
        if d.category == "keyword":
            first = next((ln.strip() for ln in block_body(block).splitlines() if ln.strip()), "")
            if block and first:
                inbox = f"{block['heading']}: {first}"[:140]
            elif block:
                inbox = f"{block['heading']}: ask which broker and roughly how many lots a month"[:140]
            else:
                inbox = f"{d.intent}: COO flow (ask which broker and roughly how many lots a month)"
        prop = Proposal(d, w.text, like, w.writer, w.analysis, inbox, w.cost_usd)
        if d.would_dm:
            parts = draft_first_dm(d, clip, block, rng=rng)
            probs = dm_text_problems(parts)
            if probs:
                d.would_dm, prop.dm_note = False, "dm_draft_rejected: " + "; ".join(probs)
            else:
                prop.dm_parts = parts
        out.append(prop)
    return out


# ═════════════════════════════════════════════════════════════════════════════════════════
# 7b. First DM (CEO ruling 2026-12-15; CTO addendum). DRY RUN here: draft + read thread state only.
# ═════════════════════════════════════════════════════════════════════════════════════════
# A comment that matches a registered keyword or clearly shows interest may be sent ONE first DM,
# the Inbox block for its clip plus the one rebate question (COO rule 2). Never to a general,
# negative, troll, spam, already-answered or skipped comment. Zero model: the DM text is built from
# the CMO block and fixed lines, so a model can never widen who gets a DM or what it says.
DM_MAX_CHARS = 600      # per message. UNVERIFIED TikTok limit; the longest CMO block + opener is ~540
DM_MAX_PARTS = 2        # the 10-messages-in-48h discipline from the COO rules: never spend more
DM_OPENERS = ("ขอบคุณที่สนใจนะครับ", "สวัสดีครับ ขอบคุณที่คอมเมนต์ไว้นะครับ", "ยินดีครับ ขอบคุณที่ติดตามนะครับ",
              "สวัสดีครับ Admin MoonieX ครับ ขอบคุณที่สนใจนะครับ")
REBATE_QUESTION = "ตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ และเทรดประมาณกี่ lot ต่อเดือนครับ แจ้งมาได้เลย เดี๋ยวทีมงานดูให้ครับ"
_BLOCK_META_RE = re.compile(r"^\s*(promise|owner|coo's|note)\b", re.I)
DM_STATES = ("none_found", "thread_exists", "blocked", "unreadable", "not_read")


@dataclass(frozen=True)
class DmState:
    """What the DM thread with one user looks like. READ ONLY: nothing is typed to learn it."""
    kind: str          # one of DM_STATES
    detail: str = ""


class DmRefused(RuntimeError):
    """send_dm stopped BEFORE sending anything (thread already exists, user blocks DMs)."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}".strip(": "))
        self.kind, self.detail = kind, detail


def block_body(block: dict | None) -> str:
    """The sendable part of an Inbox block: its internal note paragraphs ("Promise: ...",
    "COO's rebate flow ...") are for staff and are dropped."""
    if not block:
        return ""
    paras = [x.strip() for x in re.split(r"\n\s*\n", block["text"]) if x.strip()]
    return "\n\n".join(x for x in paras if not _BLOCK_META_RE.match(x))


def _intent_short(d: "Decision", clip: Clip | None) -> str:
    name = d.intent or (clip.intent if clip else "")
    return name.split("/")[-1].strip().lower()


def draft_first_dm(d: "Decision", clip: Clip | None, block: dict | None, *, rng: random.Random | None = None) -> list[str]:
    """One or two messages. rebate (or no block body): opener + the one rebate question.
    Block intents: opener + the block, then the rebate question as its own second message when
    the pair does not fit in one."""
    r = rng or random.Random()
    opener = r.choice(DM_OPENERS)
    body = block_body(block)
    if _intent_short(d, clip) == "rebate" or not body:
        return [f"{opener}\n{REBATE_QUESTION}"]
    first = f"{opener}\n\n{body}"
    one = f"{first}\n\n{REBATE_QUESTION}"
    return [one] if len(one) <= DM_MAX_CHARS else [first, REBATE_QUESTION]


def dm_text_problems(parts: list[str]) -> list[str]:
    """Rules for a first DM. The block is CMO-approved so money words inside it are allowed;
    what is never allowed: a link, a broker's name, a bad voice, >1 emoji, no ครับ at all,
    an over-long message, or more than DM_MAX_PARTS messages."""
    probs: list[str] = []
    if not parts or not all((x or "").strip() for x in parts):
        return ["empty"]
    if len(parts) > DM_MAX_PARTS:
        probs.append(f"too_many_messages:{len(parts)}")
    for i, t in enumerate(parts, 1):
        if len(t) > DM_MAX_CHARS:
            probs.append(f"too_long:{i}:{len(t)}")
        if _URL_RE.search(t):
            probs.append(f"link:{i}")
        if BROKER_RE.search(t):
            probs.append(f"broker_name:{i}")
        if BAD_VOICE_RE.search(t):
            probs.append(f"voice:{i}")
        if len(_EMOJI_RE.findall(t)) > 1:
            probs.append(f"too_many_emoji:{i}")
    if not any("ครับ" in t for t in parts):
        probs.append("missing_khrap")
    return probs


def apply_dm_state(
    props: list["Proposal"],
    probe: Callable[[str], DmState] | None,
    ledger: Ledger | None,
    account: str,
) -> None:
    """Final say on would_dm, in place: one first DM per user EVER (ledger), one per user per run,
    and the live thread must be empty and open. Anything unproven fails closed to would_dm=False."""
    seen: set[str] = set()
    for p in props:
        d = p.decision
        if not d.would_dm:
            continue
        if not p.dm_parts:
            d.would_dm, p.dm_note = False, p.dm_note or "no_dm_draft"
            continue
        handle = (d.comment.author or "").strip().lstrip("@")
        key = dm_subject(handle)
        if not handle:
            d.would_dm, p.dm_note = False, "no_handle"
            continue
        if key in seen:
            d.would_dm, p.dm_note = False, "same_user_already_in_this_run"
            continue
        row = ledger.get(account, key, "dm") if ledger is not None else None
        if row and row["status"] in ("sending", "sent", "skipped", "unsure"):
            d.would_dm, p.dm_note = False, f"already_in_dm_ledger:{row['status']}"
            continue
        st = probe(handle) if probe is not None else DmState("not_read", "offline: thread not read")
        p.dm_state = st.kind
        if st.kind == "thread_exists":
            d.would_dm, p.dm_note = False, "dm_thread_exists (first DM is never sent into a thread)"
        elif st.kind == "blocked":
            d.would_dm, p.dm_note = False, f"dm_settings_block {st.detail}".strip()
        elif st.kind == "unreadable":
            d.would_dm, p.dm_note = False, f"dm_thread_unreadable {st.detail}".strip()
        else:
            seen.add(key)               # not_read (offline) stays would_dm: live re-reads the thread before sending


# ═════════════════════════════════════════════════════════════════════════════════════════
# 8. Dry-run report
# ═════════════════════════════════════════════════════════════════════════════════════════
def _cell(s: str, n: int = 70) -> str:
    s = " ".join((s or "").split()).replace("|", "/")
    return s if len(s) <= n else s[: n - 1] + "…"


def _dm_cell(p: "Proposal") -> str:
    d = p.decision
    if p.would_dm:
        state = "NOT READ (offline; live reads it first)" if p.dm_state in ("", "not_read") else p.dm_state
        return _cell(f"YES {d.dm_reason}; thread: {state}" + (f"; {p.dm_note}" if p.dm_note else ""), 110)
    return _cell("no" + (f": {p.dm_note}" if p.dm_note else (f" ({d.reason})" if p.category == "skipped" else " (not interested)")), 90)


def render_dryrun_md(props: list[Proposal], *, clip_title: str, clip: Clip | None, source: str,
                     writer_name: str, spent: float, header_note: str = "") -> str:
    counts = {"keyword": 0, "general": 0, "skipped": 0}
    unsure = 0
    dm_yes = sum(1 for p in props if p.would_dm)
    dm_states: dict[str, int] = {}
    for p in props:
        if p.would_dm:
            dm_states[p.dm_state or "?"] = dm_states.get(p.dm_state or "?", 0) + 1
    skip_reasons: dict[str, int] = {}
    for p in props:
        counts[p.category] += 1
        if p.category == "skipped":
            key = p.decision.reason.split(":")[0].split(" ")[0]
            skip_reasons[key] = skip_reasons.get(key, 0) + 1
            unsure += 1 if p.decision.unsure else 0
    lines = [
        f"# Dry run: {clip_title or '(clip not named)'}",
        "",
        header_note.strip(),
        "",
        f"- source of comments: {source}",
        f"- clip in registry: {('EP%d, intent %s, keyword %s' % (clip.ep, clip.intent, clip.keyword)) if clip else 'no match (general rules + live intents only)'}",
        f"- comments: {len(props)} = keyword {counts['keyword']} + general {counts['general']} + skipped {counts['skipped']}"
        f" (of which unsure, for the daily card: {unsure})",
        f"- skip reasons: {', '.join(f'{k} {v}' for k, v in sorted(skip_reasons.items())) or 'none'}",
        f"- would DM (first DM by script, CEO ruling 15 Dec; needs his own tap): {dm_yes}"
        f" (thread state: {', '.join(f'{k} {v}' for k, v in sorted(dm_states.items())) or 'n/a'})",
        f"- writer: {writer_name}; model spend this run: ${spent:.5f}",
        "- NOTHING was posted, liked or sent, and nothing was typed. The DM thread was only READ (or not read at all, shown in the DM column).",
        "- The public reply only invites to the Inbox. The first-DM draft carries the Inbox block; the DM text is built without a model.",
        "",
        "| # | commenter | comment | class | why | proposed public reply | like | would DM | first DM draft |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for i, p in enumerate(props, 1):
        c = p.decision.comment
        why = p.decision.reason if p.category == "skipped" else (f"{p.decision.intent}; {p.decision.reason}" if p.category == "keyword" else p.note or p.decision.reason)
        lines.append("| " + " | ".join([
            str(i), _cell(c.author, 24), _cell(c.text, 70),
            p.category + (" (unsure)" if p.decision.unsure else ""), _cell(why, 70),
            _cell(p.reply, 90) or "—", p.like if p.reply else "—", _dm_cell(p),
            _cell(" ⏎ ".join(p.dm_parts), 150) if p.would_dm else "—",
        ]) + " |")
    return "\n".join(lines) + "\n"


def proposals_to_json(props: list[Proposal]) -> list[dict]:
    return [{"comment_id": p.decision.comment.comment_id, "author": p.decision.comment.author,
             "text": p.decision.comment.text, "category": p.category, "reason": p.decision.reason,
             "unsure": p.decision.unsure, "intent": p.decision.intent, "reply": p.reply, "like": p.like,
             "writer": p.writer, "inbox": p.inbox, "would_dm": p.would_dm, "dm_reason": p.decision.dm_reason,
             "dm_state": p.dm_state, "dm_note": p.dm_note, "dm_parts": p.dm_parts} for p in props]


# ═════════════════════════════════════════════════════════════════════════════════════════
# 9. Live engine (driver-agnostic: tests drive it with a fake driver)
# ═════════════════════════════════════════════════════════════════════════════════════════
class Driver(Protocol):
    def read_thread(self, comment_id: str) -> Comment | None: ...
    def is_liked(self, comment_id: str) -> bool | None: ...
    def post_reply(self, comment_id: str, text: str) -> None: ...
    def click_like(self, comment_id: str) -> None: ...
    def page_changed_under_us(self) -> bool: ...
    # --- first DM (live only; the dry run calls read_dm_state and nothing else here) ---
    def read_dm_state(self, handle: str) -> DmState: ...
    def send_dm(self, handle: str, parts: list[str]) -> None: ...      # raises DmRefused BEFORE sending
    def dm_sent_visible(self, handle: str, text: str) -> bool | None: ...
    def limit_notice(self) -> str | None: ...                          # a TikTok limit / warning on screen


@dataclass
class LiveResult:
    replied: int = 0
    liked: int = 0
    skipped: int = 0
    unsure: int = 0
    stopped: str = ""
    log: list[str] = field(default_factory=list)
    dm_sent: int = 0
    dm_skipped: int = 0
    limit_notice: str = ""
    limit_card: dict | None = None     # built here, never sent here: a C-level / PH raises it


def recheck_after_crash(driver: Driver, row: dict) -> bool | None:
    """live_check for Ledger.recover: re-read the page, never trust the row."""
    if row["kind"] == "reply":
        th = driver.read_thread(row["subject"])
        if th is None:
            return None                                    # page not readable: cannot tell
        norm = normalize_th(row["text"])
        if any(r.is_ours and normalize_th(r.text) == norm for r in th.replies):
            return True                                    # it went out
        return False if th.replies_loaded else None        # absent only if every reply was visible
    if row["kind"] == "like":
        return driver.is_liked(row["subject"])             # True / False / None straight from the heart
    if row["kind"] == "dm":                                # subject is "user:<handle>"; the text is a JSON list of parts
        try:
            parts = json.loads(row["text"] or "[]")
        except ValueError:
            parts = [row["text"]]
        first = parts[0] if parts and isinstance(parts[0], str) else ""
        return driver.dm_sent_visible(row["author"], first) if row["author"] and first else None
    return None


def run_live(
    props: list[Proposal],
    driver: Driver,
    ledger: Ledger,
    *,
    account: str = ACCOUNT,
    context: str = "",
    cfg: pacing.PaceConfig = pacing.PaceConfig(),
    state_dir: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], datetime] = lambda: datetime.now(TH_TZ),
    rng: random.Random | None = None,
    idle_fn: Callable[[], float] = yield_guard.idle_seconds,
    running_fn: Callable[[], set[str]] = yield_guard.running_process_names,
    max_actions: int | None = None,
    dm_enabled: bool = False,
) -> LiveResult:
    """Act on the proposals. Every guard runs before every action; one failed verification stops
    the whole run (a circuit breaker: never push on after a doubt). Caller holds the account lock.

    `dm_enabled` is the CEO's separate tap for first DMs (check_live_dm_gate); without it a
    would_dm proposal is only ever a dry-run column. A TikTok limit or warning on screen stops the
    run for the rest of the Thai day and builds ONE card (the caller raises it)."""
    res = LiveResult()
    r = rng or random.Random()
    prev_gap: float | None = None
    today = now_fn().date().isoformat()
    why = ledger.stopped_for(account, today)
    if why:                                               # a limit or warning earlier today: nothing runs
        res.stopped = f"stopped_for_day: {why}"
        return res

    def limit_stop() -> bool:
        note = driver.limit_notice()
        if not note:
            return False
        day = now_fn().date()
        ledger.stop_for_day(account, day.isoformat(), note)
        res.limit_notice = note
        res.limit_card = daily_card.build_limit_card(account=account, day=day, what=note)
        res.stopped = "tiktok_limit_notice"
        return True

    def guard() -> str:
        try:
            yield_guard.ensure_human_absent(idle_fn=idle_fn)
            yield_guard.ensure_clear(state_dir, running_fn=running_fn)
        except (yield_guard.HumanActiveError, yield_guard.BlockingProcessError) as exc:
            return type(exc).__name__
        if driver.page_changed_under_us():
            return "page_changed_under_us"                # someone else is driving this browser: yield
        return ""

    def first_dm(p: Proposal) -> bool:
        """One first DM. Returns False when the whole run must stop."""
        c = p.decision.comment
        handle = c.author.strip().lstrip("@")
        subj = dm_subject(handle)
        now = now_fn()
        if ledger.is_settled(account, subj, "dm"):        # ever: one first DM per user for the life of the account
            res.dm_skipped += 1
            return True
        cap = pacing.check_caps(
            hour_count=ledger.count_since(account, "dm", now - timedelta(hours=1)),
            day_count=ledger.count_since(account, "dm", now - timedelta(hours=24)),
            kind="dm", cfg=cfg, now=now, last_action_at=ledger.last_action_at(account, ("dm",)),
            min_gap_s=cfg.gap_min_s)
        if not cap.allowed:                               # not recorded: this user may get the DM on a later run
            res.log.append(f"{handle}: dm not sent now ({cap.reason})")
            res.dm_skipped += 1
            return True
        st = driver.read_dm_state(handle)                 # read the live thread BEFORE anything is typed
        if st.kind == "thread_exists":
            ledger.record_skip(account, subj, "dm_thread_exists", author=handle, context=context, kind="dm")
        elif st.kind == "blocked":
            ledger.record_skip(account, subj, f"dm_settings_block {st.detail}".strip(), author=handle,
                               context=context, kind="dm")
            res.log.append(f"{handle}: DM settings block us (logged, skipped)")
        elif st.kind != "none_found":                     # unreadable / not_read: cannot prove the thread is empty
            ledger.record_skip(account, subj, "dm_thread_unreadable", author=handle, context=context,
                               status=STATUS_UNSURE, kind="dm")
            res.unsure += 1
        if st.kind != "none_found":
            res.dm_skipped += 1
            return True
        if not ledger.begin(account, subj, "dm", text=json.dumps(p.dm_parts, ensure_ascii=False), author=handle,
                            context=context):
            res.dm_skipped += 1
            return True
        sleep(pacing.typing_pause_sec(sum(len(x) for x in p.dm_parts), rng=r))
        try:
            driver.send_dm(handle, p.dm_parts)
        except DmRefused as exc:                          # the driver's own deep read: nothing was sent
            ledger.mark(account, subj, "dm", STATUS_SKIPPED, f"{exc.kind} {exc.detail}".strip()[:200])
            res.dm_skipped += 1
            return True
        except Exception as exc:                          # we cannot tell whether it went out: never retry blind
            ledger.mark(account, subj, "dm", STATUS_UNSURE, f"send_failed:{type(exc).__name__}")
            res.unsure += 1
            res.stopped = "verify_failed"
            res.log.append(f"{handle}: dm {type(exc).__name__}")
            return False
        try:
            prove(lambda: all(driver.dm_sent_visible(handle, part) is True for part in p.dm_parts),
                  what=f"first DM to {handle}", sleep=sleep)
        except Exception as exc:
            ledger.mark(account, subj, "dm", STATUS_UNSURE, f"verify_failed:{type(exc).__name__}")
            res.unsure += 1
            res.stopped = "verify_failed"
            res.log.append(f"{handle}: dm {type(exc).__name__}")
            return False
        ledger.mark(account, subj, "dm", STATUS_SENT, "verified")
        res.dm_sent += 1
        return not limit_stop()

    # 1. a crashed run left rows at "sending": ask the LIVE page, never re-send blindly
    rec = ledger.recover(account, lambda row: recheck_after_crash(driver, row))
    if any(rec.values()):
        res.log.append(f"recovered {rec}")
    if limit_stop():
        return res
    acted = 0
    for p in props:
        c = p.decision.comment
        if p.category == "skipped" or not p.reply:
            if p.category == "skipped":
                ledger.record_skip(account, c.comment_id, p.decision.reason, author=c.author, context=context,
                                   status=STATUS_UNSURE if p.decision.unsure else "skipped")
                res.skipped += 1
                res.unsure += 1 if p.decision.unsure else 0
            continue
        if max_actions is not None and acted >= max_actions:
            res.stopped = "max_actions"
            break
        stop = guard()
        if stop:
            res.stopped = stop
            break
        now = now_fn()
        hour_n = ledger.count_since(account, "reply", now - timedelta(hours=1))
        day_n = ledger.count_since(account, "reply", now - timedelta(hours=24))
        dec = pacing.check_caps(hour_count=hour_n, day_count=day_n, kind="reply", cfg=cfg, now=now)
        if not dec.allowed:
            res.stopped = dec.reason
            break
        # 2. live recheck: has anyone (hand or bot, any host) already answered under this comment?
        thread = driver.read_thread(c.comment_id)
        if thread is None or (not thread.replies_loaded and thread.reply_count > 0):
            ledger.record_skip(account, c.comment_id, "thread_unreadable", author=c.author, context=context,
                               status=STATUS_UNSURE)
            res.unsure += 1
            continue
        if thread.creator_replied:
            ledger.record_skip(account, c.comment_id, "already_answered_live", author=c.author, context=context)
            res.skipped += 1
            continue
        live_texts = [x.text for x in thread.replies if x.is_ours]
        try:
            ledger.assert_text_unique(account, p.reply, extra_recent=live_texts)
        except DuplicateTextError:
            ledger.record_skip(account, c.comment_id, "duplicate_text", author=c.author, context=context,
                               status=STATUS_UNSURE)
            res.unsure += 1
            continue
        # 3. write-ahead: "sending" is committed BEFORE the click
        if not ledger.begin(account, c.comment_id, "reply", text=p.reply, author=c.author, context=context):
            res.skipped += 1
            continue
        sleep(pacing.typing_pause_sec(len(p.reply), rng=r))
        try:
            driver.post_reply(c.comment_id, p.reply)
            prove(lambda: _our_reply_visible(driver, c.comment_id, p.reply), what=f"reply under {c.comment_id}",
                  sleep=sleep)
        except Exception as exc:                         # any doubt: stay at 'sending'->unsure, stop the run
            ledger.mark(account, c.comment_id, "reply", STATUS_UNSURE, f"verify_failed:{type(exc).__name__}")
            res.unsure += 1
            res.stopped = "verify_failed"
            res.log.append(f"{c.comment_id}: {type(exc).__name__}")
            break
        ledger.mark(account, c.comment_id, "reply", STATUS_SENT, "verified")
        res.replied += 1
        acted += 1
        if limit_stop():
            break
        # 4. like: only when the heart is KNOWN to be off (a second click would un-like)
        if p.like == "yes":
            state = driver.is_liked(c.comment_id)
            like_ok = pacing.check_caps(
                hour_count=ledger.count_since(account, "like", now_fn() - timedelta(hours=1)),
                day_count=ledger.count_since(account, "like", now_fn() - timedelta(hours=24)),
                kind="like", cfg=cfg, now=now_fn()).allowed
            if state is False and like_ok and ledger.begin(account, c.comment_id, "like", author=c.author,
                                                           context=context):
                try:
                    driver.click_like(c.comment_id)
                    prove(lambda: driver.is_liked(c.comment_id) is True, what=f"like on {c.comment_id}", sleep=sleep)
                    ledger.mark(account, c.comment_id, "like", STATUS_SENT, "verified")
                    res.liked += 1
                except Exception as exc:
                    ledger.mark(account, c.comment_id, "like", STATUS_UNSURE, f"verify_failed:{type(exc).__name__}")
                    res.unsure += 1
                    res.stopped = "verify_failed"
                    break
                if limit_stop():
                    break
            elif state is None:
                res.log.append(f"{c.comment_id}: like skipped, heart state unreadable")
        # 5. first DM: only with the CEO's separate tap, only to a user we just answered, only if proven empty
        if dm_enabled and p.would_dm and p.dm_parts:
            prev_gap = pacing.inter_action_gap_sec(cfg, prev_gap_sec=prev_gap, rng=r)
            sleep(prev_gap)
            stop = guard()
            if stop:
                res.stopped = stop
                break
            if not first_dm(p):
                break
            acted += 1
        prev_gap = pacing.inter_action_gap_sec(cfg, prev_gap_sec=prev_gap, rng=r)
        sleep(prev_gap)
    return res


def _our_reply_visible(driver: Driver, comment_id: str, text: str) -> bool:
    th = driver.read_thread(comment_id)
    if th is None:
        return False
    norm = normalize_th(text)
    return any(x.is_ours and normalize_th(x.text) == norm for x in th.replies)


def check_live_dm_gate(state_dir: Path, env: dict | None = None) -> str | None:
    """First DMs by script reverse the CEO's earlier "chat through the API only", so they have a
    gate of their own on top of check_live_gate: --live-dm, env BL_COMMENT_REPLY_DM_LIVE=1 and a
    file <state>/LIVE_DM_APPROVED holding the id of HIS separate tap (Q-...). Refusal text or None."""
    env = os.environ if env is None else env
    if env.get("BL_COMMENT_REPLY_DM_LIVE") != "1":
        return "BL_COMMENT_REPLY_DM_LIVE=1 is not set"
    f = Path(state_dir) / "LIVE_DM_APPROVED"
    try:
        qid = f.read_text(encoding="utf-8").strip()
    except OSError:
        return f"{f} is missing (it holds the id of the CEO's own tap on the first-DM card)"
    if not re.fullmatch(r"Q-[A-Za-z0-9-]{6,}", qid):
        return f"{f} must hold a Q-... approval id"
    return None


def check_live_gate(state_dir: Path, env: dict | None = None) -> str | None:
    """Live mode needs three keys: --live, env BL_COMMENT_REPLY_LIVE=1, and a file
    <state>/LIVE_APPROVED holding the CEO's approval id (Q-...). Returns the refusal, or None."""
    env = os.environ if env is None else env
    if env.get("BL_COMMENT_REPLY_LIVE") != "1":
        return "BL_COMMENT_REPLY_LIVE=1 is not set"
    f = Path(state_dir) / "LIVE_APPROVED"
    try:
        qid = f.read_text(encoding="utf-8").strip()
    except OSError:
        return f"{f} is missing (it holds the CEO's approval id after the dry-run card)"
    if not re.fullmatch(r"Q-[A-Za-z0-9-]{6,}", qid):
        return f"{f} must hold a Q-... approval id"
    return None


# ═════════════════════════════════════════════════════════════════════════════════════════
# 10. Browser Home driver (Playwright over CDP). UNVERIFIED against the live Studio DOM.
# ═════════════════════════════════════════════════════════════════════════════════════════
# Every selector lives in SEL so the first human-run dry-run can correct them in one place
# (same convention as tools/bl_tiktok_watch.py's BLTikTokBrowser and tools/flow_shoot.py).
SEL = {
    "row": "[data-e2e='comment-item'], [class*='CommentItem'], [class*='comment-item']",
    "row_text": "[data-e2e='comment-text'], [class*='CommentText'], [class*='comment-text']",
    "row_author": "[data-e2e='comment-username'], [class*='UserName'], [class*='username']",
    "reply_btn": "[data-e2e='comment-reply'], button:has-text('Reply'), button:has-text('ตอบกลับ')",
    "like_btn": "[data-e2e='comment-like'], [aria-label*='like' i], [aria-label*='ถูกใจ']",
    "composer": "textarea, [contenteditable='true']",
    "send_btn": "button:has-text('Send'), button:has-text('Post'), button:has-text('ส่ง'), button:has-text('โพสต์')",
    "expand_replies": "button:has-text('View replies'), button:has-text('ดูการตอบกลับ'), [data-e2e='view-more-replies']",
    "row_profile_link": "a[href*='/@']",
    # --- first DM (all UNVERIFIED; the dry run only reads dm_conv_row) ---
    "dm_conv_row": "[data-e2e='chat-list-item'], [class*='ConversationItem'], [class*='conversation-item']",
    "profile_message_btn": "[data-e2e='message-button'], button:has-text('Message'), button:has-text('ข้อความ')",
    "dm_bubble": "[data-e2e='chat-item'], [class*='ChatItem'], [class*='message-item']",
    "dm_bubble_ours": "[data-e2e='chat-item'][class*='self'], [class*='ChatItem'][class*='Self'], [class*='message-item'][class*='self']",
    "dm_composer": "[data-e2e='chat-input'] [contenteditable='true'], [contenteditable='true']",
    "dm_send": "[data-e2e='chat-send'], button[aria-label*='send' i], button:has-text('ส่ง')",
    "dm_closed_notice": "[class*='cannot-send'], [class*='CannotSend'], [data-e2e='chat-disabled']",
    "notice": "[role='alert'], [role='dialog'], [class*='toast' i], [class*='Toast']",
}
MESSAGES_URL = "https://www.tiktok.com/messages"
PROFILE_URL = "https://www.tiktok.com/@{handle}"
_LIMIT_MARKERS = ("too fast", "too many", "too frequent", "temporarily", "restricted", "try again later",
                  "unusual activity", "violat", "community guidelines", "warning", "action blocked",
                  "เร็วเกินไป", "บ่อยเกินไป", "ชั่วคราว", "ถูกจำกัด", "ลองอีกครั้งในภายหลัง", "คำเตือน", "ละเมิด",
                  "แนวทางชุมชน", "ขออภัย")
_DM_OPEN_OK_RE = re.compile(r"^\s*(message|messages|ข้อความ|ส่งข้อความ)\s*$", re.I)
_VERIFICATION_MARKERS = ("verify to continue", "captcha", "ยืนยันตัวตน", "security check", "slide to verify",
                         "เลื่อนเพื่อยืนยัน", "unusual activity", "confirm it's you", "drag the slider")
_EXPAND_OK_RE = re.compile(r"^\s*(view|show|see|ดู|แสดง)", re.I)
_NAV_CLICK_FORBIDDEN = re.compile(r"reply|like|send|post|delete|pin|hide|ตอบกลับ|ถูกใจ|ส่ง|โพสต์|ลบ|ปักหมุด|ซ่อน", re.I)


class VerificationWall(RuntimeError):
    """Captcha or verification wall. Stop at once; never solve one."""


class SignedOut(RuntimeError):
    """The Browser Home is on /login or not authenticated. Stop; never open a login."""


def is_login_url(url: str) -> bool:
    try:
        path = (urlsplit(url or "").path or "").lower()
    except ValueError:
        return "/login" in (url or "").lower()
    return path == "/login" or path.startswith("/login/") or "/login" in path.split("/")


def has_verification_marker(text: str) -> bool:
    body = (text or "").lower()
    return any(m in body for m in _VERIFICATION_MARKERS)


def has_limit_marker(text: str) -> bool:
    """A TikTok limit or warning notice (not a captcha: that is has_verification_marker)."""
    body = (text or "").lower()
    return any(m in body for m in _LIMIT_MARKERS)


class StudioDriver:  # pragma: no cover - needs a live signed-in Browser Home; NOT run in this task
    """Read comments (dry-run) or act on them (live) in TikTok Studio through Playwright over CDP.

    Read paths use no write controls. `click_nav` refuses any element whose text names a write
    action, so a dry run cannot reply, like or send even by mistake."""

    def __init__(self, cdp_url: str = DEFAULT_CDP, *, our_handles: frozenset[str] = OUR_HANDLES,
                 rng: random.Random | None = None):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(cdp_url)
        ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        self.page = ctx.pages[0] if ctx.pages else ctx.new_page()
        self.our_handles = our_handles
        self.rng = rng or random.Random()
        self._expected_url = ""
        self._clip_title = ""
        self._comments_path = ""
        self._dm_names: str | None = None      # casefolded text of the conversation list, read once
        self._open_dm = ""                     # handle of the thread currently open in the page

    def close(self) -> None:
        try:
            self._pw.stop()
        except Exception:
            pass

    def _guard_page(self) -> None:
        if is_login_url(self.page.url):
            raise SignedOut(f"Browser Home is on a login page ({urlsplit(self.page.url).path})")
        if has_verification_marker(self.page.inner_text("body")[:4000]):
            raise VerificationWall("captcha or verification wall shown")

    def open_comments(self, clip_title: str) -> None:
        self.page.goto(STUDIO_COMMENT_URL, wait_until="domcontentloaded")
        self.page.wait_for_timeout(int(self.rng.uniform(3500, 5200)))
        self._guard_page()
        self._expected_url = self.page.url
        self._clip_title = clip_title
        if clip_title:
            self._select_video(clip_title)
        self._comments_path = urlsplit(self.page.url).path

    def click_nav(self, locator: Any, *, expand: bool = False) -> None:
        """A read-path click. A normal navigation click must not name a write action; an
        `expand` click (open a reply thread) must start with view/show/see/ดู/แสดง."""
        label = (locator.inner_text() or locator.get_attribute("aria-label") or "")[:80]
        if expand:
            if not _EXPAND_OK_RE.search(label):
                raise RuntimeError(f"refusing to expand: {label!r} is not a view/show control")
        elif _NAV_CLICK_FORBIDDEN.search(label):
            raise RuntimeError(f"refusing to click a write control while navigating: {label!r}")
        locator.click()

    def _select_video(self, clip_title: str) -> None:
        item = self.page.get_by_text(clip_title.split("(")[0].strip(), exact=False).first
        if item.count():
            self.click_nav(item)
            self.page.wait_for_timeout(2500)
            self._guard_page()

    def list_comments(self) -> list[Comment]:
        for b in self.page.locator(SEL["expand_replies"]).all()[:40]:   # open reply threads so "already answered" is provable
            try:
                self.click_nav(b, expand=True)
                self.page.wait_for_timeout(int(self.rng.uniform(700, 1500)))
            except Exception:
                break
        rows = self.page.locator(SEL["row"]).all()
        raw = []
        for i, row in enumerate(rows):
            raw.append({
                "comment_id": row.get_attribute("data-comment-id") or row.get_attribute("id") or f"row{i}",
                "unique_id": self._row_handle(row),
                "text": (row.locator(SEL["row_text"]).first.inner_text() if row.locator(SEL["row_text"]).count() else ""),
                "liked": (row.locator(SEL["like_btn"]).first.get_attribute("aria-pressed") == "true"
                          if row.locator(SEL["like_btn"]).count() else None),
            })
        return extract_comments(raw, self.our_handles)

    @staticmethod
    def _row_handle(row) -> str:
        """The @handle from the commenter's profile link when the row has one (the displayed name
        is not unique); otherwise the displayed name. UNVERIFIED against the live Studio DOM."""
        link = row.locator(SEL["row_profile_link"])
        if link.count():
            m = re.search(r"/@([^/?#]+)", link.first.get_attribute("href") or "")
            if m:
                return m.group(1)
        return row.locator(SEL["row_author"]).first.inner_text() if row.locator(SEL["row_author"]).count() else ""

    def _back_to_comments(self) -> None:
        """A DM step navigates away; every comment action starts back on the comments page (our own navigation)."""
        if self._comments_path and urlsplit(self.page.url).path != self._comments_path:
            self.open_comments(self._clip_title)
            self._open_dm = ""

    def _row(self, comment_id: str):
        return self.page.locator(f"[data-comment-id='{comment_id}'], [id='{comment_id}']").first

    def read_thread(self, comment_id: str) -> Comment | None:
        self._back_to_comments()
        self._guard_page()
        row = self._row(comment_id)
        if not row.count():
            return None
        for c in self.list_comments():
            if c.comment_id == comment_id:
                return c
        return None

    def is_liked(self, comment_id: str) -> bool | None:
        btn = self._row(comment_id).locator(SEL["like_btn"]).first
        if not btn.count():
            return None
        state = btn.get_attribute("aria-pressed")
        return None if state is None else state == "true"

    def post_reply(self, comment_id: str, text: str) -> None:
        self._back_to_comments()
        self._guard_page()
        row = self._row(comment_id)
        row.locator(SEL["reply_btn"]).first.click()
        box = self.page.locator(SEL["composer"]).last
        box.click()
        box.type(text, delay=pacing.keystroke_delay_ms(rng=self.rng))
        self.page.wait_for_timeout(int(pacing.typing_pause_sec(len(text), rng=self.rng) * 1000))
        self.page.locator(SEL["send_btn"]).last.click()

    def click_like(self, comment_id: str) -> None:
        self._row(comment_id).locator(SEL["like_btn"]).first.click()

    def page_changed_under_us(self) -> bool:
        return bool(self._expected_url) and urlsplit(self.page.url).path != urlsplit(self._expected_url).path

    # --- first DM. UNVERIFIED selectors; the dry run uses read_dm_state only: it never types or sends ---
    def _load_dm_names(self) -> str | None:
        self.page.goto(MESSAGES_URL, wait_until="domcontentloaded")
        self._expected_url = self.page.url              # our own navigation, not someone else's
        self.page.wait_for_timeout(int(self.rng.uniform(3500, 5200)))
        self._guard_page()
        rows = self.page.locator(SEL["dm_conv_row"])
        if not rows.count():
            return None
        return " ".join(t.casefold() for t in rows.all_inner_texts())

    def read_dm_state(self, handle: str) -> DmState:
        """READ ONLY: scan the loaded conversation list for the user. No click, no typing. A name
        absent from the list is `none_found` for the dry run only; send_dm re-reads the real thread."""
        try:
            if self._dm_names is None:
                self._dm_names = self._load_dm_names() or ""
                if not self._dm_names:
                    return DmState("unreadable", "conversation list not found on the messages page")
            if handle.casefold() in self._dm_names:
                return DmState("thread_exists", "found in the conversation list")
            return DmState("none_found", "not in the loaded conversation list (names only; live reads the thread)")
        except (VerificationWall, SignedOut):
            raise
        except Exception as exc:
            return DmState("unreadable", type(exc).__name__)

    def _open_thread(self, handle: str) -> None:
        """Profile -> Message button: opens the thread (an open, never a send). Refuses any other label."""
        if self._open_dm == handle.casefold():
            return
        self.page.goto(PROFILE_URL.format(handle=handle), wait_until="domcontentloaded")
        self._expected_url = self.page.url
        self.page.wait_for_timeout(int(self.rng.uniform(3000, 4800)))
        self._guard_page()
        btn = self.page.locator(SEL["profile_message_btn"]).first
        if not btn.count():
            raise DmRefused("blocked", "no Message button on the profile (DMs closed or not allowed)")
        label = (btn.inner_text() or btn.get_attribute("aria-label") or "")[:40]
        if not _DM_OPEN_OK_RE.search(label):
            raise RuntimeError(f"refusing to click {label!r}: not the Message control")
        btn.click()
        self.page.wait_for_timeout(int(self.rng.uniform(2500, 4200)))
        self._guard_page()
        self._expected_url = self.page.url
        self._open_dm = handle.casefold()

    def send_dm(self, handle: str, parts: list[str]) -> None:
        """Open the thread, READ it, refuse if it holds any message or DMs are closed, then type
        and send each part. DmRefused is always raised BEFORE the first key."""
        self._open_thread(handle)
        if self.page.locator(SEL["dm_closed_notice"]).count():
            raise DmRefused("blocked", (self.page.locator(SEL["dm_closed_notice"]).first.inner_text() or "")[:80])
        if self.page.locator(SEL["dm_bubble"]).count():
            raise DmRefused("thread_exists", "messages already in the thread")
        box = self.page.locator(SEL["dm_composer"]).last
        if not box.count():
            raise DmRefused("blocked", "no message box in the thread")
        for part in parts:
            box.click()
            for i, line in enumerate(part.split("\n")):
                if i:
                    self.page.keyboard.press("Shift+Enter")      # a bare Enter would send half a message
                if line:
                    box.type(line, delay=pacing.keystroke_delay_ms(rng=self.rng))
            self.page.wait_for_timeout(int(pacing.typing_pause_sec(len(part), rng=self.rng) * 1000))
            self.page.locator(SEL["dm_send"]).last.click()
            self.page.wait_for_timeout(int(self.rng.uniform(1800, 3200)))

    def dm_sent_visible(self, handle: str, text: str) -> bool | None:
        try:
            self._open_thread(handle)
        except DmRefused:
            return None
        bubbles = self.page.locator(SEL["dm_bubble_ours"])
        if not bubbles.count():
            return False if not self.page.locator(SEL["dm_bubble"]).count() else None
        norm = normalize_th(text)
        return any(normalize_th(t) == norm for t in bubbles.all_inner_texts())

    def limit_notice(self) -> str | None:
        """Text of a visible TikTok limit / warning toast or dialog, else None. Never solved, never dismissed."""
        try:
            txt = " ".join(self.page.locator(SEL["notice"]).all_inner_texts())[:600]
        except Exception:
            return None
        return " ".join(txt.split()) if has_limit_marker(txt) else None


# ═════════════════════════════════════════════════════════════════════════════════════════
# 11. CLI
# ═════════════════════════════════════════════════════════════════════════════════════════
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="BL TikTok comment reply (dry-run by default; live is gated)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="read, classify, propose; post nothing (default)")
    mode.add_argument("--live", action="store_true", help="reply and like. OFF: needs the live gate, see docs")
    p.add_argument("--live-dm", action="store_true",
                   help="with --live: also send the first DM. OFF: needs its own gate (the CEO's separate tap)")
    p.add_argument("--clip-title", default="", help="the clip's title on @black_liquidity (matched to the registry)")
    p.add_argument("--from-json", type=Path, help="comments captured earlier (skips the browser)")
    p.add_argument("--cdp", default=DEFAULT_CDP)
    p.add_argument("--lock-key", default=DEFAULT_LOCK_KEY, help="home_lock key for the Browser Home")
    p.add_argument("--no-home-lock", action="store_true", help="tests only: skip tools/home_lock.py")
    p.add_argument("--keywords", type=Path, default=DEFAULT_KEYWORDS)
    p.add_argument("--inbox-replies", type=Path, default=DEFAULT_INBOX)
    p.add_argument("--no-model", action="store_true", help="templates only; spend nothing")
    p.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD, help="spend cap for the writer model")
    p.add_argument("--model", default=MODEL)
    p.add_argument("--account", default=ACCOUNT)
    p.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    p.add_argument("--approved-intents", default="", help="live only: intents the CEO approved (comma list)")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--out", type=Path, help="write the dry-run table (Markdown) here")
    p.add_argument("--json-out", type=Path)
    p.add_argument("--card-out", type=Path, help="write the daily unsure card (JSON); never sends it")
    p.add_argument("--dm-card-out", type=Path, help="write the 'enable first DMs' question card (JSON); never sends it")
    p.add_argument("--limit-card-out", type=Path, help="live: write the TikTok limit/warning card (JSON); never sends it")
    p.add_argument("--note", default="", help="a line placed under the table title")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    live = bool(args.live)
    if args.live_dm and not live:
        print("LIVE REFUSED: --live-dm only works together with --live", file=sys.stderr)
        return EXIT_LIVE_REFUSED
    if live:
        refusal = check_live_gate(args.state_dir) or (check_live_dm_gate(args.state_dir) if args.live_dm else None)
        if refusal:
            print(f"LIVE REFUSED: {refusal}", file=sys.stderr)
            return EXIT_LIVE_REFUSED

    reg = load_registry(args.keywords)
    blocks = parse_inbox_blocks(Path(args.inbox_replies).read_text(encoding="utf-8"))
    clip = match_clip(args.clip_title, reg)

    writer: Any
    writer_name = "template (--no-model)"
    if args.no_model:
        writer = TemplateWriter()
    else:
        key = load_api_key()
        if not key:
            maybe_reexec_under_infisical(argv)
            key = load_api_key()
        if key:
            writer = ModelWriter(key, max_usd=args.max_usd, model=args.model)
            writer_name = f"{args.model} (cap ${args.max_usd})"
        else:
            print("no OPENROUTER_API_KEY in env or Infisical; using templates", file=sys.stderr)
            writer = TemplateWriter()
            writer_name = "template (no key)"

    if live and args.from_json:
        print("LIVE REFUSED: --live reads the page itself; --from-json is for dry runs", file=sys.stderr)
        return EXIT_LIVE_REFUSED

    driver: StudioDriver | None = None
    try:
        with contextlib.ExitStack() as stack:
            args.state_dir.mkdir(parents=True, exist_ok=True)
            if live:        # one runner per account, taken BEFORE the first read so two runs cannot both propose
                stack.enter_context(account_lock(args.state_dir, args.account))
            if args.from_json:
                comments = extract_comments(json.loads(Path(args.from_json).read_text(encoding="utf-8")))
                source = f"file {args.from_json.name}"
            else:
                if not args.no_home_lock:
                    from tools import home_lock
                    stack.enter_context(home_lock.home_lock(
                        args.lock_key, purpose="BL comment reply" if live else "BL comment read (dry-run)", wait_s=0))
                driver = StudioDriver(args.cdp)
                stack.callback(driver.close)
                driver.open_comments(args.clip_title)
                comments = driver.list_comments()
                source = f"Browser Home {args.cdp} ({'LIVE' if live else 'read-only'})"
            if args.limit:
                comments = comments[: args.limit]

            ledger = Ledger(args.state_dir / "ledger.sqlite3")
            context = clip.title if clip else (args.clip_title or "unknown_clip")
            approved = frozenset(x.strip().lower() for x in args.approved_intents.split(",") if x.strip())
            decisions = [classify(c, reg=reg, clip=clip, ledger=ledger, account=args.account, context=context,
                                  approved=approved, live=live) for c in comments]
            props = propose(decisions, writer=writer, ledger=ledger, account=args.account, blocks=blocks,
                            clip=clip, clip_title=args.clip_title)
            # The DM thread is only READ here: a list scan in the browser, or the fixture's dm_thread field.
            probe: Callable[[str], DmState] | None
            if driver is not None:
                probe = driver.read_dm_state
            elif args.from_json:
                by_handle = {c.author: c.dm_thread for c in comments if c.dm_thread}
                probe = lambda h: DmState(by_handle.get(h) if by_handle.get(h) in DM_STATES else  # noqa: E731
                                          ("not_read" if h not in by_handle else "unreadable"), "from file")
            else:
                probe = None
            apply_dm_state(props, probe, ledger, args.account)
            md = render_dryrun_md(props, clip_title=args.clip_title, clip=clip, source=source,
                                  writer_name=writer_name, spent=getattr(writer, "spent", 0.0), header_note=args.note)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(md, encoding="utf-8")
            if args.json_out:
                args.json_out.write_text(json.dumps(proposals_to_json(props), ensure_ascii=False, indent=2),
                                         encoding="utf-8")
            print(md)

            unsure_rows = [{"id": 0, "author": p.decision.comment.author, "reason": p.decision.reason,
                            "text": p.decision.comment.text} for p in props if p.decision.unsure]
            card = daily_card.build_unsure_card(unsure_rows, account=args.account, day=datetime.now(TH_TZ).date(),
                                                clip=args.clip_title)
            if card and args.card_out:
                args.card_out.write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
            dm_n = sum(1 for p in props if p.would_dm)
            if dm_n and args.dm_card_out:
                dm_card = daily_card.build_first_dm_enable_card(account=args.account, day=datetime.now(TH_TZ).date(),
                                                                candidates=dm_n, clip=args.clip_title)
                args.dm_card_out.write_text(json.dumps(dm_card, ensure_ascii=False, indent=2), encoding="utf-8")

            if live:
                res = run_live(props, driver, ledger, account=args.account, context=context, state_dir=args.state_dir,
                               dm_enabled=bool(args.live_dm))
                print(f"live: replied {res.replied}, liked {res.liked}, DM'd {res.dm_sent}, skipped {res.skipped}, "
                      f"unsure {res.unsure}, stopped={res.stopped or 'no'}")
                if res.limit_card and args.limit_card_out:
                    args.limit_card_out.write_text(json.dumps(res.limit_card, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")
        return EXIT_OK
    except LockHeld as exc:
        print(f"LOCK: {exc}", file=sys.stderr)
        return EXIT_LOCK
    except Exception as exc:
        name = type(exc).__name__
        if name == "HomeLockHeld":
            print(f"LOCK: {exc}", file=sys.stderr)
            return EXIT_LOCK
        if isinstance(exc, VerificationWall):
            print(f"VERIFICATION WALL: {exc}. Stopped; never solved.", file=sys.stderr)
            return EXIT_CAPTCHA
        if isinstance(exc, SignedOut):
            print("SIGNED_OUT: the Browser Home is not signed in. Stopped; never opened a login.", file=sys.stderr)
            return EXIT_SIGNED_OUT
        raise


if __name__ == "__main__":
    sys.exit(main())
