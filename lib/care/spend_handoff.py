"""Off-by-default spend-halt detection and deduplicated human-handoff alerts for Care / LuNar.

Implements Spend Control §11 Item E (CEO Q-20261225-2348-b216):
- Default behavior is 100% unchanged while neither ``ORG_SPEND_STOP_PROVIDERS`` nor
  ``state/spend_guard/provider_halt.json`` exists (and no provider returns HTTP 402).
- When a provider (``gemini``, ``openrouter``, or ``all``) is halted or returns HTTP 402,
  callers raise ``SpendHaltedError`` instead of silently dropping or answering a customer
  message, leave the customer row pending for a human, and emit ONE deduplicated urgent
  ``blocker`` alert to ``coo`` per ``(channel, providers)`` cooldown window.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HALT_FILE = REPO_ROOT / "state" / "spend_guard" / "provider_halt.json"
DEFAULT_COOLDOWN_S = 3600.0
_KNOWN_PROVIDERS = frozenset({"gemini", "openrouter", "all"})


class SpendHaltedError(RuntimeError):
    """Raised when customer-facing LLM calls are stopped by budget/halt control or HTTP 402."""

    def __init__(
        self,
        providers: Sequence[str],
        reason: str = "spend_halted",
        detail: str = "",
    ) -> None:
        cleaned = tuple(dict.fromkeys(str(p).strip().lower() for p in (providers or ()) if str(p).strip()))
        self.providers: tuple[str, ...] = cleaned or ("all",)
        self.reason = str(reason or "spend_halted").strip()
        self.detail = str(detail or "").strip()[:320]
        super().__init__(
            f"spend_halted({','.join(self.providers)}): {self.reason}"
            + (f" [{self.detail}]" if self.detail else "")
        )


def resolve_halt_file(
    *,
    env: Mapping[str, str] | None = None,
    halt_file: str | Path | None = None,
) -> Path:
    if halt_file is not None:
        return Path(halt_file)
    eff_env = os.environ if env is None else env
    raw = str(eff_env.get("ORG_SPEND_HALT_FILE") or "").strip()
    if raw:
        return Path(raw)
    return DEFAULT_HALT_FILE


def get_halted_providers(
    *,
    env: Mapping[str, str] | None = None,
    halt_file: str | Path | None = None,
) -> tuple[frozenset[str], str]:
    """Return ``(halted_set, reason)``; empty set when halt switch is off/absent.

    Fail-closed ONLY when a halt file explicitly exists on disk and cannot be parsed.
    """
    eff_env = os.environ if env is None else env
    halted: set[str] = set()
    reasons: list[str] = []

    raw_env = str(eff_env.get("ORG_SPEND_STOP_PROVIDERS") or "").strip().lower()
    if raw_env:
        for token in raw_env.split(","):
            tok = token.strip()
            if tok:
                halted.add(tok)
        if halted:
            reasons.append("env:ORG_SPEND_STOP_PROVIDERS")

    path = resolve_halt_file(env=eff_env, halt_file=halt_file)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            # Fail closed if an operator placed a halt file that is corrupted.
            return frozenset({"all"}), "halt_file_unreadable"
        if not isinstance(data, dict):
            return frozenset({"all"}), "halt_file_invalid"
        if data.get("halted") is True:
            halted.add("all")
        for key in ("halted_providers", "providers"):
            raw_list = data.get(key)
            if isinstance(raw_list, list):
                for item in raw_list:
                    tok = str(item or "").strip().lower()
                    if tok:
                        halted.add(tok)
        file_reason = str(data.get("reason") or "").strip()
        if halted and file_reason:
            reasons.append(file_reason)
        elif halted:
            reasons.append(f"halt_file:{path.name}")

    return frozenset(halted), "; ".join(reasons)


def is_provider_halted(
    provider: str,
    *,
    env: Mapping[str, str] | None = None,
    halt_file: str | Path | None = None,
) -> tuple[bool, str]:
    halted, reason = get_halted_providers(env=env, halt_file=halt_file)
    p = str(provider or "").strip().lower()
    if "all" in halted or (p and p in halted):
        return True, reason or "spend_halted"
    return False, ""


def format_spend_handoff_alert(
    *,
    channel: str,
    providers: Sequence[str],
    reason: str,
    detail: str = "",
) -> str:
    prov_txt = ",".join(dict.fromkeys(str(p).strip().lower() for p in (providers or ("all",)) if str(p).strip()))
    line = (
        f"blocker · urgent · [{channel}] Customer chat paused for human handoff: "
        f"LLM provider(s) {prov_txt} halted ({reason}). "
        "Customer messages remain pending/unanswered (not silently dropped). "
        "Please reply manually or clear spend halt after CFO/CEO review."
    )
    if detail:
        line += f" Detail: {detail[:180]}"
    return line


def _default_send_cos_blocker(message: str) -> dict[str, Any]:
    cmd = [
        "bash",
        str(REPO_ROOT / "scripts" / "hub" / "org-python.sh"),
        "-m",
        "tools.send_to_cxo",
        "--kind",
        "blocker",
        "--prio",
        "urgent",
        "--subject",
        "Spend halt: customer chat needs human handoff",
        "coo",
        message,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    return {"ok": proc.returncode == 0, "rc": proc.returncode}


_default_send_coo_blocker = _default_send_cos_blocker


def _load_alert_state(state_file: Path) -> dict[str, float]:
    if not state_file.is_file():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, float] = {}
    for k, v in data.items():
        try:
            out[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def _save_alert_state(state_file: Path, state: Mapping[str, float]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(state_file.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(state), sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, state_file)


def notify_spend_handoff_once(
    *,
    state_file: str | Path,
    channel: str,
    providers: Sequence[str],
    reason: str,
    detail: str = "",
    cooldown_s: float = DEFAULT_COOLDOWN_S,
    now_ts: float | None = None,
    dry_run: bool = False,
    sender: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Emit at most one urgent COO handoff alert per ``(channel, providers)`` within ``cooldown_s``."""
    prov_key = ",".join(sorted({str(p).strip().lower() for p in (providers or ("all",)) if str(p).strip()}))
    key = f"{channel}:{prov_key}"
    now = time.time() if now_ts is None else float(now_ts)
    sf = Path(state_file)
    state = _load_alert_state(sf)
    last_ts = state.get(key)
    if last_ts is not None and (now - last_ts) < float(cooldown_s):
        return {"sent": False, "deduped": True, "key": key, "last_sent_ts": last_ts}

    message = format_spend_handoff_alert(
        channel=channel,
        providers=providers,
        reason=reason,
        detail=detail,
    )
    if dry_run and sender is None:
        return {"sent": False, "deduped": False, "dry_run": True, "key": key, "message": message}

    send_fn = _default_send_cos_blocker if sender is None else sender
    delivery = send_fn(message)
    delivered_ok = bool(delivery.get("ok")) if isinstance(delivery, Mapping) else bool(delivery)
    if not delivered_ok:
        return {"sent": False, "deduped": False, "key": key, "message": message, "delivery": delivery}
    state[key] = now
    _save_alert_state(sf, state)
    return {"sent": True, "deduped": False, "key": key, "message": message, "delivery": delivery}
