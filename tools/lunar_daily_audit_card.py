#!/usr/bin/env python3
"""Daily zero-model LuNar random chat audit card generator & review ingestor (#162).

Schedule: `08:35 TH` daily (`01:35:00 UTC`, `org-lunar-daily-audit-card.timer`).
Zero LLM tokens. Strictly read-only on Care/DM SQLite databases (`mode=ro`).

Workflow:
  1. Stratified 24h sampling (3-5 chats/day) across:
     - `@black_liquidity` TikTok DM (`bl_dm.sqlite3`)
     - `@mypasakon` TikTok DM (`mpk_dm.sqlite3` when present)
     - `@mooniex` LINE OA (`care_runtime.db`)
     - `@484hmkqs` BL LINE OA (`care_bl_runtime.db`)
     across 4 slots: Turn-1/Requests, Mid-thread/Objection/%, MT4/MT5/Closing, Edge/Low-Conf/Silent.
  2. Deduplicates against `state/lunar-audit/sampled_ids.json` and redacts secrets/phones/passwords.
  3. Renders mobile Dark Chat PNG cards (`1080x1350`, customer left, LuNar right) into
     `/opt/MoonieXHQ/Work/lunar-audit/<YYYY-MM-DD>/` and raises 1 `--quiet` `/run` v2 `review` card.
  4. Closed-loop review ingestion (`ingest-review` / `process-ratings`):
     - `5 ★`   -> append sanitized example to `Work/lunar-audit/gold_voice_bank.jsonl`
     - `3-4 ★` -> queue soft voice-distillation note to `coo` mailbox (`kind="report"`)
     - `1-2 ★` -> immediately wake `coo` + `cto` (`kind="blocker"`) requiring root-cause fix
                  and `tools/lunar_replay_ab.py` replay gate; boosts slot sampling weight.
  5. `--weekly-summary --json` emits per-channel `avg_stars` and `low_star_pct` (`1-2★`).
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import quote

try:
    import grp
except ImportError:  # pragma: no cover - Windows
    grp = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
HQ = Path(str(ROOT).replace("\\", "/").split("/worktrees/")[0]).parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WORK_AUDIT_DIR = HQ / "Work" / "lunar-audit"
STATE_AUDIT_DIR = ROOT / "state" / "lunar-audit"
DEFAULT_SAMPLED_IDS = STATE_AUDIT_DIR / "sampled_ids.json"
DEFAULT_SLOT_WEIGHTS = STATE_AUDIT_DIR / "slot_weights.json"
DEFAULT_CARDS_DIR = STATE_AUDIT_DIR / "cards"
DEFAULT_REVIEWS_JSONL = WORK_AUDIT_DIR / "lunar_audit_reviews.jsonl"
DEFAULT_GOLD_BANK_JSONL = WORK_AUDIT_DIR / "gold_voice_bank.jsonl"
DEFAULT_CONFIDENCE_BOOST_JSONL = WORK_AUDIT_DIR / "confidence_boost_bank.jsonl"
DEFAULT_PLUGS_DIR = ROOT / "config" / "lunar-plugs"
DEFAULT_COMMENT_JSONL_DIR = WORK_AUDIT_DIR / "comment-sources"
DEFAULT_RATINGS_JSONL = HQ / "Projects" / "MoonieX" / "Console" / "state" / "run-ratings" / "outcomes-ratings.jsonl"

BKK = timezone(timedelta(hours=7))
SLOTS = ("slot1_turn1", "slot2_mid", "slot3_mt_closing", "slot4_edge")
CARD_WIDTH = 1080
CARD_HEIGHT = 1350
GROUP_MAX_ITEMS = 20
DEFAULT_MAX_UNCERTAIN = 3
COMMENT_OK_STATUSES = ("sent", "retry_ok")

DEFAULT_SOURCES: tuple[dict[str, Any], ...] = (
    {"channel": "@black_liquidity", "kind": "bl_dm", "db": HQ / "Work" / "bl-dm" / "state" / "bl_dm.sqlite3"},
    {"channel": "@mypasakon", "kind": "bl_dm", "db": HQ / "Work" / "mpk-dm" / "state" / "mpk_dm.sqlite3"},
    {"channel": "@mooniex", "kind": "care", "db": HQ / "Work" / "MoonieXCare" / "state" / "care_runtime.db"},
    {"channel": "@484hmkqs", "kind": "care", "db": HQ / "Work" / "MoonieXCare" / "state" / "care_bl_runtime.db"},
)
DEFAULT_COMMENT_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "channel": "@black_liquidity",
        "kind": "actions_db",
        "db": ROOT / "state" / "bl-comment-reply" / "ledger.sqlite3",
        "fallback_db": HQ / "Work" / "bl-comment-reply" / "ledger.sqlite3",
    },
    {
        "channel": "@mypasakon",
        "kind": "actions_db",
        "db": ROOT / "state" / "mpk-comment-reply" / "ledger.sqlite3",
        "fallback_db": HQ / "Work" / "mpk-comment-reply" / "ledger.sqlite3",
    },
)
_SLUG_CHANNEL_MAP = {
    "bl": "@black_liquidity",
    "black_liquidity": "@black_liquidity",
    "mpk": "@mypasakon",
    "mypasakon": "@mypasakon",
    "mooniex": "@mooniex",
}
_BROKER_HINT_RE = re.compile(r"\b(exness|xm)\b", re.IGNORECASE)
_MT_HINT_RE = re.compile(r"\b(?:mt4|mt5)\b", re.IGNORECASE)
_TOKEN_QUERY_RE = re.compile(r"([?&](?:token|key|secret|sig|signature|access_token)=)[^&\s]+", re.IGNORECASE)

_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9._-]{8,}|ghp_[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,}"
    r"|xox[baprs]-[A-Za-z0-9-]{8,}|AKIA[0-9A-Z]{12,}"
    r"|Bearer\s+[A-Za-z0-9._+/=-]{8,}"
    r"|(?:password|passwd|pwd|secret|token|api[_-]?key|pin|รหัสผ่าน|รหัส)\s*[:=]\s*[^\s,;]+)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+66[\s-]?|0)[689]\d[\s-]?\d{3}[\s-]?\d{4}(?!\d)|(?<!\d)0\d{1,2}-\d{3}-\d{4}(?!\d)")
_MT_CLOSING_RE = re.compile(r"\b(?:mt4|mt5|mnvip\d*|qphq\d*|mnfunds|898dy)\b|พอร์ต|เลขบัญชี|รีเบต|โค้ด", re.IGNORECASE)
_CLOSING_STAGES = frozenset({"closing", "closed", "verified", "code_sent", "completed"})
_FONT_REGULAR_CANDIDATES = (
    str(ROOT / "assets" / "fonts" / "IBMPlexSansThai-Regular.ttf"),
    "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf",
    "/usr/share/fonts/truetype/tlwg/Garuda.ttf",
)
_FONT_BOLD_CANDIDATES = (
    str(ROOT / "assets" / "fonts" / "IBMPlexSansThai-SemiBold.ttf"),
    str(ROOT / "assets" / "fonts" / "IBMPlexSansThai-Regular.ttf"),
    "/usr/share/fonts/truetype/noto/NotoSansThai-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf",
    "/usr/share/fonts/truetype/tlwg/Garuda-Bold.ttf",
    "/usr/share/fonts/truetype/tlwg/Garuda.ttf",
)
_FONT_CANDIDATES = _FONT_REGULAR_CANDIDATES


def redact_pii(text: Any) -> str:
    """Redact secrets, passwords, emails, and Thai/international phone numbers."""
    s = str(text or "")
    s = _SECRET_RE.sub("[REDACTED]", s)
    s = _EMAIL_RE.sub("[EMAIL]", s)
    s = _PHONE_RE.sub("[PHONE]", s)
    return s.strip()


def _parse_ts(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    s = str(raw).strip().replace("Z", "+00:00")
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _sompong_gid() -> int | None:
    if grp is None or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    try:
        return grp.getgrnam("sompong").gr_gid
    except (KeyError, OSError):
        return None


def _ensure_audit_group_perms(path: Path, *, is_dir: bool) -> None:
    """Best-effort root:sompong 0750/0640 permissions so COS can read audit outputs."""
    gid = _sompong_gid()
    try:
        if gid is not None and hasattr(os, "chown"):
            os.chown(path, -1, gid)
    except OSError:
        pass
    try:
        os.chmod(path, 0o750 if is_dir else 0o640)
    except OSError:
        pass


def _is_under_audit_dir(path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(WORK_AUDIT_DIR.resolve())
    except OSError:
        return False


def _resolve_coo_session_args() -> list[str]:
    from lib import roles

    coo_sid = str(roles.current_lane_clevel("coo") or "lunar-audit").strip()
    sess = coo_sid if coo_sid.startswith("coo-") else f"coo-{coo_sid}"
    return ["--role", "coo", "--lane", "coo", "--session", sess]


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if _is_under_audit_dir(path):
        _ensure_audit_group_perms(path.parent, is_dir=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
    if _is_under_audit_dir(path):
        _ensure_audit_group_perms(path, is_dir=False)


def _open_ro(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _slug_to_channel(slug: str) -> str:
    clean = re.sub(r"[^a-z0-9_]+", "_", str(slug or "").strip().lower()).strip("_")
    if clean in _SLUG_CHANNEL_MAP:
        return _SLUG_CHANNEL_MAP[clean]
    return f"@{clean}" if clean else "@unknown"


def _norm_channel(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return "@unknown"
    return s if s.startswith("@") else f"@{s}"


def _parse_simple_yaml_map(path: Path) -> dict[str, Any]:
    """Minimal stdlib YAML mapping reader for `config/lunar-plugs/*.yaml`."""
    data: dict[str, Any] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return data
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if val.lower() in ("true", "yes"):
            data[key] = True
        elif val.lower() in ("false", "no"):
            data[key] = False
        elif val.lower() in ("null", "none", "~"):
            data[key] = None
        else:
            data[key] = val
    return data


def _resolve_plug_path(raw: Any) -> Path | None:
    if not raw:
        return None
    p = Path(str(raw))
    return p if p.is_absolute() else (ROOT / p)


def discover_audit_sources(
    *,
    plugs_dir: Path = DEFAULT_PLUGS_DIR,
    hq_dir: Path = HQ,
    root_dir: Path = ROOT,
    comment_jsonl_dir: Path = DEFAULT_COMMENT_JSONL_DIR,
    base_message_sources: Sequence[Mapping[str, Any]] = DEFAULT_SOURCES,
    base_comment_sources: Sequence[Mapping[str, Any]] = DEFAULT_COMMENT_SOURCES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Auto-discover message & comment sources from baselines, `config/lunar-plugs/*.yaml`, and globs."""
    msg_sources: list[dict[str, Any]] = []
    cmt_sources: list[dict[str, Any]] = []
    seen_msg_dbs: set[str] = set()
    seen_cmt_dbs: set[str] = set()

    def _add_msg(channel: str, kind: str, db: Path | None) -> None:
        if db is None:
            return
        key = f"{channel.lower()}::{str(db)}"
        if key in seen_msg_dbs:
            return
        seen_msg_dbs.add(key)
        msg_sources.append({"channel": channel, "kind": kind, "db": db})

    def _add_cmt(channel: str, kind: str, db: Path | None, fallback_db: Path | None = None) -> None:
        if db is None:
            return
        eff_db = db if db.is_file() else (fallback_db if fallback_db and fallback_db.is_file() else db)
        key = f"{channel.lower()}::{str(eff_db)}"
        if key in seen_cmt_dbs:
            return
        seen_cmt_dbs.add(key)
        cmt_sources.append({"channel": channel, "kind": kind, "db": eff_db})

    for s in base_message_sources:
        _add_msg(_norm_channel(str(s["channel"])), str(s["kind"]), Path(s["db"]))
    for s in base_comment_sources:
        fb = Path(s["fallback_db"]) if s.get("fallback_db") else None
        _add_cmt(_norm_channel(str(s["channel"])), str(s["kind"]), Path(s["db"]), fb)

    # 1. Explicit channel plugs in config/lunar-plugs/*.yaml
    if plugs_dir.is_dir():
        for pf in sorted(plugs_dir.glob("*.yaml")):
            cfg = _parse_simple_yaml_map(pf)
            if not cfg or cfg.get("enabled") is False:
                continue
            ch = _norm_channel(str(cfg.get("channel") or cfg.get("handle") or pf.stem))
            if cfg.get("dm_db"):
                _add_msg(ch, "bl_dm", _resolve_plug_path(cfg["dm_db"]))
            if cfg.get("care_db"):
                _add_msg(ch, "care", _resolve_plug_path(cfg["care_db"]))
            if cfg.get("comment_ledger"):
                _add_cmt(ch, "actions_db", _resolve_plug_path(cfg["comment_ledger"]))
            if cfg.get("comment_jsonl"):
                _add_cmt(ch, "jsonl", _resolve_plug_path(cfg["comment_jsonl"]))

    # 2. Auto-discover future DM & Care DBs
    work_dir = hq_dir / "Work"
    if work_dir.is_dir():
        for dm_db in sorted(work_dir.glob("*-dm/state/*_dm.sqlite3")):
            slug = dm_db.parent.parent.name[:-3]
            _add_msg(_slug_to_channel(slug), "bl_dm", dm_db)
        care_state = work_dir / "MoonieXCare" / "state"
        if care_state.is_dir():
            for c_db in sorted(care_state.glob("care*_runtime.db")):
                stem = c_db.stem
                if stem == "care_runtime":
                    ch = "@mooniex"
                elif stem == "care_bl_runtime":
                    ch = "@484hmkqs"
                else:
                    slug = stem.removeprefix("care_").removesuffix("_runtime")
                    ch = _slug_to_channel(slug)
                _add_msg(ch, "care", c_db)

    # 3. Auto-discover future comment-reply SQLite ledgers & JSONL comment logs
    for base in (root_dir / "state", work_dir):
        if not base.is_dir():
            continue
        for led in sorted(base.glob("*-comment-reply/ledger.sqlite3")):
            slug = led.parent.name.removesuffix("-comment-reply")
            _add_cmt(_slug_to_channel(slug), "actions_db", led)
    if comment_jsonl_dir.is_dir():
        for jf in sorted(comment_jsonl_dir.glob("*.jsonl")):
            _add_cmt(_slug_to_channel(jf.stem), "jsonl", jf)

    return msg_sources, cmt_sources


