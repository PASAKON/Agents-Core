#!/usr/bin/env python3
"""Move a customer's Exness ports from the default rebate group to the group of the channel they came from. No model.

CEO ruling 2026-12-21 (Q-20261221-0654-5d3d): a sign-up of unknown origin lands in the default group; once the customer has
given us the MT5 number and it is under our partner, it moves to the channel's group. The default group is not paid
automatically, so on 24 Dec a customer who traded under us saw no rebate.

A port moves only when a CRM case of exactly one channel names it, or another port of the same Exness client. Only ports that
are in the default group now can move; a port in any other group is never touched, and every move is read back.

Adding ports turns an AUTO group to MANUAL: Exness then pays nobody in it until the owner confirms the group with an OTP
(seen 24 Dec 2026). So move in batches, one OTP per batch; the tool reports every group that waits for it. Group ids live in a private file, never in this public repo:
    {"default": "<id>", "channels": {"black_liquidity": "<id>"}}

    bash scripts/hub/org-python.sh tools/exness_group_bind.py          # what would move (reads only)
    bash scripts/hub/org-python.sh tools/exness_group_bind.py --go     # move it
    ... --go --expect 10                                              # only if exactly 10 would move
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CONFIG = Path("/opt/MoonieXHQ/Work/MoonieXCare/exness-groups.json")
LEDGER = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/exness-group-bind.jsonl")
CHECK_LEDGER = LEDGER.with_name("exness-group-check.jsonl")
CLAUDEFLOW = Path("/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow")
NODE = "/opt/node-v22/bin/node"
MAX_PER_RUN = 10
HUB_WAIT_MAX_S = 600.0
HUB_WAIT_STEP_S = 15.0

Exness = Callable[..., dict[str, Any]]


class HubUnreachableError(RuntimeError):
    """ORG_DB_URL is set and the Postgres hub did not answer within the wait window."""


def call_exness(verb: str, *args: str) -> dict[str, Any]:
    proc = subprocess.run([NODE, str(ROOT / "scripts" / "exness_group.cjs"), verb, *args], cwd=CLAUDEFLOW,
                          capture_output=True, text=True, timeout=150, check=False)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"ok": False, "error": f"no answer (exit {proc.returncode})"}


def crm_claims(
    *,
    wait_max_s: float = HUB_WAIT_MAX_S,
    wait_step_s: float = HUB_WAIT_STEP_S,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> dict[str, set[str]]:
    """MT5 number -> the channels whose CRM cases name it as an Exness account.

    When ORG_DB_URL is set, waits up to `wait_max_s` (10 min) for the Postgres hub directly and
    never falls back to lib.db's SQLite snapshot (which lacks crm_cases).
    """
    from lib import db, db_pg

    sql = "SELECT channel_slug, mt5_account_id FROM crm_cases WHERE broker='exness' AND mt5_account_id<>''"
    url = db.pg_url()
    if url:
        deadline = monotonic_fn() + max(0.0, float(wait_max_s))
        rows = None
        while True:
            try:
                conn = db_pg.get_pooled(url, timeout=db.HUB_CONNECT_TIMEOUT_S)
                rows = conn.execute(sql).fetchall()
                conn.commit()
                break
            except Exception as exc:
                is_hub_err = isinstance(exc, db_pg.HubConnectError) or db_pg.is_operational_error(exc)
                if not is_hub_err:
                    raise
                try:
                    db_pg.evict(url)
                except Exception:
                    pass
                remaining = deadline - monotonic_fn()
                if remaining <= 0:
                    raise HubUnreachableError("hub unreachable") from exc
                sleep_fn(min(max(0.0, float(wait_step_s)), remaining))
    else:
        with db.get_conn(readonly=True) as conn:
            rows = conn.execute(sql).fetchall()
    claims: dict[str, set[str]] = {}
    for channel, ports in (tuple(r) for r in rows):
        for port in re.findall(r"\d{5,14}", str(ports)):
            claims.setdefault(port, set()).add(str(channel))
    return claims


def plan(ports: list[dict[str, str]], claims: dict[str, set[str]], channels: dict[str, str]) -> tuple[dict[str, list[str]], list[str]]:
    """(group id -> ports to add, ports that two channels claim). `ports` are the ones in the default group."""
    by_client: dict[str, set[str]] = {}
    for p in ports:
        by_client.setdefault(p["uid"] or p["port"], set()).update(claims.get(p["port"], ()))
    moves: dict[str, list[str]] = {}
    unclear = []
    for p in ports:
        named = by_client[p["uid"] or p["port"]]
        if len(named) > 1:
            unclear.append(p["port"])
        elif named and (group := channels.get(next(iter(named)))):
            moves.setdefault(group, []).append(p["port"])
    return moves, unclear


def run(cfg: dict[str, Any], claims: dict[str, set[str]], *, go: bool, expect: int | None = None, exness: Exness = call_exness) -> dict[str, Any]:
    default, channels = str(cfg["default"]), {k: str(v) for k, v in cfg["channels"].items()}
    if default in channels.values():
        return {"ok": False, "error": "the default group is also a channel group"}
    wanted = sorted({default, *channels.values()})
    before = exness("list", *wanted)
    if not before.get("ok"):
        return {"ok": False, "error": before.get("error") or "read failed"}
    moves, unclear = plan(before["groups"][default]["ports"], claims, channels)
    res: dict[str, Any] = {"ok": True, "in_default": len(before["groups"][default]["ports"]), "to_move": sum(map(len, moves.values())),
                           "unclear": unclear, "moved": [], "problems": [],
                           "not_auto": [g for g in sorted(channels.values()) if before["groups"][g]["type"] != "AUTO"]}
    if expect is not None and expect != res["to_move"]:
        return {**res, "ok": False, "error": f"{res['to_move']} port(s) would move, not {expect}"}
    if not go or not moves:
        return res
    left, tried = MAX_PER_RUN, {}
    for group, ports in moves.items():
        batch, left = ports[:left], left - len(ports[:left])
        if not batch:
            break
        # A failed answer may still have moved the ports, so the read-back below decides.
        exness("add", group, *batch)
        tried[group] = batch
    after = exness("list", *wanted) if tried else before
    if not after.get("ok"):
        res["problems"].append("could not read the groups back after a move")
        return res
    for group, batch in tried.items():
        there = {p["port"] for p in after["groups"][group]["ports"]}
        res["moved"] += [p for p in batch if p in there]
        if missing := [p for p in batch if p not in there]:
            res["problems"].append(f"{len(missing)} port(s) did not reach group {group}")
        if after["groups"][group]["type"] != "AUTO":
            res["problems"].append(f"group {group} is not AUTO: Exness pays nobody in it until the owner confirms it with an OTP on the partner site")
    return res


def standing(res: dict[str, Any]) -> list[str]:
    """What a person has to act on: ports in the default group, and channel groups that pay nobody."""
    out = [f"{res['to_move']} port(s) of a known channel sit in the default group: move them in one batch"] if res.get("to_move") else []
    return out + [f"group {g} is not AUTO: Exness pays nobody in it until the owner confirms it with an OTP on the partner site" for g in res.get("not_auto", [])]


def note(ledger: Path, res: dict[str, Any]) -> list[str]:
    """Write a run that did or found something; return the problems the last such run did not have."""
    problems = list(res.get("problems", [])) + ([res["error"]] if res.get("error") else [])
    if res.get("unclear"):
        problems.append(f"{len(res['unclear'])} port(s) are claimed by two channels, a person has to choose")
    last: dict[str, Any] = {}
    if ledger.exists() and (lines := ledger.read_text(encoding="utf-8").splitlines()):
        last = json.loads(lines[-1])
    if res.get("moved") or problems != last.get("said", []):
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "moved": res.get("moved", []), "said": problems}) + "\n")
    return [p for p in problems if p not in last.get("said", [])]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--go", action="store_true", help="move the ports (default: only count them)")
    ap.add_argument("--check", action="store_true", help="daily: move nothing, write to the COS when something new needs a person")
    ap.add_argument("--expect", type=int, help="stop unless exactly this many ports would move")
    args = ap.parse_args(argv)
    if args.go and args.check:
        ap.error("--go and --check do not go together")
    try:
        claims = crm_claims()
    except HubUnreachableError:
        res = {"ok": False, "error": "hub unreachable", "moved": [], "unclear": [], "problems": []}
    else:
        res = run(json.loads(CONFIG.read_text(encoding="utf-8")), claims, go=args.go, expect=args.expect)
        if args.check and res["ok"]:
            res["problems"] = standing(res)
    print(json.dumps({**res, "moved": len(res.get("moved", [])), "unclear": len(res.get("unclear", []))}))
    if (args.go or args.check) and (new := note(CHECK_LEDGER if args.check else LEDGER, res)):
        from tools.lunar_watch import tell_coo

        tell_coo("Exness rebate groups (customers' ports and the channel's group):\n- " + "\n- ".join(new))
    return 0 if res["ok"] and (args.check or not res.get("problems")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
