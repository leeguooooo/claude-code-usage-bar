"""open-cross-session (ocs) line: `ocs boss · ✉3 · lan win`.

Shows the one address other agents can `ocs dm` (the `ocs rename` name, else
the session id), the unread DM count, and the LAN peers in contact right now.
Idle peers and a quiet bridge are not drawn. The only interface we depend on is
the ocs CLI's JSON output, never ~/.ocs internals, whose format ocs reserves the
right to change:

* ``ocs bar`` answers for every live session at once. One cache and one lock
  serve the whole machine, so it runs once per TTL_SECONDS however many sessions
  and render processes there are.
* An ocs without ``bar`` is asked per session, as before: ``ocs whoami --json
  --session <sid>``, ``ocs inbox --json --session <sid>`` and ``ocs lan status
  --json``. Each extra part hides on its own when its command fails.

Render path only reads a TTL cache; a stale cache kicks off a
refresh (daemon: bounded thread pool; inline: detached ``-m claude_statusbar.ocs``
subprocess), exactly like the git dirty-state refresh. The segment hides
whenever ocs is missing, older than 0.5.0, or doesn't know the session.

Module top stays import-light (no subprocess / shutil) — it's imported on the
per-second render path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from datetime import datetime
from typing import Optional

# Short enough that `ocs rename` shows up within half a minute.
TTL_SECONDS = 30
INFLIGHT_MAX_AGE_S = 30
# A paired peer is drawn as recently seen when ocs heard from it this recently.
PEER_RECENT_S = 10 * 60
MAX_PEERS_SHOWN = 3
BAR_TIMEOUT_S = 5.0
# How long the last good `ocs bar` answer may stand in while the command fails.
KEEP_LAST_S = 120
# An ocs without `bar` is tried again at once when its file changes, else this often.
BAR_RETRY_S = 10 * 60
# A session missing from a fresh answer is asked for early, but never sooner after
# the last question than this: sessions that show up together share one question.
NEW_SESSION_GAP_S = 3
MAX_MISSES = 256
# Sessions rendered here that the shared answer doesn't know about yet.
_wanted: set = set()
_SID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _cache_root() -> Path:
    return Path(os.path.expanduser("~")) / ".cache" / "claude-statusbar" / "ocs"


def cache_path_for(session_id: str) -> Path:
    h = hashlib.sha1(session_id.encode("utf-8")).hexdigest()
    return _cache_root() / f"{h}.json"


def _ocs_names() -> list:
    """Candidate file names. On Windows the binary is ``ocs.exe`` (or a
    ``.cmd`` shim) — honour PATHEXT like ``shutil.which`` does, and skip a
    bare ``ocs`` there since CreateProcess can't run an extensionless file."""
    if os.name != "nt":
        return ["ocs"]
    exts = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
    return ["ocs" + e.lower() for e in exts.split(";") if e]


def find_ocs() -> Optional[str]:
    """PATH first, then ~/.local/bin/ocs (the installer's default target,
    which Claude Code's statusLine environment often lacks on PATH)."""
    names = _ocs_names()
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    dirs.append(os.path.join(os.path.expanduser("~"), ".local", "bin"))
    for d in dirs:
        for name in names:
            p = os.path.join(d, name)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return None


