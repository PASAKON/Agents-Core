"""Multi-Channel Video Catalog & 2-Tier Shared-Video DM Intent Matcher for MoonieX `LuNar`.

Implements CEO Architecture Order (2026-12-19 19:17 TH):
  1. Channel Video Catalog (`channel_videos` SQLite table under `/opt/MoonieXHQ/Work/LunarAgent/state/`):
     Stores `video_id`, `channel_slug`, `author_handle`, `title`, `cover_thumb_path`, `cover_thumb_url`,
     `cover_text` (first-frame cover text), `broker` (`'exness' | 'xm' | 'general'`), `script_summary`,
     and `cta_intent` (end-of-clip CTA goal) for each channel (`black_liquidity`, `mypasakon`, etc.).
  2. Multi-source Sync (`sync_channel_videos`):
     - Canonical pinned tutorial & flagship clip seeds
     - COO keyword registry (`SomPong/docs/coo/tiktok-keywords.md`)
     - Comment ledger watermarks (`state/bl-comment-reply/ledger.sqlite3`)
     - Live TikTok Studio Content table (`https://www.tiktok.com/tiktokstudio/content` on `contabo:9282`)
     - One-time Gemini Multimodal Vision OCR on new cover thumbnails (`cover_text`)
  3. 2-Tier Shared-Video DM Matcher (`match_shared_dm_video`):
     - Tier 1 (`0 Token`): Matches `shared_video_id` or `shared_video_author` + `shared_video_title`
       extracted directly from the DM shared-video card DOM (no video playback!). Rejects external
       creators immediately with 0 model tokens.
     - Tier 2 (`Vision Fallback`): Compares the DM shared-video card's first-frame cover thumbnail
       against `channel_videos` via Gemini Vision (`GEMINI_API_KEY` primary -> OpenRouter fallback).
  4. Warm Intent-Specific Opener vs Safety Buffer (`build_shared_video_opening_reply`):
     - Matched our clip -> confirms exact `cta_intent` / broker warmly in 1 bubble.
     - External clip or uncertain match (`< 0.78`) -> polite safety buffer (`กันชน`):
       `"ขอบคุณสำหรับวิดีโอนะครับ อยากให้แอดมินช่วยอะไรสอบถามได้เลยนะครับ"`
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Mapping, Sequence
import urllib.request

from lib.care.llm_client import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OPENROUTER_MODEL,
    HttpPostJsonFn,
    _default_http_post_json,
    call_gemini_generate_content,
    call_openrouter_chat_completions,
    load_inline_media_parts,
)

WORK_LUNAR_STATE = Path("/opt/MoonieXHQ/Work/LunarAgent/state")
DEFAULT_VIDEO_CATALOG_DB = WORK_LUNAR_STATE / "channel_videos.sqlite3"
DEFAULT_VIDEO_THUMBS_DIR = WORK_LUNAR_STATE / "video_thumbs"
DEFAULT_SOMPONG_KEYWORDS_MD = Path("/opt/MoonieXHQ/Projects/MoonieX/SomPong/docs/coo/tiktok-keywords.md")

CHANNEL_HANDLES: dict[str, str] = {
    "black_liquidity": "black_liquidity",
    "mypasakon": "mypasakon",
}

CATALOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_videos (
    channel_slug TEXT NOT NULL,
    video_id TEXT NOT NULL,
    author_handle TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    cover_thumb_path TEXT NOT NULL DEFAULT '',
    cover_thumb_url TEXT NOT NULL DEFAULT '',
    cover_text TEXT NOT NULL DEFAULT '',
    broker TEXT NOT NULL DEFAULT 'general'
        CHECK(broker IN ('exness', 'xm', 'general')),
    script_summary TEXT NOT NULL DEFAULT '',
    cta_intent TEXT NOT NULL DEFAULT '',
    cta_keyword TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (channel_slug, video_id)
);
CREATE INDEX IF NOT EXISTS idx_channel_videos_channel_updated
    ON channel_videos(channel_slug, posted_at DESC, updated_at DESC);
"""

