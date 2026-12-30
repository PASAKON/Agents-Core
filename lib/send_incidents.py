"""Zero-PII outbound send-incident logger and pre-send recipient verification guards.

Implements COS ranked P1-P3 pre-send guards + CFO §13 rule 6 / §14.1 incident log:
- Strict zero-PII: NEVER stores customer names, phone numbers, emails, chat text, or raw tokens.
  Only opaque account/room tags, ``pipe_id``, ``kind``, UTC timestamp, ``cause: null``, and ``incident_id``.
- Atomic ``0600`` writes to ``state/send_incidents/incidents.jsonl`` and ``paused_pipes.json``.
- CLI entrypoint (``python3 -m lib.send_incidents ...``) used by ``scripts/winbox-line-send.sh``.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_DIR = REPO_ROOT / "state" / "send_incidents"
INCIDENTS_FILENAME = "incidents.jsonl"
PAUSED_FILENAME = "paused_pipes.json"

VALID_KINDS = frozenset({
    "wrong_recipient_refused",
    "duplicate_send_refused",
    "unconfirmed_send",
})

# Official LINE OpenChat room slug -> allowed observed window/header titles.
LINE_ROOM_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "mooniex_vip": ("MoonieX VIP",),
    "mooniex_tradetech": ("MoonieX TradeTech",),
    "black_liquidity": ("BLACK LIQUIDITY",),
    "keep_memo": ("Keep Memo",),
    "tttm": ("TTTM", "TradeToTheMoon"),
}

# Expected TikTok creator_username (stripped of '@', lowercase) per --account slug.
EXPECTED_TIKTOK_HANDLES: dict[str, str] = {
    "black_liquidity": "black_liquidity",
    "mypasakon": "mypasakon",
}

_SAFE_TAG_RE = re.compile(r"[^a-z0-9_.:@-]+")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _resolve_dir(state_dir: Path | str | None = None) -> Path:
    if state_dir is not None:
        return Path(state_dir)
    env_dir = (os.environ.get("ORG_SEND_INCIDENTS_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    return DEFAULT_STATE_DIR


def _ensure_0600_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, sort_keys=True, indent=2)
            fh.write("\n")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _append_0600_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    finally:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def sanitize_target_tag(raw: str, *, allow_numeric_id: bool = True) -> str:
    """Convert any target string into an opaque, zero-PII lowercase tag."""
    txt = str(raw or "").strip()
    if not txt:
        return ""
    lowered = txt.lower()
    # Map allowlisted LINE OpenChat titles back to opaque slug.
    for slug, titles in LINE_ROOM_ALLOWLIST.items():
        if lowered == slug:
            return slug
        for t in titles:
            if t.lower() in lowered:
                return slug
    # Reject anything containing spaces, emails, phone-like long punctuation, or non-ASCII (e.g. Thai names).
    if " " in txt or "@" in txt[1:] or any(ord(ch) > 127 for ch in txt):
        return "unrecognized_target"
    cleaned = _SAFE_TAG_RE.sub("", lowered.lstrip("@")).strip("._:-")
    if not cleaned:
        return "unrecognized_target"
    if not allow_numeric_id and cleaned.isdigit():
        return "opaque_id"
    # Mask email/phone-like long bare digit strings? Keep TikTok item/comment IDs as-is when allow_numeric_id=True.
    return cleaned[:64]


def _load_paused(state_dir: Path) -> dict[str, dict[str, Any]]:
    pf = state_dir / PAUSED_FILENAME
    if not pf.is_file():
        return {}
    try:
        data = json.loads(pf.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def is_pipe_paused(pipe_id: str, *, state_dir: Path | str | None = None) -> bool:
    sdir = _resolve_dir(state_dir)
    key = sanitize_target_tag(pipe_id)
    return key in _load_paused(sdir)


def clear_pipe_pause(pipe_id: str, *, state_dir: Path | str | None = None) -> bool:
    sdir = _resolve_dir(state_dir)
    key = sanitize_target_tag(pipe_id)
    paused = _load_paused(sdir)
    if key not in paused:
        return False
    del paused[key]
    _ensure_0600_write_json(sdir / PAUSED_FILENAME, paused)
    return True


def record_send_incident(
    *,
    pipe_id: str,
    channel: str,
    kind: str,
    expected_target_tag: str = "",
    actual_target_tag: str = "",
    state_dir: Path | str | None = None,
    pause_pipe: bool = True,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Append one zero-PII incident row and optionally pause ``pipe_id`` until cleared."""
    if kind not in VALID_KINDS:
        raise ValueError(f"Invalid incident kind {kind!r}; expected one of {sorted(VALID_KINDS)}")
    sdir = _resolve_dir(state_dir)
    ts = now_iso or _utc_now_iso()
    inc_id = f"INC-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}"
    clean_pipe = sanitize_target_tag(pipe_id) or "unknown_pipe"
    clean_chan = sanitize_target_tag(channel) or "unknown_channel"
    row: dict[str, Any] = {
        "incident_id": inc_id,
        "ts": ts,
        "pipe_id": clean_pipe,
        "channel": clean_chan,
        "kind": kind,
        "expected_target_tag": sanitize_target_tag(expected_target_tag),
        "actual_target_tag": sanitize_target_tag(actual_target_tag),
        "cause": None,
    }
    _append_0600_jsonl(sdir / INCIDENTS_FILENAME, row)
    if pause_pipe:
        paused = _load_paused(sdir)
        paused[clean_pipe] = {
            "paused_at": ts,
            "incident_id": inc_id,
            "kind": kind,
        }
        _ensure_0600_write_json(sdir / PAUSED_FILENAME, paused)
    return row


