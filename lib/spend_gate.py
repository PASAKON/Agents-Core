"""Spend Control gate for Run Inbox cards and paid pipes (CFO/CEO Spend Control §11-§13).

Reads policy from `config/spend-budgets.yaml` (zero hardcoded caps) and live allowance from
`lib.spend_ledger.open_spend_ledger()`.

Graceful offline behavior:
  - When `spend_control.enabled` is false (and `ORG_SPEND_GATE_ON != "1"`) and no ledger DB is
    configured (`ORG_DB_URL` unset, default SQLite absent), Run cards get `budget=None` and
    `PipeSpendReservation` is a pure no-op so offline tests stay 100% green.
  - When enabled (`enabled: true` or `ORG_SPEND_GATE_ON=1`), enforces hard monthly cap,
    day/week room (requiring an approved red grant card via `tools.spend_ledger.verify_grant_card`
    or active grant in `spend_grants`), and optional `refuse_third_redo`.
"""
from __future__ import annotations

import datetime as dt
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "spend-budgets.yaml"
DEFAULT_DB_PATH = ROOT / "state" / "spend_ledger.sqlite3"
LIVE_CHECKOUTS = (Path("/opt/MoonieXHQ/Agents/Core"), Path.home() / "MoonieXHQ" / "Agents" / "Core")
ORG_FLAGS_DIR = Path("/etc/org-flags")
BUDGET_LINE_MAX = 180

_POOL_NAMES = ("usd", "flow_credits", "elevenlabs_chars", "colab_cu", "intel_scraper_usd")
_FLOW_PROVIDERS = frozenset({"google-flow", "flow"})
_COLAB_PROVIDERS = frozenset({"colab", "google-colab"})


class SpendGateRefused(ValueError):
    """Raised when a Run card or paid pipe violates Spend Control policy."""


@dataclass(frozen=True)
class SpendPolicy:
    enabled: bool
    refuse_third_redo: bool
    pools: dict[str, float]


def _parse_yaml_fallback(text: str) -> dict[str, Any]:
    """Minimal stdlib parser for `config/spend-budgets.yaml` when PyYAML is absent."""
    section = ""
    current_pool = ""
    out: dict[str, Any] = {"spend_control": {}, "pools": {}}
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0 and stripped.endswith(":"):
            section = stripped[:-1].strip()
            current_pool = ""
            continue
        if ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if section == "spend_control" and indent >= 2:
            if val.lower() in ("true", "false"):
                out["spend_control"][key] = val.lower() == "true"
            else:
                out["spend_control"][key] = val
        elif section == "pools":
            if indent == 2 and not val:
                current_pool = key
                out["pools"].setdefault(current_pool, {})
            elif indent >= 4 and current_pool and key == "month_cap":
                try:
                    out["pools"][current_pool]["month_cap"] = float(val)
                except ValueError:
                    pass
    return out


def load_policy(
    config_path: str | Path | None = None,
    *,
    env: dict[str, str] | os._Environ[str] | None = None,
    flags_dir: str | Path | None = None,
) -> SpendPolicy:
    path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    eff_env = os.environ if env is None else env
    in_pytest = env is None and flags_dir is None and "PYTEST_CURRENT_TEST" in os.environ
    fdir = Path(flags_dir) if flags_dir is not None else ORG_FLAGS_DIR
    raw: dict[str, Any] = {}
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        try:
            import yaml

            loaded = yaml.safe_load(text) or {}
            raw = loaded if isinstance(loaded, dict) else {}
        except ImportError:
            raw = _parse_yaml_fallback(text)

    sc = raw.get("spend_control") if isinstance(raw.get("spend_control"), dict) else {}
    if in_pytest and config_path is None:
        sc = {}  # a test that names no config must not depend on the live switch, as with the flag files
    enabled = (
        bool(sc.get("enabled", False))
        or str(eff_env.get("ORG_SPEND_GATE_ON") or "").strip() == "1"
        or (not in_pytest and (fdir / "ORG_SPEND_GATE_ON").is_file())
    )
    refuse_third_redo = (
        bool(sc.get("refuse_third_redo", False))
        or str(eff_env.get("ORG_SPEND_REFUSE_THIRD_REDO") or "").strip() == "1"
        or (not in_pytest and (fdir / "ORG_SPEND_REFUSE_THIRD_REDO").is_file())
    )

    pools: dict[str, float] = {}
    raw_pools = raw.get("pools") if isinstance(raw.get("pools"), dict) else {}
    for name, spec in raw_pools.items():
        if isinstance(spec, dict) and spec.get("month_cap") is not None:
            try:
                pools[str(name).strip()] = float(spec["month_cap"])
            except (TypeError, ValueError):
                continue
    return SpendPolicy(enabled=enabled, refuse_third_redo=refuse_third_redo, pools=pools)


