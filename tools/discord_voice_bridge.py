#!/usr/bin/env python3
"""CLI, zero-model snapshot reader, idle-only CXO advisory bridge, and edge-tts wrapper for T007 Phase 1."""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.discord_voice_guard import (  # noqa: E402
    ADVISORY_PREFIX,
    ALLOWED_MODELS,
    BOT_PROFILES,
    COLAB_VOICE_ENABLED,
    CXO_ROLES,
    CXO_WAKE_COOLDOWN_S,
    DEFAULT_BRIDGE_DIR,
    MAX_CONTEXT_TURNS,
    MONTHLY_LIST_CREDIT_CAP_USD,
    REAL_CASH_CAP_USD,
    HourlyCallLimiter,
    MonthlyBudgetTracker,
    VoiceCircuitBreakerError,
    can_wake_cxo,
    check_host_fill_for_voice,
    check_voice_action_boundary,
    load_bot_roster,
    normalize_voice_cxo_role,
    read_private_json,
    resolve_voice_gemini_key,
    validate_ceo_user_id,
    validate_guild_and_channel_ids,
    validate_model,
    validate_provider_config,
    validate_transport_url,
    write_private_json,
)

DEFAULT_MODEL = ALLOWED_MODELS[0]
DEFAULT_PROVIDER = "google-gemini"
DEFAULT_TRANSPORT_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_ROLE_RE = re.compile(r"^(?:coo|cos|cto|cmo|cgo|cfo)$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_status_header(path: Path, *, max_lines: int = 4, max_chars: int = 400) -> dict[str, Any]:
    lines: list[str] = []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"file": path.name, "summary": ""}
    for line in raw.splitlines():
        clean = line.strip()
        if not clean:
            continue
        lines.append(clean)
        if len(lines) >= max_lines:
            break
    summary = " | ".join(lines)[:max_chars]
    return {"file": path.name, "summary": summary}


def _find_latest_cgo_funnel(root: Path) -> dict[str, Any] | None:
    daily_root = root / "state" / "cgo" / "daily"
    if not daily_root.is_dir():
        return None
    candidates = sorted(daily_root.glob("*/ib_activation_funnel.json"), reverse=True)
    for path in candidates:
        if path.is_symlink():
            continue
        data = read_private_json(path)
        if not isinstance(data, dict):
            continue
        safe: dict[str, Any] = {"date_dir": path.parent.name, "file": path.name}
        for key, val in data.items():
            if isinstance(val, (int, float, bool)):
                safe[str(key)] = val
            elif isinstance(val, str) and len(val) <= 64 and key.lower() in ("date", "status", "channel", "window"):
                safe[str(key)] = val
        return safe
    return None


def _probe_windows_host_fill(*, sample_sleep_s: float = 0.15) -> dict[str, float]:
    """Read RAM, CPU (GetSystemTimes delta), and disk fill on Windows without /proc or getloadavg."""
    ram_pct = 100.0
    cpu_pct = 100.0
    disk_pct = 100.0
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        mem = _MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            if mem.ullTotalPhys > 0:
                ram_pct = round(max(0.0, min(100.0, (1.0 - mem.ullAvailPhys / mem.ullTotalPhys) * 100.0)), 2)
            else:
                ram_pct = round(float(mem.dwMemoryLoad), 2)

        class _FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

        def _ft_val(ft: _FILETIME) -> int:
            return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

        idle1, kern1, user1 = _FILETIME(), _FILETIME(), _FILETIME()
        idle2, kern2, user2 = _FILETIME(), _FILETIME(), _FILETIME()
        if kernel32.GetSystemTimes(ctypes.byref(idle1), ctypes.byref(kern1), ctypes.byref(user1)):
            time.sleep(sample_sleep_s)
            if kernel32.GetSystemTimes(ctypes.byref(idle2), ctypes.byref(kern2), ctypes.byref(user2)):
                d_idle = _ft_val(idle2) - _ft_val(idle1)
                d_kern = _ft_val(kern2) - _ft_val(kern1)
                d_user = _ft_val(user2) - _ft_val(user1)
                total = d_kern + d_user
                if total > 0:
                    busy = max(0, total - d_idle)
                    cpu_pct = round(max(0.0, min(100.0, (busy / total) * 100.0)), 2)
    except Exception:  # noqa: BLE001 -- fail closed at 100.0 when Windows API probe fails
        pass
    try:
        try:
            anchor = Path.home().anchor or "C:\\"
        except (OSError, RuntimeError):
            drive = os.environ.get("SystemDrive") or "C:"
            anchor = drive if drive.endswith("\\") else f"{drive}\\"
        du = shutil.disk_usage(anchor)
        if du.total > 0:
            disk_pct = round((du.used / du.total) * 100.0, 2)
    except OSError:
        pass
    return {"ram_pct": ram_pct, "cpu_pct": cpu_pct, "disk_pct": disk_pct}


