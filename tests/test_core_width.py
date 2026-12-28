import io
import json
import os
import sys

import pytest

from claude_statusbar._display import visible_width


def _payload(session_env):
    return json.dumps({
        "session_id": "width",
        "version": "2.1.220",
        "model": {"id": "claude-opus-5", "display_name": "Opus 5"},
        "rate_limits": {
            "five_hour": {"used_percentage": 42, "resets_at": 9999999999},
            "seven_day": {"used_percentage": 18, "resets_at": 9999999999},
        },
        "context_window": {
            "used_percentage": 6,
            "context_window_size": 1_000_000,
            "current_usage": {
                "input_tokens": 40_000,
                "cache_creation_input_tokens": 3_824,
                "cache_read_input_tokens": 20_000,
                "output_tokens": 999_999,
            },
        },
        "_cs_env": session_env,
    })


def _run(tmp_path, monkeypatch, capsys, session_env, terminal_width=None,
         **extra_config):
    config_path = tmp_path / ".claude" / "claude-statusbar.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({
        "style": "classic", "ui_version": 1,
        "auto_compact_width": 60,
        "show_project_branch": False,
        "show_cache_age": False,
        "show_todos": False,
        "show_mode": False,
        "show_version": False,
        **extra_config,
    }), encoding="utf-8")

    import claude_statusbar.config as config
    import claude_statusbar.styles as styles
    from claude_statusbar import _display
    from claude_statusbar.core import main

    monkeypatch.setattr(config, "CONFIG_PATH", config_path)
    if terminal_width is None:
        def unavailable():
            raise OSError
        monkeypatch.setattr(_display.os, "get_terminal_size", unavailable)
    else:
        monkeypatch.setattr(
            _display.os, "get_terminal_size",
            lambda: os.terminal_size((terminal_width, 24)),
        )
    monkeypatch.setattr(sys, "stdin", io.StringIO(_payload(session_env)))

    seen = {}
    original = styles.render

    def capture(style, **kwargs):
        seen["style"] = style
        seen["max_width"] = kwargs.get("max_width")
        return original(style, **kwargs)

    monkeypatch.setattr(styles, "render", capture)
    main(use_color=False, _suppress_side_effects=True)
    return seen, capsys.readouterr().out


@pytest.mark.parametrize("session_env", [
    {"COLUMNS": "36"},
    {"COLUMNS": "36", "ANTHROPIC_BASE_URL": "http://127.0.0.1:17870"},
])
def test_session_columns_drives_the_hard_cap(
        tmp_path, monkeypatch, capsys, session_env):
    seen, out = _run(tmp_path, monkeypatch, capsys, session_env)
    assert seen == {"style": "classic", "max_width": 36}
    assert all(visible_width(line) <= 36 for line in out.splitlines())


@pytest.mark.parametrize("bad", ["", "0", "-5", "nope"])
def test_invalid_columns_uses_terminal_fallback(
        tmp_path, monkeypatch, capsys, bad):
    seen, out = _run(
        tmp_path, monkeypatch, capsys, {"COLUMNS": bad}, terminal_width=50)
    assert seen == {"style": "classic", "max_width": 50}
    assert all(visible_width(line) <= 50 for line in out.splitlines())


def test_unavailable_width_preserves_unbounded_style(
        tmp_path, monkeypatch, capsys):
    seen, out = _run(tmp_path, monkeypatch, capsys, {"COLUMNS": "bad"})
    assert seen == {"style": "classic", "max_width": None}
    assert out


def test_narrow_layout_stack_reaches_the_renderer(tmp_path, monkeypatch, capsys):
    _, out = _run(tmp_path, monkeypatch, capsys, {"COLUMNS": "36"},
                  narrow_layout="stack")
    rows = out.splitlines()
    assert rows[0].lstrip().startswith("5h") and "7d" not in rows[0]
    assert rows[1].lstrip().startswith("7d")
    assert all(visible_width(line) <= 36 for line in rows)


@pytest.mark.parametrize("relay", [False, True])
def test_promo_only_on_official_quota(tmp_path, monkeypatch, capsys, relay):
    from claude_statusbar import i18n, promotions

    monkeypatch.setattr(i18n, "_cached", None)
    monkeypatch.setattr(i18n, "system_lang", lambda: "vi")
    monkeypatch.setattr(promotions, "labels", lambda now, lang: promotions._countdown(2, 5400, lang))
    env = {"COLUMNS": "160"}
    if relay:
        env["ANTHROPIC_BASE_URL"] = "https://relay.example.com"
    _, out = _run(tmp_path, monkeypatch, capsys, env, lang="auto")
    assert ("🎁 Hạn mức ×2 · Còn 1 giờ 30 phút" in out) == (not relay)
