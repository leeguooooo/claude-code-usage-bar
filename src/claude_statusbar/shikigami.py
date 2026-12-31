"""shikigami on-call line: `式神 ● 小林、联调群 · 暂停`, with clickable parts.

The only interface we depend on is ``shikigami lark oncall bar chats --json``
(v1). It exits non-zero when on-call isn't set up, and the whole line hides.
``chats`` says which session has which chats in hand; a session is only ever
handed its own. A shikigami from before that ignores the word ``chats`` and
only counts; an unknown flag it would refuse.

One answer covers the machine, so there is one cache for all sessions. Rendering
only reads it; a stale one starts a background refresh. shikigami touches
``shikigami.dirty`` after every change, which makes older data stale at once
instead of after TTL_SECONDS.

Module top stays import-light (no subprocess / shutil) — it's imported on the
per-second render path.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional

from .cache import atomic_write_text, file_transaction

TTL_SECONDS = 30
INFLIGHT_MAX_AGE_S = 10
COMMAND_TIMEOUT_S = 3.0
# How long the last good answer may stand in while the command times out.
KEEP_LAST_S = 120

_OPEN_URL = "shikigami://oncall/open"
_TOGGLE_RE = re.compile(r"shikigami://oncall/(pause|resume)\?t=[A-Za-z0-9_-]{16,128}")
_ACTION_FOR = {"on": "pause", "paused": "resume"}
_STATES = {"on", "idle", "paused", "down"}
_CHAT_RE = re.compile(r"shikigami://oncall/chat\?t=[A-Za-z0-9_-]{16,128}")
_OWNER_RE = re.compile(r"[a-z]+-[0-9a-z]{4,64}")
MAX_CHATS, MAX_NAME = 3, 40


def _cache_root() -> Path:
    return Path(os.path.expanduser("~")) / ".cache" / "claude-statusbar"


def _cache_path() -> Path:
    return _cache_root() / "shikigami.json"


def _inflight_path() -> Path:
    return _cache_root() / "shikigami.inflight"


def find_shikigami() -> Optional[str]:
    """PATH first, then ~/.local/bin (often missing from the status line's PATH).
    On-call exists on macOS only."""
    if sys.platform != "darwin":
        return None
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    dirs.append(os.path.join(os.path.expanduser("~"), ".local", "bin"))
    for d in dirs:
        p = os.path.join(d, "shikigami")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _count(value) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 100000:
        return value
    return None


def _name(value) -> str:
    """Others choose what a chat is called: nothing in it may steer the terminal."""
    if not isinstance(value, str):
        return ""
    plain = "".join(ch if ch.isprintable() else " " for ch in value)
    return " ".join(plain.split())[:MAX_NAME]


def _chats(value) -> Optional[dict]:
    """Chats by the address of their session; None from a shikigami that only counts."""
    if not isinstance(value, dict):
        return None
    out = {}
    for owner, held in value.items():
        if not _OWNER_RE.fullmatch(owner) or not isinstance(held, dict):
            continue
        items = held.get("list")
        chats = []
        for item in items if isinstance(items, list) else []:
            name = _name(item.get("name")) if isinstance(item, dict) else ""
            if name:
                link = item.get("open")
                ok = isinstance(link, str) and _CHAT_RE.fullmatch(link)
                chats.append({"name": name, "open": link if ok else None})
        if chats:
            more = (_count(held.get("more")) or 0) + max(0, len(chats) - MAX_CHATS)
            out[owner] = {"list": chats[:MAX_CHATS], "more": more}
    return out


def parse_bar(stdout: str) -> Optional[dict]:
    """Validated ``bar --json`` output, or None. A toggle link is kept only
    when it is the action that fits the state."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("v") != 1:
        return None
    state = data.get("state")
    if not isinstance(state, str) or state not in _STATES:
        return None
    toggle = data.get("toggle")
    match = _TOGGLE_RE.fullmatch(toggle) if isinstance(toggle, str) else None
    if match is None or match.group(1) != _ACTION_FOR.get(state):
        toggle = None
    return {
        "state": state,
        "all": data.get("all") is True,
        "people": _count(data.get("people")),
        "groups": _count(data.get("groups")),
        "open": _OPEN_URL if data.get("open") == _OPEN_URL else None,
        "toggle": toggle,
        "chats": _chats(data.get("chats")),
    }


def read_cache() -> Optional[dict]:
    try:
        entry = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("ts"), (int, float)):
        return None
    return entry


