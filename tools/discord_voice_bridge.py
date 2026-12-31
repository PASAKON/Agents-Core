#!/usr/bin/env python3
"""CLI, zero-model snapshot reader, idle-only CXO advisory bridge, and edge-tts wrapper for T007 Phase 1."""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import urlparse
import urllib.error
import urllib.request
import wave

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
    DEFAULT_AUTO_LEAVE_GRACE_S,
    DEFAULT_BRIDGE_DIR,
    DEFAULT_FALLBACK_ERROR_THAI,
    DEFAULT_MAX_SESSION_S,
    DEFAULT_NODE_V22_BIN,
    DEFAULT_START_WAIT_S,
    GEMINI_API_HOST,
    MAX_ALLOWED_SESSION_S,
    MAX_CONTEXT_TURNS,
    MIN_NODE_MAJOR,
    MONTHLY_LIST_CREDIT_CAP_USD,
    PUBLIC_STATUS_PATH,
    REAL_CASH_CAP_USD,
    REQUIRED_SIDECAR_PACKAGES,
    STT_PROVIDER_POLICY,
    SUDO_BIN,
    SYSTEMCTL_BIN,
    SYSTEMD_UNIT_NAME,
    VOICE_SYSTEM_PROMPT,
    ConversationWindow,
    HourlyCallLimiter,
    MonthlyBudgetTracker,
    VoiceCircuitBreakerError,
    build_thinking_config,
    can_wake_cxo,
    check_host_fill_for_voice,
    check_voice_action_boundary,
    estimate_gemini_cost_usd,
    extract_error_codes,
    load_bot_roster,
    normalize_voice_cxo_role,
    read_latency_records,
    read_private_json,
    record_latency_turn,
    resolve_voice_gemini_key,
    sanitize_spoken_thai,
    summarize_latency,
    validate_ceo_user_id,
    validate_guild_and_channel_ids,
    validate_model,
    validate_provider_config,
    validate_transport_url,
    write_private_json,
    write_public_status_json,
)

DEFAULT_MODEL = ALLOWED_MODELS[0]
DEFAULT_PROVIDER = "google-gemini"
DEFAULT_TRANSPORT_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_ROLE_RE = re.compile(r"^(?:coo|cos|cto|cmo|cgo|cfo)$")
_NODE_VER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_SIDECAR_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "TZ",
    "NODE_ENV",
    "DISCORD_GUILD_ID",
    "DISCORD_VOICE_CHANNEL_ID",
    "DISCORD_EXEC_TEXT_CHANNEL_ID",
    "DISCORD_CEO_USER_ID",
    "DISCORD_COS_BOT_TOKEN",
    "DISCORD_CTO_BOT_TOKEN",
    "DISCORD_CMO_BOT_TOKEN",
    "DISCORD_CGO_BOT_TOKEN",
    "DISCORD_CFO_BOT_TOKEN",
    "DISCORD_VOICE_SILENCE_MS",
)
_STT_PROMPT = (
    "Transcribe the spoken Thai or English speech verbatim. "
    "Return only the spoken words, or an empty string if silent."
)
_EOS_SILENCE_DEFAULT_MS = 700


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


def resolve_node_binary(
    environ: Mapping[str, str] | None = None,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> str:
    """Prefer explicit DISCORD_VOICE_NODE_BIN, then /opt/node-v22/bin/node, then PATH."""
    env = os.environ if environ is None else environ
    explicit = str(env.get("DISCORD_VOICE_NODE_BIN") or "").strip()
    if explicit:
        return explicit
    if os.name != "nt" and Path(DEFAULT_NODE_V22_BIN).exists():
        return DEFAULT_NODE_V22_BIN
    return which_fn("node") or DEFAULT_NODE_V22_BIN


def build_sidecar_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Pass only Discord bot tokens, Discord IDs, and minimal runtime vars to the Node sidecar.

    Explicitly excludes Gemini API keys, ORG_DB_URL, Infisical creds, and unrelated host env.
    """
    env = os.environ if environ is None else environ
    minimal: dict[str, str] = {}
    for key in _SIDECAR_ENV_ALLOWLIST:
        val = env.get(key)
        if val is not None and str(val) != "":
            minimal[key] = str(val)
    if os.name != "nt":
        v22_dir = str(Path(DEFAULT_NODE_V22_BIN).parent)
        cur_path = minimal.get("PATH") or "/usr/local/bin:/usr/bin:/bin"
        if v22_dir not in cur_path.split(os.pathsep):
            minimal["PATH"] = f"{v22_dir}{os.pathsep}{cur_path}"
    return minimal


def check_node_version(
    node_bin: str,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> str:
    """Verify node_bin exists and is >= MIN_NODE_MAJOR (Contabo default `node` is v20)."""
    try:
        res = runner([node_bin, "--version"], check=False, capture_output=True, text=True, timeout=5)
    except OSError as exc:
        raise VoiceCircuitBreakerError(f"node_missing: {node_bin} ({type(exc).__name__})") from None
    rc = getattr(res, "returncode", 1)
    ver_str = (getattr(res, "stdout", "") or "").strip()
    if rc != 0:
        raise VoiceCircuitBreakerError(f"node_check_failed: {node_bin} rc={rc}")
    m = _NODE_VER_RE.search(ver_str)
    if not m:
        raise VoiceCircuitBreakerError(f"node_version_unparseable: {ver_str!r}")
    major = int(m.group(1))
    if major < MIN_NODE_MAJOR:
        raise VoiceCircuitBreakerError(f"node_version_too_old: {ver_str} < {MIN_NODE_MAJOR}")
    return ver_str


def check_sidecar_deps(root: Path = ROOT) -> list[str]:
    """Verify required Node sidecar packages (including opusscript) are installed."""
    nm = Path(root) / "tools" / "discord_voice" / "node_modules"
    if not nm.is_dir():
        raise VoiceCircuitBreakerError("sidecar_node_modules_missing")
    missing = [pkg for pkg in REQUIRED_SIDECAR_PACKAGES if not (nm / pkg).exists()]
    if missing:
        raise VoiceCircuitBreakerError(f"sidecar_packages_missing: {','.join(missing)}")
    return list(REQUIRED_SIDECAR_PACKAGES)


def check_ffmpeg(
    environ: Mapping[str, str] | None = None,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> str:
    """Verify ffmpeg binary is present for audio transcoding."""
    env = os.environ if environ is None else environ
    found = which_fn("ffmpeg")
    if not found and os.name != "nt" and Path("/usr/bin/ffmpeg").exists():
        found = "/usr/bin/ffmpeg"
    if not found:
        explicit = str(env.get("FFMPEG_BIN") or "").strip()
        if explicit and Path(explicit).exists():
            found = explicit
    if not found:
        raise VoiceCircuitBreakerError("ffmpeg_missing")
    return found


def run_preflight(
    environ: Mapping[str, str] | None = None,
    *,
    host_fill: Mapping[str, Any] | None = None,
    model: str = DEFAULT_MODEL,
    provider: str = DEFAULT_PROVIDER,
    transport_url: str = DEFAULT_TRANSPORT_URL,
    usage_path: Path | None = None,
    check_runtime_deps: bool = True,
    sidecar_root: Path | None = None,
    node_bin: str | None = None,
    runner: Callable[..., Any] = subprocess.run,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Validate all 7 CFO/security circuit breakers and runtime deps without revealing secrets."""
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

    resolved_node = node_bin or resolve_node_binary(env, which_fn=which_fn)
    node_version = ""
    if check_runtime_deps:
        try:
            node_version = check_node_version(resolved_node, runner=runner)
            check_sidecar_deps(ROOT if sidecar_root is None else sidecar_root)
            check_ffmpeg(env, which_fn=which_fn)
            checks["runtime_deps"] = True
        except VoiceCircuitBreakerError as exc:
            checks["runtime_deps"] = False
            errors.append(str(exc))

    return {
        "ok": all(checks.values()) and not errors,
        "checks": checks,
        "errors": errors,
        "model": model,
        "provider": provider,
        "node_bin": resolved_node,
        "node_version": node_version,
        "roster_roles": roster_roles,
        "ears": ears,
        "max_context_turns": MAX_CONTEXT_TURNS,
        "monthly_list_credit_cap_usd": MONTHLY_LIST_CREDIT_CAP_USD,
        "real_cash_usd": REAL_CASH_CAP_USD,
        "host_fill": fill_data,
        "checked_at": _utc_now_iso(),
    }


def _emit_jsonl(
    stream: Any,
    payload: Mapping[str, Any],
    *,
    write_lock: threading.Lock | None = None,
) -> None:
    line = json.dumps(dict(payload), ensure_ascii=False) + "\n"
    if write_lock is not None:
        with write_lock:
            stream.write(line)
            stream.flush()
    else:
        stream.write(line)
        stream.flush()


def _wav_duration_seconds(audio_bytes: bytes, mime_type: str = "audio/wav") -> float:
    if not audio_bytes:
        return 0.0
    if "wav" in mime_type.lower():
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                rate = wf.getframerate() or 16000
                frames = wf.getnframes()
                return max(0.0, frames / float(rate))
        except Exception:  # noqa: BLE001 -- fallback to PCM size estimate
            pass
    return max(0.0, len(audio_bytes) / 32000.0)


def _extract_gemini_text(payload: Mapping[str, Any]) -> str:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ""
    texts = [str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")]
    return "".join(texts)


def _gemini_usage_cost_usd(
    payload: Mapping[str, Any],
    model: str,
    *,
    audio_seconds: float = 0.0,
    output_chars: int = 0,
) -> float:
    usage = payload.get("usageMetadata")
    if isinstance(usage, dict):
        prompt_tok = int(usage.get("promptTokenCount") or 0)
        cand_tok = int(usage.get("candidatesTokenCount") or 0)
        thoughts_tok = int(usage.get("thoughtsTokenCount") or 0)
        aud_tok = 0
        details = usage.get("promptTokensDetails")
        if isinstance(details, list):
            for item in details:
                if isinstance(item, dict) and str(item.get("modality") or "").upper() == "AUDIO":
                    aud_tok += int(item.get("tokenCount") or 0)
        text_in_tok = max(0, prompt_tok - aud_tok)
        return estimate_gemini_cost_usd(
            model,
            input_tokens=text_in_tok,
            output_tokens=cand_tok,
            thoughts_tokens=thoughts_tok,
            audio_tokens=aud_tok,
            audio_seconds=audio_seconds if aud_tok == 0 else 0.0,
            output_chars=output_chars if cand_tok == 0 else 0,
        )
    return estimate_gemini_cost_usd(model, audio_seconds=audio_seconds, output_chars=output_chars)


def _default_post_json(url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout_s: float) -> dict[str, Any]:
    raw = json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=dict(headers), method="POST")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _default_stream_sse(
    url: str,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
    timeout_s: float,
) -> Iterator[dict[str, Any]]:
    raw = json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=dict(headers), method="POST")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            chunk_str = line[5:].strip()
            if not chunk_str or chunk_str == "[DONE]":
                continue
            try:
                obj = json.loads(chunk_str)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield obj