def confidence_tier_of(score: int) -> str:
    if score < 60:
        return "low"
    if score < 80:
        return "medium"
    return "high"


def compute_confidence(
    raw: Mapping[str, Any],
    *,
    escalated: bool = False,
    silent_after_bot: bool = False,
    turn_count: int = 0,
    is_clean_closing: bool = False,
) -> tuple[int, str, str]:
    """Return `(confidence_score 0..100, confidence_tier, confidence_reason)`."""
    raw_score = raw.get("confidence_score")
    if raw_score is not None and not isinstance(raw_score, bool):
        try:
            score = max(0, min(100, int(round(float(raw_score)))))
            reason = str(raw.get("confidence_reason") or "source_confidence_score").strip()[:120]
            return score, confidence_tier_of(score), reason
        except (TypeError, ValueError):
            pass
    if escalated:
        return 38, "low", "escalated: needs_human"
    if silent_after_bot:
        return 54, "low", "silent_after_bot >= 4h"
    if turn_count <= 1 and not is_clean_closing:
        return 65, "medium", "short_or_ambiguous_fallback"
    return 88, "high", "verified_clean_closing_or_reply"


def _sanitize_media_ref(raw_ref: Any) -> str:
    s = _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", str(raw_ref or ""))
    return redact_pii(s)[:240]


def _extract_media_attachments(raw_media: Any, turn_index: int) -> list[dict[str, Any]]:
    """Extract normalized inline media attachments without leaking raw secrets/tokens."""
    if not raw_media:
        return []
    parsed: Any = raw_media
    if isinstance(raw_media, str):
        stripped = raw_media.strip()
        if not stripped or stripped in ("[]", "{}", "null"):
            return []
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = [stripped]
    items = parsed if isinstance(parsed, list) else [parsed]
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            kind = str(item.get("kind") or item.get("type") or "image").strip().lower()
            if kind not in ("image", "video", "clip"):
                kind = "image"
            ref = item.get("path_or_ref") or item.get("path") or item.get("url") or item.get("id") or ""
            label = redact_pii(item.get("label") or item.get("caption") or kind)[:80]
            if ref:
                out.append({
                    "turn_index": int(item.get("turn_index", turn_index)),
                    "kind": kind,
                    "label": label,
                    "path_or_ref": _sanitize_media_ref(ref),
                })
        elif isinstance(item, str) and item.strip():
            low = item.lower()
            kind = "video" if low.endswith((".mp4", ".mov", ".webm")) else "image"
            out.append({
                "turn_index": turn_index,
                "kind": kind,
                "label": Path(item).name[:80],
                "path_or_ref": _sanitize_media_ref(item),
            })
    return out


def _enrich_turns_window(
    bubbles: list[dict[str, Any]],
    *,
    extra_media: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], str, list[int], list[dict[str, Any]]]:
    """Build adaptive 2..6 prior turn window + context_summary + target_turn_indices + media list."""
    total = len(bubbles)
    keep = min(total, 6)
    if total > 2 and keep < 2:
        keep = 2
    window = bubbles[-keep:] if keep else []
    older = bubbles[:-keep] if total > keep else []
    context_summary = ""
    if older:
        older_text = " ".join(str(m.get("text") or "") for m in older)
        broker_m = _BROKER_HINT_RE.search(older_text)
        broker = broker_m.group(1).upper() if broker_m else "unknown"
        has_mt = "yes" if _MT_HINT_RE.search(older_text) else "no"
        context_summary = f"earlier {len(older)} turn(s); broker={broker}; mt5_mentioned={has_mt}"

    # Group consecutive trailing bubbles of the same role as one multi-bubble target turn.
    target_indices: list[int] = []
    if window:
        target_role = window[-1].get("role")
        for idx in range(len(window) - 1, -1, -1):
            if window[idx].get("role") == target_role:
                target_indices.append(idx)
            else:
                break
        target_indices.reverse()

    media_out: list[dict[str, Any]] = []
    offset = total - len(window)
    for m in extra_media or ():
        adj_idx = max(0, int(m.get("turn_index", 0)) - offset)
        media_out.append({**m, "turn_index": adj_idx})
    return window, context_summary, target_indices, media_out


def load_bl_dm_threads(channel: str, db_path: Path, *, since: datetime, now: datetime) -> list[dict[str, Any]]:
    """Load recent 24h TikTok DM threads from a bl_dm ledger (read-only)."""
    if not db_path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        conn = _open_ro(db_path)
    except (sqlite3.Error, OSError):
        return []
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not {"conversations", "messages"} <= tables:
            return []
        msg_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        extra_sel = []
        for col in ("media", "vision_media", "confidence_score", "confidence_reason"):
            if col in msg_cols:
                extra_sel.append(col)
        sel_sql = "SELECT direction, text, ts, first_message" + (
            (", " + ", ".join(extra_sel)) if extra_sel else ""
        ) + " FROM messages WHERE conversation_id = ? ORDER BY ts DESC, id DESC LIMIT 24"
        esc_users: set[str] = set()
        if "escalations" in tables:
            for er in conn.execute("SELECT DISTINCT user_handle FROM escalations").fetchall():
                esc_users.add(str(er["user_handle"] or ""))
        convs = conn.execute(
            "SELECT id, user_handle, stage, needs_human, needs_human_reason, updated_at FROM conversations "
            "WHERE updated_at >= ? ORDER BY updated_at DESC LIMIT 80",
            (_iso_utc(since),),
        ).fetchall()
        for c in convs:
            cid = int(c["id"])
            handle = str(c["user_handle"] or "")
            msgs = conn.execute(sel_sql, (cid,)).fetchall()[::-1]      # the NEWEST 24, oldest first
            if not msgs:
                continue
            bubbles: list[dict[str, Any]] = []
            media_raw: list[dict[str, Any]] = []
            msg_conf: dict[str, Any] = {}
            for m in msgs:
                txt = redact_pii(m["text"])
                if txt:
                    t_idx = len(bubbles)
                    bubbles.append({
                        "role": "customer" if str(m["direction"]) == "in" else "lunar",
                        "text": txt,
                        "ts": str(m["ts"] or ""),
                    })
                    for mcol in ("media", "vision_media"):
                        if mcol in extra_sel and m[mcol]:
                            media_raw.extend(_extract_media_attachments(m[mcol], t_idx))
                if "confidence_score" in extra_sel and m["confidence_score"] is not None:
                    msg_conf["confidence_score"] = m["confidence_score"]
                    if "confidence_reason" in extra_sel and m["confidence_reason"]:
                        msg_conf["confidence_reason"] = m["confidence_reason"]
            if not bubbles:
                continue
            last_ts = _parse_ts(msgs[-1]["ts"]) or _parse_ts(c["updated_at"]) or now
            escalated = bool(c["needs_human"]) or (handle in esc_users)
            silent_after_bot = str(msgs[-1]["direction"]) == "out" and (now - last_ts).total_seconds() >= 4 * 3600
            stage_s = str(c["stage"] or "")
            c_score, c_tier, c_reason = compute_confidence(
                msg_conf,
                escalated=escalated,
                silent_after_bot=silent_after_bot,
                turn_count=len(bubbles),
                is_clean_closing=stage_s.lower() in _CLOSING_STAGES,
            )
            window, ctx_sum, tgt_idx, media_att = _enrich_turns_window(bubbles, extra_media=media_raw)
            out.append({
                "item_kind": "message",
                "channel": channel,
                "thread_id": f"conv-{cid}",
                "stage": stage_s,
                "escalated": escalated,
                "low_confidence": c_tier == "low",
                "confidence_score": c_score,
                "confidence_tier": c_tier,
                "confidence_reason": c_reason,
                "silent_after_bot": silent_after_bot,
                "has_first_message": any(int(m["first_message"] or 0) == 1 for m in msgs),
                "updated_at": _iso_utc(last_ts),
                "messages": window,
                "context_summary": ctx_sum,
                "target_turn_indices": tgt_idx,
                "media_attachments": media_att,
                "turn_count": len(bubbles),
            })
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return out


def _extract_outbox_texts(payload_json: Any) -> list[str]:
    """One string per bubble the customer got: joined, a 3-bubble reply looked like one block (CEO card, 1 Jan 2027)."""
    try:
        obj = json.loads(str(payload_json or "{}"))
    except ValueError:
        return [str(payload_json or "")]
    items = obj if isinstance(obj, list) else (obj.get("messages") if isinstance(obj, Mapping) else None)
    if isinstance(items, list):
        return [str(m["text"]) for m in items if isinstance(m, Mapping) and m.get("text")]
    return [str(obj["text"])] if isinstance(obj, Mapping) and obj.get("text") else []


def _extract_outbox_media(payload_json: Any, turn_index: int) -> list[dict[str, Any]]:
    try:
        obj = json.loads(str(payload_json or "{}"))
    except ValueError:
        return []
    items = obj if isinstance(obj, list) else (obj.get("messages") if isinstance(obj, Mapping) else [])
    out: list[dict[str, Any]] = []
    for it in items or ():
        if isinstance(it, Mapping) and str(it.get("type") or "").lower() in ("image", "video"):
            out.extend(_extract_media_attachments(it, turn_index))
    return out


_CHANNEL_ACCOUNT_MAP = {
    "@484hmkqs": "black_liquidity",
    "@black_liquidity": "black_liquidity",
    "@mooniex": "mooniex",
    "@mypasakon": "mypasakon",
}
_OUTBOUND_ROLES = frozenset({"out", "outbound", "self", "bot", "lunar", "assistant", "admin"})
DEFAULT_APPROVED_DIR = HQ / "Work" / "MoonieXCare" / "approved"


def _norm_name_key(raw: Any) -> str:
    return " ".join(str(raw or "").split()).strip().casefold()


def _dedupe_turn_list(msgs: list[dict[str, Any]], *, window_s: float = 60.0) -> list[dict[str, Any]]:
    """Deduplicate identical `(role, normalized_text)` turns within ±`window_s` seconds."""
    ordered = sorted(msgs, key=lambda m: str(m.get("ts") or ""))
    kept: list[dict[str, Any]] = []
    for msg in ordered:
        role = str(msg.get("role") or "")
        norm_txt = " ".join(str(msg.get("text") or "").split())
        ts_dt = _parse_ts(msg.get("ts"))
        dup = False
        for prev in reversed(kept):
            if str(prev.get("role") or "") != role:
                continue
            prev_txt = " ".join(str(prev.get("text") or "").split())
            if prev_txt != norm_txt:
                continue
            prev_dt = _parse_ts(prev.get("ts"))
            if ts_dt is None or prev_dt is None or abs((ts_dt - prev_dt).total_seconds()) <= window_s:
                dup = True
                break
        if not dup:
            kept.append(msg)
    return kept