# Canonical verified `@black_liquidity` clips (always available even offline, enriched on live Studio sync)
CANONICAL_CHANNEL_VIDEOS: tuple[dict[str, str], ...] = (
    {
        "channel_slug": "black_liquidity",
        "video_id": "7720543953698786581",
        "author_handle": "black_liquidity",
        "title": "วิธีย้ายพาร์ทเนอร์ Exness เพื่อขอรับเงินคืนรีเบต (Rebate) ในโปรไฟล์เดิมแบบทีละขั้นตอน",
        "cover_text": "วิธีย้ายพาร์ทเนอร์ Exness รับเงินคืนรีเบต",
        "broker": "exness",
        "script_summary": "สอนวิธีย้ายพาร์ทเนอร์ Exness ในโปรไฟล์เดิมผ่านแชทซัพพอร์ต พิมพ์ เปลี่ยน Partner เลือกเหตุผล รีเบท วางเลขพาร์ทเนอร์ แล้วเปิดพอร์ต MT5 เพิ่มเพื่อรับเงินคืนรีเบตทุกออเดอร์",
        "cta_intent": "ขอรับเงินคืนรีเบต Exness",
        "cta_keyword": "คืนสเปรด",
        "posted_at": "2026-12-18",
        "source": "canonical_seed",
    },
    {
        "channel_slug": "black_liquidity",
        "video_id": "7720336115638652181",
        "author_handle": "black_liquidity",
        "title": "วิธีเปิดบัญชีเทรดเพิ่มเพื่อรับเงินคืนสเปรด (Rebate) สำหรับคนที่มีบัญชี XM อยู่แล้ว ไม่ต้องสมัครหรือยืนยันตัวตนใหม่",
        "cover_text": "เปิดพอร์ตเพิ่ม รับเงินคืนรีเบต XM",
        "broker": "xm",
        "script_summary": "สอนคนที่มีบัญชี XM อยู่แล้วกดเปิดพอร์ต MT5 เพิ่มในโปรไฟล์เดิม ไม่ต้องใช้อีเมลใหม่ แล้วกดป้อนรหัสพันธมิตรเพื่อรับเงินคืนสเปรดทุกวัน",
        "cta_intent": "ขอรับเงินคืนรีเบต XM",
        "cta_keyword": "คืนสเปรด",
        "posted_at": "2026-12-18",
        "source": "canonical_seed",
    },
    {
        "channel_slug": "black_liquidity",
        "video_id": "7720301193716616468",
        "author_handle": "black_liquidity",
        "title": "วิธีโอนเงินคืนสเปรด (Rebate) จาก XM MyWallet เข้าพอร์ตเทรด MT5 แบบทีละปุ่มใน 30 วินาที",
        "cover_text": "วิธีโอนเงินคืน เข้าพอร์ต MT5 XM MyWallet",
        "broker": "xm",
        "script_summary": "สอนวิธีเช็กและโอนเงินคืนสเปรดจากกระเป๋า XM MyWallet เข้าพอร์ตเทรด MT5 หรือถอนออกทุกเช้า 08:00-12:00 น.",
        "cta_intent": "ขอรับเงินคืนรีเบต XM",
        "cta_keyword": "คืนสเปรด",
        "posted_at": "2026-12-18",
        "source": "canonical_seed",
    },
    {
        "channel_slug": "black_liquidity",
        "video_id": "7719856962208369940",
        "author_handle": "black_liquidity",
        "title": "เหรียญที่ครอบครัวประธานาธิบดีออกเอง คนซื้อตาม 1.7 ล้านกระเป๋า ขาดทุนรวม 2 แสนล้านบาท เช็ก 3 ข้อก่อนซื้อ",
        "cover_text": "เหรียญคนดัง คนซื้อตามขาดทุน 2 แสนล้าน",
        "broker": "general",
        "script_summary": "วิเคราะห์กรณีเหรียญคนดังทำรายย่อยขาดทุนตามรายงาน Bubblemaps วิธีเช็ก 3 ข้อก่อนซื้อ และท้ายคลิปชวนพิมพ์ คืนสเปรด เพื่อลดต้นทุนเทรด",
        "cta_intent": "ขอรับเงินคืนค่าสเปรด",
        "cta_keyword": "คืนสเปรด",
        "posted_at": "2026-12-16",
        "source": "canonical_seed",
    },
    {
        "channel_slug": "black_liquidity",
        "video_id": "7719455932723514676",
        "author_handle": "black_liquidity",
        "title": "ประธาน Fed คนใหม่ Kevin Warsh หักปากกาเซียนขึ้นดอกเบี้ยทุบทองเทสต์ $3,700 เช็ก 4 ข่าวแรง + กับดักสเปรดถ่างช่วงข่าวแรง",
        "cover_text": "ประธาน Fed ใหม่ทุบทอง กับดักสเปรดถ่าง",
        "broker": "general",
        "script_summary": "EP73 วิเคราะห์ 4 ข่าวแรงชี้ชะตาทองคำและกับดักสเปรดถ่างช่วงข่าวแรง พร้อม CTA ท้ายคลิปพิมพ์ คืนสเปรด เพื่อขอรับเงินคืนค่าสเปรด",
        "cta_intent": "ขอรับเงินคืนค่าสเปรด",
        "cta_keyword": "คืนสเปรด",
        "posted_at": "2026-12-15",
        "source": "canonical_seed",
    },
    {
        "channel_slug": "black_liquidity",
        "video_id": "7719083964400471316",
        "author_handle": "black_liquidity",
        "title": "พอร์ตลูกศิษย์แตกยกห้อง แต่ทำไมโค้ชแจกซิกฟรีถึงยังรวยเอาๆ เปิดความลับค่าสเปรดและวิธีขอเงินคืนสเปรด (Rebate)",
        "cover_text": "โบรกสายมืด กินเงิน 2 ต่อ โค้ชซิกฟรีกินค่าสเปรด",
        "broker": "general",
        "script_summary": "EP72 แฉกลไกโค้ชแจกซิกฟรีกินเงินคืนค่าสเปรดจากลูกศิษย์ และวิธีขอรับเงินคืนสเปรดกลับมาเข้าพอร์ตตัวเองทุกออเดอร์",
        "cta_intent": "ขอรับเงินคืนค่าสเปรด",
        "cta_keyword": "คืนสเปรด",
        "posted_at": "2026-12-14",
        "source": "canonical_seed",
    },
)

SAFETY_BUFFER_VIDEO_REPLY = "ขอบคุณสำหรับวิดีโอนะครับ อยากให้แอดมินช่วยอะไรสอบถามได้เลยนะครับ"

_EXNESS_RE = re.compile(r"(?:exness|เอ็กซ์เนส|เอ็กเนส|1076642734510546315)", re.IGNORECASE)
_XM_RE = re.compile(r"(?:(?<![a-z0-9])xm(?![a-z0-9])|mywallet|898dy|เอ็กซ์เอ็ม)", re.IGNORECASE)
_REBATE_OR_SPREAD_RE = re.compile(
    r"(?:รีเบต|รีเบท|rebate|คืนสเปรด|คืนค่าสเปรด|ค่าสเปรด|สเปรด|เงินคืน|พาร์ทเนอร์|partner)",
    re.IGNORECASE,
)
_QUANTUM_RE = re.compile(r"(?:ควอนตัม|quantum|แฮ็ก\s*btc)", re.IGNORECASE)
_CHECKLIST_RE = re.compile(r"(?:เช็กลิสต์|เช็คลิสต์|checklist|ซาโตชิ|mstr|บอทเทรด\s*200)", re.IGNORECASE)
_VIDEO_ID_RE = re.compile(r"/video/(\d{15,22})")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def snowflake_posted_date(video_id: str) -> str:
    """Decode TikTok 64-bit snowflake `video_id` (`id >> 32` unix epoch seconds) into `YYYY-MM-DD`."""
    vid = str(video_id or "").strip()
    if not vid.isdigit():
        return ""
    try:
        ts = int(vid) >> 32
        if 1_500_000_000 <= ts <= 2_200_000_000:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, OverflowError, OSError):
        return ""
    return ""


