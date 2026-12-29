"""Session-name shapes (CEO 2026-10-14, card QG-20261014-0326-8968; 2026-10-15 ruling): the
one place that writes and reads them. Stdlib only, so tools/live_sessions.py (imported by a
hook under the system python3) can use it; lib.config re-exports the writers.

  C-level  "<ROLE> (<person emoji>: <Name>)[ — <topic>]", bare "CFO" without a persona
  PH       "PH#<id3> (<LANE>) - <Project>[ + <Project>…][ — <topic>]"   "PH#7cf (CTO) - OrgRestructure"
  worker   "<Short>·<M>#<id3> <Head>: <job>"            "Dev·S#49b Org: sparse worktrees"   (M = O/S/H)
  Watch    "Watch Runs: <N><light>"                      "Watch Runs: 2🟢"   (one per host, no id: it is resumed)

A C-level gains its configured person emoji, preserving its topic (CEO 2026-10-26).
For C-levels this supersedes the 15 Oct keep-every-part / host-only sweep rule.
Other sessions that already have a name keep it, every part (CEO 2026-10-15, who renamed two live
sessions by hand to "🌐 CTO (Kavin) — CTO Main" and "🌐 PH#7cf (CTO) - OrgRestructure": the persona
and the PH's lane stay). Outside C-levels the sweep only adds the host emoji. The compact
shape of the 15 Oct plan (state/handoff/2026-10-15/plan-names-watch-macoff.md §N: the phone app cuts
a name from the END, so what says who it is comes first, in NAME_BODY_MAX characters) is for the
kinds that had no older name: Watch, and workers, whose old shape was "<Short>#<id3> - <Head>: <job>".
Only those new names are cut to NAME_BODY_MAX, the "…" of a cut included; an existing name is never.
The readers take the old shapes, the compact ones and the C-level / PH shapes above; so do the
checks in rule_problem.

Each starts with the emoji of the host the session runs on (CEO 2026-10-14, relayed by COO
SomPong): "🌐 CTO (Kavin)". HOST_EMOJI holds them; the host comes from lib.config.self_host()
(or the worker's host), never a guess, and an unknown host gets none. A worker started on
Windows gets none either, writes "." for "·" and "..." for "…": its name crosses cmd.exe
(tools/delegate.py) and node_dispatch's ASCII-only pattern. Readers strip_host() first.

<id3> is the first 3 hex of the 8-hex id, for the eye only: 4096 values can
collide, so the full id stays in the hub, the tmux name and the session UUID, and
live-sessions prints host + full id when two rows share a name. The tmux session names
(cto-<id>, project_head-<id>, wd-<id>, sompong) are NOT display names and never change.
"""
from __future__ import annotations

import re

WORKER_SHORT = {
    "developer": "Dev", "tester": "Test", "web_designer": "Web",
    "browser_operator": "Browser", "video_editor": "Edit", "devops_engineer": "Ops",
    "security_engineer": "Sec", "data_analyst": "Data", "researcher": "Res",
    "prompt_engineer": "Prompt", "ads_manager": "Ads", "content_strategist": "Content",
    "script_writer": "Script", "probe": "Probe", "care": "Care",
    "project_manager": "PM", "capture_operator": "Capture",
}
SHORT_TO_ROLE = {v: k for k, v in WORKER_SHORT.items()}
# CEO ruling 2026-12-29 (ORG-283133 §4f): full English 1-2 word capitalized role names
# for worker tabs ("DevOps" kept; never Dev/Edit/Ops/PM or a model letter).
WORKER_FULL_ROLE = {
    "developer": "Developer",
    "tester": "Tester",
    "web_designer": "Web Designer",
    "browser_operator": "Browser Operator",
    "video_editor": "Video Editor",
    "devops_engineer": "DevOps Engineer",
    "security_engineer": "Security Engineer",
    "data_analyst": "Data Analyst",
    "researcher": "Researcher",
    "prompt_engineer": "Prompt Engineer",
    "ads_manager": "Ads Manager",
    "content_strategist": "Content Strategist",
    "script_writer": "Script Writer",
    "probe": "Probe",
    "care": "Customer Care",
    "project_manager": "Project Manager",
    "capture_operator": "Capture Operator",
}
FULL_ROLE_TO_ROLE = {v: k for k, v in WORKER_FULL_ROLE.items()}
POSITION_TO_WORKER_ROLE = {
    "Dev": "developer",
    "Editor": "video_editor",
    "Researcher": "researcher",
    "Support": "developer",
    "Ops": "devops_engineer",
}
WORKER_JOB_MAX = 40       # callers cut a free-text title this far before windows_safe(); fit() does the rest
NAME_BODY_MAX = 32        # legacy compact worker / Watch cap, after the host emoji; the "…" of a cut counts
WINDOWS_NAME_MAX = 120    # matches node_dispatch._PS_SESSION_NAME_RE {1,120}
HEAD_MAX = 10
# The "<Head>" of a worker's name: a Project Head's project, shortened (CEO 2026-10-15).
# lib.config.head_short() reads `short:` in config/projects.yaml first.
HEAD_SHORT = {"OrgRestructure": "Org", "SpendGuard": "Spend", "BlackLiquidity": "BlackLiq",
              "MimiPage": "Mimi"}
