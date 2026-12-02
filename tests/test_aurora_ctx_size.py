"""Aurora's ctx segment names the window size (1M vs 200k)."""

import pytest

from claude_statusbar.styles import _aurora_ctx_size, render_aurora
from claude_statusbar.themes import get_theme


@pytest.mark.parametrize("model,size", [
    ("Opus 5.5(118.0k/1.0M)", "1M"),
    ("Sonnet 5.5(40.2k/200.0k)", "200k"),
    ("Opus 5.5(118.0k/1.5M)", "1.5M"),
    ("Opus 5.5(118.0k)", ""),
    ("Opus 5.5", ""),
])
def test_ctx_size_label(model, size):
    assert _aurora_ctx_size(model) == size


def _line(model, **kw):
    return render_aurora(msgs_pct=10, weekly_pct=6, reset_5h="1h", reset_7d="3d",
                         model=model, ctx_pct=12, use_color=False,
                         theme=get_theme("graphite"), **kw)


def test_ctx_segment_shows_size():
    out = _line("Opus 5.5(118.0k/1.0M)")
    assert "ctx 12%·1M" in out and "118.0k" not in out
    assert "■" not in out.split("ctx", 1)[1]  # no bar: it would read as a quota


def test_ctx_segment_without_size_unchanged():
    assert _line("Opus 5.5").endswith("ctx 12%")


def test_no_quota_ctx_shows_size():
    assert "ctx 200k ■" in _line("Sonnet 5.5(40.2k/200.0k)", no_quota=True)
