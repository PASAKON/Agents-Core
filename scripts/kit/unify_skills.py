#!/usr/bin/env python3
"""One org skill set for Claude Code, AGY and Codex (run it through unify-skills.sh).

Source: origin/main of Agents-Core, kept in a clean sparse clone that nobody edits.
The apps read that clone through per-skill symlinks (Claude, Codex) and through
~/.gemini/config/skills.json (AGY). Only skills that exist on origin/main are touched.
Login files, settings, hooks and permission files are never opened for writing.

  check  read-only: what each app sees, and what differs from origin/main (exit 1 on drift)
  plan   read-only: what apply would change
  apply  refresh the clone and point the apps at it (safe to run again)
  undo   put the saved originals back

Env: MOONIE_KIT_DIR (default ~/.local/share/moonie-kit), MOONIE_KIT_URL (clone source),
MOONIE_KIT_SOURCE (repo check/plan read origin/main from), MOONIE_KIT_CHECKOUT (the
checkout sessions open in; default: the source repo's main worktree).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SKILL_ROOTS = (".claude/skills", ".agents/skills")
IGNORED = {".DS_Store", "__pycache__", ".venv", "node_modules"}  # local state, not skill content


class KitError(Exception):
    pass


def git(repo, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       timeout=600, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode:
        raise KitError(f"git {' '.join(args)} failed in {repo}: {r.stderr.strip()}")
    return r.stdout


class Kit:
    def __init__(self) -> None:
        self.home = Path(os.environ.get("HOME") or Path.home())
        self.dir = Path(os.environ.get("MOONIE_KIT_DIR") or self.home / ".local/share/moonie-kit")
        self.clone = self.dir / "Agents-Core"
        self.state_file = self.dir / "state.json"
        self.source = Path(os.environ.get("MOONIE_KIT_SOURCE") or Path(__file__).resolve().parents[2])
        self.agy_config = self.home / ".gemini/config/skills.json"

    # ---- what origin/main holds -------------------------------------------------
    def expected(self, repo: Path) -> dict:
        """{name: {"rel": ".claude/skills/name", "files": {path: blob sha}}} on origin/main."""
        found: dict = {}
        for line in git(repo, "ls-tree", "-r", "origin/main", "--", *SKILL_ROOTS).splitlines():
            meta, path = line.split("\t", 1)
            parts = path.split("/", 3)
            if len(parts) < 4:  # a file or symlink directly under skills/: not a skill folder
                continue
            entry = found.setdefault(parts[2], {"rel": "/".join(parts[:3]), "files": {}})
            if entry["rel"] == "/".join(parts[:3]):
                entry["files"][parts[3]] = meta.split()[2]
        return {n: e for n, e in sorted(found.items()) if "SKILL.md" in e["files"]}

    def checkout(self) -> Path:
        if os.environ.get("MOONIE_KIT_CHECKOUT"):
            return Path(os.environ["MOONIE_KIT_CHECKOUT"])
        first = git(self.source, "worktree", "list", "--porcelain").splitlines()[0]
        return Path(first.split(" ", 1)[1])

    # ---- the three apps ---------------------------------------------------------
    def installed(self, app: str) -> bool:
        dirs = {"claude": [".claude"], "codex": [".codex", ".agents"], "agy": [".gemini"]}[app]
        return any((self.home / d).is_dir() for d in dirs)

    def agy_entries(self) -> list:
        try:
            data = json.loads(self.agy_config.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except ValueError as exc:
            raise KitError(f"{self.agy_config} is not valid JSON: {exc}")
        return data.get("entries", [])

    def views(self, checkout: Path) -> list:
        """(label, app, function name -> list of folders the app would load)."""
        h = self.home

        def first(paths):
            return next(([p] for p in paths if (p / "SKILL.md").is_file()), [])

        globals_ = [Path(os.path.expanduser(e.get("path", ""))) for e in self.agy_entries()]
        globals_.insert(0, h / ".gemini/config/skills")
        return [
            ("claude, any folder", "claude", lambda n: first([h / ".claude/skills" / n])),
            ("claude, in the org repo", "claude",
             lambda n: first([h / ".claude/skills" / n, checkout / ".claude/skills" / n])),
            ("codex", "codex",
             lambda n: [p for p in (h / ".codex/skills" / n, h / ".agents/skills" / n)
                        if (p / "SKILL.md").is_file()]),
            ("agy, any folder", "agy", lambda n: first([g / n for g in globals_])),
            ("agy, in the org repo", "agy",
             lambda n: first([checkout / ".agents/skills" / n, checkout / ".claude/skills" / n]
                             + [g / n for g in globals_])),
        ]

    # ---- changes ----------------------------------------------------------------
    def state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "links": {}, "agy": None}

    def save(self, state: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def agy_wanted(self, checkout: Path) -> str | None:
        """New text for AGY's global skills.json, or None when nothing has to change."""
        if not self.installed("agy"):
            return None
        data = {}
        if self.agy_config.exists():
            self.agy_entries()  # fail early on broken JSON
            data = json.loads(self.agy_config.read_text(encoding="utf-8"))
        ours = {}
        for rel in (".agents/skills", ".claude/skills"):
            ours[rel] = str(self.clone / rel)
        entries, seen = [], set()
        for entry in data.get("entries", []):
            path = os.path.expanduser(entry.get("path", "")).rstrip("/")
            for rel, new in ours.items():
                org = path in (str(checkout / rel), new) or path.endswith("/Agents/Core/" + rel)
                if org:
                    entry = None if rel in seen else {**entry, "path": new}
                    seen.add(rel)
                    break
            if entry is not None:
                entries.append(entry)
        entries += [{"path": new} for rel, new in ours.items() if rel not in seen]
        if entries == data.get("entries"):
            return None
        return json.dumps({**data, "entries": entries}, indent=2, ensure_ascii=False) + "\n"

    def link_ops(self, skills: dict) -> list:
        """[(dest, want or None)]; None removes a link whose skill left origin/main."""
        wanted = {}
        for name, info in skills.items():
            want = str(self.clone / info["rel"])
            if self.installed("claude"):
                wanted[str(self.home / ".claude/skills" / name)] = want
            if self.installed("codex"):
                wanted[str(self.home / ".agents/skills" / name)] = want
                extra = self.home / ".codex/skills" / name
                if os.path.lexists(extra):
                    wanted[str(extra)] = want
        ops = [(d, w) for d, w in wanted.items() if not (os.path.islink(d) and os.readlink(d) == w)]
        for dest, rec in self.state()["links"].items():
            if dest not in wanted and os.path.islink(dest) and os.readlink(dest) == rec["want"]:
                ops.append((dest, None))
        return sorted(ops)

    def refresh_clone(self) -> None:
        if not self.clone.exists():
            url = os.environ.get("MOONIE_KIT_URL") or git(self.source, "remote", "get-url", "origin").strip()
            self.dir.mkdir(parents=True, exist_ok=True)
            git(self.dir, "clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout",
                "--branch", "main", url, str(self.clone))
            git(self.clone, "sparse-checkout", "set", "--cone", *SKILL_ROOTS)
            git(self.clone, "checkout", "-q", "main")
            return
        if not (self.clone / ".git").is_dir():
            raise KitError(f"{self.clone} exists but is not the kit clone")
        dirty = git(self.clone, "status", "--porcelain").strip()
        if dirty:
            raise KitError(f"the kit clone was edited by hand; move the edit to a branch first:\n{dirty}")
        git(self.clone, "fetch", "-q", "--depth", "1", "origin", "main")
        git(self.clone, "checkout", "-q", "-B", "main", "FETCH_HEAD")

    def backup_path(self, dest: str) -> Path:
        base = self.dir / "backup" / hashlib.sha1(dest.encode()).hexdigest()[:8]
        path, n = base / Path(dest).name, 1
        while os.path.lexists(path):
            path, n = base / f"{Path(dest).name}.{n}", n + 1
        path.parent.mkdir(parents=True, exist_ok=True)
        return path


