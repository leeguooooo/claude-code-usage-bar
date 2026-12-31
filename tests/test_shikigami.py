"""shikigami on-call line: parsing, cache / dirty marker, links, render."""
import json
import os
import subprocess
import sys
import time

import pytest

from claude_statusbar import identity, refresh_pool, shikigami as sk
from claude_statusbar._display import _ANSI_RE, hyperlink, visible_width
from claude_statusbar.config import StatusbarConfig, set_value
from claude_statusbar.styles import render, render_shikigami_line
from claude_statusbar.themes import get_theme

_REAL_FIND = sk.find_shikigami  # conftest stubs it per test
THEME = get_theme("graphite")
TOKEN = "Ab_-" * 8
OPEN = "shikigami://oncall/open"
PAUSE = f"shikigami://oncall/pause?t={TOKEN}"
RESUME = f"shikigami://oncall/resume?t={TOKEN}"
CHAT = f"shikigami://oncall/chat?t={TOKEN}"
SID = "1a2b3c4d-0000-4000-8000-000000000000"


def _bar(state="on", **kw):
    toggle = {"on": PAUSE, "paused": RESUME}.get(state)
    return {"v": 1, "state": state, "all": False, "people": 1, "groups": 2,
            "open": OPEN, "toggle": toggle, **kw}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sk, "find_shikigami", _REAL_FIND)
    # A busy CI machine may take seconds to start the fake one.
    monkeypatch.setattr(sk, "COMMAND_TIMEOUT_S", 30)
    return tmp_path


def _install(home, payload, code=0, sleep=0):
    p = home / ".local" / "bin" / "shikigami"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"#!{sys.executable}\nimport sys, time\n"
                 "assert sys.argv[1:] == ['lark', 'oncall', 'bar', 'chats', '--json']\n"
                 f"time.sleep({sleep})\nprint({json.dumps(payload)!r})\nsys.exit({code})\n")
    p.chmod(0o755)


def _strip(text):
    return _ANSI_RE.sub("", text)  # colors and links


def _touch_dirty(offset=0.0):
    sk._cache_root().mkdir(parents=True, exist_ok=True)
    p = sk._cache_root() / "shikigami.dirty"
    p.touch()
    t = time.time() + offset
    os.utime(p, (t, t))


@pytest.mark.parametrize("url,ok", [
    (OPEN, True), (PAUSE, True), (RESUME, True), (CHAT, True),
    ("shikigami://oncall/chat?id=oc_1", False),
    ("shikigami://oncall/open?x=1", False),
    ("shikigami://oncall/pause", False),
    ("shikigami://oncall/pause?t=short", False),
    (PAUSE + "&all=1", False),
    (PAUSE + "\n", False),
    (f"shikigami://oncall/takeover?t={TOKEN}", False),
    ("shikigami://other/open", False),
])
def test_only_known_oncall_links(url, ok):
    assert (hyperlink("x", url) != "x") is ok


@pytest.mark.parametrize("payload", [
    [], {}, _bar(v=2), _bar(state="off"), {**_bar(), "state": ["on"]}, "nope"])
def test_parse_rejects(payload):
    assert sk.parse_bar(json.dumps(payload)) is None


def test_parse_drops_toggle_that_does_not_fit_the_state():
    assert sk.parse_bar(json.dumps(_bar()))["toggle"] == PAUSE
    assert sk.parse_bar(json.dumps(_bar(toggle=RESUME)))["toggle"] is None
    assert sk.parse_bar(json.dumps(_bar("idle", toggle=PAUSE)))["toggle"] is None
    odd = sk.parse_bar(json.dumps(_bar(people="1", groups=True, open="https://x")))
    assert (odd["people"], odd["groups"], odd["open"]) == (None, None, None)


def test_macos_only(home, monkeypatch):
    _install(home, _bar())
    assert sk.find_shikigami()
    monkeypatch.setattr(sys, "platform", "linux")
    assert sk.find_shikigami() is None


