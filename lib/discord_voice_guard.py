"""Six mandatory CFO circuit breakers and safe IPC primitives for T007 Discord Voice Phase 1.

Phase 1 ("Option B-Lite — $0 Fast-Path", CEO GO Q-20261230-2051-8d63):
  1. Isolated Gemini key (never CARE_GEMINI_API_KEY / GEMINI_API_KEY), strict model allowlist,
     <= 12-turn sliding window + rolling summary, <= $10/mo list-credit cap ($0.00 real cash),
     and hard permanent ban on paid LLM/TTS providers.
  2. Colab Voice hard-disabled in Phase 1 (COLAB_VOICE_ENABLED = False).
  3. Anti-loop: 1 ear (cos) + N-1 selfDeaf bots, strict numeric CEO user ID allowlist,
     max_consecutive_agent_turns = 2, and max_llm_calls_per_hour = 120.
  4. Read-only 2-layer architecture: mandatory `[VOICE-ADVISORY READ-ONLY NO-EXEC]` prefix,
     idle-only single-CXO wake (>= 60s cooldown), hard `/run` refusal for exec/spend/send actions,
     and O_NOFOLLOW 0600 JSON IPC under `state/voice-bridge/`.
  5. Host fill pre-check (< 85% RAM/CPU, < 89.5% disk) paired with systemd `MemoryMax=384M`.
  6. Zero-cost transport (Discord Voice WebSocket; Phase-2 Cloudflare Tunnel / Tailscale only;
     paid ngrok banned).

Stdlib-only so tests and preflight checks run cleanly on any Python 3.12+ host.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hmac
import ipaddress
import json
import math
import os
from pathlib import Path

from lib import org_identity
import re
import time
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRIDGE_DIR = ROOT / "state" / "voice-bridge"

# --- Breaker 1 constants ---
PRIMARY_KEY_ENV = "GEMINI_DISCORD_VOICE_API_KEY"
ALIAS_KEY_ENV = "DISCORD_VOICE_GEMINI_KEY"
FORBIDDEN_KEY_ENVS = ("CARE_GEMINI_API_KEY", "GEMINI_API_KEY")
ALLOWED_MODELS = ("gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-3-flash-preview")
GEMINI_API_HOST = "generativelanguage.googleapis.com"
# Official Gemini Developer API paid-tier list-credit rates (USD per 1M tokens).
# Output rate includes reasoning tokens (usageMetadata.thoughtsTokenCount).
GEMINI_LIST_RATES_USD_PER_1M: dict[str, dict[str, float]] = {
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50, "audio_input": 0.30},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40, "audio_input": 0.30},
    "gemini-3-flash-preview": {"input": 0.50, "output": 3.00, "audio_input": 1.00},
}
DEFAULT_NODE_V22_BIN = "/opt/node-v22/bin/node"
MIN_NODE_MAJOR = 22
REQUIRED_SIDECAR_PACKAGES = (
    "@discordjs/voice",
    "@snazzah/davey",
    "discord.js",
    "opusscript",
    "prism-media",
)
SYSTEMD_UNIT_NAME = "org-discord-voice.service"
SYSTEMCTL_BIN = "/usr/bin/systemctl"
SUDO_BIN = "/usr/bin/sudo"
COS_SYSTEMD_USER = "sompong"
PUBLIC_STATUS_PATH = Path("/run/org-discord-voice/status.json")
DEFAULT_START_WAIT_S = 15.0
PUBLIC_STATUS_KEYS = frozenset({
    "state",
    "unit",
    "updated_at",
    "session_id",
    "started_at",
    "deadline_ts",
    "max_session_s",
    "auto_leave_grace_s",
    "stop_reason",
    "preflight_errors",
    "model",
    "node_version",
})
_SAFE_ERROR_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
DEFAULT_FALLBACK_ERROR_THAI = "ระบบขัดข้องชั่วคราวครับ ลองถามใหม่อีกครั้งนะครับ"
STT_PROVIDER_POLICY: dict[str, str] = {
    "provider": "google-gemini-generateContent",
    "endpoint_host": GEMINI_API_HOST,
    "key_env": PRIMARY_KEY_ENV,
    "cost_policy": "list_credit_cap_10_usd_monthly_0_real_cash",
    "audio_retention": "in_memory_only_zero_disk_after_turn",
}
MAX_CONTEXT_TURNS = 12
MAX_SUMMARY_CHARS = 1200
MONTHLY_LIST_CREDIT_CAP_USD = 10.0
REAL_CASH_CAP_USD = 0.0
BANNED_PROVIDER_MARKERS = (
    "openrouter",
    "anthropic",
    "claude",
    "elevenlabs",
    "fal.run",
    "fal.ai",
    "texttospeech.googleapis.com",
    "api.openai.com/v1/realtime",
)

# --- On-demand room & HumanVoice Rule 8 constants ---
DEFAULT_MAX_SESSION_S = 1800
MAX_ALLOWED_SESSION_S = 7200
DEFAULT_AUTO_LEAVE_GRACE_S = 30
LATENCY_STAGES = ("stt_ms", "llm_first_token_ms", "first_audio_ms", "played_ms", "total_ms")
_SAFE_TURN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_BANNED_AI_CHARS_RE = re.compile(r"[—–…“”‘’«»·→←×]")
_MARKDOWN_NOISE_RE = re.compile(r"[*_`#>|]+")
VOICE_SYSTEM_PROMPT = (
    f"คุณคือเลขาผู้บริหาร {org_identity.org_name()} ในห้องเสียงอ่านอย่างเดียว (read-only) "
    "ตอบจาก status snapshot ที่ให้เท่านั้น ห้ามบอกว่าสั่ง merge deploy จ่ายเงิน "
    "ส่งข้อความหาลูกค้า หรือแก้ระบบได้ ถ้ามีคำสั่งให้ทำจริงให้แนะนำส่ง /run card. "
    "กฎภาษาพูด HumanVoice Rule 8: พูดสั้น ตรง ภาษาไทยธรรมดาแบบคนคุยกัน 1-2 ประโยคสั้นๆ "
    "ห้ามใช้ markdown, เครื่องหมายดอกจัน, หัวข้อ, ลิสต์, อีโมจิ, URL, โค้ด หรืออักขระ AI "
    "ถ้าโพสต์ข้อความให้เขียนสั้น กระชับ แยกบรรทัดอ่านง่าย."
)

# --- Breaker 2 constants ---
COLAB_VOICE_ENABLED = False
ALLOWED_COLAB_GPUS = frozenset({"T4", "L4"})

# --- Breaker 3 constants ---
MAX_CONSECUTIVE_AGENT_TURNS = 2
MAX_LLM_CALLS_PER_HOUR = 120
_SNOWFLAKE_RE = re.compile(r"^\d{15,22}$")
ACCEPTED_CXO_ROLES = ("coo", "cos", "cto", "cmo", "cgo", "cfo")


def normalize_voice_cxo_role(role: str) -> str:
    clean = str(role or "").strip().lower()
    return "cos" if clean == "coo" else clean

# --- Breaker 4 constants ---
ADVISORY_PREFIX = "[VOICE-ADVISORY READ-ONLY NO-EXEC]"
CXO_WAKE_COOLDOWN_S = 60.0
_ACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("merge", re.compile(r"\b(merge|land\s+pr|approve\s+pr)\b|เมิร์จ|รวม\s*pr", re.IGNORECASE)),
    ("deploy", re.compile(r"\b(deploy|restart\s+service|systemctl|docker\s+compose|rollout)\b|ดีพลอย|รีสตาร์ท", re.IGNORECASE)),
    ("git_write", re.compile(r"\b(git\s+push|git\s+reset|git\s+checkout|create\s+branch|open\s+pr)\b|พุชโค้ด|สร้าง\s*branch", re.IGNORECASE)),
    ("spend", re.compile(r"\b(spend|pay|buy|purchase|transfer|top\s*up|credit\s*card)\b|จ่ายเงิน|โอนเงิน|ซื้อ|ใช้เงิน|เติมเครดิต", re.IGNORECASE)),
    ("secret", re.compile(r"\b(secret|api\s*key|token|password|credential|infisical|\.env)\b|คีย์|รหัสผ่าน|โทเคน", re.IGNORECASE)),
    ("delete", re.compile(r"\b(delete|rm\s+-rf|remove\s+file|drop\s+table|wipe)\b|ลบไฟล์|ลบข้อมูล", re.IGNORECASE)),
    ("outbound_customer", re.compile(r"\b(send\s+dm|reply\s+customer|message\s+customer|post\s+tiktok|broadcast)\b|ส่งหาลูกค้า|ตอบลูกค้า|โพสต์", re.IGNORECASE)),
)

# --- Breaker 5 constants ---
MAX_RAM_PCT = 85.0
MAX_CPU_PCT = 85.0
MAX_DISK_PCT = 89.5

# --- Breaker 6 constants ---
_ALLOWED_DISCORD_WS_SUFFIXES = (".discord.media", ".discord.gg", "gateway.discord.gg")

# --- Breaker 7 constants (Shared Community Guild Private-Room Isolation) ---
DISCORD_PERM_VIEW_CHANNEL = 0x400
DISCORD_PERM_CONNECT = 0x100000
DISCORD_EXEC_DENY_MASK = DISCORD_PERM_VIEW_CHANNEL | DISCORD_PERM_CONNECT  # 0x100400


class VoiceCircuitBreakerError(RuntimeError):
    """Raised when any of the 6 CFO circuit breakers blocks an operation."""


@dataclass(frozen=True)
class BotProfile:
    role: str
    display_name: str
    token_env: str
    self_deaf: bool
    required: bool
    voice: str
    pitch: str
    rate: str


BOT_PROFILES: dict[str, BotProfile] = {
    "cos": BotProfile(
        role="cos",
        display_name="COS",
        token_env="DISCORD_COS_BOT_TOKEN",
        self_deaf=False,  # ONLY listening ear
        required=True,
        voice="th-TH-NiwatNeural",
        pitch="+0Hz",
        rate="+5%",
    ),
    "cto": BotProfile(
        role="cto",
        display_name="CTO",
        token_env="DISCORD_CTO_BOT_TOKEN",
        self_deaf=True,
        required=True,
        voice="th-TH-NiwatNeural",
        pitch="-4Hz",
        rate="+8%",
    ),
    "cmo": BotProfile(
        role="cmo",
        display_name="CMO",
        token_env="DISCORD_CMO_BOT_TOKEN",
        self_deaf=True,
        required=False,
        voice="th-TH-PremwadeeNeural",
        pitch="+4Hz",
        rate="+10%",
    ),
    "cgo": BotProfile(
        role="cgo",
        display_name="CGO",
        token_env="DISCORD_CGO_BOT_TOKEN",
        self_deaf=True,
        required=False,
        voice="th-TH-NiwatNeural",
        pitch="+6Hz",
        rate="+12%",
    ),
    "cfo": BotProfile(
        role="cfo",
        display_name="CFO",
        token_env="DISCORD_CFO_BOT_TOKEN",
        self_deaf=True,
        required=False,
        voice="th-TH-PremwadeeNeural",
        pitch="-2Hz",
        rate="+0%",
    ),
}
CXO_ROLES = tuple(BOT_PROFILES.keys())


@dataclass(frozen=True)
class VoiceActionDecision:
    allowed_exec: bool
    requires_run_card: bool
    matched_category: str
    advisory_reply: str


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _utc_month(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(time.time() if ts is None else ts, tz=timezone.utc)
    return dt.strftime("%Y-%m")


# --- Safe 0600 O_NOFOLLOW JSON IPC ---

def write_private_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write JSON with 0600 perms and refuse symlinks (O_NOFOLLOW)."""
    path = Path(path)
    if path.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_refused: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_dir_refused: {path.parent.name}")
    raw = (json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    if tmp.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_tmp_refused: {tmp.name}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(tmp, flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise VoiceCircuitBreakerError(f"symlink_refused: {tmp.name}") from None
        raise
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def read_private_json(path: Path) -> dict[str, Any] | None:
    """Read JSON refusing symlinks (O_NOFOLLOW); return None if missing."""
    path = Path(path)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise VoiceCircuitBreakerError(f"symlink_refused: {path.name}") from None
        raise
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise VoiceCircuitBreakerError(f"invalid_json_object: {path.name}")
    return data


def extract_error_codes(errors: Sequence[Any]) -> list[str]:
    """Extract safe machine-readable snake_case error codes (never secret values)."""
    codes: list[str] = []
    for item in errors:
        head = str(item or "").split(":", 1)[0].strip().lower()
        code = head if _SAFE_ERROR_CODE_RE.fullmatch(head) else "preflight_error"
        if code not in codes:
            codes.append(code)
    return codes


def write_public_status_json(path: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Atomically write allow-listed non-secret status JSON with 0644 perms (O_NOFOLLOW).

    Lives outside `state/voice-bridge/` (e.g. `/run/org-discord-voice/status.json`) so COS
    (`sompong`, uid 994) can read start/stop state without loosening the 0700 bridge folder.
    """
    path = Path(path)
    if path.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_refused: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_dir_refused: {path.parent.name}")
    filtered: dict[str, Any] = {}
    for key in PUBLIC_STATUS_KEYS:
        if key not in payload:
            continue
        val = payload[key]
        if key == "preflight_errors":
            filtered[key] = extract_error_codes(val) if isinstance(val, (list, tuple)) else []
        elif isinstance(val, (str, int, float, bool)) or val is None:
            filtered[key] = val
    filtered.setdefault("updated_at", _utc_now_iso())
    raw = (json.dumps(filtered, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    if tmp.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_tmp_refused: {tmp.name}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(tmp, flags, 0o644)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise VoiceCircuitBreakerError(f"symlink_refused: {tmp.name}") from None
        raise
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o644)
        except OSError:
            pass
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return filtered


def append_private_jsonl(path: Path, payload: Mapping[str, Any]) -> None:
    """Append one JSONL line with 0600 perms and refuse symlinks (O_NOFOLLOW)."""
    path = Path(path)
    if path.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_refused: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise VoiceCircuitBreakerError(f"symlink_dir_refused: {path.parent.name}")
    raw = (json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise VoiceCircuitBreakerError(f"symlink_refused: {path.name}") from None
        raise
    with os.fdopen(fd, "ab") as fh:
        fh.write(raw)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def sanitize_spoken_thai(text: str, *, max_chars: int = 260) -> str:
    """Enforce HumanVoice Rule 8 for spoken output: plain short Thai, zero markdown/URLs/AI chars."""
    clean = _URL_RE.sub("", str(text or ""))
    clean = _BANNED_AI_CHARS_RE.sub(" ", clean)
    clean = _MARKDOWN_NOISE_RE.sub(" ", clean)
    clean = re.sub(r"^\s*[-•]\s+", "", clean, flags=re.MULTILINE)
    clean = " ".join(clean.split())
    if len(clean) > max_chars:
        cut = clean[:max_chars].rsplit(" ", 1)[0].strip()
        clean = cut if len(cut) >= max_chars // 2 else clean[:max_chars].strip()
    return clean


def build_thinking_config(model: str) -> dict[str, Any]:
    """Keep thinking minimal so reasoning tokens cannot consume maxOutputTokens."""
    clean = validate_model(model)
    if clean.startswith("gemini-3"):
        return {"thinkingLevel": "minimal"}
    return {"thinkingBudget": 0}


def estimate_gemini_cost_usd(
    model: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    thoughts_tokens: int = 0,
    audio_tokens: int = 0,
    audio_seconds: float = 0.0,
    output_chars: int = 0,
) -> float:
    """Conservative list-credit cost estimate for allow-listed Gemini voice models.

    Billed output includes both response candidate tokens and `thoughtsTokenCount`.
    """
    clean_model = validate_model(model)
    rates = GEMINI_LIST_RATES_USD_PER_1M[clean_model]
    in_tok = max(0, int(input_tokens))
    out_tok = max(0, int(output_tokens))
    think_tok = max(0, int(thoughts_tokens))
    aud_tok = max(0, int(audio_tokens))
    if aud_tok == 0 and audio_seconds > 0:
        aud_tok = math.ceil(float(audio_seconds) * 32.0)
    if out_tok == 0 and output_chars > 0:
        out_tok = math.ceil(int(output_chars) / 3.0)
    billed_out_tok = out_tok + think_tok
    usd = (
        (in_tok * rates["input"])
        + (aud_tok * rates["audio_input"])
        + (billed_out_tok * rates["output"])
    ) / 1_000_000.0
    return round(max(0.000001 if (in_tok or aud_tok or billed_out_tok) else 0.0, usd), 6)


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(float(sorted_vals[0]), 2)
    pos = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(float(sorted_vals[lo]), 2)
    frac = pos - lo
    return round(float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac, 2)


def record_latency_turn(path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """Write numeric-only per-stage latency record (zero chat text, audio, or tokens)."""
    turn_id = str(record.get("turn_id") or "").strip()
    if not _SAFE_TURN_ID_RE.fullmatch(turn_id):
        raise VoiceCircuitBreakerError(f"invalid_turn_id: {turn_id!r}")
    role = normalize_voice_cxo_role(str(record.get("role") or "cos"))
    if role not in CXO_ROLES:
        role = "cos"
    model = str(record.get("model") or "").strip()
    if model:
        model = validate_model(model)
    safe: dict[str, Any] = {
        "turn_id": turn_id,
        "ts": _utc_now_iso(),
        "role": role,
    }
    if model:
        safe["model"] = model
    eos_ts = record.get("eos_ts_ms")
    if isinstance(eos_ts, (int, float)) and not isinstance(eos_ts, bool) and eos_ts >= 0:
        safe["eos_ts_ms"] = round(float(eos_ts), 2)
    for stage in LATENCY_STAGES:
        val = record.get(stage)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            safe[stage] = round(float(val), 2)
    append_private_jsonl(path, safe)
    return safe


def read_latency_records(path: Path) -> list[dict[str, Any]]:
    """Read numeric latency JSONL records refusing symlinks."""
    path = Path(path)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return []
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise VoiceCircuitBreakerError(f"symlink_refused: {path.name}") from None
        raise
    out: list[dict[str, Any]] = []
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        for line in fh:
            raw = line.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
    return out


def summarize_latency(records: Sequence[Mapping[str, Any]], *, min_turns_target: int = 20) -> dict[str, Any]:
    """Compute count, median, and p95 per latency stage across recorded turns."""
    stages: dict[str, dict[str, Any]] = {}
    for stage in LATENCY_STAGES:
        vals = sorted(
            float(r[stage])
            for r in records
            if isinstance(r.get(stage), (int, float)) and not isinstance(r.get(stage), bool) and float(r[stage]) >= 0
        )
        stages[stage] = {
            "count": len(vals),
            "median_ms": _percentile(vals, 50.0) if vals else None,
            "p95_ms": _percentile(vals, 95.0) if vals else None,
        }
    count = len(records)
    return {
        "count": count,
        "meets_target_20_turns": count >= int(min_turns_target),
        "stages": stages,
    }


# --- Breaker 1: Isolated key, model allowlist, paid-provider ban, 12-turn window, $10 list cap ---

def resolve_voice_gemini_key(environ: Mapping[str, str] | None = None) -> str:
    """Return isolated Discord voice Gemini key; refuse missing or shared Care/Org keys."""
    env = os.environ if environ is None else environ
    key = (env.get(PRIMARY_KEY_ENV) or env.get(ALIAS_KEY_ENV) or "").strip()
    if not key:
        raise VoiceCircuitBreakerError(
            f"missing_isolated_key: set {PRIMARY_KEY_ENV} (or {ALIAS_KEY_ENV}) in Infisical /discord-voice"
        )
    for forbidden in FORBIDDEN_KEY_ENVS:
        other = (env.get(forbidden) or "").strip()
        if other and hmac.compare_digest(key.encode("utf-8"), other.encode("utf-8")):
            raise VoiceCircuitBreakerError(
                f"shared_key_refused: voice key must not equal {forbidden}"
            )
    return key


def validate_model(model: str) -> str:
    clean = str(model or "").strip()
    if clean not in ALLOWED_MODELS:
        raise VoiceCircuitBreakerError(
            f"model_not_allowed: {clean!r}; allowed={ALLOWED_MODELS}"
        )
    return clean


def validate_provider_config(provider: str, *, url: str = "", env_key: str = "") -> None:
    """Hard ban paid LLM/TTS providers, URLs, and env keys."""
    haystack = " ".join((str(provider or ""), str(url or ""), str(env_key or ""))).lower()
    for marker in BANNED_PROVIDER_MARKERS:
        if marker in haystack:
            raise VoiceCircuitBreakerError(f"banned_paid_provider: {marker}")


class ConversationWindow:
    """O(1)-bounded sliding window (<= 12 turns) with compact rolling summary (<= 1,200 chars)."""

    def __init__(self, *, max_turns: int = MAX_CONTEXT_TURNS, max_summary_chars: int = MAX_SUMMARY_CHARS) -> None:
        if max_turns < 1 or max_turns > MAX_CONTEXT_TURNS:
            raise VoiceCircuitBreakerError(f"invalid_window_size: {max_turns}")
        self.max_turns = max_turns
        self.max_summary_chars = max_summary_chars
        self.turns: deque[dict[str, str]] = deque()
        self.summary: str = ""

    def add_turn(self, speaker: str, text: str) -> None:
        clean_speaker = str(speaker or "").strip()[:32]
        clean_text = " ".join(str(text or "").split())
        if not clean_text:
            return
        self.turns.append({"speaker": clean_speaker, "text": clean_text})
        while len(self.turns) > self.max_turns:
            dropped = self.turns.popleft()
            line = f"{dropped['speaker']}: {dropped['text']}"
            merged = f"{self.summary} | {line}".strip(" |") if self.summary else line
            if len(merged) > self.max_summary_chars:
                merged = merged[-self.max_summary_chars:]
            self.summary = merged

    def snapshot(self) -> dict[str, Any]:
        return {"summary": self.summary, "turns": list(self.turns)}


class MonthlyBudgetTracker:
    """Tracks estimated Gemini list-credit spend in `state/voice-bridge/usage.json` ($10/mo cap, $0 cash)."""

    def __init__(
        self,
        usage_path: Path | None = None,
        *,
        cap_usd: float = MONTHLY_LIST_CREDIT_CAP_USD,
        real_cash_usd: float = REAL_CASH_CAP_USD,
    ) -> None:
        if real_cash_usd > 0.0:
            raise VoiceCircuitBreakerError(f"real_cash_forbidden: must be 0.00 USD (got {real_cash_usd})")
        if cap_usd <= 0.0 or cap_usd > MONTHLY_LIST_CREDIT_CAP_USD:
            raise VoiceCircuitBreakerError(f"invalid_monthly_cap: must be <= {MONTHLY_LIST_CREDIT_CAP_USD}")
        self.usage_path = DEFAULT_BRIDGE_DIR / "usage.json" if usage_path is None else Path(usage_path)
        self.cap_usd = float(cap_usd)

    def _load_month(self, month: str) -> dict[str, Any]:
        data = read_private_json(self.usage_path)
        if not data or data.get("month") != month:
            return {"month": month, "estimated_list_usd": 0.0, "real_cash_usd": 0.0, "calls": 0}
        return data

    def assert_within_cap(self, estimated_cost_usd: float = 0.0, *, now_ts: float | None = None) -> dict[str, Any]:
        if estimated_cost_usd < 0:
            raise VoiceCircuitBreakerError("negative_cost_invalid")
        month = _utc_month(now_ts)
        rec = self._load_month(month)
        projected = float(rec.get("estimated_list_usd") or 0.0) + float(estimated_cost_usd)
        if float(rec.get("real_cash_usd") or 0.0) > 0.0:
            raise VoiceCircuitBreakerError("real_cash_cap_exceeded")
        if projected > self.cap_usd:
            raise VoiceCircuitBreakerError(
                f"monthly_list_cap_exceeded: projected={projected:.4f} > cap={self.cap_usd:.2f} USD"
            )
        return rec

    def record_call(self, estimated_cost_usd: float, *, now_ts: float | None = None) -> dict[str, Any]:
        rec = self.assert_within_cap(estimated_cost_usd, now_ts=now_ts)
        updated = {
            "month": rec["month"],
            "estimated_list_usd": round(float(rec.get("estimated_list_usd") or 0.0) + float(estimated_cost_usd), 6),
            "real_cash_usd": 0.0,
            "calls": int(rec.get("calls") or 0) + 1,
            "updated_at": _utc_now_iso(),
        }
        write_private_json(self.usage_path, updated)
        return updated


# --- Breaker 2: Phase-2 Colab Guard (hard-disabled in Phase 1) ---

def check_colab_voice_allowed(
    *,
    enabled: bool = COLAB_VOICE_ENABLED,
    sub_pool_approved: bool = False,
    active_assignments: int = -1,
    gpu_type: str = "",
) -> None:
    if not COLAB_VOICE_ENABLED or not enabled:
        raise VoiceCircuitBreakerError("colab_phase1_disabled: COLAB_VOICE_ENABLED is False in Phase 1")
    if not sub_pool_approved:
        raise VoiceCircuitBreakerError("colab_sub_pool_required: explicit Phase-2 sub-pool approval missing")
    if active_assignments != 0:
        raise VoiceCircuitBreakerError(f"colab_active_assignments: expected 0, got {active_assignments}")
    if str(gpu_type or "").upper() not in ALLOWED_COLAB_GPUS:
        raise VoiceCircuitBreakerError(f"colab_gpu_forbidden: only {sorted(ALLOWED_COLAB_GPUS)} allowed")


# --- Breaker 3: Dynamic 2..5 bot loader, CEO allowlist, hourly rate limiter ---

def validate_ceo_user_id(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    uid = str(env.get("DISCORD_CEO_USER_ID") or "").strip()
    if not _SNOWFLAKE_RE.fullmatch(uid):
        raise VoiceCircuitBreakerError("invalid_ceo_user_id: DISCORD_CEO_USER_ID must be a numeric snowflake")
    return uid


def load_bot_roster(environ: Mapping[str, str] | None = None) -> list[BotProfile]:
    """Load 2..5 configured Discord bots from `/discord-voice`; enforce strictly 1 ear (`cos`)."""
    env = os.environ if environ is None else environ
    roster: list[BotProfile] = []
    for role in CXO_ROLES:
        prof = BOT_PROFILES[role]
        tok = (env.get(prof.token_env) or "").strip()
        if tok:
            roster.append(prof)
        elif prof.required:
            raise VoiceCircuitBreakerError(f"missing_required_bot_token: {prof.token_env}")
    ears = [p.role for p in roster if not p.self_deaf]
    if ears != ["cos"]:
        raise VoiceCircuitBreakerError(f"single_ear_invariant_broken: ears={ears}")
    if len(roster) < 2:
        raise VoiceCircuitBreakerError("insufficient_bots: require at least cos and cto")
    return roster


class HourlyCallLimiter:
    """Sliding 3600s LLM call limiter capped at 120 calls/hour."""

    def __init__(self, max_calls_per_hour: int = MAX_LLM_CALLS_PER_HOUR) -> None:
        if max_calls_per_hour < 1 or max_calls_per_hour > MAX_LLM_CALLS_PER_HOUR:
            raise VoiceCircuitBreakerError(f"invalid_hourly_cap: {max_calls_per_hour}")
        self.max_calls = max_calls_per_hour
        self._hits: deque[float] = deque()

    def _prune(self, now_ts: float) -> None:
        cutoff = now_ts - 3600.0
        while self._hits and self._hits[0] <= cutoff:
            self._hits.popleft()

    def allow_and_record(self, *, now_ts: float | None = None) -> int:
        ts = time.time() if now_ts is None else float(now_ts)
        self._prune(ts)
        if len(self._hits) >= self.max_calls:
            raise VoiceCircuitBreakerError(f"hourly_rate_cap_exceeded: {self.max_calls}/hr")
        self._hits.append(ts)
        return len(self._hits)


# --- Breaker 4: Read-only boundary & idle-only 1-CXO wake gate ---

def check_voice_action_boundary(text: str) -> VoiceActionDecision:
    """Block any spoken/text request for merge, deploy, git write, spend, secret, delete, or send."""
    raw = str(text or "")
    for cat, pat in _ACTION_PATTERNS:
        if pat.search(raw):
            return VoiceActionDecision(
                allowed_exec=False,
                requires_run_card=True,
                matched_category=cat,
                advisory_reply=(
                    f"Blocked ({cat}): voice mode is strictly read-only. "
                    "Submit this action via a /run Question Card for CEO confirmation."
                ),
            )
    return VoiceActionDecision(
        allowed_exec=False,
        requires_run_card=False,
        matched_category="",
        advisory_reply="",
    )


def can_wake_cxo(
    role: str,
    room_status: str,
    last_wake_ts: float | None,
    *,
    now_ts: float | None = None,
    cooldown_s: float = CXO_WAKE_COOLDOWN_S,
) -> tuple[bool, str]:
    """Allow waking at most 1 explicitly named CXO, strictly when idle and outside 60s cooldown."""
    clean_role = normalize_voice_cxo_role(role)
    if clean_role not in CXO_ROLES:
        return False, f"unknown_cxo:{clean_role}"
    if str(room_status or "").strip().lower() != "idle":
        return False, f"cxo_busy:{room_status or 'unknown'}"
    ts = time.time() if now_ts is None else float(now_ts)
    if last_wake_ts is not None and (ts - float(last_wake_ts)) < float(cooldown_s):
        return False, "cxo_cooldown_active"
    return True, "ok"


# --- Breaker 5: Host fill pre-check (<85% RAM/CPU, <89.5% disk) ---

def check_host_fill_for_voice(host_fill: Mapping[str, Any]) -> None:
    """Refuse voice boot when RAM/CPU >= 85% or disk >= 89.5% (never >= 90%)."""
    ram = float(host_fill.get("ram_pct", 100.0))
    cpu = float(host_fill.get("cpu_pct", 100.0))
    disk = float(host_fill.get("disk_pct", 100.0))
    if ram >= MAX_RAM_PCT:
        raise VoiceCircuitBreakerError(f"host_ram_high: {ram:.1f}% >= {MAX_RAM_PCT:.1f}%")
    if cpu >= MAX_CPU_PCT:
        raise VoiceCircuitBreakerError(f"host_cpu_high: {cpu:.1f}% >= {MAX_CPU_PCT:.1f}%")
    if disk >= MAX_DISK_PCT:
        raise VoiceCircuitBreakerError(f"host_disk_high: {disk:.1f}% >= {MAX_DISK_PCT:.1f}%")


# --- Breaker 6: Zero-cost transport check ---

def validate_transport_url(url: str) -> None:
    """Allow Discord Voice WebSocket, Cloudflare Tunnel, or Tailscale; ban paid ngrok."""
    raw = str(url or "").strip()
    lower = raw.lower()
    if "ngrok" in lower:
        raise VoiceCircuitBreakerError("banned_paid_transport: ngrok is forbidden")
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    scheme = (parsed.scheme or "").lower()
    if not host or scheme not in ("wss", "https"):
        raise VoiceCircuitBreakerError(f"invalid_transport_url: {scheme!r}")
    if scheme == "wss" and (host in _ALLOWED_DISCORD_WS_SUFFIXES or host.endswith(_ALLOWED_DISCORD_WS_SUFFIXES)):
        return
    if host.endswith(".trycloudflare.com") or host.endswith(".ts.net"):
        return
    try:
        ip = ipaddress.ip_address(host)
        if ip in ipaddress.ip_network("100.64.0.0/10"):
            return
    except ValueError:
        pass
    raise VoiceCircuitBreakerError(f"transport_not_allowlisted: {host}")


# --- Breaker 7: Shared Community Guild Private-Room ID validation ---

def validate_guild_and_channel_ids(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Validate required DISCORD_GUILD_ID, DISCORD_VOICE_CHANNEL_ID, and optional exec text channel."""
    env = os.environ if environ is None else environ
    guild_id = str(env.get("DISCORD_GUILD_ID") or "").strip()
    if not _SNOWFLAKE_RE.fullmatch(guild_id):
        raise VoiceCircuitBreakerError("invalid_guild_id: DISCORD_GUILD_ID must be a numeric snowflake")
    voice_id = str(env.get("DISCORD_VOICE_CHANNEL_ID") or "").strip()
    if not _SNOWFLAKE_RE.fullmatch(voice_id):
        raise VoiceCircuitBreakerError(
            "invalid_voice_channel_id: DISCORD_VOICE_CHANNEL_ID must be a numeric snowflake"
        )
    raw_exec_text = str(env.get("DISCORD_EXEC_TEXT_CHANNEL_ID") or "").strip()
    if raw_exec_text and not _SNOWFLAKE_RE.fullmatch(raw_exec_text):
        raise VoiceCircuitBreakerError(
            "invalid_exec_text_channel_id: DISCORD_EXEC_TEXT_CHANNEL_ID must be a numeric snowflake"
        )
    return {
        "guild_id": guild_id,
        "voice_channel_id": voice_id,
        "exec_text_channel_id": raw_exec_text or voice_id,
    }
