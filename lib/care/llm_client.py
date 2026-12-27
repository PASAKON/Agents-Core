"""Unified Auto-Chat LLM Client: Google Gemini API Primary -> OpenRouter API Fallback.

Implements CEO Architecture Order Rule 1 (2026-12-18 16:42 TH):
- Primary LLM: Google Gemini API (`CARE_GEMINI_API_KEY` with fallback to `GEMINI_API_KEY`, default `gemini-3-flash-preview`).
- Fallback LLM: OpenRouter API (`OPENROUTER_WORKER_API_KEY` or `OPENROUTER_API_KEY`,
  default `google/gemini-3-flash-preview`).
- ZERO `agy` CLI invocation and ZERO execution through any COO session.
- Strict Confidence & Zero-Guessing Gate: any reply below `min_confidence` (default `0.80`)
  is converted into `action='escalate'` so untaught or ambiguous turns wake COO instead of guessing.
- Never includes API keys or raw secrets in error strings or logs.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.request

from lib.care.spend_handoff import SpendHaltedError, get_halted_providers


DEFAULT_GEMINI_MODEL = "gemini-3-flash-preview"
DEFAULT_OPENROUTER_MODEL = "google/gemini-3-flash-preview"
DEFAULT_MIN_CONFIDENCE = 0.80
MAX_INLINE_MEDIA_BYTES = 4 * 1024 * 1024

HttpPostJsonFn = Callable[[str, Mapping[str, str], dict[str, Any], float], dict[str, Any]]

GEMINI_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "action": {
            "type": "STRING",
            "enum": ["reply", "escalate", "skip"],
        },
        "confidence": {
            "type": "NUMBER",
        },
        "bubbles": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
        },
        "reason": {
            "type": "STRING",
        },
    },
    "required": ["action", "confidence", "bubbles"],
}


def _scrub_secret(text: str, *secrets: str) -> str:
    out = text or ""
    for sec in secrets:
        if sec and len(sec) >= 6 and sec in out:
            out = out.replace(sec, "<REDACTED>")
    return out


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
        raise ValueError("expected JSON object from LLM endpoint")
    return parsed


def load_inline_media_parts(media_files: Sequence[str | Path]) -> list[tuple[str, str]]:
    """Return `[(mime_type, base64_data), ...]` for supported image attachments up to 4 MB."""
    parts: list[tuple[str, str]] = []
    for raw_path in media_files or ():
        path = Path(raw_path)
        if not path.is_file():
            continue
        mime = mimetypes.guess_type(path.name)[0] or ""
        if not mime.startswith("image/"):
            suffix = path.suffix.lower()
            if suffix in (".jpg", ".jpeg"):
                mime = "image/jpeg"
            elif suffix == ".png":
                mime = "image/png"
            elif suffix == ".webp":
                mime = "image/webp"
            elif suffix == ".gif":
                mime = "image/gif"
            else:
                continue
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            continue
        if not raw_bytes or len(raw_bytes) > MAX_INLINE_MEDIA_BYTES:
            continue
        parts.append((mime, base64.b64encode(raw_bytes).decode("ascii")))
    return parts


def parse_care_decision_json(raw_text: str) -> dict[str, Any]:
    """Extract and validate `{action, bubbles, confidence, reason}` from model output."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    obj: Any = None
    try:
        obj = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            obj = json.loads(text[start : end + 1])

    if not isinstance(obj, dict) or "action" not in obj:
        raise ValueError(f"invalid care decision JSON (len={len(text)})")

    action = str(obj.get("action") or "").strip().lower()
    if action not in ("reply", "escalate", "skip"):
        raise ValueError(f"unsupported care action: {action!r}")

    raw_bubbles = obj.get("bubbles")
    if isinstance(raw_bubbles, list):
        bubbles = [str(b).strip() for b in raw_bubbles if str(b or "").strip()]
    elif isinstance(raw_bubbles, str) and raw_bubbles.strip():
        bubbles = [raw_bubbles.strip()]
    else:
        bubbles = []

    raw_conf = obj.get("confidence", 1.0)
    try:
        confidence = float(raw_conf)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    reason = str(obj.get("reason") or "").strip()
    return {
        "action": action,
        "bubbles": bubbles,
        "confidence": confidence,
        "reason": reason,
    }


