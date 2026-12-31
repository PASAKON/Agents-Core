#!/usr/bin/env python3
"""Send ONE reply the CEO approved: a LINE OA chat, or an OpenChat post that starts with a real @mention.

Every text is an argument, so the Run card he taps shows exactly what the customer will read. A reply is
attempted once: the attempt is recorded before anything is sent, and the same reply never starts twice.

    care_approved_reply.py card oa --account black_liquidity --name "Name" --after "last line in the room" --text "…"
    care_approved_reply.py card openchat --group "BLACK LIQUIDITY" --mention "Name" --text "…"

`card` only prints the command for `ask_run`. The same line with `send` instead of `card` is what the card runs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import sqlite3
import subprocess
import sys
import unicodedata
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

CORE = Path("/opt/MoonieXHQ/Agents/Core")
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

STATE = Path("/opt/MoonieXHQ/Work/MoonieXCare/approved")
MAX_BUBBLES = 6
MAX_CHARS = 1000
OPENCHATS = ("BLACK LIQUIDITY",)
WIN_REPO = r"C:\Users\passg\MoonieXHQ\Projects\MoonieX\LineAutomation"
CARD_TIMEOUTS = {"oa": 300, "openchat": 2700, "openchat-replace": 5400, "posts": 300}

ROWS = """(a)=>[...document.querySelectorAll('.list-group-item-chat')].map((e,i)=>[i,(e.innerText||'').split('\\n').map(s=>s.trim()).filter(Boolean)]).filter(x=>x[1][0]===a).map(x=>x[0])"""
HEAD = "()=>document.querySelector('#content-secondary h4')?.innerText?.trim()||''"
LAST = """()=>{const b=[...document.querySelectorAll('#content-secondary .chat-body')].map(e=>[!!e.closest('.chat')?.classList.contains('chat-reverse'),(e.querySelector('.chat-item-text')?.innerText||'').trim()]);return b.length?b[b.length-1]:null}"""
ROOM_TEXT = "()=>document.querySelector('#content-secondary')?.innerText||''"
SEARCH = "#chatListSearchInput, input.chatlist-search"
COMPOSER = "textarea-ex#editor textarea, textarea:not([disabled])"
SEND = ".send-group input.btn-primary, input.btn-primary[type='submit']"


def _same_text(want: str, seen: str) -> bool:
    """LINE draws an emoji as a picture, so the page text lacks it: compare the words, not emoji or spacing."""
    def words(t: str) -> str:
        return " ".join("".join(c for c in t if unicodedata.category(c) not in ("So", "Sk", "Cf") and c != "\ufe0f").split())
    return want == seen or (bool(words(want)) and words(want) == words(seen))


class Stop(Exception):
    """Nothing more is sent; the message says what was."""


def problems(a: argparse.Namespace) -> str:
    """Why this reply cannot go on a card ("" = it can)."""
    texts = a.text
    if not 1 <= len(texts) <= MAX_BUBBLES:
        return f"1 to {MAX_BUBBLES} --text"
    for t in texts:
        if not t.strip() or t != t.strip() or len(t) > MAX_CHARS:
            return f"each --text is 1-{MAX_CHARS} characters with no space or line break at its ends"
        if not _same_text(t, t + " "):
            return "a --text needs words; LINE does not let us confirm a bubble with only emoji"
        if any(ord(c) < 32 and c != "\n" for c in t) or any(0x202A <= ord(c) <= 0x202E or 0x2066 <= ord(c) <= 0x2069 for c in t):
            return "a --text holds a hidden character"
    if a.channel in ("openchat", "openchat-replace"):
        if a.group not in OPENCHATS:
            return f"--group is one of {', '.join(OPENCHATS)}"
        if any("\n" in t for t in texts):
            return "an OpenChat --text is one line; the poster sends each line as its own bubble"
        if not a.mention.strip():
            return "--mention needs the member's name as OpenChat shows it"
        if a.channel == "openchat-replace" and not re.fullmatch(r"[0-9a-f]{16}", a.unsend_key or ""):
            return "--unsend-key must be a 16-hex key of the earlier OpenChat post"
    elif not a.name.strip() or not a.after.strip():
        return "--name and --after (the last message in the room now) are both needed"
    return ""


def key_of(a: argparse.Namespace) -> str:
    if a.channel == "openchat-replace":
        who = [a.group, a.unsend_key, a.mention]
    elif a.channel == "openchat":
        who = [a.group, a.mention]
    else:
        who = [a.account, a.name, a.after]
    return hashlib.sha256(json.dumps([a.channel, *who, *a.text], ensure_ascii=False).encode()).hexdigest()[:16]


def claim(key: str, state: Path) -> Path:
    """Record the attempt. A second start of the same reply stops here, whatever the first one did."""
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    d = state / key
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        raise Stop("this reply was already attempted once; read the room before writing a new one") from None
    return d


def send_oa(page: Any, name: str, after: str, texts: list[str], *, check: bool, before_send: Any) -> str:
    """Drive one LINE OA room. `before_send()` runs once, right before the first click."""
    from lib.care.browser_sender import CUSTOMER_UNREACHABLE_REASON, is_customer_unreachable

    page.locator(SEARCH).first.fill(name)
    page.wait_for_timeout(2500)
    hits = page.evaluate(ROWS, name.strip())
    if len(hits) != 1:
        raise Stop(f"{len(hits)} rooms carry that name, nothing sent")
    page.locator(".list-group-item-chat").nth(hits[0]).click(timeout=8000)
    page.wait_for_timeout(3000)
    room_txt = page.evaluate(ROOM_TEXT)
    if is_customer_unreachable(room_txt):
        raise Stop(f"{CUSTOMER_UNREACHABLE_REASON}: LINE shows this user cannot receive messages, nothing sent")
    expect = after.strip()
    for n, text in enumerate(texts):
        sent = f"{n} of {len(texts)} sent"
        if page.evaluate(HEAD) != name.strip():
            raise Stop(f"another room is open, {sent}")
        last = page.evaluate(LAST)
        if not last or not _same_text(expect, last[1]) or (n and not last[0]):
            seen = f"{'ours' if last[0] else 'theirs'}: {last[1][:80]!r}" if last else "no message"
            raise Stop(f"the last message in the room changed, {sent} (the room shows {seen})")
        box = page.locator(COMPOSER).first
        if box.count() != 1 or box.input_value() != "":
            raise Stop(f"the composer is missing or holds a draft, {sent}")
        if check:
            return "READY, nothing sent"
        box.fill(text)
        page.wait_for_timeout(700)
        if box.input_value() != text or page.evaluate(HEAD) != name.strip():
            box.fill("")
            raise Stop(f"the text did not land in the composer, {sent}")
        if n == 0:
            before_send()
        page.locator(SEND).first.click(timeout=8000)
        page.wait_for_timeout(3500)
        now = page.evaluate(LAST)
        if not (now and now[0] and _same_text(text, now[1])):
            raise Stop(f"bubble {n + 1} UNCONFIRMED, read the room, do not resend")
        expect = text
    return f"SENT {len(texts)} of {len(texts)}"


def _norm_display_name(value: str) -> str:
    return " ".join(str(value or "").split()).strip().casefold()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def _find_customer_ids_for_name(conn: sqlite3.Connection, norm_name: str) -> set[str]:
    matched_cids: set[str] = set()
    lookup_specs = (
        ("care_queue", ("customer_id",), ("display_name",)),
        ("care_followups", ("customer_id",), ("display_name",)),
        ("care_outbox", ("recipient_id",), ("recipient_display_name",)),
        (
            "care_messages",
            ("customer_id", "recipient_id"),
            ("display_name", "customer_name", "recipient_display_name"),
        ),
        ("care_escalations", ("customer_id",), ("display_name", "customer_name", "recipient_display_name")),
    )
    for tbl, id_candidates, name_candidates in lookup_specs:
        cols = _table_columns(conn, tbl)
        if not cols:
            continue
        id_col = next((c for c in id_candidates if c in cols), None)
        name_col = next((c for c in name_candidates if c in cols), None)
        if not id_col or not name_col:
            continue
        for r_id, r_name in conn.execute(f"SELECT {id_col}, {name_col} FROM {tbl}").fetchall():
            if _norm_display_name(r_name) == norm_name and str(r_id or "").strip():
                matched_cids.add(str(r_id).strip())
    return matched_cids


def _persist_sent_oa_reply(
    db_path: Path | None,
    display_name: str,
    texts: list[str],
    *,
    account: str,
    claim_dir: Path | None = None,
    sent_at: str | None = None,
) -> dict[str, Any]:
    """Best-effort record SENT CEO-approved OA bubbles in `approved/<key>/sent.json` AND `care_outbox`.

    Never raises and never alters `"SENT N of N"`.
    """
    now_iso = sent_at or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    clean_texts = [str(t or "") for t in texts if str(t or "").strip()]
    saved_json = False
    inserted_outbox = False
    customer_id = ""
    if claim_dir is not None and clean_texts:
        try:
            claim_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            payload = {
                "account": str(account or ""),
                "name": str(display_name or ""),
                "texts": clean_texts,
                "sent_at": now_iso,
                "source": "care_approved_reply",
            }
            tmp = claim_dir / "sent.json.tmp"
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(claim_dir / "sent.json")
            saved_json = True
        except OSError:
            pass

    norm_name = _norm_display_name(display_name)
    if norm_name and clean_texts and db_path is not None and Path(db_path).is_file():
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(db_path), timeout=10.0)
            out_cols = _table_columns(conn, "care_outbox")
            if out_cols and {"recipient_id", "payload_json"} <= out_cols:
                matched_cids = sorted(_find_customer_ids_for_name(conn, norm_name))
                if matched_cids:
                    customer_id = matched_cids[0]
                    payload_json = json.dumps(
                        {"messages": [{"type": "text", "text": t} for t in clean_texts]},
                        ensure_ascii=False,
                    )
                    row_data: dict[str, Any] = {
                        "recipient_id": customer_id,
                        "payload_json": payload_json,
                    }
                    if "recipient_display_name" in out_cols:
                        row_data["recipient_display_name"] = display_name.strip()
                    if "status" in out_cols:
                        row_data["status"] = "sent"
                    if "sent_at" in out_cols:
                        row_data["sent_at"] = now_iso
                    if "created_at" in out_cols:
                        row_data["created_at"] = now_iso
                    if "updated_at" in out_cols:
                        row_data["updated_at"] = now_iso
                    if "source" in out_cols:
                        row_data["source"] = "care_approved_reply"
                    if "idempotency_key" in out_cols:
                        idem = hashlib.sha256(
                            f"approved:{account}:{customer_id}:{now_iso}:{payload_json}".encode("utf-8")
                        ).hexdigest()[:24]
                        row_data["idempotency_key"] = f"approved-{idem}"
                    cols_sql = ", ".join(row_data.keys())
                    marks = ", ".join("?" for _ in row_data)
                    with conn:
                        conn.execute(
                            f"INSERT INTO care_outbox ({cols_sql}) VALUES ({marks})",
                            tuple(row_data.values()),
                        )
                    inserted_outbox = True
        except Exception:  # noqa: BLE001 -- best-effort persistence must never break SENT status
            pass
        finally:
            if conn is not None:
                conn.close()
    return {"saved_json": saved_json, "inserted_outbox": inserted_outbox, "customer_id": customer_id}


def _resolve_pending_oa_escalations(db_path: Path, display_name: str) -> int:
    """Best-effort resolve pending `care_escalations` rows for `display_name` after an OA reply is SENT.

    Inspects `PRAGMA table_info` defensively so both production (`state`, `customer_id` linked via
    `care_queue`/`care_followups`/`care_outbox`/`care_messages`) and direct-name schemas work.
    Never raises and never alters `"SENT N of N"`.
    """
    norm_name = _norm_display_name(display_name)
    if not norm_name or not db_path:
        return 0
    target_db = Path(db_path)
    if not target_db.is_file():
        return 0
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(target_db), timeout=10.0)
        esc_cols = _table_columns(conn, "care_escalations")
        if not esc_cols:
            return 0
        if "state" in esc_cols:
            state_col = "state"
        elif "status" in esc_cols:
            state_col = "status"
        else:
            return 0

        matched_cids: set[str] = set()
        if "customer_id" in esc_cols:
            matched_cids = _find_customer_ids_for_name(conn, norm_name)

        direct_name_cols = [
            c for c in ("display_name", "customer_name", "recipient_display_name") if c in esc_cols
        ]
        if not direct_name_cols and not matched_cids:
            return 0

        now_iso = datetime.now(timezone.utc).isoformat()
        set_parts = [f"{state_col} = 'resolved'"]
        set_params: list[Any] = []
        for ts_col in ("resolved_at", "updated_at"):
            if ts_col in esc_cols:
                set_parts.append(f"{ts_col} = ?")
                set_params.append(now_iso)

        select_cols = ["rowid", *direct_name_cols]
        if "customer_id" in esc_cols:
            select_cols.append("customer_id")
        try:
            pending_rows = conn.execute(
                f"SELECT {', '.join(select_cols)} FROM care_escalations "
                f"WHERE LOWER(COALESCE({state_col}, '')) = 'pending'"
            ).fetchall()
            use_rowid = True
        except sqlite3.OperationalError:
            use_rowid = False
            pending_rows = []

        if use_rowid:
            target_rowids: list[int] = []
            cid_idx = select_cols.index("customer_id") if "customer_id" in esc_cols else None
            for row in pending_rows:
                hit = cid_idx is not None and str(row[cid_idx] or "").strip() in matched_cids
                if not hit:
                    for i in range(1, 1 + len(direct_name_cols)):
                        if _norm_display_name(row[i]) == norm_name:
                            hit = True
                            break
                if hit:
                    target_rowids.append(int(row[0]))
            if not target_rowids:
                return 0
            ph = ",".join("?" for _ in target_rowids)
            with conn:
                cur = conn.execute(
                    f"UPDATE care_escalations SET {', '.join(set_parts)} "
                    f"WHERE rowid IN ({ph}) AND LOWER(COALESCE({state_col}, '')) = 'pending'",
                    (*set_params, *target_rowids),
                )
                return int(cur.rowcount or 0)

        where_parts: list[str] = []
        where_params: list[Any] = []
        if "customer_id" in esc_cols and matched_cids:
            cids_sorted = sorted(matched_cids)
            ph = ",".join("?" for _ in cids_sorted)
            where_parts.append(f"customer_id IN ({ph})")
            where_params.extend(cids_sorted)
        for nc in direct_name_cols:
            raw_matches = [
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT {nc} FROM care_escalations "
                    f"WHERE LOWER(COALESCE({state_col}, '')) = 'pending'"
                ).fetchall()
                if _norm_display_name(r[0]) == norm_name
            ]
            if raw_matches:
                ph = ",".join("?" for _ in raw_matches)
                where_parts.append(f"{nc} IN ({ph})")
                where_params.extend(raw_matches)
        if not where_parts:
            return 0
        with conn:
            cur = conn.execute(
                f"UPDATE care_escalations SET {', '.join(set_parts)} "
                f"WHERE LOWER(COALESCE({state_col}, '')) = 'pending' AND ({' OR '.join(where_parts)})",
                (*set_params, *where_params),
            )
            return int(cur.rowcount or 0)
    except Exception:  # noqa: BLE001 -- best-effort cleanup must never alter SENT result
        return 0
    finally:
        if conn is not None:
            conn.close()


def run_oa(a: argparse.Namespace, state: Path) -> str:
    from lib.care.channels import get_channel_profile
    from tools.care_inbox import _goto_signed_in, _open_or_reuse_oa_page

    pf = get_channel_profile(a.account)
    key = key_of(a)
    if (state / key).exists():
        claim(key, state)
    with _open_or_reuse_oa_page(pf, purpose="ceo_card_replies", wait_s=150) as (page, ok):
        if not ok:
            raise Stop("the LINE tab is busy or unreachable, nothing sent")
        _goto_signed_in(page, pf.oa_chat_url)
        if pf.channel_display_name not in page.locator("body").inner_text():
            raise Stop("LINE is signed out or shows another channel, nothing sent")
        try:
            result = send_oa(page, a.name, a.after, a.text, check=a.check, before_send=lambda: claim(key, state))
        finally:
            page.locator(SEARCH).first.fill("")
    if not a.check and result.startswith("SENT "):
        db_path = getattr(pf, "runtime_db_path", None) or getattr(pf, "default_db_path", None)
        _persist_sent_oa_reply(
            Path(db_path) if db_path else None,
            a.name,
            list(a.text),
            account=a.account,
            claim_dir=state / key,
        )
        if db_path:
            _resolve_pending_oa_escalations(Path(db_path), a.name)
    return result


def openchat_job(a: argparse.Namespace, win_dir: str, md5: str, now: datetime) -> dict[str, Any]:
    return {
        "mode": "post", "group": a.group, "text_file": win_dir + "\\message.txt", "expect_md5": md5.upper(),
        "raw": True, "split_bubbles": True, "adhoc": True, "screen_guard": True, "on_game": "wait",
        "deadline": (now + timedelta(minutes=40)).isoformat(), "slot_name": "approved reply", "mention": a.mention.strip(),
        "max_attempts": 3, "retry_interval_sec": 60, "post_id": int(now.strftime("%Y%m%d%H%M")),
        "shot_dir": win_dir + "\\shots", "result_json": win_dir + "\\result.json", "env_file": WIN_REPO + "\\.env",
    }


def unsend_job(
    group: str,
    win_dir: str,
    md5: str,
    max_unsend: int,
    mention: str,
    now: datetime,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    return {
        "mode": "unsend", "group": group, "text_file": win_dir + "\\message.txt", "expect_md5": md5.upper(),
        "max_unsend": max_unsend, "mention": mention.strip(), "dry_run": bool(dry_run),
        "screen_guard": True, "on_game": "wait", "deadline": (now + timedelta(minutes=40)).isoformat(),
        "shot_dir": win_dir + "\\shots", "result_json": win_dir + "\\result.json", "env_file": WIN_REPO + "\\.env",
    }


def _ps(script: str) -> str:
    # winbox closes an ssh call after 60 s, so every call is short and the job runs in a scheduled task.
    r = subprocess.run(["ssh", "winbox", "powershell -NoProfile -Command -"], input=script, text=True,
                       capture_output=True, timeout=58)
    if r.returncode:
        raise RuntimeError(f"winbox call failed ({r.returncode})")
    return r.stdout


def _scp(*args: str) -> None:
    subprocess.run(["scp", "-q", *args], check=True, timeout=58, capture_output=True)


def _run_winbox_job(job: dict[str, Any], body: bytes, *, win: str, task: str, local_dir: Path) -> dict[str, Any]:
    """Upload message.txt + job.json to winbox, run post_once in a scheduled task, pull result.json."""
    fwd = win.replace("\\", "/")
    local_dir.mkdir(parents=True, exist_ok=True)
    (local_dir / "message.txt").write_bytes(body)
    (local_dir / "job.json").write_text(json.dumps(job), encoding="utf-8")
    _ps(f"New-Item -ItemType Directory -Force '{win}\\shots' | Out-Null\n")
    _scp(str(local_dir / "message.txt"), str(local_dir / "job.json"), f"winbox:{fwd}/")
    _ps(f"""$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
