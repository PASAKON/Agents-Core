#!/usr/bin/env python3
"""Sponsor payment proof workflow & cash-basis receipt issuer (`public.sponsor_deals`).

Enforces the strict 3-step lifecycle (plus non-destructive `VOIDED`):
  QUOTED_UNPAID -> PROOF_RECEIVED -> PAID_RECOGNIZED (-> VOIDED with reason, keeping receipt_no)

CTO amendments enforced in code AND DDL (`docs/design/sponsor-proof-ddl.sql`):
  1. Receipt numbers: `REC` + `YYYYMM` + 4 digits, restarting each Bangkok month via
     `public.sponsor_receipt_counters` incremented inside the same transaction as PAID_RECOGNIZED.
  2. Withholding tax: `wht_amount` (default 0, >= 0). `issue-receipt` requires same currency
     AND `confirmed_amount + wht_amount == quoted_amount` (Decimal exact); anything else stops.
  3. Approve card verification: requires `via == 'operator_passkey_session'`, `choice == 0`,
     and local slip SHA-256 matching `answer.payment_proof_confirm.slip_sha256`.
  4. Private Drive archival: folder ID comes EXCLUSIVELY from `private_meta.json`
     (`drive_folders.payment_slips`), zero sharing link, verified by `md5Checksum` read-back.
  5. `VOIDED` requires a non-empty reason and keeps `receipt_no` (never reused, never deleted).
  6. Revenue query filters `WHERE status = 'PAID_RECOGNIZED'` exclusively.

Privacy: zero hardcoded folder IDs, client names, real amounts, or bank details in this file.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping, Protocol

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import care_drive_file as cdf  # noqa: E402

DEFAULT_PRIVATE_META = Path("/opt/MoonieXHQ/Work/cfo-pdf-suite/private_meta.json")
TH_TZ = timezone(timedelta(hours=7))
VALID_CURRENCIES = ("THB", "USD")
MD5_RE = re.compile(r"^[0-9a-f]{32}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RECEIPT_RE = re.compile(r"^REC[0-9]{6}[0-9]{4}$")
MONTH_KEY_RE = re.compile(r"^[0-9]{6}$")
QUANT = Decimal("0.01")


def _parse_money(raw: Any, *, allow_zero: bool = False) -> Decimal:
    try:
        dec = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError("invalid_amount") from exc
    if not dec.is_finite():
        raise ValueError("invalid_amount")
    dec = dec.quantize(QUANT, rounding=ROUND_HALF_UP)
    if allow_zero:
        if dec < 0:
            raise ValueError("negative_amount")
    else:
        if dec <= 0:
            raise ValueError("non_positive_amount")
    return dec


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_payment_slips_folder_id(private_meta_path: Path = DEFAULT_PRIVATE_META) -> str:
    """Load private `drive_folders.payment_slips` ID exclusively from runtime private_meta.json."""
    p = Path(private_meta_path)
    if not p.is_file():
        raise ValueError("private_meta_missing")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("private_meta_invalid_json") from exc
    folders = data.get("drive_folders") if isinstance(data, Mapping) else None
    fid = str((folders or {}).get("payment_slips") or "").strip() if isinstance(folders, Mapping) else ""
    if not fid:
        raise ValueError("payment_slips_folder_missing")
    return fid


def format_receipt_no(month_key: str, seq: int) -> str:
    if not MONTH_KEY_RE.fullmatch(month_key):
        raise ValueError("invalid_month_key")
    if not (1 <= int(seq) <= 9999):
        raise ValueError("receipt_seq_exhausted")
    return f"REC{month_key}{int(seq):04d}"


def validate_approved_proof_card(card: Mapping[str, Any], *, expected_card_id: str) -> dict[str, Any]:
    """Verify an answered payment_proof RunCard came from operator_passkey_session with slip_sha256."""
    if not isinstance(card, Mapping) or str(card.get("id") or "") != expected_card_id:
        raise ValueError("card_not_found")
    if str(card.get("status") or "") != "answered":
        raise ValueError("card_not_answered")
    if str(card.get("template") or "") != "payment_proof":
        raise ValueError("wrong_card_template")
    ans = card.get("answer")
    if not isinstance(ans, Mapping):
        raise ValueError("card_missing_answer")
    if str(ans.get("via") or "") != "operator_passkey_session":
        raise ValueError("answer_not_operator_passkey")
    if ans.get("choice") != 0:
        raise ValueError("proof_not_approved")
    confirm = ans.get("payment_proof_confirm")
    if not isinstance(confirm, Mapping):
        raise ValueError("missing_proof_confirmation")
    confirmed_amount = _parse_money(confirm.get("confirmed_amount"), allow_zero=False)
    wht_amount = _parse_money(confirm.get("wht_amount", "0"), allow_zero=True)
    currency = str(confirm.get("confirmed_currency") or "").strip().upper()
    if currency not in VALID_CURRENCIES:
        raise ValueError("invalid_currency")
    slip_sha256 = str(confirm.get("slip_sha256") or "").strip().lower()
    if not SHA256_RE.fullmatch(slip_sha256):
        raise ValueError("invalid_slip_sha256")
    raw_answered_at = str(ans.get("answered_at") or "").strip()
    if not raw_answered_at:
        raise ValueError("missing_answered_at")
    try:
        confirmed_at = datetime.fromisoformat(raw_answered_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid_answered_at") from exc
    if confirmed_at.tzinfo is None:
        raise ValueError("invalid_answered_at")
    confirmed_at = confirmed_at.astimezone(timezone.utc)
    pp = card.get("payment_proof")
    if not isinstance(pp, Mapping):
        raise ValueError("missing_card_payment_proof")
    card_quote_no = str(pp.get("quote_no") or "").strip()
    if not card_quote_no:
        raise ValueError("missing_card_quote_no")
    card_expected_amount = _parse_money(pp.get("expected_amount"), allow_zero=False)
    card_expected_currency = str(pp.get("expected_currency") or "").strip().upper()
    if card_expected_currency not in VALID_CURRENCIES:
        raise ValueError("invalid_card_currency")
    return {
        "card_quote_no": card_quote_no,
        "card_expected_amount": card_expected_amount,
        "card_expected_currency": card_expected_currency,
        "confirmed_amount": confirmed_amount,
        "wht_amount": wht_amount,
        "confirmed_currency": currency,
        "slip_sha256": slip_sha256,
        "confirmed_at": confirmed_at,
    }


class SponsorStore(Protocol):
    def get_deal(self, quote_no: str) -> dict[str, Any] | None: ...
    def find_by_proof_card(self, card_id: str) -> dict[str, Any] | None: ...
    def find_by_slip_sha256(self, slip_sha256: str) -> dict[str, Any] | None: ...
    def create_quote(self, quote_no: str, sponsor_label: str, quoted_amount: Decimal, currency: str, now_utc: datetime) -> dict[str, Any]: ...
    def record_proof(
        self,
        quote_no: str,
        *,
        card_id: str,
        confirmed_at: datetime,
        confirmed_amount: Decimal,
        wht_amount: Decimal,
        confirmed_currency: str,
        slip_drive_file_id: str,
        slip_md5: str,
        slip_sha256: str,
        wht50_drive_file_id: str | None,
        wht50_md5: str | None,
        now_utc: datetime,
    ) -> dict[str, Any]: ...
    def issue_receipt_tx(self, quote_no: str, month_key: str, now_utc: datetime) -> dict[str, Any]: ...
    def void_deal(self, quote_no: str, reason: str, now_utc: datetime) -> dict[str, Any]: ...
    def list_recognized_revenue(self, start: date, end: date) -> list[dict[str, Any]]: ...


class PostgresSponsorStore:
    """Direct Postgres hub store for `public.sponsor_deals` and `public.sponsor_receipt_counters`."""

    def __init__(self, db_url: str | None = None) -> None:
        url = (db_url or os.environ.get("ORG_DB_URL") or "").strip()
        if not url:
            raise RuntimeError("ORG_DB_URL_missing")
        import psycopg  # noqa: PLC0415
        from psycopg.rows import dict_row  # noqa: PLC0415

        self._psycopg = psycopg
        self._dict_row = dict_row
        self._url = url

    def _conn(self):
        return self._psycopg.connect(self._url, connect_timeout=5, row_factory=self._dict_row)

    def get_deal(self, quote_no: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM public.sponsor_deals WHERE quote_no=%s", (quote_no.strip(),))
                row = cur.fetchone()
                return dict(row) if row else None

    def find_by_proof_card(self, card_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM public.sponsor_deals WHERE proof_card_id=%s", (card_id.strip(),))
                row = cur.fetchone()
                return dict(row) if row else None

    def find_by_slip_sha256(self, slip_sha256: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM public.sponsor_deals WHERE slip_sha256=%s", (slip_sha256.strip().lower(),))
                row = cur.fetchone()
                return dict(row) if row else None

    def create_quote(
        self,
        quote_no: str,
        sponsor_label: str,
        quoted_amount: Decimal,
        currency: str,
        now_utc: datetime,
    ) -> dict[str, Any]:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.sponsor_deals
                        (quote_no, sponsor_label, quoted_amount, quoted_currency, status, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, 'QUOTED_UNPAID', %s, %s)
                    RETURNING *
                    """,
                    (quote_no.strip(), sponsor_label.strip(), quoted_amount, currency, now_utc, now_utc),
                )
                row = cur.fetchone()
            conn.commit()
        return dict(row)

    def record_proof(
        self,
        quote_no: str,
        *,
        card_id: str,
        confirmed_at: datetime,
        confirmed_amount: Decimal,
        wht_amount: Decimal,
        confirmed_currency: str,
        slip_drive_file_id: str,
        slip_md5: str,
        slip_sha256: str,
        wht50_drive_file_id: str | None,
        wht50_md5: str | None,
        now_utc: datetime,
    ) -> dict[str, Any]:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.sponsor_deals
                    SET status = 'PROOF_RECEIVED',
                        proof_card_id = %s,
                        proof_confirmed_at = %s,
                        confirmed_amount = %s,
                        wht_amount = %s,
                        confirmed_currency = %s,
                        slip_drive_file_id = %s,
                        slip_md5 = %s,
                        slip_sha256 = %s,
                        wht50_drive_file_id = %s,
                        wht50_md5 = %s,
                        updated_at = %s
                    WHERE quote_no = %s AND status = 'QUOTED_UNPAID'
                    RETURNING *
                    """,
                    (
                        card_id, confirmed_at, confirmed_amount, wht_amount, confirmed_currency,
                        slip_drive_file_id, slip_md5, slip_sha256,
                        wht50_drive_file_id, wht50_md5, now_utc, quote_no.strip(),
                    ),
                )
                row = cur.fetchone()
            conn.commit()
        if row is None:
            raise ValueError("deal_not_quoted_unpaid")
        return dict(row)

    def issue_receipt_tx(self, quote_no: str, month_key: str, now_utc: datetime) -> dict[str, Any]:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM public.sponsor_deals WHERE quote_no=%s FOR UPDATE", (quote_no.strip(),))
                deal = cur.fetchone()
                if deal is None:
                    raise ValueError("deal_not_found")
                if deal["status"] != "PROOF_RECEIVED":
                    raise ValueError("deal_not_proof_received")
                if not deal["slip_drive_file_id"] or not deal["slip_md5"]:
                    raise ValueError("missing_verified_slip")
                if str(deal["confirmed_currency"] or "").upper() != str(deal["quoted_currency"] or "").upper():
                    raise ValueError("currency_mismatch")
                confirmed = _parse_money(deal["confirmed_amount"])
                wht = _parse_money(deal["wht_amount"], allow_zero=True)
                quoted = _parse_money(deal["quoted_amount"])
                if confirmed + wht != quoted:
                    raise ValueError("amount_mismatch")

                # Monthly counter incremented atomically in the SAME transaction as PAID_RECOGNIZED.
                cur.execute(
                    """
                    INSERT INTO public.sponsor_receipt_counters (month_key, last_no, updated_at)
                    VALUES (%s, 1, %s)
                    ON CONFLICT (month_key) DO UPDATE
                    SET last_no = public.sponsor_receipt_counters.last_no + 1,
                        updated_at = EXCLUDED.updated_at
                    RETURNING last_no
                    """,
                    (month_key, now_utc),
                )
                seq = int(cur.fetchone()["last_no"])
                receipt_no = format_receipt_no(month_key, seq)
                cur.execute(
                    """
                    UPDATE public.sponsor_deals
                    SET status = 'PAID_RECOGNIZED',
                        receipt_no = %s,
                        paid_at = %s,
                        updated_at = %s
                    WHERE id = %s AND status = 'PROOF_RECEIVED'
                    RETURNING *
                    """,
                    (receipt_no, now_utc, now_utc, deal["id"]),
                )
                row = cur.fetchone()
            conn.commit()
        return dict(row)

    def void_deal(self, quote_no: str, reason: str, now_utc: datetime) -> dict[str, Any]:
        clean_reason = " ".join(str(reason or "").split()).strip()
        if not clean_reason:
            raise ValueError("void_reason_required")
        with self._conn() as conn:
            with conn.cursor() as cur:
                # Preserves receipt_no permanently so UNIQUE(receipt_no) forbids reuse.
                cur.execute(
                    """
                    UPDATE public.sponsor_deals
                    SET status = 'VOIDED',
                        void_reason = %s,
                        voided_at = %s,
                        updated_at = %s
                    WHERE quote_no = %s AND status <> 'VOIDED'
                    RETURNING *
                    """,
                    (clean_reason[:300], now_utc, now_utc, quote_no.strip()),
                )
                row = cur.fetchone()
            conn.commit()
        if row is None:
            raise ValueError("deal_not_found_or_already_voided")
        return dict(row)

    def list_recognized_revenue(self, start: date, end: date) -> list[dict[str, Any]]:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT quote_no, sponsor_label, receipt_no, quoted_amount, confirmed_amount,
                           wht_amount, quoted_currency, paid_at
                    FROM public.sponsor_deals
                    WHERE status = 'PAID_RECOGNIZED'
                      AND (paid_at AT TIME ZONE 'Asia/Bangkok')::date BETWEEN %s AND %s
                    ORDER BY paid_at, quote_no
                    """,
                    (start.isoformat(), end.isoformat()),
                )
                return [dict(r) for r in cur.fetchall()]


