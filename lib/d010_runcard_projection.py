"""Pure read+explain sanitizer, hard allow-list, and output PII gate for D010 Phase 0.

No Console DB writes, no Drive writes, no network, and no execution authority.
Companion specs:
  - docs/plans/cawo-210-d010-governance-spec.md (§1, §3, §4, §6 Phase 0)
  - docs/plans/cto-210-d010-technical-spec.md (§2a, §3 Points 1-5)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Collection

REASON_CODES: frozenset[str] = frozenset({
    "stale_version",
    "expired",
    "not_allowed_card",
    "forbidden_action",
    "pii_pattern",
    "rate_limit",
    "path_denied",
    "idempotent_replay",
    "no_card",
})

EXCLUDED_TEMPLATES: frozenset[str] = frozenset({"payout", "login"})
ALLOWED_NON_CUSTOMER_TEMPLATES: frozenset[str] = frozenset({
    "ask", "pick", "review", "deploy", "update", "readonly", "grant", "delete", "custom",
})
CUSTOMER_TEMPLATES: frozenset[str] = frozenset({"reply"})
TEXT_ATTACHMENT_KINDS: frozenset[str] = frozenset({"text", "pdf", "image"})
MEDIA_ATTACHMENT_KINDS: frozenset[str] = frozenset({"audio", "video"})

FRESHNESS_TTL_S = 120
MAX_ATTACHMENT_SUMMARY_CHARS = 280
FACT_VS_INTERPRETATION_RULE = "facts_only_say_unknown_when_not_specified"

ALLOWED_SCRATCH_ROOTS: tuple[Path, ...] = (
    Path("/tmp"),
    Path("/opt/MoonieXHQ/Work/d010-phase0"),
)
FORBIDDEN_PATH_ROOTS: tuple[Path, ...] = (
    Path("/opt/MoonieXHQ/Projects/MoonieX/Console"),
    Path("/opt/MoonieXHQ/Projects/MoonieX/SomPong"),
    Path("/opt/MoonieXHQ/Agents/Core"),
)

FIELD_MEANINGS: dict[str, str] = {
    "what": "สิ่งที่การ์ดนี้ขอให้ตัดสินใจหรือดำเนินการ",
    "does": "รายละเอียดสิ่งที่จะเกิดขึ้นจริงหากอนุมัติ",
    "impact": "ผลกระทบต่อระบบ งบประมาณ หรือผู้ใช้",
    "risk": "ระดับความเสี่ยงของการ์ด (green=ต่ำ, amber=ปานกลาง, red=สูง)",
    "expires_at": "เวลาหมดอายุของคำขอ (UTC ISO-8601)",
    "card_version": "เลขรุ่นสถานะของการ์ดสำหรับป้องกันข้อมูลเก่า",
    "recommended": "ลำดับตัวเลือกที่ผู้ส่งแนะนำ (นับจาก 0)",
    "options": "รายชื่อตัวเลือกที่มีให้ตัดสินใจบนการ์ด",
    "checks": "รายการตรวจสอบที่แนบมากับการ์ด",
    "round": "รอบของคำขอหรือการตรวจทาน",
    "duration": "ระยะเวลาโดยประมาณของงาน",
    "eta": "กำหนดเวลาคาดว่าจะเสร็จ (ถ้าไม่ได้ระบุไว้ให้ถือว่าไม่ระบุ)",
    "sender": "บทบาทและเครื่องที่ส่งการ์ด (ไม่รวม session UUID)",
    "lane_owner": "เจ้าของสายงานที่รับผิดชอบ (ไม่ระบุถ้าการ์ดไม่ได้ระบุ)",
    "status": "สถานะปัจจุบันของการ์ดหลังคำนวณวันหมดอายุ",
    "channel": "ชื่อแบรนด์/ช่องทางของคำขอลูกค้า (ไม่ระบุข้อมูลตัวตนลูกค้า)",
    "bubble_count": "จำนวนข้อความที่จะส่งในคำขอ",
}

_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b"
)
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_RUNCARD_ID_RE = re.compile(
    r"\b(?:Q|QG|RUN|O)-(?:SYNTH-\d{4}-[A-Za-z0-9]{4}|\d{8}-\d{4}-[0-9a-fA-F]{4})\b"
)
_THAI_DIGIT_TRANS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
_DIGIT_SEP_RE = re.compile(r"(?<=\d)[ .\-]+(?=\d)")
_GROUPED_ID_RE = re.compile(
    r"(?<!\d)(?:\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}|\d[ -]\d{4}[ -]\d{5}[ -]\d{2}[ -]\d|\d{3}[ -]\d[ -]\d{5}[ -]\d)(?!\d)"
)
_INVISIBLE_CHARS = frozenset({
    0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2060, 0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF,
})
_COMMENT_ALLOWED_RE = re.compile(r"^[ก-๙A-Za-z0-9.,;:!?()/\-_ '\" \t\n]+$")
_COMMENT_BASE64_RUN_RE = re.compile(r"[A-Za-z0-9+/=]{24,}")
_COMMENT_MAX_CHARS = 500
_COMMENT_MAX_DIGITS = 5

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bearer_token", re.compile(r"\bBearer\s+\S+", re.IGNORECASE)),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_-]{12,}")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}")),
    ("google_oauth_token", re.compile(r"\bya29\.[A-Za-z0-9._-]+")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("run_inbox_token", re.compile(r"RUN_INBOX_TOKEN")),
    ("sha256_hex64", re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{64}(?![A-Za-z0-9])")),
    ("sha1_hex40", re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{40}(?![A-Za-z0-9])")),
    (
        "url_query_token",
        re.compile(r"https?://[^\s\"'<>]+\?[^\s\"'<>]*(?:token|key|sig|secret|auth|code|jwt)=", re.IGNORECASE),
    ),
    ("qr_payload", re.compile(r"(?:00020101\d{10,}|\bQR_PAYLOAD\b)")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    (
        "email_obfuscated",
        re.compile(
            r"[A-Za-z0-9._%+-]+\s*(?:\bat\b|\[at\]|\(at\))\s*[A-Za-z0-9.-]+\s*(?:\bdot\b|\[dot\]|\(dot\))\s*[A-Za-z]{2,}",
            re.IGNORECASE,
        ),
    ),
    (
        "phone_th",
        re.compile(r"(?:\+66[\s.\-]*(?:\(0\)[\s.\-]*)?|(?<!\d)0)[2689](?:[\s.\-]*\d){7,8}(?!\d)"),
    ),
    ("handle", re.compile(r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_.]{3,}")),
    (
        "line_id",
        re.compile(r"\bline\s*(?:id\s*[:=]?\s*|[:=]\s*)@?[A-Za-z0-9._-]{3,}\b", re.IGNORECASE),
    ),
    (
        "kv_secret",
        re.compile(
            r"\b(?:password|passwd|pwd|secret|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?secret|private[_-]?key|token|key)\s*[:=]\s*['\"]?[^\s'\",;]{4,}",
            re.IGNORECASE,
        ),
    ),
    (
        "ipv4_address",
        re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"),
    ),
    (
        "base64_blob",
        re.compile(
            r"(?<![A-Za-z0-9_/.-])(?:[A-Za-z0-9+/=]{24,}={1,2}|(?=[A-Za-z0-9+/=]*[a-z])(?=[A-Za-z0-9+/=]*[A-Z])(?=[A-Za-z0-9+/=]*\d)[A-Za-z0-9+/=]{24,})(?![A-Za-z0-9_/.-])"
        ),
    ),
    (
        "person_name",
        re.compile(
            r"(?:(?:คุณ|นาย|นางสาว|นาง|น\.ส\.|ด\.ช\.|ด\.ญ\.)\s*[ก-๙A-Za-z]{2,}(?:\s+[ก-๙A-Za-z]{2,})?|\b(?:Mr|Mrs|Ms|Miss|Dr|Khun)\.?\s+[A-Z][a-z]{1,}(?:\s+[A-Z][a-z]{1,})?\b|\b(?:full\s*name|customer\s*name|name)\s*[:=]\s*[A-Z][a-z]{1,}(?:\s+[A-Z][a-z]{1,})?|(?:ชื่อ-นามสกุล|ชื่อ)\s*[:=]?\s*[ก-๙]{2,}\s+[ก-๙]{2,})"
        ),
    ),
)
_LONG_DIGITS_RE = re.compile(r"(?<!\d)\d{8,}(?!\d)")


def parse_iso_ms(value: Any) -> int | None:
    """Parse an ISO-8601 timestamp string into UTC epoch milliseconds, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return int(round(parsed.timestamp() * 1000))


