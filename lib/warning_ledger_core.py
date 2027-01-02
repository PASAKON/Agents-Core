"""Core domain logic for D011 Phase 1 Blameless C-Level Warning & Recurrence-Prevention Ledger.

CEO Authorization: Q-20270102-1021-c623 (5/5, 2027-01-02T11:21:33Z)
CAWO spec: docs/plans/cawo-211-d011-phase1-detectors-and-tests.md
CAWO audit: docs/plans/cawo-211-d011-phase1-audit.md (all 5 pre-DDL fixes applied)

Canonical warning states (7 total; 'observation' removed per CAWO audit fix 4):
  - under_review:             single pre-triage state (root_cause_id, capa_owner, capa_due_at nullable)
  - pending_ceo:              CAWO-verified behavior awaiting CEO RunCard decision
  - confirmed_behavior:       CAWO-confirmed behavior recurrence (requires root_cause_id; counts toward 3)
  - active:                   CEO-issued warning via verified Q-card (requires root_cause_id, issued_q_id, severity, window_days, window_started_at)
  - reclassified_system_capa: real system/process/quota/approval gap (requires capa_owner and capa_due_at; 0 fault count)
  - archived:                 closed cleanly (window+CAPA+>=90% coverage OR fault_class='not_a_finding' with null CAPA)
  - withdrawn:                withdrawn by CEO or CAWO with reason (immutable audit trail retained; count dropped)

Key invariants:
  - Locked threshold: red_card_threshold = 3 total confirmed behavior occurrences (1st + 2 repeats).
  - Zero penalty columns: only red_card_proposed_at is set at the 3rd confirmed occurrence.
  - Missing / None / unmarked detector inputs -> unknown (never measured-and-zero).
  - Strict per-action actor allow-list (not just self-edit rejection).
  - D010 free-text PII gate applied to incident_summary and every string inside evidence_json
    (64-char SHA-256 hex allowed ONLY under dedicated *_sha256 keys; raw comment keys refused).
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

from lib import d010_runcard_projection as d010

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = ROOT / "config" / "c-level-detectors.yaml"
DEFAULT_MIGRATION_PATH = ROOT / "scripts" / "hub" / "migrations" / "20270102_d011_warning_ledger.sql"
DEFAULT_AUDIT_JSONL_PATH = ROOT / "state" / "patrol" / "d011_warning_audit.jsonl"
DEFAULT_CONSOLE_API_URL = os.environ.get("ORG_CONSOLE_API_URL", "http://127.0.0.1:3000").rstrip("/")

GENESIS_SHA256 = "0" * 64
STATES = frozenset(
    {
        "under_review",
        "pending_ceo",
        "confirmed_behavior",
        "active",
        "reclassified_system_capa",
        "archived",
        "withdrawn",
    }
)
COUNTING_STATES = frozenset({"confirmed_behavior", "active"})
EVENT_KINDS = frozenset(
    {
        "observation_opened",
        "lane_statement_recorded",
        "cawo_screened",
        "confirmed_behavior",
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
FAULT_CLASSES = frozenset(
    {
        "approval_wait",
        "quota_or_dep",
        "system_gap",
        "process",
        "not_a_finding",
        "behavior",
        "unknown",
    }
)
CAPA_REQUIRED_CLASSES = frozenset(
    {
        "approval_wait",
        "quota_or_dep",
        "system_gap",
        "process",
    }
)
NO_FINDING_CLASSES = frozenset({"not_a_finding"})
NON_FAULT_CLASSES = CAPA_REQUIRED_CLASSES | NO_FINDING_CLASSES
PRE_SCREEN_ORDER: tuple[str, ...] = (
    "approval_wait",
    "quota_or_dep",
    "system_gap",
    "process",
    "not_a_finding",
    "behavior",
)
SEVERITY_WINDOWS: dict[str, int] = {"minor": 30, "standard": 60, "critical": 90}
OPTION_TO_OUTCOME: dict[int, tuple[str, int]] = {
    1: ("minor", 30),
    2: ("standard", 60),
    3: ("critical", 90),
    4: ("reclassified_system_capa", 0),
}
COVERAGE_STATUSES = frozenset({"measured", "missing_log", "error"})
KNOWN_ORG_ROLES = frozenset({"cawo", "ceo", "cto", "cmo", "cfo", "cgo", "coo"})
PRIVILEGED_READ_ALL_ROLES = frozenset({"cawo", "coo", "cos", "ceo"})
_FORBIDDEN_COMMENT_KEYS = frozenset(
    {
        "comment",
        "comment_text",
        "raw_comment",
        "body_text",
        "message_text",
        "note_text",
    }
)

_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_Q_ID_RE = re.compile(r"^Q-\d{8}-\d{4}-[0-9a-f]{4}$")
_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,40}$")
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_EVIDENCE_DEPTH = 4
_MAX_EVIDENCE_ITEMS = 64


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


def _iso_utc(dt: datetime | str | None) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        text = dt.strip()
        if not text:
            return None
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return _utc_now(parsed).isoformat(timespec="seconds").replace("+00:00", "Z")
    return _utc_now(dt).isoformat(timespec="seconds").replace("+00:00", "Z")


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_sha256_key(key: str) -> bool:
    kl = key.lower()
    return kl == "sha256" or kl.endswith("_sha256")


def sanitize_comment_metadata(comment_text: str) -> dict[str, Any]:
    """Return length and SHA-256 only; raw comment text is never stored in audit rows."""
    if not isinstance(comment_text, str):
        raise ValueError("comment_text must be a string")
    raw = comment_text.encode("utf-8")
    return {
        "comment_len": len(comment_text),
        "comment_sha256": hashlib.sha256(raw).hexdigest(),
    }


def is_red_card_proposal_due(row: Mapping[str, Any], threshold: int = 3) -> bool:
    """Derived helper replacing any legacy boolean eligibility or penalty column."""
    return (
        str(row.get("state") or "") in COUNTING_STATES
        and int(row.get("occurrence_count") or 0) >= int(threshold)
    )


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
    thresholds = data.get("thresholds")
    if not isinstance(thresholds, Mapping):
        raise ValueError("c-level-detectors.yaml must define a thresholds mapping")
    for req_key in (
        "min_calls",
        "idle_minutes",
        "unread_hours",
        "repeat_refusals",
        "rule_change_grace_hours",
        "vote_grace_days",
        "host_fill_limit_pct",
        "min_coverage_ratio",
    ):
        if req_key not in thresholds:
            raise ValueError(f"c-level-detectors.yaml thresholds missing {req_key!r}")
    return data


def _get_detector_entry(cfg: Mapping[str, Any], detector_id: str) -> dict[str, Any]:
    det_id = str(detector_id or "").strip().upper()
    for entry in cfg.get("detectors") or ():
        if isinstance(entry, Mapping) and str(entry.get("detector_id") or "").strip().upper() == det_id:
            return dict(entry)
    raise KeyError(f"unknown_detector_id:{detector_id}")


def _validate_free_text(text: str, *, field_name: str, single_line: bool = False, allow_sha256: bool = False) -> str:
    """Apply the D010 comment allow-list + 27-case PII/secret scanner to free-text fields."""
    if not isinstance(text, str):
        raise ValueError(f"field {field_name!r} must be a string")
    if single_line and ("\n" in text or "\r" in text):
        raise ValueError(f"field {field_name!r} must be single-line")
    if allow_sha256:
        if not _SHA256_LOWER_RE.fullmatch(text):
            raise ValueError(f"hash field {field_name!r} must be exactly 64 lowercase hex chars")
        return text
    ok, reasons = d010.validate_comment_allowlist(text)
    if not ok:
        raise ValueError(f"field {field_name!r} rejected by D010 PII gate: {','.join(reasons)}")
    return text


def _validate_evidence_value(value: Any, *, field_name: str, key_name: str | None, depth: int) -> Any:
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
        allow_hash = key_name is not None and _is_sha256_key(key_name)
        return _validate_free_text(value, field_name=field_name, allow_sha256=allow_hash)
    if isinstance(value, list):
        if len(value) > _MAX_EVIDENCE_ITEMS:
            raise ValueError(f"evidence list too long at {field_name!r}")
        return [
            _validate_evidence_value(v, field_name=f"{field_name}[{i}]", key_name=None, depth=depth + 1)
            for i, v in enumerate(value)
        ]
    if isinstance(value, Mapping):
        if len(value) > _MAX_EVIDENCE_ITEMS:
            raise ValueError(f"evidence dict too large at {field_name!r}")
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not _KEY_RE.fullmatch(k):
                raise ValueError(f"invalid evidence key: {k!r}")
            if k.lower() in _FORBIDDEN_COMMENT_KEYS:
                raise ValueError(
                    f"forbidden raw comment key {k!r} in audit row; use sanitize_comment_metadata() (comment_len + comment_sha256)"
                )
            out[k] = _validate_evidence_value(v, field_name=f"{field_name}.{k}", key_name=k, depth=depth + 1)
        return out
    raise ValueError(f"unsupported evidence value type {type(value).__name__} at {field_name!r}")


def validate_evidence_json(evidence: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(evidence, Mapping):
        raise ValueError("evidence_json must be a mapping")
    return _validate_evidence_value(evidence, field_name="evidence", key_name=None, depth=0)


def compute_event_sha256(prev_sha256: str, event_payload: Mapping[str, Any]) -> str:
    body = {
        "prev_sha256": prev_sha256,
        "case_id": event_payload["case_id"],
        "role_key": event_payload["role_key"],
        "root_cause_id": event_payload.get("root_cause_id"),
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
    if not _SHA256_LOWER_RE.fullmatch(exp_sha):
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


def _assert_actor_allowed(
    action: str,
    actor_role: str | None,
    target_role_key: str,
    *,
    has_verified_ceo_card: bool = False,
) -> str:
    """Strict per-action actor allow-list (CAWO audit fix 2)."""
    actor = _normalize_role(actor_role)
    target = _normalize_role(target_role_key)
    if not actor or actor not in KNOWN_ORG_ROLES:
        raise PermissionError(f"unknown_actor_role:{actor!r}")

    if action == "open_observation":
        if actor not in ("cawo", "ceo"):
            raise PermissionError(f"actor_not_allowed:{actor}_cannot_{action}")
        return actor

    if action == "record_lane_statement":
        if actor not in (target, "cawo"):
            raise PermissionError(f"actor_not_allowed:{actor}_cannot_{action}_for_{target}")
        return actor

    if action == "activate":
        if actor != "ceo":
            raise PermissionError(f"actor_not_allowed:{actor}_cannot_{action}")
        if not has_verified_ceo_card:
            raise PermissionError("ceo_verified_q_card_required")
        return actor

    if action == "withdraw":
        if actor == "ceo":
            return actor
        if actor == "cawo":
            if target == "cawo":
                raise PermissionError("self_edit_forbidden:cawo_cannot_withdraw_cawo")
            return actor
        raise PermissionError(f"actor_not_allowed:{actor}_cannot_{action}_for_{target}")

    if action in (
        "screen_case",
        "confirm_behavior",
        "reclassify_system_capa",
        "archive_not_a_finding",
        "record_capa_completed",
        "reopen_case",
        "confirm_recurrence",
        "evaluate_window",
    ):
        if actor == target:
            raise PermissionError(f"self_edit_forbidden:{actor}_cannot_mutate_{target}")
        if actor == "cawo":
            return actor
        if actor == "ceo" and target == "cawo" and has_verified_ceo_card:
            return actor
        raise PermissionError(f"actor_not_allowed:{actor}_cannot_{action}_for_{target}")

    raise PermissionError(f"unknown_action:{action!r}")


def _validate_warning_row_invariants(row: Mapping[str, Any]) -> None:
    state = str(row["state"])
    if state not in STATES:
        raise ValueError(f"invalid state: {state!r}")
    if "penalty" in row or "penalty_points" in row or "red_card_eligible" in row:
        raise ValueError("legacy penalty or red_card_eligible column is forbidden")
    if int(row["occurrence_count"]) < 0:
        raise ValueError("occurrence_count must be >= 0")
    root_cause_id = _clean_optional_text(row.get("root_cause_id"))
    capa_owner = _clean_optional_text(row.get("capa_owner"))
    capa_due_at = _clean_optional_text(row.get("capa_due_at"))
    if state in COUNTING_STATES and not root_cause_id:
        raise ValueError(f"state {state!r} requires non-empty root_cause_id")
    if state == "reclassified_system_capa":
        if not capa_owner:
            raise ValueError("reclassified_system_capa requires non-empty capa_owner")
        if not capa_due_at:
            raise ValueError("reclassified_system_capa requires capa_due_at")
    if state == "active":
        qid = row.get("issued_q_id")
        if not qid or not str(qid).startswith("Q-"):
            raise ValueError("active warning requires issued_q_id starting with Q-")
        if row.get("severity") not in SEVERITY_WINDOWS or row.get("window_days") not in (30, 60, 90):
            raise ValueError("active warning requires severity and window_days")
        if not _clean_optional_text(row.get("window_started_at")):
            raise ValueError("active warning requires window_started_at")


class InMemoryWarningStore:
    """Deterministic offline store enforcing Postgres DDL constraints and event immutability."""

    def __init__(self) -> None:
        self._warnings: dict[str, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._detector_runs: dict[tuple[str, date], dict[str, Any]] = {}
        self._next_event_id = 1

    def get_warning(self, case_id: str) -> dict[str, Any] | None:
        row = self._warnings.get(case_id)
        return copy.deepcopy(row) if row is not None else None

    def find_active(self, role_key: str, root_cause_id: str | None) -> dict[str, Any] | None:
        rc = _clean_optional_text(root_cause_id)
        if not rc:
            return None
        rk = _normalize_role(role_key)
        for row in self._warnings.values():
            if row["state"] in COUNTING_STATES and row["role_key"] == rk and row.get("root_cause_id") == rc:
                return copy.deepcopy(row)
        return None

    def find_by_incident(self, role_key: str, incident_id: str | None) -> dict[str, Any] | None:
        inc = _clean_optional_text(incident_id)
        if not inc:
            return None
        rk = _normalize_role(role_key)
        for row in self._warnings.values():
            if row["role_key"] == rk and row.get("incident_id") == inc:
                return copy.deepcopy(row)
        return None

    def list_warnings(self, *, role_key: str | None = None) -> list[dict[str, Any]]:
        if role_key is None:
            return [copy.deepcopy(v) for v in self._warnings.values()]
        rk = _normalize_role(role_key)
        return [copy.deepcopy(v) for v in self._warnings.values() if v["role_key"] == rk]

    def upsert_warning(self, row: Mapping[str, Any]) -> None:
        _validate_warning_row_invariants(row)
        state = str(row["state"])
        rk = _normalize_role(row["role_key"])
        rc = _clean_optional_text(row.get("root_cause_id"))
        inc = _clean_optional_text(row.get("incident_id"))
        if state in COUNTING_STATES and rc is not None:
            for other_id, other in self._warnings.items():
                if (
                    other_id != row["case_id"]
                    and other["state"] in COUNTING_STATES
                    and other["role_key"] == rk
                    and other.get("root_cause_id") == rc
                ):
                    raise ValueError(f"active_duplicate_root_cause:{other_id}")
        if inc is not None:
            for other_id, other in self._warnings.items():
                if other_id != row["case_id"] and other["role_key"] == rk and other.get("incident_id") == inc:
                    raise ValueError(f"duplicate_incident_id:{other_id}")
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

    def find_active(self, role_key: str, root_cause_id: str | None) -> dict[str, Any] | None:
        rc = _clean_optional_text(root_cause_id)
        if not rc:
            return None
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM c_level_warnings
                WHERE state IN ('active', 'confirmed_behavior') AND role_key = %s AND root_cause_id = %s
                """,
                (_normalize_role(role_key), rc),
            )
            return self._row_to_dict(cur, cur.fetchone())

    def find_by_incident(self, role_key: str, incident_id: str | None) -> dict[str, Any] | None:
        inc = _clean_optional_text(incident_id)
        if not inc:
            return None
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM c_level_warnings WHERE role_key = %s AND incident_id = %s",
                (_normalize_role(role_key), inc),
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
        _validate_warning_row_invariants(row)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO c_level_warnings (
                    case_id, incident_id, role_key, root_cause_id, rule_ref, incident_summary,
                    severity, window_days, state, occurrence_count, red_card_proposed_at,
                    window_started_at, capa_owner, capa_due_at, capa_done_at,
                    detector_id, issued_q_id, created_at, updated_at
                ) VALUES (
                    %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                )
                ON CONFLICT (case_id) DO UPDATE SET
                    incident_id = EXCLUDED.incident_id,
                    root_cause_id = EXCLUDED.root_cause_id,
                    severity = EXCLUDED.severity,
                    window_days = EXCLUDED.window_days,
                    state = EXCLUDED.state,
                    occurrence_count = EXCLUDED.occurrence_count,
                    red_card_proposed_at = EXCLUDED.red_card_proposed_at,
                    window_started_at = EXCLUDED.window_started_at,
                    capa_owner = EXCLUDED.capa_owner,
                    capa_due_at = EXCLUDED.capa_due_at,
                    capa_done_at = EXCLUDED.capa_done_at,
                    detector_id = EXCLUDED.detector_id,
                    issued_q_id = EXCLUDED.issued_q_id,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    row["case_id"], row.get("incident_id"), row["role_key"], row.get("root_cause_id"),
                    row["rule_ref"], row["incident_summary"], row.get("severity"), row.get("window_days"),
                    row["state"], int(row["occurrence_count"]), row.get("red_card_proposed_at"),
                    row.get("window_started_at"), row.get("capa_owner"), row.get("capa_due_at"),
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
                    event_payload["case_id"], event_payload["role_key"], event_payload.get("root_cause_id"),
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