# Position shown in a Project Head's room name (CEO 2026-12-25, O-20261225-1441-8411).
# Projects without an entry keep "PH".
PH_POSITIONS = {
    "BlackLiquidity": "Editor",
    "MyPasakon": "Editor",
    "CtoTools": "Dev",
    "CtoDesk": "Support",
}
PH_POSITION_WORDS = ("PH", "Editor", "Dev", "Researcher", "Support", "Ops")
_PH_POS_ALT = "|".join(w for w in PH_POSITION_WORDS if w != "PH")
LIGHTS = ("\U0001F7E2", "\U0001F7E1", "\U0001F534", "⚪")   # Watch: 🟢 running, 🟡 quiet, 🔴 failed or dead, ⚪ idle
HOST_EMOJI = {"mac": "\U0001F4BB", "contabo": "\U0001F310", "winbox": "\U0001F5A5️"}
# one leading host emoji, with or without U+FE0F, and the spaces after it; a state
# glyph in front ("⏸ 🌐 CTO …", session-rename.sh's prefix) is kept
_HOST_EMOJI_RE = re.compile(r"^([^\w\U0001F4BB\U0001F310\U0001F5A5]*?)"
                            r"(?:\U0001F4BB|\U0001F310|\U0001F5A5)️? *")
# A worker name that goes to winbox crosses cmd.exe and PowerShell (tools/delegate.py,
# tools/node_dispatch.py): keep only these characters of the free text in it.
_WINDOWS_UNSAFE_RE = re.compile(r"[^A-Za-z0-9 ._-]")


def windows_safe(text: str, limit: int | None = None) -> str:
    """`text` with every character outside [A-Za-z0-9 ._-] removed, cut to `limit`."""
    out = _WINDOWS_UNSAFE_RE.sub("", text or "")
    return (out[:limit] if limit else out).strip()


# --- the shapes, as patterns: every reader takes the old, the compact and the ruling ones ---
# PH: "PH#7cf (CTO) - OrgRestructure[ — topic]" (group "lane"), or compact "PH#7cf OrgRestructure".
PH_NAME_RE = re.compile(
    r"^[\W_]*PH#(?P<id3>[0-9a-f]{3}) "
    r"(?:\((?P<lane>[A-Z]{3})\)(?: - (?P<proj>.*?))?(?: — (?P<otopic>.*))?|(?P<text>(?!\()\S.*))$")
# Position form (CEO 2026-12-25): "Editor#1ec (CMO) - BlackLiquidity[ — topic]".
# Requires "(<LANE>)" so "Dev#49b Org: job" and "Ops#49b ..." still parse as workers.
PH_POS_NAME_RE = re.compile(
    rf"^[\W_]*(?P<pos>{_PH_POS_ALT})#(?P<id3>[0-9a-f]{{3}}) "
    r"\((?P<lane>[A-Z]{3})\)(?: - (?P<proj>.*?))?(?: — (?P<otopic>.*))?$")


def match_ph_name(body: str):
    """Match either the legacy PH#... form or the position <Position>#... (<LANE>) form."""
    return PH_NAME_RE.match(body) or PH_POS_NAME_RE.match(body)


def ph_position(projects) -> str:
    """Return the configured position for `projects`, or "PH" when none/mixed."""
    if isinstance(projects, str):
        items = [projects]
    else:
        items = list(projects or [])
    clean = [str(x).strip() for x in items if str(x).strip()]
    if not clean:
        return "PH"
    lower = {k.casefold(): v for k, v in PH_POSITIONS.items()}
    found = {PH_POSITIONS.get(p) or lower.get(p.casefold()) for p in clean}
    if len(found) == 1:
        pos = next(iter(found))
        if pos:
            return pos
    return "PH"
