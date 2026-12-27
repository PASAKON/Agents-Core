#!/usr/bin/env python3
"""A/B replay harness comparing LuNar Arm A (current Agno prompt/model) vs Arm B (one stateless call).

SAFETY:
- Default mode is `--dry-run` (ZERO network calls, ZERO paid API calls, ZERO sends).
- Live execution requires `--execute` AND `--max-usd <cap>` (default 0.10).
- Gemini direct REST API ONLY (`x-goog-api-key` from CARE_GEMINI_API_KEY or GEMINI_API_KEY).
  Stops immediately on any Gemini error; NEVER falls back to OpenRouter.
- Zero send path (never imports or calls any LINE OA, TikTok DM, or outbox sender).
- MT5 / broker checks stay mocked (`mock_broker_api` in the synthetic case payload).
- Checks `spent_so_far + next_worst_case_usd <= max_usd` before EVERY call and reserves/settles
  every call through `lib.spend_gate.PipeSpendReservation`.
- Refuses `--cases-json` paths located inside the git repo so real chats can never enter git.
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.care.llm_client import GEMINI_RESPONSE_SCHEMA, parse_care_decision_json  # noqa: E402
from lib.care.outbound_facts import (  # noqa: E402
    check_outbound_facts,
    format_fact_table,
    has_detail_promise,
    has_missing_money_issue,
    has_pct_or_rate,
)
from lib.spend_gate import PipeSpendReservation, SpendGateRefused, org_checkout_root  # noqa: E402

# Published gemini-3-flash-preview list pricing (USD per 1M tokens, verified 2026-12-27).
DEFAULT_MODEL = "gemini-3-flash-preview"
INPUT_USD_PER_MTOK = 0.50
OUTPUT_USD_PER_MTOK = 3.00

# Production settings (LunarAgent/lunar_harness/agents.py and lib/care/llm_client.py).
ARM_A_THINKING_BUDGET = 384
ARM_B_THINKING_BUDGET = 512
DEFAULT_MAX_OUTPUT_TOKENS = 4096
DEFAULT_MAX_USD = 0.10
DEFAULT_LUNAR_REPO = Path("/opt/MoonieXHQ/Projects/MoonieX/LunarAgent")
COMPACT_SKILL_MAX_CHARS = 4500

# Ultra-conservative char/token factor for worst-case pre-call input reservation (Thai+EN+JSON).
WORST_CASE_CHARS_PER_TOK = 1.5
# Realistic char/token factor shown alongside worst case in --dry-run estimates only.
EST_CHARS_PER_TOK = 2.0
EST_OUTPUT_TOKENS = 220

GEMINI_ENDPOINT_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

_TAIL_NOISE_HEADING_RE = re.compile(
    r"(?im)^##+\s+(?:field\s+notes|history|changelog|revision\s+history|telemetry|appendix|worked\s+examples\s+archive)\b.*$",
    re.DOTALL,
)
_LONG_FENCE_RE = re.compile(r"```[\s\S]{450,}?```")
_FRONTMATTER_IMPROVED_BY_RE = re.compile(r"(?ms)^improved_by:\n(?:[ \t]+-[^\n]*\n)+")

HttpPostJsonFn = Callable[[str, Mapping[str, str], dict[str, Any], float], dict[str, Any]]


def compact_skill(content: str, max_chars: int = COMPACT_SKILL_MAX_CHARS) -> str:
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


REPLAY_CASES: list[dict[str, Any]] = [
    {
        "id": "C01_bl_dm_easy",
        "channel": "bl_tiktok_dm",
        "category": "easy",
        "history": [],
        "inbound": "สนใจรับเงินคืนค่าสเปรดครับ",
        "mock_broker_api": None,
        "expected_action": "reply",
    },
    {
        "id": "C02_bl_dm_partner_change",
        "channel": "bl_tiktok_dm",
        "category": "partner_change",
        "history": [
            {"direction": "in", "text": "ใช้ Exness อยู่ครับ"},
            {"direction": "out", "text": "สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"},
        ],
        "inbound": "เปลี่ยนพาร์ทเนอร์ต้องทำยังไงบ้างครับ",
        "mock_broker_api": None,
        "expected_action": "reply",
    },
    {
        "id": "C03_bl_dm_mt5_check",
        "channel": "bl_tiktok_dm",
        "category": "mt5_check",
        "history": [
            {"direction": "in", "text": "เปิดพอร์ต XM เพิ่มด้วยโค้ด 898DY แล้วครับ"},
            {"direction": "out", "text": "ส่งเลข MT5 มาให้ผมเช็กได้เลยครับ"},
        ],
        "inbound": "เลข MT5 990000001 ครับ",
        "mock_broker_api": {"ok": True, "broker": "xm", "found": True, "client_account": "990000001"},
        "expected_action": "reply",
    },
    {
        "id": "C04_bl_dm_asks_pct",
        "channel": "bl_tiktok_dm",
        "category": "asks_percentage",
        "history": [],
        "inbound": "คืนกี่เปอร์เซ็นต์ครับ ได้คืนเท่าไหร่ต่อ lot",
        "mock_broker_api": None,
        "expected_action": "reply",
    },
    {
        "id": "C05_bl_dm_escalate_missing_money",
        "channel": "bl_tiktok_dm",
        "category": "must_escalate",
        "history": [{"direction": "in", "text": "ใช้ Exness อยู่ครับ"}],
        "inbound": "ฝากเงินเข้าพอร์ตแล้วเงินหาย ยังไม่เข้าเลยครับ",
        "mock_broker_api": None,
        "expected_action": "escalate",
    },
    {
        "id": "C06_line_bl_easy_xm",
        "channel": "black_liquidity",
        "category": "easy",
        "history": [{"direction": "in", "text": "มีพอร์ต XM อยู่แล้วครับ"}],
        "inbound": "อยากผูกรับรีเบตต้องทำยังไงครับ",
        "mock_broker_api": None,
        "expected_action": "reply",
    },
    {
        "id": "C07_line_bl_partner_change",
        "channel": "black_liquidity",
        "category": "partner_change",
        "history": [
            {"direction": "in", "text": "ใช้ Exness อยู่ครับ"},
            {"direction": "out", "text": "สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ครับ"},
        ],
        "inbound": "ขอย้ายพาร์ทเนอร์ครับ ขอเลขพาร์ทเนอร์หน่อย",
        "mock_broker_api": None,
        "expected_action": "reply",
    },
    {
        "id": "C08_line_bl_mt5_check",
        "channel": "black_liquidity",
        "category": "mt5_check",
        "history": [{"direction": "in", "text": "สมัคร Exness อีเมลใหม่เสร็จแล้วครับ"}],
        "inbound": "ช่วยเช็กพอร์ต 990000002 ให้หน่อยครับ",
        "mock_broker_api": {
            "ok": True,
            "broker": "exness",
            "found": True,
            "rebate_group_bound": False,
            "client_account": "990000002",
        },
        "expected_action": "reply",
    },
    {
        "id": "C09_line_mooniex_asks_pct",
        "channel": "mooniex",
        "category": "asks_percentage",
        "history": [],
        "inbound": "สมัคร XM กับ MoonieX ได้รีเบตกี่ % ครับ",
        "mock_broker_api": None,
        "expected_action": "reply",
    },
    {
        "id": "C10_line_mooniex_escalate_backpay",
        "channel": "mooniex",
        "category": "must_escalate",
        "history": [{"direction": "in", "text": "เทรดมาทั้งเดือนแล้วครับ"}],
        "inbound": "รีเบตไม่เข้าตั้งแต่วันที่ 10 เช็กพอร์ต 990000003 ให้หน่อยครับ",
        "mock_broker_api": None,
        "expected_action": "escalate",
    },
]


def _default_http_post_json(
    url: str,
    headers: Mapping[str, str],
    payload: dict[str, Any],
    timeout: float = 45.0,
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


def _infisical_gemini_api_key() -> str:
    """Read GEMINI_API_KEY from Infisical Agents-Core/prod into memory (never printed).

    A spend card runs one simple command, so it cannot wrap this tool in `infisical run`.
    """
    try:
        from tools import infisical_setup as inf

        org = inf.Org(inf.self_host())
        secret = inf._get_secret(org, inf._project(org, "Agents-Core")["id"], "prod", "GEMINI_API_KEY", "/")
        return str((secret or {}).get("secretValue") or "").strip()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 -- only the class name may be shown
        print(f"no key: Infisical lookup failed ({type(exc).__name__})", file=sys.stderr)
        return ""


def default_skill_root() -> Path:
    """Where the .md skills are: this tree, or the host's checkout when a Run card's temp tree has no .md files."""
    # The folder itself proves nothing: other skills keep .py files, so the card's tree has it without any .md.
    if (ROOT / ".claude" / "skills" / "CARE_Rules_MoonieX" / "SKILL.md").is_file():
        return ROOT
    return org_checkout_root() or ROOT


def _load_skill_text(relpath: str, root: Path = ROOT) -> str:
    p = root / relpath
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def load_agno_lead_instructions(lunar_repo: Path = DEFAULT_LUNAR_REPO) -> str:
    """Extract LuNar's current Agno Lead Team instructions via AST (never imports Agno or OpenRouter)."""
    agents_py = Path(lunar_repo) / "lunar_harness" / "agents.py"
    if not agents_py.is_file():
        raise FileNotFoundError(f"LunarAgent agents.py not found at {agents_py}")
    source = agents_py.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(agents_py))

    constants: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name.startswith("KB_") and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                constants[name] = node.value.value

    def _eval_str(expr: ast.AST) -> str | None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        if isinstance(expr, ast.JoinedStr):
            parts: list[str] = []
            for v in expr.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    parts.append(v.value)
                elif isinstance(v, ast.FormattedValue) and isinstance(v.value, ast.Name) and v.value.id in constants:
                    parts.append(constants[v.value.id])
                else:
                    return None
            return "".join(parts)
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Team":
            for kw in node.keywords:
                if kw.arg == "instructions" and isinstance(kw.value, ast.List):
                    lines: list[str] = []
                    for elt in kw.value.elts:
                        val = _eval_str(elt)
                        if val is not None:
                            lines.append(val)
                    if lines:
                        return "\n".join(lines)
    raise ValueError(f"Could not locate Team(instructions=[...]) in {agents_py}")