def same(folder: Path, files: dict) -> bool:
    seen = set()
    for root, dirs, names in os.walk(os.path.realpath(folder)):
        dirs[:] = [d for d in dirs if d not in IGNORED]
        for name in names:
            if name in IGNORED or name.endswith(".pyc"):
                continue
            path = Path(root) / name
            rel = path.relative_to(os.path.realpath(folder)).as_posix()
            data = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
            if files.get(rel) != hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest():
                return False
            seen.add(rel)
    return seen == set(files)


def agy_budget(root: Path) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tools import agy_kit_check
    return agy_kit_check.check(root)


def cmd_check(kit: Kit, verbose: bool) -> int:
    skills, checkout, drift = kit.expected(kit.source), kit.checkout(), False
    head = git(kit.source, "rev-parse", "--short", "origin/main").strip()
    print(f"origin/main {head} (as of the last fetch): {len(skills)} org skills")
    if kit.clone.exists():
        at = git(kit.clone, "rev-parse", "--short", "HEAD").strip()
        behind = git(kit.clone, "rev-parse", "HEAD") != git(kit.source, "rev-parse", "origin/main")
        dirty = bool(git(kit.clone, "status", "--porcelain").strip())
        print(f"kit clone {kit.clone}: {at}{' EDITED BY HAND' if dirty else ''}")
        drift |= dirty or behind
        budget = agy_budget(kit.clone)
        print(f"agy list size from the clone: {budget['total']}/{budget['budget']} (tools/agy_kit_check.py)")
        drift |= budget["total"] > budget["budget"]
    else:
        print(f"kit clone {kit.clone}: not created yet")
        drift = True
    print(f"org checkout: {checkout}")
    for label, app, find in kit.views(checkout):
        if not kit.installed(app):
            print(f"{label}: app not installed")
            continue
        missing, differ = [], []
        for name, info in skills.items():
            folders = find(name)
            if not folders:
                missing.append(name)
            elif not all(same(f, info["files"]) for f in folders):
                differ.append(name)
        seen = len(skills) - len(missing)
        print(f"{label}: sees {seen}/{len(skills)}, same as origin/main {seen - len(differ)}, "
              f"differ {len(differ)}, missing {len(missing)}")
        drift |= bool(missing or differ)
        if differ:
            print("  differ: " + ", ".join(differ if verbose else differ[:8])
                  + ("" if verbose or len(differ) <= 8 else " ..."))
        if missing and verbose:
            print("  missing: " + ", ".join(missing))
    return 1 if drift else 0