def resolve_line_room(expected: str) -> tuple[str, tuple[str, ...]]:
    """Return ``(slug, allowed_titles)`` for an allowlisted LINE OpenChat room."""
    raw = str(expected or "").strip()
    low = raw.lower()
    if low in LINE_ROOM_ALLOWLIST:
        return low, LINE_ROOM_ALLOWLIST[low]
    for slug, titles in LINE_ROOM_ALLOWLIST.items():
        if any(low == t.lower() for t in titles):
            return slug, titles
    return "", ()


def verify_line_room_match(
    *,
    expected_room: str,
    observed_peek: str,
    state_dir: Path | str | None = None,
    pipe_id: str = "winbox-line-send",
    allow_custom: bool = False,
) -> tuple[bool, str]:
    """P1 guard: verify the active Winbox LINE room header matches ``expected_room``."""
    slug, titles = resolve_line_room(expected_room)
    obs = str(observed_peek or "").strip()
    obs_low = obs.lower()

    if not slug:
        if not allow_custom:
            record_send_incident(
                pipe_id=pipe_id,
                channel="line_openchat:unknown",
                kind="wrong_recipient_refused",
                expected_target_tag="unlisted_room",
                actual_target_tag=sanitize_target_tag(obs),
                state_dir=state_dir,
            )
            return False, "expected room is not in official LINE OpenChat allowlist"
        if not obs.startswith("OK") or expected_room.strip().lower() not in obs_low:
            record_send_incident(
                pipe_id=pipe_id,
                channel="line_openchat:custom",
                kind="wrong_recipient_refused",
                expected_target_tag="custom_room",
                actual_target_tag="unrecognized_target",
                state_dir=state_dir,
            )
            return False, "observed room header did not match expected custom room"
        return True, "ok:custom"

    if not obs.startswith("OK") or not any(t.lower() in obs_low for t in titles):
        record_send_incident(
            pipe_id=pipe_id,
            channel=f"line_openchat:{slug}",
            kind="wrong_recipient_refused",
            expected_target_tag=slug,
            actual_target_tag=sanitize_target_tag(obs),
            state_dir=state_dir,
        )
        return False, f"room mismatch: expected allowlisted '{slug}' ({titles[0]})"
    return True, f"ok:{slug}"


def expected_tiktok_handle(
    account: str,
    *,
    expected_handles: Mapping[str, str] | None = None,
) -> str:
    acc = str(account or "").strip().lower()
    if expected_handles and acc in expected_handles:
        return str(expected_handles[acc]).strip().lstrip("@").lower()
    env_key = f"TIKTOK_HANDLE_{acc.upper()}"
    env_val = (os.environ.get(env_key) or "").strip().lstrip("@").lower()
    if env_val:
        return env_val
    return EXPECTED_TIKTOK_HANDLES.get(acc, "")