# New CEO 2026-12-29 worker title shape (ORG-283133 §4f):
#   "{Full Role}#{id3} ({CXO}) - {Work Name}"
#   "Project Manager #{id3} ({CXO}) - {Work Name}"   (space before '#' for PM only)
_NON_PM_ROLES_ALT = "|".join(
    re.escape(v) for k, v in sorted(WORKER_FULL_ROLE.items(), key=lambda kv: len(kv[1]), reverse=True)
    if k != "project_manager"
)
WORKER_TITLE_RE = re.compile(
    rf"^[\W_]*(?:(?P<pm_role>Project Manager) #|(?P<full_role>{_NON_PM_ROLES_ALT})#)"
    r"(?P<id3>[0-9a-f]{3})(?: \((?P<lane>C[A-Z]O|COS)\))?(?: - (?P<work>.*))?$"
)
PM_LEGACY_RE = re.compile(r"^[\W_]*PM \((?:[^\w\s():]+: )?Project Manager\)$")
# Legacy worker shapes: compact "Dev·S#49b Org: job" / "Dev.S#49b …" / "Dev#49b Org: job";
# old "Dev#49b - Org: job" (no model letter, the rest starts "- ").
WORKER_NAME_RE = re.compile(
    r"^[\W_]*(?P<short>[A-Z][A-Za-z]{1,9})(?:(?P<sep>[·.])(?P<model>[OSH]))?"
    r"#(?P<id3>[0-9a-f]{3})(?: (?P<rest>.*))?$")
# C-level: "CTO (Kavin) — topic" / "CFO" (no id, no topic group), or compact "CTO#c34 Main" / "COO SomPong".
_C_LEVEL_BODY_RE = re.compile(
    r"^(?P<role>C[A-Z]O|COS)(?:(?: \((?:(?P<person_emoji>[^\w\s():]+): )?(?P<persona>[A-Za-z]{2,32})\))?(?P<otopic> — .*)?"
    r"|(?:#(?P<id3>[0-9a-f]{3}))? (?P<topic>(?!\()\S.*))$")
# the first long form: "MAC CTO #671f688f (topic)", "CONTABO COO (SomPong) #a7eb4963" (same shape as
# tools/live_sessions._NAME_RE, plus the "( )" topic after the id)
_MACHINE_LONG_RE = re.compile(
    r"^[\W_]*(?:CONTABO|MAC|WINDOWS|WINBOX)\s+(?P<role>[A-Za-z][A-Za-z ]*?)"
    r"(?:\s+\((?:(?P<person_emoji>[^\w\s():]+): )?[A-Za-z]{2,32}\))?\s+#(?P<id>[0-9a-f]{6,12})\b(?:\s*\((?P<topic>.*)\))?")
# "Watch Runs: 2🟢" (one pinned session per host, 4 Nov); the old "Watch#a1b Runs: 2🟢" is still read
_WATCH_RE = re.compile(r"^Watch(?:#(?P<id3>[0-9a-f]{3}) \S| Runs: \S)")
_NO_ID_ROLES = ("COO", "COS")    # SomPong has no org sid; COS is the display name for internal role coo
_DOT = "·"           # the "·" between a worker's short word and its model letter


# --- host emoji -----------------------------------------------------------------------

def host_prefix(host: str | None) -> str:
    """"<emoji> " for a known host key, else ""."""
    emoji = HOST_EMOJI.get(host or "")
    return f"{emoji} " if emoji else ""


def strip_host(name: str) -> str:
    """`name` without its one leading host emoji (U+FE0F optional) and the space."""
    return _HOST_EMOJI_RE.sub(r"\1", name or "", count=1)


def with_host(host: str | None, name: str) -> str:
    """`name` with `host`'s emoji in front, replacing any host emoji it had."""
    return host_prefix(host) + strip_host(name)


def short_id(sid: str) -> str:
    """The 3-hex id a name shows: "task-afe57b21" or "afe57b21" -> "afe"."""
    sid = sid[len("task-"):] if sid.startswith("task-") else sid
    return sid[:3]


# --- the writers ----------------------------------------------------------------------

