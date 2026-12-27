#!/usr/bin/env python3
"""File a MoonieX Care row's media into the customer's private Google Drive folder (PM-20261227-039).

Path (CEO ruling 2026-12-02, CXO_Rules_GDrive_Filing):
    PROJECT/MOONIEX/CUSTOMERS/<display name> · <LINE id last 6>/{Media|Payments}/

Invariants:
- Dry-run by default (`--dry-run`); pass `--go` to create folders or upload.
- Private to the CEO's Drive: NEVER creates sharing permissions or share links.
- Only `care_send` / `ingest` callers may write here (`--caller`).
- Never deletes or trashes anything on Drive or on local disk.
- Idempotent: same name + same md5 in target folder is skipped.
- Versioned (Rule 11): same name + different md5 uploads as `<stem>_v2<suffix>`, `_v3`, ...
- Proof by id (Rule 12): reads `md5Checksum` back by Drive `file_id` after every upload.
- Broken upload (Rule 10): md5 mismatch renames the uploaded object `BROKEN-<name>` and never trashes it.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable, Protocol

from lib import org_flags

PROJECT_MOONIEX_ID = "1NjXdmQM2Fx0Payd-rqL5hW7B1DDQJSXY"
CUSTOMERS_FOLDER_NAME = "CUSTOMERS"
FILING_FLAG = "CARE_DRIVE_FILING_ENABLED"
DEFAULT_QUEUE_PATH = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/drive-queue.jsonl")
MAX_QUEUE_ATTEMPTS = 3
FOLDER_MIME = "application/vnd.google-apps.folder"
ALLOWED_KINDS = ("media", "payment")
KIND_SUBFOLDER = {"media": "Media", "payment": "Payments"}
ALLOWED_CALLERS = ("care_send", "ingest")
MAX_DISPLAY_NAME_LEN = 60

_BAD_NAME_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')
_WHITESPACE_RE = re.compile(r"\s+")
_LAST6_RE = re.compile(r"^[A-Za-z0-9]{6}$")


class FilingError(RuntimeError):
    """Refused before any destructive or ambiguous Drive action."""


class DriveOps(Protocol):
    def list_children(self, parent_id: str) -> list[dict[str, Any]]: ...
    def create_folder(self, parent_id: str, name: str) -> str: ...
    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict[str, Any]: ...
    def get_file_meta(self, file_id: str) -> dict[str, Any]: ...
    def rename_file(self, file_id: str, new_name: str) -> dict[str, Any]: ...


class RestDriveOps:
    """Lazy wrapper around scripts/gdrive-bridge/ilag_rest.py (Contabo Drive REST, private only)."""

    def __init__(self) -> None:
        bridge_dir = Path(__file__).resolve().parent.parent / "scripts" / "gdrive-bridge"
        if str(bridge_dir) not in sys.path:
            sys.path.insert(0, str(bridge_dir))
        import ilag_rest  # noqa: PLC0415

        self._rest = ilag_rest

    def list_children(self, parent_id: str) -> list[dict[str, Any]]:
        return self._rest.ls(parent_id)

    def create_folder(self, parent_id: str, name: str) -> str:
        fid, _ = self._rest.mkfolder(parent_id, name)
        return fid

    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict[str, Any]:
        # Upload directly via ilag_sync so this module controls md5 read-back and BROKEN- rename (Rule 10).
        return self._rest.s.upload(local_path, name, parent_id)

    def get_file_meta(self, file_id: str) -> dict[str, Any]:
        return self._rest.s.api(
            f"{self._rest.s.DRIVE_FILES}/{file_id}",
            params={"fields": "id,name,mimeType,size,md5Checksum"},
        )

    def rename_file(self, file_id: str, new_name: str) -> dict[str, Any]:
        return self._rest.rename(file_id, new_name)


def sanitize_display_name(raw: str | None) -> str:
    """Sanitize a LINE display name for use as a Drive folder label."""
    text = _BAD_NAME_CHARS_RE.sub(" ", str(raw or ""))
    text = _WHITESPACE_RE.sub(" ", text).strip(" .")
    if not text:
        return "Customer"
    if len(text) > MAX_DISPLAY_NAME_LEN:
        text = text[:MAX_DISPLAY_NAME_LEN].rstrip(" .")
    return text or "Customer"


def line_id_last6(customer_id: str) -> str:
    """Return the last 6 alphanumeric characters of a LINE user id."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(customer_id or "").strip())
    if len(cleaned) < 6:
        raise FilingError("customer_id must have at least 6 alphanumeric characters")
    last6 = cleaned[-6:]
    if not _LAST6_RE.fullmatch(last6):
        raise FilingError("invalid LINE id suffix")
    return last6