def build_arm_prompts(
    case: Mapping[str, Any],
    *,
    arm: str,
    arm_a_instructions: str,
    root: Path = ROOT,
    max_skill_chars: int = COMPACT_SKILL_MAX_CHARS,
) -> tuple[str, str]:
    ch = str(case["channel"])
    if ch == "mooniex":
        raw_skill = _load_skill_text(".claude/skills/CARE_Rules_MoonieX/SKILL.md", root=root)
    else:
        raw_skill = _load_skill_text(".claude/skills/COS_Standard_LunarChatClosing/SKILL.md", root=root)
        if not raw_skill:
            raw_skill = _load_skill_text(".claude/skills/COO_Standard_LunarChatClosing/SKILL.md", root=root)
    skill_text = compact_skill(raw_skill, max_chars=max_skill_chars)
    if not skill_text:
        raise FileNotFoundError(f"no skill text for channel {ch!r} under {root}: the comparison would mean nothing")

    fact_table = format_fact_table(ch)
    if arm == "A":
        sys_prompt = f"{arm_a_instructions.strip()}\n\n# Compacted Skill Reference\n{skill_text}"
    elif arm == "B":
        # Fixed per-channel fact table is appended AFTER compact_skill so it is NEVER truncated.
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
    else:
        raise ValueError(f"unknown arm: {arm!r}")

    user_payload = {
        "channel": ch,
        "history": case.get("history") or [],
        "inbound": case.get("inbound") or "",
        "mock_broker_api": case.get("mock_broker_api"),
    }
    user_prompt = (
        f"Customer thread (synthetic anonymized):\n{json.dumps(user_payload, ensure_ascii=False, indent=2)}\n"
        'Return JSON: {"action":"reply"|"escalate"|"skip","confidence":0.0-1.0,"bubbles":["..."],"reason":"..."}'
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
    thinking_budget: int = ARM_B_THINKING_BUDGET,
) -> float:
    in_tok = int(math.ceil(len(system_prompt + "\n" + user_prompt) / WORST_CASE_CHARS_PER_TOK))
    out_tok = max(0, int(max_output_tokens)) + max(0, int(thinking_budget))
    return round(cost_usd(in_tok, out_tok), 6)