def load_care_threads(
    channel: str,
    db_path: Path,
    *,
    since: datetime,
    now: datetime,
    approved_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Load recent 24h LINE OA threads from a Care SQLite DB (read-only), merging approved sent.json."""
    if not db_path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        conn = _open_ro(db_path)
    except (sqlite3.Error, OSError):
        return []
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        by_cust: dict[str, list[dict[str, Any]]] = defaultdict(list)
        media_by_cust: dict[str, list[dict[str, Any]]] = defaultdict(list)
        name_to_cids: dict[str, set[str]] = defaultdict(set)
        esc_custs: set[str] = set()
        if "care_escalations" in tables:
            e_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(care_escalations)").fetchall()}
            e_sel = "customer_id" + (", display_name" if "display_name" in e_cols else "")
            for er in conn.execute(f"SELECT {e_sel} FROM care_escalations").fetchall():
                cid_e = str(er["customer_id"] or "").strip()
                if cid_e:
                    esc_custs.add(cid_e)
                    if "display_name" in e_cols and er["display_name"]:
                        name_to_cids[_norm_name_key(er["display_name"])].add(cid_e)
        if "care_queue" in tables:
            q_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(care_queue)").fetchall()}
            extra_q = [c for c in ("media", "display_name") if c in q_cols]
            q_sql = (
                "SELECT customer_id, text, received_at"
                + (", " + ", ".join(extra_q) if extra_q else "")
                + " FROM care_queue WHERE received_at >= ? ORDER BY received_at DESC LIMIT 200"
            )
            for r in conn.execute(q_sql, (_iso_utc(since),)).fetchall()[::-1]:
                cid_s = str(r["customer_id"])
                txt = redact_pii(r["text"])
                if txt:
                    by_cust[cid_s].append({"role": "customer", "text": txt, "ts": str(r["received_at"] or "")})
                if "media" in q_cols and r["media"]:
                    media_by_cust[cid_s].extend(_extract_media_attachments(r["media"], max(0, len(by_cust[cid_s]) - 1)))
                if "display_name" in q_cols and r["display_name"]:
                    name_to_cids[_norm_name_key(r["display_name"])].add(cid_s)
            if "display_name" in q_cols:
                for nr in conn.execute("SELECT DISTINCT customer_id, display_name FROM care_queue").fetchall():
                    if nr["customer_id"] and nr["display_name"]:
                        name_to_cids[_norm_name_key(nr["display_name"])].add(str(nr["customer_id"]).strip())
        if "care_outbox" in tables:
            o_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(care_outbox)").fetchall()}
            extra_o = ", recipient_display_name" if "recipient_display_name" in o_cols else ""
            for r in conn.execute(
                f"SELECT recipient_id, payload_json, sent_at, created_at{extra_o} FROM care_outbox "
                "WHERE created_at >= ? ORDER BY created_at DESC LIMIT 200",
                (_iso_utc(since),),
            ).fetchall()[::-1]:
                cid_s = str(r["recipient_id"])
                if extra_o and r["recipient_display_name"]:
                    name_to_cids[_norm_name_key(r["recipient_display_name"])].add(cid_s)
                for bubble in _extract_outbox_texts(r["payload_json"]):
                    txt = redact_pii(bubble)
                    if txt:
                        by_cust[cid_s].append({
                            "role": "lunar",
                            "text": txt,
                            "ts": str(r["sent_at"] or r["created_at"] or ""),
                        })
                media_by_cust[cid_s].extend(
                    _extract_outbox_media(r["payload_json"], max(0, len(by_cust[cid_s]) - 1))
                )
        for tbl_name in ("care_messages", "care_turns"):
            if tbl_name not in tables:
                continue
            m_cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({tbl_name})").fetchall()}
            cid_col = next((c for c in ("customer_id", "recipient_id") if c in m_cols), None)
            role_col = next((c for c in ("direction", "role", "side") if c in m_cols), None)
            txt_col = next((c for c in ("text", "body", "content") if c in m_cols), None)
            ts_col = next((c for c in ("sent_at", "created_at", "ts") if c in m_cols), None)
            name_col = next((c for c in ("display_name", "customer_name", "recipient_display_name") if c in m_cols), None)
            if not (cid_col and role_col and txt_col and ts_col):
                continue
            sel = [cid_col, role_col, txt_col, ts_col] + ([name_col] if name_col else [])
            for mr in conn.execute(
                f"SELECT {', '.join(sel)} FROM {tbl_name} WHERE {ts_col} >= ? ORDER BY {ts_col} DESC LIMIT 300",
                (_iso_utc(since),),
            ).fetchall()[::-1]:
                cid_s = str(mr[cid_col] or "").strip()
                if not cid_s:
                    continue
                if name_col and mr[name_col]:
                    name_to_cids[_norm_name_key(mr[name_col])].add(cid_s)
                if str(mr[role_col] or "").strip().lower() not in _OUTBOUND_ROLES:
                    continue
                txt = redact_pii(mr[txt_col])
                if txt:
                    by_cust[cid_s].append({"role": "lunar", "text": txt, "ts": str(mr[ts_col] or "")})

        # Merge CEO-approved replies persisted in approved/<key>/sent.json (covers legacy RUN cards too).
        eff_approved = approved_dir
        if eff_approved is None and "MoonieXCare" in str(db_path):
            eff_approved = DEFAULT_APPROVED_DIR
        want_account = _CHANNEL_ACCOUNT_MAP.get(channel.strip().lower(), "")
        if eff_approved is not None and eff_approved.is_dir():
            for sent_file in sorted(eff_approved.glob("*/sent.json")):
                if sent_file.is_symlink():
                    continue
                rec = _read_json(sent_file, None)
                if not isinstance(rec, dict):
                    continue
                rec_acct = str(rec.get("account") or "").strip().lower()
                if want_account and rec_acct and rec_acct != want_account:
                    continue
                ts_dt = _parse_ts(rec.get("sent_at"))
                if ts_dt is None or ts_dt < since:
                    continue
                matched_cids = sorted(name_to_cids.get(_norm_name_key(rec.get("name")), ()))
                if not matched_cids:
                    continue
                texts = [redact_pii(t) for t in (rec.get("texts") or ()) if redact_pii(t)]
                if not texts:
                    continue
                for cid_s in matched_cids:
                    by_cust[cid_s].extend({"role": "lunar", "text": t, "ts": _iso_utc(ts_dt)} for t in texts)

        for cust_id, msgs in by_cust.items():
            deduped = _dedupe_turn_list(msgs)
            if not deduped:
                continue
            last_ts = _parse_ts(deduped[-1]["ts"]) or now
            escalated = cust_id in esc_custs
            silent_after_bot = deduped[-1]["role"] == "lunar" and (now - last_ts).total_seconds() >= 4 * 3600
            c_score, c_tier, c_reason = compute_confidence(
                {},
                escalated=escalated,
                silent_after_bot=silent_after_bot,
                turn_count=len(deduped),
                is_clean_closing=len(deduped) >= 2 and not escalated and not silent_after_bot,
            )
            window, ctx_sum, tgt_idx, media_att = _enrich_turns_window(deduped, extra_media=media_by_cust.get(cust_id))
            out.append({
                "item_kind": "message",
                "channel": channel,
                "thread_id": f"cust-{cust_id[:12]}",
                "stage": "",
                "escalated": escalated,
                "low_confidence": c_tier == "low",
                "confidence_score": c_score,
                "confidence_tier": c_tier,
                "confidence_reason": c_reason,
                "silent_after_bot": silent_after_bot,
                "has_first_message": len(deduped) <= 2,
                "updated_at": _iso_utc(last_ts),
                "messages": window,
                "context_summary": ctx_sum,
                "target_turn_indices": tgt_idx,
                "media_attachments": media_att,
                "turn_count": len(deduped),
            })
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return out


def load_comment_ledger_replies(
    channel: str,
    db_path: Path,
    *,
    since: datetime,
    now: datetime,
) -> list[dict[str, Any]]:
    """Load recent 24h bot comment replies from a `desktop_ops` `actions` SQLite ledger (read-only)."""
    import hashlib

    if not db_path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        conn = _open_ro(db_path)
    except (sqlite3.Error, OSError):
        return []
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "actions" not in tables:
            return []
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(actions)").fetchall()}
        if not {"kind", "status", "text"} <= cols:
            return []
        ts_col = "updated_at" if "updated_at" in cols else ("created_at" if "created_at" in cols else ("ts" if "ts" in cols else ""))
        if not ts_col:
            return []
        sel = [c for c in ("subject", "author", "context", "comment_text", "post_title", "text", "confidence_score", "confidence_reason", ts_col) if c in cols]
        ph_ok = ",".join("?" for _ in COMMENT_OK_STATUSES)
        rows = conn.execute(
            f"SELECT {', '.join(sel)} FROM actions "
            f"WHERE kind = 'reply' AND status IN ({ph_ok}) AND {ts_col} >= ? "
            f"ORDER BY {ts_col} DESC LIMIT 120",
            (*COMMENT_OK_STATUSES, _iso_utc(since)),
        ).fetchall()
        for r in rows:
            rd = dict(r)
            # `context` is the clip's id, never the viewer's words: on 2027-01-01 a card showed the CEO a clip id as
            # the customer's comment. A row without comment_text cannot be judged, so it is not sampled.
            viewer_raw = str(rd.get("comment_text") or "").strip()
            reply_raw = str(rd.get("text") or "").strip()
            if not viewer_raw or not reply_raw:
                continue
            ts_dt = _parse_ts(rd.get(ts_col)) or now
            ts_iso = _iso_utc(ts_dt)
            viewer_txt = redact_pii(viewer_raw)
            reply_txt = redact_pii(reply_raw)
            post_title = redact_pii(rd.get("post_title") or rd.get("context") or "")[:120]
            author = redact_pii(rd.get("author") or "")[:60]
            subj = str(rd.get("subject") or "").strip()
            if not subj:
                subj = hashlib.sha1(f"{viewer_txt}|{reply_txt}|{ts_iso}".encode("utf-8")).hexdigest()[:12]
            c_score, c_tier, c_reason = compute_confidence(
                rd,
                escalated=False,
                silent_after_bot=False,
                turn_count=2,
                is_clean_closing=True,
            )
            out.append({
                "item_kind": "comment",
                "channel": channel,
                "thread_id": f"cmt-{subj}",
                "dedupe_key": f"comment:{channel}:{subj}",
                "slot": "comment_public",
                "post_title": post_title,
                "author": author,
                "comment_text": viewer_txt,
                "reply_text": reply_txt,
                "confidence_score": c_score,
                "confidence_tier": c_tier,
                "confidence_reason": c_reason,
                "low_confidence": c_tier == "low",
                "escalated": False,
                "silent_after_bot": False,
                "updated_at": ts_iso,
                "messages": [
                    {"role": "customer", "text": viewer_txt, "ts": ts_iso},
                    {"role": "lunar", "text": reply_txt, "ts": ts_iso},
                ],
                "context_summary": post_title,
                "target_turn_indices": [1],
                "media_attachments": [],
                "turn_count": 2,
            })
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return out


def load_comment_jsonl_replies(
    jsonl_path: Path,
    *,
    default_channel: str = "@unknown",
    since: datetime,
    now: datetime,
) -> list[dict[str, Any]]:
    """Load recent 24h public comment replies from an external JSONL log (e.g., YT/FB)."""
    import hashlib

    if not jsonl_path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        lines = jsonl_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw_line in lines:
        if not raw_line.strip():
            continue
        try:
            rec = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(rec, Mapping):
            continue
        viewer_raw = str(rec.get("comment_text") or "").strip()
        reply_raw = str(rec.get("reply_text") or "").strip()
        ts_dt = _parse_ts(rec.get("ts"))
        if not viewer_raw or not reply_raw or ts_dt is None or ts_dt < since:
            continue
        ch = _norm_channel(str(rec.get("channel") or default_channel))
        ts_iso = _iso_utc(ts_dt)
        viewer_txt = redact_pii(viewer_raw)
        reply_txt = redact_pii(reply_raw)
        post_title = redact_pii(rec.get("post_title") or "")[:120]
        author = redact_pii(rec.get("author") or "")[:60]
        cid = str(rec.get("comment_id") or "").strip()
        if not cid:
            cid = hashlib.sha1(f"{viewer_txt}|{reply_txt}|{ts_iso}".encode("utf-8")).hexdigest()[:12]
        c_score, c_tier, c_reason = compute_confidence(
            rec,
            escalated=False,
            silent_after_bot=False,
            turn_count=2,
            is_clean_closing=True,
        )
        out.append({
            "item_kind": "comment",
            "channel": ch,
            "thread_id": f"cmt-{cid}",
            "dedupe_key": f"comment:{ch}:{cid}",
            "slot": "comment_public",
            "post_title": post_title,
            "author": author,
            "comment_text": viewer_txt,
            "reply_text": reply_txt,
            "confidence_score": c_score,
            "confidence_tier": c_tier,
            "confidence_reason": c_reason,
            "low_confidence": c_tier == "low",
            "escalated": False,
            "silent_after_bot": False,
            "updated_at": ts_iso,
            "messages": [
                {"role": "customer", "text": viewer_txt, "ts": ts_iso},
                {"role": "lunar", "text": reply_txt, "ts": ts_iso},
            ],
            "context_summary": post_title,
            "target_turn_indices": [1],
            "media_attachments": _extract_media_attachments(rec.get("media_attachments"), 0),
            "turn_count": 2,
        })
    return out


def load_recent_comments(
    *,
    comment_sources: Sequence[Mapping[str, Any]] = DEFAULT_COMMENT_SOURCES,
    now: datetime | None = None,
    lookback_hours: int = 24,
) -> list[dict[str, Any]]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since = ref_now - timedelta(hours=lookback_hours)
    all_comments: list[dict[str, Any]] = []
    for src in comment_sources:
        ch = _norm_channel(str(src["channel"]))
        db = Path(src["db"])
        if src.get("kind") == "jsonl":
            all_comments.extend(load_comment_jsonl_replies(db, default_channel=ch, since=since, now=ref_now))
        else:
            if not db.is_file() and src.get("fallback_db"):
                db = Path(src["fallback_db"])
            all_comments.extend(load_comment_ledger_replies(ch, db, since=since, now=ref_now))
    return all_comments


def load_recent_threads(
    *,
    sources: Sequence[Mapping[str, Any]] = DEFAULT_SOURCES,
    now: datetime | None = None,
    lookback_hours: int = 24,
) -> list[dict[str, Any]]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since = ref_now - timedelta(hours=lookback_hours)
    all_threads: list[dict[str, Any]] = []
    for src in sources:
        ch = str(src["channel"])
        db = Path(src["db"])
        if src["kind"] == "bl_dm":
            all_threads.extend(load_bl_dm_threads(ch, db, since=since, now=ref_now))
        else:
            all_threads.extend(load_care_threads(ch, db, since=since, now=ref_now))
    return all_threads


def classify_slot(thread: Mapping[str, Any]) -> str:
    """Assign a thread to one of the 4 stratified daily audit slots."""
    if thread.get("escalated") or thread.get("low_confidence") or thread.get("silent_after_bot"):
        return "slot4_edge"
    stage = str(thread.get("stage") or "").strip().lower()
    joined = " ".join(str(m.get("text") or "") for m in (thread.get("messages") or ()))
    if stage in _CLOSING_STAGES or _MT_CLOSING_RE.search(joined):
        return "slot3_mt_closing"
    if int(thread.get("turn_count") or len(thread.get("messages") or ())) <= 2 or thread.get("has_first_message"):
        return "slot1_turn1"
    return "slot2_mid"


def sample_threads(
    threads: Iterable[Mapping[str, Any]],
    *,
    sampled_ids: set[str] | None = None,
    slot_weights: Mapping[str, float] | None = None,
    max_cases: int = 5,
) -> list[dict[str, Any]]:
    """Deterministic stratified sampler picking 1 per slot first, then weighted extras."""
    seen = set(sampled_ids or ())
    weights = {s: max(0.1, float((slot_weights or {}).get(s, 1.0))) for s in SLOTS}
    buckets: dict[str, list[dict[str, Any]]] = {s: [] for s in SLOTS}

    for raw in threads:
        key = f"{raw.get('channel')}:{raw.get('thread_id')}"
        if key in seen:
            continue
        item = dict(raw)
        item["messages"] = [
            {**m, "text": redact_pii(m.get("text"))}
            for m in (raw.get("messages") or ())
        ]
        slot = classify_slot(item)
        item["slot"] = slot
        item["dedupe_key"] = key
        buckets[slot].append(item)

    for s in SLOTS:
        buckets[s].sort(key=lambda t: str(t.get("updated_at") or ""), reverse=True)

    picked: list[dict[str, Any]] = []
    used_keys: set[str] = set()
    used_channels: dict[str, int] = defaultdict(int)

    # Pass 1: 1 case from each non-empty slot, prioritizing underrepresented channels.
    for slot in sorted(SLOTS, key=lambda s: (-weights[s], s)):
        if len(picked) >= max_cases:
            break
        candidates = [t for t in buckets[slot] if t["dedupe_key"] not in used_keys]
        if not candidates:
            continue
        candidates.sort(key=lambda t: (used_channels[str(t.get("channel"))], -_ts_sort_key(t.get("updated_at"))))
        chosen = candidates[0]
        picked.append(chosen)
        used_keys.add(chosen["dedupe_key"])
        used_channels[str(chosen.get("channel"))] += 1

    # Pass 2: fill up to max_cases preferring higher slot_weight and channel diversity.
    while len(picked) < max_cases:
        remaining = [
            t for s in SLOTS for t in buckets[s]
            if t["dedupe_key"] not in used_keys
        ]
        if not remaining:
            break
        remaining.sort(
            key=lambda t: (
                -weights[t["slot"]],
                used_channels[str(t.get("channel"))],
                -_ts_sort_key(t.get("updated_at")),
            )
        )
        chosen = remaining[0]
        picked.append(chosen)
        used_keys.add(chosen["dedupe_key"])
        used_channels[str(chosen.get("channel"))] += 1

    return picked


def _ts_sort_key(raw: Any) -> float:
    dt = _parse_ts(raw)
    return dt.timestamp() if dt is not None else 0.0


def _assert_font_has_thai(font) -> None:
    """Fail closed if a font lacks Thai glyph U+0E01 ('ก') instead of drawing tofu boxes."""
    ko_mask = font.getmask("ก")
    notdef_mask = font.getmask("\uffff")
    if ko_mask.size[0] <= 0 or bytes(ko_mask) == bytes(notdef_mask):
        raise RuntimeError("No Thai-capable font found (missing U+0E01 glyph 'ก')")


def _load_font(size: int, *, bold: bool = False, candidates: Sequence[str | Path] | None = None):
    from PIL import ImageFont

    pool = candidates if candidates is not None else (_FONT_BOLD_CANDIDATES if bold else _FONT_REGULAR_CANDIDATES)
    for cand in pool:
        cand_s = str(cand)
        if not os.path.isfile(cand_s):
            continue
        try:
            font = ImageFont.truetype(cand_s, size=size)
            _assert_font_has_thai(font)
            return font
        except (OSError, RuntimeError):
            continue
    raise RuntimeError("No Thai-capable font found (missing U+0E01 glyph 'ก')")


def _format_ts_th(raw: Any) -> str:
    dt = _parse_ts(raw)
    if dt is None:
        return "unknown TH"
    return f"{dt.astimezone(BKK):%Y-%m-%d %H:%M} TH"


def _is_thai_leading_vowel(ch: str) -> bool:
    return bool(ch) and (0x0E40 <= ord(ch) <= 0x0E44)


def _is_thai_combining_or_dependent(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    return cp == 0x0E31 or (0x0E33 <= cp <= 0x0E3A) or (0x0E47 <= cp <= 0x0E4E)


def _sanitize_render_text(text: str, font) -> str:
    """Strip emojis and unrenderable .notdef glyphs so Pillow never draws tofu boxes."""
    s = str(text or "")
    if not s:
        return ""
    getmask = getattr(font, "getmask", None)
    notdef_bytes = bytes(getmask(chr(0xFFFF))) if callable(getmask) else b""
    out: list[str] = []
    for ch in s:
        if ch in ("\n", "\r", "\t", " "):
            out.append(" " if ch == "\t" else ch)
            continue
        cp = ord(ch)
        # Drop zero-width joiners, variation selectors, and BOM/format controls.
        if (0x200B <= cp <= 0x200F) or cp in (0x2060, 0x20E3, 0xFE0E, 0xFE0F, 0xFEFF):
            continue
        if callable(getmask) and cp > 0x7E:
            try:
                mask = getmask(ch)
                if notdef_bytes and bytes(mask) == notdef_bytes:
                    continue
            except Exception:
                continue
        out.append(ch)
    return "".join(out)


def _truncate_pixel_width(draw, text: str, font, max_w: int) -> str:
    s = _sanitize_render_text(str(text or ""), font)
    if max_w <= 0:
        return ""
    bbox = draw.textbbox((0, 0), s, font=font)
    if (bbox[2] - bbox[0]) <= max_w and bbox[2] <= max_w:
        return s
    ell = "..."
    lo, hi = 0, len(s)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = s[:mid].rstrip() + ell
        bb = draw.textbbox((0, 0), cand, font=font)
        if (bb[2] - bb[0]) <= max_w and bb[2] <= max_w:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _wrap_lines(draw, text: str, font, max_w: int) -> list[str]:
    clean = _sanitize_render_text(text or "", font)
    lines: list[str] = []
    for para in clean.splitlines() or [""]:
        if not para:
            lines.append("")
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            bbox = draw.textbbox((0, 0), cand, font=font)
            if (bbox[2] - bbox[0]) <= max_w or not cur:
                cur = cand
                continue
            # Prefer breaking on a recent space; otherwise avoid stranding Thai leading vowels
            # (เ แ โ ไ ใ) at the end of `cur` or splitting combining marks onto the next line.
            sp = cur.rfind(" ")
            if sp >= max(1, int(len(cur) * 0.45)):
                lines.append(cur[:sp].rstrip())
                cur = (cur[sp + 1 :] + ch).lstrip()
                continue
            carry = ch
            while len(cur) > 1 and _is_thai_combining_or_dependent(carry[0]):
                carry = cur[-1] + carry
                cur = cur[:-1]
            while len(cur) > 1 and _is_thai_leading_vowel(cur[-1]):
                carry = cur[-1] + carry
                cur = cur[:-1]
            lines.append(cur)
            cur = carry
        if cur:
            lines.append(cur)
    return lines[:8]


def sample_per_channel_items(
    messages: Iterable[Mapping[str, Any]],
    comments: Iterable[Mapping[str, Any]] = (),
    *,
    sampled_ids: set[str] | None = None,
    slot_weights: Mapping[str, float] | None = None,
    date_str: str = "",
    max_uncertain: int = DEFAULT_MAX_UNCERTAIN,
    max_total: int = GROUP_MAX_ITEMS,
) -> list[dict[str, Any]]:
    """Auto-scaling sampler: 1 message + 1 public comment per active channel + up to N uncertain items."""
    seen = set(sampled_ids or ())
    weights = {s: max(0.1, float((slot_weights or {}).get(s, 1.0))) for s in SLOTS}
    dt_day = _parse_ts(f"{date_str}T00:00:00Z") if date_str else None
    day_ord = dt_day.timetuple().tm_yday if dt_day else 0

    msg_by_ch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in messages:
        ch = _norm_channel(str(raw.get("channel") or "@unknown"))
        key = str(raw.get("dedupe_key") or f"{ch}:{raw.get('thread_id')}")
        if key in seen:
            continue
        item = dict(raw)
        item["channel"] = ch
        item["item_kind"] = "message"
        item["messages"] = [{**m, "text": redact_pii(m.get("text"))} for m in (raw.get("messages") or ())]
        if "confidence_score" not in item or "confidence_tier" not in item:
            c_score, c_tier, c_reason = compute_confidence(
                item,
                escalated=bool(item.get("escalated")),
                silent_after_bot=bool(item.get("silent_after_bot")),
                turn_count=int(item.get("turn_count") or len(item["messages"])),
            )
            item["confidence_score"] = c_score
            item["confidence_tier"] = c_tier
            item["confidence_reason"] = c_reason
        item["slot"] = classify_slot(item)
        item["dedupe_key"] = key
        msg_by_ch[ch].append(item)

    cmt_by_ch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in comments:
        ch = _norm_channel(str(raw.get("channel") or "@unknown"))
        key = str(raw.get("dedupe_key") or f"comment:{ch}:{raw.get('thread_id')}")
        if key in seen:
            continue
        item = dict(raw)
        item["channel"] = ch
        item["item_kind"] = "comment"
        item["slot"] = "comment_public"
        item["dedupe_key"] = key
        item["comment_text"] = redact_pii(item.get("comment_text") or "")
        item["reply_text"] = redact_pii(item.get("reply_text") or "")
        item["messages"] = [{**m, "text": redact_pii(m.get("text"))} for m in (raw.get("messages") or ())]
        if "confidence_score" not in item or "confidence_tier" not in item:
            c_score, c_tier, c_reason = compute_confidence(item, turn_count=2, is_clean_closing=True)
            item["confidence_score"] = c_score
            item["confidence_tier"] = c_tier
            item["confidence_reason"] = c_reason
        cmt_by_ch[ch].append(item)

    picked: list[dict[str, Any]] = []
    used_keys: set[str] = set()
    all_channels = sorted(set(msg_by_ch) | set(cmt_by_ch))

    # Bucket 1 & 2: 1 Message + 1 Public Comment per active channel.
    for ch_idx, ch in enumerate(all_channels):
        if len(picked) >= max_total:
            break
        m_cands = msg_by_ch.get(ch, [])
        if m_cands:
            pref_slot = SLOTS[(day_ord + ch_idx) % len(SLOTS)]
            m_cands.sort(
                key=lambda t: (
                    0 if t["slot"] == pref_slot else 1,
                    -weights[t["slot"]],
                    -_ts_sort_key(t.get("updated_at")),
                )
            )
            chosen_m = m_cands[0]
            picked.append(chosen_m)
            used_keys.add(chosen_m["dedupe_key"])
        if len(picked) >= max_total:
            break
        c_cands = cmt_by_ch.get(ch, [])
        if c_cands:
            c_cands.sort(key=lambda t: -_ts_sort_key(t.get("updated_at")))
            chosen_c = c_cands[0]
            picked.append(chosen_c)
            used_keys.add(chosen_c["dedupe_key"])

    # Bucket 3: up to `max_uncertain` low-confidence / escalated / silent cases across channels.
    if max_uncertain > 0 and len(picked) < max_total:
        uncertain_pool = [
            dict(t, item_kind="uncertain")
            for pool in (*msg_by_ch.values(), *cmt_by_ch.values())
            for t in pool
            if t["dedupe_key"] not in used_keys
            and (
                str(t.get("confidence_tier") or "") == "low"
                or int(t.get("confidence_score") or 100) < 60
                or bool(t.get("escalated"))
                or bool(t.get("silent_after_bot"))
            )
        ]
        uncertain_pool.sort(
            key=lambda t: (
                int(t.get("confidence_score") or 50),
                -_ts_sort_key(t.get("updated_at")),
            )
        )
        for item in uncertain_pool[: min(max_uncertain, max_total - len(picked))]:
            picked.append(item)
            used_keys.add(item["dedupe_key"])

    return picked


def render_chat_card_png(case: Mapping[str, Any], out_path: Path) -> Path:
    """Render a 1080x1350 pluggable Dark Chat PNG card (customer left, LuNar right)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), (14, 17, 22))
    draw = ImageDraw.Draw(img)

    # Header bar (clean pluggable layout; final visual theme awaits CMO mockup choice).
    draw.rectangle([0, 0, CARD_WIDTH, 152], fill=(23, 28, 36))
    font_badge = _load_font(22, bold=True)
    font_title = _load_font(36, bold=True)
    font_sub = _load_font(23)
    font_msg = _load_font(30)

    is_uncertain = str(case.get("item_kind") or "") == "uncertain"
    badge_txt = "UNCERTAIN / LOW-CONF" if is_uncertain else "1:1 CHAT / DM"
    badge_bg = (146, 76, 18) if is_uncertain else (21, 96, 72)
    draw.rounded_rectangle([48, 22, 360 if is_uncertain else 270, 58], radius=12, fill=badge_bg)
    draw.text((64, 27), badge_txt, fill=(242, 248, 245), font=font_badge)

    c_score = case.get("confidence_score")
    c_tier = str(case.get("confidence_tier") or "").upper()
    if c_score is not None:
        pill_bg = (146, 52, 42) if c_tier == "LOW" else ((128, 98, 24) if c_tier == "MEDIUM" else (24, 92, 68))
        draw.rounded_rectangle([CARD_WIDTH - 250, 22, CARD_WIDTH - 48, 58], radius=12, fill=pill_bg)
        draw.text((CARD_WIDTH - 230, 27), f"{c_tier} {int(c_score)}%", fill=(248, 250, 252), font=font_badge)

    channel = str(case.get("channel") or "unknown")
    slot = str(case.get("slot") or "")
    ts_label = _format_ts_th(case.get("updated_at"))
    title_max_w = (CARD_WIDTH - 310) if c_score is not None else (CARD_WIDTH - 96)
    title_line = _truncate_pixel_width(draw, f"{channel}  ·  {slot}", font_title, title_max_w)
    draw.text((48, 68), title_line, fill=(240, 244, 248), font=font_title)
    sub_line = f"LuNar Daily Audit  ·  {ts_label}"
    if case.get("context_summary"):
        sub_line += f"  ·  {str(case['context_summary'])}"
    sub_line = _truncate_pixel_width(draw, sub_line, font_sub, CARD_WIDTH - 96)
    draw.text((48, 114), sub_line, fill=(154, 167, 184), font=font_sub)

    y = 180
    max_bubble_w = 760
    pad_x, pad_y = 26, 18
    for msg in (case.get("messages") or ())[:8]:
        role = str(msg.get("role") or "customer")
        text = redact_pii(msg.get("text"))
        lines = _wrap_lines(draw, text, font_msg, max_bubble_w - pad_x * 2)
        line_h = 40
        text_w = max((draw.textbbox((0, 0), ln, font=font_msg)[2] for ln in lines), default=120)
        bw = min(max_bubble_w, max(180, text_w + pad_x * 2))
        bh = len(lines) * line_h + pad_y * 2
        if y + bh > CARD_HEIGHT - 60:
            break
        if role == "lunar":
            x0 = CARD_WIDTH - 48 - bw
            bg = (21, 76, 59)
            fg = (232, 250, 242)
            label = "LuNar"
            lx = x0
        else:
            x0 = 48
            bg = (35, 42, 53)
            fg = (235, 240, 246)
            label = "Customer"
            lx = x0
        draw.text((lx, y), label, fill=(134, 148, 166), font=font_sub)
        y += 30
        draw.rounded_rectangle([x0, y, x0 + bw, y + bh], radius=24, fill=bg)
        ty = y + pad_y
        for ln in lines:
            draw.text((x0 + pad_x, ty), ln, fill=fg, font=font_msg)
            ty += line_h
        y += bh + 28

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    if _is_under_audit_dir(out_path):
        _ensure_audit_group_perms(out_path.parent, is_dir=True)
        _ensure_audit_group_perms(out_path, is_dir=False)
    return out_path


