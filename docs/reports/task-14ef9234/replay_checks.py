#!/usr/bin/env python3
"""Replay the COO's dry run (week.jsonl) through the old and the new checks. Offline, no model call, no spend.

    python3 docs/reports/task-14ef9234/replay_checks.py [--week PATH] [--base GIT_REF] [--examples-dir DIR]

"Before" is gen_week.py and check-post-text.sh as they were at --base (default e25626c1, the commit under PR #911);
"after" is this worktree. Prints counts and ratios only, never post text: the dry-run posts are model output, but the
examples folder holds approved posts and this repo is public.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from scripts.line_autopost import gen_week as new  # noqa: E402


def git_show(ref: str, path: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), "show", f"{ref}:{path}"], capture_output=True, text=True, check=True).stdout


def load_old(ref: str, tmp: Path):
    src = tmp / "gen_week_old.py"
    src.write_text(git_show(ref, "scripts/line_autopost/gen_week.py"), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("gen_week_old", src)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_week_old"] = mod
    spec.loader.exec_module(mod)
    return mod


def shell_gate(script: Path, bubbles: list[str], tmp: Path) -> int:
    f = tmp / "post.txt"
    f.write_text("\n".join(bubbles) + "\n", encoding="utf-8")
    return subprocess.run(["bash", str(script), "--no-warn", str(f)], capture_output=True, text=True).returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", default="/opt/MoonieXHQ/Work/line-autopost-2026-12-16/week.jsonl")
    ap.add_argument("--base", default="e25626c1")
    ap.add_argument("--examples-dir", default="")
    a = ap.parse_args()
    rows = [json.loads(x) for x in Path(a.week).read_text(encoding="utf-8").splitlines() if x.strip()]
    posts = [r for r in rows if r["status"] == "ok"]
    print(f"rows {len(rows)}, posts replayed {len(posts)}, base {a.base}\n")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        old = load_old(a.base, tmp)
        old_sh = tmp / "old-check.sh"
        old_sh.write_text(git_show(a.base, "scripts/check-post-text.sh"), encoding="utf-8")

        # ---- item 2: bare "แต่ " opener
        opener = [r for r in posts if any(re.match(r"แต่\s", b) for b in r["bubbles"])]
        lines = sum(1 for r in posts for b in r["bubbles"] if re.match(r"แต่\s", b))
        print("item 2  bubbles opening with 'แต่' + space:", lines, "in", len(opener), "posts")
        print("        refused before (policy_flags):", sum("pivot_space" in old.policy_flags(r["bubbles"]) for r in posts),
              "| after:", sum("pivot_space" in new.policy_flags(r["bubbles"]) for r in posts))

        # ---- item 4: the two misspellings
        for wrong in ("อย่าพึ่ง", "ทับมือ"):
            hit = [r for r in posts if any(wrong in b for b in r["bubbles"])]
            print(f"item 4  {wrong}: {sum(wrong in b for r in posts for b in r['bubbles'])} bubbles in {len(hit)} posts")
        print("        policy_flags before:", sum(any(f.startswith("misspelling") for f in old.policy_flags(r["bubbles"])) for r in posts),
              "| after:", sum(any(f.startswith("misspelling") for f in new.policy_flags(r["bubbles"])) for r in posts))
        print("        check-post-text.sh refuses before:", sum(shell_gate(old_sh, r["bubbles"], tmp) != 0 for r in posts),
              "| after:", sum(shell_gate(ROOT / "scripts" / "check-post-text.sh", r["bubbles"], tmp) != 0 for r in posts))

        # ---- item 3: repeated phrases (history = last week's approved posts, if given, then every earlier post of the run)
        seed = []
        if a.examples_dir:
            seed = new.last_week_posts(new.load_example_dir(Path(a.examples_dir)), date.fromisoformat(min(r["date"] for r in rows)))
        print(f"\nitem 3  history seed (last week's approved posts): {len(seed)}")
        said, counts, distinct = list(seed), [], set()
        for r in posts:
            ph = new.repeated_phrases(said, r["bubbles"])
            counts.append(len(ph))
            distinct.update(ph)
            said.append(r["bubbles"])
        print("        posts that would be written again (a phrase of 4+ words already used twice):", sum(1 for c in counts if c), "of", len(posts))
        print("        distinct repeated phrases found:", len(distinct), "| longest:", max((len(p) for p in distinct), default=0), "Thai characters")
        for word in ("สเปรดถ่าง", "เทรดอย่างระมัดระวังด้วยนะครับ"):
            print(f"        '{word}' appears in {sum(any(word in b for b in r['bubbles']) for r in posts)} of {len(posts)} posts")
        print("        before: no check at all")

        # ---- item 5: the two rooms, same slot
        by = {(r["date"], r["slot_id"].split("-", 2)[2]): {} for r in posts}
        for r in posts:
            by[(r["date"], r["slot_id"].split("-", 2)[2])][r["room"]] = r["bubbles"]
        pairs = [(k, v["VIP"], v["TradeTech"]) for k, v in by.items() if "VIP" in v and "TradeTech" in v]
        ratios = sorted((round(new.similarity(x, y), 3) for _, x, y in pairs), reverse=True)
        print(f"\nitem 5  same-slot pairs VIP/TradeTech: {len(pairs)}; ratios high to low: {ratios}")
        print("        over 0.85 (rejected as duplicates, before and after):", sum(r > new.DUP_THRESHOLD for r in ratios),
              "| over 0.6 (written again, after only):", sum(r > new.SIMILAR_RETRY for r in ratios))

        # ---- item 6: calendar coverage for the same request (16 to 21 Dec, run on Tue 15 Dec)
        days = [date(2026, 12, 16 + i) for i in range(6)]
        today = date(2026, 12, 15)
        feed = [{"title": "x", "country": "USD", "date": f"2026-12-{d}T08:30:00-05:00", "impact": "High"} for d in range(14, 19)]
        ev, _ = new.parse_calendar(feed)
        print(f"\nitem 6  feeds read for 16-21 Dec on 15 Dec: before ['thisweek'], after weeks {new.feed_weeks(days, today)} (0 = this, 1 = next)")
        print("        weekdays with no data when only the this-week feed (14-18 Dec) exists:", [d.isoformat() for d in new.missing_days(days, ev)],
              "(before: written silently with no events; after: the run stops, exit", new.EXIT_BAD, ")")
        ev2, _ = new.parse_calendar(feed + [{"title": "x", "country": "USD", "date": "2026-12-21T08:30:00-05:00", "impact": "High"}])
        print("        with a next-week feed that holds 21 Dec:", [d.isoformat() for d in new.missing_days(days, ev2)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
