#!/usr/bin/env python3
"""Atomically write /etc/org-flags/cmo-daily-grant.yaml from a CEO-approved red Run card.

Breaks the card_id / sha256 circularity:
  1. Render canonical YAML WITHOUT the `card_id` line (setting start_date, flow_week1_end_date,
     and end_date from CLI arguments, never hardcoded template dates).
  2. Compute canonical SHA-256 of the grant bytes WITHOUT `card_id` (`canonical_grant_sha256`).
     The CEO's red Run card text holds THAT hash.
  3. On live apply, read `RUN_CARD_ID` from env (validate format; fail if absent), verify
     `--expected-sha256` matches the rendered canonical bytes, inject `card_id: "<RUN_CARD_ID>"`,
     and write atomically as mode 0644 (root-owned when run as root).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path

DEFAULT_OUT = Path("/etc/org-flags/cmo-daily-grant.yaml")
_CARD_ID_RE = re.compile(r"^RUN-\d{8}-\d{4}-[0-9a-f]{4}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_TOP_KV_RE = re.compile(r"^(card_id|start_date|flow_week1_end_date|end_date)\s*:")


def strip_card_id_bytes(raw: bytes) -> bytes:
    """Drop top-level `card_id:` line(s) and normalize trailing newline for canonical hashing."""
    lines = raw.decode("utf-8").splitlines()
    kept = [ln for ln in lines if not re.match(r"^card_id\s*:", ln)]
    return ("\n".join(kept) + "\n").encode("utf-8")


def canonical_grant_sha256(raw: bytes) -> str:
    return hashlib.sha256(strip_card_id_bytes(raw)).hexdigest()


def _validate_date(val: str, name: str) -> str:
    s = str(val or "").strip()
    if not _DATE_RE.fullmatch(s):
        raise ValueError(f"{name} must be YYYY-MM-DD, got {val!r}")
    dt.date.fromisoformat(s)
    return s


def render_grant_without_card_id(
    template_text: str,
    *,
    start_date: str,
    flow_week1_end_date: str,
    end_date: str,
) -> bytes:
    sd = _validate_date(start_date, "start_date")
    fw = _validate_date(flow_week1_end_date, "flow_week1_end_date")
    ed = _validate_date(end_date, "end_date")
    if dt.date.fromisoformat(ed) < dt.date.fromisoformat(sd):
        raise ValueError("end_date before start_date")
    if dt.date.fromisoformat(fw) < dt.date.fromisoformat(sd):
        raise ValueError("flow_week1_end_date before start_date")

    overrides = {
        "start_date": f'start_date: "{sd}"',
        "flow_week1_end_date": f'flow_week1_end_date: "{fw}"',
        "end_date": f'end_date: "{ed}"',
    }
    seen: set[str] = set()
    out_lines: list[str] = []
    for ln in template_text.splitlines():
        m = _TOP_KV_RE.match(ln)
        if m:
            key = m.group(1)
            if key == "card_id":
                continue
            out_lines.append(overrides[key])
            seen.add(key)
        else:
            out_lines.append(ln)
    for key in ("start_date", "flow_week1_end_date", "end_date"):
        if key not in seen:
            out_lines.insert(0, overrides[key])
    return ("\n".join(out_lines) + "\n").encode("utf-8")


def write_grant(
    *,
    template_path: Path,
    start_date: str,
    flow_week1_end_date: str,
    end_date: str,
    out_path: Path = DEFAULT_OUT,
    expected_sha256: str | None = None,
    card_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, str]:
    tpl = template_path.read_text(encoding="utf-8")
    body = render_grant_without_card_id(
        tpl,
        start_date=start_date,
        flow_week1_end_date=flow_week1_end_date,
        end_date=end_date,
    )
    digest = canonical_grant_sha256(body)
    if expected_sha256 is not None:
        exp = str(expected_sha256).strip().lower()
        if not _SHA_RE.fullmatch(exp):
            raise ValueError(f"invalid --expected-sha256: {expected_sha256!r}")
        if digest != exp:
            raise ValueError(f"grant hash mismatch: computed {digest} != expected {exp}")

    if dry_run:
        return {"mode": "dry_run", "canonical_sha256": digest, "out": str(out_path)}

    cid = str(card_id if card_id is not None else os.environ.get("RUN_CARD_ID", "")).strip()
    if not _CARD_ID_RE.fullmatch(cid):
        raise ValueError(f"RUN_CARD_ID missing or invalid: {cid!r}")

    final_bytes = f'card_id: "{cid}"\n'.encode("utf-8") + body
    if canonical_grant_sha256(final_bytes) != digest:
        raise ValueError("internal error: canonical hash changed after injecting card_id")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cmo-grant-", dir=str(out_path.parent))
    try:
        os.chmod(tmp_name, 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(final_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, out_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return {"mode": "written", "card_id": cid, "canonical_sha256": digest, "out": str(out_path)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--template", type=Path, required=True)
    ap.add_argument("--start-date", required=True)
    ap.add_argument("--flow-week1-end-date", required=True)
    ap.add_argument("--end-date", required=True)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--expected-sha256", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = write_grant(
            template_path=args.template,
            start_date=args.start_date,
            flow_week1_end_date=args.flow_week1_end_date,
            end_date=args.end_date,
            out_path=args.out,
            expected_sha256=args.expected_sha256,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for k, v in res.items():
        print(f"{k}={v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
