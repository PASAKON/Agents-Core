#!/usr/bin/env python3
"""CLI for D011 Phase 1 Blameless C-Level Warning & Recurrence-Prevention Ledger.

Subcommands (read-only / synthetic only in Phase 1 — zero real warnings issued):
  show [--role <r> | --all] [--json]
  verify-chain [--jsonl <path>]
  run-synthetic-suite [--out <json_path>]
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import warning_ledger_core as wlc  # noqa: E402


def _write_json_0644_nofollow(out_path: Path, payload: dict[str, Any]) -> None:
    if out_path.parent.is_symlink() or out_path.is_symlink():
        raise PermissionError(f"refused symlink write target: {out_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        st = os.lstat(out_path)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"refused non-regular write target: {out_path}")
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".tmp", dir=str(out_path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, out_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_db_service() -> wlc.WarningLedgerService | None:
    db_url = os.environ.get("ORG_DB_URL", "").strip()
    if not db_url:
        return None
    import psycopg  # noqa: PLC0415

    conn = psycopg.connect(db_url)
    return wlc.WarningLedgerService(wlc.PostgresWarningStore(conn))


def _resolve_show_scope(args: argparse.Namespace) -> tuple[str | None, bool]:
    caller_role = wlc._normalize_role(os.environ.get("CXO_ROLE"))
    if args.all:
        if caller_role not in wlc.PRIVILEGED_READ_ALL_ROLES:
            raise PermissionError(f"--all permitted only for {sorted(wlc.PRIVILEGED_READ_ALL_ROLES)}")
        return None, True
    if args.role:
        req_role = wlc._normalize_role(args.role)
        if caller_role and caller_role not in wlc.PRIVILEGED_READ_ALL_ROLES and req_role != caller_role:
            raise PermissionError(f"role {caller_role!r} may only read its own warnings")
        return req_role, False
    if not caller_role:
        raise PermissionError("specify --role <role> or set CXO_ROLE")
    return caller_role, False


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="D011 Phase 1 Blameless Warning Ledger CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("show", help="read-only warning view (defaults to caller CXO_ROLE)")
    ps.add_argument("--role", default=None)
    ps.add_argument("--all", action="store_true")
    ps.add_argument("--json", action="store_true")

    pv = sub.add_parser("verify-chain", help="verify tamper-evident hash chain of JSONL audit mirror")
    pv.add_argument("--jsonl", default=str(wlc.DEFAULT_AUDIT_JSONL_PATH))

    pr = sub.add_parser("run-synthetic-suite", help="run D011 Phase 1 offline CAWO suite (D1..D7, 20 look-alikes, S1..S8, 0 real warnings)")
    pr.add_argument("--out", default=None)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "show":
        try:
            role_key, include_all = _resolve_show_scope(args)
        except PermissionError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        svc = _load_db_service()
        rows = svc.show(role_key=role_key, include_all=include_all) if svc is not None else []
        payload = {"ok": True, "phase": 1, "warnings": rows, "source": "postgres_hub" if svc else "empty_phase1"}
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0

    if args.cmd == "verify-chain":
        ok, count, reason = wlc.verify_jsonl_mirror(Path(args.jsonl))
        print(json.dumps({"ok": ok, "events": count, "reason": reason}, ensure_ascii=False))
        return 0 if ok else 1

    if args.cmd == "run-synthetic-suite":
        report = wlc.run_synthetic_suite()
        if args.out:
            _write_json_0644_nofollow(Path(args.out), report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
