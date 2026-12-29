#!/usr/bin/env python3
"""Zero-model ACP server for a Contabo shadow tab backed by a remote Paseo room.

Order O-20261226-0104-10c5 (CEO Q-20261225-1758-de45).
Model groups (CEO 26 Dec ~03:00 TH): supports both the legacy fixed `--room` form
and the shared `--host <mac|winbox> --family <claude|codex|agy>` connector form.

Speaks newline-delimited JSON-RPC 2.0 (ACP) over stdio. Never spawns an AI model,
so it spends zero tokens. All traffic goes over lib.mesh (`shadow_send`,
`shadow_read`, and `shadow_set_model`), gated on the remote host by
config/shadow-rooms.yaml.

Usage:
    python3 scripts/paseo/shadow-acp.py --room <8-hex>
    python3 scripts/paseo/shadow-acp.py --host mac --family agy
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import mesh  # noqa: E402

ROOM_RE = re.compile(r"[0-9a-f]{8}")
FAMILIES = ("claude", "codex", "agy")
HOSTS = ("mac", "winbox")
NONCE_EXTRACT_RE = re.compile(r"\[shadow-tab \| nonce:([A-Za-z0-9_-]{8,64})\]")
HISTORY_OPEN_RE = re.compile(r"<\s*chat-history-summary\b[^>]*>", re.IGNORECASE)
HISTORY_CLOSE_RE = re.compile(r"<\s*/\s*chat-history-summary\s*>", re.IGNORECASE)
MODELS_AFTER = "__models__"
EFFORT_ORDER = ("default", "low", "medium", "high", "xhigh", "max")
EFFORT_LABELS = {
    "default": "Default",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
}
FAMILY_TO_PROVIDER = {"claude": "claude", "codex": "codex", "agy": "antigravity"}
UNAVAILABLE_MODEL_VALUE = "__unavailable__"
_OLD_RELEASE_RE = re.compile(r"\b(?:previous\s+(?:release|generation)|legacy)\b", re.IGNORECASE)
_CTX_SUFFIX_RE = re.compile(r"\[([0-9]+[kmKM])\]$")
_LOCAL_CATALOG_TTL_S = 300.0
_LOCAL_CATALOG_FAIL_TTL_S = 30.0
_LOCAL_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

SHADOW_TABS_DIR = Path(ROOT) / "state" / "shadow-tab" / "tabs"
SHADOW_ROOMS_DIR = Path(ROOT) / "state" / "shadow-tab" / "rooms"
SHADOW_CONFIG_PATH = Path(ROOT) / "config" / "shadow-rooms.yaml"
DYNAMIC_SHADOW_ROOMS_PATH = Path(ROOT) / "state" / "shadow-tab" / "dynamic-rooms.json"
_SHADOW_ID_LINE_RE = re.compile(r"^\s*-\s*id:\s*['\"]?([0-9a-f]{8})['\"]?(?:\s+#.*|\s*)$")


def allowed_shadow_rooms(
    config_path: Path | None = None,
    dynamic_path: Path | None = None,
) -> frozenset[str]:
    """Read exact 8-hex room IDs from config/shadow-rooms.yaml UNION dynamic-rooms.json."""
    cpath = SHADOW_CONFIG_PATH if config_path is None else config_path
    dpath = DYNAMIC_SHADOW_ROOMS_PATH if dynamic_path is None else dynamic_path
    out: set[str] = set()
    try:
        lines = cpath.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        m = _SHADOW_ID_LINE_RE.match(line)
        if m:
            out.add(m.group(1))
    try:
        dyn = json.loads(dpath.read_text(encoding="utf-8"))
        rows = dyn.get("rooms") if isinstance(dyn, dict) else None
        if isinstance(rows, list):
            for r in rows:
                rid = r.get("id") if isinstance(r, dict) else None
                if isinstance(rid, str) and ROOM_RE.fullmatch(rid):
                    out.add(rid)
    except (OSError, ValueError):
        pass
    return frozenset(out)


def _config_rooms_on(host: str) -> list[str]:
    """Room IDs in config/shadow-rooms.yaml whose own `host:` line names this host."""
    try:
        lines = SHADOW_CONFIG_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[str] = []
    rid = None
    for line in lines:
        m = _SHADOW_ID_LINE_RE.match(line)
        if m:
            rid = m.group(1)
        elif rid and re.fullmatch(rf"\s+host:\s*{re.escape(host)}\s*", line):
            out.append(rid)
            rid = None
    return out


POLL_FAST_S = 2.0
POLL_SLOW_S = 5.0
SLOW_AFTER_S = 120.0
MAX_WAIT_S = 1800.0
SEND_TIMEOUT_S = 40.0
READ_TIMEOUT_S = 30.0
SET_MODEL_TIMEOUT_S = 30.0
MAX_TEXT_CHARS = 8000
MAX_PAYLOAD_HEX = 49152  # 24,576 bytes UTF-8 (covers 8,000 Thai chars)

OFFLINE_SEND_MSG = "Mac ออฟไลน์หรือกำลังหลับอยู่ ส่งข้อความไม่ได้ (ยังไม่ส่งซ้ำ)"
OFFLINE_CATALOG_MSG = "Mac ออฟไลน์หรือกำลังหลับอยู่ ดึงรายชื่อโมเดลไม่ได้"
UNBOUND_TAB_MSG = "แท็ปนี้ยังไม่ได้ผูกกับห้องบน Mac ที่อนุญาต จึงไม่ส่งข้อความ"
AMBIGUOUS_SEND_MSG = "ส่งข้อความไปที่ Mac แล้วแต่ยืนยันการรับไม่ได้ กรุณาเช็คในห้องบน Mac ก่อนส่งซ้ำ (กำลังติดตามคำตอบต่อ)"
TOO_LONG_MSG = "ข้อความยาวเกินไป (เกิน 8,000 ตัวอักษร) จึงยังไม่ได้ส่ง กรุณาแบ่งส่งเป็นส่วนๆ"
READ_RETRY_MSG = "ติดต่อ Mac ชั่วคราวไม่ได้ กำลังลองอ่านคำตอบต่อ (ไม่ส่งข้อความซ้ำ)"
STILL_WORKING_MSG = "ห้องบน Mac ยังทำงานอยู่ (รอครบ 30 นาทีแล้ว หยุดติดตามในแท็ปนี้ก่อน สามารถเปิดดูต่อได้)"
PERMISSION_WAIT_MSG = "ห้องบน Mac ค้างรอปุ่ม Allow อยู่ จะตอบต่อเมื่อปลดแล้ว"
MEDIA_REFUSED_MSG = "แท็ปเงายังไม่รองรับการส่งรูปภาพหรือไฟล์ จึงยังไม่ได้ส่งข้อความนี้"
CANCEL_MSG = "หยุดติดตามคำตอบในแท็ปนี้แล้ว (ไม่ได้หยุดห้องบน Mac)"
REFUSED_MODE_MSG = "shadow tab has no AI model or mode"
REFUSED_CONFIG_MSG = "unsupported config option for shadow tab"

MAC_OLD_MSG = "Mac ยังไม่ได้อัปเดต แท็ปนี้จึงยังใช้ไม่ได้"
SEND_REFUSED_MSG = "Mac ไม่รับข้อความนี้ เช็กห้องบน Mac ก่อนส่งใหม่"
HISTORY_FAIL_MSG = "อ่านประวัติจากห้องบน Mac ไม่ได้ตอนนี้"


def _host_label(host: str) -> str:
    return "Winbox" if host == "winbox" else "Mac"


def _for_host(msg: str, host: str) -> str:
    return msg.replace("Mac", _host_label(host)) if host == "winbox" else msg


def _short_error(err: str, fallback: str, host: str = "mac") -> str:
    """One short line for the tab; the raw error goes to stderr only."""
    print(f"shadow-acp: {err}", file=sys.stderr, flush=True)
    return _for_host(MAC_OLD_MSG if "unknown verb" in err else fallback, host)


def encode_payload(text: str, nonce: str) -> str:
    """Encode shadow_send payload as lowercase hex UTF-8 JSON."""
    raw = json.dumps({"text": text, "nonce": nonce}, ensure_ascii=False).encode("utf-8")
    return raw.hex()


def _message_has_nonce(msg: dict[str, Any], nonce: str) -> bool:
    if msg.get("nonce") == nonce:
        return True
    text = str(msg.get("text") or "")
    m = NONCE_EXTRACT_RE.search(text)
    return bool(m and m.group(1) == nonce)


def strip_chat_history(text: str) -> str:
    """Remove Paseo <chat-history-summary> replay blocks.

    Fail closed: if an opening <chat-history-summary> tag has no closing tag,
    drop everything from the opening tag to the end of the text.
    """
    out = text
    while True:
        open_m = HISTORY_OPEN_RE.search(out)
        if not open_m:
            return out
        close_m = HISTORY_CLOSE_RE.search(out, open_m.end())
        if not close_m:
            # Unclosed replay tag: fail closed and drop the remainder.
            return out[:open_m.start()]
        out = out[:open_m.start()] + out[close_m.end():]


def _extract_prompt_text(prompt: Any) -> tuple[str | None, bool]:
    """Return (joined_text, has_unsupported_content).

    If any block is not plain text (image, audio, file, resource, etc.), return
    (None, True) so the caller refuses the whole prompt without sending text alone.
    Any <chat-history-summary> replay block is stripped (fail closed if unclosed).
    """
    if isinstance(prompt, str):
        return strip_chat_history(prompt).strip(), False
    if not isinstance(prompt, list):
        return "", False
    parts: list[str] = []
    for block in prompt:
        if isinstance(block, str):
            cleaned = strip_chat_history(block).strip()
            if cleaned:
                parts.append(cleaned)
        elif isinstance(block, dict):
            if block.get("type") != "text":
                return None, True
            text = block.get("text")
            if isinstance(text, str):
                cleaned = strip_chat_history(text).strip()
                if cleaned:
                    parts.append(cleaned)
        else:
            return None, True
    return "\n".join(parts).strip(), False


def _default_transport_for(host: str) -> Callable[..., dict[str, Any]]:
    def _send(verb: str, *args: str, timeout: float) -> dict[str, Any]:
        return mesh.dispatch(host, verb, *args, timeout=timeout)
    return _send


def _unavailable_label(host: str) -> str:
    return "Windows \u0e44\u0e21\u0e48\u0e15\u0e2d\u0e1a" if host == "winbox" else "Mac \u0e44\u0e21\u0e48\u0e15\u0e2d\u0e1a"


def _unavailable_options(host: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "model",
            "category": "model",
            "name": "Model",
            "type": "select",
            "currentValue": UNAVAILABLE_MODEL_VALUE,
            "options": [{"value": UNAVAILABLE_MODEL_VALUE, "name": _unavailable_label(host)}],
        }
    ]


def _is_raw_name(name: str | None, model_id: str) -> bool:
    if not isinstance(name, str) or not name.strip():
        return True
    return name.strip().lower() == model_id.strip().lower()


def humanize_model_id(model_id: str, family: str | None = None) -> str:
    """Turn a raw model id into a readable label, e.g. claude-opus-4-8[1m] -> Opus 4.8 1M."""
    raw = model_id.strip()
    if not raw:
        return model_id
    ctx = ""
    m_ctx = _CTX_SUFFIX_RE.search(raw)
    if m_ctx:
        ctx = m_ctx.group(1).upper()
        raw = raw[:m_ctx.start()].strip()
    if family != "agy" and raw.lower().startswith("claude-"):
        raw = raw[len("claude-"):]
    raw = re.sub(r"(?<=\d)-(?=\d)", ".", raw)
    if raw.lower().startswith("gpt-"):
        parts: list[str] = []
        for tok in raw.split("-"):
            if not tok:
                continue
            if tok.lower() == "gpt":
                parts.append("GPT")
            elif tok[0].isdigit():
                parts.append(tok)
            else:
                parts.append(tok.capitalize())
        label = "-".join(parts)
    else:
        parts = []
        for tok in re.split(r"[-_/]+", raw):
            if not tok:
                continue
            tl = tok.lower()
            if tl == "gpt":
                parts.append("GPT")
            elif tl == "ai":
                parts.append("AI")
            elif re.fullmatch(r"[0-9]+[km]", tl):
                parts.append(tok.upper())
            elif tok[0].isdigit():
                parts.append(tok)
            else:
                parts.append(tok.capitalize())
        label = " ".join(parts)
    return f"{label} {ctx}".strip() if ctx else label


def _load_local_catalog(family: str) -> list[dict[str, Any]]:
    """Read this box's Paseo model catalog for fallback names, descriptions, ordering, and effort labels."""
    prov = FAMILY_TO_PROVIDER.get(family)
    if not prov:
        return []
    now = time.monotonic()
    cached = _LOCAL_CATALOG_CACHE.get(prov)
    if cached and now < cached[0]:
        return cached[1]
    try:
        from tools import paseo_ph
        r = paseo_ph._run("provider", "models", prov, "--thinking", "--json", timeout=5)
        rows = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    except Exception:
        rows = None
    out: list[dict[str, Any]] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            mid = row.get("id")
            if not isinstance(mid, str) or not mid:
                continue
            raw_name = row.get("model") if isinstance(row.get("model"), str) and row.get("model").strip() else row.get("name")
            name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else ""
            raw_desc = row.get("description")
            desc = raw_desc.strip() if isinstance(raw_desc, str) and raw_desc.strip() else ""
            labels: dict[str, str] = {}
            raw_think = row.get("thinkingOptions")
            if isinstance(raw_think, list):
                for t in raw_think:
                    if not isinstance(t, dict):
                        continue
                    tid = t.get("id")
                    tlabel = t.get("label") if isinstance(t.get("label"), str) and t.get("label").strip() else t.get("name")
                    if isinstance(tid, str) and tid in EFFORT_ORDER and isinstance(tlabel, str) and tlabel.strip():
                        labels[tid] = tlabel.strip()
            entry: dict[str, Any] = {"id": mid, "name": name}
            if desc:
                entry["description"] = desc
            if labels:
                entry["thinking_labels"] = labels
            out.append(entry)
        _LOCAL_CATALOG_CACHE[prov] = (now + _LOCAL_CATALOG_TTL_S, out)
    else:
        _LOCAL_CATALOG_CACHE[prov] = (now + _LOCAL_CATALOG_FAIL_TTL_S, out)
    return out