def enforce_confidence_gate(
    decision: Mapping[str, Any],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> dict[str, Any]:
    """Convert low-confidence `reply` attempts into `escalate` (zero guessing)."""
    out = dict(decision)
    conf = float(out.get("confidence", 1.0))
    if out.get("action") == "reply" and conf < min_confidence:
        orig_reason = str(out.get("reason") or "uncertain_answer").strip()
        out["action"] = "escalate"
        out["bubbles"] = []
        out["reason"] = f"low_confidence({conf:.2f}<{min_confidence:.2f}):{orig_reason}"
    return out


def call_gemini_generate_content(
    *,
    system_prompt: str,
    user_prompt: str,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    media_parts: Sequence[tuple[str, str]] = (),
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Invoke Google Gemini `generateContent` REST API directly (`x-goog-api-key` header)."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    user_parts: list[dict[str, Any]] = [{"text": user_prompt}]
    for mime, b64 in media_parts:
        user_parts.append({"inlineData": {"mimeType": mime, "data": b64}})

    gen_cfg: dict[str, Any] = {
        "temperature": 0.15,
        "maxOutputTokens": 4096,
        "responseMimeType": "application/json",
        "responseSchema": GEMINI_RESPONSE_SCHEMA,
    }
    if model.removeprefix("models/").startswith(("gemini-2.5", "gemini-3")):
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 512}

    payload: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": user_parts}],
        "generationConfig": gen_cfg,
    }
    headers = {"x-goog-api-key": api_key}
    resp = http_post_fn(url, headers, payload, timeout)
    candidates = resp.get("candidates") or []
    if not candidates or not isinstance(candidates[0], dict):
        raise RuntimeError(f"gemini_empty_candidates:{json.dumps(resp.get('promptFeedback') or {})[:160]}")
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    text_chunks = [
        str(p.get("text") or "")
        for p in parts
        if isinstance(p, dict) and p.get("text") and not p.get("thought")
    ]
    joined = "\n".join(text_chunks).strip()
    if not joined:
        finish = candidates[0].get("finishReason")
        raise RuntimeError(f"gemini_empty_text:finishReason={finish}")
    decision = parse_care_decision_json(joined)
    decision["_provider"] = "gemini"
    decision["_model_used"] = f"gemini:{model}"
    return decision


