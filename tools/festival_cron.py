#!/usr/bin/env python3
"""Zero-token 2027 Festival & Market Holiday Cron (origin: ceo, O-20261231-1344-e936).

Reads:
  - config/festival_calendar_2027.yaml
  - config/festival_channels.yaml
Tracks wake/readiness state atomically in:
  - state/cmo/festivals/wake_ledger.json

Commands:
  - list [--json]
  - due [--date YYYY-MM-DD] [--json]
  - mark-ready --festival <id> [--card <Q/RUN-id>]
  - tick [--date YYYY-MM-DD] [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import errno
import json
import os
from pathlib import Path
import secrets
import stat
import sys
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TH_TZ = ZoneInfo("Asia/Bangkok")
CALENDAR_PATH = REPO_ROOT / "config" / "festival_calendar_2027.yaml"
CHANNELS_PATH = REPO_ROOT / "config" / "festival_channels.yaml"
LEDGER_PATH = REPO_ROOT / "state" / "cmo" / "festivals" / "wake_ledger.json"
LEDGER_SCHEMA = "festival_wake_ledger.v1"

EXIT_OK = 0
EXIT_ERROR = 2


class FestivalCronError(ValueError):
    """Configuration or CLI error."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def today_th() -> date:
    return datetime.now(TH_TZ).date()


def parse_th_date(raw: str | None) -> date:
    if not raw or not str(raw).strip():
        return today_th()
    txt = str(raw).strip()
    try:
        return date.fromisoformat(txt)
    except ValueError as exc:
        raise FestivalCronError(f"invalid date {raw!r} (expected YYYY-MM-DD)") from exc


