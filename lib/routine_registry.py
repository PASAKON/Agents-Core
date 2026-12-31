"""Two-tier KPI & Routine Registry (CEO rule 31 Dec 11:31 TH).

Tiers:
  - origin: "cxo" -> Owning C-level may create, edit, reschedule, pause, or delete autonomously.
  - origin: "ceo" -> HARD LOCK. Any modify/reschedule/pause/disable/delete is refused unless
                     BOTH `--approved-card <RUN/Q-YYYYMMDD-HHMM-xxxx>` AND
                     `ORG_CEO_ROUTINE_UNLOCK=1` (from a CEO-tapped /run card) are present.

Seed entries live in `config/routines.yaml`; C-level overrides & autonomous `origin: cxo`
items persist in `state/routines/cxo-overrides.json` with dir_fd + O_NOFOLLOW | O_NONBLOCK + flock.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
from typing import Any, Iterator, Mapping

import yaml

from lib import roles

try:
    import grp
except ImportError:  # pragma: no cover - Windows
    grp = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEED_PATH = ROOT / "config" / "routines.yaml"
DEFAULT_STORE_PATH = ROOT / "state" / "routines" / "cxo-overrides.json"
STORE_SCHEMA_VERSION = "routines-overrides.v1"

VALID_ORIGINS = ("cxo", "ceo")
VALID_KINDS = ("routine", "kpi")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_ORDER_REF_RE = re.compile(r"^(?:(?:Q|RUN|O|CO)-\S+|tg-\d+|ceo-\S+)$")
_APPROVED_CARD_RE = re.compile(r"^(?:RUN|Q)-\d{8}-\d{4}-[0-9a-f]{4}$")


class RoutineRegistryError(ValueError):
    """Input validation or schema error (exit 2)."""


class RoutineRegistryForbidden(PermissionError):
    """Own-lane, family-gate, or CEO-lock refusal (exit 2)."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def valid_lanes() -> frozenset[str]:
    return frozenset(roles.c_level_roles())


def _sompong_gid() -> int | None:
    if grp is None or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    try:
        return grp.getgrnam("sompong").gr_gid
    except (KeyError, OSError):
        return None


