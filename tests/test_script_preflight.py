"""Offline unit tests for tools/script_preflight.py and cmo_daily_grant receipt enforcement."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import cmo_daily_grant as cdg  # noqa: E402
from tools import script_preflight as sp  # noqa: E402

NOW = dt.datetime(2026, 12, 28, 9, 30, tzinfo=dt.timezone.utc)
CFG_SRC = ROOT / "config" / "creative" / "script-preflight.yaml"


def _write_meta(path: Path, **overrides: Any) -> Path:
    data: dict[str, Any] = {
        "intel_date": "2026-12-28",
        "edit_template_id": "T2",
        "script_pattern_id": "S1",
        "slot_type": "experiment",
        "exp_id": "EXP-20261228-01",
        "arm": "A",
        "dba_anchors": {
            "sighting_0_3s": "bl_dupe_face",
            "mid_ownership": "bl_badge_dossier",
            "end_memory_beat": "bl_sonic_id",
        },
    }
    data.update(overrides)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _write_intel(
    path: Path, *, age_h: float = 2.0, avoid_rules: Any = None, base_now: dt.datetime | None = None
) -> Path:
    ref = base_now or NOW
    gen = (ref - dt.timedelta(hours=age_h)).isoformat().replace("+00:00", "Z")
    lines = [f'generated_at: "{gen}"']
    if avoid_rules is not None:
        import yaml
        lines.append(yaml.safe_dump({"avoid_rules": avoid_rules}, allow_unicode=True, sort_keys=False).strip())
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_script(path: Path, text: str = "เปิดโปงโบรกสายมืดครับ อย่าให้ใครกินเงียบ") -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_pass_and_signed_receipt_roundtrip(tmp_path: Path):
    script = _write_script(tmp_path / "SCRIPT.tsv")
    meta = _write_meta(tmp_path / "meta.json")
    intel = _write_intel(tmp_path / "latest.yaml", age_h=4.0, base_now=dt.datetime.now(dt.timezone.utc))
    receipt_file = tmp_path / "receipt.json"

    rc = sp.main([
        "check",
        "--channel", "black_liquidity",
        "--script", str(script),
        "--meta", str(meta),
        "--latest-intel", str(intel),
        "--require-intel",
        "--caption", "อย่าให้ใครกินเงียบ #blackliquidity #forex #gold #trading",
        "--write-receipt", str(receipt_file),
        "--json",
    ])
    assert rc == sp.EXIT_OK
    assert receipt_file.is_file()
    verified = sp.verify_receipt(
        receipt_file,
        expected_channel="black_liquidity",
        expected_script_sha256=hashlib.sha256(script.read_bytes()).hexdigest(),
        expected_script_path=script,
    )
    assert verified["status"] == "pass"
    assert verified["intel_date"] == "2026-12-28"

    # Tampering invalidates receipt signature
    tampered = json.loads(receipt_file.read_text(encoding="utf-8"))
    tampered["intel_date"] = "2099-01-01"
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="integrity hash mismatch"):
        sp.verify_receipt(tampered_path)


def test_intel_missing_and_stale(tmp_path: Path):
    script = _write_script(tmp_path / "s.txt")
    meta = _write_meta(tmp_path / "meta.json")

    res_miss = sp.check_preflight(
        channel="black_liquidity",
        script_path=script,
        meta_path=meta,
        latest_intel_path=tmp_path / "absent.yaml",
        require_intel=True,
        now=NOW,
    )
    assert not res_miss.ok
    assert sp.E_INTEL_MISSING in {v.code for v in res_miss.violations}

    stale_intel = _write_intel(tmp_path / "stale.yaml", age_h=48.0)
    res_stale = sp.check_preflight(
        channel="black_liquidity",
        script_path=script,
        meta_path=meta,
        latest_intel_path=stale_intel,
        require_intel=True,
        now=NOW,
    )
    assert not res_stale.ok
    assert sp.E_INTEL_STALE in {v.code for v in res_stale.violations}

    bad_meta = _write_meta(tmp_path / "bad_meta.json", slot_type="experiment", exp_id="", arm="")
    fresh_intel = _write_intel(tmp_path / "fresh.yaml", age_h=1.0)
    res_meta = sp.check_preflight(
        channel="black_liquidity",
        script_path=script,
        meta_path=bad_meta,
        latest_intel_path=fresh_intel,
        now=NOW,
    )
    assert not res_meta.ok
    assert sp.E_INTEL_MISSING in {v.code for v in res_meta.violations}


def test_avoid_rule_violations(tmp_path: Path):
    script = _write_script(tmp_path / "s.txt", "คุณรู้ไหมว่าทำไมโบรกนี้ล็อกถอนครับ")
    meta = _write_meta(tmp_path / "meta.json", edit_template_id="T2", script_pattern_id="S1")
    intel = _write_intel(
        tmp_path / "latest.yaml",
        avoid_rules={
            "black_liquidity": {
                "banned_templates": ["T2"],
                "banned_patterns": ["S1"],
                "banned_hook_phrases": ["คุณรู้ไหมว่าทำไม"],
            }
        },
    )
    res = sp.check_preflight(
        channel="black_liquidity",
        script_path=script,
        meta_path=meta,
        latest_intel_path=intel,
        now=NOW,
    )
    assert not res.ok
    avoid = [v for v in res.violations if v.code == sp.E_AVOID_RULE_VIOLATION]
    assert len(avoid) == 3
    assert any(v.line == 1 for v in avoid)


def test_voice_pronoun_ai_slop_compliance_and_caption_leak(tmp_path: Path):
    script = _write_script(
        tmp_path / "bad.txt",
        "\n".join([
            "ในยุคที่ตลาดผันผวน — เราจะไปดูกัน",
            "นี่ไม่ใช่แค่ข่าว แต่คือบทเรียนสำคัญ",
            "สรุปแบบนี้ได้เลยค่ะทุกคน",
            "เทคนิคนี้การันตีกำไรแน่นอน",
        ]),
    )
    meta = _write_meta(tmp_path / "meta.json")
    intel = _write_intel(tmp_path / "latest.yaml")
    res = sp.check_preflight(
        channel="black_liquidity",
        script_path=script,
        meta_path=meta,
        latest_intel_path=intel,
        caption="เปิดโปงโบรกสายมืด (Arm A + BL Grid Cover)",
        now=NOW,
    )
    assert not res.ok
    codes = {v.code for v in res.violations}
    assert {sp.E_AI_SLOP, sp.E_VOICE_PRONOUN, sp.E_COMPLIANCE, sp.E_CAPTION_INTERNAL_LEAK} <= codes
    assert any(v.code == sp.E_VOICE_PRONOUN and v.line == 3 for v in res.violations)
    assert any(v.code == sp.E_COMPLIANCE and v.line == 4 for v in res.violations)


def test_dba_anchor_missing_and_invalid_asset(tmp_path: Path):
    script = _write_script(tmp_path / "ok.txt")
    intel = _write_intel(tmp_path / "latest.yaml")
    meta_missing = _write_meta(
        tmp_path / "meta1.json",
        dba_anchors={"sighting_0_3s": "bl_dupe_face", "mid_ownership": "mpk_emblem"},
    )
    res = sp.check_preflight(
        channel="black_liquidity",
        script_path=script,
        meta_path=meta_missing,
        latest_intel_path=intel,
        now=NOW,
    )
    assert not res.ok
    dba_errs = [v for v in res.violations if v.code == sp.E_DBA_ANCHOR_MISSING]
    assert len(dba_errs) == 2  # invalid asset on mid_ownership + missing end_memory_beat

    # CLI exits 2 on refusal
    rc = sp.main([
        "check", "--channel", "black_liquidity",
        "--script", str(script), "--meta", str(meta_missing), "--latest-intel", str(intel),
    ])
    assert rc == sp.EXIT_REFUSED


def test_cmo_daily_grant_preflight_receipt_enforcement(tmp_path: Path):
    repo_fake = tmp_path / "repo"
    cfg_dir = repo_fake / "config" / "creative"
    cfg_dir.mkdir(parents=True)
    # Copy templates & start with enforce_in_cmo_grant: true
    (cfg_dir / "edit-templates.yaml").write_text(
        (ROOT / "config" / "creative" / "edit-templates.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cfg_text = CFG_SRC.read_text(encoding="utf-8").replace("enforce_in_cmo_grant: false", "enforce_in_cmo_grant: true")
    cfg_path = cfg_dir / "script-preflight.yaml"
    cfg_path.write_text(cfg_text, encoding="utf-8")

    # Build minimal grant + work + bl_tts job
    bkk = dt.timezone(dt.timedelta(hours=7))
    now_w1 = dt.datetime(2027, 1, 2, 10, 0, tzinfo=bkk)
    gp = tmp_path / "g.yaml"
    gp.write_text(
        "\n".join([
            "card_id: RUN-20261228-0100-abcd",
            "start_date: 2026-12-28",
            "end_date: 2027-01-31",
            "flow_week1_end_date: 2027-01-03",
            "flow_week1_daily_credits: 280",
            "flow_daily_credits: 145",
            "flow_week1_weekly_credits: 1960",
            "flow_weekly_credits: 1015",
            "flow_credit_per_shot:",
            '  "Omni 1.1 Flash|720p": 24',
            "bl_tts_daily_usd: 0.50",
            "bl_tts_weekly_usd: 4.20",
            "bl_tts_call_max_usd: 0.95",
            "fal_min_balance_usd: 3.00",
            "fal_balance_max_age_min: 60",
            "drive_folders:",
            "  mypasakon: 1TYQbXsEduH-gWMtfpwrMZq2r6x0PiU51",
            "  bl: 1vg8j7DY_hPE-X3yyTsp6ZrM8Gf72cfVG",
        ]) + "\n",
        encoding="utf-8",
    )
    gp.chmod(0o644)
    work = tmp_path / "work"
    ep = work / "ep88"
    ep.mkdir(parents=True)
    script = _write_script(ep / "narration.txt", "เปิดโปงโบรกสายมืดครับ อย่าให้ใครกินเงียบ")
    meta = _write_meta(ep / "meta.json")
    intel = _write_intel(tmp_path / "latest.yaml")
    tts_job = ep / "tts.json"
    tts_job.write_text(json.dumps({
        "model": "fal-ai/gemini-3.8-flash-tts",
        "out_dir": str(ep / "out"),
        "calls": [{"id": "c1", "text_file": str(script)}],
    }), encoding="utf-8")
    snap = tmp_path / "snapshots.jsonl"
    snap.write_text(
        json.dumps({"at": now_w1.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"), "fal": {"ok": True, "balance": 10.0}}) + "\n",
        encoding="utf-8",
    )
    sd = tmp_path / "sd"
    raw_job = {"kind": "bl_tts", "job_id": "bl-ep88", "job_file": str(tts_job), "channel": "black_liquidity"}

    # 1. Missing receipt when enforce=true -> preflight_receipt_missing
    with pytest.raises(cdg.GrantRefused) as exc_info:
        cdg.execute_job(
            raw_job, grant_path=gp, state_dir=sd, work_root=work, repo_root=repo_fake,
            snapshots_path=snap, now=now_w1, require_root_owner=False,
            code_verifier=lambda _r: None, skip_hub_verify=True,
            cmd_runner=lambda _a, _e: (0, "done: 1/1 calls ok · job $0.01\n"),
        )
    assert exc_info.value.code == "preflight_receipt_missing"

    # 2. Mismatched script receipt -> preflight_receipt_invalid
    other_script = _write_script(ep / "other.txt", "สคริปต์อีกตอนครับ")
    bad_res = sp.check_preflight(
        channel="black_liquidity", script_path=other_script, meta_path=meta,
        latest_intel_path=intel, config_path=cfg_path, now=NOW,
    )
    assert bad_res.ok and bad_res.receipt is not None
    bad_receipt = ep / "bad_receipt.json"
    bad_receipt.write_text(json.dumps(bad_res.receipt), encoding="utf-8")
    with pytest.raises(cdg.GrantRefused) as exc_bad:
        cdg.execute_job(
            {**raw_job, "preflight_receipt": str(bad_receipt)},
            grant_path=gp, state_dir=sd, work_root=work, repo_root=repo_fake,
            snapshots_path=snap, now=now_w1, require_root_owner=False,
            code_verifier=lambda _r: None, skip_hub_verify=True,
            cmd_runner=lambda _a, _e: (0, "done: 1/1 calls ok · job $0.01\n"),
        )
    assert exc_bad.value.code == "preflight_receipt_invalid"

    # 3. Valid matching receipt -> PASS
    good_res = sp.check_preflight(
        channel="black_liquidity", script_path=script, meta_path=meta,
        latest_intel_path=intel, config_path=cfg_path, now=NOW,
    )
    assert good_res.ok and good_res.receipt is not None
    good_receipt = ep / "good_receipt.json"
    good_receipt.write_text(json.dumps(good_res.receipt), encoding="utf-8")
    out = cdg.execute_job(
        {**raw_job, "preflight_receipt": str(good_receipt)},
        grant_path=gp, state_dir=sd, work_root=work, repo_root=repo_fake,
        snapshots_path=snap, now=now_w1, require_root_owner=False,
        code_verifier=lambda _r: None, skip_hub_verify=True,
        cmd_runner=lambda _a, _e: (0, "done: 1/1 calls ok · job $0.0018\n"),
        notify=lambda *a: True,
    )
    assert out["ok"] is True


def test_human_voice_120_glyphs_pronouns_and_rule7_links(tmp_path: Path):
    meta_bl = _write_meta(tmp_path / "meta_bl.json")
    meta_mpk = _write_meta(
        tmp_path / "meta_mpk.json",
        dba_anchors={
            "sighting_0_3s": "mpk_golf_rich_beanie",
            "mid_ownership": "mpk_emblem",
            "end_memory_beat": "mpk_catchphrase",
        },
    )
    intel = _write_intel(tmp_path / "latest.yaml")

    # 1. All 13 banned social glyphs caught in script AND caption
    for glyph in ("—", "–", "…", "“", "”", "‘", "’", "«", "»", "·", "→", "←", "×"):
        s = _write_script(tmp_path / "g.txt", f"ข้อความ {glyph} ทดสอบ")
        r_s = sp.check_preflight(channel="black_liquidity", script_path=s, meta_path=meta_bl, latest_intel_path=intel, now=NOW)
        assert not r_s.ok and sp.E_AI_SLOP in {v.code for v in r_s.violations}, f"missed glyph {glyph!r}"
        s_ok = _write_script(tmp_path / "ok.txt", "ข้อความทดสอบปกติ")
        r_c = sp.check_preflight(channel="black_liquidity", script_path=s_ok, meta_path=meta_bl, latest_intel_path=intel, caption=f"แคปชัน {glyph} เทสต์", now=NOW)
        assert not r_c.ok and sp.E_AI_SLOP in {v.code for v in r_c.violations}, f"missed caption glyph {glyph!r}"

    # 2. Pronoun isolation: BL allows กู/มึง in spoken script, BLOCKS in caption; MPK BLOCKS everywhere
    bl_spoken = _write_script(tmp_path / "bl_ok.txt", "มึงไม่ได้โดนแฮ็ก กูเปิดหลักฐานให้ดู")
    assert sp.check_preflight(channel="black_liquidity", script_path=bl_spoken, meta_path=meta_bl, latest_intel_path=intel, caption="ดูหลักฐานก่อนตัดสินใจ", now=NOW).ok
    r_bl_cap = sp.check_preflight(channel="black_liquidity", script_path=bl_spoken, meta_path=meta_bl, latest_intel_path=intel, caption="มึงต้องดูคลิปนี้", now=NOW)
    assert not r_bl_cap.ok and sp.E_VOICE_PRONOUN in {v.code for v in r_bl_cap.violations}
    r_mpk_sp = sp.check_preflight(channel="mypasakon", script_path=bl_spoken, meta_path=meta_mpk, latest_intel_path=intel, now=NOW)
    assert not r_mpk_sp.ok and sp.E_VOICE_PRONOUN in {v.code for v in r_mpk_sp.violations}

    # 3. Rule 7 public link & partner-code ban (while admin DM line passes)
    for bad in ("ดูที่ https://linktr.ee/mypasakon", "ใส่โค้ด MNVIP30", "ทัก www.example.com", "กรอก CodeXM ได้เลย"):
        s_bad = _write_script(tmp_path / "l.txt", bad)
        r = sp.check_preflight(channel="mypasakon", script_path=s_bad, meta_path=meta_mpk, latest_intel_path=intel, now=NOW)
        assert not r.ok and sp.E_COMPLIANCE in {v.code for v in r.violations}, f"missed Rule 7: {bad!r}"
    s_clean = _write_script(tmp_path / "clean.txt", "ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท")
    assert sp.check_preflight(channel="mypasakon", script_path=s_clean, meta_path=meta_mpk, latest_intel_path=intel, caption="ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท", now=NOW).ok
    assert sp.is_enforced_in_cmo_grant() is False
