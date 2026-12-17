#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/mooniex_poster.py — Org-wide Multi-Channel TikTok Queue & Delivery Pipe (MoonieX Poster).

Shared across ALL TikTok channels (Black Liquidity, MyPasakon, Trader Uncut, ILAG, KhaoHom, etc.)
from any machine (Mac, Contabo, Winbox). Talks to the MoonieX Poster HTTP API on Contabo
(http://127.0.0.1:8095/api/v1/poster/*).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.request

CONTABO_SSH = os.environ.get("MOONIEX_CONTABO_SSH", "mooniex-contabo")
REMOTE_QUEUE_DIR = "/opt/MoonieXHQ/Work/bl-tiktok-queue"
LOCAL_API_BASE = "http://127.0.0.1:8095/api/v1/poster"


def _is_on_contabo() -> bool:
    return Path(REMOTE_QUEUE_DIR).is_dir() and Path("/etc/systemd/system/bl-flow-daemon.service").is_file()


def _stream_file_to_contabo(local_path: Path, remote_path: str) -> None:
    """Stream binary file over SSH (`-o IPQoS=none -o Compression=no`) to avoid macOS OpenSSH DSCP SFTP/SCP stalls."""
    q_remote = shlex.quote(remote_path)
    with local_path.open("rb") as fh:
        subprocess.run(
            [
                "ssh",
                "-o",
                "IPQoS=none",
                "-o",
                "Compression=no",
                "-o",
                "ConnectTimeout=12",
                CONTABO_SSH,
                f"cat > {q_remote}.part && mv -f {q_remote}.part {q_remote}",
            ],
            stdin=fh,
            check=True,
        )


def _api_call(method: str, endpoint: str, payload: dict | None = None) -> dict:
    url = f"{LOCAL_API_BASE}/{endpoint.lstrip('/')}"
    if _is_on_contabo():
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.loads(resp.read().decode("utf-8"))

    if method == "GET":
        cmd = ["ssh", "-o", "IPQoS=none", CONTABO_SSH, f"curl -sf {url}"]
        out = subprocess.check_output(cmd, text=True)
        return json.loads(out)

    body_str = json.dumps(payload or {}, ensure_ascii=False)
    py_remote = (
        "import json, sys, urllib.request, urllib.error; "
        "body = sys.stdin.buffer.read(); "
        f"req = urllib.request.Request({url!r}, data=body, headers={{'Content-Type':'application/json'}}, method={method!r}); "
        "try:\n"
        "    resp = urllib.request.urlopen(req, timeout=180)\n"
        "    sys.stdout.buffer.write(resp.read())\n"
        "except urllib.error.HTTPError as e:\n"
        "    sys.stdout.buffer.write(e.read())"
    )
    proc = subprocess.run(
        ["ssh", "-o", "IPQoS=none", CONTABO_SSH, "/opt/MoonieXHQ/Agents/Core/.venv/bin/python", "-c", py_remote],
        input=body_str.encode("utf-8"),
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Remote API error: {proc.stderr.decode('utf-8', 'replace')} {proc.stdout.decode('utf-8', 'replace')}"
        )
    return json.loads(proc.stdout.decode("utf-8"))


def _validate_description_hashtags(account: str, desc: str) -> None:
    tags = re.findall(r"#[A-Za-z0-9_\u0E00-\u0E7F]+", desc)
    if len(tags) == 0:
        raise ValueError("Description must contain 1..4 hashtags (starting with the channel brand hashtag; Slot #5 reserved for CEO).")
    if len(tags) > 4:
        raise ValueError(
            f"TikTok AI description allows max 4 hashtags (Slot #5 is reserved for CEO manual tag per CMO_Rules_TikTok_Hashtags)! Found {len(tags)}: {tags}"
        )
    brand_map = {
        "black_liquidity": "#blackliquidity",
        "mypasakon": "#mypasakon",
    }
    expected = brand_map.get(account.lower())
    if expected and tags[0].lower() != expected.lower():
        raise ValueError(f"First hashtag for @{account} MUST be {expected} (found {tags[0]}).")


def parse_poster_card_outcome(rec: dict[str, Any] | None, ended: bool) -> tuple[bool, str]:
    """Return `(is_revision, revision_note)` for a completed MoonieX Poster Review Card (`Q-...`).

    On Run Inbox (`/api/run/questions`):
      - Option 1 ("ยืนยัน — ส่งขึ้น TikTok Draft...") has 0-based `choice == 0` -> NOT a revision.
      - Option 2 ("แก้ไข / ทำใหม่") has 0-based `choice == 1` -> IS a revision.
      - Typing a comment and tapping Send without clicking Option 1 sets `choice = None` -> IS a revision!
      - Cancelled / expired cards (`status != 'answered'`) -> NOT a revision.
    """
    if not ended or not isinstance(rec, dict):
        return False, ""
    if str(rec.get("status") or "").lower() != "answered":
        return False, ""
    ans_obj = rec.get("answer") if isinstance(rec.get("answer"), dict) else {}
    choice = ans_obj.get("choice") if "choice" in ans_obj else rec.get("answer_choice")
    note = str(ans_obj.get("text") or rec.get("answer_text") or rec.get("note") or "").strip()
    if choice == 0 and not ans_obj.get("redo"):
        return False, ""
    return True, note or "(สั่งแก้ไข/ทำใหม่ โดยไม่ได้ระบุข้อความเพิ่มเติม)"


def _was_woken_recently(box_name: str, within_s: float = 25.0) -> bool:
    """Return True if Contabo's daemon already woke `box_name` within the last `within_s` seconds."""
    core_root = Path(__file__).resolve().parent.parent
    sfile = core_root / "state" / "agy-sessions" / f"{box_name}.json"
    if not sfile.is_file():
        return False
    try:
        data = json.loads(sfile.read_text(encoding="utf-8"))
        lw = str(data.get("last_wake_at") or "").strip()
        if not lw:
            return False
        dt = datetime.fromisoformat(lw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (time.time() - dt.timestamp()) <= within_s and bool(data.get("last_wake_ok"))
    except Exception:
        return False


def run_local_revision_watch(card_id: str, box_name: str, ep_clean: str) -> int:
    """Poll `card_id` up to 7 days (`poll_until_end`) and wake local AGY session on revision if Contabo didn't."""
    core_root = Path(__file__).resolve().parent.parent
    if str(core_root) not in sys.path:
        sys.path.insert(0, str(core_root))
    from lib import mailbox
    from tools import agy_card_run, ask_run

    rec, ended = ask_run.poll_until_end(card_id, interval=4.0, max_wait=604800)
    is_rev, note = parse_poster_card_outcome(rec, ended)
    if not is_rev:
        return 0

    # Give Contabo's `bl_flow_manager` 8s to deliver primary cross-host wake first so we never double-wake
    time.sleep(8.0)
    if _was_woken_recently(box_name, within_s=25.0):
        return 0

    role, _, sid = box_name.partition("-")
    if role and sid:
        mailbox.send(
            role,
            sid,
            f"[MoonieX Poster REVISION · {ep_clean}] CEO สั่งแก้ไขคลิป ({card_id}):\n{note}",
            "poster-watch",
            "revision",
        )
    agy_card_run.wake_session(
        box_name,
        card_id=card_id,
        summary=f"CEO สั่งแก้ไข {ep_clean} ({card_id}): {note}",
    )
    return 0


def cmd_submit(args: argparse.Namespace) -> int:
    account = args.account.strip().lower()
    ep_clean = re.sub(r"[^A-Za-z0-9]+", "", args.ep.strip()).upper()
    vsrc = Path(args.video).expanduser().resolve()
    csrc = Path(args.cover).expanduser().resolve()
    if not vsrc.is_file():
        raise FileNotFoundError(f"Video not found: {vsrc}")
    if not csrc.is_file():
        raise FileNotFoundError(f"Cover not found: {csrc}")

    if args.description_file:
        desc = Path(args.description_file).expanduser().read_text(encoding="utf-8").strip()
    else:
        desc = (args.description or "").strip()
    if not desc:
        raise ValueError("Provide --description or --description-file")

    _validate_description_hashtags(account, desc)

    remote_vid = f"{account}_{ep_clean}.mp4"
    remote_cov = f"{account}_{ep_clean}_cover.jpg"

    with tempfile.TemporaryDirectory() as td:
        staged_v = Path(td) / remote_vid
        if vsrc.stat().st_size > 44_000_000:
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-i", str(vsrc),
                    "-c:v", "libx264", "-crf", "21", "-maxrate", "2400k", "-bufsize", "4800k",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                    str(staged_v),
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        else:
            staged_v = vsrc

        if _is_on_contabo():
            subprocess.run(["cp", "-f", str(staged_v), f"{REMOTE_QUEUE_DIR}/{remote_vid}"], check=True)
            subprocess.run(["cp", "-f", str(csrc), f"{REMOTE_QUEUE_DIR}/{remote_cov}"], check=True)
        else:
            _stream_file_to_contabo(staged_v, f"{REMOTE_QUEUE_DIR}/{remote_vid}")
            _stream_file_to_contabo(csrc, f"{REMOTE_QUEUE_DIR}/{remote_cov}")

    date_parts = args.date.strip().split()
    short_date = " ".join(date_parts[:2]) if len(date_parts) >= 2 else args.date.strip()
    tags_line = " ".join(re.findall(r"#[A-Za-z0-9_\u0E00-\u0E7F]+", desc))
    first_line = desc.splitlines()[0].strip()
    caption = args.tiktok_caption or f"{first_line} {tags_line}".strip()

    core_root = Path(__file__).resolve().parent.parent
    if str(core_root) not in sys.path:
        sys.path.insert(0, str(core_root))
    from tools import agy_card_run  # type: ignore

    wake_host = agy_card_run.detect_host()
    wake_target = args.wake_target or agy_card_run.detect_conversation_id() or ""
    project = args.project or re.sub(r"[^A-Za-z0-9]+", "", args.channel)
    existing_sess = agy_card_run.find_session_by_conversation(wake_target) if wake_target else None
    wake_box = str((existing_sess or {}).get("box") or "")

    res = _api_call(
        "POST",
        "enqueue",
        {
            "account": account,
            "ep": ep_clean,
            "project": project,
            "channel_label": args.channel.strip(),
            "wake_target": wake_target,
            "wake_host": wake_host,
            "wake_box": wake_box,
            "date_label": args.date.strip(),
            "short_date": short_date,
            "title": args.title.strip(),
            "video_file": remote_vid,
            "cover_file": remote_cov,
            "tiktok_caption": caption,
            "description": desc,
            "tiktok_only": bool(getattr(args, "tiktok_only", False)),
        },
    )

    card_id = str(res.get("stage1_card_id") or "").strip()
    if card_id and not _is_on_contabo():
        try:
            reg = agy_card_run.register_session(
                box=wake_box or None,
                role="project_head",
                project=project,
                lane="cmo",
                conversation_id=wake_target or None,
                card_id=card_id,
            )
            box_name = str(reg.get("box") or wake_box or "")
            if box_name and not res.get("deduped"):
                log_dir = core_root / "state" / "agy-sessions"
                log_dir.mkdir(parents=True, exist_ok=True)
                log_file = log_dir / f"poster-watch-{card_id}.log"
                with log_file.open("a", encoding="utf-8") as lfh:
                    subprocess.Popen(
                        [
                            sys.executable,
                            str(Path(__file__).resolve()),
                            "watch-card",
                            "--card-id",
                            card_id,
                            "--box",
                            box_name,
                            "--ep",
                            ep_clean,
                        ],
                        stdout=lfh,
                        stderr=lfh,
                        start_new_session=True,
                    )
        except Exception as exc:
            print(f"[mooniex_poster] warning: local backup watcher setup error: {exc}", file=sys.stderr)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_watch_card(args: argparse.Namespace) -> int:
    return run_local_revision_watch(args.card_id, args.box, args.ep)


def cmd_status(_args: argparse.Namespace) -> int:
    res = _api_call("GET", "status")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_flush(args: argparse.Namespace) -> int:
    res = _api_call("POST", "flush", {"account": args.account} if args.account else {})
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_test_mail(args: argparse.Namespace) -> int:
    res = _api_call(
        "POST",
        "test-mail",
        {
            "channel_name": args.channel,
            "account": args.account,
            "ep_disp": args.ep,
            "title": args.title,
            "date_label": args.date,
        },
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    acc = args.account.strip().lower()
    remote_cmd = (
        f"bash /opt/MoonieXHQ/Agents/Core/scripts/hub/org-python.sh "
        f"/opt/MoonieXHQ/Agents/Core/tools/tiktok_post.py auth-url --account {acc}"
    )
    if _is_on_contabo():
        return subprocess.call(["bash", "-lc", remote_cmd])
    return subprocess.call(["ssh", "-o", "IPQoS=none", CONTABO_SSH, remote_cmd])


def main() -> int:
    ap = argparse.ArgumentParser(description="MoonieX Poster — Shared Multi-Channel TikTok Queue & API Client")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sub = sub.add_parser("submit", help="Stage video+cover and raise the single Review Card (1-Card Auto-Clean Flow)")
    p_sub.add_argument("--channel", required=True, help="Display name, e.g. 'Black Liquidity' or 'MyPasakon'")
    p_sub.add_argument("--account", required=True, help="TikTok token account slug, e.g. black_liquidity or mypasakon")
    p_sub.add_argument("--project", default=None, help="Run card project tag, e.g. BlackLiquidity or MYPASAKON")
    p_sub.add_argument("--ep", required=True, help="Episode code, e.g. EP.18 or EP.01")
    p_sub.add_argument("--date", required=True, help="Target date, e.g. '27 NOV 2026'")
    p_sub.add_argument("--title", required=True, help="Episode title shown in MoonieX Poster Gmail subject")
    p_sub.add_argument("--video", required=True, help="Path to master MP4 video")
    p_sub.add_argument("--cover", required=True, help="Path to cover JPG image")
    p_sub.add_argument("--description", default=None, help="Pure copy-ready description (max 4 AI #tags; Slot #5 reserved for CEO)")
    p_sub.add_argument("--description-file", default=None, help="UTF-8 file with pure copy-ready description")
    p_sub.add_argument("--tiktok-caption", default=None)
    p_sub.add_argument("--wake-target", default=None)
    p_sub.add_argument(
        "--tiktok-only",
        action="store_true",
        help="Deliver to TikTok Draft only and skip automatic YouTube/Facebook API cross-publish upon approval (e.g. TikTok Shop basket or private tutorials)",
    )
    p_sub.set_defaults(func=cmd_submit)

    p_wc = sub.add_parser("watch-card", help="Internal detached revision backup watcher")
    p_wc.add_argument("--card-id", required=True)
    p_wc.add_argument("--box", required=True)
    p_wc.add_argument("--ep", required=True)
    p_wc.set_defaults(func=cmd_watch_card)

    p_st = sub.add_parser("status", help="Show multi-channel queue status")
    p_st.set_defaults(func=cmd_status)

    p_fl = sub.add_parser("flush", help="Force immediate retry of queued TikTok slots")
    p_fl.add_argument("--account", default=None)
    p_fl.set_defaults(func=cmd_flush)

    p_tm = sub.add_parser("test-mail", help="Send a test MoonieX Poster Gmail notification")
    p_tm.add_argument("--channel", default="Black Liquidity")
    p_tm.add_argument("--account", default="black_liquidity")
    p_tm.add_argument("--ep", default="EP.14")
    p_tm.add_argument("--title", default="เทรดในห้องนอนบ้านแม่ ทุบหุ้นสหรัฐฯ หาย 36 ล้านล้าน")
    p_tm.add_argument("--date", default="24 NOV 2026")
    p_tm.set_defaults(func=cmd_test_mail)

    p_au = sub.add_parser("auth", help="Generate TikTok OAuth URL to connect a new channel account")
    p_au.add_argument("--account", required=True)
    p_au.set_defaults(func=cmd_auth)

    args = ap.parse_args()
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
