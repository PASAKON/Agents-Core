"""The brief of a Paseo Project Head started over the mesh goes as a hub letter. Paseo, ssh and the hub
host are fake; the ledger is a sqlite file in tmp_path."""
from __future__ import annotations

import pytest

from lib import db, mailbox
from tools import node_dispatch as nd
from tools import send_to_cxo, spawn_ph
from test_node_dispatch_spawn_ph import OWNER, PH, _no_hub_registry, box, clevel, mac  # noqa: F401
from test_paseo_mesh import SID, paseo, started  # noqa: F401
from test_paseo_ph import AID, err


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    monkeypatch.delenv("ORG_DB_URL", raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "tasks.db")
    db.init()
    monkeypatch.setattr(mailbox, "INBOX_ROOT", tmp_path / "inbox")
    monkeypatch.setattr(mailbox, "envelope_on", lambda: False)


def letter(sid, from_role="cto"):
    return db.create_letter("mac", PH, "your brief", to_session=sid, from_role=from_role,
                            from_session=OWNER, from_host="contabo")


def deliver(sid, from_role="cto"):
    return nd._run("deliver_letter", [str(letter(sid, from_role))])


def sends(fake):
    return [c for c in fake.calls if c[:2] == ("agent", "send")]


def test_the_brief_stub_says_where_the_brief_arrives(paseo):
    sid = started("paseo")["session_id"]
    assert f"letter from cto-{OWNER} in your org inbox" in (paseo.briefs / f"{PH}-{sid}.md").read_text()


def test_the_letter_is_stored_and_then_queued_in_the_chat(paseo, ledger):
    sid = started("paseo")["session_id"]
    out, code = deliver(sid)
    assert code == 0, out
    assert out["result"]["woke"] is True and out["result"]["to"] == f"{PH}-{sid}"
    (queued,) = mailbox.peek(PH, sid)
    assert "your brief" in str(queued)
    (send,) = sends(paseo.fake)
    assert "queue" in send and AID in send and "New message from CTO" in send[-1]


def test_a_failed_wake_keeps_the_letter_and_says_so(paseo, ledger):
    sid = started("paseo")["session_id"]
    paseo.fake.answers["send"] = (1, "", "no")
    out, code = deliver(sid)
    assert code == 0 and out["result"]["woke"] is False and out["result"]["why"].startswith("stored, not woken")
    assert len(mailbox.peek(PH, sid)) == 1


@pytest.mark.parametrize("case", ["wrong lane", "ceo", "no record", "other lane in record", "bad record", "dead"])
def test_a_refused_letter_is_not_stored(paseo, ledger, case):
    sid = started("paseo")["session_id"]
    record = paseo.locks / f"{PH}-{sid}.spawned_by"
    if case == "no record":
        record.unlink()
    elif case == "other lane in record":
        record.write_text(f"cxo:cmo:{OWNER}")
    elif case == "bad record":
        record.write_bytes(b"\xff\xfe")
    elif case == "dead":
        paseo.fake.answers["inspect"] = err("AGENT_NOT_FOUND")
    out, code = deliver(sid, {"wrong lane": "cmo", "ceo": "ceo"}.get(case, "cto"))
    assert code == 1 and ("only the lane that owns" in out["error"] or "no live session" in out["error"])
    assert mailbox.peek(PH, sid) == [] and sends(paseo.fake) == []


@pytest.mark.parametrize("case", ["no claim", "tmux", "bad sid"])
def test_without_a_paseo_claim_the_letter_is_handled_as_before(paseo, ledger, case):
    if case == "tmux":
        sid = started()["session_id"]
    else:
        sid = SID if case == "no claim" else "../../x"
    out, code = deliver(sid)
    assert code == 1 and "is not a task id" in out["error"]
    assert sends(paseo.fake) == []


@pytest.fixture
def contabo(clevel, ledger, monkeypatch):
    """The CTO's host after it started a Paseo PH on the Mac."""
    clevel.return_value = {"ok": True, "result": {"session_id": SID}}
    assert spawn_ph.main(["mesh", "--host", "mac", "--project", "LuminaSkies", "--runner", "paseo"]) == 0
    monkeypatch.setenv("ORG_MESH_DISPATCH", "1")
    monkeypatch.setattr(send_to_cxo, "self_host", lambda: "contabo")
    return clevel


@pytest.mark.parametrize("reply,starts", [
    ({"ok": True, "result": {"woke": True}}, "delivered on mac"),
    ({"ok": True, "result": {"woke": False}}, "stored, not woken, on mac"),
    # a Mac checkout without the letter route
    ({"ok": False, "error": "to_session '0a1b2c3d' is not a task id"}, "refused by mac"),
])
def test_the_caller_sends_the_letter_and_reports_what_the_mac_said(contabo, reply, starts):
    contabo.return_value = reply
    got = send_to_cxo.send(f"{PH}-{SID}", "your brief")
    assert got.startswith(starts) and reply.get("error", "") in got
    host, verb, lid = contabo.call_args.args
    row = db.get_letter(int(lid))
    assert (host, verb, row["to_role"], row["to_session"], row["from_role"]) == (
        "mac", "deliver_letter", PH, SID, "cto")
    assert row["status"] == ("delivered" if reply["ok"] else "pending")


def test_another_lane_or_a_switched_off_mesh_cannot_send(contabo, monkeypatch):
    monkeypatch.setenv("CXO_ROLE", "cmo")
    with pytest.raises(PermissionError, match="own lane"):
        send_to_cxo.send(f"{PH}-{SID}", "x")
    monkeypatch.setenv("ORG_MESH_DISPATCH", "0")
    with pytest.raises(ValueError, match="ORG_MESH_DISPATCH is not set"):
        send_to_cxo.send(f"{PH}-{SID}", "x")
