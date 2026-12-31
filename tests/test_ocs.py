"""ocs address segment: whoami parsing, cache/TTL, never-block contract, render."""
import json
import stat
import sys
import time

import pytest

from claude_statusbar import ocs
from claude_statusbar.config import StatusbarConfig, set_value
from claude_statusbar.styles import _strip
from claude_statusbar.identity import IdentityInfo
from claude_statusbar.themes import get_theme

SID = "7d5a5d07-0a91-42bf-8fbf-619f67cf1422"
_REAL_FIND_OCS = ocs.find_ocs  # conftest stubs it per test


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(ocs, "_wanted", set())
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(ocs, "find_ocs", _REAL_FIND_OCS)
    # A busy CI machine may take seconds to start the fake one.
    monkeypatch.setattr(ocs, "BAR_TIMEOUT_S", 30)
    monkeypatch.setattr(ocs.refresh, "__defaults__", (30,))
    return tmp_path


def _fake_ocs(home, payload="", code=0, inbox=None, lan=None, bar=None, sleep=0):
    """Install a fake `ocs` on PATH: `whoami` prints payload and exits code;
    `inbox` / `lan status` / `bar` answer with the given (payload, code) pairs,
    or fail like an ocs that lacks them when None. `_calls` lists what ran."""
    bindir = home / "bin"
    bindir.mkdir(exist_ok=True)
    p = bindir / "ocs"
    replies = {
        "whoami": (payload, code, ["whoami", "--json", "--session"]),
        "inbox": (*(inbox or ("ocs: unknown flag: --session", 1)),
                  ["inbox", "--json", "--session"]),
        "lan": (*(lan or ("ocs: unknown command", 1)),
                ["lan", "status", "--json"]),
        "bar": (*(bar or ("ocs: unknown command: bar", 1)), ["bar", "--json"]),
    }
    p.write_text(
        f"#!{sys.executable}\n"
        "import sys, time\n"
        f"open({str(home / 'calls')!r}, 'a').write(sys.argv[1] + '\\n')\n"
        f"time.sleep({sleep})\n"
        f"out, code, argv = {replies!r}[sys.argv[1]]\n"
        "assert sys.argv[1:1 + len(argv)] == argv, sys.argv\n"
        "sys.stdout.write(out)\n"
        "sys.exit(code)\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


def _calls(home):
    try:
        return (home / "calls").read_text().split()
    except OSError:
        return []


def _bar(*sessions, lan=None):
    return (json.dumps({"v": 1, "lan": lan, "sessions": [
        {"session_id": sid, "id": "claude-" + sid[:8], "name": name, "session": "x", "unread": unread}
        for sid, name, unread in sessions]}), 0)


def _age_bar(seconds, **changes):
    """Pretend the shared answer was asked for `seconds` earlier."""
    exe = ocs.find_ocs()
    bar = ocs.read_bar(exe)
    bar["ts"] -= seconds
    if bar["good_ts"]:
        bar["good_ts"] -= seconds
    bar.update(changes)
    ocs._write_json(ocs._bar_path(exe), bar)


@pytest.mark.parametrize("payload,expected", [
    ({"id": "claude-7d5a5d07", "name": "boss", "session": "x"},
     {"id": "claude-7d5a5d07", "name": "boss"}),
    ({"id": "claude-7d5a5d07", "name": None, "session": "x"},
     {"id": "claude-7d5a5d07", "name": None}),
    # null id → falls back to the session address
    ({"id": None, "name": None, "session": "claude-statusbar-monitor-9f"},
     {"id": "claude-statusbar-monitor-9f", "name": None}),
    # a name equal to the id adds nothing
    ({"id": "claude-7d5a5d07", "name": "claude-7d5a5d07"},
     {"id": "claude-7d5a5d07", "name": None}),
])
def test_parse_whoami(payload, expected):
    assert ocs.parse_whoami(json.dumps(payload)) == expected


@pytest.mark.parametrize("stdout", [
    "", "not json", "[]", json.dumps({"id": None, "session": None}),
    # terminal escapes must never reach the status line
    json.dumps({"id": "claude-\x1b[31mx", "session": None}),
])
def test_parse_whoami_rejects(stdout):
    assert ocs.parse_whoami(stdout) is None


def test_format_label():
    assert ocs.format_label({"ok": True, "id": "claude-1", "name": "boss"}) == "boss"
    assert ocs.format_label({"ok": True, "id": "claude-1", "name": None}) == "claude-1"
    assert ocs.format_label({"ok": False}) == ""
    assert ocs.format_label(None) == ""


def test_find_ocs_falls_back_to_local_bin(home, monkeypatch):
    assert ocs.find_ocs() is None
    local = home / ".local" / "bin"
    local.mkdir(parents=True)
    p = local / "ocs"
    p.write_text("#!/bin/sh\n")
    p.chmod(0o755)
    assert ocs.find_ocs() == str(p)


@pytest.mark.parametrize("where", ["path", "local"])
def test_find_ocs_windows_exe(home, monkeypatch, where):
    # Issue #65: on Windows the binary is ocs.exe, never a bare `ocs`.
    monkeypatch.setattr(ocs.os, "name", "nt")
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    d = home / "bin" if where == "path" else home / ".local" / "bin"
    d.mkdir(parents=True)
    (d / "ocs").write_text("#!/bin/sh\n")  # sh shim: not runnable on Windows
    (d / "ocs").chmod(0o755)
    assert ocs.find_ocs() is None
    exe = d / "ocs.exe"
    exe.write_bytes(b"MZ")
    exe.chmod(0o755)
    assert ocs.find_ocs() == str(exe)


def test_hidden_without_ocs_and_no_spawn(home, monkeypatch):
    calls = []
    monkeypatch.setattr(ocs, "_spawn", lambda *a: calls.append(a))
    assert ocs.ocs_label(SID) == ""
    assert calls == []


def test_refresh_writes_cache_and_label(home):
    _fake_ocs(home, json.dumps({"id": "claude-7d5a5d07", "name": "boss"}))
    ocs.refresh(SID)
    entry = ocs.read_cache(SID)
    assert entry["ok"] is True
    assert ocs.ocs_label(SID, spawn=False) == "boss"


def test_old_ocs_exit_1_hides(home):
    _fake_ocs(home, "ocs: unknown flag: --json", code=1)
    ocs.refresh(SID)
    assert ocs.read_cache(SID)["ok"] is False
    assert ocs.ocs_label(SID, spawn=False) == ""


def test_stale_cache_serves_last_label_and_spawns(home, monkeypatch):
    _fake_ocs(home, "{}")
    ocs.collect(SID)  # this ocs has no `bar`
    ocs.write_cache_atomic(SID, {"ts": time.time() - 999, "ok": True,
                                 "id": "claude-7d5a5d07", "name": "old"})
    spawned = []
    import subprocess
    monkeypatch.setattr(subprocess, "Popen",
                        lambda argv, **kw: spawned.append(argv))
    assert ocs.ocs_label(SID) == "old"
    assert spawned and spawned[0][1:] == ["-m", "claude_statusbar.ocs", SID]
    # inflight marker suppresses a second spawn on the next render
    ocs.ocs_label(SID)
    assert len(spawned) == 1


def test_daemon_path_uses_refresh_pool(home, monkeypatch):
    _fake_ocs(home, "{}")
    from claude_statusbar import identity, refresh_pool
    monkeypatch.setattr(identity, "_BACKGROUND_COLLECTORS", True)
    submitted = []
    monkeypatch.setattr(refresh_pool, "submit",
                        lambda key, fn, *a: submitted.append(key))
    assert ocs.ocs_label(SID) == ""
    assert submitted == [("ocs", "bar", None)]
    ocs.collect(SID)  # this ocs has no `bar`: ask per session
    ocs.write_cache_atomic(SID, {"ts": 0, "ok": False})
    assert ocs.ocs_label(SID) == ""
    assert submitted[1:] == [("ocs", SID)]


@pytest.mark.parametrize("sid", ["", "-rf", "a b", "x" * 200])
def test_bad_session_ids_rejected(home, sid):
    _fake_ocs(home, "{}")
    assert ocs.ocs_label(sid) == ""


def test_show_ocs_config_default_and_set(home):
    assert StatusbarConfig().show_ocs is True
    assert set_value("show_ocs", "false", path=home / "cfg.json").show_ocs is False


def _info():
    return IdentityInfo(project_name="proj", in_git=True, branch="main",
                        detached=False, worktree_name=None, toplevel="/p")


def _render(**kw):
    from claude_statusbar import styles
    return styles.render(
        "classic", msgs_pct=10, weekly_pct=20, model="Opus 5",
        reset_5h="4h", reset_7d="6d", theme=get_theme("graphite"), **kw)


@pytest.mark.parametrize("show_pb", [True, False])
@pytest.mark.parametrize("use_color", [True, False])
def test_ocs_always_on_its_own_line(show_pb, use_color):
    out = _strip(_render(use_color=use_color, show_project_branch=show_pb,
                         identity=_info(), identity_dirty=False,
                         ocs_text="boss"))
    lines = out.split("\n")
    assert "ocs boss" in lines
    # never trails the branch line
    assert not any("⎇" in ln and "ocs" in ln for ln in lines)


def test_no_ocs_line_without_label():
    out = _strip(_render(use_color=False, show_project_branch=True,
                         identity=_info(), identity_dirty=False))
    assert "ocs" not in out


INBOX = json.dumps([{"channel": "dm-a", "unread": 2}, {"channel": "dm-b", "unread": 1},
                    {"channel": "dm-c", "unread": 0}])


def _lan(running=True, peers=()):
    return json.dumps({"running": running, "peers": [
        {"label": label, "name": "host", "last_seen": seen} for label, seen in peers]})


def _iso(age_s):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(time.time() - age_s, timezone.utc).isoformat().replace("+00:00", "Z")


def test_refresh_collects_unread_and_lan(home):
    _fake_ocs(home, json.dumps({"id": "claude-7d5a5d07", "name": "boss"}),
              inbox=(INBOX, 0), lan=(_lan(peers=[("win", _iso(60)), ("nas", _iso(86400))]), 0))
    ocs.refresh(SID)
    st = ocs.ocs_status(SID)
    assert st["unread"] == 3
    assert st["lan"] == {"running": True, "peers": ["win"], "more": 0}


def test_old_ocs_without_inbox_session_hides_only_extras(home):
    _fake_ocs(home, json.dumps({"id": "claude-7d5a5d07", "name": "boss"}))
    ocs.refresh(SID)
    assert ocs.ocs_label(SID, spawn=False) == "boss"
    assert ocs.ocs_status(SID) == {"unread": None, "lan": None}


def test_zero_unread_and_idle_lan_hide():
    entry = {"ok": True, "unread": 0, "lan": {"running": False, "peers": []}}
    assert ocs.format_unread(entry) is None
    assert ocs.format_lan(entry) is None


def test_lan_lists_only_recent_peers_and_caps_them():
    now = time.time()
    peers = [{"label": "gone", "seen": now - 86400}]
    peers += [{"label": f"p{i}", "seen": now - 5} for i in range(5)]
    lan = ocs.format_lan({"ok": True, "lan": {"running": True, "peers": peers}}, now=now)
    assert lan["peers"] == ["p0", "p1", "p2"]
    assert lan["more"] == 2


def test_lan_hides_when_no_peer_is_around():
    old = [{"label": "win", "seen": time.time() - 86400}]
    assert ocs.format_lan({"ok": True, "lan": {"running": True, "peers": old}}) is None
    # Paired but stopped is something to act on.
    assert ocs.format_lan({"ok": True, "lan": {"running": False, "peers": old}}) == {
        "running": False, "peers": [], "more": 0}


def test_lan_status_rejects_garbage():
    assert ocs.parse_lan_status("nope") is None
    assert ocs.parse_lan_status(json.dumps({"peers": []})) is None
    assert ocs.parse_inbox(json.dumps({"x": 1})) is None


@pytest.mark.parametrize("use_color", [True, False])
@pytest.mark.parametrize("unread,lan,expected", [
    (3, {"running": True, "peers": ["win"], "more": 0},
     "ocs boss · ✉3 · lan win"),
    (None, {"running": False, "peers": [], "more": 0},
     "ocs boss · lan off"),
    (None, None, "ocs boss"),
])
def test_ocs_line_extras(use_color, unread, lan, expected):
    out = _strip(_render(use_color=use_color, ocs_text="boss",
                         ocs_unread=unread, ocs_lan=lan))
    assert expected in out.split("\n")


@pytest.mark.parametrize("style", ["aurora", "classic"])
def test_unnamed_session_shows_only_what_matters(style):
    from claude_statusbar.styles import render
    kw = dict(msgs_pct=10, weekly_pct=20, model="Opus 5", reset_5h="4h",
              reset_7d="6d", theme=get_theme("graphite"), use_color=False)
    assert "ocs" not in render(style, **kw)
    assert render(style, ocs_unread=2, **kw).split("\n")[-1] in (
        "ocs 2 unread", "ocs ✉2")


# --- `ocs bar`: one question for the whole machine -------------------------

SIDS = [f"{i:08x}-0000-4000-8000-000000000000" for i in range(30)]


@pytest.fixture
def pool(monkeypatch):
    """Daemon mode with a pool that runs its jobs when told to."""
    from claude_statusbar import identity, refresh_pool
    monkeypatch.setattr(identity, "_BACKGROUND_COLLECTORS", True)
    jobs = {}
    monkeypatch.setattr(refresh_pool, "submit",
                        lambda key, fn, *a: jobs.setdefault(key, (fn, a)))

    def run():
        todo = list(jobs.values())
        jobs.clear()
        for fn, args in todo:
            fn(*args)
        return len(todo)
    return run


def test_bar_shows_the_same_as_the_three_commands(home):
    peers = [("win", _iso(60)), ("nas", _iso(86400))]
    _fake_ocs(home, json.dumps({"id": "claude-" + SID[:8], "name": "boss"}),
              inbox=(INBOX, 0), lan=(_lan(peers=peers), 0))
    ocs.collect(SID)
    old = ocs.ocs_label(SID, spawn=False), ocs.ocs_status(SID)
    assert old == ("boss", {"unread": 3, "lan": {"running": True, "peers": ["win"], "more": 0}})
    assert _calls(home) == ["bar", "whoami", "inbox", "lan"]

    (home / "calls").unlink()
    _fake_ocs(home, bar=_bar((SID, "boss", 3), lan=json.loads(_lan(peers=peers))))
    ocs.collect(SID)  # a changed binary is asked again at once
    assert (ocs.ocs_label(SID, spawn=False), ocs.ocs_status(SID)) == old
    assert _calls(home) == ["bar"]


def test_thirty_new_sessions_ask_once(home, pool):
    _fake_ocs(home, bar=_bar(*[(sid, None, 1) for sid in SIDS]))
    for sid in SIDS:
        assert ocs.ocs_label(sid) == ""
    assert pool() == 1
    for sid in SIDS:
        assert ocs.ocs_label(sid) == "claude-" + sid[:8]
        assert ocs.ocs_status(sid)["unread"] == 1
    assert pool() == 0
    assert _calls(home) == ["bar"]


def test_two_processes_share_one_question(home):
    import subprocess
    _fake_ocs(home, bar=_bar((SIDS[0], "a", 0), (SIDS[1], "b", 0)), sleep=0.5)
    procs = [subprocess.Popen([sys.executable, "-m", "claude_statusbar.ocs", sid])
             for sid in SIDS[:2] * 3]
    assert [p.wait(30) for p in procs] == [0] * 6
    assert _calls(home) == ["bar"]


def test_new_session_is_asked_for_early_and_unknown_ones_only_once(home, pool):
    _fake_ocs(home, bar=_bar((SIDS[0], "a", 0)))
    ocs.collect(SIDS[0])
    # Within the gap nothing is asked; after it, one question for all of them.
    ocs.ocs_label(SIDS[1])
    assert pool() == 0
    _fake_ocs(home, bar=_bar((SIDS[0], "a", 0), (SIDS[1], "b", 2)))
    _age_bar(4, exe=ocs._signature(ocs.find_ocs()))
    for sid in SIDS[1:5]:
        ocs.ocs_label(sid)
    assert pool() == 1
    assert ocs.ocs_label(SIDS[1]) == "b"
    assert _calls(home) == ["bar", "bar"]
    # 2..4 are not Claude sessions ocs knows: wait for the regular refresh.
    _age_bar(4)
    for sid in SIDS[1:5]:
        ocs.ocs_label(sid)
    assert pool() == 0
    _age_bar(30)
    ocs.ocs_label(SIDS[2])
    assert pool() == 1
    assert _calls(home) == ["bar"] * 3


def test_failing_bar_keeps_the_last_answer_for_two_minutes(home, monkeypatch):
    lan = {"running": True, "peers": [{"label": "win", "last_seen": _iso(-60)}]}
    _fake_ocs(home, bar=_bar((SID, "boss", 3), lan=lan))
    ocs.collect(SID)
    monkeypatch.setattr(ocs, "BAR_TIMEOUT_S", 0.2)
    _fake_ocs(home, bar=_bar((SID, "boss", 3)), sleep=5)
    ocs.collect(SID)
    assert ocs.read_bar(ocs.find_ocs())["state"] == "failed"
    assert ocs.ocs_label(SID, spawn=False) == "boss"
    assert ocs.ocs_status(SID)["unread"] == 3
    _age_bar(121)
    assert ocs.ocs_label(SID, spawn=False) == ""
    assert ocs.ocs_status(SID) == {"unread": None, "lan": None}


def test_ocs_without_bar_is_not_asked_for_it_again_soon(home):
    _fake_ocs(home, json.dumps({"id": "claude-7d5a5d07", "name": "boss"}))
    ocs.collect(SID)
    ocs.write_cache_atomic(SID, {"ts": 0, "ok": False})
    ocs.collect(SID)
    assert _calls(home) == ["bar"] + ["whoami", "inbox", "lan"] * 2
    assert ocs.ocs_label(SID, spawn=False) == "boss"
    _age_bar(601)
    ocs.collect(SID)
    assert _calls(home).count("bar") == 2


@pytest.mark.parametrize("stdout", [
    "", "[]", "{}", json.dumps({"v": 2, "sessions": []}), json.dumps({"v": 1, "sessions": {}})])
def test_parse_bar_rejects(stdout):
    assert ocs.parse_bar(stdout) is None


def test_parse_bar_drops_unsafe_and_incomplete_sessions():
    out = ocs.parse_bar(json.dumps({"v": 1, "lan": "?", "sessions": [
        None, {"session_id": "-rf", "id": "a"}, {"session_id": SID, "id": "\x1b[31m"},
        {"session_id": SIDS[0], "id": None, "session": "raw name", "unread": None},
        {"session_id": SIDS[1], "id": "claude-1", "name": "n", "unread": True}]}))
    assert out == {"lan": None, "sessions": {
        SIDS[0]: {"id": "raw name", "name": None, "unread": None},
        SIDS[1]: {"id": "claude-1", "name": "n", "unread": None}}}


def test_one_failing_exit_does_not_mean_bar_is_unsupported(home):
    _fake_ocs(home, json.dumps({"id": "x", "name": "per-session"}), bar=_bar((SID, "boss", 3)))
    ocs.collect(SID)
    _fake_ocs(home, json.dumps({"id": "x", "name": "per-session"}), bar=("boom", 1))
    same = ocs._signature(ocs.find_ocs())  # the binary that just answered
    _age_bar(31, exe=same)
    ocs.collect(SID)
    assert ocs.ocs_label(SID, spawn=False) == "boss"
    assert ocs.ocs_status(SID)["unread"] == 3
    assert _calls(home) == ["bar", "bar"]
    # Still failing once that answer is too old: ask per session.
    bar = ocs.read_bar(ocs.find_ocs())
    _age_bar(ocs.KEEP_LAST_S, good_ts=bar["good_ts"] - ocs.KEEP_LAST_S)
    ocs.collect(SID)
    assert ocs.ocs_label(SID, spawn=False) == "per-session"
    assert _calls(home) == ["bar", "bar", "bar", "whoami", "inbox", "lan"]
