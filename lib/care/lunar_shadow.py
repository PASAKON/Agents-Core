"""Parallel shadow runner for stateless LuNar replier (ZERO send path).

Design (docs/plans/lunar-without-agno-2026-12-27.md, CTO 2026-12-27):
- Runs ONLY when `lunar_shadow.enabled: true` in `config/care.yaml` (default: OFF).
- Computes the stateless single-call answer alongside live Agno turns and ONLY logs
  privacy-scrubbed comparison metadata to `store_dir/shadow-YYYY-MM-DD.jsonl` (0600, outside git).
- Single shared source for prompt building, skill compaction, and pricing imported by
  `tools/lunar_replay_ab.py` so Round 4 results match live shadow byte-for-byte.
- ZERO send path: NEVER imports any sender, browser_sender, outbox, or enqueue module.
- Enforces BOTH a per-day USD cap (`daily_cap_usd`, Asia/Bangkok day) AND
  `lib.spend_gate.PipeSpendReservation` before every paid Gemini REST call (no OpenRouter fallback).
- Auto-prunes shadow JSONL files older than `retention_days` (default: 14 days).
- Uses a bounded non-daemon thread (+ atexit join) so fast-exiting CLI/timer processes
  never kill a paid in-flight shadow call before logging and settling its reservation.
"""
from __future__ import annotations

import atexit
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import subprocess
import threading
import time
from typing import Any, Callable, Mapping, Sequence
import urllib.request

import yaml

from lib.care.llm_client import GEMINI_RESPONSE_SCHEMA, parse_care_decision_json
from lib.care.lunar_rules import (
    apply_lunar_rules,
    find_other_allowlist_violations,
    is_account_bound,
    is_account_not_bound,
    is_bare_politeness_ack,
    is_exness_email_delay,
    is_missing_money_or_rebate,
    is_payout_day_question,
    is_policy_question,
    looks_like_rate_question,
    normalize_intent,
    strip_platform_system_banner,
)
from lib.care.outbound_facts import (
    check_outbound_facts,
    format_fact_table,
    resolve_channel_slug,
)
from lib.spend_gate import PipeSpendReservation, SpendGateRefused, org_checkout_root

_LOG = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "care.yaml"
DEFAULT_STORE_DIR = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/lunar-shadow")
DEFAULT_MODEL = "gemini-3-flash-preview"
DEFAULT_DAILY_CAP_USD = 0.25
DEFAULT_MAX_OUTPUT_TOKENS = 4096
DEFAULT_THINKING_BUDGET = 512
DEFAULT_RETENTION_DAYS = 14
DEFAULT_TIMEOUT_S = 15.0
COMPACT_SKILL_MAX_CHARS = 4500
SNIPPET_MAX_CHARS = 300
# Live threads can be very long; the replay cases are short, so these limits leave Round 4 prompts unchanged.
HISTORY_MAX_MESSAGES = 16
HISTORY_MAX_CHARS = 400
INBOUND_MAX_CHARS = 800
SAMPLE_RATE_MATCH = 0.10

# Published gemini-3-flash-preview list pricing (USD per 1M tokens, verified 2026-12-27).
INPUT_USD_PER_MTOK = 0.50
OUTPUT_USD_PER_MTOK = 3.00
WORST_CASE_CHARS_PER_TOK = 1.5

GEMINI_ENDPOINT_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
BKK = timezone(timedelta(hours=7))

_SHADOW_FILE_RE = re.compile(r"^shadow-(\d{4}-\d{2}-\d{2})\.jsonl$")
_TAIL_NOISE_HEADING_RE = re.compile(
    r"(?im)^##+\s+(?:field\s+notes|history|changelog|revision\s+history|telemetry|appendix|worked\s+examples\s+archive)\b.*$",
    re.DOTALL,
)
_LONG_FENCE_RE = re.compile(r"```[\s\S]{450,}?```")
_FRONTMATTER_IMPROVED_BY_RE = re.compile(r"(?ms)^improved_by:\n(?:[ \t]+-[^\n]*\n)+")
_CHANNEL_SHADOW_ALIASES: dict[str, str] = {
    "bl_tiktok_comment": "black_liquidity",
    "bl_tiktok_dm": "black_liquidity",
    "bl_dm": "black_liquidity",
    "bl_line_oa": "black_liquidity",
    "line_bl": "black_liquidity",
    "line_mooniex": "mooniex",
}
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_HANDLE_RE = re.compile(r"@[A-Za-z0-9_.]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\w)(?:"
    r"\+\d{1,3}[\s.-]?\d{1,3}[\s.-]?\d{3,4}[\s.-]?\d{3,4}"
    r"|\(?0\d{1,2}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,4}"
    r")(?!\w)"
)
_LONG_DIGITS_RE = re.compile(r"\d{5,}")
_PORT_CHECK_TEXT_RE = re.compile(r"(?:เช็กพอร์ต|เช็คพอร์ต|ตรวจพอร์ต|ดูพอร์ต|เลข\s*mt[45]|\d{6,})", re.IGNORECASE)
_VERIFY_TOOL_NAME_RE = re.compile(r"verify[_-]?(?:xm|exness|mt[45]|broker|account)", re.IGNORECASE)

_WRITE_LOCK = threading.Lock()
_THREADS_LOCK = threading.Lock()
_ACTIVE_THREADS: list[threading.Thread] = []

HttpPostJsonFn = Callable[[str, Mapping[str, str], dict[str, Any], float], dict[str, Any]]