def resolve_pool(provider: str, unit: str) -> str | None:
    """Map (provider, unit) to a configured Spend Control pool name."""
    prov = str(provider or "").strip().lower()
    u = str(unit or "").strip().lower()
    if u in _POOL_NAMES:
        return u
    if u == "usd":
        return "usd"
    if prov in _FLOW_PROVIDERS and u == "credits":
        return "flow_credits"
    if prov == "elevenlabs" and u == "credits":
        return "elevenlabs_chars"
    if prov in _COLAB_PROVIDERS and u == "credits":
        return "colab_cu"
    return None


def _clean_budget_text(text: str) -> str:
    """Keep single line, zero banned typography chars, <= BUDGET_LINE_MAX."""
    repl = (
        ("\u2014", "-"),
        ("\u2013", "-"),
        ("\u2026", "..."),
        ("\u00b7", "|"),
        ("\u2018", "'"),
        ("\u2019", "'"),
        ("\u201c", '"'),
        ("\u201d", '"'),
        ("\u2192", "->"),
        ("\u2190", "<-"),
    )
    out = str(text or "")
    for old, new in repl:
        out = out.replace(old, new)
    out = re.sub(r"[\r\n\t]+", " ", out)
    out = re.sub(r" {2,}", " ", out).strip()
    return out[:BUDGET_LINE_MAX]


def format_budget_line(pool: str, allowance: Any) -> str:
    """Format compact Thai budget summary line (zero banned chars, <=180 chars)."""
    avail = float(allowance.available_today)
    week = float(allowance.week_room)
    spent = float(allowance.spent_month)
    cap = float(allowance.month_cap)
    if pool == "usd":
        raw = f"งบวันนี้เหลือ {avail:.2f} USD | สัปดาห์ {week:.2f} USD | เดือน {spent:.2f}/{cap:.2f} USD"
    elif pool == "flow_credits":
        raw = f"งบวันนี้เหลือ {avail:,.0f} credits | สัปดาห์ {week:,.0f} credits | เดือน {spent:,.0f}/{cap:,.0f} credits"
    elif pool == "elevenlabs_chars":
        raw = f"งบวันนี้เหลือ {avail:,.0f} chars | สัปดาห์ {week:,.0f} chars | เดือน {spent:,.0f}/{cap:,.0f} chars"
    elif pool == "colab_cu":
        raw = f"งบวันนี้เหลือ {avail:.2f} CU | สัปดาห์ {week:.2f} CU | เดือน {spent:.2f}/{cap:.2f} CU"
    else:
        raw = f"งบวันนี้เหลือ {avail:g} {pool} | สัปดาห์ {week:g} {pool} | เดือน {spent:g}/{cap:g} {pool}"
    return _clean_budget_text(raw)


def org_checkout_root() -> Path | None:
    """The checkout that holds scripts/hub/org-python.sh, or None.

    A `--script` Run card runs from a temp tree with only the commit's .py/.yaml/.toml files, so ROOT
    has no shell wrapper there. The ledger then goes through this host's own checkout.
    """
    for root in (ROOT, *LIVE_CHECKOUTS):
        if (root / "scripts" / "hub" / "org-python.sh").is_file():
            return root
    return None