def render_comment_card_png(case: Mapping[str, Any], out_path: Path) -> Path:
    """Render a 1080x1350 pluggable Dark PUBLIC COMMENT PNG card (viewer left, bot reply right)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), (14, 17, 22))
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, CARD_WIDTH, 168], fill=(23, 28, 36))
    font_badge = _load_font(22, bold=True)
    font_title = _load_font(36, bold=True)
    font_sub = _load_font(23)
    font_msg = _load_font(32)

    draw.rounded_rectangle([48, 22, 310, 58], radius=12, fill=(36, 99, 178))
    draw.text((66, 27), "PUBLIC COMMENT", fill=(238, 246, 255), font=font_badge)

    c_score = case.get("confidence_score")
    c_tier = str(case.get("confidence_tier") or "").upper()
    if c_score is not None:
        pill_bg = (146, 52, 42) if c_tier == "LOW" else ((128, 98, 24) if c_tier == "MEDIUM" else (24, 92, 68))
        draw.rounded_rectangle([CARD_WIDTH - 250, 22, CARD_WIDTH - 48, 58], radius=12, fill=pill_bg)
        draw.text((CARD_WIDTH - 230, 27), f"{c_tier} {int(c_score)}%", fill=(248, 250, 252), font=font_badge)

    channel = str(case.get("channel") or "unknown")
    ts_label = _format_ts_th(case.get("updated_at"))
    title_max_w = (CARD_WIDTH - 310) if c_score is not None else (CARD_WIDTH - 96)
    title_line = _truncate_pixel_width(draw, f"{channel}  ·  {ts_label}", font_title, title_max_w)
    draw.text((48, 68), title_line, fill=(240, 244, 248), font=font_title)
    post_ctx = redact_pii(case.get("post_title") or case.get("context_summary") or "")
    if post_ctx:
        post_line = _truncate_pixel_width(draw, f"Post: {post_ctx}", font_sub, CARD_WIDTH - 96)
        draw.text((48, 118), post_line, fill=(162, 178, 198), font=font_sub)

    y = 220
    max_bubble_w = 820
    pad_x, pad_y = 28, 22
    viewer_txt = redact_pii(case.get("comment_text") or (case.get("messages") or [{}])[0].get("text") or "")
    author = redact_pii(case.get("author") or "")
    viewer_label = f"ผู้ชมคอมเมนต์ ({author})" if author else "ผู้ชมคอมเมนต์"
    reply_txt = redact_pii(case.get("reply_text") or ((case.get("messages") or [{}, {}])[1].get("text") if len(case.get("messages") or ()) > 1 else ""))

    for role, label, text, bg, fg in (
        ("viewer", viewer_label, viewer_txt, (38, 46, 60), (236, 241, 247)),
        ("bot", "บอทตอบคอมเมนต์", reply_txt, (24, 70, 118), (234, 244, 255)),
    ):
        lines = _wrap_lines(draw, text, font_msg, max_bubble_w - pad_x * 2)
        line_h = 44
        text_w = max((draw.textbbox((0, 0), ln, font=font_msg)[2] for ln in lines), default=220)
        bw = min(max_bubble_w, max(240, text_w + pad_x * 2))
        bh = len(lines) * line_h + pad_y * 2
        x0 = (CARD_WIDTH - 48 - bw) if role == "bot" else 48
        draw.text((x0, y), label, fill=(142, 158, 178), font=font_sub)
        y += 36
        draw.rounded_rectangle([x0, y, x0 + bw, y + bh], radius=24, fill=bg)
        ty = y + pad_y
        for ln in lines:
            draw.text((x0 + pad_x, ty), ln, fill=fg, font=font_msg)
            ty += line_h
        y += bh + 54

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    if _is_under_audit_dir(out_path):
        _ensure_audit_group_perms(out_path.parent, is_dir=True)
        _ensure_audit_group_perms(out_path, is_dir=False)
    return out_path


def render_case_card_png(case: Mapping[str, Any], out_path: Path) -> Path:
    """Pluggable card renderer adapter dispatching comment vs chat/uncertain items."""
    if str(case.get("item_kind") or "") == "comment":
        return render_comment_card_png(case, out_path)
    return render_chat_card_png(case, out_path)


def _default_wake_role(role: str, subject: str, body: str, *, kind: str) -> bool:
    from lib import mailbox, roles
    from tools import agent_transport, mail_wake

    sid = roles.current_lane_clevel(role)
    if not sid:
        return False
    mailbox.send(role, sid, body, "system", "lunar-daily-audit", kind=kind, subject=subject)
    if kind == "blocker":
        woke = agent_transport.paseo_wake(role, sid, "LUNAR-AUDIT", "lunar_daily_audit")
        if woke is None:
            try:
                mail_wake.wake(f"{role}-{sid}", "LUNAR-AUDIT")
            except Exception:
                pass
    return True


def raise_audit_card(
    cases: Sequence[Mapping[str, Any]],
    png_paths: Sequence[Path],
    *,
    date_str: str,
    dry_run: bool = False,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Raise 1 --quiet /run v2 review card carrying the rendered Dark Chat PNGs."""
    fields = {
        "title": f"LuNar Daily Audit {date_str}",
        "duration": f"{len(cases)} chats",
        "checks": "Swipe chat PNGs, tap 1-5 stars, add brief voice note",
    }
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "ask_run.py"),
        "ask",
        *_resolve_coo_session_args(),
        "--template", "review",
        "--fields", json.dumps(fields, ensure_ascii=False),
        "--quiet",
        "--question", f"LuNar Daily Chat Audit {date_str} ({len(cases)} chats)",
        "--why", "Daily 08:35 TH voice audit (#162): rate 1-5 stars and note tone tweaks.",
        "--pick", "one",
        "--json",
    ]
    for c, p in zip(cases, png_paths):
        cmd.extend(["--media", str(p)])
        cmd.extend(["--caption", f"{c.get('channel')} ({c.get('slot')})"])
    if dry_run:
        return {"dry_run": True, "card_id": f"DRY-{date_str}", "cmd": cmd}
    run_fn = runner or subprocess.run
    cp = run_fn(cmd, capture_output=True, text=True, timeout=60, check=False)
    if getattr(cp, "returncode", 1) != 0:
        return {"ok": False, "card_id": None, "error": str(getattr(cp, "stderr", "") or "")[:200]}
    try:
        resp = json.loads(str(getattr(cp, "stdout", "") or "{}"))
    except ValueError:
        resp = {}
    return {"ok": True, "card_id": resp.get("id") or resp.get("card_id"), "response": resp}


