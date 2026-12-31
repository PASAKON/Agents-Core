"""Per-role lessons loader and validator (#186 Part C).

Reads `lessons/<role>.yaml` (at most 20 entries per role). Every entry must
carry real evidence:
    date: "YYYY-MM-DD"
    miss: "<what went wrong>"
    rule: "<what to do instead>"
    evidence: "<hub card/PR/CI id>"

This repo is public: never put customer names, handles, IDs, or quotes in
lesson files.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
LESSONS_DIR = ROOT / "lessons"
MAX_LESSONS_PER_ROLE = 20
REQUIRED_FIELDS = ("date", "miss", "rule", "evidence")
_SAFE_ROLE_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").replace('"', "'").split())


def load_lessons(role: str, lessons_dir: Path | None = None) -> list[dict[str, str]]:
    """Load and validate up to 20 lessons for `role`. Returns [] if no file exists."""
    clean_role = str(role or "").strip().lower()
    if not _SAFE_ROLE_RE.fullmatch(clean_role):
        raise ValueError(f"invalid_role_name: {role!r}")
    base = LESSONS_DIR if lessons_dir is None else Path(lessons_dir)
    path = base / f"{clean_role}.yaml"
    if path.is_symlink():
        raise ValueError(f"symlink_refused: {path.name}")
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"invalid_lessons_mapping: {path.name}")
    declared_role = str(raw.get("role") or "").strip().lower()
    if declared_role and declared_role != clean_role:
        raise ValueError(f"role_mismatch: {path.name} declares {declared_role!r}")
    entries = raw.get("entries")
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ValueError(f"invalid_entries_list: {path.name}")
    if len(entries) > MAX_LESSONS_PER_ROLE:
        raise ValueError(f"too_many_lessons: {path.name} has {len(entries)} > {MAX_LESSONS_PER_ROLE}")
    out: list[dict[str, str]] = []
    for idx, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ValueError(f"invalid_lesson_entry: {path.name}[{idx}] must be a mapping")
        rec: dict[str, str] = {}
        for field in REQUIRED_FIELDS:
            val = _clean_text(item.get(field))
            if not val:
                raise ValueError(f"missing_lesson_field: {path.name}[{idx}].{field}")
            rec[field] = val
        if not _DATE_RE.fullmatch(rec["date"]):
            raise ValueError(f"invalid_lesson_date: {path.name}[{idx}].date={rec['date']!r}")
        out.append(rec)
    return out


def format_lessons_prompt(role: str, lessons_dir: Path | None = None) -> str:
    """Format a role's lessons for injection into startup prompts (no double quotes)."""
    entries = load_lessons(role, lessons_dir=lessons_dir)
    if not entries:
        return ""
    clean_role = str(role).strip().lower()
    lines = [f"Role lessons (lessons/{clean_role}.yaml, max {MAX_LESSONS_PER_ROLE}):"]
    for item in entries:
        lines.append(
            f"- [{item['date']}] {item['rule']} "
            f"(miss: {item['miss']}; evidence: {item['evidence']})"
        )
    return "\n".join(lines)


def safe_lessons_prompt(role: str, lessons_dir: Path | None = None) -> str:
    """Non-raising wrapper for session launchers; returns '' if missing or unreadable."""
    try:
        return format_lessons_prompt(role, lessons_dir=lessons_dir)
    except (OSError, ValueError, yaml.YAMLError):
        return ""


def validate_all_lessons(lessons_dir: Path | None = None) -> dict[str, int]:
    """Validate every `lessons/*.yaml` file and return {role: entry_count}."""
    base = LESSONS_DIR if lessons_dir is None else Path(lessons_dir)
    counts: dict[str, int] = {}
    if not base.is_dir():
        return counts
    for path in sorted(base.glob("*.yaml")):
        role = path.stem
        entries = load_lessons(role, lessons_dir=base)
        counts[role] = len(entries)
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read or validate lessons/<role>.yaml (#186 Part C)")
    ap.add_argument("role", nargs="?", default="", help="Role slug (e.g. cto, project_head)")
    ap.add_argument("--lessons-dir", type=Path, default=None)
    ap.add_argument("--validate", action="store_true", help="Validate every lessons/*.yaml file")
    args = ap.parse_args(argv)
    if args.validate:
        counts = validate_all_lessons(args.lessons_dir)
        for role, cnt in counts.items():
            print(f"{role}: {cnt}/{MAX_LESSONS_PER_ROLE}")
        return 0
    if not args.role:
        ap.error("role is required unless --validate is passed")
    block = format_lessons_prompt(args.role, lessons_dir=args.lessons_dir)
    if block:
        print(block)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