def classify_video_metadata(
    *,
    video_id: str = "",
    title: str = "",
    cover_text: str = "",
    existing_broker: str = "",
    existing_cta_intent: str = "",
    existing_cta_keyword: str = "",
) -> dict[str, str]:
    """Derive `(broker, cta_intent, cta_keyword, script_summary)` from clip title + cover OCR text."""
    combined = f"{title}\n{cover_text}".strip()
    has_ex = bool(_EXNESS_RE.search(combined))
    has_xm = bool(_XM_RE.search(combined))
    if has_ex and not has_xm:
        broker = "exness"
    elif has_xm and not has_ex:
        broker = "xm"
    elif existing_broker in ("exness", "xm"):
        broker = existing_broker
    else:
        broker = "general"

    if broker == "exness":
        cta_intent = existing_cta_intent or "ขอรับเงินคืนรีเบต Exness"
        cta_keyword = existing_cta_keyword or "คืนสเปรด"
    elif broker == "xm":
        cta_intent = existing_cta_intent or "ขอรับเงินคืนรีเบต XM"
        cta_keyword = existing_cta_keyword or "คืนสเปรด"
    elif _QUANTUM_RE.search(combined):
        cta_intent = existing_cta_intent or "แผนรับมือควอนตัมและคริปโต"
        cta_keyword = existing_cta_keyword or "ควอนตัม"
    elif _CHECKLIST_RE.search(combined):
        cta_intent = existing_cta_intent or "ขอรับเช็กลิสต์ตรวจสอบจากคลิป"
        cta_keyword = existing_cta_keyword or "เช็กลิสต์"
    elif _REBATE_OR_SPREAD_RE.search(combined) or (
        video_id.isdigit() and int(video_id) >= 7_719_000_000_000_000_000
    ):
        # Per COO tiktok-keywords.md: "From EP72 on, every BL clip ends with พิมพ์ 'คืนสเปรด'"
        cta_intent = existing_cta_intent or "ขอรับเงินคืนค่าสเปรด"
        cta_keyword = existing_cta_keyword or "คืนสเปรด"
    else:
        cta_intent = existing_cta_intent or "ขอรับเงินคืนค่าสเปรด"
        cta_keyword = existing_cta_keyword or ""

    clean_title = " ".join(str(title or "").split()).strip()
    clean_cover = " ".join(str(cover_text or "").split()).strip()
    summary_parts = [p for p in (clean_cover, clean_title[:220]) if p]
    script_summary = " — ".join(dict.fromkeys(summary_parts))[:320]
    return {
        "broker": broker,
        "cta_intent": cta_intent,
        "cta_keyword": cta_keyword,
        "script_summary": script_summary,
    }


def parse_sompong_keywords_md(md_path: Path = DEFAULT_SOMPONG_KEYWORDS_MD) -> list[dict[str, str]]:
    """Parse COO's `tiktok-keywords.md` clip table (`| EP | Title on TikTok | Posted | Keyword | Intent |`)."""
    if not md_path.is_file():
        return []
    rows: list[dict[str, str]] = []
    for raw_line in md_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line.startswith("|") or "---" in line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5 or not cells[0].isdigit():
            continue
        ep, title, posted, kw, intent = cells[0], cells[1], cells[2], cells[3], cells[4]
        clean_kw = "" if kw.startswith(("—", "-")) else kw.strip()
        rows.append(
            {
                "ep": ep,
                "title": title,
                "posted": posted,
                "keyword": clean_kw,
                "intent": intent,
            }
        )
    return rows


@dataclass(frozen=True)
class SharedVideoMatchResult:
    matched_our_video: bool
    tier: str
    confidence: float
    channel_slug: str = "black_liquidity"
    video_id: str = ""
    title: str = ""
    cover_text: str = ""
    broker: str = "general"
    cta_intent: str = ""
    cta_keyword: str = ""
    opening_reply: str = SAFETY_BUFFER_VIDEO_REPLY
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched_our_video": self.matched_our_video,
            "tier": self.tier,
            "confidence": round(float(self.confidence), 3),
            "channel_slug": self.channel_slug,
            "video_id": self.video_id,
            "title": self.title,
            "cover_text": self.cover_text,
            "broker": self.broker,
            "cta_intent": self.cta_intent,
            "cta_keyword": self.cta_keyword,
            "opening_reply": self.opening_reply,
            "reason": self.reason,
        }


def build_shared_video_opening_reply(
    *,
    matched_our_video: bool,
    broker: str = "general",
    cta_intent: str = "",
    cta_keyword: str = "",
    had_admin_turn: bool = False,
) -> str:
    """Build the CEO-mandated (2026-12-19 19:17 TH) warm shared-video DM reply or polite safety buffer."""
    if not matched_our_video:
        return SAFETY_BUFFER_VIDEO_REPLY

    greet = "" if had_admin_turn else "สวัสดีครับ "
    brk = (broker or "general").strip().lower()
    intent_clean = (cta_intent or "").strip()
    kw_clean = (cta_keyword or "").strip()

    if brk == "exness":
        return f"{greet}สนใจขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"
    if brk == "xm":
        return f"{greet}สนใจขอรับเงินคืนรีเบต XM ตามคลิปนี้ใช่ไหมครับ"
    if kw_clean == "คืนสเปรด" or _REBATE_OR_SPREAD_RE.search(intent_clean) or not intent_clean:
        return f"{greet}สนใจขอรับเงินคืนค่าสเปรดตามคลิปนี้ใช่ไหมครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"
    # Specific non-rebate clip CTA (e.g. เช็กลิสต์ / ควอนตัม): keep <= 1 question clause total!
    topic = re.sub(r"^ขอรับ", "", intent_clean).strip() or intent_clean
    return f"{greet}สนใจเรื่อง{topic}ตามคลิปนี้ใช่ไหมครับ แจ้งเรื่องที่อยากให้แอดมินช่วยดูได้เลยนะครับ"


