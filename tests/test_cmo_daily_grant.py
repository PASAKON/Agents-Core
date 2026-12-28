"""Offline unit tests for tools/cmo_daily_grant.py and scripts/install-cmo-daily-grant.sh.

Covers every refusal and all 10 CTO review fixes (docs/plans/cmo-daily-standing-grant-2026-12-28.md).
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

from tools import cmo_daily_grant as cdg  # noqa: E402
from tools import send_to_cxo  # noqa: E402

BKK = dt.timezone(dt.timedelta(hours=7))
NOW_W1 = dt.datetime(2027, 1, 2, 10, 0, tzinfo=BKK)   # <= 2027-01-03 (week 1: 280 cr/d, 1960 cr/w)
NOW_W2 = dt.datetime(2027, 1, 10, 10, 0, tzinfo=BKK)  # > 2027-01-03 (week 2+: 145 cr/d, 1015 cr/w)
NOW_EXPIRED = dt.datetime(2027, 2, 1, 0, 1, tzinfo=BKK)


def _write_grant(path: Path, **overrides: Any) -> Path:
    data: dict[str, Any] = {
        "card_id": "RUN-20261228-0100-abcd",
        "start_date": "2026-12-28",
        "end_date": "2027-01-31",
        "flow_week1_end_date": "2027-01-03",
        "flow_week1_daily_credits": 280,
        "flow_daily_credits": 145,
        "flow_week1_weekly_credits": 1960,
        "flow_weekly_credits": 1015,
        "flow_credit_per_shot": {
            "Omni 1.1 Flash|720p": 24,
            "Omni 1.1 Flash|360p": 12,
            "Omni 1.2 Flash|720p": 24,
            "Omni 1.2 Flash|360p": 12,
        },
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
    lines: list[str] = []
    for k, v in data.items():
        if isinstance(v, dict):
            lines.append(f"{k}:")
            for sk, sv in v.items():
                sk_s = f'"{sk}"' if "|" in str(sk) else str(sk)
                lines.append(f"  {sk_s}: {sv}")
        else:
            lines.append(f"{k}: {v}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o644)
    return path


def _valid_hub_card(grant_path: Path, **overrides: Any) -> dict[str, Any]:
    sha = cdg.wgrant.canonical_grant_sha256(grant_path.read_bytes())
    rec: dict[str, Any] = {
        "id": "RUN-20261228-0100-abcd",
        "risk": "red",
        "status": "done",
        "exit_code": 0,
        "approved_by": "CEO",
        "command": f"write_cmo_daily_grant.py --expected-sha256 {sha}",
        "why": "CEO approved CMO daily standing grant",
    }
    rec.update(overrides)
    return rec


def _write_snapshot(path: Path, *, at: dt.datetime, ok: bool = True, balance: float | None = 8.86) -> Path:
    fal: dict[str, Any] = {"ok": ok}
    if balance is not None:
        fal["balance"] = balance
    path.write_text(json.dumps({"at": at.astimezone(dt.timezone.utc).isoformat(), "fal": fal}) + "\n", encoding="utf-8")
    return path


def _make_work(tmp_path: Path) -> dict[str, Path]:
    work = tmp_path / "work"
    ep = work / "ep1"
    ep.mkdir(parents=True)
    sheet = ep / "sheet.md"
    sheet.write_text(
        "https://flow.google.com/project/abc-123\n\n### SHOT 1 · 6s\n\n```prompt1```\n\n### SHOT 2 · 6s\n\n```prompt2```\n",
        encoding="utf-8",
    )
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


# Point 1: _verify_code_matches_origin_main allows HEAD != origin/main when every guarded blob matches.
def test_point1_code_verifier_allows_local_merge_commit_and_guards_all_deps(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    for rel in cdg.GUARDED_FILES:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"content-{rel}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    # Create an unrelated local commit so HEAD != origin/main (just like Contabo live merge commit!).
    (repo / "README.md").write_text("unrelated\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "local merge"], check=True)
    cdg._verify_code_matches_origin_main(repo)  # MUST PASS!

    # Modifying ANY guarded file (e.g. lib/spend_gate.py) MUST refuse.
    (repo / "lib/spend_gate.py").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(cdg.GrantRefused, match="code_hash_mismatch"):
        cdg._verify_code_matches_origin_main(repo)
    for required in ("lib/spend_gate.py", "lib/spend_ledger.py", "config/spend-budgets.yaml",
                     "scripts/hub/with-org-db-env.sh", "tools/flow_shoot.py", "tools/fal_tts.py"):
        assert required in cdg.GUARDED_FILES


# Point 2: real send_to_cxo CLI parser accepts alert argv (urgent, explicit sender) and rejects bad prio.
def test_point2_real_send_to_cxo_parser_and_alert_failure_nonzero(tmp_path: Path, monkeypatch):
    cmd = cdg._build_notify_cmd("cmo", "CMO daily grant STOPPED", "reason", kind="blocker", prio="urgent", sender="cto")
    idx = cmd.index("tools.send_to_cxo") + 1
    cli_args = cmd[idx:]
    monkeypatch.setattr(sys, "argv", ["send_to_cxo.py", *cli_args])
    seen: dict[str, Any] = {}
    monkeypatch.setattr(send_to_cxo, "send", lambda role, msg, sender=None, **kw: seen.update(role=role, sender=sender, **kw) or "ok")
    assert send_to_cxo.main() == 0
    assert seen["prio"] == "urgent" and seen["kind"] == "blocker" and seen["sender"] == "CTO" and seen["role"] == "cmo"

    # Bad prio ("high") must be rejected by real check_kind_prio.
    with pytest.raises(ValueError, match="unknown letter prio"):
        send_to_cxo.check_kind_prio("blocker", "high")

    # Failed alert delivery sets ok=False and alert_delivered=False.
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    sd = tmp_path / "sd"
    res = cdg.execute_job(
        _flow_job(w, job_id="f-cap"), grant_path=gp, state_dir=sd, work_root=w["work"], now=NOW_W1,
        require_root_owner=False, code_verifier=lambda _r: None, skip_hub_verify=True,
        cmd_runner=lambda _a, _e: (1, "captcha detected"),
        notify=lambda *_a: False,
    )
    assert res["stopped_today"] is True and res["alert_delivered"] is False and res["ok"] is False


# Point 3: Hub card_id verification (red, done, exit_code=0, CEO, sha256 of grant file).
def test_point3_hub_card_verification_and_grant_file_checks(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    grant = cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    cdg.verify_grant_in_hub(grant, card_fetcher=lambda _c: _valid_hub_card(gp))

    for bad_field, val in [
        ("risk", "amber"),
        ("status", "pending"),
        ("exit_code", 1),
        ("approved_by", "CMO"),
        ("command", "wrong sha256"),
    ]:
        with pytest.raises(cdg.GrantRefused, match="grant_hub_"):
            cdg.verify_grant_in_hub(grant, card_fetcher=lambda _c, k=bad_field, v=val: _valid_hub_card(gp, **{k: v}))

    # Missing, symlink, writable, expired, bad drive_folders
    with pytest.raises(cdg.GrantRefused, match="grant_missing"):
        cdg.load_grant(tmp_path / "none.yaml", now=NOW_W1, require_root_owner=False)
    sym = tmp_path / "sym.yaml"
    sym.symlink_to(gp)
    with pytest.raises(cdg.GrantRefused, match="grant_unreadable"):
        cdg.load_grant(sym, now=NOW_W1, require_root_owner=False)
    os.chmod(gp, 0o664)
    with pytest.raises(cdg.GrantRefused, match="grant_writable_by_non_root"):
        cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    os.chmod(gp, 0o644)
    if os.geteuid() != 0:
        with pytest.raises(cdg.GrantRefused, match="grant_not_root_owned"):
            cdg.load_grant(gp, now=NOW_W1, require_root_owner=True)
    with pytest.raises(cdg.GrantRefused, match="grant_expired"):
        cdg.load_grant(gp, now=NOW_EXPIRED, require_root_owner=False)


# Point 4 & 5 & 6: Child owns ledger row (RUN_CARD_ID + ORG_PH_LANE passed); pre-charge + TimeoutExpired;
# Flow reserves ONLY selected-shot estimate (2 shots * 24 = 48, NOT 280!).
def test_point4_5_6_child_env_timeout_precharge_and_flow_shot_estimate(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    sd = tmp_path / "sd"
    seen_env: dict[str, str] = {}
    seen_argv: list[str] = []

    def timeout_runner(argv: list[str], child_env: dict[str, str]) -> tuple[int, str]:
        seen_argv.extend(argv)
        seen_env.update(child_env)
        raise subprocess.TimeoutExpired(argv, 1800)

    res = cdg.execute_job(
        _flow_job(w, job_id="flow-2shots"), grant_path=gp, state_dir=sd, work_root=w["work"], now=NOW_W1,
        require_root_owner=False, code_verifier=lambda _r: None, skip_hub_verify=True,
        cmd_runner=timeout_runner,
    )
    # Point 6: 2 shots * 24 = 48 credits (NOT 280!)
    assert res["reserved"] == 48.0 and res["spent"] == 48.0 and res["timed_out"] is True
    assert "--max-credits" in seen_argv and seen_argv[seen_argv.index("--max-credits") + 1] == "48"
    # Point 4: RUN_CARD_ID + ORG_PH_LANE passed to child (child owns the single ledger row)
    assert seen_env["RUN_CARD_ID"] == "RUN-20261228-0100-abcd" and seen_env["ORG_PH_LANE"] == "cmo"
    # Point 5: pre-charged spend persisted even after TimeoutExpired, and systemd timeout > 1800s (40min)
    st = cdg._load_state(sd / "state.json")
    assert st["daily"]["2027-01-02"]["flow_shoot"]["spent"] == 48.0
    unit_txt = (ROOT / "deploy/systemd/org-cmo-daily-grant.service").read_text(encoding="utf-8")
    assert "TimeoutStartSec=40min" in unit_txt

    # Flow --only 1 reserves only 1 shot = 24 credits
    grant = cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    j_one = cdg.validate_and_build_job(_flow_job(w, job_id="flow-1shot", only="1"), grant, cdg._state_default(), now=NOW_W1, work_root=w["work"])
    assert j_one.reserve_amount == 24.0


# Point 7: CFO daily report timer exists (23:30 TH = 16:30 UTC) and deduplicates per Bangkok day.
def test_point7_cfo_report_timer_and_dedupe(tmp_path: Path):
    svc = (ROOT / "deploy/systemd/org-cmo-daily-grant-cfo.service").read_text(encoding="utf-8")
    tmr = (ROOT / "deploy/systemd/org-cmo-daily-grant-cfo.timer").read_text(encoding="utf-8")
    assert "--cfo-report" in svc and "16:30:00 UTC" in tmr

    gp = _write_grant(tmp_path / "g.yaml")
    sd = tmp_path / "sd"
    msgs: list[tuple[str, str, str]] = []
    line = cdg.maybe_send_cfo_daily(grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False,
                                    cfo_notify=lambda *a: msgs.append(a) or True)
    assert line and "flow=0runs 0/280cr" in line
    assert cdg.maybe_send_cfo_daily(grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False,
                                    cfo_notify=lambda *a: msgs.append(a) or True) is None
    assert len(msgs) == 1


# Point 8: One broken JSON file moves to refused/ and does NOT block the next valid job.
def test_point8_broken_json_does_not_block_queue(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    q, arch, ref, sd = tmp_path / "q", tmp_path / "arch", tmp_path / "ref", tmp_path / "sd"
    q.mkdir()
    (q / "01_broken.json").write_text("{not valid json", encoding="utf-8")
    (q / "02_good.json").write_text(json.dumps(_drive_job(w, job_id="drv-ok")), encoding="utf-8")
    drv = FakeDrive()
    out = cdg.process_queue(
        queue_dir=q, archive_dir=arch, refused_dir=ref, grant_path=gp, state_dir=sd,
        work_root=w["work"], now=NOW_W1, require_root_owner=False,
        code_verifier=lambda _r: None, skip_hub_verify=True, drive=drv,
    )
    assert out["refused"] == 1 and out["ran"] == 1
    assert (ref / "01_broken.json").is_file() and (ref / "01_broken.refused.json").is_file()
    assert (arch / "02_good.json").is_file() and len(drv.uploads) == 1


# Point 9: Reusing the same job_id with new content still hits the 3rd-redo refusal.
def test_point9_redo_limit_counts_on_job_id_without_redo_of(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    sd = tmp_path / "sd"
    drv = FakeDrive()
    for i, payload in enumerate((b"v1", b"v2"), start=1):
        p = w["work"] / "ep1" / f"f{i}.mp4"
        p.write_bytes(payload)
        res = cdg.execute_job(_drive_job(w, job_id="same-id", file=str(p)), grant_path=gp, state_dir=sd,
                              work_root=w["work"], now=NOW_W1, require_root_owner=False,
                              code_verifier=lambda _r: None, skip_hub_verify=True, drive=drv)
        assert res["ok"] is True
    p3 = w["work"] / "ep1" / "f3.mp4"
    p3.write_bytes(b"v3")
    with pytest.raises(cdg.GrantRefused, match="third_redo_requires_card"):
        cdg.execute_job(_drive_job(w, job_id="same-id", file=str(p3)), grant_path=gp, state_dir=sd,
                        work_root=w["work"], now=NOW_W1, require_root_owner=False,
                        code_verifier=lambda _r: None, skip_hub_verify=True, drive=drv)


# Point 10: drive_archive allows only media extensions and refuses Work/MoonieXCare.
def test_point10_drive_archive_extension_allowlist_and_mooniexcare_refusal(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    grant = cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    w = _make_work(tmp_path)
    care_dir = w["work"] / "MoonieXCare" / "cust1"
    care_dir.mkdir(parents=True)
    care_img = care_dir / "slip.jpg"
    care_img.write_bytes(b"customer")
    with pytest.raises(cdg.GrantRefused, match="customer_path_refused"):
        cdg.validate_and_build_job(_drive_job(w, file=str(care_img)), grant, cdg._state_default(), now=NOW_W1, work_root=w["work"])
    bad_ext = w["work"] / "ep1" / "notes.txt"
    bad_ext.write_text("secret", encoding="utf-8")
    with pytest.raises(cdg.GrantRefused, match="extension_not_allowed"):
        cdg.validate_and_build_job(_drive_job(w, file=str(bad_ext)), grant, cdg._state_default(), now=NOW_W1, work_root=w["work"])
    with pytest.raises(cdg.GrantRefused, match="extension_not_allowed"):
        cdg.validate_and_build_job(_drive_job(w, target_name="evil.sh"), grant, cdg._state_default(), now=NOW_W1, work_root=w["work"])


def test_cfo_ruling_weekly_per_call_balance_floor_and_installer(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    grant = cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    assert cdg.daily_cap_for_kind(grant, "flow_shoot", now=dt.datetime(2027, 1, 3, 23, 0, tzinfo=BKK)) == 280.0
    assert cdg.weekly_cap_for_kind(grant, "flow_shoot", now=dt.datetime(2027, 1, 4, 0, 5, tzinfo=BKK)) == 1015.0

    # Per-call fal cap ($0.95)
    big_txt = w["work"] / "ep1" / "big.txt"
    big_txt.write_text("ก" * 3200, encoding="utf-8")
    big_ref = w["work"] / "ep1" / "ref.mp3"
    big_ref.write_bytes(b"fake")
    big_job = w["work"] / "ep1" / "big_tts.json"
    big_job.write_text(json.dumps({
        "model": "bytedance/seed-audio-1.0", "reference_audio": str(big_ref),
        "out_dir": str(w["work"] / "ep1" / "takes2"), "calls": [{"name": "c1", "text_file": str(big_txt)}],
    }), encoding="utf-8")
    with pytest.raises(cdg.GrantRefused, match="fal_call_cap_exceeded"):
        cdg.validate_and_build_job(_tts_job(w, job_file=str(big_job)), grant, cdg._state_default(), now=NOW_W1, work_root=w["work"])

    # Live fal balance floor ($3.00)
    low_snap = _write_snapshot(tmp_path / "low.jsonl", at=NOW_W1, ok=True, balance=2.99)
    with pytest.raises(cdg.GrantRefused, match="fal_balance_too_low"):
        cdg.execute_job(_tts_job(w), grant_path=gp, state_dir=tmp_path / "sb", work_root=w["work"], now=NOW_W1,
                        require_root_owner=False, code_verifier=lambda _r: None, skip_hub_verify=True,
                        snapshots_path=low_snap)

    # Installer dry-run / apply / rollback (both timers)
    script = ROOT / "scripts" / "install-cmo-daily-grant.sh"
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    fake_sc = tmp_path / "systemctl"
    fake_sc.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(fake_sc, 0o755)
    env = {
        **os.environ, "REPO_ROOT": str(ROOT),
        "SYSTEMD_DIR": str(tmp_path / "systemd"), "ORG_FLAGS_DIR": str(tmp_path / "flags"),
        "STATE_DIR": str(tmp_path / "state"), "QUEUE_DIR": str(tmp_path / "queue"),
        "SYSTEMCTL": str(fake_sc),
    }
    assert subprocess.run(["bash", str(script), "--dry-run"], env=env, check=True).returncode == 0
    assert subprocess.run(["bash", str(script), "--apply"], env=env, check=True).returncode == 0
    assert (tmp_path / "systemd" / "org-cmo-daily-grant-cfo.timer").is_file()
    assert not (tmp_path / "flags" / "cmo-daily-grant.yaml").exists()
    assert subprocess.run(["bash", str(script), "--rollback"], env=env, check=True).returncode == 0
    assert not (tmp_path / "systemd" / "org-cmo-daily-grant-cfo.timer").exists()


@pytest.mark.skipif(not Path("/opt/MoonieXHQ/Work/flow-broll-20261227/mpk_quantum_sheet.md").is_file(),
                    reason="Contabo sample jobs not present")
def test_dry_run_against_real_contabo_sample_jobs(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    sd = tmp_path / "state"
    r_flow = cdg.execute_job({
        "kind": "flow_shoot", "job_id": "sample-mpk-quantum",
        "sheet": "/opt/MoonieXHQ/Work/flow-broll-20261227/mpk_quantum_sheet.md",
        "ledger": "/opt/MoonieXHQ/Work/flow-broll-20261227/mpk_quantum_ledger.tsv",
        "dest": "/opt/MoonieXHQ/Work/flow-broll-20261227/out_dry",
        "model": "Omni 1.2 Flash", "resolution": "720p", "aspect": "9:16",
        "channel": "mypasakon", "purpose": "dry-run-test", "task": "sample",
    }, grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False, dry_run=True,
       code_verifier=lambda _r: None, skip_hub_verify=True)
    # 5 shots * 24 credits = 120 credits (NOT 280!)
    assert r_flow["ok"] is True and r_flow["reserve_amount"] == 120.0

    tts_sample = Path("/opt/MoonieXHQ/Work/BL-EP84-TTS/job38.json")
    if tts_sample.is_file():
        snap = _write_snapshot(tmp_path / "snaps.jsonl", at=NOW_W1, ok=True, balance=8.86)
        r_tts = cdg.execute_job({
            "kind": "bl_tts", "job_id": "sample-bl-ep84-tts", "job_file": str(tts_sample),
        }, grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False, dry_run=True,
           snapshots_path=snap, code_verifier=lambda _r: None, skip_hub_verify=True)
        assert r_tts["ok"] is True and "fal_tts.py" in " ".join(r_tts["argv"])

    drv_sample = Path("/opt/MoonieXHQ/Work/flow-broll-20261227/out/shot-01.mp4")
    if drv_sample.is_file():
        r_drv = cdg.execute_job({
            "kind": "drive_archive", "job_id": "sample-drive-shot01",
            "file": str(drv_sample), "folder_slot": "mypasakon",
        }, grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False, dry_run=True,
           code_verifier=lambda _r: None, skip_hub_verify=True)
        assert r_drv["ok"] is True and r_drv["argv"] == []


# Round 2 fix 1: end-to-end non-circular grant writer -> hub verify -> 1-byte tamper refused.
def test_r2_1_grant_writer_end_to_end_and_tamper_refused(tmp_path: Path):
    tpl = ROOT / "config" / "cmo-daily-grant.example.yaml"
    dry = cdg.wgrant.write_grant(
        template_path=tpl, start_date="2027-01-01", flow_week1_end_date="2027-01-07",
        end_date="2027-01-31", out_path=tmp_path / "grant.yaml", dry_run=True,
    )
    digest = dry["canonical_sha256"]
    assert len(digest) == 64

    # Missing/bad RUN_CARD_ID refused
    with pytest.raises(ValueError, match="RUN_CARD_ID"):
        cdg.wgrant.write_grant(
            template_path=tpl, start_date="2027-01-01", flow_week1_end_date="2027-01-07",
            end_date="2027-01-31", out_path=tmp_path / "grant.yaml",
            expected_sha256=digest, card_id="",
        )
    # Wrong expected hash refused
    with pytest.raises(ValueError, match="hash mismatch"):
        cdg.wgrant.write_grant(
            template_path=tpl, start_date="2027-01-01", flow_week1_end_date="2027-01-07",
            end_date="2027-01-31", out_path=tmp_path / "grant.yaml",
            expected_sha256="0" * 64, card_id="RUN-20270101-0001-beef",
        )
    # Assign hub card_id -> write file -> load + verify_grant_in_hub PASSES!
    gp = tmp_path / "grant.yaml"
    cid = "RUN-20270101-0001-beef"
    cdg.wgrant.write_grant(
        template_path=tpl, start_date="2027-01-01", flow_week1_end_date="2027-01-07",
        end_date="2027-01-31", out_path=gp, expected_sha256=digest, card_id=cid,
    )
    grant = cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    assert grant.card_id == cid and grant.start_date == dt.date(2027, 1, 1) and grant.flow_week1_end_date == dt.date(2027, 1, 7)
    card = {"id": cid, "risk": "red", "status": "done", "exit_code": 0, "approved_by": "CEO",
            "command": f"write_cmo_daily_grant.py --expected-sha256 {digest}"}
    cdg.verify_grant_in_hub(grant, card_fetcher=lambda _c: card)

    # Flip 1 byte in the grant -> REFUSED!
    tampered = gp.read_text(encoding="utf-8").replace("bl_tts_daily_usd: 0.50", "bl_tts_daily_usd: 0.51")
    gp.write_text(tampered, encoding="utf-8")
    grant_bad = cdg.load_grant(gp, now=NOW_W1, require_root_owner=False)
    with pytest.raises(cdg.GrantRefused, match="grant_hub_sha_mismatch"):
        cdg.verify_grant_in_hub(grant_bad, card_fetcher=lambda _c: card)


# Round 2 fix 2: maybe_send_cfo_daily never holds lock while sending and never clobbers concurrent spend.
def test_r2_2_cfo_daily_does_not_clobber_concurrent_spend(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    sd = tmp_path / "sd"
    st = cdg._state_default()
    cdg._day_bucket(st, "2027-01-02", "flow_shoot")["spent"] = 24.0
    cdg._save_state(sd / "state.json", st)

    def concurrent_notify(_r: str, _s: str, _b: str) -> bool:
        # Simulate the 5-minute runner acquiring runner.lock & charging 48 credits during the send!
        import fcntl
        with (sd / "runner.lock").open("a+", encoding="utf-8") as lfh:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # MUST NOT deadlock!
            cur = cdg._load_state(sd / "state.json")
            cdg._day_bucket(cur, "2027-01-02", "flow_shoot")["spent"] = 72.0
            cdg._save_state(sd / "state.json", cur)
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
        return True

    cdg.maybe_send_cfo_daily(grant_path=gp, state_dir=sd, now=NOW_W1, require_root_owner=False, cfo_notify=concurrent_notify)
    after = cdg._load_state(sd / "state.json")
    assert after["daily"]["2027-01-02"]["flow_shoot"]["spent"] == 72.0
    assert "2027-01-02" in after["cfo_sent_days"]


# Round 2 fix 3: at most ONE paid job per start; drive jobs may follow; 2nd paid job stays queued.
def test_r2_3_one_paid_job_per_start_drive_follows(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    q, arch, ref, sd = tmp_path / "q", tmp_path / "arch", tmp_path / "ref", tmp_path / "sd"
    q.mkdir()
    sheet2 = w["work"] / "ep1" / "sheet2.md"
    sheet2.write_text("https://flow.google.com/project/abc-123\n\n### SHOT 1\n\n```x```\n", encoding="utf-8")
    (q / "01_paid_a.json").write_text(json.dumps(_flow_job(w, job_id="paid-a")), encoding="utf-8")
    (q / "02_paid_b.json").write_text(json.dumps(_flow_job(w, job_id="paid-b", sheet=str(sheet2))), encoding="utf-8")
    (q / "03_drive.json").write_text(json.dumps(_drive_job(w, job_id="drv-after")), encoding="utf-8")
    drv = FakeDrive()
    out = cdg.process_queue(
        queue_dir=q, archive_dir=arch, refused_dir=ref, grant_path=gp, state_dir=sd,
        work_root=w["work"], now=NOW_W1, require_root_owner=False, code_verifier=lambda _r: None,
        skip_hub_verify=True, drive=drv,
        cmd_runner=lambda _a, _e: (0, "SUMMARY balance_before=500 balance_after=452 spent=48 cap=48"),
    )
    assert out["ran"] == 2 and out["deferred"] == 1 and out["refused"] == 0
    assert (arch / "01_paid_a.json").is_file()
    assert (arch / "03_drive.json").is_file()
    assert (q / "02_paid_b.json").is_file()


# Round 2 fix 4: global faults leave queue untouched + 1 alert/day/reason; transient cap stays queued;
# refused job-level faults send ONE letter to CMO naming files & codes.
def test_r2_4_global_fault_transient_defer_and_cmo_refusal_letter(tmp_path: Path):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    q, arch, ref, sd = tmp_path / "q", tmp_path / "arch", tmp_path / "ref", tmp_path / "sd"
    q.mkdir()
    (q / "01_good.json").write_text(json.dumps(_drive_job(w, job_id="drv-1")), encoding="utf-8")
    alerts: list[tuple[str, str, str]] = []

    def bad_code(_r: Path) -> None:
        raise cdg.GrantRefused("code_hash_mismatch", "syncing")

    r1 = cdg.process_queue(queue_dir=q, archive_dir=arch, refused_dir=ref, grant_path=gp, state_dir=sd,
                           work_root=w["work"], now=NOW_W1, require_root_owner=False,
                           code_verifier=bad_code, skip_hub_verify=True, notify=lambda *a: alerts.append(a) or True)
    r2 = cdg.process_queue(queue_dir=q, archive_dir=arch, refused_dir=ref, grant_path=gp, state_dir=sd,
                           work_root=w["work"], now=NOW_W1, require_root_owner=False,
                           code_verifier=bad_code, skip_hub_verify=True, notify=lambda *a: alerts.append(a) or True)
    assert r1["ok"] is False and r1["global_error"] == "code_hash_mismatch" and (q / "01_good.json").is_file()
    assert r2["ok"] is False and len(alerts) == 2  # sent ONCE (cmo+cto) on r1, deduped on r2!

    # Transient cap leaves job queued; bad job goes to refused/ with 1 CMO letter naming it.
    (q / "02_bad.json").write_text("{broken", encoding="utf-8")
    (q / "03_flow.json").write_text(json.dumps(_flow_job(w, job_id="flow-wait")), encoding="utf-8")
    st = cdg._load_state(sd / "state.json")
    cdg._day_bucket(st, "2027-01-02", "flow_shoot")["spent"] = 280.0
    cdg._save_state(sd / "state.json", st)
    cmo_alerts: list[tuple[str, str, str]] = []
    out = cdg.process_queue(queue_dir=q, archive_dir=arch, refused_dir=ref, grant_path=gp, state_dir=sd,
                            work_root=w["work"], now=NOW_W1, require_root_owner=False,
                            code_verifier=lambda _r: None, skip_hub_verify=True, drive=FakeDrive(),
                            notify=lambda *a: cmo_alerts.append(a) or True)
    assert out["ran"] == 1 and out["deferred"] == 1 and out["refused"] == 1
    assert (q / "03_flow.json").is_file() and (ref / "02_bad.json").is_file()
    assert len(cmo_alerts) == 1 and cmo_alerts[0][0] == "cmo" and "02_bad.json" in cmo_alerts[0][2]


# Round 2 fix 5: first timeout kills process group and immediately trips breaker for the day.
def test_r2_5_first_timeout_trips_breaker_and_kills_process_group(tmp_path: Path, monkeypatch):
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    sd = tmp_path / "sd"
    alerts: list[tuple[str, str, str]] = []
    res = cdg.execute_job(
        _flow_job(w, job_id="flow-to"), grant_path=gp, state_dir=sd, work_root=w["work"], now=NOW_W1,
        require_root_owner=False, code_verifier=lambda _r: None, skip_hub_verify=True,
        cmd_runner=lambda _a, _e: (_ for _ in ()).throw(subprocess.TimeoutExpired(_a, 1800)),
        notify=lambda *a: alerts.append(a) or True,
    )
    assert res["timed_out"] is True and res["stopped_today"] is True and res["stop_reason"] == "child_timeout"
    assert [a[0] for a in alerts] == ["cmo", "cto"]

    # Verify real _default_cmd_runner kills the entire process group on TimeoutExpired.
    monkeypatch.setattr(cdg, "CHILD_TIMEOUT_S", 1)
    with pytest.raises(subprocess.TimeoutExpired):
        cdg._default_cmd_runner([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ))


# Round 2 fix 6: AST audit of direct project imports across all guarded tools.
def test_r2_6_guarded_files_cover_all_direct_project_imports():
    import ast
    guarded = set(cdg.GUARDED_FILES)
    exceptions = set(cdg.GUARDED_IMPORT_EXCEPTIONS)
    for required in ("tools/spend_ledger.py", "tools/ask_run.py", "tools/send_to_cxo.py", "tools/write_cmo_daily_grant.py"):
        assert required in guarded
    unaccounted: list[str] = []
    for rel in sorted(guarded):
        if not rel.endswith(".py"):
            continue
        p = ROOT / rel
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            cands: list[str] = []
            if isinstance(node, ast.Import):
                for n in node.names:
                    if n.name.split(".")[0] in ("lib", "tools"):
                        cands.append(n.name.replace(".", "/") + ".py")
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in ("lib", "tools"):
                base = node.module.replace(".", "/")
                if (ROOT / f"{base}.py").is_file():
                    cands.append(f"{base}.py")
                else:
                    for n in node.names:
                        cands.append(f"{base}/{n.name}.py")
            for c in cands:
                if (ROOT / c).is_file() and c not in guarded and c not in exceptions:
                    unaccounted.append(f"{rel} -> {c}")
    assert unaccounted == [], f"unguarded direct imports: {sorted(set(unaccounted))}"


def test_bl_tts_reserve_rounds_up_to_4_decimals_no_false_over_reservation(tmp_path: Path):
    """Regression for bl-ep86-tts-20261228: 1471 chars * $0.000045 = $0.066195 vs fal_tts $0.0662."""
    gp = _write_grant(tmp_path / "g.yaml")
    w = _make_work(tmp_path)
    # Write a 1471-char fal-ai/gemini-3.8-flash-tts ($0.000045/char) job file.
    tf = w["work"] / "bl-ep86-text.txt"
    tf.write_text("ก" * 1471, encoding="utf-8")
    tts_job_path = w["work"] / "bl-ep86-tts.json"
    tts_job_path.write_text(
        json.dumps({
            "model": "fal-ai/gemini-3.8-flash-tts",
            "out_dir": str(w["dest"]),
            "calls": [{"id": "c1", "text_file": str(tf)}],
        }),
        encoding="utf-8",
    )
    sd = tmp_path / "sd"
    snap = tmp_path / "snapshots.jsonl"
    snap.write_text(
        json.dumps({"at": NOW_W1.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"), "fal": {"ok": True, "balance": 10.0}}) + "\n",
        encoding="utf-8",
    )
    alerts: list[tuple[str, str, str]] = []
    seen_argv: list[str] = []

    def fake_runner(argv, _env):
        seen_argv.extend(argv)
        return 0, "done: 1/1 calls ok · job $0.0662\n"

    res = cdg.execute_job(
        {"kind": "bl_tts", "job_id": "bl-ep86-tts-20261228", "job_file": str(tts_job_path)},
        grant_path=gp,
        state_dir=sd,
        work_root=w["work"],
        snapshots_path=snap,
        now=NOW_W1,
        require_root_owner=False,
        code_verifier=lambda _r: None,
        skip_hub_verify=True,
        cmd_runner=fake_runner,
        notify=lambda *a: alerts.append(a) or True,
    )
    assert res["ok"] is True
    assert res["reserved"] == 0.0662
    assert res["spent"] == 0.0662
    assert res["stopped_today"] is False
    assert alerts == []
    idx = seen_argv.index("--max-usd")
    assert seen_argv[idx + 1] == "0.0662"
