#!/usr/bin/env python3
"""Root standing-grant runner for CMO daily production (no AI, zero self-approval).

Spec: docs/plans/cmo-daily-standing-grant-2026-12-28.md.
Reuses existing org primitives:
  - tools/flow_shoot_card.py — Flow generation (child owns PipeSpendReservation + ledger row)
  - tools/fal_tts.py — fal TTS (child owns PipeSpendReservation + ledger row + Infisical key fetch)
  - tools/care_drive_file.py — RestDriveOps, file_md5, _pick_target_name (_vN clash, md5 read-back
    by id, BROKEN- rename on mismatch, never deletes, never shares)

Nothing runs unless:
  1. /etc/org-flags/cmo-daily-grant.yaml exists as a regular single-link root-owned file (no
     group/world write), unexpired in Asia/Bangkok.
  2. Its card_id verifies in the Run Inbox hub as a RED card, status=done, exit_code=0,
     approved_by=CEO, whose card text contains the exact SHA-256 hex digest of the grant file.
  3. Every guarded file matches origin/main's blob SHA-256 with no local modifications
     (HEAD may be a local merge commit as long as every guarded file blob matches origin/main).

Limitations (documented honestly): a root session that edits this service file itself can still
bypass these checks. This tool never edits config/spend-budgets.yaml, never creates the grant
file, never prints or reads secret values, and never retries a paid call.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import care_drive_file as cdf  # noqa: E402
from tools import fal_tts  # noqa: E402
from tools import script_preflight  # noqa: E402
from tools import write_cmo_daily_grant as wgrant  # noqa: E402

BKK = dt.timezone(dt.timedelta(hours=7))
WORK_ROOT = Path("/opt/MoonieXHQ/Work")
DEFAULT_GRANT_PATH = Path("/etc/org-flags/cmo-daily-grant.yaml")
DEFAULT_STATE_DIR = Path("/var/lib/org-cmo-daily-grant")
DEFAULT_QUEUE_DIR = Path("/opt/MoonieXHQ/Work/cmo-daily-grant/queue")
DEFAULT_ARCHIVE_DIR = Path("/opt/MoonieXHQ/Work/cmo-daily-grant/processed")
DEFAULT_REFUSED_DIR = Path("/opt/MoonieXHQ/Work/cmo-daily-grant/refused")
DEFAULT_SPEND_SNAPSHOTS = ROOT / "state" / "spend_guard" / "snapshots.jsonl"

ALLOWED_KINDS = ("flow_shoot", "bl_tts", "drive_archive")
ALLOWED_DRIVE_EXTS = frozenset({".mp4", ".mov", ".png", ".jpg", ".webp", ".wav", ".mp3"})
FLOW_MODELS = ("Omni 1.1 Flash", "Omni 1.2 Flash")
FLOW_RESOLUTIONS = ("720p", "360p")
FLOW_ASPECTS = ("9:16", "16:9")
FLOW_KINDS = ("test", "production", "reshoot", "setup", "other")
CHILD_TIMEOUT_S = 1800

# Every file whose code or policy governs execution, spend, keys, hub checks, alerts, or Drive filing.
# Checked by blob SHA-256 against origin/main (and clean working tree) before every run.
GUARDED_FILES = (
    "tools/cmo_daily_grant.py",
    "tools/write_cmo_daily_grant.py",
    "tools/flow_shoot_card.py",
    "tools/flow_shoot_card_remote.py",
    "tools/flow_shoot.py",
    "tools/flow_cdp.py",
    "tools/flow_tabs_health.py",
    "tools/flow_ledger.py",
    "tools/clip_review.py",
    "tools/decide.py",
    "tools/storage_policy.py",
    "tools/fal_tts.py",
    "tools/script_preflight.py",
    "tools/care_drive_file.py",
    "tools/spend_ledger.py",
    "tools/ask_run.py",
    "tools/send_to_cxo.py",
    "tools/credit_ledger.py",
    "tools/infisical_setup.py",
    "tools/agent_transport.py",
    "tools/clevel_gate.py",
    "tools/session_name.py",
    "lib/spend_gate.py",
    "lib/spend_ledger.py",
    "lib/cawo_policy.py",
    "lib/org_flags.py",
    "lib/config.py",
    "lib/org_identity.py",
    "lib/delegation_audit.py",
    "lib/decision_ledger.py",
    "lib/session_names.py",
    "lib/db.py",
    "lib/db_pg.py",
    "lib/cos_policy.py",
    "lib/mailbox.py",
    "lib/letter_delivery.py",
    "lib/mesh.py",
    "lib/roles.py",
    "config/spend-budgets.yaml",
    "config/c-level-detectors.yaml",
    "scripts/hub/with-org-db-env.sh",
    "scripts/gdrive-bridge/ilag_rest.py",
)

# Short, explicit exceptions for direct project imports NOT on the guarded execution/gate path.
GUARDED_IMPORT_EXCEPTIONS = (
    "lib/ceo_text.py",         # text sanitizer helper used only by ask_run display formatting
    "lib/notify.py",           # best-effort log helper
    "lib/portfolio.py",        # unrelated read-only portfolio payload helper
    "lib/proc.py",             # generic process helper imported by clevel_gate
    "lib/wake_backoff.py",     # mailbox wake timing helper
    "lib/pane_screen.py",      # tmux pane text reader for wake nudge
    "tools/agy_card_run.py",   # unrelated AGY card runner import inside send_to_cxo wake path
    "tools/mail_wake.py",      # mailbox wake nudge helper
    "tools/node_dispatch.py",  # remote mesh wake helper
    "tools/paseo_ph.py",       # Paseo wake-routing helper
    "tools/tmux_session.py",   # tmux wake-routing helper
)

_TRANSIENT_REFUSAL_CODES = frozenset({
    "daily_cap_exceeded",
    "weekly_cap_exceeded",
    "kind_stopped_today",
    "fal_balance_unreadable",
    "fal_balance_too_low",
})
_PAID_KINDS = frozenset({"flow_shoot", "bl_tts"})

_CARD_ID_RE = re.compile(r"^RUN-\d{8}-\d{4}-[0-9a-f]{4}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,80}$")
_SLOT_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_TEXT_META_RE = re.compile(r"^[\w .,:()/\-]{1,300}$")
_ONLY_RE = re.compile(r"^\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$")
_WHO_RE = re.compile(r"^[\w.-]{1,100}$")
_SHOT_HDR_RE = re.compile(r"^###\s+SHOT\s+(\d+)\b", re.IGNORECASE | re.MULTILINE)

_FORBIDDEN_JOB_KEYS = frozenset({
    "command", "cmd", "argv", "shell", "env", "max_credits", "max_usd", "cap",
    "budget", "folder_id", "drive_folder_id", "grant", "grant_path", "card_id",
})
_JOB_ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "flow_shoot": frozenset({
        "kind", "job_id", "redo_of", "sheet", "ledger", "dest", "model",
        "resolution", "aspect", "only", "channel", "purpose", "task", "flow_kind", "who",
    }),
    "bl_tts": frozenset({
        "kind", "job_id", "redo_of", "job_file", "channel", "purpose", "who", "preflight_receipt",
    }),
    "drive_archive": frozenset({
        "kind", "job_id", "redo_of", "file", "folder_slot", "target_name", "who",
    }),
}

_LOGIN_CAPTCHA_RE = re.compile(
    r"(captcha|recaptcha|hcaptcha|turnstile|verify you are human|login required|"
    r"sign[\s_-]*in required|session expired|not logged in|auth(?:entication)? failed|"
    r"\bHTTP\s*(?:401|403)\b|\bcode[:=]\s*(?:401|403)\b)",
    re.IGNORECASE,
)
_FLOW_SPENT_RE = re.compile(r"SUMMARY\b[^\n]*\bspent=([0-9]+(?:\.[0-9]+)?)")
_FAL_SPENT_RE = re.compile(r"\bdone:\s*[^\n]*\bjob \$([0-9]+(?:\.[0-9]+)?)")
_CLIP_ID_RE = re.compile(r"\b(shot-\d+[\w.-]*\.mp4|[\w.-]+\.mp4)\b")


class GrantRefused(ValueError):
    """Raised on any policy, permission, cap, hash, hub-card, duplicate, or breaker refusal."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class Grant:
    card_id: str
    grant_sha256: str
    start_date: dt.date
    end_date: dt.date
    flow_week1_end_date: dt.date
    flow_week1_daily_credits: float
    flow_daily_credits: float
    flow_week1_weekly_credits: float
    flow_weekly_credits: float
    flow_credit_per_shot: dict[str, float]
    bl_tts_daily_usd: float
    bl_tts_weekly_usd: float
    bl_tts_call_max_usd: float
    fal_min_balance_usd: float
    fal_balance_max_age_min: float
    drive_folders: dict[str, str]
    path: Path