def read_cache(session_id: str) -> Optional[dict]:
    try:
        return json.loads(cache_path_for(session_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def is_fresh(entry: Optional[dict], now: Optional[float] = None) -> bool:
    if not isinstance(entry, dict):
        return False
    ts = entry.get("ts")
    if not isinstance(ts, (int, float)):
        return False
    age = (time.time() if now is None else now) - ts
    return 0 <= age < TTL_SECONDS


def write_cache_atomic(session_id: str, entry: dict) -> None:
    _write_json(cache_path_for(session_id), entry)


def _write_json(p: Path, entry: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=f".{p.name}.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(entry))
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _inflight_path(session_id: str) -> Path:
    return cache_path_for(session_id).with_suffix(".inflight")


def clear_inflight(session_id: str) -> None:
    try:
        _inflight_path(session_id).unlink()
    except FileNotFoundError:
        pass


def try_claim(session_id: str):
    return _claim(cache_path_for(session_id).with_suffix(".lock"))


def _claim(p: Path):
    """Kernel lock held through the refresh; released even if we crash."""
    p.parent.mkdir(parents=True, exist_ok=True)
    fh = p.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def _clean(value) -> Optional[str]:
    """A printable single-token string, or None. whoami output ends up on the
    terminal, so control chars / escapes must never pass through."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > 64 or not value.isprintable():
        return None
    return value


def parse_whoami(stdout: str) -> Optional[dict]:
    """``{"id","name","session",...}`` → ``{"id","name"}`` for display.

    ``id`` falls back to ``session`` (ocs gives a null id when the sessionId
    doesn't start with hex). Returns None when there's nothing addressable.
    """
    try:
        return _address(json.loads(stdout))
    except (json.JSONDecodeError, ValueError):
        return None


def _address(data) -> Optional[dict]:
    if not isinstance(data, dict):
        return None
    ident = _clean(data.get("id")) or _clean(data.get("session"))
    if ident is None:
        return None
    name = _clean(data.get("name"))
    if name == ident:
        name = None
    return {"id": ident, "name": name}


def parse_inbox(stdout: str) -> Optional[int]:
    """``ocs inbox --json`` thread list → total unread count, or None."""
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    total = 0
    for thread in data:
        n = thread.get("unread") if isinstance(thread, dict) else None
        if isinstance(n, int) and not isinstance(n, bool) and n > 0:
            total += n
    return total


def _iso_to_epoch(value) -> Optional[float]:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_lan_status(stdout: str) -> Optional[dict]:
    """``ocs lan status --json`` → ``{"running", "peers": [{"label","seen"}]}``."""
    try:
        return _lan(json.loads(stdout))
    except (json.JSONDecodeError, ValueError):
        return None


def _lan(data) -> Optional[dict]:
    if not isinstance(data, dict) or not isinstance(data.get("running"), bool):
        return None
    peers = []
    raw_peers = data.get("peers")
    for peer in raw_peers if isinstance(raw_peers, list) else []:
        if not isinstance(peer, dict):
            continue
        label = _clean(peer.get("label")) or _clean(peer.get("name"))
        if label is None:
            continue
        peers.append({"label": label, "seen": _iso_to_epoch(peer.get("last_seen"))})
    return {"running": data["running"], "peers": peers}


def parse_bar(stdout: str) -> Optional[dict]:
    """``ocs bar`` (v1) → ``{"sessions": {sid: {"id","name","unread"}}, "lan"}``."""
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, ValueError):
        return None
    if (not isinstance(data, dict) or data.get("v") != 1
            or not isinstance(data.get("sessions"), list)):
        return None
    sessions = {}
    for item in data["sessions"]:
        address = _address(item)
        sid = item.get("session_id") if address else None
        if not isinstance(sid, str) or not _SID_RE.match(sid):
            continue
        n = item.get("unread")
        if not isinstance(n, int) or isinstance(n, bool):
            n = None
        sessions[sid] = {**address, "unread": n}
    return {"sessions": sessions, "lan": _lan(data.get("lan"))}


def _run_json(exe: str, args: list, timeout_s: float, parse):
    """Run one ocs subcommand; parsed stdout on exit 0, else None."""
    import subprocess  # lazy — keep the render path import-light
    try:
        proc = subprocess.run(
            [exe, *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=timeout_s,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return parse(proc.stdout) if proc.returncode == 0 else None


def refresh(session_id: str, timeout_s: float = 2.0) -> None:
    lock = try_claim(session_id)
    if lock is None:
        return
    try:
        if not is_fresh(read_cache(session_id)):
            _refresh_locked(session_id, timeout_s)
    finally:
        lock.close()
        clear_inflight(session_id)


def _refresh_locked(session_id: str, timeout_s: float) -> None:
    entry = {"ts": time.time(), "ok": False}
    exe = find_ocs()
    if exe is not None:
        parsed = _run_json(exe, ["whoami", "--json", "--session", session_id],
                           timeout_s, parse_whoami)
        if parsed is not None:
            entry.update(ok=True, **parsed)
            # An ocs whose inbox lacks --session exits non-zero → no unread part.
            entry["unread"] = _run_json(
                exe, ["inbox", "--json", "--session", session_id],
                timeout_s, parse_inbox)
            entry["lan"] = _run_json(exe, ["lan", "status", "--json"],
                                     timeout_s, parse_lan_status)
    write_cache_atomic(session_id, entry)


def _bar_path(exe: str) -> Path:
    """One cache per ocs binary and data directory, shared by the whole machine."""
    key = "\0".join([exe, os.environ.get("OCS_HOME", ""),
                     os.environ.get("CLAUDE_CONFIG_DIR", "")])
    return _cache_root() / f"bar-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}.json"


def _signature(exe: str) -> Optional[list]:
    try:
        st = os.stat(exe)
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def read_bar(exe: str) -> Optional[dict]:
    try:
        bar = json.loads(_bar_path(exe).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(bar, dict) or not isinstance(bar.get("ts"), (int, float))
            or not isinstance(bar.get("sessions"), dict)
            or not isinstance(bar.get("misses"), list)):
        return None
    return bar


def _bar_due(bar: Optional[dict], exe: str, wanted) -> bool:
    """Whether ``ocs bar`` has to be asked now."""
    if bar is None or bar.get("exe") != _signature(exe):
        return True
    age = time.time() - bar["ts"]
    if bar.get("state") == "unsupported":
        return not 0 <= age < BAR_RETRY_S
    if not 0 <= age < TTL_SECONDS:
        return True
    return (bar.get("state") == "ok" and age >= NEW_SESSION_GAP_S
            and any(sid not in bar["sessions"] and sid not in bar["misses"]
                    for sid in wanted))


def _refresh_bar(exe: str) -> None:
    """Ask ``ocs bar`` for everybody, unless another process is doing or just did."""
    path = _bar_path(exe)
    lock = _claim(path.with_suffix(".lock"))
    if lock is None:
        return
    try:
        previous = read_bar(exe)
        wanted = set(_wanted)
        if _bar_due(previous, exe, wanted):
            entry = _ask_bar(exe, previous, wanted)
            _write_json(path, entry)
        _wanted.difference_update(wanted)
    finally:
        lock.close()
        try:
            path.with_suffix(".inflight").unlink()
        except OSError:
            pass


def _ask_bar(exe: str, previous: Optional[dict], wanted: set) -> dict:
    import subprocess  # lazy — keep the render path import-light
    # Both taken before asking: what changes meanwhile must read as newer.
    entry = {"ts": time.time(), "exe": _signature(exe), "state": "failed",
             "good_ts": None, "sessions": {}, "lan": None, "misses": []}
    if previous is not None:
        entry.update({k: previous.get(k) for k in ("good_ts", "sessions", "lan", "misses")})
    try:
        proc = subprocess.run([exe, "bar", "--json"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=BAR_TIMEOUT_S)
    except (OSError, ValueError, subprocess.SubprocessError):
        return entry  # slow or not startable right now: says nothing about `bar`
    if proc.returncode < 0:
        return entry  # killed
    parsed = parse_bar(proc.stdout) if proc.returncode == 0 else None
    if parsed is None:
        if (previous is not None and previous.get("exe") == entry["exe"]
                and _recent(entry["good_ts"])):
            return entry  # this very binary answered a moment ago: it has `bar`
        entry.update(state="unsupported", good_ts=None, sessions={}, lan=None, misses=[])
        return entry
    misses = [sid for sid in dict.fromkeys([*entry["misses"], *sorted(wanted)])
              if sid not in parsed["sessions"]]
    entry.update(state="ok", good_ts=entry["ts"], misses=misses[-MAX_MISSES:], **parsed)
    return entry


def _recent(good_ts) -> bool:
    """Whether the last good answer may still stand in for a failed one."""
    return (isinstance(good_ts, (int, float))
            and 0 <= time.time() - good_ts < KEEP_LAST_S)


def _bar_entry(bar: dict, session_id: str) -> Optional[dict]:
    """This session's part of the shared answer, shaped like a per-session cache entry."""
    if bar.get("state") != "ok" and not _recent(bar.get("good_ts")):
        return None
    session = bar["sessions"].get(session_id)
    if not isinstance(session, dict):
        return None
    return {"ok": True, **session, "lan": bar.get("lan")}


def _lookup(session_id: str, exe: str) -> tuple:
    """(entry to draw, shared answer, ask per session?). Until this ocs has been
    asked for ``bar``, the last per-session answer stands in."""
    bar = read_bar(exe)
    if bar is None or bar.get("state") == "unsupported":
        return read_cache(session_id), bar, bar is not None and bar.get("exe") == _signature(exe)
    return _bar_entry(bar, session_id), bar, False


def collect(session_id: str) -> None:
    """Refresh whatever this session's line is drawn from."""
    exe = find_ocs()
    if exe is None:
        return
    _wanted.add(session_id)
    _refresh_bar(exe)
    bar = read_bar(exe)
    if bar is not None and bar.get("state") == "unsupported":
        refresh(session_id)
    else:
        clear_inflight(session_id)


def format_label(entry: Optional[dict]) -> str:
    """The address to `ocs dm`: the `ocs rename` name, else the session id."""
    if not isinstance(entry, dict) or not entry.get("ok"):
        return ""
    return _clean(entry.get("name")) or _clean(entry.get("id")) or ""


def format_unread(entry: Optional[dict]) -> Optional[int]:
    """Unread DM count worth showing (> 0), else None."""
    if not isinstance(entry, dict) or not entry.get("ok"):
        return None
    n = entry.get("unread")
    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
        return n
    return None


def format_lan(entry: Optional[dict], now: Optional[float] = None) -> Optional[dict]:
    """``{"running", "peers": [label], "more"}`` with the peers heard from in
    the last PEER_RECENT_S. None when there is nothing to say: no such peer, or
    a stopped bridge that nobody is paired with."""
    if not isinstance(entry, dict) or not entry.get("ok"):
        return None
    lan = entry.get("lan")
    if not isinstance(lan, dict):
        return None
    running = lan.get("running") is True
    raw = lan.get("peers") if isinstance(lan.get("peers"), list) else []
    now = time.time() if now is None else now
    paired = False
    peers = []
    for peer in raw:
        if not isinstance(peer, dict):
            continue
        label = _clean(peer.get("label"))
        if label is None:
            continue
        paired = True
        seen = peer.get("seen")
        if isinstance(seen, (int, float)) and 0 <= now - seen < PEER_RECENT_S:
            peers.append(label)
    if not (peers if running else paired):
        return None
    return {"running": running, "peers": peers[:MAX_PEERS_SHOWN],
            "more": max(0, len(peers) - MAX_PEERS_SHOWN)}


def ocs_status(session_id: str) -> dict:
    """Unread count + LAN state from the same cache ``ocs_label`` keeps fresh.
    Call after ``ocs_label``; never spawns anything itself."""
    exe = find_ocs() if session_id and _SID_RE.match(session_id) else None
    if exe is None:
        return {"unread": None, "lan": None}
    entry = _lookup(session_id, exe)[0]
    return {"unread": format_unread(entry), "lan": format_lan(entry)}


def ocs_label(session_id: str, *, spawn: bool = True) -> str:
    """Cached ocs label for this session; never blocks on ocs.

    Returns the last known label (possibly up to one refresh stale) while a
    background refresh runs, "" when ocs isn't installed or can't resolve the
    session.
    """
    if not session_id or not _SID_RE.match(session_id):
        return ""
    exe = find_ocs()
    if exe is None:
        return ""
    entry, bar, per_session = _lookup(session_id, exe)
    if not spawn:
        return format_label(entry)
    if _bar_due(bar, exe, (session_id,)):
        _wanted.add(session_id)
        # The pool rests each key for 30 s; every new answer is a new key.
        _spawn(("ocs", "bar", bar and bar["ts"]), session_id, _bar_path(exe).with_suffix(".inflight"))
    elif per_session and not is_fresh(entry):
        _spawn(("ocs", session_id), session_id, _inflight_path(session_id))
    return format_label(entry)


def _spawn(key: tuple, session_id: str, marker: Path) -> None:
    from . import identity as _identity
    if _identity._BACKGROUND_COLLECTORS:
        from .refresh_pool import submit
        submit(key, collect, session_id)
        return
    try:
        if 0 <= time.time() - marker.stat().st_mtime < INFLIGHT_MAX_AGE_S:
            return
    except OSError:
        pass
    try:
        import subprocess  # lazy
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        subprocess.Popen(
            [sys.executable, "-m", "claude_statusbar.ocs", session_id],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
            start_new_session=True,
        )
    except (OSError, ValueError):
        try:
            marker.unlink()
        except OSError:
            pass


def main(argv) -> int:
    if len(argv) >= 2 and _SID_RE.match(argv[1]):
        try:
            collect(argv[1])
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
