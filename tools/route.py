"""Runner router (Phase 2, part 1).

Ranks candidate runners for a task based on host availability, provider quotas,
skill scores, and CEO role preference order.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import functools
import re
from datetime import datetime
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.router import header as _description_header
from tools import forecast, limits as limits_mod, quota
from tools.delegate import _host_runners
from tools.quota import Quota, bucket_for, fetch_all_quotas, load_plans
from tools import usage_budget


@dataclass
class Choice:
    candidate: str
    runner: str
    model: str
    bucket: str | None
    weekly: float | None
    daily: float | None
    skill: float | None
    reason: str
    defer: bool = False


@dataclass
class Plan:
    choice: Choice
    size: str
    cost: float | None
    cost_source: str
    after: float | None
    verdict: str
    why: str
    projection: str | None


class _CandidateItem:
    def __init__(
        self,
        idx: int,
        candidate: str,
        runner: str,
        model: str,
        bucket: str | None,
        weekly: float | None,
        daily: float | None,
        skill: float | None,
    ):
        self.idx = idx
        self.candidate = candidate
        self.runner = runner
        self.model = model
        self.bucket = bucket
        self.weekly = weekly
        self.daily = daily
        self.skill = skill


def load_skill_scores() -> dict[tuple[str, str], float | tuple[float, int] | None]:
    """Load skill scores per (runner, model), tolerating unavailable stats."""
    try:
        from tools import model_stats

        return model_stats.skill_scores(ROOT / "state" / "tasks.db", load_plans())
    except Exception:
        return {}


def _make_reason(
    item: _CandidateItem,
    rank_idx: int,
    all_active: list[_CandidateItem],
    tie_threshold: float,
    tie_points: int,
    order: str = "fullest",
) -> str:
    if item.weekly is None:
        return "quota unknown"
    if item.weekly == 0.0 or (item.daily is not None and item.daily == 0.0):
        return "exhausted"

    w_pct = item.weekly * 100
    d_pct = item.daily * 100 if item.daily is not None else None
    item_b_str = f" {item.bucket}" if item.bucket else ""

    if order in ("ceo", "budget"):
        return f"CEO order #{item.idx + 1}, weekly {w_pct:.1f}%{item_b_str}"

    if len(all_active) <= 1:
        if d_pct is not None:
            return f"only candidate with a known quota on host with weekly {w_pct:.1f}%, daily {d_pct:.1f}%"
        return f"only candidate with a known quota on host with weekly {w_pct:.1f}%"

    if rank_idx == 0:
        other = all_active[1]
        other_w_pct = other.weekly * 100
        other_d_pct = other.daily * 100 if other.daily is not None else None
        other_b_str = f" {other.bucket}" if other.bucket else ""

        diff_w = item.weekly - other.weekly
        if abs(diff_w) > tie_threshold:
            return f"highest weekly remaining ({w_pct:.1f}%{item_b_str} vs {other_w_pct:.1f}%{other_b_str})"

        # Weekly tied within tie_points/100 -> check daily
        if item.daily is not None and other.daily is not None:
            diff_d = item.daily - other.daily
            if abs(diff_d) > tie_threshold:
                return (
                    f"weekly tie within {tie_points}pp ({w_pct:.1f}%{item_b_str} vs {other_w_pct:.1f}%{other_b_str}), "
                    f"higher daily ({d_pct:.1f}% vs {other_d_pct:.1f}%)"
                )
        elif item.daily is not None and other.daily is None:
            return f"weekly tie within {tie_points}pp ({w_pct:.1f}%{item_b_str} vs {other_w_pct:.1f}%{other_b_str}), daily remaining {d_pct:.1f}%"

        # Daily tied or both None -> check skill
        if item.skill is not None and other.skill is not None and item.skill != other.skill:
            return f"quota tie within {tie_points}pp, higher skill score ({item.skill:.2f} vs {other.skill:.2f})"
        elif item.skill is not None and other.skill is None:
            return f"quota tie within {tie_points}pp, higher skill score ({item.skill:.2f} vs unknown)"

        return f"tied within {tie_points}pp, preferred by CEO order"
    else:
        leader = all_active[0]
        leader_w_pct = leader.weekly * 100
        leader_d_pct = leader.daily * 100 if leader.daily is not None else None
        leader_b_str = f" {leader.bucket}" if leader.bucket else ""

        diff_w = leader.weekly - item.weekly
        if abs(diff_w) > tie_threshold:
            return f"lower weekly remaining ({w_pct:.1f}%{item_b_str} vs {leader_w_pct:.1f}%{leader_b_str})"

        if leader.daily is not None and item.daily is not None:
            diff_d = leader.daily - item.daily
            if abs(diff_d) > tie_threshold:
                return (
                    f"weekly tie within {tie_points}pp ({w_pct:.1f}%{item_b_str} vs {leader_w_pct:.1f}%{leader_b_str}), "
                    f"lower daily ({d_pct:.1f}% vs {leader_d_pct:.1f}%)"
                )
        elif leader.daily is not None and item.daily is None:
            return f"weekly tie within {tie_points}pp ({w_pct:.1f}%{item_b_str} vs {leader_w_pct:.1f}%{leader_b_str}), no daily quota data"

        if leader.skill is not None and item.skill is not None and leader.skill != item.skill:
            return f"quota tie within {tie_points}pp, lower skill score ({item.skill:.2f} vs {leader.skill:.2f})"
        elif leader.skill is not None and item.skill is None:
            return f"quota tie within {tie_points}pp, lower skill score (unknown vs {leader.skill:.2f})"

        return f"tied within {tie_points}pp, behind in CEO order"


def rank(
    role: str,
    quotas: dict[str, Quota],
    skill: dict[tuple[str, str], float | None],
    host: str | None = None,
    cfg: dict | None = None,
    budget: dict | None = None,
) -> list[Choice]:
    """Rank candidate runners for `role` on `host` based on quotas and skill."""
    if cfg is None:
        cfg = load_plans()

    roles_cfg = cfg.get("roles", {})
    raw_candidates = roles_cfg.get(role, [])
    if not raw_candidates:
        return []

    # Rule 1: Only candidates from roles[role] whose runner is in host's runners
    available_runners = set(_host_runners(host)) if host is not None else None

    min_samples = cfg.get("router", {}).get("min_samples", 5)
    tie_points = cfg.get("router", {}).get("tie_points", 5)
    tie_threshold = tie_points / 100.0
    # router.order: "fullest" (default) ranks usable candidates by weekly remaining; "ceo" keeps the roles
    # list order and moves past a candidate only when its quota is spent (exhausted here, will_hit in plan()).
    order = cfg.get("router", {}).get("order", "fullest")

    filtered_items: list[_CandidateItem] = []
    for idx, cand_str in enumerate(raw_candidates):
        parts = cand_str.split(":")
        runner = parts[0]
        model = ":".join(parts[1:]) if len(parts) > 1 else ""
        if runner == "codex" and not model:
            model = "gpt-6-astra:default"

        if available_runners is not None and runner not in available_runners:
            continue

        # Look up quota
        bucket = bucket_for(cand_str, cfg)
        q = quotas.get(bucket) if bucket else None

        weekly = q.weekly_remaining if (q and q.error is None) else None
        daily = q.daily_remaining if (q and q.error is None) else None

        # Look up skill score
        skill_val = skill.get((runner, model))

        if isinstance(skill_val, tuple):
            score, count = skill_val
            skill_score = float(score) if count >= min_samples else None
        elif skill_val is not None:
            skill_score = float(skill_val)
        else:
            skill_score = None

        filtered_items.append(
            _CandidateItem(
                idx=idx,
                candidate=cand_str,
                runner=runner,
                model=model,
                bucket=bucket,
                weekly=weekly,
                daily=daily,
                skill=skill_score,
            )
        )

    if not filtered_items:
        return []

    # Rule 2: Candidates whose provider quota is unknown (weekly None) go LAST
    known_items: list[_CandidateItem] = []
    unknown_items: list[_CandidateItem] = []
    for item in filtered_items:
        if item.weekly is None:
            unknown_items.append(item)
        else:
            known_items.append(item)

    # Rule 6: Weekly or daily == 0 -> candidate moves to the end, reason "exhausted"
    active_items: list[_CandidateItem] = []
    exhausted_items: list[_CandidateItem] = []
    for item in known_items:
        if item.weekly == 0.0 or (item.daily is not None and item.daily == 0.0):
            exhausted_items.append(item)
        else:
            active_items.append(item)

    # Sort active candidates by rules 3, 4, 5
    def compare_active(a: _CandidateItem, b: _CandidateItem) -> int:
        # Rule 3: weekly remaining, highest first
        diff = a.weekly - b.weekly
        if abs(diff) > tie_threshold:
            return -1 if diff > 0 else 1

        # Rule 4: If weekly differs by <= tie_points/100 -> compare daily remaining
        if a.daily is not None and b.daily is not None:
            d_diff = a.daily - b.daily
            if abs(d_diff) > tie_threshold:
                return -1 if d_diff > 0 else 1
        elif a.daily is not None and b.daily is None:
            return -1
        elif a.daily is None and b.daily is not None:
            return 1

        # Rule 5: Still tied -> higher skill score wins. None skill counts as lower than any number
        if a.skill is not None and b.skill is not None:
            if a.skill != b.skill:
                return -1 if a.skill > b.skill else 1
        elif a.skill is not None and b.skill is None:
            return -1
        elif a.skill is None and b.skill is not None:
            return 1

        # Still tied -> keep the CEO's order from roles
        return -1 if a.idx < b.idx else 1

    if order in ("ceo", "budget"):
        active_items.sort(key=lambda x: x.idx)
    else:
        active_items.sort(key=functools.cmp_to_key(compare_active))

    # Keep CEO order within exhausted and unknown groups
    exhausted_items.sort(key=lambda x: x.idx)
    unknown_items.sort(key=lambda x: x.idx)

    # Build final list of choices: active first, then unknown (Rule 2) or exhausted (Rule 6 moved to end)
    # Notice: active -> unknown -> exhausted puts exhausted at the end, while unknown goes after active.
    # In both single-failure cases (unknown alone or exhausted alone), the problematic candidate is last.
    ranked_items = active_items + unknown_items + exhausted_items
    budget_by_bucket = {r.get("bucket", k): r for k, r in (budget or {}).items() if isinstance(r, dict)}
    if order == "budget" and budget:
        usable = active_items + unknown_items
        # Claude stays behind every usable outside bucket, over target or not (CEO item 4, IRON §59 rule 8);
        # the over-target demotion only reorders the outside runners among themselves.
        usable.sort(key=lambda item: (item.runner == "claude",
                                      budget_by_bucket.get(item.bucket, {}).get("state") == "over"))
        ranked_items = usable + exhausted_items

    choices: list[Choice] = []
    for rank_idx, item in enumerate(ranked_items):
        reason = _make_reason(item, rank_idx, active_items, tie_threshold, tie_points, order)
        row = budget_by_bucket.get(item.bucket, {})
        if order == "budget" and row.get("state") == "over":
            reason += ", over today's target"
            if isinstance(row.get("used"), (int, float)) and isinstance(row.get("target"), (int, float)):
                reason += f" (used {row['used']:.0%} / {row['target']:.0%})"
        choices.append(
            Choice(
                candidate=item.candidate,
                runner=item.runner,
                model=item.model,
                bucket=item.bucket,
                weekly=item.weekly,
                daily=item.daily,
                skill=item.skill,
                reason=reason,
            )
        )

    return choices


QUOTA_TTL_S = 300
QUOTA_RETRY_S = 60

_quota_cache: dict = {"at": 0.0, "quotas": {}}
_QUOTA_CACHE = _quota_cache


def cached_quotas(
    cfg: dict,
    *,
    now: float | None = None,
    ttl: int = QUOTA_TTL_S,
) -> dict[str, Quota]:
    global _quota_cache
    current_time = time.monotonic() if now is None else now

    at = _quota_cache.get("at", 0.0)
    cached = _quota_cache.get("quotas")
    if cached and (current_time - at < ttl):
        return cached

    snapshot = quota.read_snapshot(quota.SNAPSHOT_PATH)
    if isinstance(snapshot, dict) and not any(q.error for q in snapshot.values()):
        _quota_cache["at"] = current_time
        _quota_cache["quotas"] = snapshot
        return snapshot

    quotas = fetch_all_quotas(cfg)
    # A failed read ranks its provider "quota unknown" (last). Keep it only
    # QUOTA_RETRY_S, not the full TTL: the agy /usage call timed out 1 read
    # in 3 on 2026-09-29, and a cached miss would send every delegate in the
    # next 5 minutes to the fallback runner.
    if any(q.error for q in quotas.values()):
        current_time -= max(ttl - QUOTA_RETRY_S, 0)
    _quota_cache["at"] = current_time
    _quota_cache["quotas"] = quotas
    return quotas


def _is_claude(plan: Plan | Choice | str | None, cfg: dict | None) -> bool:
    """Return True if candidate plan/choice belongs to an anthropic bucket."""
    if isinstance(plan, Plan):
        bucket = plan.choice.bucket
    elif isinstance(plan, Choice):
        bucket = plan.bucket
    else:
        bucket = plan
    return bool(
        bucket
        and ((cfg or {}).get("buckets") or {}).get(bucket, {}).get("provider") == "anthropic"
    )


def plan(
    role: str,
    size: str | None = None,
    *,
    touches: list | tuple | None = None,
    brief: str | None = None,
    host: str | None = None,
    cfg: dict | None = None,
    quotas: dict[str, Quota] | None = None,
    skill: dict[tuple[str, str], float | None] | None = None,
    limits: dict[str, dict] | None = None,
    table: dict | None = None,
    now: datetime | None = None,
    needs_shell: bool | None = None,
    needs_claude_tool: bool | None = None,
    tier: str | None = None,
    worker_role: str | None = None,
    project: str | None = None,
) -> list[Plan]:
    """Plan candidate runners for role with quota forecasts and verdicts.

    `worker_role` (the tasks.role behind a router class) and `project` feed agy_skip_reason; when `role`
    is itself a worker role it stands in for `worker_role`."""
    try:
        if cfg is None:
            cfg = load_plans()

        role_classes = cfg.get("role_classes") or {}
        roles = cfg.get("roles") or {}
        if role in role_classes:
            role_cls = role_classes[role]
        elif role in roles:
            role_cls = role
        else:
            return []
        agy_skip = agy_skip_reason(worker_role or (role if role in role_classes else None),
                                   role_cls, brief, project, cfg)

        if size is None:
            size = forecast.infer_size(touches, brief)

        if needs_shell is None:
            needs_shell = forecast.needs_shell(brief)

        if needs_claude_tool is None:
            needs_claude_tool = forecast.needs_claude_tool(brief)

        shell_runners = cfg.get("shell_runners")
        if shell_runners is None:
            shell_runners = ["claude", "codex"]

        if quotas is None:
            quotas = cached_quotas(cfg)
        if skill is None:
            skill = load_skill_scores()
        if limits is None:
            limits = limits_mod.load_limits()

        pressure_rule = cfg.get("pressure_rule", True)
        claude_bucket = None
        for b_name, b_info in (cfg.get("buckets") or {}).items():
            if b_info.get("provider") == "anthropic":
                claude_bucket = b_name
                break

        claude_q = quotas.get(claude_bucket) if claude_bucket else None
        cw = (
            claude_q.weekly_remaining
            if (claude_q and claude_q.error is None and claude_q.weekly_remaining is not None)
            else None
        )

        # plans.yaml small_first: {<class>: <candidate>} puts that candidate first for a size-S job
        # (CEO 15 Oct: Flash 3.8 is the fast, cheap one; Argon, the smart one, leads M and L).
        rank_cfg = cfg
        small = (cfg.get("small_first") or {}).get(role_cls)
        large = (cfg.get("large_first") or {}).get(role_cls)
        if size == "S" and small in (roles.get(role_cls) or []):
            rank_cfg = {**cfg, "roles": {**roles, role_cls: [small] + [c for c in roles[role_cls] if c != small]}}
        elif size == "L" and large:
            rank_cfg = {**cfg, "roles": {**roles, role_cls: [large] + [c for c in (roles.get(role_cls) or []) if c != large]}}
        budget = usage_budget.load_rows(now=now) if cfg.get("router", {}).get("order") == "budget" else None
        choices = rank(role_cls, quotas, skill, host=host, cfg=rank_cfg, budget=budget)
        plans: list[Plan] = []
        for c in choices:
            bucket = c.bucket
            q = quotas.get(bucket) if bucket else None
            limit_row = limits.get(bucket, {}) if (limits and bucket) else {}
            cost, cost_source = (
                forecast.cost_for(bucket, size, limits=limits, table=table)
                if (bucket and limits)
                else (None, "no cost data")
            )
            is_claude = _is_claude(c, cfg)
            if pressure_rule and not is_claude and cw is not None:
                eff_limit_row = dict(limit_row)
                orig_reserve = limit_row.get("reserve_pct", 0)
                eff_reserve = round(orig_reserve * cw, 4)
                eff_limit_row["reserve_pct"] = eff_reserve
                v, after, why = forecast.verdict(q, cost, eff_limit_row)
                pressure_suffix = (
                    f"pressure: claude {cw * 100:.0f}% left, "
                    f"reserve {forecast.fmt_pct(orig_reserve)}→{forecast.fmt_pct(eff_reserve)}"
                )
                why = f"{why}, {pressure_suffix}"
                rate = forecast.burn_rate(bucket, now=now) if bucket else None
                proj = (
                    forecast.projection(bucket, q, rate, eff_reserve, now=now)
                    if (bucket and q)
                    else None
                )
            else:
                v, after, why = forecast.verdict(q, cost, limit_row)
                rate = forecast.burn_rate(bucket, now=now) if bucket else None
                reserve_pct = limit_row.get("reserve_pct", 0)
                proj = (
                    forecast.projection(bucket, q, rate, reserve_pct, now=now)
                    if (bucket and q)
                    else None
                )
            if c.reason == "exhausted":
                v = "cannot"
                why = "exhausted"
            if needs_shell and c.runner not in shell_runners:
                v = "cannot"
                why = f"needs shell; {c.runner} is edit-only"
            if needs_claude_tool and not is_claude:
                v = "cannot"
                why = f"needs a Claude-only tool; {c.runner} has none"
            if agy_skip and c.runner == "agy":
                v = "cannot"
                why = f"{AGY_SKIP_WHY} {agy_skip}"
            plans.append(
                Plan(
                    choice=c,
                    size=size,
                    cost=cost,
                    cost_source=cost_source,
                    after=after,
                    verdict=v,
                    why=why,
                    projection=proj,
                )
            )

        ok_plans = [p for p in plans if p.verdict == "ok"]
        unknown_plans = [p for p in plans if p.verdict == "unknown"]
        will_hit_plans = [p for p in plans if p.verdict == "will_hit"]
        cannot_plans = [p for p in plans if p.verdict == "cannot"]

        if pressure_rule:
            ok_outside = [p for p in ok_plans if not _is_claude(p, cfg)]
            ok_claude = [p for p in ok_plans if _is_claude(p, cfg)]
            unknown_outside = [p for p in unknown_plans if not _is_claude(p, cfg)]
            unknown_claude = [p for p in unknown_plans if _is_claude(p, cfg)]
            will_hit_outside = [p for p in will_hit_plans if not _is_claude(p, cfg)]
            will_hit_claude = [p for p in will_hit_plans if _is_claude(p, cfg)]
            ordered = (
                ok_outside
                + unknown_outside
                + will_hit_outside
                + ok_claude
                + unknown_claude
                + will_hit_claude
                + cannot_plans
            )
            if cfg.get("router", {}).get("order") == "budget" and budget:
                # Keep hard eligibility checks and Claude last; over-target only reorders outside runners.
                rows = {r.get("bucket", k): r for k, r in budget.items()}
                ordered.sort(key=lambda p: (
                    p.verdict == "cannot" or "exhausted" in p.choice.reason,
                    _is_claude(p, cfg),
                    rows.get(p.choice.bucket, {}).get("state") == "over",
                ))
            return _tier_plans(ordered, tier, now=now)

        return _tier_plans(ok_plans + unknown_plans + will_hit_plans + cannot_plans, tier, now=now)
    except Exception:
        return []


def _tier_plans(plans, tier, *, now=None):
    """A defer plan carries Choice.defer=True; None still means legacy Claude fallback."""
    if tier not in ("normal", "low"):
        return plans
    rows = usage_budget.load_gate_rows(now=now)
    if not rows:
        return plans
    eligible = [p for p in plans if p.verdict != "cannot" and "exhausted" not in p.choice.reason]
    picked = eligible[0] if eligible else None
    outside = [p for p in plans if p.choice.runner in ("agy", "codex")]
    def over(p):
        # A bucket with no fresh row counts as under: missing data never closes the gate.
        row = rows.get(p.choice.bucket, {})
        if row.get("state") != "over":
            return False
        # Normal work may exceed today's target while still lasting until reset.
        # Reuse the plan's forecast; without one, tolerate five percentage points.
        if p.projection and p.projection.startswith("holds past reset "):
            return False
        if p.projection and ", before reset " in p.projection:
            return True
        headroom = row.get("headroom")
        return headroom is not None and headroom < -0.05
    if tier == "low":
        gate = any(rows.get(b, {}).get("state") == "over"
                   for b in ("agy-gemini", "codex", "claude"))
    else:
        gate = bool((picked and over(picked)) or
                    (outside and any(over(p) for p in outside) and
                     all(over(p) or p.verdict != "ok" for p in outside)))
    if not gate:
        return plans
    if tier == "normal":
        allowed = [p for p in outside if p.verdict == "ok" and not over(p)
                   and "exhausted" not in p.choice.reason]
        if allowed:
            for p in allowed:
                p.why += "; tier_no_claude"
            return allowed
    choice = Choice("defer", "", "", picked.choice.bucket if picked else None,
                    None, None, None, "tier_defer", defer=True)
    return [Plan(choice, "", None, "", None, "defer", "tier_defer", None)]


def plan_line(p: Plan) -> str:
    """Format a single plan entry into a concise summary line."""
    c = p.choice
    runner_model = f"{c.runner} {c.model}"
    bucket_part = f"bucket {c.bucket}" if c.bucket else "no bucket"

    if c.weekly is not None and p.after is not None:
        w_str = forecast.fmt_pct(c.weekly * 100)
        a_str = forecast.fmt_pct(p.after * 100)
        cost_str = f"≈{forecast.fmt_pct(p.cost * 100)}" if p.cost is not None else "cost unknown"
        bracket = f"({p.size} {cost_str})"
        stats_part = f"{w_str}→{a_str} {bracket}"
    else:
        stats_part = ""

    if p.verdict == "ok":
        verdict_part = p.why
    else:
        verdict_part = f"{p.verdict}: {p.why}"

    parts = [f"{runner_model} · {bucket_part}"]
    if stats_part:
        parts.append(stats_part)
    parts.append(verdict_part)
    return " ".join(parts)


# GH #188: a browser_operator task runs on agy only when its brief drives the
# Browser Home through tools/agy_browse.py AND names the Home's CDP URL. Any
# other browser task keeps the Claude-only tools and is never routed.
BROWSER_AGY_CLASS = "browser_agy"
_AGY_BROWSE_RE = re.compile(
    r"(?<![\w/])(?:(?:/Users/gob/MoonieXHQ/Agents/Core|/opt/MoonieXHQ/Agents/Core)/)?tools/agy_browse\.py\b")
_CDP_URL_RE = re.compile(r"\bhttp://127\.0\.0\.1:\d{4,5}\b")


def class_for(role: str, brief: str | None, cfg: dict) -> str | None:
    """The router class for a worker role, or None to stay on Claude."""
    cls = (cfg.get("role_classes") or {}).get(role)
    if cls:
        return cls
    if (role == "browser_operator" and brief
            and BROWSER_AGY_CLASS in (cfg.get("roles") or {})
            and _AGY_BROWSE_RE.search(brief) and _CDP_URL_RE.search(brief)):
        return BROWSER_AGY_CLASS
    return None


# Headless agy runs only the commands on config/agy-settings.json (permissions.allow); one outside it ends
# the run with no output (13 Nov: task-74363c69, task-79bcc8af, task-502a032c). The router reads that same
# file, so it never keeps a second copy of the list. plans.yaml `agy_skip` says which jobs need more.
AGY_SETTINGS = ROOT / "config" / "agy-settings.json"
AGY_SKIP_WHY = "agy skipped:"


def _agy_rule_matches(rule: str, cmdline: str) -> bool:
    """One `command(...)` rule against a command line: `command(ls)` takes `ls` and `ls <args>`,
    `command(regex:<re>)` must match the whole line (Python's re stands in for agy's matcher)."""
    if not (rule.startswith("command(") and rule.endswith(")")):
        return False
    inner = rule[len("command("):-1]
    if inner.startswith("regex:"):
        try:
            return re.fullmatch(inner[len("regex:"):], cmdline) is not None
        except re.error:
            return False
    return cmdline == inner or cmdline.startswith(inner + " ")


def agy_allows(cmdline: str, settings: Path | str | None = None) -> bool:
    """True when headless agy may run `cmdline`: some allow rule matches and no deny rule does.
    An unreadable settings file allows nothing."""
    import json

    try:
        perms = json.loads(Path(settings or AGY_SETTINGS).read_text(encoding="utf-8")).get("permissions") or {}
    except (OSError, ValueError, AttributeError):
        return False
    if any(_agy_rule_matches(r, cmdline) for r in perms.get("deny") or []):
        return False
    return any(_agy_rule_matches(r, cmdline) for r in perms.get("allow") or [])


def _names_command(brief: str, cmd: str) -> bool:
    """The brief runs `cmd` (a command word followed by an argument), not just says the word.
    Case-sensitive: a command is typed in lower case, a heading says "SSH". `node` also needs a flag
    or a script path: prose says "a node"."""
    if cmd == "node":
        tail = r"node[ \t]+(?:--?\w|[\w./-]+\.[cm]?js\b)"
    else:
        tail = re.escape(cmd) + r"[ \t]+\S"
    return re.search(r"(?<![\w/.-])" + tail, brief) is not None


def _project_node_command(project: str, commands: list, stack: list) -> str | None:
    """The command a node project's tests run on, or None for any other project.
    test_command decides when the project has one; otherwise a package.json at the root of any checkout
    this machine has, then the `stack` words in config/projects.yaml."""
    from lib import config as lib_config

    try:
        proj = lib_config.get_project(project)
    except Exception:
        return None
    test_cmd = str(proj.get("test_command") or "").split()
    if test_cmd:
        return test_cmd[0] if test_cmd[0] in commands else None
    paths = [proj.get("path"), *(proj.get("paths") or {}).values()]
    if any(p and (Path(p) / "package.json").is_file() for p in paths):
        return "npm"
    return "npm" if set(proj.get("stack") or []) & set(stack) else None


def agy_skip_reason(
    worker_role: str | None,
    cls: str | None,
    brief: str | None,
    project: str | None,
    cfg: dict,
) -> str | None:
    """Why headless agy cannot take this task ("needs npm"), or None when it may.

    plans.yaml `agy_skip`: a role that is shell tooling by nature; a brief that runs a command
    config/agy-settings.json does not allow; a project whose tests run on node. An `edit-only:`
    header line lifts the last two (files only, the reviewer runs the checks). The browser_agy
    class is the GH #188 lane that runs agy_browse on purpose and is never skipped."""
    rules = cfg.get("agy_skip") or {}
    if not rules or cls == BROWSER_AGY_CLASS:
        return None
    if worker_role in (rules.get("roles") or []):
        return f"{worker_role} needs commands outside the agy list"
    if brief and forecast._EDIT_ONLY_RE.search(_description_header(brief)):
        return None
    blocked = [c for c in rules.get("commands") or [] if not agy_allows(c)]
    for cmd in blocked:
        if brief and _names_command(brief, cmd):
            return f"needs {cmd}"
    if project:
        cmd = _project_node_command(project, blocked, rules.get("stack") or [])
        if cmd:
            return f"needs {cmd} (project {project})"
    return None