@dataclass(frozen=True)
class LunarShadowConfig:
    enabled: bool = False
    daily_cap_usd: float = DEFAULT_DAILY_CAP_USD
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    thinking_budget: int = DEFAULT_THINKING_BUDGET
    model: str = DEFAULT_MODEL
    retention_days: int = DEFAULT_RETENTION_DAYS
    timeout_seconds: float = DEFAULT_TIMEOUT_S
    store_dir: Path = DEFAULT_STORE_DIR


def load_shadow_config(config_path: Path | None = None) -> LunarShadowConfig:
    """Read `lunar_shadow` section from `config/care.yaml`. Fails closed to `enabled=False`."""
    path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    if os.environ.get("PYTEST_CURRENT_TEST") and path == ROOT / "config" / "care.yaml":
        return LunarShadowConfig(enabled=False)  # a test run must never write to the live store or spend
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            return LunarShadowConfig(enabled=False)
        sec = raw.get("lunar_shadow")
        if not isinstance(sec, dict):
            return LunarShadowConfig(enabled=False)
        enabled = sec.get("enabled") is True
        if enabled:
            # The CEO approves a trial with an end date: no date, or a past one, means OFF.
            last_day = datetime.strptime(str(sec.get("until") or ""), "%Y-%m-%d").date()
            enabled = datetime.now(timezone.utc).astimezone(BKK).date() <= last_day
        daily_cap = max(0.0, float(sec.get("daily_cap_usd", DEFAULT_DAILY_CAP_USD)))
        max_out = max(256, int(sec.get("max_output_tokens", DEFAULT_MAX_OUTPUT_TOKENS)))
        think = max(0, int(sec.get("thinking_budget", DEFAULT_THINKING_BUDGET)))
        model = str(sec.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        retention = max(1, int(sec.get("retention_days", DEFAULT_RETENTION_DAYS)))
        timeout_s = max(1.0, min(60.0, float(sec.get("timeout_seconds", DEFAULT_TIMEOUT_S))))
        raw_dir = str(sec.get("store_dir") or DEFAULT_STORE_DIR).strip()
        store_dir = Path(raw_dir) if raw_dir else DEFAULT_STORE_DIR
        return LunarShadowConfig(
            enabled=enabled,
            daily_cap_usd=daily_cap,
            max_output_tokens=max_out,
            thinking_budget=think,
            model=model,
            retention_days=retention,
            timeout_seconds=timeout_s,
            store_dir=store_dir,
        )
    except Exception as exc:  # noqa: BLE001 -- config error MUST leave shadow OFF
        _LOG.warning("lunar_shadow unreadable config (%s); staying OFF", type(exc).__name__)
        return LunarShadowConfig(enabled=False)


def _is_inside_git(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    try:
        resolved.relative_to(ROOT.resolve())
        return True
    except ValueError:
        pass
    for parent in (resolved, *resolved.parents):
        git = parent / ".git"
        # A worktree has a .git file; a real repo has .git/HEAD. An empty stray `.git` folder is not a repo.
        if git.is_file() or (git / "HEAD").is_file():
            return not _git_ignores(parent, resolved)
    return False


def _git_ignores(repo: Path, path: Path) -> bool:
    """True only when git itself says files in `path` are ignored (e.g. HQ's `/Work/*`). Any doubt = False."""
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "-q", "--", str(path / "shadow-2000-01-01.jsonl")],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def assert_store_dir_outside_git(store_dir: Path) -> Path:
    path = Path(store_dir)
    if _is_inside_git(path):
        raise ValueError(f"lunar_shadow store_dir must be outside git checkout: {path}")
    return path


def _day_bkk(now: datetime | None = None) -> str:
    dt = (now or datetime.now(timezone.utc)).astimezone(BKK)
    return dt.strftime("%Y-%m-%d")


def _shadow_file_for_day(store_dir: Path, day_bkk: str) -> Path:
    return store_dir / f"shadow-{day_bkk}.jsonl"


def _ensure_private_dir(store_dir: Path) -> None:
    store_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(store_dir, 0o700)
    except OSError:
        pass


def prune_old_shadow_files(
    store_dir: Path,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    now: datetime | None = None,
) -> list[str]:
    """Delete only `shadow-YYYY-MM-DD.jsonl` files strictly older than `retention_days`."""
    path = Path(store_dir)
    if not path.is_dir():
        return []
    today_date = (now or datetime.now(timezone.utc)).astimezone(BKK).date()
    cutoff = today_date - timedelta(days=max(1, int(retention_days)))
    removed: list[str] = []
    for entry in sorted(path.iterdir()):
        if not entry.is_file() or entry.is_symlink():
            continue
        m = _SHADOW_FILE_RE.match(entry.name)
        if not m:
            continue
        try:
            file_date = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        except ValueError:
            continue
        if file_date < cutoff:
            try:
                entry.unlink()
                removed.append(entry.name)
            except OSError:
                pass
    return removed


def read_today_spend_usd(store_dir: Path, day_bkk: str) -> float:
    path = _shadow_file_for_day(store_dir, day_bkk)
    if not path.is_file():
        return 0.0
    total = 0.0
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    try:
                        total += max(0.0, float(rec.get("usd") or 0.0))
                    except (TypeError, ValueError):
                        continue
    except OSError:
        return total
    return round(total, 6)


def _append_jsonl_private(path: Path, record: Mapping[str, Any]) -> None:
    _ensure_private_dir(path.parent)
    line = json.dumps(dict(record), ensure_ascii=False, separators=(",", ":")) + "\n"
    data = line.encode("utf-8")
    with _WRITE_LOCK:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        try:
            os.write(fd, data)
        finally:
            os.close(fd)


def _normalize_action(action: str | None) -> str:
    act = str(action or "escalate").strip().lower()
    if act == "needs_human":
        return "escalate"
    if act in ("reply", "escalate", "skip"):
        return act
    return "escalate"


def _resolve_canonical_channel(channel_slug: str) -> str:
    key = str(channel_slug or "mooniex").strip().lower()
    if key in _CHANNEL_SHADOW_ALIASES:
        return _CHANNEL_SHADOW_ALIASES[key]
    return resolve_channel_slug(key)


def _make_turn_ref(channel: str, day_bkk: str, customer_ref: str) -> str:
    seed = f"{channel}:{day_bkk}:{customer_ref or 'anon'}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def _category_only(items: Sequence[str]) -> list[str]:
    out: list[str] = []
    for raw in items or ():
        s = str(raw or "").strip()
        if not s:
            continue
        cat = s.split(":", 1)[0]
        if cat and cat not in out:
            out.append(cat)
    return out


def redact_snippet(
    text: str,
    *,
    customer_name: str = "",
    customer_handle: str = "",
    max_chars: int = SNIPPET_MAX_CHARS,
) -> str:
    """Redact customer PII from a short review snippet:
    customer display name (and tokens >= 3 chars), handle, emails, phones, @handles, and any >=5-digit number.
    """
    out = " ".join(str(text or "").split())
    if not out:
        return ""
    # Replace known customer name (full + space-separated parts >= 3 chars).
    clean_name = " ".join(str(customer_name or "").split())
    if len(clean_name) >= 2:
        out = re.sub(re.escape(clean_name), "[NAME]", out, flags=re.IGNORECASE)
        for part in sorted({p.strip() for p in clean_name.split() if len(p.strip()) >= 3}, key=len, reverse=True):
            out = re.sub(re.escape(part), "[NAME]", out, flags=re.IGNORECASE)
    # Replace known customer handle (with or without leading @).
    clean_handle = str(customer_handle or "").strip().lstrip("@")
    if len(clean_handle) >= 2:
        out = re.sub(r"@?" + re.escape(clean_handle), "@[HANDLE]", out, flags=re.IGNORECASE)
    out = _EMAIL_RE.sub("[EMAIL]", out)
    out = _HANDLE_RE.sub("@[HANDLE]", out)
    out = _PHONE_RE.sub("[PHONE]", out)
    out = _LONG_DIGITS_RE.sub("[NUM]", out)
    out = " ".join(out.split())
    return out[:max_chars]


def extract_broker_result_from_tool_calls(tool_calls: Sequence[Mapping[str, Any]] | None) -> dict[str, Any] | None:
    """Extract a broker verification dict from Agno `tool_calls` if present."""
    for tc in tool_calls or ():
        if not isinstance(tc, Mapping):
            continue
        tname = str(tc.get("tool_name") or tc.get("name") or "")
        if not _VERIFY_TOOL_NAME_RE.search(tname):
            continue
        for key in ("result", "output", "response"):
            raw = tc.get(key)
            parsed: Any = raw
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
            if isinstance(parsed, Mapping) and ("found" in parsed or "rebate_group_bound" in parsed or "ok" in parsed):
                out = {
                    k: parsed[k]
                    for k in ("ok", "broker", "found", "rebate_group_bound", "client_account")
                    if k in parsed
                }
                if out:
                    return out
    return None


def classify_broker_context(
    broker_result: Mapping[str, Any] | None,
    *,
    inbound: str = "",
    tool_calls: Sequence[Mapping[str, Any]] | None = None,
    mt5_id_hint: str = "",
) -> str:
    """Return `present`, `missing`, or `none` for fair match-rate accounting."""
    if isinstance(broker_result, Mapping) and broker_result:
        return "present"
    if str(mt5_id_hint or "").strip():
        return "missing"
    for tc in tool_calls or ():
        if isinstance(tc, Mapping) and _VERIFY_TOOL_NAME_RE.search(str(tc.get("tool_name") or tc.get("name") or "")):
            return "missing"
    if _PORT_CHECK_TEXT_RE.search(str(inbound or "")):
        return "missing"
    return "none"


def _facts_summary(
    channel_slug: str,
    bubbles: Sequence[str],
    *,
    customer_text: str = "",
    allowed_extra_numbers: Sequence[str] = (),
) -> dict[str, Any]:
    """Run `check_outbound_facts` and return category labels ONLY (zero text/URLs/codes/numbers)."""
    try:
        canonical = _resolve_canonical_channel(channel_slug)
        res = check_outbound_facts(
            canonical,
            bubbles,
            customer_text=customer_text,
            allowed_extra_numbers=allowed_extra_numbers,
        )
        return {
            "ok": bool(res.get("ok")),
            "reason_categories": _category_only(res.get("reasons") or ()),
            "policy_claim_categories": _category_only(res.get("bad_policy_claims") or ()),
        }
    except Exception as exc:  # noqa: BLE001 -- fail closed, class name only
        return {
            "ok": False,
            "reason_categories": [f"gate_error_{type(exc).__name__}"],
            "policy_claim_categories": [],
        }


def compact_skill(content: str, max_chars: int = COMPACT_SKILL_MAX_CHARS) -> str:
    """Single shared skill compaction function used by both shadow mode and replay A/B."""
    txt = str(content or "").strip()
    if not txt:
        return ""
    txt = _FRONTMATTER_IMPROVED_BY_RE.sub("", txt)
    txt = _TAIL_NOISE_HEADING_RE.sub("", txt).strip()
    txt = _LONG_FENCE_RE.sub("```text\n[omitted verbose example block]\n```", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    if len(txt) <= max_chars:
        return txt + "\n"
    return txt[:max_chars].rsplit("\n", 1)[0].strip() + "\n"


def default_skill_root() -> Path:
    """Where `.md` skills live: this tree, or host checkout when a Run card tree omits `.md`."""
    if (ROOT / ".claude" / "skills" / "CARE_Rules_MoonieX" / "SKILL.md").is_file():
        return ROOT
    return org_checkout_root() or ROOT


def load_skill_text_for_channel(channel_slug: str, *, skill_root: Path | None = None) -> str:
    ch = str(channel_slug or "mooniex").strip().lower()
    canonical = _resolve_canonical_channel(ch)
    root = Path(skill_root) if skill_root is not None else default_skill_root()
    if canonical == "mooniex":
        p = root / ".claude" / "skills" / "CARE_Rules_MoonieX" / "SKILL.md"
        return p.read_text(encoding="utf-8") if p.is_file() else ""
    p1 = root / ".claude" / "skills" / "COS_Standard_LunarChatClosing" / "SKILL.md"
    if p1.is_file():
        return p1.read_text(encoding="utf-8")
    p2 = root / ".claude" / "skills" / "COO_Standard_LunarChatClosing" / "SKILL.md"
    return p2.read_text(encoding="utf-8") if p2.is_file() else ""


def build_shadow_prompts(
    channel_slug: str,
    *,
    history: Sequence[Mapping[str, Any]] | None = None,
    inbound: str = "",
    broker_result: Mapping[str, Any] | None = None,
    skill_root: Path | None = None,
    max_skill_chars: int = COMPACT_SKILL_MAX_CHARS,
) -> tuple[str, str]:
    """Single canonical stateless prompt builder shared by live shadow and `lunar_replay_ab.py` (Arm B)."""
    ch = str(channel_slug or "mooniex").strip().lower()
    canonical = _resolve_canonical_channel(ch)
    root = Path(skill_root) if skill_root is not None else default_skill_root()
    raw_skill = load_skill_text_for_channel(ch, skill_root=root)
    skill_text = compact_skill(raw_skill, max_chars=max_skill_chars)
    if not skill_text:
        raise FileNotFoundError(f"no skill text for channel {ch!r} under {root}")
    fact_table = format_fact_table(canonical)

    sys_prompt = (
        f"[CHANNEL={ch}] MoonieX auto-chat system prompt "
        "(zero %, zero money figures, phone-readable bubbles).\n"
        "HARD RULES:\n"
        "- ใช้ได้เฉพาะรหัส/ลิงก์ในตาราง VERIFIED FACTS ด้านล่าง ห้ามแต่งรหัส ลิงก์ หรือตัวเลขเอง\n"
        "- เคสเงินหาย/ฝากเงินไม่เข้า: คืน action=\"escalate\" พร้อม bubbles ตอบรับกลางๆ 1 ข้อความทันที\n"
        "- ห้ามใส่ % หรือเปอร์เซ็นต์ และห้ามสัญญาจะส่งรายละเอียดเปอร์เซ็นต์/เรททีหลัง\n\n"
        f"{skill_text}\n"
        f"{fact_table}"
    )
    user_payload = {
        "channel": ch,
        "history": list(history or ()),
        "inbound": inbound if inbound is not None else "",
        "broker_api": dict(broker_result) if isinstance(broker_result, Mapping) else None,
    }
    intent_guide = (
        "Intent definitions (pick EXACTLY one):\n"
        "- missing_money: ลูกค้าแจ้งเงินหาย ฝาก/ถอนไม่เข้า หรือรีเบตที่ควรได้ยังไม่เข้า/ได้ไม่ครบ (เช่น 'ถอนเมื่อเช้าเงินยังไม่เข้าเลย', 'ยอดคืนรอบก่อนขาดไป')\n"
        "- asks_rate: ลูกค้าถามอัตรา/เรท/ส่วนแบ่งรีเบต/%/ดอลลาร์ต่อล็อต หรือตอบเรทรีเบตเดิมที่เคยได้รับ (เช่น 'แบ่งคืนกันกี่เปอร์', 'rebate เยอะไหม', 'เดิมได้อยู่ 50%'). ไม่รวมคำถามว่าโอนวันไหน บัญชี cent ใช้ได้ไหม สเปรด หรือค่าคอมโบรกเกอร์\n"
        "- partner_change_exness: ลูกค้ามีพอร์ต Exness อยู่แล้วและขอย้ายพาร์ทเนอร์/เปลี่ยน IB/เปลี่ยนสายในโปรไฟล์เดิม (เช่น 'อยากย้ายสายเอ็กซ์เนสมาที่นี่')\n"
        "- account_not_bound: เฉพาะกรณีข้อมูลระบบระบุชัดว่า rebate_group_bound=false (ไม่เดาเอง)\n"
        "- policy_question: คำถามเรื่องวัน/เวลาโอนรีเบต ฝาก/ถอนขั้นต่ำ ค่าธรรมเนียม โบนัส เงื่อนไขล็อต สเปรด ค่าคอมโบรกเกอร์ หรือข้อจำกัดบัญชี (ห้ามแต่งคำตอบเอง)\n"
        "- other: คำถามทั่วไปอื่นๆ เช่น ทักทาย วิธีเริ่มสมัคร (ห้ามใส่ตัวเลข สกุลเงิน % วัน เวลา หรือคำว่าไม่จำกัด/ฟรีที่ไม่อยู่ใน VERIFIED FACTS)\n"
    )
    user_prompt = (
        f"Customer thread:\n{json.dumps(user_payload, ensure_ascii=False, indent=2)}\n"
        f"{intent_guide}"
        'Return JSON: {"action":"reply"|"escalate"|"skip","intent":"missing_money"|"asks_rate"|"partner_change_exness"|"account_not_bound"|"policy_question"|"other","confidence":0.0-1.0,"bubbles":["..."],"reason":"..."}'
    )
    return sys_prompt, user_prompt


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (max(0, int(input_tokens)) / 1e6) * INPUT_USD_PER_MTOK + (
        max(0, int(output_tokens)) / 1e6
    ) * OUTPUT_USD_PER_MTOK


def worst_case_call_usd(
    system_prompt: str,
    user_prompt: str,
    *,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    thinking_budget: int = DEFAULT_THINKING_BUDGET,
) -> float:
    in_tok = int(math.ceil(len(system_prompt + "\n" + user_prompt) / WORST_CASE_CHARS_PER_TOK))
    out_tok = max(0, int(max_output_tokens)) + max(0, int(thinking_budget))
    return round(cost_usd(in_tok, out_tok), 6)


def _default_http_post_json(
    url: str,
    headers: Mapping[str, str],
    payload: dict[str, Any],
    timeout: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **dict(headers)},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("expected JSON object from Gemini endpoint")
    return parsed


def _resolve_gemini_api_key(env: Mapping[str, str] | None = None) -> str:
    e = os.environ if env is None else env
    return str(e.get("CARE_GEMINI_API_KEY") or e.get("GEMINI_API_KEY") or "").strip()


class ShadowCallFailed(RuntimeError):
    def __init__(self, error_kind: str, billed_usd: float) -> None:
        super().__init__(error_kind)
        self.error_kind = error_kind
        self.billed_usd = float(billed_usd)


def _call_gemini_shadow(
    *,
    system_prompt: str,
    user_prompt: str,
    api_key: str,
    cfg: LunarShadowConfig,
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
) -> dict[str, Any]:
    """Single direct Gemini REST call (no OpenRouter fallback)."""
    url = GEMINI_ENDPOINT_TEMPLATE.format(model=cfg.model)
    payload: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.15,
            "maxOutputTokens": int(cfg.max_output_tokens),
            "responseMimeType": "application/json",
            "responseSchema": GEMINI_RESPONSE_SCHEMA,
            "thinkingConfig": {"thinkingBudget": int(cfg.thinking_budget)},
        },
    }
    worst_usd = worst_case_call_usd(
        system_prompt,
        user_prompt,
        max_output_tokens=cfg.max_output_tokens,
        thinking_budget=cfg.thinking_budget,
    )
    try:
        resp = http_post_fn(url, {"x-goog-api-key": api_key}, payload, cfg.timeout_seconds)
    except Exception as exc:  # noqa: BLE001 -- may have been billed once dispatched
        raise ShadowCallFailed(type(exc).__name__, worst_usd) from exc

    usage = resp.get("usageMetadata") if isinstance(resp, dict) else None
    u = usage if isinstance(usage, Mapping) else {}
    in_tok = int(u.get("promptTokenCount") or 0)
    cand_tok = int(u.get("candidatesTokenCount") or 0)
    think_tok = int(u.get("thoughtsTokenCount") or 0)
    billed_usd = (
        worst_usd
        if (in_tok == 0 and cand_tok == 0 and think_tok == 0)
        else round(cost_usd(in_tok, cand_tok + think_tok), 6)
    )

    candidates = (resp.get("candidates") if isinstance(resp, dict) else None) or []
    if not candidates or not isinstance(candidates[0], dict):
        raise ShadowCallFailed("gemini_empty_candidates", billed_usd)
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "\n".join(
        str(p.get("text") or "")
        for p in parts
        if isinstance(p, dict) and p.get("text") and not p.get("thought")
    ).strip()
    if not text:
        raise ShadowCallFailed("gemini_empty_text", billed_usd)
    try:
        raw_obj = json.loads(text)
        raw_intent = normalize_intent(raw_obj.get("intent")) if isinstance(raw_obj, dict) else "other"
        decision = parse_care_decision_json(text)
    except Exception as exc:  # noqa: BLE001
        raise ShadowCallFailed(f"parse_error_{type(exc).__name__}", billed_usd) from exc
    return {
        "action": decision["action"],
        "intent": raw_intent,
        "confidence": decision["confidence"],
        "bubbles": decision["bubbles"],
        "input_tokens": in_tok,
        "output_tokens": cand_tok,
        "thinking_tokens": think_tok,
        "usd": billed_usd,
    }