def cmd_plan(kit: Kit, verbose: bool) -> int:
    skills, checkout = kit.expected(kit.source), kit.checkout()
    verb = "refresh" if kit.clone.exists() else "create"
    print(f"{verb} clean sparse clone of origin/main at {kit.clone} ({', '.join(SKILL_ROOTS)})")
    ops = kit.link_ops(skills)
    for folder in (".claude/skills", ".agents/skills", ".codex/skills"):
        here = [(d, w) for d, w in ops if Path(d).parent == kit.home / folder]
        add = [d for d, w in here if w and not os.path.lexists(d)]
        swap = [d for d, w in here if w and os.path.lexists(d)]
        gone = [d for d, w in here if w is None]
        if not here:
            continue
        print(f"~/{folder}: add {len(add)} links, repoint {len(swap)}, remove {len(gone)}")
        for d in swap:
            now = os.readlink(d) if os.path.islink(d) else "a real folder (moved to backup)"
            print(f"  repoint {Path(d).name}  (now: {now})")
        for d in add if verbose else []:
            print(f"  add {Path(d).name}")
        for d in gone:
            print(f"  remove {Path(d).name}")
        others = [p.name for p in (kit.home / folder).glob("*") if p.name not in skills]
        print(f"  left alone, not an org skill on origin/main: {len(others)}")
        for p in sorted((kit.home / folder).glob("*")):
            if p.name not in skills and p.is_symlink() and os.readlink(p).startswith(str(checkout) + "/"):
                print(f"    {p.name} still reads the org checkout (not on origin/main yet)")
    new = kit.agy_wanted(checkout)
    if new:
        print(f"rewrite {kit.agy_config}:")
        print("  now:  " + ", ".join(e.get("path", "") for e in kit.agy_entries()))
        print("  then: " + ", ".join(e.get("path", "") for e in json.loads(new)["entries"]))
    if not ops and not new:
        print("app folders: nothing to change")
    return 0