def pick_runner(
    role: str,
    host: str,
    *,
    touches: list | tuple | None = None,
    brief: str | None = None,
    size: str | None = None,
    cfg: dict | None = None,
    quotas: dict | None = None,
    skill: dict | None = None,
    limits: dict | None = None,
    table: dict | None = None,
    now: datetime | None = None,
    needs_shell: bool | None = None,
    needs_claude_tool: bool | None = None,
    tier: str | None = None,
    project: str | None = None,
) -> Choice | None:
    try:
        cfg = cfg or load_plans()
        cls = class_for(role, brief, cfg)
        if not cls:
            # Unrouted roles stay on Claude; they still obey a fresh tier gate.
            bucket = next((b for b, v in cfg.get("buckets", {}).items()
                           if v.get("provider") == "anthropic"), None)
            fallback = Plan(Choice("claude", "claude", "", bucket, None, None, None, ""),
                            "", None, "", None, "ok", "", None)
            gated = _tier_plans([fallback], tier, now=now)
            if gated and gated[0].choice.defer:
                return gated[0].choice
            return None
        quotas = quotas if quotas is not None else cached_quotas(cfg)
        skill = skill if skill is not None else load_skill_scores()

        plans = plan(
            cls,
            size=size,
            touches=touches,
            brief=brief,
            host=host,
            cfg=cfg,
            quotas=quotas,
            skill=skill,
            limits=limits,
            table=table,
            now=now,
            needs_shell=needs_shell,
            needs_claude_tool=needs_claude_tool,
            tier=tier,
            worker_role=role,
            project=project,
        )

        if plans and plans[0].choice.defer:
            return plans[0].choice

        # The delegate log keeps why agy was passed over ("agy skipped: needs npm") next to who got the job.
        agy_note = next((p.why for p in plans if p.why.startswith(AGY_SKIP_WHY)), "")

        def picked(p: Plan) -> Choice:
            if agy_note:
                p.choice.reason = f"{p.choice.reason} · {agy_note}"
            return p.choice

        claude_plans = [p for p in plans if _is_claude(p, cfg)]
        every_claude_will_hit = (
            all(p.verdict != "ok" for p in claude_plans)
            if claude_plans
            else not any(p.verdict == "ok" for p in plans)
        )
        if cfg.get("pressure_rule", True):
            for p in plans:
                if p.verdict != "cannot" and "exhausted" not in p.choice.reason:
                    if p.verdict == "ok" or not every_claude_will_hit:
                        p.choice.reason = plan_line(p)
                    else:
                        p.choice.reason = f"no ok candidate, fallback: {p.choice.reason}"
                    return picked(p)
            return None

        for p in plans:
            if p.verdict == "ok":
                p.choice.reason = plan_line(p)
                return picked(p)

        for p in plans:
            if p.verdict != "cannot" and "exhausted" not in p.choice.reason:
                p.choice.reason = f"no ok candidate, fallback: {p.choice.reason}"
                return picked(p)
        return None
    except Exception:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Rank runner candidates by quota and skill")
    parser.add_argument("--role", default="dev_general", help="Job role (e.g. dev_general)")
    parser.add_argument("--host", default="mac", help="Host name (e.g. mac, winbox, contabo)")
    parser.add_argument("--dry-run", action="store_true", help="Dry run routing")
    parser.add_argument("--config", help="Path to plans.yaml")
    parser.add_argument("--pick", metavar="ROLE", help="Pick single runner for worker role (e.g. developer)")
    parser.add_argument("--plan", metavar="ROLE", help="Plan routing for worker role or class")
    parser.add_argument("--size", choices=["S", "M", "L"], help="Task size (S, M, L)")
    parser.add_argument("--needs-shell", action="store_true", help="Task requires arbitrary shell commands")
    args = parser.parse_args()

    cfg = load_plans(args.config)

    if args.plan:
        plans = plan(
            args.plan,
            size=args.size,
            host=args.host,
            cfg=cfg,
            needs_shell=True if args.needs_shell else None,
        )
        for i, p in enumerate(plans, 1):
            print(f"{i}. {plan_line(p)}")
            if p.projection:
                print(f"   {p.projection}")
        return

    if args.pick:
        choice = pick_runner(
            args.pick,
            args.host,
            cfg=cfg,
            needs_shell=True if args.needs_shell else None,
        )
        if choice is not None:
            print(f"runner={choice.runner} model={choice.model} reason={choice.reason}")
        else:
            print("runner=none (stay on claude)")
        return

    quotas = fetch_all_quotas(cfg)
    skill = load_skill_scores()

    budget = usage_budget.load_rows() if cfg.get("router", {}).get("order") == "budget" else None
    choices = rank(args.role, quotas, skill, args.host, cfg, budget=budget)
    if not choices:
        print(f"No available candidates for role {args.role!r} on host {args.host!r}")
        return

    print(f"Ranked candidates for role {args.role!r} on host {args.host!r}:")
    for i, c in enumerate(choices, 1):
        w = f"{c.weekly * 100:.1f}%" if c.weekly is not None else "None"
        d = f"{c.daily * 100:.1f}%" if c.daily is not None else "None"
        s = f"{c.skill:.2f}" if c.skill is not None else "None"
        print(f"{i}. {c.candidate} [weekly: {w}, daily: {d}, skill: {s}] -> {c.reason}")


