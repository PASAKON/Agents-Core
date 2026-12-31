#!/usr/bin/env python3
"""Separate /run-gated Discord Community Admin REST CLI (Discord API v10, stdlib only).

Keeps `tools/discord_voice/sidecar.mjs` 100% zero-guild-mutation. Every mutating
operation (`apply-op`) is refused unless BOTH:
  - `--approved-card` matches `^(?:RUN|Q)-\\d{8}-\\d{4}-[0-9a-f]{4}$`
  - `DISCORD_COMMUNITY_APPLY=1` is explicitly exported on the CEO `/run` card.

Never prints or logs bot token values.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.discord_voice_guard import (  # noqa: E402
    DISCORD_EXEC_DENY_MASK,
    DISCORD_PERM_CONNECT,
    DISCORD_PERM_VIEW_CHANNEL,
    VoiceCircuitBreakerError,
    validate_ceo_user_id,
    validate_guild_and_channel_ids,
)

DISCORD_API_BASE = "https://discord.com/api/v10"
_APPROVED_CARD_RE = re.compile(r"^(?:RUN|Q)-\d{8}-\d{4}-[0-9a-f]{4}$")
_SNOWFLAKE_RE = re.compile(r"^\d{15,22}$")
SUPPORTED_OPS = frozenset({"create_channel", "rename_channel", "create_role", "assign_role", "lock_exec_room"})


def _resolve_admin_token(environ: Mapping[str, str]) -> str:
    tok = (environ.get("DISCORD_ADMIN_BOT_TOKEN") or environ.get("DISCORD_COS_BOT_TOKEN") or "").strip()
    if not tok:
        raise VoiceCircuitBreakerError("missing_admin_token: set DISCORD_ADMIN_BOT_TOKEN or DISCORD_COS_BOT_TOKEN")
    return tok


def verify_apply_gate(approved_card: str, environ: Mapping[str, str]) -> str:
    card = str(approved_card or "").strip()
    if not _APPROVED_CARD_RE.fullmatch(card):
        raise VoiceCircuitBreakerError(
            "apply_gate_refused: --approved-card must match RUN/Q-YYYYMMDD-HHMM-xxxx"
        )
    if str(environ.get("DISCORD_COMMUNITY_APPLY") or "").strip() != "1":
        raise VoiceCircuitBreakerError(
            "apply_gate_refused: DISCORD_COMMUNITY_APPLY=1 must be set on a CEO /run card"
        )
    return card


def audit_exec_room(
    channel_obj: Mapping[str, Any],
    *,
    guild_id: str,
    ceo_user_id: str,
    bot_ids: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Read-only audit checking @everyone denies VIEW_CHANNEL|CONNECT (0x100400) and CEO is allowed."""
    actual_guild = str(channel_obj.get("guild_id") or "").strip()
    if actual_guild != str(guild_id):
        return {
            "ok": False,
            "reason": "cross_guild_mismatch",
            "everyone_deny_ok": False,
            "ceo_allow_ok": False,
            "unauthorized_overwrites": [],
        }

    overwrites = channel_obj.get("permission_overwrites") or []
    everyone_deny = 0
    ceo_allow = 0
    allowed_ids = {str(ceo_user_id), *(str(b).strip() for b in bot_ids if str(b).strip())}
    unauthorized: list[str] = []

    for ow in overwrites:
        if not isinstance(ow, Mapping):
            continue
        oid = str(ow.get("id") or "").strip()
        try:
            allow_bits = int(ow.get("allow") or 0)
            deny_bits = int(ow.get("deny") or 0)
        except (TypeError, ValueError):
            allow_bits, deny_bits = 0, 0
        if oid == str(guild_id):
            everyone_deny = deny_bits
        elif oid == str(ceo_user_id):
            ceo_allow = allow_bits
        elif oid and oid not in allowed_ids:
            if (allow_bits & DISCORD_PERM_VIEW_CHANNEL) or (allow_bits & DISCORD_PERM_CONNECT):
                unauthorized.append(oid)

    everyone_deny_ok = (everyone_deny & DISCORD_EXEC_DENY_MASK) == DISCORD_EXEC_DENY_MASK
    ceo_allow_ok = (ceo_allow & DISCORD_EXEC_DENY_MASK) == DISCORD_EXEC_DENY_MASK
    ok = everyone_deny_ok and ceo_allow_ok and not unauthorized
    if not everyone_deny_ok:
        reason = "everyone_not_denied_view_and_connect"
    elif unauthorized:
        reason = "unauthorized_overwrite_present"
    elif not ceo_allow_ok:
        reason = "ceo_allow_overwrite_missing"
    else:
        reason = "ok"
    return {
        "ok": ok,
        "reason": reason,
        "everyone_deny_mask": everyone_deny,
        "required_deny_mask": DISCORD_EXEC_DENY_MASK,
        "everyone_deny_ok": everyone_deny_ok,
        "ceo_allow_ok": ceo_allow_ok,
        "unauthorized_overwrites": unauthorized,
    }