_LUNAR_ROLES = frozenset({"assistant", "bot", "lunar", "agent", "outbound", "care"})
_STANDALONE_CODE_RE = re.compile(r"^[A-Z0-9]{4,12}$")
_CHANNEL_SHORT = {
    "@black_liquidity": "BL",
    "@mypasakon": "MPK",
    "@mooniex": "MX",
    "@484hmkqs": "BL-LINE",
}
_TIER_TH = {"low": "ต่ำ", "medium": "กลาง", "high": "สูง"}
_RAW_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_STYLE_A_MAX_BYTES = 12288


def _channel_short_code(channel: str) -> str:
    low = channel.strip().lower()
    if low in _CHANNEL_SHORT:
        return _CHANNEL_SHORT[low]
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", channel.lstrip("@")).upper()[:6]
    return cleaned or "CH"


def _is_line_channel(channel: str, case: Mapping[str, Any]) -> bool:
    ch_l = channel.strip().lower()
    if ch_l in ("@mooniex", "@484hmkqs") or "line" in ch_l:
        return True
    meta_s = " ".join(str(case.get(k) or "") for k in ("source_kind", "platform", "kind")).lower()
    return "line" in meta_s


def _mask_comment_author(author: str) -> str:
    clean = redact_pii(author).strip()
    if not clean:
        return "ผู้ชม - คอมเมนต์สาธารณะ"
    if "***" in clean:
        return f"{clean} - คอมเมนต์สาธารณะ"
    handle = clean.lstrip("@")
    if len(handle) >= 8:
        masked = f"@{handle[:5]}***{handle[-2:]}"
    elif len(handle) >= 4:
        masked = f"@{handle[:2]}***{handle[-1:]}"
    else:
        masked = f"@{handle[:1]}***"
    return f"{masked} - คอมเมนต์สาธารณะ"