if __name__ == "__main__":
    main()


REASON_CODES = (
    "tier_no_claude",
    "tier_defer",
    "review",
    "security",
    "silent-wrong",
    "claude-tool",
    "ceo-order",
    "ab-test",
    "box-bound",
    "quota-handoff",
)

JULES_CONFIG_PATH = ROOT / "config" / "jules.yaml"


def load_jules_config(path: Path | str | None = None) -> dict:
    """Load config/jules.yaml safely."""
    import yaml

    p = Path(path) if path else JULES_CONFIG_PATH
    if not p.is_file():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


_OVERRIDE_LINE_RE = re.compile(r"^[ \t]*override:[ \t]*(\S.*)$", re.IGNORECASE)


def _find_override_directive(header_text: str) -> tuple[str, str] | None:
    """Return (line, rest) for the first header line that matches _OVERRIDE_LINE_RE."""
    for line in header_text.splitlines():
        m = _OVERRIDE_LINE_RE.match(line)
        if m:
            return line, m.group(1)
    return None


def reason_code(description: str | None) -> str | None:
    """Extract and validate the override reason code from the description's header."""
    hdr = _description_header(description)
    if not hdr:
        return None
    found = _find_override_directive(hdr)
    if not found:
        return None
    _, rest = found
    tokens = [t for t in re.split(r"[\s:;,.()—–]+", rest) if t]
    if not tokens:
        return None
    tok = tokens[0].lower()
    return tok if tok in REASON_CODES else None