def customer_folder_name(display_name: str | None, customer_id: str) -> str:
    return f"{sanitize_display_name(display_name)} · {line_id_last6(customer_id)}"


def file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _versioned_name(name: str, version: int) -> str:
    if version <= 1:
        return name
    p = Path(name)
    return f"{p.stem}_v{version}{p.suffix}"


def _pick_target_name(base_name: str, local_md5: str, existing_files: list[dict[str, Any]]) -> tuple[str, dict[str, Any] | None]:
    """Return `(name, existing_match_or_None)` enforcing idempotency + Rule 11 `_vN` versioning."""
    by_name: dict[str, dict[str, Any]] = {}
    for item in existing_files:
        if item.get("mimeType") == FOLDER_MIME:
            continue
        iname = str(item.get("name") or "")
        if iname and iname not in by_name:
            by_name[iname] = item
        elif iname and item.get("md5Checksum") == local_md5:
            by_name[iname] = item

    # If any existing version already matches local_md5, skip without creating a duplicate.
    for v in range(1, 1000):
        cand = _versioned_name(base_name, v)
        match = by_name.get(cand)
        if match is None:
            return cand, None
        if str(match.get("md5Checksum") or "").lower() == local_md5.lower():
            return cand, match
    raise FilingError(f"too many versions for {base_name}")