def _upload_private_and_verify(drive_ops: cdf.DriveOps, folder_id: str, path: Path, target_name: str) -> tuple[str, str]:
    local_md5 = cdf.file_md5(path).lower()
    existing = drive_ops.list_children(folder_id)
    chosen_name, match = cdf._pick_target_name(target_name, local_md5, existing)
    if match is not None and match.get("id"):
        fid = str(match["id"])
        got = str((drive_ops.get_file_meta(fid) or {}).get("md5Checksum") or "").strip().lower()
        if got == local_md5:
            return fid, local_md5
        raise ValueError("drive_existing_md5_mismatch")
    uploaded = drive_ops.upload_file(path, chosen_name, folder_id)
    fid = str(uploaded.get("id") or "").strip()
    if not fid:
        raise ValueError("drive_upload_no_id")
    got = str((drive_ops.get_file_meta(fid) or {}).get("md5Checksum") or "").strip().lower()
    if got != local_md5:
        try:
            drive_ops.rename_file(fid, f"BROKEN-{chosen_name}")
        except Exception:  # noqa: BLE001
            pass
        raise ValueError("drive_md5_mismatch")
    return fid, local_md5


def archive_proof(
    quote_no: str,
    card_id: str,
    slip_file: Path,
    *,
    wht50_file: Path | None = None,
    private_meta_path: Path = DEFAULT_PRIVATE_META,
    now_utc: datetime | None = None,
    store: SponsorStore | None = None,
    drive_ops: cdf.DriveOps | None = None,
    card_fetcher: Callable[[str], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify operator-answered card + slip SHA-256, upload privately to Drive, mark PROOF_RECEIVED."""
    if not Path(slip_file).is_file():
        raise ValueError("slip_file_missing")
    if wht50_file is not None and not Path(wht50_file).is_file():
        raise ValueError("wht50_file_missing")

    folder_id = load_payment_slips_folder_id(private_meta_path)
    if card_fetcher is not None:
        card = card_fetcher(card_id)
    else:
        from tools import ask_run  # noqa: PLC0415

        card = ask_run._unwrap(ask_run._call("GET", ask_run._record_path(card_id)))
    approved = validate_approved_proof_card(card, expected_card_id=card_id)

    actual_sha256 = _file_sha256(Path(slip_file))
    if actual_sha256 != approved["slip_sha256"]:
        raise ValueError("slip_sha256_mismatch")

    eff_store = store or PostgresSponsorStore()
    deal = eff_store.get_deal(quote_no)
    if deal is None:
        raise ValueError("deal_not_found")
    if deal["status"] != "QUOTED_UNPAID":
        raise ValueError("deal_not_quoted_unpaid")
    if approved["card_quote_no"] != quote_no.strip():
        raise ValueError("card_quote_mismatch")
    if approved["card_expected_amount"] != _parse_money(deal["quoted_amount"]):
        raise ValueError("card_expected_amount_mismatch")
    if approved["card_expected_currency"] != str(deal["quoted_currency"] or "").strip().upper():
        raise ValueError("card_expected_currency_mismatch")
    if eff_store.find_by_proof_card(card_id) is not None:
        raise ValueError("duplicate_proof_card")
    if eff_store.find_by_slip_sha256(actual_sha256) is not None:
        raise ValueError("duplicate_slip_sha256")

    eff_drive = drive_ops or cdf.RestDriveOps()
    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    slip_fid, slip_md5 = _upload_private_and_verify(
        eff_drive, folder_id, Path(slip_file), f"SLIP_{quote_no}_{Path(slip_file).name}",
    )
    wht50_fid: str | None = None
    wht50_md5: str | None = None
    if wht50_file is not None:
        wht50_fid, wht50_md5 = _upload_private_and_verify(
            eff_drive, folder_id, Path(wht50_file), f"WHT50_{quote_no}_{Path(wht50_file).name}",
        )

    confirmed_dt = approved["confirmed_at"]
    row = eff_store.record_proof(
        quote_no,
        card_id=card_id,
        confirmed_at=confirmed_dt,
        confirmed_amount=approved["confirmed_amount"],
        wht_amount=approved["wht_amount"],
        confirmed_currency=approved["confirmed_currency"],
        slip_drive_file_id=slip_fid,
        slip_md5=slip_md5,
        slip_sha256=actual_sha256,
        wht50_drive_file_id=wht50_fid,
        wht50_md5=wht50_md5,
        now_utc=eff_now,
    )
    return {"status": row["status"], "quote_no": quote_no, "slip_drive_file_id": slip_fid, "slip_md5": slip_md5, "wht50_drive_file_id": wht50_fid}


def issue_receipt(
    quote_no: str,
    *,
    now_utc: datetime | None = None,
    store: SponsorStore | None = None,
) -> dict[str, Any]:
    eff_now = datetime.now(timezone.utc) if now_utc is None else now_utc.astimezone(timezone.utc)
    month_key = eff_now.astimezone(TH_TZ).strftime("%Y%m")
    eff_store = store or PostgresSponsorStore()
    row = eff_store.issue_receipt_tx(quote_no, month_key, eff_now)
    return {"status": row["status"], "quote_no": quote_no, "receipt_no": row["receipt_no"], "month_key": month_key}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    pq = sub.add_parser("quote")
    pq.add_argument("--quote-no", required=True)
    pq.add_argument("--sponsor", required=True)
    pq.add_argument("--amount", required=True)
    pq.add_argument("--currency", required=True, choices=VALID_CURRENCIES)

    pa = sub.add_parser("archive-proof")
    pa.add_argument("--quote-no", required=True)
    pa.add_argument("--card-id", required=True)
    pa.add_argument("--slip-file", type=Path, required=True)
    pa.add_argument("--wht50-file", type=Path, default=None)
    pa.add_argument("--private-meta", type=Path, default=DEFAULT_PRIVATE_META)

    pi = sub.add_parser("issue-receipt")
    pi.add_argument("--quote-no", required=True)

    pv = sub.add_parser("void")
    pv.add_argument("--quote-no", required=True)
    pv.add_argument("--reason", required=True)

    pr = sub.add_parser("recognized-revenue")
    pr.add_argument("--from", dest="date_from", required=True)
    pr.add_argument("--to", dest="date_to", required=True)

    args = ap.parse_args(argv)
    now_utc = datetime.now(timezone.utc)
    try:
        if args.cmd == "quote":
            amt = _parse_money(args.amount)
            row = PostgresSponsorStore().create_quote(args.quote_no, args.sponsor, amt, args.currency, now_utc)
            print(json.dumps({"status": row["status"], "quote_no": row["quote_no"]}, ensure_ascii=False))
            return 0
        if args.cmd == "archive-proof":
            out = archive_proof(args.quote_no, args.card_id, args.slip_file, wht50_file=args.wht50_file, private_meta_path=args.private_meta, now_utc=now_utc)
            print(json.dumps(out, ensure_ascii=False))
            return 0
        if args.cmd == "issue-receipt":
            out = issue_receipt(args.quote_no, now_utc=now_utc)
            print(json.dumps(out, ensure_ascii=False))
            return 0
        if args.cmd == "void":
            row = PostgresSponsorStore().void_deal(args.quote_no, args.reason, now_utc)
            print(json.dumps({"status": row["status"], "quote_no": row["quote_no"], "receipt_no": row["receipt_no"]}, ensure_ascii=False))
            return 0
        d1 = date.fromisoformat(args.date_from)
        d2 = date.fromisoformat(args.date_to)
        rows = PostgresSponsorStore().list_recognized_revenue(d1, d2)
        print(json.dumps({"status": "ok", "count": len(rows)}, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        code = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print(json.dumps({"status": "error", "error": code[:120]}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