$a=New-ScheduledTaskAction -Execute '{WIN_REPO}\\.venv\\Scripts\\pythonw.exe' -Argument '-m agent.post_once --job-json "{win}\\job.json"' -WorkingDirectory '{WIN_REPO}'
$p=New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive
$s=New-ScheduledTaskSettingsSet -Priority 4 -ExecutionTimeLimit (New-TimeSpan -Minutes 50)
Register-ScheduledTask -TaskName {task} -Action $a -Principal $p -Settings $s -Force | Out-Null
Start-ScheduledTask {task}
""")
    ended = False
    for _ in range(80):
        time.sleep(28)
        try:
            ended = _ps(f"(Get-ScheduledTask {task}).State\n").strip() == "Ready"
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        if ended:
            break
    if not ended:
        raise Stop("UNCONFIRMED: the job is still running on winbox, read the OpenChat, do not resend")
    result_path = local_dir / "result.json"
    try:
        _scp(f"winbox:{fwd}/result.json", str(result_path))
        res = json.loads(result_path.read_text(encoding="utf-8-sig"))
    except (subprocess.SubprocessError, OSError, ValueError):
        raise Stop("UNCONFIRMED: no result from winbox, read the OpenChat, do not resend") from None
    finally:
        try:
            _ps(f"Unregister-ScheduledTask {task} -Confirm:$false\n")
        except (RuntimeError, subprocess.TimeoutExpired):
            print(f"note: scheduled task {task} is still registered on winbox")
    return res


def run_openchat(a: argparse.Namespace, state: Path) -> str:
    key = key_of(a)
    if a.check:
        try:
            exists = (state / key).exists()
        except PermissionError:
            return "READY (note: state folder is unreadable by this user; attempt record checked only on card)"
        if exists:
            claim(key, state)
        return "READY as far as Contabo can see; the mention is checked in LINE before anything is posted"
    d = claim(key, state)
    body = "\n".join(a.text).encode()
    win = f"{WIN_REPO}\\state\\jobs\\approved-{key}"
    job = openchat_job(a, win, hashlib.md5(body).hexdigest(), datetime.now(timezone.utc))
    res = _run_winbox_job(job, body, win=win, task=f"ApprovedReply_{key}", local_dir=d)
    if not res.get("ok"):
        raise Stop(f"NOT POSTED: {res.get('error')}")
    return "POSTED with the mention"


def _load_unsend_source(unsend_key: str, state: Path) -> tuple[bytes, str, str]:
    """Return (message_bytes, md5_hex, old_mention) for an earlier openchat post, verified against job.json."""
    old_dir = state / unsend_key
    msg_path = old_dir / "message.txt"
    job_path = old_dir / "job.json"
    if not msg_path.is_file() or not job_path.is_file():
        raise Stop(f"earlier post {unsend_key} missing message.txt or job.json in {state}")
    body = msg_path.read_bytes()
    actual_md5 = hashlib.md5(body).hexdigest().upper()
    old_job = json.loads(job_path.read_text(encoding="utf-8-sig"))
    expect_md5 = str(old_job.get("expect_md5") or "").strip().upper()
    if not expect_md5 or actual_md5 != expect_md5:
        raise Stop(f"earlier post {unsend_key} md5 mismatch: expected {expect_md5 or '?'}, got {actual_md5}")
    old_mention = str(old_job.get("mention") or "").strip()
    return body, actual_md5, old_mention


def run_openchat_replace(a: argparse.Namespace, state: Path) -> str:
    key = key_of(a)
    body, md5_hex, old_mention = _load_unsend_source(a.unsend_key, state)
    wanted_lines = [ln.strip() for ln in body.decode("utf-8-sig").splitlines() if ln.strip()]
    if not wanted_lines:
        raise Stop(f"earlier post {a.unsend_key} has no lines to unsend")
    now = datetime.now(timezone.utc)
    if a.check:
        win = f"{WIN_REPO}\\state\\jobs\\unsend-check-{key}"
        job = unsend_job(a.group, win, md5_hex, len(wanted_lines), old_mention, now, dry_run=True)
        res = _run_winbox_job(job, body, win=win, task=f"ApprovedUnsendChk_{key}", local_dir=state / f"check-{key}")
        if not res.get("ok"):
            raise Stop(f"UNSEND CHECK FAILED: {res.get('error')}")
        return f"READY (unsend dry_run found {res.get('found')}/{res.get('wanted')}), nothing removed or posted"
    d = claim(key, state)
    win_u = f"{WIN_REPO}\\state\\jobs\\unsend-{key}"
    u_job = unsend_job(a.group, win_u, md5_hex, len(wanted_lines), old_mention, now, dry_run=False)
    u_res = _run_winbox_job(u_job, body, win=win_u, task=f"ApprovedUnsend_{key}", local_dir=d / "unsend")
    if not u_res.get("ok") or int(u_res.get("removed") or 0) != int(u_res.get("wanted") or len(wanted_lines)):
        raise Stop(
            f"UNSEND INCOMPLETE ({u_res.get('removed', 0)}/{u_res.get('wanted', len(wanted_lines))}): "
            f"{u_res.get('error') or 'not all bubbles removed'}; nothing posted"
        )
    new_body = "\n".join(a.text).encode()
    win_p = f"{WIN_REPO}\\state\\jobs\\approved-{key}"
    p_job = openchat_job(a, win_p, hashlib.md5(new_body).hexdigest(), datetime.now(timezone.utc))
    p_res = _run_winbox_job(p_job, new_body, win=win_p, task=f"ApprovedReply_{key}", local_dir=d)
    if not p_res.get("ok"):
        raise Stop(f"UNSENT {u_res.get('removed')} but NOT POSTED: {p_res.get('error')}")
    return f"REPLACED: unsent {u_res.get('removed')} and posted {len(a.text)} with the mention"


def list_posts(state: Path) -> list[dict[str, Any]]:
    """List earlier OpenChat posts recorded in `state` (key, time, group, bubbles)."""
    try:
        entries = sorted(state.iterdir())
    except PermissionError:
        raise Stop(f"state folder {state} is unreadable by this user; run `posts` on a card") from None
    except FileNotFoundError:
        return []
    rows: list[dict[str, Any]] = []
    for d in entries:
        if not d.is_dir() or not re.fullmatch(r"[0-9a-f]{16}", d.name):
            continue
        job_path = d / "job.json"
        if not job_path.is_file():
            continue
        try:
            job = json.loads(job_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if job.get("mode") != "post":
            continue
        msg_path = d / "message.txt"
        bubbles = 0
        if msg_path.is_file():
            try:
                bubbles = len([ln for ln in msg_path.read_text(encoding="utf-8-sig").splitlines() if ln.strip()])
            except OSError:
                bubbles = 0
        ts = datetime.fromtimestamp(job_path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
        rows.append({
            "key": d.name,
            "time": ts,
            "group": str(job.get("group") or ""),
            "bubbles": bubbles,
        })
    rows.sort(key=lambda r: r["time"], reverse=True)
    return rows


def format_posts(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "no earlier OpenChat posts found"
    return "\n".join(
        f"{r['key']}  {r['time']}  {r['group']}  bubbles={r['bubbles']}"
        for r in rows
    )


def posts_card_line() -> str:
    return f"cd {CORE} && .venv/bin/python tools/care_approved_reply.py posts"


def card_line(a: argparse.Namespace) -> str:
    if a.channel == "posts":
        return posts_card_line()
    if a.channel == "openchat-replace":
        who = ["--group", a.group, "--unsend-key", a.unsend_key, "--mention", a.mention]
    elif a.channel == "openchat":
        who = ["--group", a.group, "--mention", a.mention]
    else:
        who = ["--account", a.account, "--name", a.name, "--after", a.after]
    words = [".venv/bin/python", "tools/care_approved_reply.py", "send", a.channel, *who]
    for t in a.text:
        words += ["--text", t]
    # `--name=-x` style: a value that starts with a dash must not read as a flag.
    out, i = words[:4], 4
    while i < len(words):
        out.append(f"{words[i]}={words[i + 1]}")
        i += 2
    if getattr(a, "check", False):
        out.append("--check")
    return f"cd {CORE} && " + " ".join(shlex.quote(w) for w in out)


def _fit(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_ask_run_argv(a: argparse.Namespace) -> list[str]:
    """Build the `tools/ask_run.py create` argv for `raise` without executing anything."""
    cmd = card_line(a)
    is_check = bool(getattr(a, "check", False)) or a.channel == "posts"
    risk = "amber" if is_check else "red"
    timeout_s = CARD_TIMEOUTS[a.channel]
    why = (getattr(a, "why", "") or "").strip()
    if a.channel == "posts":
        what = _fit("ดูโพสต์ OpenChat เก่า", 40)
        does = _fit("แสดง key เวลา กลุ่ม จำนวนข้อความ", 70)
        impact = _fit("ดูอย่างเดียว ไม่ส่ง", 70)
        expected = "แสดงรายการโพสต์เก่า"
    else:
        name = a.group if a.channel in ("openchat", "openchat-replace") else a.name
        n = len(a.text)
        does = _fit(f"{n} ข้อความ · อ่านเต็มในคำสั่งด้านล่าง", 70)
        if is_check:
            what = _fit(f"เช็กก่อนส่ง LINE {name}", 40)
            impact = _fit("ดูอย่างเดียว ไม่ส่ง", 70)
            expected = "พร้อมส่ง"
        else:
            what = _fit(f"ส่ง LINE ตอบ {name}", 40)
            impact = _fit(
                "สมาชิกในกลุ่มเห็นทันที" if a.channel in ("openchat", "openchat-replace") else "ลูกค้าเห็นทันที",
                70,
            )
            expected = "ส่งครบและยืนยันแล้ว"
    return [
        sys.executable,
        str(CORE / "tools" / "ask_run.py"),
        "create",
        "--host", "contabo",
        "--risk", risk,
        "--timeout", str(timeout_s),
        "--no-spend", "approved reply or read-only check; spends nothing",
        "--what", what,
        "--does", does,
        "--impact", impact,
        "--why", why,
        "--expected", expected,
        "--command", cmd,
    ]


def raise_card(a: argparse.Namespace) -> str:
    """Create one Run Inbox card via tools/ask_run.py and return the card id. Never sends."""
    argv = build_ask_run_argv(a)
    cp = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    if cp.returncode != 0:
        raise Stop(f"ask_run failed ({cp.returncode}): {(cp.stderr or cp.stdout).strip()}")
    out = (cp.stdout or "").strip()
    m = re.search(r"RUN-\d{8}-\d{4}-[0-9a-f]{4}", out)
    return m.group(0) if m else out


def parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = p.add_subparsers(dest="verb", required=True)
    verbs.add_parser("posts", help="list earlier OpenChat posts (key, time, group, bubbles)")
    for verb in ("card", "send", "raise"):
        channels = verbs.add_parser(verb).add_subparsers(dest="channel", required=True)
        oa = channels.add_parser("oa")
        oa.add_argument("--account", required=True, choices=("mooniex", "black_liquidity", "mypasakon"))
        oa.add_argument("--name", required=True, help="the room's name exactly as LINE shows it")
        oa.add_argument("--after", required=True, help="the last message in the room now, from either side")
        oc = channels.add_parser("openchat")
        oc.add_argument("--group", required=True)
        oc.add_argument("--mention", required=True, help="the member's name exactly as OpenChat shows it")
        ocr = channels.add_parser("openchat-replace")
        ocr.add_argument("--group", required=True)
        ocr.add_argument("--unsend-key", required=True, help="16-hex key of the earlier OpenChat post")
        ocr.add_argument("--mention", required=True, help="the member's name exactly as OpenChat shows it")
        for q in (oa, oc, ocr):
            q.add_argument("--text", action="append", required=True, help="one bubble; repeat for more")
            q.add_argument("--check", action="store_true", help="look only, send nothing")
            if verb == "raise":
                q.add_argument("--why", required=True, help="one-line reason shown on the card")
        if verb in ("card", "raise"):
            ps = channels.add_parser("posts")
            if verb == "raise":
                ps.add_argument("--why", required=True, help="one-line reason shown on the card")
    return p.parse_args(argv)


def main(argv: list[str] | None = None, *, state: Path = STATE) -> int:
    a = parse(argv)
    if a.verb == "posts":
        try:
            print(format_posts(list_posts(state)))
        except Stop as e:
            print(f"STOP: {e}")
            return 1
        return 0
    if a.channel != "posts":
        why = problems(a)
        if why:
            print(f"REFUSED: {why}")
            return 2
    if a.verb == "card":
        print(card_line(a))
        return 0
    if a.verb == "raise":
        why_raw = a.why or ""
        if not why_raw.strip() or "\n" in why_raw or "\r" in why_raw:
            print("REFUSED: --why must be a non-empty single line (no line break)")
            return 2
        try:
            print(raise_card(a))
        except Stop as e:
            print(f"STOP: {e}")
            return 1
        return 0
    try:
        if a.channel == "openchat-replace":
            print(run_openchat_replace(a, state))
        elif a.channel == "openchat":
            print(run_openchat(a, state))
        else:
            print(run_oa(a, state))
    except Stop as e:
        print(f"STOP: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