def _open_store_dir_fd(store_path: Path) -> int | None:
    parent = store_path.parent
    if parent.is_symlink():
        raise RoutineRegistryForbidden(f"routine store directory is a symlink: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    if os.open not in getattr(os, "supports_dir_fd", set()):  # pragma: no cover
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        dfd = os.open(str(parent), flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise RoutineRegistryForbidden(f"routine store directory is unsafe: {parent}") from exc
        raise RoutineRegistryForbidden(f"cannot open routine store directory {parent}: {exc}") from exc
    st = os.fstat(dfd)
    if not stat.S_ISDIR(st.st_mode):
        os.close(dfd)
        raise RoutineRegistryForbidden(f"routine store parent is not a directory: {parent}")
    gid = _sompong_gid()
    if gid is not None and hasattr(os, "fchown") and hasattr(os, "fchmod"):
        try:
            os.fchown(dfd, -1, gid)
            os.fchmod(dfd, 0o2770)
        except OSError:
            pass
    return dfd


def _chmod_group_rw_fd(fd: int) -> None:
    gid = _sompong_gid()
    if hasattr(os, "fchmod"):
        try:
            if gid is not None and hasattr(os, "fchown"):
                os.fchown(fd, -1, gid)
            os.fchmod(fd, 0o660)
        except OSError:
            pass


@contextmanager
def _store_lock(store_path: Path) -> Iterator[None]:
    dfd = _open_store_dir_fd(store_path)
    lock_target = f"{store_path.name}.lock" if dfd is not None else str(store_path.with_suffix(store_path.suffix + ".lock"))
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        try:
            fd = os.open(lock_target, flags, 0o660, dir_fd=dfd) if dfd is not None else os.open(lock_target, flags, 0o660)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RoutineRegistryForbidden("routine store lockfile is a symlink") from exc
            raise RoutineRegistryForbidden(f"cannot open routine store lockfile: {exc}") from exc
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise RoutineRegistryForbidden("routine store lockfile is not a single-link regular file")
        _chmod_group_rw_fd(fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        if fd is not None:
            os.close(fd)
        if dfd is not None:
            os.close(dfd)


def _read_overrides_unlocked(store_path: Path) -> dict[str, dict[str, Any]]:
    dfd = _open_store_dir_fd(store_path)
    target = store_path.name if dfd is not None else str(store_path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        try:
            fd = os.open(target, flags, dir_fd=dfd) if dfd is not None else os.open(target, flags)
        except FileNotFoundError:
            return {}
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RoutineRegistryForbidden(f"routine store is a symlink: {store_path}") from exc
            raise RoutineRegistryForbidden(f"cannot read routine store: {exc}") from exc
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise RoutineRegistryForbidden("routine store is not a single-link regular file")
        with os.fdopen(os.dup(fd), "r", encoding="utf-8") as fh:
            raw = fh.read()
    finally:
        if fd is not None:
            os.close(fd)
        if dfd is not None:
            os.close(dfd)
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        raise RoutineRegistryError(f"corrupt routine store schema in {store_path}")
    return {str(k): dict(v) for k, v in data["entries"].items() if isinstance(v, dict)}


def _write_overrides_unlocked(store_path: Path, entries: Mapping[str, Mapping[str, Any]]) -> None:
    dfd = _open_store_dir_fd(store_path)
    payload = json.dumps(
        {"schema_version": STORE_SCHEMA_VERSION, "entries": dict(sorted(entries.items()))},
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    tmp_name = f".{store_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    tmp_target = tmp_name if dfd is not None else str(store_path.parent / tmp_name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        try:
            existing_st = (
                os.stat(store_path.name, dir_fd=dfd, follow_symlinks=False)
                if dfd is not None
                else os.lstat(store_path)
            )
            if stat.S_ISLNK(existing_st.st_mode) or not stat.S_ISREG(existing_st.st_mode):
                raise RoutineRegistryForbidden("routine store is a symlink or non-regular file")
        except FileNotFoundError:
            pass
        fd = os.open(tmp_target, flags, 0o660, dir_fd=dfd) if dfd is not None else os.open(tmp_target, flags, 0o660)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise RoutineRegistryForbidden("routine temp file is not a single-link regular file")
            _chmod_group_rw_fd(fd)
            raw_bytes = payload.encode("utf-8")
            view = memoryview(raw_bytes)
            sent = 0
            while sent < len(view):
                sent += os.write(fd, view[sent:])
            os.fsync(fd)
        except Exception:
            os.close(fd)
            if dfd is not None:
                os.unlink(tmp_name, dir_fd=dfd)
            else:
                (store_path.parent / tmp_name).unlink(missing_ok=True)
            raise
        os.close(fd)
        if dfd is not None:
            os.replace(tmp_name, store_path.name, src_dir_fd=dfd, dst_dir_fd=dfd)
            try:
                os.fsync(dfd)
            except OSError:
                pass
        else:
            os.replace(store_path.parent / tmp_name, store_path)
    finally:
        if dfd is not None:
            os.close(dfd)


def has_ceo_unlock(approved_card: str | None, environ: Mapping[str, str]) -> bool:
    card = str(approved_card or "").strip()
    return bool(_APPROVED_CARD_RE.fullmatch(card) and str(environ.get("ORG_CEO_ROUTINE_UNLOCK") or "").strip() == "1")


def _require_ceo_unlock(action: str, entry_id: str, approved_card: str | None, environ: Mapping[str, str]) -> str:
    if not has_ceo_unlock(approved_card, environ):
        raise RoutineRegistryForbidden(
            f"CEO-locked entry '{entry_id}' cannot be {action} without "
            "--approved-card <RUN/Q-YYYYMMDD-HHMM-xxxx> AND ORG_CEO_ROUTINE_UNLOCK=1 on a CEO /run card"
        )
    return str(approved_card).strip()


def load_seed_entries(seed_path: Path = DEFAULT_SEED_PATH) -> dict[str, dict[str, Any]]:
    if not seed_path.is_file():
        return {}
    raw = yaml.safe_load(seed_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise RoutineRegistryError(f"invalid seed schema in {seed_path}")
    out: dict[str, dict[str, Any]] = {}
    for item in raw.get("entries") or ():
        if not isinstance(item, dict):
            continue
        eid = str(item.get("id") or "").strip()
        if not eid:
            continue
        entry = dict(item)
        entry["id"] = eid
        entry["source"] = "seed"
        entry["origin"] = str(entry.get("origin") or "ceo").strip().lower()
        entry["locked"] = entry["origin"] == "ceo"
        out[eid] = entry
    return out


def list_entries(
    *,
    lane: str | None = None,
    origin: str = "all",
    seed_path: Path = DEFAULT_SEED_PATH,
    store_path: Path = DEFAULT_STORE_PATH,
) -> list[dict[str, Any]]:
    if origin not in ("all", *VALID_ORIGINS):
        raise RoutineRegistryError(f"invalid origin filter: {origin!r}")
    merged = load_seed_entries(seed_path)
    with _store_lock(store_path):
        overrides = _read_overrides_unlocked(store_path)
    for eid, ov in overrides.items():
        if ov.get("deleted") is True:
            merged.pop(eid, None)
            continue
        base = dict(merged.get(eid, {}))
        base.update(ov)
        base["id"] = eid
        base["locked"] = str(base.get("origin") or "cxo") == "ceo"
        merged[eid] = base

    items = list(merged.values())
    if lane:
        clean_lane = lane.strip().lower()
        items = [it for it in items if str(it.get("lane") or "").lower() == clean_lane]
    if origin != "all":
        items = [it for it in items if str(it.get("origin") or "cxo").lower() == origin]
    items.sort(key=lambda x: (str(x.get("lane") or ""), str(x.get("origin") or ""), str(x.get("id") or "")))
    return items


def upsert_entry(
    entry_id: str,
    *,
    lane: str,
    kind: str,
    title: str,
    origin: str = "cxo",
    order_ref: str | None = None,
    schedule: str | None = None,
    target: str | None = None,
    enabled: bool = True,
    approved_card: str | None = None,
    seed_path: Path = DEFAULT_SEED_PATH,
    store_path: Path = DEFAULT_STORE_PATH,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    eid = str(entry_id or "").strip().lower()
    if not _SLUG_RE.fullmatch(eid):
        raise RoutineRegistryError(f"invalid entry id {entry_id!r} (use [a-z0-9][a-z0-9_-]{{1,63}})")
    clean_lane = str(lane or "").strip().lower()
    lanes = valid_lanes()
    if clean_lane not in lanes:
        raise RoutineRegistryError(f"invalid lane {lane!r} (expected one of {sorted(lanes)})")
    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in VALID_KINDS:
        raise RoutineRegistryError(f"invalid kind {kind!r} (expected one of {VALID_KINDS})")
    clean_origin = str(origin or "cxo").strip().lower()
    if clean_origin not in VALID_ORIGINS:
        raise RoutineRegistryError(f"invalid origin {origin!r} (expected one of {VALID_ORIGINS})")
    clean_title = str(title or "").strip()
    if not clean_title or len(clean_title) > 200:
        raise RoutineRegistryError("title must be 1..200 chars")
    clean_ref = str(order_ref or "").strip() or None
    if clean_origin == "ceo" and (not clean_ref or not _ORDER_REF_RE.fullmatch(clean_ref)):
        raise RoutineRegistryError(
            "--order-ref is required for --origin ceo (Q-/RUN-/O-/CO-/tg-<digits>/ceo-...)"
        )

    caller_role = str(env.get("CXO_ROLE") or "").strip().lower()
    unlocked = has_ceo_unlock(approved_card, env)
    if caller_role not in lanes and not unlocked:
        raise RoutineRegistryForbidden(
            f"routine_registry upsert requires a C-level CXO_ROLE (got {caller_role or 'unset'!r})"
        )
    if not unlocked and caller_role != clean_lane:
        raise RoutineRegistryForbidden(
            f"cross-lane mutation refused: caller '{caller_role}' cannot modify lane '{clean_lane}'"
        )

    seed = load_seed_entries(seed_path)
    with _store_lock(store_path):
        overrides = _read_overrides_unlocked(store_path)
        existing = overrides.get(eid) if (eid in overrides and not overrides[eid].get("deleted")) else seed.get(eid)
        used_card: str | None = None
        if existing is not None:
            existing_lane = str(existing.get("lane") or "").lower()
            if not unlocked and caller_role != existing_lane:
                raise RoutineRegistryForbidden(
                    f"cross-lane mutation refused: '{eid}' belongs to lane '{existing_lane}'"
                )
            if str(existing.get("origin") or "cxo") == "ceo":
                used_card = _require_ceo_unlock("modified", eid, approved_card, env)
        elif clean_origin == "ceo":
            used_card = _require_ceo_unlock("created with origin=ceo", eid, approved_card, env)

        record: dict[str, Any] = {
            "id": eid,
            "lane": clean_lane,
            "kind": clean_kind,
            "origin": clean_origin,
            "order_ref": clean_ref if clean_ref is not None else (existing.get("order_ref") if existing else None),
            "title": clean_title,
            "schedule": str(schedule).strip() if schedule is not None else (existing.get("schedule") if existing else None),
            "target": str(target).strip() if target is not None else (existing.get("target") if existing else None),
            "enabled": bool(enabled),
            "locked": clean_origin == "ceo",
            "updated_by": caller_role or "ceo-run-card",
            "updated_at": _utc_now_iso(),
        }
        if used_card:
            record["last_approved_card"] = used_card
        overrides[eid] = record
        _write_overrides_unlocked(store_path, overrides)
        return record


def delete_entry(
    entry_id: str,
    *,
    approved_card: str | None = None,
    seed_path: Path = DEFAULT_SEED_PATH,
    store_path: Path = DEFAULT_STORE_PATH,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    eid = str(entry_id or "").strip().lower()
    if not _SLUG_RE.fullmatch(eid):
        raise RoutineRegistryError(f"invalid entry id {entry_id!r}")
    lanes = valid_lanes()
    caller_role = str(env.get("CXO_ROLE") or "").strip().lower()
    unlocked = has_ceo_unlock(approved_card, env)
    if caller_role not in lanes and not unlocked:
        raise RoutineRegistryForbidden(
            f"routine_registry delete requires a C-level CXO_ROLE (got {caller_role or 'unset'!r})"
        )

    seed = load_seed_entries(seed_path)
    with _store_lock(store_path):
        overrides = _read_overrides_unlocked(store_path)
        in_seed = eid in seed
        ov = overrides.get(eid)
        existing = ov if (ov is not None and not ov.get("deleted")) else seed.get(eid)
        if existing is None:
            raise RoutineRegistryError(f"routine entry not found: {eid}")
        existing_lane = str(existing.get("lane") or "").lower()
        if not unlocked and caller_role != existing_lane:
            raise RoutineRegistryForbidden(
                f"cross-lane delete refused: '{eid}' belongs to lane '{existing_lane}'"
            )
        used_card: str | None = None
        if str(existing.get("origin") or "cxo") == "ceo":
            used_card = _require_ceo_unlock("deleted", eid, approved_card, env)
        if in_seed:
            tombstone: dict[str, Any] = {
                "id": eid,
                "lane": existing_lane,
                "origin": str(existing.get("origin") or "ceo"),
                "deleted": True,
                "deleted_by": caller_role or "ceo-run-card",
                "deleted_at": _utc_now_iso(),
            }
            if used_card:
                tombstone["approved_card"] = used_card
            overrides[eid] = tombstone
        else:
            overrides.pop(eid, None)
        _write_overrides_unlocked(store_path, overrides)
        return {"ok": True, "deleted_id": eid, "approved_card": used_card}
