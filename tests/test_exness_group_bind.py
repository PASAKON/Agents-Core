"""tools/exness_group_bind.py: which ports move, and what stops a move. Every id here is made up."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import exness_group_bind as gb

CFG = {"default": "100", "channels": {"black_liquidity": "200", "mypasakon": "300"}}


def port(n: str, uid: str) -> dict[str, str]:
    return {"port": n, "uid": uid}


class FakeExness:
    def __init__(self, groups: dict[str, list[dict[str, str]]], *, types: dict[str, str] | None = None, flips: bool = False, deaf: bool = False):
        self.groups = {g: list(groups.get(g, [])) for g in ("100", "200", "300")}
        self.types = {"100": "MANUAL", "200": "AUTO", "300": "AUTO", **(types or {})}
        self.flips, self.deaf, self.added = flips, deaf, []

    def __call__(self, verb: str, *args: str) -> dict:
        if verb == "list":
            return {"ok": True, "groups": {g: {"type": self.types[g], "ports": list(self.groups[g])} for g in args}}
        group, ports = args[0], args[1:]
        self.added.append((group, list(ports)))
        if not self.deaf:
            for old in self.groups.values():
                for p in [p for p in old if p["port"] in ports]:
                    old.remove(p)
                    self.groups[group].append(p)
        if self.flips:
            self.types[group] = "MANUAL"
        return {"ok": not self.deaf}


def test_a_named_port_takes_the_clients_other_ports_with_it() -> None:
    ex = FakeExness({"100": [port("11111", "a"), port("11112", "a"), port("22222", "b")]})
    res = gb.run(CFG, {"11111": {"black_liquidity"}}, go=True, exness=ex)
    assert ex.added == [("200", ["11111", "11112"])]
    assert res["moved"] == ["11111", "11112"] and res["problems"] == []


def test_without_go_nothing_is_added() -> None:
    ex = FakeExness({"100": [port("11111", "a")]})
    assert gb.run(CFG, {"11111": {"mypasakon"}}, go=False, exness=ex)["to_move"] == 1
    assert ex.added == []


def test_a_port_in_another_group_is_never_touched() -> None:
    ex = FakeExness({"300": [port("11111", "a")]})
    assert gb.run(CFG, {"11111": {"black_liquidity"}}, go=True, exness=ex)["moved"] == []
    assert ex.added == []


def test_a_client_two_channels_claim_waits_for_a_person() -> None:
    ex = FakeExness({"100": [port("11111", "a"), port("11112", "a")]})
    res = gb.run(CFG, {"11111": {"black_liquidity"}, "11112": {"mypasakon"}}, go=True, exness=ex)
    assert res["unclear"] == ["11111", "11112"] and ex.added == []


def test_ports_without_a_client_id_are_not_joined() -> None:
    moves, _ = gb.plan([port("11111", ""), port("22222", "")], {"11111": {"black_liquidity"}}, CFG["channels"])
    assert moves == {"200": ["11111"]}


def test_a_channel_without_a_group_moves_nothing() -> None:
    ex = FakeExness({"100": [port("11111", "a")]})
    assert gb.run(CFG, {"11111": {"mooniex"}}, go=True, exness=ex)["to_move"] == 0
    assert ex.added == []


def test_a_group_that_already_waits_for_the_owner_takes_the_batch_and_says_so() -> None:
    ex = FakeExness({"100": [port("11111", "a")]}, types={"200": "MANUAL"})
    res = gb.run(CFG, {"11111": {"black_liquidity"}}, go=True, exness=ex)
    assert res["moved"] == ["11111"] and "OTP" in res["problems"][0]


def test_a_count_that_differs_from_the_approved_one_moves_nothing() -> None:
    ex = FakeExness({"100": [port("11111", "a")]})
    res = gb.run(CFG, {"11111": {"black_liquidity"}}, go=True, expect=2, exness=ex)
    assert res["ok"] is False and ex.added == []
    assert gb.run(CFG, {"11111": {"black_liquidity"}}, go=True, expect=1, exness=ex)["moved"] == ["11111"]


def test_a_group_that_flips_and_a_port_that_stays_are_reported() -> None:
    claims = {"11111": {"black_liquidity"}}
    flipped = gb.run(CFG, claims, go=True, exness=FakeExness({"100": [port("11111", "a")]}, flips=True))
    assert flipped["moved"] == ["11111"] and "not AUTO" in flipped["problems"][0]
    stayed = gb.run(CFG, claims, go=True, exness=FakeExness({"100": [port("11111", "a")]}, deaf=True))
    assert stayed["moved"] == [] and "did not reach" in stayed["problems"][0]


def test_one_run_moves_at_most_the_cap() -> None:
    ports = [port(str(10000 + i), str(i)) for i in range(gb.MAX_PER_RUN + 5)]
    ex = FakeExness({"100": ports})
    assert len(gb.run(CFG, {p["port"]: {"black_liquidity"} for p in ports}, go=True, exness=ex)["moved"]) == gb.MAX_PER_RUN


def test_a_failed_read_moves_nothing_and_a_problem_is_told_once(tmp_path: Path) -> None:
    res = gb.run(CFG, {}, go=True, exness=lambda *a: {"ok": False, "error": "sign-in http 401"})
    assert res == {"ok": False, "error": "sign-in http 401"}
    ledger = tmp_path / "l.jsonl"
    assert gb.note(ledger, res) == ["sign-in http 401"]
    assert gb.note(ledger, res) == []
    assert gb.note(ledger, {"ok": True}) == []
    assert gb.note(ledger, res) == ["sign-in http 401"]
    assert ledger.stat().st_mode & 0o077 == 0 and len(ledger.read_text().splitlines()) == 3
    assert json.loads(ledger.read_text().splitlines()[1])["said"] == []


def test_the_daily_check_moves_nothing_and_tells_the_coo_once(tmp_path: Path, monkeypatch) -> None:
    from tools import lunar_watch

    told: list[str] = []
    ex = FakeExness({"100": [port("11111", "a")]}, types={"200": "MANUAL"})
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps(CFG))
    monkeypatch.setattr(gb, "CONFIG", cfg)
    monkeypatch.setattr(gb, "CHECK_LEDGER", tmp_path / "check.jsonl")
    monkeypatch.setattr(gb, "crm_claims", lambda: {"11111": {"black_liquidity"}})
    monkeypatch.setattr(lunar_watch, "tell_coo", told.append)
    real = gb.run
    monkeypatch.setattr(gb, "run", lambda *a, **k: real(*a, **{**k, "exness": ex}))
    assert gb.main(["--check"]) == 0
    assert ex.added == [] and len(told) == 1
    assert "1 port(s) of a known channel" in told[0] and "OTP" in told[0] and "11111" not in told[0]
    assert gb.main(["--check"]) == 0 and len(told) == 1


def test_go_and_check_do_not_go_together() -> None:
    with pytest.raises(SystemExit):
        gb.main(["--go", "--check"])
