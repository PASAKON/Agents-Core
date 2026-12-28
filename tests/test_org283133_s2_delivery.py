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
    assert row["attempts"] == 1 and row["next_retry_at"]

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
            alert_owner_fn=lambda letter, reason: alerts.append((letter["id"], reason)),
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
    assert len(cto_inbox) == 1 and f"Letter {lid}" in cto_inbox[0]["body"]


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