def _find_folder_by_name(children: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for item in children:
        if item.get("mimeType") == FOLDER_MIME and item.get("name") == name:
            return item
    return None


def _find_customer_folder(children: list[dict[str, Any]], target_name: str, last6: str) -> dict[str, Any] | None:
    exact = _find_folder_by_name(children, target_name)
    if exact is not None:
        return exact
    suffix = f" · {last6}"
    matches = [
        item
        for item in children
        if item.get("mimeType") == FOLDER_MIME and str(item.get("name") or "").endswith(suffix)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise FilingError(f"ambiguous customer folders matching suffix {suffix!r}: {len(matches)} found")
    return None


@dataclass(frozen=True)
class FilingItem:
    local_path: Path
    kind: str  # "media" | "payment"
    target_name: str | None = None


def file_care_media(
    *,
    customer_id: str,
    display_name: str | None,
    items: list[FilingItem],
    caller: str = "ingest",
    dry_run: bool = True,
    drive: DriveOps | None = None,
    project_mooniex_id: str = PROJECT_MOONIEX_ID,
    customers_folder_id: str | None = None,
) -> dict[str, Any]:
    """Plan or execute filing of a care row's media into Drive. Never deletes, never shares."""
    if caller not in ALLOWED_CALLERS:
        raise FilingError(f"caller {caller!r} denied; only {ALLOWED_CALLERS} may write customer folders")
    if not items:
        return {"ok": True, "dry_run": dry_run, "results": [], "folder_path": "", "customer_folder_id": None}

    for item in items:
        if item.kind not in ALLOWED_KINDS:
            raise FilingError(f"unsupported kind {item.kind!r}; expected one of {ALLOWED_KINDS}")
        if not item.local_path.is_file() or item.local_path.is_symlink():
            raise FilingError(f"missing or symlinked local file: {item.local_path}")

    last6 = line_id_last6(customer_id)
    cust_name = customer_folder_name(display_name, customer_id)
    rel_base = f"PROJECT/MOONIEX/{CUSTOMERS_FOLDER_NAME}/{cust_name}"

    if dry_run and drive is None:
        planned = []
        for item in items:
            sub = KIND_SUBFOLDER[item.kind]
            tname = Path(item.target_name).name if item.target_name else item.local_path.name
            planned.append(
                {
                    "status": "dry_run",
                    "local_path": str(item.local_path),
                    "md5": file_md5(item.local_path),
                    "bytes": item.local_path.stat().st_size,
                    "subfolder": sub,
                    "target_name": tname,
                    "target_path": f"{rel_base}/{sub}/{tname}",
                }
            )
        return {
            "ok": True,
            "dry_run": True,
            "caller": caller,
            "folder_path": rel_base,
            "customers_folder_id": customers_folder_id,
            "customer_folder_id": None,
            "results": planned,
        }

    ops = drive if drive is not None else RestDriveOps()
    created_folders: list[str] = []

    # 1. Resolve (or create on --go) PROJECT/MOONIEX/CUSTOMERS
    if customers_folder_id:
        cust_root_id = customers_folder_id
    else:
        root_children = ops.list_children(project_mooniex_id)
        found_root = _find_folder_by_name(root_children, CUSTOMERS_FOLDER_NAME)
        if found_root is not None:
            cust_root_id = str(found_root["id"])
        elif dry_run:
            cust_root_id = ""
        else:
            cust_root_id = ops.create_folder(project_mooniex_id, CUSTOMERS_FOLDER_NAME)
            created_folders.append(f"PROJECT/MOONIEX/{CUSTOMERS_FOLDER_NAME}")

    # 2. Resolve (or create on --go) customer folder
    cust_folder_id = ""
    if cust_root_id:
        cust_children = ops.list_children(cust_root_id)
        found_cust = _find_customer_folder(cust_children, cust_name, last6)
        if found_cust is not None:
            cust_folder_id = str(found_cust["id"])
            cust_name = str(found_cust.get("name") or cust_name)
            rel_base = f"PROJECT/MOONIEX/{CUSTOMERS_FOLDER_NAME}/{cust_name}"
        elif not dry_run:
            cust_folder_id = ops.create_folder(cust_root_id, cust_name)
            created_folders.append(rel_base)

    # 3. Resolve subfolders and upload / verify / skip per file
    sub_ids: dict[str, str] = {}
    sub_listings: dict[str, list[dict[str, Any]]] = {}
    results: list[dict[str, Any]] = []
    all_ok = True

    for item in items:
        sub = KIND_SUBFOLDER[item.kind]
        base_name = item.target_name or item.local_path.name
        base_name = Path(base_name).name
        if not base_name:
            raise FilingError(f"empty target filename for {item.local_path}")
        local_md5 = file_md5(item.local_path)
        size = item.local_path.stat().st_size

        if sub not in sub_listings:
            if cust_folder_id:
                parent_children = ops.list_children(cust_folder_id)
                found_sub = _find_folder_by_name(parent_children, sub)
                if found_sub is not None:
                    sub_ids[sub] = str(found_sub["id"])
                    sub_listings[sub] = ops.list_children(sub_ids[sub])
                elif not dry_run:
                    sub_ids[sub] = ops.create_folder(cust_folder_id, sub)
                    created_folders.append(f"{rel_base}/{sub}")
                    sub_listings[sub] = []
                else:
                    sub_ids[sub] = ""
                    sub_listings[sub] = []
            else:
                sub_ids[sub] = ""
                sub_listings[sub] = []

        target_name, match = _pick_target_name(base_name, local_md5, sub_listings[sub])
        if match is not None:
            results.append(
                {
                    "status": "skipped_same_md5",
                    "file_id": str(match.get("id") or ""),
                    "md5": local_md5,
                    "bytes": size,
                    "subfolder": sub,
                    "target_name": target_name,
                    "target_path": f"{rel_base}/{sub}/{target_name}",
                }
            )
            continue

        if dry_run:
            results.append(
                {
                    "status": "dry_run_upload",
                    "md5": local_md5,
                    "bytes": size,
                    "subfolder": sub,
                    "target_name": target_name,
                    "target_path": f"{rel_base}/{sub}/{target_name}",
                }
            )
            continue

        meta = ops.upload_file(item.local_path, target_name, sub_ids[sub])
        file_id = str(meta.get("id") or "")
        if not file_id:
            all_ok = False
            results.append(
                {
                    "status": "error_no_file_id",
                    "md5": local_md5,
                    "subfolder": sub,
                    "target_name": target_name,
                    "target_path": f"{rel_base}/{sub}/{target_name}",
                }
            )
            continue

        read_back = ops.get_file_meta(file_id)
        remote_md5 = str(read_back.get("md5Checksum") or "").lower()
        if remote_md5 != local_md5.lower():
            broken_name = target_name if target_name.startswith("BROKEN-") else f"BROKEN-{target_name}"
            ops.rename_file(file_id, broken_name)
            all_ok = False
            sub_listings[sub].append({"id": file_id, "name": broken_name, "md5Checksum": remote_md5, "mimeType": ""})
            results.append(
                {
                    "status": "broken_md5_mismatch",
                    "file_id": file_id,
                    "local_md5": local_md5,
                    "remote_md5": remote_md5,
                    "renamed_to": broken_name,
                    "subfolder": sub,
                    "target_name": target_name,
                }
            )
            continue

        entry = {"id": file_id, "name": target_name, "md5Checksum": remote_md5, "mimeType": ""}
        sub_listings[sub].append(entry)
        results.append(
            {
                "status": "uploaded_verified",
                "file_id": file_id,
                "md5": remote_md5,
                "bytes": size,
                "subfolder": sub,
                "target_name": target_name,
                "target_path": f"{rel_base}/{sub}/{target_name}",
            }
        )

    return {
        "ok": all_ok,
        "dry_run": dry_run,
        "caller": caller,
        "folder_path": rel_base,
        "customers_folder_id": cust_root_id or None,
        "customer_folder_id": cust_folder_id or None,
        "created_folders": created_folders,
        "results": results,
    }


def _ensure_private_file(path: Path) -> None:
    # Never chmod a folder that already exists: MoonieXCare/ holds folders the COS (`sompong`) reads.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _atomic_write_queue(path: Path, jobs: list[dict[str, Any]]) -> None:
    _ensure_private_file(path)
    fd, tmp_name = tempfile.mkstemp(prefix=".drive-q-", dir=str(path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for job in jobs:
                fh.write(json.dumps(job, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _queue_sidecars(qpath: Path) -> tuple[Path, Path, Path, Path]:
    """Return `(lock_path, drain_lock_path, inflight_path, failed_path)`."""
    return (
        qpath.with_suffix(".lock"),
        qpath.with_suffix(".drain.lock"),
        qpath.with_suffix(".inflight.jsonl"),
        qpath.with_suffix(".failed.jsonl"),
    )


def _read_queue_entries(path: Path, *, emit: Callable[[str], None]) -> tuple[list[dict[str, Any]], list[str]]:
    """Read valid JSON object jobs plus any malformed raw lines (never raises on bad JSON)."""
    if not path.is_file():
        return [], []
    jobs: list[dict[str, Any]] = []
    malformed: list[str] = []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln.strip():
            continue
        try:
            parsed = json.loads(ln)
        except ValueError:
            malformed.append(ln)
            emit("care_drive_queue failed malformed_json")
            continue
        if isinstance(parsed, dict):
            jobs.append(parsed)
        else:
            malformed.append(ln)
            emit("care_drive_queue failed malformed_entry")
    return jobs, malformed


def _count_nonempty_lines(path: Path) -> int:
    if not path.is_file():
        return 0
    return sum(1 for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())


def _append_failed(failed_path: Path, entries: list[dict[str, Any]], raw_lines: list[str] = ()) -> None:
    if not entries and not raw_lines:
        return
    _ensure_private_file(failed_path)
    with failed_path.open("a", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        for raw in raw_lines:
            fh.write(json.dumps({"malformed_raw": raw, "failed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def enqueue_care_media(
    *,
    customer_id: str,
    display_name: str | None,
    paths: list[str | Path],
    caller: str,
    kind: str = "media",
    queue_path: Path = DEFAULT_QUEUE_PATH,
) -> dict[str, Any]:
    """Append a filing job to the private 0600 JSONL spool queue under the shared .lock."""
    if caller not in ALLOWED_CALLERS:
        raise FilingError(f"caller {caller!r} denied; only {ALLOWED_CALLERS} may write customer folders")
    if kind not in ALLOWED_KINDS:
        raise FilingError(f"unsupported kind {kind!r}; expected one of {ALLOWED_KINDS}")
    valid_paths = [str(Path(p)) for p in (paths or ()) if Path(p).is_file() and not Path(p).is_symlink()]
    if not valid_paths:
        return {"ok": True, "queued": False, "count": 0, "caller": caller}
    record = {
        "queued_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "customer_id": str(customer_id or ""),
        "display_name": str(display_name or ""),
        "caller": caller,
        "kind": kind,
        "paths": valid_paths,
        "attempts": 0,
    }
    qpath = Path(queue_path)
    lock_path, _, _, _ = _queue_sidecars(qpath)
    _ensure_private_file(lock_path)
    with lock_path.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            _ensure_private_file(qpath)
            with qpath.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
    return {"ok": True, "queued": True, "count": len(valid_paths), "caller": caller}


def maybe_file_care_media(
    *,
    customer_id: str,
    display_name: str | None,
    paths: list[str | Path],
    caller: str,
    kind: str = "media",
    dry_run: bool = False,
    drive: DriveOps | None = None,
    queue_path: Path | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any] | None:
    """Best-effort detached queue hook for care ingest and send paths, gated by CARE_DRIVE_FILING_ENABLED.

    Off by default. Enqueues locally (no Drive network call in the send or read path).
    Failures are swallowed and logged with caller, count, and error class only;
    customer display name, customer ID, local paths, and raw exception text never reach any log line.
    """
    del dry_run, drive  # Uploads run asynchronously via drain_care_drive_queue().
    if not org_flags.on(FILING_FLAG):
        return None
    valid_paths = [p for p in (paths or ()) if Path(p).is_file() and not Path(p).is_symlink()]
    if not valid_paths:
        return None
    emit = log_fn if log_fn is not None else (lambda msg: print(msg, file=sys.stderr))
    try:
        return enqueue_care_media(
            customer_id=customer_id,
            display_name=display_name,
            paths=valid_paths,
            caller=caller,
            kind=kind,
            queue_path=queue_path if queue_path is not None else DEFAULT_QUEUE_PATH,
        )
    except Exception as exc:  # noqa: BLE001 -- Drive queue failure must never stop or delay a reply
        emit(f"care_drive_queue failed caller={caller} count={len(valid_paths)} err={type(exc).__name__}")
        return None


def _drain_care_drive_queue_locked(
    *,
    qpath: Path,
    lock_path: Path,
    inflight_path: Path,
    failed_path: Path,
    dry_run: bool,
    drive: DriveOps | None,
    customers_folder_id: str | None,
    max_jobs: int,
    max_attempts: int,
    log_fn: Callable[[str], None] | None,
) -> dict[str, Any]:
    if not qpath.is_file() and not inflight_path.is_file():
        failed_total = _count_nonempty_lines(failed_path)
        return {
            "ok": failed_total == 0,
            "busy": False,
            "dry_run": dry_run,
            "processed": 0,
            "succeeded": 0,
            "requeued": 0,
            "failed": 0,
            "failed_total": failed_total,
        }
    emit = log_fn if log_fn is not None else (lambda msg: print(msg, file=sys.stderr))
    _ensure_private_file(lock_path)
    malformed_count = 0
    with lock_path.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            recovered, bad_inflight = _read_queue_entries(inflight_path, emit=emit)
            queued, bad_queued = _read_queue_entries(qpath, emit=emit)
            all_jobs = recovered + queued
            batch = all_jobs[: max(0, int(max_jobs))]
            rest = all_jobs[len(batch) :]
            if not dry_run:
                if bad_inflight or bad_queued:
                    _append_failed(failed_path, [], bad_inflight + bad_queued)
                    malformed_count = len(bad_inflight) + len(bad_queued)
                _atomic_write_queue(inflight_path, batch)
                _atomic_write_queue(qpath, rest)
            else:
                malformed_count = len(bad_inflight) + len(bad_queued)
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)

    succeeded = 0
    retry_jobs: list[dict[str, Any]] = []
    failed_jobs: list[dict[str, Any]] = []
    remaining_inflight = list(batch)

    def _finish_inflight_one(done_job: dict[str, Any], *, requeue: dict[str, Any] | None = None, dead: dict[str, Any] | None = None) -> None:
        if dry_run:
            return
        if done_job in remaining_inflight:
            remaining_inflight.remove(done_job)
        with lock_path.open("a+", encoding="utf-8") as lfh:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
            try:
                if requeue is not None:
                    cur_jobs, cur_bad = _read_queue_entries(qpath, emit=emit)
                    if cur_bad:
                        _append_failed(failed_path, [], cur_bad)
                    _atomic_write_queue(qpath, cur_jobs + [requeue])
                if dead is not None:
                    _append_failed(failed_path, [dead])
                _atomic_write_queue(inflight_path, remaining_inflight)
            finally:
                fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)

    for job in batch:
        caller = str(job.get("caller") or "ingest")
        kind = str(job.get("kind") or "media")
        paths = [Path(p) for p in (job.get("paths") or []) if Path(p).is_file() and not Path(p).is_symlink()]
        if not paths:
            dead = {**job, "failed_reason": "missing_files", "failed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            failed_jobs.append(dead)
            emit(f"care_drive_queue failed caller={caller} count=0 err=missing_files")
            _finish_inflight_one(job, dead=dead)
            continue
        items = [FilingItem(local_path=p, kind=kind) for p in paths]
        try:
            res = file_care_media(
                customer_id=str(job.get("customer_id") or ""),
                display_name=str(job.get("display_name") or "") or None,
                items=items,
                caller=caller,
                dry_run=dry_run,
                drive=drive,
                customers_folder_id=customers_folder_id,
            )
            if res.get("ok"):
                succeeded += 1
                _finish_inflight_one(job)
            else:
                raise RuntimeError("filing_incomplete")
        except Exception as exc:  # noqa: BLE001 -- drain continues cleanly
            attempts = int(job.get("attempts") or 0) + 1
            if not dry_run and attempts < max_attempts:
                retry_entry = {**job, "attempts": attempts}
                retry_jobs.append(retry_entry)
                emit(f"care_drive_queue retry caller={caller} count={len(items)} attempt={attempts} err={type(exc).__name__}")
                _finish_inflight_one(job, requeue=retry_entry)
            else:
                dead = {
                    **job,
                    "attempts": attempts,
                    "failed_reason": type(exc).__name__,
                    "failed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                failed_jobs.append(dead)
                emit(f"care_drive_queue failed caller={caller} count={len(items)} attempt={attempts} err={type(exc).__name__}")
                _finish_inflight_one(job, dead=dead)

    failed_total = _count_nonempty_lines(failed_path) + (malformed_count if dry_run else 0)
    return {
        "ok": failed_total == 0 and len(failed_jobs) == 0 and len(retry_jobs) == 0 and malformed_count == 0,
        "busy": False,
        "dry_run": dry_run,
        "processed": len(batch),
        "succeeded": succeeded,
        "requeued": len(retry_jobs),
        "failed": len(failed_jobs) + malformed_count,
        "failed_total": failed_total,
    }


def drain_care_drive_queue(
    *,
    queue_path: Path = DEFAULT_QUEUE_PATH,
    dry_run: bool = True,
    drive: DriveOps | None = None,
    customers_folder_id: str | None = None,
    max_jobs: int = 20,
    max_attempts: int = MAX_QUEUE_ATTEMPTS,
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Process queued care Drive uploads outside the send/read path.

    Holds a dedicated `drive-queue.drain.lock` (`LOCK_EX | LOCK_NB`) for the entire drain so two
    drains never overlap on `inflight`. When already held, returns immediately with `busy: True`
    and touches nothing.
    """
    qpath = Path(queue_path)
    lock_path, drain_lock_path, inflight_path, failed_path = _queue_sidecars(qpath)
    _ensure_private_file(drain_lock_path)
    with drain_lock_path.open("a+", encoding="utf-8") as dfh:
        try:
            fcntl.flock(dfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {
                "ok": True,
                "busy": True,
                "dry_run": dry_run,
                "processed": 0,
                "succeeded": 0,
                "requeued": 0,
                "failed": 0,
                "failed_total": _count_nonempty_lines(failed_path),
            }
        try:
            return _drain_care_drive_queue_locked(
                qpath=qpath,
                lock_path=lock_path,
                inflight_path=inflight_path,
                failed_path=failed_path,
                dry_run=dry_run,
                drive=drive,
                customers_folder_id=customers_folder_id,
                max_jobs=max_jobs,
                max_attempts=max_attempts,
                log_fn=log_fn,
            )
        finally:
            fcntl.flock(dfh.fileno(), fcntl.LOCK_UN)


def parse_row_json(row: dict[str, Any], default_kind: str = "media") -> tuple[str, str, list[FilingItem]]:
    """Parse a care row dict (`customer_id`/`sender_id`, `display_name`, `media`/`files`)."""
    cid = str(row.get("customer_id") or row.get("sender_id") or row.get("line_user_id") or "").strip()
    dname = str(row.get("display_name") or "").strip()
    raw_media = row.get("media_files") or row.get("media") or []
    items: list[FilingItem] = []
    for entry in raw_media:
        if isinstance(entry, str):
            items.append(FilingItem(local_path=Path(entry), kind=default_kind))
        elif isinstance(entry, dict):
            path_val = entry.get("path") or entry.get("local_path") or ""
            if not path_val:
                continue
            kind = str(entry.get("kind") or default_kind).strip().lower()
            tname = entry.get("target_name") or entry.get("name")
            items.append(FilingItem(local_path=Path(str(path_val)), kind=kind, target_name=str(tname) if tname else None))
    return cid, dname, items


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="File a MoonieX Care row's media into Drive (dry-run by default).")
    ap.add_argument("--row-json", help="Path to a care row JSON file (or '-' for stdin)")
    ap.add_argument("--customer-id", help="LINE user id (uses last 6 alphanumeric chars)")
    ap.add_argument("--display-name", default="", help="Customer display name")
    ap.add_argument("--kind", choices=ALLOWED_KINDS, default="media", help="Default subfolder (media=Media/, payment=Payments/)")
    ap.add_argument("--file", dest="files", action="append", default=[], help="Local media file path (repeatable)")
    ap.add_argument("--caller", choices=ALLOWED_CALLERS, default="ingest", help="Authorized writer (care_send or ingest)")
    ap.add_argument("--customers-folder-id", default=None, help="Override PROJECT/MOONIEX/CUSTOMERS Drive folder id")
    ap.add_argument("--drain-queue", action="store_true", help="Drain detached care Drive queue outside send/read path")
    ap.add_argument("--queue-path", type=Path, default=DEFAULT_QUEUE_PATH, help="Path to detached JSONL spool queue")
    ap.add_argument("--dry-run", action="store_true", default=True, help="Plan only; do not write to Drive (default)")
    ap.add_argument("--go", action="store_true", help="Actually create missing folders and upload (overrides --dry-run)")
    args = ap.parse_args(argv)

    if args.drain_queue:
        report = drain_care_drive_queue(
            queue_path=args.queue_path,
            dry_run=not args.go,
            customers_folder_id=args.customers_folder_id,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    if args.row_json:
        raw = sys.stdin.read() if args.row_json == "-" else Path(args.row_json).read_text(encoding="utf-8")
        row = json.loads(raw)
        if not isinstance(row, dict):
            raise SystemExit("row JSON must be an object")
        cid, dname, items = parse_row_json(row, default_kind=args.kind)
        if args.customer_id:
            cid = args.customer_id
        if args.display_name:
            dname = args.display_name
        for f in args.files:
            items.append(FilingItem(local_path=Path(f), kind=args.kind))
    else:
        cid = args.customer_id or ""
        dname = args.display_name
        items = [FilingItem(local_path=Path(f), kind=args.kind) for f in args.files]

    try:
        report = file_care_media(
            customer_id=cid,
            display_name=dname,
            items=items,
            caller=args.caller,
            dry_run=not args.go,
            customers_folder_id=args.customers_folder_id,
        )
    except FilingError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