_CODES_STR = ", ".join(REASON_CODES)
_IRON_59_MSG = (
    "IRON §59 rule 7: runner/model_hint pinned by hand. Line 1–5 of the description"
    " (the block before the first blank line; one further down is ignored) must read `override: <code> <why>`."
    f" Codes: {_CODES_STR}."
    " `in-session` is not a code. Or leave runner and model_hint empty and let the router pick."
)


def check_override(task: dict, cfg: dict | None = None) -> str | None:
    """Return a refusal message when a C-level manually pins a runner without a reason.

    Returns None (allow) when:
    - The task's role is not in cfg["role_classes"] (router doesn't handle it).
    - ORG_ROUTER env var is "off" (repair mode).
    - No manual pin is detected.
    - A manual pin is detected but the description's header (the lines before
      the first blank line, max 5) contains a valid reason_code.

    Returns the IRON §59 refusal string otherwise (with invalid token and Jules hint if applicable).
    Never raises: any internal error -> None.
    """
    try:
        import json as _json
        import os as _os
        from lib import config as _lib_config

        if cfg is None:
            cfg = load_plans()

        role = (task.get("role") or "").strip()
        role_classes = cfg.get("role_classes") or {}
        if role not in role_classes:
            return None

        if _os.environ.get("ORG_ROUTER", "").strip().lower() == "off":
            return None

        model_hint = (task.get("model_hint") or "").strip()
        runner = (task.get("runner") or "").strip()
        runner_model = task.get("runner_model")
        delegate_log = task.get("delegate_log") or ""

        # A manual pin is: model_hint non-empty, OR runner non-empty while
        # runner_model is NULL, OR runner == "codex" with runner_model == ""
        # and no "router:" in delegate_log.
        v1_pin = bool(model_hint) or (bool(runner) and runner_model is None)
        # A row that already has a worktree passed this gate at its first delegate; a
        # failure path (timeout, spawn refused) overwrites delegate_log, so its re-delegate
        # must not read as a hand pin for want of the "router:" line.
        codex_hand_pin = (runner == "codex" and runner_model == ""
                          and "router:" not in delegate_log and not task.get("worktree"))
        is_manual_pin = v1_pin or codex_hand_pin
        if not is_manual_pin:
            return None

        desc = task.get("description")
        code = reason_code(desc)
        if code is not None:
            return None

        refusal = _IRON_59_MSG
        hdr = _description_header(desc)
        found = _find_override_directive(hdr) if hdr else None
        if found:
            _, rest = found
            tokens = [t for t in re.split(r"[\s:;,.()—–]+", rest) if t]
            if tokens:
                tok = tokens[0].lower()
                refusal = f'{refusal} "{tok}" is not a reason code.'

        # Jules hint
        try:
            proj_key = task.get("project")
            if proj_key:
                proj = _lib_config.get_project(proj_key)
                j_repo = proj.get("jules_repo")
                if j_repo:
                    j_cfg = load_jules_config()
                    allowed_repos = [
                        r.get("repo")
                        for r in (j_cfg.get("repos") or [])
                        if isinstance(r, dict)
                    ]
                    if j_repo in allowed_repos:
                        touches = task.get("touches")
                        if isinstance(touches, str):
                            try:
                                touches = _json.loads(touches)
                            except Exception:
                                touches = []
                        elif touches is None:
                            touches = []
                        desc_str = desc or ""
                        size = forecast.infer_size(touches, desc_str)
                        if size in ("S", "M"):
                            desc_lower = desc_str.lower()
                            forbidden = (
                                "secret",
                                "token",
                                "credential",
                                "infisical",
                                ".env",
                                "deploy",
                                "prod",
                                "systemctl",
                                "password",
                            )
                            if not any(kw in desc_lower for kw in forbidden):
                                repo_name = j_repo.split("/")[-1]
                                title = task.get("title") or ""
                                jules_line = (
                                    f"Jules can take this (size S/M, allowlisted repo): "
                                    f'python tools/jules.py create --repo {repo_name} --title "{title}" --brief brief.md'
                                )
                                refusal = f"{refusal}\n{jules_line}"
        except Exception:
            pass

        return refusal
    except Exception:
        return None
