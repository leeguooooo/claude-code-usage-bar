import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

from claude_statusbar import activity, daemon, git_cache, _git_refresh


def test_unchanged_transcript_keeps_clock_moving(tmp_path, monkeypatch):
    p = tmp_path / 'session.jsonl'
    now = datetime.now(timezone.utc)
    p.write_text(json.dumps({'type': 'assistant', 'timestamp': now.isoformat(),
        'message': {'content': [], 'usage': {}}}) + '\n')
    first = activity.read_activity(str(p), now)
    monkeypatch.setattr(activity, '_read_activity_uncached',
                        lambda *a: (_ for _ in ()).throw(AssertionError('rescanned')))
    next_info = activity.read_activity(str(p), now + timedelta(seconds=10))
    assert next_info.cache_age_seconds == first.cache_age_seconds + 10


def test_replaced_transcript_invalidates_snapshot(tmp_path):
    p = tmp_path / 'session'
    p.write_text('{}\n')
    activity.read_activity(str(p))
    q = tmp_path / 'replacement'
    q.write_text(json.dumps({'type': 'assistant', 'timestamp': datetime.now(timezone.utc).isoformat(),
                            'message': {'content': []}}))
    q.replace(p)
    assert activity.read_activity(str(p)).cache_age_seconds is not None


def test_git_singleflight_and_failure_cache(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    lock = git_cache.try_claim('/repo')
    assert git_cache.try_claim('/repo') is None
    lock.close()
    monkeypatch.setattr(_git_refresh, '_git_executable', lambda: None)
    _git_refresh.refresh('/repo')
    assert git_cache.is_fresh(git_cache.read_cache('/repo'))
    assert git_cache.read_cache('/repo')['dirty'] is None


def test_scheduler_isolates_slow_session(tmp_path, monkeypatch):
    from claude_statusbar import render_scheduler as rs
    monkeypatch.setattr(daemon, '_cache_dir', lambda: tmp_path)
    monkeypatch.setattr(daemon, '_active_sessions', lambda: ['slow', 'fast'])
    for sid in ['slow', 'fast']:
        (tmp_path / sid).write_text(json.dumps({'sid': sid}))
    monkeypatch.setattr(daemon, 'session_stdin_path', lambda sid: tmp_path / sid)
    published = []
    monkeypatch.setattr(daemon, '_publish_render', lambda sid, *args: published.append(sid))
    real_popen = subprocess.Popen
    code = ('import sys,json,time\nfor line in sys.stdin:\n'
            ' p=json.loads(json.loads(line))\n'
            ' if p["sid"]=="slow": time.sleep(2)\n'
            ' print(json.dumps("bar"),flush=True)\n')
    monkeypatch.setattr(rs.subprocess, 'Popen',
        lambda args, **kw: real_popen([sys.executable, '-u', '-c', code], **kw))
    scheduler = rs.Scheduler()
    try:
        end = time.monotonic() + 1
        while time.monotonic() < end and 'fast' not in published:
            scheduler.tick(.1)
            time.sleep(.01)
        assert 'fast' in published
        assert 'slow' not in published
        assert len(scheduler.workers) == 2
        monkeypatch.setattr(daemon, 'RENDER_TIMEOUT_S', 0)
        end = time.monotonic() + 1.5
        while time.monotonic() < end and not scheduler.timeouts:
            scheduler.tick(.1)
            time.sleep(.01)
        assert scheduler.timeouts == 1
        assert scheduler.due['slow'] > time.monotonic()
    finally:
        scheduler.close()


def test_scoped_parser_and_opt_in():
    from claude_statusbar.scoped_usage import parse_limits, render_limits
    from claude_statusbar.config import StatusbarConfig
    from claude_statusbar.themes import get_theme
    assert StatusbarConfig().show_per_model
    row = dict(kind='weekly_scoped', percent=81,
               resets_at=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
               scope={'model': {'display_name': 'Fable'}})
    limits = parse_limits({'limits': [row, None, {}, {**row, 'percent': float('nan')}]})
    assert len(limits) == 1
    text = render_limits(limits, get_theme('graphite'), False, 70, 90)
    assert 'Fable[' in text and '81%' in text and '→' in text


def test_cache_only_uses_explicit_session(tmp_path, monkeypatch):
    from claude_statusbar import core
    seen = []
    monkeypatch.setattr(core, '_last_assistant_info',
                        lambda p: (seen.append(p) or (1, 300)))
    core.get_cache_age_text(transcript_path='/current-session')
    assert seen == ['/current-session']


def test_scoped_auth_failure_is_cached(tmp_path, monkeypatch):
    from claude_statusbar import scoped_usage, predict
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(predict, 'account_id', lambda: 'fixture-account')
    reads = []
    monkeypatch.setattr(scoped_usage, '_token', lambda: reads.append(True))
    scoped_usage.refresh('fixture-account')
    scoped_usage.refresh('fixture-account')
    assert reads == [True]
    assert scoped_usage.cached_limits(spawn=False) == []
    assert 'token' not in scoped_usage._path('fixture-account').read_text()


def test_scoped_failed_refresh_keeps_last_good_limits(tmp_path, monkeypatch):
    from claude_statusbar import scoped_usage, predict
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(predict, 'account_id', lambda: 'fixture-account')
    monkeypatch.setattr(scoped_usage, '_token', lambda: None)  # every fetch fails
    good = [dict(label='Fable', percent=40.0, resets_at=time.time() + 86400)]
    path = scoped_usage._path('fixture-account')
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(ts=time.time() - 301, limits=good)))
    scoped_usage.refresh('fixture-account')
    assert scoped_usage.cached_limits(spawn=False) == good  # one blip: still shown
    data = json.loads(path.read_text())
    path.write_text(json.dumps(dict(data, ok_ts=time.time() - 601)))
    assert scoped_usage.cached_limits(spawn=False) == []  # long outage: hidden


