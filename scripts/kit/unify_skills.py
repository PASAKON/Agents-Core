#!/usr/bin/env python3
"""One org skill set for Claude Code, AGY and Codex (run it through unify-skills.sh).

Source: origin/main of Agents-Core, kept in a clean sparse clone that nobody edits.
The apps read that clone through per-skill symlinks (Claude, Codex) and through
~/.gemini/config/skills.json (AGY). Only skills that exist on origin/main are touched.
  Claude  only links that already point at the org repo are repointed. No link is added:
          claude-home/skills.txt is the curated map ("no row = no link").
  Codex   every org skill gets a link (it has no other way to see them), except redirect
          stubs (is_redirect_stub in scripts/skill-curator.py) that are not linked yet.
Login files, settings, hooks and permission files are never opened for writing.

  check  read-only: what each app sees, and what differs from origin/main (exit 1 on drift)
  plan   read-only: what apply would change
  apply  refresh the clone and point the apps at it (safe to run again)
         Refuses (exit 2) when it would move AGY, Claude or Codex off the org checkout
         while that checkout holds skill files that were never on origin/main (any
         commit counts). It fetches the source repo first. plan lists those files with
         their sha256. apply goes on only when each one is accepted by itself:
             --accept <path>=<sha256> --reason "<why it may be lost>"
         The path is relative to the checkout, and the hash must match the file now.
         Accepting changes nothing in the checkout; it is recorded in state.json.
  undo   put the saved originals back

Env: MOONIE_KIT_DIR (default ~/.local/share/moonie-kit), MOONIE_KIT_URL (clone source),
MOONIE_KIT_SOURCE (repo check/plan read origin/main from), MOONIE_KIT_CHECKOUT (the
checkout sessions open in; default: the source repo's main worktree).

Limits:
- AGY ranks the open workspace above the global list, so a room opened in the org repo
  reads the checkout. Keep the checkout itself up to date as well (git pull).
- Nothing refreshes the clone automatically yet: run apply again after a merge. The right
  place is tools/kit_sync.py; open PR #671 changes that file, so that comes later.
- Windows needs directory junctions instead of symlinks; this script does not make them.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

SKILL_ROOTS = (".claude/skills", ".agents/skills")
IGNORED = {".DS_Store", "__pycache__", ".venv", "node_modules"}  # local state, not skill content
# A skill link into an org checkout, including the old /Users/<me>/Projects/Agents path.
ORG_LINK_RE = re.compile(r"/Agents(?:/Core)?/\.(?:claude|agents)/skills/([^/]+)/?$")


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
        self.accepts: list = []  # (path, sha256, reason) from the command line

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

    def stubs(self, repo: Path, skills: dict) -> set:
        """Skills on origin/main that are redirect stubs, as scripts/skill-curator.py defines them."""
        curator = load_curator()
        found = set()
        for name, info in skills.items():
            parts = git(repo, "cat-file", "blob", info["files"]["SKILL.md"]).split("---", 2)
            try:
                data = curator.yaml.safe_load(parts[1]) if len(parts) == 3 and not parts[0] else None
            except curator.yaml.YAMLError:
                data = None
            if isinstance(data, dict) and curator.is_redirect_stub(data):
                found.add(name)
        return found

    def local_only(self, checkout: Path, repo: Path) -> dict:
        """{skill: [files]} in the checkout whose content was never on origin/main.

        Candidates are uncommitted, untracked (not ignored) and locally committed files.
        A blob anywhere in origin/main's history (in the source repo) is not lost.
        """
        known = {line[:40] for line in git(repo, "rev-list", "--objects", "origin/main").splitlines()}
        status = git(checkout, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
                     "--", *SKILL_ROOTS)
        paths = {entry[3:] for entry in status.split("\0") if entry}
        paths |= set(git(checkout, "diff", "--name-only", "-z", "--no-renames", "origin/main...HEAD",
                         "--", *SKILL_ROOTS).split("\0"))
        found: dict = {}
        for rel in sorted(filter(None, paths)):
            path, parts = checkout / rel, rel.rstrip("/").split("/")
            if not os.path.lexists(path) or IGNORED.intersection(parts) or rel.endswith(".pyc"):
                continue
            if path.is_symlink() or path.is_file():
                if blob_sha(path) in known:
                    continue
            found.setdefault(parts[2], []).append(rel)
        return found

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

    def org_target(self, dest, checkout: Path) -> str | None:
        """The org skill folder name a link points at (checkout or clone), else None."""
        if not os.path.islink(dest):
            return None
        target = os.path.normpath(os.path.join(os.path.dirname(dest), os.readlink(dest)))
        if any(os.path.dirname(target) == str(root / rel)
               for root in (checkout, self.clone) for rel in SKILL_ROOTS):
            return os.path.basename(target)
        match = ORG_LINK_RE.search(target)
        return match.group(1) if match else None

    def claude_links(self, checkout: Path) -> dict:
        """{link name: org skill name} for the links in ~/.claude/skills that point at the org."""
        found = {p.name: self.org_target(p, checkout)
                 for p in sorted((self.home / ".claude/skills").glob("*"))}
        return {name: skill for name, skill in found.items() if skill}

    def codex_names(self, checkout: Path, skills: dict, stubs: set) -> list:
        """Skills Codex should see: all but the redirect stubs that are not linked already."""
        return [n for n in skills if n not in stubs or any(
            self.org_target(self.home / d / n, checkout) for d in (".agents/skills", ".codex/skills"))]

    def org_rel(self, path: str, checkout: Path) -> str | None:
        """Which skill root of an org checkout an AGY skills.json path names, else None."""
        path = os.path.expanduser(path).rstrip("/")
        for rel in SKILL_ROOTS:
            if (path == str(checkout / rel) or path.endswith("/Agents/Core/" + rel)
                    or os.path.realpath(path) == os.path.realpath(checkout / rel)):
                return rel
        return None

    def reads_checkout(self, skills: dict, stubs: set, checkout: Path) -> bool:
        """Would apply move a reader off the checkout? AGY's list, or a link it repoints.

        Links it leaves alone (skills not on origin/main) keep reading the checkout, so
        nothing is lost through them and they do not count.
        """
        if self.installed("agy") and any(
                self.org_rel(e.get("path", ""), checkout) for e in self.agy_entries()):
            return True
        return any(want and self.org_target(dest, checkout)
                   and not os.readlink(dest).startswith(str(self.clone) + "/")
                   for dest, want in self.link_ops(skills, stubs, checkout))

    def views(self, checkout: Path, skills: dict, stubs: set) -> list:
        """(label, app, {name: org skill}, function name -> folders the app would load)."""
        h = self.home
        every = {n: n for n in skills}
        linked = {n: s for n, s in self.claude_links(checkout).items() if s in skills}
        codex = {n: n for n in self.codex_names(checkout, skills, stubs)}

        def first(paths):
            return next(([p] for p in paths if (p / "SKILL.md").is_file()), [])

        globals_ = [Path(os.path.expanduser(e.get("path", ""))) for e in self.agy_entries()]
        globals_.insert(0, h / ".gemini/config/skills")
        return [
            ("claude, any folder", "claude", linked, lambda n: first([h / ".claude/skills" / n])),
            ("claude, in the org repo", "claude", every,
             lambda n: first([h / ".claude/skills" / n, checkout / ".claude/skills" / n])),
            ("codex", "codex", codex,
             lambda n: [p for p in (h / ".codex/skills" / n, h / ".agents/skills" / n)
                        if (p / "SKILL.md").is_file()]),
            ("agy, any folder", "agy", every, lambda n: first([g / n for g in globals_])),
            ("agy, in the org repo", "agy", every,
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
        ours = {rel: str(self.clone / rel) for rel in (".agents/skills", ".claude/skills")}
        entries, seen = [], set()
        for entry in data.get("entries", []):
            path = os.path.expanduser(entry.get("path", "")).rstrip("/")
            rel = next((r for r, new in ours.items() if path == new), None) or self.org_rel(path, checkout)
            if rel:
                entry = None if rel in seen else {**entry, "path": ours[rel]}
                seen.add(rel)
            if entry is not None:
                entries.append(entry)
        entries += [{"path": new} for rel, new in ours.items() if rel not in seen]
        if entries == data.get("entries"):
            return None
        return json.dumps({**data, "entries": entries}, indent=2, ensure_ascii=False) + "\n"

    def link_ops(self, skills: dict, stubs: set, checkout: Path) -> list:
        """[(dest, want or None)]; None removes a link whose skill left origin/main."""
        wanted = {}
        if self.installed("claude"):
            for name, skill in self.claude_links(checkout).items():
                if skill in skills:
                    wanted[str(self.home / ".claude/skills" / name)] = str(self.clone / skills[skill]["rel"])
        if self.installed("codex"):
            names = set(self.codex_names(checkout, skills, stubs))
            for name, info in skills.items():
                for folder in (".agents/skills", ".codex/skills"):
                    dest = self.home / folder / name
                    if folder == ".codex/skills" and not os.path.lexists(dest):
                        continue
                    if self.org_target(dest, checkout) or (name in names and name not in stubs):
                        wanted[str(dest)] = str(self.clone / info["rel"])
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
            if files.get(rel) != blob_sha(path):
                return False
            seen.add(rel)
    return seen == set(files)


def blob_sha(path: Path) -> str:
    data = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def file_sha256(path: Path) -> str | None:
    """sha256 of a file's bytes (a symlink: of its target text); None for anything else."""
    if path.is_symlink():
        return hashlib.sha256(os.readlink(path).encode()).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def parse_accepts(args: list) -> tuple[list, list]:
    """Take each `--accept path=sha256 --reason text` out of args: (accepts, other args)."""
    accepts, rest, i = [], [], 0
    while i < len(args):
        if args[i] != "--accept":
            if args[i] == "--reason":
                raise KitError("--reason goes directly after its --accept")
            rest.append(args[i])
            i += 1
            continue
        path, _, sha = (args[i + 1] if i + 1 < len(args) else "").rpartition("=")
        if not path or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise KitError("--accept needs <path>=<sha256>, one file each (plan prints them)")
        if args[i + 2:i + 3] != ["--reason"] or not "".join(args[i + 3:i + 4]).strip() \
                or args[i + 3].startswith("--"):
            raise KitError(f"--accept {path}: needs --reason <text> directly after it")
        if any(path == seen for seen, _, _ in accepts):
            raise KitError(f"--accept {path}: given twice")
        accepts.append((path, sha, args[i + 3].strip()))
        i += 4
    return accepts, rest