def probe_host_fill() -> dict[str, float]:
    """Read lightweight host fill percentages on Linux or Windows without spawning subprocesses."""
    if os.name == "nt":
        return _probe_windows_host_fill()
    ram_pct = 100.0
    cpu_pct = 100.0
    disk_pct = 100.0
    try:
        mem: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                mem[parts[0][:-1]] = int(parts[1])
        total = mem.get("MemTotal", 0)
        avail = mem.get("MemAvailable", 0)
        if total > 0:
            ram_pct = round(max(0.0, min(100.0, (1.0 - avail / total) * 100.0)), 2)
    except OSError:
        pass
    try:
        load1 = os.getloadavg()[0]
        cpus = os.cpu_count() or 1
        cpu_pct = round(max(0.0, min(100.0, (load1 / cpus) * 100.0)), 2)
    except (AttributeError, OSError):
        pass
    try:
        du = shutil.disk_usage("/")
        if du.total > 0:
            disk_pct = round((du.used / du.total) * 100.0, 2)
    except OSError:
        pass
    return {"ram_pct": ram_pct, "cpu_pct": cpu_pct, "disk_pct": disk_pct}


def build_status_snapshot(
    root: Path = ROOT,
    *,
    host_fill: Mapping[str, Any] | None = None,
    portfolio: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Zero-model read-only status snapshot for Layer 1 Front-Room answers."""
    root = Path(root)
    plans_dir = root / "docs" / "plans"
    statuses: list[dict[str, Any]] = []
    if plans_dir.is_dir():
        for path in sorted(plans_dir.glob("*-STATUS.md"))[:20]:
            if not path.is_symlink():
                statuses.append(_read_status_header(path))

    resolved_fill: dict[str, Any] | None = None
    if host_fill is not None:
        resolved_fill = {
            k: round(float(host_fill[k]), 2)
            for k in ("ram_pct", "cpu_pct", "disk_pct")
            if k in host_fill
        }
    else:
        fill_path = root / "state" / "host_fill.json"
        if fill_path.exists() and not fill_path.is_symlink():
            raw_fill = read_private_json(fill_path)
            if isinstance(raw_fill, dict):
                resolved_fill = {
                    k: round(float(raw_fill[k]), 2)
                    for k in ("ram_pct", "cpu_pct", "disk_pct")
                    if k in raw_fill and isinstance(raw_fill[k], (int, float))
                }

    resolved_portfolio: dict[str, Any] | None = None
    if portfolio is not None:
        resolved_portfolio = dict(portfolio)
    else:
        port_path = root / "state" / "portfolio-summary.json"
        if port_path.exists() and not port_path.is_symlink():
            resolved_portfolio = read_private_json(port_path)

    return {
        "generated_at": _utc_now_iso(),
        "read_only": True,
        "status_docs": statuses,
        "cgo_funnel": _find_latest_cgo_funnel(root),
        "host_fill": resolved_fill,
        "portfolio": resolved_portfolio,
    }


def _fail_closed_idle_checker(_role: str) -> str:
    return "unknown"


def _noop_waker(_role: str, _query_path: Path, _message: str) -> None:
    return None


def _is_safe_https_url(url: str) -> bool:
    if not url:
        return True
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.hostname)


class AdvisoryBridge:
    """Layer 2 Back-Room deep advisory IPC via `state/voice-bridge/{queries,replies}/`.

    Guarantees:
      - Blocks exec/spend/send actions via `check_voice_action_boundary` before writing any query.
      - Stamps every query with `[VOICE-ADVISORY READ-ONLY NO-EXEC]` (`0600`, `O_NOFOLLOW`).
      - Wakes at most 1 explicitly named CXO strictly when idle and outside >= 60s cooldown.
    """

    def __init__(
        self,
        bridge_dir: Path | None = None,
        *,
        idle_checker: Callable[[str], str] | None = None,
        waker: Callable[[str, Path, str], None] | None = None,
        cooldown_s: float = CXO_WAKE_COOLDOWN_S,
    ) -> None:
        self.bridge_dir = DEFAULT_BRIDGE_DIR if bridge_dir is None else Path(bridge_dir)
        self.queries_dir = self.bridge_dir / "queries"
        self.replies_dir = self.bridge_dir / "replies"
        self.wake_state_path = self.bridge_dir / "wake_state.json"
        self.dispatched_path = self.bridge_dir / "dispatched.json"
        self.idle_checker = _fail_closed_idle_checker if idle_checker is None else idle_checker
        self.waker = _noop_waker if waker is None else waker
        self.cooldown_s = max(CXO_WAKE_COOLDOWN_S, float(cooldown_s))

    def _validate_query_id(self, query_id: str) -> str:
        clean = str(query_id or "").strip()
        if not _SAFE_ID_RE.fullmatch(clean):
            raise VoiceCircuitBreakerError(f"invalid_query_id: {clean!r}")
        return clean

    def enqueue_query(
        self,
        query_id: str,
        target_cxo: str,
        text: str,
        *,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        qid = self._validate_query_id(query_id)
        decision = check_voice_action_boundary(text)
        if decision.requires_run_card:
            return {
                "status": "blocked_action",
                "query_id": qid,
                "allowed_exec": False,
                "requires_run_card": True,
                "matched_category": decision.matched_category,
                "advisory_reply": decision.advisory_reply,
            }

        raw_role = str(target_cxo or "").strip().lower()
        role = normalize_voice_cxo_role(raw_role)
        if not _SAFE_ROLE_RE.fullmatch(raw_role) or role not in CXO_ROLES:
            raise VoiceCircuitBreakerError(f"unknown_cxo_role: {target_cxo!r}")

        clean_text = str(text or "").strip()
        if not clean_text:
            raise VoiceCircuitBreakerError("empty_query_text")

        stamped_message = f"{ADVISORY_PREFIX} [{qid}] {clean_text}"
        qpath = self.queries_dir / f"{qid}.json"
        payload = {
            "query_id": qid,
            "target_cxo": role,
            "prefix": ADVISORY_PREFIX,
            "read_only": True,
            "allowed_exec": False,
            "text": clean_text,
            "stamped_message": stamped_message,
            "created_at": _utc_now_iso(),
        }
        write_private_json(qpath, payload)

        wake_state = read_private_json(self.wake_state_path) or {}
        last_wake = wake_state.get(role)
        room_status = str(self.idle_checker(role) or "unknown")
        ok, reason = can_wake_cxo(
            role,
            room_status,
            float(last_wake) if isinstance(last_wake, (int, float)) else None,
            now_ts=now_ts,
            cooldown_s=self.cooldown_s,
        )
        if not ok:
            return {
                "status": "parked",
                "query_id": qid,
                "target_cxo": role,
                "reason": reason,
                "query_path": str(qpath),
                "prefix": ADVISORY_PREFIX,
                "allowed_exec": False,
            }

        ts = datetime.now(timezone.utc).timestamp() if now_ts is None else float(now_ts)
        wake_state[role] = ts
        write_private_json(self.wake_state_path, wake_state)
        self.waker(role, qpath, stamped_message)
        return {
            "status": "woke",
            "query_id": qid,
            "target_cxo": role,
            "query_path": str(qpath),
            "prefix": ADVISORY_PREFIX,
            "allowed_exec": False,
        }

    def collect_ready_replies(self, *, include_dispatched: bool = False) -> list[dict[str, Any]]:
        if not self.replies_dir.is_dir() or self.replies_dir.is_symlink():
            return []
        dispatched_state = read_private_json(self.dispatched_path) or {}
        dispatched_ids = set(dispatched_state.get("ids") or [])
        items: list[dict[str, Any]] = []
        for path in sorted(self.replies_dir.glob("*.json")):
            if path.is_symlink():
                raise VoiceCircuitBreakerError(f"symlink_refused: {path.name}")
            stem = path.stem
            if not _SAFE_ID_RE.fullmatch(stem):
                continue
            if not include_dispatched and stem in dispatched_ids:
                continue
            data = read_private_json(path)
            if not isinstance(data, dict):
                continue
            full_text = str(data.get("full_text") or "").strip()
            spoken_summary = str(data.get("spoken_summary") or "").strip()
            if not full_text or not spoken_summary:
                continue
            role = normalize_voice_cxo_role(str(data.get("role") or "cos"))
            if role not in CXO_ROLES:
                continue
            run_card_url = str(data.get("run_card_url") or "").strip()
            if not _is_safe_https_url(run_card_url):
                run_card_url = ""
            items.append(
                {
                    "query_id": stem,
                    "role": role,
                    "full_text": full_text,
                    "spoken_summary": spoken_summary,
                    "run_card_url": run_card_url,
                    "reply_path": str(path),
                }
            )
        return items

    def mark_reply_dispatched(self, query_id: str) -> None:
        qid = self._validate_query_id(query_id)
        state = read_private_json(self.dispatched_path) or {}
        ids = list(state.get("ids") or [])
        if qid not in ids:
            ids.append(qid)
        write_private_json(self.dispatched_path, {"ids": ids[-500:], "updated_at": _utc_now_iso()})


def build_edge_tts_command(
    text: str,
    bot_id: str,
    out_path: Path,
    *,
    executable: str | None = None,
) -> list[str]:
    role = str(bot_id or "").strip().lower()
    if role not in BOT_PROFILES:
        raise VoiceCircuitBreakerError(f"unknown_bot_profile: {role!r}")
    clean_text = " ".join(str(text or "").split())
    if not clean_text:
        raise VoiceCircuitBreakerError("empty_tts_text")
    prof = BOT_PROFILES[role]
    if executable is None:
        win_bin = ROOT / ".venv" / "Scripts" / "edge-tts.exe"
        posix_bin = ROOT / ".venv" / "bin" / "edge-tts"
        candidates = (win_bin, posix_bin) if os.name == "nt" else (posix_bin, win_bin)
        found = next((c for c in candidates if c.exists()), None)
        executable = str(found) if found is not None else (shutil.which("edge-tts") or "edge-tts")
    # Use --opt=value form so negative pitch (e.g. -4Hz) is never parsed as a flag.
    return [
        executable,
        f"--voice={prof.voice}",
        f"--pitch={prof.pitch}",
        f"--rate={prof.rate}",
        "--text",
        clean_text,
        "--write-media",
        str(Path(out_path)),
    ]


def synthesize_edge_tts(
    text: str,
    bot_id: str,
    out_path: Path,
    *,
    executable: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    timeout_s: int = 30,
) -> Path:
    cmd = build_edge_tts_command(text, bot_id, out_path, executable=executable)
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    res = runner(cmd, check=False, capture_output=True, text=True, timeout=timeout_s)
    rc = getattr(res, "returncode", 1)
    if rc != 0:
        err = (getattr(res, "stderr", "") or "").strip()[:240]
        raise RuntimeError(f"edge_tts_failed rc={rc}: {err}")
    return target


def run_preflight(
    environ: Mapping[str, str] | None = None,
    *,
    host_fill: Mapping[str, Any] | None = None,
    model: str = DEFAULT_MODEL,
    provider: str = DEFAULT_PROVIDER,
    transport_url: str = DEFAULT_TRANSPORT_URL,
    usage_path: Path | None = None,
) -> dict[str, Any]:
    """Validate all 6 CFO circuit breakers without revealing any secret values."""
    env = os.environ if environ is None else environ
    errors: list[str] = []
    checks: dict[str, bool] = {}

    # Breaker 1: isolated key, model allowlist, paid-provider ban, monthly cap.
    try:
        resolve_voice_gemini_key(env)
        validate_model(model)
        validate_provider_config(provider, url=transport_url)
        MonthlyBudgetTracker(usage_path).assert_within_cap(0.0)
        checks["breaker1_key_model_budget"] = True
    except VoiceCircuitBreakerError as exc:
        checks["breaker1_key_model_budget"] = False
        errors.append(str(exc))

    # Breaker 2: Colab Voice disabled in Phase 1.
    checks["breaker2_colab_disabled"] = COLAB_VOICE_ENABLED is False
    if not checks["breaker2_colab_disabled"]:
        errors.append("colab_phase1_disabled: COLAB_VOICE_ENABLED must be False in Phase 1")

    # Breaker 3: CEO allowlist + 2..5 bot roster with strictly 1 ear (cos).
    roster_roles: list[str] = []
    ears: list[str] = []
    try:
        validate_ceo_user_id(env)
        roster = load_bot_roster(env)
        roster_roles = [p.role for p in roster]
        ears = [p.role for p in roster if not p.self_deaf]
        checks["breaker3_roster_single_ear"] = True
    except VoiceCircuitBreakerError as exc:
        checks["breaker3_roster_single_ear"] = False
        errors.append(str(exc))

    # Breaker 4: Read-only boundary sanity probe.
    probe_decision = check_voice_action_boundary("merge PR now")
    checks["breaker4_readonly_gate"] = (
        probe_decision.allowed_exec is False and probe_decision.requires_run_card is True
    )
    if not checks["breaker4_readonly_gate"]:
        errors.append("readonly_gate_failed")

    # Breaker 5: Host fill (< 85% RAM/CPU, < 89.5% disk).
    fill_data = dict(probe_host_fill() if host_fill is None else host_fill)
    try:
        check_host_fill_for_voice(fill_data)
        checks["breaker5_host_fill"] = True
    except VoiceCircuitBreakerError as exc:
        checks["breaker5_host_fill"] = False
        errors.append(str(exc))

    # Breaker 6: Zero-cost transport check.
    try:
        validate_transport_url(transport_url)
        checks["breaker6_transport"] = True
    except VoiceCircuitBreakerError as exc:
        checks["breaker6_transport"] = False
        errors.append(str(exc))

    # Breaker 7: Shared Community Guild private executive room IDs.
    try:
        validate_guild_and_channel_ids(env)
        checks["breaker7_guild_channel_isolation"] = True
    except VoiceCircuitBreakerError as exc:
        checks["breaker7_guild_channel_isolation"] = False
        errors.append(str(exc))

    return {
        "ok": all(checks.values()) and not errors,
        "checks": checks,
        "errors": errors,
        "model": model,
        "provider": provider,
        "roster_roles": roster_roles,
        "ears": ears,
        "max_context_turns": MAX_CONTEXT_TURNS,
        "monthly_list_credit_cap_usd": MONTHLY_LIST_CREDIT_CAP_USD,
        "real_cash_usd": REAL_CASH_CAP_USD,
        "host_fill": fill_data,
        "checked_at": _utc_now_iso(),
    }


def _emit_jsonl(stream: Any, payload: Mapping[str, Any]) -> None:
    stream.write(json.dumps(dict(payload), ensure_ascii=False) + "\n")
    stream.flush()


def dispatch_ready_replies(
    bridge: AdvisoryBridge,
    out_stream: Any,
    *,
    tts_dir: Path | None = None,
    tts_fn: Callable[[str, str, Path], Path] = synthesize_edge_tts,
) -> int:
    """Post full_text to Discord text channel AND synthesize spoken_summary via edge-tts for voice playback."""
    audio_dir = (bridge.bridge_dir / "tts") if tts_dir is None else Path(tts_dir)
    sent = 0
    for reply in bridge.collect_ready_replies():
        body = reply["full_text"]
        if reply["run_card_url"]:
            body = f"{body}\n/run Card: {reply['run_card_url']}"
        _emit_jsonl(out_stream, {"type": "post_text", "role": reply["role"], "text": body})
        audio_out = audio_dir / f"{reply['query_id']}-{reply['role']}.mp3"
        try:
            mp3_path = tts_fn(reply["spoken_summary"], reply["role"], audio_out)
            _emit_jsonl(
                out_stream,
                {
                    "type": "speak",
                    "role": reply["role"],
                    "audioPath": str(mp3_path),
                    "text": reply["spoken_summary"],
                },
            )
        except Exception as exc:  # noqa: BLE001 -- text reply already delivered; log TTS degradation safely
            _emit_jsonl(sys.stderr, {"type": "tts_degraded", "query_id": reply["query_id"], "error": type(exc).__name__})
        bridge.mark_reply_dispatched(reply["query_id"])
        sent += 1
    return sent


def serve_stdio(environ: Mapping[str, str] | None = None, *, bridge_dir: Path | None = None) -> int:
    """Run preflight, then supervise the Node v22 Discord sidecar over stdio JSONL."""
    env = os.environ if environ is None else environ
    report = run_preflight(env)
    if not report["ok"]:
        _emit_jsonl(sys.stderr, {"type": "preflight_failed", "errors": report["errors"]})
        return 2

    sidecar = ROOT / "tools" / "discord_voice" / "sidecar.mjs"
    if not sidecar.exists():
        _emit_jsonl(sys.stderr, {"type": "sidecar_missing", "path": str(sidecar)})
        return 2

    bridge = AdvisoryBridge(bridge_dir)
    limiter = HourlyCallLimiter()
    proc = subprocess.Popen(
        ["node", str(sidecar)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        text=True,
        env=dict(env),
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for line in proc.stdout:
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype == "ceo_utterance":
                text = str(msg.get("text") or "").strip()
                role = str(msg.get("target_cxo") or "cos").strip().lower()
                qid = str(msg.get("query_id") or f"u-{int(datetime.now(timezone.utc).timestamp() * 1000)}")
                decision = check_voice_action_boundary(text)
                if decision.requires_run_card:
                    _emit_jsonl(proc.stdin, {"type": "post_text", "role": "cos", "text": decision.advisory_reply})
                    continue
                try:
                    limiter.allow_and_record()
                except VoiceCircuitBreakerError as exc:
                    _emit_jsonl(proc.stdin, {"type": "post_text", "role": "cos", "text": f"Rate limit active: {exc}"})
                    continue
                res = bridge.enqueue_query(qid, role, text)
                if res["status"] == "parked":
                    _emit_jsonl(
                        proc.stdin,
                        {
                            "type": "post_text",
                            "role": "cos",
                            "text": f"Query {qid} parked for {role} ({res['reason']}).",
                        },
                    )
            dispatch_ready_replies(bridge, proc.stdin)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return int(proc.returncode or 0)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="T007 Discord Voice Phase 1 bridge & preflight CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    pf = sub.add_parser("preflight", help="Verify all 6 CFO circuit breakers (never prints secrets)")
    pf.add_argument("--json", action="store_true", help="Output JSON")
    pf.add_argument("--model", default=DEFAULT_MODEL)
    pf.add_argument("--provider", default=DEFAULT_PROVIDER)
    pf.add_argument("--transport-url", default=DEFAULT_TRANSPORT_URL)
    pf.add_argument("--host-fill-json", default="", help="Optional JSON object with ram_pct/cpu_pct/disk_pct")

    st = sub.add_parser("status", help="Emit zero-model read-only status snapshot")
    st.add_argument("--json", action="store_true")
    st.add_argument("--root", default=str(ROOT))

    ca = sub.add_parser("check-action", help="Test a spoken/text phrase against the /run action boundary")
    ca.add_argument("--text", required=True)
    ca.add_argument("--json", action="store_true")

    sub.add_parser("serve", help="Run preflight and supervise the Node v22 Discord sidecar")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "preflight":
        fill_override = json.loads(args.host_fill_json) if args.host_fill_json else None
        result = run_preflight(
            model=args.model,
            provider=args.provider,
            transport_url=args.transport_url,
            host_fill=fill_override,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 2

    if args.command == "status":
        snap = build_status_snapshot(Path(args.root))
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return 0

    if args.command == "check-action":
        decision = check_voice_action_boundary(args.text)
        out = {
            "allowed_exec": decision.allowed_exec,
            "requires_run_card": decision.requires_run_card,
            "matched_category": decision.matched_category,
            "advisory_reply": decision.advisory_reply,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.command == "serve":
        return serve_stdio()

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