def effective_card_status(row: dict[str, Any], now_ms: int) -> tuple[str, bool]:
    """Return ``(effective_status, is_expired)`` using CTO §3 Point 5's exact rule."""
    raw_status = str(row.get("status") or "").strip().lower()
    exp_ms = parse_iso_ms(row.get("expires_at"))
    is_expired = (raw_status == "expired") or (
        raw_status == "pending" and exp_ms is not None and exp_ms <= int(now_ms)
    )
    if is_expired:
        return "expired", True
    return (raw_status or "unknown"), False


def _strip_safe_tokens(text: str) -> str:
    """Strip valid ISO timestamps, ISO dates, and RunCard IDs before digit-group checks."""
    out = _ISO_TS_RE.sub("<ISO_TS>", text)
    out = _ISO_DATE_RE.sub("<ISO_DATE>", out)
    return _RUNCARD_ID_RE.sub("<CARD_ID>", out)


def scan_pii_or_secret(text: str) -> list[str]:
    """Return matched rule tags (never matched values). Empty list means clean."""
    if not text:
        return []
    # Normalize Thai digits to ASCII before running phone, grouped-ID, and long-digit checks.
    norm = text.translate(_THAI_DIGIT_TRANS)
    hits: list[str] = []
    for name, pat in _PII_PATTERNS:
        if pat.search(norm):
            hits.append(name)
    scrubbed = _strip_safe_tokens(norm)
    if _GROUPED_ID_RE.search(scrubbed):
        hits.append("grouped_id")
    collapsed = _DIGIT_SEP_RE.sub("", scrubbed)
    if _LONG_DIGITS_RE.search(collapsed):
        hits.append("long_digits")
    return sorted(set(hits))