def test_refresh_then_status_and_private_cache(home):
    _install(home, _bar())
    sk.refresh()
    assert sk.oncall_status()["toggle"] == PAUSE
    if os.name != "nt":
        assert sk._cache_path().stat().st_mode & 0o077 == 0


def test_idle_hides(home):
    _install(home, _bar("idle"))
    sk.refresh()
    assert sk.oncall_status() is None


def test_non_zero_exit_hides_even_after_a_good_answer(home):
    _install(home, _bar())
    sk.refresh()
    _install(home, _bar(), code=1)
    _touch_dirty()
    sk.refresh()
    assert sk._view(sk.read_cache()) is None


def test_dirty_marker_beats_the_ttl(home):
    _install(home, _bar())
    sk.refresh()
    _install(home, _bar("paused"))
    sk.refresh()
    assert sk.read_cache()["bar"]["state"] == "on"      # still fresh
    _touch_dirty()
    sk.refresh()
    assert sk.read_cache()["bar"]["state"] == "paused"
    assert sk.is_fresh(sk.read_cache(), sk._dirty_ns())


def test_future_dirty_marker_is_ignored(home):
    _touch_dirty(offset=3600)
    assert sk._dirty_ns() == 0


def test_timeout_keeps_state_without_button_then_hides(home, monkeypatch):
    _install(home, _bar())
    sk.refresh()
    _install(home, _bar(), sleep=5)
    monkeypatch.setattr(sk, "COMMAND_TIMEOUT_S", 0.2)
    _touch_dirty()
    sk.refresh()
    entry = sk.read_cache()
    assert sk._view(entry)["state"] == "on" and sk._view(entry)["toggle"] is None
    entry["good_ts"] -= sk.KEEP_LAST_S
    assert sk._view(entry) is None


def test_inline_spawns_once(home, monkeypatch):
    _install(home, _bar())
    spawned = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: spawned.append(argv))
    assert sk.oncall_status() is None
    sk.oncall_status()
    assert [a[1:] for a in spawned] == [["-m", "claude_statusbar.shikigami"]]


def test_daemon_change_is_not_held_by_the_pool_cooldown(home, monkeypatch):
    _install(home, _bar())
    monkeypatch.setattr(identity, "_BACKGROUND_COLLECTORS", True)

    def wait_for(state):
        deadline = time.time() + 10
        while time.time() < deadline:
            bar = sk.oncall_status()
            if bar and bar["state"] == state:
                return True
            time.sleep(0.05)
        return False

    monkeypatch.setattr(refresh_pool, "_retry", {})
    assert wait_for("on")
    _install(home, _bar("paused"))
    _touch_dirty()
    assert wait_for("paused")


@pytest.mark.parametrize("bar,lang,expected", [
    (_bar(), "zh", "式神 ● 1 人 2 群  ·  暂停"),
    (_bar(all=True), "zh", "式神 ● 全部  ·  暂停"),
    (_bar(people=None, groups=None), "zh", "式神 ●  ·  暂停"),
    (_bar("paused"), "zh", "式神 ● 已暂停  ·  恢复"),
    (_bar("down"), "zh", "式神 ● 未运行"),
    (_bar(), "en", "shikigami ● 1 person, 2 groups  ·  pause"),
    (_bar("paused"), "vi", "shikigami ● đã tạm dừng  ·  tiếp tục"),
])
def test_line_text(bar, lang, expected):
    assert _strip(render_shikigami_line(bar, theme=THEME, lang=lang)) == expected


def test_links_and_plain_text():
    line = render_shikigami_line(_bar(), theme=THEME, lang="zh")
    assert f"]8;;{OPEN}\x07" in line and f"]8;;{PAUSE}\x07" in line
    plain = render_shikigami_line(_bar(), theme=THEME, lang="zh", use_color=False)
    assert plain == "式神 ● 1 人 2 群"


def test_narrow_pane_drops_detail_before_button():
    line = render_shikigami_line(_bar(), theme=THEME, lang="zh", max_width=18)
    assert _strip(line) == "式神 ●  ·  暂停" and visible_width(line) <= 18


def _held(*names, more=0):
    return {"list": [{"name": n, "open": CHAT} for n in names], "more": more}