def build_apply_requests(
    plan: Mapping[str, Any],
    *,
    guild_id: str,
    voice_channel_id: str,
    ceo_user_id: str,
) -> list[dict[str, Any]]:
    op = str(plan.get("op") or "").strip()
    if op not in SUPPORTED_OPS:
        raise VoiceCircuitBreakerError(f"unsupported_op: {op!r}")
    params = plan.get("params") if isinstance(plan.get("params"), Mapping) else {}

    if op == "lock_exec_room":
        bot_ids = [str(b).strip() for b in (params.get("bot_ids") or []) if _SNOWFLAKE_RE.fullmatch(str(b).strip())]
        overwrites = [
            {"id": guild_id, "type": 0, "allow": "0", "deny": str(DISCORD_EXEC_DENY_MASK)},
            {"id": ceo_user_id, "type": 1, "allow": str(DISCORD_EXEC_DENY_MASK), "deny": "0"},
        ]
        for bid in bot_ids:
            overwrites.append({"id": bid, "type": 1, "allow": str(DISCORD_EXEC_DENY_MASK), "deny": "0"})
        return [
            {
                "method": "PATCH",
                "path": f"/channels/{voice_channel_id}",
                "body": {"permission_overwrites": overwrites},
            }
        ]

    if op == "create_channel":
        name = str(params.get("name") or "").strip()
        if not name:
            raise VoiceCircuitBreakerError("missing_channel_name")
        body: dict[str, Any] = {"name": name[:100], "type": int(params.get("type", 0))}
        parent_id = str(params.get("parent_id") or "").strip()
        if parent_id:
            if not _SNOWFLAKE_RE.fullmatch(parent_id):
                raise VoiceCircuitBreakerError("invalid_parent_id")
            body["parent_id"] = parent_id
        return [{"method": "POST", "path": f"/guilds/{guild_id}/channels", "body": body}]

    if op == "rename_channel":
        cid = str(params.get("channel_id") or "").strip()
        name = str(params.get("name") or "").strip()
        if not _SNOWFLAKE_RE.fullmatch(cid) or not name:
            raise VoiceCircuitBreakerError("invalid_rename_channel_params")
        return [{"method": "PATCH", "path": f"/channels/{cid}", "body": {"name": name[:100]}}]

    if op == "create_role":
        name = str(params.get("name") or "").strip()
        if not name:
            raise VoiceCircuitBreakerError("missing_role_name")
        return [{"method": "POST", "path": f"/guilds/{guild_id}/roles", "body": {"name": name[:100]}}]

    # assign_role
    uid = str(params.get("user_id") or "").strip()
    rid = str(params.get("role_id") or "").strip()
    if not _SNOWFLAKE_RE.fullmatch(uid) or not _SNOWFLAKE_RE.fullmatch(rid):
        raise VoiceCircuitBreakerError("invalid_assign_role_params")
    return [{"method": "PUT", "path": f"/guilds/{guild_id}/members/{uid}/roles/{rid}", "body": None}]


def discord_api_request(
    method: str,
    api_path: str,
    token: str,
    body: Mapping[str, Any] | None = None,
    *,
    timeout_s: int = 15,
) -> dict[str, Any]:
    url = f"{DISCORD_API_BASE}{api_path}"
    data = json.dumps(dict(body)).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bot {token}",
            "Content-Type": "application/json",
            "User-Agent": "MoonieX-DiscordAdmin/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {"ok": True, "status": resp.status}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"discord_api_http_{exc.code}") from None


def apply_plan(
    plan: Mapping[str, Any],
    *,
    approved_card: str,
    environ: Mapping[str, str],
    http_fn: Callable[..., dict[str, Any]] = discord_api_request,
) -> dict[str, Any]:
    card = verify_apply_gate(approved_card, environ)
    ids = validate_guild_and_channel_ids(environ)
    ceo_id = validate_ceo_user_id(environ)
    token = _resolve_admin_token(environ)
    requests = build_apply_requests(
        plan,
        guild_id=ids["guild_id"],
        voice_channel_id=ids["voice_channel_id"],
        ceo_user_id=ceo_id,
    )
    results = []
    for req in requests:
        res = http_fn(req["method"], req["path"], token, req["body"])
        results.append({"method": req["method"], "path": req["path"], "ok": True, "id": res.get("id")})
    return {"ok": True, "approved_card": card, "applied": results}


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Discord Community Admin CLI (write ops require CEO /run card)")
    sub = p.add_subparsers(dest="command", required=True)

    au = sub.add_parser("audit-exec-room", help="Read-only audit of @everyone deny 0x100400 on exec voice room")
    au.add_argument("--json", action="store_true")
    au.add_argument("--bot-id", action="append", default=[])

    po = sub.add_parser("plan-op", help="Dry-run plan for a Discord community operation (no API call)")
    po.add_argument("--op", required=True, choices=sorted(SUPPORTED_OPS))
    po.add_argument("--params-json", default="{}")
    po.add_argument("--json", action="store_true")

    ap = sub.add_parser("apply-op", help="Execute a planned op (requires DISCORD_COMMUNITY_APPLY=1 and /run card)")
    ap.add_argument("--plan-json", required=True)
    ap.add_argument("--approved-card", required=True)
    return p


def main(argv: list[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "audit-exec-room":
            ids = validate_guild_and_channel_ids(env)
            ceo_id = validate_ceo_user_id(env)
            token = _resolve_admin_token(env)
            ch = discord_api_request("GET", f"/channels/{ids['voice_channel_id']}", token)
            res = audit_exec_room(
                ch,
                guild_id=ids["guild_id"],
                ceo_user_id=ceo_id,
                bot_ids=args.bot_id,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["ok"] else 2

        if args.command == "plan-op":
            ids = validate_guild_and_channel_ids(env)
            ceo_id = validate_ceo_user_id(env)
            plan = {"op": args.op, "params": json.loads(args.params_json)}
            reqs = build_apply_requests(
                plan,
                guild_id=ids["guild_id"],
                voice_channel_id=ids["voice_channel_id"],
                ceo_user_id=ceo_id,
            )
            print(json.dumps({"dry_run": True, "plan": plan, "requests": reqs}, ensure_ascii=False, indent=2))
            return 0

        if args.command == "apply-op":
            plan_path = Path(args.plan_json)
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            res = apply_plan(plan, approved_card=args.approved_card, environ=env)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except VoiceCircuitBreakerError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