def fit(body: str, ascii_only: bool = False) -> str:
    """`body` cut to NAME_BODY_MAX characters, the mark of the cut included ("…", or "..."
    where the name must stay ASCII). Cutting what already fits changes nothing."""
    body = (body or "").strip()
    if len(body) <= NAME_BODY_MAX:
        return body
    mark = "..." if ascii_only else "…"
    return body[:NAME_BODY_MAX - len(mark)].rstrip() + mark


def model_letter(model: str | None) -> str:
    """O, S or H for an Opus, Sonnet or Haiku model id (or the letter itself); "" for any other."""
    m = str(model or "").strip().lower()
    if m in ("o", "s", "h"):
        return m.upper()
    for word, letter in (("opus", "O"), ("sonnet", "S"), ("haiku", "H")):
        if word in m:
            return letter
    return ""


def head_short(project: str | None) -> str:
    """A Project Head's project as a worker's "<Head>": HEAD_SHORT's word, else the first
    HEAD_MAX characters. Shortening a short head changes nothing."""
    p = (project or "").strip()
    return HEAD_SHORT.get(p) or p[:HEAD_MAX]


def clevel_name(role: str, persona: str = "", host: str | None = None) -> str:
    """"<host emoji> <ROLE> (<person emoji>: <Name>)", bare ROLE without a persona. session-rename.sh
    appends " — <topic>" later. Never cut: it is the one name a C-level has.
    Internal role "coo" renders as "COS" (CEO 2026-12-26, Q-20261226-1513-4331)."""
    from lib.config import persona_emoji_for
    r_low = "coo" if role.lower() == "cos" else role.lower()
    r_disp = "COS" if r_low == "coo" else role.upper()
    emoji = persona_emoji_for(r_low) if persona else ""
    label = f"{emoji}: {persona}" if emoji else persona
    return host_prefix(host) + r_disp + (f" ({label})" if persona else "")


def clevel_identity(name: str) -> tuple[str, str] | None:
    """Role and persona independent of display emoji and topic; not authentication.
    Normalizes display role "COS" to canonical role "coo"."""
    m = re.fullmatch(_C_LEVEL_BODY_RE.pattern, split_name(name)[2], re.IGNORECASE)
    if m and m.group("persona") and m.group("role").upper() != "CEO":
        r = m.group("role").lower()
        return ("coo" if r == "cos" else r), m.group("persona").casefold()
    return None


def upgrade_clevel(name: str, host: str) -> str:
    """Upgrade only a persona-form C-level, preserving state and topic verbatim."""
    lead, _, body = split_name(name)
    m = _C_LEVEL_BODY_RE.fullmatch(body)
    if m and m.group("persona"):
        return lead + clevel_name(m.group("role"), m.group("persona"), host) + (m.group("otopic") or "")
    return lead + with_host(host, body)


def ph_session_name(sid: str, lane: str, projects, host: str | None = None,
                    position: str | None = None) -> str:
    """"<emoji> <Position>#<id3> (<LANE>) - <Project> + <Project>"; one project is the usual
    case, position comes from `position` or PH_POSITIONS (else "PH"), and no `host` (or an
    unknown one) gives no emoji."""
    if isinstance(projects, str):
        projects = [projects]
    clean = [p for p in (str(x).strip() for x in (projects or [])) if p]
    names = " + ".join(clean)
    pos = (position or "").strip() or ph_position(clean)
    return host_prefix(host) + f"{pos}#{short_id(sid)} ({lane.upper()}){' - ' + names if names else ''}"


def cxo_display(lane: str | None) -> str:
    """Display label for a sponsoring CXO lane ('coo'/'cos' -> 'COS', any c[a-z]o -> upper, else '')."""
    raw = str(lane or "").strip().lower()
    if raw in ("coo", "cos"):
        return "COS"
    if re.fullmatch(r"c[a-z]o", raw):
        return raw.upper()
    return ""


def _resolve_role_key(role_or_short: str) -> str:
    raw = str(role_or_short or "").strip()
    if raw in WORKER_FULL_ROLE:
        return raw
    if raw in SHORT_TO_ROLE:
        return SHORT_TO_ROLE[raw]
    if raw in FULL_ROLE_TO_ROLE:
        return FULL_ROLE_TO_ROLE[raw]
    return raw.lower().replace(" ", "_")