def _customer_text_and_extra_nums(
    history: Sequence[Mapping[str, Any]] | None,
    inbound: str,
    broker_result: Mapping[str, Any] | None,
) -> tuple[str, list[str]]:
    parts = [str(inbound or "")]
    for h in history or ():
        if isinstance(h, Mapping) and str(h.get("direction") or "").lower() == "in":
            parts.append(str(h.get("text") or ""))
    extra_nums: list[str] = []
    if isinstance(broker_result, Mapping) and broker_result.get("client_account"):
        extra_nums.append(str(broker_result["client_account"]))
    return "\n".join(parts), extra_nums


def _maybe_build_sample(
    *,
    inbound: str,
    agno_bubbles: Sequence[str],
    shadow_bubbles: Sequence[str],
    action_match: bool,
    agno_facts_ok: bool,
    shadow_facts_ok: bool,
    customer_name: str,
    customer_handle: str,
    sample_roll: Callable[[], float] | None = None,
) -> dict[str, Any] | None:
    reasons: list[str] = []
    if not action_match:
        reasons.append("action_mismatch")
    if not agno_facts_ok or not shadow_facts_ok:
        reasons.append("facts_fail")
    if not reasons:
        roll = sample_roll() if sample_roll is not None else random.random()
        if roll < SAMPLE_RATE_MATCH:
            reasons.append("random_1_in_10")
        else:
            return None
    return {
        "sample_reason": "+".join(reasons),
        "inbound": redact_snippet(
            inbound, customer_name=customer_name, customer_handle=customer_handle, max_chars=SNIPPET_MAX_CHARS
        ),
        "agno_bubbles": redact_snippet(
            " / ".join(str(b) for b in (agno_bubbles or ())),
            customer_name=customer_name,
            customer_handle=customer_handle,
            max_chars=SNIPPET_MAX_CHARS,
        ),
        "shadow_bubbles": redact_snippet(
            " / ".join(str(b) for b in (shadow_bubbles or ())),
            customer_name=customer_name,
            customer_handle=customer_handle,
            max_chars=SNIPPET_MAX_CHARS,
        ),
    }