def _spotlight_time_bkk(raw_ts: Any) -> str:
    dt = _parse_ts(raw_ts)
    return dt.astimezone(BKK).strftime("%H:%M") if dt is not None else ""


def _build_auto_gate_summary(reply_text: str) -> str:
    flags: list[str] = []
    if _RAW_URL_RE.search(reply_text or ""):
        flags.append("พบลิงก์ดิบ")
    if "%" in (reply_text or ""):
        flags.append("พบ % รีเบต")
    if not flags:
        return "ตรวจอัตโนมัติผ่าน: ปลอดลิงก์ดิบ, ปลอด % รีเบต"
    return "พบจุดเตือนอัตโนมัติ: " + ", ".join(flags)


def _trim_style_a_to_budget(payload: dict[str, Any], max_bytes: int = _STYLE_A_MAX_BYTES) -> dict[str, Any]:
    def _size() -> int:
        return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    if _size() <= max_bytes:
        return payload
    for limit in (200, 120, 64):
        for t in payload.get("turns") or []:
            t["text"] = str(t.get("text") or "")[:limit]
        for k in ("comment_text", "reply_text", "context_summary", "confidence_reason"):
            if k in payload and payload[k]:
                payload[k] = str(payload[k])[:limit]
        if _size() <= max_bytes:
            return payload
    turns = list(payload.get("turns") or [])
    while len(turns) > 1 and _size() > max_bytes:
        drop_idx = next((i for i, t in enumerate(turns) if not t.get("target")), 0)
        turns.pop(drop_idx)
        payload["turns"] = turns
    return payload