class _OrgPythonLedgerProxy:
    """Bridge ledger calls via scripts/hub/org-python.sh when caller shell lacks ORG_DB_URL.

    Both bare `.venv/bin/python tools/ask_run.py` calls and paid pipes executed inside a
    Run Inbox pty (`PATH/HOME/LANG/TERM` only) lack `ORG_DB_URL` in their direct environment;
    delegating only the ledger RPC into `org-python.sh` keeps `ORG_DB_URL` isolated inside the
    short-lived hub wrapper subprocess.
    """

    def __init__(self, org_python_sh: Path | None = None) -> None:
        self.cwd = None if org_python_sh else (org_checkout_root() or ROOT)
        self.org_python_sh = org_python_sh or (self.cwd / "scripts" / "hub" / "org-python.sh")

    def _call(self, method: str, payload: dict[str, Any]) -> Any:
        import json
        import subprocess
        from lib.spend_ledger import SpendRuleError

        sub_env = {**os.environ, "_SPEND_GATE_SUBPROC": "1"}
        if self.cwd is not None:
            sub_env.pop("PYTHONPATH", None)  # the RPC runs that checkout's code, never the card's temp tree
        r = subprocess.run(
            ["bash", str(self.org_python_sh), "-m", "lib.spend_gate", "--rpc", method],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=30,
            env=sub_env,
            cwd=self.cwd,
        )
        raw = (r.stdout or "").strip()
        last_line = raw.splitlines()[-1] if raw else ""
        try:
            resp = json.loads(last_line) if last_line else None
        except ValueError:
            resp = None
        if isinstance(resp, dict):
            if resp.get("ok") is True:
                return resp.get("result")
            err = str(resp.get("error") or "spend_rpc_failed")
            if resp.get("rule_error"):
                raise SpendRuleError(err)
            raise SpendGateRefused(f"spend_ledger_unavailable: {err}")
        detail = (r.stderr or raw or f"exit {r.returncode}").strip()[:200]
        raise SpendGateRefused(f"spend_ledger_unavailable: org-python bridge failed ({detail})")

    def allowance(self, unit: str, month_cap: float, *, now: dt.datetime | None = None, lane: str | None = None) -> Any:
        from lib.spend_ledger import AllowanceSnapshot

        res = self._call(
            "allowance",
            {
                "unit": unit,
                "month_cap": float(month_cap),
                "now": now.isoformat() if isinstance(now, dt.datetime) else None,
                "lane": lane,
            },
        )
        return AllowanceSnapshot(**res)

    def record_grant(
        self,
        *,
        card_id: str,
        lane: str,
        unit: str,
        amount: float,
        granted_at: dt.datetime,
        expires_at: dt.datetime,
        scope: str = "day",
    ) -> str:
        return str(
            self._call(
                "record_grant",
                {
                    "card_id": card_id,
                    "lane": lane,
                    "unit": unit,
                    "amount": float(amount),
                    "granted_at": granted_at.isoformat(),
                    "expires_at": expires_at.isoformat(),
                    "scope": scope,
                },
            )
        )

    def reserve(self, **kwargs: Any) -> str:
        payload = dict(kwargs)
        if isinstance(payload.get("now"), dt.datetime):
            payload["now"] = payload["now"].isoformat()
        return str(self._call("reserve", payload))

    def settle(self, spend_id: str, settled_amount: float, *, now: dt.datetime | None = None) -> None:
        self._call(
            "settle",
            {
                "spend_id": spend_id,
                "settled_amount": float(settled_amount),
                "now": now.isoformat() if isinstance(now, dt.datetime) else None,
            },
        )

    def release(self, spend_id: str, *, now: dt.datetime | None = None) -> None:
        self._call(
            "release",
            {
                "spend_id": spend_id,
                "now": now.isoformat() if isinstance(now, dt.datetime) else None,
            },
        )

    def close(self) -> None:
        return None


def _can_bridge_via_org_python(env: dict[str, str] | os._Environ[str] | None) -> bool:
    if env is not None or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    if str(os.environ.get("_SPEND_GATE_SUBPROC") or "").strip() == "1":
        return False
    if org_checkout_root() is None:
        return False
    return (
        Path("/etc/infisical/contabo.env").is_file()
        or (Path.home() / ".config" / "mooniex" / "org-db.env").is_file()
        or bool(str(os.environ.get("MOONIEX_ORG_DB_URL_FILE") or "").strip())
    )


