#!/usr/bin/env python3
"""Close specified LINE care_outbox rows and pending @mooniex escalations without sending anything.

Dry-run by default: prints row counts and states only (never prints customer names, IDs, or text).
Pass `--go` to apply the updates.

Example (CTO runs on Contabo):
    .venv/bin/python tools/care_close_rows.py --bl-outbox 33,60,62,64,65 --ref Q-20261225-0105-c788
    .venv/bin/python tools/care_close_rows.py --bl-outbox 33,60,62,64,65 --mooniex-pending-before-exclude-ts 2026-12-18T20:27 --ref Q-20261225-0105-c788 --go
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BL_DB = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/care_bl_runtime.db")
MOONIEX_DB = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/care_runtime.db")


def _parse_ids(raw: str) -> list[int]:
    return [int(x.strip()) for x in raw.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bl-db", default=str(BL_DB))
    ap.add_argument("--mooniex-db", default=str(MOONIEX_DB))
    ap.add_argument("--bl-outbox", default="", help="Comma-separated care_outbox IDs to mark dropped (never touches sent)")
    ap.add_argument(
        "--mooniex-exclude-ts",
        default="2026-12-18T20:27",
        help="ISO minute prefix (UTC) of the @mooniex escalation to keep pending (default: 19 Dec 03:27 TH)",
    )
    ap.add_argument("--close-mooniex-pending", action="store_true", help="Close pending @mooniex escalations except --mooniex-exclude-ts")
    ap.add_argument("--ref", default="Q-20261225-0105-c788", help="Approval reference recorded in last_error")
    ap.add_argument("--go", action="store_true", help="Apply updates (default: dry-run)")
    args = ap.parse_args(argv)

    now = datetime.now(timezone.utc).isoformat()
    report: dict[str, object] = {"dry_run": not args.go, "ref": args.ref}

    bl_ids = _parse_ids(args.bl_outbox)
    if bl_ids:
        conn = sqlite3.connect(args.bl_db)
        try:
            ph = ",".join("?" for _ in bl_ids)
            rows = conn.execute(
                f"SELECT id, state FROM care_outbox WHERE id IN ({ph}) ORDER BY id",
                bl_ids,
            ).fetchall()
            to_close = [rid for rid, st in rows if st != "sent"]
            report["bl_outbox"] = {"found": {str(r): s for r, s in rows}, "would_close": to_close}
            if args.go and to_close:
                cph = ",".join("?" for _ in to_close)
                conn.execute(
                    f"UPDATE care_outbox SET state='dropped', last_error=?, updated_at=? WHERE id IN ({cph}) AND state!='sent'",
                    [f"closed_without_send_{args.ref}", now, *to_close],
                )
                conn.commit()
                report["bl_outbox_closed"] = len(to_close)
        finally:
            conn.close()

    if args.close_mooniex_pending:
        conn = sqlite3.connect(args.mooniex_db)
        try:
            pending = conn.execute(
                "SELECT e.round_id, e.customer_id, MIN(q.received_at) "
                "FROM care_escalations e "
                "LEFT JOIN care_queue q ON q.customer_id = e.customer_id "
                "WHERE e.state = 'pending' "
                "GROUP BY e.round_id, e.customer_id"
            ).fetchall()
            keep_ts = str(args.mooniex_exclude_ts or "").strip()
            to_close_esc = [
                (rid, cid)
                for rid, cid, first_ts in pending
                if not (keep_ts and first_ts and str(first_ts).startswith(keep_ts))
                and not (keep_ts and str(rid).startswith(keep_ts))
            ]
            report["mooniex_pending"] = {
                "total_pending": len(pending),
                "kept_excluded": len(pending) - len(to_close_esc),
                "would_close": len(to_close_esc),
            }
            if args.go and to_close_esc:
                for rid, cid in to_close_esc:
                    conn.execute(
                        "UPDATE care_escalations SET state='resolved' WHERE round_id=? AND customer_id=? AND state='pending'",
                        (rid, cid),
                    )
                conn.commit()
                report["mooniex_escalations_closed"] = len(to_close_esc)
        finally:
            conn.close()

    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
