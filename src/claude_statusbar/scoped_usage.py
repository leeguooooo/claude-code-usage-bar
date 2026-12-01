"""Per-model weekly caps (`show_per_model`, on by default; subscription only).

Credentials and HTTPS are confined to background work."""
import hashlib
import json
import math
import time
from datetime import datetime
from pathlib import Path


def _path(account):
    key = hashlib.sha256(account.encode()).hexdigest()
    return Path.home() / '.cache' / 'claude-statusbar' / 'scoped' / (key + '.json')


def parse_limits(data):
    result = []
    if not isinstance(data, dict) or not isinstance(data.get('limits'), list):
        return result
    for row in data['limits']:
        try:
            if row.get('kind') != 'weekly_scoped':
                continue
            label = row['scope']['model']['display_name']
            pct = float(row['percent'])
            reset = datetime.fromisoformat(row['resets_at'].replace('Z', '+00:00')).timestamp()
            if not isinstance(label, str) or not label or len(label) > 40:
                continue
            if any(ord(c) < 32 or ord(c) == 127 for c in label):
                continue
            if not math.isfinite(pct) or not 0 <= pct <= 100 or not math.isfinite(reset):
                continue
            result.append(dict(label=label, percent=pct, resets_at=reset))
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            continue
    return result[:8]


def _credential_sources():
    """Where Claude Code keeps the ambient profile's login: the credentials
    file and the macOS keychain service name, resolved the way Claude Code
    does (checked against 2.1.332):

    - CLAUDE_SECURESTORAGE_CONFIG_DIR, when set, wins; set but empty means
      the default store (~/.claude, unsuffixed item).
    - else a CLAUDE_CONFIG_DIR profile keeps its own login: the file inside
      that dir and the item `Claude Code-credentials-<sha256(dir)[:8]>`.
    - else ~/.claude/.credentials.json and `Claude Code-credentials`.

    The hash is over the NFC-normalized value exactly as given (no `~`
    expansion, trailing slash kept); the file path is only normalized
    lexically, so a literal `~` or `..` resolves the same way it does for
    Claude Code.
    Reading the default item for a profile would fetch another login's
    limits, or none."""
    import os
    import unicodedata
    default_dir = Path.home() / '.claude'
    store = os.environ.get('CLAUDE_SECURESTORAGE_CONFIG_DIR')
    if store is None:
        store = os.environ.get('CLAUDE_CONFIG_DIR') or ''
    if not store:
        return default_dir / '.credentials.json', 'Claude Code-credentials'
    store = unicodedata.normalize('NFC', store)
    suffix = hashlib.sha256(store.encode()).hexdigest()[:8]
    # Lexical normalization like Node's path.join (`..` collapsed, symlinks
    # and `~` left alone); the hash above stays on the value as given.
    credentials_file = Path(os.path.normpath(os.path.join(store, '.credentials.json')))
    return credentials_file, 'Claude Code-credentials-' + suffix


def _token():
    credentials_file, service = _credential_sources()
    try:
        text = credentials_file.read_text()
    except OSError:
        import sys
        if sys.platform != 'darwin':
            return None
        import getpass
        import subprocess
        # The keychain can hold several `Claude Code-credentials` items; a bare
        # `-s` lookup returns whichever comes first, which may be a stale one
        # (account "unknown", empty token). Ask for the login user's item
        # first and only then fall back to the unqualified lookup.
        try:
            lookups = [['-a', getpass.getuser()], []]
        except (KeyError, OSError):
            lookups = [[]]
        for extra in lookups:
            # Token stays on a private pipe, never in argv, logs, or a cache.
            p = subprocess.run(['/usr/bin/security', 'find-generic-password',
                                '-s', service, *extra, '-w'],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=2)
            if p.returncode:
                continue
            try:
                token = json.loads(p.stdout)['claudeAiOauth']['accessToken']
            except (ValueError, KeyError, TypeError):
                continue
            if isinstance(token, str) and token:
                return token
        return None
    data = json.loads(text).get('claudeAiOauth', {})
    return data.get('accessToken')