def load_calendar(path: Path = CALENDAR_PATH) -> dict[str, Any]:
    if not path.is_file():
        raise FestivalCronError(f"calendar config not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not isinstance(data.get("festivals"), list):
        raise FestivalCronError(f"invalid festival calendar schema in {path}")
    return data


def load_channels(path: Path = CHANNELS_PATH) -> dict[str, Any]:
    if not path.is_file():
        raise FestivalCronError(f"channels config not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise FestivalCronError(f"invalid festival channels schema in {path}")
    return data


def active_targets(channels: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    line_groups = [
        dict(g)
        for g in (channels.get("line_groups") or ())
        if isinstance(g, Mapping) and str(g.get("status") or "").strip().lower() == "active"
    ]
    tiktok_channels = [
        dict(c)
        for c in (channels.get("tiktok_channels") or ())
        if isinstance(c, Mapping) and str(c.get("status") or "").strip().lower() == "active"
    ]
    return line_groups, tiktok_channels


def _load_ledger(path: Path = LEDGER_PATH) -> dict[str, Any]:
    parent = path.parent
    if parent.is_symlink():
        raise FestivalCronError(f"ledger directory is a symlink: {parent}")
    if not path.exists() and not path.is_symlink():
        return {"schema_version": LEDGER_SCHEMA, "entries": {}}
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise FestivalCronError(f"ledger path is a symlink: {path}") from exc
        raise FestivalCronError(f"cannot read ledger {path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FestivalCronError(f"ledger path is not a regular file: {path}")
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    if not raw.strip():
        return {"schema_version": LEDGER_SCHEMA, "entries": {}}
    obj = json.loads(raw)
    if not isinstance(obj, dict) or not isinstance(obj.get("entries"), dict):
        raise FestivalCronError(f"corrupt wake ledger schema in {path}")
    return {"schema_version": LEDGER_SCHEMA, "entries": dict(obj["entries"])}


def _save_ledger_atomic(path: Path, ledger: Mapping[str, Any]) -> None:
    parent = path.parent
    if parent.is_symlink():
        raise FestivalCronError(f"ledger directory is a symlink: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise FestivalCronError(f"ledger file is a symlink: {path}")
    tmp_path = parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    payload = (
        json.dumps(
            {"schema_version": LEDGER_SCHEMA, "entries": dict(sorted((ledger.get("entries") or {}).items()))},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp_path), flags, 0o600)
    try:
        view = memoryview(payload)
        sent = 0
        while sent < len(view):
            sent += os.write(fd, view[sent:])
        os.fsync(fd)
    except Exception:
        os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise
    os.close(fd)
    os.replace(tmp_path, path)


def compute_due_wakes(
    calendar: Mapping[str, Any],
    ledger_entries: Mapping[str, Any],
    ref_date: date,
) -> list[dict[str, Any]]:
    """Return due `prep` and/or `d1_escalation` festival wakes for `ref_date` (Asia/Bangkok)."""
    min_review_lead = int(calendar.get("min_review_lead_days", 1))
    due: list[dict[str, Any]] = []
    for raw_f in calendar.get("festivals") or ():
        if not isinstance(raw_f, Mapping):
            continue
        fid = str(raw_f.get("id") or "").strip()
        if not fid:
            continue
        f_date = parse_th_date(str(raw_f.get("date") or ""))
        days_until = (f_date - ref_date).days
        prep_lead = int(raw_f.get("prep_lead_days", 2))

        stages: list[str] = []
        if 1 <= days_until <= prep_lead and f"{fid}:prep" not in ledger_entries:
            stages.append("prep")
        if (
            days_until == min_review_lead
            and f"{fid}:ready" not in ledger_entries
            and f"{fid}:d1_escalation" not in ledger_entries
        ):
            stages.append("d1_escalation")

        if stages:
            due.append(
                {
                    "festival": dict(raw_f),
                    "festival_id": fid,
                    "days_until": days_until,
                    "stages": stages,
                    "priority": "urgent" if "d1_escalation" in stages else "normal",
                }
            )
    due.sort(key=lambda x: (x["days_until"], x["festival_id"]))
    return due


def format_wake_letter(
    due_items: list[dict[str, Any]],
    *,
    line_groups: list[dict[str, Any]],
    tiktok_channels: list[dict[str, Any]],
    ref_date: date,
) -> tuple[str, str, str]:
    """Return `(priority, subject, body)` for ONE combined CMO wake letter."""
    has_urgent = any("d1_escalation" in it["stages"] for it in due_items)
    prio = "urgent" if has_urgent else "normal"
    ids = ", ".join(it["festival_id"] for it in due_items)
    prefix = "D-1 REVIEW DEADLINE" if has_urgent else "Festival Prep Wake"
    subject = f"[{prefix}] {ref_date.isoformat()} — {ids}"

    lines = [
        f"CMO 2027 Festival Cron ({ref_date.isoformat()} 08:00 TH · origin: ceo O-20261231-1344-e936)",
        f"Due festivals: {len(due_items)}",
        "",
    ]
    for it in due_items:
        f = it["festival"]
        fid = it["festival_id"]
        f_date = str(f.get("date") or "")
        pub_time = str(f.get("publish_time_th") or "09:00")
        tier = f.get("tier", "?")
        deliverables = ", ".join(str(d) for d in (f.get("deliverables") or ()))
        stage_lbl = " + ".join(it["stages"])
        lines.extend(
            [
                f"### {fid} (D-{it['days_until']} · Tier {tier} · stage: {stage_lbl})",
                f"- Name: {f.get('name_th', '')} / {f.get('name_en', '')}",
                f"- Publish: {f_date} {pub_time} TH",
                f"- Deliverables: {deliverables}",
                f"- Angle: {f.get('angle_note', '')}",
                f"- CEO /run review deadline: >= D-1 morning (mark ready after raising: python3 tools/festival_cron.py mark-ready --festival {fid} --card <Q/RUN-id>)",
            ]
        )
        if "d1_escalation" in it["stages"]:
            lines.append("- URGENT: Festival is tomorrow (D-1) and mark-ready has NOT been recorded yet. Raise CEO /run cards now.")
        lines.append("")

    lines.append(f"Active LINE OpenChat groups ({len(line_groups)} · shared_image_group reuse OK, 100% distinct text required):")
    for g in line_groups:
        g_arg = str(g.get("group_arg") or g.get("id") or "")
        g_title = str(g.get("canonical_title") or g_arg)
        shared = str(g.get("shared_image_group") or "-")
        sample = due_items[0]["festival"]
        sample_at = f"{sample.get('date', '')} {sample.get('publish_time_th', '09:00')}"
        lines.append(
            f"  - {g_arg} ({g_title}) · shared_image_group={shared} · "
            f"raise: bash scripts/hub/org-python.sh tools/line_group_post.py raise --group '{g_arg}' --at '{sample_at}' --text-file <distinct.txt> --image <img.png> --why '<reason>'"
        )
    lines.append("")

    lines.append(f"Active TikTok channels ({len(tiktok_channels)} · Story via tools/tiktok_story.py review):")
    for c in tiktok_channels:
        acct = str(c.get("account") or c.get("id") or "")
        disp = str(c.get("display_name") or acct)
        tag = str(c.get("brand_hashtag") or "")
        lines.append(f"  - {disp} (account={acct}, hashtag={tag}) · Story: tools/tiktok_story.py review")

    return prio, subject, "\n".join(lines) + "\n"


def default_send_cmo_letter(subject: str, body: str, *, prio: str = "normal") -> bool:
    """Deliver a system letter directly to CMO's mailbox + Paseo/mail wake (zero spoofing)."""
    from lib import mailbox
    from tools import agent_transport, mail_wake

    locks_dir = REPO_ROOT / "state" / "locks"
    role = "cmo"
    active_file = locks_dir / f"{role}-active"
    if not active_file.is_file():
        return False
    sid = active_file.read_text(encoding="utf-8", errors="ignore").strip()
    if not sid:
        return False
    mailbox.send(role, sid, body, "system", "festival-cron", kind="report", prio=prio, subject=subject)
    woke = agent_transport.paseo_wake(role, sid, "FESTIVAL-CRON", "festival_cron")
    if woke is None:
        try:
            mail_wake.wake(f"{role}-{sid}", "FESTIVAL-CRON")
        except Exception:
            pass
    return True


def mark_festival_ready(
    festival_id: str,
    *,
    card_id: str = "",
    calendar_path: Path = CALENDAR_PATH,
    ledger_path: Path = LEDGER_PATH,
) -> dict[str, Any]:
    cal = load_calendar(calendar_path)
    valid_ids = {str(f.get("id") or "").strip() for f in (cal.get("festivals") or ()) if isinstance(f, Mapping)}
    fid = str(festival_id or "").strip()
    if fid not in valid_ids:
        raise FestivalCronError(f"unknown festival id {fid!r} in {calendar_path}")
    ledger = _load_ledger(ledger_path)
    now_iso = _utc_now_iso()
    ledger["entries"][f"{fid}:ready"] = {
        "at": now_iso,
        "card_id": str(card_id or "").strip(),
    }
    _save_ledger_atomic(ledger_path, ledger)
    return {"ok": True, "festival_id": fid, "stage": "ready", "card_id": str(card_id or "").strip(), "at": now_iso}


def run_tick(
    *,
    ref_date: date | None = None,
    dry_run: bool = False,
    calendar_path: Path = CALENDAR_PATH,
    channels_path: Path = CHANNELS_PATH,
    ledger_path: Path = LEDGER_PATH,
    sender_fn: Callable[..., bool] | None = None,
) -> dict[str, Any]:
    eff_date = ref_date or today_th()
    cal = load_calendar(calendar_path)
    channels = load_channels(channels_path)
    line_groups, tiktok_channels = active_targets(channels)
    ledger = _load_ledger(ledger_path)
    due_items = compute_due_wakes(cal, ledger["entries"], eff_date)
    if not due_items:
        return {"ok": True, "date": eff_date.isoformat(), "due_count": 0, "woke": False, "items": []}

    prio, subject, body = format_wake_letter(
        due_items,
        line_groups=line_groups,
        tiktok_channels=tiktok_channels,
        ref_date=eff_date,
    )
    if dry_run:
        return {
            "ok": True,
            "date": eff_date.isoformat(),
            "due_count": len(due_items),
            "woke": False,
            "dry_run": True,
            "priority": prio,
            "subject": subject,
            "body": body,
            "items": [{"festival_id": it["festival_id"], "days_until": it["days_until"], "stages": it["stages"]} for it in due_items],
        }

    # Record ledger BEFORE sending so a timeout/crash never spam-loops wakes.
    now_iso = _utc_now_iso()
    for it in due_items:
        fid = it["festival_id"]
        for st in it["stages"]:
            ledger["entries"][f"{fid}:{st}"] = {"at": now_iso, "date_th": eff_date.isoformat()}
    _save_ledger_atomic(ledger_path, ledger)

    send = sender_fn or default_send_cmo_letter
    woke = bool(send(subject, body, prio=prio))
    return {
        "ok": True,
        "date": eff_date.isoformat(),
        "due_count": len(due_items),
        "woke": woke,
        "priority": prio,
        "subject": subject,
        "items": [{"festival_id": it["festival_id"], "days_until": it["days_until"], "stages": it["stages"]} for it in due_items],
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="festival_cron.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List festivals and active channels")
    p_list.add_argument("--json", action="store_true")

    p_due = sub.add_parser("due", help="Check due prep/D-1 wakes without writing ledger or waking")
    p_due.add_argument("--date", default=None, help="Asia/Bangkok date YYYY-MM-DD")
    p_due.add_argument("--json", action="store_true")

    p_mr = sub.add_parser("mark-ready", help="Mark a festival's CEO /run review cards raised (suppresses D-1 escalation)")
    p_mr.add_argument("--festival", required=True)
    p_mr.add_argument("--card", default="")

    p_tick = sub.add_parser("tick", help="Run scheduled wake check (0 tokens / silent when 0 due)")
    p_tick.add_argument("--date", default=None, help="Asia/Bangkok date YYYY-MM-DD")
    p_tick.add_argument("--dry-run", action="store_true")
    p_tick.add_argument("--json", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "list":
            cal = load_calendar()
            channels = load_channels()
            line_groups, tiktok_channels = active_targets(channels)
            out = {
                "year": cal.get("year"),
                "festival_count": len(cal.get("festivals") or ()),
                "festivals": cal.get("festivals") or (),
                "active_line_groups": line_groups,
                "active_tiktok_channels": tiktok_channels,
            }
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                for f in out["festivals"]:
                    print(f"{f['date']}  T{f['tier']}  D-{f['prep_lead_days']}  {f['id']}  {f['name_th']}")
                print(f"active_line_groups={len(line_groups)} active_tiktok_channels={len(tiktok_channels)}")
            return EXIT_OK

        if args.cmd == "due":
            res = run_tick(ref_date=parse_th_date(args.date), dry_run=True)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif res["due_count"]:
                print(res["body"], end="")
            return EXIT_OK

        if args.cmd == "mark-ready":
            res = mark_festival_ready(args.festival, card_id=args.card)
            print(json.dumps(res, ensure_ascii=False))
            return EXIT_OK

        if args.cmd == "tick":
            res = run_tick(ref_date=parse_th_date(args.date), dry_run=args.dry_run)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif res["due_count"]:
                print(f"WOKE={res['woke']} due={res['due_count']} prio={res.get('priority')} subject={res.get('subject')}")
            return EXIT_OK
    except FestivalCronError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
