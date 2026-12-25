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
import shlex
import subprocess
import sys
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

ROWS = """(a)=>[...document.querySelectorAll('.list-group-item-chat')].map((e,i)=>[i,(e.innerText||'').split('\\n').map(s=>s.trim()).filter(Boolean)]).filter(x=>x[1][0]===a).map(x=>x[0])"""
HEAD = "()=>document.querySelector('#content-secondary h4')?.innerText?.trim()||''"
LAST = """()=>{const b=[...document.querySelectorAll('#content-secondary .chat-body')].map(e=>[!!e.closest('.chat')?.classList.contains('chat-reverse'),(e.querySelector('.chat-item-text')?.innerText||'').trim()]);return b.length?b[b.length-1]:null}"""
ROOM_TEXT = "()=>document.querySelector('#content-secondary')?.innerText||''"
SEARCH = "#chatListSearchInput, input.chatlist-search"
COMPOSER = "textarea-ex#editor textarea, textarea:not([disabled])"
SEND = ".send-group input.btn-primary, input.btn-primary[type='submit']"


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
        if any(ord(c) < 32 and c != "\n" for c in t) or any(0x202A <= ord(c) <= 0x202E or 0x2066 <= ord(c) <= 0x2069 for c in t):
            return "a --text holds a hidden character"
    if a.channel == "openchat":
        if a.group not in OPENCHATS:
            return f"--group is one of {', '.join(OPENCHATS)}"
        if any("\n" in t for t in texts):
            return "an OpenChat --text is one line; the poster sends each line as its own bubble"
        if not a.mention.strip():
            return "--mention needs the member's name as OpenChat shows it"
    elif not a.name.strip() or not a.after.strip():
        return "--name and --after (the last message in the room now) are both needed"
    return ""


def key_of(a: argparse.Namespace) -> str:
    who = [a.group, a.mention] if a.channel == "openchat" else [a.account, a.name, a.after]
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
        room_txt = page.evaluate(ROOM_TEXT)
        if is_customer_unreachable(room_txt):
            raise Stop(f"{CUSTOMER_UNREACHABLE_REASON}: LINE shows this user cannot receive messages, nothing sent")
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
        if not last or last[1] != expect or (n and not last[0]):
            raise Stop(f"the last message in the room changed, {sent}")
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
        if not (now and now[0] and now[1] == text):
            raise Stop(f"bubble {n + 1} UNCONFIRMED, read the room, do not resend")
        expect = text
    return f"SENT {len(texts)} of {len(texts)}"


def run_oa(a: argparse.Namespace, state: Path) -> str:
    from lib.care.channels import get_channel_profile
    from tools.care_inbox import _open_or_reuse_oa_page

    pf = get_channel_profile(a.account)
    key = key_of(a)
    if (state / key).exists():
        claim(key, state)
    with _open_or_reuse_oa_page(pf, purpose="ceo_card_replies", wait_s=150) as (page, ok):
        if not ok:
            raise Stop("the LINE tab is busy or unreachable, nothing sent")
        page.goto(pf.oa_chat_url, timeout=45000)
        page.wait_for_timeout(5000)
        if pf.channel_display_name not in page.locator("body").inner_text():
            raise Stop("LINE is signed out or shows another channel, nothing sent")
        try:
            return send_oa(page, a.name, a.after, a.text, check=a.check, before_send=lambda: claim(key, state))
        finally:
            page.locator(SEARCH).first.fill("")


def openchat_job(a: argparse.Namespace, win_dir: str, md5: str, now: datetime) -> dict[str, Any]:
    return {
        "mode": "post", "group": a.group, "text_file": win_dir + "\\message.txt", "expect_md5": md5.upper(),
        "raw": True, "split_bubbles": True, "adhoc": True, "screen_guard": True, "on_game": "wait",
        "deadline": (now + timedelta(minutes=40)).isoformat(), "slot_name": "approved reply", "mention": a.mention.strip(),
        "max_attempts": 3, "retry_interval_sec": 60, "post_id": int(now.strftime("%Y%m%d%H%M")),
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


def run_openchat(a: argparse.Namespace, state: Path) -> str:
    key = key_of(a)
    if a.check:
        if (state / key).exists():
            claim(key, state)
        return "READY as far as Contabo can see; the mention is checked in LINE before anything is posted"
    d = claim(key, state)
    win = f"{WIN_REPO}\\state\\jobs\\approved-{key}"
    fwd = win.replace("\\", "/")
    task = f"ApprovedReply_{key}"
    body = "\n".join(a.text).encode()
    (d / "message.txt").write_bytes(body)
    job = openchat_job(a, win, hashlib.md5(body).hexdigest(), datetime.now(timezone.utc))
    (d / "job.json").write_text(json.dumps(job))
    _ps(f"New-Item -ItemType Directory -Force '{win}\\shots' | Out-Null\n")
    _scp(str(d / "message.txt"), str(d / "job.json"), f"winbox:{fwd}/")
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
        raise Stop("UNCONFIRMED: the post is still running on winbox, read the OpenChat, do not resend")
    try:
        _scp(f"winbox:{fwd}/result.json", str(d / "result.json"))
        res = json.loads((d / "result.json").read_text(encoding="utf-8-sig"))
    except (subprocess.SubprocessError, OSError, ValueError):
        raise Stop("UNCONFIRMED: no result from winbox, read the OpenChat, do not resend") from None
    finally:
        try:
            _ps(f"Unregister-ScheduledTask {task} -Confirm:$false\n")
        except (RuntimeError, subprocess.TimeoutExpired):
            print(f"note: scheduled task {task} is still registered on winbox")
    if not res.get("ok"):
        raise Stop(f"NOT POSTED: {res.get('error')}")
    return "POSTED with the mention"


def card_line(a: argparse.Namespace) -> str:
    if a.channel == "openchat":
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
    return f"cd {CORE} && " + " ".join(shlex.quote(w) for w in out)


def parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = p.add_subparsers(dest="verb", required=True)
    for verb in ("card", "send"):
        channels = verbs.add_parser(verb).add_subparsers(dest="channel", required=True)
        oa = channels.add_parser("oa")
        oa.add_argument("--account", required=True, choices=("mooniex", "black_liquidity", "mypasakon"))
        oa.add_argument("--name", required=True, help="the room's name exactly as LINE shows it")
        oa.add_argument("--after", required=True, help="the last message in the room now, from either side")
        oc = channels.add_parser("openchat")
        oc.add_argument("--group", required=True)
        oc.add_argument("--mention", required=True, help="the member's name exactly as OpenChat shows it")
        for q in (oa, oc):
            q.add_argument("--text", action="append", required=True, help="one bubble; repeat for more")
            q.add_argument("--check", action="store_true", help="look only, send nothing")
    return p.parse_args(argv)


def main(argv: list[str] | None = None, *, state: Path = STATE) -> int:
    a = parse(argv)
    why = problems(a)
    if why:
        print(f"REFUSED: {why}")
        return 2
    if a.verb == "card":
        print(card_line(a))
        return 0
    try:
        print(run_openchat(a, state) if a.channel == "openchat" else run_oa(a, state))
    except Stop as e:
        print(f"STOP: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
