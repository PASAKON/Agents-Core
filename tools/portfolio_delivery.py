"""Live mailbox routing shared by the portfolio collector and watch."""
import os
import re
from pathlib import Path

from lib import safe_file

ROOT = Path(__file__).resolve().parent.parent
BOX = re.compile(r"([a-z_]{2,20})-([A-Za-z0-9][A-Za-z0-9-]{0,63})")


def _lanes() -> tuple[str, ...]:
    from lib.roles import c_level_roles
    return tuple(c_level_roles())


def live_boxes() -> set[str]:
    from lib import db, portfolio
    with db.get_conn() as conn:
        if isinstance(conn, db._SnapshotConnection):
            raise RuntimeError("stale hub")
        rows = portfolio._live_by_sid(conn).values()
        return {f"{r['role']}-{r['sid']}" for r in rows
                if not r["stale"] and r.get("status") in ("running", "idle")
                and r["role"] in ("project_head", *_lanes())
                and BOX.fullmatch(f"{r['role']}-{r['sid']}")}


def _raw_hub_rows() -> list[dict]:
    from lib import db, portfolio
    with db.get_conn() as conn:
        if isinstance(conn, db._SnapshotConnection):
            raise RuntimeError("stale hub")
        return list(portfolio._live_by_sid(conn).values())


def _hub_rows_for_presence(live: set[str]):
    """Prefer raw hub rows (keeping `stale=True` flags intact!); fall back to `live` only when no hub is reachable (unit tests)."""
    try:
        raw = _raw_hub_rows()
    except Exception:
        raw = None
    if raw is not None:
        return lambda: raw
    synth = []
    for b in live:
        r, _, s = b.partition("-")
        if r and s:
            synth.append({"role": r, "sid": s, "status": "idle", "stale": False})
    return lambda: synth


def _presence_snapshot(live: set[str]) -> dict:
    from lib import presence
    hub_fn = _hub_rows_for_presence(live)
    return presence.snapshot(hub_rows_fn=hub_fn)


def _reachable_sets(live: set[str], snap: dict | None = None) -> tuple[set[str], set[str]]:
    """Return `(live_boxes_all, asleep_boxes)` across hub + Paseo/shadow without mutating live_boxes()."""
    from lib import presence
    live_all = set(live)
    asleep_all: set[str] = set()
    try:
        s = snap if snap is not None else _presence_snapshot(live)
    except Exception:
        return live_all, asleep_all
    by_box: dict[str, list] = {}
    for r in s.get("records") or []:
        if BOX.fullmatch(r.box):
            by_box.setdefault(r.box, []).append(r)
    for b in by_box:
        resolved = presence.resolve(b, snap=s)
        if resolved.state == "live":
            live_all.add(b)
        elif resolved.state == "asleep":
            asleep_all.add(b)
    return live_all, asleep_all


def _effective_live(live: set[str], snap: dict | None = None) -> set[str]:
    """Union hub Claude live boxes with Paseo/shadow live boxes without mutating live_boxes()."""
    live_all, _ = _reachable_sets(live, snap)
    return live_all


def lane_box(lane: str, live: set[str]) -> str | None:
    if lane not in _lanes():
        return None
    live_all, asleep_all = _reachable_sets(live)
    reachable = live_all | asleep_all
    try:
        sid = safe_file.read_text(ROOT / "state" / "locks" / f"{lane}-active").strip()
    except OSError:
        sid = ""
    box = sid if sid.startswith(f"{lane}-") else f"{lane}-{sid}"
    # Active pointer wins when it is either live or asleep!
    if box in reachable:
        return box
    lane_live = sorted(b for b in live_all if b.startswith(f"{lane}-"))
    lane_asleep = sorted(b for b in asleep_all if b.startswith(f"{lane}-"))
    # The hub can list the lane's session under another id than its box (live 31 Oct: CTO Main's pointer and tmux
    # session say "fresh", the hub row says f69c4825, and a letter to cto-f69c4825 is never read). The lane's own
    # pointer wins while the lane is live and that box's inbox is a real folder.
    if (lane_live or lane_asleep) and sid and BOX.fullmatch(box) and _inbox_dir(box):
        return box
    return next(iter(lane_live), None) or next(iter(lane_asleep), None)


def _inbox_dir(box: str) -> bool:
    import stat
    from lib import mailbox
    try:
        return stat.S_ISDIR(os.lstat(Path(mailbox.INBOX_ROOT) / box).st_mode)
    except OSError:
        return False


def target(project: dict, live: set[str]) -> tuple[str | None, str]:
    from lib import portfolio
    live_all, asleep_all = _reachable_sets(live)
    reachable = live_all | asleep_all
    try:
        box = "project_head-" + portfolio.ph_sid(project.get("ph_session"))
    except portfolio.PortfolioError:
        box = ""
    if box in reachable:
        return box, "ph"
    box = lane_box(project.get("lane"), live)
    return box, "lead" if box else "none"


def watch_box(box: str, lane: str | None = None) -> str | None:
    """Keep a live, asleep, or unknown owner box; redirect only a confirmed closed owner to its lane's reachable box."""
    from lib import presence
    try:
        live = live_boxes()
    except Exception:  # no hub (tests, an outage): keep the owner box, as before the fallback existed
        return box
    if box in live:
        return box
    try:
        snap = _presence_snapshot(live)
        rec = presence.resolve(box, snap=snap)
    except Exception:
        return box
    if rec.state in ("live", "asleep", "unknown"):
        return box
    return lane_box(lane or box.partition("-")[0], live)