def cmd_apply(kit: Kit, verbose: bool) -> int:
    kit.refresh_clone()
    skills, checkout, state = kit.expected(kit.clone), kit.checkout(), kit.state()
    changed = 0
    for dest, want in kit.link_ops(skills):
        record = state["links"].get(dest)
        backup = None
        if os.path.islink(dest):
            original = {"kind": "link", "target": os.readlink(dest)}
        elif os.path.lexists(dest):
            backup = kit.backup_path(dest)
            original = {"kind": "moved", "backup": str(backup)}
        else:
            original = {"kind": "absent"}
        # The first original wins, so a second apply never records our own link.
        state["links"][dest] = {"orig": record["orig"] if record else original,
                                "want": want or record["want"]}
        kit.save(state)
        if backup:
            shutil.move(dest, str(backup))
        elif os.path.islink(dest):
            os.unlink(dest)
        if want:
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(want, dest)
        changed += 1
    new = kit.agy_wanted(checkout)
    if new:
        old = kit.agy_config.read_text(encoding="utf-8") if kit.agy_config.exists() else None
        state["agy"] = {"orig": state["agy"]["orig"] if state["agy"] else old, "written": new}
        kit.save(state)
        kit.agy_config.parent.mkdir(parents=True, exist_ok=True)
        kit.agy_config.write_text(new, encoding="utf-8")
        changed += 1
    kit.save(state)
    print(f"applied: {changed} change(s), {len(skills)} org skills, clone at "
          f"{git(kit.clone, 'rev-parse', '--short', 'HEAD').strip()}")
    return 0


def cmd_undo(kit: Kit, verbose: bool) -> int:
    state, kept = kit.state(), 0
    for dest, rec in list(state["links"].items()):
        ours = os.path.islink(dest) and os.readlink(dest) == rec["want"]
        if not ours and os.path.lexists(dest):
            print(f"left alone, changed since apply: {dest}")
            kept += 1
            continue
        if ours:
            os.unlink(dest)
        orig = rec["orig"]
        if orig["kind"] == "link":
            os.symlink(orig["target"], dest)
        elif orig["kind"] == "moved" and os.path.lexists(orig["backup"]):
            shutil.move(orig["backup"], dest)
        del state["links"][dest]
        kit.save(state)
    agy = state.get("agy")
    if agy:
        now = kit.agy_config.read_text(encoding="utf-8") if kit.agy_config.exists() else None
        if now != agy["written"]:
            print(f"left alone, changed since apply: {kit.agy_config} (original is in {kit.state_file})")
            kept += 1
        else:
            if agy["orig"] is None:
                kit.agy_config.unlink()
            else:
                kit.agy_config.write_text(agy["orig"], encoding="utf-8")
            state["agy"] = None
            kit.save(state)
    print(f"undo done, {kept} item(s) left alone. The clone stays at {kit.clone}.")
    return 1 if kept else 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    verbose = "-v" in args or "--verbose" in args
    args = [a for a in args if a not in ("-v", "--verbose")]
    commands = {"check": cmd_check, "plan": cmd_plan, "apply": cmd_apply, "undo": cmd_undo}
    if len(args) != 1 or args[0] not in commands:
        print("usage: unify-skills.sh check|plan|apply|undo [-v]", file=sys.stderr)
        return 2
    try:
        return commands[args[0]](Kit(), verbose)
    except (KitError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"unify-skills: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
