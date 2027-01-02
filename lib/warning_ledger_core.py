"""Core domain logic for D011 Phase 1 Blameless C-Level Warning & Recurrence-Prevention Ledger.

CEO Authorization: Q-20270102-1021-c623 (5/5, 2027-01-02T11:21:33Z)
- Locked threshold: red_card_threshold = 3 total confirmed behavior occurrences (1st + 2 repeats).
- Learning-not-penalty lifecycle: observation / under_review cases reclassified as non-lane faults
  transition the SAME original case_id to state='reclassified_system_capa' via an append-only event
  with occurrence_count = 0 (zero deletion, zero penalty).
- Zero real warnings issued in Phase 1.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
try:
    import fcntl
except ImportError:  # pragma: no cover -- non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.request

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = ROOT / "config" / "c-level-detectors.yaml"
DEFAULT_AUDIT_JSONL_PATH = ROOT / "state" / "patrol" / "d011_warning_audit.jsonl"
DEFAULT_CONSOLE_API_URL = os.environ.get("ORG_CONSOLE_API_URL", "http://127.0.0.1:3000").rstrip("/")

GENESIS_SHA256 = "0" * 64
STATES = frozenset(
    {
        "observation",
        "under_review",
        "pending_ceo",
        "active",
        "reclassified_system_capa",
        "archived",
        "withdrawn",
    }
)
EVENT_KINDS = frozenset(
    {
        "observation_opened",
        "lane_statement_recorded",
        "cawo_screened",
        "reclassified_system_capa",
        "ceo_issued",
        "capa_completed",
        "recurrence_confirmed",
        "window_evaluated",
        "archived",
        "reopened",
        "amended",
        "withdrawn",
        "red_card_proposed",
    }
)
FAULT_CLASSES = frozenset({"approval_wait", "quota_or_dep", "system_gap", "behavior", "unknown"})
NON_FAULT_CLASSES = frozenset({"approval_wait", "quota_or_dep", "system_gap"})
PRE_SCREEN_ORDER: tuple[str, ...] = ("approval_wait", "quota_or_dep", "system_gap", "behavior")
SEVERITY_WINDOWS: dict[str, int] = {"minor": 30, "standard": 60, "critical": 90}
OPTION_TO_OUTCOME: dict[int, tuple[str, int]] = {
    1: ("minor", 30),
    2: ("standard", 60),
    3: ("critical", 90),
    4: ("reclassified_system_capa", 0),
}
COVERAGE_STATUSES = frozenset({"measured", "missing_log", "error"})
PRIVILEGED_READ_ALL_ROLES = frozenset({"cawo", "coo", "cos", "ceo"})

_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_Q_ID_RE = re.compile(r"^Q-\d{8}-\d{4}-[0-9a-f]{4}$")
_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,40}$")
_HANDLE_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z0-9_.-]{2,}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_HEX_SHA_RE = re.compile(r"^(?=.*[a-fA-F])[0-9a-fA-F]{7,64}$")
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?\b")
_CARD_ID_RE = re.compile(r"\b(?:Q|RUN|O)-\d{8}-\d{4}-[0-9a-f]{4}\b")
_LONG_DIGITS_RE = re.compile(r"\d{8,}")
_PHONE_RE = re.compile(r"(?:\+\d{1,3}[\s.-]?)?\(?\d{2,4}\)?[\s.-]\d{3,4}[\s.-]\d{3,4}")
_INVIS_RE = re.compile(r"[\u200b-\u200f\ufeff\u202a-\u202e]")

# Built by concatenation so static secret scanners do not flag validator prefix tuples.
_SECRET_SUBSTRINGS = (
    "sk" + "-",
    "ghp" + "_",
    "gho" + "_",
    "glpat" + "-",
    "xoxb" + "-",
    "xoxp" + "-",
    "AKIA" + "",
    "eyJ" + "",
    "Bear" + "er ",
)
_MAX_EVIDENCE_DEPTH = 4
_MAX_EVIDENCE_ITEMS = 64
_MAX_STR_LEN = 200


def _normalize_role(role: str | None) -> str:
    val = str(role or "").strip().lower()
    if val == "cos":
        return "coo"
    return val


def _utc_now(now_utc: datetime | None = None) -> datetime:
    if now_utc is None:
        return datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=timezone.utc)
    return now_utc.astimezone(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return _utc_now(dt).isoformat(timespec="seconds").replace("+00:00", "Z")


def load_detector_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path if path is not None else DEFAULT_CONFIG_PATH
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("c-level-detectors.yaml must be a mapping")
    threshold = int(data.get("red_card_threshold", 3))
    if threshold != 3:
        raise ValueError(f"red_card_threshold locked to 3 per Q-20270102-1021-c623, got {threshold}")
    min_cov = float(data.get("min_coverage_ratio", 0.90))
    if not (0.0 < min_cov <= 1.0):
        raise ValueError(f"invalid min_coverage_ratio: {min_cov}")
    return data


def _validate_text_no_pii(text: str, *, field_name: str, single_line: bool = False) -> str:
    if len(text) > _MAX_STR_LEN:
        raise ValueError(f"evidence field {field_name!r} exceeds {_MAX_STR_LEN} chars (no prose paragraphs)")
    if single_line and ("\n" in text or "\r" in text):
        raise ValueError(f"evidence field {field_name!r} must be single-line")
    if _INVIS_RE.search(text):
        raise ValueError(f"evidence field {field_name!r} contains forbidden invisible characters")
    if _EMAIL_RE.search(text):
        raise ValueError(f"evidence field {field_name!r} contains email address (PII refused)")
    if _HANDLE_RE.search(text):
        raise ValueError(f"evidence field {field_name!r} contains @handle (PII refused)")
    for marker in _SECRET_SUBSTRINGS:
        if marker in text:
            raise ValueError(f"evidence field {field_name!r} contains secret-like token prefix (refused)")
    if not _HEX_SHA_RE.fullmatch(text):
        stripped = _CARD_ID_RE.sub("", _ISO_DATE_RE.sub("", text))
        if _PHONE_RE.search(stripped):
            raise ValueError(f"evidence field {field_name!r} contains phone-like pattern (PII refused)")
        if _LONG_DIGITS_RE.search(stripped):
            raise ValueError(f"evidence field {field_name!r} contains 8+ digit run outside ISO date/SHA (PII refused)")
    return text


def _validate_evidence_value(value: Any, *, field_name: str, depth: int) -> Any:
    if depth > _MAX_EVIDENCE_DEPTH:
        raise ValueError(f"evidence nesting too deep at {field_name!r}")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite float refused at {field_name!r}")
        return value
    if isinstance(value, str):
        return _validate_text_no_pii(value, field_name=field_name)
    if isinstance(value, list):
        if len(value) > _MAX_EVIDENCE_ITEMS:
            raise ValueError(f"evidence list too long at {field_name!r}")
        return [_validate_evidence_value(v, field_name=f"{field_name}[{i}]", depth=depth + 1) for i, v in enumerate(value)]
    if isinstance(value, Mapping):
        if len(value) > _MAX_EVIDENCE_ITEMS:
            raise ValueError(f"evidence dict too large at {field_name!r}")
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not _KEY_RE.fullmatch(k):
                raise ValueError(f"invalid evidence key: {k!r}")
            out[k] = _validate_evidence_value(v, field_name=f"{field_name}.{k}", depth=depth + 1)
        return out
    raise ValueError(f"unsupported evidence value type {type(value).__name__} at {field_name!r}")


def validate_evidence_json(evidence: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(evidence, Mapping):
        raise ValueError("evidence_json must be a mapping")
    return _validate_evidence_value(evidence, field_name="evidence", depth=0)


def compute_event_sha256(prev_sha256: str, event_payload: Mapping[str, Any]) -> str:
    body = {
        "prev_sha256": prev_sha256,
        "case_id": event_payload["case_id"],
        "role_key": event_payload["role_key"],
        "root_cause_id": event_payload["root_cause_id"],
        "event_kind": event_payload["event_kind"],
        "fault_class": event_payload["fault_class"],
        "severity": event_payload.get("severity"),
        "evidence_json": event_payload["evidence_json"],
        "actor_role": event_payload["actor_role"],
        "ceo_card_id": event_payload.get("ceo_card_id"),
        "created_at": event_payload["created_at"],
    }
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canon).hexdigest()


def verify_hash_chain(events: Sequence[Mapping[str, Any]]) -> tuple[bool, str]:
    prev = GENESIS_SHA256
    for idx, ev in enumerate(events):
        got_prev = str(ev.get("prev_sha256") or "")
        got_sha = str(ev.get("row_sha256") or "")
        if got_prev != prev:
            return False, f"prev_sha256_mismatch_at_index_{idx}"
        try:
            expected = compute_event_sha256(prev, ev)
        except KeyError as exc:
            return False, f"missing_field_at_index_{idx}:{exc}"
        if not hmac.compare_digest(got_sha, expected):
            return False, f"row_sha256_mismatch_at_index_{idx}"
        prev = got_sha
    return True, "ok"


def append_jsonl_mirror(path: Path, event_row: Mapping[str, Any]) -> None:
    """Append one hash-chained JSONL event using O_DIRECTORY|O_NOFOLLOW + O_NOFOLLOW|O_APPEND + flock."""
    payload = (json.dumps(dict(event_row), sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(str(parent), dir_flags)
    file_fd = -1
    try:
        file_flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        file_fd = os.open(path.name, file_flags, 0o644, dir_fd=dir_fd)
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            raise OSError("audit mirror is not a regular file")
        if fcntl is not None:
            fcntl.flock(file_fd, fcntl.LOCK_EX)
        try:
            view = memoryview(payload)
            written = 0
            while written < len(view):
                written += os.write(file_fd, view[written:])
        finally:
            if fcntl is not None:
                fcntl.flock(file_fd, fcntl.LOCK_UN)
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        os.close(dir_fd)


def verify_jsonl_mirror(path: Path) -> tuple[bool, int, str]:
    parent = path.parent
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(str(parent), dir_flags)
    except OSError as exc:
        return False, 0, f"dir_open_failed:{type(exc).__name__}"
    file_fd = -1
    try:
        file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        file_fd = os.open(path.name, file_flags, dir_fd=dir_fd)
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            return False, 0, "not_regular_file"
        with os.fdopen(file_fd, "r", encoding="utf-8", closefd=False) as fh:
            events = [json.loads(line) for line in fh if line.strip()]
    except (OSError, ValueError) as exc:
        return False, 0, f"read_failed:{type(exc).__name__}"
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        os.close(dir_fd)
    ok, reason = verify_hash_chain(events)
    return ok, len(events), reason


def _default_console_card_fetcher(question_id: str) -> Mapping[str, Any]:
    url = f"{DEFAULT_CONSOLE_API_URL}/api/run/questions/{question_id}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            if resp.status != 200:
                raise PermissionError(f"console_hub_status_{resp.status}")
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        raise PermissionError(f"console_hub_unavailable:{type(exc).__name__}") from exc
    if not isinstance(data, Mapping):
        raise PermissionError("console_hub_invalid_response")
    return data


def verify_ceo_question_card(
    question_id: str,
    expected_sha256: str,
    *,
    fetcher: Callable[[str], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify an answered operator_passkey_session RunCard question on the Console Hub."""
    qid = str(question_id or "").strip()
    if not _Q_ID_RE.fullmatch(qid):
        raise PermissionError(f"invalid_question_id:{qid!r}")
    exp_sha = str(expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", exp_sha):
        raise PermissionError("invalid_expected_proposal_sha256")
    fetch = fetcher or _default_console_card_fetcher
    rec = fetch(qid)
    if not isinstance(rec, Mapping):
        raise PermissionError("question_record_invalid")
    if str(rec.get("id") or qid) != qid:
        raise PermissionError("question_id_mismatch")
    if str(rec.get("status") or "").strip().lower() != "answered":
        raise PermissionError("question_not_answered")
    ans = rec.get("answer")
    if not isinstance(ans, Mapping):
        raise PermissionError("missing_answer_payload")
    if str(ans.get("via") or "").strip() != "operator_passkey_session":
        raise PermissionError("answer_not_operator_passkey_session")
    got_sha = str(ans.get("proposal_sha256") or rec.get("proposal_sha256") or "").strip().lower()
    if not got_sha or not hmac.compare_digest(got_sha, exp_sha):
        raise PermissionError("proposal_sha256_mismatch")
    opt_raw = ans.get("option")
    try:
        opt_num = int(opt_raw) if opt_raw is not None else 0
    except (TypeError, ValueError) as exc:
        raise PermissionError("invalid_option_number") from exc
    if opt_num not in OPTION_TO_OUTCOME:
        raise PermissionError(f"unsupported_option:{opt_num}")
    outcome_label, window_days = OPTION_TO_OUTCOME[opt_num]
    return {
        "question_id": qid,
        "option": opt_num,
        "outcome": outcome_label,
        "window_days": window_days,
        "proposal_sha256": got_sha,
    }


def _assert_not_self_edit(actor_role: str, target_role_key: str) -> None:
    actor = _normalize_role(actor_role)
    target = _normalize_role(target_role_key)
    if not actor:
        raise PermissionError("actor_role_required")
    if actor == target:
        raise PermissionError(f"self_edit_forbidden:{actor}_cannot_mutate_{target}")


class InMemoryWarningStore:
    """Deterministic offline store enforcing Postgres schema, active dedupe, and event immutability."""

    def __init__(self) -> None:
        self._warnings: dict[str, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._detector_runs: dict[tuple[str, date], dict[str, Any]] = {}
        self._next_event_id = 1

    def get_warning(self, case_id: str) -> dict[str, Any] | None:
        row = self._warnings.get(case_id)
        return copy.deepcopy(row) if row is not None else None

    def find_active(self, role_key: str, root_cause_id: str) -> dict[str, Any] | None:
        rk = _normalize_role(role_key)
        for row in self._warnings.values():
            if row["state"] == "active" and row["role_key"] == rk and row["root_cause_id"] == root_cause_id:
                return copy.deepcopy(row)
        return None

    def list_warnings(self, *, role_key: str | None = None) -> list[dict[str, Any]]:
        if role_key is None:
            return [copy.deepcopy(v) for v in self._warnings.values()]
        rk = _normalize_role(role_key)
        return [copy.deepcopy(v) for v in self._warnings.values() if v["role_key"] == rk]

    def upsert_warning(self, row: Mapping[str, Any]) -> None:
        state = str(row["state"])
        if state not in STATES:
            raise ValueError(f"invalid state: {state!r}")
        if int(row["occurrence_count"]) < 0:
            raise ValueError("occurrence_count must be >= 0")
        if state == "active":
            qid = row.get("issued_q_id")
            if not qid or not str(qid).startswith("Q-"):
                raise ValueError("active warning requires issued_q_id starting with Q-")
            if row.get("severity") not in SEVERITY_WINDOWS or row.get("window_days") not in (30, 60, 90):
                raise ValueError("active warning requires severity and window_days")
            for other_id, other in self._warnings.items():
                if (
                    other_id != row["case_id"]
                    and other["state"] == "active"
                    and other["role_key"] == row["role_key"]
                    and other["root_cause_id"] == row["root_cause_id"]
                ):
                    raise ValueError(f"active_duplicate_root_cause:{other_id}")
        self._warnings[str(row["case_id"])] = copy.deepcopy(dict(row))

    def last_event_sha256(self) -> str:
        if not self._events:
            return GENESIS_SHA256
        return str(self._events[-1]["row_sha256"])

    def append_event(self, event_payload: Mapping[str, Any]) -> dict[str, Any]:
        prev_sha = self.last_event_sha256()
        row_sha = compute_event_sha256(prev_sha, event_payload)
        stored = copy.deepcopy(dict(event_payload))
        stored["event_id"] = self._next_event_id
        stored["prev_sha256"] = prev_sha
        stored["row_sha256"] = row_sha
        self._next_event_id += 1
        self._events.append(stored)
        return copy.deepcopy(stored)

    def list_events(self, *, case_id: str | None = None) -> list[dict[str, Any]]:
        if case_id is None:
            return [copy.deepcopy(ev) for ev in self._events]
        return [copy.deepcopy(ev) for ev in self._events if ev["case_id"] == case_id]

    def update_event(self, _event_id: int, _patch: Mapping[str, Any]) -> None:
        raise RuntimeError("immutable_warning_audit_row")

    def delete_event(self, _event_id: int) -> None:
        raise RuntimeError("immutable_warning_audit_row")

    def upsert_detector_run(
        self,
        detector_id: str,
        run_date_bkk: date,
        coverage_status: str,
        *,
        hits_count: int = 0,
        evidence_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        if coverage_status not in COVERAGE_STATUSES:
            raise ValueError(f"invalid coverage_status: {coverage_status!r}")
        if hits_count < 0:
            raise ValueError("hits_count must be >= 0")
        rec = {
            "detector_id": detector_id,
            "run_date_bkk": run_date_bkk,
            "coverage_status": coverage_status,
            "hits_count": int(hits_count),
            "evidence_ids_json": [str(x) for x in evidence_ids],
        }
        self._detector_runs[(detector_id, run_date_bkk)] = rec
        return copy.deepcopy(rec)

    def list_detector_runs(self, detector_id: str, start_date: date, end_date: date) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for (det, d_bkk), rec in sorted(self._detector_runs.items()):
            if det == detector_id and start_date <= d_bkk <= end_date:
                out.append(copy.deepcopy(rec))
        return out


class PostgresWarningStore:
    """Postgres 16 Hub backend matching scripts/hub/migrations/20270102_d011_warning_ledger.sql."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def _row_to_dict(self, cur: Any, row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))

    def get_warning(self, case_id: str) -> dict[str, Any] | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM c_level_warnings WHERE case_id = %s", (case_id,))
            return self._row_to_dict(cur, cur.fetchone())

    def find_active(self, role_key: str, root_cause_id: str) -> dict[str, Any] | None:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM c_level_warnings WHERE state = 'active' AND role_key = %s AND root_cause_id = %s",
                (_normalize_role(role_key), root_cause_id),
            )
            return self._row_to_dict(cur, cur.fetchone())

    def list_warnings(self, *, role_key: str | None = None) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            if role_key is None:
                cur.execute("SELECT * FROM c_level_warnings ORDER BY created_at DESC, case_id ASC")
            else:
                cur.execute(
                    "SELECT * FROM c_level_warnings WHERE role_key = %s ORDER BY created_at DESC, case_id ASC",
                    (_normalize_role(role_key),),
                )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def upsert_warning(self, row: Mapping[str, Any]) -> None:
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO c_level_warnings (
                    case_id, role_key, root_cause_id, rule_ref, incident_summary,
                    severity, window_days, state, occurrence_count, red_card_eligible,
                    window_started_at, capa_owner, capa_due_at, capa_done_at,
                    detector_id, issued_q_id, created_at, updated_at
                ) VALUES (
                    %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                )
                ON CONFLICT (case_id) DO UPDATE SET
                    severity = EXCLUDED.severity,
                    window_days = EXCLUDED.window_days,
                    state = EXCLUDED.state,
                    occurrence_count = EXCLUDED.occurrence_count,
                    red_card_eligible = EXCLUDED.red_card_eligible,
                    window_started_at = EXCLUDED.window_started_at,
                    capa_owner = EXCLUDED.capa_owner,
                    capa_due_at = EXCLUDED.capa_due_at,
                    capa_done_at = EXCLUDED.capa_done_at,
                    detector_id = EXCLUDED.detector_id,
                    issued_q_id = EXCLUDED.issued_q_id,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    row["case_id"], row["role_key"], row["root_cause_id"], row["rule_ref"],
                    row["incident_summary"], row.get("severity"), row.get("window_days"),
                    row["state"], int(row["occurrence_count"]), bool(row.get("red_card_eligible", False)),
                    row.get("window_started_at"), row["capa_owner"], row.get("capa_due_at"),
                    row.get("capa_done_at"), row["detector_id"], row.get("issued_q_id"),
                    row["created_at"], row["updated_at"],
                ),
            )

    def last_event_sha256(self) -> str:
        with self._conn.cursor() as cur:
            cur.execute("SELECT row_sha256 FROM c_level_warning_events ORDER BY event_id DESC LIMIT 1")
            row = cur.fetchone()
            return str(row[0]) if row else GENESIS_SHA256

    def append_event(self, event_payload: Mapping[str, Any]) -> dict[str, Any]:
        prev_sha = self.last_event_sha256()
        row_sha = compute_event_sha256(prev_sha, event_payload)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO c_level_warning_events (
                    case_id, role_key, root_cause_id, event_kind, fault_class,
                    severity, evidence_json, actor_role, ceo_card_id,
                    prev_sha256, row_sha256, created_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s)
                RETURNING event_id
                """,
                (
                    event_payload["case_id"], event_payload["role_key"], event_payload["root_cause_id"],
                    event_payload["event_kind"], event_payload["fault_class"], event_payload.get("severity"),
                    json.dumps(event_payload["evidence_json"], ensure_ascii=False, sort_keys=True),
                    event_payload["actor_role"], event_payload.get("ceo_card_id"),
                    prev_sha, row_sha, event_payload["created_at"],
                ),
            )
            ev_id = cur.fetchone()[0]
        stored = copy.deepcopy(dict(event_payload))
        stored["event_id"] = ev_id
        stored["prev_sha256"] = prev_sha
        stored["row_sha256"] = row_sha
        return stored

    def list_events(self, *, case_id: str | None = None) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            if case_id is None:
                cur.execute("SELECT * FROM c_level_warning_events ORDER BY event_id ASC")
            else:
                cur.execute(
                    "SELECT * FROM c_level_warning_events WHERE case_id = %s ORDER BY event_id ASC",
                    (case_id,),
                )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def upsert_detector_run(
        self,
        detector_id: str,
        run_date_bkk: date,
        coverage_status: str,
        *,
        hits_count: int = 0,
        evidence_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        if coverage_status not in COVERAGE_STATUSES:
            raise ValueError(f"invalid coverage_status: {coverage_status!r}")
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO c_level_detector_runs (
                    detector_id, run_date_bkk, coverage_status, hits_count, evidence_ids_json
                ) VALUES (%s,%s,%s,%s,%s::jsonb)
                ON CONFLICT (detector_id, run_date_bkk) DO UPDATE SET
                    coverage_status = EXCLUDED.coverage_status,
                    hits_count = EXCLUDED.hits_count,
                    evidence_ids_json = EXCLUDED.evidence_ids_json
                """,
                (detector_id, run_date_bkk, coverage_status, int(hits_count), json.dumps(list(evidence_ids))),
            )
        return {
            "detector_id": detector_id,
            "run_date_bkk": run_date_bkk,
            "coverage_status": coverage_status,
            "hits_count": int(hits_count),
            "evidence_ids_json": list(evidence_ids),
        }

    def list_detector_runs(self, detector_id: str, start_date: date, end_date: date) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT detector_id, run_date_bkk, coverage_status, hits_count, evidence_ids_json
                FROM c_level_detector_runs
                WHERE detector_id = %s AND run_date_bkk BETWEEN %s AND %s
                ORDER BY run_date_bkk ASC
                """,
                (detector_id, start_date, end_date),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]


class WarningLedgerService:
    """Blameless warning lifecycle enforcing CAWO §1-§5 and CTO Q-20270102-1021-c623 invariants."""

    def __init__(
        self,
        store: Any,
        *,
        config: Mapping[str, Any] | None = None,
        audit_jsonl_path: Path | None = None,
        card_fetcher: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> None:
        self.store = store
        cfg = dict(config) if config is not None else load_detector_config()
        self.red_card_threshold = int(cfg.get("red_card_threshold", 3))
        if self.red_card_threshold != 3:
            raise ValueError(f"locked red_card_threshold must be 3, got {self.red_card_threshold}")
        self.min_coverage_ratio = float(cfg.get("min_coverage_ratio", 0.90))
        self.severity_windows = dict(cfg.get("severity_windows") or SEVERITY_WINDOWS)
        self.audit_jsonl_path = audit_jsonl_path
        self.card_fetcher = card_fetcher

    def _emit_event(
        self,
        *,
        case_id: str,
        role_key: str,
        root_cause_id: str,
        event_kind: str,
        fault_class: str,
        severity: str | None,
        evidence: Mapping[str, Any],
        actor_role: str,
        ceo_card_id: str | None = None,
        created_at: datetime | None = None,
    ) -> dict[str, Any]:
        if event_kind not in EVENT_KINDS:
            raise ValueError(f"invalid event_kind: {event_kind!r}")
        if fault_class not in FAULT_CLASSES:
            raise ValueError(f"invalid fault_class: {fault_class!r}")
        clean_ev = validate_evidence_json(evidence)
        ts_str = _iso_utc(_utc_now(created_at))
        row = self.store.append_event(
            {
                "case_id": case_id,
                "role_key": _normalize_role(role_key),
                "root_cause_id": root_cause_id,
                "event_kind": event_kind,
                "fault_class": fault_class,
                "severity": severity,
                "evidence_json": clean_ev,
                "actor_role": _normalize_role(actor_role),
                "ceo_card_id": ceo_card_id,
                "created_at": ts_str,
            }
        )
        if self.audit_jsonl_path is not None:
            append_jsonl_mirror(self.audit_jsonl_path, row)
        return row

    def _require_case(self, case_id: str) -> dict[str, Any]:
        row = self.store.get_warning(case_id)
        if row is None:
            raise KeyError(f"warning_case_not_found:{case_id}")
        return row

    def _latest_screen_fault_class(self, case_id: str) -> str | None:
        events = self.store.list_events(case_id=case_id)
        for ev in reversed(events):
            if ev["event_kind"] == "cawo_screened":
                return str(ev["fault_class"])
        return None

    def open_observation(
        self,
        *,
        case_id: str,
        role_key: str,
        root_cause_id: str,
        rule_ref: str,
        incident_summary: str,
        capa_owner: str,
        detector_id: str,
        actor_role: str,
        evidence: Mapping[str, Any],
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if not _CASE_ID_RE.fullmatch(case_id):
            raise ValueError(f"invalid case_id: {case_id!r}")
        summary = _validate_text_no_pii(incident_summary, field_name="incident_summary", single_line=True)
        clean_evidence = validate_evidence_json(evidence)
        rk = _normalize_role(role_key)
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)
        row = {
            "case_id": case_id,
            "role_key": rk,
            "root_cause_id": root_cause_id.strip(),
            "rule_ref": rule_ref.strip(),
            "incident_summary": summary,
            "severity": None,
            "window_days": None,
            "state": "observation",
            "occurrence_count": 0,
            "red_card_eligible": False,
            "window_started_at": None,
            "capa_owner": _normalize_role(capa_owner),
            "capa_due_at": None,
            "capa_done_at": None,
            "detector_id": detector_id.strip(),
            "issued_q_id": None,
            "created_at": ts_str,
            "updated_at": ts_str,
        }
        self.store.upsert_warning(row)
        self._emit_event(
            case_id=case_id,
            role_key=rk,
            root_cause_id=row["root_cause_id"],
            event_kind="observation_opened",
            fault_class="unknown",
            severity=None,
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        return self._require_case(case_id)

    def record_lane_statement(
        self,
        case_id: str,
        *,
        actor_role: str,
        evidence: Mapping[str, Any],
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        case = self._require_case(case_id)
        _assert_not_self_edit(actor_role, case["role_key"])
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(now_utc)
        if case["state"] == "observation":
            case["state"] = "under_review"
            case["updated_at"] = _iso_utc(ts)
            self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case["root_cause_id"],
            event_kind="lane_statement_recorded",
            fault_class="unknown",
            severity=case.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        return self._require_case(case_id)

    def screen_case(
        self,
        case_id: str,
        *,
        actor_role: str,
        fault_class: str,
        evidence: Mapping[str, Any],
        capa_owner: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """CAWO blameless pre-screen in strict order: approval_wait -> quota_or_dep -> system_gap -> behavior."""
        if fault_class not in FAULT_CLASSES:
            raise ValueError(f"invalid fault_class: {fault_class!r}")
        case = self._require_case(case_id)
        _assert_not_self_edit(actor_role, case["role_key"])
        ts = _utc_now(now_utc)
        if capa_owner is not None:
            case["capa_owner"] = _normalize_role(capa_owner)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case["root_cause_id"],
            event_kind="cawo_screened",
            fault_class=fault_class,
            severity=case.get("severity"),
            evidence=evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        if fault_class in NON_FAULT_CLASSES:
            case["state"] = "reclassified_system_capa"
            case["occurrence_count"] = 0
            case["red_card_eligible"] = False
            case["updated_at"] = _iso_utc(ts)
            self.store.upsert_warning(case)
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case["root_cause_id"],
                event_kind="reclassified_system_capa",
                fault_class=fault_class,
                severity=None,
                evidence=evidence,
                actor_role=actor_role,
                created_at=ts,
            )
        elif fault_class == "unknown":
            case["state"] = "under_review"
            case["occurrence_count"] = 0
            case["updated_at"] = _iso_utc(ts)
            self.store.upsert_warning(case)
        else:
            case["state"] = "pending_ceo"
            case["updated_at"] = _iso_utc(ts)
            self.store.upsert_warning(case)
        return self._require_case(case_id)

    def activate(
        self,
        case_id: str,
        *,
        actor_role: str,
        question_id: str,
        expected_sha256: str,
        evidence: Mapping[str, Any] | None = None,
        capa_due_days: int = 14,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Activate a pending_ceo behavior case ONLY via hub-verified operator_passkey_session Q-card."""
        case = self._require_case(case_id)
        _assert_not_self_edit(actor_role, case["role_key"])
        verified = verify_ceo_question_card(question_id, expected_sha256, fetcher=self.card_fetcher)
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)
        ev = validate_evidence_json(
            dict(evidence) if evidence is not None else {"question_id": verified["question_id"], "option": verified["option"]}
        )
        if verified["outcome"] == "reclassified_system_capa":
            case["state"] = "reclassified_system_capa"
            case["occurrence_count"] = 0
            case["red_card_eligible"] = False
            case["updated_at"] = ts_str
            self.store.upsert_warning(case)
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case["root_cause_id"],
                event_kind="reclassified_system_capa",
                fault_class="system_gap",
                severity=None,
                evidence=ev,
                actor_role=actor_role,
                ceo_card_id=verified["question_id"],
                created_at=ts,
            )
            return self._require_case(case_id)

        if self._latest_screen_fault_class(case_id) != "behavior":
            raise PermissionError("cannot_issue_warning_without_behavior_prescreen")

        existing = self.store.find_active(case["role_key"], case["root_cause_id"])
        if existing is not None and existing["case_id"] != case_id:
            return {
                **existing,
                "deduped": True,
                "deduped_from_case_id": case_id,
            }

        severity = verified["outcome"]
        window_days = int(self.severity_windows.get(severity, verified["window_days"]))
        case["state"] = "active"
        case["severity"] = severity
        case["window_days"] = window_days
        case["window_started_at"] = ts_str
        case["occurrence_count"] = 1
        case["red_card_eligible"] = False
        case["issued_q_id"] = verified["question_id"]
        case["capa_due_at"] = _iso_utc(ts + timedelta(days=max(1, int(capa_due_days))))
        case["updated_at"] = ts_str
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case["root_cause_id"],
            event_kind="ceo_issued",
            fault_class="behavior",
            severity=severity,
            evidence=ev,
            actor_role=actor_role,
            ceo_card_id=verified["question_id"],
            created_at=ts,
        )
        return self._require_case(case_id)

    def record_capa_completed(
        self,
        case_id: str,
        *,
        actor_role: str,
        evidence: Mapping[str, Any],
        completed_at: datetime | None = None,
    ) -> dict[str, Any]:
        case = self._require_case(case_id)
        _assert_not_self_edit(actor_role, case["role_key"])
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(completed_at)
        case["capa_done_at"] = _iso_utc(ts)
        case["updated_at"] = _iso_utc(ts)
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case["root_cause_id"],
            event_kind="capa_completed",
            fault_class="behavior" if case["state"] == "active" else "system_gap",
            severity=case.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        return self._require_case(case_id)

    def confirm_recurrence(
        self,
        case_id: str,
        *,
        actor_role: str,
        fault_class: str,
        evidence: Mapping[str, Any],
        occurred_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Increment occurrence_count ONLY on verified behavior recurrence; reopen if previously archived."""
        if fault_class not in FAULT_CLASSES:
            raise ValueError(f"invalid fault_class: {fault_class!r}")
        case = self._require_case(case_id)
        _assert_not_self_edit(actor_role, case["role_key"])
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(occurred_at)
        ts_str = _iso_utc(ts)

        if fault_class != "behavior":
            ev_kind = "reclassified_system_capa" if fault_class in NON_FAULT_CLASSES else "cawo_screened"
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case["root_cause_id"],
                event_kind=ev_kind,
                fault_class=fault_class,
                severity=case.get("severity"),
                evidence=clean_evidence,
                actor_role=actor_role,
                created_at=ts,
            )
            return self._require_case(case_id)

        # Dedupe onto existing active case for the same (role_key, root_cause_id).
        active = self.store.find_active(case["role_key"], case["root_cause_id"])
        target = active if active is not None else case
        target_id = target["case_id"]
        if target["state"] == "archived":
            target["state"] = "active"
            target["occurrence_count"] = int(target["occurrence_count"]) + 1
            target["window_started_at"] = ts_str
            target["updated_at"] = ts_str
            ev_kind = "reopened"
        elif target["state"] == "active":
            target["occurrence_count"] = int(target["occurrence_count"]) + 1
            target["window_started_at"] = ts_str
            target["updated_at"] = ts_str
            ev_kind = "recurrence_confirmed"
        else:
            raise PermissionError(f"cannot_confirm_recurrence_in_state:{target['state']}")

        hit_threshold = target["occurrence_count"] >= self.red_card_threshold
        if hit_threshold:
            target["red_card_eligible"] = True
        self.store.upsert_warning(target)
        self._emit_event(
            case_id=target_id,
            role_key=target["role_key"],
            root_cause_id=target["root_cause_id"],
            event_kind=ev_kind,
            fault_class="behavior",
            severity=target.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        if hit_threshold:
            self._emit_event(
                case_id=target_id,
                role_key=target["role_key"],
                root_cause_id=target["root_cause_id"],
                event_kind="red_card_proposed",
                fault_class="behavior",
                severity=target.get("severity"),
                evidence={**clean_evidence, "occurrence_count": target["occurrence_count"], "threshold": self.red_card_threshold},
                actor_role=actor_role,
                created_at=ts,
            )
        out = self._require_case(target_id)
        if target_id != case_id:
            out["deduped"] = True
            out["deduped_from_case_id"] = case_id
        return out

    def record_detector_run(
        self,
        detector_id: str,
        run_date_bkk: date,
        coverage_status: str,
        *,
        hits_count: int = 0,
        evidence_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        return self.store.upsert_detector_run(
            detector_id,
            run_date_bkk,
            coverage_status,
            hits_count=hits_count,
            evidence_ids=evidence_ids,
        )

    def evaluate_window(
        self,
        case_id: str,
        *,
        actor_role: str,
        as_of_date: date,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        case = self._require_case(case_id)
        _assert_not_self_edit(actor_role, case["role_key"])
        if case["state"] != "active":
            return {"case_id": case_id, "state": case["state"], "outcome": "not_active"}
        start_raw = case.get("window_started_at")
        start_date = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00")).date() if start_raw else as_of_date
        window_days = int(case.get("window_days") or 30)
        elapsed_days = (as_of_date - start_date).days
        win_start = as_of_date - timedelta(days=window_days - 1)
        runs = self.store.list_detector_runs(case["detector_id"], win_start, as_of_date)
        measured_days = sum(1 for r in runs if r.get("coverage_status") == "measured")
        coverage_ratio = round(measured_days / float(window_days), 4)
        ts = _utc_now(now_utc)

        if case.get("capa_done_at") is None:
            outcome = "capa_pending"
        elif elapsed_days < window_days:
            outcome = "window_still_open"
        elif coverage_ratio < self.min_coverage_ratio:
            outcome = "held_insufficient_detector_coverage"
        else:
            outcome = "archived"

        eval_ev = {
            "elapsed_days": elapsed_days,
            "window_days": window_days,
            "measured_days": measured_days,
            "coverage_ratio": coverage_ratio,
            "outcome": outcome,
        }
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case["root_cause_id"],
            event_kind="window_evaluated",
            fault_class="behavior",
            severity=case.get("severity"),
            evidence=eval_ev,
            actor_role=actor_role,
            created_at=ts,
        )
        if outcome == "archived":
            case["state"] = "archived"
            case["updated_at"] = _iso_utc(ts)
            self.store.upsert_warning(case)
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case["root_cause_id"],
                event_kind="archived",
                fault_class="behavior",
                severity=case.get("severity"),
                evidence=eval_ev,
                actor_role=actor_role,
                created_at=ts,
            )
        return {
            "case_id": case_id,
            "state": self._require_case(case_id)["state"],
            "outcome": outcome,
            "coverage_ratio": coverage_ratio,
            "measured_days": measured_days,
            "window_days": window_days,
        }

    def withdraw(
        self,
        case_id: str,
        *,
        actor_role: str,
        question_id: str,
        expected_sha256: str,
        evidence: Mapping[str, Any],
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Withdraw a case via hub-verified CEO Q-card (zero deletion, full audit chain retained)."""
        case = self._require_case(case_id)
        _assert_not_self_edit(actor_role, case["role_key"])
        verified = verify_ceo_question_card(question_id, expected_sha256, fetcher=self.card_fetcher)
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(now_utc)
        case["state"] = "withdrawn"
        case["occurrence_count"] = 0
        case["red_card_eligible"] = False
        case["updated_at"] = _iso_utc(ts)
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case["root_cause_id"],
            event_kind="withdrawn",
            fault_class="system_gap",
            severity=case.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            ceo_card_id=verified["question_id"],
            created_at=ts,
        )
        return self._require_case(case_id)

    def show(self, *, role_key: str | None = None, include_all: bool = False) -> list[dict[str, Any]]:
        if include_all:
            return self.store.list_warnings()
        return self.store.list_warnings(role_key=role_key)


def _mock_q_card(qid: str, option: int, sha: str, *, status: str = "answered", via: str = "operator_passkey_session") -> dict[str, Any]:
    return {
        "id": qid,
        "status": status,
        "proposal_sha256": sha,
        "answer": {"option": option, "via": via, "proposal_sha256": sha},
    }


def run_synthetic_suite() -> dict[str, Any]:
    """Run all 22 deterministic offline CAWO §5 synthetic cases in memory (0 real warnings written)."""
    results: list[dict[str, Any]] = []
    t0 = datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
    base_sha = "a" * 64

    def _new_svc(cards: Mapping[str, dict[str, Any]] | None = None) -> WarningLedgerService:
        card_map = dict(cards or {})
        return WarningLedgerService(
            InMemoryWarningStore(),
            config={
                "red_card_threshold": 3,
                "min_coverage_ratio": 0.90,
                "severity_windows": dict(SEVERITY_WINDOWS),
            },
            audit_jsonl_path=None,
            card_fetcher=lambda qid: card_map[qid],
        )

    def _record(num: int, name: str, ok: bool, detail: str) -> None:
        results.append({"case": num, "name": name, "passed": bool(ok), "detail": detail})

    # Cases 1-4: approval_wait (2) and quota_or_dep (2) -> 0 warning issued.
    for idx, (fcls, root_c, ev_id) in enumerate(
        [
            ("approval_wait", "rc_wait_red_card", "RUN-20270102-0101-aa01"),
            ("approval_wait", "rc_wait_budget_card", "RUN-20270102-0102-aa02"),
            ("quota_or_dep", "rc_host_at_90pct", "RUN-20270102-0103-aa03"),
            ("quota_or_dep", "rc_upstream_rate_limit", "RUN-20270102-0104-aa04"),
        ],
        start=1,
    ):
        svc = _new_svc()
        cid = f"SYN-00{idx}"
        svc.open_observation(
            case_id=cid, role_key="cto", root_cause_id=root_c, rule_ref="R-SYN",
            incident_summary="synthetic non-fault observation", capa_owner="system",
            detector_id="cto_worker_delegation_telemetry", actor_role="cawo",
            evidence={"ref_id": ev_id}, now_utc=t0,
        )
        out = svc.screen_case(cid, actor_role="cawo", fault_class=fcls, evidence={"ref_id": ev_id}, now_utc=t0)
        ok = out["state"] == "reclassified_system_capa" and out["occurrence_count"] == 0
        _record(idx, f"{fcls}_{root_c}", ok, f"state={out['state']},count={out['occurrence_count']}")

    # Cases 5-7: system_gap (incl. #208 telemetry gap + UI display reclassification on same case_id).
    for idx, (root_c, ev_id) in enumerate(
        [
            ("rc_208_missing_delegation_log", "PR-1497"),
            ("rc_ui_display_stale_label", "RUN-20270102-0106-bb02"),
            ("rc_broken_pipe_mapping", "RUN-20270102-0107-bb03"),
        ],
        start=5,
    ):
        svc = _new_svc()
        cid = f"SYN-00{idx}"
        svc.open_observation(
            case_id=cid, role_key="cto", root_cause_id=root_c, rule_ref="R-208",
            incident_summary="synthetic system gap observation", capa_owner="cto",
            detector_id="cto_worker_delegation_telemetry", actor_role="cawo",
            evidence={"ref_id": ev_id}, now_utc=t0,
        )
        out = svc.screen_case(cid, actor_role="cawo", fault_class="system_gap", evidence={"ref_id": ev_id}, now_utc=t0)
        evs = svc.store.list_events(case_id=cid)
        kinds = [e["event_kind"] for e in evs]
        ok = (
            out["case_id"] == cid
            and out["state"] == "reclassified_system_capa"
            and out["occurrence_count"] == 0
            and "observation_opened" in kinds
            and "reclassified_system_capa" in kinds
        )
        _record(idx, f"system_gap_{root_c}", ok, f"state={out['state']},events={len(evs)}")

    # Cases 8-10: ceo_issued minor(30d), standard(60d), critical(90d).
    for idx, (opt, sev, win_d) in enumerate([(1, "minor", 30), (2, "standard", 60), (3, "critical", 90)], start=8):
        qid = f"Q-20270102-02{idx:02d}-cc0{opt}"
        svc = _new_svc({qid: _mock_q_card(qid, opt, base_sha)})
        cid = f"SYN-0{idx:02d}"
        svc.open_observation(
            case_id=cid, role_key="cmo", root_cause_id=f"rc_beh_{sev}", rule_ref="R-BEH",
            incident_summary="synthetic behavior test", capa_owner="cmo",
            detector_id="cto_worker_delegation_telemetry", actor_role="cawo",
            evidence={"ref_id": f"REF-{idx}"}, now_utc=t0,
        )
        svc.screen_case(cid, actor_role="cawo", fault_class="behavior", evidence={"ref_id": f"REF-{idx}"}, now_utc=t0)
        out = svc.activate(cid, actor_role="coo", question_id=qid, expected_sha256=base_sha, now_utc=t0)
        ok = out["state"] == "active" and out["severity"] == sev and out["window_days"] == win_d and out["occurrence_count"] == 1
        _record(idx, f"ceo_issued_{sev}_{win_d}d", ok, f"sev={out['severity']},win={out['window_days']}")

    # Cases 11-12: forged/non-passkey Q-card and mismatched sha256 refused.
    for idx, (bad_card, exp_sha, label) in enumerate(
        [
            (_mock_q_card("Q-20270102-0211-dd01", 1, base_sha, via="cli_flag"), base_sha, "non_passkey_refused"),
            (_mock_q_card("Q-20270102-0212-dd02", 1, "b" * 64), base_sha, "sha_mismatch_refused"),
        ],
        start=11,
    ):
        qid = bad_card["id"]
        svc = _new_svc({qid: bad_card})
        cid = f"SYN-0{idx}"
        svc.open_observation(
            case_id=cid, role_key="cmo", root_cause_id="rc_bad_q", rule_ref="R-SEC",
            incident_summary="forged card test", capa_owner="cmo",
            detector_id="cto_worker_delegation_telemetry", actor_role="cawo",
            evidence={"ref_id": cid}, now_utc=t0,
        )
        svc.screen_case(cid, actor_role="cawo", fault_class="behavior", evidence={"ref_id": cid}, now_utc=t0)
        refused = False
        try:
            svc.activate(cid, actor_role="coo", question_id=qid, expected_sha256=exp_sha, now_utc=t0)
        except PermissionError:
            refused = True
        _record(idx, label, refused, f"refused={refused}")

    # Cases 13-15: active dedupe + recurrence 1 -> 2 -> 3 (red_card_proposed) while reclassified adds 0.
    qid13 = "Q-20270102-0213-ee01"
    svc13 = _new_svc({qid13: _mock_q_card(qid13, 1, base_sha)})
    for cid in ("SYN-013A", "SYN-013B"):
        svc13.open_observation(
            case_id=cid, role_key="cto", root_cause_id="rc_dup_beh", rule_ref="R-DUP",
            incident_summary="dedupe test", capa_owner="cto",
            detector_id="cto_worker_delegation_telemetry", actor_role="cawo",
            evidence={"ref_id": cid}, now_utc=t0,
        )
        svc13.screen_case(cid, actor_role="cawo", fault_class="behavior", evidence={"ref_id": cid}, now_utc=t0)
    svc13.activate("SYN-013A", actor_role="coo", question_id=qid13, expected_sha256=base_sha, now_utc=t0)
    dup_res = svc13.activate("SYN-013B", actor_role="coo", question_id=qid13, expected_sha256=base_sha, now_utc=t0)
    _record(13, "active_dedupe_same_root_cause", bool(dup_res.get("deduped")) and dup_res["case_id"] == "SYN-013A", f"case_id={dup_res['case_id']}")

    svc13.confirm_recurrence("SYN-013A", actor_role="cawo", fault_class="system_gap", evidence={"ref_id": "SG-1"}, occurred_at=t0 + timedelta(days=1))
    r2 = svc13.confirm_recurrence("SYN-013A", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "R-2"}, occurred_at=t0 + timedelta(days=2))
    _record(14, "recurrence_1_to_2_no_red_card", r2["occurrence_count"] == 2 and not r2["red_card_eligible"], f"count={r2['occurrence_count']}")

    r3 = svc13.confirm_recurrence("SYN-013A", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "R-3"}, occurred_at=t0 + timedelta(days=3))
    ev_kinds_13 = [e["event_kind"] for e in svc13.store.list_events(case_id="SYN-013A")]
    _record(15, "recurrence_2_to_3_red_card_proposed", r3["occurrence_count"] == 3 and r3["red_card_eligible"] and "red_card_proposed" in ev_kinds_13, f"count={r3['occurrence_count']}")

    # Cases 16-17: window coverage < 90% holds open vs >= 90% + capa_done_at archives.
    qid16 = "Q-20270102-0216-ff01"
    svc16 = _new_svc({qid16: _mock_q_card(qid16, 1, base_sha)})
    svc16.open_observation(
        case_id="SYN-016", role_key="cgo", root_cause_id="rc_cov", rule_ref="R-COV",
        incident_summary="coverage test", capa_owner="cgo",
        detector_id="cto_worker_delegation_telemetry", actor_role="cawo",
        evidence={"ref_id": "COV-1"}, now_utc=t0,
    )
    svc16.screen_case("SYN-016", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "COV-1"}, now_utc=t0)
    svc16.activate("SYN-016", actor_role="coo", question_id=qid16, expected_sha256=base_sha, now_utc=t0)
    svc16.record_capa_completed("SYN-016", actor_role="cawo", evidence={"ref_id": "CAPA-1"}, completed_at=t0 + timedelta(days=2))
    as_of = (t0 + timedelta(days=30)).date()
    for d in range(25):
        svc16.record_detector_run("cto_worker_delegation_telemetry", as_of - timedelta(days=d), "measured")
    for d in range(25, 30):
        svc16.record_detector_run("cto_worker_delegation_telemetry", as_of - timedelta(days=d), "missing_log")
    eval_low = svc16.evaluate_window("SYN-016", actor_role="cawo", as_of_date=as_of, now_utc=t0 + timedelta(days=30))
    _record(16, "coverage_below_90pct_stays_active", eval_low["state"] == "active" and eval_low["outcome"] == "held_insufficient_detector_coverage", f"cov={eval_low['coverage_ratio']}")

    for d in range(25, 28):
        svc16.record_detector_run("cto_worker_delegation_telemetry", as_of - timedelta(days=d), "measured")
    eval_ok = svc16.evaluate_window("SYN-016", actor_role="cawo", as_of_date=as_of, now_utc=t0 + timedelta(days=30))
    _record(17, "coverage_ge_90pct_archives", eval_ok["state"] == "archived" and eval_ok["outcome"] == "archived", f"cov={eval_ok['coverage_ratio']}")

    # Case 18: post-archive recurrence reopens with prior chain intact.
    reop = svc16.confirm_recurrence("SYN-016", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "REOP-1"}, occurred_at=t0 + timedelta(days=45))
    ev_kinds_16 = [e["event_kind"] for e in svc16.store.list_events(case_id="SYN-016")]
    _record(18, "post_archive_recurrence_reopens", reop["state"] == "active" and reop["occurrence_count"] == 2 and "reopened" in ev_kinds_16, f"state={reop['state']},count={reop['occurrence_count']}")

    # Case 19: CEO withdrawal keeps hash chain, zero deletion, 0 count.
    qid19 = "Q-20270102-0219-aa09"
    svc19 = _new_svc({qid19: _mock_q_card(qid19, 4, base_sha)})
    svc19.open_observation(
        case_id="SYN-019", role_key="cfo", root_cause_id="rc_wd", rule_ref="R-WD",
        incident_summary="withdraw test", capa_owner="cfo",
        detector_id="cto_worker_delegation_telemetry", actor_role="cawo",
        evidence={"ref_id": "WD-1"}, now_utc=t0,
    )
    wd = svc19.withdraw("SYN-019", actor_role="coo", question_id=qid19, expected_sha256=base_sha, evidence={"ref_id": "WD-Q"}, now_utc=t0)
    ok19_chain, _ = verify_hash_chain(svc19.store.list_events())
    _record(19, "ceo_withdraw_preserves_audit_chain", wd["state"] == "withdrawn" and wd["occurrence_count"] == 0 and ok19_chain, f"state={wd['state']},chain={ok19_chain}")

    # Case 20: immutable event mutation / tampered hash chain detected & refused.
    tamper_refused = False
    try:
        svc19.store.update_event(1, {"fault_class": "behavior"})
    except RuntimeError:
        tamper_refused = True
    tampered = svc19.store.list_events()
    tampered[0]["fault_class"] = "behavior"
    chain_ok_tampered, _ = verify_hash_chain(tampered)
    _record(20, "immutable_event_and_tamper_detection", tamper_refused and not chain_ok_tampered, f"refused={tamper_refused},chain_ok={chain_ok_tampered}")

    # Case 21: audited lane self-edit refused.
    self_refused = False
    try:
        svc19.screen_case("SYN-019", actor_role="cfo", fault_class="system_gap", evidence={"ref_id": "SELF-1"}, now_utc=t0)
    except PermissionError:
        self_refused = True
    _record(21, "lane_self_edit_refused", self_refused, f"refused={self_refused}")

    # Case 22: PII/token planted in evidence_json refused before write.
    pii_refused = False
    try:
        validate_evidence_json({"customer": "@secret_trader", "note": "email@example.com"})
    except ValueError:
        pii_refused = True
    _record(22, "pii_in_evidence_refused", pii_refused, f"refused={pii_refused}")

    passed_count = sum(1 for r in results if r["passed"])
    return {
        "ok": passed_count == len(results),
        "phase": 1,
        "authorization_q_id": "Q-20270102-1021-c623",
        "red_card_threshold": 3,
        "real_warnings_issued": 0,
        "total_cases": len(results),
        "passed_cases": passed_count,
        "failed_cases": len(results) - passed_count,
        "cases": results,
    }
