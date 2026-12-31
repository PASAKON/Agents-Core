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
    assert "--risk" in argv and argv[argv.index("--risk") + 1] == "amber"
    assert "--fields" in argv and "--quiet" in argv
    fields = json.loads(argv[argv.index("--fields") + 1])
    assert {"title", "channel", "when", "hashtags"} <= set(fields)
    assert len(argv[argv.index("--what") + 1]) <= 40
    assert len(argv[argv.index("--does") + 1]) <= 70
    assert len(argv[argv.index("--impact") + 1]) <= 70

    u_argv = lgp.build_unsend_ask_run_argv(pf.post_key, why="Rollback")
    assert u_argv[u_argv.index("--risk") + 1] == "amber"

    # open_group must include deadline whenever screen_guard is True (post_once.py:291)
    open_job = lgp.WinboxOps().build_open_group_job(pf, r"C:\tmp\open")
    assert open_job["screen_guard"] is True
    assert open_job.get("deadline")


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


def test_toolbar_ocr_and_wrong_room(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from PIL import Image

    path = tmp_path / "open.png"
    Image.new("RGB", (1920, 1040), "white").save(path)
    readings = iter(["=", "=", "(~ ) MoonieX VIP (850)"])

    def read(cmd, **kwargs):
        value = next(readings)
        if "VIP" in value:
            with Image.open(cmd[1]) as cropped:
                assert cropped.size == (960, 62)
        return SimpleNamespace(returncode=0, stdout=value)

    header = helper.ocr_header_from_window_image(path, run_fn=read)
    for slug in ("mooniex_vip", "mooniex_tradetech", "black_liquidity"):
        ok, _ = send_incidents.verify_line_room_match(
            expected_room=slug, observed_peek=f"OK {header}", state_dir=tmp_path / slug,
        )
        assert ok == (slug == "mooniex_vip")


def test_posts_require_final_send_proof(tmp_path: Path) -> None:
    folder = tmp_path / "0123456789abcdef"
    folder.mkdir()
    (folder / "job.json").write_text("{}")
    result = folder / "result.json"
    result.write_text(json.dumps({"ok": True, "header_text": "="}))
    assert lgp.list_posts(tmp_path)[0]["ok"] is False
    proof = dict(FakeWinbox().post_result, post_key=folder.name)
    result.write_text(json.dumps(proof))
    assert lgp.list_posts(tmp_path)[0]["ok"] is False
    (folder / "shot-sent.png").write_bytes(b"proof")
    assert lgp.list_posts(tmp_path)[0]["ok"] is True
    result.write_text(json.dumps(dict(proof, partial=True)))
    assert lgp.list_posts(tmp_path)[0]["ok"] is False


@pytest.mark.parametrize("bad_room", [False, True])
def test_live_check_never_posts_or_clears_pause(tmp_path: Path, bad_room: bool, monkeypatch) -> None:
    class Probe(FakeWinbox):
        def open_group(self, pf, staged, local_dir):
            (local_dir / "shot-open.png").write_bytes(b"proof")
            return {"ok": True, "header_text": "Keep Memo" if bad_room else pf.canonical_group}

    ops = Probe()
    monkeypatch.setattr(send_incidents, "clear_pipe_pause", lambda *args, **kwargs: pytest.fail("unpaused"))
    if bad_room:
        with pytest.raises(lgp.PipeError, match="Room check failed"):
            lgp.check_rooms(ops=ops, root=tmp_path, home_lock_fn=lambda _: {})
    else:
        assert lgp.check_rooms(ops=ops, root=tmp_path, home_lock_fn=lambda _: {}) == [
            "mooniex_vip", "mooniex_tradetech", "black_liquidity",
        ]
    assert "keep_memo:True" in ops.calls
    assert "stage_payload" not in ops.calls
    assert not any(call.startswith("post_group:") for call in ops.calls)
    assert ops.calls[-1] == "lease_give_back"


def test_windows_helper_pure_guards(tmp_path: Path) -> None:
    assert helper.needs_qr_refresh(["This QR code is no longer valid"]) is True
    assert helper.needs_qr_refresh(["Scan QR code"]) is False
    assert helper.extract_verification_code(["2026", "Verification code: 4829"]) == "4829"
    assert helper.is_keep_memo_header_safe(["Keep Memo"])[0] is True
    assert helper.is_keep_memo_header_safe(["MoonieX VIP"])[0] is False
    assert helper.is_keep_memo_header_safe(["Keep Memo", "BLACK LIQUIDITY"])[0] is False
    page = helper.render_qr_html(verification_code="4829")
    assert "/qr.png" in page and "4829" in page and "รีเฟรช QR Code" in page
    assert "<title>LINE QR Code Login</title>" in page

    # Round-2 Fix 4: exact relay-home.mjs positional create + launch + /login/qrcode + --by normalization
    create_cmd, launch_cmd = helper.build_relay_home_cmds()
    assert create_cmd[2:4] == ["create", "line-desktop-win"]
    assert "--name" not in create_cmd
    assert "/login/qrcode" in create_cmd[create_cmd.index("--url") + 1]
    assert launch_cmd[2:4] == ["launch", "line-desktop-win"]
    open_cmd = helper.build_relay_open_cmd(by_session="coo-pipe")
    assert "open" in open_cmd
    assert "/login/qrcode" in open_cmd[open_cmd.index("--site") + 1]
    assert open_cmd[open_cmd.index("--by") + 1] == "cto-pipe167"

    # Round-2 Fix 1: Qt6 Win32 relative coords + cropped region diff boxes
    coords = helper.line_ui_coords((0, 0, 1920, 1040))
    assert coords["chats_tab"] == (31, 104)
    assert coords["all_subtab"] == (76, 24)
    assert coords["search_box"] == (195, 82)
    assert coords["first_result"] == (210, 166)
    assert coords["composer"] == (650, 952)
    crops = helper.line_ui_crops(1920, 1040)
    assert crops["search"] == (70, 56, 360, 112)
    assert crops["header"] == (375, 8, 1050, 60)
    assert crops["composer"] == (365, 890, 1910, 1020)
    assert crops["chat"] == (365, 65, 1910, 880)

    # Round-2 Fix 1: bounded UIA walk stops before expanding ListControl children at depth > 0
    class FakeNode:
        def __init__(self, name: str, ctype: str, children: list = ()):
            self.Name = name
            self.ControlTypeName = ctype
            self.ClassName = ctype
            self._children = list(children)
            self.expanded = False

        def GetChildren(self):
            self.expanded = True
            return self._children

    deep = FakeNode("SHOULD_NOT_WALK", "TextControl")
    lst = FakeNode("ChatsList", "ListControl", [deep])
    root = FakeNode("LINE", "WindowControl", [lst])
    texts = helper._shallow_texts(root)
    assert "SHOULD_NOT_WALK" not in texts
    assert lst.expanded is False

    # Round-2 Fix 2: OCR header fallback uses 2x crop and returns Tesseract output
    from types import SimpleNamespace
    from PIL import Image

    win_img = tmp_path / "win.png"
    Image.new("RGB", (1200, 800), (20, 20, 20)).save(win_img, "PNG")
    got_cmd: list[str] = []

    def fake_run(cmd, **_kw):
        got_cmd.extend(cmd)
        return SimpleNamespace(returncode=0, stdout="Keep Memo\n")

    assert helper.ocr_header_from_window_image(win_img, run_fn=fake_run) == "Keep Memo"
    assert "-l" in got_cmd and "eng+tha" in got_cmd and "--psm" in got_cmd and "7" in got_cmd


def test_pixel_diff_score_counts_sampled_pixels_without_area_dilution() -> None:
    from PIL import Image, ImageDraw

    assert helper.MIN_SEARCH_DIFF_PX == 6.0
    assert helper.MIN_COMPOSER_DIFF_PX == 10.0
    assert helper.MIN_CHAT_DIFF_PX == 20.0

    # Identical 1920x1040 frames return 0.0.
    base_full = Image.new("RGB", (1920, 1040), (245, 245, 245))
    assert helper.pixel_diff_score(base_full, base_full.copy()) == 0.0

    # Small 14px-tall text inside a large 1545x130 composer crop clears >= 20 sampled pixels.
    comp_a = Image.new("RGB", (1545, 130), (255, 255, 255))
    comp_b = comp_a.copy()
    ImageDraw.Draw(comp_b).text((24, 42), "[UIUX-CHECK-1111222233334444]", fill=(20, 20, 20))
    comp_diff = helper.pixel_diff_score(comp_a, comp_b)
    assert comp_diff >= 20.0
    assert comp_diff >= helper.MIN_COMPOSER_DIFF_PX

    # Small 14px-tall text inside a huge 1545x815 chat crop clears >= 20 sampled pixels.
    chat_a = Image.new("RGB", (1545, 815), (140, 175, 210))
    chat_b = chat_a.copy()
    ImageDraw.Draw(chat_b).text((1200, 740), "[UIUX-CHECK-1111222233334444]", fill=(15, 15, 15))
    chat_diff = helper.pixel_diff_score(chat_a, chat_b)
    assert chat_diff >= 20.0
    assert chat_diff >= helper.MIN_CHAT_DIFF_PX


def test_ocr_header_retries_icon_trimmed_crop_and_bounded_children(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from PIL import Image

    win_img = tmp_path / "win_hdr.png"
    Image.new("RGB", (1920, 1040), (255, 255, 255)).save(win_img, "PNG")
    calls: list[tuple[int, int]] = []

    def fake_retry(cmd, **_kw):
        crop_path = Path(cmd[1])
        with Image.open(crop_path) as crop_im:
            calls.append(crop_im.size)
        out = "---" if len(calls) == 1 else "Keep Memo"
        return SimpleNamespace(returncode=0, stdout=out)

    assert helper.ocr_header_from_window_image(win_img, run_fn=fake_retry) == "Keep Memo"
    assert len(calls) == 2
    assert calls[0] == ((1050 - 375) * 2, (60 - 8) * 2)
    assert calls[1] == ((900 - 398) * 2, (52 - 12) * 2)

    single_calls = 0

    def fake_single(_cmd, **_kw):
        nonlocal single_calls
        single_calls += 1
        return SimpleNamespace(returncode=0, stdout="Keep Memo")

    assert helper.ocr_header_from_window_image(win_img, run_fn=fake_single) == "Keep Memo"
    assert single_calls == 1

    class SibNode:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.next_node: SibNode | None = None

        def GetNextSiblingControl(self):
            return self.next_node

    nodes = [SibNode(i) for i in range(25)]
    for i in range(24):
        nodes[i].next_node = nodes[i + 1]

    class SibParent:
        def GetFirstChildControl(self):
            return nodes[0]

        def GetChildren(self):
            raise AssertionError("GetChildren must not be called when GetFirstChildControl works")

    got = helper._iter_bounded_children(SibParent(), max_siblings=10)
    assert [n.idx for n in got] == list(range(10))

    class FallbackParent:
        def GetChildren(self):
            return list(range(25))

    assert helper._iter_bounded_children(FallbackParent(), max_siblings=10) == list(range(10))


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