def _dirty_ns() -> int:
    """mtime of shikigami's change marker; 0 when absent, or in the future
    (which would otherwise keep every refresh stale)."""
    try:
        ns = (_cache_root() / "shikigami.dirty").stat().st_mtime_ns
    except OSError:
        return 0
    return ns if ns <= time.time_ns() else 0


def is_fresh(entry: Optional[dict], dirty_ns: int) -> bool:
    if entry is None:
        return False
    return (0 <= time.time() - entry["ts"] < TTL_SECONDS
            and entry["ts"] > dirty_ns / 1e9)


def _view(entry: Optional[dict]) -> Optional[dict]:
    """The last good answer, unless it is too old."""
    if entry is None or not isinstance(entry.get("bar"), dict):
        return None
    good_ts = entry.get("good_ts")
    if (not isinstance(good_ts, (int, float))
            or not 0 <= time.time() - good_ts < KEEP_LAST_S):
        return None
    return entry["bar"]


def _for_session(bar: dict, session_id: str) -> Optional[dict]:
    """What to draw in one session, with its own chats and nobody else's. None
    hides it: on-call is idle, and this session has nothing in hand."""
    chats = bar.get("chats")
    own = None
    if isinstance(chats, dict):
        # The address that ocs and shikigami give a Claude Code session.
        own = chats.get("claude-" + session_id[:8].lower()) if session_id else None
        # Counts of the whole machine would read as those of this session.
        bar = {**bar, "all": False, "people": None, "groups": None}
    bar = {**bar, "chats": own}
    return bar if bar["state"] != "idle" or own else None


def refresh() -> None:
    # Waits for a refresh in another process rather than giving up: that one
    # may have asked shikigami just before the change we were started for.
    try:
        with file_transaction(_cache_path(), timeout=COMMAND_TIMEOUT_S + 1):
            entry = read_cache()
            if not is_fresh(entry, _dirty_ns()):
                atomic_write_text(_cache_path(), json.dumps(_collect(entry)),
                                  durable=False)
    finally:
        try:
            _inflight_path().unlink()
        except OSError:
            pass


def _collect(previous: Optional[dict]) -> dict:
    # Stamped before asking, so a change made meanwhile still reads as newer.
    now = time.time()
    exe = find_shikigami()
    if exe is None:
        return {"ts": now, "bar": None}
    import subprocess  # lazy — keep the render path import-light
    try:
        proc = subprocess.run(
            [exe, "lark", "oncall", "bar", "chats", "--json"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=COMMAND_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        # Keep the last known state for a while, but offer no button on it.
        last = _view(previous)
        if last is None:
            return {"ts": now, "bar": None}
        return {"ts": now, "good_ts": previous["good_ts"],
                "bar": {**last, "toggle": None}}
    except (OSError, ValueError):
        return {"ts": now, "bar": None}
    bar = parse_bar(proc.stdout) if proc.returncode == 0 else None
    return {"ts": now, "good_ts": now, "bar": bar}


def _is_inflight() -> bool:
    try:
        return time.time() - _inflight_path().stat().st_mtime < INFLIGHT_MAX_AGE_S
    except OSError:
        return False


def _spawn_refresh(dirty_ns: int) -> None:
    from . import identity as _identity
    if _identity._BACKGROUND_COLLECTORS:
        from .refresh_pool import submit
        # The pool rests each key for 30 s; a new change is a new key.
        submit(("shikigami", dirty_ns), refresh)
        return
    if _is_inflight():
        return
    try:
        import subprocess  # lazy
        _inflight_path().parent.mkdir(parents=True, exist_ok=True)
        _inflight_path().touch()
        subprocess.Popen(
            [sys.executable, "-m", "claude_statusbar.shikigami"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except (OSError, ValueError):
        pass


def oncall_status(session_id: str = "") -> Optional[dict]:
    """Cached on-call state for the renderer; never blocks on shikigami."""
    if find_shikigami() is None:
        return None
    entry = read_cache()
    dirty_ns = _dirty_ns()
    if not is_fresh(entry, dirty_ns):
        _spawn_refresh(dirty_ns)
    bar = _view(entry)
    return _for_session(bar, session_id) if bar else None


if __name__ == "__main__":
    try:
        refresh()
    except Exception:
        pass
