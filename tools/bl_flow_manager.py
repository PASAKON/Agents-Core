#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MoonieX Poster — Shared Multi-Channel Smart Queue (16:00 Anchor), 3-Mode Date Card, 03:00 Date Sync & HTTP API.

Implements CEO Rulings Q-20261122-1706-dd92, Q-20261217-2055-46fa, and Q-20261217-2137-16e7:
1. 4-Option Final Video Review Card (1 Card per Clip):
   - Option 1: 'อนุมัติ · ทันที (โพสต์ภายในวันนี้ AI จัดสล็อตไวที่สุดให้)'
   - Option 2: 'อนุมัติ · ตามคิว (เอาไปต่อท้ายสุด เวลาหลัก 16:00 น.)'
   - Option 3: 'อนุมัติ · ระบุวันที่เอง (พิมพ์เฉพาะตัวเลขวันในช่องคอมเมนต์)'
   - Option 4: 'ขอแก้ไขเนื้อหา / ตัดใหม่'
2. Smart Numeric Date Parser (1..31) + Ask-Again Safety Card (never guesses on >31, mixed text, empty, or 5/5 full).
3. Primary 16:00 Asia/Bangkok Anchor + Dynamic Anti-Spam Spacing (Max 5 clips/day) + Urgent Insert Non-Disruption.
4. Top-Right HEADER_DATE 00:00-03:00 Grace Window + $0 Auto Re-render Hook / Editor Wake before API release.
5. Platform Split:
   - YouTube (@blackliquidityth) & Facebook (facebook.com/blackliquidity): automated API publish at assigned slot.
   - TikTok: Draft (SEND_TO_USER_INBOX within 5-slot/24h Snowflake ledger) + PURE 4-hashtag Cover+Description in
     Telegram (zero schedule clutter in caption) + explicit queue order & recommended post time in MoonieX Poster Gmail
     and /run Live Queue.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

