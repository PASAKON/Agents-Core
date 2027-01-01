"""An ep that already reached the TikTok inbox is never submitted, or asked about, twice."""
from __future__ import annotations

import sqlite3

import pytest

from tools import bl_flow_manager as bfm

SPEC = {
    'account': 'mypasakon', 'ep': 'EPX', 'date_label': '1 Jan 2027', 'short_date': '1 Jan',
    'title': 't', 'video_file': 'v.mp4', 'cover_file': 'c.jpg', 'description': 'd #a',
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    console_db = tmp_path / 'console.db'
    con = sqlite3.connect(console_db)
    con.execute(
        'CREATE TABLE run_questions (id TEXT PRIMARY KEY, status TEXT, answer_choice INTEGER, '
        'answer_label TEXT, answer_text TEXT, answered_at TEXT)'
    )
    con.commit()
    con.close()
    (tmp_path / 'v.mp4').write_bytes(b'v')
    (tmp_path / 'c.jpg').write_bytes(b'c')
    monkeypatch.setattr(bfm, 'QUEUE_DIR', tmp_path)
    monkeypatch.setattr(bfm, 'QUEUE_DB', tmp_path / 'q.db')
    monkeypatch.setattr(bfm, 'CONSOLE_DB_URI', f'file:{console_db}?mode=ro')
    monkeypatch.setattr(bfm, 'validate_hashtags', lambda *_: (True, ''))
    monkeypatch.setattr(bfm, 'drain_ep_inbox', lambda *_: None)
    calls = {'raised': [], 'cancelled': [], 'db': console_db}

    def raise_card(row):
        cid = f'Q-{len(calls["raised"]) + 1}'
        calls['raised'].append(cid)
        return cid

    monkeypatch.setattr(bfm, 'raise_stage1_card', raise_card)
    monkeypatch.setattr(bfm, 'cancel_stage1_card', lambda cid, *_: calls['cancelled'].append(cid))

    def no_network(*_a, **_k):
        raise AssertionError('no upload or message may start here')

    for name in ('upload_to_tiktok_draft', 'apply_smart_schedule_for_approval', 'send_to_ceo'):
        monkeypatch.setattr(bfm, name, no_network)
    return calls


def _sql(sql, args=()):
    con = bfm.get_db()
    rows = [dict(r) for r in con.execute(sql, args).fetchall()]
    con.commit()
    con.close()
    return rows


def _log_done(account='mypasakon', ep='EPX'):
    _sql(
        "INSERT INTO bl_completed_log (account, ep, publish_id, cleaned_at) VALUES (?, ?, 'pub-1', '2026-12-31')",
        (account, ep),
    )


def _card(env, status, cid='Q-1', choice=None):
    con = sqlite3.connect(env['db'])
    con.execute('INSERT INTO run_questions (id, status, answer_choice) VALUES (?, ?, ?)', (cid, status, choice))
    con.commit()
    con.close()


def test_submit_of_a_delivered_ep_is_refused_before_any_card(env):
    _log_done()
    with pytest.raises(ValueError, match='already delivered.*pub-1'):
        bfm.enqueue_episode_dict(dict(SPEC))
    assert env['raised'] == []
    assert _sql('SELECT * FROM bl_episodes') == []


def test_submit_is_refused_while_only_youtube_and_facebook_are_left(env):
    bfm.enqueue_episode_dict(dict(SPEC))
    _sql("UPDATE bl_episodes SET state='AWAITING_YTFB_ONLY', publish_id='pub-2'")
    with pytest.raises(ValueError, match='already delivered.*pub-2'):
        bfm.enqueue_episode_dict(dict(SPEC))
    assert _sql('SELECT publish_id FROM bl_episodes') == [{'publish_id': 'pub-2'}]


def test_other_account_or_new_ep_name_still_submits(env):
    _log_done(account='black_liquidity')
    _log_done(ep='OTHER')
    assert bfm.enqueue_episode_dict(dict(SPEC))['stage1_card_id'] == 'Q-1'
    _log_done()
    assert bfm.enqueue_episode_dict({**SPEC, 'ep': 'EPXV2'})['stage1_card_id'] == 'Q-2'


@pytest.mark.parametrize('status', ['expired', 'cancelled', 'answered', 'pending'])
def test_tick_closes_a_waiting_row_whose_ep_was_delivered(env, tmp_path, status):
    bfm.enqueue_episode_dict(dict(SPEC))
    _log_done()
    _card(env, status, choice=0)
    bfm.tick_once()
    assert _sql('SELECT * FROM bl_episodes') == []
    assert env['raised'] == ['Q-1']
    assert env['cancelled'] == (['Q-1'] if status == 'pending' else [])
    assert (tmp_path / 'v.mp4').exists() and (tmp_path / 'c.jpg').exists()


def test_tick_still_renews_an_expired_card_for_an_undelivered_ep(env):
    bfm.enqueue_episode_dict(dict(SPEC))
    _card(env, 'expired')
    bfm.tick_once()
    assert env['raised'] == ['Q-1', 'Q-2']
    assert _sql('SELECT stage1_card_id FROM bl_episodes') == [{'stage1_card_id': 'Q-2'}]
