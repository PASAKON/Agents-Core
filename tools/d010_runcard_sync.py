#!/usr/bin/env python3
"""One-way read-only D010 Phase 1A RunCard projection publisher (Q-20270102-1308-599b).

Reads ONLY allow-listed rows from ``console.db?mode=ro`` (`PRAGMA query_only = ON`),
passes them through ``lib.d010_runcard_projection`` (hard exclusions + PII gate),
and writes ``RC_<card_id>.md`` + ``RC_INDEX.md`` either to ``--dry-run-dir`` or to
owner-only Google Drive ``MoonieX-Advisor-Bridge/to_advisor/runcards/``.

Hard guarantees:
- Zero writes to Console DB (enforced by URI ``?mode=ro`` and ``PRAGMA query_only = ON``).
- Zero inbound draft write-back, zero public routes, zero execution authority.
- Kill-switch (``/etc/org-flags/d010-enabled``): missing or non-truthy exits 0 with 0 DB/Drive calls.
- Fail-closed Drive privacy: verifies ``owner_only`` + ``shared is False`` on parent,
  child ``runcards`` folder, and every uploaded/updated file.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import stat
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.d010_runcard_projection import (  # noqa: E402
    ALLOWED_HOST_STATE_ROOTS,
    ALLOWED_SCRATCH_ROOTS,
    FRESHNESS_TTL_S,
    adapt_console_sqlite_row,
    parse_iso_ms,
    project_card,
    render_runcard_index_markdown,
    scan_pii_or_secret,
    validate_scratch_out_dir,
)

DEFAULT_CONSOLE_DB = Path("/opt/MoonieXHQ/Projects/MoonieX/Console/data/console.db")
DEFAULT_FLAG_FILE = Path("/etc/org-flags/d010-enabled")
DEFAULT_ALLOWLIST_FILE = Path("/etc/org-flags/d010-allowed-cards.yaml")
DEFAULT_STATE_DIR = Path("/var/lib/org-advisor-bridge/d010")
DEFAULT_TO_ADVISOR_FOLDER_ID = os.environ.get("ADVISOR_TO_ADVISOR_FOLDER_ID", "1DT8834o8gdSOeoEfooTyZhoVt5IXv3WZ")
RUNCARDS_FOLDER_NAME = "runcards"
GFOLDER_MIME = "application/vnd.google-apps.folder"
DRIVE_META_FIELDS = "id,name,mimeType,shared,owners(me),permissions(type,role,view)"

_ASK_SAFE_COLS: tuple[str, ...] = (
    "id", "host", "requester_json", "created_via", "kind", "why", "expected", "risk",
    "expects_input", "timeout_s", "expires_at", "status", "note", "approved_at",
    "started_at", "finished_at", "created_at", "form_json", "what", "does", "impact",
    "template", "cancel_reason", "comment", "fields_json", "delivery",
)
_QUESTION_SAFE_COLS: tuple[str, ...] = (
    "id", "question", "why", "options_json", "recommended", "free_text", "requester_json",
    "created_via", "status", "expires_at", "answer_choice", "answer_label", "answer_text",
    "answered_by", "answered_at", "finished_at", "created_at", "group_id", "pick",
    "answer_picks", "answer_redo", "what", "does", "impact", "template", "cancel_reason",
    "payout_json", "schedule_json", "answer_json", "fields_json", "delivery",
    "answer_stars", "payment_proof_json",
)


class SyncPrivacyError(RuntimeError):
    """Raised when Drive ownership/privacy check fails closed."""


def is_killswitch_enabled(flag_file: Path) -> bool:
    """Return True only when ``flag_file`` exists, is not a symlink, and reads ``true`` or ``1``."""
    if not flag_file.exists() or flag_file.is_symlink():
        return False
    try:
        st = flag_file.lstat()
        if not stat.S_ISREG(st.st_mode):
            return False
        val = flag_file.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return False
    return val in ("true", "1")


def load_allowed_card_ids(allowlist_file: Path) -> set[str]:
    """Load CEO-owned ``allowed_card_ids`` fail-closed (returns empty set on any error)."""
    if not allowlist_file.exists() or allowlist_file.is_symlink():
        return set()
    try:
        st = allowlist_file.lstat()
        if not stat.S_ISREG(st.st_mode):
            return set()
        raw = yaml.safe_load(allowlist_file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return set()
    if isinstance(raw, dict):
        items = raw.get("allowed_card_ids")
    elif isinstance(raw, list):
        items = raw
    else:
        return set()
    if not isinstance(items, list):
        return set()
    return {str(x).strip() for x in items if isinstance(x, str) and str(x).strip()}


def _load_version_tracker(state_file: Path) -> dict[str, dict[str, Any]]:
    if not state_file.is_file() or state_file.is_symlink():
        return {}
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    tracker = raw.get("version_tracker") if isinstance(raw, dict) else None
    return dict(tracker) if isinstance(tracker, dict) else {}


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o644) -> None:
    if path.is_symlink():
        raise ValueError("path_denied")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def read_allowed_console_rows(console_db: Path, allowed_card_ids: set[str]) -> list[tuple[str, dict[str, Any]]]:
    """Open ``console_db`` strictly read-only (`?mode=ro` + `PRAGMA query_only = ON`) and fetch allowed rows."""
    if not allowed_card_ids:
        return []
    if console_db.is_symlink() or not console_db.is_file():
        raise FileNotFoundError(f"console db missing or symlinked: {console_db}")
    uri = f"file:{console_db.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        ids = sorted(allowed_card_ids)
        placeholders = ",".join("?" for _ in ids)
        out: list[tuple[str, dict[str, Any]]] = []
        for table, safe_cols in (("run_asks", _ASK_SAFE_COLS), ("run_questions", _QUESTION_SAFE_COLS)):
            existing = _table_columns(conn, table)
            if not existing or "id" not in existing:
                continue
            select_cols = [c for c in (*safe_cols, "card_version", "updated_at", "advisor_allowed") if c in existing]
            sql = f"SELECT {','.join(select_cols)} FROM {table} WHERE id IN ({placeholders}) ORDER BY id"
            for row in conn.execute(sql, ids).fetchall():
                out.append((table, dict(row)))
        return out
    finally:
        conn.close()


def _upload_or_update_drive_md(
    drv: Any,
    drive_privacy: Any,
    folder_id: str,
    existing_by_name: dict[str, dict[str, Any]],
    filename: str,
    markdown: str,
) -> dict[str, Any]:
    body = markdown.encode("utf-8")
    existing = existing_by_name.get(filename)
    if existing and existing.get("id"):
        fid = str(existing["id"])
        meta = drv.patch_media(fid, body, content_type="text/markdown; charset=utf-8")
    else:
        boundary = f"d010-{uuid.uuid4().hex}"
        meta_bytes = json.dumps(
            {"name": filename, "mimeType": "text/markdown", "parents": [folder_id]}
        ).encode("utf-8")
        payload = b"".join([
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("utf-8"),
            meta_bytes,
            f"\r\n--{boundary}\r\nContent-Type: text/markdown; charset=utf-8\r\n\r\n".encode("utf-8"),
            body,
            f"\r\n--{boundary}--\r\n".encode("utf-8"),
        ])
        meta = drv.api(
            drv.DRIVE_UPLOAD,
            method="POST",
            params={"uploadType": "multipart", "fields": DRIVE_META_FIELDS},
            data=payload,
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            timeout=60,
        )
    fid = str(meta.get("id") or "")
    aud = drive_privacy.audience(meta)
    if aud != drive_privacy.OWNER or meta.get("shared") is not False:
        raise SyncPrivacyError(f"uploaded file {filename} ({fid}) is not owner_only (audience={aud})")
    return {"name": filename, "id": fid, "audience": aud, "bytes": len(body)}


def _publish_to_drive(
    files_to_write: list[tuple[str, str]],
    *,
    to_advisor_id: str,
    drive: Any = None,
    drive_privacy_mod: Any = None,
) -> list[dict[str, Any]]:
    from tools import advisor_bridge as ab  # noqa: PLC0415 -- lazy so dry-run loads 0 Drive modules
    from tools import drive_privacy as dp  # noqa: PLC0415

    drv = drive or ab.DriveTransport()
    priv = drive_privacy_mod or dp

    ok_parent, reason_parent, _ = ab._check_owner_only(drv, to_advisor_id, require_owner_me=False)
    if not ok_parent:
        raise SyncPrivacyError(f"to_advisor parent privacy check failed: {reason_parent}")

    parent_items = ab._list_folder(drv, to_advisor_id)
    child = next(
        (it for it in parent_items if it.get("name") == RUNCARDS_FOLDER_NAME and it.get("mimeType") == GFOLDER_MIME),
        None,
    )
    if child is None:
        meta_bytes = json.dumps({
            "name": RUNCARDS_FOLDER_NAME,
            "mimeType": GFOLDER_MIME,
            "parents": [to_advisor_id],
        }).encode("utf-8")
        child = drv.api(
            drv.DRIVE_FILES,
            method="POST",
            params={"fields": DRIVE_META_FIELDS},
            data=meta_bytes,
            headers={"Content-Type": "application/json; charset=UTF-8"},
            timeout=30,
        )
    runcards_id = str(child.get("id") or "")
    if not runcards_id:
        raise SyncPrivacyError("missing runcards folder id")

    ok_child, reason_child, _ = ab._check_owner_only(drv, runcards_id, require_owner_me=False)
    if not ok_child:
        raise SyncPrivacyError(f"runcards child privacy check failed: {reason_child}")

    existing_items = ab._list_folder(drv, runcards_id)
    existing_by_name = {str(it.get("name") or ""): it for it in existing_items if it.get("name")}
    results: list[dict[str, Any]] = []
    for fname, markdown in files_to_write:
        results.append(_upload_or_update_drive_md(drv, priv, runcards_id, existing_by_name, fname, markdown))
    return results


def sync_runcards(
    *,
    console_db: Path = DEFAULT_CONSOLE_DB,
    flag_file: Path = DEFAULT_FLAG_FILE,
    allowlist_file: Path = DEFAULT_ALLOWLIST_FILE,
    state_file: Path = DEFAULT_STATE_DIR / "sync_state.json",
    audit_dir: Path = DEFAULT_STATE_DIR,
    dry_run_dir: Path | None = None,
    ignore_killswitch_in_dry_run: bool = False,
    to_advisor_id: str = DEFAULT_TO_ADVISOR_FOLDER_ID,
    snapshot_utc: str | None = None,
    drive: Any = None,
    drive_privacy_mod: Any = None,
) -> dict[str, Any]:
    """Run one read-only projection sync pass; returns structured status dict."""
    if ignore_killswitch_in_dry_run and dry_run_dir is None:
        raise ValueError("ignore_killswitch_in_dry_run requires dry_run_dir")

    enabled = True if (dry_run_dir is not None and ignore_killswitch_in_dry_run) else is_killswitch_enabled(flag_file)
    if not enabled:
        return {"ok": True, "enabled": False, "projected_count": 0, "refused_count": 0, "mode": "killswitch_off"}

    if dry_run_dir is not None:
        safe_dry = validate_scratch_out_dir(dry_run_dir, allowed_roots=ALLOWED_SCRATCH_ROOTS)
        safe_dry.mkdir(parents=True, exist_ok=True)
        eff_audit_dir = safe_dry
        eff_state_file = safe_dry / "sync_state.json"
        audit_allowed = ALLOWED_SCRATCH_ROOTS
    else:
        safe_dry = None
        eff_audit_dir = validate_scratch_out_dir(audit_dir, allowed_roots=ALLOWED_HOST_STATE_ROOTS)
        eff_audit_dir.mkdir(parents=True, exist_ok=True)
        eff_state_file = state_file
        audit_allowed = ALLOWED_HOST_STATE_ROOTS

    snap_utc = snapshot_utc or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_ms = parse_iso_ms(snap_utc)
    assert now_ms is not None

    allowed_ids = load_allowed_card_ids(allowlist_file)
    tracker = _load_version_tracker(eff_state_file)
    raw_rows = read_allowed_console_rows(console_db, allowed_ids)

    projections: list[dict[str, Any]] = []
    files_to_write: list[tuple[str, str]] = []
    refused: list[dict[str, Any]] = []

    for table, raw_row in raw_rows:
        adapted = adapt_console_sqlite_row(
            raw_row,
            table=table,
            allowed_card_ids=allowed_ids,
            version_tracker=tracker,
            source="console_sqlite_ro",
        )
        res = project_card(
            adapted,
            allowed_card_ids=allowed_ids,
            now_ms=now_ms,
            snapshot_utc=snap_utc,
            action="read",
            audit_dir=eff_audit_dir,
            audit_filename="d010_runcard_sync_audit.jsonl",
            audit_allowed_roots=audit_allowed,
            source="console_sqlite_ro",
        )
        if res["ok"] and res["projection"] and res["markdown"]:
            proj = res["projection"]
            projections.append(proj)
            files_to_write.append((f"RC_{proj['card_id']}.md", res["markdown"]))
        else:
            refused.append({
                "card_id": adapted["card_id"],
                "reason_code": res["reason_code"],
                "pii_hits": res["pii_hits"],
            })

    index_md = render_runcard_index_markdown(
        projections,
        snapshot_utc=snap_utc,
        source="console_sqlite_ro",
        freshness_ttl_s=FRESHNESS_TTL_S,
    )
    index_hits = scan_pii_or_secret(index_md)
    if index_hits:
        return {
            "ok": False,
            "enabled": True,
            "reason_code": "pii_pattern",
            "pii_hits": index_hits,
            "projected_count": 0,
            "refused_count": len(refused),
        }
    files_to_write.append(("RC_INDEX.md", index_md))

    published: list[dict[str, Any]] = []
    if safe_dry is not None:
        proj_out = safe_dry / "projections"
        proj_out.mkdir(parents=True, exist_ok=True)
        for fname, markdown in files_to_write:
            out_p = proj_out / fname
            _atomic_write_text(out_p, markdown, mode=0o644)
            published.append({"name": fname, "path": str(out_p), "bytes": len(markdown.encode("utf-8"))})
    else:
        published = _publish_to_drive(
            files_to_write,
            to_advisor_id=to_advisor_id,
            drive=drive,
            drive_privacy_mod=drive_privacy_mod,
        )

    _atomic_write_text(
        eff_state_file,
        json.dumps({"snapshot_utc": snap_utc, "version_tracker": tracker}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o644 if safe_dry is not None else 0o600,
    )
    return {
        "ok": True,
        "enabled": True,
        "mode": "dry_run" if safe_dry is not None else "drive_owner_only",
        "snapshot_utc": snap_utc,
        "allowed_count": len(allowed_ids),
        "projected_count": len(projections),
        "refused_count": len(refused),
        "refused": refused,
        "published": published,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--console-db", type=Path, default=DEFAULT_CONSOLE_DB)
    ap.add_argument("--flag-file", type=Path, default=DEFAULT_FLAG_FILE)
    ap.add_argument("--allowlist-file", type=Path, default=DEFAULT_ALLOWLIST_FILE)
    ap.add_argument("--state-file", type=Path, default=DEFAULT_STATE_DIR / "sync_state.json")
    ap.add_argument("--audit-dir", type=Path, default=DEFAULT_STATE_DIR)
    ap.add_argument("--dry-run-dir", type=Path, default=None)
    ap.add_argument("--ignore-killswitch-in-dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = sync_runcards(
            console_db=args.console_db,
            flag_file=args.flag_file,
            allowlist_file=args.allowlist_file,
            state_file=args.state_file,
            audit_dir=args.audit_dir,
            dry_run_dir=args.dry_run_dir,
            ignore_killswitch_in_dry_run=args.ignore_killswitch_in_dry_run,
        )
    except (ValueError, SyncPrivacyError, FileNotFoundError, sqlite3.Error) as exc:
        err = {"ok": False, "error": type(exc).__name__, "detail": str(exc)}
        print(json.dumps(err, ensure_ascii=False) if args.json else f"REFUSED: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"d010_runcard_sync ok={res['ok']} enabled={res['enabled']} projected={res.get('projected_count', 0)}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
