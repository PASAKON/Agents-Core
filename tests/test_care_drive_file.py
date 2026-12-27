"""Offline unit tests for tools/care_drive_file.py (PM-20261227-039).

Uses ONLY synthetic placeholder names/ids and an in-memory fake DriveOps backend.
Never touches Google Drive, never deletes local files, and never creates sharing links.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tools.care_drive_file import (
    CUSTOMERS_FOLDER_NAME,
    FOLDER_MIME,
    PROJECT_MOONIEX_ID,
    FilingError,
    FilingItem,
    customer_folder_name,
    file_care_media,
    main,
    parse_row_json,
    sanitize_display_name,
)


class FakeDrive:
    def __init__(self, *, corrupt_md5_once: bool = False) -> None:
        self._seq = 0
        self.nodes: dict[str, dict[str, Any]] = {
            PROJECT_MOONIEX_ID: {"id": PROJECT_MOONIEX_ID, "name": "MOONIEX", "parent": None, "mimeType": FOLDER_MIME}
        }
        self.corrupt_md5_once = corrupt_md5_once
        self.create_calls = 0
        self.upload_calls = 0
        self.rename_calls: list[tuple[str, str]] = []
        self.delete_calls = 0
        self.share_calls = 0

    def _new_id(self) -> str:
        self._seq += 1
        return f"fake-id-{self._seq:04d}"

    def list_children(self, parent_id: str) -> list[dict[str, Any]]:
        return [
            {k: v for k, v in n.items() if k != "parent"}
            for n in self.nodes.values()
            if n["parent"] == parent_id
        ]

    def create_folder(self, parent_id: str, name: str) -> str:
        self.create_calls += 1
        fid = self._new_id()
        self.nodes[fid] = {"id": fid, "name": name, "parent": parent_id, "mimeType": FOLDER_MIME}
        return fid

    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict[str, Any]:
        self.upload_calls += 1
        fid = self._new_id()
        raw = local_path.read_bytes()
        digest = hashlib.md5(raw).hexdigest()
        if self.corrupt_md5_once:
            digest = "0" * 32
            self.corrupt_md5_once = False
        self.nodes[fid] = {
            "id": fid,
            "name": name,
            "parent": parent_id,
            "mimeType": "application/octet-stream",
            "size": str(len(raw)),
            "md5Checksum": digest,
        }
        return {"id": fid, "name": name}

    def get_file_meta(self, file_id: str) -> dict[str, Any]:
        return {k: v for k, v in self.nodes[file_id].items() if k != "parent"}

    def rename_file(self, file_id: str, new_name: str) -> dict[str, Any]:
        self.rename_calls.append((file_id, new_name))
        self.nodes[file_id]["name"] = new_name
        return self.get_file_meta(file_id)


def test_folder_naming_and_sanitization() -> None:
    assert sanitize_display_name("Demo/Trader:*?") == "Demo Trader"
    assert sanitize_display_name("   ") == "Customer"
    assert customer_folder_name("Demo Trader", "U0000000000000000000000000012ab34") == "Demo Trader · 12ab34"
    with pytest.raises(FilingError):
        customer_folder_name("Demo", "abc")


def test_dry_run_default_writes_nothing_and_cli_defaults_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    img = tmp_path / "line-1001.jpg"
    img.write_bytes(b"fake-image-bytes")
    drive = FakeDrive()

    res = file_care_media(
        customer_id="U00000000000000000000000000abcdef",
        display_name="Demo Trader",
        items=[FilingItem(local_path=img, kind="media")],
        caller="ingest",
        dry_run=True,
        drive=drive,
    )
    assert res["ok"] is True
    assert res["dry_run"] is True
    assert res["results"][0]["status"] == "dry_run_upload"
    assert res["results"][0]["target_path"] == "PROJECT/MOONIEX/CUSTOMERS/Demo Trader · abcdef/Media/line-1001.jpg"
    assert drive.create_calls == 0 and drive.upload_calls == 0

    rc = main(["--customer-id", "U00000000000000000000000000abcdef", "--display-name", "Demo Trader", "--file", str(img)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True and out["results"][0]["status"] == "dry_run"


def test_upload_idempotent_versioning_and_payments_folder(tmp_path: Path) -> None:
    f_media = tmp_path / "shot.png"
    f_pay = tmp_path / "slip.jpg"
    f_media.write_bytes(b"v1-media")
    f_pay.write_bytes(b"pay-slip-1")
    drive = FakeDrive()

    # First run creates CUSTOMERS, customer folder, Media/, Payments/, and uploads both.
    r1 = file_care_media(
        customer_id="U00000000000000000000000000999999",
        display_name="Sample User",
        items=[
            FilingItem(local_path=f_media, kind="media"),
            FilingItem(local_path=f_pay, kind="payment"),
        ],
        caller="care_send",
        dry_run=False,
        drive=drive,
    )
    assert r1["ok"] is True
    assert [x["status"] for x in r1["results"]] == ["uploaded_verified", "uploaded_verified"]
    assert drive.upload_calls == 2
    assert r1["results"][0]["target_path"].endswith("/Media/shot.png")
    assert r1["results"][1]["target_path"].endswith("/Payments/slip.jpg")
    # Local files are never deleted.
    assert f_media.is_file() and f_pay.is_file()

    # Second run with identical bytes skips both (idempotent) even if display name changed.
    r2 = file_care_media(
        customer_id="U00000000000000000000000000999999",
        display_name="Sample User Renamed",
        items=[
            FilingItem(local_path=f_media, kind="media"),
            FilingItem(local_path=f_pay, kind="payment"),
        ],
        caller="ingest",
        dry_run=False,
        drive=drive,
    )
    assert r2["ok"] is True
    assert [x["status"] for x in r2["results"]] == ["skipped_same_md5", "skipped_same_md5"]
    assert drive.upload_calls == 2
    assert r2["customer_folder_id"] == r1["customer_folder_id"]

    # Changed bytes under the same filename keep v1 and upload as _v2 (Rule 11).
    f_media.write_bytes(b"v2-media-different")
    r3 = file_care_media(
        customer_id="U00000000000000000000000000999999",
        display_name="Sample User",
        items=[FilingItem(local_path=f_media, kind="media")],
        caller="ingest",
        dry_run=False,
        drive=drive,
    )
    assert r3["ok"] is True
    assert r3["results"][0]["status"] == "uploaded_verified"
    assert r3["results"][0]["target_name"] == "shot_v2.png"
    assert drive.upload_calls == 3
    assert drive.delete_calls == 0 and drive.share_calls == 0


def test_md5_mismatch_renames_broken_and_never_deletes(tmp_path: Path) -> None:
    f = tmp_path / "receipt.jpg"
    f.write_bytes(b"real-bytes")
    drive = FakeDrive(corrupt_md5_once=True)

    res = file_care_media(
        customer_id="U00000000000000000000000000fedcba",
        display_name="Test Account",
        items=[FilingItem(local_path=f, kind="payment")],
        caller="ingest",
        dry_run=False,
        drive=drive,
    )
    assert res["ok"] is False
    assert res["results"][0]["status"] == "broken_md5_mismatch"
    assert res["results"][0]["renamed_to"] == "BROKEN-receipt.jpg"
    assert drive.rename_calls == [(res["results"][0]["file_id"], "BROKEN-receipt.jpg")]
    assert drive.delete_calls == 0
    assert f.is_file()


def test_unauthorized_caller_and_ambiguous_suffix_refused(tmp_path: Path) -> None:
    f = tmp_path / "a.png"
    f.write_bytes(b"abc")
    drive = FakeDrive()
    with pytest.raises(FilingError):
        file_care_media(
            customer_id="U00000000000000000000000000112233",
            display_name="Demo",
            items=[FilingItem(local_path=f, kind="media")],
            caller="random_script",
            dry_run=False,
            drive=drive,
        )

    cust_root = drive.create_folder(PROJECT_MOONIEX_ID, CUSTOMERS_FOLDER_NAME)
    drive.create_folder(cust_root, "Alpha · 112233")
    drive.create_folder(cust_root, "Beta · 112233")
    with pytest.raises(FilingError, match="ambiguous"):
        file_care_media(
            customer_id="U00000000000000000000000000112233",
            display_name="Gamma",
            items=[FilingItem(local_path=f, kind="media")],
            caller="ingest",
            dry_run=False,
            drive=drive,
        )


def test_parse_row_json_supports_media_and_payment(tmp_path: Path) -> None:
    p1 = tmp_path / "m1.jpg"
    p2 = tmp_path / "p1.png"
    p1.write_bytes(b"1")
    p2.write_bytes(b"2")
    cid, dname, items = parse_row_json(
        {
            "sender_id": "U00000000000000000000000000445566",
            "display_name": "Demo Client",
            "media": [str(p1), {"path": str(p2), "kind": "payment"}],
        }
    )
    assert cid.endswith("445566")
    assert dname == "Demo Client"
    assert [(i.kind, i.local_path.name) for i in items] == [("media", "m1.jpg"), ("payment", "p1.png")]