def _normalize_models(
    models: list[dict[str, Any]],
    *,
    family: str | None = None,
    local_catalog: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Fill missing display names/descriptions/effort labels and order current releases before old ones."""
    local_by_id: dict[str, dict[str, Any]] = {}
    local_order: dict[str, int] = {}
    for idx, item in enumerate(local_catalog or []):
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
            lid = item["id"]
            local_by_id[lid] = item
            local_order[lid] = idx

    decorated: list[tuple[bool, float, int, dict[str, Any]]] = []
    for ridx, m in enumerate(models):
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:
            continue
        mid = m["id"]
        m_ctx = _CTX_SUFFIX_RE.search(mid)
        base_id = mid[:m_ctx.start()] if m_ctx else mid
        ctx_suffix = m_ctx.group(1).upper() if m_ctx else ""

        loc = local_by_id.get(mid)
        used_base = False
        if loc is None and base_id != mid:
            loc = local_by_id.get(base_id)
            used_base = loc is not None

        raw_remote_name = m.get("name") if isinstance(m.get("name"), str) else (
            m.get("model") if isinstance(m.get("model"), str) else None
        )
        if not _is_raw_name(raw_remote_name, mid):
            name = str(raw_remote_name).strip()
        elif loc is not None and not _is_raw_name(loc.get("name"), base_id if used_base else mid):
            loc_name = str(loc["name"]).strip()
            if used_base and ctx_suffix and not loc_name.upper().endswith(ctx_suffix):
                name = f"{loc_name} {ctx_suffix}"
            else:
                name = loc_name
        else:
            name = humanize_model_id(mid, family)

        remote_desc = m.get("description").strip() if isinstance(m.get("description"), str) else ""
        local_desc = str(loc.get("description") or "").strip() if loc is not None else ""
        desc = remote_desc or local_desc

        merged_labels: dict[str, str] = {}
        if loc is not None and isinstance(loc.get("thinking_labels"), dict):
            merged_labels.update({str(k): str(v) for k, v in loc["thinking_labels"].items() if isinstance(v, str) and v.strip()})
        if isinstance(m.get("thinking_labels"), dict):
            merged_labels.update({str(k): str(v) for k, v in m["thinking_labels"].items() if isinstance(v, str) and v.strip()})

        is_old = bool(_OLD_RELEASE_RE.search(desc) or _OLD_RELEASE_RE.search(local_desc))
        if mid in local_order:
            sort_pos = float(local_order[mid])
        elif base_id in local_order:
            sort_pos = float(local_order[base_id]) + 0.5
        else:
            sort_pos = float(len(local_order) + ridx)

        out_entry = dict(m)
        out_entry["id"] = mid
        out_entry["name"] = name
        if desc:
            out_entry["description"] = desc
        else:
            out_entry.pop("description", None)
        if merged_labels:
            out_entry["thinking_labels"] = merged_labels
        decorated.append((is_old, sort_pos, ridx, out_entry))

    decorated.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in decorated]


def _build_config_options(
    models: list[dict[str, Any]],
    current_model: str | None,
    current_effort: str | None,
    *,
    family: str | None = None,
    local_catalog: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build ACP configOptions selects (category 'model' and 'thought_level')."""
    normalized = _normalize_models(models, family=family, local_catalog=local_catalog)
    model_opts: list[dict[str, Any]] = []
    for m in normalized:
        opt: dict[str, Any] = {"value": str(m["id"]), "name": str(m["name"])}
        if m.get("description"):
            opt["description"] = str(m["description"])
        model_opts.append(opt)
    selected_model = current_model if any(o["value"] == current_model for o in model_opts) else (
        model_opts[0]["value"] if model_opts else ""
    )
    selected_entry = next((m for m in normalized if m.get("id") == selected_model), None)
    raw_efforts = selected_entry.get("thinking_options") if isinstance(selected_entry, dict) else None
    efforts = [str(e) for e in (raw_efforts if isinstance(raw_efforts, list) else ()) if isinstance(e, str) and e in EFFORT_ORDER]
    if "default" not in efforts:
        efforts = ["default", *efforts]
    selected_effort = current_effort if current_effort in efforts else "default"
    effort_labels = selected_entry.get("thinking_labels") if isinstance(selected_entry, dict) and isinstance(selected_entry.get("thinking_labels"), dict) else {}
    thought_opts = [
        {"value": e, "name": str(effort_labels.get(e) or EFFORT_LABELS.get(e) or e.capitalize())}
        for e in efforts
    ]
    options: list[dict[str, Any]] = []
    if model_opts:
        options.append({
            "id": "model",
            "category": "model",
            "name": "Model",
            "type": "select",
            "currentValue": selected_model,
            "options": model_opts,
        })
        options.append({
            "id": "thought_level",
            "category": "thought_level",
            "name": "Thinking",
            "type": "select",
            "currentValue": selected_effort,
            "options": thought_opts,
        })
    return options


def resolve_tab_room(
    host: str,
    cwd: str | None = None,
    *,
    tabs_dir: Path = SHADOW_TABS_DIR,
    rooms_dir: Path = SHADOW_ROOMS_DIR,
    config_path: Path = SHADOW_CONFIG_PATH,
    agent_id: str | None = None,
) -> str | None:
    """Resolve the allowed 8-hex room ID bound to this tab, never from prompts.

    1. Binding file state/shadow-tab/tabs/<PASEO_AGENT_ID>.json with {"host", "room_id"}.
    2. Fallback: `cwd` matching state/shadow-tab/rooms/<8-hex>.
    Every resolved ID must also appear in config/shadow-rooms.yaml.
    """
    allowed = allowed_shadow_rooms(config_path)
    if not allowed:
        return None
    aid = agent_id if agent_id is not None else os.environ.get("PASEO_AGENT_ID", "")
    if aid and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", aid):
        binding_path = tabs_dir / f"{aid}.json"
        try:
            data = json.loads(binding_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            bound_host = data.get("host")
            bound_room = data.get("room_id")
            if (
                bound_host == host
                and isinstance(bound_room, str)
                and ROOM_RE.fullmatch(bound_room)
                and bound_room in allowed
            ):
                return bound_room
    if cwd:
        try:
            cwd_path = Path(cwd).resolve()
            rooms_root = rooms_dir.resolve()
            if cwd_path.parent == rooms_root and ROOM_RE.fullmatch(cwd_path.name) and cwd_path.name in allowed:
                bpath = cwd_path / "binding.json"
                if bpath.is_file():
                    try:
                        bdata = json.loads(bpath.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        bdata = None
                    if isinstance(bdata, dict) and bdata.get("host") == host and bdata.get("room_id") == cwd_path.name:
                        if aid and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", aid):
                            tabs_dir.mkdir(parents=True, exist_ok=True)
                            tpath = tabs_dir / f"{aid}.json"
                            if not tpath.is_file():
                                tmp = tpath.with_suffix(".tmp")
                                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                                    json.dump(bdata, fh, ensure_ascii=False, indent=2)
                                    fh.write("\n")
                                os.replace(tmp, tpath)
                        return cwd_path.name
                return cwd_path.name
        except OSError:
            pass
    return None


class ShadowACP:
    """Testable zero-model ACP server for legacy fixed-room or shared model-group tabs."""

    def __init__(
        self,
        room_id: str | None = None,
        *,
        host: str = "mac",
        family: str | None = None,
        transport: Callable[..., dict[str, Any]] | None = None,
        emit: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
        poll_fast_s: float = POLL_FAST_S,
        poll_slow_s: float = POLL_SLOW_S,
        slow_after_s: float = SLOW_AFTER_S,
        max_wait_s: float = MAX_WAIT_S,
        nonce_fn: Callable[[], str] | None = None,
        tabs_dir: Path = SHADOW_TABS_DIR,
        rooms_dir: Path = SHADOW_ROOMS_DIR,
        agent_id: str | None = None,
        on_nonce_seen: Callable[[str, str], None] | None = None,
        local_catalog_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    ) -> None:
        if host not in HOSTS:
            raise ValueError(f"invalid host {host!r}: expected one of {HOSTS}")
        if family is not None and family not in FAMILIES:
            raise ValueError(f"invalid family {family!r}: expected one of {FAMILIES}")
        if room_id is not None and not ROOM_RE.fullmatch(room_id):
            raise ValueError(f"invalid room id {room_id!r}: expected 8 lowercase hex chars")
        if room_id is None and family is None:
            raise ValueError("either room_id or family must be provided")
        self.room_id = room_id
        self.host = host
        self.family = family
        self.transport = transport or _default_transport_for(host)
        self._emit = emit or (lambda _msg: None)
        self.clock = clock
        self._sleep_fn = sleep
        self.poll_fast_s = poll_fast_s
        self.poll_slow_s = poll_slow_s
        self.slow_after_s = slow_after_s
        self.max_wait_s = max_wait_s
        self._nonce_fn = nonce_fn or (lambda: secrets.token_hex(8))
        self._tabs_dir = tabs_dir
        self._rooms_dir = rooms_dir
        self._agent_id = agent_id
        self._on_nonce_seen = on_nonce_seen
        self._local_catalog_fn = local_catalog_fn if local_catalog_fn is not None else _load_local_catalog
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _get_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                sess = {
                    "room_id": self.room_id,
                    "cursor": "0",
                    "cancel": threading.Event(),
                    "models": [],
                    "current_model": None,
                    "current_effort": "default",
                }
                self._sessions[session_id] = sess
            return sess

    def _bind_room(self, sess: dict[str, Any], params: dict[str, Any]) -> str | None:
        if self.room_id is not None:
            sess["room_id"] = self.room_id
            return self.room_id
        cwd = params.get("cwd") if isinstance(params.get("cwd"), str) else None
        resolved = resolve_tab_room(
            self.host,
            cwd,
            tabs_dir=self._tabs_dir,
            rooms_dir=self._rooms_dir,
            agent_id=self._agent_id,
        )
        sess["room_id"] = resolved
        return resolved

    def _emit_text(self, session_id: str, text: str, *, role: str = "assistant") -> None:
        kind = "agent_message_chunk" if role == "assistant" else "user_message_chunk"
        self._emit({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": kind,
                    "content": {"type": "text", "text": text},
                },
            },
        })

    def _poll_interval(self, elapsed_s: float) -> float:
        return self.poll_slow_s if elapsed_s >= self.slow_after_s else self.poll_fast_s

    def _wait(self, cancel: threading.Event, seconds: float) -> bool:
        """Sleep up to `seconds`, returning True if cancelled."""
        if self._sleep_fn is not None:
            self._sleep_fn(seconds)
            return cancel.is_set()
        return cancel.wait(timeout=seconds)

    def _msg(self, text: str) -> str:
        return _for_host(text, self.host)

    def _catalog_rooms(self) -> list[str]:
        """Allowed rooms on this host that have a tab, newest first. Only their model list is read."""
        allowed, found = allowed_shadow_rooms(), []
        try:
            files = sorted(self._tabs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            files = []
        for p in files:
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            rid = rec.get("room_id") if isinstance(rec, dict) and rec.get("host") == self.host else None
            if isinstance(rid, str) and rid in allowed and rid not in found:
                found.append(rid)
        # The Mac's fixed rooms have no tab file, so without them its model list was always empty.
        found += [rid for rid in _config_rooms_on(self.host) if rid in allowed and rid not in found]
        return found[:2]

    def _fetch_catalog(self, sess: dict[str, Any], room_id: str) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
        """Read live model catalog for self.family without modifying the remote room.

        Returns (config_options, jsonrpc_error). On remote offline/failure, returns
        (None, {"code": -32001, "message": ...}) instead of an empty list.
        """
        assert self.family is not None
        try:
            res = self.transport("shadow_read", room_id, MODELS_AFTER, timeout=READ_TIMEOUT_S)
        except mesh.MeshUnreachable:
            return None, {"code": -32001, "message": self._msg(OFFLINE_CATALOG_MSG)}
        if not res.get("ok"):
            err = str(res.get("error") or "unknown error")
            return None, {"code": -32001, "message": _short_error(err, OFFLINE_CATALOG_MSG, self.host)}
        data = res.get("result") or {}
        all_models = data.get("models") if isinstance(data.get("models"), dict) else {}
        raw_family_models = all_models.get(self.family)
        if not isinstance(raw_family_models, list):
            raw_family_models = []
        local_catalog = self._local_catalog_fn(self.family) if self._local_catalog_fn else []
        family_models = _normalize_models(raw_family_models, family=self.family, local_catalog=local_catalog)
        current = data.get("current") if isinstance(data.get("current"), dict) else {}
        sess["models"] = family_models
        if current.get("family") == self.family and isinstance(current.get("model"), str):
            sess["current_model"] = current["model"]
            sess["current_effort"] = str(current.get("effort") or "default")
        elif family_models:
            sess["current_model"] = str(family_models[0].get("id") or "")
            sess["current_effort"] = "default"
        else:
            sess["current_model"] = None
            sess["current_effort"] = "default"
        options = _build_config_options(family_models, sess["current_model"], sess["current_effort"], family=self.family)
        return options, None

    def _sync_history(self, session_id: str, room_id: str, *, emit_messages: bool) -> None:
        sess = self._get_session(session_id)
        try:
            res = self.transport("shadow_read", room_id, "0", timeout=READ_TIMEOUT_S)
        except mesh.MeshUnreachable:
            if emit_messages:
                self._emit_text(session_id, self._msg(OFFLINE_SEND_MSG))
            return
        if not res.get("ok"):
            if emit_messages:
                err = str(res.get("error") or "unknown error")
                self._emit_text(session_id, _short_error(err, HISTORY_FAIL_MSG, self.host))
            return
        data = res.get("result") or {}
        if emit_messages:
            for msg in data.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                body = str(msg.get("text") or "").strip()
                if body:
                    role = "user" if msg.get("role") == "user" else "assistant"
                    self._emit_text(session_id, body, role=role)
        cursor = data.get("cursor")
        if isinstance(cursor, str) and cursor:
            sess["cursor"] = cursor
        elif isinstance(cursor, int) and cursor >= 0:
            sess["cursor"] = str(cursor)

    def handle_cancel(self, session_id: str) -> None:
        """Cancel ONLY the tab's local polling wait. Never contacts the Mac."""
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is not None:
            sess["cancel"].set()

    def handle_set_config_option(self, session_id: str, params: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Handle explicit user selection of model or thought_level in shared mode."""
        if self.family is None:
            return None, {"code": -32602, "message": REFUSED_MODE_MSG}
        sess = self._get_session(session_id)
        room_id = sess.get("room_id") or self._bind_room(sess, params)
        if not room_id:
            return None, {"code": -32602, "message": self._msg(UNBOUND_TAB_MSG)}

        config_id = params.get("configId")
        value = params.get("value")
        if config_id not in ("model", "thought_level") or not isinstance(value, str) or not value:
            return None, {"code": -32602, "message": REFUSED_CONFIG_MSG}

        models = sess.get("models") or []
        if config_id == "model":
            entry = next((m for m in models if isinstance(m, dict) and m.get("id") == value), None)
            if entry is None:
                return None, {"code": -32602, "message": f"model not available for {self.family}"}
            target_model = value
            raw_efforts = entry.get("thinking_options") or []
            allowed_efforts = ["default", *[e for e in raw_efforts if isinstance(e, str) and e in EFFORT_ORDER]]
            target_effort = sess.get("current_effort") if sess.get("current_effort") in allowed_efforts else "default"
        else:
            target_model = sess.get("current_model")
            if not isinstance(target_model, str) or not target_model:
                return None, {"code": -32602, "message": "no model selected"}
            entry = next((m for m in models if isinstance(m, dict) and m.get("id") == target_model), None)
            raw_efforts = entry.get("thinking_options") if isinstance(entry, dict) else None
            allowed_efforts = ["default", *[e for e in (raw_efforts if isinstance(raw_efforts, list) else ()) if isinstance(e, str) and e in EFFORT_ORDER]]
            if value not in allowed_efforts:
                return None, {"code": -32602, "message": f"effort {value!r} not offered for {target_model}"}
            target_effort = value

        try:
            res = self.transport(
                "shadow_set_model", room_id, self.family, target_model, target_effort,
                timeout=SET_MODEL_TIMEOUT_S,
            )
        except mesh.MeshUnreachable:
            return None, {"code": -32001, "message": self._msg(OFFLINE_SEND_MSG)}
        if not res.get("ok"):
            err = str(res.get("error") or "refused")
            return None, {"code": -32602, "message": _short_error(err, SEND_REFUSED_MSG, self.host)}

        sess["current_model"] = target_model
        sess["current_effort"] = target_effort
        return {"configOptions": _build_config_options(models, target_model, target_effort, family=self.family)}, None

    def handle_prompt(self, session_id: str, params: dict[str, Any]) -> dict[str, Any]:
        sess = self._get_session(session_id)
        cancel: threading.Event = sess["cancel"]
        cancel.clear()

        room_id = sess.get("room_id") or self._bind_room(sess, params)
        if not room_id:
            self._emit_text(session_id, self._msg(UNBOUND_TAB_MSG))
            return {"stopReason": "end_turn"}

        text, has_media = _extract_prompt_text(params.get("prompt"))
        if has_media:
            self._emit_text(session_id, MEDIA_REFUSED_MSG)
            return {"stopReason": "end_turn"}
        if not text:
            return {"stopReason": "end_turn"}

        if len(text) > MAX_TEXT_CHARS:
            self._emit_text(session_id, TOO_LONG_MSG)
            return {"stopReason": "end_turn"}

        nonce = self._nonce_fn()
        payload_hex = encode_payload(text, nonce)
        if len(payload_hex) > MAX_PAYLOAD_HEX:
            self._emit_text(session_id, TOO_LONG_MSG)
            return {"stopReason": "end_turn"}

        # Send EXACTLY ONCE. Never retry shadow_send.
        try:
            send_res = self.transport("shadow_send", room_id, payload_hex, timeout=SEND_TIMEOUT_S)
        except mesh.MeshConnectFailed:
            # Never connected: definitely not delivered.
            self._emit_text(session_id, self._msg(OFFLINE_SEND_MSG))
            return {"stopReason": "end_turn"}
        except mesh.MeshUnreachable:
            # Timed out or garbled reply after connecting: may have arrived.
            # Warn the user, NEVER resend, and keep polling for the nonce.
            self._emit_text(session_id, self._msg(AMBIGUOUS_SEND_MSG))
        else:
            if not send_res.get("ok"):
                err = str(send_res.get("error") or "refused")
                self._emit_text(session_id, _short_error(err, SEND_REFUSED_MSG, self.host))
                return {"stopReason": "end_turn"}

        start = self.clock()
        seen_nonce = False
        idle_after_nonce = 0
        read_drop_notified = False
        perm_notified = False
        cursor = str(sess.get("cursor") or "0")

        while True:
            if cancel.is_set():
                self._emit_text(session_id, self._msg(CANCEL_MSG))
                return {"stopReason": "cancelled"}

            elapsed = self.clock() - start
            if elapsed >= self.max_wait_s:
                self._emit_text(session_id, self._msg(STILL_WORKING_MSG))
                return {"stopReason": "end_turn"}

            try:
                res = self.transport("shadow_read", room_id, cursor, timeout=READ_TIMEOUT_S)
            except mesh.MeshUnreachable:
                if not read_drop_notified:
                    self._emit_text(session_id, self._msg(READ_RETRY_MSG))
                    read_drop_notified = True
                if self._wait(cancel, self._poll_interval(elapsed)):
                    self._emit_text(session_id, self._msg(CANCEL_MSG))
                    return {"stopReason": "cancelled"}
                continue

            if not res.get("ok"):
                if not read_drop_notified:
                    self._emit_text(session_id, self._msg(READ_RETRY_MSG))
                    read_drop_notified = True
                if self._wait(cancel, self._poll_interval(elapsed)):
                    self._emit_text(session_id, self._msg(CANCEL_MSG))
                    return {"stopReason": "cancelled"}
                continue

            read_drop_notified = False
            data = res.get("result") or {}
            messages = data.get("messages") or []
            got_new_text = False
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                if not seen_nonce and _message_has_nonce(msg, nonce):
                    seen_nonce = True
                    if self._on_nonce_seen is not None:
                        try:
                            self._on_nonce_seen(room_id, nonce)
                        except Exception:
                            pass
                if msg.get("role") == "assistant" and seen_nonce:
                    body = str(msg.get("text") or "").strip()
                    if body:
                        self._emit_text(session_id, body, role="assistant")
                        got_new_text = True

            new_cursor = data.get("cursor")
            if isinstance(new_cursor, str) and new_cursor:
                cursor = new_cursor
            elif isinstance(new_cursor, int) and new_cursor >= 0:
                cursor = str(new_cursor)
            sess["cursor"] = cursor

            waiting_perm = bool(data.get("waiting_permission"))
            if waiting_perm and not perm_notified:
                self._emit_text(session_id, self._msg(PERMISSION_WAIT_MSG))
                perm_notified = True
            elif not waiting_perm:
                perm_notified = False

            running = bool(data.get("running"))
            # Stop ONLY after our own message (nonce) has been seen AND two consecutive reads say not running with no new text.
            if seen_nonce and not running and not got_new_text:
                idle_after_nonce += 1
            else:
                idle_after_nonce = 0
            if seen_nonce and idle_after_nonce >= 2:
                return {"stopReason": "end_turn"}

            if self._wait(cancel, self._poll_interval(self.clock() - start)):
                self._emit_text(session_id, self._msg(CANCEL_MSG))
                return {"stopReason": "cancelled"}

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        mid = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": True},
                    "agentInfo": {"name": "shadow-acp", "version": "0.2"},
                },
            }
        if method == "session/set_mode":
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": REFUSED_MODE_MSG},
            }
        if method == "session/set_config_option":
            sid = str(params.get("sessionId") or "")
            result, err = self.handle_set_config_option(sid, params)
            if err is not None:
                return {"jsonrpc": "2.0", "id": mid, "error": err}
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if method == "session/new":
            prefix = self.room_id or f"{self.host}-{self.family}"
            sid = f"shadow-{prefix}-{secrets.token_hex(4)}"
            sess = self._get_session(sid)
            room_id = self._bind_room(sess, params)
            result: dict[str, Any] = {"sessionId": sid}
            if self.family is not None:
                if room_id:
                    options, err = self._fetch_catalog(sess, room_id)
                    if err is not None:
                        return {"jsonrpc": "2.0", "id": mid, "error": err}
                    result["configOptions"] = options or _unavailable_options(self.host)
                else:
                    # Unbound session/new: Paseo asks which models this group has (fetchCatalog, a cwd that is
                    # no room). Return a readable unavailable label when the host does not answer or gives an
                    # empty list, never an empty configOptions that Paseo renders as "Default".
                    options = None
                    for rid in self._catalog_rooms():
                        options, _ = self._fetch_catalog(sess, rid)
                        if options:
                            break
                    result["configOptions"] = options or _unavailable_options(self.host)
            # Reply with sessionId FIRST so the client can match the history updates that follow.
            self._emit({"jsonrpc": "2.0", "id": mid, "result": result})
            if room_id:
                self._sync_history(sid, room_id, emit_messages=True)
            return None
        if method == "session/load":
            sid = str(params.get("sessionId") or f"shadow-{self.room_id or self.family}")
            sess = self._get_session(sid)
            room_id = self._bind_room(sess, params)
            result = {"sessionId": sid}
            if self.family is not None:
                if not room_id:
                    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": self._msg(UNBOUND_TAB_MSG)}}
                options, err = self._fetch_catalog(sess, room_id)
                if err is not None:
                    return {"jsonrpc": "2.0", "id": mid, "error": err}
                result["configOptions"] = options or _unavailable_options(self.host)
            # Paseo already keeps the tab's own history on load; sync cursor silently without duplicating.
            if room_id:
                self._sync_history(sid, room_id, emit_messages=False)
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if method == "session/cancel":
            sid = str(params.get("sessionId") or "")
            self.handle_cancel(sid)
            return None
        if method == "session/prompt":
            sid = str(params.get("sessionId") or f"shadow-{self.room_id or self.family}")
            result = self.handle_prompt(sid, params)
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if mid is not None:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": f"method not supported: {method}"},
            }
        return None


def serve(*, room_id: str | None = None, host: str = "mac", family: str | None = None) -> int:
    write_lock = threading.Lock()

    def emit(obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    server = ShadowACP(room_id, host=host, family=family, emit=emit)
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        method = msg.get("method")
        if method == "session/prompt":
            def _run(m: dict[str, Any] = msg) -> None:
                reply = server.handle_message(m)
                if reply is not None:
                    emit(reply)
            threading.Thread(target=_run, daemon=True).start()
        else:
            reply = server.handle_message(msg)
            if reply is not None:
                emit(reply)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-model ACP server for a Contabo shadow tab")
    parser.add_argument("--room", help="Legacy pinned 8-hex Mac room ID")
    parser.add_argument("--host", default="mac", choices=HOSTS, help="Remote host for shared model-group connector")
    parser.add_argument("--family", choices=FAMILIES, help="Provider family for shared model-group connector")
    args = parser.parse_args(argv)
    if args.room:
        if args.family:
            print("shadow-acp: use either --room or --host/--family, not both", file=sys.stderr)
            return 2
        if not ROOM_RE.fullmatch(args.room):
            print(f"shadow-acp: invalid --room {args.room!r}", file=sys.stderr)
            return 2
        return serve(room_id=args.room, host=args.host)
    if not args.family:
        print("shadow-acp: either --room or --family is required", file=sys.stderr)
        return 2
    return serve(host=args.host, family=args.family)


if __name__ == "__main__":
    sys.exit(main())
