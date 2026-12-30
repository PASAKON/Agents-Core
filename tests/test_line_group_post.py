"""Offline unit tests for #167 coo-line-group-post pipe (all 6 Iron Gates + /relay QR bridge + agy_permit)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import pytest

from lib import send_incidents
from tools import agy_permit, line_group_post as lgp, org_pipes
from windows import line_keep_memo_and_relay as helper

ROOT = Path(__file__).resolve().parents[1]
CWD = str(agy_permit.ROOT)


def _write_text(tmp_path: Path, body: str = "สวัสดีครับ\nยินดีให้บริการครับ\n") -> Path:
    p = tmp_path / "post.txt"
    p.write_text(body, encoding="utf-8")
    return p


def _write_png(tmp_path: Path, name: str = "banner.png") -> Path:
    p = tmp_path / name
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    return p


class FakeWinbox:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.peek_results: list[dict] = [{"ok": True, "line_state": "logged_in_ready", "account_sentinel": "G."}]
        self.relay_result: dict = {"ok": True, "rq_id": "rq-20261230-abcd", "port": 18985}
        self.km_result: dict = {"ok": True, "header_text": "Keep Memo", "search_diff": 12.0, "composer_diff": 8.0, "chat_diff": 9.0}
        self.open_result: dict = {"ok": True, "header_text": "(\U0001f319) MoonieX VIP"}
        self.post_result: dict = {"ok": True, "account_confirmed": "G.", "shot_sent": "shot-sent.png"}
        self.unsend_result: dict = {"ok": True, "removed": 2, "wanted": 2}
        self.busy_tasks = False
        self.ceo_held = False
        self._peek_idx = 0

    def check_ceo_hold(self) -> None:
        self.calls.append("ceo_check")
        if self.ceo_held:
            raise lgp.PipeError("CEO hold", lgp.EXIT_CEO_HOLD)

    def deploy_helper(self) -> str:
        self.calls.append("deploy_helper")
        return "A" * 64

    def tasks_busy(self) -> bool:
        return self.busy_tasks

    def take_lease(self, who: str, minutes: int = 15) -> None:
        self.calls.append(f"lease_take:{who}")

    def give_back_lease(self) -> None:
        self.calls.append("lease_give_back")

    def peek(self, post_key: str, local_dir: Path, attempt: int) -> dict:
        self.calls.append(f"peek:{attempt}")
        idx = min(self._peek_idx, len(self.peek_results) - 1)
        self._peek_idx += 1
        return self.peek_results[idx]

    def open_relay(self, post_key: str, local_dir: Path, by_session: str) -> dict:
        self.calls.append(f"open_relay:{by_session}")
        return self.relay_result

    def stage_payload(self, pf: lgp.PreflightResult, local_dir: Path) -> dict:
        self.calls.append("stage_payload")
        return {"win_dir": r"C:\tmp\job", "text_path": r"C:\tmp\job\message_utf8.txt", "images": [r"C:\tmp\job\img_0.png"] if pf.images else []}

    def keep_memo_drytest(self, pf: lgp.PreflightResult, staged: dict, local_dir: Path, *, no_send: bool = False) -> dict:
        self.calls.append(f"keep_memo:{no_send}")
        return self.km_result

    def open_group(self, pf: lgp.PreflightResult, staged: dict, local_dir: Path) -> dict:
        self.calls.append(f"open_group:{pf.slug}")
        return self.open_result

    def post_group(self, pf: lgp.PreflightResult, staged: dict, local_dir: Path) -> dict:
        self.calls.append(f"post_group:{pf.slug}")
        return self.post_result

    def unsend_group(self, post_key: str, job_data: dict, body: bytes, local_dir: Path) -> dict:
        self.calls.append(f"unsend_group:{post_key}")
        return self.unsend_result


def test_org_pipes_registers_coo_line_group_post() -> None:
    pipes = {p["id"]: p for p in org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")}
    row = pipes["coo-line-group-post"]
    assert row["owner_lane"] == "coo"
    assert row["tool"] == "tools/line_group_post.py"
    assert row["status"] == "working"
    assert (ROOT / row["tool"]).is_file()


def test_send_incidents_allowlist_includes_bl_and_keep_memo() -> None:
    assert "mooniex_vip" in send_incidents.LINE_ROOM_ALLOWLIST
    assert "mooniex_tradetech" in send_incidents.LINE_ROOM_ALLOWLIST
    assert send_incidents.LINE_ROOM_ALLOWLIST["black_liquidity"] == ("BLACK LIQUIDITY",)
    assert send_incidents.LINE_ROOM_ALLOWLIST["keep_memo"] == ("Keep Memo",)


def test_gate1_group_allowlist_tttm_parked_and_gob_forbidden(tmp_path: Path) -> None:
    txt = _write_text(tmp_path)
    img = _write_png(tmp_path)

    for alias, slug in [("MoonieX VIP", "mooniex_vip"), ("MoonieX TradeTech", "mooniex_tradetech"), ("BLACK LIQUIDITY", "black_liquidity")]:
        pf = lgp.run_preflight(
            group=alias,
            text_file=txt,
            images=[img],
            incidents_dir=tmp_path / "inc",
            queue_db=tmp_path / "q.sqlite3",
            check_text_fn=lambda _: None,
        )
        assert pf.slug == slug
        assert pf.account == "G."
        assert len(pf.post_key) == 16

    with pytest.raises(lgp.GroupParkedError):
        lgp.resolve_group("TTTM")
    with pytest.raises(lgp.GroupParkedError):
        lgp.resolve_group("(\U0001f319) TTTM")
    with pytest.raises(lgp.PipeError):
        lgp.resolve_group("Random Unlisted Room")

    for bad_acct in ("Mentor.Gob", "Mentor.GoB", "Gob", "gob"):
        with pytest.raises(lgp.PipeError):
            lgp.assert_account_mentor_g(bad_acct)


def test_gate1_text_rules_and_card_raise_builders(tmp_path: Path) -> None:
    for bad in [
        "ดูรายละเอียด https://example.com",
        "เปิดเว็บ www.example.com",
        "คืนรีเบต 80% ทุกไม้",
        "สมัครวันนี้รับสิทธิ์ไม่จำกัด",
        "สัญญาณ Buy 100% แม่นทุกไม้",
        "มีอักขระซ่อน\u202eครับ",
        "a\n" * 7,
    ]:
        with pytest.raises(lgp.PipeError):
            lgp.validate_message_text(bad.encode("utf-8"))

    txt = _write_text(tmp_path)
    img = _write_png(tmp_path)
    pf = lgp.run_preflight(
        group="MoonieX VIP",
        text_file=txt,
        images=[img],
        adhoc=True,
        incidents_dir=tmp_path / "inc",
        queue_db=tmp_path / "q.sqlite3",
        check_text_fn=lambda _: None,
    )
    cmd = lgp.card_command(pf)
    assert "--from-run-card" in cmd
    assert f"--expect-text-sha256={pf.text_sha256}" in cmd
    assert f"--expect-image-sha256={pf.images[0]['sha256']}" in cmd
    assert "--adhoc" in cmd

    argv = lgp.build_ask_run_argv(pf, why="Daily VIP note", quiet=True)
    assert "--template" in argv and "post" in argv
    assert "--fields" in argv and "--quiet" in argv
    fields = json.loads(argv[argv.index("--fields") + 1])
    assert {"title", "channel", "when", "hashtags"} <= set(fields)
    assert len(argv[argv.index("--what") + 1]) <= 40
    assert len(argv[argv.index("--does") + 1]) <= 70
    assert len(argv[argv.index("--impact") + 1]) <= 70


def test_gate1_paused_pipe_and_14day_duplicate(tmp_path: Path) -> None:
    txt = _write_text(tmp_path)
    inc_dir = tmp_path / "inc"
    q_db = tmp_path / "q.sqlite3"
    send_incidents.record_send_incident(pipe_id=lgp.PIPE_ID, channel="line_openchat:mooniex_vip", kind="wrong_recipient_refused", state_dir=inc_dir)
    with pytest.raises(lgp.PipeError) as exc:
        lgp.run_preflight(group="MoonieX VIP", text_file=txt, incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None)
    assert exc.value.exit_code == lgp.EXIT_PAUSED_OR_HASH

    send_incidents.clear_pipe_pause(lgp.PIPE_ID, state_dir=inc_dir)
    q = lgp.PostQueue(q_db)
    sha = hashlib.sha256(txt.read_bytes()).hexdigest()
    tid = q.enqueue(post_key="1111222233334444", group_slug="mooniex_vip", canonical_group="(\U0001f319) MoonieX VIP", holder="t", text_sha256=sha)
    q.finish(tid, "done", "sent")
    with pytest.raises(lgp.PipeError) as dup_exc:
        lgp.run_preflight(group="MoonieX TradeTech", text_file=txt, incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None)
    assert "duplicate" in str(dup_exc.value)


def test_gate2_cold_start_and_auto_relay_on_logout(tmp_path: Path) -> None:
    txt = _write_text(tmp_path)
    pf = lgp.run_preflight(group="MoonieX VIP", text_file=txt, incidents_dir=tmp_path / "inc", queue_db=tmp_path / "q.sqlite3", check_text_fn=lambda _: None)

    ops = FakeWinbox()
    ops.peek_results = [
        {"ok": True, "line_state": "not_running", "account_sentinel": "G."},
        {"ok": True, "line_state": "login_required", "account_sentinel": "G."},
    ]
    with pytest.raises(lgp.PipeError) as exc:
        lgp.execute_send(
            pf,
            from_run_card=True,
            offline_test=True,
            posts_dir=tmp_path / "posts",
            queue_db=tmp_path / "q.sqlite3",
            incidents_dir=tmp_path / "inc",
            ops=ops,
            home_lock_fn=lambda _: {"holder": None, "waiters": []},
            sleep_fn=lambda _: None,
        )
    assert exc.value.exit_code == lgp.EXIT_RELAY_OPENED
    assert "LINE_LOGIN_RELAY_OPENED rq-20261230-abcd" in str(exc.value)
    assert "lease_give_back" in ops.calls
    assert not any(c.startswith("post_group") for c in ops.calls)


def test_gate3_fifo_reap_stale_and_lunar_wait(tmp_path: Path) -> None:
    q_db = tmp_path / "q.sqlite3"
    q = lgp.PostQueue(q_db)
    old_tid = q.enqueue(post_key="aaaaaaaaaaaaaaaa", group_slug="mooniex_vip", canonical_group="(\U0001f319) MoonieX VIP", holder="old")
    old_ts = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(timespec="seconds").replace("+00:00", "Z")
    with q._connect() as conn:
        conn.execute("UPDATE post_queue SET created_at = ? WHERE ticket_id = ?", (old_ts, old_tid))
        conn.commit()
    assert q.reap_stale() == 1

    polls = {"n": 0}

    def fake_lock(_key: str) -> dict:
        polls["n"] += 1
        if polls["n"] == 1:
            return {"holder": {"owner": "care_runner-1"}, "waiters": []}
        return {"holder": None, "waiters": []}

    lgp.wait_for_lunar_clear(home_lock_fn=fake_lock, sleep_fn=lambda _: None)
    assert polls["n"] == 2

    with pytest.raises(lgp.PipeError) as exc:
        lgp.wait_for_lunar_clear(
            wait_s=0,
            home_lock_fn=lambda _: {"holder": None, "waiters": [{"owner": "ceo_card_replies", "purpose": "reply"}]},
            sleep_fn=lambda _: None,
        )
    assert exc.value.exit_code == lgp.EXIT_QUEUE_TIMEOUT


def test_gate4_keep_memo_failure_aborts_before_real_group(tmp_path: Path) -> None:
    txt = _write_text(tmp_path)
    pf = lgp.run_preflight(group="MoonieX VIP", text_file=txt, incidents_dir=tmp_path / "inc", queue_db=tmp_path / "q.sqlite3", check_text_fn=lambda _: None)
    ops = FakeWinbox()
    ops.km_result = {"ok": False, "error": "search_diff_too_low:1.0"}
    with pytest.raises(lgp.PipeError) as exc:
        lgp.execute_send(
            pf,
            from_run_card=True,
            offline_test=True,
            posts_dir=tmp_path / "posts",
            queue_db=tmp_path / "q.sqlite3",
            incidents_dir=tmp_path / "inc",
            ops=ops,
            home_lock_fn=lambda _: {"holder": None, "waiters": []},
            sleep_fn=lambda _: None,
        )
    assert exc.value.exit_code == lgp.EXIT_KEEP_MEMO_FAILED
    assert not any(c.startswith("open_group") for c in ops.calls)
    assert not any(c.startswith("post_group") for c in ops.calls)
    assert "lease_give_back" in ops.calls


def test_gate5_wrong_room_auto_pauses_and_aborts(tmp_path: Path) -> None:
    txt = _write_text(tmp_path)
    inc_dir = tmp_path / "inc"
    pf = lgp.run_preflight(group="MoonieX VIP", text_file=txt, incidents_dir=inc_dir, queue_db=tmp_path / "q.sqlite3", check_text_fn=lambda _: None)
    ops = FakeWinbox()
    ops.open_result = {"ok": True, "header_text": "BLACK LIQUIDITY"}
    with pytest.raises(lgp.PipeError) as exc:
        lgp.execute_send(
            pf,
            from_run_card=True,
            offline_test=True,
            posts_dir=tmp_path / "posts",
            queue_db=tmp_path / "q.sqlite3",
            incidents_dir=inc_dir,
            ops=ops,
            home_lock_fn=lambda _: {"holder": None, "waiters": []},
            sleep_fn=lambda _: None,
        )
    assert exc.value.exit_code == lgp.EXIT_WRONG_ROOM
    assert send_incidents.is_pipe_paused(lgp.PIPE_ID, state_dir=inc_dir) is True
    assert not any(c.startswith("post_group") for c in ops.calls)


def test_gate6_full_send_partial_send_pause_and_unsend_rollback(tmp_path: Path) -> None:
    txt = _write_text(tmp_path)
    img = _write_png(tmp_path)
    inc_dir = tmp_path / "inc"
    q_db = tmp_path / "q.sqlite3"
    posts_dir = tmp_path / "posts"

    pf = lgp.run_preflight(group="MoonieX VIP", text_file=txt, images=[img], incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None)
    ops = FakeWinbox()
    res = lgp.execute_send(
        pf,
        from_run_card=True,
        offline_test=True,
        posts_dir=posts_dir,
        queue_db=q_db,
        incidents_dir=inc_dir,
        ops=ops,
        home_lock_fn=lambda _: {"holder": None, "waiters": []},
        sleep_fn=lambda _: None,
    )
    assert res["ok"] is True
    assert ops.calls.index("keep_memo:False") < ops.calls.index("open_group:mooniex_vip") < ops.calls.index("post_group:mooniex_vip")
    assert (posts_dir / pf.post_key / "result.json").is_file()
    assert lgp.list_posts(posts_dir)[0]["key"] == pf.post_key

    # Unsend rollback verifies MD5 and runs unsend_group
    u_cmd = lgp.unsend_card_command(pf.post_key)
    assert f"unsend --from-run-card --key={pf.post_key}" in u_cmd
    u_res = lgp.execute_unsend(
        pf.post_key,
        from_run_card=True,
        offline_test=True,
        posts_dir=posts_dir,
        queue_db=q_db,
        ops=ops,
        home_lock_fn=lambda _: {"holder": None, "waiters": []},
        sleep_fn=lambda _: None,
    )
    assert u_res["ok"] is True
    assert f"unsend_group:{pf.post_key}" in ops.calls

    # Partial send pauses pipe and points to raise-unsend
    txt2 = tmp_path / "post2.txt"
    txt2.write_text("รอบที่สองครับ\n", encoding="utf-8")
    pf2 = lgp.run_preflight(group="BLACK LIQUIDITY", text_file=txt2, incidents_dir=inc_dir, queue_db=q_db, check_text_fn=lambda _: None)
    ops2 = FakeWinbox()
    ops2.open_result = {"ok": True, "header_text": "BLACK LIQUIDITY"}
    ops2.post_result = {"ok": False, "partial": True, "account_confirmed": "G."}
    with pytest.raises(lgp.PipeError) as p_exc:
        lgp.execute_send(
            pf2,
            from_run_card=True,
            offline_test=True,
            posts_dir=posts_dir,
            queue_db=q_db,
            incidents_dir=inc_dir,
            ops=ops2,
            home_lock_fn=lambda _: {"holder": None, "waiters": []},
            sleep_fn=lambda _: None,
        )
    assert p_exc.value.exit_code == lgp.EXIT_PARTIAL_OR_UNCONFIRMED
    assert f"raise-unsend --key {pf2.post_key}" in str(p_exc.value)
    assert send_incidents.is_pipe_paused(lgp.PIPE_ID, state_dir=inc_dir) is True


def test_windows_helper_pure_guards() -> None:
    assert helper.needs_qr_refresh(["This QR code is no longer valid"]) is True
    assert helper.needs_qr_refresh(["Scan QR code"]) is False
    assert helper.extract_verification_code(["2026", "Verification code: 4829"]) == "4829"
    assert helper.is_keep_memo_header_safe(["Keep Memo"])[0] is True
    assert helper.is_keep_memo_header_safe(["MoonieX VIP"])[0] is False
    assert helper.is_keep_memo_header_safe(["Keep Memo", "BLACK LIQUIDITY"])[0] is False
    page = helper.render_qr_html(verification_code="4829")
    assert "/qr.png" in page and "4829" in page and "รีเฟรช QR Code" in page
    assert "line-desktop-win" in " ".join(helper.build_relay_home_cmd())
    assert "open" in helper.build_relay_open_cmd()


@pytest.mark.parametrize("role", ["coo", "cmo", "cto"])
@pytest.mark.parametrize(
    "cmd",
    [
        f"bash scripts/hub/org-python.sh tools/line_group_post.py preflight --group 'MoonieX VIP' --text-file {agy_permit.HQ}/Work/a.txt --dry-run",
        f"bash scripts/hub/org-python.sh tools/line_group_post.py card --group 'MoonieX VIP' --text-file {agy_permit.HQ}/Work/a.txt --image {agy_permit.HQ}/Work/b.png",
        f"bash scripts/hub/org-python.sh tools/line_group_post.py raise --group 'BLACK LIQUIDITY' --text-file {agy_permit.HQ}/Work/a.txt --why 'test'",
        "bash scripts/hub/org-python.sh tools/line_group_post.py card-unsend --key 0123456789abcdef",
        "bash scripts/hub/org-python.sh tools/line_group_post.py raise-unsend --key 0123456789abcdef",
        "bash scripts/hub/org-python.sh tools/line_group_post.py posts",
        "bash scripts/hub/org-python.sh tools/line_group_post.py queue",
        "bash scripts/hub/org-python.sh tools/line_group_post.py --help",
    ],
)
def test_agy_permit_allows_line_group_post_room_subcommands(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is None


@pytest.mark.parametrize(
    ("role", "cmd"),
    [
        ("cgo", "bash scripts/hub/org-python.sh tools/line_group_post.py posts"),
        ("cfo", "bash scripts/hub/org-python.sh tools/line_group_post.py queue"),
        ("project_manager", "bash scripts/hub/org-python.sh tools/line_group_post.py posts"),
        ("project_head", "bash scripts/hub/org-python.sh tools/line_group_post.py posts"),
        ("coo", "bash scripts/hub/org-python.sh tools/line_group_post.py send --from-run-card --group 'MoonieX VIP'"),
        ("cmo", "bash scripts/hub/org-python.sh tools/line_group_post.py unsend --from-run-card --key 0123456789abcdef"),
        ("cto", "bash scripts/hub/org-python.sh tools/line_group_post.py open-relay"),
        ("coo", f"bash scripts/hub/org-python.sh tools/line_group_post.py preflight --group 'MoonieX VIP' --text-file {agy_permit.ROOT}/.env"),
        ("cmo", "bash scripts/hub/org-python.sh tools/line_group_post.py preflight --group 'MoonieX VIP' --text-file /etc/passwd"),
        ("cmo", f"bash scripts/hub/org-python.sh tools/line_group_post.py preflight --group 'MoonieX VIP' --text-file {agy_permit.SOMPONG}/state/chat.txt"),
    ],
)
def test_agy_permit_refuses_line_group_post_bad_role_subcmd_or_path(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, CWD, role) is not None