def call_openrouter_chat_completions(
    *,
    system_prompt: str,
    user_prompt: str,
    api_key: str,
    model: str = DEFAULT_OPENROUTER_MODEL,
    media_parts: Sequence[tuple[str, str]] = (),
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Invoke OpenRouter OpenAI-compatible `/api/v1/chat/completions` fallback."""
    url = "https://openrouter.ai/api/v1/chat/completions"
    user_content: Any
    if media_parts:
        blocks: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for mime, b64 in media_parts:
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )
        user_content = blocks
    else:
        user_content = user_prompt

    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.15,
        "max_tokens": 1024,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://mooniex.com",
        "X-Title": "MoonieX-Care-2Gear",
    }
    resp = http_post_fn(url, headers, payload, timeout)
    choices = resp.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise RuntimeError("openrouter_empty_choices")
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        raw_txt = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
    else:
        raw_txt = str(content or "")
    if not raw_txt.strip():
        raise RuntimeError("openrouter_empty_content")
    decision = parse_care_decision_json(raw_txt)
    decision["_provider"] = "openrouter"
    decision["_model_used"] = f"openrouter:{model}"
    return decision


_GEMINI_CAP_RE = re.compile(r"spend(?:ing)?[ _-]?(?:cap|limit)", re.IGNORECASE)
_GEMINI_BURST_RE = re.compile(r"per[ _-]?minute|rate[ _-]?limit", re.IGNORECASE)
_GEMINI_QUOTA_RE = re.compile(r"billing|(?:per[ _-]?(?:day|month)|daily|monthly)", re.IGNORECASE)


def _gemini_out_of_budget(code: int, body: str) -> bool:
    """Google answers 429 (or 403), never 402, when the project's spending cap or daily quota is used up.

    A per-minute limit is also 429 RESOURCE_EXHAUSTED, and its text names billing; it clears by itself, so it is not one.
    """
    if code not in (403, 429):
        return False
    if _GEMINI_CAP_RE.search(body):
        return True
    return not _GEMINI_BURST_RE.search(body) and bool(_GEMINI_QUOTA_RE.search(body))


def generate_care_decision(
    *,
    system_prompt: str,
    user_prompt: str,
    media_files: Sequence[str | Path] = (),
    env: Mapping[str, str] | None = None,
    halt_file: str | Path | None = None,
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Run Gemini API primary -> OpenRouter API fallback -> Confidence Gate.

    Respects off-by-default spend-halt switches (``ORG_SPEND_STOP_PROVIDERS`` /
    ``provider_halt.json``) and HTTP ``402`` responses from the spend gateway by raising
    ``SpendHaltedError`` so customer threads stay open for human handoff.
    """
    eff_env = os.environ if env is None else env
    gemini_key = (
        (eff_env.get("CARE_GEMINI_API_KEY") or "").strip()
        or (eff_env.get("GEMINI_API_KEY") or "").strip()
    )
    openrouter_key = (
        eff_env.get("OPENROUTER_WORKER_API_KEY")
        or eff_env.get("OPENROUTER_API_KEY")
        or ""
    ).strip()
    gemini_model = (eff_env.get("CARE_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    openrouter_model = (eff_env.get("CARE_OPENROUTER_MODEL") or DEFAULT_OPENROUTER_MODEL).strip()

    if not gemini_key and not openrouter_key:
        raise RuntimeError(
            "care_llm_missing_credentials:set CARE_GEMINI_API_KEY, GEMINI_API_KEY, or OPENROUTER_WORKER_API_KEY"
        )

    halted_set, halt_reason = get_halted_providers(env=eff_env, halt_file=halt_file)
    media_parts = load_inline_media_parts(media_files)
    errors: list[str] = []
    halted_hits: list[str] = []
    http_402_hits: list[str] = []
    other_failures = 0

    if gemini_key:
        if "all" in halted_set or "gemini" in halted_set:
            halted_hits.append("gemini")
            errors.append(f"gemini_spend_halted:{halt_reason or 'halted'}")
        else:
            try:
                dec = call_gemini_generate_content(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    api_key=gemini_key,
                    model=gemini_model,
                    media_parts=media_parts,
                    http_post_fn=http_post_fn,
                    timeout=timeout,
                )
                return enforce_confidence_gate(dec, min_confidence=min_confidence)
            except urllib.error.HTTPError as exc:
                body_snip = ""
                try:
                    body_snip = exc.read().decode("utf-8", errors="replace")[:600]
                except Exception:  # noqa: BLE001
                    body_snip = ""
                if exc.code == 402 or _gemini_out_of_budget(exc.code, body_snip):
                    http_402_hits.append("gemini")
                else:
                    other_failures += 1
                errors.append(
                    _scrub_secret(
                        f"gemini_http_{exc.code}:{body_snip[:160]}",
                        gemini_key,
                        openrouter_key,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                other_failures += 1
                errors.append(
                    _scrub_secret(
                        f"gemini_err:{type(exc).__name__}:{str(exc)[:160]}",
                        gemini_key,
                        openrouter_key,
                    )
                )

    if openrouter_key:
        if "all" in halted_set or "openrouter" in halted_set:
            halted_hits.append("openrouter")
            errors.append(f"openrouter_spend_halted:{halt_reason or 'halted'}")
        else:
            try:
                dec = call_openrouter_chat_completions(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    api_key=openrouter_key,
                    model=openrouter_model,
                    media_parts=media_parts,
                    http_post_fn=http_post_fn,
                    timeout=timeout,
                )
                if errors:
                    dec["_fallback_from"] = errors[0]
                return enforce_confidence_gate(dec, min_confidence=min_confidence)
            except urllib.error.HTTPError as exc:
                body_snip = ""
                try:
                    body_snip = exc.read().decode("utf-8", errors="replace")[:160]
                except Exception:  # noqa: BLE001
                    body_snip = ""
                if exc.code == 402:
                    http_402_hits.append("openrouter")
                else:
                    other_failures += 1
                errors.append(
                    _scrub_secret(
                        f"openrouter_http_{exc.code}:{body_snip}",
                        gemini_key,
                        openrouter_key,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                other_failures += 1
                errors.append(
                    _scrub_secret(
                        f"openrouter_err:{type(exc).__name__}:{str(exc)[:160]}",
                        gemini_key,
                        openrouter_key,
                    )
                )

    if (halted_hits or http_402_hits) and other_failures == 0:
        blocked = list(dict.fromkeys(halted_hits + http_402_hits))
        reason = halt_reason if halted_hits else "http_402_budget_exhausted"
        raise SpendHaltedError(blocked, reason=reason, detail=" | ".join(errors))

    raise RuntimeError("care_llm_all_providers_failed:" + " | ".join(errors))


def describe_image_for_lunar(
    media_files: Sequence[str | Path],
    *,
    channel_context: str = "TikTok DM (@black_liquidity)",
    env: Mapping[str, str] | None = None,
    halt_file: str | Path | None = None,
    http_post_fn: HttpPostJsonFn = _default_http_post_json,
    timeout: float = 35.0,
) -> str:
    """Inspect customer screenshot(s) via Gemini Multimodal Vision (primary) -> OpenRouter (fallback)
    and return a concise Thai technical screen summary for `[GEMINI_VISION_SCREEN_READ]`."""
    parts = load_inline_media_parts(media_files)
    if not parts:
        return ""
    sys_prompt = (
        "คุณคือระบบอ่านภาพหน้าจอลูกค้าเทรด Forex (Exness / XM / MT4 / MT5) สำหรับแอดมิน LuNar "
        "จงอ่านข้อความ ปุ่ม เมนู เลขพอร์ต MT4/MT5 ข้อความแจ้งเตือนบอทซัพพอร์ต หรือปัญหาที่ปรากฏในภาพตามจริง 100% "
        "ห้ามเดา ตอบเป็น JSON {action:'reply', confidence:0.95, bubbles:['สรุปสิ่งที่เห็นในภาพสั้นกระชับ 1-2 ประโยค'], reason:'vision_read'}"
    )
    usr_prompt = (
        f"อ่านภาพหน้าจอที่ลูกค้าส่งมาในช่อง {channel_context} แล้วสรุปสิ่งที่ปรากฏในภาพ (เช่น หน้าแชทบอท Exness ไม่มีปุ่มรีเบท, "
        "หน้าจอพอร์ต MT5 พร้อมเลขบัญชี, หน้าขอเปลี่ยนพาร์ทเนอร์ติดเงื่อนไข, หรือรูปอื่นๆ):"
    )
    try:
        dec = generate_care_decision(
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            media_files=media_files,
            env=env,
            halt_file=halt_file,
            http_post_fn=http_post_fn,
            min_confidence=0.10,
            timeout=timeout,
        )
    except SpendHaltedError:
        raise
    except Exception:
        return ""
    bubbles = [str(b).strip() for b in (dec.get("bubbles") or []) if str(b).strip()]
    return " ".join(bubbles).strip()[:1200]