def _maybe_open_ledger(
    *,
    ledger: Any = None,
    db_path: str | Path | None = None,
    env: dict[str, str] | os._Environ[str] | None = None,
) -> tuple[Any, bool]:
    if ledger is not None:
        return ledger, False
    from lib.spend_ledger import open_spend_ledger

    eff_env = os.environ if env is None else env
    if db_path is not None:
        return open_spend_ledger(db_path), True
    if str(eff_env.get("ORG_DB_URL") or "").strip():
        return open_spend_ledger(), True
    if DEFAULT_DB_PATH.is_file():
        return open_spend_ledger(DEFAULT_DB_PATH), True
    if _can_bridge_via_org_python(env):
        return _OrgPythonLedgerProxy(), True
    return None, False


def _infer_lane(lane: str | None = None, env: dict[str, str] | os._Environ[str] | None = None) -> str:
    eff_env = os.environ if env is None else env
    cand = str(lane or eff_env.get("ORG_PH_LANE") or eff_env.get("CXO_ROLE") or "").strip().lower()
    if cand in ("cto", "cmo", "coo", "cfo", "cgo", "shared"):
        return cand
    return "shared"


def _infer_actor(reserved_by: str | None = None, env: dict[str, str] | os._Environ[str] | None = None) -> str:
    eff_env = os.environ if env is None else env
    if reserved_by and str(reserved_by).strip():
        return str(reserved_by).strip()
    role = str(eff_env.get("CXO_ROLE") or eff_env.get("WORKER_ROLE") or "pipe").strip()
    sid = str(eff_env.get("CXO_SESSION_ID") or eff_env.get("WORKER_TASK_ID") or "local").strip()
    return f"{role}-{sid}"


def _parse_iso_dt(val: Any) -> dt.datetime | None:
    if isinstance(val, dt.datetime):
        return val if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)
    raw = str(val or "").strip()
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _parse_grant_meta(
    rec: dict[str, Any],
    *,
    fallback_amount: float,
    fallback_lane: str,
    fallback_time: dt.datetime,
) -> tuple[float, str, str, dt.datetime]:
    """Extract (amount, scope, lane, approved_at) from a verified Run Inbox grant card."""
    raw_fields = rec.get("fields")
    fields: dict[str, Any] = {}
    if isinstance(raw_fields, str):
        try:
            import json
            parsed = json.loads(raw_fields)
            if isinstance(parsed, dict):
                fields = parsed
        except ValueError:
            fields = {}
    elif isinstance(raw_fields, dict):
        fields = raw_fields
    fields_text = " ".join(str(v) for v in fields.values() if v is not None)
    command = str(rec.get("command") or "")
    spend = rec.get("spend") if isinstance(rec.get("spend"), dict) else {}

    amount: float | None = None
    if spend.get("cap") is not None or spend.get("amount") is not None:
        raw_amt = spend.get("cap") if spend.get("cap") is not None else spend.get("amount")
        try:
            amount = float(raw_amt)
        except (TypeError, ValueError):
            amount = None
    if amount is None:
        m = re.search(r"\bgrant\s+(\d+(?:\.\d+)?)\s+[a-z_]+\b", f"{fields_text} {command}", re.IGNORECASE)
        if m:
            amount = float(m.group(1))
    if amount is None:
        m = re.search(r"--(?:amount|cap)\s+(\d+(?:\.\d+)?)\b", command, re.IGNORECASE)
        if m:
            amount = float(m.group(1))
    if amount is None or amount <= 0:
        amount = float(fallback_amount)

    scope = "day"
    ms = re.search(r"\bscope=(day|week)\b|--scope\s+(day|week)\b", f"{fields_text} {command}", re.IGNORECASE)
    if ms:
        scope = (ms.group(1) or ms.group(2) or "day").lower()

    card_lane = str(rec.get("lane") or "").strip().lower()
    if not card_lane:
        ml = re.search(r"\blane=([a-z]+)\b|--lane\s+([a-z]+)\b", f"{fields_text} {command}", re.IGNORECASE)
        if ml:
            card_lane = (ml.group(1) or ml.group(2) or "").lower()
    if card_lane not in ("cto", "cmo", "coo", "cfo", "cgo", "shared"):
        card_lane = fallback_lane

    approved_at = (
        _parse_iso_dt(rec.get("approved_at"))
        or _parse_iso_dt(rec.get("finished_at"))
        or _parse_iso_dt(rec.get("created_at"))
        or fallback_time
    )
    return amount, scope, card_lane, approved_at


