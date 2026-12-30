#!/usr/bin/env python3
"""Zero-model daily check for Claude Code login expiry (`refreshTokenExpiresAt`, `loginEnded`).

Strict privacy invariant:
  Reads ONLY `refreshTokenExpiresAt` and `loginEnded` from each user's `.claude/.credentials.json`.
  Never returns, prints, logs, or includes any other field name or value (not even in errors).

Alerts the primary CTO once per login when `loginEnded` is true or `<= 48h` remain.
Reference login card that worked on Contabo: RUN-20261230-1754-a35d.

CLI:
    python -m tools.claude_login_watch check [--dry-run] [--force] [--json]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping

try:
    import pwd
except ImportError:  # pragma: no cover - Windows
    pwd = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_PATH = ROOT / "state" / "claude-login-watch.json"
DEFAULT_USERS = ("root", "sompong")
WARN_HOURS = 48.0
CHECK_INTERVAL_S = 86400.0
WORKING_LOGIN_CARD_REF = "RUN-20261230-1754-a35d"
BKK = timezone(timedelta(hours=7))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime | None) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if dt else ""


def _iso_bkk(dt: datetime | None) -> str:
    return dt.astimezone(BKK).strftime("%Y-%m-%d %H:%M TH") if dt else ""


def _parse_expiry(raw: Any) -> datetime | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts <= 0:
            return None
        if ts > 1_000_000_000_000.0:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s.isdigit():
            return _parse_expiry(float(s))
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _parse_login_ended(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw > 0
    if isinstance(raw, str):
        return raw.strip().lower() not in ("", "0", "false", "none", "null")
    return False


def resolve_user_credentials_path(user: str) -> Path | None:
    if pwd is not None:
        try:
            return Path(pwd.getpwnam(user).pw_dir) / ".claude" / ".credentials.json"
        except KeyError:
            return None
    fallback = Path("/root") if user == "root" else Path("/home") / user
    return fallback / ".claude" / ".credentials.json"


def read_login_meta(path: Path | None, user: str) -> dict[str, Any]:
    """Read ONLY `refreshTokenExpiresAt` and `loginEnded`; discard every other field immediately."""
    base: dict[str, Any] = {
        "user": user,
        "exists": False,
        "refresh_token_expires_at": None,
        "login_ended": False,
        "error": "",
    }
    if path is None or not path.is_file():
        return base
    base["exists"] = True
    try:
        raw_text = path.read_text(encoding="utf-8")
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            base["error"] = "invalid_shape"
            return base
        oauth = parsed.get("claudeAiOauth")
        oauth_dict = oauth if isinstance(oauth, dict) else {}
        exp_raw = oauth_dict.get("refreshTokenExpiresAt")
        if exp_raw is None:
            exp_raw = parsed.get("refreshTokenExpiresAt")
        ended_raw = parsed.get("loginEnded")
        if ended_raw is None:
            ended_raw = oauth_dict.get("loginEnded")
        base["refresh_token_expires_at"] = _parse_expiry(exp_raw)
        base["login_ended"] = _parse_login_ended(ended_raw)
        return base
    except Exception as exc:  # noqa: BLE001 -- never leak file content or JSON details
        base["error"] = type(exc).__name__
        return base


def _load_state(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            keys = raw.get("alerted_keys")
            return {
                "last_checked_utc": raw.get("last_checked_utc") if isinstance(raw.get("last_checked_utc"), str) else "",
                "alerted_keys": [str(k) for k in keys] if isinstance(keys, list) else [],
            }
    except (OSError, ValueError):
        pass
    return {"last_checked_utc": "", "alerted_keys": []}


def _save_state(path: Path, state: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(state), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _default_send_cto(subject: str, body: str) -> bool:
    from lib import mailbox
    from tools import agent_transport, mail_wake

    active_file = ROOT / "state" / "locks" / "cto-active"
    if not active_file.is_file():
        return False
    sid = active_file.read_text(encoding="utf-8", errors="ignore").strip()
    if not sid:
        return False
    mailbox.send("cto", sid, body, "system", "claude-login-watch", kind="blocker", subject=subject)
    woke = agent_transport.paseo_wake("cto", sid, "CLAUDE-LOGIN", "claude_login_watch")
    if woke is None:
        try:
            mail_wake.wake(f"cto-{sid}", "CLAUDE-LOGIN")
        except Exception:
            pass
    return True


def check_logins(
    *,
    users: tuple[str, ...] = DEFAULT_USERS,
    paths: Mapping[str, Path] | None = None,
    warn_hours: float = WARN_HOURS,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    ref = (now or _utc_now()).astimezone(timezone.utc)
    results: list[dict[str, Any]] = []
    for user in users:
        cred_path = paths[user] if (paths is not None and user in paths) else resolve_user_credentials_path(user)
        meta = read_login_meta(cred_path, user)
        exp_dt: datetime | None = meta["refresh_token_expires_at"]
        hours_left = round((exp_dt - ref).total_seconds() / 3600.0, 2) if exp_dt is not None else None
        ended = bool(meta["login_ended"])
        expiring_soon = hours_left is not None and hours_left <= float(warn_hours)
        needs_alert = ended or expiring_soon
        alert_key = ""
        if needs_alert:
            alert_key = f"{user}:{_iso_utc(exp_dt)}" if exp_dt is not None else f"{user}:ended"
        status = "ended" if ended else ("expiring_soon" if expiring_soon else ("missing" if not meta["exists"] else "ok"))
        if meta["error"]:
            status = f"error:{meta['error']}"
        results.append({
            "user": user,
            "exists": meta["exists"],
            "expires_at_utc": _iso_utc(exp_dt),
            "expires_at_bkk": _iso_bkk(exp_dt),
            "hours_left": hours_left,
            "login_ended": ended,
            "needs_alert": needs_alert,
            "alert_key": alert_key,
            "status": status,
        })
    return results


def tick(
    *,
    users: tuple[str, ...] = DEFAULT_USERS,
    paths: Mapping[str, Path] | None = None,
    state_path: Path = DEFAULT_STATE_PATH,
    warn_hours: float = WARN_HOURS,
    interval_s: float = CHECK_INTERVAL_S,
    force: bool = False,
    dry_run: bool = False,
    sender_fn: Callable[[str, str], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run at most once per `interval_s` (default 24h) unless `force=True`."""
    try:
        ref = (now or _utc_now()).astimezone(timezone.utc)
        state = _load_state(state_path)
        last_dt = _parse_expiry(state.get("last_checked_utc"))
        if not force and last_dt is not None and (ref - last_dt).total_seconds() < float(interval_s):
            return {"ok": True, "skipped": True, "reason": "checked_within_24h", "results": [], "alerted": 0, "error": ""}

        results = check_logins(users=users, paths=paths, warn_hours=warn_hours, now=ref)
        alerted_keys = set(state.get("alerted_keys") or [])
        sender = sender_fn or _default_send_cto
        alerted = 0
        for r in results:
            if not r["needs_alert"] or not r["alert_key"] or r["alert_key"] in alerted_keys:
                continue
            subj = f"Claude login expiring ({r['user']})" if not r["login_ended"] else f"Claude login ended ({r['user']})"
            body = (
                f"Unix user `{r['user']}` Claude login needs renewal.\n"
                f"refreshTokenExpiresAt: {r['expires_at_utc'] or 'unknown'} ({r['expires_at_bkk'] or 'unknown'})\n"
                f"hours_left: {r['hours_left']} | loginEnded: {r['login_ended']}\n"
                f"Reference login card that worked: {WORKING_LOGIN_CARD_REF}"
            )
            if dry_run:
                alerted += 1
                continue
            ok = False
            try:
                ok = bool(sender(subj, body))
            except Exception:
                ok = False
            if ok:
                alerted_keys.add(r["alert_key"])
                alerted += 1

        if not dry_run:
            _save_state(
                state_path,
                {
                    "last_checked_utc": _iso_utc(ref),
                    "alerted_keys": sorted(alerted_keys),
                },
            )
        return {"ok": True, "skipped": False, "results": results, "alerted": alerted, "error": ""}
    except Exception as exc:  # noqa: BLE001 -- never crash pm_watch
        return {"ok": False, "skipped": False, "results": [], "alerted": 0, "error": type(exc).__name__}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.claude_login_watch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="check refreshTokenExpiresAt and loginEnded for root and sompong")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = tick(dry_run=bool(args.dry_run), force=bool(args.force))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for r in res.get("results") or ():
            print(f"{r['user']}: status={r['status']} expires={r['expires_at_utc']} hours_left={r['hours_left']} loginEnded={r['login_ended']}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
