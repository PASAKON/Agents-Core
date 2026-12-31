"""Offline tests for docs/design/sponsor-proof-ddl.sql and tools/sponsor_proof.py.

100% synthetic test fixtures (zero real client names, amounts, or Drive folder IDs).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from tools import sponsor_proof as sp

TH = timezone(timedelta(hours=7))


class MemorySponsorStore:
    """SQLite mirror enforcing every CHECK and UNIQUE constraint of sponsor_deals + sponsor_receipt_counters."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.create_function("check_md5", 1, lambda v: 1 if (v is None or sp.MD5_RE.fullmatch(str(v))) else 0)
        self.conn.create_function("check_sha", 1, lambda v: 1 if (v is None or sp.SHA256_RE.fullmatch(str(v))) else 0)
        self.conn.create_function("check_rec", 1, lambda v: 1 if (v is None or sp.RECEIPT_RE.fullmatch(str(v))) else 0)
        self.conn.executescript(
            """
            CREATE TABLE sponsor_receipt_counters (
                month_key  TEXT PRIMARY KEY,
                last_no    INTEGER NOT NULL DEFAULT 0 CHECK (last_no >= 0 AND last_no <= 9999),
                updated_at TEXT NOT NULL
            );
            CREATE TABLE sponsor_deals (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                quote_no            TEXT NOT NULL UNIQUE,
                sponsor_label       TEXT NOT NULL,
                quoted_amount       INTEGER NOT NULL CHECK (quoted_amount > 0),
                quoted_currency     TEXT NOT NULL CHECK (quoted_currency IN ('THB', 'USD')),
                status              TEXT NOT NULL DEFAULT 'QUOTED_UNPAID'
                                    CHECK (status IN ('QUOTED_UNPAID', 'PROOF_RECEIVED', 'PAID_RECOGNIZED', 'VOIDED')),
                proof_card_id       TEXT UNIQUE,
                proof_confirmed_at  TEXT,
                confirmed_amount    INTEGER CHECK (confirmed_amount IS NULL OR confirmed_amount > 0),
                wht_amount          INTEGER NOT NULL DEFAULT 0 CHECK (wht_amount >= 0),
                confirmed_currency  TEXT CHECK (confirmed_currency IS NULL OR confirmed_currency IN ('THB', 'USD')),
                slip_drive_file_id  TEXT,
                slip_md5            TEXT CHECK (check_md5(slip_md5) = 1),
                slip_sha256         TEXT UNIQUE CHECK (check_sha(slip_sha256) = 1),
                wht50_drive_file_id TEXT,
                wht50_md5           TEXT CHECK (check_md5(wht50_md5) = 1),
                receipt_no          TEXT UNIQUE CHECK (check_rec(receipt_no) = 1),
                paid_at             TEXT,
                void_reason         TEXT,
                voided_at           TEXT,
                created_at          TEXT NOT NULL,
                updated_at          TEXT NOT NULL,
                CHECK (status NOT IN ('PROOF_RECEIVED', 'PAID_RECOGNIZED') OR (
                    proof_card_id IS NOT NULL AND proof_confirmed_at IS NOT NULL
                    AND confirmed_amount IS NOT NULL AND confirmed_currency IS NOT NULL
                    AND slip_drive_file_id IS NOT NULL AND slip_md5 IS NOT NULL
                )),
                CHECK (status <> 'PAID_RECOGNIZED' OR (
                    receipt_no IS NOT NULL AND paid_at IS NOT NULL
                    AND confirmed_currency = quoted_currency
                    AND confirmed_amount + wht_amount = quoted_amount
                )),
                CHECK (status <> 'VOIDED' OR (void_reason IS NOT NULL AND length(trim(void_reason)) > 0 AND voided_at IS NOT NULL)),
                CHECK ((wht50_drive_file_id IS NULL) = (wht50_md5 IS NULL))
            );
            """
        )

    @staticmethod
    def _cents(dec: Decimal) -> int:
        return int((dec * 100).to_integral_exact())

    def _row_to_dict(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["quoted_amount"] = f"{int(d['quoted_amount']) / 100:.2f}"
        if d.get("confirmed_amount") is not None:
            d["confirmed_amount"] = f"{int(d['confirmed_amount']) / 100:.2f}"
        d["wht_amount"] = f"{int(d['wht_amount']) / 100:.2f}"
        return d

    def get_deal(self, quote_no: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM sponsor_deals WHERE quote_no=?", (quote_no,)).fetchone()
        return self._row_to_dict(row)

    def find_by_proof_card(self, card_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM sponsor_deals WHERE proof_card_id=?", (card_id,)).fetchone()
        return self._row_to_dict(row)

    def find_by_slip_sha256(self, slip_sha256: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM sponsor_deals WHERE slip_sha256=?", (slip_sha256.lower(),)).fetchone()
        return self._row_to_dict(row)

    def create_quote(self, quote_no: str, sponsor_label: str, quoted_amount: Decimal, currency: str, now_utc: datetime) -> dict[str, Any]:
        self.conn.execute(
            "INSERT INTO sponsor_deals (quote_no, sponsor_label, quoted_amount, quoted_currency, status, created_at, updated_at) VALUES (?,?,?,?, 'QUOTED_UNPAID',?,?)",
            (quote_no, sponsor_label, self._cents(quoted_amount), currency, now_utc.isoformat(), now_utc.isoformat()),
        )
        self.conn.commit()
        return self.get_deal(quote_no)  # type: ignore[return-value]

    def record_proof(
        self, quote_no: str, *, card_id: str, confirmed_at: datetime, confirmed_amount: Decimal,
        wht_amount: Decimal, confirmed_currency: str, slip_drive_file_id: str, slip_md5: str,
        slip_sha256: str, wht50_drive_file_id: str | None, wht50_md5: str | None, now_utc: datetime,
    ) -> dict[str, Any]:
        cur = self.conn.execute(
            """
            UPDATE sponsor_deals SET status='PROOF_RECEIVED', proof_card_id=?, proof_confirmed_at=?,
                confirmed_amount=?, wht_amount=?, confirmed_currency=?, slip_drive_file_id=?, slip_md5=?,
                slip_sha256=?, wht50_drive_file_id=?, wht50_md5=?, updated_at=?
            WHERE quote_no=? AND status='QUOTED_UNPAID'
            """,
            (
                card_id, confirmed_at.isoformat(), self._cents(confirmed_amount), self._cents(wht_amount),
                confirmed_currency, slip_drive_file_id, slip_md5, slip_sha256,
                wht50_drive_file_id, wht50_md5, now_utc.isoformat(), quote_no,
            ),
        )
        self.conn.commit()
        if cur.rowcount == 0:
            raise ValueError("deal_not_quoted_unpaid")
        return self.get_deal(quote_no)  # type: ignore[return-value]

    def issue_receipt_tx(self, quote_no: str, month_key: str, now_utc: datetime) -> dict[str, Any]:
        deal = self.get_deal(quote_no)
        if deal is None:
            raise ValueError("deal_not_found")
        if deal["status"] != "PROOF_RECEIVED":
            raise ValueError("deal_not_proof_received")
        if deal["confirmed_currency"] != deal["quoted_currency"]:
            raise ValueError("currency_mismatch")
        if Decimal(str(deal["confirmed_amount"])) + Decimal(str(deal["wht_amount"])) != Decimal(str(deal["quoted_amount"])):
            raise ValueError("amount_mismatch")
        self.conn.execute(
            """
            INSERT INTO sponsor_receipt_counters (month_key, last_no, updated_at) VALUES (?, 1, ?)
            ON CONFLICT (month_key) DO UPDATE SET last_no = last_no + 1, updated_at = excluded.updated_at
            """,
            (month_key, now_utc.isoformat()),
        )
        seq = int(self.conn.execute("SELECT last_no FROM sponsor_receipt_counters WHERE month_key=?", (month_key,)).fetchone()[0])
        receipt_no = sp.format_receipt_no(month_key, seq)
        self.conn.execute(
            "UPDATE sponsor_deals SET status='PAID_RECOGNIZED', receipt_no=?, paid_at=?, updated_at=? WHERE quote_no=? AND status='PROOF_RECEIVED'",
            (receipt_no, now_utc.isoformat(), now_utc.isoformat(), quote_no),
        )
        self.conn.commit()
        return self.get_deal(quote_no)  # type: ignore[return-value]

    def void_deal(self, quote_no: str, reason: str, now_utc: datetime) -> dict[str, Any]:
        clean = " ".join(str(reason or "").split()).strip()
        if not clean:
            raise ValueError("void_reason_required")
        cur = self.conn.execute(
            "UPDATE sponsor_deals SET status='VOIDED', void_reason=?, voided_at=?, updated_at=? WHERE quote_no=? AND status<>'VOIDED'",
            (clean, now_utc.isoformat(), now_utc.isoformat(), quote_no),
        )
        self.conn.commit()
        if cur.rowcount == 0:
            raise ValueError("deal_not_found_or_already_voided")
        return self.get_deal(quote_no)  # type: ignore[return-value]

    def list_recognized_revenue(self, start: date, end: date) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM sponsor_deals WHERE status='PAID_RECOGNIZED' ORDER BY paid_at, quote_no").fetchall()
        out = []
        for r in rows:
            d = datetime.fromisoformat(r["paid_at"]).astimezone(TH).date()
            if start <= d <= end:
                out.append(dict(r))
        return out


class FakeDriveOps:
    def __init__(self, *, corrupt_md5: bool = False) -> None:
        self.corrupt_md5 = corrupt_md5
        self.files: dict[str, dict[str, Any]] = {}
        self.renamed: list[tuple[str, str]] = []
        self._n = 0

    def list_children(self, folder_id: str) -> list[dict[str, Any]]:
        return [v for v in self.files.values() if v["folder_id"] == folder_id]

    def upload_file(self, path: Path, name: str, folder_id: str) -> dict[str, Any]:
        self._n += 1
        fid = f"drv_{self._n}"
        md5 = hashlib.md5(path.read_bytes()).hexdigest()
        rec = {"id": fid, "name": name, "folder_id": folder_id, "md5Checksum": ("0" * 32 if self.corrupt_md5 else md5)}
        self.files[fid] = rec
        return dict(rec)

    def get_file_meta(self, fid: str) -> dict[str, Any]:
        return dict(self.files[fid])

    def rename_file(self, fid: str, new_name: str) -> None:
        self.files[fid]["name"] = new_name
        self.renamed.append((fid, new_name))


def _meta(tmp_path: Path) -> Path:
    p = tmp_path / "private_meta.json"
    p.write_text(json.dumps({"drive_folders": {"payment_slips": "fld_synth_slips"}}), encoding="utf-8")
    return p


def _card(
    cid: str,
    slip_sha: str,
    confirmed: str,
    wht: str = "0.00",
    currency: str = "THB",
    via: str = "operator_passkey_session",
    *,
    quote_no: str = "QT1",
    expected_amount: str | None = None,
    expected_currency: str | None = None,
    answered_at: str | None = "2027-01-10T03:00:00Z",
) -> dict[str, Any]:
    exp_amt = expected_amount if expected_amount is not None else str(Decimal(confirmed) + Decimal(wht))
    exp_cur = expected_currency if expected_currency is not None else currency
    ans: dict[str, Any] = {
        "via": via,
        "choice": 0,
        "payment_proof_confirm": {
            "confirmed_amount": confirmed,
            "wht_amount": wht,
            "confirmed_currency": currency,
            "slip_sha256": slip_sha,
        },
    }
    if answered_at is not None:
        ans["answered_at"] = answered_at
    return {
        "id": cid,
        "status": "answered",
        "template": "payment_proof",
        "payment_proof": {
            "quote_no": quote_no,
            "expected_amount": exp_amt,
            "expected_currency": exp_cur,
        },
        "answer": ans,
    }


def test_wht_receipt_monthly_restart_void_and_revenue_filter(tmp_path: Path):
    meta_path = _meta(tmp_path)
    store = MemorySponsorStore()
    drive = FakeDriveOps()
    slip1 = tmp_path / "slip1.png"
    slip1.write_bytes(b"\x89PNG\r\n\x1a\nSLIP1")
    sha1 = hashlib.sha256(slip1.read_bytes()).hexdigest()
    wht50 = tmp_path / "wht50.pdf"
    wht50.write_bytes(b"%PDF-1.4\nWHT50")

    jan = datetime(2027, 1, 10, 10, 0, tzinfo=TH)
    feb = datetime(2027, 2, 2, 10, 0, tzinfo=TH)

    # Quote 1: 1000.00 THB with WHT 30.00 + cash 970.00 = 1000.00 -> REC2027010001
    store.create_quote("QT1", "Synth Brand A", Decimal("1000.00"), "THB", jan)
    # Revenue excludes QUOTED_UNPAID.
    assert store.list_recognized_revenue(date(2027, 1, 1), date(2027, 2, 28)) == []

    sp.archive_proof(
        "QT1", "Q-20270110-0001-aaaa", slip1, wht50_file=wht50,
        private_meta_path=meta_path, now_utc=jan, store=store, drive_ops=drive,
        card_fetcher=lambda cid: _card(cid, sha1, "970.00", "30.00"),
    )
    # Revenue excludes PROOF_RECEIVED.
    assert store.list_recognized_revenue(date(2027, 1, 1), date(2027, 2, 28)) == []

    r1 = sp.issue_receipt("QT1", now_utc=jan, store=store)
    assert r1["receipt_no"] == "REC2027010001" and r1["status"] == "PAID_RECOGNIZED"

    # Quote 2 in same month -> REC2027010002; Quote 3 in next month -> restarts at REC2027020001!
    slip2 = tmp_path / "slip2.png"
    slip2.write_bytes(b"\x89PNG\r\n\x1a\nSLIP2")
    sha2 = hashlib.sha256(slip2.read_bytes()).hexdigest()
    store.create_quote("QT2", "Synth Brand B", Decimal("500.00"), "THB", jan)
    sp.archive_proof(
        "QT2", "Q-20270110-0002-bbbb", slip2,
        private_meta_path=meta_path, now_utc=jan, store=store, drive_ops=drive,
        card_fetcher=lambda cid: _card(cid, sha2, "500.00", "0.00", quote_no="QT2"),
    )
    assert sp.issue_receipt("QT2", now_utc=jan, store=store)["receipt_no"] == "REC2027010002"

    slip3 = tmp_path / "slip3.png"
    slip3.write_bytes(b"\x89PNG\r\n\x1a\nSLIP3")
    sha3 = hashlib.sha256(slip3.read_bytes()).hexdigest()
    store.create_quote("QT3", "Synth Brand C", Decimal("200.00"), "USD", feb)
    sp.archive_proof(
        "QT3", "Q-20270202-0003-cccc", slip3,
        private_meta_path=meta_path, now_utc=feb, store=store, drive_ops=drive,
        card_fetcher=lambda cid: _card(cid, sha3, "200.00", "0.00", currency="USD", quote_no="QT3"),
    )
    assert sp.issue_receipt("QT3", now_utc=feb, store=store)["receipt_no"] == "REC2027020001"

    # Voiding QT1 requires reason, keeps REC2027010001 permanently, and removes it from revenue.
    with pytest.raises(ValueError, match="void_reason_required"):
        store.void_deal("QT1", "   ", feb)
    voided = store.void_deal("QT1", "duplicate_invoice", feb)
    assert voided["status"] == "VOIDED" and voided["receipt_no"] == "REC2027010001"
    rev = store.list_recognized_revenue(date(2027, 1, 1), date(2027, 2, 28))
    assert [r["quote_no"] for r in rev] == ["QT2", "QT3"]


def test_mismatches_and_corrupt_drive_abort_without_allocating_receipt(tmp_path: Path):
    meta_path = _meta(tmp_path)
    store = MemorySponsorStore()
    drive = FakeDriveOps()
    slip = tmp_path / "slip.png"
    slip.write_bytes(b"\x89PNG\r\n\x1a\nSLIP")
    sha = hashlib.sha256(slip.read_bytes()).hexdigest()
    now = datetime(2027, 1, 15, 10, 0, tzinfo=TH)

    # Wrong slip sha256 -> refused.
    store.create_quote("QT_BAD_SHA", "Synth", Decimal("100.00"), "THB", now)
    with pytest.raises(ValueError, match="slip_sha256_mismatch"):
        sp.archive_proof(
            "QT_BAD_SHA", "Q-20270115-0001-aaaa", slip,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, "f" * 64, "100.00", quote_no="QT_BAD_SHA"),
        )

    # Non-operator answer -> refused.
    with pytest.raises(ValueError, match="answer_not_operator_passkey"):
        sp.archive_proof(
            "QT_BAD_SHA", "Q-20270115-0001-aaaa", slip,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha, "100.00", via="token", quote_no="QT_BAD_SHA"),
        )

    # Amount mismatch (confirmed + wht != quoted) -> stops without allocating receipt number.
    store.create_quote("QT_SHORT", "Synth", Decimal("1000.00"), "THB", now)
    sp.archive_proof(
        "QT_SHORT", "Q-20270115-0002-bbbb", slip,
        private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
        card_fetcher=lambda cid: _card(cid, sha, "950.00", "30.00", quote_no="QT_SHORT", expected_amount="1000.00"),
    )
    with pytest.raises(ValueError, match="amount_mismatch"):
        sp.issue_receipt("QT_SHORT", now_utc=now, store=store)
    assert store.get_deal("QT_SHORT")["receipt_no"] is None
    assert store.conn.execute("SELECT COUNT(*) FROM sponsor_receipt_counters").fetchone()[0] == 0

    # Corrupt Drive md5 read-back -> renames BROKEN- and keeps deal QUOTED_UNPAID.
    slip_bad = tmp_path / "slip_bad.png"
    slip_bad.write_bytes(b"\x89PNG\r\n\x1a\nSLIP_BAD")
    sha_bad = hashlib.sha256(slip_bad.read_bytes()).hexdigest()
    bad_drive = FakeDriveOps(corrupt_md5=True)
    with pytest.raises(ValueError, match="drive_md5_mismatch"):
        sp.archive_proof(
            "QT_BAD_SHA", "Q-20270115-0003-cccc", slip_bad,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=bad_drive,
            card_fetcher=lambda cid: _card(cid, sha_bad, "100.00", quote_no="QT_BAD_SHA"),
        )
    assert store.get_deal("QT_BAD_SHA")["status"] == "QUOTED_UNPAID"
    assert bad_drive.renamed and bad_drive.renamed[0][1].startswith("BROKEN-")


def test_archive_proof_binds_card_to_deal_enforces_uniqueness_and_requires_answered_at(tmp_path: Path):
    meta_path = _meta(tmp_path)
    store = MemorySponsorStore()
    drive = FakeDriveOps()
    slip_a = tmp_path / "slip_a.png"
    slip_a.write_bytes(b"\x89PNG\r\n\x1a\nSLIP_A")
    sha_a = hashlib.sha256(slip_a.read_bytes()).hexdigest()
    slip_b = tmp_path / "slip_b.png"
    slip_b.write_bytes(b"\x89PNG\r\n\x1a\nSLIP_B")
    sha_b = hashlib.sha256(slip_b.read_bytes()).hexdigest()
    now = datetime(2027, 1, 20, 10, 0, tzinfo=TH)

    store.create_quote("QT_A", "Synth A", Decimal("1000.00"), "THB", now)
    store.create_quote("QT_B", "Synth B", Decimal("1000.00"), "THB", now)

    # (a) Approval for quote A cannot mark quote B, and amount/currency mismatches refuse BEFORE upload.
    with pytest.raises(ValueError, match="card_quote_mismatch"):
        sp.archive_proof(
            "QT_B", "Q-20270120-0001-aaaa", slip_a,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha_a, "1000.00", quote_no="QT_A"),
        )
    with pytest.raises(ValueError, match="card_expected_amount_mismatch"):
        sp.archive_proof(
            "QT_B", "Q-20270120-0001-aaaa", slip_a,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha_a, "999.00", quote_no="QT_B", expected_amount="999.00"),
        )
    with pytest.raises(ValueError, match="card_expected_currency_mismatch"):
        sp.archive_proof(
            "QT_B", "Q-20270120-0001-aaaa", slip_a,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha_a, "1000.00", currency="USD", quote_no="QT_B", expected_currency="USD"),
        )
    assert drive.files == {}

    # (c) Missing or invalid answered_at refuses instead of falling back to now.
    with pytest.raises(ValueError, match="missing_answered_at"):
        sp.archive_proof(
            "QT_A", "Q-20270120-0001-aaaa", slip_a,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha_a, "1000.00", quote_no="QT_A", answered_at=None),
        )
    with pytest.raises(ValueError, match="invalid_answered_at"):
        sp.archive_proof(
            "QT_A", "Q-20270120-0001-aaaa", slip_a,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha_a, "1000.00", quote_no="QT_A", answered_at="not-a-timestamp"),
        )
    assert drive.files == {}

    # Archive QT_A cleanly -> 1 Drive file.
    sp.archive_proof(
        "QT_A", "Q-20270120-0001-aaaa", slip_a,
        private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
        card_fetcher=lambda cid: _card(cid, sha_a, "1000.00", quote_no="QT_A"),
    )
    assert len(drive.files) == 1

    # (b) Reusing card_id or slip_sha256 for QT_B is refused BEFORE Drive upload.
    with pytest.raises(ValueError, match="duplicate_proof_card"):
        sp.archive_proof(
            "QT_B", "Q-20270120-0001-aaaa", slip_b,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha_b, "1000.00", quote_no="QT_B"),
        )
    with pytest.raises(ValueError, match="duplicate_slip_sha256"):
        sp.archive_proof(
            "QT_B", "Q-20270120-0002-bbbb", slip_a,
            private_meta_path=meta_path, now_utc=now, store=store, drive_ops=drive,
            card_fetcher=lambda cid: _card(cid, sha_a, "1000.00", quote_no="QT_B"),
        )
    assert len(drive.files) == 1

    # Direct DB UNIQUE constraint enforcement in SQLite mirror.
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "UPDATE sponsor_deals SET proof_card_id='Q-20270120-0001-aaaa' WHERE quote_no='QT_B'"
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "UPDATE sponsor_deals SET slip_sha256=? WHERE quote_no='QT_B'", (sha_a,)
        )
    store.conn.rollback()


def test_ddl_contains_required_invariants():
    ddl = (Path(__file__).resolve().parent.parent / "docs" / "design" / "sponsor-proof-ddl.sql").read_text(encoding="utf-8")
    assert "sponsor_receipt_counters" in ddl
    assert "proof_card_id      TEXT UNIQUE" in ddl
    assert "slip_sha256        TEXT UNIQUE" in ddl
    assert "confirmed_amount + wht_amount = quoted_amount" in ddl
    assert "chk_sponsor_voided" in ddl
    assert "chk_sponsor_proof_received" in ddl
    assert "PAID_RECOGNIZED" in ddl