def full_role_name(role_or_short: str) -> str:
    """Canonical 1-2 word capitalized full English role name (keeps 'DevOps')."""
    key = _resolve_role_key(role_or_short)
    if key in WORKER_FULL_ROLE:
        return WORKER_FULL_ROLE[key]
    words = re.sub(r"[_-]+", " ", str(role_or_short or "")).split()
    out = ["DevOps" if w.lower() == "devops" else w.capitalize() for w in words[:2]]
    return " ".join(out) or "Worker"


def worker_role_for_position(position: str | None) -> str:
    """Map a drawer-tab position word (PH_POSITIONS value) to a worker role key."""
    return POSITION_TO_WORKER_ROLE.get((position or "").strip(), "developer")


def worker_name(
    role: str,
    task_id: str,
    lane: str = "",
    work_name: str = "",
    *,
    host: str | None = None,
    windows: bool = False,
    max_body: int | None = None,
) -> str:
    """Build the CEO 2026-12-29 worker display name (ORG-283133 §4f):

      "{Full Role}#{id3} ({CXO}) - {Work Name}"
      "Project Manager #{id3} ({CXO}) - {Work Name}"   (space before '#' for project_manager)

    - Never emits short role words (Dev, Edit, Ops, PM) or model letters.
    - Stored lane key 'coo' renders as 'COS'.
    - When `max_body` (or WINDOWS_NAME_MAX when `windows=True`) is hit, only the visible
      work name is cut; role, id3, and lane are never cut.
    - `windows=True` omits host emoji, applies windows_safe() to work_name, and cuts with "...".
    """
    role_key = _resolve_role_key(role)
    full_role = full_role_name(role_key)
    sep = " #" if role_key == "project_manager" else "#"
    id3 = short_id(task_id).lower()
    cxo = cxo_display(lane)
    head = f"{full_role}{sep}{id3}" + (f" ({cxo})" if cxo else "")

    clean_work = " ".join(str(work_name or "").split())
    if windows:
        clean_work = windows_safe(clean_work)
    mark = "..." if windows else "…"
    limit = WINDOWS_NAME_MAX if (windows and max_body is None) else max_body

    if clean_work:
        sep_work = " - "
        if limit is not None and len(head) + len(sep_work) + len(clean_work) > limit:
            budget = limit - len(head) - len(sep_work)
            if budget > len(mark):
                clean_work = clean_work[:budget - len(mark)].rstrip() + mark
            else:
                clean_work = ""
        body = f"{head}{sep_work}{clean_work}" if clean_work else head
    else:
        body = head

    return body if windows else host_prefix(host) + body


def watch_name(n: int, light: str, host: str | None = None) -> str:
    """"<emoji> Watch Runs: <N><light>"; `light` is one of LIGHTS. No id: the host has one
    Watch session, resumed rather than re-created (CEO 3 Nov), so the name stays the same."""
    return host_prefix(host) + fit(f"Watch Runs: {n}{light}")


# --- the readers ----------------------------------------------------------------------

# A state glyph from session-rename.sh's --prefix ("⏸ ", "✅ ") may lead; it is not part of the rule.
_STATE_LEAD_RE = re.compile(r"^[^\w\U0001F4BB\U0001F310\U0001F5A5]*")
_HOST_LEAD_RE = re.compile(r"(\U0001F4BB|\U0001F310|\U0001F5A5)️? ?")


def split_name(name: str) -> tuple[str, str, str]:
    """(state glyph lead, host emoji, body): "⏸ 🌐 CTO (Kavin)" -> ("⏸ ", "🌐", "CTO (Kavin)")."""
    name = name or ""
    lead = _STATE_LEAD_RE.match(name).group(0)
    rest = name[len(lead):]
    m = _HOST_LEAD_RE.match(rest)
    return lead, (m.group(1) if m else ""), (rest[m.end():] if m else rest)