def check_runcard_spend(
    provider: str,
    unit: str,
    cap: float,
    *,
    grant_card_id: str | None = None,
    lane: str | None = None,
    ledger: Any = None,
    config_path: str | Path | None = None,
    db_path: str | Path | None = None,
    env: dict[str, str] | os._Environ[str] | None = None,
    now: dt.datetime | None = None,
    card_fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> str | None:
    """Return formatted live budget line for a Run card, and enforce caps when enabled.

    Returns `None` cleanly when no pool matches or when enforcement is OFF and no ledger exists.
    Raises `SpendGateRefused` when enforcement is ON and a cap/grant rule fails.
    """
    cur_now = now or dt.datetime.now(dt.timezone.utc)
    eff_env = os.environ if env is None else env
    eff_lane = _infer_lane(lane, env=env)
    from lib import cawo_policy
    cawo_policy.check_spend(lane, action="create spend card")
    cawo_policy.check_spend(eff_lane, action="create spend card")
    cawo_policy.check_spend(eff_env.get("CXO_ROLE"), action="create spend card")

    pool = resolve_pool(provider, unit)
    if pool is None:
        return None
    policy = load_policy(config_path, env=env)
    month_cap = policy.pools.get(pool)
    if month_cap is None:
        return None

    led, should_close = _maybe_open_ledger(ledger=ledger, db_path=db_path, env=env)
    if led is None:
        if policy.enabled:
            raise SpendGateRefused(
                "spend_ledger_unavailable: no ORG_DB_URL here; run it as: bash scripts/hub/org-python.sh <script> <args>"
            )
        return None

    try:
        allowance = led.allowance(pool, month_cap, now=cur_now, lane=eff_lane)
        budget_line = format_budget_line(pool, allowance)
        if not policy.enabled:
            return budget_line

        cap_f = float(cap)
        if cap_f > allowance.month_room + 1e-9:
            raise SpendGateRefused(
                f"spend_over_month_cap: cap {cap_f:g} exceeds remaining month room "
                f"{allowance.month_room:g} for {pool}"
            )

        if cap_f > allowance.available_today + 1e-9:
            gid = str(grant_card_id or "").strip()
            if gid:
                from lib.spend_ledger import SpendRuleError, day_end_bkk, week_end_bkk
                from tools.spend_ledger import verify_grant_card

                try:
                    rec = verify_grant_card(
                        gid,
                        unit=pool,
                        amount=cap_f,
                        lane=eff_lane if eff_lane != "shared" else None,
                        fetcher=card_fetcher,
                    )
                except SpendRuleError as exc:
                    raise SpendGateRefused(
                        f"spend_needs_grant_card: grant card verification failed ({exc})"
                    ) from exc

                grant_amount, grant_scope, grant_lane, approved_at = _parse_grant_meta(
                    rec,
                    fallback_amount=cap_f,
                    fallback_lane=eff_lane,
                    fallback_time=cur_now,
                )
                expires_at = day_end_bkk(approved_at) if grant_scope == "day" else week_end_bkk(approved_at)
                if cur_now >= expires_at:
                    raise SpendGateRefused(
                        f"spend_grant_expired: grant card {gid} expired at {expires_at.isoformat()}"
                    )
                try:
                    led.record_grant(
                        card_id=gid,
                        lane=grant_lane,
                        unit=pool,
                        amount=grant_amount,
                        granted_at=approved_at,
                        expires_at=expires_at,
                        scope=grant_scope,
                    )
                except SpendRuleError as exc:
                    if "duplicate grant" not in str(exc).lower():
                        raise SpendGateRefused(
                            f"spend_needs_grant_card: cannot record grant card ({exc})"
                        ) from exc

                allowance = led.allowance(pool, month_cap, now=cur_now, lane=eff_lane)
                budget_line = format_budget_line(pool, allowance)
                if cap_f > allowance.available_today + 1e-9:
                    raise SpendGateRefused(
                        f"spend_grant_exhausted: grant card {gid} exhausted or insufficient "
                        f"(available {allowance.available_today:g}, need {cap_f:g} {pool})"
                    )
                return budget_line

            raise SpendGateRefused(
                "spend_needs_grant_card: day/week room full, raise grant card via "
                f"tools/spend_ledger.py grant-prepare --lane {eff_lane} --unit {pool} --amount {cap_f:g}"
            )

        return budget_line
    finally:
        if should_close and hasattr(led, "close"):
            led.close()


class PipeSpendReservation:
    """Lifecycle wrapper for paid pipes: reserve -> settle(actual) / release().

    No-op when `spend_control.enabled` is false (and `ORG_SPEND_GATE_ON != "1"`) and no
    explicit `ledger` / `db_path` is passed and no `ORG_DB_URL` is configured.
    """

    def __init__(
        self,
        *,
        provider: str,
        unit: str,
        amount: float,
        reserved_by: str | None = None,
        lane: str | None = None,
        card_id: str | None = None,
        episode_id: str | None = None,
        redo_of: str | None = None,
        ledger: Any = None,
        config_path: str | Path | None = None,
        db_path: str | Path | None = None,
        env: dict[str, str] | os._Environ[str] | None = None,
        now: dt.datetime | None = None,
    ) -> None:
        self.provider = str(provider or "").strip().lower()
        self.raw_unit = str(unit or "").strip().lower()
        self.pool = resolve_pool(self.provider, self.raw_unit)
        self.amount = float(amount)
        self.reserved_by = _infer_actor(reserved_by, env=env)
        self._raw_lane = lane
        self.lane = _infer_lane(lane, env=env)
        self.card_id = card_id or (os.environ if env is None else env).get("RUN_CARD_ID") or None
        self.episode_id = episode_id
        self.redo_of = redo_of
        self._ledger_arg = ledger
        self._config_path = config_path
        self._db_path = db_path
        self._env = env
        self._now = now
        self._ledger: Any = None
        self._owns_ledger = False
        self.spend_id: str | None = None
        self._closed_state: str | None = None

    def reserve(self) -> str | None:
        eff_env = os.environ if self._env is None else self._env
        from lib import cawo_policy
        cawo_policy.check_spend(self._raw_lane, action="reserve pipe spend")
        cawo_policy.check_spend(self.lane, action="reserve pipe spend")
        cawo_policy.check_spend(self.reserved_by, action="reserve pipe spend")
        cawo_policy.check_spend(eff_env.get("CXO_ROLE"), action="reserve pipe spend")
        if self.pool is None or self.amount < 0:
            return None
        policy = load_policy(self._config_path, env=self._env)
        has_configured_ledger = (
            self._ledger_arg is not None
            or self._db_path is not None
            or bool(str(eff_env.get("ORG_DB_URL") or "").strip())
        )
        if not policy.enabled and not has_configured_ledger:
            return None

        led, owns = _maybe_open_ledger(ledger=self._ledger_arg, db_path=self._db_path, env=self._env)
        if led is None:
            if policy.enabled:
                raise SpendGateRefused(
                    "spend_ledger_unavailable: cannot reserve paid pipe spend without ledger"
                )
            return None

        self._ledger = led
        self._owns_ledger = owns
        month_cap = policy.pools.get(self.pool)
        from lib.spend_ledger import SpendRuleError

        try:
            self.spend_id = led.reserve(
                lane=self.lane,
                provider=self.provider,
                unit=self.pool,
                reserved_amount=self.amount,
                reserved_by=self.reserved_by,
                card_id=self.card_id,
                episode_id=self.episode_id,
                redo_of=self.redo_of,
                now=self._now,
                month_cap=month_cap,
                enforce_budget=policy.enabled,
                refuse_third_redo=policy.refuse_third_redo,
            )
        except SpendRuleError as exc:
            self._close_ledger()
            raise SpendGateRefused(str(exc)) from exc
        return self.spend_id

    def settle(self, actual_amount: float) -> None:
        if not self.spend_id or self._closed_state is not None or self._ledger is None:
            return
        try:
            self._ledger.settle(self.spend_id, float(actual_amount), now=self._now)
            self._closed_state = "settled"
        finally:
            self._close_ledger()

    def release(self) -> None:
        if not self.spend_id or self._closed_state is not None or self._ledger is None:
            return
        try:
            self._ledger.release(self.spend_id, now=self._now)
            self._closed_state = "released"
        finally:
            self._close_ledger()

    def _close_ledger(self) -> None:
        if self._owns_ledger and self._ledger is not None and hasattr(self._ledger, "close"):
            try:
                self._ledger.close()
            except Exception:
                pass
        self._owns_ledger = False

    def __enter__(self) -> "PipeSpendReservation":
        self.reserve()
        return self

    def __exit__(self, exc_type: Any, _exc: Any, _tb: Any) -> None:
        if exc_type is not None and self._closed_state is None:
            self.release()
        elif self._closed_state is None:
            self._close_ledger()


def _run_rpc_cli(argv: list[str] | None = None) -> int:
    import argparse
    from dataclasses import asdict
    import json
    import sys
    from lib.spend_ledger import SpendRuleError, open_spend_ledger

    ap = argparse.ArgumentParser(description="Internal spend_gate RPC bridge for org-python.sh")
    ap.add_argument("--rpc", required=True, choices=("allowance", "record_grant", "reserve", "settle", "release"))
    ap.add_argument("--db-path", default=None)
    args = ap.parse_args(argv)

    payload = json.loads(sys.stdin.read() or "{}")
    db_arg = args.db_path or os.environ.get("_SPEND_GATE_TEST_DB_PATH") or None
    led = open_spend_ledger(db_arg) if db_arg else open_spend_ledger()
    try:
        if args.rpc == "allowance":
            snap = led.allowance(
                payload["unit"],
                float(payload["month_cap"]),
                now=_parse_iso_dt(payload.get("now")),
                lane=payload.get("lane"),
            )
            res: Any = asdict(snap)
        elif args.rpc == "record_grant":
            res = led.record_grant(
                card_id=payload["card_id"],
                lane=payload["lane"],
                unit=payload["unit"],
                amount=float(payload["amount"]),
                granted_at=_parse_iso_dt(payload["granted_at"]) or dt.datetime.now(dt.timezone.utc),
                expires_at=_parse_iso_dt(payload["expires_at"]) or dt.datetime.now(dt.timezone.utc),
                scope=payload.get("scope") or "day",
            )
        elif args.rpc == "reserve":
            kw = dict(payload)
            kw["now"] = _parse_iso_dt(kw.get("now"))
            res = led.reserve(**kw)
        elif args.rpc == "settle":
            led.settle(payload["spend_id"], float(payload["settled_amount"]), now=_parse_iso_dt(payload.get("now")))
            res = True
        elif args.rpc == "release":
            led.release(payload["spend_id"], now=_parse_iso_dt(payload.get("now")))
            res = True
        else:
            raise ValueError(f"unknown rpc {args.rpc}")
        print(json.dumps({"ok": True, "result": res}))
        return 0
    except SpendRuleError as exc:
        print(json.dumps({"ok": False, "rule_error": True, "error": str(exc)}))
        return 2
    except Exception as exc:
        print(json.dumps({"ok": False, "rule_error": False, "error": str(exc)}))
        return 1
    finally:
        if hasattr(led, "close"):
            led.close()


if __name__ == "__main__":
    raise SystemExit(_run_rpc_cli())