def transcribe_ceo_audio(
    audio_bytes: bytes,
    *,
    mime_type: str = "audio/wav",
    model: str = DEFAULT_MODEL,
    environ: Mapping[str, str] | None = None,
    budget: MonthlyBudgetTracker | None = None,
    limiter: HourlyCallLimiter | None = None,
    post_json_fn: Callable[[str, Mapping[str, str], Mapping[str, Any], float], dict[str, Any]] | None = None,
    timeout_s: float = 20.0,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Transcribe CEO audio strictly in memory via isolated Gemini key under $10/mo cap (zero disk audio)."""
    if not audio_bytes:
        raise VoiceCircuitBreakerError("empty_audio_buffer")
    clean_model = validate_model(model)
    api_key = resolve_voice_gemini_key(environ)
    url = f"https://{GEMINI_API_HOST}/v1beta/models/{clean_model}:generateContent"
    validate_provider_config(DEFAULT_PROVIDER, url=url)
    audio_s = _wav_duration_seconds(audio_bytes, mime_type)
    pre_est = estimate_gemini_cost_usd(clean_model, audio_seconds=audio_s, input_tokens=40, output_tokens=64)
    tracker = MonthlyBudgetTracker() if budget is None else budget
    tracker.assert_within_cap(pre_est, now_ts=now_ts)
    if limiter is not None:
        limiter.allow_and_record(now_ts=now_ts)

    body = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": _STT_PROMPT},
                    {
                        "inline_data": {
                            "mime_type": mime_type,
                            "data": base64.b64encode(audio_bytes).decode("ascii"),
                        }
                    },
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 384,
            "thinkingConfig": build_thinking_config(clean_model),
        },
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
    transport = _default_post_json if post_json_fn is None else post_json_fn
    t0 = time.monotonic()
    payload = transport(url, headers, body, timeout_s)
    stt_ms = round((time.monotonic() - t0) * 1000.0, 2)
    text = _extract_gemini_text(payload).strip()
    cost_usd = _gemini_usage_cost_usd(payload, clean_model, audio_seconds=audio_s, output_chars=len(text))
    tracker.record_call(cost_usd, now_ts=now_ts)
    return {
        "text": text,
        "stt_ms": stt_ms,
        "cost_usd": cost_usd,
        "model": clean_model,
        "provider": STT_PROVIDER_POLICY["provider"],
        "destination": STT_PROVIDER_POLICY["endpoint_host"],
        "audio_retained": False,
    }


def stream_voice_answer(
    transcript: str,
    snapshot: Mapping[str, Any],
    *,
    context_window: ConversationWindow | None = None,
    model: str = DEFAULT_MODEL,
    environ: Mapping[str, str] | None = None,
    budget: MonthlyBudgetTracker | None = None,
    limiter: HourlyCallLimiter | None = None,
    stream_post_fn: Callable[[str, Mapping[str, str], Mapping[str, Any], float], Iterator[dict[str, Any]]] | None = None,
    cancel_event: threading.Event | None = None,
    timeout_s: float = 25.0,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Stream a read-only answer from status snapshot via isolated Gemini SSE under all breakers."""
    clean_text = " ".join(str(transcript or "").split())
    if not clean_text:
        return {
            "blocked_action": False,
            "spoken_text": "",
            "full_text": "",
            "llm_first_token_ms": 0.0,
            "llm_total_ms": 0.0,
            "cost_usd": 0.0,
            "model": validate_model(model),
        }

    decision = check_voice_action_boundary(clean_text)
    if decision.requires_run_card:
        spoken = sanitize_spoken_thai(decision.advisory_reply)
        return {
            "blocked_action": True,
            "matched_category": decision.matched_category,
            "spoken_text": spoken,
            "full_text": decision.advisory_reply,
            "llm_first_token_ms": 0.0,
            "llm_total_ms": 0.0,
            "cost_usd": 0.0,
            "model": validate_model(model),
        }

    clean_model = validate_model(model)
    api_key = resolve_voice_gemini_key(environ)
    url = f"https://{GEMINI_API_HOST}/v1beta/models/{clean_model}:streamGenerateContent?alt=sse"
    validate_provider_config(DEFAULT_PROVIDER, url=url)
    win = ConversationWindow() if context_window is None else context_window
    ctx = win.snapshot()
    snap_compact = json.dumps(dict(snapshot), ensure_ascii=False)[:4000]
    ctx_compact = json.dumps(ctx, ensure_ascii=False)[:2500]
    user_prompt = (
        f"STATUS_SNAPSHOT (read-only): {snap_compact}\n"
        f"RECENT_CONTEXT: {ctx_compact}\n"
        f"CEO_SAID: {clean_text}"
    )
    pre_est = estimate_gemini_cost_usd(
        clean_model,
        input_tokens=max(64, len(user_prompt) // 3),
        output_tokens=160,
    )
    tracker = MonthlyBudgetTracker() if budget is None else budget
    tracker.assert_within_cap(pre_est, now_ts=now_ts)
    if limiter is not None:
        limiter.allow_and_record(now_ts=now_ts)

    body = {
        "system_instruction": {"parts": [{"text": VOICE_SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 512,
            "thinkingConfig": build_thinking_config(clean_model),
        },
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
    transport = _default_stream_sse if stream_post_fn is None else stream_post_fn
    t0 = time.monotonic()
    first_token_ms: float | None = None
    chunks: list[str] = []
    last_payload: dict[str, Any] = {}
    cancelled = False
    for event in transport(url, headers, body, timeout_s):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        last_payload = event
        piece = _extract_gemini_text(event)
        if piece:
            if first_token_ms is None:
                first_token_ms = round((time.monotonic() - t0) * 1000.0, 2)
            chunks.append(piece)
    llm_total_ms = round((time.monotonic() - t0) * 1000.0, 2)
    full_text = "".join(chunks).strip()
    spoken_text = sanitize_spoken_thai(full_text)
    cost_usd = _gemini_usage_cost_usd(last_payload, clean_model, output_chars=len(full_text))
    tracker.record_call(cost_usd, now_ts=now_ts)
    if cancelled:
        return {
            "blocked_action": False,
            "cancelled": True,
            "spoken_text": "",
            "full_text": "",
            "llm_first_token_ms": first_token_ms if first_token_ms is not None else llm_total_ms,
            "llm_total_ms": llm_total_ms,
            "cost_usd": cost_usd,
            "model": clean_model,
        }
    win.add_turn("ceo", clean_text)
    if spoken_text:
        win.add_turn("cos", spoken_text)
    return {
        "blocked_action": False,
        "cancelled": False,
        "spoken_text": spoken_text,
        "full_text": full_text or spoken_text,
        "llm_first_token_ms": first_token_ms if first_token_ms is not None else llm_total_ms,
        "llm_total_ms": llm_total_ms,
        "cost_usd": cost_usd,
        "model": clean_model,
    }


def iter_edge_tts_chunks(text: str, bot_id: str, *, timeout_s: float = 30.0) -> Iterator[bytes]:
    """Stream edge-tts MP3 bytes in memory via Communicate.stream() (zero disk writes)."""
    role = str(bot_id or "").strip().lower()
    if role not in BOT_PROFILES:
        raise VoiceCircuitBreakerError(f"unknown_bot_profile: {role!r}")
    clean_text = sanitize_spoken_thai(text)
    if not clean_text:
        raise VoiceCircuitBreakerError("empty_tts_text")
    prof = BOT_PROFILES[role]
    import edge_tts  # type: ignore[import-untyped]

    q: queue.Queue[bytes | BaseException | None] = queue.Queue(maxsize=32)

    async def _pump() -> None:
        comm = edge_tts.Communicate(clean_text, prof.voice, rate=prof.rate, pitch=prof.pitch)
        async for item in comm.stream():
            if item.get("type") == "audio" and item.get("data"):
                q.put(bytes(item["data"]))

    def _runner() -> None:
        try:
            asyncio.run(_pump())
        except BaseException as exc:  # noqa: BLE001 -- re-raise on consumer thread
            q.put(exc)
        finally:
            q.put(None)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    deadline = time.monotonic() + float(timeout_s)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("edge_tts_stream_timeout")
        item = q.get(timeout=remaining)
        if item is None:
            break
        if isinstance(item, BaseException):
            raise item
        yield item


def stream_edge_tts_to_sidecar(
    text: str,
    role: str,
    turn_id: str,
    out_stream: Any,
    *,
    chunk_iter_fn: Callable[[str, str], Iterator[bytes]] | None = None,
    cancel_event: threading.Event | None = None,
    write_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    """Emit speak_stream_start/chunk/end (always cancel on barge-in or error) to the Node sidecar."""
    clean_text = sanitize_spoken_thai(text)
    if not clean_text:
        return {"first_audio_ms": 0.0, "chunks": 0, "bytes": 0, "cancelled": False}
    iterator_fn = iter_edge_tts_chunks if chunk_iter_fn is None else chunk_iter_fn
    t0 = time.monotonic()
    first_audio_ms: float | None = None
    chunks = 0
    total_bytes = 0
    cancelled = False
    ended = False

    _emit_jsonl(
        out_stream,
        {"type": "speak_stream_start", "role": role, "turnId": turn_id, "text": clean_text},
        write_lock=write_lock,
    )
    try:
        for chunk in iterator_fn(clean_text, role):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            if not chunk:
                continue
            if first_audio_ms is None:
                first_audio_ms = round((time.monotonic() - t0) * 1000.0, 2)
            chunks += 1
            total_bytes += len(chunk)
            _emit_jsonl(
                out_stream,
                {
                    "type": "speak_stream_chunk",
                    "role": role,
                    "turnId": turn_id,
                    "chunkB64": base64.b64encode(chunk).decode("ascii"),
                },
                write_lock=write_lock,
            )
        if not cancelled:
            _emit_jsonl(
                out_stream,
                {"type": "speak_stream_end", "role": role, "turnId": turn_id},
                write_lock=write_lock,
            )
            ended = True
    finally:
        if not ended:
            try:
                _emit_jsonl(
                    out_stream,
                    {"type": "speak_stream_cancel", "role": role, "turnId": turn_id},
                    write_lock=write_lock,
                )
            except Exception:  # noqa: BLE001 -- pipe may already be closed
                pass
    return {
        "first_audio_ms": first_audio_ms if first_audio_ms is not None else round((time.monotonic() - t0) * 1000.0, 2),
        "chunks": chunks,
        "bytes": total_bytes,
        "cancelled": cancelled,
    }


def _read_rss_mb() -> float:
    if os.name == "nt":
        return 0.0
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return round(kb / 1024.0, 2)
    except (OSError, ValueError, IndexError):
        pass
    return 0.0


def _pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_proc_identity(pid: int | None) -> dict[str, Any] | None:
    """Read Linux /proc/<pid>/stat field 22 (starttime) and /proc/<pid>/cmdline."""
    if not isinstance(pid, int) or pid <= 0 or os.name == "nt":
        return None
    proc_dir = Path(f"/proc/{pid}")
    try:
        stat_raw = (proc_dir / "stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_raw.rfind(")")
        if rparen < 0:
            return None
        fields_after = stat_raw[rparen + 2 :].split()
        # After comm `)`: index 0 is state (field 3), so field 22 (starttime) is index 19.
        if len(fields_after) <= 19:
            return None
        start_time = fields_after[19]
        cmd_raw = (proc_dir / "cmdline").read_bytes()
        cmdline = " ".join(part for part in cmd_raw.decode("utf-8", errors="replace").split("\x00") if part)
    except OSError:
        return None
    if not start_time or not cmdline:
        return None
    return {"pid": pid, "start_time": start_time, "cmdline": cmdline}


def _identity_matches(expected: Mapping[str, Any] | None, actual: Mapping[str, Any] | None) -> bool:
    if not isinstance(expected, Mapping) or not isinstance(actual, Mapping):
        return False
    exp_st = str(expected.get("start_time") or "").strip()
    exp_cmd = str(expected.get("cmdline") or "").strip()
    act_st = str(actual.get("start_time") or "").strip()
    act_cmd = str(actual.get("cmdline") or "").strip()
    if not exp_st or not exp_cmd or not act_st or not act_cmd:
        return False
    return exp_st == act_st and exp_cmd == act_cmd


def _terminate_verified_pid(
    pid: int | None,
    expected_identity: Mapping[str, Any] | None,
    *,
    timeout_s: float = 3.0,
    kill_fn: Callable[[int, int], Any] = os.kill,
    alive_fn: Callable[[int | None], bool] = _pid_alive,
    identity_fn: Callable[[int | None], dict[str, Any] | None] = _read_proc_identity,
    sleep_fn: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    """Terminate a PID only if /proc start_time and cmdline match expected_identity."""
    if not isinstance(pid, int) or pid <= 0 or not alive_fn(pid):
        return {"was_alive": False, "signaled": False, "identity_mismatch": False}
    actual = identity_fn(pid)
    if not _identity_matches(expected_identity, actual):
        return {"was_alive": True, "signaled": False, "identity_mismatch": True}
    try:
        kill_fn(pid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return {"was_alive": False, "signaled": False, "identity_mismatch": False}
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while time.monotonic() < deadline:
        if not alive_fn(pid):
            return {"was_alive": True, "signaled": True, "identity_mismatch": False}
        sleep_fn(0.05)
    if alive_fn(pid):
        recheck = identity_fn(pid)
        if _identity_matches(expected_identity, recheck):
            try:
                kill_fn(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            except (ProcessLookupError, OSError):
                pass
    return {"was_alive": True, "signaled": True, "identity_mismatch": False}


def _clear_tts_temp_files(bridge_dir: Path) -> int:
    tts_dir = Path(bridge_dir) / "tts"
    if not tts_dir.is_dir() or tts_dir.is_symlink():
        return 0
    removed = 0
    for item in list(tts_dir.iterdir()):
        if item.is_symlink() or item.is_file():
            try:
                item.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def _systemctl_cmd(
    action: str,
    unit_name: str,
    *,
    systemctl_bin: str = SYSTEMCTL_BIN,
    sudo_bin: str = SUDO_BIN,
    euid_fn: Callable[[], int] | None = None,
) -> list[str]:
    """Use `sudo -n /usr/bin/systemctl` when running as non-root (e.g. COS user `sompong`)."""
    get_uid = euid_fn if euid_fn is not None else getattr(os, "geteuid", lambda: 0)
    if get_uid() == 0:
        return [systemctl_bin, action, unit_name]
    return [sudo_bin, "-n", systemctl_bin, action, unit_name]


def _resolve_public_status_path(bridge_dir: Path, environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    explicit = str(env.get("DISCORD_VOICE_PUBLIC_STATUS_PATH") or "").strip()
    if explicit:
        return Path(explicit)
    if os.name != "nt" and Path(bridge_dir).resolve() == DEFAULT_BRIDGE_DIR.resolve():
        return PUBLIC_STATUS_PATH
    if os.name != "nt" and (PUBLIC_STATUS_PATH.exists() or PUBLIC_STATUS_PATH.parent.is_dir()):
        return PUBLIC_STATUS_PATH
    return Path(bridge_dir) / "public_status.json"


class VoiceSessionManager:
    """On-demand systemd session controller & PID-verified crash-safe stop (`state/voice-bridge/session.json`)."""

    def __init__(
        self,
        bridge_dir: Path | None = None,
        *,
        unit_name: str = SYSTEMD_UNIT_NAME,
        public_status_path: Path | None = None,
    ) -> None:
        self.bridge_dir = DEFAULT_BRIDGE_DIR if bridge_dir is None else Path(bridge_dir)
        self.session_path = self.bridge_dir / "session.json"
        self.public_status_path = (
            _resolve_public_status_path(self.bridge_dir) if public_status_path is None else Path(public_status_path)
        )
        self.unit_name = unit_name

    def write_public_status(self, state: str, **extra: Any) -> dict[str, Any] | None:
        payload: dict[str, Any] = {
            "state": str(state),
            "unit": self.unit_name,
            "updated_at": _utc_now_iso(),
            **extra,
        }
        try:
            return write_public_status_json(self.public_status_path, payload)
        except OSError:
            return None

    def read_public_status(self) -> dict[str, Any] | None:
        try:
            return read_private_json(self.public_status_path)
        except OSError:
            return None

    def status(
        self,
        *,
        alive_fn: Callable[[int | None], bool] = _pid_alive,
        systemctl_bin: str = SYSTEMCTL_BIN,
        sudo_bin: str = SUDO_BIN,
        euid_fn: Callable[[], int] | None = None,
        systemctl_fn: Callable[..., Any] = subprocess.run,
        check_unit: bool = True,
    ) -> dict[str, Any]:
        def _verify_live(out: dict[str, Any]) -> dict[str, Any]:
            if check_unit and out.get("state") in ("active", "starting"):
                unit_state = self._query_unit_state(
                    systemctl_bin=systemctl_bin,
                    sudo_bin=sudo_bin,
                    euid_fn=euid_fn,
                    systemctl_fn=systemctl_fn,
                )
                out["unit_state"] = unit_state
                if unit_state in ("inactive", "failed", "dead", "deactivating"):
                    out["state"] = "stopped"
                    out["stop_reason"] = "unit_not_active"
                    out["alive"] = False
                elif unit_state == "activating":
                    out["state"] = "starting"
            return out

        try:
            rec = read_private_json(self.session_path)
        except PermissionError:
            pub = self.read_public_status()
            if pub:
                return _verify_live(dict(pub))
            return {"state": "unknown", "unit": self.unit_name, "alive": None, "reason": "permission_denied"}
        if not rec:
            pub = self.read_public_status()
            if pub:
                return _verify_live(dict(pub))
            return {"state": "stopped", "pid": None, "sidecar_pid": None, "alive": False, "unit": self.unit_name}
        pid = rec.get("pid")
        spid = rec.get("sidecar_pid")
        bridge_alive = alive_fn(pid)
        sidecar_alive = alive_fn(spid)
        out = dict(rec)
        out["unit"] = self.unit_name
        out["bridge_alive"] = bridge_alive
        out["sidecar_alive"] = sidecar_alive
        out["alive"] = bridge_alive or sidecar_alive
        if out.get("state") in ("starting", "active") and not bridge_alive:
            out["stale"] = True
        return _verify_live(out)

    def mark_active(
        self,
        *,
        pid: int,
        sidecar_pid: int | None,
        max_session_s: int,
        auto_leave_grace_s: int,
        now_ts: float | None = None,
        identity_fn: Callable[[int | None], dict[str, Any] | None] = _read_proc_identity,
    ) -> dict[str, Any]:
        if max_session_s < 1 or max_session_s > MAX_ALLOWED_SESSION_S:
            raise VoiceCircuitBreakerError(f"invalid_max_session_s: {max_session_s}")
        ts = time.time() if now_ts is None else float(now_ts)
        spid = int(sidecar_pid) if isinstance(sidecar_pid, int) and sidecar_pid > 0 else None
        rec = {
            "state": "active",
            "unit": self.unit_name,
            "session_id": f"vs-{int(ts * 1000)}",
            "pid": int(pid),
            "bridge_identity": identity_fn(int(pid)),
            "sidecar_pid": spid,
            "sidecar_identity": identity_fn(spid) if spid else None,
            "started_at": _utc_now_iso(),
            "started_ts": ts,
            "deadline_ts": ts + int(max_session_s),
            "max_session_s": int(max_session_s),
            "auto_leave_grace_s": int(auto_leave_grace_s),
            "rss_mb_before": _read_rss_mb(),
            "rss_mb_after": None,
            "stop_reason": None,
            "stopped_at": None,
        }
        write_private_json(self.session_path, rec)
        self.write_public_status(
            "active",
            session_id=rec["session_id"],
            started_at=rec["started_at"],
            deadline_ts=rec["deadline_ts"],
            max_session_s=rec["max_session_s"],
            auto_leave_grace_s=rec["auto_leave_grace_s"],
            stop_reason=None,
            preflight_errors=[],
        )
        return rec

    def mark_stopped(self, reason: str, *, clear_temp: bool = True) -> dict[str, Any]:
        rec = read_private_json(self.session_path) or {}
        removed = _clear_tts_temp_files(self.bridge_dir) if clear_temp else 0
        updated = {
            **rec,
            "state": "stopped",
            "unit": self.unit_name,
            "pid": None,
            "bridge_identity": None,
            "sidecar_pid": None,
            "sidecar_identity": None,
            "stop_reason": str(reason),
            "stopped_at": _utc_now_iso(),
            "temp_files_removed": removed,
            "rss_mb_after": _read_rss_mb(),
        }
        write_private_json(self.session_path, updated)
        self.write_public_status(
            "stopped",
            session_id=updated.get("session_id"),
            stop_reason=updated["stop_reason"],
        )
        return updated

    def _query_unit_state(
        self,
        *,
        systemctl_bin: str = SYSTEMCTL_BIN,
        sudo_bin: str = SUDO_BIN,
        euid_fn: Callable[[], int] | None = None,
        systemctl_fn: Callable[..., Any] = subprocess.run,
    ) -> str:
        cmd = _systemctl_cmd(
            "is-active",
            self.unit_name,
            systemctl_bin=systemctl_bin,
            sudo_bin=sudo_bin,
            euid_fn=euid_fn,
        )
        try:
            res = systemctl_fn(cmd, check=False, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return "unknown"
        return (getattr(res, "stdout", "") or "").strip().lower() or "unknown"

    def start_session(
        self,
        *,
        wait_s: float = DEFAULT_START_WAIT_S,
        poll_interval_s: float = 0.25,
        systemctl_bin: str = SYSTEMCTL_BIN,
        sudo_bin: str = SUDO_BIN,
        euid_fn: Callable[[], int] | None = None,
        systemctl_fn: Callable[..., Any] = subprocess.run,
        monotonic_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Any] = time.sleep,
    ) -> dict[str, Any]:
        """Start via org-discord-voice.service and wait for state=active or preflight/unit failure."""
        prev_pub = self.read_public_status()
        if prev_pub is not None and prev_pub.get("state") == "active":
            cur_state = self._query_unit_state(
                systemctl_bin=systemctl_bin,
                sudo_bin=sudo_bin,
                euid_fn=euid_fn,
                systemctl_fn=systemctl_fn,
            )
            if cur_state == "active":
                return {
                    "ok": True,
                    "unit": self.unit_name,
                    "action": "start",
                    "state": "active",
                    "unit_state": "active",
                    "already_running": True,
                    "status": prev_pub,
                }
        cmd = _systemctl_cmd(
            "start",
            self.unit_name,
            systemctl_bin=systemctl_bin,
            sudo_bin=sudo_bin,
            euid_fn=euid_fn,
        )
        try:
            res = systemctl_fn(cmd, check=False, capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired) as exc:
            reason = "systemctl_timeout" if isinstance(exc, subprocess.TimeoutExpired) else "systemctl_unavailable"
            return {"ok": False, "reason": reason, "error": type(exc).__name__, "unit": self.unit_name}
        rc = getattr(res, "returncode", 1)
        if rc != 0:
            err = (getattr(res, "stderr", "") or "").strip()[:240]
            return {
                "ok": False,
                "reason": "systemctl_start_failed",
                "returncode": int(rc),
                "stderr": err,
                "unit": self.unit_name,
            }

        deadline = monotonic_fn() + max(0.0, float(wait_s))
        last_unit_state = "activating"
        pub = prev_pub
        while True:
            pub = self.read_public_status()
            is_fresh = pub is not None and pub != prev_pub
            last_unit_state = self._query_unit_state(
                systemctl_bin=systemctl_bin,
                sudo_bin=sudo_bin,
                euid_fn=euid_fn,
                systemctl_fn=systemctl_fn,
            )
            if is_fresh and pub is not None and pub.get("state") == "active" and last_unit_state == "active":
                return {
                    "ok": True,
                    "unit": self.unit_name,
                    "action": "start",
                    "state": "active",
                    "unit_state": last_unit_state,
                    "status": pub,
                }
            if is_fresh and pub is not None and pub.get("state") in ("preflight_failed", "failed"):
                errors = extract_error_codes(pub.get("preflight_errors") or [])
                return {
                    "ok": False,
                    "unit": self.unit_name,
                    "action": "start",
                    "reason": "preflight_failed" if pub.get("state") == "preflight_failed" else "start_failed",
                    "unit_state": last_unit_state,
                    "errors": errors,
                    "status": pub,
                }
            if last_unit_state in ("failed", "inactive", "deactivating", "dead"):
                pub = self.read_public_status()
                is_fresh = pub is not None and pub != prev_pub
                errors = extract_error_codes(pub.get("preflight_errors") or []) if is_fresh and isinstance(pub, dict) else []
                return {
                    "ok": False,
                    "unit": self.unit_name,
                    "action": "start",
                    "reason": "preflight_failed" if errors else "unit_exited",
                    "unit_state": last_unit_state,
                    "errors": errors,
                    "status": pub,
                }
            if monotonic_fn() >= deadline:
                return {
                    "ok": False,
                    "unit": self.unit_name,
                    "action": "start",
                    "reason": "start_timeout",
                    "unit_state": last_unit_state,
                    "wait_s": float(wait_s),
                    "status": pub,
                }
            sleep_fn(max(0.01, float(poll_interval_s)))

    def stop_session(
        self,
        *,
        reason: str = "manual_stop",
        timeout_s: float = 3.0,
        systemctl_bin: str = SYSTEMCTL_BIN,
        sudo_bin: str = SUDO_BIN,
        euid_fn: Callable[[], int] | None = None,
        systemctl_fn: Callable[..., Any] = subprocess.run,
        use_systemctl: bool = True,
        kill_fn: Callable[[int, int], Any] = os.kill,
        alive_fn: Callable[[int | None], bool] = _pid_alive,
        identity_fn: Callable[[int | None], dict[str, Any] | None] = _read_proc_identity,
        sleep_fn: Callable[[float], Any] = time.sleep,
    ) -> dict[str, Any]:
        """Stop via systemctl (sudo -n when non-root), then identity-verified fallback when readable."""
        systemctl_rc: int | None = None
        if use_systemctl:
            cmd = _systemctl_cmd(
                "stop",
                self.unit_name,
                systemctl_bin=systemctl_bin,
                sudo_bin=sudo_bin,
                euid_fn=euid_fn,
            )
            try:
                sres = systemctl_fn(
                    cmd,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                systemctl_rc = int(getattr(sres, "returncode", 1))
            except (OSError, subprocess.TimeoutExpired):
                systemctl_rc = None

        try:
            rec = read_private_json(self.session_path)
        except PermissionError:
            return {
                "ok": systemctl_rc == 0,
                "unit": self.unit_name,
                "systemctl_rc": systemctl_rc,
                "state": "stopped" if systemctl_rc == 0 else "unknown",
                "reason": reason,
                "status": self.read_public_status(),
            }
        if not rec:
            removed = _clear_tts_temp_files(self.bridge_dir)
            return {
                "ok": True,
                "unit": self.unit_name,
                "systemctl_rc": systemctl_rc,
                "state": "stopped",
                "already_stopped": True,
                "reason": reason,
                "sidecar_was_alive": False,
                "bridge_was_alive": False,
                "sidecar_identity_mismatch": False,
                "bridge_identity_mismatch": False,
                "temp_files_removed": removed,
                "ram_returned": True,
            }

        spid = rec.get("sidecar_pid")
        s_res = _terminate_verified_pid(
            spid if isinstance(spid, int) else None,
            rec.get("sidecar_identity"),
            timeout_s=timeout_s,
            kill_fn=kill_fn,
            alive_fn=alive_fn,
            identity_fn=identity_fn,
            sleep_fn=sleep_fn,
        )
        bpid = rec.get("pid")
        if isinstance(bpid, int) and bpid != os.getpid():
            b_res = _terminate_verified_pid(
                bpid,
                rec.get("bridge_identity"),
                timeout_s=timeout_s,
                kill_fn=kill_fn,
                alive_fn=alive_fn,
                identity_fn=identity_fn,
                sleep_fn=sleep_fn,
            )
        else:
            b_res = {"was_alive": False, "signaled": False, "identity_mismatch": False}

        updated = self.mark_stopped(reason, clear_temp=True)
        return {
            "ok": True,
            "unit": self.unit_name,
            "systemctl_rc": systemctl_rc,
            "state": "stopped",
            "reason": reason,
            "sidecar_was_alive": s_res["was_alive"],
            "sidecar_signaled": s_res["signaled"],
            "sidecar_identity_mismatch": s_res["identity_mismatch"],
            "bridge_was_alive": b_res["was_alive"],
            "bridge_signaled": b_res["signaled"],
            "bridge_identity_mismatch": b_res["identity_mismatch"],
            "temp_files_removed": updated.get("temp_files_removed", 0),
            "ram_returned": True,
            "session": updated,
        }


def process_ceo_utterance(
    msg: Mapping[str, Any],
    *,
    out_stream: Any,
    bridge: AdvisoryBridge,
    context_window: ConversationWindow,
    budget: MonthlyBudgetTracker,
    limiter: HourlyCallLimiter,
    latency_path: Path,
    snapshot: Mapping[str, Any] | None = None,
    model: str = DEFAULT_MODEL,
    environ: Mapping[str, str] | None = None,
    stt_fn: Callable[..., dict[str, Any]] = transcribe_ceo_audio,
    llm_fn: Callable[..., dict[str, Any]] = stream_voice_answer,
    tts_stream_fn: Callable[..., dict[str, Any]] = stream_edge_tts_to_sidecar,
    cancel_event: threading.Event | None = None,
    write_lock: threading.Lock | None = None,
    active_turns: dict[str, dict[str, Any]] | None = None,
    finalize_immediately: bool = False,
) -> dict[str, Any]:
    """Handle one ceo_utterance event: optional in-memory STT -> Brain SSE -> streamed edge-tts -> latency log."""
    turn_id = str(msg.get("turnId") or msg.get("query_id") or f"u-{int(time.time() * 1000)}").strip()
    if not _SAFE_ID_RE.fullmatch(turn_id):
        turn_id = f"u-{int(time.time() * 1000)}"
    role = normalize_voice_cxo_role(str(msg.get("target_cxo") or "cos"))
    if role not in CXO_ROLES:
        role = "cos"
    eos_ts_ms = float(msg.get("eosTsMs") or (time.time() * 1000.0))
    stt_ms = 0.0
    transcript = str(msg.get("text") or "").strip()

    audio_b64 = msg.get("audioB64")
    if not transcript and isinstance(audio_b64, str) and audio_b64:
        audio_bytes = base64.b64decode(audio_b64)
        mime_type = str(msg.get("mimeType") or "audio/wav")
        try:
            stt_res = stt_fn(
                audio_bytes,
                mime_type=mime_type,
                model=model,
                environ=environ,
                budget=budget,
                limiter=limiter,
            )
        finally:
            del audio_bytes
        transcript = str(stt_res.get("text") or "").strip()
        stt_ms = float(stt_res.get("stt_ms") or 0.0)

    if cancel_event is not None and cancel_event.is_set():
        return {"ok": True, "dropped_barge_in": True, "turn_id": turn_id}

    if not transcript:
        return {"ok": False, "reason": "empty_transcript", "turn_id": turn_id}

    # Explicit read-only action boundary gate before any LLM/CXO call.
    decision = check_voice_action_boundary(transcript)
    if decision.requires_run_card:
        spoken = sanitize_spoken_thai(decision.advisory_reply)
        _emit_jsonl(
            out_stream,
            {"type": "post_text", "role": "cos", "text": decision.advisory_reply},
            write_lock=write_lock,
        )
        tts_res = tts_stream_fn(
            spoken,
            "cos",
            turn_id,
            out_stream,
            cancel_event=cancel_event,
            write_lock=write_lock,
        )
        rec = {
            "turn_id": turn_id,
            "role": "cos",
            "model": validate_model(model),
            "eos_ts_ms": eos_ts_ms,
            "stt_ms": stt_ms,
            "llm_first_token_ms": 0.0,
            "first_audio_ms": float(tts_res.get("first_audio_ms") or 0.0),
        }
        if finalize_immediately:
            rec["played_ms"] = rec["first_audio_ms"]
            rec["total_ms"] = round(stt_ms + rec["first_audio_ms"], 2)
            record_latency_turn(latency_path, rec)
        elif active_turns is not None:
            active_turns[turn_id] = rec
        return {"ok": True, "blocked_action": True, "turn_id": turn_id, "latency": rec}

    if role != "cos":
        res = bridge.enqueue_query(turn_id, role, transcript)
        if res["status"] == "parked":
            _emit_jsonl(
                out_stream,
                {"type": "post_text", "role": "cos", "text": f"Query {turn_id} parked for {role} ({res['reason']})."},
                write_lock=write_lock,
            )
        return {"ok": True, "delegated_role": role, "turn_id": turn_id, "status": res["status"]}

    snap = build_status_snapshot(ROOT) if snapshot is None else snapshot
    llm_res = llm_fn(
        transcript,
        snap,
        context_window=context_window,
        model=model,
        environ=environ,
        budget=budget,
        limiter=limiter,
        cancel_event=cancel_event,
    )
    if llm_res.get("cancelled") or (cancel_event is not None and cancel_event.is_set()):
        return {"ok": True, "dropped_barge_in": True, "turn_id": turn_id}

    spoken_text = str(llm_res.get("spoken_text") or "").strip()
    full_text = str(llm_res.get("full_text") or spoken_text).strip()
    if full_text:
        _emit_jsonl(
            out_stream,
            {"type": "post_text", "role": role, "text": full_text[:1950]},
            write_lock=write_lock,
        )
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": True, "dropped_barge_in": True, "turn_id": turn_id}
    tts_res = tts_stream_fn(
        spoken_text,
        role,
        turn_id,
        out_stream,
        cancel_event=cancel_event,
        write_lock=write_lock,
    )
    rec = {
        "turn_id": turn_id,
        "role": role,
        "model": str(llm_res.get("model") or model),
        "eos_ts_ms": eos_ts_ms,
        "stt_ms": round(stt_ms, 2),
        "llm_first_token_ms": round(float(llm_res.get("llm_first_token_ms") or 0.0), 2),
        "first_audio_ms": round(float(tts_res.get("first_audio_ms") or 0.0), 2),
    }
    if finalize_immediately:
        rec["played_ms"] = rec["first_audio_ms"]
        rec["total_ms"] = round(rec["stt_ms"] + rec["llm_first_token_ms"] + rec["first_audio_ms"], 2)
        record_latency_turn(latency_path, rec)
    elif active_turns is not None:
        active_turns[turn_id] = rec
    return {"ok": True, "blocked_action": False, "turn_id": turn_id, "latency": rec, "spoken_text": spoken_text}


def dispatch_ready_replies(
    bridge: AdvisoryBridge,
    out_stream: Any,
    *,
    tts_dir: Path | None = None,
    tts_fn: Callable[[str, str, Path], Path] = synthesize_edge_tts,
    write_lock: threading.Lock | None = None,
) -> int:
    """Post full_text and synthesized spoken_summary; run TTS OUTSIDE write_lock."""
    audio_dir = (bridge.bridge_dir / "tts") if tts_dir is None else Path(tts_dir)
    sent = 0
    for reply in bridge.collect_ready_replies():
        body = reply["full_text"]
        if reply["run_card_url"]:
            body = f"{body}\n/run Card: {reply['run_card_url']}"
        _emit_jsonl(out_stream, {"type": "post_text", "role": reply["role"], "text": body}, write_lock=write_lock)
        audio_out = audio_dir / f"{reply['query_id']}-{reply['role']}.mp3"
        try:
            # Synthesize completely outside write_lock so barge-in and other writes never stall.
            mp3_path = tts_fn(reply["spoken_summary"], reply["role"], audio_out)
            _emit_jsonl(
                out_stream,
                {
                    "type": "speak",
                    "role": reply["role"],
                    "audioPath": str(mp3_path),
                    "text": reply["spoken_summary"],
                },
                write_lock=write_lock,
            )
        except Exception as exc:  # noqa: BLE001 -- text reply already delivered; log TTS degradation safely
            _emit_jsonl(sys.stderr, {"type": "tts_degraded", "query_id": reply["query_id"], "error": type(exc).__name__})
        bridge.mark_reply_dispatched(reply["query_id"])
        sent += 1
    return sent


def supervise_sidecar(
    proc: Any,
    *,
    bridge_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
    model: str = DEFAULT_MODEL,
    max_session_s: float = DEFAULT_MAX_SESSION_S,
    auto_leave_grace_s: float = DEFAULT_AUTO_LEAVE_GRACE_S,
    poll_interval_s: float = 0.05,
    utterance_fn: Callable[..., dict[str, Any]] | None = None,
    tts_stream_fn: Callable[..., dict[str, Any]] = stream_edge_tts_to_sidecar,
    reply_tts_fn: Callable[[str, str, Path], Path] = synthesize_edge_tts,
    monotonic_fn: Callable[[], float] = time.monotonic,
    time_fn: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Supervise a running sidecar with worker-thread turns, barge-in, per-turn error recovery,
    independent Python max-session timer, and CEO-left/CEO-joined auto-stop."""
    bdir = DEFAULT_BRIDGE_DIR if bridge_dir is None else Path(bridge_dir)
    manager = VoiceSessionManager(bdir)
    bridge = AdvisoryBridge(bdir)
    context_window = ConversationWindow()
    budget = MonthlyBudgetTracker(bdir / "usage.json")
    limiter = HourlyCallLimiter()
    latency_path = bdir / "latency.jsonl"
    active_turns: dict[str, dict[str, Any]] = {}
    write_lock = threading.Lock()
    state_lock = threading.Lock()
    active_turn_cancel: list[threading.Event] = []
    worker_threads: list[threading.Thread] = []
    reply_thread: threading.Thread | None = None
    deadline_event = threading.Event()
    stop_reason = "sidecar_exited"
    ceo_left_at: float | None = None
    mono_deadline = monotonic_fn() + float(max_session_s)
    proc_pid = getattr(proc, "pid", None)
    manager.mark_active(
        pid=os.getpid(),
        sidecar_pid=int(proc_pid) if isinstance(proc_pid, int) and proc_pid > 0 else None,
        max_session_s=max(1, int(round(max_session_s))),
        auto_leave_grace_s=max(0, int(round(auto_leave_grace_s))),
        now_ts=time_fn(),
    )

    def _safe_emit_stdin(payload: Mapping[str, Any]) -> None:
        if proc.stdin is None:
            return
        try:
            _emit_jsonl(proc.stdin, payload, write_lock=write_lock)
        except Exception:  # noqa: BLE001 -- sidecar pipe may already be closed
            pass

    def _cancel_active_turn() -> None:
        with state_lock:
            for ev in active_turn_cancel:
                ev.set()

    def _handle_turn_worker(msg: Mapping[str, Any], turn_cancel: threading.Event) -> None:
        turn_id = str(msg.get("turnId") or msg.get("query_id") or f"u-{int(time_fn() * 1000)}").strip()
        if not _SAFE_ID_RE.fullmatch(turn_id):
            turn_id = f"u-{int(time_fn() * 1000)}"
        try:
            if utterance_fn is not None:
                utterance_fn(msg, proc.stdin, active_turns, turn_cancel, write_lock)
            else:
                process_ceo_utterance(
                    msg,
                    out_stream=proc.stdin,
                    bridge=bridge,
                    context_window=context_window,
                    budget=budget,
                    limiter=limiter,
                    latency_path=latency_path,
                    model=model,
                    environ=environ,
                    tts_stream_fn=tts_stream_fn,
                    cancel_event=turn_cancel,
                    write_lock=write_lock,
                    active_turns=active_turns,
                )
        except Exception as exc:  # noqa: BLE001 -- keep room open across single-turn API/TTS failures
            err_payload: dict[str, Any] = {
                "type": "turn_error",
                "turnId": turn_id,
                "error": type(exc).__name__,
            }
            if isinstance(exc, urllib.error.HTTPError):
                err_payload["status"] = int(exc.code)
            _emit_jsonl(sys.stderr, err_payload)
            _safe_emit_stdin({"type": "speak_stream_cancel", "role": "cos", "turnId": turn_id})
            if isinstance(exc, VoiceCircuitBreakerError):
                _safe_emit_stdin({"type": "post_text", "role": "cos", "text": f"Voice guard: {exc}"})
            elif not turn_cancel.is_set():
                try:
                    tts_stream_fn(
                        DEFAULT_FALLBACK_ERROR_THAI,
                        "cos",
                        f"{turn_id}-err",
                        proc.stdin,
                        cancel_event=turn_cancel,
                        write_lock=write_lock,
                    )
                except Exception:  # noqa: BLE001 -- TTS itself may be down; always release floor
                    _safe_emit_stdin({"type": "speak_stream_cancel", "role": "cos", "turnId": f"{turn_id}-err"})
        finally:
            with state_lock:
                if turn_cancel in active_turn_cancel:
                    active_turn_cancel.remove(turn_cancel)

    def _stop_proc() -> None:
        _cancel_active_turn()
        _safe_emit_stdin({"type": "shutdown"})
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()

    def _on_deadline() -> None:
        deadline_event.set()
        _cancel_active_turn()
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    timer = threading.Timer(float(max_session_s), _on_deadline)
    timer.daemon = True
    timer.start()

    sig_stop_event = threading.Event()
    prev_sigterm = None
    is_main = threading.current_thread() is threading.main_thread()
    if is_main and hasattr(signal, "SIGTERM"):
        try:
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, lambda _s, _f: sig_stop_event.set())
        except (ValueError, OSError):
            prev_sigterm = None

    line_q: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    line_q.put(raw_line)
        except Exception:  # noqa: BLE001 -- pipe closed during teardown
            pass
        finally:
            line_q.put(None)

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()

    eof = False
    try:
        while True:
            worker_threads[:] = [t for t in worker_threads if t.is_alive()]
            if sig_stop_event.is_set():
                stop_reason = "signal_stop"
                break
            if deadline_event.is_set() or monotonic_fn() >= mono_deadline:
                stop_reason = "max_session_reached"
                break
            if ceo_left_at is not None and monotonic_fn() >= ceo_left_at + float(auto_leave_grace_s):
                stop_reason = "ceo_left_auto_stop"
                break
            if proc.poll() is not None and line_q.empty() and not worker_threads:
                stop_reason = "max_session_reached" if (deadline_event.is_set() or monotonic_fn() >= mono_deadline) else "sidecar_exited"
                break
            try:
                raw_line = line_q.get(timeout=max(0.01, float(poll_interval_s)))
            except queue.Empty:
                continue
            if raw_line is None:
                eof = True
                if proc.poll() is not None and not worker_threads:
                    stop_reason = "max_session_reached" if (deadline_event.is_set() or monotonic_fn() >= mono_deadline) else "sidecar_exited"
                    break
                continue
            raw = raw_line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype == "ceo_left":
                if ceo_left_at is None:
                    ceo_left_at = monotonic_fn()
            elif mtype == "ceo_joined":
                ceo_left_at = None
            elif mtype == "ceo_speaking_start":
                ceo_left_at = None
                _cancel_active_turn()
            elif mtype == "played":
                turn_id = str(msg.get("turnId") or "").strip()
                pending = active_turns.pop(turn_id, None)
                if pending:
                    played_ts = float(msg.get("tsMs") or (time_fn() * 1000.0))
                    pending["played_ms"] = round(max(0.0, played_ts - float(pending["eos_ts_ms"])), 2)
                    pending["total_ms"] = pending["played_ms"]
                    record_latency_turn(latency_path, pending)
            elif mtype == "ceo_utterance":
                ceo_left_at = None
                _cancel_active_turn()
                turn_cancel = threading.Event()
                with state_lock:
                    active_turn_cancel.append(turn_cancel)
                worker = threading.Thread(
                    target=_handle_turn_worker,
                    args=(msg, turn_cancel),
                    daemon=True,
                )
                worker_threads.append(worker)
                worker.start()
            if proc.stdin is not None and (reply_thread is None or not reply_thread.is_alive()):
                def _dispatch_replies() -> None:
                    try:
                        dispatch_ready_replies(
                            bridge,
                            proc.stdin,
                            tts_fn=reply_tts_fn,
                            write_lock=write_lock,
                        )
                    except Exception as exc:  # noqa: BLE001
                        _emit_jsonl(sys.stderr, {"type": "dispatch_error", "error": type(exc).__name__})

                reply_thread = threading.Thread(target=_dispatch_replies, daemon=True)
                reply_thread.start()
            if eof and proc.poll() is not None and not worker_threads:
                break
    finally:
        timer.cancel()
        if prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except (ValueError, OSError):
                pass
        _stop_proc()
        for t in worker_threads:
            t.join(timeout=1.5)
        if reply_thread is not None:
            reply_thread.join(timeout=1.5)
        manager.mark_stopped(stop_reason, clear_temp=True)
    return {
        "returncode": int(proc.returncode or 0),
        "stop_reason": stop_reason,
    }


def serve_stdio(
    environ: Mapping[str, str] | None = None,
    *,
    bridge_dir: Path | None = None,
    public_status_path: Path | None = None,
    max_session_s: int = DEFAULT_MAX_SESSION_S,
    auto_leave_grace_s: int = DEFAULT_AUTO_LEAVE_GRACE_S,
    model: str = DEFAULT_MODEL,
) -> int:
    """Run preflight (incl. Node >= 22, node_modules, ffmpeg), then supervise sidecar with minimal env."""
    env = os.environ if environ is None else environ
    bdir = DEFAULT_BRIDGE_DIR if bridge_dir is None else Path(bridge_dir)
    pub_path = _resolve_public_status_path(bdir, env) if public_status_path is None else Path(public_status_path)
    mgr = VoiceSessionManager(bdir, public_status_path=pub_path)
    mgr.write_public_status("starting", model=model, preflight_errors=[])
    report = run_preflight(env, model=model, check_runtime_deps=True)
    if not report["ok"]:
        err_codes = extract_error_codes(report["errors"])
        mgr.write_public_status(
            "preflight_failed",
            model=model,
            node_version=str(report.get("node_version") or ""),
            preflight_errors=err_codes,
        )
        _emit_jsonl(sys.stderr, {"type": "preflight_failed", "errors": err_codes})
        return 2
    if max_session_s < 1 or max_session_s > MAX_ALLOWED_SESSION_S:
        mgr.write_public_status("failed", model=model, preflight_errors=["invalid_max_session_s"])
        _emit_jsonl(sys.stderr, {"type": "invalid_max_session_s", "max_session_s": max_session_s})
        return 2

    sidecar = ROOT / "tools" / "discord_voice" / "sidecar.mjs"
    if not sidecar.exists():
        mgr.write_public_status("failed", model=model, preflight_errors=["sidecar_missing"])
        _emit_jsonl(sys.stderr, {"type": "sidecar_missing", "path": str(sidecar)})
        return 2

    node_bin = report.get("node_bin") or resolve_node_binary(env)
    proc = subprocess.Popen(
        [node_bin, str(sidecar)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        text=True,
        env=build_sidecar_env(env),
    )
    res = supervise_sidecar(
        proc,
        bridge_dir=bdir,
        environ=env,
        model=model,
        max_session_s=max_session_s,
        auto_leave_grace_s=auto_leave_grace_s,
    )
    return int(res["returncode"])


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="T007 Discord Voice Phase 1 bridge & preflight CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    pf = sub.add_parser("preflight", help="Verify all 7 CFO/security circuit breakers (never prints secrets)")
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

    sv = sub.add_parser("serve", help="Run preflight and supervise the Node v22 Discord sidecar")
    sv.add_argument("--max-session-s", type=int, default=DEFAULT_MAX_SESSION_S)
    sv.add_argument("--auto-leave-grace-s", type=int, default=DEFAULT_AUTO_LEAVE_GRACE_S)
    sv.add_argument("--bridge-dir", default=str(DEFAULT_BRIDGE_DIR))
    sv.add_argument("--model", default=DEFAULT_MODEL)

    start_p = sub.add_parser("start", help="Start org-discord-voice.service on demand (COS-callable)")
    start_p.add_argument("--bridge-dir", default=str(DEFAULT_BRIDGE_DIR))
    start_p.add_argument("--wait-s", type=float, default=DEFAULT_START_WAIT_S)
    start_p.add_argument("--json", action="store_true")

    stop_p = sub.add_parser("stop", help="Crash-safe stop for the voice room session (COS-callable)")
    stop_p.add_argument("--reason", default="manual_stop")
    stop_p.add_argument("--bridge-dir", default=str(DEFAULT_BRIDGE_DIR))
    stop_p.add_argument("--json", action="store_true")

    ss_p = sub.add_parser("session-status", help="Show active/stopped session state")
    ss_p.add_argument("--bridge-dir", default=str(DEFAULT_BRIDGE_DIR))
    ss_p.add_argument("--json", action="store_true")

    lr_p = sub.add_parser("latency-report", help="Report median and p95 per-stage latencies (no chat text)")
    lr_p.add_argument("--bridge-dir", default=str(DEFAULT_BRIDGE_DIR))
    lr_p.add_argument("--json", action="store_true")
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
        return serve_stdio(
            bridge_dir=Path(args.bridge_dir),
            max_session_s=args.max_session_s,
            auto_leave_grace_s=args.auto_leave_grace_s,
            model=args.model,
        )

    if args.command == "start":
        mgr = VoiceSessionManager(Path(args.bridge_dir))
        res = mgr.start_session(wait_s=args.wait_s)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 2

    if args.command == "stop":
        mgr = VoiceSessionManager(Path(args.bridge_dir))
        res = mgr.stop_session(reason=args.reason)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "session-status":
        mgr = VoiceSessionManager(Path(args.bridge_dir))
        print(json.dumps(mgr.status(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "latency-report":
        records = read_latency_records(Path(args.bridge_dir) / "latency.jsonl")
        print(json.dumps(summarize_latency(records), ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
