"""Offline unit tests for tools/cmo_daily_grant.py and scripts/install-cmo-daily-grant.sh.

Covers every refusal and safety invariant in docs/plans/cmo-daily-standing-grant-2026-12-28.md.
Zero network calls, zero paid calls, zero writes to /etc/org-flags or config/spend-budgets.yaml.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.spend_ledger import SpendLedger  # noqa: E402
from tools import cmo_daily_grant as cdg  # noqa: E402

BKK = dt.timezone(dt.timedelta(hours=7))
NOW_W1 = dt.datetime(2027, 1, 2, 10, 0, tzinfo=BKK)   # <= 2027-01-03 (week 1: 280 cr/d, 1960 cr/w)
NOW_W2 = dt.datetime(2027, 1, 10, 10, 0, tzinfo=BKK)  # > 2027-01-03 (week 2+: 145 cr/d, 1015 cr/w)
NOW_EXPIRED = dt.datetime(2027, 2, 1, 0, 1, tzinfo=BKK)


def _write_grant(path: Path, **overrides: Any) -> Path:
    data = {
        "card_id": "RUN-20261228-0100-abcd",
        "start_date": "2026-12-28",
        "end_date": "2027-01-31",
        "flow_week1_end_date": "2027-01-03",
        "flow_week1_daily_credits": 280,
        "flow_daily_credits": 145,
        "flow_week1_weekly_credits": 1960,
        "flow_weekly_credits": 1015,
        "bl_tts_daily_usd": 0.50,
        "bl_tts_weekly_usd": 4.20,
        "bl_tts_call_max_usd": 0.95,
        "fal_min_balance_usd": 3.00,
        "fal_balance_max_age_min": 60,
        "drive_folders": {
            "mypasakon": "1TYQbXsEduH-gWMtfpwrMZq2r6x0PiU51",
            "bl": "1vg8j7DY_hPE-X3yyTsp6ZrM8Gf72cfVG",
        },
    }
    data.update(overrides)
    lines = []
    for k, v in data.items():
        if isinstance(v, dict):
            lines.append(f"{k}:")
            for sk, sv in v.items():
                lines.append(f"  {sk}: {sv}")
        else:
            lines.append(f"{k}: {v}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o644)
    return path


def _make_work(tmp_path: Path) -> dict[str, Path]:
    work = tmp_path / "work"
    ep = work / "ep1"
    ep.mkdir(parents=True)
    sheet = ep / "sheet.md"
    sheet.write_text("https://flow.google.com/project/abc-123\nshot 1\n", encoding="utf-8")
    ledger = ep / "ledger.tsv"
    ledger.write_text("shot\tstatus\n", encoding="utf-8")
    dest = ep / "clips"
    dest.mkdir()
    txt = ep / "narration.txt"
    txt.write_text("สวัสดีครับทดสอบระบบเสียง", encoding="utf-8")
    tts_job = ep / "tts_job.json"
    tts_job.write_text(json.dumps({
        "model": "elevenlabs/tts/eleven-v4",
        "out_dir": str(ep / "takes"),
        "calls": [{"name": "c1", "text_file": str(txt), "voice": "Brian"}],
    }, ensure_ascii=False), encoding="utf-8")
    archive_file = ep / "final.mp4"
    archive_file.write_bytes(b"fake-video-bytes-v1")
    return {
        "work": work, "sheet": sheet, "ledger": ledger, "dest": dest,
        "txt": txt, "tts_job": tts_job, "archive": archive_file,
    }


def _budget_cfg(tmp_path: Path, *, usd_cap: float = 80.0, flow_cap: float = 25000.0) -> Path:
    p = tmp_path / "spend-budgets.yaml"
    p.write_text(
        f"spend_control:\n  enabled: true\n  refuse_third_redo: true\n"
        f"pools:\n  usd:\n    month_cap: {usd_cap}\n  flow_credits:\n    month_cap: {flow_cap}\n",
        encoding="utf-8",
    )
    return p


class FakeDrive:
    def __init__(self, initial: list[dict[str, Any]] | None = None, *, corrupt_md5: bool = False) -> None:
        self.files: list[dict[str, Any]] = list(initial or [])
        self.corrupt_md5 = corrupt_md5
        self.renames: list[tuple[str, str]] = []
        self.uploads: list[tuple[str, str]] = []
        self.deletes = 0

    def list_children(self, _parent_id: str) -> list[dict[str, Any]]:
        return list(self.files)

    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict[str, Any]:
        md5 = hashlib.md5(local_path.read_bytes()).hexdigest()
        fid = f"id-{len(self.files) + 1}"
        entry = {"id": fid, "name": name, "parent": parent_id, "md5Checksum": "0" * 32 if self.corrupt_md5 else md5, "mimeType": ""}
        self.files.append(entry)
        self.uploads.append((name, fid))
        return {"id": fid, "name": name}

    def get_file_meta(self, file_id: str) -> dict[str, Any]:
        for f in self.files:
            if f["id"] == file_id:
                return dict(f)
        raise KeyError(file_id)

    def rename_file(self, file_id: str, new_name: str) -> dict[str, Any]:
        for f in self.files:
            if f["id"] == file_id:
                f["name"] = new_name
                self.renames.append((file_id, new_name))
                return dict(f)
        raise KeyError(file_id)


def _flow_job(w: dict[str, Path], job_id: str = "flow-ep1", **extra: Any) -> dict[str, Any]:
    base = {
        "kind": "flow_shoot", "job_id": job_id,
        "sheet": str(w["sheet"]), "ledger": str(w["ledger"]), "dest": str(w["dest"]),
        "model": "Omni 1.1 Flash", "resolution": "720p", "aspect": "9:16",
        "channel": "black_liquidity", "purpose": "daily", "task": "ep1",
    }
    base.update(extra)
    return base


def _tts_job(w: dict[str, Path], job_id: str = "tts-ep1", **extra: Any) -> dict[str, Any]:
    base = {"kind": "bl_tts", "job_id": job_id, "job_file": str(w["tts_job"])}
    base.update(extra)
    return base


def _drive_job(w: dict[str, Path], job_id: str = "drv-ep1", **extra: Any) -> dict[str, Any]:
    base = {"kind": "drive_archive", "job_id": job_id, "file": str(w["archive"]), "folder_slot": "bl"}
    base.update(extra)
    return base


def test_grant_file_refusals(tmp_path: Path):
    # Missing
    with pytest.raises(cdg.GrantRefused) as ei:
        cdg.load_grant(tmp_path / "missing.yaml", now=NOW_W1, require_root_owner=False)
    assert ei.value.code == "grant_missing"

    # Symlink
    real = _write_grant(tmp_path / "real.yaml")
    sym = tmp_path / "sym.yaml"
    sym.symlink_to(real)
    with pytest.raises(cdg.GrantRefused) as ei:
        cdg.load_grant(sym, now=NOW_W1, require_root_owner=False)
    assert ei.value.code == "grant_unreadable"

    # Group/world writable
    os.chmod(real, 0o664)
    with pytest.raises(cdg.GrantRefused) as ei:
        cdg.load_grant(real, now=NOW_W1, require_root_owner=False)
    assert ei.value.code == "grant_writable_by_non_root"
    os.chmod(real, 0o644)

    # Non-root owner check (when running unprivileged, uid != 0)
    if os.geteuid() != 0:
        with pytest.raises(cdg.GrantRefused) as ei:
            cdg.load_grant(real, now=NOW_W1, require_root_owner=True)
        assert ei.value.code == "grant_not_root_owned"

    # Expired (Bangkok day boundary)
    with pytest.raises(cdg.GrantRefused) as ei:
        cdg.load_grant(real, now=NOW_EXPIRED, require_root_owner=False)
    assert ei.value.code == "grant_expired"

    # Bad drive_folders (must be exactly 2 distinct IDs)
    bad = _write_grant(tmp_path / "bad.yaml", drive_folders={"only_one": "1FolderAAAABBBBCCCC"})
    with pytest.raises(cdg.GrantRefused) as ei:
        cdg.load_grant(bad, now=NOW_W1, require_root_owner=False)
    assert ei.value.code == "grant_invalid"


def test_job_allowlist_paths_models_and_forbidden_fields(tmp_path: Path):
    grant = cdg.load_grant(_write_grant(tmp_path / "g.yaml"), now=NOW_W1, require_root_owner=False)
    w = _make_work(tmp_path)
    state = cdg._state_default()

    # Unknown kind
    with pytest.raises(cdg.GrantRefused, match="invalid_kind"):
        cdg.validate_and_build_job({"kind": "publish", "job_id": "x"}, grant, state, now=NOW_W1, work_root=w["work"])

    # Forbidden fields: command, max_credits, max_usd, folder_id
    for bad_key, val in [("command", "rm -rf /"), ("max_credits", 999), ("max_usd", 5.0), ("folder_id", "1EvilFolderID12345")]:
        with pytest.raises(cdg.GrantRefused, match="forbidden_job_field"):
            cdg.validate_and_build_job(_flow_job(w, **{bad_key: val}), grant, state, now=NOW_W1, work_root=w["work"])

    # Path outside work root
    outside = tmp_path / "outside.md"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(cdg.GrantRefused, match="path_outside_work"):
        cdg.validate_and_build_job(_flow_job(w, sheet=str(outside)), grant, state, now=NOW_W1, work_root=w["work"])

    # Disallowed Flow model
    with pytest.raises(cdg.GrantRefused, match="model_not_allowed"):
        cdg.validate_and_build_job(_flow_job(w, model="Veo 99 Pro"), grant, state, now=NOW_W1, work_root=w["work"])

    # Disallowed Drive slot
    with pytest.raises(cdg.GrantRefused, match="folder_not_allowed"):
        cdg.validate_and_build_job(_drive_job(w, folder_slot="other"), grant, state, now=NOW_W1, work_root=w["work"])

    # Week 1 vs Week 2+ Bangkok caps
    j_w1 = cdg.validate_and_build_job(_flow_job(w), grant, state, now=NOW_W1, work_root=w["work"])
    j_w2 = cdg.validate_and_build_job(_flow_job(w), grant, state, now=NOW_W2, work_root=w["work"])
    assert j_w1.reserve_amount == 280.0
    assert j_w2.reserve_amount == 145.0


def test_dry_run_all_three_kinds_and_code_hash_refusal(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    sd = tmp_path / "state"
    snap = _write_snapshot(tmp_path / "snaps.jsonl", at=NOW_W1, ok=True, balance=8.86)
    sent: list[tuple[str, str, str]] = []

    for job in (_flow_job(w), _tts_job(w), _drive_job(w)):
        res = cdg.execute_job(
            job, grant_path=gp, state_dir=sd, work_root=w["work"], now=NOW_W1,
            require_root_owner=False, dry_run=True, code_verifier=lambda _r: None,
            snapshots_path=snap, notify=lambda *a: sent.append(a),
        )
        assert res["ok"] is True and res["dry_run"] is True
    assert sent == []

    # Code hash mismatch refuses
    def bad_hash(_r: Path) -> None:
        raise cdg.GrantRefused("code_hash_mismatch", "dirty")

    with pytest.raises(cdg.GrantRefused, match="code_hash_mismatch"):
        cdg.execute_job(
            _drive_job(w), grant_path=gp, state_dir=sd, work_root=w["work"], now=NOW_W1,
            require_root_owner=False, code_verifier=bad_hash,
        )


def _write_snapshot(path: Path, *, at: dt.datetime, ok: bool = True, balance: float | None = 8.86) -> Path:
    fal: dict[str, Any] = {"ok": ok}
    if balance is not None:
        fal["balance"] = balance
    path.write_text(json.dumps({"at": at.astimezone(dt.timezone.utc).isoformat(), "fal": fal}) + "\n", encoding="utf-8")
    return path


def test_caps_month_ceiling_duplicate_third_redo_and_unknown_cost(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    sd = tmp_path / "state"
    snap = _write_snapshot(tmp_path / "snaps.jsonl", at=NOW_W1, ok=True, balance=8.86)
    led = SpendLedger(":memory:")
    cfg = _budget_cfg(tmp_path, usd_cap=0.10, flow_cap=25000.0)
    # Seed month spend near $0.10 cap so month cap refuses even when daily grant allows $0.50.
    sp = led.reserve(lane="cmo", provider="fal", unit="usd", reserved_amount=0.0999, reserved_by="seed", now=NOW_W1)
    led.settle(sp, 0.0999, now=NOW_W1)

    with pytest.raises(cdg.GrantRefused, match="spend_ledger_refused"):
        cdg.execute_job(
            _tts_job(w), grant_path=gp, state_dir=sd, work_root=w["work"], now=NOW_W1,
            require_root_owner=False, code_verifier=lambda _r: None,
            ledger=led, budget_config_path=cfg, snapshots_path=snap,
            cmd_runner=lambda _a: (0, "done: job $0.001"),
        )

    # Fresh ledger with room: unknown cost settles at FULL reservation!
    led2 = SpendLedger(":memory:")
    cfg2 = _budget_cfg(tmp_path, usd_cap=80.0, flow_cap=25000.0)
    sd2 = tmp_path / "state2"
    res = cdg.execute_job(
        _flow_job(w, job_id="flow-a"), grant_path=gp, state_dir=sd2, work_root=w["work"], now=NOW_W1,
        require_root_owner=False, code_verifier=lambda _r: None, ledger=led2, budget_config_path=cfg2,
        cmd_runner=lambda _a: (1, "crashed with no summary"),
    )
    assert res["ok"] is False and res["spent"] == 280.0 and res["reserved"] == 280.0

    # Duplicate exact job refused (checked BEFORE daily_cap_exceeded!)
    with pytest.raises(cdg.GrantRefused, match="duplicate_job"):
        cdg.execute_job(
            _flow_job(w, job_id="flow-dup"), grant_path=gp, state_dir=sd2, work_root=w["work"], now=NOW_W1,
            require_root_owner=False, code_verifier=lambda _r: None, ledger=led2, budget_config_path=cfg2,
        )

    # Daily cap now exhausted (280/280 spent) -> new distinct sheet refused
    sheet2 = w["work"] / "ep1" / "sheet2.md"
    sheet2.write_text("https://flow.google.com/project/abc-123\nshot 2\n", encoding="utf-8")
    with pytest.raises(cdg.GrantRefused, match="daily_cap_exceeded"):
        cdg.execute_job(
            _flow_job(w, job_id="flow-over", sheet=str(sheet2)), grant_path=gp, state_dir=sd2,
            work_root=w["work"], now=NOW_W1, require_root_owner=False, code_verifier=lambda _r: None,
            ledger=led2, budget_config_path=cfg2,
        )

    # Third redo refused on next day
    sd3 = tmp_path / "state3"
    state3 = cdg._state_default()
    state3["redo_counts"]["base-job"] = 2
    cdg._save_state(sd3 / "state.json", state3)
    with pytest.raises(cdg.GrantRefused, match="third_redo_requires_card"):
        cdg.execute_job(
            _drive_job(w, job_id="base-job-r3", redo_of="base-job"), grant_path=gp, state_dir=sd3,
            work_root=w["work"], now=NOW_W1, require_root_owner=False, code_verifier=lambda _r: None,
        )


def test_cfo_ruling_weekly_per_call_balance_floor_and_clip_ids(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    cfg = _budget_cfg(tmp_path)

    # 1) Week 1 (2027-01-03) = 280 cr/d, 1960 cr/w; Week 2 (2027-01-04) = 145 cr/d, 1015 cr/w
    grant = cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    d_w1_end = dt.datetime(2027, 1, 3, 23, 0, tzinfo=BKK)
    d_w2_start = dt.datetime(2027, 1, 4, 0, 5, tzinfo=BKK)
    assert cdg.daily_cap_for_kind(grant, "flow_shoot", now=d_w1_end) == 280.0
    assert cdg.weekly_cap_for_kind(grant, "flow_shoot", now=d_w1_end) == 1960.0
    assert cdg.daily_cap_for_kind(grant, "flow_shoot", now=d_w2_start) == 145.0
    assert cdg.weekly_cap_for_kind(grant, "flow_shoot", now=d_w2_start) == 1015.0

    # 2) Weekly cap exhausted refuses even when today's daily spent is 0
    sd_wk = tmp_path / "swk"
    st_wk = cdg._state_default()
    st_wk["daily"]["2027-01-04"] = {"flow_shoot": {"runs": 7, "spent": 1015.0, "fails_streak": 0, "stopped": False, "stop_reason": "", "alerted": False}}
    cdg._save_state(sd_wk / "state.json", st_wk)
    with pytest.raises(cdg.GrantRefused, match="weekly_cap_exceeded"):
        cdg.execute_job(
            _flow_job(w, job_id="flow-wk-over"), grant_path=gp, state_dir=sd_wk, work_root=w["work"],
            now=dt.datetime(2027, 1, 6, 10, 0, tzinfo=BKK), require_root_owner=False,
            code_verifier=lambda _r: None, ledger=SpendLedger(":memory:"), budget_config_path=cfg,
        )

    # 3) Per-call fal cap ($0.95) enforced (Seed Audio 1.0: 3200 chars * $0.3125/1k = $1.00 > $0.95)
    big_txt = w["work"] / "ep1" / "big.txt"
    big_txt.write_text("ก" * 3200, encoding="utf-8")
    big_ref = w["work"] / "ep1" / "ref.mp3"
    big_ref.write_bytes(b"fake")
    big_job = w["work"] / "ep1" / "big_tts.json"
    big_job.write_text(json.dumps({
        "model": "bytedance/seed-audio-1.0",
        "reference_audio": str(big_ref),
        "out_dir": str(w["work"] / "ep1" / "takes2"),
        "calls": [{"name": "c1", "text_file": str(big_txt)}],
    }), encoding="utf-8")
    with pytest.raises(cdg.GrantRefused, match="fal_call_cap_exceeded"):
        cdg.validate_and_build_job(_tts_job(w, job_file=str(big_job)), grant, cdg._state_default(), now=NOW_W1, work_root=w["work"])

    # 4) Live fal balance floor ($3.00) & unreadable/stale refusals (no fallback provider!)
    sd_bal = tmp_path / "sbal"
    with pytest.raises(cdg.GrantRefused, match="fal_balance_unreadable"):
        cdg.execute_job(_tts_job(w), grant_path=gp, state_dir=sd_bal, work_root=w["work"], now=NOW_W1,
                        require_root_owner=False, code_verifier=lambda _r: None,
                        snapshots_path=tmp_path / "no_snaps.jsonl")
    stale_snap = _write_snapshot(tmp_path / "stale.jsonl", at=NOW_W1 - dt.timedelta(minutes=90), ok=True, balance=10.0)
    with pytest.raises(cdg.GrantRefused, match="fal_balance_unreadable"):
        cdg.execute_job(_tts_job(w), grant_path=gp, state_dir=sd_bal, work_root=w["work"], now=NOW_W1,
                        require_root_owner=False, code_verifier=lambda _r: None, snapshots_path=stale_snap)
    bad_snap = _write_snapshot(tmp_path / "bad.jsonl", at=NOW_W1, ok=False, balance=10.0)
    with pytest.raises(cdg.GrantRefused, match="fal_balance_unreadable"):
        cdg.execute_job(_tts_job(w), grant_path=gp, state_dir=sd_bal, work_root=w["work"], now=NOW_W1,
                        require_root_owner=False, code_verifier=lambda _r: None, snapshots_path=bad_snap)
    low_snap = _write_snapshot(tmp_path / "low.jsonl", at=NOW_W1, ok=True, balance=2.99)
    with pytest.raises(cdg.GrantRefused, match="fal_balance_too_low"):
        cdg.execute_job(_tts_job(w), grant_path=gp, state_dir=sd_bal, work_root=w["work"], now=NOW_W1,
                        require_root_owner=False, code_verifier=lambda _r: None, snapshots_path=low_snap)

    # 5) Flow run logs clip_ids
    sd_cid = tmp_path / "scid"
    rc = cdg.execute_job(
        _flow_job(w, job_id="flow-cid"), grant_path=gp, state_dir=sd_cid, work_root=w["work"],
        now=NOW_W1, require_root_owner=False, code_verifier=lambda _r: None,
        ledger=SpendLedger(":memory:"), budget_config_path=cfg,
        cmd_runner=lambda _a: (0, "saved shot-01.mp4\nsaved shot-02.mp4\nSUMMARY balance_before=500 balance_after=440 spent=60 cap=280"),
    )
    assert rc["ok"] is True and rc["clip_ids"] == ["shot-01.mp4", "shot-02.mp4"]


@pytest.mark.skipif(not Path("/opt/MoonieXHQ/Work/flow-broll-20261227/mpk_quantum_sheet.md").is_file(),
                    reason="Contabo sample jobs not present")
def test_dry_run_against_real_contabo_sample_jobs(tmp_path: Path):
    """Validate dry-run argv building against the 3 real sample jobs named by CTO (zero spend!)."""
    gp = _write_grant(tmp_path / "g.yaml")
    sd = tmp_path / "state"
    # 1) Flow sample (RUN-20261227-1529-fe2f)
    r_flow = cdg.execute_job({
        "kind": "flow_shoot", "job_id": "sample-mpk-quantum",
        "sheet": "/opt/MoonieXHQ/Work/flow-broll-20261227/mpk_quantum_sheet.md",
        "ledger": "/opt/MoonieXHQ/Work/flow-broll-20261227/mpk_quantum_ledger.tsv",
        "dest": "/opt/MoonieXHQ/Work/flow-broll-20261227/out_dry",
        "model": "Omni 1.2 Flash", "resolution": "720p", "aspect": "9:16",
        "channel": "mypasakon", "purpose": "dry-run-test", "task": "sample",
    }, grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False, dry_run=True, code_verifier=lambda _r: None)
    assert r_flow["ok"] is True and r_flow["dry_run"] is True and "flow_shoot_card.py" in " ".join(r_flow["argv"])

    # 2) Voice sample (RUN-20261227-1336-38cc)
    tts_sample = Path("/opt/MoonieXHQ/Work/BL-EP84-TTS/job38.json")
    if tts_sample.is_file():
        snap = _write_snapshot(tmp_path / "snaps.jsonl", at=NOW_W1, ok=True, balance=8.86)
        r_tts = cdg.execute_job({
            "kind": "bl_tts", "job_id": "sample-bl-ep84-tts",
            "job_file": str(tts_sample),
        }, grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False, dry_run=True,
            snapshots_path=snap, code_verifier=lambda _r: None)
        assert r_tts["ok"] is True and r_tts["dry_run"] is True and "fal_tts.py" in " ".join(r_tts["argv"])

    # 3) Drive sample (RUN-20261227-1548-9871, uses our own code, NEVER runs upload_to_drive.py)
    drv_sample = Path("/opt/MoonieXHQ/Work/flow-broll-20261227/shot-01.mp4")
    if drv_sample.is_file():
        r_drv = cdg.execute_job({
            "kind": "drive_archive", "job_id": "sample-drive-shot01",
            "file": str(drv_sample), "folder_slot": "mypasakon",
        }, grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False, dry_run=True, code_verifier=lambda _r: None)
        assert r_drv["ok"] is True and r_drv["dry_run"] is True and r_drv["argv"] == []


def test_circuit_breakers_and_alerts(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    cfg = _budget_cfg(tmp_path)

    # (a) 2 failures in a row stop that kind for the day and send 1 alert to cmo + 1 to cto
    sd_a = tmp_path / "sa"
    alerts: list[tuple[str, str, str]] = []
    f1 = w["work"] / "ep1" / "a.mp4"
    f2 = w["work"] / "ep1" / "b.mp4"
    f3 = w["work"] / "ep1" / "c.mp4"
    for p, b in ((f1, b"1"), (f2, b"2"), (f3, b"3")):
        p.write_bytes(b)
    bad_drive = FakeDrive(corrupt_md5=True)
    r1 = cdg.execute_job(_drive_job(w, job_id="d1", file=str(f1)), grant_path=gp, state_dir=sd_a,
                         work_root=w["work"], now=NOW_W1, require_root_owner=False,
                         code_verifier=lambda _r: None, drive=bad_drive, notify=lambda *a: alerts.append(a))
    assert r1["ok"] is False and r1["stopped_today"] is False and len(alerts) == 0
    r2 = cdg.execute_job(_drive_job(w, job_id="d2", file=str(f2)), grant_path=gp, state_dir=sd_a,
                         work_root=w["work"], now=NOW_W1, require_root_owner=False,
                         code_verifier=lambda _r: None, drive=bad_drive, notify=lambda *a: alerts.append(a))
    assert r2["ok"] is False and r2["stopped_today"] is True
    assert [a[0] for a in alerts] == ["cmo", "cto"]
    with pytest.raises(cdg.GrantRefused, match="kind_stopped_today"):
        cdg.execute_job(_drive_job(w, job_id="d3", file=str(f3)), grant_path=gp, state_dir=sd_a,
                        work_root=w["work"], now=NOW_W1, require_root_owner=False,
                        code_verifier=lambda _r: None, drive=bad_drive)

    # (b) Login / captcha stops immediately
    sd_b = tmp_path / "sb"
    alerts_b: list[tuple[str, str, str]] = []
    rb = cdg.execute_job(_flow_job(w, job_id="fb"), grant_path=gp, state_dir=sd_b, work_root=w["work"],
                         now=NOW_W1, require_root_owner=False, code_verifier=lambda _r: None,
                         ledger=SpendLedger(":memory:"), budget_config_path=cfg,
                         cmd_runner=lambda _a: (1, "Verify you are human captcha shown"),
                         notify=lambda *a: alerts_b.append(a))
    assert rb["stopped_today"] is True and rb["stop_reason"] == "login_or_captcha_detected"
    assert [a[0] for a in alerts_b] == ["cmo", "cto"]

    # (c) Cost above reservation stops immediately
    sd_c = tmp_path / "sc"
    alerts_c: list[tuple[str, str, str]] = []
    rc = cdg.execute_job(_flow_job(w, job_id="fc"), grant_path=gp, state_dir=sd_c, work_root=w["work"],
                         now=NOW_W1, require_root_owner=False, code_verifier=lambda _r: None,
                         ledger=SpendLedger(":memory:"), budget_config_path=cfg,
                         cmd_runner=lambda _a: (0, "SUMMARY balance_before=500 balance_after=100 spent=400 cap=280"),
                         notify=lambda *a: alerts_c.append(a))
    assert rc["stopped_today"] is True and "over_reservation" in rc["stop_reason"]
    assert [a[0] for a in alerts_c] == ["cmo", "cto"]


def test_drive_archive_versioning_and_cfo_daily_line(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    sd = tmp_path / "state"
    drv = FakeDrive(initial=[{"id": "old1", "name": "final.mp4", "md5Checksum": "deadbeef" * 4, "mimeType": ""}])
    res = cdg.execute_job(_drive_job(w), grant_path=gp, state_dir=sd, work_root=w["work"], now=NOW_W1,
                          require_root_owner=False, code_verifier=lambda _r: None, drive=drv)
    assert res["ok"] is True and drv.uploads == [("final_v2.mp4", "id-2")] and drv.deletes == 0

    cfo_msgs: list[tuple[str, str, str]] = []
    line = cdg.maybe_send_cfo_daily(grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False,
                                    cfo_notify=lambda *a: cfo_msgs.append(a))
    assert line and "drive=1runs $0" in line and "flow=0runs 0/280cr" in line
    # Second call same Bangkok day is deduped
    assert cdg.maybe_send_cfo_daily(grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False,
                                    cfo_notify=lambda *a: cfo_msgs.append(a)) is None
    assert len(cfo_msgs) == 1


def test_installer_dry_run_apply_and_rollback(tmp_path: Path):
    script = ROOT / "scripts" / "install-cmo-daily-grant.sh"
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    fake_sc = tmp_path / "systemctl"
    fake_sc.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(fake_sc, 0o755)
    env = {
        **os.environ,
        "REPO_ROOT": str(ROOT),
        "SYSTEMD_DIR": str(tmp_path / "systemd"),
        "ORG_FLAGS_DIR": str(tmp_path / "flags"),
        "STATE_DIR": str(tmp_path / "state"),
        "QUEUE_DIR": str(tmp_path / "queue"),
        "SYSTEMCTL": str(fake_sc),
    }
    assert subprocess.run(["bash", str(script), "--dry-run"], env=env, check=True).returncode == 0
    assert not (tmp_path / "flags" / "cmo-daily-grant.yaml").exists()

    assert subprocess.run(["bash", str(script), "--apply"], env=env, check=True).returncode == 0
    assert (tmp_path / "systemd" / "org-cmo-daily-grant.service").is_file()
    assert (tmp_path / "systemd" / "org-cmo-daily-grant.timer").is_file()
    assert not (tmp_path / "flags" / "cmo-daily-grant.yaml").exists()

    # Rollback removes timer + grant file if present, keeps state dir
    (tmp_path / "flags").mkdir(parents=True, exist_ok=True)
    (tmp_path / "flags" / "cmo-daily-grant.yaml").write_text("x", encoding="utf-8")
    assert subprocess.run(["bash", str(script), "--rollback"], env=env, check=True).returncode == 0
    assert not (tmp_path / "systemd" / "org-cmo-daily-grant.timer").exists()
    assert not (tmp_path / "flags" / "cmo-daily-grant.yaml").exists()
    assert (tmp_path / "state").is_dir()