def _build_style_a_payload(
    case: Mapping[str, Any],
    *,
    index: int,
    total: int,
    date_str: str,
) -> dict[str, Any]:
    """Build Style A (`Q-20261230-1330-a27e`) structured `fields.lunar_audit` payload."""
    ch = str(case.get("channel") or "@unknown")
    kind = str(case.get("item_kind") or "message")
    raw_score = case.get("confidence_score")
    c_score: int | None = int(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else None
    c_tier = str(case.get("confidence_tier") or (
        "low" if c_score is not None and c_score < 60
        else "high" if c_score is not None and c_score >= 80
        else "medium"
    )).lower()
    if c_tier not in _TIER_TH:
        c_tier = "medium"
    is_line = _is_line_channel(ch, case)
    ch_short = _channel_short_code(ch)

    if kind == "uncertain":
        tab_label = f"น่าสงสัย {c_score}%" if c_score is not None else "น่าสงสัย"
    elif kind == "comment":
        tab_label = f"{ch_short} เมนต์"
    else:
        tab_label = f"{ch_short} LINE" if is_line else f"{ch_short} DM"

    surface_label = "คอมเมนต์สาธารณะ" if kind == "comment" else ("LINE OA" if is_line else "TikTok DM")
    bucket_label = "เคสน่าสงสัย" if (kind == "uncertain" or c_tier == "low") else "สุ่มประจำวัน"
    if c_tier == "low" or (c_score is not None and c_score < 60):
        action_hint = "4-5★ เสริมมั่นใจ / 1-3★ ปรับสอน"
    elif c_tier == "high" or (c_score is not None and c_score >= 80):
        action_hint = "ถ้าตอบผิด 1-2★ = แก้ด่วน CRITICAL"
    else:
        action_hint = "4-5★ มาตรฐานดี / 1-3★ กลั่นเข้า Skill"

    full_msgs = list(case.get("messages") or [])
    offset = max(0, len(full_msgs) - 8)
    window_msgs = full_msgs[offset:]
    raw_targets = {
        int(i) - offset
        for i in (case.get("target_turn_indices") or [])
        if isinstance(i, int) and 0 <= int(i) - offset < len(window_msgs)
    }
    roles = [
        "lunar" if str(m.get("role") or "").strip().lower() in _LUNAR_ROLES else "customer"
        for m in window_msgs
    ]
    if not raw_targets and window_msgs:
        idx_last = len(window_msgs) - 1
        if roles[idx_last] == "lunar":
            j = idx_last
            while j >= 0 and roles[j] == "lunar":
                raw_targets.add(j)
                j -= 1
            if j >= 0:
                raw_targets.add(j)
        else:
            raw_targets.add(idx_last)

    turns: list[dict[str, Any]] = []
    for i, m in enumerate(window_msgs):
        role = roles[i]
        txt = redact_pii(m.get("text") or "")[:360]
        turns.append({
            "role": role,
            "text": txt,
            "target": i in raw_targets,
            "is_code": (role == "lunar") and bool(_STANDALONE_CODE_RE.fullmatch(txt.strip())),
            "attachments": [],
        })

    raw_atts = list(case.get("media_attachments") or [])
    if raw_atts and turns:
        norm_atts = [
            {
                "kind": str(a.get("kind") or "media")[:20],
                "label": str(a.get("label") or "สื่อแนบ")[:40],
                "title": redact_pii(a.get("summary") or a.get("title") or "")[:80],
            }
            for a in raw_atts[:4]
            if isinstance(a, Mapping)
        ]
        if norm_atts:
            target_cust = next((i for i, t in enumerate(turns) if t["target"] and t["role"] == "customer"), None)
            if target_cust is None:
                target_cust = next((i for i in range(len(turns) - 1, -1, -1) if turns[i]["role"] == "customer"), 0)
            turns[target_cust]["attachments"] = norm_atts

    last_lunar_txt = next((t["text"] for t in reversed(turns) if t["role"] == "lunar"), "")
    if kind == "comment":
        spotlight_title = "คอมเมนต์สาธารณะ + คำตอบ LuNar"
    elif raw_atts or len(turns) >= 3:
        spotlight_title = "เทิร์นเป้าหมายที่ตรวจ (หลายบับเบิล + สื่อแนบ)"
    else:
        spotlight_title = "เทิร์นเป้าหมายที่ตรวจ"

    payload: dict[str, Any] = {
        "v": 2,
        "style": "A",
        "batch_title": f"ชุดตรวจ LuNar 08:35 ({total} เคส + ช่องใหม่อัตโนมัติ)",
        "index": index,
        "total": total,
        "tab_label": tab_label,
        "channel": ch,
        "surface_label": surface_label,
        "bucket_label": bucket_label,
        "item_kind": kind,
        "confidence_score": c_score,
        "confidence_tier": c_tier,
        "confidence_tier_th": _TIER_TH[c_tier],
        "action_hint": action_hint,
        "confidence_reason": redact_pii(case.get("confidence_reason") or "")[:200],
        "context_summary": redact_pii(case.get("context_summary") or "")[:240],
        "spotlight_title": spotlight_title,
        "spotlight_time": _spotlight_time_bkk(case.get("updated_at")),
        "turns": turns,
        "auto_gate_summary": _build_auto_gate_summary(
            redact_pii(case.get("reply_text") or last_lunar_txt) if kind == "comment" else last_lunar_txt
        ),
    }
    if kind == "comment":
        cmt_txt = redact_pii(case.get("comment_text") or (turns[0]["text"] if turns else "") or "")[:360]
        rep_txt = redact_pii(case.get("reply_text") or last_lunar_txt or "")[:360]
        post_title = redact_pii(case.get("post_title") or "โพสต์ต้นทางบนช่อง")[:160]
        payload["source_video"] = {
            "title": post_title,
            "subtitle": f"{ch} - แตะดูการ์ดเต็ม",
        }
        payload["comment_author"] = _mask_comment_author(str(case.get("author") or ""))
        payload["comment_text"] = cmt_txt
        payload["reply_author"] = f"LuNar ตอบกลับในนาม {ch}"
        payload["reply_text"] = rep_txt
    return _trim_style_a_to_budget(payload)


def build_audit_group_items(
    cases: Sequence[Mapping[str, Any]],
    png_paths: Sequence[Path],
    *,
    date_str: str,
) -> list[dict[str, Any]]:
    """Build 1-item-per-case `QG-...` batch items (up to GROUP_MAX_ITEMS=20) with per-item media and Style A payload."""
    items: list[dict[str, Any]] = []
    capped = list(zip(cases[:GROUP_MAX_ITEMS], png_paths[:GROUP_MAX_ITEMS]))
    total = len(capped)
    for idx, (case, png) in enumerate(capped, start=1):
        ch = str(case.get("channel") or "@unknown")
        kind = str(case.get("item_kind") or "message")
        c_score = case.get("confidence_score")
        c_tier = str(case.get("confidence_tier") or "medium")
        c_reason = str(case.get("confidence_reason") or "")
        kind_label = {"message": "Message", "comment": "Comment", "uncertain": "Uncertain"}.get(kind, kind)
        conf_suffix = f" · {c_tier.upper()} {c_score}%" if c_score is not None else ""
        items.append({
            "question": f"{ch} [{kind_label}] Audit {date_str}{conf_suffix}"[:140],
            "why": (f"Daily 08:35 TH audit (#162 v2) · {kind_label} · {c_reason}" if c_reason else f"Daily 08:35 TH audit (#162 v2) · {kind_label}")[:240],
            "options": ["ผ่านดี", "ต้องปรับ"],
            "recommended": 1,
            "template": "review",
            "fields": {
                "title": f"{ch} {kind_label} ({date_str})"[:100],
                "duration": "1 item",
                "checks": [kind, f"conf={c_tier}" + (f":{c_score}" if c_score is not None else "")],
                "lunar_audit": _build_style_a_payload(
                    case, index=idx, total=total, date_str=date_str,
                ),
            },
            "media": [{"path": str(png), "caption": f"{ch} ({kind})"}],
            "delivery": "quiet",
        })
    return items


def raise_audit_group_card(
    cases: Sequence[Mapping[str, Any]],
    png_paths: Sequence[Path],
    *,
    date_str: str,
    dry_run: bool = False,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Raise ONE `--quiet` `QG-...` multi-card batch (up to 20 items, 1 PNG per item)."""
    import tempfile

    batch_items = build_audit_group_items(cases, png_paths, date_str=date_str)
    coo_args = _resolve_coo_session_args()
    if dry_run:
        return {
            "dry_run": True,
            "group_id": f"DRY-QG-{date_str}",
            "questions": [{"id": f"DRY-Q-{date_str}-{i + 1:02d}"} for i in range(len(batch_items))],
            "items": batch_items,
            "cmd": [sys.executable, str(ROOT / "tools" / "ask_run.py"), "ask", *coo_args, "--batch", "<tmp.json>", "--quiet", "--json"],
        }
    run_fn = runner or subprocess.run
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=True) as tf:
        json.dump(batch_items, tf, ensure_ascii=False)
        tf.flush()
        cmd = [
            sys.executable,
            str(ROOT / "tools" / "ask_run.py"),
            "ask",
            *coo_args,
            "--batch", tf.name,
            "--quiet",
            "--json",
        ]
        cp = run_fn(cmd, capture_output=True, text=True, timeout=120, check=False)
    if getattr(cp, "returncode", 1) != 0:
        return {"ok": False, "group_id": None, "card_id": None, "questions": [], "error": str(getattr(cp, "stderr", "") or "")[:200]}
    try:
        resp = json.loads(str(getattr(cp, "stdout", "") or "{}"))
    except ValueError:
        resp = {}
    gid = resp.get("group_id") or resp.get("id")
    qs = resp.get("questions") if isinstance(resp.get("questions"), list) else []
    return {"ok": True, "group_id": gid, "card_id": gid, "questions": qs, "response": resp}


def run_daily(
    *,
    date_str: str | None = None,
    threads: Iterable[Mapping[str, Any]] | None = None,
    comments: Iterable[Mapping[str, Any]] | None = None,
    sources: Sequence[Mapping[str, Any]] | None = None,
    comment_sources: Sequence[Mapping[str, Any]] | None = None,
    out_dir: Path | None = None,
    sampled_path: Path = DEFAULT_SAMPLED_IDS,
    weights_path: Path = DEFAULT_SLOT_WEIGHTS,
    cards_dir: Path = DEFAULT_CARDS_DIR,
    max_cases: int | None = None,
    max_uncertain: int = DEFAULT_MAX_UNCERTAIN,
    sampling_mode: str | None = None,
    dry_run: bool = False,
    no_raise: bool = False,
    now: datetime | None = None,
    card_raiser: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    eff_date = date_str or ref_now.astimezone(BKK).strftime("%Y-%m-%d")
    sampled_raw = _read_json(sampled_path, [])
    sampled_ids = {str(x) for x in sampled_raw} if isinstance(sampled_raw, list) else set()
    weights = _read_json(weights_path, {})
    if not isinstance(weights, dict):
        weights = {}

    if sampling_mode is None:
        # Preserve legacy 4-slot stratified mode for callers passing sources=[single_db], max_cases=4 without comments.
        if sources is not None and comment_sources is None and comments is None and max_cases is not None:
            eff_mode = "stratified"
        else:
            eff_mode = "per_channel"
    else:
        eff_mode = sampling_mode

    if sources is None and comment_sources is None and (threads is None or comments is None):
        auto_msg_srcs, auto_cmt_srcs = discover_audit_sources()
        eff_msg_srcs = auto_msg_srcs
        eff_cmt_srcs = auto_cmt_srcs
    else:
        eff_msg_srcs = list(sources) if sources is not None else list(DEFAULT_SOURCES)
        eff_cmt_srcs = list(comment_sources) if comment_sources is not None else []

    msg_pool = list(threads) if threads is not None else load_recent_threads(sources=eff_msg_srcs, now=ref_now)
    if eff_mode == "per_channel":
        cmt_pool = list(comments) if comments is not None else (
            load_recent_comments(comment_sources=eff_cmt_srcs, now=ref_now) if eff_cmt_srcs else []
        )
        picked = sample_per_channel_items(
            msg_pool,
            cmt_pool,
            sampled_ids=sampled_ids,
            slot_weights=weights,
            date_str=eff_date,
            max_uncertain=max_uncertain,
            max_total=min(GROUP_MAX_ITEMS, int(max_cases)) if max_cases is not None else GROUP_MAX_ITEMS,
        )
    else:
        picked = sample_threads(
            msg_pool,
            sampled_ids=sampled_ids,
            slot_weights=weights,
            max_cases=int(max_cases) if max_cases is not None else 5,
        )
    if not picked:
        return {"status": "no_new_chats", "date": eff_date, "count": 0, "pngs": [], "card": None}

    day_dir = Path(out_dir) if out_dir is not None else (WORK_AUDIT_DIR / eff_date)
    if not dry_run and out_dir is None:
        WORK_AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        _ensure_audit_group_perms(WORK_AUDIT_DIR, is_dir=True)
    png_paths: list[Path] = []
    manifest_cases: list[dict[str, Any]] = []
    for idx, case in enumerate(picked, start=1):
        ch_slug = re.sub(r"[^a-z0-9]+", "_", str(case.get("channel") or "ch").lower()).strip("_")
        item_kind = str(case.get("item_kind") or "message")
        prefix = item_kind if eff_mode == "per_channel" else "case"
        png = day_dir / f"{prefix}-{idx}-{ch_slug}.png"
        if not dry_run:
            render_case_card_png(case, png)
        png_paths.append(png)
        manifest_cases.append({
            "index": idx,
            "item_kind": item_kind,
            "channel": case.get("channel"),
            "thread_id": case.get("thread_id"),
            "slot": case.get("slot"),
            "dedupe_key": case.get("dedupe_key"),
            "updated_at": case.get("updated_at"),
            "confidence_score": case.get("confidence_score"),
            "confidence_tier": case.get("confidence_tier"),
            "confidence_reason": case.get("confidence_reason"),
            "context_summary": case.get("context_summary", ""),
            "target_turn_indices": case.get("target_turn_indices", []),
            "media_attachments": case.get("media_attachments", []),
            "post_title": case.get("post_title", ""),
            "author": case.get("author", ""),
            "comment_text": case.get("comment_text", ""),
            "reply_text": case.get("reply_text", ""),
            "png_path": str(png),
            "messages": case.get("messages"),
        })

    card_res: dict[str, Any] | None = None
    if not no_raise:
        default_raiser = raise_audit_group_card if eff_mode == "per_channel" else raise_audit_card
        raiser = card_raiser or default_raiser
        card_res = raiser(manifest_cases, png_paths, date_str=eff_date, dry_run=dry_run)

    if not dry_run:
        if not no_raise:
            raise_ok = bool(
                card_res
                and card_res.get("ok") is not False
                and (card_res.get("group_id") or card_res.get("card_id"))
            )
            if not raise_ok:
                return {
                    "status": "raise_failed",
                    "ok": False,
                    "mode": eff_mode,
                    "date": eff_date,
                    "count": len(manifest_cases),
                    "pngs": [str(p) for p in png_paths],
                    "card": card_res,
                    "cases": manifest_cases,
                }
        new_ids = sorted(sampled_ids | {c["dedupe_key"] for c in manifest_cases if c.get("dedupe_key")})
        _write_json_atomic(sampled_path, new_ids)
        if card_res:
            gid = card_res.get("group_id")
            qs = card_res.get("questions") if isinstance(card_res.get("questions"), list) else []
            if gid and qs:
                q_ids: list[str] = []
                for case_meta, q_obj in zip(manifest_cases, qs):
                    qid = str((q_obj or {}).get("id") or "").strip()
                    if not qid:
                        continue
                    q_ids.append(qid)
                    _write_json_atomic(cards_dir / f"{qid}.json", {
                        "card_id": qid,
                        "group_id": gid,
                        "date": eff_date,
                        "channel": case_meta["channel"],
                        "item_kind": case_meta["item_kind"],
                        "confidence_score": case_meta.get("confidence_score"),
                        "confidence_tier": case_meta.get("confidence_tier"),
                        "confidence_reason": case_meta.get("confidence_reason"),
                        "context_summary": case_meta.get("context_summary"),
                        "target_turn_indices": case_meta.get("target_turn_indices"),
                        "media_attachments": case_meta.get("media_attachments"),
                        "cases": [case_meta],
                    })
                _write_json_atomic(cards_dir / f"{gid}.json", {
                    "group_id": gid,
                    "card_id": gid,
                    "date": eff_date,
                    "question_ids": q_ids,
                    "cases": manifest_cases,
                })
            elif card_res.get("card_id"):
                card_id = str(card_res["card_id"])
                _write_json_atomic(cards_dir / f"{card_id}.json", {"card_id": card_id, "date": eff_date, "cases": manifest_cases})

    return {
        "status": "ok",
        "mode": eff_mode,
        "date": eff_date,
        "count": len(manifest_cases),
        "pngs": [str(p) for p in png_paths],
        "card": card_res,
        "cases": manifest_cases,
    }


def _meta_confidence(meta: Mapping[str, Any]) -> tuple[int | None, str | None, str]:
    raw_score = meta.get("confidence_score")
    raw_tier = meta.get("confidence_tier")
    raw_reason = str(meta.get("confidence_reason") or "")
    cases = list(meta.get("cases") or ())
    if raw_score is None and cases and isinstance(cases[0], Mapping):
        raw_score = cases[0].get("confidence_score")
        raw_tier = raw_tier or cases[0].get("confidence_tier")
        raw_reason = raw_reason or str(cases[0].get("confidence_reason") or "")
    if raw_score is not None and not isinstance(raw_score, bool):
        try:
            score = max(0, min(100, int(round(float(raw_score)))))
            return score, str(raw_tier or confidence_tier_of(score)).lower(), raw_reason
        except (TypeError, ValueError):
            pass
    if raw_tier:
        t = str(raw_tier).lower()
        return None, t, raw_reason
    return None, None, raw_reason


def _route_star_feedback(
    stars: int,
    comment: str,
    meta: Mapping[str, Any],
    *,
    gold_bank_path: Path,
    boost_bank_path: Path = DEFAULT_CONFIDENCE_BOOST_JSONL,
    weights_path: Path,
    sender_fn: Callable[[str, str, str, str], bool] | None = None,
) -> str:
    send = sender_fn or (lambda role, subj, body, kind: _default_wake_role(role, subj, body, kind=kind))
    card_id = str(meta.get("card_id") or "")
    cases = list(meta.get("cases") or ())
    item_kind = str(meta.get("item_kind") or (cases[0].get("item_kind") if cases else "") or "message")
    channels = sorted({str(c.get("channel") or "unknown") for c in cases}) or ["unknown"]
    slots = sorted({str(c.get("slot") or "") for c in cases if c.get("slot")})
    note_clean = redact_pii(comment)
    conf_score, conf_tier, conf_reason = _meta_confidence(meta)

    def _append_gold() -> None:
        for c in cases:
            _append_jsonl(gold_bank_path, {
                "recorded_at": _iso_utc(datetime.now(timezone.utc)),
                "card_id": card_id,
                "channel": c.get("channel"),
                "item_kind": c.get("item_kind") or item_kind,
                "slot": c.get("slot"),
                "confidence_score": conf_score,
                "confidence_tier": conf_tier,
                "stars": stars,
                "messages": [
                    {"role": m.get("role"), "text": redact_pii(m.get("text"))}
                    for m in (c.get("messages") or ())
                ],
                "voice_note": note_clean,
            })

    # 2x2 Confidence x Star Calibration Matrix (#162 v2)
    is_low = (conf_tier == "low") or (conf_score is not None and conf_score < 60)
    is_high = (conf_tier == "high") or (conf_score is not None and conf_score >= 80)

    if is_low and stars in (4, 5):
        for c in cases:
            _append_jsonl(boost_bank_path, {
                "recorded_at": _iso_utc(datetime.now(timezone.utc)),
                "card_id": card_id,
                "channel": c.get("channel"),
                "item_kind": c.get("item_kind") or item_kind,
                "slot": c.get("slot"),
                "confidence_score": conf_score,
                "confidence_tier": "low",
                "confidence_reason": conf_reason or c.get("confidence_reason") or "",
                "stars": stars,
                "messages": [
                    {"role": m.get("role"), "text": redact_pii(m.get("text"))}
                    for m in (c.get("messages") or ())
                ],
                "voice_note": note_clean,
            })
        if stars == 5:
            _append_gold()
        return "confidence_boost"

    if is_low and stars in (1, 2, 3):
        _bump_slot_weights(weights_path, slots, delta=0.25)
        subj = f"LuNar audit [{item_kind}] {stars}/5 low-conf ({','.join(channels)}): coach & calibrate"
        body = (
            f"Card {card_id} ({item_kind}) rated {stars}/5 with low confidence ({conf_score}, {conf_reason}).\n"
            f"Channels: {', '.join(channels)} ({', '.join(slots)})\n"
            f"CEO note: {note_clean or '(none)'}"
        )
        send("coo", subj, body, "report")
        return "coach_and_calibrate"

    if is_high and stars in (1, 2):
        _bump_slot_weights(weights_path, slots, delta=0.75)
        subj = f"[OVERCONFIDENT CRITICAL] LuNar audit [{item_kind}] {stars}/5 ({','.join(channels)})"
        body = (
            f"P0 Overconfident Critical: card {card_id} ({item_kind}) had high confidence "
            f"({conf_score}, {conf_reason}) but received {stars}/5.\n"
            "Required: root-cause fix in SKILL.md or Code Gate AND run tools/lunar_replay_ab.py before shipping.\n"
            f"CEO note: {note_clean or '(none)'}"
        )
        send("coo", subj, body, "blocker")
        send("cto", subj, body, "blocker")
        return "overconfident_critical"

    if stars == 5:
        _append_gold()
        return "gold_voice_bank"

    if stars == 4 and conf_tier is not None:
        if note_clean:
            subj = f"LuNar audit [{item_kind}] 4/5 ({','.join(channels)}): healthy baseline note"
            body = (
                f"Card {card_id} ({item_kind}) rated 4/5 across {', '.join(channels)} ({', '.join(slots)}).\n"
                f"CEO note: {note_clean}"
            )
            send("coo", subj, body, "report")
        return "healthy_baseline"

    if stars in (3, 4):
        subj = f"LuNar audit {stars}/5 ({','.join(channels)}): soft voice distillation"
        body = (
            f"Card {card_id} [{item_kind}] rated {stars}/5 across {', '.join(channels)} ({', '.join(slots)}).\n"
            f"Distill into flexible voice principles in COS_Standard_LunarChatClosing (do NOT hardcode verbatim).\n"
            f"CEO voice note: {note_clean or '(none)'}"
        )
        send("coo", subj, body, "report")
        if stars == 3:
            _bump_slot_weights(weights_path, slots, delta=0.25)
        return "soft_voice_distillation"

    # Medium/unscored 1-2 stars: immediate blocker wake to coo + cto + replay gate requirement.
    _bump_slot_weights(weights_path, slots, delta=0.5)
    subj = f"URGENT LuNar audit {stars}/5 ({','.join(channels)}): root-cause fix + replay gate"
    body = (
        f"Card {card_id} [{item_kind}] rated {stars}/5 across {', '.join(channels)} ({', '.join(slots)}).\n"
        "Required: root-cause fix in SKILL.md or Code Gate AND run tools/lunar_replay_ab.py before shipping.\n"
        f"CEO note: {note_clean or '(none)'}"
    )
    send("coo", subj, body, "blocker")
    send("cto", subj, body, "blocker")
    return "blocker_wake_coo_cto"


def _bump_slot_weights(weights_path: Path, slots: Sequence[str], *, delta: float) -> None:
    cur = _read_json(weights_path, {})
    if not isinstance(cur, dict):
        cur = {}
    for s in slots:
        if s in SLOTS:
            cur[s] = round(min(5.0, max(0.5, float(cur.get(s, 1.0)) + delta)), 2)
    _write_json_atomic(weights_path, cur)


def ingest_review(
    *,
    card_id: str,
    stars: int,
    comment: str = "",
    cards_dir: Path = DEFAULT_CARDS_DIR,
    reviews_path: Path = DEFAULT_REVIEWS_JSONL,
    gold_bank_path: Path = DEFAULT_GOLD_BANK_JSONL,
    boost_bank_path: Path = DEFAULT_CONFIDENCE_BOOST_JSONL,
    weights_path: Path = DEFAULT_SLOT_WEIGHTS,
    sender_fn: Callable[[str, str, str, str], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(stars, int) or stars < 1 or stars > 5:
        raise ValueError(f"stars must be integer 1..5 (got {stars!r})")
    existing_ids: set[str] = set()
    if reviews_path.is_file():
        for line in reviews_path.read_text(encoding="utf-8").splitlines():
            try:
                obj = json.loads(line)
                if obj.get("card_id"):
                    existing_ids.add(str(obj["card_id"]))
            except ValueError:
                continue
    if card_id in existing_ids:
        return {"status": "skipped_duplicate", "card_id": card_id}

    meta_path = cards_dir / f"{card_id}.json"
    meta = _read_json(meta_path, {"card_id": card_id, "cases": []})
    if not isinstance(meta, dict):
        meta = {"card_id": card_id, "cases": []}
    action = _route_star_feedback(
        stars,
        comment,
        meta,
        gold_bank_path=gold_bank_path,
        boost_bank_path=boost_bank_path,
        weights_path=weights_path,
        sender_fn=sender_fn,
    )
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cases = list(meta.get("cases") or ())
    item_kind = str(meta.get("item_kind") or (cases[0].get("item_kind") if cases else "") or "message")
    conf_score, conf_tier, _conf_reason = _meta_confidence(meta)
    channels = sorted({str(c.get("channel") or "unknown") for c in cases}) or ["unknown"]
    row: dict[str, Any] = {
        "recorded_at": _iso_utc(ref_now),
        "card_id": card_id,
        "item_kind": item_kind,
        "stars": stars,
        "confidence_score": conf_score,
        "confidence_tier": conf_tier,
        "channels": channels,
        "slots": sorted({str(c.get("slot") or "") for c in cases if c.get("slot")}),
        "voice_note": redact_pii(comment),
        "action": action,
    }
    _append_jsonl(reviews_path, row)
    return {"status": "ok", **row}


def process_ratings(
    *,
    ratings_path: Path = DEFAULT_RATINGS_JSONL,
    cards_dir: Path = DEFAULT_CARDS_DIR,
    reviews_path: Path = DEFAULT_REVIEWS_JSONL,
    gold_bank_path: Path = DEFAULT_GOLD_BANK_JSONL,
    boost_bank_path: Path = DEFAULT_CONFIDENCE_BOOST_JSONL,
    weights_path: Path = DEFAULT_SLOT_WEIGHTS,
    sender_fn: Callable[[str, str, str, str], bool] | None = None,
) -> dict[str, Any]:
    if not ratings_path.is_file():
        return {"status": "missing_ratings", "processed": 0}
    processed = 0
    skipped = 0
    for line in ratings_path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        cid = str(rec.get("id") or rec.get("card_id") or "").strip()
        stars = rec.get("rating_stars") if rec.get("rating_stars") is not None else rec.get("stars")
        if not cid or not isinstance(stars, int) or not (1 <= stars <= 5):
            continue
        if not (cards_dir / f"{cid}.json").is_file():
            continue
        res = ingest_review(
            card_id=cid,
            stars=stars,
            comment=str(rec.get("note") or rec.get("comment") or ""),
            cards_dir=cards_dir,
            reviews_path=reviews_path,
            gold_bank_path=gold_bank_path,
            boost_bank_path=boost_bank_path,
            weights_path=weights_path,
            sender_fn=sender_fn,
        )
        if res["status"] == "ok":
            processed += 1
        else:
            skipped += 1
    return {"status": "ok", "processed": processed, "skipped": skipped}


def _summarize_scores(vals: list[int]) -> dict[str, Any]:
    if not vals:
        return {"count": 0, "avg_stars": None, "low_star_pct": None, "meets_target": False}
    avg = round(sum(vals) / len(vals), 2)
    return {
        "count": len(vals),
        "avg_stars": avg,
        "low_star_pct": round(sum(1 for v in vals if v <= 2) / len(vals) * 100.0, 2),
        "meets_target": avg >= 4.2,
    }


def weekly_summary(
    *,
    reviews_path: Path = DEFAULT_REVIEWS_JSONL,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref_now - timedelta(days=7)
    by_ch: dict[str, list[int]] = defaultdict(list)
    by_kind: dict[str, list[int]] = defaultdict(list)
    by_tier: dict[str, list[int]] = defaultdict(list)
    matrix_counts: dict[str, int] = defaultdict(int)
    overall: list[int] = []
    if reviews_path.is_file():
        for line in reviews_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            ts = _parse_ts(row.get("recorded_at"))
            stars = row.get("stars")
            if ts is None or ts < cutoff or not isinstance(stars, int):
                continue
            overall.append(stars)
            by_kind[str(row.get("item_kind") or "message")].append(stars)
            if row.get("confidence_tier"):
                by_tier[str(row["confidence_tier"])].append(stars)
            if row.get("action"):
                matrix_counts[str(row["action"])] += 1
            for ch in (row.get("channels") or ["unknown"]):
                by_ch[str(ch)].append(stars)
    per_channel = {ch: _summarize_scores(vals) for ch, vals in sorted(by_ch.items())}
    avg_all = round(sum(overall) / len(overall), 2) if overall else None
    low_all = round(sum(1 for v in overall if v <= 2) / len(overall) * 100.0, 2) if overall else None
    return {
        "generated_at": _iso_utc(ref_now),
        "period_days": 7,
        "count": len(overall),
        "avg_stars": avg_all,
        "low_star_pct": low_all,
        "target_avg_stars": 4.2,
        "channels": per_channel,
        "by_item_kind": {k: _summarize_scores(v) for k, v in sorted(by_kind.items())},
        "by_confidence_tier": {k: _summarize_scores(v) for k, v in sorted(by_tier.items())},
        "matrix_counts": dict(sorted(matrix_counts.items())),
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--weekly-summary", action="store_true", help="emit 7d per-channel avg_stars and low_star_pct")
    ap.add_argument("--reviews-path", type=Path, default=DEFAULT_REVIEWS_JSONL)
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="verb")

    p_run = sub.add_parser("run", help="sample 24h chats + comments per channel, render PNGs, raise 1 --quiet QG-... batch")
    p_run.add_argument("--date", default=None)
    p_run.add_argument("--max-cases", type=int, default=None)
    p_run.add_argument("--max-uncertain", type=int, default=DEFAULT_MAX_UNCERTAIN)
    p_run.add_argument("--mode", choices=("per_channel", "stratified"), default="per_channel")
    p_run.add_argument("--out-dir", type=Path, default=None)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--no-raise", action="store_true")
    p_run.add_argument("--json", action="store_true")

    p_ing = sub.add_parser("ingest-review", help="ingest CEO 1-5 star rating for a daily audit card")
    p_ing.add_argument("--card-id", required=True)
    p_ing.add_argument("--stars", type=int, required=True)
    p_ing.add_argument("--comment", default="")
    p_ing.add_argument("--json", action="store_true")

    p_pr = sub.add_parser("process-ratings", help="process outcomes-ratings.jsonl for daily audit cards")
    p_pr.add_argument("--ratings-path", type=Path, default=DEFAULT_RATINGS_JSONL)
    p_pr.add_argument("--json", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.weekly_summary:
        print(json.dumps(weekly_summary(reviews_path=args.reviews_path), ensure_ascii=False, indent=2))
        return 0
    if args.verb == "run":
        out = run_daily(
            date_str=args.date,
            max_cases=args.max_cases,
            max_uncertain=args.max_uncertain,
            sampling_mode=args.mode,
            out_dir=args.out_dir,
            dry_run=args.dry_run,
            no_raise=args.no_raise,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        if out.get("status") == "raise_failed" or out.get("ok") is False:
            return 1
        return 0
    if args.verb == "ingest-review":
        out = ingest_review(card_id=args.card_id, stars=args.stars, comment=args.comment, reviews_path=args.reviews_path)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        if out.get("status") == "raise_failed" or out.get("ok") is False:
            return 1
        return 0
    if args.verb == "process-ratings":
        out = process_ratings(ratings_path=args.ratings_path, reviews_path=args.reviews_path)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        if out.get("status") == "raise_failed" or out.get("ok") is False:
            return 1
        return 0
    print(json.dumps({"error": "specify verb (run | ingest-review | process-ratings) or --weekly-summary"}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