def test_scoped_successful_refresh_stamps_ok_ts(tmp_path, monkeypatch):
    import io
    import urllib.request
    from claude_statusbar import scoped_usage, predict
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(predict, 'account_id', lambda: 'fixture-account')
    monkeypatch.setattr(scoped_usage, '_token', lambda: 'tok')
    reset = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    body = json.dumps({'limits': [{'kind': 'weekly_scoped', 'percent': 40,
        'resets_at': reset, 'scope': {'model': {'display_name': 'Fable'}}}]}).encode()

    class Opener:
        def open(self, req, timeout):
            return io.BytesIO(body)
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *a: Opener())
    scoped_usage.refresh('fixture-account')
    data = json.loads(scoped_usage._path('fixture-account').read_text())
    assert abs(data['ok_ts'] - time.time()) < 5
    assert [r['label'] for r in scoped_usage.cached_limits(spawn=False)] == ['Fable']


def test_scoped_account_switch_never_reuses_previous_account(tmp_path, monkeypatch):
    from claude_statusbar import scoped_usage, predict
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(predict, 'account_id', lambda: 'new-account')
    monkeypatch.setattr(scoped_usage, '_token',
        lambda: (_ for _ in ()).throw(AssertionError('unexpected credential read')))
    scoped_usage.refresh('old-account')
    assert not scoped_usage._path('old-account').exists()
    assert scoped_usage.cached_limits(spawn=False) == []


def test_appended_partial_record_and_truncation(tmp_path):
    p = tmp_path/'log'
    p.write_bytes(b'{"type":"user"}\n{"type":')
    assert list(activity._iter_entries_reverse(str(p))) == [{'type':'user'}]
    with p.open('ab') as f:
        f.write(b'"assistant"}\n')
    assert list(activity._iter_entries_reverse(str(p)))[0] == {'type':'assistant'}
    p.write_bytes(b'{}\n')
    assert list(activity._iter_entries_reverse(str(p))) == [{}]


def test_scheduler_spawn_failure_is_throttled(tmp_path, monkeypatch):
    from claude_statusbar.render_scheduler import Scheduler
    monkeypatch.setattr(daemon, '_active_sessions', lambda: ['s'])
    monkeypatch.setattr(daemon, '_cache_dir', lambda: tmp_path)
    scheduler = Scheduler()
    calls = []
    def fail():
        calls.append(True)
        raise OSError('process limit')
    monkeypatch.setattr(scheduler, '_start', fail)
    for _ in range(20):
        scheduler.tick(1)
    assert calls == [True]


def test_scoped_token_prefers_the_login_users_keychain_item(tmp_path, monkeypatch):
    """A bare `-s` lookup can return a stale item with an empty token."""
    import subprocess
    from claude_statusbar import scoped_usage
    monkeypatch.setattr(scoped_usage.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr('getpass.getuser', lambda: 'fixture-user')
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)
    monkeypatch.delenv('CLAUDE_SECURESTORAGE_CONFIG_DIR', raising=False)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        token = 'real' if '-a' in argv else ''
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({'claudeAiOauth': {'accessToken': token}}), '')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    assert scoped_usage._token() == 'real'
    assert calls[0][calls[0].index('-a') + 1] == 'fixture-user'

    # No per-user item: the unqualified lookup still works; empty stays None.
    def only_bare(argv, **kwargs):
        if '-a' in argv:
            return subprocess.CompletedProcess(argv, 44, '', '')
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({'claudeAiOauth': {'accessToken': 'bare'}}), '')
    monkeypatch.setattr(subprocess, 'run', only_bare)
    assert scoped_usage._token() == 'bare'
    monkeypatch.setattr(subprocess, 'run', lambda argv, **k: subprocess.CompletedProcess(
        argv, 0, json.dumps({'claudeAiOauth': {'accessToken': ''}}), ''))
    assert scoped_usage._token() is None