def verify_tiktok_creator_handle(
    *,
    account: str,
    returned_username: str,
    expected_handles: Mapping[str, str] | None = None,
    state_dir: Path | str | None = None,
    pipe_id: str = "tiktok_post",
) -> tuple[bool, str]:
    """P2 guard: assert TikTok API ``creator_username`` matches requested ``account``."""
    acc = str(account or "").strip().lower()
    expected = expected_tiktok_handle(acc, expected_handles=expected_handles)
    actual = str(returned_username or "").strip().lstrip("@").lower()
    if not expected:
        record_send_incident(
            pipe_id=pipe_id,
            channel=f"tiktok:{acc}",
            kind="wrong_recipient_refused",
            expected_target_tag="unlisted_account",
            actual_target_tag=actual or "empty",
            state_dir=state_dir,
        )
        return False, f"no expected creator_username configured for account '{acc}'"
    if not actual or actual != expected:
        record_send_incident(
            pipe_id=pipe_id,
            channel=f"tiktok:{acc}",
            kind="wrong_recipient_refused",
            expected_target_tag=expected,
            actual_target_tag=actual or "empty",
            state_dir=state_dir,
        )
        return False, f"creator_username mismatch for account '{acc}': expected '{expected}', got '{actual or '<empty>'}'"
    return True, f"ok:{expected}"


def verify_comment_target(
    *,
    expected_comment_id: str,
    expected_item_id: str,
    expected_author: str,
    live_comment_id: str,
    live_item_id: str = "",
    live_author: str = "",
    account: str = "black_liquidity",
    state_dir: Path | str | None = None,
    pipe_id: str = "bl_comment_reply",
) -> tuple[bool, str]:
    """P3 guard: lock live ``(comment_id, item_id, author)`` against planned reply row."""
    exp_cid = str(expected_comment_id or "").strip()
    live_cid = str(live_comment_id or "").strip()
    exp_iid = str(expected_item_id or "").strip()
    live_iid = str(live_item_id or "").strip()
    exp_auth = str(expected_author or "").strip().lstrip("@").lower()
    live_auth = str(live_author or "").strip().lstrip("@").lower()

    mismatches: list[str] = []
    if exp_cid and live_cid != exp_cid:
        mismatches.append("comment_id")
    if exp_iid and live_iid and live_iid != exp_iid:
        mismatches.append("item_id")
    if exp_auth and live_auth and live_auth != exp_auth:
        mismatches.append("author")

    if mismatches:
        record_send_incident(
            pipe_id=pipe_id,
            channel=f"tiktok_comment:{account}",
            kind="wrong_recipient_refused",
            expected_target_tag=exp_cid or "comment",
            actual_target_tag=f"mismatch_{'_'.join(mismatches)}",
            state_dir=state_dir,
        )
        return False, f"target mismatch on {','.join(mismatches)}"
    return True, "ok"


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="send_incidents", description="Zero-PII send incident guard CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check-paused")
    p_chk.add_argument("--pipe", required=True)
    p_chk.add_argument("--state-dir", default=None)

    p_room = sub.add_parser("check-room")
    p_room.add_argument("--expected", required=True)
    p_room.add_argument("--observed", required=True)
    p_room.add_argument("--pipe", default="winbox-line-send")
    p_room.add_argument("--state-dir", default=None)
    p_room.add_argument("--allow-custom", action="store_true")

    p_rec = sub.add_parser("record")
    p_rec.add_argument("--pipe", required=True)
    p_rec.add_argument("--channel", required=True)
    p_rec.add_argument("--kind", required=True, choices=sorted(VALID_KINDS))
    p_rec.add_argument("--expected", default="")
    p_rec.add_argument("--actual", default="")
    p_rec.add_argument("--state-dir", default=None)
    p_rec.add_argument("--no-pause", action="store_true")

    p_clr = sub.add_parser("clear")
    p_clr.add_argument("--pipe", required=True)
    p_clr.add_argument("--state-dir", default=None)

    args = ap.parse_args(argv)
    if args.cmd == "check-paused":
        if is_pipe_paused(args.pipe, state_dir=args.state_dir):
            print(f"PAUSED: {args.pipe}", file=sys.stderr)
            return 4
        return 0
    if args.cmd == "check-room":
        ok, msg = verify_line_room_match(
            expected_room=args.expected,
            observed_peek=args.observed,
            state_dir=args.state_dir,
            pipe_id=args.pipe,
            allow_custom=args.allow_custom,
        )
        if not ok:
            print(f"REFUSED: {msg}", file=sys.stderr)
            return 5
        print(msg)
        return 0
    if args.cmd == "record":
        row = record_send_incident(
            pipe_id=args.pipe,
            channel=args.channel,
            kind=args.kind,
            expected_target_tag=args.expected,
            actual_target_tag=args.actual,
            state_dir=args.state_dir,
            pause_pipe=not args.no_pause,
        )
        print(json.dumps(row, ensure_ascii=False))
        return 0
    if args.cmd == "clear":
        removed = clear_pipe_pause(args.pipe, state_dir=args.state_dir)
        print("cleared" if removed else "not_paused")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
