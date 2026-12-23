"""A small, secret-checked digest of a session's transcript, for the session that takes over its work.

    python -m tools.session_digest --role cmo --session 1a2b3c4d
    python -m tools.session_digest --transcript <file.jsonl> --out <folder>

A C-level's transcript can be hundreds of MB; loading one whole, or running a regex over it in memory,
took 1.4 GB of RAM for two hours on 7 Nov 2026. This reads it line by line and writes:

    ceo.md      every message from the CEO, word for word, and letters that relay one
    cards.md    cards raised, and letters that name a card (the CEO's answers come by letter): the newest
    cards-older.md    the ones before those, to search rather than read
    summary.md  the last compaction summary
    recent.md   the last messages in full, tools as names only

Tool output, images and hook text are left out. A transcript can hold secret values, so the text goes
through gitleaks and a few patterns of our own, and what they find is replaced. Without gitleaks, or
when it still finds something afterwards, nothing is left behind. Neither can know a password written
in plain prose: the folder is owner-only, stays on this host, and never goes into git.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINE_MAX = 8 * 1024 * 1024     # a longer record is an image or a tool dump; it is skipped and counted
CARD_MAX = 1500                # characters kept of one card's result
RECENT = 200
CARDS_BYTES = 60_000            # how much of the cards goes into cards.md
CARD_RE = re.compile(r"\b(?:Q|QG|RUN)-\d{8}-\d{4}-[0-9a-f]{4}\b")
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CEO_RELAY = "[CEO via SomPong"   # runners/relay_mcp_server.RELAY_PREFIX, and the reminder text around it
# Typed into the pane by a script, or by the client itself: not the CEO's words.
NOT_CEO = ("<command-", "<local-command-", "<task-notification", "<cross-session-message", "<bash-",
           "Another Claude session sent", "[Request interrupted", "[New message from ", "\U0001f4ec")
OWN_PATTERNS = (
    re.compile(r"(?<=://)([^\s:/@]*:[^\s/@]+)(?=@)"),
    re.compile(r"(?i)\b(?:password|passwd|passphrase|secret|token|api[_-]?key)\b[\"']?\s*[:=]\s*[\"']?([^\s\"',;]{8,})"),
)
MASK = "[REDACTED]"


class DigestError(Exception):
    """No digest was written."""


def records(path: Path, skipped: list[int]):
    """Every JSON object of the transcript, one line in memory at a time."""
    with path.open("rb") as fh:
        while line := fh.readline(LINE_MAX):
            if not line.endswith(b"\n") and len(line) == LINE_MAX:
                skipped.append(1)
                while (rest := fh.readline(LINE_MAX)) and not rest.endswith(b"\n"):
                    pass
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and not rec.get("isSidechain"):
                yield rec


def _blocks(rec: dict) -> list[dict]:
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def _text(blocks: list[dict]) -> str:
    return "\n".join(b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str)).strip()


def _result_text(block: dict) -> str:
    content = block.get("content")
    return content if isinstance(content, str) else _text([b for b in content or [] if isinstance(b, dict)])


def _said(rec: dict) -> tuple[str, str] | None:
    """(who, text) for a record in which somebody speaks, else None."""
    kind = rec.get("type")
    if kind == "assistant":
        text = _text(_blocks(rec))
        return ("session", text) if text else None
    if kind == "attachment":
        att = rec.get("attachment") or {}
        if att.get("type") != "queued_command":
            return None
        prompt, origin, meta = att.get("prompt"), att.get("origin"), False
        text = prompt if isinstance(prompt, str) else _text([b for b in prompt or [] if isinstance(b, dict)])
    elif kind == "user":
        text, origin, meta = _text(_blocks(rec)), rec.get("origin"), rec.get("isMeta")
    else:
        return None
    text = text.strip()
    source = (origin or {}).get("kind") if isinstance(origin, dict) else None
    if not text or source == "task-notification":
        return None
    if source == "peer":
        return "other session", text
    if meta or text.startswith(NOT_CEO):
        return None
    return "CEO", text


def _mailbox(rec: dict) -> str:
    """The letters scripts/hook-inbox.py printed into the prompt, "" for any other record."""
    att = rec.get("attachment") if rec.get("type") == "attachment" else None
    if not isinstance(att, dict) or att.get("type") not in ("hook_success", "hook_additional_context"):
        return ""
    content = att.get("content") or att.get("stdout") or ""
    text = content if isinstance(content, str) else "\n".join(map(str, content))
    return text if "## Mailbox" in text else ""


def _is_letter_call(block: dict) -> bool:
    return "read_letter" in str(block.get("name")) or "tools.letters read" in str(
        (block.get("input") or {}).get("command"))


def _is_card_call(block: dict) -> bool:
    name = str(block.get("name"))
    if "ask_run" in name or "ask_ceo" in name:
        return True
    return name == "Bash" and "ask_run" in str((block.get("input") or {}).get("command"))


def collect(transcript: Path, out: Path) -> dict:
    recent: deque[str] = deque(maxlen=RECENT)
    card_calls: set[str] = set()
    seen: set[int] = set()
    letter_calls: set[str] = set()
    skipped: list[int] = []
    count = {"ceo": 0, "cards": 0}
    summary = ""
    with (out / "ceo.md").open("w", encoding="utf-8") as ceo, (out / "cards.md").open("w", encoding="utf-8") as cards:
        for rec in records(transcript, skipped):
            when = str(rec.get("timestamp") or "")[:19]
            if rec.get("isCompactSummary"):
                summary = f"[{when}]\n{_text(_blocks(rec))}\n"
                continue
            letters = _mailbox(rec)
            if rec.get("type") in ("user", "assistant"):
                names = []
                for b in _blocks(rec):
                    if b.get("type") == "tool_use":
                        names.append(str(b.get("name")))
                        if _is_card_call(b):
                            card_calls.add(str(b.get("id")))
                        if _is_letter_call(b):
                            letter_calls.add(str(b.get("id")))
                    elif b.get("type") == "tool_result" and str(b.get("tool_use_id")) in letter_calls:
                        letter_calls.discard(str(b.get("tool_use_id")))
                        letters = _result_text(b)
                    elif b.get("type") == "tool_result" and str(b.get("tool_use_id")) in card_calls:
                        card_calls.discard(str(b.get("tool_use_id")))
                        text = _result_text(b)
                        if CARD_RE.search(text):
                            cards.write(f"## {when}\n{text[:CARD_MAX]}\n\n")
                            count["cards"] += 1
                if names:
                    recent.append(f"[{when}] session used: {', '.join(names)}\n")
            if letters and hash(letters) not in seen:
                seen.add(hash(letters))
                if CEO_RELAY in letters:
                    ceo.write(f"## {when} mailbox (only the lines marked {CEO_RELAY}...] are the CEO's)\n{letters}\n\n")
                    count["ceo"] += 1
                if CARD_RE.search(letters):
                    cards.write(f"## {when} mailbox\n{letters}\n\n")
                    count["cards"] += 1
            said = _said(rec)
            if not said:
                continue
            who, text = said
            key = hash((when, text))
            if key in seen:      # a compaction writes the last messages again
                continue
            seen.add(key)
            recent.append(f"## [{when}] {who}\n{text}\n")
            if who == "CEO":
                ceo.write(f"## {when}\n{text}\n\n")
                count["ceo"] += 1
    (out / "summary.md").write_text(summary, encoding="utf-8")
    (out / "recent.md").write_text("\n".join(recent), encoding="utf-8")
    _split_cards(out)
    return {**count, "recent": len(recent), "summary": bool(summary), "skipped_long_records": len(skipped)}


def _split_cards(out: Path) -> None:
    """Keep the newest CARDS_BYTES in cards.md, cut between two entries, and move the rest away."""
    path = out / "cards.md"
    data = path.read_bytes()
    if len(data) <= CARDS_BYTES:
        return
    cut = data.find(b"\n## 20", len(data) - CARDS_BYTES) + 1 or len(data) - CARDS_BYTES
    (out / "cards-older.md").write_text(data[:cut].decode("utf-8", "ignore"), encoding="utf-8")
    path.write_text(data[cut:].decode("utf-8", "ignore"), encoding="utf-8")


def _gitleaks(folder: Path) -> list[str]:
    """The secret values gitleaks finds in the folder. Its report holds them, so it lives in a private
    temporary folder and is gone when this returns."""
    exe = shutil.which("gitleaks")
    if not exe:
        raise DigestError("gitleaks is not installed; a digest is never written unchecked")
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        r = subprocess.run([exe, "detect", "--no-git", "--no-banner", "--ignore-gitleaks-allow", "--source", str(folder),
                            "--report-format", "json", "--report-path", str(report), "--exit-code", "0"],
                           cwd=tmp, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not report.is_file():
            raise DigestError(f"gitleaks failed (exit {r.returncode})")
        found = json.loads(report.read_text(encoding="utf-8") or "[]") or []
    return [v for f in found for v in (f.get("Secret"), ) if v]


def redact(folder: Path) -> int:
    """Replace every secret found; returns how many different values. Raises when one stays."""
    values = set(_gitleaks(folder))
    for path in folder.glob("*.md"):
        text = path.read_text(encoding="utf-8")
        for pattern in OWN_PATTERNS:
            values |= {m.group(1) for m in pattern.finditer(text)} - {MASK}
    for path in folder.glob("*.md"):
        text = path.read_text(encoding="utf-8")
        for value in sorted(values, key=len, reverse=True):
            text = text.replace(value, MASK)
        path.write_text(text, encoding="utf-8")
    if set(_gitleaks(folder)) - {MASK}:
        raise DigestError("gitleaks still finds a secret after the replacement")
    return len(values)


def build(transcript: Path, out: Path) -> dict:
    """Write the digest to `out`, replacing an older one only when the new one is complete."""
    if not transcript.is_file():
        raise DigestError(f"no transcript {transcript}")
    old_umask = os.umask(0o077)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
        try:
            info = collect(transcript, work)
            info["redacted"] = redact(work)
            info["transcript"] = str(transcript)
            (work / "info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
            if out.exists():
                shutil.rmtree(out)
            os.replace(work, out)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
    finally:
        os.umask(old_umask)
    return info


def find_transcript(role: str, sid: str, locks: Path | None = None, projects: Path | None = None) -> Path:
    locks = locks or ROOT / "state" / "locks"
    projects = projects or Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    try:
        uuid = (locks / f"{role}-{sid}.uuid").read_text(encoding="utf-8").strip()
    except OSError as e:
        raise DigestError(f"no conversation id for {role}-{sid} in {locks}") from e
    if not UUID_RE.fullmatch(uuid):
        raise DigestError(f"{role}-{sid}.uuid does not hold a conversation id")
    found = sorted(projects.glob(f"*/{uuid}.jsonl"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise DigestError(f"no transcript {uuid}.jsonl under {projects}")
    return found[-1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.session_digest")
    ap.add_argument("--role")
    ap.add_argument("--session")
    ap.add_argument("--transcript", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    named = bool(a.role and a.session)
    if named and not (re.fullmatch(r"[a-z_]+", a.role) and re.fullmatch(r"[0-9a-f]{8}", a.session)):
        ap.error("--role is a role name and --session an 8-character id")
    if not named and not (a.transcript and a.out):
        ap.error("give --role and --session, or --transcript and --out")
    try:
        transcript = a.transcript or find_transcript(a.role, a.session)
        out = a.out or ROOT / "state" / "handoff" / f"{a.role}-{a.session}-digest"
        info = build(transcript, out)
    except (DigestError, OSError, subprocess.SubprocessError) as e:
        print(f"session_digest: {e}", file=sys.stderr)
        return 1
    print(f"{out}: {json.dumps({k: v for k, v in info.items() if k != 'transcript'})}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