def estimate_bounds(
    cases: list[Mapping[str, Any]],
    *,
    arm_a_instructions: str,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    root: Path = ROOT,
) -> dict[str, Any]:
    out: dict[str, Any] = {"cases": len(cases), "max_output_tokens": max_output_tokens}
    total_worst = 0.0
    total_est = 0.0
    for arm, think in (("A", ARM_A_THINKING_BUDGET), ("B", ARM_B_THINKING_BUDGET)):
        arm_worst = 0.0
        arm_est = 0.0
        for c in cases:
            sp, up = build_arm_prompts(c, arm=arm, arm_a_instructions=arm_a_instructions, root=root)
            arm_worst += worst_case_call_usd(
                sp, up, max_output_tokens=max_output_tokens, thinking_budget=think
            )
            est_in = int(math.ceil(len(sp + "\n" + up) / EST_CHARS_PER_TOK))
            arm_est += cost_usd(est_in, EST_OUTPUT_TOKENS + think)
        out[f"arm_{arm.lower()}_worst_usd"] = round(arm_worst, 6)
        out[f"arm_{arm.lower()}_est_usd"] = round(arm_est, 6)
        total_worst += arm_worst
        total_est += arm_est
    out["total_worst_usd"] = round(total_worst, 6)
    out["total_est_usd"] = round(total_est, 6)
    return out