class ChannelVideoCatalogStore:
    """SQLite-backed Multi-Channel Video Catalog (`channel_videos`)."""

    def __init__(
        self,
        sqlite_path: Path | str = DEFAULT_VIDEO_CATALOG_DB,
        *,
        thumbs_dir: Path | str | None = None,
        auto_seed: bool = True,
    ) -> None:
        self.sqlite_path = Path(sqlite_path)
        self.thumbs_dir = Path(thumbs_dir) if thumbs_dir is not None else (self.sqlite_path.parent / "video_thumbs")
        self._init_db()
        if auto_seed:
            self.ensure_canonical_seeds()

    def _connect(self) -> sqlite3.Connection:
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.sqlite_path.parent, 0o700)
        except OSError:
            pass
        conn = sqlite3.connect(str(self.sqlite_path))
        conn.row_factory = sqlite3.Row
        if self.sqlite_path.is_file():
            try:
                os.chmod(self.sqlite_path, 0o600)
            except OSError:
                pass
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(CATALOG_SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def ensure_canonical_seeds(self) -> int:
        inserted = 0
        for seed in CANONICAL_CHANNEL_VIDEOS:
            existing = self.get_video(seed["channel_slug"], seed["video_id"])
            if existing is None:
                self.upsert_video(seed)
                inserted += 1
        return inserted

    def upsert_video(self, record: Mapping[str, Any]) -> dict[str, Any]:
        channel_slug = str(record.get("channel_slug") or "black_liquidity").strip().lower()
        video_id = str(record.get("video_id") or "").strip()
        if not channel_slug or not video_id:
            raise ValueError("channel_slug and video_id are required")

        existing = self.get_video(channel_slug, video_id) or {}
        author_handle = (
            str(record.get("author_handle") or existing.get("author_handle") or CHANNEL_HANDLES.get(channel_slug, channel_slug))
            .strip()
            .lstrip("@")
            .lower()
        )
        title = str(record.get("title") or existing.get("title") or "").strip()
        cover_thumb_path = str(record.get("cover_thumb_path") or existing.get("cover_thumb_path") or "").strip()
        cover_thumb_url = str(record.get("cover_thumb_url") or existing.get("cover_thumb_url") or "").strip()
        cover_text = str(record.get("cover_text") or existing.get("cover_text") or "").strip()

        raw_broker = str(record.get("broker") or "").strip().lower()
        classified = classify_video_metadata(
            video_id=video_id,
            title=title,
            cover_text=cover_text,
            existing_broker=raw_broker if raw_broker in ("exness", "xm") else str(existing.get("broker") or ""),
            existing_cta_intent=str(record.get("cta_intent") or existing.get("cta_intent") or "").strip(),
            existing_cta_keyword=str(record.get("cta_keyword") or existing.get("cta_keyword") or "").strip(),
        )
        broker = raw_broker if raw_broker in ("exness", "xm", "general") else classified["broker"]
        if broker == "general" and classified["broker"] in ("exness", "xm"):
            broker = classified["broker"]
        script_summary = (
            str(record.get("script_summary") or existing.get("script_summary") or classified["script_summary"]).strip()
        )
        cta_intent = str(record.get("cta_intent") or existing.get("cta_intent") or classified["cta_intent"]).strip()
        cta_keyword = str(record.get("cta_keyword") or existing.get("cta_keyword") or classified["cta_keyword"]).strip()
        posted_at = (
            str(record.get("posted_at") or existing.get("posted_at") or "").strip()
            or snowflake_posted_date(video_id)
        )
        source = str(record.get("source") or existing.get("source") or "sync").strip()
        now_iso = utc_now_iso()

        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO channel_videos(
                        channel_slug, video_id, author_handle, title,
                        cover_thumb_path, cover_thumb_url, cover_text,
                        broker, script_summary, cta_intent, cta_keyword,
                        posted_at, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(channel_slug, video_id) DO UPDATE SET
                        author_handle=excluded.author_handle,
                        title=CASE WHEN excluded.title != '' THEN excluded.title ELSE channel_videos.title END,
                        cover_thumb_path=CASE WHEN excluded.cover_thumb_path != '' THEN excluded.cover_thumb_path ELSE channel_videos.cover_thumb_path END,
                        cover_thumb_url=CASE WHEN excluded.cover_thumb_url != '' THEN excluded.cover_thumb_url ELSE channel_videos.cover_thumb_url END,
                        cover_text=CASE WHEN excluded.cover_text != '' THEN excluded.cover_text ELSE channel_videos.cover_text END,
                        broker=excluded.broker,
                        script_summary=CASE WHEN excluded.script_summary != '' THEN excluded.script_summary ELSE channel_videos.script_summary END,
                        cta_intent=CASE WHEN excluded.cta_intent != '' THEN excluded.cta_intent ELSE channel_videos.cta_intent END,
                        cta_keyword=CASE WHEN excluded.cta_keyword != '' THEN excluded.cta_keyword ELSE channel_videos.cta_keyword END,
                        posted_at=CASE WHEN excluded.posted_at != '' THEN excluded.posted_at ELSE channel_videos.posted_at END,
                        source=excluded.source,
                        updated_at=excluded.updated_at
                    """,
                    (
                        channel_slug,
                        video_id,
                        author_handle,
                        title,
                        cover_thumb_path,
                        cover_thumb_url,
                        cover_text,
                        broker,
                        script_summary,
                        cta_intent,
                        cta_keyword,
                        posted_at,
                        source,
                        now_iso,
                    ),
                )
        finally:
            conn.close()
        return self.get_video(channel_slug, video_id) or {}

    def get_video(self, channel_slug: str, video_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM channel_videos WHERE channel_slug=? AND video_id=?",
                (channel_slug.strip().lower(), str(video_id).strip()),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def list_videos(self, channel_slug: str = "black_liquidity", *, limit: int = 200) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM channel_videos
                WHERE channel_slug=?
                ORDER BY posted_at DESC, video_id DESC
                LIMIT ?
                """,
                (channel_slug.strip().lower(), max(1, min(1000, int(limit)))),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def extract_cover_text_via_vision(
    image_path: str | Path,
    *,
    title_hint: str = "",
    env: Mapping[str, str] | None = None,
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    timeout: float = 25.0,
) -> dict[str, str]:
    """Run one-time Gemini Multimodal Vision OCR on a video's first-frame cover thumbnail."""
    eff_env = os.environ if env is None else env
    gemini_key = (eff_env.get("GEMINI_API_KEY") or "").strip()
    openrouter_key = (
        eff_env.get("OPENROUTER_WORKER_API_KEY")
        or eff_env.get("OPENROUTER_API_KEY")
        or ""
    ).strip()
    if not gemini_key and not openrouter_key:
        return {}
    media_parts = load_inline_media_parts([image_path])
    if not media_parts:
        return {}

    sys_prompt = (
        "คุณคือระบบอ่านข้อความหน้าปกคลิป TikTok (Cover OCR) ของช่อง Black Liquidity "
        "จงอ่านข้อความภาษาไทย/อังกฤษที่พาดหัวบนภาพปกตามจริง 100% ห้ามเดา "
        'ตอบเป็น JSON เท่านั้น: {"action":"reply","confidence":0.95,"bubbles":["ข้อความบนหน้าปก"],"reason":"broker=exness|xm|general"}'
    )
    usr_prompt = f"อ่านข้อความพาดหัวบนภาพปกคลิปนี้ (ชื่อคลิปประกอบ: {title_hint[:160]}):"
    dec: dict[str, Any] | None = None
    if gemini_key:
        try:
            dec = call_gemini_generate_content(
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                api_key=gemini_key,
                model=(eff_env.get("CARE_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip(),
                media_parts=media_parts,
                http_post_fn=http_post_fn,
                timeout=timeout,
            )
        except Exception:
            dec = None
    if dec is None and openrouter_key:
        try:
            dec = call_openrouter_chat_completions(
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                api_key=openrouter_key,
                model=(eff_env.get("CARE_OPENROUTER_MODEL") or DEFAULT_OPENROUTER_MODEL).strip(),
                media_parts=media_parts,
                http_post_fn=http_post_fn,
                timeout=timeout,
            )
        except Exception:
            dec = None
    if not dec:
        return {}
    bubbles = [str(b).strip() for b in (dec.get("bubbles") or []) if str(b).strip()]
    cover_txt = " ".join(bubbles)[:240]
    reason = str(dec.get("reason") or "").lower()
    brk = "exness" if "broker=exness" in reason else ("xm" if "broker=xm" in reason else "")
    return {"cover_text": cover_txt, "broker": brk}


def _save_thumb_bytes(target_path: Path, raw_bytes: bytes) -> str:
    if not raw_bytes or len(raw_bytes) < 64:
        return ""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target_path.parent, 0o700)
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(target_path), flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        os.write(fd, raw_bytes)
    finally:
        os.close(fd)
    return str(target_path)


def scrape_tiktok_studio_content(
    *,
    cdp_url: str = "http://127.0.0.1:9282",
    channel_slug: str = "black_liquidity",
    thumbs_dir: Path = DEFAULT_VIDEO_THUMBS_DIR,
    max_scrolls: int = 8,
    lock_wait_s: float = 30.0,
) -> list[dict[str, Any]]:
    """Read published clips (`video_id`, `title`, `cover_thumb_url`, `cover_thumb_path`) from
    `https://www.tiktok.com/tiktokstudio/content` in an isolated read-only tab under `home_lease`."""
    from playwright.sync_api import sync_playwright
    from tools.home_lock import home_lock

    expected_handle = CHANNEL_HANDLES.get(channel_slug, channel_slug).lower()
    collected: dict[str, dict[str, Any]] = {}

    with home_lock(
        "home:contabo:9282",
        owner=f"video-catalog-sync-{os.getpid()}",
        ttl=120,
        purpose=f"channel_video_catalog:sync:{channel_slug}",
        wait_s=lock_wait_s,
    ):
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(cdp_url, timeout=15_000)
            if not browser.contexts:
                return []
            ctx = browser.contexts[0]
            page = ctx.new_page()
            def _ingest_xhr_obj(obj: Any, depth: int = 0) -> None:
                if depth > 6 or obj is None:
                    return
                if isinstance(obj, list):
                    for el in obj[:80]:
                        _ingest_xhr_obj(el, depth + 1)
                    return
                if not isinstance(obj, dict):
                    return
                raw_vid = str(obj.get("item_id") or obj.get("itemId") or obj.get("aweme_id") or obj.get("id") or "").strip()
                raw_desc = str(obj.get("desc") or obj.get("title") or "").strip()
                vid_obj = obj.get("video") if isinstance(obj.get("video"), dict) else {}
                cover_val = ""
                for ck in ("cover", "origin_cover", "originCover", "dynamic_cover", "cover_url"):
                    cv = vid_obj.get(ck) if isinstance(vid_obj, dict) and ck in vid_obj else obj.get(ck)
                    if isinstance(cv, str) and cv.startswith("http"):
                        cover_val = cv
                        break
                    if isinstance(cv, dict):
                        ulist = cv.get("url_list") or cv.get("urlList") or []
                        if isinstance(ulist, list) and ulist and str(ulist[0]).startswith("http"):
                            cover_val = str(ulist[0])
                            break
                if raw_vid.isdigit() and 15 <= len(raw_vid) <= 22 and (raw_desc or cover_val):
                    prev = collected.get(raw_vid) or {}
                    collected[raw_vid] = {
                        "channel_slug": channel_slug,
                        "video_id": raw_vid,
                        "author_handle": expected_handle,
                        "title": raw_desc[:360] if len(raw_desc) >= len(str(prev.get("title") or "")) else prev.get("title", ""),
                        "cover_thumb_url": cover_val or prev.get("cover_thumb_url", ""),
                        "source": "tiktokstudio_api",
                    }
                for v in obj.values():
                    if isinstance(v, (dict, list)):
                        _ingest_xhr_obj(v, depth + 1)

            def _on_response(resp: Any) -> None:
                u = str(getattr(resp, "url", "") or "")
                if not any(k in u for k in ("tiktokstudio/api", "api/post", "item_list", "creator")):
                    return
                try:
                    if int(getattr(resp, "status", 0) or 0) == 200:
                        _ingest_xhr_obj(resp.json())
                except Exception:
                    pass

            page.on("response", _on_response)
            try:
                page.goto(
                    "https://www.tiktok.com/tiktokstudio/content",
                    wait_until="domcontentloaded",
                    timeout=25_000,
                )
                for _w in range(5):
                    page.wait_for_timeout(1800)
                    if collected or page.locator("a[href*='/video/']").count() > 0:
                        break
                for step in range(max(1, int(max_scrolls))):
                    page.wait_for_timeout(1500 if step == 0 else 1200)
                    rows = page.evaluate(
                        """() => {
                          const out = [];
                          const links = [...document.querySelectorAll('a[href*="/video/"]')];
                          for (const a of links) {
                            const href = String(a.href || a.getAttribute('href') || '');
                            const m = href.match(/@([A-Za-z0-9._]+)\\/video\\/(\\d{15,22})/);
                            if (!m) continue;
                            const author = m[1];
                            const vid = m[2];
                            let container = a;
                            for (let d = 0; d < 5 && container && container.parentElement; d++) {
                              container = container.parentElement;
                              if (container.querySelector('img[src]')) break;
                            }
                            const txt = String(a.innerText || (container ? container.innerText : '') || '').replace(/\\s+/g, ' ').trim();
                            let imgSrc = '';
                            const imgs = container ? [...container.querySelectorAll('img[src]')] : [];
                            for (const im of imgs) {
                              const s = String(im.currentSrc || im.src || '');
                              if (s && !s.includes('avatar') && !s.startsWith('data:image/svg')) {
                                imgSrc = s;
                                break;
                              }
                            }
                            out.push({author_handle: author, video_id: vid, title: txt.slice(0, 360), cover_thumb_url: imgSrc});
                          }
                          return out;
                        }"""
                    )
                    if isinstance(rows, list):
                        for item in rows:
                            if not isinstance(item, dict):
                                continue
                            vid = str(item.get("video_id") or "").strip()
                            auth = str(item.get("author_handle") or "").strip().lower()
                            if not vid or (expected_handle and auth and auth != expected_handle):
                                continue
                            prev = collected.get(vid) or {}
                            title = str(item.get("title") or "").strip()
                            img_url = str(item.get("cover_thumb_url") or "").strip()
                            collected[vid] = {
                                "channel_slug": channel_slug,
                                "video_id": vid,
                                "author_handle": auth or expected_handle,
                                "title": title if len(title) >= len(str(prev.get("title") or "")) else prev.get("title", ""),
                                "cover_thumb_url": img_url or prev.get("cover_thumb_url", ""),
                                "source": "tiktokstudio_content",
                            }
                    # Scroll table container or window to load older clips
                    moved = page.evaluate(
                        """() => {
                          const scrollers = [...document.querySelectorAll('div')].filter(
                            el => el.scrollHeight > el.clientHeight + 200 && getComputedStyle(el).overflowY !== 'hidden'
                          );
                          if (scrollers.length > 0) {
                            const s = scrollers.sort((a, b) => b.scrollHeight - a.scrollHeight)[0];
                            const before = s.scrollTop;
                            s.scrollTop += 1400;
                            return s.scrollTop > before;
                          }
                          const wy = window.scrollY;
                          window.scrollBy(0, 1400);
                          return window.scrollY > wy;
                        }"""
                    )
                    if not moved and step >= 1:
                        break

                # Fetch cover image bytes via browser context or direct HTTP for new thumbnails
                for vid, rec in collected.items():
                    img_url = str(rec.get("cover_thumb_url") or "").strip()
                    if not img_url or not img_url.startswith("http"):
                        continue
                    dest = thumbs_dir / f"{channel_slug}_{vid}.jpg"
                    if dest.is_file() and dest.stat().st_size > 128:
                        rec["cover_thumb_path"] = str(dest)
                        continue
                    try:
                        b64 = page.evaluate(
                            """async (u) => {
                              try {
                                const r = await fetch(u, {credentials: 'omit'});
                                if (!r.ok) return '';
                                const buf = await r.arrayBuffer();
                                let bin = '';
                                const bytes = new Uint8Array(buf);
                                const chunk = 0x8000;
                                for (let i = 0; i < bytes.length; i += chunk) {
                                  bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
                                }
                                return btoa(bin);
                              } catch (e) {
                                return '';
                              }
                            }""",
                            img_url,
                        )
                        if isinstance(b64, str) and b64:
                            import base64

                            saved = _save_thumb_bytes(dest, base64.b64decode(b64))
                            if saved:
                                rec["cover_thumb_path"] = saved
                    except Exception:
                        pass
            finally:
                try:
                    page.close()
                except Exception:
                    pass
    return list(collected.values())


def sync_channel_videos(
    store: ChannelVideoCatalogStore,
    *,
    channel_slug: str = "black_liquidity",
    comment_ledger_path: Path | None = None,
    keywords_md_path: Path = DEFAULT_SOMPONG_KEYWORDS_MD,
    use_studio_browser: bool = True,
    run_vision_ocr: bool = True,
    max_vision_ocr: int = 20,
    studio_scraper_fn: Callable[..., list[dict[str, Any]]] | None = None,
    vision_ocr_fn: Callable[..., dict[str, str]] = extract_cover_text_via_vision,
    cdp_url: str = "http://127.0.0.1:9282",
) -> dict[str, Any]:
    """Synchronize `channel_videos` from canonical seeds, comment watermarks, COO keyword table,
    TikTok Studio `/tiktokstudio/content`, and Gemini Vision cover OCR."""
    slug = channel_slug.strip().lower()
    expected_handle = CHANNEL_HANDLES.get(slug, slug)
    store.ensure_canonical_seeds()

    kw_rows = parse_sompong_keywords_md(keywords_md_path)
    studio_count = 0
    watermark_count = 0
    ocr_count = 0
    studio_error = ""

    # 1. Comment ledger clip_watermarks (ensures every commented video_id is tracked even if scrolled past)
    if comment_ledger_path is not None and Path(comment_ledger_path).is_file():
        conn = sqlite3.connect(str(comment_ledger_path))
        try:
            for (item_id,) in conn.execute(
                "SELECT DISTINCT item_id FROM clip_watermarks WHERE account=? AND COALESCE(item_id,'') != ''",
                (slug,),
            ).fetchall():
                vid = str(item_id).strip()
                if vid and store.get_video(slug, vid) is None:
                    store.upsert_video(
                        {
                            "channel_slug": slug,
                            "video_id": vid,
                            "author_handle": expected_handle,
                            "posted_at": snowflake_posted_date(vid),
                            "source": "comment_watermark",
                        }
                    )
                    watermark_count += 1
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    # 2. Live TikTok Studio `/tiktokstudio/content`
    if use_studio_browser:
        scraper = studio_scraper_fn or scrape_tiktok_studio_content
        try:
            scraped = scraper(cdp_url=cdp_url, channel_slug=slug, thumbs_dir=store.thumbs_dir)
            for item in scraped:
                title = str(item.get("title") or "")
                matched_kw = ""
                matched_intent = ""
                for kr in kw_rows:
                    kt = kr.get("title", "")
                    if kt and (kt.lower() in title.lower() or difflib.SequenceMatcher(None, kt.lower(), title[: len(kt) + 20].lower()).ratio() >= 0.58):
                        matched_kw = kr.get("keyword", "")
                        if matched_kw == "เช็กลิสต์":
                            matched_intent = "ขอรับเช็กลิสต์ตรวจสอบจากคลิป"
                        elif matched_kw == "ควอนตัม":
                            matched_intent = "แผนรับมือควอนตัมและคริปโต"
                        elif matched_kw == "คืนสเปรด":
                            matched_intent = "ขอรับเงินคืนค่าสเปรด"
                        break
                rec = dict(item)
                if matched_kw and not rec.get("cta_keyword"):
                    rec["cta_keyword"] = matched_kw
                if matched_intent and not rec.get("cta_intent"):
                    rec["cta_intent"] = matched_intent
                store.upsert_video(rec)
                studio_count += 1
        except Exception as exc:
            studio_error = f"{type(exc).__name__}:{exc}"

    # 3. One-time Gemini Vision OCR on thumbnails missing `cover_text`
    if run_vision_ocr and max_vision_ocr > 0:
        for row in store.list_videos(slug, limit=200):
            if ocr_count >= max_vision_ocr:
                break
            if str(row.get("cover_text") or "").strip():
                continue
            thumb_p = str(row.get("cover_thumb_path") or "").strip()
            if not thumb_p or not Path(thumb_p).is_file():
                continue
            ocr = vision_ocr_fn(thumb_p, title_hint=str(row.get("title") or ""))
            c_txt = str((ocr or {}).get("cover_text") or "").strip()
            if c_txt:
                upd: dict[str, Any] = {
                    "channel_slug": slug,
                    "video_id": row["video_id"],
                    "cover_text": c_txt,
                    "source": str(row.get("source") or "vision_ocr"),
                }
                if ocr.get("broker") in ("exness", "xm") and row.get("broker") == "general":
                    upd["broker"] = ocr["broker"]
                store.upsert_video(upd)
                ocr_count += 1

    videos = store.list_videos(slug, limit=250)
    return {
        "ok": True,
        "channel_slug": slug,
        "total_videos": len(videos),
        "studio_synced": studio_count,
        "watermark_added": watermark_count,
        "vision_ocr_enriched": ocr_count,
        "studio_error": studio_error,
    }


def match_shared_dm_video(
    store: ChannelVideoCatalogStore,
    *,
    channel_slug: str = "black_liquidity",
    shared_video_id: str = "",
    shared_video_author: str = "",
    shared_video_title: str = "",
    cover_image_path: str | Path | None = None,
    had_admin_turn: bool = False,
    env: Mapping[str, str] | None = None,
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    min_vision_confidence: float = 0.78,
) -> SharedVideoMatchResult:
    """Match a customer-shared TikTok DM video card using 2-Tier Matching:
    - Tier 1 (`0 Token`): DOM `shared_video_id` / `shared_video_author` / `shared_video_title`.
    - Tier 2 (`Gemini Vision`): Thumbnail cover match against `channel_videos`.
    """
    slug = channel_slug.strip().lower()
    our_handle = CHANNEL_HANDLES.get(slug, slug).lower()
    vid = str(shared_video_id or "").strip()
    if not vid and shared_video_title:
        m_vid = _VIDEO_ID_RE.search(shared_video_title)
        if m_vid:
            vid = m_vid.group(1)
    author = str(shared_video_author or "").strip().lstrip("@").lower()
    card_title = " ".join(str(shared_video_title or "").split()).strip()

    # Tier 1A: Explicit external author (`!= @black_liquidity`) -> 0 tokens, instant safety buffer!
    if author and author != our_handle:
        return SharedVideoMatchResult(
            matched_our_video=False,
            tier="tier1_external_author",
            confidence=1.0,
            channel_slug=slug,
            video_id=vid,
            title=card_title,
            opening_reply=SAFETY_BUFFER_VIDEO_REPLY,
            reason=f"external_author:{author}",
        )

    # Tier 1B: Exact `video_id` match in `channel_videos` (`0 Token`)
    if vid:
        hit = store.get_video(slug, vid)
        if hit is not None:
            reply = build_shared_video_opening_reply(
                matched_our_video=True,
                broker=str(hit.get("broker") or "general"),
                cta_intent=str(hit.get("cta_intent") or ""),
                cta_keyword=str(hit.get("cta_keyword") or ""),
                had_admin_turn=had_admin_turn,
            )
            return SharedVideoMatchResult(
                matched_our_video=True,
                tier="tier1_video_id",
                confidence=1.0,
                channel_slug=slug,
                video_id=vid,
                title=str(hit.get("title") or card_title),
                cover_text=str(hit.get("cover_text") or ""),
                broker=str(hit.get("broker") or "general"),
                cta_intent=str(hit.get("cta_intent") or ""),
                cta_keyword=str(hit.get("cta_keyword") or ""),
                opening_reply=reply,
                reason=f"matched_catalog_video_id:{vid}",
            )
        # If DOM proves `author == our_handle` even for a brand-new unindexed clip, auto-register & match (`0 Token`)!
        if author == our_handle:
            auto_rec = store.upsert_video(
                {
                    "channel_slug": slug,
                    "video_id": vid,
                    "author_handle": our_handle,
                    "title": card_title,
                    "source": "dm_card_auto_registered",
                }
            )
            reply = build_shared_video_opening_reply(
                matched_our_video=True,
                broker=str(auto_rec.get("broker") or "general"),
                cta_intent=str(auto_rec.get("cta_intent") or ""),
                cta_keyword=str(auto_rec.get("cta_keyword") or ""),
                had_admin_turn=had_admin_turn,
            )
            return SharedVideoMatchResult(
                matched_our_video=True,
                tier="tier1_our_author_new_video_id",
                confidence=0.96,
                channel_slug=slug,
                video_id=vid,
                title=str(auto_rec.get("title") or card_title),
                cover_text=str(auto_rec.get("cover_text") or ""),
                broker=str(auto_rec.get("broker") or "general"),
                cta_intent=str(auto_rec.get("cta_intent") or ""),
                cta_keyword=str(auto_rec.get("cta_keyword") or ""),
                opening_reply=reply,
                reason=f"our_author_new_clip:{vid}",
            )

    # Tier 1C: DOM shows `author == our_handle` (or card title matches one of our catalog titles >= 0.72) (`0 Token`)
    catalog = store.list_videos(slug, limit=150)
    if card_title and len(card_title) >= 10:
        best_row: dict[str, Any] | None = None
        best_score = 0.0
        norm_ct = card_title.lower()
        for row in catalog:
            for field_val in (row.get("title") or "", row.get("cover_text") or ""):
                fv = str(field_val).strip().lower()
                if len(fv) < 8:
                    continue
                if norm_ct in fv or fv in norm_ct:
                    score = 0.92
                else:
                    score = difflib.SequenceMatcher(None, norm_ct[:120], fv[:120]).ratio()
                if score > best_score:
                    best_score = score
                    best_row = row
        threshold = 0.45 if author == our_handle else 0.74
        if best_row is not None and best_score >= threshold:
            reply = build_shared_video_opening_reply(
                matched_our_video=True,
                broker=str(best_row.get("broker") or "general"),
                cta_intent=str(best_row.get("cta_intent") or ""),
                cta_keyword=str(best_row.get("cta_keyword") or ""),
                had_admin_turn=had_admin_turn,
            )
            return SharedVideoMatchResult(
                matched_our_video=True,
                tier="tier1_title_match",
                confidence=best_score,
                channel_slug=slug,
                video_id=str(best_row.get("video_id") or ""),
                title=str(best_row.get("title") or ""),
                cover_text=str(best_row.get("cover_text") or ""),
                broker=str(best_row.get("broker") or "general"),
                cta_intent=str(best_row.get("cta_intent") or ""),
                cta_keyword=str(best_row.get("cta_keyword") or ""),
                opening_reply=reply,
                reason=f"matched_title({best_score:.2f}):{best_row.get('video_id')}",
            )
        if author == our_handle:
            inferred = classify_video_metadata(title=card_title)
            reply = build_shared_video_opening_reply(
                matched_our_video=True,
                broker=inferred["broker"],
                cta_intent=inferred["cta_intent"],
                cta_keyword=inferred["cta_keyword"],
                had_admin_turn=had_admin_turn,
            )
            return SharedVideoMatchResult(
                matched_our_video=True,
                tier="tier1_our_author_title_inferred",
                confidence=0.90,
                channel_slug=slug,
                title=card_title,
                broker=inferred["broker"],
                cta_intent=inferred["cta_intent"],
                cta_keyword=inferred["cta_keyword"],
                opening_reply=reply,
                reason="our_author_inferred_from_card_title",
            )
    elif author == our_handle and not cover_image_path:
        # DOM explicitly confirms `@black_liquidity` is the video creator even with empty title & no cover image!
        reply = build_shared_video_opening_reply(
            matched_our_video=True,
            broker="general",
            cta_intent="ขอรับเงินคืนค่าสเปรด",
            cta_keyword="คืนสเปรด",
            had_admin_turn=had_admin_turn,
        )
        return SharedVideoMatchResult(
            matched_our_video=True,
            tier="tier1_our_author_handle_only",
            confidence=0.85,
            channel_slug=slug,
            broker="general",
            cta_intent="ขอรับเงินคืนค่าสเปรด",
            cta_keyword="คืนสเปรด",
            opening_reply=reply,
            reason="our_author_handle_confirmed_in_dom",
        )

    # Tier 2: Gemini Vision Cover Thumbnail Fallback
    if cover_image_path and Path(cover_image_path).is_file():
        eff_env = os.environ if env is None else env
        gemini_key = (eff_env.get("GEMINI_API_KEY") or "").strip()
        openrouter_key = (
            eff_env.get("OPENROUTER_WORKER_API_KEY")
            or eff_env.get("OPENROUTER_API_KEY")
            or ""
        ).strip()
        media_parts = load_inline_media_parts([cover_image_path])
        if media_parts and (gemini_key or openrouter_key):
            compact_cat = [
                {
                    "video_id": str(r.get("video_id") or ""),
                    "cover_text": str(r.get("cover_text") or "")[:100],
                    "title": str(r.get("title") or "")[:110],
                    "broker": str(r.get("broker") or "general"),
                    "cta_intent": str(r.get("cta_intent") or ""),
                }
                for r in catalog[:40]
            ]
            sys_prompt = (
                f"คุณคือระบบจับคู่ภาพปกคลิปวิดีโอที่ลูกค้าแชร์มาในแชท TikTok DM ของช่อง @{our_handle} "
                "ตรวจสอบภาพปกวิดีโอที่แนบมาเทียบกับรายการคลิปของช่องเรา (CATALOG) และสังเกตชื่อช่อง/@handle หรือข้อความพาดหัวบนปก:\n"
                f"1. ถ้าเป็นคลิปของช่อง @{our_handle} (ตรงกับรายการใน CATALOG หรือมีชื่อ @{our_handle} / Black Liquidity / สอนรีเบต Exness, XM, คืนสเปรด ของช่องเรา) "
                'ให้ตอบ JSON: {"action":"reply","confidence":0.92,"bubbles":["matched_our_video|<video_id_หรือ_empty>|<broker:exness|xm|general>|<ข้อความบนปก>"],"reason":"matched_our_channel"}\n'
                f"2. ถ้าเป็นคลิปจากช่องอื่น คลิปตลก เพลง ข่าวทั่วไป หรือไม่แน่ใจว่าเป็นคลิปของช่อง @{our_handle} "
                'ให้ตอบ JSON: {"action":"reply","confidence":0.95,"bubbles":["external_or_unknown||general|<สิ่งที่เห็นสั้นๆ>"],"reason":"not_our_channel"}'
            )
            usr_prompt = "CATALOG:\n" + json.dumps(compact_cat, ensure_ascii=False)
            dec: dict[str, Any] | None = None
            if gemini_key:
                try:
                    dec = call_gemini_generate_content(
                        system_prompt=sys_prompt,
                        user_prompt=usr_prompt,
                        api_key=gemini_key,
                        model=(eff_env.get("CARE_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip(),
                        media_parts=media_parts,
                        http_post_fn=http_post_fn,
                        timeout=30.0,
                    )
                except Exception:
                    dec = None
            if dec is None and openrouter_key:
                try:
                    dec = call_openrouter_chat_completions(
                        system_prompt=sys_prompt,
                        user_prompt=usr_prompt,
                        api_key=openrouter_key,
                        model=(eff_env.get("CARE_OPENROUTER_MODEL") or DEFAULT_OPENROUTER_MODEL).strip(),
                        media_parts=media_parts,
                        http_post_fn=http_post_fn,
                        timeout=30.0,
                    )
                except Exception:
                    dec = None

            if isinstance(dec, dict):
                conf = float(dec.get("confidence") or 0.0)
                raw_line = str((dec.get("bubbles") or [""])[0] or "").strip()
                parts_pipe = [p.strip() for p in raw_line.split("|")]
                verdict = parts_pipe[0].lower() if parts_pipe else ""
                m_vid = parts_pipe[1] if len(parts_pipe) > 1 else ""
                m_brk = parts_pipe[2].lower() if len(parts_pipe) > 2 else "general"
                vis_txt = parts_pipe[3] if len(parts_pipe) > 3 else ""

                if verdict == "matched_our_video" and conf >= min_vision_confidence:
                    hit_row = store.get_video(slug, m_vid) if m_vid else None
                    if hit_row is not None:
                        eff_brk = str(hit_row.get("broker") or "general")
                        eff_cta = str(hit_row.get("cta_intent") or "")
                        eff_kw = str(hit_row.get("cta_keyword") or "")
                        eff_title = str(hit_row.get("title") or "")
                        eff_cover = str(hit_row.get("cover_text") or vis_txt)
                    else:
                        inf = classify_video_metadata(
                            title=vis_txt,
                            cover_text=vis_txt,
                            existing_broker=m_brk if m_brk in ("exness", "xm") else "",
                        )
                        eff_brk = inf["broker"]
                        eff_cta = inf["cta_intent"]
                        eff_kw = inf["cta_keyword"]
                        eff_title = vis_txt
                        eff_cover = vis_txt

                    reply = build_shared_video_opening_reply(
                        matched_our_video=True,
                        broker=eff_brk,
                        cta_intent=eff_cta,
                        cta_keyword=eff_kw,
                        had_admin_turn=had_admin_turn,
                    )
                    return SharedVideoMatchResult(
                        matched_our_video=True,
                        tier="tier2_gemini_vision",
                        confidence=conf,
                        channel_slug=slug,
                        video_id=m_vid,
                        title=eff_title,
                        cover_text=eff_cover,
                        broker=eff_brk,
                        cta_intent=eff_cta,
                        cta_keyword=eff_kw,
                        opening_reply=reply,
                        reason=f"vision_matched({conf:.2f}):{m_vid or vis_txt[:60]}",
                    )

                return SharedVideoMatchResult(
                    matched_our_video=False,
                    tier="tier2_gemini_vision_external",
                    confidence=conf,
                    channel_slug=slug,
                    cover_text=vis_txt,
                    opening_reply=SAFETY_BUFFER_VIDEO_REPLY,
                    reason=f"vision_not_our_video({conf:.2f}):{vis_txt[:60]}",
                )

    return SharedVideoMatchResult(
        matched_our_video=False,
        tier="fallback_safety_buffer",
        confidence=0.0,
        channel_slug=slug,
        video_id=vid,
        title=card_title,
        opening_reply=SAFETY_BUFFER_VIDEO_REPLY,
        reason="unmatched_or_missing_video_metadata",
    )