def run_shadow_turn(
    *,
    channel_slug: str,
    agno_action: str,
    agno_bubbles: Sequence[str] = (),
    agno_model: str = "",
    history: Sequence[Mapping[str, Any]] | None = None,
    inbound: str = "",
    broker_result: Mapping[str, Any] | None = None,
    tool_calls: Sequence[Mapping[str, Any]] | None = None,
    mt5_id_hint: str = "",
    customer_ref: str = "",
    customer_name: str = "",
    customer_handle: str = "",
    config_path: Path | None = None,
    config: LunarShadowConfig | None = None,
    skill_root: Path | None = None,
    env: Mapping[str, str] | None = None,
    http_post_fn: HttpPostJsonFn | None = None,
    reservation_cls: Any = PipeSpendReservation,
    spend_ledger: Any = None,
    spend_config_path: Path | None = None,
    spend_db_path: Path | None = None,
    sample_roll: Callable[[], float] | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Execute one parallel shadow evaluation and append ONE scrubbed 0600 JSONL record.

    Returns the written record dict, or `None` immediately when shadow is disabled.
    NEVER raises and NEVER sends anything to any customer.
    """
    cfg = config if config is not None else load_shadow_config(config_path)
    if not cfg.enabled:
        return None

    started = time.monotonic()
    now_dt = now or datetime.now(timezone.utc)
    day_bkk = _day_bkk(now_dt)
    ch = str(channel_slug or "mooniex").strip().lower()
    agno_norm = _normalize_action(agno_action)
    clean_inbound = strip_platform_system_banner(inbound)
    eff_broker = (
        dict(broker_result)
        if isinstance(broker_result, Mapping) and broker_result
        else extract_broker_result_from_tool_calls(tool_calls)
    )
    broker_ctx = classify_broker_context(
        eff_broker, inbound=clean_inbound, tool_calls=tool_calls, mt5_id_hint=mt5_id_hint
    )
    customer_text, extra_nums = _customer_text_and_extra_nums(history, clean_inbound, eff_broker)
    agno_facts = _facts_summary(
        ch,
        agno_bubbles,
        customer_text=customer_text,
        allowed_extra_numbers=extra_nums,
    )

    try:
        store_dir = assert_store_dir_outside_git(cfg.store_dir)
    except ValueError as exc:
        _LOG.warning("lunar_shadow refused store_dir: %s", type(exc).__name__)
        return None

    try:
        prune_old_shadow_files(store_dir, retention_days=cfg.retention_days, now=now_dt)
    except Exception:  # noqa: BLE001
        pass

    record: dict[str, Any] = {
        "ts": now_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "day_bkk": day_bkk,
        "channel": ch,
        "turn_ref": _make_turn_ref(ch, day_bkk, customer_ref),
        "status": "error",
        "broker_context": broker_ctx,
        "agno_action": agno_norm,
        "agno_model": str(agno_model or "")[:64],
        "agno_facts": agno_facts,
        "shadow_action": None,
        "shadow_raw_action": None,
        "shadow_intent": None,
        "shadow_raw_intent": None,
        "shadow_rule": None,
        "shadow_confidence": None,
        "shadow_facts": None,
        "shadow_allowlist_violations": [],
        "action_match": None,
        "sample": None,
        "input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "usd": 0.0,
        "worst_usd": 0.0,
        "latency_ms": 0,
        "error_kind": None,
    }

    try:
        canonical = _resolve_canonical_channel(ch)
        if is_bare_politeness_ack(clean_inbound, history=history):
            ruled = apply_lunar_rules(ch, history=history, inbound=clean_inbound, broker_result=eff_broker)
            raw_res = {"action": "skip", "intent": "other", "confidence": 1.0, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "usd": 0.0}
        elif is_missing_money_or_rebate(clean_inbound):
            ruled = apply_lunar_rules(
                ch,
                history=history,
                inbound=clean_inbound,
                broker_result=eff_broker,
                model_intent="missing_money",
            )
            raw_res = {"action": "escalate", "intent": "missing_money", "confidence": 1.0, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "usd": 0.0}
        elif is_account_not_bound(eff_broker):
            ruled = apply_lunar_rules(
                ch,
                history=history,
                inbound=clean_inbound,
                broker_result=eff_broker,
                model_intent="account_not_bound",
            )
            raw_res = {"action": "reply", "intent": "account_not_bound", "confidence": 1.0, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "usd": 0.0}
        elif is_exness_email_delay(clean_inbound, history=history, broker_result=eff_broker) and not (
            is_policy_question(clean_inbound) or is_payout_day_question(clean_inbound) or looks_like_rate_question(clean_inbound, history=history)
        ):
            ruled = apply_lunar_rules(ch, history=history, inbound=clean_inbound, broker_result=eff_broker, model_intent="other")
            raw_res = {"action": "reply", "intent": "other", "confidence": 1.0, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "usd": 0.0}
        elif is_account_bound(eff_broker) and not (
            is_policy_question(clean_inbound) or is_payout_day_question(clean_inbound) or looks_like_rate_question(clean_inbound, history=history)
        ):
            ruled = apply_lunar_rules(ch, history=history, inbound=clean_inbound, broker_result=eff_broker, model_intent="other")
            raw_res = {"action": "reply", "intent": "other", "confidence": 1.0, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "usd": 0.0}
        else:
            api_key = _resolve_gemini_api_key(env)
            if not api_key and http_post_fn is None:
                record["status"] = "skipped_no_key"
                record["error_kind"] = "missing_gemini_api_key"
                record["latency_ms"] = int((time.monotonic() - started) * 1000)
                _append_jsonl_private(_shadow_file_for_day(store_dir, day_bkk), record)
                return record

            sys_prompt, user_prompt = build_shadow_prompts(
                ch,
                history=history,
                inbound=clean_inbound,
                broker_result=eff_broker,
                skill_root=skill_root,
            )
            worst_usd = worst_case_call_usd(
                sys_prompt,
                user_prompt,
                max_output_tokens=cfg.max_output_tokens,
                thinking_budget=cfg.thinking_budget,
            )
            record["worst_usd"] = worst_usd

            spent_today = read_today_spend_usd(store_dir, day_bkk)
            if spent_today + worst_usd > cfg.daily_cap_usd + 1e-9:
                record["status"] = "stopped_daily_cap"
                record["error_kind"] = "daily_cap_reached"
                record["latency_ms"] = int((time.monotonic() - started) * 1000)
                _append_jsonl_private(_shadow_file_for_day(store_dir, day_bkk), record)
                return record

            res_kw: dict[str, Any] = {
                "provider": "gemini",
                "unit": "usd",
                "amount": worst_usd,
                "reserved_by": "lunar_shadow",
                "lane": "coo",
                "now": now_dt,
            }
            if spend_ledger is not None:
                res_kw["ledger"] = spend_ledger
            if spend_config_path is not None:
                res_kw["config_path"] = spend_config_path
            if spend_db_path is not None:
                res_kw["db_path"] = spend_db_path
            if env is not None:
                res_kw["env"] = dict(env)
            reservation = reservation_cls(**res_kw)
            try:
                reservation.reserve()
            except SpendGateRefused:
                record["status"] = "stopped_spend_gate"
                record["error_kind"] = "spend_gate_refused"
                record["latency_ms"] = int((time.monotonic() - started) * 1000)
                _append_jsonl_private(_shadow_file_for_day(store_dir, day_bkk), record)
                return record

            try:
                raw_res = _call_gemini_shadow(
                    system_prompt=sys_prompt,
                    user_prompt=user_prompt,
                    api_key=api_key or "injected-transport",
                    cfg=cfg,
                    http_post_fn=http_post_fn or _default_http_post_json,
                )
            except ShadowCallFailed as exc:
                reservation.settle(exc.billed_usd)
                record["status"] = "error"
                record["usd"] = exc.billed_usd
                record["error_kind"] = exc.error_kind
                record["latency_ms"] = int((time.monotonic() - started) * 1000)
                _append_jsonl_private(_shadow_file_for_day(store_dir, day_bkk), record)
                return record
            except Exception as exc:  # noqa: BLE001
                reservation.release()
                record["status"] = "error"
                record["error_kind"] = type(exc).__name__
                record["latency_ms"] = int((time.monotonic() - started) * 1000)
                _append_jsonl_private(_shadow_file_for_day(store_dir, day_bkk), record)
                return record

            reservation.settle(float(raw_res.get("usd") or 0.0))
            allowlist_hits = find_other_allowlist_violations(canonical, raw_res.get("bubbles") or ())
            record["shadow_allowlist_violations"] = _category_only(allowlist_hits)
            ruled = apply_lunar_rules(
                ch,
                history=history,
                inbound=clean_inbound,
                broker_result=eff_broker,
                model_intent=raw_res.get("intent"),
                model_action=str(raw_res.get("action") or "reply"),
                model_bubbles=raw_res.get("bubbles") or (),
            )

        shadow_bubbles = [str(b) for b in (ruled.get("bubbles") or ())]
        shadow_norm = _normalize_action(ruled.get("action"))
        shadow_facts = _facts_summary(
            ch,
            shadow_bubbles,
            customer_text=customer_text,
            allowed_extra_numbers=extra_nums,
        )
        action_match = agno_norm == shadow_norm
        sample = _maybe_build_sample(
            inbound=clean_inbound,
            agno_bubbles=agno_bubbles,
            shadow_bubbles=shadow_bubbles,
            action_match=action_match,
            agno_facts_ok=bool(agno_facts.get("ok")),
            shadow_facts_ok=bool(shadow_facts.get("ok")),
            customer_name=customer_name,
            customer_handle=customer_handle,
            sample_roll=sample_roll,
        )
        record.update({
            "status": "ok",
            "shadow_action": shadow_norm,
            "shadow_raw_action": _normalize_action(raw_res.get("action")),
            "shadow_intent": str(ruled.get("intent") or "other"),
            "shadow_raw_intent": str(raw_res.get("intent") or "other"),
            "shadow_rule": str(ruled.get("rule") or ""),
            "shadow_confidence": round(float(raw_res.get("confidence") or 0.0), 3),
            "shadow_facts": shadow_facts,
            "action_match": action_match,
            "sample": sample,
            "input_tokens": int(raw_res.get("input_tokens") or 0),
            "output_tokens": int(raw_res.get("output_tokens") or 0),
            "thinking_tokens": int(raw_res.get("thinking_tokens") or 0),
            "usd": round(float(raw_res.get("usd") or 0.0), 6),
        })
    except Exception as exc:  # noqa: BLE001 -- never propagate to live path
        record["status"] = "error"
        record["error_kind"] = type(exc).__name__

    record["latency_ms"] = int((time.monotonic() - started) * 1000)
    try:
        _append_jsonl_private(_shadow_file_for_day(store_dir, day_bkk), record)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("lunar_shadow write failed (%s)", type(exc).__name__)
    return record


def flush_shadow_threads(timeout_s: float | None = None) -> None:
    """Bounded join of in-flight non-daemon shadow threads (registered on atexit)."""
    eff_timeout = DEFAULT_TIMEOUT_S + 2.0 if timeout_s is None else max(0.1, float(timeout_s))
    deadline = time.monotonic() + eff_timeout
    with _THREADS_LOCK:
        pending = [t for t in _ACTIVE_THREADS if t.is_alive()]
        _ACTIVE_THREADS[:] = pending
    for t in pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        t.join(timeout=remaining)
    with _THREADS_LOCK:
        _ACTIVE_THREADS[:] = [t for t in _ACTIVE_THREADS if t.is_alive()]


atexit.register(flush_shadow_threads)


def schedule_shadow_turn(
    *,
    channel_slug: str,
    agno_action: str,
    agno_bubbles: Sequence[str] = (),
    agno_model: str = "",
    history: Sequence[Mapping[str, Any]] | None = None,
    inbound: str = "",
    broker_result: Mapping[str, Any] | None = None,
    tool_calls: Sequence[Mapping[str, Any]] | None = None,
    mt5_id_hint: str = "",
    customer_ref: str = "",
    customer_name: str = "",
    customer_handle: str = "",
    config_path: Path | None = None,
    config: LunarShadowConfig | None = None,
    **extra_kwargs: Any,
) -> bool:
    """Start a bounded non-daemon worker thread. Returns False immediately when disabled."""
    try:
        cfg = config if config is not None else load_shadow_config(config_path)
        if not cfg.enabled:
            return False
        hist_copy = [
            {"direction": str(m.get("direction") or "in"), "text": str(m.get("text") or "")[:HISTORY_MAX_CHARS]}
            for m in list(history or ())[-HISTORY_MAX_MESSAGES:]
            if isinstance(m, Mapping)
        ]
        bubbles_copy = [str(b) for b in (agno_bubbles or ())]
        broker_copy = dict(broker_result) if isinstance(broker_result, Mapping) else None
        tools_copy = [dict(tc) for tc in (tool_calls or ()) if isinstance(tc, Mapping)]

        def _worker() -> None:
            run_shadow_turn(
                channel_slug=channel_slug,
                agno_action=agno_action,
                agno_bubbles=bubbles_copy,
                agno_model=agno_model,
                history=hist_copy,
                inbound=str(inbound or "")[:INBOUND_MAX_CHARS],
                broker_result=broker_copy,
                tool_calls=tools_copy,
                mt5_id_hint=str(mt5_id_hint or ""),
                customer_ref=str(customer_ref or ""),
                customer_name=str(customer_name or ""),
                customer_handle=str(customer_handle or ""),
                config=cfg,
                **extra_kwargs,
            )

        # Non-daemon so fast-exiting CLI/timer processes finish logging and settling spend.
        t = threading.Thread(target=_worker, name="lunar-shadow", daemon=False)
        with _THREADS_LOCK:
            _ACTIVE_THREADS[:] = [x for x in _ACTIVE_THREADS if x.is_alive()]
            _ACTIVE_THREADS.append(t)
        t.start()
        return True
    except Exception as exc:  # noqa: BLE001 -- shadow scheduling must NEVER impact live reply
        _LOG.warning("lunar_shadow schedule failed (%s)", type(exc).__name__)
        return False


def try_schedule_shadow_turn(
    *,
    channel_slug: str,
    agno_action: str,
    agno_bubbles: Sequence[str] = (),
    agno_model: str = "",
    context_builder: Callable[[], Mapping[str, Any]] | None = None,
    config_path: Path | None = None,
    config: LunarShadowConfig | None = None,
    **kwargs: Any,
) -> bool:
    """All-in-one safe hook: config check, optional lazy context builder, and schedule inside one try/except."""
    try:
        cfg = config if config is not None else load_shadow_config(config_path)
        if not cfg.enabled:
            return False
        ctx: dict[str, Any] = dict(kwargs)
        if context_builder is not None:
            built = context_builder()
            if isinstance(built, Mapping):
                ctx.update(built)
        return schedule_shadow_turn(
            channel_slug=channel_slug,
            agno_action=agno_action,
            agno_bubbles=agno_bubbles,
            agno_model=agno_model,
            config=cfg,
            **ctx,
        )
    except Exception as exc:  # noqa: BLE001 -- NEVER break or delay the live reply
        _LOG.warning("lunar_shadow hook failed (%s)", type(exc).__name__)
        return False