def validate_comment_allowlist(text: Any) -> tuple[bool, list[str]]:
    """Fail-closed allow-list validator for free-text draft comments (CAWO Condition #5)."""
    if not isinstance(text, str):
        return False, ["invalid_type"]
    if not text.strip():
        return False, ["empty_comment"]
    reasons: list[str] = []
    if len(text) > _COMMENT_MAX_CHARS:
        reasons.append("comment_too_long")
    if any((ord(ch) < 32 and ch not in ("\n", "\t")) or ord(ch) in _INVISIBLE_CHARS for ch in text):
        reasons.append("control_or_invisible_char")
    if not _COMMENT_ALLOWED_RE.fullmatch(text):
        reasons.append("disallowed_charset")
    norm = text.translate(_THAI_DIGIT_TRANS)
    scrubbed = _strip_safe_tokens(norm)
    collapsed = _DIGIT_SEP_RE.sub("", scrubbed)
    if re.search(rf"\d{{{_COMMENT_MAX_DIGITS + 1},}}", collapsed):
        reasons.append("too_many_digits")
    if _COMMENT_BASE64_RUN_RE.search(scrubbed):
        reasons.append("base64_run")
    for tag in scan_pii_or_secret(text):
        reasons.append(f"pii:{tag}")
    return (len(reasons) == 0), sorted(set(reasons))