def refresh(account):
    from .git_cache import try_claim
    from .predict import account_id
    from .cache import atomic_write_text
    path = _path(account)
    lock = try_claim('scoped:' + account)
    if lock is None:
        return
    try:
        try:
            old = json.loads(path.read_text())
            if 0 <= time.time() - old['ts'] < 300:
                return
        except (OSError, ValueError, KeyError, TypeError):
            old = {}
        if account_id() != account:
            return
        # A failed fetch keeps the last good limits (still bounded by ok_ts in
        # cached_limits) instead of blanking the segment until the next retry.
        limits = old.get('limits', [])
        ok_ts = old.get('ok_ts', old.get('ts'))
        try:
            token = _token()
            if not isinstance(token, str) or not token:
                raise ValueError('missing credentials')
            from urllib.request import Request, build_opener, HTTPRedirectHandler
            class NoRedirect(HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    return None
            req = Request('https://api.anthropic.com/api/oauth/usage', headers={
                'Authorization': 'Bearer ' + token,
                'anthropic-beta': 'oauth-2025-04-20'})
            with build_opener(NoRedirect).open(req, timeout=3) as response:
                limits = parse_limits(json.loads(response.read(1024 * 1024)))
            ok_ts = time.time()
        except Exception:
            pass  # Keep last good limits; ts still backs off retries. Never expose credentials/errors.
        if account_id() == account:
            atomic_write_text(path, json.dumps(dict(ts=time.time(), ok_ts=ok_ts, limits=limits)))
    finally:
        lock.close()


def cached_limits(*, spawn=True):
    from .predict import account_id
    account = account_id()
    if not account:
        return []
    try:
        data = json.loads(_path(account).read_text())
        age = time.time() - data['ts']
        ok_age = time.time() - (data.get('ok_ts') or data['ts'])
    except (OSError, ValueError, KeyError, TypeError):
        data, age, ok_age = {}, float('inf'), float('inf')
    if spawn and not 0 <= age < 300:
        from .refresh_pool import submit
        submit(('scoped', account), refresh, account)
    return data.get('limits', []) if 0 <= ok_age < 600 else []


def render_limits(limits, theme, use_color, warning, critical, projection=True):
    return ' | '.join(seg for _, seg in limit_parts(
        limits, theme, use_color, warning, critical, projection))


def limit_parts(limits, theme, use_color, warning, critical, projection=True, *,
                max_width=None, segment_fn=None):
    """One ``(label, segment)`` per usable per-model limit, in input order.

    ``segment_fn(label, pct, rgb, remaining)`` lets a style draw the bar in its
    own look; the default is the classic battery bar."""
    from .progress import _build_dimension, _fg, _render_projection
    from .predict import project_window, format_eta
    from .progress import window_severity_rgb
    parts = []
    now = time.time()
    if not isinstance(limits, list):
        return parts
    for row in limits:
        try:
            pct = float(row['percent'])
            remaining = float(row['resets_at']) - now
            label = row['label']
            if not isinstance(label, str) or any(ord(c) < 32 or ord(c) == 127 for c in label):
                continue
            if not math.isfinite(pct) or not 0 <= pct <= 100 or not math.isfinite(remaining):
                continue
        except (TypeError, KeyError, ValueError):
            continue
        if remaining <= 0:
            continue
        estimate = project_window(pct, remaining, 7 * 86400) if projection else None
        chip = '' if estimate is None else f'→{min(100, round(estimate[0]))}%'
        if estimate and estimate[1] < remaining:
            chip += '·' + format_eta(estimate[1])
        severity = window_severity_rgb(pct, chip, theme, warning, critical)
        if segment_fn is not None:
            segment = segment_fn(label, pct, severity, remaining)
        else:
            rgb = severity or theme.mute
            bar = _build_dimension(label, pct, _fg(rgb), use_color,
                                   warning, critical, theme, fill_rgb=rgb)
            segment = bar + '⏰' + format_eta(remaining)
        if chip:
            from ._display import visible_width
            projected = segment + ' ' + _render_projection(chip, theme, use_color)
            if max_width is None or visible_width(projected) <= max_width:
                segment = projected
        parts.append((label, segment))
    return parts