# Reference suffixes computed with Node's crypto (what Claude Code uses):
# createHash('sha256').update(dir).digest('hex').substring(0, 8)
@pytest.mark.parametrize('env, service', [
    ({}, 'Claude Code-credentials'),
    ({'CLAUDE_CONFIG_DIR': ''}, 'Claude Code-credentials'),
    ({'CLAUDE_CONFIG_DIR': '/Users/fixture/.claude-work'},
     'Claude Code-credentials-82a82e55'),
    # Hashed exactly as given: trailing slash and literal `~` are kept.
    ({'CLAUDE_CONFIG_DIR': '/Users/fixture/.claude-work/'},
     'Claude Code-credentials-1699c16c'),
    ({'CLAUDE_CONFIG_DIR': '~/.claude-work'}, 'Claude Code-credentials-250d1b22'),
    # NFD input is normalized to NFC before hashing.
    ({'CLAUDE_CONFIG_DIR': '/Users/fixture/cafe\u0301'},
     'Claude Code-credentials-1a85c659'),
    # The secure-storage override wins; set-but-empty means the default store.
    ({'CLAUDE_CONFIG_DIR': '/Users/fixture/.claude-work',
      'CLAUDE_SECURESTORAGE_CONFIG_DIR': '/Users/fixture/shared-store'},
     'Claude Code-credentials-2a2b7b82'),
    ({'CLAUDE_CONFIG_DIR': '/Users/fixture/.claude-work',
      'CLAUDE_SECURESTORAGE_CONFIG_DIR': ''}, 'Claude Code-credentials'),
])
def test_scoped_keychain_service_matches_claude_code(env, service, tmp_path, monkeypatch):
    import getpass
    from claude_statusbar import scoped_usage
    monkeypatch.setattr(scoped_usage.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(getpass, 'getuser', lambda: 'fixture-user')
    monkeypatch.chdir(tmp_path)
    for key in ('CLAUDE_CONFIG_DIR', 'CLAUDE_SECURESTORAGE_CONFIG_DIR'):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    services = []

    def fake_run(argv, **kwargs):
        services.append(argv[argv.index('-s') + 1])
        return subprocess.CompletedProcess(argv, 44, '', '')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    assert scoped_usage._token() is None
    # A missing profile item never falls back to another profile's item.
    assert services and set(services) == {service}


def test_scoped_token_reads_the_profile_credentials_file(tmp_path, monkeypatch):
    """The profile's file wins over ~/.claude's; a literal `~` is not expanded
    (Claude Code joins it as a relative path)."""
    from claude_statusbar import scoped_usage
    monkeypatch.setattr(scoped_usage.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.delenv('CLAUDE_SECURESTORAGE_CONFIG_DIR', raising=False)
    monkeypatch.chdir(tmp_path)

    def write(path, token):
        path.mkdir(parents=True, exist_ok=True)
        (path / '.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'accessToken': token}}))
    write(tmp_path / '.claude', 'default')
    write(tmp_path / 'claude-work', 'profile')
    write(tmp_path / 'expanded', 'expanded')
    write(tmp_path / '~' / 'expanded', 'literal')

    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'claude-work'))
    assert scoped_usage._token() == 'profile'
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '~/expanded')
    assert scoped_usage._token() == 'literal'
    # `..` collapses lexically, as Node's path.join does, even through a
    # directory that does not exist.
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'missing' / '..' / 'claude-work'))
    assert scoped_usage._token() == 'profile'
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'missing'))
    assert scoped_usage._token() is None  # no fallback to ~/.claude

    # The secure-storage override picks the file too; empty means ~/.claude.
    write(tmp_path / 'shared-store', 'shared')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path / 'claude-work'))
    monkeypatch.setenv('CLAUDE_SECURESTORAGE_CONFIG_DIR', str(tmp_path / 'shared-store'))
    assert scoped_usage._token() == 'shared'
    monkeypatch.setenv('CLAUDE_SECURESTORAGE_CONFIG_DIR', '')
    assert scoped_usage._token() == 'default'