def validate_scratch_out_dir(
    out_dir: str | Path,
    *,
    allowed_roots: tuple[Path, ...] = ALLOWED_SCRATCH_ROOTS,
    forbidden_roots: tuple[Path, ...] = FORBIDDEN_PATH_ROOTS,
) -> Path:
    """Validate that ``out_dir`` is strictly under an allowed scratch root and not symlinked."""
    raw = Path(out_dir)
    if not str(out_dir).strip():
        raise ValueError("path_denied")
    if raw.is_symlink():
        raise ValueError("path_denied")
    resolved = raw.resolve()
    for froot in forbidden_roots:
        fres = froot.resolve()
        if resolved == fres or resolved.is_relative_to(fres):
            raise ValueError("path_denied")
    if not any(resolved == a.resolve() or resolved.is_relative_to(a.resolve()) for a in allowed_roots):
        raise ValueError("path_denied")
    return resolved


def append_d010_audit(
    audit_dir: Path,
    filename: str = "d010_phase0_audit.jsonl",
    *,
    card_id: str | None,
    card_version: int | None,
    action: str,
    outcome: str,
    reason_code: str | None,
    ts: str,
    draft_id: str | None = None,
) -> dict[str, Any]:
    """Append one zero-prose JSONL audit record using ``dir_fd + O_NOFOLLOW``."""
    if action not in ("read", "explain"):
        raise ValueError(f"unsupported audit action: {action!r}")
    if outcome not in ("ok", "refused", "deduped"):
        raise ValueError(f"unsupported audit outcome: {outcome!r}")
    if reason_code is not None and reason_code not in REASON_CODES:
        raise ValueError(f"unknown reason_code: {reason_code!r}")
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        raise ValueError("path_denied")

    safe_dir = validate_scratch_out_dir(audit_dir)
    safe_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "draft_id": draft_id,
        "card_id": card_id,
        "card_version": card_version,
        "action": action,
        "outcome": outcome,
        "reason_code": reason_code,
        "actor": "assistant",
        "ts": ts,
    }
    line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    dir_fd = os.open(str(safe_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(
            filename,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW,
            0o644,
            dir_fd=dir_fd,
        )
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("path_denied")
            os.fchmod(fd, 0o644)
            os.write(fd, line)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    return record


def _val_or_unspecified(value: Any) -> Any:
    if value is None:
        return "not_specified"
    if isinstance(value, str):
        text = value.strip()
        return text if text else "not_specified"
    return value


def _parse_json_maybe(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return value


def _is_hard_excluded(row: dict[str, Any]) -> bool:
    template = str(row.get("template") or "").strip().lower()
    if template in EXCLUDED_TEMPLATES:
        return True
    if row.get("payment_proof_json"):
        return True
    if row.get("form_json"):
        return True
    if int(row.get("expects_input") or 0) == 1:
        return True
    return False


def _sanitize_attachments(raw_attachments: Any, *, ceo_media_opt_in: bool) -> list[dict[str, Any]]:
    items = _parse_json_maybe(raw_attachments, [])
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for att in items:
        if not isinstance(att, dict):
            continue
        kind = str(att.get("kind") or "").strip().lower()
        slot_label = str(att.get("slot_label") or "attachment").strip() or "attachment"
        if kind in TEXT_ATTACHMENT_KINDS:
            summary_raw = str(att.get("summary") or "").strip()
            summary = summary_raw[:MAX_ATTACHMENT_SUMMARY_CHARS] if summary_raw else "not_specified"
            prefix = str(att.get("sha256_prefix8") or "").strip()[:8] or "not_specified"
            size = att.get("bytes")
            out.append({
                "slot_label": slot_label,
                "kind": kind,
                "mime": str(att.get("mime") or "not_specified").strip() or "not_specified",
                "bytes": int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) else "not_specified",
                "sha256_prefix8": prefix,
                "summary": summary,
            })
        elif kind in MEDIA_ATTACHMENT_KINDS:
            if ceo_media_opt_in:
                out.append({
                    "slot_label": slot_label,
                    "kind": kind,
                    "access": "ceo_media_opt_in",
                    "mime": str(att.get("mime") or "not_specified").strip() or "not_specified",
                })
            else:
                out.append({
                    "slot_label": slot_label,
                    "kind": kind,
                    "access": "runcard_original_only",
                })
    return out


def render_projection_md(projection: dict[str, Any]) -> str:
    """Render a sanitized card projection dictionary as deterministic Markdown."""
    lines = [
        f"# RunCard Projection — `{projection['card_id']}` (tail=`{projection['card_id_tail2']}`)",
        "",
        f"- **Kind:** `{projection['card_kind']}` · **Template:** `{projection['template']}`",
        f"- **Status:** `{projection['status']}` (`is_expired={projection['is_expired']}`)",
        f"- **Card version:** `{projection['card_version']}` (`etag={projection['provenance']['version_etag']}`)",
        f"- **Freshness:** `source={projection['provenance']['source']}`, `snapshot_utc={projection['provenance']['snapshot_utc']}`, `ttl_s={projection['provenance']['freshness_ttl_s']}`",
        f"- **Created:** `{projection['created_at']}` · **Expires:** `{projection['expires_at']}`",
        f"- **Lane owner:** `{projection['lane_owner']}`",
    ]
    if projection.get("customer_card"):
        lines += [
            "",
            "## Masked Customer Summary",
            "",
            f"- {projection['summary']}",
            f"- **Channel:** `{projection['channel']}` · **Bubble count:** `{projection['bubble_count']}`",
        ]
    else:
        sender = projection["sender"]
        lines.append(f"- **Sender:** `role={sender['role']}`, `host={sender['host']}`")
        lines.append(f"- **Risk:** `{projection['risk']}` · **Updated:** `{projection['updated_at']}` · **Age (s):** `{projection['age_seconds']}`")
        fields = projection["fields_view"]
        lines += [
            "",
            "## Details",
            "",
            f"- **Rule:** `{fields['fact_vs_interpretation_rule']}`",
            f"- **Title:** {fields['title']}",
            f"- **What:** {fields['what']}",
            f"- **Does:** {fields['does']}",
            f"- **Impact:** {fields['impact']}",
            f"- **Round:** `{fields['round']}` · **Duration:** `{fields['duration']}` · **ETA:** `{fields['eta']}`",
        ]
        if isinstance(fields["options"], list):
            lines.append("- **Options:**")
            for opt in fields["options"]:
                lines.append(f"  - `[{opt['index']}]` {opt['label']}")
            lines.append(f"- **Recommended:** `{fields['recommended']}`")
        else:
            lines.append("- **Options:** `not_specified`")
            lines.append(f"- **Recommended:** `{fields['recommended']}`")
        if isinstance(fields["checks"], dict):
            labels = ", ".join(fields["checks"]["labels"])
            lines.append(f"- **Checks ({fields['checks']['count']}):** {labels}")
        else:
            lines.append("- **Checks:** `not_specified`")
        attachments = projection["attachments_view"]
        lines += ["", "## Attachments", ""]
        if not attachments:
            lines.append("- none")
        else:
            for att in attachments:
                if att.get("access") == "runcard_original_only":
                    lines.append(f"- `{att['slot_label']}` ({att['kind']}): `runcard_original_only`")
                else:
                    lines.append(
                        f"- `{att['slot_label']}` ({att['kind']}, `{att.get('mime', 'not_specified')}`, "
                        f"bytes=`{att.get('bytes', 'not_specified')}`, sha256_prefix8=`{att.get('sha256_prefix8', 'not_specified')}`): "
                        f"{att.get('summary', 'not_specified')}"
                    )
    lines += ["", "## Field Meanings (TH)", ""]
    for k, desc in projection["field_meanings"].items():
        lines.append(f"- `{k}`: {desc}")
    return "\n".join(lines) + "\n"


def project_card(
    row: dict[str, Any] | None,
    *,
    allowed_card_ids: Collection[str],
    now_ms: int,
    snapshot_utc: str,
    action: str = "read",
    include_raw_customer_fields: bool = False,
    ceo_media_opt_in: bool = False,
    audit_dir: Path | None = None,
    audit_filename: str = "d010_phase0_audit.jsonl",
) -> dict[str, Any]:
    """Project one card row through the D010 Phase 0 allow-list and output PII gate."""
    def _audit(card_id: str | None, card_version: int | None, outcome: str, reason: str | None) -> None:
        if audit_dir is not None:
            append_d010_audit(
                audit_dir,
                audit_filename,
                card_id=card_id,
                card_version=card_version,
                action=action,
                outcome=outcome,
                reason_code=reason,
                ts=snapshot_utc,
            )

    if row is None:
        _audit(None, None, "refused", "no_card")
        return {"ok": False, "reason_code": "no_card", "projection": None, "markdown": None, "pii_hits": []}

    card_id = str(row.get("card_id") or "").strip()
    if not card_id:
        _audit(None, None, "refused", "no_card")
        return {"ok": False, "reason_code": "no_card", "projection": None, "markdown": None, "pii_hits": []}

    card_version = int(row.get("card_version") or 1)
    if card_id not in allowed_card_ids or int(row.get("advisor_allowed") or 0) != 1:
        _audit(card_id, card_version, "refused", "not_allowed_card")
        return {"ok": False, "reason_code": "not_allowed_card", "projection": None, "markdown": None, "pii_hits": []}

    if _is_hard_excluded(row):
        _audit(card_id, card_version, "refused", "not_allowed_card")
        return {"ok": False, "reason_code": "not_allowed_card", "projection": None, "markdown": None, "pii_hits": []}

    template = str(row.get("template") or "").strip().lower()
    is_customer = (template in CUSTOMER_TEMPLATES) or bool(row.get("customer_card"))
    if is_customer and include_raw_customer_fields:
        _audit(card_id, card_version, "refused", "forbidden_action")
        return {"ok": False, "reason_code": "forbidden_action", "projection": None, "markdown": None, "pii_hits": []}

    eff_status, is_expired = effective_card_status(row, now_ms)
    created_ms = parse_iso_ms(row.get("created_at"))
    age_seconds: int | str = max(0, (int(now_ms) - created_ms) // 1000) if created_ms is not None else "not_specified"
    lane_owner = str(row.get("lane_owner") or "").strip() or "not_specified"
    provenance = {
        "source": "synthetic_scratch_sqlite",
        "snapshot_utc": snapshot_utc,
        "card_version": card_version,
        "version_etag": f"v{card_version}-{card_id[-4:]}",
        "freshness_ttl_s": FRESHNESS_TTL_S,
    }

    if is_customer:
        projection: dict[str, Any] = {
            "card_id": card_id,
            "card_id_tail2": card_id[-2:],
            "card_kind": str(row.get("card_kind") or "ask"),
            "template": template,
            "customer_card": True,
            "summary": f"a customer request of type {template}, status {eff_status}",
            "channel": _val_or_unspecified(row.get("channel")),
            "bubble_count": int(row["bubble_count"]) if row.get("bubble_count") is not None else "not_specified",
            "status": eff_status,
            "is_expired": is_expired,
            "card_version": card_version,
            "created_at": _val_or_unspecified(row.get("created_at")),
            "expires_at": _val_or_unspecified(row.get("expires_at")),
            "lane_owner": lane_owner,
            "provenance": provenance,
            "field_meanings": {
                k: FIELD_MEANINGS[k]
                for k in ("status", "expires_at", "card_version", "lane_owner", "channel", "bubble_count")
            },
        }
    else:
        if template not in ALLOWED_NON_CUSTOMER_TEMPLATES:
            _audit(card_id, card_version, "refused", "not_allowed_card")
            return {"ok": False, "reason_code": "not_allowed_card", "projection": None, "markdown": None, "pii_hits": []}

        fields_raw = _parse_json_maybe(row.get("fields_json") if "fields_json" in row else row.get("fields"), {})
        if not isinstance(fields_raw, dict):
            fields_raw = {}

        options_raw = fields_raw.get("options")
        if isinstance(options_raw, list) and options_raw:
            options_view: list[dict[str, Any]] | str = [
                {
                    "index": idx,
                    "label": str(opt.get("label") if isinstance(opt, dict) else opt).strip(),
                }
                for idx, opt in enumerate(options_raw)
            ]
        else:
            options_view = "not_specified"

        checks_raw = fields_raw.get("checks")
        if isinstance(checks_raw, list) and checks_raw:
            checks_view: dict[str, Any] | str = {
                "count": len(checks_raw),
                "labels": [str(c).strip() for c in checks_raw if str(c).strip()],
            }
        else:
            checks_view = "not_specified"

        rec_raw = fields_raw.get("recommended")
        recommended: int | str = int(rec_raw) if isinstance(rec_raw, int) and not isinstance(rec_raw, bool) else "not_specified"

        fields_view = {
            "title": _val_or_unspecified(fields_raw.get("title")),
            "what": _val_or_unspecified(fields_raw.get("what")),
            "does": _val_or_unspecified(fields_raw.get("does")),
            "impact": _val_or_unspecified(fields_raw.get("impact")),
            "options": options_view,
            "recommended": recommended,
            "checks": checks_view,
            "round": _val_or_unspecified(fields_raw.get("round")),
            "duration": _val_or_unspecified(fields_raw.get("duration")),
            "eta": _val_or_unspecified(fields_raw.get("eta")),
            "fact_vs_interpretation_rule": FACT_VS_INTERPRETATION_RULE,
        }
        sender = {
            "role": _val_or_unspecified(row.get("sender_role")),
            "host": _val_or_unspecified(row.get("sender_host")),
        }
        attachments_view = _sanitize_attachments(
            row.get("attachments_json") if "attachments_json" in row else row.get("attachments"),
            ceo_media_opt_in=ceo_media_opt_in,
        )
        meanings_keys = (
            "what", "does", "impact", "risk", "expires_at", "card_version",
            "recommended", "options", "checks", "round", "duration", "eta",
            "sender", "lane_owner", "status",
        )
        projection = {
            "card_id": card_id,
            "card_id_tail2": card_id[-2:],
            "card_kind": str(row.get("card_kind") or "question"),
            "template": template,
            "risk": _val_or_unspecified(row.get("risk")),
            "sender": sender,
            "lane_owner": lane_owner,
            "status": eff_status,
            "is_expired": is_expired,
            "card_version": card_version,
            "created_at": _val_or_unspecified(row.get("created_at")),
            "updated_at": _val_or_unspecified(row.get("updated_at")),
            "age_seconds": age_seconds,
            "expires_at": _val_or_unspecified(row.get("expires_at")),
            "provenance": provenance,
            "fields_view": fields_view,
            "field_meanings": {k: FIELD_MEANINGS[k] for k in meanings_keys},
            "attachments_view": attachments_view,
        }

    markdown = render_projection_md(projection)
    serialized = json.dumps(projection, ensure_ascii=False)
    pii_hits = sorted(set(scan_pii_or_secret(serialized) + scan_pii_or_secret(markdown)))
    if pii_hits:
        _audit(card_id, card_version, "refused", "pii_pattern")
        return {"ok": False, "reason_code": "pii_pattern", "projection": None, "markdown": None, "pii_hits": pii_hits}

    _audit(card_id, card_version, "ok", None)
    return {"ok": True, "reason_code": None, "projection": projection, "markdown": markdown, "pii_hits": []}