@dataclass(frozen=True)
class CheckedJob:
    kind: str
    job_id: str
    redo_of: str | None
    content_hash: str
    fields: dict[str, Any]
    unit: str | None
    provider: str | None
    reserve_amount: float
    argv: list[str]


def bkk_today(now: dt.datetime | None = None) -> dt.date:
    ts = now or dt.datetime.now(dt.timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(BKK).date()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_iso_date(val: Any, name: str) -> dt.date:
    s = str(val or "").strip()
    if not _DATE_RE.fullmatch(s):
        raise GrantRefused("grant_invalid", f"{name} must be YYYY-MM-DD")
    try:
        return dt.date.fromisoformat(s)
    except ValueError as exc:
        raise GrantRefused("grant_invalid", f"{name} invalid date: {exc}") from exc


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    """Use PyYAML when available; minimal stdlib fallback for simple key/value + 1-level maps."""
    try:
        import yaml  # noqa: PLC0415

        data = yaml.safe_load(text)
        if not isinstance(data, dict):
            raise GrantRefused("grant_invalid", "grant root must be a mapping")
        return data
    except ImportError:
        out: dict[str, Any] = {}
        cur_map: str | None = None
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            s = line.strip()
            if ":" not in s:
                raise GrantRefused("grant_invalid", f"bad yaml line: {s[:60]}")
            k, v = s.split(":", 1)
            k = k.strip().strip('"').strip("'")
            v = v.strip().strip('"').strip("'")
            if indent == 0:
                if not v:
                    out[k] = {}
                    cur_map = k
                else:
                    out[k] = v
                    cur_map = None
            elif cur_map and isinstance(out.get(cur_map), dict):
                out[cur_map][k] = v
            else:
                raise GrantRefused("grant_invalid", f"unexpected indentation at {k}")
        return out


def _open_plain_checked(
    path: Path,
    *,
    require_root: bool = False,
    forbid_group_world_write: bool = False,
    missing_code: str = "grant_missing",
) -> bytes:
    """Open regular single-link file without following symlinks; optionally enforce root & mode."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        raise GrantRefused(missing_code, str(path)) from exc
    except OSError as exc:
        raise GrantRefused("grant_unreadable" if missing_code == "grant_missing" else "path_invalid", f"{path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise GrantRefused("grant_not_plain_file" if missing_code == "grant_missing" else "path_invalid", str(path))
        if require_root and st.st_uid != 0:
            raise GrantRefused("grant_not_root_owned", f"uid={st.st_uid}")
        if forbid_group_world_write and (st.st_mode & 0o022):
            raise GrantRefused("grant_writable_by_non_root", f"mode={oct(st.st_mode & 0o777)}")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            return fh.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _fetch_hub_card(card_id: str) -> dict[str, Any]:
    from tools import spend_ledger

    return spend_ledger._fetch_hub_card(card_id)


def verify_grant_in_hub(
    grant: Grant,
    *,
    card_fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify the grant's card_id in Run Inbox hub: red, done, exit_code=0, approved_by=CEO,
    and card text contains the exact SHA-256 hex digest of the grant file."""
    fetch = card_fetcher or _fetch_hub_card
    try:
        rec = fetch(grant.card_id)
    except Exception as exc:
        raise GrantRefused("grant_hub_unverified", f"hub lookup failed for {grant.card_id}: {exc}") from exc
    if not isinstance(rec, dict) or str(rec.get("id") or "") != grant.card_id:
        raise GrantRefused("grant_hub_unverified", f"card {grant.card_id} not found")
    if str(rec.get("risk") or "").strip().lower() != "red":
        raise GrantRefused("grant_hub_unverified", f"card {grant.card_id} risk must be red")
    if str(rec.get("status") or "").strip().lower() != "done":
        raise GrantRefused("grant_hub_unverified", f"card {grant.card_id} status must be done")
    if rec.get("exit_code") != 0:
        raise GrantRefused("grant_hub_unverified", f"card {grant.card_id} exit_code must be 0")
    if str(rec.get("approved_by") or "").strip().upper() != "CEO":
        raise GrantRefused("grant_hub_unverified", f"card {grant.card_id} approved_by must be CEO")

    # Gather every human-visible text field on the card (never ignore fields JSON string).
    parts = [
        str(rec.get(k) or "")
        for k in ("command", "why", "what", "does", "impact", "expected", "note")
    ]
    raw_fields = rec.get("fields")
    if isinstance(raw_fields, dict):
        parts.extend(str(v) for v in raw_fields.values())
    elif isinstance(raw_fields, str):
        parts.append(raw_fields)
    combined = "\n".join(parts).lower()
    if grant.grant_sha256.lower() not in combined:
        raise GrantRefused(
            "grant_hub_sha_mismatch",
            f"card {grant.card_id} text does not contain grant sha256 {grant.grant_sha256}",
        )
    return rec


def load_grant(
    grant_path: Path = DEFAULT_GRANT_PATH,
    *,
    now: dt.datetime | None = None,
    require_root_owner: bool = True,
) -> Grant:
    """Load and validate the root-owned standing grant file. Fails closed on every defect."""
    raw = _open_plain_checked(
        grant_path,
        require_root=require_root_owner,
        forbid_group_world_write=True,
        missing_code="grant_missing",
    )
    # Canonical hash excludes the top-level `card_id:` line so card text can hold the hash
    # before the hub assigns card_id (breaks the circularity).
    grant_sha = wgrant.canonical_grant_sha256(raw)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GrantRefused("grant_unreadable", "invalid utf-8") from exc
    data = _parse_simple_yaml(text)
    if not isinstance(data, dict):
        raise GrantRefused("grant_invalid", "expected mapping")

    req_keys = {
        "card_id", "end_date",
        "flow_week1_daily_credits", "flow_daily_credits",
        "flow_week1_weekly_credits", "flow_weekly_credits",
        "flow_credit_per_shot",
        "bl_tts_daily_usd", "bl_tts_weekly_usd", "bl_tts_call_max_usd",
        "fal_min_balance_usd", "fal_balance_max_age_min",
        "drive_folders",
    }
    missing = req_keys - set(data)
    if missing:
        raise GrantRefused("grant_invalid", f"missing keys: {sorted(missing)}")
    allowed = req_keys | {"start_date", "flow_week1_end_date", "note"}
    extra = set(data) - allowed
    if extra:
        raise GrantRefused("grant_invalid", f"unexpected keys: {sorted(extra)}")

    card_id = str(data["card_id"] or "").strip()
    if not _CARD_ID_RE.fullmatch(card_id):
        raise GrantRefused("grant_invalid", f"bad card_id: {card_id!r}")

    end_d = _parse_iso_date(data["end_date"], "end_date")
    today = bkk_today(now)
    start_d = _parse_iso_date(data["start_date"], "start_date") if data.get("start_date") else end_d - dt.timedelta(days=30)
    fw1_end_d = _parse_iso_date(data["flow_week1_end_date"], "flow_week1_end_date") if data.get("flow_week1_end_date") else start_d + dt.timedelta(days=6)
    if end_d < start_d:
        raise GrantRefused("grant_invalid", "end_date before start_date")
    if fw1_end_d < start_d:
        raise GrantRefused("grant_invalid", "flow_week1_end_date before start_date")
    if today > end_d:
        raise GrantRefused("grant_expired", f"today={today.isoformat()} > end_date={end_d.isoformat()}")
    if today < start_d:
        raise GrantRefused("grant_not_started", f"today={today.isoformat()} < start_date={start_d.isoformat()}")

    def _pos_float(key: str, raw_val: Any = None) -> float:
        val = data[key] if raw_val is None else raw_val
        try:
            v = float(val)
        except (TypeError, ValueError) as exc:
            raise GrantRefused("grant_invalid", f"{key} must be numeric") from exc
        if v <= 0 or v != v:
            raise GrantRefused("grant_invalid", f"{key} must be > 0")
        return v

    raw_prices = data["flow_credit_per_shot"]
    if not isinstance(raw_prices, dict) or not raw_prices:
        raise GrantRefused("grant_invalid", "flow_credit_per_shot must be a non-empty mapping")
    prices: dict[str, float] = {}
    for pk, pv in raw_prices.items():
        prices[str(pk).strip()] = _pos_float(f"flow_credit_per_shot.{pk}", pv)

    raw_folders = data["drive_folders"]
    if not isinstance(raw_folders, dict) or len(raw_folders) != 2:
        raise GrantRefused("grant_invalid", "drive_folders must contain exactly 2 fixed folder IDs")
    folders: dict[str, str] = {}
    for slot, fid in raw_folders.items():
        sl = str(slot or "").strip()
        fs = str(fid or "").strip()
        if not _SLOT_RE.fullmatch(sl) or not _FOLDER_ID_RE.fullmatch(fs):
            raise GrantRefused("grant_invalid", f"bad drive_folders entry {sl!r}: {fs!r}")
        folders[sl] = fs
    if len(set(folders.values())) != 2:
        raise GrantRefused("grant_invalid", "drive_folders must map to 2 distinct Drive folder IDs")

    return Grant(
        card_id=card_id,
        grant_sha256=grant_sha,
        start_date=start_d,
        end_date=end_d,
        flow_week1_end_date=fw1_end_d,
        flow_week1_daily_credits=_pos_float("flow_week1_daily_credits"),
        flow_daily_credits=_pos_float("flow_daily_credits"),
        flow_week1_weekly_credits=_pos_float("flow_week1_weekly_credits"),
        flow_weekly_credits=_pos_float("flow_weekly_credits"),
        flow_credit_per_shot=prices,
        bl_tts_daily_usd=_pos_float("bl_tts_daily_usd"),
        bl_tts_weekly_usd=_pos_float("bl_tts_weekly_usd"),
        bl_tts_call_max_usd=_pos_float("bl_tts_call_max_usd"),
        fal_min_balance_usd=_pos_float("fal_min_balance_usd"),
        fal_balance_max_age_min=_pos_float("fal_balance_max_age_min"),
        drive_folders=folders,
        path=grant_path,
    )


def daily_cap_for_kind(grant: Grant, kind: str, *, now: dt.datetime | None = None) -> float:
    if kind == "flow_shoot":
        return grant.flow_week1_daily_credits if bkk_today(now) <= grant.flow_week1_end_date else grant.flow_daily_credits
    if kind == "bl_tts":
        return grant.bl_tts_daily_usd
    if kind == "drive_archive":
        return 0.0
    raise GrantRefused("invalid_kind", kind)


def weekly_cap_for_kind(grant: Grant, kind: str, *, now: dt.datetime | None = None) -> float:
    if kind == "flow_shoot":
        return grant.flow_week1_weekly_credits if bkk_today(now) <= grant.flow_week1_end_date else grant.flow_weekly_credits
    if kind == "bl_tts":
        return grant.bl_tts_weekly_usd
    if kind == "drive_archive":
        return 0.0
    raise GrantRefused("invalid_kind", kind)


def weekly_spent_for_kind(state: dict[str, Any], kind: str, *, now: dt.datetime | None = None) -> float:
    today = bkk_today(now)
    mon = today - dt.timedelta(days=today.weekday())
    sun = mon + dt.timedelta(days=6)
    total = 0.0
    for day_str, by_kind in (state.get("daily") or {}).items():
        if not isinstance(by_kind, dict):
            continue
        try:
            d = dt.date.fromisoformat(day_str)
        except ValueError:
            continue
        if mon <= d <= sun:
            b = by_kind.get(kind)
            if isinstance(b, dict):
                total += float(b.get("spent", 0.0))
    return round(total, 6)


def check_live_fal_balance(
    grant: Grant,
    *,
    snapshots_path: Path = DEFAULT_SPEND_SNAPSHOTS,
    now: dt.datetime | None = None,
) -> float:
    """Read latest live fal balance from spend_guard snapshots.jsonl; refuse if missing, stale, unreadable, or below floor."""
    cur_now = now or dt.datetime.now(dt.timezone.utc)
    if cur_now.tzinfo is None:
        cur_now = cur_now.replace(tzinfo=dt.timezone.utc)
    try:
        raw = _open_plain_checked(snapshots_path, missing_code="fal_balance_unreadable")
        lines = [ln.strip() for ln in raw.decode("utf-8").splitlines() if ln.strip()]
        if not lines:
            raise GrantRefused("fal_balance_unreadable", "snapshots.jsonl is empty")
        snap = json.loads(lines[-1])
        at_raw = str(snap.get("at") or "").strip()
        snap_at = dt.datetime.fromisoformat(at_raw.replace("Z", "+00:00"))
        if snap_at.tzinfo is None:
            snap_at = snap_at.replace(tzinfo=dt.timezone.utc)
        age_min = (cur_now.astimezone(dt.timezone.utc) - snap_at.astimezone(dt.timezone.utc)).total_seconds() / 60.0
        if age_min > grant.fal_balance_max_age_min:
            raise GrantRefused("fal_balance_unreadable", f"snapshot stale ({age_min:.1f}m > {grant.fal_balance_max_age_min:g}m)")
        fal = snap.get("fal")
        if not isinstance(fal, dict) or fal.get("ok") is not True:
            raise GrantRefused("fal_balance_unreadable", "fal.ok is not true")
        bal = float(fal["balance"])
        if bal != bal:
            raise GrantRefused("fal_balance_unreadable", "fal.balance is NaN")
    except GrantRefused:
        raise
    except Exception as exc:
        raise GrantRefused("fal_balance_unreadable", f"{type(exc).__name__}: {exc}") from exc
    if bal < grant.fal_min_balance_usd:
        raise GrantRefused("fal_balance_too_low", f"balance=${bal:.2f} < floor=${grant.fal_min_balance_usd:.2f}")
    return bal


def _expand_only_spec(only: str) -> set[int]:
    nums: set[int] = set()
    for part in only.split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            if hi < lo:
                raise GrantRefused("job_invalid", f"invalid --only range {part!r}")
            nums.update(range(lo, hi + 1))
        else:
            nums.add(int(part))
    return nums


def estimate_flow_credits(sheet_text: str, model: str, resolution: str, only: str | None, grant: Grant) -> tuple[int, float]:
    """Count selected shots in sheet.md and price via the grant YAML's flow_credit_per_shot table."""
    shots = [int(m.group(1)) for m in _SHOT_HDR_RE.finditer(sheet_text or "")]
    if not shots:
        raise GrantRefused("shot_count_unknown", "no '### SHOT <n>' headers found in sheet")
    if only:
        wanted = _expand_only_spec(only)
        selected = [s for s in shots if s in wanted]
    else:
        selected = shots
    if not selected:
        raise GrantRefused("shot_count_unknown", f"no shots matched --only {only!r}")
    key_exact = f"{model}|{resolution}"
    unit_price = grant.flow_credit_per_shot.get(key_exact)
    if unit_price is None:
        unit_price = grant.flow_credit_per_shot.get(model)
    if unit_price is None:
        raise GrantRefused("model_price_missing", f"no flow_credit_per_shot price for {key_exact!r}")
    return len(selected), round(len(selected) * unit_price, 6)


def _check_under_work(path_val: Any, what: str, *, work_root: Path = WORK_ROOT, must_exist_file: bool = False) -> Path:
    if not isinstance(path_val, str) or not os.path.isabs(path_val):
        raise GrantRefused("path_outside_work", f"{what} must be absolute")
    if ".." in Path(path_val).parts:
        raise GrantRefused("path_outside_work", f"{what} contains '..'")
    real_root = Path(os.path.realpath(work_root))
    real = Path(os.path.realpath(path_val))
    if real != real_root and real_root not in real.parents:
        raise GrantRefused("path_outside_work", f"{what}={path_val} outside {real_root}")
    if real == real_root:
        raise GrantRefused("path_outside_work", f"{what} cannot be work root itself")
    if os.path.islink(path_val):
        raise GrantRefused("path_symlink_refused", f"{what}={path_val}")
    if must_exist_file:
        _open_plain_checked(real, require_root=False, forbid_group_world_write=False, missing_code="input_missing")
    return real


def _verify_code_matches_origin_main(repo_root: Path = ROOT) -> None:
    """Compare every guarded file's bytes against origin/main:<rel> and ensure clean status.

    Intentionally does NOT require HEAD == origin/main, because Contabo's live checkout HEAD
    is a local merge commit while every guarded file matches origin/main byte-for-byte.
    """
    dirty = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain", "--", *GUARDED_FILES],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if dirty.returncode != 0:
        raise GrantRefused("code_hash_mismatch", f"git status failed: {dirty.stderr.strip()[:120]}")
    if dirty.stdout.strip():
        raise GrantRefused("code_hash_mismatch", f"guarded files dirty: {dirty.stdout.strip()[:120]}")
    for rel in GUARDED_FILES:
        local_path = repo_root / rel
        if not local_path.is_file():
            raise GrantRefused("code_hash_mismatch", f"missing guarded file {rel}")
        local_bytes = local_path.read_bytes()
        remote = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"origin/main:{rel}"],
            capture_output=True, timeout=15, check=False,
        )
        if remote.returncode != 0 or _sha256_bytes(local_bytes) != _sha256_bytes(remote.stdout):
            raise GrantRefused("code_hash_mismatch", f"hash mismatch on {rel}")