for env_file in ('/home/secretary/.secretary.env', '/etc/mooniex/secretary-secrets.env'):
    p = Path(env_file)
    if p.is_file():
        for line in p.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            if line.startswith('export '):
                line = line[len('export '):].strip()
            k, v = line.split('=', 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v

_REPO_CANDIDATE = Path(__file__).resolve().parents[1]
AGENTS_CORE = _REPO_CANDIDATE if (_REPO_CANDIDATE / 'tools' / 'poster_smart_queue.py').is_file() else Path('/opt/MoonieXHQ/Agents/Core')
if str(AGENTS_CORE) not in sys.path:
    sys.path.insert(0, str(AGENTS_CORE))
from lib.telegram_out import send_to_ceo
from tools.poster_smart_queue import (
    ASK_AGAIN_DATE_OPTIONS,
    BANGKOK_TZ,
    DayFullError,
    REVIEW_CARD_OPTIONS,
    ScheduledClip,
    format_header_date_en,
    format_short_date_en,
    format_thai_slot_summary,
    needs_header_date_rerender,
    parse_review_card_decision,
    parse_smart_day_number,
    parse_stamped_date,
    patch_edit_kit_header_date,
    plan_smart_schedule,
)

QUEUE_DIR = Path('/opt/MoonieXHQ/Work/bl-tiktok-queue')
QUEUE_DB = QUEUE_DIR / 'bl_queue.db'
CONSOLE_DATA_DIR = Path('/opt/MoonieXHQ/Projects/MoonieX/Console/data')
CONSOLE_DB_URI = f'file:{CONSOLE_DATA_DIR / "console.db"}?mode=ro'
MAIL_OUTBOX = CONSOLE_DATA_DIR / 'run-mail-outbox.jsonl'
MAIL_CURSOR = CONSOLE_DATA_DIR / 'run-mail-cursor.json'
CEO_GMAIL = 'pass.gob1@gmail.com'

AGY_CONV_UUID = '1ec08f78-528c-484f-be60-038384d3be35'
ORG_PYTHON = str(AGENTS_CORE / 'scripts' / 'hub' / 'org-python.sh')
ASK_RUN = str(AGENTS_CORE / 'tools' / 'ask_run.py')
TIKTOK_POST = str(AGENTS_CORE / 'tools' / 'tiktok_post.py')
SEND_TO_AGY = str(AGENTS_CORE / 'tools' / 'send_to_agy.py')
INFISICAL_SETUP = str(AGENTS_CORE / 'tools' / 'infisical_setup.py')
YT_TOOL = str(AGENTS_CORE / 'tools' / 'yt_jadetally.py')
FB_GRAPH_TOOL = str(AGENTS_CORE / 'tools' / 'fb_page_api.py')
VENV_PYTHON = str(AGENTS_CORE / '.venv' / 'bin' / 'python')

CROSS_PUBLISH_ACCOUNTS = frozenset({'black_liquidity'})
YTFB_RETRY_INTERVAL_S = 600.0

API_HOST = '127.0.0.1'
API_PORT = 8095
TAILNET_HOST = '100.118.171.23'
TAILNET_HTTPS_PORT = 8495
TLS_CERT = Path('/opt/MoonieXHQ/Projects/MoonieX/Console/certs/terminal.mooniex.com.crt')
TLS_KEY = Path('/opt/MoonieXHQ/Projects/MoonieX/Console/certs/terminal.mooniex.com.key')

TIKTOK_WINDOW_S = 86400 + 5
MAX_PENDING_SHARES = 5
STATUS_CHECK_INTERVAL_S = 1200.0
FALLBACK_BACKOFF_S = 1800.0
TIKTOK_ERROR_TAIL_CHARS = 300
TIKTOK_ERROR_LOG_TAIL_CHARS = 500
TIKTOK_RETRY_BASE_S = 300.0
TIKTOK_RETRY_MAX_S = 1800.0
TIKTOK_BLOCKER_THRESHOLD = 3
TIKTOK_BLOCKER_ROLES = ('cmo', 'cto')
COPY_POST_OPTIONS = ('ยืนยันโพสต์ลง TikTok แล้ว', 'ขอแก้ข้อความ/ปกใหม่')
_RECONCILE_BACKOFF: dict[str, float] = {}
_RECONCILE_BACKOFF_S = 300.0
RECONCILE_MAX_AGE_S = 72 * 3600.0
POSTING_GUARD_CONFIG = AGENTS_CORE / 'config' / 'tiktok-posting-guard.yaml'
_HHMM_WINDOW_RE = re.compile(r'^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$')

_SECRET_PATTERNS = (
    (re.compile(r'(?i)(authorization\s*:\s*bearer\s+)\S+'), r'\1[REDACTED]'),
    (re.compile(r'(?i)(authorization\s*:\s*)\S+'), r'\1[REDACTED]'),
    (re.compile(r'(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+'), r'\1[REDACTED]'),
    (re.compile(r'\bbot\d+:[A-Za-z0-9_-]{10,}'), 'bot[REDACTED]'),
    (re.compile(r'\b(?:act|rft)\.[A-Za-z0-9._~+/=-]+'), '[REDACTED_TOKEN]'),
    (
        re.compile(
            r'(?i)("(?:access_token|refresh_token|id_token|client_secret|api_key|apikey|secret|password|token|key)"\s*:\s*")[^"]*(")'
        ),
        r'\1[REDACTED]\2',
    ),
    (
        re.compile(
            r'(?i)\b(access_token|refresh_token|id_token|client_secret|api_key|apikey|secret|password|token|key)(\s*[:=]\s*["\']?)[^\s"\'&,;}]+'
        ),
        r'\1\2[REDACTED]',
    ),
)


def redact_tiktok_error(text: str, max_chars: int = TIKTOK_ERROR_TAIL_CHARS) -> str:
    """Redact tokens/secrets before returning the trailing max_chars of a TikTok error detail."""
    cleaned = str(text or '')
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if max_chars > 0 and len(cleaned) > max_chars:
        return cleaned[-max_chars:]
    return cleaned


def compute_tiktok_retry_delay(fail_count: int) -> float:
    """300s for failures 1-2; exponential backoff after 3rd failure capped at 1800s (30m)."""
    if fail_count < TIKTOK_BLOCKER_THRESHOLD:
        return TIKTOK_RETRY_BASE_S
    delay = TIKTOK_RETRY_BASE_S * (2 ** (fail_count - TIKTOK_BLOCKER_THRESHOLD + 1))
    return min(TIKTOK_RETRY_MAX_S, delay)


def _parse_simple_yaml_kv(text: str) -> dict:
    """Minimal stdlib YAML mapping reader for clean systemd envs without PyYAML."""
    out: dict = {}
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line or ':' not in line:
            continue
        k, v = line.split(':', 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        low = val.lower()
        if low == 'true':
            out[key] = True
        elif low == 'false':
            out[key] = False
        elif re.fullmatch(r'-?\d+', val):
            out[key] = int(val)
        else:
            out[key] = val
    return out


def load_posting_guard_config(path: Path | None = None) -> dict:
    """Load config/tiktok-posting-guard.yaml (zero hardcoded policy thresholds in Python)."""
    cfg_path = POSTING_GUARD_CONFIG if path is None else path
    try:
        text = cfg_path.read_text(encoding='utf-8')
    except OSError as exc:
        return {'enabled': False, 'blocked_window_bkk': '', 'min_same_channel_gap_minutes': 0, 'error': f'unreadable: {exc}'}
    try:
        import yaml  # noqa: PLC0415
        raw = yaml.safe_load(text) or {}
    except ImportError:
        raw = _parse_simple_yaml_kv(text)
    except Exception as exc:  # noqa: BLE001
        return {'enabled': False, 'blocked_window_bkk': '', 'min_same_channel_gap_minutes': 0, 'error': f'invalid_yaml: {exc}'}
    if not isinstance(raw, dict):
        return {'enabled': False, 'blocked_window_bkk': '', 'min_same_channel_gap_minutes': 0, 'error': 'yaml_root_not_mapping'}
    enabled = bool(raw.get('enabled', False))
    window_str = str(raw.get('blocked_window_bkk') or '').strip()
    try:
        gap_min = int(raw.get('min_same_channel_gap_minutes') or 0)
    except (TypeError, ValueError):
        return {'enabled': False, 'blocked_window_bkk': '', 'min_same_channel_gap_minutes': 0, 'error': 'invalid_gap_minutes'}
    if gap_min < 0:
        return {'enabled': False, 'blocked_window_bkk': '', 'min_same_channel_gap_minutes': 0, 'error': 'negative_gap_minutes'}
    if enabled and window_str and _parse_hhmm_window(window_str) is None:
        return {'enabled': False, 'blocked_window_bkk': '', 'min_same_channel_gap_minutes': 0, 'error': f'invalid_window:{window_str}'}
    return {
        'enabled': enabled,
        'blocked_window_bkk': window_str,
        'min_same_channel_gap_minutes': gap_min,
        'error': '',
    }


def _parse_hhmm_window(spec: str) -> tuple[int, int] | None:
    m = _HHMM_WINDOW_RE.fullmatch(str(spec or '').strip())
    if not m:
        return None
    sh, sm, eh, em = (int(x) for x in m.groups())
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return None
    return sh * 60 + sm, eh * 60 + em


def _blocked_window_exit_ts(dt_bkk: datetime, window_spec: str) -> float | None:
    """Return BKK exit timestamp if dt_bkk falls inside window_spec, else None."""
    parsed = _parse_hhmm_window(window_spec)
    if parsed is None:
        return None
    start_m, end_m = parsed
    if start_m == end_m:
        return None
    cur_m = dt_bkk.hour * 60 + dt_bkk.minute
    end_h, end_min = divmod(end_m, 60)
    if start_m > end_m:
        if cur_m >= start_m:
            end_dt = (dt_bkk + timedelta(days=1)).replace(hour=end_h, minute=end_min, second=0, microsecond=0)
            return end_dt.timestamp()
        if cur_m < end_m:
            end_dt = dt_bkk.replace(hour=end_h, minute=end_min, second=0, microsecond=0)
            return end_dt.timestamp()
    else:
        if start_m <= cur_m < end_m:
            end_dt = dt_bkk.replace(hour=end_h, minute=end_min, second=0, microsecond=0)
            return end_dt.timestamp()
    return None


def _last_live_publish_ts(
    qcon: sqlite3.Connection,
    account: str,
    *,
    exclude_ep: str = '',
    now_f: float,
) -> float:
    """Most recent live auto-post timestamp for `account` at or before `now_f`."""
    last_ts = 0.0
    row = qcon.execute(
        'SELECT MAX(published_ts) FROM bl_completed_log WHERE account = ? AND published_ts > 0 AND published_ts <= ?',
        (account, now_f),
    ).fetchone()
    if row and row[0]:
        last_ts = max(last_ts, float(row[0]))
    for erow in qcon.execute(
        '''
        SELECT ep, scheduled_slot_ts, updated_at FROM bl_episodes
        WHERE account = ? AND (yt_status = 'published' OR fb_status = 'published')
        ''',
        (account,),
    ).fetchall():
        if exclude_ep and str(erow['ep']) == exclude_ep:
            continue
        sts = float(erow['scheduled_slot_ts'] or 0.0)
        if 0.0 < sts <= now_f:
            last_ts = max(last_ts, sts)
        upd = str(erow['updated_at'] or '').strip()
        if upd:
            try:
                uts = datetime.fromisoformat(upd.replace('Z', '+00:00')).timestamp()
                if uts <= now_f:
                    last_ts = max(last_ts, uts)
            except ValueError:
                pass
    return last_ts


def check_posting_guard(
    qcon: sqlite3.Connection,
    row: dict,
    now_f: float | None = None,
    *,
    config_path: Path | None = None,
) -> tuple[bool, str, float]:
    """Return (allowed, reason, next_allowed_ts) for live publish/auto-post of `row`."""
    cur = time.time() if now_f is None else float(now_f)
    if bool(int(row.get('ceo_override') or 0)):
        return True, 'ceo_override', cur
    if str(row.get('approval_mode') or '').strip().lower() == 'urgent':
        return True, 'ceo_override_urgent', cur

    cfg = load_posting_guard_config(config_path)
    if cfg['error']:
        return False, f"posting_guard_config_error:{cfg['error']}", cur + 300.0
    if not cfg['enabled']:
        return True, 'guard_disabled', cur

    dt_bkk = datetime.fromtimestamp(cur, tz=BANGKOK_TZ)
    window_spec = cfg['blocked_window_bkk']
    if window_spec:
        exit_ts = _blocked_window_exit_ts(dt_bkk, window_spec)
        if exit_ts is not None:
            return False, f'blocked_window_bkk:{window_spec}', exit_ts

    gap_min = int(cfg['min_same_channel_gap_minutes'])
    if gap_min > 0:
        account = (row.get('account') or 'black_liquidity').strip().lower()
        ep = str(row.get('ep') or '')
        last_ts = _last_live_publish_ts(qcon, account, exclude_ep=ep, now_f=cur)
        gap_s = gap_min * 60.0
        if last_ts > 0.0 and (cur - last_ts) < gap_s:
            next_ts = last_ts + gap_s
            if window_spec:
                next_dt_bkk = datetime.fromtimestamp(next_ts, tz=BANGKOK_TZ)
                exit_ts = _blocked_window_exit_ts(next_dt_bkk, window_spec)
                if exit_ts is not None:
                    next_ts = exit_ts
            elapsed_min = int(max(0.0, cur - last_ts) // 60)
            return False, f'min_same_channel_gap:{elapsed_min}m<{gap_min}m', next_ts

    return True, 'allowed', cur


def _send_blocker_via_mailbox(role: str, subject: str, body: str) -> bool:
    """Write a `system/tiktok-poster` blocker letter directly and wake the active session.

    Mirrors tools/content_intake_wake.py: never calls send_to_cxo and never spoofs a role.
    Raises ImportError if org modules cannot be imported in the caller's environment.
    """
    if str(AGENTS_CORE) not in sys.path:
        sys.path.insert(0, str(AGENTS_CORE))
    from lib import mailbox
    from tools import agent_transport, mail_wake

    sid = agent_transport._active_session_id(role)
    if not sid:
        print(f'[poster] blocker letter -> {role}: no active session', flush=True)
        return False
    try:
        mailbox.send(
            role,
            sid,
            body,
            'system',
            'tiktok-poster',
            kind='blocker',
            subject=subject,
        )
    except Exception as exc:  # noqa: BLE001
        print(f'[poster] blocker letter -> {role} write failed: {type(exc).__name__}', flush=True)
        return False
    try:
        mail_wake.wake(f'{role}-{sid}', 'TIKTOK-POSTER')
    except Exception as exc:  # noqa: BLE001
        print(f'[poster] blocker letter -> {role} wake failed: {type(exc).__name__}', flush=True)
    return True


def send_blocker_letter(role: str, subject: str, body: str) -> bool:
    """Deliver one sanitized blocker letter as `system/tiktok-poster` (daemon-safe).

    Tries in-process mailbox.send + mail_wake.wake first. If importing org modules fails
    in the daemon environment (e.g. missing venv deps or path), falls back to invoking this
    script's `send-blocker` subcommand via ORG_PYTHON with the body on stdin.
    """
    if role not in TIKTOK_BLOCKER_ROLES:
        print(f'[poster] blocker letter refused invalid role: {role!r}', flush=True)
        return False
    try:
        return _send_blocker_via_mailbox(role, subject, body)
    except ImportError as exc:
        print(
            f'[poster] blocker letter -> {role}: in-process import failed '
            f'({type(exc).__name__}: {exc}), falling back to ORG_PYTHON',
            flush=True,
        )
    env = os.environ.copy()
    env.setdefault('HOME', '/root')
    cmd = [
        'bash',
        ORG_PYTHON,
        str(Path(__file__).resolve()),
        'send-blocker',
        '--role',
        role,
        '--subject',
        subject,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(AGENTS_CORE),
            env=env,
            input=body,
            text=True,
            capture_output=True,
            timeout=30,
        )
        ok = proc.returncode == 0
        print(
            f'[poster] blocker letter fallback -> {role}: rc={proc.returncode} '
            f'out={proc.stdout.strip()[:120]} err={proc.stderr.strip()[:120]}',
            flush=True,
        )
        return ok
    except Exception as exc:  # noqa: BLE001
        print(f'[poster] blocker letter fallback -> {role} failed: {type(exc).__name__}', flush=True)
        return False

STATUS_FETCH_URL = 'https://open.tiktokapis.com/v2/post/publish/status/fetch/'
BKK_TZ = timezone(timedelta(hours=7))
THAI_MONTHS = ('', 'ม.ค.', 'ก.พ.', 'มี.ค.', 'เม.ย.', 'พ.ค.', 'มิ.ย.', 'ก.ค.', 'ส.ค.', 'ก.ย.', 'ต.ค.', 'พ.ย.', 'ธ.ค.')

LIVE_QUEUE_STATES = (
    'SCHEDULED_SLOT',
    'QUEUED_FOR_TIKTOK_SLOT',
    'AWAITING_DATE_RERENDER',
    'WAIT_DATE_CONFIRM',
    'PUBLISHING',
    'DELIVERED_CLEANING',
    'AWAITING_YTFB_ONLY',
)

CHANNEL_LABELS = {
    'black_liquidity': 'Black Liquidity',
    'mypasakon': 'MyPasakon',
    'trader_uncut': 'Trader Uncut',
    'ilag': 'ILAG',
    'khaohom': 'KhaoHom',
}

BRAND_HASHTAGS = {
    'black_liquidity': '#blackliquidity',
    'mypasakon': '#mypasakon',
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def now_bkk() -> datetime:
    return datetime.now(BANGKOK_TZ)


def ts_to_iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def ts_to_thai_bkk(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, tz=BKK_TZ)
    return f'{dt.day} {THAI_MONTHS[dt.month]} {dt.strftime("%H:%M:%S")} น.'


def extract_tiktok_server_ts(publish_id: str) -> int:
    m = re.search(r'v2\.(\d+)', publish_id or '')
    if m:
        ts = int(m.group(1)) >> 32
        if 1_700_000_000 < ts < 2_500_000_000:
            return ts
    return int(time.time())


def channel_display_name(row: dict) -> str:
    explicit = (row.get('channel_label') or '').strip()
    if explicit:
        return explicit
    acc = (row.get('account') or 'black_liquidity').strip().lower()
    if acc in CHANNEL_LABELS:
        return CHANNEL_LABELS[acc]
    return (row.get('project') or acc).strip()


def format_ep_label(ep: str) -> str:
    m = re.fullmatch(r'EP\.?(\d+)', ep.strip(), flags=re.IGNORECASE)
    return f'EP.{int(m.group(1))}' if m else ep.strip()


def validate_hashtags(account: str, description: str) -> tuple[bool, str]:
    tags = re.findall(r'#[A-Za-z0-9_\u0E00-\u0E7F]+', description or '')
    if len(tags) > 4:
        return False, f'TikTok AI description allows max 4 hashtags (Slot #5 reserved for CEO), got {len(tags)}: {tags}'
    if len(tags) == 0:
        return False, 'Description must include at least 1 brand hashtag'
    expected_first = BRAND_HASHTAGS.get(account.lower())
    if expected_first and tags[0].lower() != expected_first.lower():
        return False, f'First hashtag for {account} must be {expected_first} (got {tags[0]})'
    return True, f'{len(tags)} hashtags valid ({tags[0]} first)'


def get_db() -> sqlite3.Connection:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(QUEUE_DB), timeout=30.0)
    con.row_factory = sqlite3.Row
    con.execute('''
        CREATE TABLE IF NOT EXISTS bl_episodes (
            account TEXT NOT NULL DEFAULT 'black_liquidity',
            ep TEXT NOT NULL,
            project TEXT NOT NULL DEFAULT 'BlackLiquidity',
            channel_label TEXT DEFAULT '',
            wake_target TEXT DEFAULT '',
            date_label TEXT NOT NULL,
            short_date TEXT NOT NULL,
            title TEXT NOT NULL,
            video_file TEXT NOT NULL,
            cover_file TEXT NOT NULL,
            tiktok_caption TEXT NOT NULL,
            description TEXT NOT NULL,
            state TEXT NOT NULL,
            stage1_card_id TEXT,
            stage2_card_id TEXT,
            publish_id TEXT,
            revision_note TEXT,
            updated_at TEXT NOT NULL,
            next_retry_ts REAL DEFAULT 0,
            PRIMARY KEY (account, ep)
        )
    ''')
    cols = {r[1] for r in con.execute('PRAGMA table_info(bl_episodes)').fetchall()}
    migrations = [
        ('channel_label', "TEXT DEFAULT ''"),
        ('wake_target', "TEXT DEFAULT ''"),
        ('wake_host', "TEXT DEFAULT 'mac'"),
        ('wake_box', "TEXT DEFAULT ''"),
        ('content_hash', "TEXT DEFAULT ''"),
        ('tiktok_only', 'INTEGER DEFAULT 0'),
        ('yt_status', "TEXT DEFAULT ''"),
        ('yt_video_id', "TEXT DEFAULT ''"),
        ('yt_url', "TEXT DEFAULT ''"),
        ('fb_status', "TEXT DEFAULT ''"),
        ('fb_video_id', "TEXT DEFAULT ''"),
        ('fb_url', "TEXT DEFAULT ''"),
        ('ytfb_next_retry_ts', 'REAL DEFAULT 0'),
        ('approval_mode', "TEXT DEFAULT ''"),
        ('scheduled_slot_ts', 'REAL DEFAULT 0'),
        ('slot_date_bkk', "TEXT DEFAULT ''"),
        ('slot_time_bkk', "TEXT DEFAULT ''"),
        ('slot_index_in_day', 'INTEGER DEFAULT 1'),
        ('slot_total_in_day', 'INTEGER DEFAULT 1'),
        ('stamped_date', "TEXT DEFAULT ''"),
        ('rerender_cmd', "TEXT DEFAULT ''"),
        ('edit_kit_dir', "TEXT DEFAULT ''"),
        ('is_evergreen', 'INTEGER DEFAULT 1'),
        ('historical_backlog', 'INTEGER DEFAULT 0'),
        ('date_confirm_card_id', "TEXT DEFAULT ''"),
        ('rerender_woken_for_date', "TEXT DEFAULT ''"),
        ('tiktok_notified', 'INTEGER DEFAULT 0'),
        ('stage3_card_id', "TEXT DEFAULT ''"),
        ('stage1_note', "TEXT DEFAULT ''"),
        ('stage1_comment_images', "TEXT DEFAULT ''"),
        ('tiktok_fail_count', 'INTEGER DEFAULT 0'),
        ('tiktok_blocker_cmo_sent', 'INTEGER DEFAULT 0'),
        ('tiktok_blocker_cto_sent', 'INTEGER DEFAULT 0'),
        ('ceo_override', 'INTEGER DEFAULT 0'),
    ]
    for col_name, col_spec in migrations:
        if col_name not in cols:
            con.execute(f'ALTER TABLE bl_episodes ADD COLUMN {col_name} {col_spec}')

    con.execute('''
        CREATE TABLE IF NOT EXISTS bl_completed_log (
            account TEXT,
            ep TEXT,
            publish_id TEXT,
            cleaned_at TEXT,
            yt_url TEXT DEFAULT '',
            fb_url TEXT DEFAULT '',
            slot_date_bkk TEXT DEFAULT '',
            slot_time_bkk TEXT DEFAULT '',
            published_ts REAL DEFAULT 0
        )
    ''')
    comp_cols = {r[1] for r in con.execute('PRAGMA table_info(bl_completed_log)').fetchall()}
    for c_name, c_spec in (
        ('yt_url', "TEXT DEFAULT ''"),
        ('fb_url', "TEXT DEFAULT ''"),
        ('slot_date_bkk', "TEXT DEFAULT ''"),
        ('slot_time_bkk', "TEXT DEFAULT ''"),
        ('published_ts', 'REAL DEFAULT 0'),
        ('copy_post_card_id', "TEXT DEFAULT ''"),
    ):
        if c_name not in comp_cols:
            con.execute(f'ALTER TABLE bl_completed_log ADD COLUMN {c_name} {c_spec}')

    con.execute('''
        CREATE TABLE IF NOT EXISTS tiktok_slot_ledger (
            account TEXT NOT NULL,
            publish_id TEXT NOT NULL PRIMARY KEY,
            ep TEXT DEFAULT '',
            uploaded_ts INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'SEND_TO_USER_INBOX',
            checked_ts REAL DEFAULT 0,
            copy_post_card_id TEXT DEFAULT ''
        )
    ''')
    ledger_cols = {r[1] for r in con.execute('PRAGMA table_info(tiktok_slot_ledger)').fetchall()}
    if 'copy_post_card_id' not in ledger_cols:
        con.execute("ALTER TABLE tiktok_slot_ledger ADD COLUMN copy_post_card_id TEXT DEFAULT ''")
    con.commit()
    return con


def record_tiktok_slot_copy_card(qcon: sqlite3.Connection, publish_id: str, card_id: str) -> None:
    if not publish_id or not card_id:
        return
    qcon.execute(
        'UPDATE tiktok_slot_ledger SET copy_post_card_id = ? WHERE publish_id = ?',
        (str(card_id).strip(), str(publish_id).strip()),
    )
    qcon.commit()


def record_tiktok_slot(qcon: sqlite3.Connection, account: str, publish_id: str, ep: str = '') -> None:
    if not publish_id:
        return
    uts = extract_tiktok_server_ts(publish_id)
    qcon.execute(
        '''
        INSERT INTO tiktok_slot_ledger (account, publish_id, ep, uploaded_ts, status, checked_ts)
        VALUES (?, ?, ?, ?, 'SEND_TO_USER_INBOX', ?)
        ON CONFLICT(publish_id) DO UPDATE SET
            account=excluded.account,
            ep=CASE WHEN excluded.ep != '' THEN excluded.ep ELSE tiktok_slot_ledger.ep END,
            uploaded_ts=excluded.uploaded_ts
        ''',
        (account, publish_id, ep, uts, time.time()),
    )
    qcon.commit()


def session_for_ep(account: str, ep: str) -> str:
    acc_slug = re.sub(r'[^a-z0-9]+', '', account.lower())[:6]
    ep_slug = re.sub(r'[^a-z0-9]+', '', ep.lower())
    return f'project_head-1ec-{acc_slug}-{ep_slug}'


def drain_ep_inbox(account: str, ep: str) -> None:
    for box_name in (session_for_ep(account, ep), f'project_head-blflow-{ep.lower()}'):
        box = AGENTS_CORE / 'state' / 'inbox' / box_name
        if box.is_dir():
            for f in box.glob('*.json'):
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass


def ensure_fresh_tiktok_token(account: str, force: bool = False) -> tuple[bool, str]:
    tok_file = AGENTS_CORE / 'state' / 'tiktok' / f'tokens-{account}.json'
    need_refresh = force
    if not need_refresh and tok_file.is_file():
        try:
            tdata = json.loads(tok_file.read_text(encoding='utf-8'))
            exp_at = float(tdata.get('expires_at') or 0)
            if exp_at - time.time() < 3600:
                need_refresh = True
        except Exception:
            need_refresh = True
    if not need_refresh:
        return True, 'token_valid'
    rproc = subprocess.run(
        ['bash', ORG_PYTHON, TIKTOK_POST, 'refresh', '--account', account],
        cwd=str(AGENTS_CORE), text=True, capture_output=True,
    )
    out = ((rproc.stdout or '') + '\n' + (rproc.stderr or '')).strip()
    return (rproc.returncode == 0), out


def refresh_active_slot_statuses(qcon: sqlite3.Connection, account: str, min_age_s: float = STATUS_CHECK_INTERVAL_S) -> None:
    now = time.time()
    cutoff = int(now) - TIKTOK_WINDOW_S
    active = [
        dict(r) for r in qcon.execute(
            '''
            SELECT publish_id, checked_ts FROM tiktok_slot_ledger
            WHERE account = ? AND status = 'SEND_TO_USER_INBOX' AND uploaded_ts > ?
            ORDER BY uploaded_ts ASC
            ''',
            (account, cutoff),
        ).fetchall()
    ]
    stale = [r for r in active if (now - float(r.get('checked_ts') or 0)) >= min_age_s]
    if not stale:
        return

    tok_ok, _ = ensure_fresh_tiktok_token(account, force=False)
    if not tok_ok:
        return
    tok_file = AGENTS_CORE / 'state' / 'tiktok' / f'tokens-{account}.json'
    if not tok_file.is_file():
        return
    try:
        access_token = json.loads(tok_file.read_text(encoding='utf-8'))['access_token']
    except Exception:
        return

    for item in stale:
        pid = item['publish_id']
        req = urllib.request.Request(
            STATUS_FETCH_URL,
            data=json.dumps({'publish_id': pid}).encode('utf-8'),
            headers={
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json; charset=UTF-8',
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = json.loads(resp.read().decode('utf-8'))
            new_st = (body.get('data') or {}).get('status') or 'SEND_TO_USER_INBOX'
            qcon.execute(
                'UPDATE tiktok_slot_ledger SET status = ?, checked_ts = ? WHERE publish_id = ?',
                (new_st, time.time(), pid),
            )
            if new_st != 'SEND_TO_USER_INBOX':
                print(f'[poster] {account}: Slot {pid} changed to {new_st} -> freeing pending slot early!', flush=True)
        except urllib.error.HTTPError as he:
            if he.code == 401:
                tok_ok2, _ = ensure_fresh_tiktok_token(account, force=True)
                if tok_ok2:
                    access_token = json.loads(tok_file.read_text(encoding='utf-8'))['access_token']
            qcon.execute('UPDATE tiktok_slot_ledger SET checked_ts = ? WHERE publish_id = ?', (time.time(), pid))
        except Exception:
            qcon.execute('UPDATE tiktok_slot_ledger SET checked_ts = ? WHERE publish_id = ?', (time.time(), pid))
    qcon.commit()


def get_active_pending_slots(qcon: sqlite3.Connection, account: str, now: float | None = None) -> list[dict]:
    now_f = time.time() if now is None else now
    cutoff = int(now_f) - TIKTOK_WINDOW_S
    return [
        dict(r) for r in qcon.execute(
            '''
            SELECT publish_id, ep, uploaded_ts, status FROM tiktok_slot_ledger
            WHERE account = ? AND status = 'SEND_TO_USER_INBOX' AND uploaded_ts > ?
            ORDER BY uploaded_ts ASC
            ''',
            (account, cutoff),
        ).fetchall()
    ]


def compute_account_schedule(qcon: sqlite3.Connection, account: str, now: float | None = None) -> tuple[int, dict[str, dict]]:
    """Computes deterministic unlock timestamps for episodes waiting on TikTok's 5-share/24h quota."""
    now_f = time.time() if now is None else now
    active = get_active_pending_slots(qcon, account, now_f)
    active_count = min(MAX_PENDING_SHARES, len(active))

    slots: list[float] = [float(r['uploaded_ts'] + TIKTOK_WINDOW_S) for r in active[:MAX_PENDING_SHARES]]
    while len(slots) < MAX_PENDING_SHARES:
        slots.insert(0, now_f)

    queued_rows = [
        dict(r) for r in qcon.execute(
            '''
            SELECT * FROM bl_episodes
            WHERE account = ? AND state IN ('QUEUED_FOR_TIKTOK_SLOT', 'PUBLISHING', 'DELIVERED_CLEANING')
            ORDER BY CASE WHEN state IN ('PUBLISHING', 'DELIVERED_CLEANING') THEN 0 ELSE 1 END, scheduled_slot_ts ASC, ep ASC
            ''',
            (account,),
        ).fetchall()
    ]

    schedule: dict[str, dict] = {}
    for idx, qrow in enumerate(queued_rows):
        slots.sort()
        ep = qrow['ep']
        if qrow['state'] in ('PUBLISHING', 'DELIVERED_CLEANING'):
            unlock_ts = now_f
        else:
            row_floor = float(qrow.get('next_retry_ts') or 0.0)
            unlock_ts = max(now_f, slots[0], row_floor)
        slots[0] = unlock_ts + TIKTOK_WINDOW_S
        schedule[ep] = {
            'queue_pos': idx + 1,
            'exact_unlock_ts': unlock_ts,
            'unlock_at': ts_to_iso_utc(unlock_ts),
            'unlock_bkk': ts_to_thai_bkk(unlock_ts),
            'remaining_s': max(0, int(round(unlock_ts - now_f))),
            'active_slots_used': active_count,
        }
    return active_count, schedule


def resolve_target_publish_dt_bkk(row: dict, now_f: float | None = None) -> datetime:
    cur = time.time() if now_f is None else now_f
    slot_ts = float(row.get('scheduled_slot_ts') or 0.0)
    eff_ts = slot_ts if slot_ts > cur else cur
    return datetime.fromtimestamp(eff_ts, tz=BANGKOK_TZ)


def build_slot_summary_for_row(row: dict) -> str:
    slot_ts = float(row.get('scheduled_slot_ts') or 0.0)
    idx = int(row.get('slot_index_in_day') or 1)
    tot = int(row.get('slot_total_in_day') or 1)
    if slot_ts > 0:
        dt_bkk = datetime.fromtimestamp(slot_ts, tz=BANGKOK_TZ)
        return format_thai_slot_summary(dt_bkk, idx, tot)
    return ''


def enrich_episode_for_api(row: dict, sched: dict | None, active_used: int) -> dict:
    out = dict(row)
    now_f = time.time()
    acc = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    ch_disp = channel_display_name(row)
    ep_disp = format_ep_label(ep)
    pub_id = str(row.get('publish_id') or '').strip()
    s_date = str(row.get('slot_date_bkk') or '').strip()
    s_time = str(row.get('slot_time_bkk') or '').strip()
    slot_bkk_str = f'{s_date} {s_time}'.strip()
    slot_ts = float(row.get('scheduled_slot_ts') or 0.0)

    out['channel_display'] = ch_disp
    out['ep_display'] = ep_disp
    out['active_slots_used'] = active_used
    out['slot_summary_th'] = build_slot_summary_for_row(row)
    out['publish_id'] = pub_id or None
    out['stage3_card_id'] = str(row.get('stage3_card_id') or '').strip() or None
    out['tiktok_draft_delivered'] = bool(pub_id)
    if should_cross_publish_ytfb(row) and slot_ts > now_f:
        out['ytfb_scheduled_bkk'] = slot_bkk_str or ts_to_thai_bkk(slot_ts)
    else:
        out['ytfb_scheduled_bkk'] = None
    if row.get('state') == 'AWAITING_YTFB_ONLY' and pub_id and slot_ts > now_f:
        out['status_detail_th'] = f'ส่ง TikTok Draft แล้ว ({pub_id}) · รอโพสต์ YT/FB อัตโนมัติ {out["ytfb_scheduled_bkk"]} น.'
    elif pub_id:
        out['status_detail_th'] = f'ส่ง TikTok Draft แล้ว ({pub_id})'
    else:
        out['status_detail_th'] = ''
    out['requester'] = {
        'role': 'project_head',
        'session': session_for_ep(acc, ep),
        'host': 'mac',
        'lane': 'cmo',
        'project': row.get('project') or 'BlackLiquidity',
    }
    if sched:
        out.update(sched)
    elif row.get('state') in ('SCHEDULED_SLOT', 'AWAITING_DATE_RERENDER', 'AWAITING_YTFB_ONLY') and slot_ts > 0:
        out['queue_pos'] = int(row.get('slot_index_in_day') or 1)
        out['exact_unlock_ts'] = slot_ts
        out['unlock_at'] = ts_to_iso_utc(slot_ts)
        out['unlock_bkk'] = ts_to_thai_bkk(slot_ts)
        out['remaining_s'] = max(0, int(round(slot_ts - now_f)))
    else:
        out['queue_pos'] = None
        out['exact_unlock_ts'] = None
        out['unlock_at'] = None
        out['unlock_bkk'] = None
        out['remaining_s'] = None
    return out


def send_mooniex_poster_gmail(
    *,
    channel_name: str,
    account: str,
    ep_disp: str,
    title: str,
    date_label: str,
    slot_summary_th: str = '',
    recommended_slot_bkk: str = '',
    ytfb_deferred_bkk: str = '',
    yt_url: str = '',
    fb_url: str = '',
    card_id: str | None = None,
    replace_card_mail: bool = False,
) -> dict:
    if recommended_slot_bkk:
        subject = f'พร้อมโพสต์! [{channel_name}] {ep_disp} {title} (คิวโพสต์แนะนำ: {recommended_slot_bkk} น.)'
    else:
        subject = f'พร้อมโพสต์! [{channel_name}] {ep_disp} {title}'
    lines = [
        f'ช่อง: {channel_name} (@{account})',
        f'คลิป: {ep_disp} - {title}',
        f'กำหนดลง: {date_label}',
    ]
    if recommended_slot_bkk:
        lines.append(f'คิวโพสต์แนะนำ: {recommended_slot_bkk} น.')
    if slot_summary_th:
        lines.append(f'ลำดับคิว & เวลาโพสต์มือ TikTok: {slot_summary_th}')
    if yt_url or fb_url:
        ytfb_parts = []
        if yt_url:
            ytfb_parts.append(f'YouTube ({yt_url})')
        if fb_url:
            ytfb_parts.append(f'Facebook ({fb_url})')
        lines.append('สถานะ Auto-Post YT/FB: โพสต์อัตโนมัติเรียบร้อย - ' + ' | '.join(ytfb_parts))
    elif ytfb_deferred_bkk:
        lines.append(f'สถานะ Auto-Post YT/FB: รอโพสต์อัตโนมัติตามคิว {ytfb_deferred_bkk} น.')
    if card_id:
        lines.append(f'สถานะ TikTok: ส่ง Video เข้า TikTok Draft แล้ว | คัดลอกโพสต์และปกได้ที่ https://terminal.mooniex.com/run#{card_id}')
    else:
        lines.append('สถานะ TikTok: ส่ง Video เข้า TikTok Draft แล้ว')
    body = '\n'.join(lines)

    thread_id = card_id or f'POSTER-{account}-{ep_disp}-{int(time.time())}'
    entry = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
        'event': 'new',
        'from_name': 'MoonieX Poster',
        'to': CEO_GMAIL,
        'subject': subject,
        'thread_id': thread_id,
        'body': body,
    }
    new_line = (json.dumps(entry, ensure_ascii=False) + '\n').encode('utf-8')

    replaced = False
    if replace_card_mail and card_id and MAIL_OUTBOX.is_file():
        cursor_offset = 0
        if MAIL_CURSOR.is_file():
            try:
                cursor_offset = int(json.loads(MAIL_CURSOR.read_text(encoding='utf-8')).get('offset', 0))
            except Exception:
                cursor_offset = 0
        raw_bytes = MAIL_OUTBOX.read_bytes()
        if len(raw_bytes) > cursor_offset:
            unread_tail = raw_bytes[cursor_offset:].decode('utf-8', errors='replace').splitlines(keepends=True)
            out_tail = []
            for ln in unread_tail:
                if f'"thread_id":"{card_id}"' in ln or f'"thread_id": "{card_id}"' in ln:
                    out_tail.append(new_line.decode('utf-8'))
                    replaced = True
                else:
                    out_tail.append(ln)
            if replaced:
                MAIL_OUTBOX.write_bytes(raw_bytes[:cursor_offset] + ''.join(out_tail).encode('utf-8'))

    if not replaced:
        with open(MAIL_OUTBOX, 'ab') as f:
            f.write(new_line)

    subprocess.run(['systemctl', 'start', 'run-mail-sender.service'], capture_output=True)
    return {'ok': True, 'subject': subject, 'thread_id': thread_id, 'replaced_run_mail': replaced}


_STAGE1_LOCK = threading.RLock()


def resolve_cmo_active_box() -> str:
    """Resolve CMO active mailbox name from state/locks/cmo-active (empty string if missing)."""
    p = AGENTS_CORE / 'state' / 'locks' / 'cmo-active'
    if not p.is_file() or p.is_symlink():
        return ''
    try:
        raw = p.read_text(encoding='utf-8').strip()
    except OSError:
        return ''
    if not raw:
        return ''
    return raw if raw.startswith('cmo-') else f'cmo-{raw}'


def format_timing_post_th(row: dict, now_dt: datetime | None = None) -> str:
    """Short Thai target-time badge for Stage 3 copy_post card (e.g. 'ลง 16:00 น.', 'ลง 19 ธ.ค. 16:00 น.', 'ลงวันนี้ทันที')."""
    slot_ts = float(row.get('scheduled_slot_ts') or 0.0)
    app_mode = str(row.get('approval_mode') or '').strip()
    if slot_ts <= 0:
        return 'ลงวันนี้ทันที'
    cur = now_dt or now_bkk()
    dt_bkk = datetime.fromtimestamp(slot_ts, tz=BANGKOK_TZ)
    if dt_bkk.date() == cur.date():
        if app_mode == 'urgent' and slot_ts <= cur.timestamp():
            return 'ลงวันนี้ทันที'
        return f'ลง {dt_bkk.strftime("%H:%M")} น.'
    return f'ลง {dt_bkk.day} {THAI_MONTHS[dt_bkk.month]} {dt_bkk.strftime("%H:%M")} น.'


def build_stage3_caption_text(row: dict) -> str:
    """Combine Title + Description + 4 Hashtags cleanly (max 2200 chars, no duplicate title)."""
    title = str(row.get('title') or '').strip()
    desc = str(row.get('description') or '').strip()
    if title and desc and not desc.startswith(title):
        combined = f'{title}\n\n{desc}'
    else:
        combined = desc or title
    return combined[:2200]


def build_stage1_why(row: dict) -> str:
    """Format Title + Description + 4 Hashtags in <=4 lines of <=90 chars for Stage 1 review card."""
    title = str(row.get('title') or '').strip()[:88]
    desc = str(row.get('description') or '').strip()
    tags = re.findall(r'#[A-Za-z0-9_\u0E00-\u0E7F]+', desc)
    tags_line = ' '.join(tags[:4])[:88]
    body_lines = [
        ln.strip() for ln in desc.splitlines()
        if ln.strip() and not ln.strip().startswith('#')
    ]
    desc_text = ' '.join(body_lines)
    if desc_text.startswith(title):
        desc_text = desc_text[len(title):].strip()
    out = [title] if title else []
    if desc_text:
        out.append(desc_text[:88])
        if len(desc_text) > 88:
            out.append(desc_text[88:176])
    if tags_line:
        out.append(tags_line)
    return '\n'.join(out[:4]) or title


def raise_stage1_card(row: dict) -> str:
    """Raise the 4-Option Final Video Review Card with BOTH video and cover attached (O-20261226-1936-a1a1)."""
    ep = row['ep']
    account = row.get('account') or 'black_liquidity'
    project = re.sub(r'[^A-Za-z0-9_-]+', '', row.get('project') or 'BlackLiquidity') or 'BlackLiquidity'
    ch_name = channel_display_name(row)
    ep_disp = format_ep_label(ep)
    sdate = row['short_date']
    vpath = QUEUE_DIR / row['video_file']
    cpath = QUEUE_DIR / row['cover_file']
    if not vpath.is_file():
        raise FileNotFoundError(f'Missing video file: {vpath}')

    review_fields = {
        'title': str(row['title'])[:120],
        'duration': sdate,
        'checks': ['Video + Cover attached', '4 hashtags validated'],
    }
    env = os.environ.copy()
    env['AGY_NO_WATCH'] = '1'
    env['RUN_INBOX_URL'] = 'https://terminal.mooniex.com:8443'
    cmd = [
        'bash', ORG_PYTHON, ASK_RUN, 'ask',
        '--host', 'contabo',
        '--session', session_for_ep(account, ep),
        '--role', 'project_head',
        '--project', project,
        '--lane', 'cmo',
        '--template', 'review',
        '--fields', json.dumps(review_fields, ensure_ascii=False),
        '--what', f'ตรวจคลิป [{ch_name}] {ep_disp} ({sdate})'[:40],
        '--does', 'เลือกโหมดโพสต์: ทันทีวันนี้ / ต่อคิว 16:00 น. / พิมพ์เลขวัน 1-31'[:70],
        '--impact', 'YT/FB ยิง API ตามสล็อต | TikTok ส่ง Draft + การ์ดคัดลอกโพสต์ /run'[:70],
        '--question', f'ตรวจคลิป [{ch_name}] {ep_disp} ({sdate}): เลือกโหมดอนุมัติโพสต์ได้เลยครับ'[:88],
        '--media', str(vpath),
    ]
    if cpath.is_file():
        cmd.extend(['--media', str(cpath)])
    cmd.extend([
        '--option', REVIEW_CARD_OPTIONS[0],
        '--option', REVIEW_CARD_OPTIONS[1],
        '--option', REVIEW_CARD_OPTIONS[2],
        '--option', REVIEW_CARD_OPTIONS[3],
        '--recommended', '2',
        '--why', build_stage1_why(row),
        '--expires-h', '168',
    ])
    last_err = ''
    with _STAGE1_LOCK:
        for attempt in range(3):
            proc = subprocess.run(cmd, cwd=str(AGENTS_CORE), env=env, text=True, capture_output=True)
            if proc.returncode == 0:
                break
            last_err = f'({proc.returncode}): {proc.stderr} {proc.stdout}'
            time.sleep(2.0 * (attempt + 1))
        else:
            raise RuntimeError(f'ask_run stage1 failed {last_err}')
    m = re.search(r'\b(Q-\d{8}-\d{4}-[0-9a-f]{4})\b', proc.stdout)
    if not m:
        raise RuntimeError(f'No Q-id in ask_run output: {proc.stdout}')
    return m.group(1)


def raise_stage3_copy_post_card(row: dict, pub_id: str, timing_post: str) -> str:
    """Create quiet Stage 3 `copy_post` card on /run BEFORE cover file cleanup (Q-20261226-1225-9c93 / 78b1)."""
    ep = row['ep']
    account = row.get('account') or 'black_liquidity'
    project = re.sub(r'[^A-Za-z0-9_-]+', '', row.get('project') or 'BlackLiquidity') or 'BlackLiquidity'
    ch_name = channel_display_name(row)
    ep_disp = format_ep_label(ep)
    cover_name = str(row.get('cover_file') or '').strip()
    cpath = (QUEUE_DIR / cover_name) if cover_name else None
    cmo_box = resolve_cmo_active_box() or (row.get('wake_box') or '').strip() or session_for_ep(account, ep)
    req_role = 'cmo' if cmo_box.startswith('cmo-') else 'project_head'

    title_txt = str(row.get('title') or f'{ch_name} {ep_disp}').strip()
    fields: dict[str, str] = {
        'title': title_txt[:120],
        'channel': ch_name,
        'episode': ep_disp,
        'timing_post': timing_post,
        'caption_text': build_stage3_caption_text(row) or f'{title_txt}\n{BRAND_HASHTAGS.get(account.lower(), "#mooniex")}',
    }
    if pub_id:
        fields['publish_id'] = pub_id

    env = os.environ.copy()
    env['AGY_NO_WATCH'] = '1'
    env['RUN_INBOX_URL'] = 'https://terminal.mooniex.com:8443'
    cmd = [
        'bash', ORG_PYTHON, ASK_RUN, 'ask',
        '--host', 'contabo',
        '--session', cmo_box,
        '--role', req_role,
        '--project', project,
        '--lane', 'cmo',
        '--template', 'copy_post',
        '--fields', json.dumps(fields, ensure_ascii=False),
        '--quiet',
        '--what', f'โพสต์ [{ch_name}] {ep_disp} ({timing_post})'[:40],
        '--does', 'บันทึกรูปปก + คัดลอกข้อความโพสต์ TikTok แล้วกดยืนยัน'[:70],
        '--impact', 'ยืนยันโพสต์แล้วปิดการ์ดแบบเงียบ ไม่ปลุก CMO'[:70],
        '--question', f'พร้อมโพสต์ [{ch_name}] {ep_disp} ({timing_post})'[:88],
        '--why', title_txt[:85],
        '--expires-h', '168',
    ]
    if cpath is not None and cpath.is_file():
        cmd.extend(['--media', str(cpath)])
    cmd.extend([
        '--option', COPY_POST_OPTIONS[0],
        '--option', COPY_POST_OPTIONS[1],
        '--recommended', '1',
    ])

    with _STAGE1_LOCK:
        proc = subprocess.run(cmd, cwd=str(AGENTS_CORE), env=env, text=True, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(f'ask_run stage3 copy_post failed ({proc.returncode}): {proc.stderr} {proc.stdout}')
    m = re.search(r'\b(Q-\d{8}-\d{4}-[0-9a-f]{4})\b', proc.stdout)
    if not m:
        raise RuntimeError(f'No Q-id in ask_run stage3 output: {proc.stdout}')
    return m.group(1)


def wake_cmo_stage2_outcome(
    row: dict,
    *,
    ok: bool,
    publish_id: str = '',
    stage3_card_id: str = '',
    timing_post: str = '',
    error: str = '',
) -> None:
    """Wake CMO (and distinct wake_box) immediately on Stage 2 TikTok Draft OK or FAIL."""
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ch_name = channel_display_name(row)
    ep_disp = format_ep_label(row['ep'])
    cmo_box = resolve_cmo_active_box()
    wake_box = (row.get('wake_box') or '').strip()

    targets: list[str] = []
    for box in (cmo_box, wake_box):
        if box and box not in targets:
            targets.append(box)

    if ok:
        lines = [
            f'[MoonieX Poster STAGE2 DRAFT OK | {ch_name} {ep_disp}]',
            f'account: @{account}',
            f'publish_id: {publish_id}',
            f'stage3_card_id: {stage3_card_id} (https://terminal.mooniex.com/run#{stage3_card_id})',
            f'timing_post: {timing_post}',
        ]
        s1_note = str(row.get('stage1_note') or '').strip()
        if s1_note:
            lines.append(f'stage1_ceo_note: {s1_note}')
        s1_imgs = str(row.get('stage1_comment_images') or '').strip()
        if s1_imgs:
            lines.append(f'stage1_comment_images: {s1_imgs}')
        msg = '\n'.join(lines)
    else:
        safe_err = redact_tiktok_error(error, TIKTOK_ERROR_TAIL_CHARS)
        msg = '\n'.join([
            f'[MoonieX Poster STAGE2 DRAFT FAIL | {ch_name} {ep_disp}]',
            f'account: @{account}',
            f'error: {safe_err}',
            'action: please inspect, fix, and resubmit via tools/mooniex_poster.py',
        ])

    for box in targets:
        role, sep, sid = box.partition('-')
        if sep and role and sid:
            try:
                from lib import mailbox
                mailbox.send(role, sid, msg, 'poster-daemon', 'stage2', kind='blocker', prio='urgent')
            except Exception as exc:
                print(f'[poster] stage2 mailbox send error ({box}): {exc}', flush=True)
            try:
                from tools import send_to_cxo
                send_to_cxo._attempt_wake(role, sid, 'POSTER-STAGE2')
            except Exception as exc:
                print(f'[poster] stage2 wake error ({box}): {exc}', flush=True)

    if wake_box or (row.get('wake_target') or '').strip():
        try:
            _send_agy_message(row, msg)
        except Exception as exc:
            print(f'[poster] stage2 agy wake error: {exc}', flush=True)


def raise_date_confirm_card(row: dict, question_text: str, why_text: str) -> str:
    """Raise short Ask-Again Safety Card when day input is ambiguous/out-of-range/full (never guess)."""
    ep = row['ep']
    account = row.get('account') or 'black_liquidity'
    project = re.sub(r'[^A-Za-z0-9_-]+', '', row.get('project') or 'BlackLiquidity') or 'BlackLiquidity'
    ch_name = channel_display_name(row)
    ep_disp = format_ep_label(ep)

    env = os.environ.copy()
    env['AGY_NO_WATCH'] = '1'
    env['RUN_INBOX_URL'] = 'https://terminal.mooniex.com:8443'
    cmd = [
        'bash', ORG_PYTHON, ASK_RUN, 'ask',
        '--host', 'contabo',
        '--session', session_for_ep(account, ep),
        '--role', 'project_head',
        '--project', project,
        '--lane', 'cmo',
        '--what', f'ยืนยันวันโพสต์ [{ch_name}] {ep_disp}'[:40],
        '--does', 'ยืนยันวันที่โพสต์ให้ชัวร์ก่อนจัดคิว (ระบบไม่เดาวันเอง)'[:70],
        '--impact', 'หลังยืนยัน ระบบจัดสล็อต + ซิงก์วันที่มุมขวาบนให้อัตโนมัติ'[:70],
        '--question', question_text[:88],
        '--option', ASK_AGAIN_DATE_OPTIONS[0],
        '--option', ASK_AGAIN_DATE_OPTIONS[1],
        '--option', ASK_AGAIN_DATE_OPTIONS[2],
        '--option', ASK_AGAIN_DATE_OPTIONS[3],
        '--recommended', '1',
        '--why', why_text[:85],
        '--expires-h', '72',
    ]
    with _STAGE1_LOCK:
        proc = subprocess.run(cmd, cwd=str(AGENTS_CORE), env=env, text=True, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(f'ask_run date_confirm failed ({proc.returncode}): {proc.stderr} {proc.stdout}')
    m = re.search(r'\b(Q-\d{8}-\d{4}-[0-9a-f]{4})\b', proc.stdout)
    if not m:
        raise RuntimeError(f'No Q-id in ask_run date_confirm output: {proc.stdout}')
    return m.group(1)


def upload_to_tiktok_draft(account: str, vpath: Path, tiktok_caption: str) -> tuple[bool, str, str]:
    tok_ok, tok_msg = ensure_fresh_tiktok_token(account, force=False)
    if not tok_ok:
        return False, '', f'TOKEN_REFRESH_FAILED: {tok_msg}'
    cmd = [
        'bash', ORG_PYTHON, TIKTOK_POST, 'post',
        '--account', account,
        '--file', str(vpath),
        '--caption', tiktok_caption,
        '--draft',
        '--called-by-flow-manager',
        '--chunk-size', '67108864',
    ]
    proc = subprocess.run(cmd, cwd=str(AGENTS_CORE), text=True, capture_output=True)
    combined = ((proc.stdout or '') + '\n' + (proc.stderr or '')).strip()
    if proc.returncode != 0 and 'access_token_invalid' in combined:
        tok_ok2, tok_msg2 = ensure_fresh_tiktok_token(account, force=True)
        if tok_ok2:
            proc = subprocess.run(cmd, cwd=str(AGENTS_CORE), text=True, capture_output=True)
            combined = ((proc.stdout or '') + '\n' + (proc.stderr or '')).strip()
        else:
            combined = f'{combined} | FORCE_REFRESH_FAILED: {tok_msg2}'
    m = re.search(r'publish_id:\s*(\S+)', combined)
    pub_id = m.group(1) if m else ''
    ok = (proc.returncode == 0 and bool(pub_id))
    return ok, pub_id, combined


def should_cross_publish_ytfb(row: dict) -> bool:
    acc = (row.get('account') or '').strip().lower()
    tt_only = bool(int(row.get('tiktok_only') or 0))
    return (acc in CROSS_PUBLISH_ACCOUNTS) and (not tt_only)


def ensure_ytfb_cross_publish(qcon: sqlite3.Connection, row: dict) -> dict:
    """Publish approved BLACK LIQUIDITY episode to YouTube (@blackliquidityth) & Facebook Graph API at its slot."""
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    if not should_cross_publish_ytfb(row):
        if row.get('yt_status') != 'skipped' or row.get('fb_status') != 'skipped':
            qcon.execute(
                "UPDATE bl_episodes SET yt_status='skipped', fb_status='skipped', updated_at=? WHERE account=? AND ep=?",
                (now_iso(), account, ep),
            )
            qcon.commit()
            row['yt_status'] = 'skipped'
            row['fb_status'] = 'skipped'
        return {'yt_done': True, 'fb_done': True, 'newly_published': []}

    vpath = QUEUE_DIR / row['video_file']
    cpath = QUEUE_DIR / row['cover_file']
    if not vpath.is_file():
        return {'yt_done': False, 'fb_done': False, 'newly_published': []}

    py_bin = VENV_PYTHON if Path(VENV_PYTHON).is_file() else sys.executable
    title = str(row.get('title') or '').strip()[:100]
    desc = str(row.get('description') or '').strip()
    raw_tags = [t.lstrip('#') for t in re.findall(r'#[A-Za-z0-9_\u0E00-\u0E7F]+', desc)]

    yt_st = str(row.get('yt_status') or '').strip()
    fb_st = str(row.get('fb_status') or '').strip()
    newly_published: list[str] = []

    with tempfile.TemporaryDirectory(prefix='poster_ytfb_') as td:
        td_path = Path(td)
        if yt_st not in ('published', 'skipped'):
            yt_desc_file = td_path / 'yt_desc.txt'
            yt_desc_file.write_text(desc, encoding='utf-8')
            yt_cmd = [
                py_bin, INFISICAL_SETUP, 'run', 'Agents-Core', 'prod', '--as', 'contabo', '--',
                py_bin, YT_TOOL, '--channel', 'blackliquidity', 'upload',
                '--video', str(vpath),
                '--title', title,
                '--description-file', str(yt_desc_file),
                '--privacy', 'public',
            ]
            for tg in raw_tags[:8]:
                yt_cmd.extend(['--tag', tg])
            if cpath.is_file():
                yt_cmd.extend(['--thumbnail', str(cpath)])

            print(f'[poster] {account}/{ep}: YouTube API publish starting...', flush=True)
            cp_yt = subprocess.run(yt_cmd, cwd=str(AGENTS_CORE), text=True, capture_output=True)
            if cp_yt.returncode == 0:
                try:
                    yt_data = json.loads(cp_yt.stdout or '{}')
                except Exception:
                    yt_data = {}
                yt_vid = str(yt_data.get('video_id') or '').strip()
                yt_url = str(yt_data.get('shorts_url') or yt_data.get('watch_url') or '').strip()
                yt_st = 'published'
                row['yt_status'] = yt_st
                row['yt_video_id'] = yt_vid
                row['yt_url'] = yt_url
                qcon.execute(
                    'UPDATE bl_episodes SET yt_status=?, yt_video_id=?, yt_url=?, updated_at=? WHERE account=? AND ep=?',
                    (yt_st, yt_vid, yt_url, now_iso(), account, ep),
                )
                qcon.commit()
                newly_published.append(f'YouTube: {yt_url or yt_vid}')
                print(f'[poster] {account}/{ep}: YouTube PUBLISHED -> {yt_url or yt_vid}', flush=True)
            else:
                yt_err = ((cp_yt.stderr or '') + ' ' + (cp_yt.stdout or '')).strip()[-280:]
                yt_st = 'pending_token' if 'Missing YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW' in yt_err else 'retry'
                row['yt_status'] = yt_st
                qcon.execute(
                    'UPDATE bl_episodes SET yt_status=?, ytfb_next_retry_ts=?, updated_at=? WHERE account=? AND ep=?',
                    (yt_st, time.time() + YTFB_RETRY_INTERVAL_S, now_iso(), account, ep),
                )
                qcon.commit()
                print(f'[poster] {account}/{ep}: YouTube deferred ({yt_st}): {yt_err}', flush=True)

        if fb_st not in ('published', 'skipped'):
            fb_cap_text = desc if desc.startswith(title) else f'{title}\n\n{desc}'
            fb_cap_file = td_path / 'fb_caption.txt'
            fb_cap_file.write_text(fb_cap_text, encoding='utf-8')
            fb_cmd = [
                py_bin, INFISICAL_SETUP, 'run', 'Agents-Core', 'prod', '--as', 'contabo', '--',
                py_bin, FB_GRAPH_TOOL, '--page', 'blackliquidity', 'upload',
                '--video', str(vpath),
                '--caption-file', str(fb_cap_file),
                '--title', title,
            ]
            if cpath.is_file():
                fb_cmd.extend(['--cover', str(cpath)])

            print(f'[poster] {account}/{ep}: Facebook Graph API publish starting...', flush=True)
            cp_fb = subprocess.run(fb_cmd, cwd=str(AGENTS_CORE), text=True, capture_output=True)
            if cp_fb.returncode == 0:
                try:
                    fb_data = json.loads(cp_fb.stdout or '{}')
                except Exception:
                    fb_data = {}
                fb_vid = str(fb_data.get('video_id') or fb_data.get('post_id') or '').strip()
                fb_url = str(fb_data.get('permalink_url') or '').strip()
                fb_st = 'published'
                row['fb_status'] = fb_st
                row['fb_video_id'] = fb_vid
                row['fb_url'] = fb_url
                qcon.execute(
                    'UPDATE bl_episodes SET fb_status=?, fb_video_id=?, fb_url=?, updated_at=? WHERE account=? AND ep=?',
                    (fb_st, fb_vid, fb_url, now_iso(), account, ep),
                )
                qcon.commit()
                newly_published.append(f'Facebook: {fb_url or fb_vid}')
                print(f'[poster] {account}/{ep}: Facebook PUBLISHED -> {fb_url or fb_vid}', flush=True)
            else:
                fb_err = ((cp_fb.stderr or '') + ' ' + (cp_fb.stdout or '')).strip()[-280:]
                fb_st = 'pending_token' if 'Missing FB_BLACKLIQUIDITY_PAGE_ACCESS_TOKEN_RW' in fb_err else 'retry'
                row['fb_status'] = fb_st
                qcon.execute(
                    'UPDATE bl_episodes SET fb_status=?, ytfb_next_retry_ts=?, updated_at=? WHERE account=? AND ep=?',
                    (fb_st, time.time() + YTFB_RETRY_INTERVAL_S, now_iso(), account, ep),
                )
                qcon.commit()
                print(f'[poster] {account}/{ep}: Facebook deferred ({fb_st}): {fb_err}', flush=True)

    yt_done = yt_st in ('published', 'skipped')
    fb_done = fb_st in ('published', 'skipped')
    return {'yt_done': yt_done, 'fb_done': fb_done, 'newly_published': newly_published}


def finalize_clean_if_all_done(qcon: sqlite3.Connection, row: dict, pub_id: str) -> bool:
    """Unlink staged files and archive to `bl_completed_log` ONLY once TikTok AND YT/FB are complete."""
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    yt_done = str(row.get('yt_status') or '') in ('published', 'skipped')
    fb_done = str(row.get('fb_status') or '') in ('published', 'skipped')
    if not (yt_done and fb_done):
        qcon.execute(
            "UPDATE bl_episodes SET state='AWAITING_YTFB_ONLY', publish_id=?, updated_at=? WHERE account=? AND ep=?",
            (pub_id, now_iso(), account, ep),
        )
        qcon.commit()
        print(
            f'[poster] {account}/{ep}: TikTok delivered ({pub_id}); keeping staged files until YT({row.get("yt_status")})/FB({row.get("fb_status")}) finish',
            flush=True,
        )
        return False

    for fname in (row['video_file'], row['cover_file']):
        try:
            (QUEUE_DIR / fname).unlink(missing_ok=True)
        except OSError:
            pass
    pub_ts = float(row.get('scheduled_slot_ts') or 0.0) or time.time()
    slot_dt = datetime.fromtimestamp(pub_ts, tz=BANGKOK_TZ)
    s_date = str(row.get('slot_date_bkk') or slot_dt.date().isoformat())
    s_time = str(row.get('slot_time_bkk') or slot_dt.strftime('%H:%M'))
    s3_cid = str(row.get('stage3_card_id') or '').strip()
    qcon.execute(
        '''
        INSERT INTO bl_completed_log (account, ep, publish_id, cleaned_at, yt_url, fb_url, slot_date_bkk, slot_time_bkk, published_ts, copy_post_card_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (account, ep, pub_id, now_iso(), str(row.get('yt_url') or ''), str(row.get('fb_url') or ''), s_date, s_time, pub_ts, s3_cid),
    )
    if s3_cid:
        qcon.execute('UPDATE tiktok_slot_ledger SET copy_post_card_id = ? WHERE publish_id = ?', (s3_cid, pub_id))
    qcon.execute('DELETE FROM bl_episodes WHERE account = ? AND ep = ?', (account, ep))
    qcon.commit()
    drain_ep_inbox(account, ep)
    print(f'[poster] {account}/{ep}: All channels delivered -> auto-cleaned from queue & disk!', flush=True)
    return True


def complete_delivery_and_clean(qcon: sqlite3.Connection, row: dict, pub_id: str) -> None:
    """Deliver PURE Cover+4-Tag Description to Telegram + Slot-Guided MoonieX Poster Gmail; hold YT/FB until slot."""
    ep = row['ep']
    account = row.get('account') or 'black_liquidity'
    ch_name = channel_display_name(row)
    ep_disp = format_ep_label(ep)
    cpath = QUEUE_DIR / row['cover_file']
    now_f = time.time()
    slot_ts = float(row.get('scheduled_slot_ts') or 0.0)
    is_future_slot = (slot_ts > now_f)

    # 1. Persist publish_id + record exact TikTok server slot timestamp immediately (idempotent)
    record_tiktok_slot(qcon, account, pub_id, ep)
    qcon.execute(
        'UPDATE bl_episodes SET state=?, publish_id=?, next_retry_ts=0, '
        'tiktok_fail_count=0, tiktok_blocker_cmo_sent=0, tiktok_blocker_cto_sent=0, '
        'updated_at=? WHERE account=? AND ep=?',
        ('DELIVERED_CLEANING', pub_id, now_iso(), account, ep),
    )
    qcon.commit()
    row['publish_id'] = pub_id
    row['state'] = 'DELIVERED_CLEANING'
    row['tiktok_fail_count'] = 0
    row['tiktok_blocker_cmo_sent'] = 0
    row['tiktok_blocker_cto_sent'] = 0

    # 2. Run YT/FB cross-publish immediately ONLY if tiktok_only/non-cross-publish OR
    #    scheduled_slot_ts has arrived AND the posting-window/spacing guard allows it!
    #    When scheduled_slot_ts > now or deferred by guard, hold staged files in AWAITING_YTFB_ONLY!
    if not should_cross_publish_ytfb(row):
        ensure_ytfb_cross_publish(qcon, row)
    elif not is_future_slot:
        allowed, guard_reason, next_allowed_ts = check_posting_guard(qcon, row, now_f)
        if allowed:
            ensure_ytfb_cross_publish(qcon, row)
        else:
            next_bkk = ts_to_thai_bkk(next_allowed_ts)
            print(
                f'[poster] {account}/{ep}: posting guard deferred live publish '
                f'({guard_reason}, next_allowed={next_bkk})',
                flush=True,
            )
            qcon.execute(
                'UPDATE bl_episodes SET ytfb_next_retry_ts=?, updated_at=? WHERE account=? AND ep=?',
                (next_allowed_ts, now_iso(), account, ep),
            )
            qcon.commit()
            row['ytfb_next_retry_ts'] = next_allowed_ts

    # 3. Create Stage 3 /run copy_post (--quiet) card BEFORE file cleanup, send Gmail, and wake CMO ONCE (idempotent)
    already_notified = bool(int(row.get('tiktok_notified') or 0))
    if not already_notified:
        timing_post = format_timing_post_th(row, datetime.fromtimestamp(now_f, tz=BANGKOK_TZ))
        stage3_card_id = str(row.get('stage3_card_id') or '').strip()
        if not stage3_card_id:
            stage3_card_id = raise_stage3_copy_post_card(row, pub_id, timing_post)
            qcon.execute(
                'UPDATE bl_episodes SET stage3_card_id=?, updated_at=? WHERE account=? AND ep=?',
                (stage3_card_id, now_iso(), account, ep),
            )
            qcon.commit()
            row['stage3_card_id'] = stage3_card_id
        record_tiktok_slot_copy_card(qcon, pub_id, stage3_card_id)
        print(
            f'[poster] {account}/{ep}: TikTok upload OK ({pub_id}) -> Stage 3 copy_post {stage3_card_id} + Gmail + wake CMO (Telegram retired)',
            flush=True,
        )

        slot_summary = build_slot_summary_for_row(row)
        s_date = str(row.get('slot_date_bkk') or '').strip()
        s_time = str(row.get('slot_time_bkk') or '').strip()
        if not s_date and slot_ts > 0:
            dt_bkk = datetime.fromtimestamp(slot_ts, tz=BANGKOK_TZ)
            s_date = dt_bkk.date().isoformat()
            s_time = dt_bkk.strftime('%H:%M')
        slot_bkk_str = f'{s_date} {s_time}'.strip()
        rec_slot = slot_bkk_str if (is_future_slot and slot_bkk_str) else ''
        deferred_ytfb = slot_bkk_str if (is_future_slot and should_cross_publish_ytfb(row) and slot_bkk_str) else ''

        mail_res = send_mooniex_poster_gmail(
            channel_name=ch_name,
            account=account,
            ep_disp=ep_disp,
            title=row['title'],
            date_label=row['date_label'],
            slot_summary_th=slot_summary,
            recommended_slot_bkk=rec_slot,
            ytfb_deferred_bkk=deferred_ytfb,
            yt_url=str(row.get('yt_url') or ''),
            fb_url=str(row.get('fb_url') or ''),
            card_id=stage3_card_id,
            replace_card_mail=False,
        )
        print(f'[poster] {account}/{ep}: MoonieX Poster Gmail result: {mail_res}', flush=True)
        wake_cmo_stage2_outcome(
            row,
            ok=True,
            publish_id=pub_id,
            stage3_card_id=stage3_card_id,
            timing_post=timing_post,
        )
        qcon.execute(
            'UPDATE bl_episodes SET tiktok_notified=1, updated_at=? WHERE account=? AND ep=?',
            (now_iso(), account, ep),
        )
        qcon.commit()
        row['tiktok_notified'] = 1

    # 4. Auto-clean staged files ONLY if YT & FB are also done; otherwise hold in AWAITING_YTFB_ONLY
    finalize_clean_if_all_done(qcon, row, pub_id)


def compute_episode_content_hash(video_file: str, cover_file: str, description: str) -> str:
    h = hashlib.sha256()
    for fname in (video_file, cover_file):
        fpath = QUEUE_DIR / fname
        if fpath.is_file():
            with fpath.open('rb') as fh:
                while True:
                    chunk = fh.read(1048576)
                    if not chunk:
                        break
                    h.update(chunk)
        h.update(b'|')
    h.update((description or '').strip().encode('utf-8'))
    return h.hexdigest()


def cancel_stage1_card(card_id: str, account: str, ep: str) -> None:
    if not card_id:
        return
    env = os.environ.copy()
    env.setdefault('HOME', '/root')
    env['RUN_INBOX_URL'] = 'https://terminal.mooniex.com:8443'
    env['CXO_ROLE'] = 'project_head'
    env['CXO_SESSION_ID'] = session_for_ep(account, ep).replace('project_head-', '', 1)
    proc = subprocess.run(
        ['bash', ORG_PYTHON, ASK_RUN, 'cancel', card_id],
        cwd=str(AGENTS_CORE),
        env=env,
        text=True,
        capture_output=True,
    )
    print(f'[poster] cancel superseded card {card_id}: rc={proc.returncode} {proc.stdout.strip()} {proc.stderr.strip()}', flush=True)


def _send_agy_message(row: dict, msg: str) -> None:
    wake_box = (row.get('wake_box') or '').strip()
    wake_target = (row.get('wake_target') or '').strip() or AGY_CONV_UUID
    wake_host = (row.get('wake_host') or '').strip().lower() or 'mac'
    target = wake_box or wake_target
    env = os.environ.copy()
    env.setdefault('HOME', '/root')
    cmd = ['bash', ORG_PYTHON, SEND_TO_AGY, 'send', target, msg, '--host', wake_host]
    proc = subprocess.run(cmd, cwd=str(AGENTS_CORE), env=env, text=True, capture_output=True)
    if proc.returncode != 0 and wake_box and wake_target != wake_box:
        proc = subprocess.run(
            ['bash', ORG_PYTHON, SEND_TO_AGY, 'send', wake_target, msg, '--host', wake_host],
            cwd=str(AGENTS_CORE),
            env=env,
            text=True,
            capture_output=True,
        )
    print(
        f'[poster] send_to_agy {row.get("account")}/{row.get("ep")} -> {target}@{wake_host}: '
        f'rc={proc.returncode} out={proc.stdout.strip()[:180]} err={proc.stderr.strip()[:180]}',
        flush=True,
    )


def wake_ai_for_revision(row: dict, note: str) -> None:
    ch_name = channel_display_name(row)
    ep = row['ep']
    msg = (
        f'[MoonieX Poster REVISION · {ch_name}] CEO สั่งแก้ไขคลิป {ep} ({row["title"]}):\n'
        f'หมายเหตุจาก CEO: {note}\n'
        f'กรุณาปรับแก้คลิปตามคำสั่ง แล้วส่งกลับเข้า tools/mooniex_poster.py submit เพื่อออกการ์ดตรวจใบใหม่'
    )
    _send_agy_message(row, msg)


def wake_ai_for_date_rerender(row: dict, req_date: date) -> None:
    ch_name = channel_display_name(row)
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    new_hdr = format_header_date_en(req_date)
    req_iso = req_date.isoformat()
    msg = (
        f'[MoonieX Poster AUTO DATE-STAMP SYNC ($0) · {ch_name} {ep}] คลิป "{row["title"]}" ถูกจัดคิวไปลงวันที่ {req_iso} '
        f'(เกินช่วงผ่อนผัน 03:00 น. ของตราวันที่เดิม {row.get("stamped_date") or row.get("date_label")}):\n'
        f'1) แก้เฉพาะตัวแปร HEADER_DATE = "{new_hdr}" ใน Edit Kit แล้ว Re-render เลเยอร์ภาพใหม่ด้วย zsh ฟรี ($0 — ห้ามยิง TTS/Lipsync ใหม่)\n'
        f'2) อัปเดตไฟล์เข้าคิวเดิมโดยไม่ออกการ์ดซ้ำด้วยคำสั่ง:\n'
        f'   python3 tools/mooniex_poster.py update-media --account {account} --ep {ep} --stamped-date {req_iso} --video <new.mp4> --cover <new_cover.jpg>'
    )
    _send_agy_message(row, msg)


def try_auto_rerender_header_date(qcon: sqlite3.Connection, row: dict, req_date: date) -> bool:
    """Attempt $0 zsh re-render hook locally on Contabo when `edit_kit_dir` / `rerender_cmd` is available."""
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    edit_kit = str(row.get('edit_kit_dir') or '').strip()
    rerender_cmd = str(row.get('rerender_cmd') or '').strip()
    new_hdr = format_header_date_en(req_date)
    new_short = format_short_date_en(req_date)
    req_iso = req_date.isoformat()
    vpath = QUEUE_DIR / row['video_file']
    cpath = QUEUE_DIR / row['cover_file']

    if edit_kit and Path(edit_kit).is_dir():
        try:
            patched = patch_edit_kit_header_date(Path(edit_kit), req_date)
            print(f'[poster] {account}/{ep}: Patched HEADER_DATE="{new_hdr}" in {edit_kit}: {patched}', flush=True)
        except Exception as exc:
            print(f'[poster] {account}/{ep}: Edit Kit patch warning: {exc}', flush=True)

    if not rerender_cmd:
        return False

    zsh_bin = '/bin/zsh' if Path('/bin/zsh').is_file() else '/bin/bash'
    formatted_cmd = (
        rerender_cmd
        .replace('{HEADER_DATE}', new_hdr)
        .replace('{HEADER_DATE_ISO}', req_iso)
        .replace('{EP}', ep)
        .replace('{VIDEO_PATH}', str(vpath))
        .replace('{COVER_PATH}', str(cpath))
    )
    env = os.environ.copy()
    env.update(
        {
            'HEADER_DATE': new_hdr,
            'HEADER_DATE_ISO': req_iso,
            'EP': ep,
            'OUT_VIDEO': str(vpath),
            'OUT_COVER': str(cpath),
        }
    )
    cwd_dir = edit_kit if (edit_kit and Path(edit_kit).is_dir()) else str(AGENTS_CORE)
    print(f'[poster] {account}/{ep}: Running $0 zsh HEADER_DATE re-render hook -> {new_hdr}', flush=True)
    cp = subprocess.run([zsh_bin, '-lc', formatted_cmd], cwd=cwd_dir, env=env, text=True, capture_output=True, timeout=900)
    if cp.returncode == 0 and vpath.is_file():
        chash = compute_episode_content_hash(row['video_file'], row['cover_file'], row['description'])
        qcon.execute(
            '''
            UPDATE bl_episodes
            SET stamped_date=?, date_label=?, short_date=?, content_hash=?, rerender_woken_for_date='', updated_at=?
            WHERE account=? AND ep=?
            ''',
            (req_iso, new_hdr, new_short, chash, now_iso(), account, ep),
        )
        qcon.commit()
        row['stamped_date'] = req_iso
        row['date_label'] = new_hdr
        row['short_date'] = new_short
        row['content_hash'] = chash
        row['rerender_woken_for_date'] = ''
        print(f'[poster] {account}/{ep}: $0 HEADER_DATE re-render succeeded -> {new_hdr}', flush=True)
        return True

    print(
        f'[poster] {account}/{ep}: $0 rerender_cmd failed (rc={cp.returncode}): {(cp.stderr or cp.stdout or "")[-240:]}',
        flush=True,
    )
    return False


def ensure_episode_header_date_ready(qcon: sqlite3.Connection, row: dict, publish_dt_bkk: datetime) -> bool:
    """Return True if episode's top-right `HEADER_DATE` is valid for `publish_dt_bkk`, else hold & trigger $0 re-render."""
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    stamped = parse_stamped_date(row.get('stamped_date'), row.get('date_label'))
    is_hist = bool(int(row.get('historical_backlog') or 0))
    need_rr, reason, req_date = needs_header_date_rerender(stamped, publish_dt_bkk, is_historical_backlog=is_hist)
    if not need_rr:
        return True

    if try_auto_rerender_header_date(qcon, row, req_date):
        return True

    req_iso = req_date.isoformat()
    already_woken = (str(row.get('rerender_woken_for_date') or '').strip() == req_iso)
    qcon.execute(
        "UPDATE bl_episodes SET state='AWAITING_DATE_RERENDER', rerender_woken_for_date=?, updated_at=? WHERE account=? AND ep=?",
        (req_iso, now_iso(), account, ep),
    )
    qcon.commit()
    row['state'] = 'AWAITING_DATE_RERENDER'
    row['rerender_woken_for_date'] = req_iso
    if not already_woken:
        wake_ai_for_date_rerender(row, req_date)
    print(f'[poster] {account}/{ep}: Holding release for $0 HEADER_DATE sync ({reason} -> {req_iso})', flush=True)
    return False


def collect_account_scheduled_clips(qcon: sqlite3.Connection, account: str, exclude_ep: str = '') -> tuple[list[ScheduledClip], dict[date, int]]:
    """Collect published today/future clips + active scheduled clips for `account`."""
    clips: list[ScheduledClip] = []
    counts: dict[date, int] = {}
    cutoff_ts = time.time() - 7 * 86400

    for crow in qcon.execute(
        'SELECT ep, published_ts, slot_date_bkk FROM bl_completed_log WHERE account = ? AND published_ts > ?',
        (account, cutoff_ts),
    ).fetchall():
        pts = float(crow['published_ts'] or 0.0)
        if pts <= 0:
            continue
        dt_bkk = datetime.fromtimestamp(pts, tz=BANGKOK_TZ)
        clips.append(ScheduledClip(ep=f"DONE_{crow['ep']}_{int(pts)}", publish_dt_bkk=dt_bkk, published=True, is_evergreen=False))
        counts[dt_bkk.date()] = counts.get(dt_bkk.date(), 0) + 1

    for erow in qcon.execute(
        '''
        SELECT * FROM bl_episodes
        WHERE account = ? AND scheduled_slot_ts > 0
          AND state IN ('SCHEDULED_SLOT', 'QUEUED_FOR_TIKTOK_SLOT', 'AWAITING_DATE_RERENDER', 'PUBLISHING', 'DELIVERED_CLEANING', 'AWAITING_YTFB_ONLY')
        ''',
        (account,),
    ).fetchall():
        ep_code = str(erow['ep'])
        if ep_code == exclude_ep:
            continue
        sts = float(erow['scheduled_slot_ts'] or 0.0)
        dt_bkk = datetime.fromtimestamp(sts, tz=BANGKOK_TZ)
        already_pub = str(erow['state']) in ('PUBLISHING', 'DELIVERED_CLEANING', 'AWAITING_YTFB_ONLY')
        clips.append(
            ScheduledClip(
                ep=ep_code,
                publish_dt_bkk=dt_bkk,
                published=already_pub,
                is_evergreen=bool(int(erow['is_evergreen'] if erow['is_evergreen'] is not None else 1)),
                stamped_date=parse_stamped_date(erow['stamped_date'], erow['date_label']),
            )
        )
        counts[dt_bkk.date()] = counts.get(dt_bkk.date(), 0) + 1

    return clips, counts


def apply_smart_schedule_for_approval(
    qcon: sqlite3.Connection,
    row: dict,
    *,
    mode: str,
    target_date: date | None = None,
) -> None:
    """Assign Smart Queue slots, shift/bump non-disruptively, and enforce 03:00 HEADER_DATE sync."""
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    ch_name = channel_display_name(row)
    clock = now_bkk()
    existing_clips, _ = collect_account_scheduled_clips(qcon, account, exclude_ep=ep)

    plan = plan_smart_schedule(
        existing_clips=existing_clips,
        new_ep=ep,
        mode=mode,
        now_bkk=clock,
        target_date=target_date,
    )

    active_by_ep = {
        str(r['ep']): dict(r)
        for r in qcon.execute('SELECT * FROM bl_episodes WHERE account = ?', (account,)).fetchall()
    }

    for k_ep, slot in plan.assignments.items():
        if k_ep.startswith('DONE_') or k_ep not in active_by_ep:
            continue
        erow = active_by_ep[k_ep]
        slot_ts = slot.publish_dt_bkk.timestamp()
        s_date = slot.publish_dt_bkk.date().isoformat()
        s_time = slot.publish_dt_bkk.strftime('%H:%M')
        app_mode = mode if k_ep == ep else (erow.get('approval_mode') or 'queue')
        next_state = erow['state'] if erow['state'] in ('QUEUED_FOR_TIKTOK_SLOT', 'PUBLISHING', 'DELIVERED_CLEANING', 'AWAITING_YTFB_ONLY') else 'SCHEDULED_SLOT'

        qcon.execute(
            '''
            UPDATE bl_episodes
            SET approval_mode=?, scheduled_slot_ts=?, slot_date_bkk=?, slot_time_bkk=?,
                slot_index_in_day=?, slot_total_in_day=?, state=?, date_confirm_card_id='', updated_at=?
            WHERE account=? AND ep=?
            ''',
            (
                app_mode,
                slot_ts,
                s_date,
                s_time,
                slot.slot_index_in_day,
                slot.total_in_day,
                next_state,
                now_iso(),
                account,
                k_ep,
            ),
        )
        qcon.commit()
        erow.update(
            {
                'approval_mode': app_mode,
                'scheduled_slot_ts': slot_ts,
                'slot_date_bkk': s_date,
                'slot_time_bkk': s_time,
                'slot_index_in_day': slot.slot_index_in_day,
                'slot_total_in_day': slot.total_in_day,
                'state': next_state,
            }
        )
        if k_ep == ep or slot.date_changed or k_ep == plan.bumped_ep:
            ensure_episode_header_date_ready(qcon, erow, slot.publish_dt_bkk)

    my_slot = plan.assignments[ep]
    refreshed = dict(qcon.execute('SELECT * FROM bl_episodes WHERE account=? AND ep=?', (account, ep)).fetchone())
    summary_txt = format_thai_slot_summary(my_slot.publish_dt_bkk, my_slot.slot_index_in_day, my_slot.total_in_day)
    print(f'[poster] {account}/{ep}: Smart Queue ({mode}) -> {summary_txt} [state={refreshed["state"]}]', flush=True)
    if mode != 'urgent' or refreshed['state'] == 'AWAITING_DATE_RERENDER':
        extra = ' (กำลังซิงก์วันที่มุมขวาบนอัตโนมัติ $0 ก่อนปล่อยคลิป)' if refreshed['state'] == 'AWAITING_DATE_RERENDER' else ''
        send_to_ceo(f'🗓️ จัดคิว [{ch_name}] {format_ep_label(ep)} เรียบร้อยครับ\n{summary_txt}{extra}')


def execute_due_scheduled_episode(qcon: sqlite3.Connection, row: dict) -> None:
    """Deliver TikTok Draft + Telegram + Gmail immediately upon approval; hold YT/FB until `scheduled_slot_ts`."""
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    ch_name = channel_display_name(row)
    now_f = time.time()
    slot_ts = float(row.get('scheduled_slot_ts') or 0.0)
    target_dt_bkk = resolve_target_publish_dt_bkk(row, now_f)

    # 1. Immediate 03:00 HEADER_DATE safety gate for the target publish date BEFORE TikTok Draft upload
    if not ensure_episode_header_date_ready(qcon, row, target_dt_bkk):
        return

    # 2. Idempotency guard: if TikTok Draft publish_id was already recorded, never re-upload to TikTok!
    existing_pub_id = str(row.get('publish_id') or '').strip()
    if existing_pub_id:
        complete_delivery_and_clean(qcon, row, existing_pub_id)
        return

    # 3. Check TikTok 5-share/24h Snowflake ledger (unlocks on Snowflake even if scheduled_slot_ts > now!)
    refresh_active_slot_statuses(qcon, account, min_age_s=120.0)
    active_slots = get_active_pending_slots(qcon, account, now_f)
    if len(active_slots) >= MAX_PENDING_SHARES:
        qcon.execute(
            'UPDATE bl_episodes SET state=?, next_retry_ts=0, updated_at=? WHERE account=? AND ep=?',
            ('QUEUED_FOR_TIKTOK_SLOT', now_iso(), account, ep),
        )
        qcon.commit()
        _, acc_sched = compute_account_schedule(qcon, account, now_f)
        unlock_txt = (acc_sched.get(ep) or {}).get('unlock_bkk') or 'เมื่อสล็อตว่าง'
        send_to_ceo(
            f'⏳ อนุมัติ [{ch_name}] {format_ep_label(ep)} แล้ว แต่สล็อต TikTok Draft เต็ม 5/5 — รอส่งเข้า Draft ทันทีที่สล็อตว่าง: {unlock_txt}'
        )
        return

    print(f'[poster] {account}/{ep}: Approved & TikTok slot open -> uploading TikTok Draft immediately...', flush=True)
    qcon.execute('UPDATE bl_episodes SET state=?, updated_at=? WHERE account=? AND ep=?', ('PUBLISHING', now_iso(), account, ep))
    qcon.commit()

    vpath = QUEUE_DIR / row['video_file']
    ok, pub_id, detail = upload_to_tiktok_draft(account, vpath, row['tiktok_caption'])
    if ok:
        complete_delivery_and_clean(qcon, row, pub_id)
    elif 'spam_risk_too_many_pending_share' in detail:
        log_tail = redact_tiktok_error(detail, TIKTOK_ERROR_LOG_TAIL_CHARS)
        print(
            f'[poster] {account}/{ep}: TikTok Draft upload deferred (pending share quota): {log_tail}',
            flush=True,
        )
        next_ts = time.time() + FALLBACK_BACKOFF_S
        qcon.execute(
            'UPDATE bl_episodes SET state=?, next_retry_ts=?, updated_at=? WHERE account=? AND ep=?',
            ('QUEUED_FOR_TIKTOK_SLOT', next_ts, now_iso(), account, ep),
        )
        qcon.commit()
    else:
        prev_fail = int(row.get('tiktok_fail_count') or 0)
        fail_count = prev_fail + 1
        cmo_sent = int(row.get('tiktok_blocker_cmo_sent') or 0)
        cto_sent = int(row.get('tiktok_blocker_cto_sent') or 0)
        retry_delay_s = compute_tiktok_retry_delay(fail_count)
        next_ts = time.time() + retry_delay_s
        log_tail = redact_tiktok_error(detail, TIKTOK_ERROR_LOG_TAIL_CHARS)
        tail = redact_tiktok_error(detail, TIKTOK_ERROR_TAIL_CHARS)

        print(
            f'[poster] {account}/{ep}: TikTok Draft upload failed '
            f'(count={fail_count}, retry_in={int(retry_delay_s)}s): {log_tail}',
            flush=True,
        )
        qcon.execute(
            'UPDATE bl_episodes SET state=?, next_retry_ts=?, tiktok_fail_count=?, '
            'updated_at=? WHERE account=? AND ep=?',
            ('SCHEDULED_SLOT', next_ts, fail_count, now_iso(), account, ep),
        )
        qcon.commit()
        row['tiktok_fail_count'] = fail_count

        if fail_count < TIKTOK_BLOCKER_THRESHOLD:
            wake_cmo_stage2_outcome(row, ok=False, error=tail)
            tg_tail = redact_tiktok_error(detail, 180)
            send_to_ceo(f'ส่ง TikTok Draft [{ch_name}] {ep} ติดข้อผิดพลาด (จะลองใหม่อัตโนมัติใน 5 นาที): {tg_tail}')
        else:
            subj = f'TikTok Draft upload failing {fail_count}x: {account}/{ep}'
            body = (
                f'Episode {account}/{ep} ({ch_name}) failed TikTok Draft upload '
                f'{fail_count} consecutive times.\n'
                f'Retry backoff is now {int(retry_delay_s)}s '
                f'(capped at {int(TIKTOK_RETRY_MAX_S)}s).\n'
                f'Redacted error tail ({TIKTOK_ERROR_TAIL_CHARS} chars max):\n{tail}'
            )
            sent_flags = {'cmo': cmo_sent, 'cto': cto_sent}
            for target_role in TIKTOK_BLOCKER_ROLES:
                if sent_flags[target_role]:
                    continue
                if send_blocker_letter(target_role, subj, body):
                    sent_flags[target_role] = 1
                    col = f'tiktok_blocker_{target_role}_sent'
                    qcon.execute(
                        f'UPDATE bl_episodes SET {col}=1, updated_at=? WHERE account=? AND ep=?',
                        (now_iso(), account, ep),
                    )
                    qcon.commit()
                    row[col] = 1
            if not sent_flags['cmo'] and not sent_flags['cto']:
                tg_tail = redact_tiktok_error(detail, 180)
                retry_min = max(1, int(retry_delay_s // 60))
                send_to_ceo(
                    f'ส่ง TikTok Draft [{ch_name}] {ep} ล้มเหลว {fail_count} ครั้ง '
                    f'(ส่งจดหมายเตือนทีมไม่สำเร็จ จะลองใหม่อีกครั้งใน {retry_min} นาที): {tg_tail}'
                )


def find_copy_post_card_for_publish_id(con_ro: sqlite3.Connection, publish_id: str) -> dict | None:
    """Return newest pending/answered/cancelled copy_post card matching publish_id, or None."""
    pid = str(publish_id or '').strip()
    if not pid:
        return None
    cols = {r[1] for r in con_ro.execute('PRAGMA table_info(run_questions)').fetchall()}
    if not {'id', 'status', 'template', 'fields_json'}.issubset(cols):
        return None
    rows = con_ro.execute(
        '''
        SELECT id, status, fields_json FROM run_questions
        WHERE template = 'copy_post' AND status IN ('pending', 'answered', 'cancelled') AND fields_json LIKE ?
        ORDER BY rowid DESC
        ''',
        (f'%{pid}%',),
    ).fetchall()
    for r in rows:
        try:
            fields = json.loads(r['fields_json'] or '{}')
        except Exception:
            continue
        if str(fields.get('publish_id') or '').strip() == pid:
            return {'id': r['id'], 'status': r['status']}
    return None


def _persist_reconciled_card_id(
    qcon: sqlite3.Connection,
    *,
    account: str,
    ep: str,
    publish_id: str,
    card_id: str,
    source: str,
) -> None:
    record_tiktok_slot(qcon, account, publish_id, ep)
    record_tiktok_slot_copy_card(qcon, publish_id, card_id)
    if source == 'bl_episodes':
        qcon.execute(
            'UPDATE bl_episodes SET stage3_card_id=?, tiktok_notified=1, updated_at=? WHERE account=? AND ep=?',
            (card_id, now_iso(), account, ep),
        )
    elif source == 'bl_completed_log':
        qcon.execute(
            'UPDATE bl_completed_log SET copy_post_card_id=? WHERE account=? AND ep=? AND publish_id=?',
            (card_id, account, ep, publish_id),
        )
    qcon.commit()


def reconcile_missing_copy_post_cards(
    qcon: sqlite3.Connection,
    con_ro: sqlite3.Connection,
    *,
    now_f: float | None = None,
) -> list[str]:
    """Ensure every SEND_TO_USER_INBOX draft in bl_episodes/bl_completed_log has one active or answered copy_post card."""
    cur_ts = time.time() if now_f is None else now_f
    min_uploaded_ts = cur_ts - RECONCILE_MAX_AGE_S
    created: list[str] = []
    seen_pids: set[str] = set()

    ledger_by_pid = {
        str(r['publish_id']).strip(): dict(r)
        for r in qcon.execute('SELECT * FROM tiktok_slot_ledger').fetchall()
        if str(r['publish_id'] or '').strip()
    }

    candidates: list[tuple[str, str, str, str, dict, str]] = []
    for r in qcon.execute(
        "SELECT * FROM bl_episodes WHERE TRIM(COALESCE(publish_id, '')) != '' AND state IN ('DELIVERED_CLEANING', 'AWAITING_YTFB_ONLY')"
    ).fetchall():
        d = dict(r)
        pid = str(d.get('publish_id') or '').strip()
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        candidates.append((
            str(d.get('account') or 'black_liquidity').strip().lower(),
            str(d.get('ep') or '').strip(),
            pid,
            'bl_episodes',
            d,
            str(d.get('stage3_card_id') or '').strip(),
        ))

    for r in qcon.execute(
        '''
        SELECT c.* FROM bl_completed_log c
        JOIN tiktok_slot_ledger l ON l.publish_id = c.publish_id
        WHERE l.status = 'SEND_TO_USER_INBOX'
          AND TRIM(COALESCE(c.publish_id, '')) != ''
          AND l.uploaded_ts >= ?
        ''',
        (min_uploaded_ts,),
    ).fetchall():
        d = dict(r)
        pid = str(d.get('publish_id') or '').strip()
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        candidates.append((
            str(d.get('account') or 'black_liquidity').strip().lower(),
            str(d.get('ep') or '').strip(),
            pid,
            'bl_completed_log',
            d,
            str(d.get('copy_post_card_id') or '').strip(),
        ))

    for account, ep, pid, source, row_data, row_cid in candidates:
        ledger = ledger_by_pid.get(pid)
        if ledger and str(ledger.get('status') or '') in ('PUBLISH_COMPLETE', 'FAILED'):
            continue
        if ledger and float(ledger.get('uploaded_ts') or 0.0) > 0 and float(ledger['uploaded_ts']) < min_uploaded_ts:
            continue

        ledger_cid = str(ledger.get('copy_post_card_id') or '').strip() if ledger else ''
        keep_cid = ''
        for cid in (row_cid, ledger_cid):
            if not cid:
                continue
            q_card = fetch_question_row(con_ro, cid)
            if q_card is None or q_card.get('status') in ('pending', 'answered', 'cancelled'):
                keep_cid = cid
                break
        if keep_cid:
            if keep_cid != row_cid or keep_cid != ledger_cid:
                _persist_reconciled_card_id(qcon, account=account, ep=ep, publish_id=pid, card_id=keep_cid, source=source)
            continue

        found = find_copy_post_card_for_publish_id(con_ro, pid)
        if found:
            _persist_reconciled_card_id(qcon, account=account, ep=ep, publish_id=pid, card_id=found['id'], source=source)
            continue

        if cur_ts < _RECONCILE_BACKOFF.get(pid, 0.0):
            continue

        if source == 'bl_episodes':
            card_row = row_data
        else:
            ch_name = CHANNEL_LABELS.get(account, account)
            ep_disp = format_ep_label(ep)
            tag = BRAND_HASHTAGS.get(account, '#mooniex')
            card_row = {
                'account': account,
                'ep': ep,
                'project': ch_name.replace(' ', ''),
                'channel_label': ch_name,
                'cover_file': '',
                'title': f'{ch_name} {ep_disp} รอโพสต์ TikTok Draft',
                'description': f'Draft ID: {pid}\nกรุณาตรวจสอบแคปชันใน TikTok Draft ก่อนกดยืนยัน\n{tag}',
                'scheduled_slot_ts': float(row_data.get('published_ts') or 0.0),
                'approval_mode': '',
            }
        timing_post = format_timing_post_th(card_row, datetime.fromtimestamp(cur_ts, tz=BANGKOK_TZ))
        try:
            new_cid = raise_stage3_copy_post_card(card_row, pid, timing_post)
        except Exception as exc:
            _RECONCILE_BACKOFF[pid] = cur_ts + _RECONCILE_BACKOFF_S
            print(f'[poster] reconcile {account}/{ep}: copy_post backfill failed ({pid}): {exc}', flush=True)
            continue

        _RECONCILE_BACKOFF.pop(pid, None)
        _persist_reconciled_card_id(qcon, account=account, ep=ep, publish_id=pid, card_id=new_cid, source=source)
        created.append(new_cid)
        print(f'[poster] reconcile {account}/{ep}: backfilled copy_post {new_cid} for {pid}', flush=True)

    return created


def fetch_question_row(con_ro: sqlite3.Connection, qid: str) -> dict | None:
    if not qid:
        return None
    cols = {r[1] for r in con_ro.execute('PRAGMA table_info(run_questions)').fetchall()}
    extra_sel = ', comment_images' if 'comment_images' in cols else ''
    r = con_ro.execute(
        f'SELECT id, status, answer_choice, answer_label, answer_text, answered_at{extra_sel} FROM run_questions WHERE id = ?',
        (qid,),
    ).fetchone()
    return dict(r) if r else None


def completed_delivery(qcon: sqlite3.Connection, account: str, ep: str) -> dict | None:
    """The newest `bl_completed_log` row for this account + ep, or None if it was never delivered."""
    rec = qcon.execute(
        'SELECT * FROM bl_completed_log WHERE account = ? AND ep = ? ORDER BY rowid DESC LIMIT 1',
        (account, ep),
    ).fetchone()
    return dict(rec) if rec else None


def refuse_if_already_delivered(qcon: sqlite3.Connection, account: str, ep: str, existing: dict | None) -> None:
    """A second submit of a delivered ep would put the same clip in the TikTok inbox twice."""
    done = completed_delivery(qcon, account, ep)
    when = str(done.get('cleaned_at') or '') if done else ''
    if not done and existing and existing.get('state') == 'AWAITING_YTFB_ONLY' and existing.get('publish_id'):
        done, when = existing, str(existing.get('updated_at') or '')
    if done:
        raise ValueError(
            f'Episode {account}/{ep} was already delivered to TikTok ({done.get("publish_id")}, {when}); '
            'submit refused. To post a new cut on purpose, submit it under a new ep name (for example '
            f'{ep}V2).'
        )


def close_already_delivered_row(qcon: sqlite3.Connection, con_ro: sqlite3.Connection, row: dict) -> bool:
    """Close a row still waiting for the CEO's answer although its ep is in `bl_completed_log`.

    The staged files stay on disk: this row may hold a different cut from the delivered one.
    """
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    done = completed_delivery(qcon, account, ep)
    if not done:
        return False
    for col in ('stage1_card_id', 'date_confirm_card_id'):
        card_id = str(row.get(col) or '').strip()
        q = fetch_question_row(con_ro, card_id) if card_id else None
        if q and q['status'] == 'pending':
            cancel_stage1_card(card_id, account, ep)
    qcon.execute(
        'DELETE FROM bl_episodes WHERE account = ? AND ep = ? AND state = ? AND updated_at = ?',
        (account, ep, row['state'], row['updated_at']),
    )
    qcon.commit()
    print(
        f'[poster] {account}/{ep}: already delivered ({done.get("publish_id")}); closed the duplicate '
        f'{row["state"]} row, staged files kept: {row["video_file"]}, {row["cover_file"]}',
        flush=True,
    )
    return True


def _assert_no_internal_caption_tags(fields: dict[str, str]) -> None:
    cfg_path = AGENTS_CORE / 'config' / 'creative' / 'script-preflight.yaml'
    try:
        from tools import script_preflight  # noqa: PLC0415
        for fname, val in fields.items():
            if not val:
                continue
            hits = script_preflight.validate_caption_internal_tags(val, config_path=cfg_path)
            if hits:
                v = hits[0]
                raise ValueError(
                    f'internal_tag_leak: {fname} line {v.line} matched {v.match!r} ({v.message})'
                )
    except ImportError:
        from tools import ask_run  # noqa: PLC0415
        for fname, val in fields.items():
            if not val:
                continue
            hits = ask_run.find_caption_internal_tag_leaks(val, config_path=cfg_path)
            if hits:
                lineno, pat, matched = hits[0]
                raise ValueError(
                    f'internal_tag_leak: {fname} line {lineno} matched {matched!r} (/{pat}/)'
                )


def enqueue_episode_dict(spec: dict) -> dict:
    account = str(spec.get('account') or 'black_liquidity').strip().lower()
    ep = str(spec['ep']).strip()
    project = str(spec.get('project') or CHANNEL_LABELS.get(account, account)).replace(' ', '')
    channel_label = str(spec.get('channel_label') or CHANNEL_LABELS.get(account, project)).strip()
    description = str(spec['description']).strip()
    title = str(spec['title']).strip()
    tiktok_caption = str(spec.get('tiktok_caption') or (description.splitlines()[0] if description else '')).strip()

    _assert_no_internal_caption_tags({
        'title': title,
        'description': description,
        'tiktok_caption': tiktok_caption,
    })

    ok_tags, tag_msg = validate_hashtags(account, description)
    if not ok_tags:
        raise ValueError(tag_msg)

    vfile = str(spec['video_file']).strip()
    cfile = str(spec['cover_file']).strip()
    chash = compute_episode_content_hash(vfile, cfile, description)
    tt_only = 1 if bool(spec.get('tiktok_only')) else 0
    parsed_stamp = parse_stamped_date(spec.get('stamped_date'), spec.get('date_label'))
    stamped_iso = parsed_stamp.isoformat() if parsed_stamp else ''
    is_evergreen = 0 if spec.get('is_evergreen') is False else 1
    hist_backlog = 1 if bool(spec.get('historical_backlog')) else 0
    ceo_override = 1 if bool(spec.get('ceo_override')) else 0

    row = {
        'account': account,
        'ep': ep,
        'project': project,
        'channel_label': channel_label,
        'wake_target': str(spec.get('wake_target') or AGY_CONV_UUID).strip(),
        'wake_host': str(spec.get('wake_host') or 'mac').strip().lower() or 'mac',
        'wake_box': str(spec.get('wake_box') or '').strip(),
        'content_hash': chash,
        'date_label': str(spec['date_label']).strip(),
        'short_date': str(spec['short_date']).strip(),
        'title': title,
        'video_file': vfile,
        'cover_file': cfile,
        'tiktok_caption': tiktok_caption,
        'description': description,
        'tiktok_only': tt_only,
        'stamped_date': stamped_iso,
        'rerender_cmd': str(spec.get('rerender_cmd') or '').strip(),
        'edit_kit_dir': str(spec.get('edit_kit_dir') or '').strip(),
        'is_evergreen': is_evergreen,
        'historical_backlog': hist_backlog,
        'ceo_override': ceo_override,
    }
    with _STAGE1_LOCK:
        qcon = get_db()
        con_ro = sqlite3.connect(CONSOLE_DB_URI, uri=True, timeout=10.0)
        con_ro.row_factory = sqlite3.Row
        try:
            existing_row = qcon.execute(
                'SELECT * FROM bl_episodes WHERE account = ? AND ep = ?',
                (account, ep),
            ).fetchone()
            existing = dict(existing_row) if existing_row else None
            refuse_if_already_delivered(qcon, account, ep, existing)
            if existing:
                old_card_id = (existing.get('stage1_card_id') or '').strip()
                old_hash = (existing.get('content_hash') or '').strip()
                old_state = (existing.get('state') or '').strip()
                q_rec = fetch_question_row(con_ro, old_card_id) if old_card_id else None

                if old_state == 'WAIT_STAGE1' and q_rec and q_rec.get('status') == 'pending':
                    if old_hash and old_hash == chash:
                        qcon.execute(
                            'UPDATE bl_episodes SET wake_target=?, wake_host=?, wake_box=?, stamped_date=?, rerender_cmd=?, edit_kit_dir=?, updated_at=? WHERE account=? AND ep=?',
                            (row['wake_target'], row['wake_host'], row['wake_box'], stamped_iso, row['rerender_cmd'], row['edit_kit_dir'], now_iso(), account, ep),
                        )
                        qcon.commit()
                        return {
                            'ok': True,
                            'deduped': True,
                            'account': account,
                            'channel_label': channel_label,
                            'ep': ep,
                            'stage1_card_id': old_card_id,
                            'url': f'https://terminal.mooniex.com/run#{old_card_id}',
                        }
                    cancel_stage1_card(old_card_id, account, ep)

                if old_state == 'NEEDS_REVISION' and old_hash and old_hash == chash:
                    rev_note = existing.get('revision_note') or ''
                    raise ValueError(
                        f'Episode {ep} was just marked NEEDS_REVISION by CEO ({rev_note}) and video+cover are identical; edit media before re-submitting.'
                    )

            q1_id = raise_stage1_card(row)
            qcon.execute('''
                INSERT INTO bl_episodes (
                    account, ep, project, channel_label, wake_target, wake_host, wake_box, content_hash,
                    date_label, short_date, title, video_file, cover_file, tiktok_caption, description,
                    tiktok_only, yt_status, yt_video_id, yt_url, fb_status, fb_video_id, fb_url, ytfb_next_retry_ts,
                    approval_mode, scheduled_slot_ts, slot_date_bkk, slot_time_bkk, slot_index_in_day, slot_total_in_day,
                    stamped_date, rerender_cmd, edit_kit_dir, is_evergreen, historical_backlog, ceo_override, date_confirm_card_id, rerender_woken_for_date,
                    state, stage1_card_id, stage2_card_id, publish_id, revision_note, updated_at, next_retry_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '', '', '', 0, '', 0, '', '', 1, 1, ?, ?, ?, ?, ?, ?, '', '', ?, ?, NULL, NULL, NULL, ?, 0)
                ON CONFLICT(account, ep) DO UPDATE SET
                    project=excluded.project,
                    channel_label=excluded.channel_label,
                    wake_target=excluded.wake_target,
                    wake_host=excluded.wake_host,
                    wake_box=excluded.wake_box,
                    content_hash=excluded.content_hash,
                    date_label=excluded.date_label,
                    short_date=excluded.short_date,
                    title=excluded.title,
                    video_file=excluded.video_file,
                    cover_file=excluded.cover_file,
                    tiktok_caption=excluded.tiktok_caption,
                    description=excluded.description,
                    tiktok_only=excluded.tiktok_only,
                    yt_status='',
                    yt_video_id='',
                    yt_url='',
                    fb_status='',
                    fb_video_id='',
                    fb_url='',
                    ytfb_next_retry_ts=0,
                    approval_mode='',
                    scheduled_slot_ts=0,
                    slot_date_bkk='',
                    slot_time_bkk='',
                    slot_index_in_day=1,
                    slot_total_in_day=1,
                    stamped_date=excluded.stamped_date,
                    rerender_cmd=excluded.rerender_cmd,
                    edit_kit_dir=excluded.edit_kit_dir,
                    is_evergreen=excluded.is_evergreen,
                    historical_backlog=excluded.historical_backlog,
                    ceo_override=excluded.ceo_override,
                    date_confirm_card_id='',
                    rerender_woken_for_date='',
                    tiktok_notified=0,
                    state=excluded.state,
                    stage1_card_id=excluded.stage1_card_id,
                    stage2_card_id=NULL,
                    publish_id=NULL,
                    revision_note=NULL,
                    updated_at=excluded.updated_at,
                    next_retry_ts=0
            ''', (
                account, ep, project, channel_label, row['wake_target'], row['wake_host'],
                row['wake_box'], row['content_hash'], row['date_label'], row['short_date'],
                row['title'], row['video_file'], row['cover_file'], row['tiktok_caption'],
                row['description'], row['tiktok_only'], row['stamped_date'], row['rerender_cmd'],
                row['edit_kit_dir'], row['is_evergreen'], row['historical_backlog'], row['ceo_override'],
                'WAIT_STAGE1', q1_id, now_iso()
            ))
            qcon.commit()
        finally:
            con_ro.close()
            qcon.close()
    return {
        'ok': True,
        'account': account,
        'channel_label': channel_label,
        'ep': ep,
        'stage1_card_id': q1_id,
        'url': f'https://terminal.mooniex.com/run#{q1_id}',
    }


def update_episode_media_dict(spec: dict) -> dict:
    """In-place media & HEADER_DATE swap for an already-approved episode without raising a new Review Card."""
    account = str(spec.get('account') or 'black_liquidity').strip().lower()
    ep = str(spec['ep']).strip()
    parsed_stamp = parse_stamped_date(spec.get('stamped_date'), spec.get('date_label'))
    if not parsed_stamp:
        raise ValueError(f'Invalid stamped_date: {spec.get("stamped_date")!r}')
    stamped_iso = parsed_stamp.isoformat()
    date_label = str(spec.get('date_label') or format_header_date_en(parsed_stamp)).strip()
    short_date = str(spec.get('short_date') or format_short_date_en(parsed_stamp)).strip()

    with _STAGE1_LOCK:
        qcon = get_db()
        try:
            erow = qcon.execute('SELECT * FROM bl_episodes WHERE account=? AND ep=?', (account, ep)).fetchone()
            if not erow:
                raise ValueError(f'Active episode {account}/{ep} not found in queue')
            row = dict(erow)
            vfile = str(spec.get('video_file') or row['video_file']).strip()
            cfile = str(spec.get('cover_file') or row['cover_file']).strip()
            chash = compute_episode_content_hash(vfile, cfile, row['description'])
            next_state = 'SCHEDULED_SLOT' if row['state'] == 'AWAITING_DATE_RERENDER' else row['state']
            qcon.execute(
                '''
                UPDATE bl_episodes
                SET video_file=?, cover_file=?, stamped_date=?, date_label=?, short_date=?,
                    content_hash=?, rerender_woken_for_date='', state=?, updated_at=?
                WHERE account=? AND ep=?
                ''',
                (vfile, cfile, stamped_iso, date_label, short_date, chash, next_state, now_iso(), account, ep),
            )
            qcon.commit()
        finally:
            qcon.close()
    return {'ok': True, 'account': account, 'ep': ep, 'stamped_date': stamped_iso, 'state': next_state}


def list_enriched_status(qcon: sqlite3.Connection) -> list[dict]:
    now_f = time.time()
    rows = [dict(r) for r in qcon.execute('SELECT * FROM bl_episodes ORDER BY scheduled_slot_ts ASC, account, ep').fetchall()]
    accounts = sorted({(r.get('account') or 'black_liquidity').strip().lower() for r in rows})
    sched_by_acc: dict[str, tuple[int, dict[str, dict]]] = {
        acc: compute_account_schedule(qcon, acc, now_f) for acc in accounts
    }
    enriched = []
    for r in rows:
        acc = (r.get('account') or 'black_liquidity').strip().lower()
        active_used, acc_sched = sched_by_acc.get(acc, (0, {}))
        enriched.append(enrich_episode_for_api(r, acc_sched.get(r['ep']), active_used))
    return enriched


def _handle_custom_day_input(qcon: sqlite3.Connection, row: dict, raw_note: str) -> None:
    account = (row.get('account') or 'black_liquidity').strip().lower()
    ep = row['ep']
    _, booked_counts = collect_account_scheduled_clips(qcon, account, exclude_ep=ep)
    res = parse_smart_day_number(raw_note, now_bkk().date(), booked_count_by_date=booked_counts)
    if not res.ok:
        q_cid = raise_date_confirm_card(row, res.ask_question, res.ask_why)
        qcon.execute(
            "UPDATE bl_episodes SET state='WAIT_DATE_CONFIRM', date_confirm_card_id=?, updated_at=? WHERE account=? AND ep=?",
            (q_cid, now_iso(), account, ep),
        )
        qcon.commit()
        print(f'[poster] {account}/{ep}: Ask-Again Safety Card raised ({res.reason}) -> {q_cid}', flush=True)
        return
    apply_smart_schedule_for_approval(qcon, row, mode='custom_day', target_date=res.target_date)


def tick_once() -> None:
    qcon = get_db()
    con_ro = sqlite3.connect(CONSOLE_DB_URI, uri=True, timeout=10.0)
    con_ro.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in qcon.execute('SELECT * FROM bl_episodes ORDER BY account, ep').fetchall()]
        for row in rows:
            ep = row['ep']
            account = (row.get('account') or 'black_liquidity').strip().lower()
            state = row['state']
            drain_ep_inbox(account, ep)

            if state in ('WAIT_STAGE1', 'WAIT_DATE_CONFIRM') and close_already_delivered_row(qcon, con_ro, row):
                continue

            if state == 'WAIT_STAGE1':
                q = fetch_question_row(con_ro, row['stage1_card_id'])
                if not q:
                    continue
                if q['status'] == 'answered':
                    s1_note = (q.get('answer_text') or '').strip()
                    s1_imgs_raw = q.get('comment_images')
                    s1_imgs = (
                        s1_imgs_raw if isinstance(s1_imgs_raw, str)
                        else json.dumps(s1_imgs_raw, ensure_ascii=False) if s1_imgs_raw else ''
                    )
                    qcon.execute(
                        'UPDATE bl_episodes SET stage1_note=?, stage1_comment_images=?, updated_at=? WHERE account=? AND ep=?',
                        (s1_note, s1_imgs, now_iso(), account, ep),
                    )
                    qcon.commit()
                    row['stage1_note'] = s1_note
                    row['stage1_comment_images'] = s1_imgs
                    decision = parse_review_card_decision(q, True)
                    if decision.action == 'revision':
                        qcon.execute(
                            'UPDATE bl_episodes SET state=?, revision_note=?, updated_at=? WHERE account=? AND ep=?',
                            ('NEEDS_REVISION', decision.note, now_iso(), account, ep),
                        )
                        qcon.commit()
                        wake_ai_for_revision(row, decision.note)
                    elif decision.action == 'custom_day':
                        _handle_custom_day_input(qcon, row, decision.note)
                    elif decision.action in ('urgent', 'queue'):
                        try:
                            apply_smart_schedule_for_approval(qcon, row, mode=decision.action)
                        except DayFullError:
                            q_cid = raise_date_confirm_card(
                                row,
                                'วันนี้โพสต์ครบเพดานสูงสุด 5/5 คลิปแล้ว — ต้องการลงวันพรุ่งนี้หรือระบุวันไหนครับ?',
                                'จำกัดสูงสุด 5 คลิป/วัน เพื่อป้องกันแพลตฟอร์มจำกัดการมองเห็น',
                            )
                            qcon.execute(
                                "UPDATE bl_episodes SET state='WAIT_DATE_CONFIRM', date_confirm_card_id=?, updated_at=? WHERE account=? AND ep=?",
                                (q_cid, now_iso(), account, ep),
                            )
                            qcon.commit()
                elif q['status'] == 'expired':
                    new_q1 = raise_stage1_card(row)
                    qcon.execute('UPDATE bl_episodes SET stage1_card_id=?, updated_at=? WHERE account=? AND ep=?', (new_q1, now_iso(), account, ep))
                    qcon.commit()

            elif state == 'WAIT_DATE_CONFIRM':
                dc_id = str(row.get('date_confirm_card_id') or '').strip()
                q_dc = fetch_question_row(con_ro, dc_id)
                if not q_dc:
                    continue
                if q_dc['status'] == 'answered':
                    ch = q_dc['answer_choice']
                    note = (q_dc['answer_text'] or '').strip()
                    if ch == 3:
                        rev_note = note or '(สั่งแก้ไข/ทำใหม่ จากการ์ดยืนยันวันโพสต์)'
                        qcon.execute(
                            "UPDATE bl_episodes SET state='NEEDS_REVISION', revision_note=?, date_confirm_card_id='', updated_at=? WHERE account=? AND ep=?",
                            (rev_note, now_iso(), account, ep),
                        )
                        qcon.commit()
                        wake_ai_for_revision(row, rev_note)
                    elif ch == 0 and not note:
                        apply_smart_schedule_for_approval(qcon, row, mode='queue')
                    elif ch == 1 and not note:
                        try:
                            apply_smart_schedule_for_approval(qcon, row, mode='urgent')
                        except DayFullError:
                            apply_smart_schedule_for_approval(qcon, row, mode='queue')
                    else:
                        # Option 3 (ch == 2) or comment-only day number typed directly
                        _handle_custom_day_input(qcon, row, note)
                elif q_dc['status'] == 'expired':
                    new_dc = raise_date_confirm_card(
                        row,
                        'การ์ดยืนยันวันโพสต์ใบเดิมหมดอายุ — ต้องการให้โพสต์วันที่เท่าไหร่ครับ?',
                        'ต่ออายุการ์ดยืนยันวันโพสต์อัตโนมัติเพื่อไม่ให้คิวค้าง',
                    )
                    qcon.execute(
                        'UPDATE bl_episodes SET date_confirm_card_id=?, updated_at=? WHERE account=? AND ep=?',
                        (new_dc, now_iso(), account, ep),
                    )
                    qcon.commit()

        # Flush all approved SCHEDULED_SLOT episodes to TikTok Draft + Telegram + Gmail immediately
        # (even when scheduled_slot_ts is on a future day; YT/FB remain held until scheduled_slot_ts!)
        now_f = time.time()
        due_rows = [
            dict(r) for r in qcon.execute(
                '''
                SELECT * FROM bl_episodes
                WHERE state = 'SCHEDULED_SLOT' AND next_retry_ts <= ?
                ORDER BY scheduled_slot_ts ASC, ep ASC
                ''',
                (now_f,),
            ).fetchall()
        ]
        for drow in due_rows:
            execute_due_scheduled_episode(qcon, drow)

        # Publish scheduled/deferred YT & FB API uploads ONLY once scheduled_slot_ts has arrived!
        retry_ytfb_rows = [
            dict(r) for r in qcon.execute(
                "SELECT * FROM bl_episodes WHERE state IN ('QUEUED_FOR_TIKTOK_SLOT', 'AWAITING_YTFB_ONLY') ORDER BY scheduled_slot_ts ASC, ep ASC"
            ).fetchall()
        ]
        for rrow in retry_ytfb_rows:
            now_ytfb = time.time()
            slot_ts = float(rrow.get('scheduled_slot_ts') or 0.0)
            if slot_ts > 0 and now_ytfb < slot_ts:
                # Hold staged files and defer YouTube & Facebook until scheduled_slot_ts arrives!
                continue
            if not should_cross_publish_ytfb(rrow):
                if rrow['state'] == 'AWAITING_YTFB_ONLY':
                    ensure_ytfb_cross_publish(qcon, rrow)
                    finalize_clean_if_all_done(qcon, rrow, str(rrow.get('publish_id') or ''))
                continue
            yt_done = str(rrow.get('yt_status') or '') in ('published', 'skipped')
            fb_done = str(rrow.get('fb_status') or '') in ('published', 'skipped')
            if not (yt_done and fb_done) and now_ytfb >= float(rrow.get('ytfb_next_retry_ts') or 0.0):
                allowed, guard_reason, next_allowed_ts = check_posting_guard(qcon, rrow, now_ytfb)
                if not allowed:
                    next_bkk = ts_to_thai_bkk(next_allowed_ts)
                    print(
                        f'[poster] {rrow["account"]}/{rrow["ep"]}: posting guard deferred live publish '
                        f'({guard_reason}, next_allowed={next_bkk})',
                        flush=True,
                    )
                    qcon.execute(
                        'UPDATE bl_episodes SET ytfb_next_retry_ts=?, updated_at=? WHERE account=? AND ep=?',
                        (next_allowed_ts, now_iso(), rrow['account'], rrow['ep']),
                    )
                    qcon.commit()
                    continue
                if not ensure_episode_header_date_ready(qcon, rrow, resolve_target_publish_dt_bkk(rrow, now_ytfb)):
                    continue
                res_retry = ensure_ytfb_cross_publish(qcon, rrow)
                if rrow['state'] == 'AWAITING_YTFB_ONLY' and res_retry['yt_done'] and res_retry['fb_done']:
                    finalize_clean_if_all_done(qcon, rrow, str(rrow.get('publish_id') or ''))
            elif rrow['state'] == 'AWAITING_YTFB_ONLY' and yt_done and fb_done:
                finalize_clean_if_all_done(qcon, rrow, str(rrow.get('publish_id') or ''))

        # Process TikTok 5-share/24h queued accounts strictly at their deterministic Snowflake unlock timestamp
        # (independent of future scheduled_slot_ts so TikTok Draft delivers as soon as a 24h slot opens!)
        queued_accounts = [
            r[0] for r in qcon.execute(
                "SELECT DISTINCT account FROM bl_episodes WHERE state = 'QUEUED_FOR_TIKTOK_SLOT'"
            ).fetchall()
        ]
        for acc in queued_accounts:
            refresh_active_slot_statuses(qcon, acc, min_age_s=STATUS_CHECK_INTERVAL_S)
            now_f = time.time()
            _, acc_sched = compute_account_schedule(qcon, acc, now_f)
            queued_acc = [
                dict(r) for r in qcon.execute(
                    "SELECT * FROM bl_episodes WHERE state = 'QUEUED_FOR_TIKTOK_SLOT' AND account = ? ORDER BY scheduled_slot_ts ASC, ep ASC",
                    (acc,),
                ).fetchall()
            ]
            for qrow in queued_acc:
                ep = qrow['ep']
                sched = acc_sched.get(ep)
                if not sched or now_f < sched['exact_unlock_ts']:
                    break

                if not ensure_episode_header_date_ready(qcon, qrow, resolve_target_publish_dt_bkk(qrow, now_f)):
                    continue

                existing_pub_id = str(qrow.get('publish_id') or '').strip()
                if existing_pub_id:
                    complete_delivery_and_clean(qcon, qrow, existing_pub_id)
                    now_f = time.time()
                    _, acc_sched = compute_account_schedule(qcon, acc, now_f)
                    continue

                vpath = QUEUE_DIR / qrow['video_file']
                print(f'[poster] {acc}/{ep}: Exact TikTok slot unlocked ({sched["unlock_bkk"]}) -> uploading to TikTok Draft...', flush=True)
                qcon.execute('UPDATE bl_episodes SET state=?, updated_at=? WHERE account=? AND ep=?', ('PUBLISHING', now_iso(), acc, ep))
                qcon.commit()

                ok, pub_id, detail = upload_to_tiktok_draft(acc, vpath, qrow['tiktok_caption'])
                if ok:
                    complete_delivery_and_clean(qcon, qrow, pub_id)
                    now_f = time.time()
                    _, acc_sched = compute_account_schedule(qcon, acc, now_f)
                else:
                    log_tail = redact_tiktok_error(detail, TIKTOK_ERROR_LOG_TAIL_CHARS)
                    print(
                        f'[poster] {acc}/{ep}: TikTok Draft queued-slot upload failed: {log_tail}',
                        flush=True,
                    )
                    next_ts = time.time() + FALLBACK_BACKOFF_S
                    if 'spam_risk_too_many_pending_share' not in detail:
                        err_sig = redact_tiktok_error(detail, 240)
                        prev_note = (qrow.get('revision_note') or '').strip()
                        if prev_note != err_sig:
                            qcon.execute('UPDATE bl_episodes SET revision_note=? WHERE account=? AND ep=?', (err_sig, acc, ep))
                            wake_cmo_stage2_outcome(qrow, ok=False, error=err_sig)
                            send_to_ceo(f'[MoonieX Poster Alert] คิว @{acc} ({ep}) พบข้อผิดพลาดที่ไม่ใช่โควต้าเต็ม:\n{err_sig}')
                    qcon.execute(
                        'UPDATE bl_episodes SET state=?, next_retry_ts=?, updated_at=? WHERE account=? AND ep=?',
                        ('QUEUED_FOR_TIKTOK_SLOT', next_ts, now_iso(), acc, ep),
                    )
                    qcon.commit()
                    break

        reconcile_missing_copy_post_cards(qcon, con_ro)
    finally:
        con_ro.close()
        qcon.close()


class PosterAPIHandler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path.startswith('/api/v1/poster/status'):
            qcon = get_db()
            episodes = list_enriched_status(qcon)
            qcon.close()
            self._send(200, {'ok': True, 'episodes': episodes})
        else:
            self._send(404, {'ok': False, 'error': 'not_found'})

    def do_POST(self) -> None:
        length = int(self.headers.get('Content-Length', '0'))
        raw = self.rfile.read(length).decode('utf-8') if length > 0 else '{}'
        try:
            payload = json.loads(raw)
        except Exception as exc:
            self._send(400, {'ok': False, 'error': f'invalid_json: {exc}'})
            return

        try:
            if self.path == '/api/v1/poster/enqueue':
                res = enqueue_episode_dict(payload)
                self._send(200, res)
            elif self.path == '/api/v1/poster/update-media':
                res = update_episode_media_dict(payload)
                self._send(200, res)
            elif self.path == '/api/v1/poster/flush':
                acc = payload.get('account')
                qcon = get_db()
                if acc:
                    qcon.execute("UPDATE bl_episodes SET next_retry_ts=0 WHERE state IN ('QUEUED_FOR_TIKTOK_SLOT', 'SCHEDULED_SLOT') AND account=?", (acc,))
                    refresh_active_slot_statuses(qcon, acc, min_age_s=0.0)
                else:
                    qcon.execute("UPDATE bl_episodes SET next_retry_ts=0 WHERE state IN ('QUEUED_FOR_TIKTOK_SLOT', 'SCHEDULED_SLOT')")
                    for r in qcon.execute("SELECT DISTINCT account FROM bl_episodes WHERE state='QUEUED_FOR_TIKTOK_SLOT'").fetchall():
                        refresh_active_slot_statuses(qcon, r[0], min_age_s=0.0)
                qcon.commit()
                episodes = list_enriched_status(qcon)
                qcon.close()
                self._send(200, {'ok': True, 'episodes': episodes})
            elif self.path == '/api/v1/poster/test-mail':
                res = send_mooniex_poster_gmail(
                    channel_name=payload.get('channel_name', 'Black Liquidity'),
                    account=payload.get('account', 'black_liquidity'),
                    ep_disp=payload.get('ep_disp', 'EP.14'),
                    title=payload.get('title', 'เทรดในห้องนอนบ้านแม่ ทุบหุ้นสหรัฐฯ หาย 36 ล้านล้าน'),
                    date_label=payload.get('date_label', '24 NOV 2026'),
                    slot_summary_th=payload.get('slot_summary_th', 'คิว 18 ธ.ค. (ลำดับ 1/1 ของวัน) · แนะนำโพสต์ 16:00 น.'),
                    card_id=payload.get('card_id'),
                    replace_card_mail=False,
                )
                self._send(200, res)
            else:
                self._send(404, {'ok': False, 'error': 'not_found'})
        except Exception as exc:
            self._send(400, {'ok': False, 'error': str(exc)})


def start_api_server() -> None:
    srv = ThreadingHTTPServer((API_HOST, API_PORT), PosterAPIHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    print(f'[poster] HTTP API listening on http://{API_HOST}:{API_PORT}/api/v1/poster/*', flush=True)

    if TLS_CERT.is_file() and TLS_KEY.is_file():
        class ReadOnlyTailnetHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def _cors(self) -> None:
                self.send_header('Access-Control-Allow-Origin', 'https://terminal.mooniex.com')
                self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
                self.send_header('Cache-Control', 'no-store')

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self) -> None:
                if self.path.startswith('/api/v1/poster/status'):
                    qcon = get_db()
                    episodes = list_enriched_status(qcon)
                    qcon.close()
                    active = [
                        {
                            'account': e['account'],
                            'channel_display': e['channel_display'],
                            'ep': e['ep'],
                            'ep_display': e['ep_display'],
                            'short_date': e['short_date'],
                            'title': e['title'],
                            'state': e['state'],
                            'stage1_card_id': e['stage1_card_id'],
                            'date_confirm_card_id': e.get('date_confirm_card_id') or None,
                            'approval_mode': e.get('approval_mode') or '',
                            'slot_date_bkk': e.get('slot_date_bkk') or '',
                            'slot_time_bkk': e.get('slot_time_bkk') or '',
                            'slot_index_in_day': e.get('slot_index_in_day') or 1,
                            'slot_total_in_day': e.get('slot_total_in_day') or 1,
                            'slot_summary_th': e.get('slot_summary_th') or '',
                            'stamped_date': e.get('stamped_date') or '',
                            'publish_id': e.get('publish_id'),
                            'tiktok_draft_delivered': e.get('tiktok_draft_delivered', False),
                            'ytfb_scheduled_bkk': e.get('ytfb_scheduled_bkk'),
                            'yt_status': e.get('yt_status') or '',
                            'fb_status': e.get('fb_status') or '',
                            'status_detail_th': e.get('status_detail_th') or '',
                            'queue_pos': e['queue_pos'],
                            'active_slots_used': e['active_slots_used'],
                            'unlock_at': e['unlock_at'],
                            'unlock_bkk': e['unlock_bkk'],
                            'requester': e['requester'],
                        }
                        for e in episodes
                        if e.get('state') in LIVE_QUEUE_STATES
                    ]
                    raw = json.dumps({'ok': True, 'queue': active}, ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self._cors()
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.send_response(404)
                    self._cors()
                    self.end_headers()

        try:
            tsrv = ThreadingHTTPServer((TAILNET_HOST, TAILNET_HTTPS_PORT), ReadOnlyTailnetHandler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(TLS_CERT), keyfile=str(TLS_KEY))
            tsrv.socket = ctx.wrap_socket(tsrv.socket, server_side=True)
            t2 = threading.Thread(target=tsrv.serve_forever, daemon=True)
            t2.start()
            print(f'[poster] Tailnet HTTPS status listening on https://{TAILNET_HOST}:{TAILNET_HTTPS_PORT}/api/v1/poster/status', flush=True)
        except Exception as exc:
            print(f'[poster] Tailnet HTTPS bind skipped: {exc}', flush=True)


def cmd_enqueue_json(args: argparse.Namespace) -> int:
    spec = json.loads(Path(args.spec).read_text(encoding='utf-8'))
    res = enqueue_episode_dict(spec)
    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    qcon = get_db()
    rows = list_enriched_status(qcon)
    print(json.dumps(rows, indent=2, ensure_ascii=False))
    qcon.close()
    return 0


def cmd_flush(args: argparse.Namespace) -> int:
    qcon = get_db()
    if args.account:
        qcon.execute("UPDATE bl_episodes SET next_retry_ts = 0 WHERE state IN ('QUEUED_FOR_TIKTOK_SLOT', 'SCHEDULED_SLOT') AND account = ?", (args.account,))
        refresh_active_slot_statuses(qcon, args.account, min_age_s=0.0)
    else:
        qcon.execute("UPDATE bl_episodes SET next_retry_ts = 0 WHERE state IN ('QUEUED_FOR_TIKTOK_SLOT', 'SCHEDULED_SLOT')")
        for r in qcon.execute("SELECT DISTINCT account FROM bl_episodes WHERE state = 'QUEUED_FOR_TIKTOK_SLOT'").fetchall():
            refresh_active_slot_statuses(qcon, r[0], min_age_s=0.0)
    qcon.commit()
    qcon.close()
    print('FLUSH_OK', flush=True)
    return 0


def cmd_test_mail(args: argparse.Namespace) -> int:
    res = send_mooniex_poster_gmail(
        channel_name=args.channel,
        account=args.account,
        ep_disp=args.ep,
        title=args.title,
        date_label=args.date,
        slot_summary_th='คิว 18 ธ.ค. (ลำดับ 1/1 ของวัน) · แนะนำโพสต์ 16:00 น.',
        card_id=None,
        replace_card_mail=False,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
    return 0


def cmd_send_blocker(args: argparse.Namespace) -> int:
    body = sys.stdin.read()
    ok = _send_blocker_via_mailbox(args.role, args.subject, body)
    return 0 if ok else 1


def cmd_daemon(_args: argparse.Namespace) -> int:
    get_db()
    start_api_server()
    print('[poster] multi-channel MoonieX Poster Smart Queue daemon running (16:00 anchor, 03:00 date sync, zero-spam)...', flush=True)
    while True:
        try:
            tick_once()
        except Exception as exc:
            print(f'[poster] tick error: {exc}', file=sys.stderr, flush=True)
        time.sleep(2.0)


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_enq = sub.add_parser('enqueue')
    p_enq.add_argument('--spec', required=True)
    p_enq.set_defaults(func=cmd_enqueue_json)

    p_fl = sub.add_parser('flush')
    p_fl.add_argument('--account', default=None)
    p_fl.set_defaults(func=cmd_flush)

    p_tm = sub.add_parser('test-mail')
    p_tm.add_argument('--channel', default='Black Liquidity')
    p_tm.add_argument('--account', default='black_liquidity')
    p_tm.add_argument('--ep', default='EP.14')
    p_tm.add_argument('--title', default='เทรดในห้องนอนบ้านแม่ ทุบหุ้นสหรัฐฯ หาย 36 ล้านล้าน (ตัวอย่างทดสอบ)')
    p_tm.add_argument('--date', default='24 NOV 2026')
    p_tm.set_defaults(func=cmd_test_mail)

    p_st = sub.add_parser('status')
    p_st.set_defaults(func=cmd_status)

    p_dm = sub.add_parser('daemon')
    p_dm.set_defaults(func=cmd_daemon)

    p_sb = sub.add_parser('send-blocker')
    p_sb.add_argument('--role', choices=TIKTOK_BLOCKER_ROLES, required=True)
    p_sb.add_argument('--subject', required=True)
    p_sb.set_defaults(func=cmd_send_blocker)

    args = ap.parse_args()
    return int(args.func(args))


if __name__ == '__main__':
    sys.exit(main())
