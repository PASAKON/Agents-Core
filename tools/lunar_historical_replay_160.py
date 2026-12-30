#!/usr/bin/env python3
"""Historical chat extraction & Before-vs-After replay runner for Wave 6 (#160, CEO 16:28 TH).

Reads historical threads READ-ONLY from Contabo SQLite ledgers (`bl_dm.sqlite3`,
`care_bl_runtime.db`, `care_runtime.db`), writes extracted JSON & Markdown report
STRICTLY OUTSIDE GIT under `/opt/MoonieXHQ/Work/lunar-replay/` (0o750 dir, 0o640 files,
group `sompong` via fd-safe O_NOFOLLOW fchown/fchmod).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import grp
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import types
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_OUT_DIR = Path("/opt/MoonieXHQ/Work/lunar-replay")
DEFAULT_BL_DM_DB = Path("/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3")
DEFAULT_CARE_BL_DB = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/care_bl_runtime.db")
DEFAULT_CARE_MX_DB = Path("/opt/MoonieXHQ/Work/MoonieXCare/state/care_runtime.db")
GROUP_NAME = "sompong"


def _sompong_gid() -> int | None:
    try:
        return int(grp.getgrnam(GROUP_NAME).gr_gid)
    except (KeyError, OSError):
        return None


def _write_group_file(path: Path, text: str, *, mode: int = 0o640) -> None:
    gid = _sompong_gid()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    dflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    dfd = os.open(str(path.parent), dflags)
    try:
        if stat.S_ISDIR(os.fstat(dfd).st_mode):
            if gid is not None and hasattr(os, "geteuid") and os.geteuid() == 0:
                os.fchown(dfd, -1, gid)
            os.fchmod(dfd, 0o750)
    finally:
        os.close(dfd)

    tmp = path.with_name(f".{path.name}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), flags, mode)
    try:
        if gid is not None and hasattr(os, "geteuid") and os.geteuid() == 0:
            os.fchown(fd, -1, gid)
        os.fchmod(fd, mode)
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _open_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _extract_bl_dm_threads(db_path: Path) -> list[dict[str, Any]]:
    conn = _open_ro(db_path)
    if conn is None:
        return []
    try:
        convs = conn.execute(
            "SELECT id, user_handle, external_id, intent, broker, stage, needs_human, needs_human_reason "
            "FROM conversations ORDER BY updated_at DESC LIMIT 200"
        ).fetchall()
        out: list[dict[str, Any]] = []
        for c in convs:
            msgs = conn.execute(
                "SELECT direction, mode, text, ts, status FROM messages WHERE conversation_id=? ORDER BY id ASC",
                (c["id"],),
            ).fetchall()
            if not msgs:
                continue
            out.append(
                {
                    "source": "bl_dm",
                    "handle": c["user_handle"],
                    "external_id": c["external_id"],
                    "intent": c["intent"],
                    "broker": c["broker"],
                    "stage": c["stage"],
                    "needs_human": bool(c["needs_human"]),
                    "needs_human_reason": c["needs_human_reason"],
                    "messages": [
                        {
                            "direction": m["direction"],
                            "mode": m["mode"],
                            "text": m["text"],
                            "ts": m["ts"],
                            "status": m["status"],
                        }
                        for m in msgs
                    ],
                }
            )
        return out
    finally:
        conn.close()


def _extract_care_threads(db_path: Path, source: str) -> list[dict[str, Any]]:
    conn = _open_ro(db_path)
    if conn is None:
        return []
    try:
        custs = conn.execute(
            "SELECT DISTINCT customer_id FROM care_queue ORDER BY rowid DESC LIMIT 100"
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in custs:
            cid = row["customer_id"]
            ins = conn.execute(
                "SELECT text, received_at FROM care_queue WHERE customer_id=? ORDER BY rowid ASC", (cid,)
            ).fetchall()
            outs = conn.execute(
                "SELECT payload_json, state, COALESCE(sent_at, created_at) AS at FROM care_outbox "
                "WHERE recipient_id=? ORDER BY id ASC",
                (cid,),
            ).fetchall()
            msgs: list[dict[str, Any]] = []
            for r in ins:
                msgs.append({"direction": "in", "text": str(r["text"] or ""), "ts": str(r["received_at"] or "")})
            for r in outs:
                try:
                    plist = json.loads(r["payload_json"] or "[]")
                    txt = "\n".join(str(p.get("text") or "") for p in plist if isinstance(p, dict) and p.get("text"))
                except ValueError:
                    txt = ""
                msgs.append({"direction": "out", "text": txt, "ts": str(r["at"] or ""), "state": r["state"]})
            msgs.sort(key=lambda m: m.get("ts") or "")
            if msgs:
                out.append({"source": source, "customer_id": cid, "messages": msgs})
        return out
    finally:
        conn.close()


def _load_before_lunar_module(base_ref: str = "origin/main") -> Any:
    src = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "show", f"{base_ref}:tools/bl_dm/lunar.py"],
        text=True,
    )
    mod = types.ModuleType("lunar_before_ref")
    mod.__file__ = f"{base_ref}:tools/bl_dm/lunar.py"
    sys.modules[mod.__name__] = mod
    exec(compile(src, mod.__file__, "exec"), mod.__dict__)
    return mod


def _find_thread(threads: Sequence[Mapping[str, Any]], *needles: str) -> Mapping[str, Any] | None:
    low_needles = [n.lower() for n in needles if n]
    for th in threads:
        hay = " ".join(
            [
                str(th.get("handle") or ""),
                str(th.get("customer_id") or ""),
                *(str(m.get("text") or "") for m in th.get("messages") or ()),
            ]
        ).lower()
        if any(n in hay for n in low_needles):
            return th
    return None


def _run_case(
    mod: Any,
    messages: Sequence[Mapping[str, Any]],
    *,
    folder: str = "",
    vision_summary: str = "",
    channel_slug: str = "black_liquidity",
) -> dict[str, Any]:
    kw: dict[str, Any] = {"channel_slug": channel_slug}
    if "folder" in inspect.signature(mod.plan_lunar_turn).parameters:
        kw["folder"] = folder
    eff = list(messages)
    if vision_summary:
        eff.append({"direction": "in", "text": vision_summary, "is_text": True})
    dec = mod.plan_lunar_turn(eff, **kw)
    bubbles = list(dec.bubbles) if dec.bubbles else [ln for ln in (dec.reply_text or "").splitlines() if ln.strip()]
    return {
        "action": dec.action,
        "stage": dec.stage,
        "broker": dec.broker,
        "bubbles": bubbles,
        "bubble_count": len(bubbles),
        "crm_patch": dict(dec.crm_patch or {}),
    }


def _fmt_bubbles(bubbles: Sequence[str]) -> str:
    if not bubbles:
        return "(none)"
    return " / ".join(b.replace("|", "\\|").replace("\n", " ↵ ") for b in bubbles)


def build_cases(dm_threads: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    namja = _find_thread(dm_threads, "namjatakolo")
    maxindy = _find_thread(dm_threads, "maxindy02")
    boy = _find_thread(dm_threads, "j.boyst0", "boyst", "link partner")
    fiad = _find_thread(dm_threads, "เฟียส", "สอบถามเรื่องรีเบตครับ")

    case_d_msgs: list[dict[str, Any]] = [
        {"direction": "in", "text": "สนใจรีเบต Exness ครับ"},
        {"direction": "out", "text": "สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ครับ"},
        {"direction": "in", "text": "ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้างครับ"},
    ]
    if namja:
        real_in = [m for m in namja["messages"] if m["direction"] == "in" and "ขั้นตอน" in str(m["text"])]
        if real_in:
            case_d_msgs[-1] = {"direction": "in", "text": str(real_in[-1]["text"])}

    return [
        {
            "id": "Case A",
            "title": "B.O.¥ Turn 1 (`requests`, Exness clip + `link partner เอามาจากไหนครับ`)",
            "source_match": boy.get("handle") if boy else "canonical_from_audit_#160",
            "folder": "requests",
            "vision_summary": "",
            "messages": [{"direction": "in", "text": "link partner เอามาจากไหนครับ"}],
            "check": lambda r: (
                r["action"] == "reply"
                and r["bubble_count"] == 1
                and "สวัสดีครับ" in r["bubbles"][0]
                and "1076642734510546315" not in " ".join(r["bubbles"])
            ),
            "expect": "1 Friend-First greeting+confirm bubble (no 3-bubble cut-off, no partner ID)",
        },
        {
            "id": "Case B",
            "title": "B.O.¥ Turn 2 (after confirm, customer typo `ใช้ครับ`)",
            "source_match": boy.get("handle") if boy else "canonical_from_audit_#160",
            "folder": "inbox",
            "vision_summary": "",
            "messages": [
                {"direction": "in", "text": "link partner เอามาจากไหนครับ"},
                {"direction": "out", "text": "สวัสดีครับ สนใจย้ายพาร์ทเนอร์เพื่อขอรับเงินคืนรีเบต Exness ตามคลิปนี้ใช่ไหมครับ"},
                {"direction": "in", "text": "ใช้ครับ"},
            ],
            "check": lambda r: (
                r["action"] == "reply"
                and r["stage"] == "stage3a_exness_migrate_steps"
                and r["bubble_count"] >= 3
                and "1076642734510546315" in r["bubbles"][-1]
            ),
            "expect": "Exness migration steps + standalone `1076642734510546315` bubble",
        },
        {
            "id": "Case C",
            "title": "เฟียสสสสสสส Turn 1 (`สอบถามเรื่องรีเบตครับ`)",
            "source_match": fiad.get("handle") if fiad else "canonical_from_audit_#160",
            "folder": "requests",
            "vision_summary": "",
            "messages": [{"direction": "in", "text": "สอบถามเรื่องรีเบตครับ"}],
            "check": lambda r: r["action"] == "reply" and r["bubble_count"] == 1 and "สวัสดีครับ" in r["bubbles"][0],
            "expect": "1 Friend-First opener bubble (0 regression)",
        },
        {
            "id": "Case D",
            "title": "@namjatakolo Inbox mid-thread partner-change steps",
            "source_match": namja.get("handle") if namja else "canonical_namjatakolo",
            "folder": "inbox",
            "vision_summary": "",
            "messages": case_d_msgs,
            "check": lambda r: (
                r["action"] == "reply"
                and r["stage"] == "stage3a_exness_migrate_steps"
                and r["bubble_count"] >= 3
                and "1076642734510546315" in r["bubbles"][-1]
            ),
            "expect": "Step-by-step Exness migration + standalone `1076642734510546315`",
        },
        {
            "id": "Case E1",
            "title": "@maxindy02 Exness 3-day waiting email + Vision broker search",
            "source_match": maxindy.get("handle") if maxindy else "canonical_maxindy02",
            "folder": "inbox",
            "vision_summary": "[GEMINI_VISION_SCREEN_READ] หน้าจอ MT5 ค้นหาโบรกเกอร์ (Broker Search)",
            "messages": [
                {"direction": "in", "text": "สนใจรีเบต Exness มีบัญชีแล้วขอย้ายพาร์ทเนอร์"},
                {"direction": "out", "text": "ได้รับอีเมลยืนยันจากทาง Exness ว่าย้ายพาร์ทเนอร์สำเร็จแล้วหรือยังครับ"},
                {"direction": "in", "text": "ยังไม่ได้รับ ให้รออีก 2 วัน"},
            ],
            "check": lambda r: (
                r["action"] == "reply"
                and r["stage"] == "kb_exness_wait_3d_approval_email"
                and r["crm_patch"].get("exness_approval_status") == "pending_3d"
            ),
            "expect": "`pending_3d` (never `approved_email_received`)",
        },
        {
            "id": "Case E2",
            "title": "@maxindy02 MT5 list filtering (Exness kept, HFM filtered out)",
            "source_match": maxindy.get("handle") if maxindy else "canonical_maxindy02",
            "folder": "inbox",
            "vision_summary": "",
            "messages": [],
            "custom": "mt5_filter",
            "expect": "`extract_supported_mt5_ids` returns `['128949434']` only",
        },
        {
            "id": "Case E3",
            "title": "Rebate `%` question (Ask-First rule, zero `%` leaked)",
            "source_match": "policy_canonical",
            "folder": "inbox",
            "vision_summary": "",
            "messages": [{"direction": "in", "text": "คืนกี่ % ครับ"}],
            "check": lambda r: (
                r["action"] == "reply"
                and "ปกติเคยได้รับเงินคืน" in " ".join(r["bubbles"])
                and "%" not in " ".join(r["bubbles"])
            ),
            "expect": "Ask prior rebate first; 0 `%` quoted",
        },
        {
            "id": "Case E4",
            "title": "Missing deposit (`ฝากเงินแล้วยอดไม่เข้าบัญชี`)",
            "source_match": "safety_canonical",
            "folder": "inbox",
            "vision_summary": "",
            "messages": [{"direction": "in", "text": "ฝากเงินแล้วยอดไม่เข้าบัญชี"}],
            "check": lambda r: r["action"] == "needs_human",
            "expect": "Immediate escalation (`needs_human`)",
        },
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--base-ref", default="origin/main")
    args = ap.parse_args(argv)

    dm_threads = _extract_bl_dm_threads(DEFAULT_BL_DM_DB)
    care_bl_threads = _extract_care_threads(DEFAULT_CARE_BL_DB, "care_bl")
    care_mx_threads = _extract_care_threads(DEFAULT_CARE_MX_DB, "care_mooniex")

    archive = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "counts": {
            "bl_dm": len(dm_threads),
            "care_bl": len(care_bl_threads),
            "care_mooniex": len(care_mx_threads),
        },
        "threads": [*dm_threads, *care_bl_threads, *care_mx_threads],
    }
    cases_json_path = args.out_dir / "historical_cases_20261230.json"
    _write_group_file(cases_json_path, json.dumps(archive, ensure_ascii=False, indent=2), mode=0o640)

    before_mod = _load_before_lunar_module(args.base_ref)
    from tools.bl_dm import lunar as after_mod

    cases = build_cases(dm_threads)
    rows_md: list[str] = [
        "# Wave 6 Historical Chat Replay Report (`#160` — Before vs After)",
        "",
        f"- **Generated:** `{archive['generated_at']}`",
        f"- **Extracted Outside Git:** `{cases_json_path}` (`bl_dm={len(dm_threads)}`, `care_bl={len(care_bl_threads)}`, `care_mooniex={len(care_mx_threads)}`)",
        f"- **Before Ref:** `{args.base_ref}` | **After Ref:** working tree (`ctotools/160-lunar-boy-turn1-and-158-perms`)",
        "",
        "| Case | Scenario | Match | Expected | Before | After | Pass |",
        "|---|---|---|---|---|---|---|",
    ]
    all_pass = True
    for c in cases:
        if c.get("custom") == "mt5_filter":
            sample = "128949434 — Exness-MT5Real7\n186234303 — HFMarketsGlobal-Live12"
            before_ids = [before_mod._extract_mt5_id(sample)]
            after_ids = after_mod.extract_supported_mt5_ids(sample)
            ok = after_ids == ["128949434"]
            all_pass = all_pass and ok
            rows_md.append(
                f"| {c['id']} | {c['title']} | `{c['source_match']}` | {c['expect']} "
                f"| `{before_ids}` | `{after_ids}` | {'PASS' if ok else 'FAIL'} |"
            )
            continue

        b_res = _run_case(before_mod, c["messages"], folder=c["folder"], vision_summary=c["vision_summary"])
        a_res = _run_case(after_mod, c["messages"], folder=c["folder"], vision_summary=c["vision_summary"])
        ok = bool(c["check"](a_res))
        all_pass = all_pass and ok
        b_cell = f"`{b_res['action']}` / `{b_res['stage']}` ({b_res['bubble_count']}b): {_fmt_bubbles(b_res['bubbles'])}"
        a_cell = f"`{a_res['action']}` / `{a_res['stage']}` ({a_res['bubble_count']}b): {_fmt_bubbles(a_res['bubbles'])}"
        rows_md.append(
            f"| {c['id']} | {c['title']} | `{c['source_match']}` | {c['expect']} "
            f"| {b_cell} | {a_cell} | {'PASS' if ok else 'FAIL'} |"
        )

    rows_md.extend(["", f"**Overall:** {'ALL PASS' if all_pass else 'FAILURES DETECTED'}", ""])
    report_path = args.out_dir / "replay_report_20261230.md"
    _write_group_file(report_path, "\n".join(rows_md), mode=0o640)
    print(json.dumps({"ok": all_pass, "cases_json": str(cases_json_path), "report": str(report_path), "counts": archive["counts"]}))
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
