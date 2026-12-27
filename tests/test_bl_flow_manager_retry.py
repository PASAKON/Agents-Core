"""Offline tests for bl_flow_manager retry backoff, token redaction, and daemon-safe blocker letters."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

from tools import bl_flow_manager as bfm

TOOL = Path(__file__).resolve().parent.parent / 'tools' / 'bl_flow_manager.py'

DIRECT_PATH_PROBE = """
import io, os, runpy, sys, types

tool = sys.argv[1]
# Simulate a systemd service running the script directly by path with no org identity
for key in (
    'PYTHONPATH', 'ORG_DB_URL', 'CXO_ROLE', 'CXO_SESSION_ID', 'CXO_SESSION',
    'CTO_SESSION_ID', 'CTO_SESSION', 'ORG_SESSION_ID', 'CLAUDECODE', 'ORG_AS_CEO',
):
    os.environ.pop(key, None)

sys.path[0] = tool.rsplit('/', 1)[0]
ns = runpy.run_path(tool, run_name='probe')

import lib.mailbox as mb
import lib.telegram_out as tg
import tools.agent_transport as at
import tools.mail_wake as mw
import tools.poster_smart_queue as psq

sent = []
woken = []
at._active_session_id = lambda role, locks_dir=None: f'{role}1234'
mb.send = lambda *a, **kw: sent.append((a, kw)) or '/fake/letter.json'
mw.wake = lambda box, label: woken.append((box, label)) or {'box': box, 'woke': True}

