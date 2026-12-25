#!/usr/bin/env python3
"""Close specified LINE care_outbox rows and explicit pending @mooniex escalations without sending anything.

Dry-run by default: prints row counts, states, and matched `round_id`s only (never prints customer
names, IDs, or text). Pass `--go` to apply the updates.

Example (CTO runs on Contabo):
    .venv/bin/python tools/care_close_rows.py --bl-outbox 33,60,62,64,65 \
      --mooniex-rounds 2026-12-02T13:00,2026-12-02T16:00,2026-12-03T14:00,2026-12-03T15:00,2026-12-07T16:00,2026-12-07T18:00,2026-12-07T19:00,2026-12-19T17:22 \
      --ref Q-20261225-0105-c788
    # add --go after verifying dry-run output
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


def _parse_prefixes(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bl-db", default=str(BL_DB))
    ap.add_argument("--mooniex-db", default=str(MOONIEX_DB))
    ap.add_argument("--bl-outbox", default="", help="Comma-separated care_outbox IDs to mark dropped (never touches sent)")
    ap.add_argument(
        "--mooniex-rounds",
        default="",
        help="Explicit comma-separated round_id minute prefixes to resolve; refuses if any prefix matches != 1 pending row",
    )
    ap.add_argument("--ref", default="Q-20261225-0105-c788", help="Approval reference recorded in last_error")
    ap.add_argument("--go", action="store_true", help="Apply updates (default: dry-run)")
    args = ap.parse_args(argv)

    now = datetime.now(timezone.utc).isoformat()
    report: dict[str, object] = {"dry_run": not args.go, "ref": args.ref}

    # Validate --mooniex-rounds FIRST before touching either database.
    round_prefixes = _parse_prefixes(args.mooniex_rounds)
    matched_mooniex: list[tuple[str, str]] = []
    if round_prefixes:
        conn = sqlite3.connect(args.mooniex_db)
        try:
            pending = conn.execute(
                "SELECT round_id, customer_id FROM care_escalations WHERE state = 'pending' ORDER BY round_id"
            ).fetchall()
        finally:
            conn.close()
        bad: list[dict[str, object]] = []
        seen_keys: set[tuple[str, str]] = set()
        for pfx in round_prefixes:
            hits = [(str(rid), str(cid)) for rid, cid in pending if str(rid).startswith(pfx)]
            if len(hits) != 1:
                bad.append({"prefix": pfx, "matches": len(hits)})
            else:
                key = hits[0]
                if key in seen_keys:
                    bad.append({"prefix": pfx, "matches": "duplicate"})
                else:
                    seen_keys.add(key)
                    matched_mooniex.append(key)
        if bad:
            report["ok"] = False
            report["error"] = "mooniex_round_prefix_mismatch"
            report["bad_prefixes"] = bad
            print(json.dumps(report, ensure_ascii=False))
            return 2
        report["mooniex_rounds"] = {
            "total_pending": len(pending),
            "would_close": len(matched_mooniex),
            "round_ids": [rid for rid, _cid in matched_mooniex],
        }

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

    if args.go and matched_mooniex:
        conn = sqlite3.connect(args.mooniex_db)
        try:
            for rid, cid in matched_mooniex:
                conn.execute(
                    "UPDATE care_escalations SET state='resolved' WHERE round_id=? AND customer_id=? AND state='pending'",
                    (rid, cid),
                )
            conn.commit()
            report["mooniex_escalations_closed"] = len(matched_mooniex)
        finally:
            conn.close()

    report["ok"] = True
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