def parse_worker_name(name: str) -> dict | None:
    """Parse a worker display name in the 2026-12-29 title shape or any legacy shape.

    Returns a dict with keys: shape ('title'|'compact'|'legacy'), role, full_role, id3,
    lane (canonical lowercase, 'coo' for 'COS', else ''), lane_display, work_name,
    host_emoji (and model/sep for compact/legacy matches); or None if not a worker name.
    """
    _lead, host_emoji, body = split_name(name)
    m = WORKER_TITLE_RE.match(body)
    if m:
        full_role = m.group("pm_role") or m.group("full_role")
        role_key = FULL_ROLE_TO_ROLE[full_role]
        lane_disp = m.group("lane") or ""
        lane_norm = "coo" if lane_disp == "COS" else lane_disp.lower()
        return {
            "shape": "title",
            "role": role_key,
            "full_role": full_role,
            "id3": m.group("id3"),
            "lane": lane_norm,
            "lane_display": lane_disp,
            "work_name": (m.group("work") or "").strip(),
            "host_emoji": host_emoji,
        }
    if PM_LEGACY_RE.match(body):
        return {
            "shape": "legacy",
            "role": "project_manager",
            "full_role": WORKER_FULL_ROLE["project_manager"],
            "id3": "",
            "lane": "coo",
            "lane_display": "COS",
            "work_name": "Project Monitor",
            "host_emoji": host_emoji,
        }
    m = WORKER_NAME_RE.match(body)
    if m and m.group("short") in SHORT_TO_ROLE:
        role_key = SHORT_TO_ROLE[m.group("short")]
        rest = m.group("rest") or ""
        is_old = rest.startswith("- ")
        return {
            "shape": "legacy" if is_old else "compact",
            "role": role_key,
            "full_role": WORKER_FULL_ROLE[role_key],
            "id3": m.group("id3"),
            "lane": "",
            "lane_display": "",
            "work_name": rest[2:].strip() if is_old else rest.strip(),
            "model": m.group("model") or "",
            "sep": m.group("sep") or "",
            "host_emoji": host_emoji,
        }
    return None


def parse_short(name: str) -> tuple[str, str] | None:
    """(role, id3) from a PH, worker, C-level or Watch name in any shape, else None. A
    worker's role word must be one of WORKER_FULL_ROLE's or WORKER_SHORT's, so look-alikes
    never read as one. A name with no id (the COO's, the C-level "CTO (Kavin)", legacy PM)
    gives an empty id3: tools/live_sessions takes those ids from the record instead. The long
    machine form ("MAC CTO #671f688f (topic)") gives the first 3 hex of its id."""
    body = split_name(name)[2]
    m = PH_NAME_RE.match(body)
    if m:
        return "project_head", m.group("id3")
    w = parse_worker_name(name)
    if w and w["shape"] == "title":
        return w["role"], w["id3"]
    m = PH_POS_NAME_RE.match(body)
    if m:
        return "project_head", m.group("id3")
    if w:
        return w["role"], w["id3"]
    m = _WATCH_RE.match(body)
    if m:
        return "watch", m.group("id3") or ""
    m = _MACHINE_LONG_RE.match(body)
    if m and m.group("role").strip().upper() != "CEO":
        r = m.group("role").strip().lower().replace(" ", "_")
        return ("coo" if r == "cos" else r), m.group("id")[:3]
    m = _C_LEVEL_BODY_RE.match(body)
    if m and m.group("role") != "CEO":
        r = m.group("role").lower()
        r = "coo" if r == "cos" else r
        if m.group("id3"):
            return r, m.group("id3")
        if m.group("topic") is None or m.group("role") in _NO_ID_ROLES:   # "CTO (Kavin)", "CFO", "COS/COO SomPong"
            return r, ""
    return None