def check_accepts(accepts: list, lost: dict, checkout: Path) -> set:
    """The accepted paths. Raises before anything is touched if one of them does not hold."""
    refused = {rel for files in lost.values() for rel in files}
    for path, sha, _ in accepts:
        if path not in refused:
            raise KitError(f"--accept {path}: not a file that apply refuses on; nothing changed")
        if file_sha256(checkout / path) != sha:
            raise KitError(f"--accept {path}: the file changed since it was reviewed; nothing changed")
    return {path for path, _, _ in accepts}


def load_curator():
    """scripts/skill-curator.py by path: the one definition of a redirect stub."""
    path = Path(__file__).resolve().parents[1] / "skill-curator.py"
    spec = importlib.util.spec_from_file_location("_skill_curator", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def print_local_only(lost: dict, checkout: Path, file=None) -> None:
    print(f"skill content in {checkout} that is not on origin/main: {len(lost)} skill(s)", file=file)
    for name, files in sorted(lost.items()):
        print(f"  {name}: {len(files)} file(s)", file=file)
        for rel in files:
            sha = file_sha256(checkout / rel)
            print(f"    {shlex.quote(f'{rel}={sha}')}" if sha else f"    {rel} (not a file)", file=file)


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
    accepted = kit.state().get("accepted", {})
    print(f"files accepted with --accept: {len(accepted)}" + (f" (see {kit.state_file})" if accepted else ""))
    print(f"org checkout: {checkout}")
    stubs = kit.stubs(kit.source, skills)
    for label, app, names, find in kit.views(checkout, skills, stubs):
        if not kit.installed(app):
            print(f"{label}: app not installed")
            continue
        missing, differ = [], []
        for name, skill in names.items():
            info = skills[skill]
            folders = find(name)
            if not folders:
                missing.append(name)
            elif not all(same(f, info["files"]) for f in folders):
                differ.append(name)
        seen = len(names) - len(missing)
        print(f"{label}: sees {seen}/{len(names)}, same as origin/main {seen - len(differ)}, "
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
    stubs = kit.stubs(kit.source, skills)
    ops = kit.link_ops(skills, stubs, checkout)
    for folder in (".claude/skills", ".agents/skills", ".codex/skills"):
        here = [(d, w) for d, w in ops if Path(d).parent == kit.home / folder]
        add = [d for d, w in here if w and not os.path.lexists(d)]
        swap = [d for d, w in here if w and os.path.lexists(d)]
        gone = [d for d, w in here if w is None]
        present = sorted((kit.home / folder).glob("*"))
        if not here and not present:
            continue
        print(f"~/{folder}: add {len(add)} links, repoint {len(swap)}, remove {len(gone)}")
        for d in swap:
            now = os.readlink(d) if os.path.islink(d) else "a real folder (moved to backup)"
            print(f"  repoint {Path(d).name}  (now: {now})")
        for d in add if verbose else []:
            print(f"  add {Path(d).name}")
        for d in gone:
            print(f"  remove {Path(d).name}")
        done = {d for d, _ in here}
        others = [p for p in present if str(p) not in done
                  and not (p.is_symlink() and os.readlink(p).startswith(str(kit.clone) + "/"))]
        print(f"  left alone: {len(others)}")
        for p in others:
            if p.is_symlink() and os.readlink(p).startswith(str(checkout) + "/"):
                print(f"    {p.name} still reads the org checkout (not on origin/main yet)")
        if folder == ".claude/skills":
            print("  no link added here: claude-home/skills.txt decides which skills Claude links")
    if kit.installed("codex"):
        skipped = len(skills) - len(kit.codex_names(checkout, skills, stubs))
        print(f"codex: {skipped} redirect stub(s) not linked")
    new = kit.agy_wanted(checkout)
    if new:
        print(f"rewrite {kit.agy_config}:")
        print("  now:  " + ", ".join(e.get("path", "") for e in kit.agy_entries()))
        print("  then: " + ", ".join(e.get("path", "") for e in json.loads(new)["entries"]))
    if not ops and not new:
        print("app folders: nothing to change")
    lost = kit.local_only(checkout, kit.source) if kit.reads_checkout(skills, stubs, checkout) else {}
    if lost:
        print_local_only(lost, checkout)
        print("apply will refuse (exit 2) until each file is on origin/main, or accepted by itself with "
              '--accept <path>=<sha256> --reason "<why>"')
    return 0


def cmd_apply(kit: Kit, verbose: bool) -> int:
    checkout = kit.checkout()
    # The gate runs before anything an app reads is changed. The fetch moves only the
    # source repo's origin/main, so content merged a minute ago is not reported as lost.
    lost = {}
    before = kit.expected(kit.source)
    if kit.reads_checkout(before, kit.stubs(kit.source, before), checkout):
        git(kit.source, "fetch", "-q", "origin", "main")
        lost = kit.local_only(checkout, kit.source)
    accepted = check_accepts(kit.accepts, lost, checkout)
    remaining = {name: left for name, files in lost.items()
                 if (left := [rel for rel in files if rel not in accepted])}
    if remaining:
        print_local_only(remaining, checkout, file=sys.stderr)
        print("unify-skills: refused, nothing changed. Apps read this checkout today and would lose that "
              'content. Get it onto origin/main, or add --accept <path>=<sha256> --reason "<why>" for '
              "each file.", file=sys.stderr)
        return 2
    kit.refresh_clone()
    skills, state = kit.expected(kit.clone), kit.state()
    changed = 0
    if kit.accepts:
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        state.setdefault("accepted", {}).update(
            {path: {"sha256": sha, "reason": reason, "time": now} for path, sha, reason in kit.accepts})
        kit.save(state)  # the reason is on disk before any app is moved
    for dest, want in kit.link_ops(skills, kit.stubs(kit.clone, skills), checkout):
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
    try:
        accepts, args = parse_accepts(args)
    except KitError as exc:
        print(f"unify-skills: {exc}", file=sys.stderr)
        return 2
    commands = {"check": cmd_check, "plan": cmd_plan, "apply": cmd_apply, "undo": cmd_undo}
    if len(args) != 1 or args[0] not in commands or (accepts and args[0] != "apply"):
        print('usage: unify-skills.sh check|plan|apply [--accept <path>=<sha256> --reason "<why>"]...|undo [-v]',
              file=sys.stderr)
        return 2
    try:
        kit = Kit()
        kit.accepts = accepts
        return commands[args[0]](kit, verbose)
    except (KitError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"unify-skills: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
