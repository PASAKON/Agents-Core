"""ORG-283133 S5 PR 3 (Review 1): shared worker-end guard, plus library-only helpers
(not enforced yet; PR 3b callers listed in PR text): `should_retry`, `phase_timeout_s`,
`hung_turn_action`, `validate_checkpoint_epoch`, `missing_as_null`.

Volatile thresholds live in `config/job-lifecycle.yaml`. Zero paid APIs, $0.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import yaml

ROOT = Path(__file__).resolve().parent.parent
POLICY_PATH = ROOT / "config" / "job-lifecycle.yaml"
_DEFAULT_TRANSIENT = frozenset({"429_per_min", "timeout"})
_DEFAULT_HARD_STOP = frozenset({
    "cap_reached", "http_402", "third_redo", "login_needed",
    "money_diff_over_0_05", "unknown_paid_fault",
})


@lru_cache(maxsize=1)
def lifecycle_policy(path: Path | None = None) -> dict[str, Any]:
    p = path or POLICY_PATH
    if not p.is_file():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def phase_timeout_s(phase: str, *, policy: dict[str, Any] | None = None) -> int:
    """Return configured per-phase timeout in seconds (never one flat limit)."""
    pol = policy if policy is not None else lifecycle_policy()
    table = pol.get("phase_timeouts_s") or {}
    key = (phase or "default").strip().lower()
    if key in table:
        return int(table[key])
    return int(table.get("default", 900))


def should_retry(
    error_kind: str,
    *,
    attempt: int,
    is_paid: bool = False,
    money_diff_usd: float = 0.0,
    policy: dict[str, Any] | None = None,
) -> tuple[bool, int, str]:
    """Decide `(retry_allowed, wait_s, reason)` for a failed job attempt.

    - Passing faults (`429_per_min`, `timeout`): max 3 retries with growing backoff.
    - Hard-stop (`cap_reached`, `http_402`, `third_redo`, `login_needed`,
      money diff > $0.05): 0 retries.
    - Unknown fault on a paid call: 0 retries (never blind-repeat a paid call!).
    """
    pol = policy if policy is not None else lifecycle_policy()
    rcfg = pol.get("retry") or {}
    max_retries = int(rcfg.get("max_transient_retries", 3))
    backoff = list(rcfg.get("backoff_s") or [5, 15, 45])
    floor_usd = float(rcfg.get("money_diff_floor_usd", 0.05))
    transient = set(rcfg.get("transient_kinds") or _DEFAULT_TRANSIENT)
    hard_stop = set(rcfg.get("hard_stop_kinds") or _DEFAULT_HARD_STOP)

    kind = (error_kind or "").strip().lower()
    if abs(float(money_diff_usd or 0.0)) > floor_usd:
        return False, 0, "money_diff_over_floor"
    if kind in hard_stop:
        return False, 0, f"hard_stop:{kind}"
    if kind not in transient:
        if is_paid:
            return False, 0, "unknown_paid_fault"
        return False, 0, f"non_transient:{kind or 'unknown'}"
    if attempt >= max_retries:
        return False, 0, f"max_retries_reached:{max_retries}"
    wait_s = int(backoff[min(max(0, attempt), len(backoff) - 1)])
    return True, wait_s, f"transient_retry:{attempt + 1}/{max_retries}"


def may_end_worker(
    task: dict[str, Any],
    *,
    owner_accepted: bool = False,
    open_tasks: int | None = None,
    process_busy: bool | None = None,
    remote_pid_alive: bool | None = None,
    host_reachable: bool = True,
    waiting_permission: bool = False,
    owner_rate_limited: bool = False,
    owner_idle: bool = False,
    network_fault: bool = False,
    on_demand: bool | None = None,
) -> tuple[bool, str]:
    """ONE shared guard answering 'may this worker/room be ended?' (ORG-283133 S5 PR 3).

    Used by BOTH `runners/watchdog.py` (`_reap_finished_workers`) AND
    `tools/lane_worker.py` (`cmd_close`).

    Invariants (Review 1):
      - `release_state` ALWAYS wins over `status`: when `release_state` is set and
        is not `'accepted'`, the answer is `(False, ...)` regardless of `status`.
        Only an empty/NULL `release_state` (pre-S5 rows) falls back to `status`.
      - `process_busy=True` refuses; `process_busy=None` means "not inspected" (honest).
      - Idle / rate-limited C-level, wait for permission, or network fault NEVER closes a room.
      - Timeout alone is NEVER approval!
      - Unreachable host = unknown = keep the room and alert.
      - `on_demand` is read from the session/task record field (NEVER matched by project name
        like `CtoTools`/`CtoDesk`!).
    """
    if not host_reachable:
        return False, "host_unreachable_unknown"
    if network_fault:
        return False, "network_fault_keep_room"
    if waiting_permission:
        return False, "waiting_permission_keep_room"
    if owner_rate_limited:
        return False, "owner_rate_limited_keep_room"
    if owner_idle:
        return False, "owner_idle_keep_room"

    status = str((task or {}).get("status") or "").strip().lower()
    raw_rs = (task or {}).get("release_state")
    release_state = str(raw_rs).strip().lower() if raw_rs is not None else ""
    role = str((task or {}).get("role") or (task or {}).get("owner_role") or "").strip().lower()
    eff_on_demand = bool((task or {}).get("on_demand")) if on_demand is None else bool(on_demand)

    if open_tasks is not None and open_tasks > 0:
        return False, f"open_tasks_remaining:{open_tasks}"
    if process_busy is True:
        return False, "process_busy"
    if remote_pid_alive is True:
        return False, "process_still_alive"

    # Rule 2 (Review 1): release_state wins over status whenever set!
    if release_state and release_state != "accepted" and not owner_accepted:
        return False, f"release_state_not_accepted:{release_state}"

    accepted = bool(owner_accepted or release_state == "accepted" or (not release_state and status == "merged"))

    # A review/pending_accept job has NO owner decision yet — timeout is NEVER approval!
    if status == "review" and not accepted:
        return False, "awaiting_owner_acceptance"
    if status in ("in_progress", "pending", "queued_remote", "rate_limited", "stalled") and not accepted:
        return False, f"unfinished_status:{status}"

    # On-demand Project Head (carried as record field, never by name):
    # closes ONLY when accepted + 0 open tasks + process stopped.
    if role == "project_head":
        if not eff_on_demand:
            return False, "project_head_not_on_demand"
        if not accepted:
            return False, "on_demand_not_accepted"
        if remote_pid_alive is None:
            return False, "process_state_unknown"
        return True, "on_demand_forgotten"

    if accepted:
        return True, "accepted_and_idle"
    if status in ("done", "closed", "cancelled", "failed"):
        return True, f"terminal:{status}"
    return False, f"not_closable:{status or 'unknown'}"


def hung_turn_action(
    idle_s: float,
    *,
    state_probe_fn: Callable[[], dict[str, Any]],
    wake_fn: Callable[[dict[str, Any]], bool],
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """No progress for 10 min: read state FIRST (ledger, card, Drive id), THEN wake once.

    Never blind-repeats a paid call.
    """
    pol = policy if policy is not None else lifecycle_policy()
    limit_s = int((pol.get("hung_turn") or {}).get("no_progress_s", 600))
    if idle_s < limit_s:
        return {"action": "wait", "woke": False, "idle_s": idle_s}
    state = state_probe_fn() or {}
    if state.get("paid_in_flight") or state.get("pending_card"):
        return {"action": "hold_do_not_replay_paid", "woke": False, "state": state}
    woke = bool(wake_fn(state))
    return {"action": "probed_and_woke" if woke else "probed_wake_failed", "woke": woke, "state": state}


def validate_checkpoint_epoch(
    current_boot_id: str,
    current_epoch: int,
    incoming_boot_id: str,
    incoming_epoch: int,
) -> tuple[bool, str]:
    """Refuse stale checkpoint writes from an old lease epoch or superseded boot."""
    if incoming_epoch < current_epoch:
        return False, f"stale_epoch:{incoming_epoch}<{current_epoch}"
    if incoming_epoch == current_epoch and current_boot_id and incoming_boot_id and incoming_boot_id != current_boot_id:
        return False, f"boot_id_mismatch:{incoming_boot_id}!={current_boot_id}"
    return True, "ok"


def missing_as_null(value: Any) -> Any:
    """Missing data is explicitly `None` (JSON `null`), never a fake `0`."""
    if value is None or value == "" or value == "missing":
        return None
    return value


def current_boot_id() -> str:
    """Best-effort Linux boot_id for power-loss recovery checkpoints."""
    p = Path("/proc/sys/kernel/random/boot_id")
    try:
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return f"pid-{os.getpid()}"