def rule_problem(name: str, role: str, sid: str, host: str | None,
                 persona: str | None = None, windows: bool = False) -> str | None:
    """Why `name` is off the rule for a session of `role`/`sid` on `host`, or None.
    Roles with no rule ("unknown", "ceo") are never off it. Readers accept old C-level
    names, but the sweep upgrades their person emoji (CEO 26 Oct). PH names pass
    in the old, compact or ruling shape, whatever their length (an existing name is never
    cut); the host emoji, the role, the id and, when the caller knows it (`persona`, from
    policies/agents.yaml), a C-level's "(<Name>)" must be right. A worker name in the compact
    shape is cut to NAME_BODY_MAX; its old shape is not. `windows` is True on a Windows host,
    where a worker's name carries no emoji."""
    is_worker = role in WORKER_SHORT
    is_c_level = bool(re.fullmatch(r"c[a-z]o", role or "")) and role != "ceo"
    if role != "project_head" and not is_worker and not is_c_level:
        return None
    _lead, got, body = split_name(name)
    want = "" if (is_worker and windows) else HOST_EMOJI.get(host or "", "")
    if want and not got:
        return "no host emoji"
    if got and got != want.rstrip("️"):
        return "wrong host emoji" if want else "a host emoji where none belongs"
    if role == "project_head":
        pm = match_ph_name(body)
        if not pm:
            return 'not "PH#<id3> (<LANE>) - <Project>"'
        if sid and pm.group("id3") != sid[:3]:
            pos = pm.groupdict().get("pos") or "PH"
            return f"{pos}#{pm.group('id3')} is not this session (#{sid[:3]})"
        return None
    if is_worker:
        pw = parse_worker_name(name)
        id_want = short_id(sid).lower() if sid else ""
        if pw and pw["shape"] == "title":
            if pw["role"] != role:
                sep_hint = " #" if role == "project_manager" else "#"
                return f'not "{WORKER_FULL_ROLE[role]}{sep_hint}<id3> (<CXO>) - <Work Name>"'
            if id_want and pw["id3"] != id_want:
                return f"{pw['full_role']}#{pw['id3']} is not this session (#{id_want})"
            if windows and len(body) > WINDOWS_NAME_MAX:
                return f"body is {len(body)} characters (max {WINDOWS_NAME_MAX})"
            return None
        if pw and pw["shape"] == "legacy" and role == "project_manager" and not pw["id3"]:
            return None
        wm = WORKER_NAME_RE.match(body)
        sep = "." if windows else _DOT
        if (not wm or wm.group("short") != WORKER_SHORT[role]
                or (wm.group("sep") and wm.group("sep") != sep)):
            sep_hint = " #" if role == "project_manager" else "#"
            return f'not "{WORKER_FULL_ROLE[role]}{sep_hint}<id3> (<CXO>) - <Work Name>"'
        if id_want and wm.group("id3") != id_want:
            return f"{wm.group('short')}#{wm.group('id3')} is not this session (#{id_want})"
        old = (wm.group("rest") or "").startswith("- ")
        if not old and len(body) > NAME_BODY_MAX:
            return f"body is {len(body)} characters (max {NAME_BODY_MAX})"
        return None
    cm = _C_LEVEL_BODY_RE.match(body)
    no_id = role.upper() in _NO_ID_ROLES
    accepted_roles = ("COO", "COS") if role.lower() == "coo" else (role.upper(),)
    disp_role = "COS" if role.lower() == "coo" else role.upper()
    if not cm or cm.group("role") not in accepted_roles:
        return f'not "{disp_role} ({persona or "<Name>"})"'
    if cm.group("topic") is None:                       # old shape: "CTO (Kavin)[ — topic]"
        if persona and cm.group("persona") != persona:
            return f'not "{disp_role} ({persona})"'
        if cm.group("persona"):
            try:
                from lib.config import persona_emoji_for
            except ImportError:  # import-light reader on a system Python without PyYAML
                return None
            if (cm.group("person_emoji") or "") != persona_emoji_for(role):
                return "wrong person emoji"
    elif bool(cm.group("id3")) == no_id:                # compact: "CTO#c34 Main" / "COS SomPong" / "COO SomPong"
        return f'not "{disp_role}{"" if no_id else "#<id3>"} <topic>"'
    elif sid and cm.group("id3") and cm.group("id3") != sid[:3]:
        return f"{disp_role}#{cm.group('id3')} is not this session (#{sid[:3]})"
    return None


if __name__ == "__main__":   # `python lib/session_names.py prefix <host>`: the emoji, or nothing
    import argparse
    import json
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "prefix":
        sys.stdout.write(HOST_EMOJI.get(sys.argv[2], ""))
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "name":
        from lib import config

        parser = argparse.ArgumentParser(prog="python -m lib.session_names name")
        parser.add_argument("--host", required=True)
        parser.add_argument("--role", required=True)
        parser.add_argument("--sid", required=True)
        parser.add_argument("--lane")
        parser.add_argument("--project")
        args = parser.parse_args(sys.argv[2:])
        if args.role == "project_head":
            if not (args.lane and args.lane.strip() and args.project and args.project.strip()):
                parser.error("project_head requires --lane and --project")
            name = ph_session_name(args.sid, args.lane, args.project, args.host)
        elif config.is_c_level(args.role):
            name = clevel_name(args.role, config.persona_for(args.role), args.host)
        else:
            parser.error("unknown role: " + args.role)
        print(json.dumps(name, ensure_ascii=True))
        sys.exit(0)
    sys.stderr.write("usage: session_names.py prefix <host> | name --host <host> --role <role> --sid <sid> [--lane <lane>] [--project <Project>]\n")
    sys.exit(2)