def _state_default() -> dict[str, Any]:
    return {
        "seen_hashes": {},
        "redo_counts": {},
        "daily": {},
        "cfo_sent_days": [],
        "global_alerts": {},  # day_str -> [reason_code, ...]
    }


def _load_state(state_file: Path) -> dict[str, Any]:
    if not state_file.exists():
        return _state_default()
    try:
        raw = _open_plain_checked(state_file, missing_code="state_missing")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not dict")
        base = _state_default()
        base.update(data)
        return base
    except Exception as exc:
        raise GrantRefused("state_unreadable", str(exc)) from exc


def _save_state(state_file: Path, state: dict[str, Any]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".grant-state-", dir=str(state_file.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, state_file)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _day_bucket(state: dict[str, Any], day_str: str, kind: str) -> dict[str, Any]:
    days = state.setdefault("daily", {})
    by_kind = days.setdefault(day_str, {})
    return by_kind.setdefault(kind, {
        "runs": 0,
        "spent": 0.0,
        "fails_streak": 0,
        "stopped": False,
        "stop_reason": "",
        "alerted": False,
    })


def _check_preflight_receipt_for_bl_tts(
    raw_job: dict[str, Any],
    inner_raw: dict[str, Any],
    call_hashes: list[str],
    *,
    receipt_override: str | Path | None = None,
    repo_root: Path = ROOT,
    channel: str = "black_liquidity",
) -> None:
    cfg_path = repo_root / "config" / "creative" / "script-preflight.yaml"
    enforced = script_preflight.is_enforced_in_cmo_grant(cfg_path)
    receipt_ref = receipt_override if receipt_override is not None else raw_job.get("preflight_receipt")
    if not receipt_ref:
        if enforced:
            raise GrantRefused("preflight_receipt_missing", "bl_tts requires preflight_receipt when enforce_in_cmo_grant=true")
        return

    rpath = Path(str(receipt_ref))
    expected_sha: str | None = None
    expected_script_path: Path | None = None
    if inner_raw.get("text_sha256"):
        expected_sha = str(inner_raw["text_sha256"]).strip().lower()
    elif inner_raw.get("script_path"):
        expected_script_path = Path(str(inner_raw["script_path"]))
    elif len(call_hashes) == 1:
        expected_sha = call_hashes[0]

    try:
        rec = script_preflight.verify_receipt(
            rpath,
            expected_channel=channel,
            expected_script_sha256=expected_sha,
            expected_script_path=expected_script_path,
        )
    except Exception as exc:
        raise GrantRefused("preflight_receipt_invalid", str(exc)) from exc

    if expected_sha is None and expected_script_path is None and len(call_hashes) > 1:
        rec_sha = str(rec.get("script_sha256") or "").strip().lower()
        if rec_sha not in {h.lower() for h in call_hashes}:
            raise GrantRefused("preflight_receipt_invalid", "preflight receipt script_sha256 does not match any bl_tts call text_file")


def validate_and_build_job(
    raw_job: dict[str, Any],
    grant: Grant,
    state: dict[str, Any],
    *,
    now: dt.datetime | None = None,
    work_root: Path = WORK_ROOT,
    repo_root: Path = ROOT,
    python_bin: str = sys.executable,
    preflight_receipt: str | Path | None = None,
) -> CheckedJob:
    """Validate one job strictly against the grant & allowlists, then build argv from scratch."""
    if not isinstance(raw_job, dict):
        raise GrantRefused("job_invalid", "job must be a JSON object")

    forbidden = _FORBIDDEN_JOB_KEYS & set(raw_job)
    if forbidden:
        raise GrantRefused("forbidden_job_field", f"disallowed fields: {sorted(forbidden)}")

    kind = str(raw_job.get("kind") or "").strip()
    if kind not in ALLOWED_KINDS:
        raise GrantRefused("invalid_kind", f"kind={kind!r} not in {ALLOWED_KINDS}")

    allowed = _JOB_ALLOWED_KEYS[kind]
    extra = set(raw_job) - allowed
    if extra:
        raise GrantRefused("job_invalid", f"unexpected fields for {kind}: {sorted(extra)}")

    job_id = str(raw_job.get("job_id") or "").strip()
    if not _NAME_RE.fullmatch(job_id):
        raise GrantRefused("job_invalid", f"bad job_id: {job_id!r}")

    redo_of = raw_job.get("redo_of")
    redo_counts = state.get("redo_counts") or {}
    if redo_of is not None:
        redo_of = str(redo_of).strip()
        if not _NAME_RE.fullmatch(redo_of):
            raise GrantRefused("job_invalid", f"bad redo_of: {redo_of!r}")
        if int(redo_counts.get(redo_of, 0)) >= 2:
            raise GrantRefused("third_redo_requires_card", f"{redo_of} already attempted >=2 times")
    # Also count on job_id itself so reusing job_id with new content cannot bypass the 3rd-redo rule.
    if int(redo_counts.get(job_id, 0)) >= 2:
        raise GrantRefused("third_redo_requires_card", f"{job_id} already attempted >=2 times")

    day_str = bkk_today(now).isoformat()
    bucket = _day_bucket(state, day_str, kind)
    if bucket.get("stopped"):
        raise GrantRefused("kind_stopped_today", f"{kind} stopped today: {bucket.get('stop_reason')}")

    who = str(raw_job.get("who") or "cmo-daily-grant").strip()
    if not _WHO_RE.fullmatch(who):
        raise GrantRefused("job_invalid", f"bad who: {who!r}")

    daily_cap = daily_cap_for_kind(grant, kind, now=now)
    remaining_today = max(0.0, daily_cap - float(bucket.get("spent", 0.0)))
    weekly_cap = weekly_cap_for_kind(grant, kind, now=now)
    remaining_week = max(0.0, weekly_cap - weekly_spent_for_kind(state, kind, now=now))

    if kind == "flow_shoot":
        sheet = _check_under_work(raw_job.get("sheet"), "sheet", work_root=work_root, must_exist_file=True)
        ledger = _check_under_work(raw_job.get("ledger"), "ledger", work_root=work_root, must_exist_file=True)
        dest = _check_under_work(raw_job.get("dest"), "dest", work_root=work_root, must_exist_file=False)
        model = str(raw_job.get("model") or "Omni 1.1 Flash")
        if model not in FLOW_MODELS:
            raise GrantRefused("model_not_allowed", f"model={model!r} not in {FLOW_MODELS}")
        resolution = str(raw_job.get("resolution") or "720p")
        if resolution not in FLOW_RESOLUTIONS:
            raise GrantRefused("job_invalid", f"bad resolution={resolution!r}")
        aspect = str(raw_job.get("aspect") or "9:16")
        if aspect not in FLOW_ASPECTS:
            raise GrantRefused("job_invalid", f"bad aspect={aspect!r}")
        flow_kind = str(raw_job.get("flow_kind") or "production")
        if flow_kind not in FLOW_KINDS:
            raise GrantRefused("job_invalid", f"bad flow_kind={flow_kind!r}")
        only = raw_job.get("only")
        if only is not None:
            only = str(only).strip()
            if not _ONLY_RE.fullmatch(only):
                raise GrantRefused("job_invalid", f"bad only={only!r}")
        for mk in ("channel", "purpose", "task"):
            mv = str(raw_job.get(mk) or "").strip()
            if not _TEXT_META_RE.fullmatch(mv):
                raise GrantRefused("job_invalid", f"bad {mk}={mv!r}")

        sheet_bytes = _open_plain_checked(sheet, missing_code="input_missing")
        sheet_sha = _sha256_bytes(sheet_bytes)
        fields = {
            "sheet": str(sheet), "sheet_sha256": sheet_sha, "ledger": str(ledger), "dest": str(dest),
            "model": model, "resolution": resolution, "aspect": aspect, "only": only,
            "channel": str(raw_job["channel"]).strip(), "purpose": str(raw_job["purpose"]).strip(),
            "task": str(raw_job["task"]).strip(), "flow_kind": flow_kind, "who": who,
        }
        canon = json.dumps({"kind": kind, "fields": fields}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        chash = _sha256_bytes(canon)
        if chash in (state.get("seen_hashes") or {}):
            raise GrantRefused("duplicate_job", f"content_hash={chash[:12]} already processed")

        # Reserve ONLY the estimate for the chosen shots (never the whole day's remainder).
        _shot_n, est_credits = estimate_flow_credits(sheet_bytes.decode("utf-8"), model, resolution, only, grant)
        if est_credits > remaining_today + 1e-9:
            raise GrantRefused("daily_cap_exceeded", f"flow_shoot need {est_credits:g} > remaining {remaining_today:g} of {daily_cap:g}")
        if est_credits > remaining_week + 1e-9:
            raise GrantRefused("weekly_cap_exceeded", f"flow_shoot need {est_credits:g} > week remaining {remaining_week:g} of {weekly_cap:g}")

        reserve_amount = est_credits
        argv = [
            python_bin, str(repo_root / "tools" / "flow_shoot_card.py"),
            "--max-credits", f"{reserve_amount:g}",
            "--sheet", str(sheet), "--ledger", str(ledger), "--dest", str(dest),
            "--model", model, "--resolution", resolution, "--aspect", aspect,
            "--channel", str(raw_job["channel"]).strip(),
            "--purpose", str(raw_job["purpose"]).strip(),
            "--task", str(raw_job["task"]).strip(),
            "--kind", flow_kind, "--who", who,
        ]
        if only:
            argv += ["--only", only]
        unit, provider = "flow_credits", "google-flow"

    elif kind == "bl_tts":
        job_file = _check_under_work(raw_job.get("job_file"), "job_file", work_root=work_root, must_exist_file=True)
        try:
            inner_raw = json.loads(_open_plain_checked(job_file, missing_code="input_missing").decode("utf-8"))
        except Exception as exc:
            raise GrantRefused("job_invalid", f"bad bl_tts job_file json: {exc}") from exc
        if not isinstance(inner_raw, dict):
            raise GrantRefused("job_invalid", "bl_tts job_file must hold a JSON object")
        model = str(inner_raw.get("model") or "")
        if model not in fal_tts.PRICES:
            raise GrantRefused("model_not_allowed", f"model={model!r} not in {sorted(fal_tts.PRICES)}")
        _check_under_work(inner_raw.get("out_dir"), "out_dir", work_root=work_root, must_exist_file=False)
        calls = inner_raw.get("calls")
        if not isinstance(calls, list) or not 1 <= len(calls) <= fal_tts.MAX_CALLS:
            raise GrantRefused("job_invalid", "bl_tts calls invalid")
        est_usd = 0.0
        call_hashes: list[str] = []
        price = fal_tts.PRICES[model]
        for idx, c in enumerate(calls, 1):
            if not isinstance(c, dict):
                raise GrantRefused("job_invalid", f"call {idx} must be an object")
            tf = _check_under_work(c.get("text_file"), f"call {idx} text_file", work_root=work_root, must_exist_file=True)
            txt_bytes = _open_plain_checked(tf, missing_code="input_missing")
            txt = txt_bytes.decode("utf-8").strip()
            if not 1 <= len(txt) <= fal_tts.MAX_CHARS:
                raise GrantRefused("job_invalid", f"call {idx} text length out of range")
            chars = len(txt) + len(str(c.get("style_instructions") or "").strip())
            call_cost = chars * price
            if call_cost > grant.bl_tts_call_max_usd + 1e-9:
                raise GrantRefused("fal_call_cap_exceeded", f"call {idx} est=${call_cost:.4f} > call_cap=${grant.bl_tts_call_max_usd:.2f}")
            est_usd += call_cost
            call_hashes.append(_sha256_bytes(txt_bytes))
            if "reference_audio" in c:
                _check_under_work(c.get("reference_audio"), f"call {idx} reference_audio", work_root=work_root, must_exist_file=True)
        if "reference_audio" in inner_raw:
            _check_under_work(inner_raw.get("reference_audio"), "reference_audio", work_root=work_root, must_exist_file=True)

        ch_name = str(raw_job.get("channel") or "black_liquidity").strip()
        _check_preflight_receipt_for_bl_tts(
            raw_job,
            inner_raw,
            call_hashes,
            receipt_override=preflight_receipt,
            repo_root=repo_root,
            channel=ch_name,
        )
        fields = {
            "job_file": str(job_file), "model": model, "call_hashes": call_hashes,
            "channel": ch_name,
            "purpose": str(raw_job.get("purpose") or "bl_tts").strip(),
            "who": who,
        }
        canon = json.dumps({"kind": kind, "fields": fields}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        chash = _sha256_bytes(canon)
        if chash in (state.get("seen_hashes") or {}):
            raise GrantRefused("duplicate_job", f"content_hash={chash[:12]} already processed")

        est_usd = math.ceil(round(est_usd, 8) * 10000) / 10000
        if est_usd <= 0:
            raise GrantRefused("job_invalid", "bl_tts estimated cost is 0")
        if est_usd > remaining_today + 1e-9:
            raise GrantRefused("daily_cap_exceeded", f"bl_tts need ${est_usd:.4f} > remaining ${remaining_today:.4f} of ${daily_cap:.2f}")
        if est_usd > remaining_week + 1e-9:
            raise GrantRefused("weekly_cap_exceeded", f"bl_tts need ${est_usd:.4f} > week remaining ${remaining_week:.4f} of ${weekly_cap:.2f}")
        reserve_amount = est_usd
        argv = [
            python_bin, str(repo_root / "tools" / "fal_tts.py"),
            "--job", str(job_file),
            "--max-usd", f"{reserve_amount:.4f}",
        ]
        unit, provider = "usd", "fal"

    else:  # drive_archive
        src_file = _check_under_work(raw_job.get("file"), "file", work_root=work_root, must_exist_file=True)
        # Refuse customer care files explicitly (MoonieXCare).
        care_root = Path(os.path.realpath(work_root / "MoonieXCare"))
        if src_file == care_root or care_root in src_file.parents:
            raise GrantRefused("customer_path_refused", f"cannot archive customer file: {src_file}")
        if src_file.suffix.lower() not in ALLOWED_DRIVE_EXTS:
            raise GrantRefused("extension_not_allowed", f"suffix={src_file.suffix.lower()!r} not in {sorted(ALLOWED_DRIVE_EXTS)}")
        slot = str(raw_job.get("folder_slot") or "").strip()
        if slot not in grant.drive_folders:
            raise GrantRefused("folder_not_allowed", f"folder_slot={slot!r} not in {sorted(grant.drive_folders)}")
        target_name = str(raw_job.get("target_name") or src_file.name).strip()
        if not _NAME_RE.fullmatch(target_name) or Path(target_name).name != target_name:
            raise GrantRefused("job_invalid", f"bad target_name: {target_name!r}")
        if Path(target_name).suffix.lower() not in ALLOWED_DRIVE_EXTS:
            raise GrantRefused("extension_not_allowed", f"target_name suffix not allowed: {target_name!r}")
        file_md5 = cdf.file_md5(src_file)
        reserve_amount = 0.0
        argv = []
        fields = {
            "file": str(src_file), "md5": file_md5, "folder_slot": slot,
            "folder_id": grant.drive_folders[slot], "target_name": target_name, "who": who,
        }
        canon = json.dumps({"kind": kind, "fields": fields}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        chash = _sha256_bytes(canon)
        if chash in (state.get("seen_hashes") or {}):
            raise GrantRefused("duplicate_job", f"content_hash={chash[:12]} already processed")
        unit, provider = None, None

    return CheckedJob(
        kind=kind, job_id=job_id, redo_of=redo_of, content_hash=chash, fields=fields,
        unit=unit, provider=provider, reserve_amount=reserve_amount, argv=argv,
    )


def _archive_to_drive(job: CheckedJob, *, drive: Any = None) -> dict[str, Any]:
    """Upload to one of the grant's two fixed folder IDs with md5 read-back by id and _vN clash."""
    ops = drive if drive is not None else cdf.RestDriveOps()
    src = Path(job.fields["file"])
    folder_id = job.fields["folder_id"]
    base_name = job.fields["target_name"]
    local_md5 = cdf.file_md5(src)
    existing = ops.list_children(folder_id)
    target_name, match = cdf._pick_target_name(base_name, local_md5, existing)
    if match is not None:
        return {"ok": True, "status": "skipped_same_md5", "file_id": str(match.get("id") or ""), "name": target_name, "md5": local_md5}
    meta = ops.upload_file(src, target_name, folder_id)
    file_id = str(meta.get("id") or "")
    if not file_id:
        return {"ok": False, "status": "error_no_file_id", "name": target_name}
    read_back = ops.get_file_meta(file_id)
    remote_md5 = str(read_back.get("md5Checksum") or "").lower()
    if remote_md5 != local_md5.lower():
        broken = target_name if target_name.startswith("BROKEN-") else f"BROKEN-{target_name}"
        ops.rename_file(file_id, broken)
        return {"ok": False, "status": "broken_md5_mismatch", "file_id": file_id, "renamed_to": broken}
    return {"ok": True, "status": "uploaded_verified", "file_id": file_id, "name": target_name, "md5": remote_md5}


def _parse_actual_cost(kind: str, output: str) -> float | None:
    pat = _FLOW_SPENT_RE if kind == "flow_shoot" else _FAL_SPENT_RE
    m = pat.search(output or "")
    if not m:
        return None
    try:
        val = float(m.group(1))
        return val if val >= 0 else None
    except ValueError:
        return None


def _build_notify_cmd(recipient: str, subject: str, body: str, *, kind: str = "blocker", prio: str = "urgent", sender: str = "cto") -> list[str]:
    return [
        "bash", str(ROOT / "scripts" / "hub" / "org-python.sh"), "-m", "tools.send_to_cxo",
        "--from", sender, "--kind", kind, "--prio", prio, "--subject", subject, recipient, body,
    ]


def _default_notify(recipient: str, subject: str, body: str) -> bool:
    env = {**os.environ, "CXO_ROLE": "cto", "CXO_SESSION_ID": "cmo-daily-grant"}
    proc = subprocess.run(
        _build_notify_cmd(recipient, subject, body, kind="blocker", prio="urgent", sender="cto"),
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    if proc.returncode != 0:
        print(f"ALERT DELIVERY FAILED to {recipient} (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:200]}", file=sys.stderr)
        return False
    return True


def _default_cfo_notify(recipient: str, subject: str, body: str) -> bool:
    env = {**os.environ, "CXO_ROLE": "cto", "CXO_SESSION_ID": "cmo-daily-grant"}
    proc = subprocess.run(
        _build_notify_cmd(recipient, subject, body, kind="fyi", prio="normal", sender="cto"),
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    if proc.returncode != 0:
        print(f"CFO DIGEST FAILED (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:200]}", file=sys.stderr)
        return False
    return True


def _default_cmd_runner(argv: list[str], child_env: dict[str, str]) -> tuple[int, str]:
    """Run child in its own process group so timeout kills the entire subtree (never orphaned)."""
    proc = subprocess.Popen(
        argv,
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=CHILD_TIMEOUT_S)
        return proc.returncode, (stdout or "") + "\n" + (stderr or "")
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
        raise


def _trip_breaker(
    bucket: dict[str, Any],
    kind: str,
    reason: str,
    day_str: str,
    notify: Callable[[str, str, str], Any],
) -> bool:
    """Stop kind for the Bangkok day; returns True iff all alerts delivered (or already sent)."""
    bucket["stopped"] = True
    bucket["stop_reason"] = reason
    if bucket.get("alerted"):
        return True
    subj = f"CMO daily grant STOPPED: {kind} ({day_str})"
    body = f"Auto-stopped {kind} for Bangkok day {day_str}. Reason: {reason}. Manual check required."
    all_ok = True
    for role in ("cmo", "cto"):
        res = notify(role, subj, body)
        if res is False:
            all_ok = False
    if all_ok:
        bucket["alerted"] = True
    return all_ok


def execute_job(
    raw_job: dict[str, Any],
    *,
    grant_path: Path = DEFAULT_GRANT_PATH,
    state_dir: Path = DEFAULT_STATE_DIR,
    work_root: Path = WORK_ROOT,
    repo_root: Path = ROOT,
    now: dt.datetime | None = None,
    require_root_owner: bool = True,
    dry_run: bool = False,
    code_verifier: Callable[[Path], None] | None = _verify_code_matches_origin_main,
    card_fetcher: Callable[[str], dict[str, Any]] | None = None,
    skip_hub_verify: bool = False,
    cmd_runner: Callable[..., tuple[int, str]] | None = None,
    drive: Any = None,
    snapshots_path: Path = DEFAULT_SPEND_SNAPSHOTS,
    notify: Callable[[str, str, str], Any] = _default_notify,
    preflight_receipt: str | Path | None = None,
) -> dict[str, Any]:
    """Check grant, hub card SHA-256, code hashes, job allowlist, caps, duplicate hash, and run (or refuse).

    One run = one hub spend-ledger row: the child (flow_shoot_card.py / fal_tts.py) owns
    PipeSpendReservation; this parent receives RUN_CARD_ID + ORG_PH_LANE in child_env and
    enforces only the grant's daily & weekly caps (charging full reservation BEFORE start).
    """
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_file = state_dir / "runner.lock"
    state_file = state_dir / "state.json"

    with lock_file.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            grant = load_grant(grant_path, now=now, require_root_owner=require_root_owner)
            if not skip_hub_verify:
                verify_grant_in_hub(grant, card_fetcher=card_fetcher)
            if code_verifier is not None:
                code_verifier(repo_root)
            state = _load_state(state_file)
            job = validate_and_build_job(
                raw_job, grant, state, now=now, work_root=work_root, repo_root=repo_root,
                preflight_receipt=preflight_receipt,
            )
            if job.kind == "bl_tts":
                check_live_fal_balance(grant, snapshots_path=snapshots_path, now=now)
            day_str = bkk_today(now).isoformat()
            bucket = _day_bucket(state, day_str, job.kind)

            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "kind": job.kind,
                    "job_id": job.job_id,
                    "content_hash": job.content_hash,
                    "reserve_amount": job.reserve_amount,
                    "argv": job.argv,
                }

            # Charge FULL reservation BEFORE start so a crash or kill cannot forget the spend.
            root_id = job.redo_of or job.job_id
            state["redo_counts"][root_id] = int(state["redo_counts"].get(root_id, 0)) + 1
            if root_id != job.job_id:
                state["redo_counts"][job.job_id] = int(state["redo_counts"].get(job.job_id, 0)) + 1
            bucket["runs"] = int(bucket.get("runs", 0)) + 1
            bucket["spent"] = round(float(bucket.get("spent", 0.0)) + job.reserve_amount, 6)
            state["seen_hashes"][job.content_hash] = {
                "job_id": job.job_id, "kind": job.kind, "day": day_str, "status": "started",
                "reserved": job.reserve_amount, "spent": job.reserve_amount,
                "at": (now or dt.datetime.now(dt.timezone.utc)).isoformat(),
            }
            _save_state(state_file, state)

            timed_out = False
            if job.kind == "drive_archive":
                res = _archive_to_drive(job, drive=drive)
                ok = bool(res.get("ok"))
                actual_cost = 0.0
                out_text = json.dumps(res, ensure_ascii=False)
                rc = 0 if ok else 1
            else:
                child_env = {**os.environ, "RUN_CARD_ID": grant.card_id, "ORG_PH_LANE": "cmo", "CXO_ROLE": "cmo"}
                runner = cmd_runner or _default_cmd_runner
                try:
                    rc, out_text = runner([*job.argv], child_env)
                except subprocess.TimeoutExpired as exc:
                    timed_out = True
                    rc = 124
                    out_text = f"timeout after {CHILD_TIMEOUT_S}s: {exc}"
                parsed = _parse_actual_cost(job.kind, out_text)
                # Unknown cost (crash/timeout/missing SUMMARY) keeps the FULL reservation charged.
                actual_cost = job.reserve_amount if (timed_out or parsed is None) else parsed
                ok = (rc == 0)

            # Reconcile daily spent from pre-charged reservation to actual_cost.
            bucket["spent"] = round(max(0.0, float(bucket.get("spent", 0.0)) + (actual_cost - job.reserve_amount)), 6)
            clip_ids = sorted(set(_CLIP_ID_RE.findall(out_text or ""))) if job.kind == "flow_shoot" else []
            state["seen_hashes"][job.content_hash]["status"] = "ok" if ok else "failed"
            state["seen_hashes"][job.content_hash]["spent"] = actual_cost
            if clip_ids:
                state["seen_hashes"][job.content_hash]["clip_ids"] = clip_ids

            alert_ok = True
            if timed_out:
                # First timeout immediately trips breaker so no second shoot starts on the same tab.
                alert_ok = _trip_breaker(bucket, job.kind, "child_timeout", day_str, notify)
            elif job.unit and actual_cost > job.reserve_amount + 1e-9:
                alert_ok = _trip_breaker(bucket, job.kind, f"over_reservation ({actual_cost:g} > {job.reserve_amount:g})", day_str, notify)
            elif _LOGIN_CAPTCHA_RE.search(out_text or ""):
                alert_ok = _trip_breaker(bucket, job.kind, "login_or_captcha_detected", day_str, notify)
            elif not ok:
                bucket["fails_streak"] = int(bucket.get("fails_streak", 0)) + 1
                if bucket["fails_streak"] >= 2:
                    alert_ok = _trip_breaker(bucket, job.kind, "two_failures_in_a_row", day_str, notify)
            else:
                bucket["fails_streak"] = 0

            _save_state(state_file, state)
            return {
                "ok": ok and alert_ok,
                "kind": job.kind,
                "job_id": job.job_id,
                "content_hash": job.content_hash,
                "rc": rc,
                "reserved": job.reserve_amount,
                "spent": actual_cost,
                "timed_out": timed_out,
                "clip_ids": clip_ids,
                "stopped_today": bool(bucket.get("stopped")),
                "stop_reason": bucket.get("stop_reason") or "",
                "alert_delivered": alert_ok,
            }
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def format_cfo_daily_line(grant: Grant, state: dict[str, Any], *, now: dt.datetime | None = None) -> str:
    day_str = bkk_today(now).isoformat()
    parts: list[str] = []
    for kind in ALLOWED_KINDS:
        b = _day_bucket(state, day_str, kind)
        cap = daily_cap_for_kind(grant, kind, now=now)
        spent = float(b.get("spent", 0.0))
        rem = max(0.0, cap - spent)
        st = f" STOPPED({b['stop_reason']})" if b.get("stopped") else ""
        if kind == "flow_shoot":
            parts.append(f"flow={b['runs']}runs {spent:g}/{cap:g}cr (left {rem:g}){st}")
        elif kind == "bl_tts":
            parts.append(f"bl_tts={b['runs']}runs ${spent:.2f}/${cap:.2f} (left ${rem:.2f}){st}")
        else:
            parts.append(f"drive={b['runs']}runs $0{st}")
    return f"CMO grant {day_str} ({grant.card_id}): " + " | ".join(parts)


def maybe_send_cfo_daily(
    *,
    grant_path: Path = DEFAULT_GRANT_PATH,
    state_dir: Path = DEFAULT_STATE_DIR,
    now: dt.datetime | None = None,
    require_root_owner: bool = True,
    cfo_notify: Callable[[str, str, str], Any] = _default_cfo_notify,
) -> str | None:
    """Take runner.lock only for load/check and reload/save — NEVER hold it during network send."""
    grant = load_grant(grant_path, now=now, require_root_owner=require_root_owner)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_file = state_dir / "runner.lock"
    state_file = state_dir / "state.json"
    day_str = bkk_today(now).isoformat()

    with lock_file.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            state = _load_state(state_file)
            if day_str in (state.get("cfo_sent_days") or []):
                return None
            line = format_cfo_daily_line(grant, state, now=now)
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)

    # Send WITHOUT holding runner.lock so concurrent 5-minute runner ticks never block or lose state.
    if cfo_notify("cfo", f"CMO daily grant {day_str}", line) is False:
        raise RuntimeError("CFO daily digest delivery failed")

    with lock_file.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            fresh = _load_state(state_file)
            sent = fresh.setdefault("cfo_sent_days", [])
            if day_str not in sent:
                sent.append(day_str)
            _save_state(state_file, fresh)
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
    return line


def _record_global_alert(state_dir: Path, day_str: str, reason: str, detail: str, notify: Callable[[str, str, str], Any]) -> bool:
    """Send 1 alert per Bangkok day per global failure reason without touching any queued job."""
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_file = state_dir / "runner.lock"
    state_file = state_dir / "state.json"
    should_send = False
    with lock_file.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            state = _load_state(state_file)
            ga = state.setdefault("global_alerts", {})
            seen = ga.setdefault(day_str, [])
            if reason not in seen:
                should_send = True
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
    if not should_send:
        return True
    subj = f"CMO daily grant PAUSED: {reason} ({day_str})"
    body = f"Queue left untouched for Bangkok day {day_str}. Global check failed: {reason}: {detail}"
    ok = True
    for role in ("cmo", "cto"):
        if notify(role, subj, body) is False:
            ok = False
    if ok:
        with lock_file.open("a+", encoding="utf-8") as lfh:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
            try:
                fresh = _load_state(state_file)
                seen = fresh.setdefault("global_alerts", {}).setdefault(day_str, [])
                if reason not in seen:
                    seen.append(reason)
                _save_state(state_file, fresh)
            finally:
                fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
    return ok


def process_queue(
    *,
    queue_dir: Path = DEFAULT_QUEUE_DIR,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    refused_dir: Path = DEFAULT_REFUSED_DIR,
    grant_path: Path = DEFAULT_GRANT_PATH,
    state_dir: Path = DEFAULT_STATE_DIR,
    dry_run: bool = False,
    **exec_kwargs: Any,
) -> dict[str, Any]:
    """Process queued *.json jobs safely:
      - Check global preconditions ONCE before loop (missing grant, hub down, code hash mismatch):
        on failure leave ALL jobs in queue/, exit non-zero, and send 1 alert/day/reason.
      - Run at most ONE paid job (flow_shoot or bl_tts) per start; drive_archive may follow it.
      - Transient per-job refusals (caps, kind stopped, fal balance) stay in queue/.
      - Only faults of the job itself move to refused/; CMO gets ONE letter per run listing them.
    """
    if not queue_dir.is_dir():
        return {"ok": True, "processed": 0, "ran": 0, "deferred": 0, "refused": 0, "alert_failed": False}
    queued_files = sorted(queue_dir.glob("*.json"))
    if not queued_files:
        return {"ok": True, "processed": 0, "ran": 0, "deferred": 0, "refused": 0, "alert_failed": False}

    now = exec_kwargs.get("now")
    day_str = bkk_today(now).isoformat()
    notify = exec_kwargs.get("notify", _default_notify)
    req_root = exec_kwargs.get("require_root_owner", True)
    skip_hub = exec_kwargs.get("skip_hub_verify", False)
    card_fetcher = exec_kwargs.get("card_fetcher")
    code_verifier = exec_kwargs.get("code_verifier", _verify_code_matches_origin_main)
    repo_root = exec_kwargs.get("repo_root", ROOT)

    # Global preconditions ONCE before touching any job file.
    try:
        grant = load_grant(grant_path, now=now, require_root_owner=req_root)
        if not skip_hub:
            verify_grant_in_hub(grant, card_fetcher=card_fetcher)
        if code_verifier is not None:
            code_verifier(repo_root)
    except Exception as exc:  # noqa: BLE001 — never drain queue on a global fault
        code = exc.code if isinstance(exc, GrantRefused) else type(exc).__name__
        detail = exc.detail if isinstance(exc, GrantRefused) else str(exc)
        alert_ok = True if dry_run else _record_global_alert(state_dir, day_str, code, detail, notify)
        return {
            "ok": False, "global_error": code, "detail": detail,
            "processed": 0, "ran": 0, "deferred": len(queued_files), "refused": 0,
            "alert_failed": not alert_ok,
        }

    ran = deferred = refused = 0
    paid_ran = False
    alert_failed = False
    refused_items: list[tuple[str, str]] = []

    for jf in queued_files:
        try:
            raw = json.loads(_open_plain_checked(jf, missing_code="job_missing").decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 — broken JSON moves to refused/, never blocks queue
            refused += 1
            code = exc.code if isinstance(exc, GrantRefused) else type(exc).__name__
            detail = exc.detail if isinstance(exc, GrantRefused) else str(exc)
            refused_items.append((jf.name, code))
            if not dry_run:
                refused_dir.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(jf, refused_dir / jf.name)
                except OSError:
                    pass
                (refused_dir / f"{jf.stem}.refused.json").write_text(
                    json.dumps({"ok": False, "code": code, "detail": detail}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            continue

        job_kind = str(raw.get("kind") or "").strip() if isinstance(raw, dict) else ""
        if paid_ran and job_kind in _PAID_KINDS:
            deferred += 1
            continue

        try:
            res = execute_job(raw, grant_path=grant_path, state_dir=state_dir, dry_run=dry_run, **exec_kwargs)
            ran += 1
            if job_kind in _PAID_KINDS:
                paid_ran = True
            if res.get("alert_delivered") is False:
                alert_failed = True
            if not dry_run:
                archive_dir.mkdir(parents=True, exist_ok=True)
                os.replace(jf, archive_dir / jf.name)
                (archive_dir / f"{jf.stem}.result.json").write_text(
                    json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
        except GrantRefused as exc:
            if exc.code in _TRANSIENT_REFUSAL_CODES:
                deferred += 1
                print(f"DEFERRED {jf.name}: {exc.code}: {exc.detail}", flush=True)
                continue
            refused += 1
            refused_items.append((jf.name, exc.code))
            print(f"REFUSED {jf.name}: {exc}", flush=True)
            if not dry_run:
                refused_dir.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(jf, refused_dir / jf.name)
                except OSError:
                    pass
                (refused_dir / f"{jf.stem}.refused.json").write_text(
                    json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
        except Exception as exc:  # noqa: BLE001 — isolate unexpected job fault, continue loop
            refused += 1
            code = type(exc).__name__
            detail = str(exc)
            refused_items.append((jf.name, code))
            if not dry_run:
                refused_dir.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(jf, refused_dir / jf.name)
                except OSError:
                    pass
                (refused_dir / f"{jf.stem}.refused.json").write_text(
                    json.dumps({"ok": False, "code": code, "detail": detail}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )

    if refused_items and not dry_run:
        listing = ", ".join(f"{name} ({code})" for name, code in refused_items)
        if notify("cmo", f"CMO daily grant refused {len(refused_items)} job(s)", f"Refused jobs: {listing}") is False:
            alert_failed = True

    return {
        "ok": refused == 0 and not alert_failed,
        "processed": ran + refused,
        "ran": ran,
        "deferred": deferred,
        "refused": refused,
        "refused_items": [{"file": n, "code": c} for n, c in refused_items],
        "alert_failed": alert_failed,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--grant", type=Path, default=DEFAULT_GRANT_PATH)
    ap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    ap.add_argument("--queue-dir", type=Path, default=DEFAULT_QUEUE_DIR)
    ap.add_argument("--preflight-receipt", type=Path, default=None, help="Optional signed script_preflight.py receipt for bl_tts")
    ap.add_argument("--dry-run", action="store_true")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--job", type=Path, help="Run or dry-run one job JSON file")
    mode.add_argument("--process-queue", action="store_true", help="Process queued *.json jobs")
    mode.add_argument("--cfo-report", action="store_true", help="Send the daily 1-line CFO digest")
    args = ap.parse_args(argv)

    try:
        if args.job:
            raw = json.loads(_open_plain_checked(args.job, missing_code="job_missing").decode("utf-8"))
            res = execute_job(
                raw, grant_path=args.grant, state_dir=args.state_dir,
                dry_run=args.dry_run, preflight_receipt=args.preflight_receipt,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        if args.process_queue:
            res = process_queue(
                queue_dir=args.queue_dir, grant_path=args.grant,
                state_dir=args.state_dir, dry_run=args.dry_run,
                preflight_receipt=args.preflight_receipt,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        if args.cfo_report:
            line = maybe_send_cfo_daily(grant_path=args.grant, state_dir=args.state_dir)
            print(line or "already sent today")
            return 0
    except GrantRefused as exc:
        print(json.dumps({"ok": False, "code": exc.code, "detail": exc.detail}, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({"ok": False, "code": type(exc).__name__, "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