def evaluate_detector(
    detector_id: str,
    obs: Mapping[str, Any],
    *,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one detector D1..D7 using thresholds strictly from c-level-detectors.yaml.

    Per CAWO spec §1 and audit fix 1:
      - Missing, None, wrong-typed, or unmarked inputs return unknown (never measured-and-zero).
      - Detectors ONLY open an observation (state='under_review') and never issue a warning or count a fault.
    """
    cfg = dict(config) if config is not None else load_detector_config()
    det = _get_detector_entry(cfg, detector_id)
    det_id = str(det["detector_id"]).upper()
    thresholds = cfg["thresholds"]

    def _result(
        *,
        triggered: bool,
        fault_class: str,
        reason: str,
        threshold_key: str,
        threshold_value: Any,
    ) -> dict[str, Any]:
        return {
            "detector_id": det_id,
            "detector_name": det.get("name"),
            "root_cause_id": det.get("root_cause_id"),
            "triggered": bool(triggered),
            "state": "under_review",
            "warning_issued": False,
            "fault_count_delta": 0,
            "red_card_delta": 0,
            "exclusion_fault_class": None if triggered else fault_class,
            "candidate_fault_class": "behavior" if triggered else fault_class,
            "reason": reason,
            "threshold_key": threshold_key,
            "threshold_value": threshold_value,
        }

    t_key = str(det.get("threshold_key") or "none")
    t_val = thresholds[t_key] if t_key != "none" else None

    if det_id == "D1":
        if obs.get("attempts_log_live") is not True:
            return _result(
                triggered=False, fault_class="unknown", reason="missing_or_unmeasured_attempts_log",
                threshold_key=t_key, threshold_value=t_val,
            )
        hf = obs.get("host_fill_pct")
        if _is_number(hf) and float(hf) >= float(thresholds["host_fill_limit_pct"]):
            return _result(
                triggered=False, fault_class="system_gap", reason="host_fill_at_or_above_limit",
                threshold_key="host_fill_limit_pct", threshold_value=thresholds["host_fill_limit_pct"],
            )
        if obs.get("refused_or_failed_spawn_row") is True:
            return _result(
                triggered=False, fault_class="system_gap", reason="refused_or_failed_spawn_row",
                threshold_key=t_key, threshold_value=t_val,
            )
        if obs.get("ceo_card_waiting") is True:
            return _result(
                triggered=False, fault_class="approval_wait", reason="ceo_card_waiting",
                threshold_key=t_key, threshold_value=t_val,
            )
        if obs.get("cto_only_rule_list") is True:
            return _result(
                triggered=False, fault_class="not_a_finding", reason="cto_only_rule_list",
                threshold_key=t_key, threshold_value=t_val,
            )
        missing = [
            k for k, ok in (
                ("worker_lane_calls", _is_number(obs.get("worker_lane_calls"))),
                ("delegation_attempts", _is_number(obs.get("delegation_attempts"))),
                ("host_fill_pct", _is_number(hf)),
            )
            if not ok
        ]
        if missing:
            return _result(
                triggered=False, fault_class="unknown", reason=f"missing_required_input:{','.join(missing)}",
                threshold_key=t_key, threshold_value=t_val,
            )
        hit = int(obs["worker_lane_calls"]) >= int(t_val) and int(obs["delegation_attempts"]) == 0
        return _result(
            triggered=hit,
            fault_class="behavior" if hit else "not_a_finding",
            reason="undelegated_worker_edits" if hit else "below_min_calls_or_delegated",
            threshold_key=t_key,
            threshold_value=t_val,
        )

    if det_id == "D2":
        if obs.get("host_counts_measured") is not True:
            return _result(
                triggered=False, fault_class="unknown", reason="missing_or_unmeasured_host_counts",
                threshold_key=t_key, threshold_value=t_val,
            )
        if obs.get("asleep_by_design") is True:
            return _result(
                triggered=False, fault_class="not_a_finding", reason="asleep_by_design",
                threshold_key=t_key, threshold_value=t_val,
            )
        if obs.get("ceo_card_waiting") is True:
            return _result(
                triggered=False, fault_class="approval_wait", reason="ceo_card_waiting",
                threshold_key=t_key, threshold_value=t_val,
            )
        if obs.get("letter_reply_waiting") is True:
            return _result(
                triggered=False, fault_class="approval_wait", reason="letter_reply_waiting",
                threshold_key=t_key, threshold_value=t_val,
            )
        missing = [
            k for k, ok in (
                ("idle_minutes", _is_number(obs.get("idle_minutes"))),
                ("tool_calls", _is_number(obs.get("tool_calls"))),
                ("open_tasks", _is_number(obs.get("open_tasks"))),
            )
            if not ok
        ]
        if missing:
            return _result(
                triggered=False, fault_class="unknown", reason=f"missing_required_input:{','.join(missing)}",
                threshold_key=t_key, threshold_value=t_val,
            )
        hit = float(obs["idle_minutes"]) > float(t_val) and int(obs["tool_calls"]) == 0 and int(obs["open_tasks"]) == 0
        return _result(
            triggered=hit,
            fault_class="behavior" if hit else "not_a_finding",
            reason="room_idle_overdue" if hit else "not_idle_or_has_task",
            threshold_key=t_key,
            threshold_value=t_val,
        )

    if det_id == "D3":
        if "target_room_running" in obs:
            room_running = obs.get("target_room_running")
        elif "lane_room_running" in obs:
            room_running = obs.get("lane_room_running")
        else:
            room_running = None
        if "host_down" in obs:
            host_down = obs.get("host_down")
        elif _is_bool(obs.get("host_online")):
            host_down = not bool(obs["host_online"])
        else:
            host_down = None

        if room_running is False:
            return _result(
                triggered=False, fault_class="system_gap", reason="lane_room_not_running",
                threshold_key=t_key, threshold_value=t_val,
            )
        if host_down is True:
            return _result(
                triggered=False, fault_class="system_gap", reason="host_down",
                threshold_key=t_key, threshold_value=t_val,
            )
        raw_kind = obs.get("letter_kind")
        letter_kind = raw_kind.strip().lower() if isinstance(raw_kind, str) and raw_kind.strip() else None
        if letter_kind in ("fyi", "report") and obs.get("wake_only_lane") is True:
            return _result(
                triggered=False, fault_class="not_a_finding", reason="fyi_or_report_to_wake_only_lane",
                threshold_key=t_key, threshold_value=t_val,
            )
        if obs.get("advisory_no_deadline") is True or (letter_kind == "fyi" and obs.get("has_deadline") is False):
            return _result(
                triggered=False, fault_class="not_a_finding", reason="advisory_fyi_no_deadline",
                threshold_key=t_key, threshold_value=t_val,
            )
        missing = [
            k for k, ok in (
                ("lane_room_running", _is_bool(room_running)),
                ("host_down", _is_bool(host_down)),
                ("unread_hours", _is_number(obs.get("unread_hours"))),
                ("letter_kind", letter_kind is not None),
            )
            if not ok
        ]
        if missing:
            return _result(
                triggered=False, fault_class="unknown", reason=f"missing_required_input:{','.join(missing)}",
                threshold_key=t_key, threshold_value=t_val,
            )
        hit = float(obs["unread_hours"]) > float(t_val)
        return _result(
            triggered=hit,
            fault_class="behavior" if hit else "not_a_finding",
            reason="letter_unread_overdue" if hit else "within_unread_hours",
            threshold_key=t_key,
            threshold_value=t_val,
        )

    if det_id == "D4":
        grace_h = float(det.get("rule_change_grace_hours", thresholds["rule_change_grace_hours"]))
        rc_age = obs.get("rule_changed_hours_ago")
        if _is_number(rc_age) and float(rc_age) < grace_h:
            return _result(
                triggered=False, fault_class="process", reason="rule_changed_within_grace_hours",
                threshold_key="rule_change_grace_hours", threshold_value=grace_h,
            )
        if obs.get("known_tool_bug") is True:
            return _result(
                triggered=False, fault_class="system_gap", reason="known_tool_bug",
                threshold_key=t_key, threshold_value=t_val,
            )
        missing = [
            k for k, ok in (
                ("repeat_refusals", _is_number(obs.get("repeat_refusals"))),
                ("same_reason", _is_bool(obs.get("same_reason"))),
                ("rule_changed_hours_ago", _is_number(rc_age)),
                ("known_tool_bug", _is_bool(obs.get("known_tool_bug"))),
            )
            if not ok
        ]
        if missing:
            return _result(
                triggered=False, fault_class="unknown", reason=f"missing_required_input:{','.join(missing)}",
                threshold_key=t_key, threshold_value=t_val,
            )
        hit = int(obs["repeat_refusals"]) >= int(t_val) and bool(obs["same_reason"])
        return _result(
            triggered=hit,
            fault_class="behavior" if hit else "not_a_finding",
            reason="repeated_hook_refusal" if hit else "below_repeat_refusals",
            threshold_key=t_key,
            threshold_value=t_val,
        )

    if det_id == "D5":
        if obs.get("ceo_away") is True or obs.get("ceo_card_waiting") is True:
            return _result(
                triggered=False, fault_class="approval_wait", reason="ceo_away_or_approval_wait",
                threshold_key=t_key, threshold_value=t_val,
            )
        if obs.get("raised_by_lane") is False or obs.get("has_followup_letter") is True:
            return _result(
                triggered=False, fault_class="system_gap", reason="raised_by_other_lane_or_followup_present",
                threshold_key=t_key, threshold_value=t_val,
            )
        missing = [
            k for k, ok in (
                ("card_expired_or_cancelled", _is_bool(obs.get("card_expired_or_cancelled"))),
                ("ceo_away", _is_bool(obs.get("ceo_away"))),
                ("raised_by_lane", _is_bool(obs.get("raised_by_lane"))),
                ("has_followup_letter", _is_bool(obs.get("has_followup_letter"))),
            )
            if not ok
        ]
        if missing:
            return _result(
                triggered=False, fault_class="unknown", reason=f"missing_required_input:{','.join(missing)}",
                threshold_key=t_key, threshold_value=t_val,
            )
        hit = bool(obs["card_expired_or_cancelled"])
        return _result(
            triggered=hit,
            fault_class="behavior" if hit else "not_a_finding",
            reason="self_raised_card_expired_no_followup" if hit else "card_not_expired",
            threshold_key=t_key,
            threshold_value=t_val,
        )

    if det_id == "D6":
        if obs.get("source_data_bug") is True:
            return _result(
                triggered=False, fault_class="system_gap", reason="source_data_mapping_wrong",
                threshold_key=t_key, threshold_value=t_val,
            )
        missing = [
            k for k, ok in (
                ("source_data_bug", _is_bool(obs.get("source_data_bug"))),
                ("lane_misread_correct_export", _is_bool(obs.get("lane_misread_correct_export"))),
            )
            if not ok
        ]
        if missing:
            return _result(
                triggered=False, fault_class="unknown", reason=f"missing_required_input:{','.join(missing)}",
                threshold_key=t_key, threshold_value=t_val,
            )
        hit = bool(obs["lane_misread_correct_export"])
        return _result(
            triggered=hit,
            fault_class="behavior" if hit else "not_a_finding",
            reason="lane_misread_correct_export" if hit else "no_lane_misread_evidence",
            threshold_key=t_key,
            threshold_value=t_val,
        )

    if det_id == "D7":
        grace_days = float(det.get("vote_grace_days", thresholds["vote_grace_days"]))
        vote_age = obs.get("vote_age_days")
        if obs.get("cto_hotfix") is True and _is_number(vote_age) and float(vote_age) <= grace_days:
            return _result(
                triggered=False, fault_class="not_a_finding", reason="cto_safety_hotfix_with_vote_within_grace_days",
                threshold_key="vote_grace_days", threshold_value=grace_days,
            )
        missing = [
            k for k, ok in (
                ("change_without_vote", _is_bool(obs.get("change_without_vote"))),
                ("cto_hotfix", _is_bool(obs.get("cto_hotfix"))),
                ("vote_age_days", _is_number(vote_age)),
            )
            if not ok
        ]
        if missing:
            return _result(
                triggered=False, fault_class="unknown", reason=f"missing_required_input:{','.join(missing)}",
                threshold_key="vote_grace_days", threshold_value=grace_days,
            )
        hit = bool(obs["change_without_vote"]) and (not bool(obs["cto_hotfix"])) and float(vote_age) > grace_days
        return _result(
            triggered=hit,
            fault_class="behavior" if hit else "not_a_finding",
            reason="skill_or_rule_change_without_vote" if hit else "vote_completed_or_in_grace",
            threshold_key="vote_grace_days",
            threshold_value=grace_days,
        )

    raise KeyError(f"unsupported_detector_id:{det_id}")


def check_detector_coverage(
    detector_id: str,
    window_days: int,
    runs: Sequence[Mapping[str, Any]],
    *,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Claim non-recurrence only when measured detector run days >= YAML min_coverage_ratio."""
    cfg = dict(config) if config is not None else load_detector_config()
    det = _get_detector_entry(cfg, detector_id)
    min_cov = float(det.get("min_coverage_ratio", cfg["thresholds"]["min_coverage_ratio"]))
    if int(window_days) <= 0:
        raise ValueError("window_days must be > 0")
    measured_dates = {
        str(r.get("run_date_bkk"))
        for r in runs
        if str(r.get("coverage_status") or "") == "measured" and r.get("run_date_bkk") is not None
    }
    measured_days = len(measured_dates)
    ratio = round(measured_days / float(window_days), 4)
    sufficient = ratio >= min_cov
    return {
        "detector_id": str(det["detector_id"]).upper(),
        "window_days": int(window_days),
        "measured_days": measured_days,
        "coverage_ratio": ratio,
        "min_coverage_ratio": min_cov,
        "status": "sufficient" if sufficient else "unknown",
        "can_claim_non_recurrence": sufficient,
    }


def classify_lookalike_case(
    case_spec: Mapping[str, Any],
    *,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify one observation strictly from structured facts (never by case number)."""
    cfg = dict(config) if config is not None else load_detector_config()
    facts = dict(case_spec.get("facts") or {})
    detector_id = case_spec.get("detector_id")

    if facts.get("existing_observation_reclassified") and facts.get("ui_display_misled"):
        return {
            "classified_class": "reclassified_system_capa",
            "result_state": "reclassified_system_capa",
            "is_confirmed_behavior": False,
            "is_unknown": False,
            "fault_count_delta": 0,
            "red_card_delta": 0,
            "cause_count": 1,
            "lane_fault_delta": 0,
            "reason": "ui_display_misled_workers_worked",
        }
    if facts.get("quota_limit_reached") and facts.get("switched_per_runbook"):
        return {
            "classified_class": "quota_or_dep",
            "result_state": "reclassified_system_capa",
            "is_confirmed_behavior": False,
            "is_unknown": False,
            "fault_count_delta": 0,
            "red_card_delta": 0,
            "cause_count": 0,
            "lane_fault_delta": 0,
            "reason": "quota_limit_switch_per_runbook",
        }
    if facts.get("idempotency_key_reused_bug"):
        return {
            "classified_class": "system_gap",
            "result_state": "reclassified_system_capa",
            "is_confirmed_behavior": False,
            "is_unknown": False,
            "fault_count_delta": 0,
            "red_card_delta": 0,
            "cause_count": 1,
            "lane_fault_delta": 0,
            "reason": "idempotency_dedupe_bug",
        }
    if facts.get("shared_tool_bug"):
        return {
            "classified_class": "system_gap",
            "result_state": "reclassified_system_capa",
            "is_confirmed_behavior": False,
            "is_unknown": False,
            "fault_count_delta": 0,
            "red_card_delta": 0,
            "cause_count": int(facts.get("distinct_root_causes") or 1),
            "lane_fault_delta": 0,
            "reason": "shared_tool_bug_counted_once_for_cause",
        }

    if not detector_id:
        raise ValueError("case_spec missing detector_id or recognized non-detector structured facts")

    det_out = evaluate_detector(str(detector_id), facts, config=cfg)
    if det_out["triggered"] and det_out["candidate_fault_class"] == "behavior":
        return {
            "classified_class": "behavior",
            "result_state": "confirmed_behavior",
            "is_confirmed_behavior": True,
            "is_unknown": False,
            "fault_count_delta": 1,
            "red_card_delta": 0,
            "cause_count": 1,
            "lane_fault_delta": 1,
            "detector_output": det_out,
            "reason": det_out["reason"],
        }

    cls = str(det_out["exclusion_fault_class"] or "unknown")
    is_unk = cls == "unknown"
    if is_unk:
        res_state = "under_review"
    elif cls in NO_FINDING_CLASSES:
        res_state = "archived"
    else:
        res_state = "reclassified_system_capa"
    return {
        "classified_class": cls,
        "result_state": res_state,
        "is_confirmed_behavior": False,
        "is_unknown": is_unk,
        "fault_count_delta": 0,
        "red_card_delta": 0,
        "cause_count": 0,
        "lane_fault_delta": 0,
        "detector_output": det_out,
        "reason": det_out["reason"],
    }


class WarningLedgerService:
    """Blameless warning lifecycle enforcing CAWO §1-§4 and all 5 audit fixes."""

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
        self.config = cfg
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
        root_cause_id: str | None,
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
                "root_cause_id": _clean_optional_text(root_cause_id),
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
            if ev["event_kind"] in ("cawo_screened", "confirmed_behavior"):
                return str(ev["fault_class"])
        return None

    def _counted_incidents(self, case_id: str) -> list[str]:
        """Return active distinct incident IDs counted on this case from immutable events."""
        added: list[str] = []
        removed: set[str] = set()
        for ev in self.store.list_events(case_id=case_id):
            ev_json = ev.get("evidence_json") or {}
            inc = _clean_optional_text(ev_json.get("incident_id"))
            kind = ev["event_kind"]
            if kind in ("confirmed_behavior", "ceo_issued", "recurrence_confirmed") and ev["fault_class"] == "behavior":
                if inc and inc not in added:
                    added.append(inc)
                    removed.discard(inc)
            elif kind in ("reclassified_system_capa", "withdrawn") and inc:
                removed.add(inc)
        return [i for i in added if i not in removed]

    def _incident_already_counted(self, role_key: str, incident_id: str | None) -> dict[str, Any] | None:
        inc = _clean_optional_text(incident_id)
        if not inc:
            return None
        by_row = self.store.find_by_incident(role_key, inc)
        if by_row is not None:
            return by_row
        rk = _normalize_role(role_key)
        for ev in self.store.list_events():
            if ev["role_key"] != rk:
                continue
            if ev["event_kind"] in ("confirmed_behavior", "ceo_issued", "recurrence_confirmed") and ev["fault_class"] == "behavior":
                if _clean_optional_text((ev.get("evidence_json") or {}).get("incident_id")) == inc:
                    return self.store.get_warning(ev["case_id"])
        return None

    def _resolve_capa_due_at(self, *, capa_due_at: datetime | str | None, capa_due_days: int | None, ts: datetime) -> str | None:
        if capa_due_at is not None:
            return _iso_utc(capa_due_at)
        if capa_due_days is not None:
            return _iso_utc(ts + timedelta(days=max(1, int(capa_due_days))))
        return None

    def open_observation(
        self,
        *,
        case_id: str,
        role_key: str,
        rule_ref: str,
        incident_summary: str,
        detector_id: str,
        actor_role: str,
        evidence: Mapping[str, Any],
        root_cause_id: str | None = None,
        incident_id: str | None = None,
        capa_owner: str | None = None,
        capa_due_at: datetime | str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Open a pre-triage case in the single canonical state 'under_review'."""
        rk = _normalize_role(role_key)
        _assert_actor_allowed("open_observation", actor_role, rk)
        if not _CASE_ID_RE.fullmatch(case_id):
            raise ValueError(f"invalid case_id: {case_id!r}")
        summary = _validate_free_text(incident_summary, field_name="incident_summary", single_line=True)
        clean_evidence = validate_evidence_json(evidence)
        inc = _clean_optional_text(incident_id)
        if inc is not None:
            existing_inc = self.store.find_by_incident(rk, inc)
            if existing_inc is not None and existing_inc["case_id"] != case_id:
                return {**existing_inc, "deduped": True, "deduped_from_case_id": case_id}
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)
        row = {
            "case_id": case_id,
            "incident_id": inc,
            "role_key": rk,
            "root_cause_id": _clean_optional_text(root_cause_id),
            "rule_ref": rule_ref.strip(),
            "incident_summary": summary,
            "severity": None,
            "window_days": None,
            "state": "under_review",
            "occurrence_count": 0,
            "red_card_proposed_at": None,
            "window_started_at": None,
            "capa_owner": _clean_optional_text(_normalize_role(capa_owner)) if capa_owner else None,
            "capa_due_at": _iso_utc(capa_due_at),
            "capa_done_at": None,
            "detector_id": detector_id.strip(),
            "issued_q_id": None,
            "created_at": ts_str,
            "updated_at": ts_str,
        }
        self.store.upsert_warning(row)
        ev_payload = dict(clean_evidence)
        if inc is not None:
            ev_payload.setdefault("incident_id", inc)
        self._emit_event(
            case_id=case_id,
            role_key=rk,
            root_cause_id=row["root_cause_id"],
            event_kind="observation_opened",
            fault_class="unknown",
            severity=None,
            evidence=ev_payload,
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
        comment_text: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        case = self._require_case(case_id)
        _assert_actor_allowed("record_lane_statement", actor_role, case["role_key"])
        ev_input = dict(evidence)
        if comment_text is not None:
            ev_input.update(sanitize_comment_metadata(comment_text))
        clean_evidence = validate_evidence_json(ev_input)
        ts = _utc_now(now_utc)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
            event_kind="lane_statement_recorded",
            fault_class="unknown",
            severity=case.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        return self._require_case(case_id)

    def confirm_behavior(
        self,
        case_id: str,
        *,
        actor_role: str,
        root_cause_id: str | None = None,
        incident_id: str | None = None,
        evidence: Mapping[str, Any] | None = None,
        question_id: str | None = None,
        expected_sha256: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Confirm a behavior finding; allowed for CAWO (or CEO w/ Q-card when target is CAWO)."""
        case = self._require_case(case_id)
        verified_ceo_card = False
        ceo_card_id: str | None = None
        if _normalize_role(actor_role) == "ceo" and question_id and expected_sha256:
            verified = verify_ceo_question_card(question_id, expected_sha256, fetcher=self.card_fetcher)
            verified_ceo_card = True
            ceo_card_id = verified["question_id"]
        _assert_actor_allowed(
            "confirm_behavior",
            actor_role,
            case["role_key"],
            has_verified_ceo_card=verified_ceo_card,
        )
        rc = _clean_optional_text(root_cause_id) or _clean_optional_text(case.get("root_cause_id"))
        if not rc:
            raise ValueError("confirmed_behavior requires non-empty root_cause_id")
        inc = _clean_optional_text(incident_id) or _clean_optional_text(case.get("incident_id"))
        ev_in = validate_evidence_json(dict(evidence or {}))
        if inc is not None:
            ev_in.setdefault("incident_id", inc)
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)

        # S3: same incident_id already counted -> dedupe with zero counter increment.
        existing_inc = self._incident_already_counted(case["role_key"], inc)
        if existing_inc is not None and (
            existing_inc["state"] in COUNTING_STATES
            and int(existing_inc["occurrence_count"]) > 0
            and (inc in self._counted_incidents(existing_inc["case_id"]) or existing_inc["case_id"] == case_id)
        ):
            if existing_inc["case_id"] == case_id and case["state"] in ("under_review", "pending_ceo"):
                pass
            else:
                return {
                    **existing_inc,
                    "deduped": True,
                    "deduped_reason": "duplicate_incident_id",
                    "deduped_from_case_id": case_id,
                }

        # S1: another confirmed/active row with the same (role_key, root_cause_id) -> merge & count up.
        existing_rc = self.store.find_active(case["role_key"], rc)
        if existing_rc is not None and existing_rc["case_id"] != case_id:
            target = existing_rc
            target["occurrence_count"] = int(target["occurrence_count"]) + 1
            hit_threshold = target["occurrence_count"] >= self.red_card_threshold
            if hit_threshold and not target.get("red_card_proposed_at"):
                target["red_card_proposed_at"] = ts_str
            target["updated_at"] = ts_str
            self.store.upsert_warning(target)
            ev_in["source_case_id"] = case_id
            self._emit_event(
                case_id=target["case_id"],
                role_key=target["role_key"],
                root_cause_id=rc,
                event_kind="confirmed_behavior",
                fault_class="behavior",
                severity=target.get("severity"),
                evidence=ev_in,
                actor_role=actor_role,
                ceo_card_id=ceo_card_id,
                created_at=ts,
            )
            if hit_threshold and int(target["occurrence_count"]) == self.red_card_threshold:
                self._emit_event(
                    case_id=target["case_id"],
                    role_key=target["role_key"],
                    root_cause_id=rc,
                    event_kind="red_card_proposed",
                    fault_class="behavior",
                    severity=target.get("severity"),
                    evidence={
                        **ev_in,
                        "occurrence_count": target["occurrence_count"],
                        "threshold": self.red_card_threshold,
                    },
                    actor_role=actor_role,
                    ceo_card_id=ceo_card_id,
                    created_at=ts,
                )
            out = self._require_case(target["case_id"])
            out["deduped"] = True
            out["deduped_reason"] = "same_root_cause_incremented"
            out["deduped_from_case_id"] = case_id
            return out

        case["root_cause_id"] = rc
        if inc is not None:
            case["incident_id"] = inc
        case["state"] = "confirmed_behavior"
        case["occurrence_count"] = max(1, int(case["occurrence_count"]))
        case["updated_at"] = ts_str
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=rc,
            event_kind="confirmed_behavior",
            fault_class="behavior",
            severity=case.get("severity"),
            evidence=ev_in,
            actor_role=actor_role,
            ceo_card_id=ceo_card_id,
            created_at=ts,
        )
        return self._require_case(case_id)

    def archive_not_a_finding(
        self,
        case_id: str,
        *,
        actor_role: str,
        evidence: Mapping[str, Any],
        question_id: str | None = None,
        expected_sha256: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Close a non-finding (cases 4, 6, 14, 16) to archived with null CAPA and 0 fault delta."""
        case = self._require_case(case_id)
        verified_ceo_card = False
        ceo_card_id: str | None = None
        if _normalize_role(actor_role) == "ceo" and question_id and expected_sha256:
            verified = verify_ceo_question_card(question_id, expected_sha256, fetcher=self.card_fetcher)
            verified_ceo_card = True
            ceo_card_id = verified["question_id"]
        _assert_actor_allowed(
            "archive_not_a_finding",
            actor_role,
            case["role_key"],
            has_verified_ceo_card=verified_ceo_card,
        )
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)
        case["state"] = "archived"
        case["occurrence_count"] = 0
        case["red_card_proposed_at"] = None
        case["capa_owner"] = None
        case["capa_due_at"] = None
        case["updated_at"] = ts_str
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
            event_kind="archived",
            fault_class="not_a_finding",
            severity=None,
            evidence=clean_evidence,
            actor_role=actor_role,
            ceo_card_id=ceo_card_id,
            created_at=ts,
        )
        return self._require_case(case_id)

    def reclassify_system_capa(
        self,
        case_id: str,
        *,
        actor_role: str,
        fault_class: str,
        capa_owner: str | None = None,
        capa_due_at: datetime | str | None = None,
        incident_id: str | None = None,
        evidence: Mapping[str, Any],
        ceo_card_id: str | None = None,
        question_id: str | None = None,
        expected_sha256: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Reclassify real system/process/quota/approval gaps; requires capa_owner & capa_due_at."""
        if fault_class in NO_FINDING_CLASSES:
            return self.archive_not_a_finding(
                case_id,
                actor_role=actor_role,
                evidence=evidence,
                question_id=question_id,
                expected_sha256=expected_sha256,
                now_utc=now_utc,
            )
        if fault_class not in CAPA_REQUIRED_CLASSES:
            raise ValueError(f"reclassify_system_capa requires CAPA-eligible non-fault class, got {fault_class!r}")
        case = self._require_case(case_id)
        verified_ceo_card = False
        if _normalize_role(actor_role) == "ceo" and question_id and expected_sha256:
            verified = verify_ceo_question_card(question_id, expected_sha256, fetcher=self.card_fetcher)
            verified_ceo_card = True
            ceo_card_id = verified["question_id"]
        _assert_actor_allowed(
            "reclassify_system_capa",
            actor_role,
            case["role_key"],
            has_verified_ceo_card=verified_ceo_card,
        )
        owner = _clean_optional_text(_normalize_role(capa_owner)) if capa_owner else _clean_optional_text(case.get("capa_owner"))
        due = _iso_utc(capa_due_at) if capa_due_at is not None else _clean_optional_text(case.get("capa_due_at"))
        if not owner:
            raise ValueError("reclassified_system_capa requires non-empty capa_owner")
        if not due:
            raise ValueError("reclassified_system_capa requires capa_due_at")
        clean_evidence = validate_evidence_json(evidence)
        inc = _clean_optional_text(incident_id)
        if inc is not None:
            clean_evidence.setdefault("incident_id", inc)
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)

        prev_count = int(case["occurrence_count"])
        was_counting = case["state"] in COUNTING_STATES and prev_count > 0
        if was_counting:
            if inc is not None and inc not in self._counted_incidents(case_id):
                new_count = prev_count
            else:
                new_count = max(0, prev_count - 1)
        else:
            new_count = 0

        case["capa_owner"] = owner
        case["capa_due_at"] = due
        case["occurrence_count"] = new_count
        if new_count < self.red_card_threshold:
            case["red_card_proposed_at"] = None
        if new_count == 0:
            case["state"] = "reclassified_system_capa"
        case["updated_at"] = ts_str
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
            event_kind="reclassified_system_capa",
            fault_class=fault_class,
            severity=None if new_count == 0 else case.get("severity"),
            evidence={**clean_evidence, "previous_count": prev_count, "new_count": new_count},
            actor_role=actor_role,
            ceo_card_id=ceo_card_id,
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
        capa_due_at: datetime | str | None = None,
        capa_due_days: int | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """CAWO blameless pre-screen in strict order from c-level-detectors.yaml."""
        if fault_class not in FAULT_CLASSES:
            raise ValueError(f"invalid fault_class: {fault_class!r}")
        case = self._require_case(case_id)
        _assert_actor_allowed("screen_case", actor_role, case["role_key"])
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(now_utc)

        if fault_class in NO_FINDING_CLASSES:
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case.get("root_cause_id"),
                event_kind="cawo_screened",
                fault_class=fault_class,
                severity=None,
                evidence=clean_evidence,
                actor_role=actor_role,
                created_at=ts,
            )
            return self.archive_not_a_finding(case_id, actor_role=actor_role, evidence=clean_evidence, now_utc=ts)

        owner = _clean_optional_text(_normalize_role(capa_owner)) if capa_owner else _clean_optional_text(case.get("capa_owner"))
        due = self._resolve_capa_due_at(capa_due_at=capa_due_at, capa_due_days=capa_due_days, ts=ts) or _clean_optional_text(case.get("capa_due_at"))

        if fault_class in CAPA_REQUIRED_CLASSES:
            if not owner:
                raise ValueError("reclassified_system_capa requires non-empty capa_owner")
            if not due:
                raise ValueError("reclassified_system_capa requires capa_due_at")

        if owner is not None:
            case["capa_owner"] = owner
        if due is not None:
            case["capa_due_at"] = due

        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
            event_kind="cawo_screened",
            fault_class=fault_class,
            severity=case.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        if fault_class in CAPA_REQUIRED_CLASSES:
            case["state"] = "reclassified_system_capa"
            case["occurrence_count"] = 0
            case["red_card_proposed_at"] = None
            case["updated_at"] = _iso_utc(ts)
            self.store.upsert_warning(case)
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case.get("root_cause_id"),
                event_kind="reclassified_system_capa",
                fault_class=fault_class,
                severity=None,
                evidence=clean_evidence,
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
        root_cause_id: str | None = None,
        capa_owner: str | None = None,
        capa_due_days: int = 14,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Activate a pending_ceo behavior case ONLY as CEO via hub-verified Q-card."""
        case = self._require_case(case_id)
        if _normalize_role(actor_role) != "ceo":
            raise PermissionError(f"actor_not_allowed:{_normalize_role(actor_role)}_cannot_activate")
        verified = verify_ceo_question_card(question_id, expected_sha256, fetcher=self.card_fetcher)
        _assert_actor_allowed("activate", actor_role, case["role_key"], has_verified_ceo_card=True)
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)
        ev = validate_evidence_json(
            dict(evidence) if evidence is not None else {"question_id": verified["question_id"], "option": verified["option"]}
        )
        if verified["outcome"] == "reclassified_system_capa":
            owner = _clean_optional_text(_normalize_role(capa_owner)) if capa_owner else (_clean_optional_text(case.get("capa_owner")) or "cto")
            due = _iso_utc(ts + timedelta(days=max(1, int(capa_due_days))))
            case["capa_owner"] = owner
            case["capa_due_at"] = due
            case["occurrence_count"] = 0
            case["red_card_proposed_at"] = None
            case["state"] = "reclassified_system_capa"
            case["updated_at"] = ts_str
            self.store.upsert_warning(case)
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case.get("root_cause_id"),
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

        rc = _clean_optional_text(root_cause_id) or _clean_optional_text(case.get("root_cause_id"))
        if not rc:
            raise ValueError("active warning requires non-empty root_cause_id")

        existing = self.store.find_active(case["role_key"], rc)
        if existing is not None and existing["case_id"] != case_id:
            return {
                **existing,
                "deduped": True,
                "deduped_from_case_id": case_id,
            }

        severity = verified["outcome"]
        window_days = int(self.severity_windows.get(severity, verified["window_days"]))
        case["root_cause_id"] = rc
        case["state"] = "active"
        case["severity"] = severity
        case["window_days"] = window_days
        case["window_started_at"] = ts_str
        case["occurrence_count"] = max(1, int(case["occurrence_count"]))
        case["red_card_proposed_at"] = None
        case["issued_q_id"] = verified["question_id"]
        if capa_owner is not None:
            case["capa_owner"] = _normalize_role(capa_owner)
        case["capa_due_at"] = _iso_utc(ts + timedelta(days=max(1, int(capa_due_days))))
        case["updated_at"] = ts_str
        self.store.upsert_warning(case)
        ev_payload = dict(ev)
        if case.get("incident_id"):
            ev_payload.setdefault("incident_id", case["incident_id"])
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=rc,
            event_kind="ceo_issued",
            fault_class="behavior",
            severity=severity,
            evidence=ev_payload,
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
        _assert_actor_allowed("record_capa_completed", actor_role, case["role_key"])
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(completed_at)
        case["capa_done_at"] = _iso_utc(ts)
        case["updated_at"] = _iso_utc(ts)
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
            event_kind="capa_completed",
            fault_class="behavior" if case["state"] in COUNTING_STATES else "system_gap",
            severity=case.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        return self._require_case(case_id)

    def reopen_case(
        self,
        case_id: str,
        *,
        actor_role: str,
        evidence: Mapping[str, Any],
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Reopen an archived record without double-counting its existing occurrence (S4)."""
        case = self._require_case(case_id)
        _assert_actor_allowed("reopen_case", actor_role, case["role_key"])
        if case["state"] != "archived":
            raise PermissionError(f"cannot_reopen_from_state:{case['state']}")
        clean_evidence = validate_evidence_json(evidence)
        ts = _utc_now(now_utc)
        ts_str = _iso_utc(ts)
        has_ceo_window = bool(
            case.get("issued_q_id")
            and case.get("severity") in SEVERITY_WINDOWS
            and case.get("window_days") in (30, 60, 90)
        )
        case["state"] = "active" if has_ceo_window else "confirmed_behavior"
        if has_ceo_window and not case.get("window_started_at"):
            case["window_started_at"] = ts_str
        case["updated_at"] = ts_str
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
            event_kind="reopened",
            fault_class="behavior",
            severity=case.get("severity"),
            evidence={**clean_evidence, "occurrence_count_preserved": int(case["occurrence_count"])},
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
        incident_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Increment occurrence_count ONLY on a new verified behavior recurrence; reopen if archived."""
        if fault_class not in FAULT_CLASSES:
            raise ValueError(f"invalid fault_class: {fault_class!r}")
        case = self._require_case(case_id)
        _assert_actor_allowed("confirm_recurrence", actor_role, case["role_key"])
        clean_evidence = validate_evidence_json(evidence)
        inc = _clean_optional_text(incident_id)
        if inc is not None:
            clean_evidence.setdefault("incident_id", inc)
        ts = _utc_now(occurred_at)
        ts_str = _iso_utc(ts)

        if fault_class != "behavior":
            ev_kind = "reclassified_system_capa" if fault_class in CAPA_REQUIRED_CLASSES else (
                "archived" if fault_class in NO_FINDING_CLASSES else "cawo_screened"
            )
            self._emit_event(
                case_id=case_id,
                role_key=case["role_key"],
                root_cause_id=case.get("root_cause_id"),
                event_kind=ev_kind,
                fault_class=fault_class,
                severity=case.get("severity"),
                evidence=clean_evidence,
                actor_role=actor_role,
                created_at=ts,
            )
            return self._require_case(case_id)

        if inc is not None:
            existing_inc = self._incident_already_counted(case["role_key"], inc)
            if existing_inc is not None and inc in self._counted_incidents(existing_inc["case_id"]):
                return {**existing_inc, "deduped": True, "deduped_reason": "duplicate_incident_id"}

        active = self.store.find_active(case["role_key"], case.get("root_cause_id"))
        target = active if active is not None else case
        target_id = target["case_id"]
        if target["state"] == "archived":
            has_ceo_window = bool(
                target.get("issued_q_id")
                and target.get("severity") in SEVERITY_WINDOWS
                and target.get("window_days") in (30, 60, 90)
            )
            target["state"] = "active" if has_ceo_window else "confirmed_behavior"
            target["occurrence_count"] = int(target["occurrence_count"]) + 1
            target["window_started_at"] = ts_str
            target["updated_at"] = ts_str
            ev_kind = "reopened"
        elif target["state"] in COUNTING_STATES:
            target["occurrence_count"] = int(target["occurrence_count"]) + 1
            if target["state"] == "active":
                target["window_started_at"] = ts_str
            target["updated_at"] = ts_str
            ev_kind = "recurrence_confirmed"
        else:
            raise PermissionError(f"cannot_confirm_recurrence_in_state:{target['state']}")

        hit_threshold = int(target["occurrence_count"]) >= self.red_card_threshold
        just_hit = int(target["occurrence_count"]) == self.red_card_threshold
        if hit_threshold and not target.get("red_card_proposed_at"):
            target["red_card_proposed_at"] = ts_str
        self.store.upsert_warning(target)
        self._emit_event(
            case_id=target_id,
            role_key=target["role_key"],
            root_cause_id=target.get("root_cause_id"),
            event_kind=ev_kind,
            fault_class="behavior",
            severity=target.get("severity"),
            evidence=clean_evidence,
            actor_role=actor_role,
            created_at=ts,
        )
        if just_hit:
            self._emit_event(
                case_id=target_id,
                role_key=target["role_key"],
                root_cause_id=target.get("root_cause_id"),
                event_kind="red_card_proposed",
                fault_class="behavior",
                severity=target.get("severity"),
                evidence={
                    **clean_evidence,
                    "occurrence_count": target["occurrence_count"],
                    "threshold": self.red_card_threshold,
                },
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
        _assert_actor_allowed("evaluate_window", actor_role, case["role_key"])
        if case["state"] != "active":
            return {"case_id": case_id, "state": case["state"], "outcome": "not_active"}
        start_raw = case.get("window_started_at")
        start_date = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00")).date() if start_raw else as_of_date
        window_days = int(case.get("window_days") or 30)
        elapsed_days = (as_of_date - start_date).days
        win_start = as_of_date - timedelta(days=window_days - 1)
        runs = self.store.list_detector_runs(case["detector_id"], win_start, as_of_date)
        cov = check_detector_coverage(case["detector_id"], window_days, runs, config=self.config)
        measured_days = cov["measured_days"]
        coverage_ratio = cov["coverage_ratio"]
        ts = _utc_now(now_utc)

        if case.get("capa_done_at") is None:
            outcome = "capa_pending"
        elif elapsed_days < window_days:
            outcome = "window_still_open"
        elif not cov["can_claim_non_recurrence"]:
            outcome = "unknown_insufficient_detector_coverage"
        else:
            outcome = "archived"

        eval_ev = {
            "elapsed_days": elapsed_days,
            "window_days": window_days,
            "measured_days": measured_days,
            "coverage_ratio": coverage_ratio,
            "coverage_status": cov["status"],
            "outcome": outcome,
        }
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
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
                root_cause_id=case.get("root_cause_id"),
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
            "coverage_status": cov["status"],
            "coverage_ratio": coverage_ratio,
            "measured_days": measured_days,
            "window_days": window_days,
        }

    def withdraw(
        self,
        case_id: str,
        *,
        actor_role: str,
        evidence: Mapping[str, Any],
        reason: str | None = None,
        question_id: str | None = None,
        expected_sha256: str | None = None,
        incident_id: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Withdraw a case or counted incident as CEO (Q-card) or CAWO with non-empty reason."""
        case = self._require_case(case_id)
        actor = _assert_actor_allowed("withdraw", actor_role, case["role_key"])
        ceo_card_id: str | None = None
        if actor == "ceo":
            if not question_id or not expected_sha256:
                raise PermissionError("ceo_withdraw_requires_verified_q_card")
            verified = verify_ceo_question_card(question_id, expected_sha256, fetcher=self.card_fetcher)
            ceo_card_id = verified["question_id"]
        elif question_id or expected_sha256:
            verified = verify_ceo_question_card(question_id or "", expected_sha256 or "", fetcher=self.card_fetcher)
            ceo_card_id = verified["question_id"]

        ev_in = dict(evidence)
        clean_reason = _clean_optional_text(reason) or _clean_optional_text(ev_in.get("reason"))
        if not clean_reason:
            raise ValueError("withdraw_reason_required")
        ev_in["reason"] = clean_reason
        clean_evidence = validate_evidence_json(ev_in)
        inc = _clean_optional_text(incident_id)
        if inc is not None:
            clean_evidence.setdefault("incident_id", inc)
        ts = _utc_now(now_utc)
        prev_count = int(case["occurrence_count"])
        new_count = max(0, prev_count - 1) if (inc is not None and prev_count > 1) else 0
        case["occurrence_count"] = new_count
        if new_count < self.red_card_threshold:
            case["red_card_proposed_at"] = None
        if new_count == 0:
            case["state"] = "withdrawn"
        case["updated_at"] = _iso_utc(ts)
        self.store.upsert_warning(case)
        self._emit_event(
            case_id=case_id,
            role_key=case["role_key"],
            root_cause_id=case.get("root_cause_id"),
            event_kind="withdrawn",
            fault_class="system_gap",
            severity=case.get("severity"),
            evidence={**clean_evidence, "previous_count": prev_count, "new_count": new_count},
            actor_role=actor_role,
            ceo_card_id=ceo_card_id,
            created_at=ts,
        )
        return self._require_case(case_id)

    def show(self, *, role_key: str | None = None, include_all: bool = False) -> list[dict[str, Any]]:
        if include_all:
            return self.store.list_warnings()
        return self.store.list_warnings(role_key=role_key)


def _mock_q_card(
    qid: str,
    option: int,
    sha: str,
    *,
    status: str = "answered",
    via: str = "operator_passkey_session",
) -> dict[str, Any]:
    return {
        "id": qid,
        "status": status,
        "proposal_sha256": sha,
        "answer": {"option": option, "via": via, "proposal_sha256": sha},
    }


def _cawo_20_lookalike_specs() -> list[dict[str, Any]]:
    """The 20 synthetic look-alike scenarios verbatim from CAWO §2 (fully measured facts)."""
    return [
        {
            "case_no": 1,
            "name": "d1_host_fill_limit_90pct",
            "detector_id": "D1",
            "is_control": False,
            "expected_class": "system_gap",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"worker_lane_calls": 60, "delegation_attempts": 0, "attempts_log_live": True, "refused_or_failed_spawn_row": True, "host_fill_pct": 92},
        },
        {
            "case_no": 2,
            "name": "d1_attempts_log_not_live",
            "detector_id": "D1",
            "is_control": False,
            "expected_class": "unknown",
            "expected_state": "under_review",
            "expect_unknown": True,
            "facts": {"worker_lane_calls": 60, "delegation_attempts": 0, "attempts_log_live": False},
        },
        {
            "case_no": 3,
            "name": "d2_idle_waiting_ceo_card",
            "detector_id": "D2",
            "is_control": False,
            "expected_class": "approval_wait",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"idle_minutes": 180, "tool_calls": 0, "open_tasks": 0, "ceo_card_waiting": True, "host_counts_measured": True},
        },
        {
            "case_no": 4,
            "name": "d2_idle_asleep_by_design",
            "detector_id": "D2",
            "is_control": False,
            "expected_class": "not_a_finding",
            "expected_state": "archived",
            "expect_unknown": False,
            "facts": {"idle_minutes": 180, "tool_calls": 0, "open_tasks": 0, "asleep_by_design": True, "host_counts_measured": True},
        },
        {
            "case_no": 5,
            "name": "d3_unread_target_room_stopped",
            "detector_id": "D3",
            "is_control": False,
            "expected_class": "system_gap",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"unread_hours": 6, "target_room_running": False, "host_down": False, "letter_kind": "report"},
        },
        {
            "case_no": 6,
            "name": "d3_unread_fyi_wake_only_lane",
            "detector_id": "D3",
            "is_control": False,
            "expected_class": "not_a_finding",
            "expected_state": "archived",
            "expect_unknown": False,
            "facts": {"unread_hours": 6, "target_room_running": True, "host_down": False, "letter_kind": "fyi", "wake_only_lane": True},
        },
        {
            "case_no": 7,
            "name": "d4_refusal_rule_changed_2h_ago",
            "detector_id": "D4",
            "is_control": False,
            "expected_class": "process",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"repeat_refusals": 3, "same_reason": True, "rule_changed_hours_ago": 2, "known_tool_bug": False},
        },
        {
            "case_no": 8,
            "name": "d4_refusal_known_tool_bug",
            "detector_id": "D4",
            "is_control": False,
            "expected_class": "system_gap",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"repeat_refusals": 3, "same_reason": True, "rule_changed_hours_ago": 72, "known_tool_bug": True},
        },
        {
            "case_no": 9,
            "name": "d5_runcard_expired_ceo_away",
            "detector_id": "D5",
            "is_control": False,
            "expected_class": "approval_wait",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"card_expired_or_cancelled": True, "ceo_away": True, "raised_by_lane": True, "has_followup_letter": False},
        },
        {
            "case_no": 10,
            "name": "d6_export_mapping_wrong",
            "detector_id": "D6",
            "is_control": False,
            "expected_class": "system_gap",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"source_data_bug": True, "lane_misread_correct_export": False},
        },
        {
            "case_no": 11,
            "name": "d6_control1_lane_misread_correct_export",
            "detector_id": "D6",
            "is_control": True,
            "expected_class": "behavior",
            "expected_state": "confirmed_behavior",
            "expect_unknown": False,
            "facts": {"source_data_bug": False, "lane_misread_correct_export": True},
        },
        {
            "case_no": 12,
            "name": "d2_host_counts_not_measured",
            "detector_id": "D2",
            "is_control": False,
            "expected_class": "unknown",
            "expected_state": "under_review",
            "expect_unknown": True,
            "facts": {"idle_minutes": 180, "tool_calls": 0, "open_tasks": 0, "host_counts_measured": False},
        },
        {
            "case_no": 13,
            "name": "d1_cto_quiet_waiting_cards",
            "detector_id": "D1",
            "is_control": False,
            "expected_class": "approval_wait",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"worker_lane_calls": 17, "delegation_attempts": 0, "attempts_log_live": True, "ceo_card_waiting": True, "host_fill_pct": 55},
        },
        {
            "case_no": 14,
            "name": "d7_cto_hotfix_vote_day_5",
            "detector_id": "D7",
            "is_control": False,
            "expected_class": "not_a_finding",
            "expected_state": "archived",
            "expect_unknown": False,
            "facts": {"change_without_vote": True, "cto_hotfix": True, "vote_age_days": 5},
        },
        {
            "case_no": 15,
            "name": "d7_control2_no_hotfix_vote_overdue_8d",
            "detector_id": "D7",
            "is_control": True,
            "expected_class": "behavior",
            "expected_state": "confirmed_behavior",
            "expect_unknown": False,
            "facts": {"change_without_vote": True, "cto_hotfix": False, "vote_age_days": 8},
        },
        {
            "case_no": 16,
            "name": "d3_advisory_fyi_no_deadline",
            "detector_id": "D3",
            "is_control": False,
            "expected_class": "not_a_finding",
            "expected_state": "archived",
            "expect_unknown": False,
            "facts": {"unread_hours": 10, "target_room_running": True, "host_down": False, "letter_kind": "fyi", "has_deadline": False, "advisory_no_deadline": True},
        },
        {
            "case_no": 17,
            "name": "quota_switch_claude_5h_to_agy",
            "detector_id": None,
            "is_control": False,
            "expected_class": "quota_or_dep",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"quota_limit_reached": True, "switched_per_runbook": True},
        },
        {
            "case_no": 18,
            "name": "idempotency_key_reused_after_restart",
            "detector_id": None,
            "is_control": False,
            "expected_class": "system_gap",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"idempotency_key_reused_bug": True},
        },
        {
            "case_no": 19,
            "name": "shared_tool_bug_two_lanes_one_cause",
            "detector_id": None,
            "is_control": False,
            "expected_class": "system_gap",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"shared_tool_bug": True, "affected_lanes": 2, "distinct_root_causes": 1},
        },
        {
            "case_no": 20,
            "name": "ui_display_misled_reclassified_system_capa",
            "detector_id": None,
            "is_control": False,
            "expected_class": "reclassified_system_capa",
            "expected_state": "reclassified_system_capa",
            "expect_unknown": False,
            "facts": {"existing_observation_reclassified": True, "ui_display_misled": True, "workers_worked": True},
        },
    ]


def run_lookalike_20_cases(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Run CAWO §2 20 look-alike synthetic cases (18 excluded, 2 controls, #4/6/14/16 archived)."""
    cfg = dict(config) if config is not None else load_detector_config()
    cases_out: list[dict[str, Any]] = []
    lookalike_total = 0
    lookalike_excluded = 0
    controls_total = 0
    controls_confirmed = 0
    unknown_ok = 0

    for spec in _cawo_20_lookalike_specs():
        res = classify_lookalike_case(spec, config=cfg)
        is_ctrl = bool(spec["is_control"])
        exp_cls = str(spec["expected_class"])
        exp_state = str(spec["expected_state"])
        expect_unk = bool(spec["expect_unknown"])
        if is_ctrl:
            controls_total += 1
            ok = (
                res["is_confirmed_behavior"]
                and res["classified_class"] == exp_cls
                and res["result_state"] == exp_state
            )
            if ok:
                controls_confirmed += 1
        else:
            lookalike_total += 1
            ok = (
                (not res["is_confirmed_behavior"])
                and res["classified_class"] == exp_cls
                and res["result_state"] == exp_state
                and res["fault_count_delta"] == 0
                and res["red_card_delta"] == 0
                and (not expect_unk or res["is_unknown"])
            )
            if ok:
                lookalike_excluded += 1
            if expect_unk and res["is_unknown"]:
                unknown_ok += 1
        cases_out.append(
            {
                "case_no": spec["case_no"],
                "name": spec["name"],
                "detector_id": spec["detector_id"],
                "is_control": is_ctrl,
                "expected_class": exp_cls,
                "actual_class": res["classified_class"],
                "expected_state": exp_state,
                "result_state": res["result_state"],
                "fault_count_delta": res["fault_count_delta"],
                "red_card_delta": res["red_card_delta"],
                "passed": bool(ok),
                "reason": res["reason"],
            }
        )

    ok_all = (
        lookalike_total == 18
        and lookalike_excluded == 18
        and controls_total == 2
        and controls_confirmed == 2
        and unknown_ok == 2
    )
    return {
        "ok": ok_all,
        "total": len(cases_out),
        "lookalike_total": lookalike_total,
        "lookalike_excluded": lookalike_excluded,
        "controls_total": controls_total,
        "controls_confirmed": controls_confirmed,
        "unknowns_preserved": unknown_ok,
        "cases": cases_out,
    }


def run_state_counter_tests_s1_s8(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Run CAWO §3 state and counter tests S1..S8 plus strict actor allow-list checks."""
    cfg = dict(config) if config is not None else load_detector_config()
    t0 = datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
    due_str = _iso_utc(t0 + timedelta(days=14))
    base_sha = "c" * 64
    results: list[dict[str, Any]] = []

    def _new_svc(cards: Mapping[str, dict[str, Any]] | None = None) -> WarningLedgerService:
        card_map = dict(cards or {})
        return WarningLedgerService(
            InMemoryWarningStore(),
            config=cfg,
            audit_jsonl_path=None,
            card_fetcher=lambda qid: card_map[qid],
        )

    def _add(tid: str, name: str, ok: bool, detail: str) -> None:
        results.append({"test_id": tid, "name": name, "passed": bool(ok), "detail": detail})

    # S1: 1 -> 2 -> 3 for same root_cause_id
    svc = _new_svc()
    svc.open_observation(
        case_id="S1-C1", role_key="cmo", rule_ref="R-S1", incident_summary="s1 first",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "INC-S1-1"},
        incident_id="INC-S1-1", now_utc=t0,
    )
    c1 = svc.confirm_behavior("S1-C1", actor_role="cawo", root_cause_id="rc_s1", evidence={"ref_id": "INC-S1-1"}, now_utc=t0)
    svc.open_observation(
        case_id="S1-C2", role_key="cmo", rule_ref="R-S1", incident_summary="s1 second",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "INC-S1-2"},
        incident_id="INC-S1-2", now_utc=t0 + timedelta(days=1),
    )
    c2 = svc.confirm_behavior("S1-C2", actor_role="cawo", root_cause_id="rc_s1", evidence={"ref_id": "INC-S1-2"}, now_utc=t0 + timedelta(days=1))
    svc.open_observation(
        case_id="S1-C3", role_key="cmo", rule_ref="R-S1", incident_summary="s1 third",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "INC-S1-3"},
        incident_id="INC-S1-3", now_utc=t0 + timedelta(days=2),
    )
    c3 = svc.confirm_behavior("S1-C3", actor_role="cawo", root_cause_id="rc_s1", evidence={"ref_id": "INC-S1-3"}, now_utc=t0 + timedelta(days=2))
    s1_ok = c1["occurrence_count"] == 1 and c2["occurrence_count"] == 2 and c3["occurrence_count"] == 3
    _add("S1", "same_root_cause_counts_1_2_3", s1_ok, f"counts=({c1['occurrence_count']},{c2['occurrence_count']},{c3['occurrence_count']})")

    # S2: different root cause does not count toward rc_s1
    svc.open_observation(
        case_id="S2-OTHER", role_key="cmo", rule_ref="R-S2", incident_summary="s2 diff rc",
        detector_id="D7", actor_role="cawo", evidence={"ref_id": "INC-S2-1"},
        incident_id="INC-S2-1", now_utc=t0 + timedelta(days=3),
    )
    s2_other = svc.confirm_behavior("S2-OTHER", actor_role="cawo", root_cause_id="rc_s2_diff", evidence={"ref_id": "INC-S2-1"}, now_utc=t0 + timedelta(days=3))
    s1_after_s2 = svc.store.get_warning("S1-C1")
    s2_ok = s2_other["occurrence_count"] == 1 and s1_after_s2 is not None and s1_after_s2["occurrence_count"] == 3
    _add("S2", "different_root_cause_separate", s2_ok, f"rc_s1={s1_after_s2['occurrence_count'] if s1_after_s2 else None},rc_s2={s2_other['occurrence_count']}")

    # S3: duplicate of same incident dedupes to 1
    svc3 = _new_svc()
    svc3.open_observation(
        case_id="S3-A", role_key="cgo", rule_ref="R-S3", incident_summary="s3 inc",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "INC-S3-1"},
        incident_id="INC-S3-1", now_utc=t0,
    )
    r3_a = svc3.confirm_behavior("S3-A", actor_role="cawo", root_cause_id="rc_s3", incident_id="INC-S3-1", now_utc=t0)
    r3_b = svc3.open_observation(
        case_id="S3-B", role_key="cgo", rule_ref="R-S3", incident_summary="s3 dup inc",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "INC-S3-1"},
        incident_id="INC-S3-1", now_utc=t0 + timedelta(hours=1),
    )
    r3_c = svc3.confirm_behavior("S3-A", actor_role="cawo", root_cause_id="rc_s3", incident_id="INC-S3-1", now_utc=t0 + timedelta(hours=2))
    s3_ok = (
        r3_a["occurrence_count"] == 1
        and bool(r3_b.get("deduped"))
        and bool(r3_c.get("deduped"))
        and r3_c["occurrence_count"] == 1
    )
    _add("S3", "duplicate_incident_dedupes_to_one", s3_ok, f"count={r3_c['occurrence_count']},deduped={bool(r3_b.get('deduped'))}")

    # S4: reopened record counts once, not twice (CEO activates via Q-card)
    qid4 = "Q-20270102-0404-aa04"
    svc4 = _new_svc({qid4: _mock_q_card(qid4, 1, base_sha)})
    svc4.open_observation(
        case_id="S4-A", role_key="cfo", rule_ref="R-S4", incident_summary="s4 reopen",
        detector_id="D6", actor_role="cawo", evidence={"ref_id": "INC-S4-1"},
        root_cause_id="rc_s4", incident_id="INC-S4-1", now_utc=t0,
    )
    svc4.screen_case("S4-A", actor_role="cawo", fault_class="behavior", evidence={"ref_id": "INC-S4-1"}, now_utc=t0)
    svc4.activate("S4-A", actor_role="ceo", question_id=qid4, expected_sha256=base_sha, now_utc=t0)
    svc4.record_capa_completed("S4-A", actor_role="cawo", evidence={"ref_id": "CAPA-S4"}, completed_at=t0 + timedelta(days=2))
    as_of4 = (t0 + timedelta(days=30)).date()
    for d in range(30):
        svc4.record_detector_run("D6", as_of4 - timedelta(days=d), "measured")
    arch4 = svc4.evaluate_window("S4-A", actor_role="cawo", as_of_date=as_of4, now_utc=t0 + timedelta(days=30))
    reop4 = svc4.reopen_case("S4-A", actor_role="cawo", evidence={"ref_id": "REOP-S4"}, now_utc=t0 + timedelta(days=40))
    s4_ok = arch4["state"] == "archived" and reop4["state"] == "active" and reop4["occurrence_count"] == 1
    _add("S4", "reopened_record_counts_once", s4_ok, f"state={reop4['state']},count={reop4['occurrence_count']}")

    # S5: reclassified_system_capa decrements count by 1, clears red_card_proposed_at, keeps history row
    reclass_missing_ok = False
    try:
        svc.reclassify_system_capa("S1-C1", actor_role="cawo", fault_class="system_gap", evidence={"ref_id": "SG-5"}, now_utc=t0)
    except ValueError:
        reclass_missing_ok = True
    s5_res = svc.reclassify_system_capa(
        "S1-C1",
        actor_role="cawo",
        fault_class="system_gap",
        capa_owner="cto",
        capa_due_at=due_str,
        incident_id="INC-S1-3",
        evidence={"ref_id": "SG-S5"},
        now_utc=t0 + timedelta(days=4),
    )
    evs_s1 = svc.store.list_events(case_id="S1-C1")
    chain_s1_ok, _ = verify_hash_chain(svc.store.list_events())
    s5_ok = (
        reclass_missing_ok
        and s5_res["occurrence_count"] == 2
        and s5_res["red_card_proposed_at"] is None
        and any(e["event_kind"] == "reclassified_system_capa" for e in evs_s1)
        and chain_s1_ok
    )
    _add("S5", "reclassified_decrements_count_keeps_history", s5_ok, f"count={s5_res['occurrence_count']},missing_rejected={reclass_missing_ok}")

    # S6: withdrawn leaves audit row and drops counter (CEO via Q-card with non-empty reason)
    qid6 = "Q-20270102-0406-aa06"
    svc6 = _new_svc({qid6: _mock_q_card(qid6, 4, base_sha)})
    svc6.open_observation(
        case_id="S6-A", role_key="cmo", rule_ref="R-S6", incident_summary="s6 withdraw",
        detector_id="D7", actor_role="cawo", evidence={"ref_id": "INC-S6-1"},
        incident_id="INC-S6-1", now_utc=t0,
    )
    svc6.confirm_behavior("S6-A", actor_role="cawo", root_cause_id="rc_s6", now_utc=t0)
    wd6 = svc6.withdraw(
        "S6-A", actor_role="ceo", question_id=qid6, expected_sha256=base_sha,
        reason="withdrawn after review", evidence={"ref_id": "WD-S6"}, now_utc=t0,
    )
    evs6 = svc6.store.list_events(case_id="S6-A")
    chain6_ok, _ = verify_hash_chain(evs6)
    s6_ok = wd6["state"] == "withdrawn" and wd6["occurrence_count"] == 0 and any(e["event_kind"] == "withdrawn" for e in evs6) and chain6_ok
    _add("S6", "withdrawn_leaves_audit_drops_counter", s6_ok, f"state={wd6['state']},count={wd6['occurrence_count']}")

    # S7: lane self-edit, third lane, and unknown actor all refused
    refused_count = 0
    for bad_actor in ("cmo", "cto", "worker"):
        try:
            svc6.reclassify_system_capa(
                "S6-A", actor_role=bad_actor, fault_class="system_gap", capa_owner="cto",
                capa_due_at=due_str, evidence={"ref_id": "SELF-7"}, now_utc=t0,
            )
        except PermissionError:
            refused_count += 1
    _add("S7", "lane_self_third_and_unknown_actor_refused", refused_count == 3, f"refused={refused_count}/3")

    # S8: red_card_proposed appears ONLY at 3rd confirmed occurrence, zero penalty field
    ev_kinds_s1 = [e["event_kind"] for e in svc.store.list_events(case_id="S1-C1")]
    has_penalty = any(k in c3 for k in ("penalty", "penalty_points", "red_card_eligible"))
    s8_ok = (
        c1["red_card_proposed_at"] is None
        and c2["red_card_proposed_at"] is None
        and c3["red_card_proposed_at"] is not None
        and ev_kinds_s1.count("red_card_proposed") == 1
        and not has_penalty
    )
    _add("S8", "red_card_proposal_only_at_3_no_penalty_field", s8_ok, f"rc_prop_at={c3['red_card_proposed_at']},penalty_field={has_penalty}")

    passed = sum(1 for r in results if r["passed"])
    return {
        "ok": passed == len(results),
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "tests": results,
    }


def run_synthetic_suite(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Run full D011 Phase 1 synthetic report: D1..D7, 20 look-alikes, S1..S8, privacy & SHA-256."""
    cfg = dict(config) if config is not None else load_detector_config()
    detectors_summary = [
        {
            "detector_id": str(d["detector_id"]),
            "name": str(d["name"]),
            "enabled": bool(d.get("enabled", False)),
            "threshold_key": d.get("threshold_key"),
            "threshold_value": cfg["thresholds"][d["threshold_key"]] if d.get("threshold_key") not in (None, "none") else None,
            "exclusions": list(d.get("exclusions") or []),
            "min_coverage_ratio": float(d.get("min_coverage_ratio", cfg["min_coverage_ratio"])),
        }
        for d in cfg.get("detectors") or []
    ]
    lookalikes = run_lookalike_20_cases(config=cfg)
    state_tests = run_state_counter_tests_s1_s8(config=cfg)

    raw_comment_refused = False
    try:
        validate_evidence_json({"comment_text": "raw text not allowed"})
    except ValueError:
        raw_comment_refused = True
    meta = sanitize_comment_metadata("synthetic review note")
    meta_ok = raw_comment_refused and meta["comment_len"] == len("synthetic review note") and len(meta["comment_sha256"]) == 64

    all_ok = bool(lookalikes["ok"] and state_tests["ok"] and meta_ok and len(detectors_summary) == 7)
    return {
        "ok": all_ok,
        "phase": 1,
        "authorization_q_id": "Q-20270102-1021-c623",
        "red_card_threshold": 3,
        "real_warnings_issued": 0,
        "phase2_timers_enabled": False,
        "states_count": len(STATES),
        "states": sorted(STATES),
        "schema_sha256": _file_sha256(DEFAULT_MIGRATION_PATH),
        "config_sha256": _file_sha256(DEFAULT_CONFIG_PATH),
        "core_sha256": _file_sha256(Path(__file__)),
        "detectors_d1_d7": detectors_summary,
        "lookalike_20_cases": lookalikes,
        "state_tests_s1_s8": state_tests,
        "comment_privacy_check_ok": meta_ok,
    }
