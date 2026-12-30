"""ORG-283133 S2 (Parts A-C + H flag gating): letter delivery state, bounded retry,
no duplicates, start-time cutoff, old far-side compat, and flag-off preservation.

Every external edge (DB, mailbox, mesh, ShadowACP transport) is isolated in tmp_path.
No live DB, no live migration, no ssh, no Paseo CLI, 0 USD.
"""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lib import config, db as db_mod, letter_delivery, mailbox, mesh, notify as notify_mod, org_flags
from runners import watchdog
from tools import send_to_cxo as sc

ROOT = Path(__file__).resolve().parent.parent


def _load_shadow_acp():
    path = ROOT / "scripts" / "paseo" / "shadow-acp.py"
    spec = importlib.util.spec_from_file_location("shadow_acp_s2_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "tasks.db")
    db_mod.init()
    locks = tmp_path / "locks"
    locks.mkdir()
    monkeypatch.setattr(sc, "LOCKS_DIR", locks)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.setattr(org_flags, "FLAGS_DIR", tmp_path / "no-flags")
    monkeypatch.setenv("ORG_HOST", "contabo")
    monkeypatch.setenv("ORG_LETTERS_META", str(tmp_path / "meta.jsonl"))
    monkeypatch.delenv(letter_delivery.OUTBOX_FLAG, raising=False)
    monkeypatch.delenv(mesh.ENV_FLAG, raising=False)
    monkeypatch.delenv(mailbox.ENVELOPE_ENV, raising=False)
    monkeypatch.setattr(notify_mod, "notify", lambda *a, **kw: None)
    config.self_host.cache_clear()
    yield
    config.self_host.cache_clear()


def _migrate_s2():
    with db_mod.get_conn() as conn:
        db_mod.apply_letters_s2_migration(conn)


def _set_created_at(lid: int, ts: str | None) -> None:
    with db_mod.get_conn() as conn:
        conn.execute("UPDATE letters SET created_at=? WHERE id=?", (ts, lid))


def test_part_a_states_monotonic_and_works_without_migration(monkeypatch):
    # WITHOUT S2 columns: everything degrades cleanly and never claims higher than stored.
    assert db_mod.letters_have_s2_columns() is False
    lid_old = db_mod.create_letter(
        "mac", "cmo", "hello",
        to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo",
        letter_key="hub-999", delivery_state="stored",
    )
    assert db_mod.letter_by_key("hub-999") is None
    assert db_mod.advance_letter_state(lid_old, "queued") is False
    assert db_mod.mark_letter_delivered(lid_old) is True
    row_old = db_mod.get_letter(lid_old)
    assert letter_delivery.derive_state(row_old) == "stored"  # never received/read without proof!

    # WITH S2 columns: monotonic stored -> queued -> received -> read.
    _migrate_s2()
    assert db_mod.letters_have_s2_columns() is True
    lid = db_mod.create_letter(
        "mac", "cmo", "hi",
        to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo",
        letter_key="hub-check", delivery_state="stored",
    )
    assert db_mod.letter_by_key("hub-check")["id"] == lid
    assert db_mod.advance_letter_state(lid, "queued") is True
    assert db_mod.advance_letter_state(lid, "received", nonce="abc12345defg") is True
    assert db_mod.advance_letter_state(lid, "read") is True
    row = db_mod.get_letter(lid)
    assert row["delivery_state"] == "read"
    assert row["queued_at"] and row["received_at"] and row["read_at"]
    assert row["last_nonce"] == "abc12345defg"

    # Regression and terminal overwrite of proven receipt/read are refused.
    assert db_mod.advance_letter_state(lid, "queued") is False
    assert db_mod.advance_letter_state(lid, "failed", error="late timeout") is False
    assert db_mod.advance_letter_state(lid, "expired", error="late ttl") is False
    assert db_mod.get_letter(lid)["delivery_state"] == "read"

    # Terminal failed/expired CAN be corrected by later proof of receipt.
    lid2 = db_mod.create_letter(
        "mac", "cmo", "late",
        to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo",
        delivery_state="stored",
    )
    assert db_mod.advance_letter_state(lid2, "failed", error="timeout") is True
    assert db_mod.advance_letter_state(lid2, "received", nonce="late9999nonce") is True
    assert db_mod.get_letter(lid2)["delivery_state"] == "received"


def test_part_a_drain_marks_hub_letter_read_only_when_flag_on(monkeypatch):
    _migrate_s2()
    lid = db_mod.create_letter(
        "contabo", "cto", "msg",
        to_session="c93d9ff5", from_role="cmo", from_session="e785343f", from_host="mac",
        delivery_state="stored",
    )
    key = letter_delivery.stable_hub_letter_key(lid)
    mailbox.send("cto", "c93d9ff5", "msg", "cmo", "e785343f", letter_id=key)

    # Flag off: draining does NOT advance hub row.
    monkeypatch.delenv(letter_delivery.OUTBOX_FLAG, raising=False)
    drained = mailbox.drain("cto", "c93d9ff5")
    assert len(drained) == 1 and drained[0]["id"] == key
    assert db_mod.get_letter(lid)["delivery_state"] == "stored"

    # Flag on + envelope mode: draining moves to read/ and advances hub row to 'read'.
    monkeypatch.setenv(mailbox.ENVELOPE_ENV, "1")
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    lid2 = db_mod.create_letter(
        "contabo", "cto", "msg2",
        to_session="c93d9ff5", from_role="cmo", from_session="e785343f", from_host="mac",
        delivery_state="stored",
    )
    key2 = letter_delivery.stable_hub_letter_key(lid2)
    mailbox.send("cto", "c93d9ff5", "msg2", "cmo", "e785343f", letter_id=key2)
    drained2 = mailbox.drain("cto", "c93d9ff5")
    assert len(drained2) == 1 and drained2[0]["id"] == key2
    assert db_mod.get_letter(lid2)["delivery_state"] == "read"
    assert mailbox.has_letter("cto", "c93d9ff5", key2) == "read"


def test_part_a_shadow_acp_fires_on_nonce_seen_once(tmp_path):
    mod = _load_shadow_acp()
    seen = []
    polls = [
        {"ok": True, "result": {"messages": [{"role": "assistant", "text": "unrelated"}], "running": True, "cursor": "1"}},
        {"ok": True, "result": {"messages": [{"role": "user", "text": "[shadow-tab | nonce:n0nce12345] hi"}], "running": True, "cursor": "2"}},
        {"ok": True, "result": {"messages": [{"role": "user", "text": "[shadow-tab | nonce:n0nce12345] hi"}], "running": False, "cursor": "3"}},
        {"ok": True, "result": {"messages": [], "running": False, "cursor": "3"}},
    ]

    def fake_transport(verb, *args, timeout):
        if verb == "shadow_send":
            return {"ok": True, "result": {"sent": True}}
        return polls.pop(0)

    acp = mod.ShadowACP(
        room_id="578274eb",
        host="mac",
        transport=fake_transport,
        sleep=lambda _s: None,
        nonce_fn=lambda: "n0nce12345",
        tabs_dir=tmp_path / "tabs",
        rooms_dir=tmp_path / "rooms",
        on_nonce_seen=lambda room, nonce: seen.append((room, nonce)),
    )
    res = acp.handle_prompt("s1", {"prompt": "hi"})
    assert res == {"stopReason": "end_turn"}
    assert seen == [("578274eb", "n0nce12345")]


def test_part_c_stable_letter_id_prevents_duplicates_across_crash_and_drain(monkeypatch):
    # Crash after write and retry -> strictly 1 copy in unread inbox.
    p1 = mailbox.send("cto", "c93d9ff5", "body1", "cmo", "e785343f", letter_id="hub-42")
    p2 = mailbox.send("cto", "c93d9ff5", "body1", "cmo", "e785343f", letter_id="hub-42")
    assert p1 == p2
    assert p1.name == "id-hub-42.json"
    box_files = sorted((mailbox.INBOX_ROOT / "cto-c93d9ff5").glob("*.json"))
    assert [f.name for f in box_files] == ["id-hub-42.json"]
    assert mailbox.has_letter("cto", "c93d9ff5", "hub-42") == "unread"

    # After envelope drain -> read/ copy exists, retry does NOT re-create unread duplicate!
    monkeypatch.setenv(mailbox.ENVELOPE_ENV, "1")
    mailbox.drain("cto", "c93d9ff5")
    assert mailbox.has_letter("cto", "c93d9ff5", "hub-42") == "read"
    p3 = mailbox.send("cto", "c93d9ff5", "body1", "cmo", "e785343f", letter_id="hub-42")
    assert p3.parent.name == "read"
    assert list((mailbox.INBOX_ROOT / "cto-c93d9ff5").glob("*.json")) == []

    # Invalid letter_id rejected before writing anything.
    with pytest.raises(ValueError):
        mailbox.send("cto", "c93d9ff5", "evil", "cmo", "e785343f", letter_id="../escape")


def test_part_b_lost_reply_checks_target_before_resending(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")

    lid = db_mod.create_letter(
        "mac", "cmo", "important",
        to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo",
        delivery_state="stored",
    )
    calls = []

    def timeout_first(host, verb, *args, timeout=None):
        calls.append((host, verb, args))
        raise mesh.MeshUnreachable("timeout after send")

    monkeypatch.setattr(mesh, "dispatch", timeout_first)
    assert sc.dispatch_letter(lid) == "unreachable"
    assert len(calls) == 1
    row = db_mod.get_letter(lid)
    assert row["attempts"] == 0 and row["next_retry_at"] and row["last_error"]

    # On retry, target already has it ('received') -> MUST NOT call mesh.dispatch again!
    def boom(*a, **k):
        raise AssertionError("must not resend when target already has letter id")

    monkeypatch.setattr(mesh, "dispatch", boom)
    outcome = sc.dispatch_letter(lid, check_target_fn=lambda _l: "received")
    assert outcome == "already_received"
    row2 = db_mod.get_letter(lid)
    assert row2["status"] == "delivered"
    assert row2["delivery_state"] == "received"


def test_part_b_cutoff_blocks_old_pending_letters_and_null_start_at_sends_nothing(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")

    old_null = db_mod.create_letter("mac", "cmo", "old-null", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    _set_created_at(old_null, None)
    old_ts = db_mod.create_letter("mac", "cmo", "old-ts", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    _set_created_at(old_ts, "2026-12-20T00:00:00Z")
    new_ts = db_mod.create_letter("mac", "cmo", "new-ts", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    _set_created_at(new_ts, "2026-12-29T10:00:00Z")

    # Read-only listing catches both historical rows.
    old_rows = db_mod.list_old_pending_letters("2026-12-29T00:00:00Z", to_host="mac")
    assert [r["id"] for r in old_rows] == [old_null, old_ts]

    sent = []
    monkeypatch.setattr(mesh, "dispatch", lambda h, v, *a, **k: sent.append(a[0]) or {"ok": True, "result": {"delivered": True}})

    # Default config has retry.start_at: null -> ZERO letters retried automatically!
    assert watchdog._retry_letters() == []
    assert sent == []

    # With explicit cutover timestamp -> ONLY new_ts is sent; old_null and old_ts NEVER sent!
    res = watchdog._retry_letters(
        retry_after="2026-12-29T00:00:00Z",
        now=datetime(2026, 12, 29, 10, 5, tzinfo=timezone.utc),
    )
    assert [r["letter"] for r in res] == [new_ts]
    assert sent == [str(new_ts)]
    assert db_mod.get_letter(old_null)["status"] == "pending"
    assert db_mod.get_letter(old_ts)["status"] == "pending"
    assert db_mod.get_letter(new_ts)["status"] == "delivered"
    # Old far-side reply {"delivered": True} (no woke/received/read) stays strictly 'stored'.
    assert db_mod.get_letter(new_ts)["delivery_state"] == "stored"


def test_part_b_backoff_expiry_and_one_owner_alert_on_exhaustion(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")

    # Expired letter is marked expired without calling mesh.dispatch.
    exp_id = db_mod.create_letter("mac", "cmo", "too-old", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    _set_created_at(exp_id, "2026-12-29T00:01:00Z")
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not send expired")))
    res_exp = watchdog._retry_letters(
        retry_after="2026-12-29T00:00:00Z",
        now=datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc),
    )
    assert res_exp == [{"letter": exp_id, "host": "mac", "outcome": "expired"}]
    assert db_mod.get_letter(exp_id)["delivery_state"] == "expired"
    assert db_mod.get_letter(exp_id)["status"] == "expired"

    # Exhausted retries send EXACTLY ONE alert to sender's owner.
    lid = db_mod.create_letter("mac", "cmo", "stuck", from_role="project_head", from_session="42d94121", from_host="contabo")
    (sc.LOCKS_DIR / "project_head-42d94121.spawned_by").write_text("cxo:cto:c93d9ff5", encoding="utf-8")
    alerts = []
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: {"ok": False, "error": "refused by mac"})
    for i in range(5):
        out = sc.dispatch_letter(
            lid,
            check_target_fn=lambda _l: None,
            alert_owner_fn=lambda letter, reason: alerts.append((letter["id"], reason)) or True,
        )
        assert out == "refused"
    assert db_mod.get_letter(lid)["status"] == "failed"
    assert db_mod.get_letter(lid)["delivery_state"] == "failed"
    assert len(alerts) == 1
    # Calling again is skipped and never alerts twice.
    assert sc.dispatch_letter(lid, alert_owner_fn=lambda l, r: alerts.append((l["id"], r))) == "skipped"
    assert len(alerts) == 1
    # Default owner alert helper routes to sender's recorded owner (cto-c93d9ff5).
    assert sc._alert_letter_sender_owner(db_mod.get_letter(lid), "refused by mac") is True
    cto_inbox = mailbox.peek("cto", "c93d9ff5")
    # 1 alert from exp_id expiry (P6) + 1 alert from lid exhaustion (both to cto-c93d9ff5).
    assert len(cto_inbox) == 2
    assert any(f"Letter {exp_id}" in m["body"] for m in cto_inbox)
    assert any(f"Letter {lid}" in m["body"] for m in cto_inbox)


def test_part_h_flag_off_keeps_todays_behaviour_and_old_far_side(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(mesh.ENV_FLAG, "1")
    monkeypatch.delenv(letter_delivery.OUTBOX_FLAG, raising=False)

    lid = db_mod.create_letter("mac", "cmo", "legacy", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    with db_mod.get_conn() as conn:
        conn.execute("UPDATE letters SET attempts=1 WHERE id=?", (lid,))

    # Flag off: dispatch_letter does NOT run check_target_fn and does NOT touch delivery_state.
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: {"ok": True, "result": {"delivered": True, "woke": True}})
    out = sc.dispatch_letter(
        lid,
        check_target_fn=lambda _l: (_ for _ in ()).throw(AssertionError("flag off must not probe target")),
    )
    assert out == "delivered"
    row = db_mod.get_letter(lid)
    assert row["status"] == "delivered"
    assert row["delivery_state"] is None  # untouched when flag off!

    # Flag on + old Mac reply {"delivered": True} -> 'stored', never 'queued'/'received'/'read'.
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    lid2 = db_mod.create_letter("mac", "cmo", "old-mac", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: {"ok": True, "result": {"delivered": True}})
    assert sc.dispatch_letter(lid2) == "delivered"
    assert db_mod.get_letter(lid2)["delivery_state"] == "stored"

    # Flag on + reply with woke=True -> 'queued' (never 'received' or 'read'!).
    lid3 = db_mod.create_letter("mac", "cmo", "woken", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: {"ok": True, "result": {"delivered": True, "woke": True}})
    assert sc.dispatch_letter(lid3) == "delivered"
    assert db_mod.get_letter(lid3)["delivery_state"] == "queued"


def test_part_f_probe2_codex_registration_check(monkeypatch, tmp_path):
    from tools import node_dispatch as nd, paseo_ph

    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", tmp_path / "locks")
    (tmp_path / "locks").mkdir(exist_ok=True)
    monkeypatch.setattr(nd, "_letter_sender", lambda _l: ("cto", "c93d9ff5"))
    codex_sid = "codex-00000000-0000-0000-0000-000000000000"
    letter = {
        "id": 201,
        "to_host": "contabo",
        "to_role": "project_head",
        "to_session": codex_sid,
        "from_role": "cto",
        "from_session": "c93d9ff5",
        "body": "hello codex",
        "status": "pending",
    }

    # Flag on + unregistered -> refused with clear reason, nothing written!
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    with pytest.raises(ValueError, match="not registered on host contabo"):
        nd._write_letter(letter)
    assert not (mailbox.INBOX_ROOT / f"project_head-{codex_sid}").exists()

    # Registered in c_level_sessions on this host -> accepted and written once with hub id!
    db_mod.register_cxo_session("project_head", codex_sid, host="contabo")
    out = nd._write_letter(letter)
    assert out["to"] == f"project_head-{codex_sid}"
    files = list((mailbox.INBOX_ROOT / f"project_head-{codex_sid}").glob("*.json"))
    assert [f.name for f in files] == ["id-hub-201.json"]

    # Wrong host registration -> still refused!
    codex_mac = "codex-11111111-1111-1111-1111-111111111111"
    db_mod.register_cxo_session("project_head", codex_mac, host="mac")
    with pytest.raises(ValueError, match="not registered on host contabo"):
        nd._write_letter({**letter, "id": 202, "to_session": codex_mac})


def test_part_c_probes_3_and_3b_crash_after_write_leaves_one_copy(monkeypatch, tmp_path):
    from tools import node_dispatch as nd, paseo_ph

    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", tmp_path / "locks")
    (tmp_path / "locks").mkdir(exist_ok=True)
    monkeypatch.setattr(nd, "_letter_sender", lambda _l: ("cto", "c93d9ff5"))
    codex_sid = "codex-22222222-2222-2222-2222-222222222222"
    db_mod.register_cxo_session("project_head", codex_sid, host="contabo")

    store = {
        1: {
            "id": 1,
            "to_host": "contabo",
            "to_role": "project_head",
            "to_session": codex_sid,
            "from_role": "cto",
            "from_session": "c93d9ff5",
            "body": "crash-test",
            "status": "pending",
        }
    }
    monkeypatch.setattr(db_mod, "get_letter", lambda i: dict(store[i]))
    monkeypatch.setattr(nd, "_claim_letter", lambda i: "tok")
    monkeypatch.setattr(nd, "_release_letter", lambda *a: None)
    monkeypatch.setattr(db_mod, "record_letter_attempt", lambda *a: None)
    monkeypatch.setattr(nd, "_self_host", lambda: "contabo")

    # Probe 3: crash between inbox write and hub mark_letter_delivered, then retry!
    def crash(_i):
        raise RuntimeError("hub gone after write")

    monkeypatch.setattr(db_mod, "mark_letter_delivered", crash)
    with pytest.raises(nd.Failure):
        nd.verb_deliver_letter("1")

    monkeypatch.setattr(db_mod, "mark_letter_delivered", lambda i: store[i].update(status="delivered") or True)
    r_retry = nd.verb_deliver_letter("1")
    assert r_retry["delivered"] is True
    box = mailbox.INBOX_ROOT / f"project_head-{codex_sid}"
    assert [p.name for p in box.glob("*.json")] == ["id-hub-1.json"]

    # Probe 3b: repeat of an already-delivered letter returns already_delivered=True
    r_dup = nd.verb_deliver_letter("1")
    assert r_dup == {"letter_id": 1, "already_delivered": True}


def test_part_d_asleep_room_reloaded_once_running_and_idle_never_reloaded(monkeypatch, tmp_path):
    import json
    import types
    from tools import paseo_ph

    locks = tmp_path / "locks"
    locks.mkdir(exist_ok=True)
    aid = "3e19c142-7e4a-436b-b5e3-896e0ad7ed70"
    (locks / "cgo-cc65047e.paseo").write_text(aid, encoding="utf-8")

    # 1. Asleep room (status="closed", archivedAt=None) -> reload ONCE with longer timeout, then send ONCE.
    calls = []

    def fake_asleep(*args, timeout=20):
        calls.append((args, timeout))
        if args[:2] == ("agent", "inspect"):
            return types.SimpleNamespace(returncode=0, stdout=json.dumps({"id": aid, "Status": "closed", "Archived": False}), stderr="")
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_asleep)
    res_asleep = paseo_ph.wake_detail("cc65047e", "wake up", locks_dir=locks, role="cgo")
    assert res_asleep["woke"] is True and res_asleep["reloaded"] is True
    verbs = [c[0][:2] for c in calls]
    assert verbs == [("agent", "inspect"), ("agent", "reload"), ("agent", "send")]
    reload_timeout = calls[1][1]
    assert reload_timeout >= 60

    # 2. Running room -> NEVER reload!
    for st in ("running", "idle"):
        calls.clear()

        def fake_live(*args, timeout=20, _st=st):
            calls.append((args, timeout))
            if args[:2] == ("agent", "inspect"):
                return types.SimpleNamespace(returncode=0, stdout=json.dumps({"id": aid, "Status": _st, "Archived": False}), stderr="")
            return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")

        monkeypatch.setattr(paseo_ph, "_run", fake_live)
        res = paseo_ph.wake_detail("cc65047e", "ping", locks_dir=locks, role="cgo")
        assert res["woke"] is True and res["reloaded"] is False
        assert ("agent", "reload") not in [c[0][:2] for c in calls]

    # 3. Reload failure on asleep room -> does NOT send, returns woke=False
    calls.clear()

    def fake_reload_fail(*args, timeout=20):
        calls.append((args, timeout))
        if args[:2] == ("agent", "inspect"):
            return types.SimpleNamespace(returncode=0, stdout=json.dumps({"id": aid, "Status": "closed", "Archived": False}), stderr="")
        return types.SimpleNamespace(returncode=1, stdout="", stderr="ACP init failed")

    monkeypatch.setattr(paseo_ph, "_run", fake_reload_fail)
    res_fail = paseo_ph.wake_detail("cc65047e", "ping", locks_dir=locks, role="cgo")
    assert res_fail["woke"] is False and res_fail["reloaded"] is False
    assert "reload failed" in (res_fail["error"] or "")
    assert ("agent", "send") not in [c[0][:2] for c in calls]


@pytest.mark.parametrize("stream", ["stderr", "stdout"])
def test_part_d_a_room_without_a_session_yet_is_sent_to_without_a_reload(monkeypatch, tmp_path, stream):
    """After a switch of provider Paseo has no session to reload; `agent send` opens the first one (PH af348bcd, 30 Dec)."""
    import json
    import types
    from tools import paseo_ph

    locks = tmp_path / "locks"
    locks.mkdir(exist_ok=True)
    aid = "3e19c142-7e4a-436b-b5e3-896e0ad7ed70"
    (locks / "cgo-cc65047e.paseo").write_text(aid, encoding="utf-8")
    calls = []

    def fake(*args, timeout=20):
        calls.append(args[:2])
        if args[:2] == ("agent", "inspect"):
            return types.SimpleNamespace(returncode=0, stdout=json.dumps({"id": aid, "Status": "closed", "Archived": False}), stderr="")
        if args[:2] == ("agent", "reload"):
            said = {"stdout": "", "stderr": "", stream: f"Agent {aid} cannot be refreshed because it lacks persistence"}
            return types.SimpleNamespace(returncode=1, **said)
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake)
    res = paseo_ph.wake_detail("cc65047e", "ping", locks_dir=locks, role="cgo")
    assert res["woke"] is True and res["reloaded"] is False and res["error"] is None
    assert calls == [("agent", "inspect"), ("agent", "reload"), ("agent", "send")]


def test_part_e_periodic_stuck_room_check_local_and_remote_never_reloads(monkeypatch, tmp_path):
    from tools import paseo_ph

    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    locks = tmp_path / "locks"
    locks.mkdir(exist_ok=True)
    local_aid = "11111111-2222-3333-4444-555555555555"
    (locks / "project_head-aaaa1111.paseo").write_text(local_aid, encoding="utf-8")
    (locks / "project_head-bbbb2222.paseo").write_text("remote-tab-id", encoding="utf-8")
    (locks / "project_head-bbbb2222.remote").write_text("mac", encoding="utf-8")

    now_ts = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc).timestamp()
    stale_iso = "2026-12-29T11:10:00Z"  # 50 min ago > 20 min threshold

    monkeypatch.setattr(
        paseo_ph,
        "_shadow_rooms_by_ph",
        lambda: {"9981093b": {"id": "578274eb", "ph_sid": "9981093b", "host": "mac"}},
    )
    inspected = []
    remote_checked = []
    alerts = []

    def fake_inspect(aid):
        inspected.append(aid)
        return {"id": aid, "Status": "running", "UpdatedAt": stale_iso, "QueuedCount": 1}

    def fake_remote_read(host, room_id):
        remote_checked.append((host, room_id))
        return {"ok": True, "result": {"running": True, "updated_at": stale_iso, "queued": True}}

    # Never allow reload on running rooms!
    monkeypatch.setattr(paseo_ph, "_run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not reload running room")))

    out = watchdog._check_stuck_paseo_rooms(
        now=now_ts,
        locks_dir=locks,
        inspect_fn=fake_inspect,
        remote_read_fn=fake_remote_read,
        unread_fn=lambda _r, _s: False,
        alert_fn=lambda role, sid, aid, since: alerts.append((role, sid, aid, since)),
        clear_alert_fn=lambda _r, _s: None,
    )
    assert inspected == [local_aid]  # remote tab skipped locally!
    assert remote_checked == [("mac", "578274eb")]  # real Mac room inspected!
    assert len(alerts) == 2 and len(out) == 2

    # Without queue OR unread letter -> NO alert!
    alerts.clear()
    out_quiet = watchdog._check_stuck_paseo_rooms(
        now=now_ts,
        locks_dir=locks,
        inspect_fn=lambda aid: {"id": aid, "Status": "running", "UpdatedAt": stale_iso, "QueuedCount": 0},
        remote_read_fn=lambda _h, _r: {"ok": True, "result": {"running": True, "updated_at": stale_iso, "queued": False}},
        unread_fn=lambda _r, _s: False,
        alert_fn=lambda *a: alerts.append(a),
        clear_alert_fn=lambda _r, _s: None,
    )
    assert out_quiet == [] and alerts == []


def test_part_g_close_paseo_ph_deletes_spawned_by_last_and_accepts_closed_owner_after_crash(monkeypatch, tmp_path):
    import json
    import types
    from tools import node_dispatch as nd, paseo_names, paseo_ph

    locks = tmp_path / "state" / "locks"
    locks.mkdir(parents=True)
    handoff_dir = tmp_path / "state" / "handoff"
    handoff_dir.mkdir(parents=True)
    monkeypatch.setattr(paseo_ph, "ROOT", tmp_path)
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", locks)
    monkeypatch.setattr(paseo_names, "close", lambda _aid: types.SimpleNamespace(returncode=0, stdout="", stderr=""))

    ph_sid = "aaaaaaaa"
    aid = "3e19c142-7e4a-436b-b5e3-896e0ad7ed70"
    (locks / f"project_head-{ph_sid}.paseo").write_text(aid, encoding="utf-8")
    (locks / f"project_head-{ph_sid}.spawned_by").write_text("cxo:cto:c93d9ff5", encoding="utf-8")
    (locks / f"project_head-{ph_sid}.extra").write_text("x", encoding="utf-8")
    (handoff_dir / f"project_head-{ph_sid}.md").write_text("keep me", encoding="utf-8")

    unlinked = []
    orig_unlink = Path.unlink

    def track_unlink(self, missing_ok=False):
        if self.parent == locks:
            unlinked.append(self.name)
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", track_unlink)
    res = nd.verb_close_paseo_ph("cto", "c93d9ff5", ph_sid)
    assert res["closed"] is True and res["verified"] is True
    assert unlinked[-1] == f"project_head-{ph_sid}.spawned_by"
    assert (handoff_dir / f"project_head-{ph_sid}.md").is_file()

    # Simulate crash after `.closed` written and `.spawned_by` removed while `.paseo` stayed behind!
    (locks / f"project_head-{ph_sid}.paseo").write_text(aid, encoding="utf-8")
    closed_data = json.loads((locks / f"project_head-{ph_sid}.closed").read_text(encoding="utf-8"))
    assert closed_data["owner"] == "cxo:cto:c93d9ff5"

    # Wrong owner still refused!
    with pytest.raises(nd.Refusal):
        nd.verb_close_paseo_ph("cmo", "e785343f", ph_sid)
    assert (locks / f"project_head-{ph_sid}.paseo").is_file()

    # Same owner recovers cleanly, ARCHIVES the leftover room (Review 2 #2), and deletes `.paseo`.
    archive_calls = []
    monkeypatch.setattr(paseo_names, "close", lambda _aid: archive_calls.append(_aid) or types.SimpleNamespace(returncode=0, stdout="", stderr=""))
    res2 = nd.verb_close_paseo_ph("cto", "c93d9ff5", ph_sid)
    assert res2["closed"] is True and res2["verified"] is True and res2["already"] is False
    assert archive_calls == [aid]
    assert not (locks / f"project_head-{ph_sid}.paseo").exists()
    assert (handoff_dir / f"project_head-{ph_sid}.md").is_file()

    # Once BOTH `.spawned_by` and `.paseo` are gone, repeat close returns already=True without re-archiving.
    archive_calls.clear()
    res3 = nd.verb_close_paseo_ph("cto", "c93d9ff5", ph_sid)
    assert res3["closed"] is True and res3["verified"] is True and res3["already"] is True
    assert archive_calls == []


def test_review1_P1_read_letter_not_resent(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")
    sends = []
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: (sends.append(a), {"ok": True, "result": {"delivered": True}})[1])
    lid = db_mod.create_letter("mac", "cmo", "x", to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    db_mod.schedule_letter_retry(lid, error="timeout")
    db_mod.advance_letter_state(lid, "read")
    out = sc.dispatch_letter(lid)
    assert out == "already_read" and not sends
    assert db_mod.get_letter(lid)["status"] == "delivered"


def test_review1_P2_exhaust_after_received(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    lid = db_mod.create_letter("mac", "cmo", "x", to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    db_mod.advance_letter_state(lid, "received")
    r = db_mod.schedule_letter_retry(lid, error="t", max_attempts=1)
    g = db_mod.get_letter(lid)
    assert r["failed"] is False and g["status"] != "failed" and g["delivery_state"] == "received"


def test_review1_P3_expire_after_read(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    lid = db_mod.create_letter("mac", "cmo", "x", to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    db_mod.advance_letter_state(lid, "read")
    assert db_mod.expire_letter(lid) is False
    g = db_mod.get_letter(lid)
    assert g["delivery_state"] == "read"


def test_review1_P4_mailbox_order_preserved():
    for i in (9, 10):
        mailbox.send("cmo", "e785343f", f"b{i}", "cto", "c93d9ff5", letter_id=f"hub-{i}")
    mailbox.send("cmo", "e785343f", "later", "cto", "c93d9ff5")
    order = [l["body"] for l in mailbox.drain("cmo", "e785343f")]
    assert order == ["b9", "b10", "later"], order


def test_review1_P6_expiry_alerts_sender_owner_once(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")
    alerts = []
    monkeypatch.setattr(sc, "_alert_letter_sender_owner", lambda *x: alerts.append(x) or True)
    lid = db_mod.create_letter("mac", "cmo", "x", to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    _set_created_at(lid, "2026-12-01T00:00:00+00:00")
    watchdog._retry_letters(retry_after="2026-11-30T00:00:00Z")
    g = db_mod.get_letter(lid)
    assert g["status"] == "expired" and g["alerted_at"] is not None
    assert len(alerts) == 1
    # Next watchdog pass does NOT alert twice.
    watchdog._retry_letters(retry_after="2026-11-30T00:00:00Z")
    assert len(alerts) == 1


def test_review1_P7_offline_host_does_not_burn_max_attempts(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")
    monkeypatch.setattr(sc, "_alert_letter_sender_owner", lambda *x: True)

    def boom(*a, **k):
        raise mesh.MeshUnreachable("off")

    monkeypatch.setattr(mesh, "dispatch", boom)
    lid = db_mod.create_letter("mac", "cmo", "x", to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    for _ in range(8):
        assert sc.dispatch_letter(lid) == "unreachable"
    assert db_mod.get_letter(lid)["status"] == "pending"
    assert db_mod.get_letter(lid)["attempts"] == 0

    # Review 2 #5: unreachable delay = age/2 clamped to [30s, 30m].
    base = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    row = {"created_at": "2026-12-29T10:00:00Z"}
    assert letter_delivery.unreachable_backoff_s(row, now=base + timedelta(seconds=10)) == 30
    assert letter_delivery.unreachable_backoff_s(row, now=base + timedelta(minutes=10)) == 300
    assert letter_delivery.unreachable_backoff_s(row, now=base + timedelta(hours=4)) == 1800


def test_review1_P8_lost_alert_not_marked_alerted_and_retries(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")
    lid = db_mod.create_letter("mac", "cmo", "x", to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo")
    monkeypatch.setattr(sc, "_alert_letter_sender_owner", lambda *x: False)
    monkeypatch.setattr(mesh, "dispatch", lambda *a, **k: {"ok": False, "error": "no"})
    for _ in range(5):
        sc.dispatch_letter(lid)
    g = db_mod.get_letter(lid)
    assert g["status"] == "failed" and g["alerted_at"] is None

    # Next watchdog pass retries the lost alert and marks alerted_at ONLY on success.
    delivered_alerts = []
    monkeypatch.setattr(sc, "_alert_letter_sender_owner", lambda *x: delivered_alerts.append(x) or True)
    watchdog._retry_letters(retry_after="2026-11-30T00:00:00Z")
    assert len(delivered_alerts) == 1
    assert db_mod.get_letter(lid)["alerted_at"] is not None
    # Subsequent pass does NOT re-alert.
    watchdog._retry_letters(retry_after="2026-11-30T00:00:00Z")
    assert len(delivered_alerts) == 1


def test_review1_collect_letters_runs_with_null_start_at_and_respects_next_retry_at(monkeypatch):
    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv("ORG_LETTER_COLLECT", "1")
    # Default config has retry.start_at=null; _collect_letters MUST still collect new letters!
    lid_due = db_mod.create_letter("contabo", "cto", "new-from-mac", to_session="c93d9ff5", from_role="cmo", from_session="e785343f", from_host="mac")
    lid_wait = db_mod.create_letter("contabo", "cto", "backoff-from-mac", to_session="c93d9ff5", from_role="cmo", from_session="e785343f", from_host="mac")
    with db_mod.get_conn() as conn:
        conn.execute("UPDATE letters SET next_retry_at=? WHERE id=?", ("2099-01-01T00:00:00Z", lid_wait))

    sent = []
    monkeypatch.setattr(sc, "dispatch_letter", lambda lid: sent.append(lid) or "delivered")
    res = watchdog._collect_letters(now=datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc))
    assert sent == [lid_due]
    assert [r["letter"] for r in res] == [lid_due]


def test_review1_two_host_lost_reply_after_write_leaves_one_copy(monkeypatch, tmp_path):
    """Sender (contabo) dispatches to receiver (mac); mac writes id-hub-<id>.json,
    reply is lost (MeshUnreachable), sender retries, receiver still has strictly 1 copy."""
    from tools import node_dispatch as nd, paseo_ph

    _migrate_s2()
    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    monkeypatch.setenv(mesh.ENV_FLAG, "1")
    monkeypatch.setattr(paseo_ph, "LOCKS_DIR", tmp_path / "locks")
    (tmp_path / "locks").mkdir(exist_ok=True)
    monkeypatch.setattr(nd, "_letter_sender", lambda _l: ("cto", "c93d9ff5"))
    codex_sid = "codex-33333333-3333-3333-3333-333333333333"
    db_mod.register_cxo_session("project_head", codex_sid, host="mac")

    lid = db_mod.create_letter("mac", "project_head", "two-host-msg", to_session=codex_sid, from_role="cto", from_session="c93d9ff5", from_host="contabo")
    attempt_n = [0]

    def fake_remote_dispatch(host, verb, arg, timeout=None):
        attempt_n[0] += 1
        # Simulate mac executing _write_letter cleanly on BOTH calls,
        # but the reply is lost on call #1!
        monkeypatch.setattr(nd, "_self_host", lambda: host)
        row = db_mod.get_letter(int(arg))
        where = nd._write_letter(row)
        if attempt_n[0] == 1:
            raise mesh.MeshUnreachable("reply lost after remote write")
        return {"ok": True, "verb": verb, "result": {"delivered": True, **where}}

    monkeypatch.setattr(mesh, "dispatch", fake_remote_dispatch)
    assert sc.dispatch_letter(lid) == "unreachable"
    box = mailbox.INBOX_ROOT / f"project_head-{codex_sid}"
    assert [p.name for p in box.glob("*.json")] == [f"id-hub-{lid}.json"]

    # Retry succeeds and leaves strictly ONE copy on mac!
    assert sc.dispatch_letter(lid, check_target_fn=lambda _l: None) == "delivered"
    assert [p.name for p in box.glob("*.json")] == [f"id-hub-{lid}.json"]
    assert db_mod.get_letter(lid)["status"] == "delivered"


def test_review2_1_concurrent_wakes_reload_asleep_room_once(monkeypatch, tmp_path):
    import json
    import threading
    import time
    import types
    from tools import paseo_ph

    locks = tmp_path / "locks"
    locks.mkdir(exist_ok=True)
    aid = "11111111-1111-1111-1111-111111111111"
    (locks / "project_head-11223344.paseo").write_text(aid, encoding="utf-8")
    st = {"s": "closed"}
    log = []
    lk = threading.Lock()

    def run(*a, **k):
        v = a[1]
        if v == "inspect":
            s = st["s"]
            time.sleep(0.05)
            return types.SimpleNamespace(returncode=0, stdout=json.dumps({"Status": s, "Id": aid}), stderr="")
        if v == "reload":
            with lk:
                log.append(("reload", st["s"]))
            time.sleep(0.15)
            st["s"] = "idle"
            return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")
        if v == "send":
            with lk:
                log.append(("send", st["s"]))
                st["s"] = "running"
            return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", run)
    results = []

    def worker(i, d):
        time.sleep(d)
        results.append(paseo_ph.wake_detail("11223344", f"letter {i}", locks_dir=locks))

    threads = [threading.Thread(target=worker, args=(i, i * 0.02)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(1 for k, _ in log if k == "reload") == 1
    assert sum(1 for k, _ in log if k == "send") == 2
    assert all(r and r["woke"] is True for r in results)
    assert sum(1 for r in results if r and r["reloaded"] is True) == 1


def test_review2_3_shadow_read_updated_at_queued_and_old_far_side_unknown(monkeypatch, tmp_path):
    import json
    import types
    from tools import node_dispatch as nd, paseo_ph

    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    stale_iso = "2026-12-29T11:10:00Z"
    now_ts = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc).timestamp()

    def fake_run(*args, timeout=8):
        if args[:2] == ("agent", "inspect"):
            return types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "Id": "578274eb",
                    "Status": "running",
                    "UpdatedAt": stale_iso,
                    "QueuedCount": 1,
                    "PendingPermissions": [],
                }),
                stderr="",
            )
        return types.SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"items": [{"type": "user_message", "text": "brief"}]}),
            stderr="",
        )

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    monkeypatch.setattr(nd, "_shadow_check_inspect", lambda _rid, info: info)
    # Build fake directly from the REAL _shadow_read_room()!
    real_reply = nd._shadow_read_room("578274eb", "0")
    assert real_reply["updated_at"] == stale_iso
    assert real_reply["queued"] is True

    monkeypatch.setattr(
        paseo_ph,
        "_shadow_rooms_by_ph",
        lambda: {"9981093b": {"id": "578274eb", "ph_sid": "9981093b", "host": "mac"}},
    )
    alerts = []
    clears = []
    out = watchdog._check_stuck_paseo_rooms(
        now=now_ts,
        locks_dir=tmp_path / "empty",
        remote_read_fn=lambda _h, _r: {"ok": True, "result": real_reply},
        unread_fn=lambda _r, _s: False,
        alert_fn=lambda role, sid, aid, since: alerts.append((role, sid, aid, since)),
        clear_alert_fn=lambda role, sid: clears.append((role, sid)),
    )
    assert len(alerts) == 1 and len(out) == 1 and clears == []

    # Older far side WITHOUT updated_at -> UNKNOWN: neither alert nor clear!
    alerts.clear()
    clears.clear()
    old_reply = {"room_id": "578274eb", "cursor": "x", "running": True, "waiting_permission": False, "messages": []}
    out_old = watchdog._check_stuck_paseo_rooms(
        now=now_ts,
        locks_dir=tmp_path / "empty",
        remote_read_fn=lambda _h, _r: {"ok": True, "result": old_reply},
        unread_fn=lambda _r, _s: True,
        alert_fn=lambda *a: alerts.append(a),
        clear_alert_fn=lambda *a: clears.append(a),
    )
    assert out_old == [] and alerts == [] and clears == []


def test_review2_4_deliver_letter_timeout_covers_reload_worst_case():
    # Review 3: includes 20s reload lock wait + 20s inspect + 60s reload + 20s send.
    worst_case = mesh.CONNECT_TIMEOUT_S + 20 + 20 + 60 + 20 + mesh.LETTER_WRITE_MARGIN_S
    assert mesh.VERB_TIMEOUT_S["deliver_letter"] >= worst_case


def test_review2_6_alert_uses_stable_id_no_duplicate_on_retry():
    lid = db_mod.create_letter(
        "mac", "cmo", "body",
        to_session="e785343f", from_role="cto", from_session="c93d9ff5", from_host="contabo",
    )
    row = db_mod.get_letter(lid)
    assert sc._alert_letter_sender_owner(row, "expired_ttl") is True
    assert sc._alert_letter_sender_owner(row, "expired_ttl") is True
    inbox_files = list((mailbox.INBOX_ROOT / "cto-c93d9ff5").glob("*.json"))
    assert [f.name for f in inbox_files] == [f"id-alert-hub-{lid}.json"]


def test_review2_small_stuck_check_uses_single_agent_ls_and_inspects_only_running(monkeypatch, tmp_path):
    import json
    import types
    from tools import paseo_ph

    monkeypatch.setenv(letter_delivery.OUTBOX_FLAG, "1")
    locks = tmp_path / "locks"
    locks.mkdir(exist_ok=True)
    aid_run = "aaaaaaaa-1111-1111-1111-111111111111"
    aid_idle = "bbbbbbbb-2222-2222-2222-222222222222"
    (locks / "project_head-aaaa1111.paseo").write_text(aid_run, encoding="utf-8")
    (locks / "project_head-bbbb2222.paseo").write_text(aid_idle, encoding="utf-8")
    calls = []
    stale_iso = "2026-12-29T11:10:00Z"
    now_ts = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc).timestamp()

    def fake_run(*args, timeout=10):
        calls.append(args[:3])
        if args[:2] == ("agent", "ls"):
            return types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps([
                    {"id": aid_run, "status": "running"},
                    {"id": aid_idle, "status": "idle"},
                ]),
                stderr="",
            )
        return types.SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"id": args[2], "Status": "running", "UpdatedAt": stale_iso, "QueuedCount": 1}),
            stderr="",
        )

    monkeypatch.setattr(paseo_ph, "_run", fake_run)
    monkeypatch.setattr(paseo_ph, "_shadow_rooms_by_ph", lambda: {})
    alerts = []
    watchdog._check_stuck_paseo_rooms(
        now=now_ts,
        locks_dir=locks,
        unread_fn=lambda _r, _s: False,
        alert_fn=lambda role, sid, aid, since: alerts.append((role, sid, aid)),
        clear_alert_fn=lambda _r, _s: None,
    )
    assert [c for c in calls if c[:2] == ("agent", "ls")] == [("agent", "ls", "--json")]
    assert [c for c in calls if c[:2] == ("agent", "inspect")] == [("agent", "inspect", aid_run)]
    assert len(alerts) == 1 and alerts[0][2] == aid_run


def test_review3_reload_lock_S_T_holder_timeout_and_windows_msvcrt(monkeypatch, tmp_path):
    import fcntl
    import json
    import sys
    import threading
    import types
    from tools import paseo_ph

    aid = "99999999-8888-7777-6666-555555555555"
    monkeypatch.setattr(paseo_ph, "_RELOAD_LOCK_TIMEOUT_S", 0.15)
    monkeypatch.setattr(paseo_ph, "_RELOAD_LOCK_POLL_S", 0.02)
    log = []
    state = {"s": "closed"}

    def fake_run(*a, **k):
        v = a[1]
        if v == "inspect":
            return types.SimpleNamespace(returncode=0, stdout=json.dumps({"Status": state["s"], "Id": aid}), stderr="")
        if v == "reload":
            log.append(f"reload:{state['s']}")
            state["s"] = "idle"
        if v == "send":
            log.append("send")
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(paseo_ph, "_run", fake_run)

    # S: file lock cannot be obtained -> closed room MUST NOT reload or send; returns reload lock busy
    locks_s = tmp_path / "locks_s"
    locks_s.mkdir()
    (locks_s / "project_head-11223344.paseo").write_text(aid, encoding="utf-8")
    real_flock = fcntl.flock

    def busy_flock(fd, op):
        if op == fcntl.LOCK_EX or (op & fcntl.LOCK_NB):
            raise OSError("busy")
        return real_flock(fd, op)

    monkeypatch.setattr(fcntl, "flock", busy_flock)
    res_s = paseo_ph.wake_detail("11223344", "x", locks_dir=locks_s)
    assert res_s["woke"] is False and res_s["reloaded"] is False
    assert "reload lock busy" in (res_s["error"] or "")
    assert log == []
    monkeypatch.setattr(fcntl, "flock", real_flock)

    # T: lock file cannot be opened (directory at lock path) -> idle room never raises and STILL sends
    locks_t = tmp_path / "locks_t"
    locks_t.mkdir()
    (locks_t / "project_head-11223344.paseo").write_text(aid, encoding="utf-8")
    (locks_t / f".reload-{aid}.lock").mkdir()
    log.clear()
    state["s"] = "idle"
    res_t = paseo_ph.wake_detail("11223344", "x", locks_dir=locks_t)
    assert res_t["woke"] is True and res_t["reloaded"] is False
    assert log == ["send"]

    # Holder keeps thread lock longer than limit: closed refuses reload/send; idle still sends
    locks_h = tmp_path / "locks_h"
    locks_h.mkdir()
    (locks_h / "project_head-11223344.paseo").write_text(aid, encoding="utf-8")
    tlk = paseo_ph._room_thread_lock(aid)
    tlk.acquire()
    try:
        log.clear()
        state["s"] = "closed"
        r_closed = paseo_ph.wake_detail("11223344", "x", locks_dir=locks_h)
        assert r_closed["woke"] is False and r_closed["reloaded"] is False
        assert "reload lock busy" in (r_closed["error"] or "")
        assert log == []

        log.clear()
        state["s"] = "idle"
        r_idle = paseo_ph.wake_detail("11223344", "x", locks_dir=locks_h)
        assert r_idle["woke"] is True and r_idle["reloaded"] is False
        assert log == ["send"]
    finally:
        tlk.release()

    # Windows branch with fake msvcrt whose locking raises OSError
    fake_msvcrt = types.SimpleNamespace(
        LK_NBLCK=2,
        LK_UNLCK=0,
        locking=lambda *_a, **_k: (_ for _ in ()).throw(OSError("win lock busy")),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(paseo_ph, "_is_nt", lambda: True)
    locks_w = tmp_path / "locks_w"
    locks_w.mkdir()
    (locks_w / "project_head-11223344.paseo").write_text(aid, encoding="utf-8")
    log.clear()
    state["s"] = "closed"
    r_win_closed = paseo_ph.wake_detail("11223344", "x", locks_dir=locks_w)
    assert r_win_closed["woke"] is False and r_win_closed["reloaded"] is False
    assert "reload lock busy" in (r_win_closed["error"] or "")
    assert log == []

    log.clear()
    state["s"] = "idle"
    r_win_idle = paseo_ph.wake_detail("11223344", "x", locks_dir=locks_w)
    assert r_win_idle["woke"] is True and r_win_idle["reloaded"] is False
    assert log == ["send"]