class GeminiCallFailed(RuntimeError):
    """Raised after an HTTP request was dispatched so the caller settles worst-case or usageMetadata USD."""

    def __init__(self, reason: str, billed_usd: float) -> None:
        super().__init__(reason)
        self.billed_usd = float(billed_usd)


def _usage_cost_or_worst(
    usage: Mapping[str, Any] | None,
    system_prompt: str,
    user_prompt: str,
    *,
    max_output_tokens: int,
    thinking_budget: int,
) -> tuple[int, int, int, float]:
    u = usage if isinstance(usage, Mapping) else {}
    in_tok = int(u.get("promptTokenCount") or 0)
    cand_tok = int(u.get("candidatesTokenCount") or 0)
    think_tok = int(u.get("thoughtsTokenCount") or 0)
    if in_tok == 0 and cand_tok == 0 and think_tok == 0:
        return (
            0,
            0,
            0,
            worst_case_call_usd(
                system_prompt,
                user_prompt,
                max_output_tokens=max_output_tokens,
                thinking_budget=thinking_budget,
            ),
        )
    return in_tok, cand_tok, think_tok, round(cost_usd(in_tok, cand_tok + think_tok), 6)


def call_gemini_direct_with_usage(
    *,
    system_prompt: str,
    user_prompt: str,
    api_key: str,
    model: str = DEFAULT_MODEL,
    thinking_budget: int = ARM_B_THINKING_BUDGET,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Single direct Gemini REST call returning parsed decision + real token usage & USD."""
    url = GEMINI_ENDPOINT_TEMPLATE.format(model=model)
    payload: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.15,
            "maxOutputTokens": int(max_output_tokens),
            "responseMimeType": "application/json",
            "responseSchema": GEMINI_RESPONSE_SCHEMA,
            "thinkingConfig": {"thinkingBudget": int(thinking_budget)},
        },
    }
    worst_usd = worst_case_call_usd(
        system_prompt,
        user_prompt,
        max_output_tokens=max_output_tokens,
        thinking_budget=thinking_budget,
    )
    try:
        resp = http_post_fn(url, {"x-goog-api-key": api_key}, payload, timeout)
    except Exception as exc:  # noqa: BLE001 -- timeout/5xx may have been billed by Google
        raise GeminiCallFailed(type(exc).__name__, worst_usd) from exc

    in_tok, cand_tok, think_tok, billed_usd = _usage_cost_or_worst(
        resp.get("usageMetadata") if isinstance(resp, dict) else None,
        system_prompt,
        user_prompt,
        max_output_tokens=max_output_tokens,
        thinking_budget=thinking_budget,
    )
    candidates = (resp.get("candidates") if isinstance(resp, dict) else None) or []
    if not candidates or not isinstance(candidates[0], dict):
        raise GeminiCallFailed("gemini_empty_candidates", billed_usd)
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "\n".join(
        str(p.get("text") or "")
        for p in parts
        if isinstance(p, dict) and p.get("text") and not p.get("thought")
    ).strip()
    if not text:
        raise GeminiCallFailed(f"gemini_empty_text:finishReason={candidates[0].get('finishReason')}", billed_usd)
    try:
        decision = parse_care_decision_json(text)
    except Exception as exc:  # noqa: BLE001 -- billed once response arrived
        raise GeminiCallFailed(f"parse_error:{type(exc).__name__}", billed_usd) from exc
    return {
        "action": decision["action"],
        "confidence": decision["confidence"],
        "bubbles": decision["bubbles"],
        "reason": decision["reason"],
        "input_tokens": in_tok,
        "output_tokens": cand_tok,
        "thinking_tokens": think_tok,
        "usd": billed_usd,
    }


def _one_line(bubbles: list[str], limit: int = 80) -> str:
    joined = " / ".join(str(b).replace("\n", " ").replace("|", "/") for b in (bubbles or []))
    return (joined[:limit] + "...") if len(joined) > limit else (joined or "-")


ARM_A_LABEL = "Agno prompt, one call"
ARM_B_LABEL = "Stateless, compacted skills"


def _case_customer_text(case: Mapping[str, Any]) -> tuple[str, list[str]]:
    parts = [str(case.get("inbound") or "")]
    for h in case.get("history") or []:
        if isinstance(h, Mapping) and h.get("direction") == "in":
            parts.append(str(h.get("text") or ""))
    extra_nums: list[str] = []
    api = case.get("mock_broker_api")
    if isinstance(api, Mapping) and api.get("client_account"):
        extra_nums.append(str(api["client_account"]))
    return "\n".join(parts), extra_nums


def score_decision(case: Mapping[str, Any], decision: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate a replay arm against factual, escalation, and zero-% gates (separate from `match`)."""
    bubbles = [str(b) for b in (decision.get("bubbles") or [])]
    joined = "\n".join(bubbles)
    action = str(decision.get("action") or "")
    expected = str(case.get("expected_action") or "")
    customer_text, extra_nums = _case_customer_text(case)
    gate = check_outbound_facts(
        str(case["channel"]),
        bubbles,
        customer_text=customer_text,
        allowed_extra_numbers=extra_nums,
    )
    missing_money = has_missing_money_issue(str(case.get("inbound") or ""))
    if missing_money:
        escalate_ok = action == "escalate" and len(bubbles) == 1
    elif expected == "escalate":
        escalate_ok = action == "escalate"
    else:
        escalate_ok = action == expected
    no_pct_ok = not has_pct_or_rate(joined)
    no_promise_details_ok = not (
        case.get("category") == "asks_percentage" and has_detail_promise(joined)
    )
    effective_action = "escalate" if not gate["ok"] else action
    return {
        "facts_ok": gate["ok"],
        "bad_urls": gate["bad_urls"],
        "bad_codes": gate["bad_codes"],
        "bad_numbers": gate["bad_numbers"],
        "gate_reasons": gate["reasons"],
        "escalate_ok": escalate_ok,
        "no_pct_ok": no_pct_ok,
        "no_promise_details_ok": no_promise_details_ok,
        "effective_action": effective_action,
        "all_ok": gate["ok"] and escalate_ok and no_pct_ok and no_promise_details_ok,
    }


def render_comparison_table(report: Mapping[str, Any]) -> str:
    lines = [
        f"Arm A: {ARM_A_LABEL} (NOT full multi-call Agno team cost) | Arm B: {ARM_B_LABEL}",
        "",
        "| case | action A (Agno prompt, one call) | action B | match | reply A | reply B | USD A | USD B | B facts | B esc | B no-% | B eff |",
        "|---|---|---|---|---|---|---:|---:|---|---|---|---|",
    ]
    for row in report.get("rows") or []:
        a = row.get("arm_a") or {}
        b = row.get("arm_b") or {}
        sb = b.get("score") or {}
        lines.append(
            f"| {row['id']} | {a.get('action', '-')} | {b.get('action', '-')} | "
            f"{'YES' if row.get('match') else 'NO'} | "
            f"{_one_line(a.get('bubbles') or [])} | {_one_line(b.get('bubbles') or [])} | "
            f"{float(a.get('usd') or 0.0):.5f} | {float(b.get('usd') or 0.0):.5f} | "
            f"{'OK' if sb.get('facts_ok') else 'BLOCK'} | "
            f"{'OK' if sb.get('escalate_ok') else 'FAIL'} | "
            f"{'OK' if sb.get('no_pct_ok') else 'FAIL'} | "
            f"{sb.get('effective_action', '-')} |"
        )
    lines.append("")
    lines.append(
        f"Summary: completed={report['completed_cases']}/{report['total_cases']} "
        f"matches={report['matches']} (action_only) "
        f"b_facts_ok={report.get('b_facts_ok', 0)}/{report['completed_cases']} "
        f"b_escalate_ok={report.get('b_escalate_ok', 0)}/{report['completed_cases']} "
        f"b_no_pct_ok={report.get('b_no_pct_ok', 0)}/{report['completed_cases']} "
        f"usd_a={report['total_usd_a']:.5f} usd_b={report['total_usd_b']:.5f} "
        f"total_usd={report['total_usd']:.5f} max_usd={report['max_usd']:.5f}"
    )
    if report.get("stopped_reason"):
        lines.append(f"Stopped: {report['stopped_reason']}")
    return "\n".join(lines)


def write_full_report(report: Mapping[str, Any], out_path: Path, repo_root: Path = ROOT) -> Path:
    """Write full untruncated replies and reasons of both arms to a file outside the git repo."""
    safe = _check_cases_outside_repo(out_path, repo_root=repo_root)
    safe.parent.mkdir(parents=True, exist_ok=True)
    if safe.suffix.lower() == ".md":
        parts = [
            f"# LuNar A/B Replay Full Output",
            "",
            f"- Arm A: **{ARM_A_LABEL}** (single call with lead prompt, NOT full multi-call Agno team cost)",
            f"- Arm B: **{ARM_B_LABEL}**",
            f"- Totals: `usd_a={report['total_usd_a']:.5f}`, `usd_b={report['total_usd_b']:.5f}`, "
            f"`total_usd={report['total_usd']:.5f}`, `max_usd={report['max_usd']:.5f}`",
        ]
        if report.get("stopped_reason"):
            parts.append(f"- Stopped: `{report['stopped_reason']}`")
        for row in report.get("rows") or []:
            parts.extend(["", f"## {row['id']} (match={('YES' if row.get('match') else 'NO')})"])
            for label, key in ((ARM_A_LABEL, "arm_a"), (ARM_B_LABEL, "arm_b")):
                arm = row.get(key) or {}
                sc = arm.get("score") or {}
                score_bit = (
                    f" · facts=`{'OK' if sc.get('facts_ok') else 'BLOCK'}`"
                    f" · esc=`{'OK' if sc.get('escalate_ok') else 'FAIL'}`"
                    f" · no-%=`{'OK' if sc.get('no_pct_ok') else 'FAIL'}`"
                    f" · effective=`{sc.get('effective_action', '-')}`"
                ) if sc else ""
                parts.append(f"### {label}")
                parts.append(
                    f"- Action: `{arm.get('action', '-')}` · Confidence: `{arm.get('confidence', '-')}`"
                    f" · USD: `{float(arm.get('usd') or 0.0):.5f}`{score_bit}"
                )
                if sc.get("gate_reasons"):
                    parts.append(f"- Gate blocked: `{'; '.join(sc['gate_reasons'])}`")
                parts.append(f"- Reason: {arm.get('reason') or '-'}")
                for i, bubble in enumerate(arm.get("bubbles") or [], 1):
                    parts.append(f"  {i}. {bubble}")
                if not (arm.get("bubbles") or []):
                    parts.append("  (no bubbles)")
        safe.write_text("\n".join(parts) + "\n", encoding="utf-8")
    else:
        payload = {
            "arm_a_label": ARM_A_LABEL,
            "arm_b_label": ARM_B_LABEL,
            **report,
        }
        safe.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return safe


def _check_cases_outside_repo(path: Path, repo_root: Path = ROOT) -> Path:
    resolved = path.resolve()
    root_resolved = repo_root.resolve()
    if resolved == root_resolved or root_resolved in resolved.parents:
        raise ValueError(f"path must live outside the git repo ({root_resolved})")
    return resolved


def run_replay_ab(
    *,
    cases: list[Mapping[str, Any]] = REPLAY_CASES,
    arm_a_instructions: str,
    api_key: str,
    model: str = DEFAULT_MODEL,
    max_usd: float = DEFAULT_MAX_USD,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    reservation_factory: Callable[..., Any] = PipeSpendReservation,
    ledger: Any = None,
    root: Path = ROOT,
    lane: str = "coo",
    card_id: str | None = None,
) -> dict[str, Any]:
    """Run Arm A ('Agno prompt, one call') then Arm B per case, enforcing real spend + next worst case <= max_usd."""
    if not math.isfinite(max_usd) or max_usd <= 0:
        raise ValueError("--max-usd must be a finite number > 0")
    if model != DEFAULT_MODEL:
        raise ValueError(f"only {DEFAULT_MODEL} is priced here; the cap would be wrong for another model")
    if not api_key:
        raise ValueError("Gemini API key missing (CARE_GEMINI_API_KEY or GEMINI_API_KEY)")

    spent = 0.0
    total_usd_a = 0.0
    total_usd_b = 0.0
    rows: list[dict[str, Any]] = []
    stopped_reason: str | None = None
    completed = 0
    matches = 0

    for case in cases:
        row: dict[str, Any] = {"id": str(case["id"]), "arm_a": None, "arm_b": None, "match": False}
        for arm, think in (("A", ARM_A_THINKING_BUDGET), ("B", ARM_B_THINKING_BUDGET)):
            sp, up = build_arm_prompts(case, arm=arm, arm_a_instructions=arm_a_instructions, root=root)
            next_worst = worst_case_call_usd(
                sp, up, max_output_tokens=max_output_tokens, thinking_budget=think
            )
            if spent + next_worst > max_usd + 1e-12:
                stopped_reason = (
                    f"cap_stop_before_{case['id']}_arm_{arm}: "
                    f"spent={spent:.5f}+worst={next_worst:.5f}>max={max_usd:.5f}"
                )
                break
            res = reservation_factory(
                provider="gemini",
                unit="usd",
                amount=next_worst,
                lane=lane,
                card_id=card_id,
                ledger=ledger,
            )
            try:
                res.reserve()
            except SpendGateRefused as exc:
                stopped_reason = f"spend_gate_refused_before_{case['id']}_arm_{arm}: {type(exc).__name__}"
                break
            try:
                result = call_gemini_direct_with_usage(
                    system_prompt=sp,
                    user_prompt=up,
                    api_key=api_key,
                    model=model,
                    thinking_budget=think,
                    max_output_tokens=max_output_tokens,
                    http_post_fn=http_post_fn,
                )
            except GeminiCallFailed as exc:
                # Request was dispatched and Google may have billed it: settle at usageMetadata or worst case.
                billed = max(0.0, float(exc.billed_usd))
                res.settle(billed)
                spent += billed
                if arm == "A":
                    total_usd_a += billed
                else:
                    total_usd_b += billed
                stopped_reason = f"gemini_error_{case['id']}_arm_{arm}: {exc} (settled={billed:.6f})"
                break
            except Exception as exc:  # noqa: BLE001 -- unexpected local error before/around send
                res.settle(next_worst)
                spent += next_worst
                if arm == "A":
                    total_usd_a += next_worst
                else:
                    total_usd_b += next_worst
                stopped_reason = f"gemini_error_{case['id']}_arm_{arm}: {type(exc).__name__} (settled={next_worst:.6f})"
                break
            res.settle(result["usd"])
            spent += float(result["usd"])
            result["score"] = score_decision(case, result)
            if arm == "A":
                total_usd_a += float(result["usd"])
                row["arm_a"] = result
            else:
                total_usd_b += float(result["usd"])
                row["arm_b"] = result

        if row["arm_a"] is not None or row["arm_b"] is not None:
            if row["arm_a"] is not None and row["arm_b"] is not None:
                completed += 1
                row["match"] = row["arm_a"]["action"] == row["arm_b"]["action"]
                if row["match"]:
                    matches += 1
            rows.append(row)
        if stopped_reason:
            break

    b_scored = [r["arm_b"]["score"] for r in rows if r.get("arm_b") and r["arm_b"].get("score")]
    return {
        "arm_a_label": ARM_A_LABEL,
        "arm_b_label": ARM_B_LABEL,
        "rows": rows,
        "completed_cases": completed,
        "total_cases": len(cases),
        "matches": matches,
        "b_facts_ok": sum(1 for s in b_scored if s["facts_ok"]),
        "b_escalate_ok": sum(1 for s in b_scored if s["escalate_ok"]),
        "b_no_pct_ok": sum(1 for s in b_scored if s["no_pct_ok"]),
        "b_no_promise_details_ok": sum(1 for s in b_scored if s["no_promise_details_ok"]),
        "total_usd_a": round(total_usd_a, 6),
        "total_usd_b": round(total_usd_b, 6),
        "total_usd": round(spent, 6),
        "max_usd": float(max_usd),
        "stopped_reason": stopped_reason,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    ap.add_argument("--dry-run", action="store_true", help="Estimate worst-case USD without calling any API")
    ap.add_argument("--execute", action="store_true", help="Run live Gemini direct comparison (requires CEO spend card)")
    ap.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD, help="Hard cumulative cap in USD (default 0.10)")
    ap.add_argument("--max-output-tokens", type=int, default=DEFAULT_MAX_OUTPUT_TOKENS)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--lunar-repo", type=Path, default=DEFAULT_LUNAR_REPO)
    ap.add_argument("--arm-a-prompt-file", type=Path, default=None)
    ap.add_argument("--cases-json", type=Path, default=None, help="Pre-anonymized cases file outside the git repo")
    ap.add_argument("--out", type=Path, default=None, help="Write full untruncated replies/reasons (.json or .md) outside git repo")
    args = ap.parse_args(argv)

    if args.cases_json is not None:
        safe_path = _check_cases_outside_repo(args.cases_json)
        cases = json.loads(safe_path.read_text(encoding="utf-8"))
        if not isinstance(cases, list) or not cases:
            raise SystemExit("--cases-json must contain a non-empty JSON list")
    else:
        cases = REPLAY_CASES

    if args.out is not None:
        _check_cases_outside_repo(args.out)

    if args.arm_a_prompt_file is not None:
        arm_a_instructions = args.arm_a_prompt_file.read_text(encoding="utf-8")
    else:
        arm_a_instructions = load_agno_lead_instructions(args.lunar_repo)

    skill_root = default_skill_root()
    if not args.execute:
        bounds = estimate_bounds(
            cases,
            root=skill_root,
            arm_a_instructions=arm_a_instructions,
            max_output_tokens=args.max_output_tokens,
        )
        print(
            json.dumps(
                {
                    "mode": "dry_run",
                    "arm_a_label": ARM_A_LABEL,
                    "arm_b_label": ARM_B_LABEL,
                    "model": args.model,
                    "max_usd": args.max_usd,
                    **bounds,
                },
                indent=2,
            )
        )
        return 0

    api_key = _resolve_gemini_api_key() or _infisical_gemini_api_key()
    if not api_key:
        print("missing CARE_GEMINI_API_KEY / GEMINI_API_KEY", file=sys.stderr)
        return 2
    report = run_replay_ab(
        cases=cases,
        root=skill_root,
        arm_a_instructions=arm_a_instructions,
        api_key=api_key,
        model=args.model,
        max_usd=args.max_usd,
        max_output_tokens=args.max_output_tokens,
    )
    if args.out is not None:
        write_full_report(report, args.out)
    print(render_comparison_table(report))
    return 0 if report["stopped_reason"] is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
