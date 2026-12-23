"""Offline resume resolution and launcher wiring guards (#240, #173)."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UUID = '12345678-abcd-1234-abcd-1234abcd1234'


@pytest.fixture
def resolver(tmp_path):
    locks = tmp_path / 'locks'
    locks.mkdir()
    python = tmp_path / 'fake org-python'
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$FAKE_UUID"\nprintf "%s\\n" "$@" > "$FAKE_ARGS"\n')
    python.chmod(0o755)
    args = tmp_path / 'args'
    env = dict(os.environ, RESOLVE_LOCKS_DIR=str(locks), RESOLVE_ORG_PYTHON=str(python),
               FAKE_UUID='', FAKE_ARGS=str(args))

    def run(value, output='', file=None):
        if file is not None:
            (locks / 'cfo-abcd1234.uuid').write_text(file)
        return subprocess.run(['bash', str(ROOT / 'scripts/resolve-resume-id.sh'), 'cfo', value],
                              env=dict(env, FAKE_UUID=output), capture_output=True, text=True)

    return run, args


@pytest.mark.parametrize('value', [UUID, UUID.upper()])
def test_full_uuid_unchanged(resolver, value):
    run, args = resolver
    result = run(value)
    assert result.returncode == 0
    assert result.stdout == value + '\n'
    assert result.stderr == ''
    assert not args.exists()


def test_uuid_file_first(resolver):
    run, args = resolver
    result = run('abcd1234', output='bad', file=UUID + '\n')
    assert result.returncode == 0
    assert result.stdout == UUID + '\n'
    assert not args.exists()


@pytest.mark.parametrize('file', [None, '', 'not-a-uuid'])
def test_session_status_fallback(resolver, file):
    run, args = resolver
    result = run('abcd1234', output=UUID, file=file)
    assert result.returncode == 0
    assert result.stdout == UUID + '\n'
    assert args.read_text().splitlines() == [
        '-m', 'tools.session_status', 'resume', '--role', 'cfo', '--session-id', 'abcd1234']


@pytest.mark.parametrize('output', ['', 'abcd1234', 'bad\n' + UUID])
def test_unresolved_refused(resolver, output):
    run, _ = resolver
    result = run('abcd1234', output=output)
    assert result.returncode == 2
    assert result.stdout == ''
    assert len(result.stderr.splitlines()) == 1
    assert 'cfo-abcd1234.uuid' in result.stderr
    assert 'c_level_sessions.resume_uuid' in result.stderr


@pytest.mark.parametrize('value', ['abc', 'ABCD1234', 'abcd12345', ''])
def test_invalid_input_refused(resolver, value):
    run, args = resolver
    result = run(value)
    assert result.returncode == 2
    assert result.stdout == ''
    assert 'expected 8 lowercase hex' in result.stderr
    assert not args.exists()


@pytest.mark.parametrize('name', ['cxo', 'cto'])
def test_bash_launcher_wiring(name):
    script = ROOT / f'scripts/{name}-claude.sh'
    result = subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    code = script.read_text()
    block = code[code.index('# Resolve explicit resume'):code.index('done', code.index('# Resolve explicit resume'))]
    assert '-r|--resume)' in block
    assert '"${ARGS[i+1]}" != -*' in block
    assert 'ARGS[i+1]="$(bash "$ROOT/scripts/resolve-resume-id.sh"' in block
    assert '|| exit 2' in block
    assert code.index('resolve-resume-id.sh') < code.index('MCP_CONFIG=')
    assert '-r|--resume|-c|--continue) FORK_ARGS=(--fork-session)' in code
    assert '/opt/agents-wikis' not in code
    assert '/opt/mooniex-wikis' not in code


@pytest.mark.parametrize('name', ['cxo', 'cto'])
@pytest.mark.parametrize('flag', ['-r', '--resume'])
def test_bash_launcher_refuses_before_side_effects(name, flag):
    argv = ['bash', str(ROOT / f'scripts/{name}-claude.sh')]
    if name == 'cxo':
        argv += ['--role', 'cfo']
    result = subprocess.run(argv + [flag, 'invalid'], capture_output=True, text=True)
    assert result.returncode == 2
    assert result.stdout == ''
    assert result.stderr == 'refuse to resume: expected 8 lowercase hex characters or a full UUID\n'


def test_windows_resume_wiring():
    code = '\n'.join(line for line in (ROOT / 'windows/cxo-claude.ps1').read_text().splitlines()
                     if not line.lstrip().startswith('#'))
    block = code[code.index('$uuidPattern ='):code.index('$py3 =')]
    assert "@('-r', '--resume')" in block
    assert "$RemainingArgs[$i + 1].StartsWith('-')" in block
    assert "-cnotmatch '^[0-9a-f]{8}$'" in block
    assert 'if ($resumeId -cmatch $uuidPattern) { continue }' in block
    assert 'state\\locks\\$Role-$resumeId.uuid' in block
    assert '& $venvPy -m tools.session_status resume --role $Role --session-id $resumeId' in block
    assert block.index('Get-Content') < block.index('tools.session_status')
    assert '$RemainingArgs[$i] = $resumeTarget' in block
    assert '[Console]::Error.WriteLine' in block and 'exit 2' in block
    assert code.index('$RemainingArgs[$i] = $resumeTarget') < code.index('New-Item')
    assert '--fork-session' in code


PASEO = '856c6973-1111-4222-8333-ae055787bd8d'      # made by Paseo: does not end in the org id


@pytest.mark.parametrize('resume,uuid,env,want', [
    ('7bc6c57d', PASEO, {}, '7bc6c57d'),
    ('7bc6c57d', PASEO, {'CXO_SESSION_ID': '7bc6c57d'}, '7bc6c57d'),
    ('7bc6c57d', PASEO, {'CXO_SESSION_ID': '0badc0de'}, '7bc6c57d'),        # inherited from a parent shell
    (UUID, UUID, {'CXO_SESSION_ID': '0badc0de'}, 'abcd1234'),               # as before
    ('abcd1234', UUID, {}, 'abcd1234'),
    (UUID, UUID, {'CXO_SESSION_ID': 'fresh'}, 'fresh'),
])
def test_a_resumed_session_keeps_its_org_id(tmp_path, resume, uuid, env, want):
    """The launcher's own lines, from the arguments to the flags claude gets."""
    code = (ROOT / 'scripts/cxo-claude.sh').read_text()

    def part(start, end):
        return code[code.index(start):code.index(end, code.index(start))]

    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts/resolve-resume-id.sh').write_text(f'echo {uuid}\n')
    fork = code[code.index('FORK_ARGS=()'):]
    script = '\n'.join([
        'set -euo pipefail', f'ROOT={tmp_path}', 'ROLE=cgo', 'SESSION_OVERRIDE=""', f'ARGS=(--resume {resume})',
        part('RESUME_UUID=""\n', '# --- SomPong'),
        part('if [ -n "$SESSION_OVERRIDE" ]; then\n  CXO_SESSION_ID=', 'export CXO_SESSION_ID\n'),
        part('if [[ "$CXO_SESSION_ID" =~ ^[0-9a-f]{8}$ ]]; then\n  CXO_UUID=', 'if [ "${ORG_PH_SHELL:-0}" = 1 ]'),
        'for a in "${ARGS[@]}"; do case "$a" in -r|--resume) FORK=--fork-session ;; esac; done',
        'printf "%s\\n" "$CXO_SESSION_ID" "$CXO_UUID" "${ARGS[1]}" "$FORK"',
    ])
    assert '--fork-session' in fork
    clean = {k: v for k, v in os.environ.items() if k not in ('CXO_SESSION_ID', 'TMUX')}
    r = subprocess.run(['bash', '-c', script], env={**clean, **env}, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    sid, new, source, _ = r.stdout.split()
    assert sid == want and source == uuid       # claude resumes the real conversation
    # The fork gets a uuid that ends in the org id again, so the next resume by uuid is right too.
    assert new == uuid if want == 'fresh' else new.endswith(want) and new != uuid
    assert (tmp_path / f'state/locks/cgo-{want}.uuid').read_text().strip() == new