def test_a_session_sees_its_own_chats_and_no_counts(home):
    _install(home, _bar(chats={"claude-1a2b3c4d": _held("小林", "联调群"),
                               "claude-99999999": _held("别人的群")}))
    sk.refresh()
    own = sk.oncall_status(SID)
    line = render_shikigami_line(own, theme=THEME, lang="zh")
    assert _strip(line) == "式神 ● 小林、联调群  ·  暂停"
    assert line.count(f"]8;;{CHAT}\x07") == 2
    assert "别人的群" not in json.dumps(own, ensure_ascii=False)
    other = sk.oncall_status("77777777-0000-4000-8000-000000000000")
    assert _strip(render_shikigami_line(other, theme=THEME, lang="zh")) == "式神 ●  ·  暂停"


def test_a_shikigami_that_only_counts_still_works(home):
    _install(home, _bar())
    sk.refresh()
    line = render_shikigami_line(sk.oncall_status(SID), theme=THEME, lang="zh")
    assert _strip(line) == "式神 ● 1 人 2 群  ·  暂停"


def test_idle_shows_only_to_the_session_with_a_chat(home):
    _install(home, _bar("idle", chats={"claude-1a2b3c4d": _held("Mina")}))
    sk.refresh()
    assert sk.oncall_status() is None
    line = render_shikigami_line(sk.oncall_status(SID), theme=THEME, lang="en")
    assert _strip(line) == "shikigami ● Mina"


def test_a_chat_name_cannot_steer_the_terminal():
    chats = sk.parse_bar(json.dumps(_bar(chats={
        "claude-1a2b3c4d": {"list": [
            {"name": "a\x1b]8;;https://x\x07b\n" + chr(0x202E) + "c", "open": "https://x"},
            {"name": "\x1b", "open": CHAT}, "nope", {"name": 5}], "more": "2"},
        "../x": _held("x"), "claude-22222222": "nope"})))["chats"]
    assert list(chats) == ["claude-1a2b3c4d"]
    (only,) = chats["claude-1a2b3c4d"]["list"]
    assert only["name"].isprintable() and only["open"] is None
    assert sk.parse_bar(json.dumps(_bar(chats=["x"])))["chats"] is None


def test_more_chats_and_a_narrow_pane():
    bar = _bar(chats=_held("小林", "联调群", "发布群", more=2))
    assert _strip(render_shikigami_line(bar, theme=THEME, lang="zh")) == (
        "式神 ● 小林、联调群、发布群、还有 2 个  ·  暂停")
    narrow = render_shikigami_line(bar, theme=THEME, lang="zh", max_width=34)
    assert _strip(narrow) == "式神 ● 小林、还有 4 个  ·  暂停"
    assert visible_width(narrow) <= 34
    least = render_shikigami_line(bar, theme=THEME, lang="zh", max_width=18)
    assert _strip(least) == "式神 ●  ·  暂停"
    paused = _bar("paused", chats=_held("小林"))
    assert _strip(render_shikigami_line(paused, theme=THEME, lang="zh")) == (
        "式神 ● 已暂停  ·  恢复")


@pytest.mark.parametrize("style", ["aurora", "classic"])
def test_shares_the_ocs_row_and_wraps_when_narrow(style):
    def rows(width):
        return _strip(render(style, msgs_pct=10, weekly_pct=20, model="Opus 5",
                             reset_5h="4h", reset_7d="6d", theme=THEME, ui_lang="zh",
                             ocs_text="boss", ocs_unread=3, max_width=width,
                             shikigami=_bar())).split("\n")
    wide = rows(120)[-1]
    assert wide.startswith("ocs boss") and wide.endswith("暂停")
    narrow = rows(30)
    assert narrow[-2].startswith("ocs boss") and narrow[-1].startswith("式神 ●")
    assert narrow[-1].endswith("暂停")


def test_config_switch(tmp_path):
    assert StatusbarConfig().show_shikigami is True
    assert set_value("show_shikigami", "false", path=tmp_path / "c.json").show_shikigami is False