ok = ns['send_blocker_letter']('cto', 'test-subj', 'test-body')
assert ok is True, 'send_blocker_letter returned False under clean service env'
assert len(sent) == 1
args, kw = sent[0]
assert args == ('cto', 'cto1234', 'test-body', 'system', 'tiktok-poster')
assert kw == {'kind': 'blocker', 'subject': 'test-subj'}
assert woken == [('cto-cto1234', 'TIKTOK-POSTER')]
print('OK:' + mb.__file__)
"""


def _seed_episode(qcon: sqlite3.Connection, account: str = 'black_liquidity', ep: str = 'EP.99') -> None:
    qcon.execute(
        '''
        INSERT INTO bl_episodes (
            account, ep, project, channel_label, date_label, short_date, title,
            video_file, cover_file, tiktok_caption, description, state,
            updated_at, next_retry_ts, tiktok_fail_count,
            tiktok_blocker_cmo_sent, tiktok_blocker_cto_sent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0)
        ''',
        (
            account,
            ep,
            'BlackLiquidity',
            'Black Liquidity',
            '2026-12-27',
            '27 Dec',
            'Test Episode',
            'test.mp4',
            'test.jpg',
            'cap',
            '#blackliquidity #test',
            'SCHEDULED_SLOT',
            bfm.now_iso(),
            0.0,
        ),
    )
    qcon.commit()


def _fetch_episode(qcon: sqlite3.Connection, account: str = 'black_liquidity', ep: str = 'EP.99') -> dict[str, Any]:
    return dict(
        qcon.execute('SELECT * FROM bl_episodes WHERE account=? AND ep=?', (account, ep)).fetchone()
    )


def _setup_isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    monkeypatch.setattr(bfm, 'QUEUE_DIR', tmp_path)
    monkeypatch.setattr(bfm, 'QUEUE_DB', tmp_path / 'bl_queue.db')
    qcon = bfm.get_db()
    _seed_episode(qcon)
    monkeypatch.setattr(bfm, 'ensure_episode_header_date_ready', lambda *a, **kw: True)
    monkeypatch.setattr(bfm, 'refresh_active_slot_statuses', lambda *a, **kw: None)
    monkeypatch.setattr(bfm, 'get_active_pending_slots', lambda *a, **kw: [])
    return qcon


def test_redact_tiktok_error_strips_secrets_and_caps_300_chars() -> None:
    raw = (
        'prefix-' + ('X' * 250)
        + ' Authorization: Bearer SECRET_BEARER_123456'
        + ' bot123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5'
        + ' act.tok_secret_999 rft.ref_secret_888'
        + ' access_token=tok_query_111&refresh_token=ref_query_222'
        + ' {"access_token": "json_acc_333", "client_secret": "json_sec_444", "token": "with spaces 555"}'
        + ' api_key=my_api_key_666 key=my_key_777 http_status=502 error_code=internal_error'
    )
    out = bfm.redact_tiktok_error(raw, 300)
    assert len(out) <= 300
    for leaked in (
        'SECRET_BEARER_123456',
        'AAHdqTcvCH1vGWJxfSeofSAs0K5',
        'tok_secret_999',
        'ref_secret_888',
        'tok_query_111',
        'ref_query_222',
        'json_acc_333',
        'json_sec_444',
        'with spaces 555',
        'my_api_key_666',
        'my_key_777',
    ):
        assert leaked not in out
    assert 'http_status=502' in out
    assert 'error_code=internal_error' in out


def test_compute_tiktok_retry_delay_schedule() -> None:
    assert [bfm.compute_tiktok_retry_delay(n) for n in (1, 2, 3, 4, 5, 6)] == [
        300.0,
        300.0,
        600.0,
        1200.0,
        1800.0,
        1800.0,
    ]


def test_send_blocker_letter_uses_service_mailbox_under_empty_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from lib import mailbox
    from tools import agent_transport, mail_wake

    sent: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    woken: list[tuple[str, str]] = []

    monkeypatch.setattr(os, 'environ', {})
    monkeypatch.setattr(agent_transport, '_active_session_id', lambda role: {'cmo': 'cmo11', 'cto': 'cto22'}.get(role))
    monkeypatch.setattr(
        mailbox,
        'send',
        lambda *args, **kwargs: (sent.append((args, kwargs)) or Path('/fake/letter.json')),
    )
    monkeypatch.setattr(mail_wake, 'wake', lambda box, label: (woken.append((box, label)) or {'woke': True}))

    assert bfm.send_blocker_letter('cmo', 'Subj CMO', 'Body CMO') is True
    assert bfm.send_blocker_letter('cto', 'Subj CTO', 'Body CTO') is True
    assert sent == [
        (('cmo', 'cmo11', 'Body CMO', 'system', 'tiktok-poster'), {'kind': 'blocker', 'subject': 'Subj CMO'}),
        (('cto', 'cto22', 'Body CTO', 'system', 'tiktok-poster'), {'kind': 'blocker', 'subject': 'Subj CTO'}),
    ]
    assert woken == [('cmo-cmo11', 'TIKTOK-POSTER'), ('cto-cto22', 'TIKTOK-POSTER')]


def test_send_blocker_letter_returns_false_when_mailbox_write_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from lib import mailbox
    from tools import agent_transport

    monkeypatch.setattr(agent_transport, '_active_session_id', lambda role: 'cto22')

    def boom(*_a: Any, **_kw: Any) -> Path:
        raise PermissionError('read-only inbox')

    monkeypatch.setattr(mailbox, 'send', boom)
    assert bfm.send_blocker_letter('cto', 'Subj', 'Body') is False


def test_send_blocker_letter_falls_back_to_org_python_on_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[list[str], str]] = []

    def fail_import(*_a: Any, **_kw: Any) -> bool:
        raise ImportError('no yaml in system python')

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        captured.append((cmd, kwargs.get('input', '')))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    monkeypatch.setattr(bfm, '_send_blocker_via_mailbox', fail_import)
    monkeypatch.setattr(bfm.subprocess, 'run', fake_run)

    assert bfm.send_blocker_letter('cto', 'Fallback Subj', 'Fallback Body') is True
    assert len(captured) == 1
    cmd, body_in = captured[0]
    assert cmd[:2] == ['bash', bfm.ORG_PYTHON]
    assert 'send-blocker' in cmd
    assert '--role' in cmd and 'cto' in cmd
    assert '--subject' in cmd and 'Fallback Subj' in cmd
    assert body_in == 'Fallback Body'


def test_script_runs_by_path_with_service_env(tmp_path: Path) -> None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in (
            'PYTHONPATH', 'ORG_DB_URL', 'CXO_ROLE', 'CXO_SESSION_ID', 'CXO_SESSION',
            'CTO_SESSION_ID', 'CTO_SESSION', 'ORG_SESSION_ID', 'CLAUDECODE', 'ORG_AS_CEO',
        )
    }
    script = tmp_path / 'probe.py'
    script.write_text(DIRECT_PATH_PROBE, encoding='utf-8')
    proc = subprocess.run(
        [sys.executable, str(script), str(TOOL)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.strip().startswith('OK:')
    assert Path(proc.stdout.strip()[3:]) == TOOL.parent.parent / 'lib' / 'mailbox.py'


def test_per_role_retry_flags_and_telegram_fallback_when_both_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    qcon = _setup_isolated_db(tmp_path, monkeypatch)
    tg_calls: list[str] = []
    wake_calls: list[dict[str, Any]] = []
    letter_attempts: list[str] = []
    role_results = {
        'cmo': [False, True],
        'cto': [False, False, True],
    }

    def fake_send_letter(role: str, subj: str, body: str) -> bool:
        letter_attempts.append(role)
        assert 'ULTRA_SECRET_TOK' not in body
        assert 'QUERY_SECRET_TOK' not in body
        return role_results[role].pop(0)

    monkeypatch.setattr(bfm, 'send_to_ceo', lambda msg: tg_calls.append(msg))
    monkeypatch.setattr(bfm, 'wake_cmo_stage2_outcome', lambda row, **kw: wake_calls.append(kw))
    monkeypatch.setattr(bfm, 'send_blocker_letter', fake_send_letter)

    secret_detail = (
        ('A' * 350)
        + ' Authorization: Bearer ULTRA_SECRET_TOK'
        + ' access_token=QUERY_SECRET_TOK'
        + ' err=upstream_timeout'
    )
    monkeypatch.setattr(bfm, 'upload_to_tiktok_draft', lambda *a: (False, '', secret_detail))

    # Fail 1-2: Telegram + stage2 wake, 300s delay, no blocker letters yet
    for idx in (1, 2):
        bfm.execute_due_scheduled_episode(qcon, _fetch_episode(qcon))
        row = _fetch_episode(qcon)
        assert row['tiktok_fail_count'] == idx
        assert row['tiktok_blocker_cmo_sent'] == 0
        assert row['tiktok_blocker_cto_sent'] == 0
        out = capsys.readouterr().out
        assert f'count={idx}' in out and 'ULTRA_SECRET_TOK' not in out

    assert len(tg_calls) == 2
    assert len(wake_calls) == 2
    assert letter_attempts == []

    # Fail 3: BOTH cmo and cto fail -> flags stay 0, Telegram KEEPS alerting, delay 600s
    t0 = time.time()
    bfm.execute_due_scheduled_episode(qcon, _fetch_episode(qcon))
    r3 = _fetch_episode(qcon)
    assert r3['tiktok_fail_count'] == 3
    assert r3['tiktok_blocker_cmo_sent'] == 0
    assert r3['tiktok_blocker_cto_sent'] == 0
    assert t0 + 598 <= r3['next_retry_ts'] <= time.time() + 602
    assert len(tg_calls) == 3
    assert letter_attempts == ['cmo', 'cto']

    # Fail 4: cmo succeeds, cto still fails -> cmo_sent=1, cto_sent=0, Telegram pauses, delay 1200s
    t0 = time.time()
    bfm.execute_due_scheduled_episode(qcon, _fetch_episode(qcon))
    r4 = _fetch_episode(qcon)
    assert r4['tiktok_fail_count'] == 4
    assert r4['tiktok_blocker_cmo_sent'] == 1
    assert r4['tiktok_blocker_cto_sent'] == 0
    assert t0 + 1198 <= r4['next_retry_ts'] <= time.time() + 1202
    assert len(tg_calls) == 3
    assert letter_attempts == ['cmo', 'cto', 'cmo', 'cto']

    # Fail 5: cmo skipped (already sent), cto succeeds -> both flags=1, delay capped at 1800s
    t0 = time.time()
    bfm.execute_due_scheduled_episode(qcon, _fetch_episode(qcon))
    r5 = _fetch_episode(qcon)
    assert r5['tiktok_fail_count'] == 5
    assert r5['tiktok_blocker_cmo_sent'] == 1
    assert r5['tiktok_blocker_cto_sent'] == 1
    assert t0 + 1798 <= r5['next_retry_ts'] <= time.time() + 1802
    assert len(tg_calls) == 3
    assert letter_attempts == ['cmo', 'cto', 'cmo', 'cto', 'cto']

    # Fail 6: no repeat letters or Telegram, delay stays capped at 1800s
    t0 = time.time()
    bfm.execute_due_scheduled_episode(qcon, _fetch_episode(qcon))
    r6 = _fetch_episode(qcon)
    assert r6['tiktok_fail_count'] == 6
    assert t0 + 1798 <= r6['next_retry_ts'] <= time.time() + 1802
    assert len(tg_calls) == 3
    assert len(letter_attempts) == 5

    # Redaction check across all Telegram messages
    for msg in tg_calls:
        assert 'ULTRA_SECRET_TOK' not in msg
        assert 'QUERY_SECRET_TOK' not in msg

    # Success resets fail count and both per-role flags
    monkeypatch.setattr(bfm, 'record_tiktok_slot', lambda *a, **kw: None)
    monkeypatch.setattr(bfm, 'should_cross_publish_ytfb', lambda *a, **kw: False)
    monkeypatch.setattr(bfm, 'ensure_ytfb_cross_publish', lambda *a, **kw: None)
    row = _fetch_episode(qcon)
    row['tiktok_notified'] = 1
    bfm.complete_delivery_and_clean(qcon, row, 'v2.pub.123')
    cleared = _fetch_episode(qcon)
    assert cleared['tiktok_fail_count'] == 0
    assert cleared['tiktok_blocker_cmo_sent'] == 0
    assert cleared['tiktok_blocker_cto_sent'] == 0
    qcon.close()


def test_wake_cmo_stage2_outcome_redacts_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from lib import mailbox
    from tools import send_to_cxo

    sent_bodies: list[str] = []
    monkeypatch.setattr(bfm, 'resolve_cmo_active_box', lambda: 'cmo-cmo99')
    monkeypatch.setattr(
        mailbox,
        'send',
        lambda role, sid, body, *a, **kw: (sent_bodies.append(body) or Path('/fake/msg.json')),
    )
    monkeypatch.setattr(send_to_cxo, '_attempt_wake', lambda *a, **kw: None)

    row = {'account': 'black_liquidity', 'ep': 'EP.7', 'channel_label': 'Black Liquidity'}
    bfm.wake_cmo_stage2_outcome(
        row,
        ok=False,
        error='Authorization: Bearer NEVER_LEAK_ME access_token=NO_QUERY_LEAK err=500',
    )
    assert len(sent_bodies) == 1
    assert 'NEVER_LEAK_ME' not in sent_bodies[0]
    assert 'NO_QUERY_LEAK' not in sent_bodies[0]
    assert 'err=500' in sent_bodies[0]
