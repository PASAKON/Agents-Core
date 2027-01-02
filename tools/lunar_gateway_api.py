#!/usr/bin/env python3
"""CTO Bounded LuNar Tool Gateway API (`127.0.0.1:18790` on Contabo).

Enforces the hard security & HQ project-isolation boundary between:
  - `Projects/MoonieX/LunarAgent` (`agno` Chat Administrator + `APScheduler` + `SqliteDb`), and
  - `Agents/Core` (CTO's broker credentials, Winbox CDP/Computer-Use runners, org `SKILL.md`, and COS bridge).

Hard Security Invariants:
  1. Loopback-only binding (`127.0.0.1` by default; refuses `0.0.0.0` unless explicitly overridden in test).
  2. Constant-time `X-Lunar-Gateway-Key` authentication on every `/internal/lunar/*` route (except `/health`).
  3. ZERO shell execution, ZERO raw secret retrieval, and ZERO broker payout/write endpoints.
  4. Hard redaction at the API seam: `verify-exness` and `verify-xm` strip 100% of IB Reward, Partner
     Commission, `%` share, partner balances, and other clients' records before returning JSON to LuNar.
  5. Controlled Skill Updates (`Stage -> COO Review`): LuNar can only stage `SKILL.md` proposals into SQLite
     and notify `COS AGY + COS Claude`; live `SKILL.md` files are never overwritten directly by LuNar.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import functools
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import traceback
import threading
import time
from typing import Any, Callable, Mapping
import urllib.error
from urllib.parse import parse_qs, urlencode, urlparse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.care.browser_sender import PinnedMultiTabLineOaSession  # noqa: E402
from lib.care.channels import CARE_CHANNELS, CareChannelProfile, get_channel_profile  # noqa: E402
from lib.care.outbound_facts import OutboundFactsBlockedError, evaluate_outbound_facts  # noqa: E402
from lib.care.outbox import make_idempotency_key  # noqa: E402
from lib.channel_video_catalog import (  # noqa: E402
    ChannelVideoCatalogStore,
    sync_channel_videos,
)
from lib.crm.central_crm import CentralCrmStore  # noqa: E402
from tools.care_tab_lock import TabBusy  # noqa: E402
from tools import care_inbox, care_outbox, care_runner  # noqa: E402
from tools.bl_dm.ledger import DMLedger  # noqa: E402
from tools.bl_line_oa.engine import validate_bl_line_oa_bubbles  # noqa: E402

_WINBOX_9285_SINGLE_WRITER_LOCK = threading.Lock()
_CONTABO_9282_SINGLE_WRITER_LOCK = threading.Lock()
# Reading takes ~75 s and writing ~25 s on a slow page: at 170 s no time was left to reply (live run 2026-12-23).
BL_COMMENTS_BUDGET_S = 165  # 2m 45s; limits :9282 hold time behind DM defense
BL_DM_STATE_DIR_CONTABO = Path("/opt/MoonieXHQ/Work/bl-dm/state")

WORK_LUNAR_ROOT = Path("/opt/MoonieXHQ/Work/LunarAgent")
DEFAULT_GATEWAY_KEY_FILE = WORK_LUNAR_ROOT / "gateway.key"
DEFAULT_PROPOSALS_DB = WORK_LUNAR_ROOT / "state" / "skill_proposals.sqlite3"
# LUNAR_COO_BOX=coo sends every alert to the COS mailbox on this host instead of an AGY room.
DEFAULT_COS_AGY_BOX = os.environ.get("LUNAR_COS_BOX") or os.environ.get("LUNAR_COO_BOX") or "coo"
DEFAULT_COO_AGY_BOX = DEFAULT_COS_AGY_BOX
CLAUDEFLOW_DIR_CONTABO = Path("/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow")

ALLOWED_SKILLS: tuple[str, ...] = (
    "COS_Standard_LunarChatClosing",
    "COO_Standard_LunarChatClosing",
    "CARE_Rules_MoonieX",
    "CXO_Knowledge_ChannelPartnerLinks",
    "ALL_Rules_HumanVoice",
)
# Old name of a skill, still served by name but left out of the list: LuNar loads every listed skill into its prompt.
SKILL_ALIASES: frozenset[str] = frozenset({"COO_Standard_LunarChatClosing"})
ALLOWED_SWEEP_TARGETS: frozenset[str] = frozenset(
    {
        "care_mooniex",
        "care_black_liquidity",
        "bl_tiktok_dm_defense",
        "bl_tiktok_dm_followup",
        "bl_tiktok_dm_offense",
        "bl_comments",
    }
)
_ACCOUNT_ID_RE = re.compile(r"^\d{5,14}$")

PROPOSALS_SCHEMA = """
CREATE TABLE IF NOT EXISTS lunar_skill_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_name TEXT NOT NULL,
    channel TEXT NOT NULL,
    customer_question TEXT NOT NULL,
    proposed_rule TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending_coo_review'
        CHECK(status IN ('pending_coo_review', 'approved', 'rejected')),
    reviewer TEXT,
    review_note TEXT,
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_lunar_skill_proposals_status
    ON lunar_skill_proposals(status, created_at DESC);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def load_or_create_gateway_key(key_file: Path = DEFAULT_GATEWAY_KEY_FILE) -> str:
    env_key = (os.environ.get("LUNAR_GATEWAY_API_KEY") or "").strip()
    if env_key:
        return env_key
    key_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(key_file.parent, 0o700)
    except OSError:
        pass
    if key_file.is_file():
        val = key_file.read_text(encoding="utf-8").strip()
        if len(val) >= 24:
            return val
    generated = "lgw_" + secrets.token_urlsafe(32)
    fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (generated + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    return generated


def open_proposals_db(db_path: Path = DEFAULT_PROPOSALS_DB) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    if db_path.is_file():
        try:
            os.chmod(db_path, 0o600)
        except OSError:
            pass
    conn.executescript(PROPOSALS_SCHEMA)
    conn.commit()
    return conn


def sanitize_exness_verification(
    account_id: str,
    raw_accounts: list[dict[str, Any]],
    raw_autorebate_clients: list[dict[str, Any]] | None = None,
    raw_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Strip 100% of IB Reward, Partner Commission, `%`, and other clients' rows before returning to LuNar."""
    acct_norm = account_id.strip()
    match = next(
        (a for a in (raw_accounts or []) if str(a.get("client_account") or "").strip() == acct_norm),
        None,
    )
    ar_match = next(
        (c for c in (raw_autorebate_clients or []) if str(c.get("client_account") or "").strip() == acct_norm),
        None,
    )
    dest_acct = ""
    rebate_group_active: bool | None = None
    if isinstance(ar_match, dict):
        dest_acct = str(ar_match.get("destination_client_account") or "").strip()
        if "group_id" in ar_match or "rebate_group" in ar_match:
            rebate_group_active = bool(ar_match.get("group_id") or ar_match.get("rebate_group"))

    safe_history: list[dict[str, Any]] = []
    for h in (raw_history or [])[:10]:
        if not isinstance(h, dict):
            continue
        h_acct = str(h.get("client_account") or "").strip()
        if h_acct != acct_norm:
            continue
        safe_history.append(
            {
                "date": str(h.get("processed_at") or h.get("period_end_date") or h.get("date") or "")[:10],
                "lots": str(h.get("volume_lots") or h.get("lots") or ""),
                "destination_account": str(h.get("destination_client_account") or dest_acct or ""),
                "status": str(h.get("status") or "").upper(),
            }
        )

    if not match and not ar_match:
        return {
            "ok": True,
            "broker": "exness",
            "found": False,
            "account_id": acct_norm,
        }

    base_obj = match or ar_match or {}
    return {
        "ok": True,
        "broker": "exness",
        "found": True,
        "account_id": acct_norm,
        "account_type": str(base_obj.get("client_account_type") or base_obj.get("account_type") or ""),
        "platform": str(base_obj.get("platform") or ""),
        "created_at": str(base_obj.get("client_account_created") or "")[:10],
        "destination_account": dest_acct or acct_norm,
        "rebate_group_bound": rebate_group_active,
        "recent_rebate_statuses": safe_history,
    }


def _default_exness_lookup(account_id: str) -> dict[str, Any]:
    """Run read-only Exness Partner REST lookup using ClaudeFlow `.env` strictly inside Gateway memory."""
    if not CLAUDEFLOW_DIR_CONTABO.is_dir():
        return {"ok": False, "error": "exness_env_unavailable_on_this_host"}
    node_script = """
require("dotenv").config({ quiet: true });
const acct = process.argv[1];
(async () => {
  const authRes = await fetch("https://my.exnessaffiliates.com/api/auth/", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({login: process.env.EXNESS_PARTNER_EMAIL, password: process.env.EXNESS_PARTNER_PASSWORD})
  });
  if (!authRes.ok) {
    console.log(JSON.stringify({error: "auth_http_" + authRes.status}));
    return;
  }
  const { token } = await authRes.json();
  const hdrs = { Authorization: "JWT " + token };
  const [accRes, arRes, histRes] = await Promise.all([
    fetch("https://my.exnessaffiliates.com/api/reports/clients/accounts/?client_account=" + encodeURIComponent(acct) + "&limit=10", { headers: hdrs }),
    fetch("https://my.exnessaffiliates.com/api/v2/autorebates/clients/?client_account=" + encodeURIComponent(acct) + "&limit=10", { headers: hdrs }),
    fetch("https://my.exnessaffiliates.com/api/v2/autorebates/approvals/history/?client_account=" + encodeURIComponent(acct) + "&limit=10", { headers: hdrs })
  ]);
  const accJson = accRes.ok ? await accRes.json() : {};
  const arJson = arRes.ok ? await arRes.json() : {};
  const histJson = histRes.ok ? await histRes.json() : {};
  process.stdout.write(JSON.stringify({
    accounts: accJson.data || accJson.results || [],
    ar_clients: arJson.data || arJson.results || [],
    history: histJson.data || histJson.results || []
  }));
})();
"""
    node_bin = "/opt/node-v22/bin/node" if os.path.isfile("/opt/node-v22/bin/node") else "node"
    proc = subprocess.run(
        [node_bin, "-e", node_script, account_id],
        cwd=str(CLAUDEFLOW_DIR_CONTABO),
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return {"ok": False, "error": "exness_lookup_failed"}
    raw = json.loads(proc.stdout.strip())
    if raw.get("error"):
        return {"ok": False, "error": str(raw["error"])}
    return sanitize_exness_verification(
        account_id,
        raw.get("accounts") or [],
        raw.get("ar_clients") or [],
        raw.get("history") or [],
    )


def sanitize_xm_api_lookup(account_id: str, raw_accounts: list[dict[str, Any]]) -> dict[str, Any]:
    """Strip 100% of commission, IB reward, `%`, and other traders' rows from XM Partner API responses."""
    acct_norm = str(account_id).strip()
    matches = [
        r
        for r in (raw_accounts or [])
        if isinstance(r, dict)
        and str(r.get("traderId") or r.get("loginId") or r.get("account_id") or "").strip() == acct_norm
    ]
    if not matches:
        return {
            "ok": True,
            "broker": "xm",
            "found": False,
            "account_id": acct_norm,
            "account_type": "",
            "campaign": "",
            "rebate_plan": "",
            "valid_status": "",
            "source": "xm_partner_api_tier1",
        }
    row = matches[0]
    raw_atype = row.get("account_type") if row.get("account_type") is not None else row.get("accountType")
    if isinstance(raw_atype, dict):
        raw_atype = ""
    raw_camp = row.get("campaign") if row.get("campaign") is not None else row.get("campaignName")
    if isinstance(raw_camp, dict):
        raw_camp = ""
    raw_valid = row.get("valid") if row.get("valid") is not None else row.get("status")
    return {
        "ok": True,
        "broker": "xm",
        "found": True,
        "account_id": acct_norm,
        "account_type": str(raw_atype or ""),
        "campaign": str(raw_camp or ""),
        "rebate_plan": "",
        "valid_status": str(raw_valid if raw_valid is not None else ""),
        "source": "xm_partner_api_tier1",
    }


def _xm_lookup_tier1_api(
    account_id: str,
    *,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 25.0,
) -> dict[str, Any] | None:
    """Tier-1 (<1s, 24/7, Read-Only) XM Partner lookup via ClaudeFlow localhost Partner API or direct XM API."""
    eff_env = os.environ if env is None else env
    now_utc = datetime.now(timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")
    from_31d_str = (now_utc - timedelta(days=30)).strftime("%Y-%m-%d")
    now_no_z = now_utc.strftime("%Y-%m-%dT%H:%M:%S")

    def _fetch_json(url: str, bearer: str, timeout: float) -> Any | None:
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None
        return None

    def _extract_rows(raw: Any) -> list[Any] | None:
        rows = raw if isinstance(raw, list) else (raw.get("data") if isinstance(raw, dict) else None)
        return rows if isinstance(rows, list) else None

    sompong_key = (
        eff_env.get("SOMPONG_INTERNAL_KEY")
        or eff_env.get("SOMPONG_INTERNAL_BEARER")
        or ""
    ).strip()
    partner_base = (eff_env.get("LUNAR_PARTNER_API_URL") or "http://127.0.0.1:3011").strip().rstrip("/")
    if sompong_key:
        # Step A1: fast 31-day partner/accounts probe (<1s on live :3011).
        fast_hit: dict[str, Any] | None = None
        qs_fast = urlencode({"broker": "xm", "from": from_31d_str, "to": today_str})
        fast_payload = _fetch_json(
            f"{partner_base}/internal/sompong/partner/accounts?{qs_fast}",
            sompong_key,
            min(timeout_s, 10.0),
        )
        if isinstance(fast_payload, dict) and isinstance(fast_payload.get("accounts"), list):
            fast_res = sanitize_xm_api_lookup(account_id, fast_payload["accounts"])
            if fast_res.get("found") is True:
                if fast_res.get("account_type") and fast_res.get("campaign"):
                    return fast_res
                fast_hit = fast_res

        # Step A2: full partner/lookup for >31d accounts or missing account_type/campaign enrichment.
        qs_full = urlencode({"broker": "xm", "account": account_id})
        full_payload = _fetch_json(
            f"{partner_base}/internal/sompong/partner/lookup?{qs_full}",
            sompong_key,
            timeout_s,
        )
        if isinstance(full_payload, dict) and isinstance(full_payload.get("accounts"), list):
            full_res = sanitize_xm_api_lookup(account_id, full_payload["accounts"])
            if fast_hit is not None:
                return full_res if full_res.get("found") is True else fast_hit
            return full_res
        if fast_hit is not None:
            return fast_hit

    xm_token = (eff_env.get("XM_API_TOKEN") or "").strip()
    if xm_token:
        # Step B1: fast 31-day direct XM trader-list/auto-rebate query.
        qs_b1 = urlencode({"startTime": f"{from_31d_str}T00:00:00", "endTime": now_no_z})
        b1_rows = _extract_rows(
            _fetch_json(
                f"https://mypartners.xm.com/api/trader-statistics/trader-list/auto-rebate?{qs_b1}",
                xm_token,
                min(max(timeout_s, 10.0), 15.0),
            )
        )
        if b1_rows is not None:
            b1_res = sanitize_xm_api_lookup(account_id, b1_rows)
            if b1_res.get("found") is True:
                if not (b1_res.get("account_type") and b1_res.get("campaign")):
                    enr_rows = _extract_rows(
                        _fetch_json(
                            f"https://mypartners.xm.com/api/trader-statistics/trader-list?{qs_b1}",
                            xm_token,
                            10.0,
                        )
                    )
                    if enr_rows is not None:
                        enr_res = sanitize_xm_api_lookup(account_id, enr_rows)
                        if enr_res.get("found") is True:
                            for field in ("account_type", "campaign", "valid_status"):
                                if not b1_res.get(field) and enr_res.get(field):
                                    b1_res[field] = enr_res[field]
                return b1_res

        # Step B2: full 2019-01-01 direct XM fallback on 31-day miss.
        qs_b2 = urlencode({"startTime": "2019-01-01T00:00:00", "endTime": now_no_z})
        b2_rows = _extract_rows(
            _fetch_json(
                f"https://mypartners.xm.com/api/trader-statistics/trader-list/auto-rebate?{qs_b2}",
                xm_token,
                max(timeout_s, 25.0),
            )
        )
        if b2_rows is not None:
            return sanitize_xm_api_lookup(account_id, b2_rows)
    return None


def _build_xm_tier2_cdp_js(account_id: str) -> str:
    """Build the Node CDP read-only script for Tier-2 XM Partner lookup on `winbox:9286`."""
    return f"""
(async () => {{
  const acct = {json.dumps(account_id)};
  const targetUrl = "https://mypartners.xm.com/#/reports/trader-list/real";
  const tab = await (await fetch("http://127.0.0.1:9286/json/new?" + encodeURIComponent(targetUrl), {{method: "PUT"}})).json();
  try {{
    const ws = new WebSocket(tab.webSocketDebuggerUrl);
    await new Promise((res, rej) => {{ ws.onopen = res; ws.onerror = rej; }});
    let seq = 1;
    const call = (method, params={{}}, timeoutMs=5000) => new Promise((resolve, reject) => {{
      const id = seq++;
      const timer = setTimeout(() => {{
        ws.removeEventListener("message", h);
        reject(new Error("CDP timeout: " + method));
      }}, timeoutMs);
      const h = (ev) => {{
        const msg = JSON.parse(ev.data);
        if (msg.id === id) {{
          clearTimeout(timer);
          ws.removeEventListener("message", h);
          if (msg.error) reject(new Error(msg.error.message || method));
          else resolve(msg.result);
        }}
      }};
      ws.addEventListener("message", h);
      ws.send(JSON.stringify({{id, method, params}}));
    }});
    await call("Page.enable");
    await call("Runtime.enable");
    for (const m of ["Runtime.runIfWaitingForDebugger", "Page.bringToFront"]) {{
      try {{ await call(m, {{}}, 4000); }} catch (_) {{}}
    }}
    try {{
      const cur = await call("Runtime.evaluate", {{ expression: "location.href", returnByValue: true }}, 4000);
      const href = (cur && cur.result && cur.result.value) || "";
      if (!href || href === "about:blank") {{
        await call("Page.navigate", {{ url: targetUrl }}, 5000);
      }}
    }} catch (_) {{}}
    await new Promise(r => setTimeout(r, 7000));
    const expr = `(() => {{
      if (location.href.includes('login')) return {{ error: 'xm_not_signed_in' }};
      const rows = Array.from(document.querySelectorAll('table tbody tr'));
      for (const tr of rows) {{
        const cells = Array.from(tr.querySelectorAll('td')).map(td => td.innerText.trim());
        if (cells.some(c => c === ${{JSON.stringify(acct)}})) {{
          const ths = Array.from(document.querySelectorAll('table thead th')).map(th => th.innerText.trim());
          const rec = {{ found: true, account_id: ${{JSON.stringify(acct)}} }};
          ths.forEach((h, i) => {{
            const hl = h.toLowerCase();
            if (hl.includes('campaign') || h.includes('แคมเปญ')) rec.campaign = cells[i] || '';
            if (hl.includes('rebate') || h.includes('แผนรีเบต')) rec.rebate_plan = cells[i] || '';
            if (hl.includes('type') || h.includes('ประเภท')) rec.account_type = cells[i] || '';
            if (hl.includes('valid') || h.includes('สมบูรณ์')) rec.valid_status = cells[i] || '';
          }});
          return rec;
        }}
      }}
      return {{ found: false, account_id: ${{JSON.stringify(acct)}} }};
    }})()`;
    const ev = await call("Runtime.evaluate", {{ expression: expr, returnByValue: true }});
    ws.close();
    process.stdout.write(JSON.stringify((ev && ev.result && ev.result.value) || {{ found: false }}));
  }} finally {{
    await fetch("http://127.0.0.1:9286/json/close/" + tab.id).catch(() => {{}});
  }}
}})().catch(e => process.stdout.write(JSON.stringify({{ error: String(e.message || e) }})));
"""


def _xm_lookup_tier2_winbox_cdp(account_id: str) -> dict[str, Any]:
    """Tier-2 Deep Read-Only XM Partner lookup on `winbox:9286` (`#/reports/trader-list/real`).

    Preserved for deep inspection (`rebate_plan` such as MNVIP30/Event/Default 0%, `campaign`, `valid_status`)
    and as fallback when Tier-1 API is unconfigured. Never navigates to `/payouts/` or `/move-traders/`.
    """
    node_cdp = _build_xm_tier2_cdp_js(account_id)
    b64_js = base64.b64encode(node_cdp.encode("utf-8")).decode("ascii")
    proc = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "winbox",
            f'node -e "eval(Buffer.from(\'{b64_js}\', \'base64\').toString(\'utf8\'))"',
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return {"ok": False, "broker": "xm", "error": "xm_winbox_unreachable"}
    parsed = json.loads(proc.stdout.strip().splitlines()[-1])
    if parsed.get("error"):
        return {"ok": False, "broker": "xm", "error": str(parsed["error"])}
    return {
        "ok": True,
        "broker": "xm",
        "found": bool(parsed.get("found")),
        "account_id": account_id,
        "account_type": str(parsed.get("account_type") or ""),
        "campaign": str(parsed.get("campaign") or ""),
        "rebate_plan": str(parsed.get("rebate_plan") or ""),
        "valid_status": str(parsed.get("valid_status") or ""),
        "source": "winbox_cdp_tier2",
    }


def _default_xm_lookup(account_id: str, *, deep: bool = False) -> dict[str, Any]:
    """2-Tier Read-Only XM Partner verification (CEO Ruling 2026-12-19):
    - Tier 1 (Fast Path <1s, 24/7): XM Partner API (`SOMPONG_PARTNER_API` / `XM_API_TOKEN`).
    - Tier 2 (Deep Fallback): `winbox:9286` CDP Read-Only when `deep=True` (`rebate_plan` needed) or Tier 1 unavailable.
    """
    tier1 = _xm_lookup_tier1_api(account_id)
    if tier1 is not None and not deep:
        return tier1
    tier2 = _xm_lookup_tier2_winbox_cdp(account_id)
    if tier2.get("ok"):
        return tier2
    if tier1 is not None:
        return tier1
    return tier2


def _default_check_winbox_dota2() -> bool:
    proc = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=6",
            "winbox",
            'tasklist /FI "IMAGENAME eq dota2.exe" /NH',
        ],
        capture_output=True,
        text=True,
        timeout=12,
        check=False,
    )
    return "dota2.exe" in (proc.stdout or "").lower()


def _default_notify_cos(body: str, *, coo_box: str = DEFAULT_COS_AGY_BOX) -> bool:
    return care_outbox._letter_to_cos("lunar gateway alert", body, "blocker", coo_box)


_default_notify_coo = _default_notify_cos


def _hold_mooniex_rebate_env_default() -> bool:
    return os.environ.get("MOONIEX_HOLD_REBATE_CASES", "1").strip().lower() not in ("0", "false", "no")


def _release_contabo_9282_owner(owner: str) -> None:
    """Best-effort lock cleanup after subprocess exit or SIGKILL timeout on `home:contabo:9282`."""
    try:
        from tools import home_lock

        home_lock.release("home:contabo:9282", owner=owner)
    except Exception:
        pass


_RELAY_HOME_SCRIPT = Path("/opt/MoonieXHQ/Projects/MoonieX/Console/scripts/relay-home.mjs")


def _ensure_contabo_tiktok_home(
    port: int,
    home_id: str,
    *,
    relay_script: Path | None = None,
    probe_fn: Callable[[str], Any] | None = None,
    run_fn: Callable[..., Any] | None = None,
    ignore_pytest_env: bool = False,
) -> bool:
    """Ensure Contabo TikTok browser home (`:9282` tiktok-bl / `:9292` tiktok-mypasakon) is listening.

    If `/json/version` fails with URLError/OSError (e.g. `ECONNREFUSED` after Console restart),
    relaunch the home once via `relay-home.mjs launch <home_id>`. Skips under `PYTEST_CURRENT_TEST`
    unless explicitly requested in unit tests.
    """
    if not ignore_pytest_env and os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    url = f"http://127.0.0.1:{int(port)}/json/version"
    prober = probe_fn or (lambda u: urllib.request.urlopen(u, timeout=2.0).close())
    try:
        prober(url)
        return True
    except (urllib.error.URLError, OSError):
        pass
    script = relay_script or _RELAY_HOME_SCRIPT
    if not script.is_file():
        return False
    node_bin = shutil.which("node") or "node"
    runner = run_fn or subprocess.run
    try:
        res = runner([node_bin, str(script), "launch", home_id], timeout=25, check=False)
        return getattr(res, "returncode", 1) == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _default_run_sweep(target: str, *, live_send: bool) -> dict[str, Any]:
    if target == "care_mooniex":
        prof = get_channel_profile("mooniex")
        with _WINBOX_9285_SINGLE_WRITER_LOCK:
            return care_runner.run_hourly_batch(
                account_slug="mooniex",
                live_send=live_send,
                coo_box=DEFAULT_COO_AGY_BOX,
                standby_seconds=prof.standby_window_s,
                hold_mooniex_rebate_cases=_hold_mooniex_rebate_env_default(),
            )
    if target == "care_black_liquidity":
        prof = get_channel_profile("black_liquidity")
        with _WINBOX_9285_SINGLE_WRITER_LOCK:
            return care_runner.run_hourly_batch(
                account_slug="black_liquidity",
                live_send=live_send,
                coo_box=DEFAULT_COO_AGY_BOX,
                standby_seconds=prof.standby_window_s,
            )
    py_bin = sys.executable
    env = {
        **os.environ,
        "ORG_HOST": os.environ.get("ORG_HOST", "contabo"),
        "ORG_SESSION_ID": f"lunar-agno-{target}",
        "LUNAR_AGNO_URL": os.environ.get("LUNAR_AGNO_URL", "http://127.0.0.1:18791"),
        "BL_DM_COO_RECIPIENT": os.environ.get("BL_DM_COS_RECIPIENT") or os.environ.get("BL_DM_COO_RECIPIENT", DEFAULT_COS_AGY_BOX),
    }
    if target == "bl_tiktok_dm_defense":
        cmd = [
            py_bin,
            "-m",
            "tools.bl_dm",
            "defense",
            "--inbox",
            "--engine",
            "lunar",
            "--limit",
            "20",
            "--gear2-seconds",
            "900",
            "--settle-seconds",
            "75",
            "--max-gear2-ticks",
            "0",
            "--lock-wait",
            "20",
            "--state-dir",
            str(BL_DM_STATE_DIR_CONTABO),
            "--coo-recipient",
            DEFAULT_COO_AGY_BOX,
        ]
        if live_send:
            env["BL_DM_LIVE"] = "1"
            cmd.append("--live")
    elif target == "bl_tiktok_dm_followup":
        cmd = [
            py_bin,
            "-m",
            "tools.bl_dm",
            "followup",
            "--limit",
            "3",
            "--lock-wait",
            "15",
            "--state-dir",
            str(BL_DM_STATE_DIR_CONTABO),
        ]
        if live_send:
            env["BL_DM_LIVE"] = "1"
            cmd.append("--live")
    elif target == "bl_tiktok_dm_offense":
        cmd = [
            py_bin,
            "-m",
            "tools.bl_dm",
            "offense",
            "--from-comment-ledger",
            str(ROOT / "state" / "bl-comment-reply" / "ledger.sqlite3"),
            "--backfill-replies",
            "--max-per-run",
            "2",
            "--per-hour",
            "3",
            "--per-day",
            "20",
            "--lock-wait",
            "20",
            "--state-dir",
            "/opt/MoonieXHQ/Work/bl-dm/state",
            "--coo-recipient",
            DEFAULT_COO_AGY_BOX,
        ]
        if live_send:
            env["BL_DM_LIVE"] = "1"
            cmd.append("--live")
    elif target == "bl_comments":
        cmd = [
            py_bin,
            str(ROOT / "tools" / "bl_comment_reply.py"),
            "--delta",
            "--offense-dm-first",
            "--no-quiet-hours",
            "--bl-dm-state-dir",
            "/opt/MoonieXHQ/Work/bl-dm/state",
            "--per-hour",
            "12",
            "--max-replies-per-run",
            "3",
            "--max-gap-sec",
            "35",
            "--max-pages",
            "4",
            "--max-clips",
            "8",
            "--max-age-days",
            "0",
            "--time-budget-sec",
            str(BL_COMMENTS_BUDGET_S),
            "--state-dir",
            str(ROOT / "state" / "bl-comment-reply"),
        ]
        if live_send:
            env["BL_COMMENT_REPLY_LIVE"] = "1"
            env["BL_DM_LIVE"] = "1"
            cmd.append("--live")
    else:
        return {"ok": False, "error": f"unsupported_target:{target}"}

    if target == "bl_comments":
        proc_timeout = BL_COMMENTS_BUDGET_S + 50        # the sweep stops itself 20 s after its budget at the latest
    elif target == "bl_tiktok_dm_followup":
        proc_timeout = 240
    else:
        proc_timeout = 360
    owner_session_id = f"lunar-agno-{target}"
    try:
        with _CONTABO_9282_SINGLE_WRITER_LOCK:
            if target in ("bl_tiktok_dm_defense", "bl_tiktok_dm_followup", "bl_tiktok_dm_offense", "bl_comments"):
                _ensure_contabo_tiktok_home(9282, "tiktok-bl")
            elif target in ("mpk_tiktok_dm_defense", "mpk_tiktok_dm_followup", "mpk_tiktok_dm_offense", "mpk_comments"):
                _ensure_contabo_tiktok_home(9292, "tiktok-mypasakon")
            proc = subprocess.run(
                cmd,
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=proc_timeout,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        out_part = (exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")).strip()
        return {
            "ok": False,
            "target": target,
            "exit_code": 124,
            "error": f"subprocess_timeout_{proc_timeout}s",
            "result": out_part[-600:],
        }
    finally:
        _release_contabo_9282_owner(owner_session_id)

    out_txt = (proc.stdout or "").strip()
    err_txt = (proc.stderr or "").strip()
    parsed: Any = None
    if out_txt.startswith("{"):
        try:
            parsed = json.loads(out_txt)
        except ValueError:
            parsed = None
    lock_held = (
        ("HomeLockHeld" in out_txt)
        or ("HomeLockHeld" in err_txt)
        or ("LOCK: home:contabo:9282" in err_txt)
        or (target.startswith("bl_tiktok_dm") and proc.returncode == 2 and "max_actions" not in out_txt)
    )
    ok = proc.returncode in (0, 2, 4, 6)  # 2=max_actions stop, 4=HomeLockHeld yield, 6=PaceBlocked yield
    if lock_held and target in ("bl_tiktok_dm_defense", "bl_tiktok_dm_followup", "bl_comments"):
        ok = False
    if target == "bl_comments" and proc.returncode in (4, 6):
        ok = False                          # there 4 = signed out and 6 = stale selectors: nothing was read
    resp: dict[str, Any] = {
        "ok": ok,
        "target": target,
        "exit_code": proc.returncode,
        "lock_held": lock_held,
        "result": parsed if parsed is not None else out_txt[-800:],
    }
    if err_txt:
        resp["stderr"] = err_txt[-600:]
    if not ok:
        resp["error"] = (
            "home_lock_held_retry_needed"
            if lock_held
            else _summarize_subprocess_error(parsed, out_txt, err_txt, proc.returncode)
        )
    return resp


_ERR_HANDLE_RE = re.compile(r"@[\w.]+")
_ERR_THAI_RE = re.compile(r"[\u0e00-\u0e7f]+")


def _scrub_error_text(value: Any, limit: int = 240) -> str:
    txt = " ".join(str(value or "").split())
    txt = _ERR_HANDLE_RE.sub("@<redacted>", txt)
    txt = _ERR_THAI_RE.sub("<text>", txt)
    return txt[:limit]


def _summarize_subprocess_error(parsed: Any, out_txt: str, err_txt: str, returncode: int) -> str:
    """Build a concise, error-preserving diagnostic without raw customer text or trailing not_due rows."""
    if isinstance(parsed, dict):
        parts: list[str] = []
        top_err = str(parsed.get("error") or "").strip()
        if top_err:
            parts.append(_scrub_error_text(top_err, 280))
        stopped = str(parsed.get("stopped_reason") or "").strip()
        if stopped:
            parts.append(f"stopped_reason={_scrub_error_text(stopped, 80)}")
        checked = parsed.get("checked")
        if isinstance(checked, list):
            reasons: list[str] = []
            seen: set[str] = set()
            for item in checked:
                if not isinstance(item, dict):
                    continue
                reason = str(item.get("reason") or "").strip()
                if not reason or reason.startswith("not_due"):
                    continue
                clean = _scrub_error_text(reason, 80)
                if clean and clean not in seen:
                    seen.add(clean)
                    reasons.append(clean)
                    if len(reasons) >= 5:
                        break
            if reasons:
                parts.append("checked_reasons=" + ",".join(reasons))
        if parts:
            parts.append(f"exit_code={returncode}")
            return " ".join(parts)[:600]
    if err_txt:
        return _scrub_error_text(err_txt[-600:], 600)
    if out_txt:
        return _scrub_error_text(out_txt[:300], 300)
    return f"subprocess_exit_{returncode}"


class LunarGatewayService:
    """Testable in-memory + SQLite dispatcher for all `/internal/lunar/*` endpoints."""

    def __init__(
        self,
        *,
        api_key: str,
        skills_root: Path | None = None,
        proposals_db: Path = DEFAULT_PROPOSALS_DB,
        care_db_dir: Path | None = None,
        coo_box: str = DEFAULT_COO_AGY_BOX,
        exness_lookup_fn: Callable[[str], dict[str, Any]] = _default_exness_lookup,
        xm_lookup_fn: Callable[[str], dict[str, Any]] = _default_xm_lookup,
        dota2_check_fn: Callable[[], bool] = _default_check_winbox_dota2,
        notify_coo_fn: Callable[[str], bool] | None = None,
        sweep_fn: Callable[..., dict[str, Any]] = _default_run_sweep,
        drain_fn: Callable[..., dict[str, Any]] = care_outbox.drain_outbox_winbox,
        oa_session_factory: Callable[[], PinnedMultiTabLineOaSession] | None = None,
        fetch_ready_fn: Callable[..., dict[str, Any]] = care_inbox.fetch_auto_queue_local,
        care_batch_fn: Callable[..., dict[str, Any]] = care_runner.run_hourly_batch,
        care_followup_fn: Callable[..., dict[str, Any]] = care_runner.run_line_oa_followup_batch,
        goal_watchdog_fn: Callable[..., dict[str, Any]] | None = None,
        bl_dm_state_dir: Path = BL_DM_STATE_DIR_CONTABO,
        crm_store: CentralCrmStore | None = None,
        video_catalog_store: ChannelVideoCatalogStore | None = None,
        video_sync_fn: Callable[..., dict[str, Any]] | None = None,
        activation_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        if not api_key or len(api_key.strip()) < 16:
            raise ValueError("api_key must be at least 16 characters")
        self.api_key = api_key.strip()
        self.skills_root = skills_root or (ROOT / ".claude" / "skills")
        self.proposals_db = proposals_db
        self.care_db_dir = care_db_dir
        self.coo_box = coo_box
        self.exness_lookup_fn = exness_lookup_fn
        self.xm_lookup_fn = xm_lookup_fn
        self.dota2_check_fn = dota2_check_fn
        self.notify_coo_fn = notify_coo_fn or (lambda body: _default_notify_coo(body, coo_box=self.coo_box))
        self.sweep_fn = sweep_fn
        self.drain_fn = drain_fn
        self.oa_session_factory = oa_session_factory or (lambda: PinnedMultiTabLineOaSession())
        self.fetch_ready_fn = fetch_ready_fn
        self.care_batch_fn = care_batch_fn
        self.care_followup_fn = care_followup_fn
        self.goal_watchdog_fn = goal_watchdog_fn
        self.bl_dm_state_dir = bl_dm_state_dir
        self.crm_store = crm_store or CentralCrmStore(
            sqlite_path=(proposals_db.parent / "central_crm.sqlite3") if not (os.environ.get("ORG_DB_URL") or "").strip() else None,
            skills_root=self.skills_root,
        )
        self.video_catalog_store = video_catalog_store or ChannelVideoCatalogStore(
            sqlite_path=proposals_db.parent / "channel_videos.sqlite3"
        )
        self.video_sync_fn = video_sync_fn
        self.activation_fn = activation_fn

    def _check_auth(self, headers: Mapping[str, str]) -> bool:
        lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        supplied = (lowered.get("x-lunar-gateway-key") or lowered.get("x-api-key") or "").strip()
        if not supplied:
            return False
        return hmac.compare_digest(supplied.encode("utf-8"), self.api_key.encode("utf-8"))

    def _care_db_for(self, channel: str) -> Path:
        prof = get_channel_profile(channel)
        if self.care_db_dir is not None:
            return self.care_db_dir / f"care_{prof.account_slug}.db"
        return prof.default_db_path

    def _dispatch_unified_line_oa(self, payload: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Single-Writer Batch-by-Channel Pinned Multi-Tab LINE OA Dispatcher (`winbox:9285`)."""
        mode = str(payload.get("mode") or "gear1_batch").strip().lower()
        if mode not in ("gear2_standby", "gear1_batch", "followup"):
            return 422, {"ok": False, "error": "mode must be gear2_standby, gear1_batch, or followup", "code": "invalid_mode"}
        live_send = bool(payload.get("live_send", True))
        warmup_tabs = bool(payload.get("warmup_pinned_tabs", False))
        respect_dota2 = bool(payload.get("respect_dota2", False))
        hold_mooniex_rebate = (
            bool(payload["hold_mooniex_rebate_cases"])
            if "hold_mooniex_rebate_cases" in payload
            else _hold_mooniex_rebate_env_default()
        )

        req_channels = payload.get("channels")
        candidate_slugs = (
            [str(c).strip() for c in req_channels if str(c).strip()]
            if isinstance(req_channels, list) and req_channels
            else ["mooniex", "black_liquidity", "mypasakon"]
        )
        profiles: list[CareChannelProfile] = []
        for slug in candidate_slugs:
            try:
                prof = get_channel_profile(slug)
            except ValueError:
                return 422, {"ok": False, "error": f"unknown channel {slug!r}", "code": "invalid_channel"}
            if prof.is_configured_for_oa and prof not in profiles:
                profiles.append(prof)

        with _WINBOX_9285_SINGLE_WRITER_LOCK:
            t0 = time.monotonic()
            now_utc = datetime.now(timezone.utc)
            if mode == "followup":
                fu_results: dict[str, Any] = {}
                for prof in profiles:
                    slug = prof.account_slug
                    try:
                        fu_results[slug] = self.care_followup_fn(
                            db_path=self._care_db_for(slug),
                            account_slug=slug,
                            live_send=live_send,
                            coo_box=self.coo_box,
                            hold_mooniex_rebate_cases=hold_mooniex_rebate,
                        )
                    except Exception as exc:  # noqa: BLE001 -- the other channels still run
                        _log_traceback(f"followup {slug}", exc)
                        fu_results[slug] = {"ok": False, "error": type(exc).__name__}
                all_fu_ok = all(bool(r.get("ok", True)) for r in fu_results.values())
                return (200 if all_fu_ok else 502), {
                    "ok": all_fu_ok,
                    "mode": "followup",
                    "status": "dispatched_followup",
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                    "hold_mooniex_rebate_cases": hold_mooniex_rebate,
                    "channels": fu_results,
                }
            precheck: dict[str, dict[str, Any]] = {}
            for prof in profiles:
                db_p = self._care_db_for(prof.account_slug)
                conn, outbox, _ = care_outbox.open_runtime(db_p, account_slug=prof.account_slug)
                try:
                    care_runner._ensure_auxiliary_tables(conn)
                    if live_send:
                        try:
                            care_outbox.sender_housekeeping(
                                outbox, account_slug=prof.account_slug, notify_fn=self.notify_coo_fn
                            )
                        except Exception as exc:  # noqa: BLE001
                            _log_traceback(f"sender housekeeping {prof.account_slug}", exc)
                    pending_ob = outbox.pending()
                    standby_rows = care_runner.list_active_care_standby(conn, now_utc=now_utc)
                    sender_on = outbox.get_flag(care_outbox.SENDER_ENABLED_FLAG) != "false"
                finally:
                    conn.close()
                q_res = self.fetch_ready_fn(limit=50, status="ready", account_slug=prof.account_slug)
                ready_rows = [r for r in (q_res.get("rows") or []) if r.get("status") == "ready"]
                priority_tier = 1 if (pending_ob or standby_rows or ready_rows) else 2
                precheck[prof.account_slug] = {
                    "profile": prof,
                    "db_path": db_p,
                    "pending_outbox_count": len(pending_ob),
                    "active_standby_count": len(standby_rows),
                    "ready_queue_count": len(ready_rows),
                    "webhook_healthy": bool(q_res.get("ok") and q_res.get("source") == "auto:care_queue"),
                    "sender_enabled": sender_on,
                    "priority_tier": priority_tier,
                }

            active_profiles = [
                p
                for p in profiles
                if (mode == "gear1_batch" or precheck[p.account_slug]["priority_tier"] == 1 or warmup_tabs)
            ]
            if not active_profiles:
                return 200, {
                    "ok": True,
                    "mode": mode,
                    "status": "idle_zero_tokens_zero_browser",
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                    "tab_switches": 0,
                    "switch_events": [],
                    "channels": {
                        slug: {
                            "pending_outbox": info["pending_outbox_count"],
                            "active_standby": info["active_standby_count"],
                            "ready_queue": info["ready_queue_count"],
                        }
                        for slug, info in precheck.items()
                    },
                }

            needs_browser = warmup_tabs or any(
                (
                    precheck[p.account_slug]["pending_outbox_count"] > 0
                    or precheck[p.account_slug]["ready_queue_count"] > 0
                    or precheck[p.account_slug]["active_standby_count"] > 0
                    or not precheck[p.account_slug]["webhook_healthy"]
                )
                and (live_send and precheck[p.account_slug]["sender_enabled"])
                for p in active_profiles
            )

            if respect_dota2 and live_send and needs_browser and self.dota2_check_fn():
                return 202, {
                    "ok": True,
                    "mode": mode,
                    "status": "deferred_dota2_running",
                    "tab_switches": 0,
                    "switch_events": [],
                }

            shared_session: PinnedMultiTabLineOaSession | None = None
            channel_results: dict[str, Any] = {}
            switch_events: list[dict[str, Any]] = []
            try:
                if live_send and needs_browser:
                    shared_session = self.oa_session_factory()
                    try:
                        shared_session.open()
                    except TabBusy as exc:  # drain or another job is driving the tab
                        _log_traceback("care tab busy", exc)
                        return 503, {"ok": False, "error": "oa_tab_busy", "code": "oa_tab_busy", "mode": mode}
                    fg_slug = shared_session.detect_foreground_channel_slug(active_profiles)
                else:
                    fg_slug = ""

                ordered_profiles = sorted(
                    active_profiles,
                    key=lambda p: (
                        precheck[p.account_slug]["priority_tier"],
                        0 if (fg_slug and p.account_slug == fg_slug) else 1,
                    ),
                )

                for prof in ordered_profiles:
                    slug = prof.account_slug
                    info = precheck[slug]
                    if warmup_tabs and shared_session is not None:
                        shared_session.switch_channel(prof)
                    batch_kw: dict[str, Any] = {
                        "db_path": info["db_path"],
                        "account_slug": slug,
                        "live_send": live_send,
                        "coo_box": self.coo_box,
                        "standby_seconds": prof.standby_window_s,
                        "keep_tab_warm": True,
                        "hold_mooniex_rebate_cases": hold_mooniex_rebate,
                        "shared_session": shared_session,
                        "fetch_ready_fn": self.fetch_ready_fn,
                    }
                    if self.drain_fn is not care_outbox.drain_outbox_winbox:
                        batch_kw["drain_fn"] = functools.partial(
                            self.drain_fn,
                            account_slug=slug,
                            shared_session=shared_session,
                        )
                    try:
                        channel_results[slug] = self.care_batch_fn(**batch_kw)
                    except Exception as exc:  # noqa: BLE001 -- the other channels still run
                        _log_traceback(f"care batch {slug}", exc)
                        channel_results[slug] = {"ok": False, "error": type(exc).__name__}

                if shared_session is not None:
                    switch_events = list(shared_session.switch_events)
            finally:
                if shared_session is not None:
                    shared_session.close()

            all_ok = all(bool(r.get("ok", True)) for r in channel_results.values())
            return (200 if all_ok else 502), {
                "ok": all_ok,
                "mode": mode,
                "status": "dispatched",
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "hold_mooniex_rebate_cases": hold_mooniex_rebate,
                "ordered_channels": [p.account_slug for p in ordered_profiles],
                "tab_switches": len(switch_events),
                "switch_events": switch_events,
                "channels": channel_results,
            }

    def _dispatch_unified_tiktok(self, payload: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Single-Writer Priority Dispatcher for TikTok `@black_liquidity` (`contabo:9282`)."""
        mode = str(payload.get("mode") or "gear1_dm").strip().lower()
        live_send = bool(payload.get("live_send", True))
        mode_to_target = {
            "gear2_standby": "bl_tiktok_dm_defense",
            "gear1_dm": "bl_tiktok_dm_defense",
            "comments": "bl_comments",
            "followup": "bl_tiktok_dm_followup",
            "offense": "bl_tiktok_dm_offense",
        }
        if mode not in mode_to_target:
            return 422, {"ok": False, "error": f"unsupported tiktok mode {mode!r}", "code": "invalid_mode"}

        if mode == "gear2_standby":
            if not self.bl_dm_state_dir.is_dir() or not (self.bl_dm_state_dir / "bl_dm.sqlite3").is_file():
                return 200, {"ok": True, "mode": mode, "status": "idle_zero_tokens_zero_browser"}
            with DMLedger(self.bl_dm_state_dir) as ledger:
                now_utc = datetime.now(timezone.utc)
                active_sb = ledger.list_active_standby(now=now_utc)
                pending_settle = ledger.count_pending_typing_settle(now=now_utc)
            if not active_sb and pending_settle == 0:
                return 200, {
                    "ok": True,
                    "mode": mode,
                    "status": "idle_zero_tokens_zero_browser",
                    "active_standby": 0,
                    "pending_typing_settle": 0,
                }

        res = self.sweep_fn(mode_to_target[mode], live_send=live_send)
        http_code = 200 if (res.get("ok") or res.get("lock_held")) else 502
        return http_code, {"mode": mode, **res}

    def dispatch(
        self,
        method: str,
        raw_path: str,
        headers: Mapping[str, str],
        body: Mapping[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        parsed_url = urlparse(raw_path)
        path = parsed_url.path.rstrip("/") or "/"
        query = parse_qs(parsed_url.query)
        m = method.upper()
        payload = dict(body or {})

        if m == "GET" and path == "/internal/lunar/health":
            with open_proposals_db(self.proposals_db) as conn:
                pending_props = conn.execute(
                    "SELECT COUNT(*) FROM lunar_skill_proposals WHERE status='pending_coo_review'"
                ).fetchone()[0]
            return 200, {
                "ok": True,
                "service": "cto-lunar-gateway",
                "channels": [k for k, v in CARE_CHANNELS.items() if v.is_configured_for_oa] + ["bl_tiktok_dm"],
                "channel_slots": list(CARE_CHANNELS.keys()),
                "allowed_skills": list(ALLOWED_SKILLS),
                "pending_skill_proposals": int(pending_props),
            }

        if not self._check_auth(headers):
            return 401, {"ok": False, "error": "unauthorized", "code": "invalid_gateway_key"}

        # 1. Skill Read Endpoints (strictly allowlisted org skills)
        if m == "GET" and path == "/internal/lunar/skills":
            items: list[dict[str, Any]] = []
            for sname in ALLOWED_SKILLS:
                if sname in SKILL_ALIASES:
                    continue
                sp = self.skills_root / sname / "SKILL.md"
                if sp.is_file():
                    raw_md = sp.read_text(encoding="utf-8")
                    items.append(
                        {
                            "name": sname,
                            "sha256": hashlib.sha256(raw_md.encode("utf-8")).hexdigest(),
                            "bytes": len(raw_md.encode("utf-8")),
                        }
                    )
            return 200, {"ok": True, "data": items}

        if m == "GET" and path.startswith("/internal/lunar/skills/"):
            sname = path.split("/internal/lunar/skills/", 1)[1].strip("/")
            if sname not in ALLOWED_SKILLS:
                return 403, {"ok": False, "error": "skill_not_allowlisted", "code": "forbidden_skill"}
            sp = self.skills_root / sname / "SKILL.md"
            if not sp.is_file():
                return 404, {"ok": False, "error": "skill_not_found", "code": "not_found"}
            raw_md = sp.read_text(encoding="utf-8")
            return 200, {
                "ok": True,
                "data": {
                    "name": sname,
                    "sha256": hashlib.sha256(raw_md.encode("utf-8")).hexdigest(),
                    "content": raw_md,
                },
            }

        # 2. Read-Only Redacted Broker Verification Endpoints (ZERO IB Reward / Commission / %)
        if m == "POST" and path == "/internal/lunar/broker/verify-exness":
            acct = str(payload.get("client_account") or "").strip()
            if not _ACCOUNT_ID_RE.match(acct):
                return 422, {"ok": False, "error": "client_account must be 5-14 digits", "code": "invalid_account_id"}
            res = self.exness_lookup_fn(acct)
            return (200 if res.get("ok") else 502), res

        if m == "POST" and path == "/internal/lunar/broker/verify-xm":
            acct = str(payload.get("client_account") or "").strip()
            if not _ACCOUNT_ID_RE.match(acct):
                return 422, {"ok": False, "error": "client_account must be 5-14 digits", "code": "invalid_account_id"}
            deep_flag = bool(payload.get("deep", False))
            try:
                res = self.xm_lookup_fn(acct, deep=deep_flag)  # type: ignore[call-arg]
            except TypeError:
                res = self.xm_lookup_fn(acct)
            return (200 if res.get("ok") else 502), res

        if m in ("GET", "POST") and path == "/internal/lunar/verify-activation":
            broker = str(
                (query.get("broker") or [""])[0] if m == "GET" else (payload.get("broker") or "")
            ).strip().lower()
            acct = str(
                (query.get("account") or query.get("account_id") or [""])[0]
                if m == "GET"
                else (payload.get("account_id") or payload.get("client_account") or "")
            ).strip()
            if broker not in ("xm", "exness"):
                return 422, {"ok": False, "error": "broker must be 'xm' or 'exness'", "code": "invalid_broker"}
            if not _ACCOUNT_ID_RE.match(acct):
                return 422, {"ok": False, "error": "account_id must be 5-14 digits", "code": "invalid_account_id"}
            from lib.ib_activation import classify_ib_activation

            fn = self.activation_fn or classify_ib_activation
            res = fn(broker, acct)
            return (200 if res.get("ok") else 502), res

        # 3. Settled Customer History & Queue Poll Endpoint
        if m == "POST" and path == "/internal/lunar/state/customer-context":
            channel = str(payload.get("channel") or "mooniex").strip()
            if channel not in ("mooniex", "black_liquidity"):
                return 422, {"ok": False, "error": "unsupported channel", "code": "invalid_channel"}
            cid = str(payload.get("customer_id") or "").strip()
            if not cid:
                return 422, {"ok": False, "error": "customer_id required", "code": "missing_customer_id"}
            db_path = self._care_db_for(channel)
            conn, _ob, _pl = care_outbox.open_runtime(db_path, account_slug=channel)
            try:
                care_runner._ensure_auxiliary_tables(conn)
                silence_hold, silence_why, last_out = care_runner._recent_customer_outbound_state(
                    conn,
                    customer_id=cid,
                    oa_messages=None,
                    now_utc=datetime.now(timezone.utc),
                )
                in_rows = conn.execute(
                    "SELECT text, received_at FROM care_queue WHERE customer_id=? ORDER BY received_at DESC LIMIT 12",
                    (cid,),
                ).fetchall()
            finally:
                conn.close()
            return 200, {
                "ok": True,
                "data": {
                    "channel": channel,
                    "customer_id": cid,
                    "holding_silence_active": silence_hold,
                    "holding_silence_reason": silence_why,
                    "last_outbound_bubbles": last_out,
                    "recent_inbound": [{"text": r[0], "received_at": r[1]} for r in reversed(in_rows)],
                },
            }

        # 4. Bounded Winbox Chat Action Endpoint (Enforces CareGate + Brand Isolation + Duplicate Guard + Dota2 Check)
        if m == "POST" and path == "/internal/lunar/winbox/chat-action":
            channel = str(payload.get("channel") or "mooniex").strip()
            if channel not in ("mooniex", "black_liquidity"):
                return 422, {"ok": False, "error": "channel must be mooniex or black_liquidity", "code": "invalid_channel"}
            cid = str(payload.get("customer_id") or "").strip()
            dname = str(payload.get("display_name") or cid).strip()
            bubbles = [str(b).strip() for b in (payload.get("bubbles") or []) if str(b).strip()]
            drain_live = bool(payload.get("drain_live", False))
            check_dota2 = bool(payload.get("respect_dota2", False))

            if not cid or not bubbles or len(bubbles) > 5:
                return 422, {"ok": False, "error": "customer_id and 1..5 non-empty bubbles required", "code": "invalid_bubbles"}

            if channel == "black_liquidity":
                bl_errs = validate_bl_line_oa_bubbles(bubbles)
                if bl_errs:
                    return 422, {"ok": False, "error": "bl_brand_gate:" + ",".join(bl_errs), "code": "brand_gate_blocked"}

            hold_err = care_runner._hold_reason("reply", bubbles, account_slug=channel)
            if hold_err:
                return 422, {"ok": False, "error": f"care_hold_gate:{hold_err}", "code": "money_or_pct_blocked"}

            db_path = self._care_db_for(channel)
            profile = get_channel_profile(channel)
            conn, outbox, _pl = care_outbox.open_runtime(db_path, account_slug=channel)
            try:
                care_runner._ensure_auxiliary_tables(conn)
                silence_hold, silence_why, last_out = care_runner._recent_customer_outbound_state(
                    conn,
                    customer_id=cid,
                    oa_messages=None,
                    now_utc=datetime.now(timezone.utc),
                )
                if silence_hold:
                    return 409, {
                        "ok": False,
                        "error": f"holding_silence_active:{silence_why}",
                        "code": "holding_silence_active",
                    }
                is_dup, dup_why = care_runner._is_near_duplicate_outbound(bubbles, last_out)
                if is_dup:
                    return 409, {
                        "ok": False,
                        "error": f"duplicate_outbound_blocked:{dup_why}",
                        "code": "duplicate_outbound",
                    }
                try:
                    in_rows = conn.execute(
                        "SELECT text FROM care_queue WHERE customer_id=?",
                        (cid,),
                    ).fetchall()
                    customer_text = "\n".join(str(r[0] or "") for r in in_rows if r and r[0])
                except Exception:  # noqa: BLE001
                    customer_text = ""
                # Gateway caller is ALWAYS the agent: never read author or facts_mode from payload.
                facts_res = evaluate_outbound_facts(
                    channel,
                    bubbles,
                    customer_text=customer_text,
                    row_id=None,
                    author=None,
                    mode=None,
                )
                if facts_res["blocked"]:
                    self.notify_coo_fn(
                        f"[LuNar outbound_facts BLOCKED -> COS · channel={facts_res['channel']}] "
                        f"reasons={','.join(facts_res['safe_reasons'])}"
                    )
                    return 422, {
                        "ok": False,
                        "error": "outbound_facts_blocked:" + ",".join(facts_res["safe_reasons"]),
                        "code": "outbound_facts_blocked",
                        "reasons": facts_res["safe_reasons"],
                    }
                idem = str(payload.get("idempotency_key") or "").strip() or make_idempotency_key(
                    profile.channel_basic_id,
                    cid,
                    hashlib.sha256("\n".join(bubbles).encode("utf-8")).hexdigest()[:16],
                    utc_now_iso()[:16],
                )
                try:
                    out_id, created = outbox.enqueue(
                        idempotency_key=idem,
                        recipient_id=cid,
                        recipient_display_name=dname,
                        message_kind="care_reply",
                        payload=[{"type": "text", "text": b} for b in bubbles],
                        reply_token=None,
                        channel_basic_id=profile.channel_basic_id,
                        author=None,
                        customer_text=customer_text,
                        facts_mode=None,
                    )
                except OutboundFactsBlockedError as exc:
                    self.notify_coo_fn(
                        f"[LuNar outbound_facts BLOCKED -> COS · channel={exc.channel}] "
                        f"reasons={','.join(exc.reasons)}"
                    )
                    return 422, {
                        "ok": False,
                        "error": str(exc),
                        "code": "outbound_facts_blocked",
                        "reasons": list(exc.reasons),
                    }
                care_runner.mark_care_standby(
                    conn,
                    customer_id=cid,
                    display_name=dname,
                    last_preview=bubbles[-1],
                )
            finally:
                conn.close()

            if check_dota2 and drain_live and self.dota2_check_fn():
                return 202, {
                    "ok": True,
                    "queued": True,
                    "outbox_id": out_id,
                    "created": created,
                    "delivery": "deferred_dota2_running",
                }

            drain_res = None
            if drain_live:
                with _WINBOX_9285_SINGLE_WRITER_LOCK:
                    drain_res = self.drain_fn(
                        db_path=db_path,
                        live=True,
                        coo_box=self.coo_box,
                        account_slug=channel,
                    )
            return 200, {
                "ok": True,
                "queued": True,
                "outbox_id": out_id,
                "created": created,
                "drain": drain_res,
            }

        # 5. Bounded 24/7 Unified Single-Writer Dispatchers & Cron Sweep Trigger
        if m == "POST" and path == "/internal/lunar/line-oa/dispatch":
            return self._dispatch_unified_line_oa(payload)

        if m == "POST" and path == "/internal/lunar/tiktok/dispatch":
            return self._dispatch_unified_tiktok(payload)

        if m == "POST" and path == "/internal/lunar/cron/sweep":
            target = str(payload.get("target") or "").strip()
            if target not in ALLOWED_SWEEP_TARGETS:
                return 422, {"ok": False, "error": f"target must be one of {sorted(ALLOWED_SWEEP_TARGETS)}", "code": "invalid_sweep_target"}
            live_send = bool(payload.get("live_send", True))
            res = self.sweep_fn(target, live_send=live_send)
            return (200 if res.get("ok") else 502), res

        # 6. COS Supervision: Escalation & Staged Skill Proposals (`COS AGY + COS Claude`)
        if m == "POST" and path == "/internal/lunar/coo/escalate":
            channel = str(payload.get("channel") or "mooniex").strip()
            cid = str(payload.get("customer_id") or "").strip()
            dname = str(payload.get("display_name") or cid).strip()
            reason = str(payload.get("reason") or "").strip()
            latest_msg = str(payload.get("latest_message") or "").strip()
            shot = str(payload.get("screenshot_path") or "").strip()
            if not cid or not reason:
                return 422, {"ok": False, "error": "customer_id and reason required", "code": "missing_fields"}
            alert_body = (
                f"[LuNar Agno Escalation -> COS · channel={channel} · {dname} ({cid})]\n"
                f"Reason: {reason[:500]}\n"
                + (f"Customer Message: {latest_msg[:400]}\n" if latest_msg else "")
                + (f"Screenshot: {shot}\n" if shot else "")
            ).strip()
            delivered = bool(self.notify_coo_fn(alert_body))
            return 200, {"ok": True, "delivered": delivered, "coo_box": self.coo_box}

        if m == "POST" and path == "/internal/lunar/coo/propose-skill":
            sname = str(payload.get("skill_name") or "").strip()
            channel = str(payload.get("channel") or "mooniex").strip()
            cquestion = str(payload.get("customer_question") or "").strip()
            prule = str(payload.get("proposed_rule") or "").strip()
            rationale = str(payload.get("rationale") or "").strip()
            if sname not in ALLOWED_SKILLS:
                return 422, {"ok": False, "error": "skill_name not in allowlist", "code": "invalid_skill_name"}
            if not cquestion or not prule:
                return 422, {"ok": False, "error": "customer_question and proposed_rule required", "code": "missing_fields"}
            now_iso = utc_now_iso()
            with open_proposals_db(self.proposals_db) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO lunar_skill_proposals(
                        skill_name, channel, customer_question, proposed_rule, rationale, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending_coo_review', ?)
                    """,
                    (sname, channel[:40], cquestion[:1000], prule[:3000], rationale[:1000], now_iso),
                )
                prop_id = int(cur.lastrowid or 0)
            notify_body = (
                f"[LuNar Skill Proposal #{prop_id} -> COO Review Required]\n"
                f"- Target Skill: {sname}\n"
                f"- Channel: {channel}\n"
                f"- Customer Question: {cquestion[:300]}\n"
                f"- Proposed Rule: {prule[:500]}\n"
                f"- Status: pending_coo_review (live SKILL.md untouched until COS approves)"
            )
            notified = bool(self.notify_coo_fn(notify_body))
            return 201, {
                "ok": True,
                "proposal_id": prop_id,
                "status": "pending_coo_review",
                "coo_notified": notified,
            }

        if m == "GET" and path == "/internal/lunar/coo/skill-proposals":
            status_filter = (query.get("status") or [""])[0].strip()
            with open_proposals_db(self.proposals_db) as conn:
                if status_filter:
                    rows = conn.execute(
                        "SELECT * FROM lunar_skill_proposals WHERE status=? ORDER BY id DESC LIMIT 50",
                        (status_filter,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM lunar_skill_proposals ORDER BY id DESC LIMIT 50"
                    ).fetchall()
            return 200, {"ok": True, "data": [dict(r) for r in rows]}

        if m == "POST" and path == "/internal/lunar/coo/review-skill-proposal":
            prop_id = int(payload.get("proposal_id") or 0)
            decision = str(payload.get("decision") or "").strip().lower()
            reviewer = str(payload.get("reviewer") or "coo").strip()[:80]
            note = str(payload.get("note") or "").strip()[:500]
            if prop_id <= 0 or decision not in ("approve", "reject"):
                return 422, {"ok": False, "error": "proposal_id and decision (approve|reject) required", "code": "invalid_review"}
            new_status = "approved" if decision == "approve" else "rejected"
            with open_proposals_db(self.proposals_db) as conn:
                updated = conn.execute(
                    """
                    UPDATE lunar_skill_proposals
                    SET status=?, reviewer=?, review_note=?, reviewed_at=?
                    WHERE id=?
                    """,
                    (new_status, reviewer, note, utc_now_iso(), prop_id),
                ).rowcount
            if not updated:
                return 404, {"ok": False, "error": "proposal_not_found", "code": "not_found"}
            return 200, {"ok": True, "proposal_id": prop_id, "status": new_status}

        # 7. MoonieX Central CRM v1 Endpoints (`POST /internal/crm/upsert-turn` & `GET /internal/crm/summary`)
        if m == "POST" and path == "/internal/crm/upsert-turn":
            puid = str(payload.get("platform_user_id") or "").strip()
            if not puid:
                return 422, {"ok": False, "error": "platform_user_id required", "code": "missing_platform_user_id"}
            try:
                crm_res = self.crm_store.upsert_turn(payload)
            except ValueError as exc:
                return 422, {"ok": False, "error": str(exc), "code": "invalid_crm_payload"}
            except Exception as exc:
                return 502, {"ok": False, "error": f"crm_upsert_failed:{type(exc).__name__}", "code": "crm_db_error"}
            return 200, crm_res

        if m == "GET" and path in ("/internal/crm/summary", "/internal/crm/report"):
            c_slug = (query.get("channel_slug") or [""])[0].strip()
            plat = (query.get("platform") or [""])[0].strip()
            try:
                sum_res = self.crm_store.summary(channel_slug=c_slug, platform=plat)
            except Exception as exc:
                return 502, {"ok": False, "error": f"crm_summary_failed:{type(exc).__name__}", "code": "crm_db_error"}
            return 200, sum_res

        # 8. Channel Video Catalog Read-Only & Sync Endpoints (`GET /internal/lunar/channel-videos` & `POST /internal/lunar/channel-videos/sync`)
        if m == "GET" and path == "/internal/lunar/channel-videos":
            c_slug = (query.get("channel") or query.get("channel_slug") or ["black_liquidity"])[0].strip().lower() or "black_liquidity"
            raw_limit = (query.get("limit") or ["100"])[0]
            try:
                limit_n = max(1, min(500, int(raw_limit)))
            except ValueError:
                limit_n = 100
            videos = self.video_catalog_store.list_videos(c_slug, limit=limit_n)
            return 200, {
                "ok": True,
                "channel": c_slug,
                "count": len(videos),
                "data": videos,
            }

        if m == "POST" and path == "/internal/lunar/channel-videos/sync":
            c_slug = str(payload.get("channel") or payload.get("channel_slug") or "black_liquidity").strip().lower() or "black_liquidity"
            use_browser = bool(payload.get("use_studio_browser", True))
            run_ocr = bool(payload.get("run_vision_ocr", True))
            sync_fn = self.video_sync_fn or sync_channel_videos
            try:
                with _CONTABO_9282_SINGLE_WRITER_LOCK:
                    s_res = sync_fn(
                        self.video_catalog_store,
                        channel_slug=c_slug,
                        comment_ledger_path=ROOT / "state" / "bl-comment-reply" / "ledger.sqlite3",
                        use_studio_browser=use_browser,
                        run_vision_ocr=run_ocr,
                    )
            except Exception as exc:
                return 502, {"ok": False, "error": f"video_catalog_sync_failed:{type(exc).__name__}", "code": "video_sync_error"}
            return (200 if s_res.get("ok", True) else 502), s_res

        if m == "POST" and path == "/internal/lunar/watchdog/run":
            from tools.lunar_goal_watchdog import run_goal_watchdog

            live_send = bool(payload.get("live_send", True))
            limit = max(1, min(100, int(payload.get("limit") or 25)))
            hold_rebate = bool(payload.get("hold_mooniex_rebate_cases", _hold_mooniex_rebate_env_default()))
            wf_fn = self.goal_watchdog_fn or run_goal_watchdog
            try:
                wd_res = wf_fn(
                    self.crm_store,
                    limit=limit,
                    # The LINE and TikTok sweeps already send the follow-ups; a run that sends them too must ask for it.
                    checks_only=bool(payload.get("checks_only", True)),
                    live_send=live_send,
                    hold_mooniex_rebate_cases=hold_rebate,
                    notify_coo_fn=self.notify_coo_fn,
                )
            except Exception as exc:
                _log_traceback("watchdog run", exc)
                return 502, {"ok": False, "error": f"watchdog_failed:{type(exc).__name__}", "code": "watchdog_error"}
            return (200 if wd_res.get("ok", True) else 502), wd_res

        return 404, {"ok": False, "error": f"route_not_found:{m}:{path}", "code": "not_found"}


def _log_traceback(what: str, exc: BaseException) -> None:
    """Exception type and stack frames only: messages can carry customer data."""
    sys.stderr.write(
        f"[lunar-gateway] {what} failed: {type(exc).__name__}\n"
        + "".join(traceback.format_tb(exc.__traceback__))
    )


def make_http_handler(service: LunarGatewayService) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            # Quiet structured log without leaking headers or query tokens
            sys.stderr.write(f"[lunar-gateway] {self.command} {self.path.split('?')[0]}\n")

        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body: dict[str, Any] = {}
            if length > 0:
                raw = self.rfile.read(min(length, 2_000_000))
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                    if isinstance(parsed, dict):
                        body = parsed
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "invalid_json", "code": "bad_json"})
                    return
            hdrs = {k: v for k, v in self.headers.items()}
            try:
                status, resp = service.dispatch(self.command, self.path, hdrs, body)
            except Exception as exc:  # noqa: BLE001 -- answer the caller, never drop the connection
                _log_traceback(f"{self.command} {self.path.split('?')[0]}", exc)
                status, resp = 500, {"ok": False, "error": f"internal:{type(exc).__name__}", "code": "internal_error"}
            self._send_json(status, resp)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802
            self._handle()

        def do_POST(self) -> None:  # noqa: N802
            self._handle()

    return _Handler


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="CTO Bounded LuNar Tool Gateway API")
    p.add_argument("--host", default=os.environ.get("LUNAR_GATEWAY_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("LUNAR_GATEWAY_PORT", "18790")))
    p.add_argument("--key-file", default=str(DEFAULT_GATEWAY_KEY_FILE))
    p.add_argument("--proposals-db", default=str(DEFAULT_PROPOSALS_DB))
    p.add_argument("--cos-box", "--coo-box", dest="cos_box", default=os.environ.get("LUNAR_COS_BOX") or os.environ.get("LUNAR_COO_BOX", DEFAULT_COS_AGY_BOX))
    p.add_argument("--verify-activation", nargs=2, metavar=("BROKER", "ACCOUNT_ID"), default=None,
                   help="read-only 3-state IB activation check (xm|exness <account_id>); prints sanitized JSON and exits")
    args = p.parse_args(argv)

    if args.verify_activation:
        from lib.ib_activation import classify_ib_activation

        verdict = classify_ib_activation(args.verify_activation[0], args.verify_activation[1])
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
        return 0 if verdict.get("ok") else 1

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"Refusing non-loopback bind host {args.host!r} for internal LuNar Gateway")

    api_key = load_or_create_gateway_key(Path(args.key_file))
    svc = LunarGatewayService(
        api_key=api_key,
        proposals_db=Path(args.proposals_db),
        coo_box=args.cos_box,
    )
    server = ThreadingHTTPServer((args.host, args.port), make_http_handler(svc))
    sys.stderr.write(f"[lunar-gateway] listening on http://{args.host}:{args.port} (cos={args.cos_box})\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
