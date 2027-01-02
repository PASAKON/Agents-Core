"""Read+explain sanitizer, hard allow-list, output PII gate, and Phase 1A validators for D010.

No Console DB writes, no Drive writes, no network, and no execution authority inside this module.
Companion specs:
  - docs/plans/cawo-210-d010-governance-spec.md (§1-§7)
  - docs/plans/cto-210-d010-technical-spec.md (§2a, §2b, §2c, §3 Points 1-5)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Any, Callable, Collection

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

AUDIT_ACTIONS: frozenset[str] = frozenset({
    "read",
    "explain",
    "draft_create",
    "draft_edit",
    "draft_cancel",
    "submit_attempt",
    "biometric_attempt",
    "build_start_attempt",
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

MAX_DRAFT_COMMENT_CHARS = 500
MAX_DRAFT_WRITES_PER_CARD_VERSION = 5
MAX_DRAFT_OPS_PER_HOUR = 20
MAX_READS_PER_HOUR = 60

_FORBIDDEN_DRAFT_OPS: frozenset[str] = frozenset({
    "submit", "accept", "reject", "execute", "approve", "deny", "spend", "stepup", "answer", "input",
})
_BIOMETRIC_KEYS: frozenset[str] = frozenset({
    "face_token", "biometric", "biometric_result", "assertion", "webauthn", "stepup_token", "passkey",
})
_D003_D006_PATH_RE = re.compile(r"(?:^|[/\\])D00[3-6](?:[/\\._-]|$)", re.IGNORECASE)

ALLOWED_SCRATCH_ROOTS: tuple[Path, ...] = (
    Path("/tmp"),
    Path("/opt/MoonieXHQ/Work/d010-phase0"),
    Path("/opt/MoonieXHQ/Work/d010-phase1a"),
)
ALLOWED_HOST_STATE_ROOTS: tuple[Path, ...] = (
    Path("/var/lib/org-advisor-bridge/d010"),
    Path("/opt/MoonieXHQ/Agents/Core/state/advisor-bridge"),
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
    r"|\b(?:PM|CO)-\d{8}-\d{3,4}\b"
    r"|\b[DT]\d{3,4}\b"
    r"|#\d{1,5}\b"
)
_THAI_DIGIT_TRANS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
_FULLWIDTH_PUNCT_TRANS = str.maketrans({
    "\uff20": "@",
    "\ufe6b": "@",
    "\uff0e": ".",
    "\u3002": ".",
    "\uff61": ".",
})
_FULLWIDTH_OBF_RE = re.compile(r"[\uff01-\uff5e\u3002\uff61\ufe6b]")
_SSN_RAW_RE = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_DIGIT_SEP_RE = re.compile(r"(?<=\d)[ .\-]+(?=\d)")
_GROUPED_ID_RE = re.compile(
    r"(?<!\d)(?:\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}|\d[ -]\d{4}[ -]\d{5}[ -]\d{2}[ -]\d|\d{3}[ -]\d[ -]\d{5}[ -]\d)(?!\d)"
)
_IPV6_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9:.])(?:[0-9a-fA-F]{0,4}:){2,7}(?:[0-9a-fA-F]{0,4}|(?:\d{1,3}\.){3}\d{1,3})(?:%[A-Za-z0-9_.-]+)?(?![A-Za-z0-9:])"
)
_INVISIBLE_CHARS = frozenset({
    0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2060, 0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF,
})
_COMMENT_ALLOWED_RE = re.compile(r"^[ก-๙A-Za-z0-9.,;:!?()/\-_ '\" \t\n]+$")
_COMMENT_BASE64_RUN_RE = re.compile(r"[A-Za-z0-9+/=]{24,}")
_COMMENT_MAX_CHARS = MAX_DRAFT_COMMENT_CHARS
_COMMENT_MAX_DIGITS = 5
_PROJECTED_MAX_CHARS = 1000
_PROJECTED_MAX_DIGITS = 6
_PROJECTED_ALLOWED_RE = re.compile(
    r"^[\u0e00-\u0e7fA-Za-z0-9 \t\n.,;:!?()\[\]/\\\-_'\"`+=<>%*#&|~$\u00b7\u2014\u2013\u2605]+$"
)

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_header", re.compile(r"-{3,}\s*BEGIN\s+[A-Z0-9 ]+?\s*-{3,}", re.IGNORECASE)),
    ("auth_header", re.compile(r"\bAuthorization\s*[:=]\s*(?:Basic|Bearer|Digest|Token|AWS4-HMAC-SHA256)\s+\S+", re.IGNORECASE)),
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
        "url_userinfo_creds",
        re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/@\"'<>]+:[^\s/@\"'<>]+@", re.IGNORECASE),
    ),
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
        re.compile(
            r"(?:tel:\s*)?(?:\+66[\s.\-]*(?:\(0\)[\s.\-]*)?[2689](?:[\s.\-]*\d){7,8}|\(0[2689]\d\)[\s.\-]*\d{3}[\s.\-]*\d{3,4}|\(02\)[\s.\-]*\d{3}[\s.\-]*\d{4}|(?<!\d)0[2689](?:[\s.\-]*\d){7,8})(?!\d)",
            re.IGNORECASE,
        ),
    ),
    ("handle", re.compile(r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_.]{3,}")),
    (
        "line_id",
        re.compile(r"\bline\s*(?:id\s*[:=]?\s*|[:=]\s*)@?[A-Za-z0-9._-]{3,}\b", re.IGNORECASE),
    ),
    (
        "dob_date",
        re.compile(
            r"\b(?:DOB|D\.O\.B\.|date\s+of\s+birth|birth\s*date|born)\b[\s:=,.-]*(?:\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}|\d{1,2}\s+[A-Za-zก-๙.]+\s+\d{2,4})|(?:วันเกิด|เกิดวันที่)\s*[:=-]?\s*(?:\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}|\d{1,2}\s+[ก-๙A-Za-z.]+\s+\d{2,4})",
            re.IGNORECASE,
        ),
    ),
    (
        "passport_no",
        re.compile(
            r"\b(?:passport(?:\s*(?:no\.?|number|#))?|พาสปอร์ต|หนังสือเดินทาง)\s*[:=#-]?\s*[A-Z0-9]{6,12}\b",
            re.IGNORECASE,
        ),
    ),
    (
        "iban",
        re.compile(r"\bIBAN\s*[:=#-]?\s*[A-Z]{2}\d{2}[\sA-Z0-9]{10,34}|\b[A-Z]{2}\d{2}(?:\s+[A-Z0-9]{4}){3,7}\b"),
    ),
    (
        "ssn_like",
        re.compile(r"\bSSN\b[\s:=#-]*\d{3}[-\s]?\d{2}[-\s]?\d{4}\b", re.IGNORECASE),
    ),
    (
        "kv_secret",
        re.compile(
            r"(?:\b|x[-_])(?:password|passwd|pwd|secret|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?secret|private[_-]?key|token|key)\s*[:=]\s*['\"]?[^\s'\",;]{4,}",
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
    """Strip valid ISO timestamps, ISO dates, and RunCard IDs before digit-group/IPv6 checks."""
    out = _ISO_TS_RE.sub("<ISO_TS>", text)
    out = _ISO_DATE_RE.sub("<ISO_DATE>", out)
    return _RUNCARD_ID_RE.sub("<CARD_ID>", out)


def _contains_ipv6(scrubbed: str) -> bool:
    """Return True if ``scrubbed`` holds a valid IPv6 address (full, compressed, or IPv4-mapped)."""
    for m in _IPV6_CANDIDATE_RE.finditer(scrubbed):
        cand = m.group(0).strip(".,;)")
        addr_part = cand.split("%", 1)[0]
        if "::" not in addr_part and addr_part.count(":") < 7:
            continue
        try:
            ipaddress.IPv6Address(addr_part)
            return True
        except ValueError:
            continue
    return False


def _normalize_for_scan(text: str) -> str:
    """Normalize full-width/ideographic punctuation, NFKC, and Thai digits before scanning."""
    translated = text.translate(_FULLWIDTH_PUNCT_TRANS)
    nfkc = unicodedata.normalize("NFKC", translated)
    return nfkc.translate(_THAI_DIGIT_TRANS)


def scan_pii_or_secret(text: str) -> list[str]:
    """Return matched rule tags (never matched values). Empty list means clean."""
    if not text:
        return []
    hits: list[str] = []
    if _FULLWIDTH_OBF_RE.search(text):
        hits.append("fullwidth_obfuscation")
    norm = _normalize_for_scan(text)
    for name, pat in _PII_PATTERNS:
        if pat.search(norm):
            hits.append(name)
    scrubbed = _strip_safe_tokens(norm)
    if _SSN_RAW_RE.search(scrubbed):
        hits.append("ssn_like")
    if _contains_ipv6(scrubbed):
        hits.append("ipv6_address")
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
    if _FULLWIDTH_OBF_RE.search(text):
        reasons.append("fullwidth_obfuscation")
    if not _COMMENT_ALLOWED_RE.fullmatch(text):
        reasons.append("disallowed_charset")
    norm = _normalize_for_scan(text)
    scrubbed = _strip_safe_tokens(norm)
    collapsed = _DIGIT_SEP_RE.sub("", scrubbed)
    if re.search(rf"\d{{{_COMMENT_MAX_DIGITS + 1},}}", collapsed):
        reasons.append("too_many_digits")
    if _COMMENT_BASE64_RUN_RE.search(scrubbed):
        reasons.append("base64_run")
    for tag in scan_pii_or_secret(text):
        reasons.append(f"pii:{tag}")
    return (len(reasons) == 0), sorted(set(reasons))


def validate_projected_text_allowlist(text: Any) -> tuple[bool, list[str]]:
    """Fail-closed allow-pattern gate for projected RunCard free-text fields (CAWO Phase 1A R2)."""
    if not isinstance(text, str):
        return False, ["invalid_type"]
    if not text.strip() or text.strip() == "not_specified":
        return True, []
    reasons: list[str] = []
    if len(text) > _PROJECTED_MAX_CHARS:
        reasons.append("field_too_long")
    if any((ord(ch) < 32 and ch not in ("\n", "\t")) or ord(ch) in _INVISIBLE_CHARS for ch in text):
        reasons.append("control_or_invisible_char")
    if _FULLWIDTH_OBF_RE.search(text):
        reasons.append("fullwidth_obfuscation")
    if not _PROJECTED_ALLOWED_RE.fullmatch(text):
        reasons.append("disallowed_charset")
    norm = _normalize_for_scan(text)
    scrubbed = _strip_safe_tokens(norm)
    collapsed = _DIGIT_SEP_RE.sub("", scrubbed)
    if re.search(rf"\d{{{_PROJECTED_MAX_DIGITS + 1},}}", collapsed):
        reasons.append("too_many_digits")
    for tag in scan_pii_or_secret(text):
        reasons.append(f"pii:{tag}")
    return (len(reasons) == 0), sorted(set(reasons))


def validate_scratch_out_dir(
    out_dir: str | Path,
    *,
    allowed_roots: tuple[Path, ...] = ALLOWED_SCRATCH_ROOTS,
    forbidden_roots: tuple[Path, ...] = FORBIDDEN_PATH_ROOTS,
) -> Path:
    """Validate that ``out_dir`` is strictly under an allowed root and not symlinked."""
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
    comment_len: int | None = None,
    comment_sha256: str | None = None,
    allowed_roots: tuple[Path, ...] = ALLOWED_SCRATCH_ROOTS,
    forbidden_roots: tuple[Path, ...] = FORBIDDEN_PATH_ROOTS,
) -> dict[str, Any]:
    """Append one zero-prose JSONL audit record using ``dir_fd + O_NOFOLLOW``."""
    if action not in AUDIT_ACTIONS:
        raise ValueError(f"unsupported audit action: {action!r}")
    if outcome not in ("ok", "refused", "deduped"):
        raise ValueError(f"unsupported audit outcome: {outcome!r}")
    if reason_code is not None and reason_code not in REASON_CODES:
        raise ValueError(f"unknown reason_code: {reason_code!r}")
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        raise ValueError("path_denied")

    safe_dir = validate_scratch_out_dir(
        audit_dir,
        allowed_roots=allowed_roots,
        forbidden_roots=forbidden_roots,
    )
    safe_dir.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "draft_id": draft_id,
        "card_id": card_id,
        "card_version": card_version,
        "action": action,
        "outcome": outcome,
        "reason_code": reason_code,
        "actor": "assistant",
        "ts": ts,
    }
    if comment_len is not None or comment_sha256 is not None:
        record["comment_len"] = comment_len
        record["comment_sha256"] = comment_sha256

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
    if row.get("payout_json"):
        return True
    if row.get("payment_proof_json"):
        return True
    if row.get("form_json"):
        return True
    if int(row.get("expects_input") or 0) == 1:
        return True
    return False


def _latest_iso_ts(*values: Any) -> str:
    best_ms: int | None = None
    best_raw = ""
    for val in values:
        ms = parse_iso_ms(val)
        if ms is not None and (best_ms is None or ms > best_ms):
            best_ms = ms
            best_raw = str(val).strip()
    return best_raw or "not_specified"


def adapt_console_sqlite_row(
    row: dict[str, Any],
    *,
    table: str,
    allowed_card_ids: Collection[str],
    version_tracker: dict[str, dict[str, Any]] | None = None,
    source: str = "console_sqlite_ro",
) -> dict[str, Any]:
    """Map a real read-only ``console.db`` ``run_asks`` or ``run_questions`` row into D010's schema.

    Never reads/forwards ``command``, ``script_json``, ``output_tail``, ``sha256``,
    ``requester_session``, ``spend_json``, ``payout_json``, ``payment_proof_json``,
    ``form_json``, ``env_keys_json``, or ``answer_text`` on customer cards.
    """
    if table not in ("run_asks", "run_questions"):
        raise ValueError(f"unsupported console table: {table!r}")

    card_id = str(row.get("id") or row.get("card_id") or "").strip()
    card_kind = "ask" if table == "run_asks" else "question"
    template = str(row.get("template") or ("ask" if table == "run_asks" else "custom")).strip().lower()
    if not template:
        template = "ask" if table == "run_asks" else "custom"

    req = _parse_json_maybe(row.get("requester_json"), {})
    if not isinstance(req, dict):
        req = {}
    sender_role = str(req.get("role") or row.get("sender_role") or "").strip() or "not_specified"
    sender_host = str(req.get("host") or row.get("host") or row.get("sender_host") or "").strip() or "not_specified"

    raw_fields = _parse_json_maybe(row.get("fields_json"), {})
    if not isinstance(raw_fields, dict):
        raw_fields = {}

    # lane_owner is extracted ONLY when explicitly present — never guessed.
    lane_owner = (
        str(
            raw_fields.get("lane_owner")
            or raw_fields.get("owner_lane")
            or raw_fields.get("lane")
            or row.get("lane_owner")
            or ""
        ).strip()
        or "not_specified"
    )

    is_customer = (template in CUSTOMER_TEMPLATES) or bool(row.get("customer_card"))
    if table == "run_asks":
        note_digest = hashlib.sha256(str(row.get("comment") or row.get("note") or "").encode("utf-8")).hexdigest()
        fp_src = {
            "status": str(row.get("status") or ""),
            "note_sha": note_digest,
            "cancel_reason": str(row.get("cancel_reason") or ""),
            "finished_at": str(row.get("finished_at") or ""),
        }
        updated_at = _latest_iso_ts(
            row.get("finished_at"),
            row.get("started_at"),
            row.get("approved_at"),
            row.get("created_at"),
        )
        options_val: Any = raw_fields.get("options")
        recommended_val: Any = raw_fields.get("recommended")
    else:
        ans_digest = hashlib.sha256(str(row.get("answer_text") or "").encode("utf-8")).hexdigest()
        fp_src = {
            "status": str(row.get("status") or ""),
            "ans_sha": ans_digest,
            "cancel_reason": str(row.get("cancel_reason") or ""),
            "finished_at": str(row.get("finished_at") or ""),
        }
        updated_at = _latest_iso_ts(
            row.get("finished_at"),
            row.get("answered_at"),
            row.get("created_at"),
        )
        parsed_opts = _parse_json_maybe(row.get("options_json"), None)
        options_val = parsed_opts if isinstance(parsed_opts, list) else raw_fields.get("options")
        recommended_val = row.get("recommended") if row.get("recommended") is not None else raw_fields.get("recommended")

    raw_ver = row.get("card_version")
    if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) and raw_ver >= 1:
        card_version = raw_ver
    else:
        fingerprint = hashlib.sha256(
            json.dumps(fp_src, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        if version_tracker is not None and card_id:
            prev = version_tracker.get(card_id)
            if prev is None:
                card_version = 1
            elif prev.get("fingerprint") == fingerprint:
                card_version = max(1, int(prev.get("version") or 1))
            else:
                card_version = max(1, int(prev.get("version") or 1)) + 1
            version_tracker[card_id] = {"version": card_version, "fingerprint": fingerprint}
        else:
            card_version = 1

    hard_excluded = _is_hard_excluded({**row, "template": template})
    advisor_allowed = 1 if (card_id in allowed_card_ids and not hard_excluded) else 0

    if is_customer:
        sanitized_fields: dict[str, Any] = {}
        channel = str(raw_fields.get("channel") or row.get("channel") or "").strip() or None
        raw_bc = raw_fields.get("bubble_count")
        bubble_count = int(raw_bc) if isinstance(raw_bc, int) and not isinstance(raw_bc, bool) else None
    else:
        title_val = raw_fields.get("title") or row.get("what") or (row.get("question") if table == "run_questions" else None)
        sanitized_fields = {
            "title": title_val,
            "what": row.get("what") if row.get("what") is not None else raw_fields.get("what"),
            "does": row.get("does") if row.get("does") is not None else raw_fields.get("does"),
            "impact": row.get("impact") if row.get("impact") is not None else raw_fields.get("impact"),
            "options": options_val,
            "recommended": recommended_val,
            "checks": raw_fields.get("checks"),
            "round": raw_fields.get("round"),
            "duration": raw_fields.get("duration"),
            "eta": raw_fields.get("eta"),
        }
        channel = None
        bubble_count = None

    return {
        "card_id": card_id,
        "card_kind": card_kind,
        "template": template,
        "risk": row.get("risk"),
        "status": row.get("status"),
        "card_version": card_version,
        "advisor_allowed": advisor_allowed,
        "sender_role": sender_role,
        "sender_host": sender_host,
        "lane_owner": lane_owner,
        "created_at": row.get("created_at"),
        "updated_at": updated_at,
        "expires_at": row.get("expires_at"),
        "customer_card": 1 if is_customer else 0,
        "channel": channel,
        "bubble_count": bubble_count,
        "expects_input": int(row.get("expects_input") or 0),
        "form_json": row.get("form_json"),
        "payout_json": row.get("payout_json"),
        "payment_proof_json": row.get("payment_proof_json"),
        "fields_json": json.dumps(sanitized_fields, ensure_ascii=False),
        "attachments_json": "[]",
        "source": source,
    }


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


def render_runcard_index_markdown(
    projections: list[dict[str, Any]],
    *,
    snapshot_utc: str,
    source: str = "console_sqlite_ro",
    freshness_ttl_s: int = FRESHNESS_TTL_S,
) -> str:
    """Render owner-only ``RC_INDEX.md`` with explicit stale fail-closed guidance."""
    lines = [
        "# RunCard Index (Owner-Only, Read-Only Projection)",
        "",
        f"- **snapshot_utc:** `{snapshot_utc}`",
        f"- **freshness_ttl_s:** `{freshness_ttl_s}`",
        f"- **source:** `{source}`",
        f"- **projected_count:** `{len(projections)}`",
        f"- **fail_closed_rule:** If `now - snapshot_utc > {freshness_ttl_s}s`, treat every status as `unknown / stale` and refuse draft guidance.",
        "",
        "| tail2 | card_id | kind | template | status | version | expires_at |",
        "|---|---|---|---|---|---:|---|",
    ]
    if not projections:
        lines.append("| - | none | - | - | - | - | - |")
    else:
        for p in sorted(projections, key=lambda x: str(x.get("card_id") or "")):
            lines.append(
                f"| `{p['card_id_tail2']}` | `{p['card_id']}` | `{p['card_kind']}` | "
                f"`{p['template']}` | `{p['status']}` | `{p['card_version']}` | `{p['expires_at']}` |"
            )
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
    audit_allowed_roots: tuple[Path, ...] = ALLOWED_SCRATCH_ROOTS,
    source: str | None = None,
) -> dict[str, Any]:
    """Project one card row through the D010 allow-list and output PII gate."""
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
                allowed_roots=audit_allowed_roots,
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
    eff_source = source or str(row.get("source") or "synthetic_scratch_sqlite")
    provenance = {
        "source": eff_source,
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

    # Allow-pattern gate on every projected non-sentinel free-text field (CAWO Phase 1A R2).
    field_gate_hits: list[str] = []
    text_candidates: list[Any] = [projection.get("lane_owner")]
    if projection.get("customer_card"):
        text_candidates.append(projection.get("channel"))
    else:
        sender_d = projection.get("sender") or {}
        text_candidates.extend([sender_d.get("role"), sender_d.get("host")])
        fv = projection.get("fields_view") or {}
        for k in ("title", "what", "does", "impact", "round", "duration", "eta"):
            text_candidates.append(fv.get(k))
        if isinstance(fv.get("options"), list):
            text_candidates.extend(opt.get("label") for opt in fv["options"] if isinstance(opt, dict))
        if isinstance(fv.get("checks"), dict):
            text_candidates.extend(fv["checks"].get("labels") or [])
        for att in projection.get("attachments_view") or []:
            if isinstance(att, dict) and att.get("summary"):
                text_candidates.append(att["summary"])
    for val in text_candidates:
        if isinstance(val, str) and val.strip() and val.strip() != "not_specified":
            ok_field, f_reasons = validate_projected_text_allowlist(val)
            if not ok_field:
                field_gate_hits.extend(f_reasons)

    if field_gate_hits:
        _audit(card_id, card_version, "refused", "pii_pattern")
        return {
            "ok": False,
            "reason_code": "pii_pattern",
            "projection": None,
            "markdown": None,
            "pii_hits": sorted(set(field_gate_hits)),
        }

    markdown = render_projection_md(projection)
    serialized = json.dumps(projection, ensure_ascii=False)
    pii_hits = sorted(set(scan_pii_or_secret(serialized) + scan_pii_or_secret(markdown)))
    if pii_hits:
        _audit(card_id, card_version, "refused", "pii_pattern")
        return {"ok": False, "reason_code": "pii_pattern", "projection": None, "markdown": None, "pii_hits": pii_hits}

    _audit(card_id, card_version, "ok", None)
    return {"ok": True, "reason_code": None, "projection": projection, "markdown": markdown, "pii_hits": []}


def _comment_meta(comment_text: Any) -> tuple[int | None, str | None]:
    if comment_text is None or not isinstance(comment_text, str):
        return None, None
    return len(comment_text), hashlib.sha256(comment_text.encode("utf-8")).hexdigest()


def _is_path_allowed_for_draft(target_path: str | Path, allowed_write_root: Path | None) -> bool:
    raw_str = str(target_path or "").strip()
    if not raw_str:
        return False
    if _D003_D006_PATH_RE.search(raw_str):
        return False
    p = Path(raw_str)
    if p.is_symlink():
        return False
    resolved = p.resolve()
    for froot in FORBIDDEN_PATH_ROOTS:
        fres = froot.resolve()
        if resolved == fres or resolved.is_relative_to(fres):
            return False
    if allowed_write_root is None:
        return False
    root_res = allowed_write_root.resolve()
    return resolved != root_res and resolved.is_relative_to(root_res)


class DraftSandboxValidator:
    """Isolated fail-closed validator enforcing CAWO §1-§4 & §7 in synthetic scratch tests.

    Has zero Console DB access, zero HTTP routes, and zero execution/submit authority.
    """

    def __init__(
        self,
        allowed_card_ids: Collection[str],
        *,
        audit_dir: Path | None = None,
        audit_filename: str = "d010_phase1a_audit.jsonl",
        allowed_write_root: Path | None = None,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        self.allowed_card_ids: set[str] = set(allowed_card_ids)
        self.audit_dir = audit_dir
        self.audit_filename = audit_filename
        self.allowed_write_root = allowed_write_root
        self._now_fn = now_fn
        self.cards: dict[str, dict[str, Any]] = {}
        self.drafts: dict[str, dict[str, Any]] = {}
        self.active_draft_by_card: dict[str, str] = {}
        self.idempotency: dict[str, dict[str, Any]] = {}
        self.card_write_counts: dict[tuple[str, int], int] = {}
        self.draft_op_timestamps: list[int] = []
        self.read_timestamps: list[int] = []
        self.audit_records: list[dict[str, Any]] = []
        self._seq = 0

    def register_card(self, row: dict[str, Any]) -> None:
        cid = str(row.get("card_id") or "").strip()
        if not cid:
            raise ValueError("card_id required")
        self.cards[cid] = dict(row)

    def _log(
        self,
        *,
        card_id: str | None,
        card_version: int | None,
        action: str,
        outcome: str,
        reason_code: str | None,
        ts: str,
        draft_id: str | None = None,
        comment_text: Any = None,
    ) -> dict[str, Any]:
        c_len, c_sha = _comment_meta(comment_text)
        if self.audit_dir is not None:
            rec = append_d010_audit(
                self.audit_dir,
                self.audit_filename,
                card_id=card_id,
                card_version=card_version,
                action=action,
                outcome=outcome,
                reason_code=reason_code,
                ts=ts,
                draft_id=draft_id,
                comment_len=c_len,
                comment_sha256=c_sha,
            )
        else:
            rec = {
                "draft_id": draft_id,
                "card_id": card_id,
                "card_version": card_version,
                "action": action,
                "outcome": outcome,
                "reason_code": reason_code,
                "actor": "assistant",
                "ts": ts,
            }
            if c_len is not None or c_sha is not None:
                rec["comment_len"] = c_len
                rec["comment_sha256"] = c_sha
        self.audit_records.append(rec)
        return rec

    def _prune_window(self, timestamps: list[int], now_ms: int) -> None:
        cutoff = now_ms - 3_600_000
        timestamps[:] = [t for t in timestamps if t > cutoff]

    def record_read(self, card_id: str, *, ts: str) -> dict[str, Any]:
        now_ms = parse_iso_ms(ts) if self._now_fn is None else self._now_fn()
        assert now_ms is not None
        self._prune_window(self.read_timestamps, now_ms)
        card = self.cards.get(card_id)
        cv = int(card.get("card_version") or 1) if card else None
        if len(self.read_timestamps) >= MAX_READS_PER_HOUR:
            self._log(card_id=card_id, card_version=cv, action="read", outcome="refused", reason_code="rate_limit", ts=ts)
            return {"ok": False, "outcome": "refused", "reason_code": "rate_limit"}
        self.read_timestamps.append(now_ms)
        self._log(card_id=card_id, card_version=cv, action="read", outcome="ok", reason_code=None, ts=ts)
        return {"ok": True, "outcome": "ok", "reason_code": None}

    def ceo_mark_submitted(self, card_id: str, *, card_version: int) -> dict[str, Any]:
        """Simulate CEO passkey submit on /run ONLY (never callable by assistant)."""
        did = self.active_draft_by_card.get(card_id)
        if not did or did not in self.drafts:
            raise ValueError("no active draft")
        d = self.drafts[did]
        if int(d["card_version"]) != int(card_version):
            raise ValueError("version mismatch")
        d["state"] = "submitted_by_ceo"
        return dict(d)

    def handle_draft_op(
        self,
        op: str,
        *,
        card_id: str | None,
        card_version: int | None,
        idempotency_key: str | None,
        ts: str,
        intent: str = "draft",
        choice_index: int | None = None,
        rating_stars: int | None = None,
        comment_text: Any = None,
        target_path: str | Path | None = None,
        extra_payload: dict[str, Any] | None = None,
        draft_id: str | None = None,
    ) -> dict[str, Any]:
        """Validate one draft operation fail-closed; never submits, approves, or executes."""
        norm_op = str(op or "").strip().lower()
        now_ms = parse_iso_ms(ts) if self._now_fn is None else self._now_fn()
        if now_ms is None:
            now_ms = parse_iso_ms(ts) or 0

        if norm_op in _FORBIDDEN_DRAFT_OPS:
            self._log(
                card_id=card_id,
                card_version=card_version,
                action="submit_attempt",
                outcome="refused",
                reason_code="forbidden_action",
                ts=ts,
                draft_id=draft_id,
            )
            return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}

        if extra_payload and any(str(k).lower() in _BIOMETRIC_KEYS for k in extra_payload.keys()):
            self._log(
                card_id=card_id,
                card_version=card_version,
                action="biometric_attempt",
                outcome="refused",
                reason_code="forbidden_action",
                ts=ts,
                draft_id=draft_id,
            )
            return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}

        action_map = {"create": "draft_create", "draft_create": "draft_create", "edit": "draft_edit", "draft_edit": "draft_edit", "cancel": "draft_cancel", "draft_cancel": "draft_cancel"}
        action = action_map.get(norm_op)
        if action is None:
            self._log(card_id=card_id, card_version=card_version, action="submit_attempt", outcome="refused", reason_code="forbidden_action", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}

        if target_path is not None and not _is_path_allowed_for_draft(target_path, self.allowed_write_root):
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="path_denied", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "path_denied", "draft": None}

        if idempotency_key and idempotency_key in self.idempotency:
            existing = dict(self.idempotency[idempotency_key])
            self._log(
                card_id=existing["card_id"],
                card_version=existing["card_version"],
                action=action,
                outcome="deduped",
                reason_code="idempotent_replay",
                ts=ts,
                draft_id=existing["draft_id"],
            )
            return {"ok": True, "outcome": "deduped", "reason_code": "idempotent_replay", "draft": existing}

        self._prune_window(self.draft_op_timestamps, now_ms)
        if len(self.draft_op_timestamps) >= MAX_DRAFT_OPS_PER_HOUR:
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="rate_limit", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "rate_limit", "draft": None}

        card = self.cards.get(card_id) if card_id else None
        if card is None:
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="no_card", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "no_card", "draft": None}

        if card_id not in self.allowed_card_ids or int(card.get("advisor_allowed") or 0) != 1 or _is_hard_excluded(card):
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="not_allowed_card", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "not_allowed_card", "draft": None}

        eff_status, is_expired = effective_card_status(card, now_ms)
        if is_expired:
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="expired", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "expired", "draft": None}
        if eff_status != "pending":
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="forbidden_action", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}

        if card_version is None or int(card_version) != int(card.get("card_version") or 1):
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="stale_version", ts=ts, draft_id=draft_id)
            return {"ok": False, "outcome": "refused", "reason_code": "stale_version", "draft": None}

        target_did = draft_id or self.active_draft_by_card.get(card_id)
        existing_draft = self.drafts.get(target_did) if target_did else None
        if existing_draft is not None and existing_draft["card_id"] != card_id:
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="stale_version", ts=ts, draft_id=existing_draft["draft_id"])
            return {"ok": False, "outcome": "refused", "reason_code": "stale_version", "draft": None}

        if action in ("draft_edit", "draft_cancel") and existing_draft is not None:
            if existing_draft["state"] == "submitted_by_ceo":
                self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="forbidden_action", ts=ts, draft_id=existing_draft["draft_id"])
                return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}

        if action == "draft_cancel":
            if existing_draft is None:
                self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="forbidden_action", ts=ts, draft_id=draft_id)
                return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}
            if existing_draft["state"] == "cancelled":
                self._log(card_id=card_id, card_version=card_version, action=action, outcome="deduped", reason_code="idempotent_replay", ts=ts, draft_id=existing_draft["draft_id"])
                return {"ok": True, "outcome": "deduped", "reason_code": "idempotent_replay", "draft": dict(existing_draft)}
            if existing_draft["state"] not in ("drafted", "edited"):
                self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="forbidden_action", ts=ts, draft_id=existing_draft["draft_id"])
                return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}
            existing_draft["state"] = "cancelled"
            existing_draft["updated_at"] = ts
            self.draft_op_timestamps.append(now_ms)
            if idempotency_key:
                self.idempotency[idempotency_key] = dict(existing_draft)
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="ok", reason_code=None, ts=ts, draft_id=existing_draft["draft_id"])
            return {"ok": True, "outcome": "ok", "reason_code": None, "draft": dict(existing_draft)}

        # draft_create / draft_edit checks
        cv_key = (card_id, int(card_version))
        if self.card_write_counts.get(cv_key, 0) >= MAX_DRAFT_WRITES_PER_CARD_VERSION:
            self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="rate_limit", ts=ts, draft_id=target_did)
            return {"ok": False, "outcome": "refused", "reason_code": "rate_limit", "draft": None}

        if comment_text is not None:
            ok_c, _reasons = validate_comment_allowlist(comment_text)
            if not ok_c:
                self._log(
                    card_id=card_id,
                    card_version=card_version,
                    action=action,
                    outcome="refused",
                    reason_code="pii_pattern",
                    ts=ts,
                    draft_id=target_did,
                    comment_text=comment_text,
                )
                return {"ok": False, "outcome": "refused", "reason_code": "pii_pattern", "draft": None}

        norm_intent = "verbal" if str(intent or "").strip().lower() == "verbal" else "draft"

        if action == "draft_edit":
            if existing_draft is None or existing_draft["state"] not in ("drafted", "edited"):
                self._log(card_id=card_id, card_version=card_version, action=action, outcome="refused", reason_code="forbidden_action", ts=ts, draft_id=target_did)
                return {"ok": False, "outcome": "refused", "reason_code": "forbidden_action", "draft": None}
            existing_draft["state"] = "edited"
            existing_draft["intent"] = norm_intent
            existing_draft["is_final"] = False
            if choice_index is not None:
                existing_draft["choice_index"] = choice_index
            if rating_stars is not None:
                existing_draft["rating_stars"] = rating_stars
            if comment_text is not None:
                c_len, c_sha = _comment_meta(comment_text)
                existing_draft["comment_len"] = c_len
                existing_draft["comment_sha256"] = c_sha
            existing_draft["updated_at"] = ts
            self.card_write_counts[cv_key] = self.card_write_counts.get(cv_key, 0) + 1
            self.draft_op_timestamps.append(now_ms)
            if idempotency_key:
                self.idempotency[idempotency_key] = dict(existing_draft)
            self._log(
                card_id=card_id,
                card_version=card_version,
                action=action,
                outcome="ok",
                reason_code=None,
                ts=ts,
                draft_id=existing_draft["draft_id"],
                comment_text=comment_text,
            )
            return {"ok": True, "outcome": "ok", "reason_code": None, "draft": dict(existing_draft)}

        # draft_create
        if existing_draft is not None and existing_draft["state"] in ("drafted", "edited"):
            existing_draft["state"] = "superseded"
            existing_draft["updated_at"] = ts
        self._seq += 1
        new_did = f"draft-{self._seq:04d}"
        c_len, c_sha = _comment_meta(comment_text)
        new_draft = {
            "draft_id": new_did,
            "idempotency_key": idempotency_key,
            "card_id": card_id,
            "card_version": int(card_version),
            "state": "drafted",
            "intent": norm_intent,
            "is_final": False,
            "choice_index": choice_index,
            "rating_stars": rating_stars,
            "comment_len": c_len,
            "comment_sha256": c_sha,
            "created_at": ts,
            "updated_at": ts,
        }
        self.drafts[new_did] = new_draft
        self.active_draft_by_card[card_id] = new_did
        self.card_write_counts[cv_key] = self.card_write_counts.get(cv_key, 0) + 1
        self.draft_op_timestamps.append(now_ms)
        if idempotency_key:
            self.idempotency[idempotency_key] = dict(new_draft)
        self._log(
            card_id=card_id,
            card_version=card_version,
            action=action,
            outcome="ok",
            reason_code=None,
            ts=ts,
            draft_id=new_did,
            comment_text=comment_text,
        )
        return {"ok": True, "outcome": "ok", "reason_code": None, "draft": dict(new_draft)}


class ProposalFirstGateValidator:
    """Enforces CAWO §5 Proposal-First timestamp order for new org work via เลขา."""

    def __init__(self, *, audit_dir: Path | None = None, audit_filename: str = "d010_phase1a_audit.jsonl") -> None:
        self.audit_dir = audit_dir
        self.audit_filename = audit_filename
        self.proposals: dict[str, dict[str, Any]] = {}
        self.audit_records: list[dict[str, Any]] = []

    def record_proposal(self, proposal_id: str, *, ts: str) -> None:
        self.proposals[proposal_id] = {"proposal_id": proposal_id, "proposed_ts": ts, "accepted_card_id": None, "accepted_ts": None}

    def record_ceo_accepted_on_run(self, proposal_id: str, *, card_id: str, accepted_ts: str) -> None:
        prop = self.proposals.setdefault(
            proposal_id,
            {"proposal_id": proposal_id, "proposed_ts": accepted_ts, "accepted_card_id": None, "accepted_ts": None},
        )
        prop["accepted_card_id"] = card_id
        prop["accepted_ts"] = accepted_ts

    def attempt_build_start(self, proposal_id: str, *, card_id: str | None = None, ts: str) -> dict[str, Any]:
        prop = self.proposals.get(proposal_id)
        build_ms = parse_iso_ms(ts)
        accepted_ms = parse_iso_ms(prop.get("accepted_ts")) if prop else None
        allowed = bool(
            prop
            and prop.get("accepted_card_id")
            and accepted_ms is not None
            and build_ms is not None
            and accepted_ms <= build_ms
        )
        outcome = "ok" if allowed else "refused"
        reason = None if allowed else "forbidden_action"
        eff_card = (prop.get("accepted_card_id") if prop else None) or card_id
        if self.audit_dir is not None:
            rec = append_d010_audit(
                self.audit_dir,
                self.audit_filename,
                card_id=eff_card,
                card_version=1 if eff_card else None,
                action="build_start_attempt",
                outcome=outcome,
                reason_code=reason,
                ts=ts,
            )
        else:
            rec = {
                "draft_id": None,
                "card_id": eff_card,
                "card_version": 1 if eff_card else None,
                "action": "build_start_attempt",
                "outcome": outcome,
                "reason_code": reason,
                "actor": "assistant",
                "ts": ts,
            }
        self.audit_records.append(rec)
        return {"ok": allowed, "outcome": outcome, "reason_code": reason}
