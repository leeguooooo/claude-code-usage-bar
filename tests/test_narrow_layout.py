"""narrow_layout=stack (#73): a too-wide line 1 re-flows instead of dropping."""

import time
from pathlib import Path
from unittest.mock import patch

import pytest

from claude_statusbar import config
from claude_statusbar._display import visible_width
from claude_statusbar.styles import RENDERERS, _strip, render
from claude_statusbar.themes import get_theme

SAMPLE = dict(
    msgs_pct=41, weekly_pct=35,
    reset_5h="3h54m", reset_7d="5d11h",
    model="Opus 5.5(583.0k/1.0M)",
    lang_body="EN:6.0↑", cost_text="12.34", cache_age_text="4m23s",
    projection_5h="→100%·1h40m", projection_7d="→100%·2d15h",
    warning_threshold=30.0, critical_threshold=70.0,
)


def _render(style, width, layout="stack", use_color=False, **extra):
    return render(style, theme=get_theme("graphite"), use_color=use_color,
                  max_width=width, narrow_layout=layout, **{**SAMPLE, **extra})


@pytest.mark.parametrize("style", list(RENDERERS))
@pytest.mark.parametrize("use_color", [False, True])
def test_stack_at_70_keeps_every_segment(style, use_color):
    out = _render(style, 70, use_color=use_color)
    lines = out.split("\n")
    assert all(visible_width(line) <= 70 for line in lines)
    plain = _render(style, 70)
    for text in ("→100%·1h40m", "→100%·2d15h", "583.0k/1.0M", "12.34",
                 "EN:6.0↑", "4m23s"):
        assert text in plain
    # bars lead; the model moved off their row
    rows = plain.split("\n")
    assert rows[0].lstrip().startswith("5h")
    assert "583.0k" not in rows[0]
    assert rows.index(next(r for r in rows if "7d" in r)) < rows.index(
        next(r for r in rows if "583.0k" in r))


@pytest.mark.parametrize("style", list(RENDERERS))
def test_stack_at_40_fits_and_keeps_model_cost_cache(style):
    out = _render(style, 40)
    assert all(visible_width(line) <= 40 for line in out.split("\n"))
    for text in ("5h", "7d", "583.0k/1.0M", "12.34", "EN:6.0↑", "4m23s"):
        assert text in out
    assert "…" not in out  # re-flowed, not clipped


@pytest.mark.parametrize("style", list(RENDERERS))
def test_stack_is_the_default(style):
    kwargs = dict(theme=get_theme("graphite"), use_color=False, max_width=70,
                  **SAMPLE)
    assert render(style, **kwargs) == render(style, narrow_layout="stack", **kwargs)
    assert "→100%·1h40m" in render(style, **kwargs)


@pytest.mark.parametrize("style", list(RENDERERS))
def test_stack_is_noop_when_line_fits(style):
    kwargs = dict(theme=get_theme("graphite"), use_color=False, **SAMPLE)
    assert render(style, max_width=500, narrow_layout="stack", **kwargs) \
        == render(style, **kwargs)


@pytest.mark.parametrize("style", list(RENDERERS))
def test_bars_share_a_row_when_they_fit_together(style):
    # Wide enough for 5h + 7d side by side, not for the whole line.
    bars = _render(style, 500, model="M", lang_body="", cost_text="",
                   cache_age_text="").split("\n")[0]
    width = visible_width(bars.rsplit(" ", 2)[0]) + 2
    out = _render(style, width, model="M", lang_body="", cost_text="",
                  cache_age_text="")
    first = out.split("\n")[0]
    assert "5h" in first and "7d" in first


@pytest.mark.parametrize("style", list(RENDERERS))
def test_per_model_bars_join_the_stack_right_aligned(style):
    limits = [dict(label="Fable", percent=20, resets_at=time.time() + 3 * 86400)]
    out = _render(style, 70, per_model_limits=limits).split("\n")
    # Bars pack greedily — phones can't spare a row per bar.
    assert "Fable" in "\n".join(out[:2])
    assert len(out) <= 4
    assert all(visible_width(line) <= 70 for line in out)


def test_narrow_layout_config_key(tmp_path: Path):
    p = tmp_path / "config.json"
    assert config.StatusbarConfig().narrow_layout == "stack"
    assert config.set_value("narrow_layout", "drop", p).narrow_layout == "drop"
    assert config.load_config(p).narrow_layout == "drop"
    with pytest.raises(ValueError):
        config.set_value("narrow_layout", "wrap", p)
    assert "narrow_layout" in config.VALID_KEYS


@pytest.mark.parametrize("style", list(RENDERERS))
@pytest.mark.parametrize("use_color", [False, True])
def test_per_model_projection_degrades_with_the_other_bars(style, use_color):
    # A long per-model ETA chip must not survive while 5h/7d lose theirs.
    limits = [dict(label="Fable", percent=10, resets_at=1_561_600)]
    with patch("claude_statusbar.scoped_usage.time.time", return_value=1_000_000):
        out = _render(style, 40, use_color=use_color, per_model_limits=limits,
                      reset_7d="6d12h", ctx_pct=58.3,
                      projection_5h="→60%", projection_7d="→60%")
    assert all(visible_width(line) <= 40 for line in out.split("\n"))
    assert "…" not in out


@pytest.mark.parametrize("style", list(RENDERERS))
def test_drop_keeps_the_per_model_row_while_degrading(style):
    limits = [dict(label="Fable", percent=20, resets_at=time.time() + 3 * 86400)]
    out = _render(style, 70, layout="drop", per_model_limits=limits)
    assert out.split("\n")[1].startswith("Fable")


@pytest.mark.parametrize("style", list(RENDERERS))
def test_long_language_row_does_not_strip_rows_that_fit(style):
    out = _render(style, 32, model="Sonnet 4.6(583.0k/1.0M)",
                  projection_5h="→60%", projection_7d="→60%",
                  cost_text="", cache_age_text="",
                  lang_body="ZH:6.0↑ EN:6.0↑ FR:6.0↑ JA:6.0↑")
    assert out.count("→60%") == 2
    assert "583.0k/1.0M" in out


@pytest.mark.parametrize("style", list(RENDERERS))
@pytest.mark.parametrize("use_color", [False, True])
def test_long_scoped_row_preserves_fitting_first_line(style, use_color):
    limits = [dict(label="Model" + str(i), percent=20,
                   resets_at=time.time() + 3 * 86400) for i in range(8)]
    first = _render(style, 500, use_color=use_color).splitlines()[0]
    width = visible_width(first)
    rows = _render(style, width, use_color=use_color,
                   per_model_limits=limits).splitlines()
    assert rows[0] == first
    assert len(rows) == 1 + len(limits)
    assert all(visible_width(row) <= width for row in rows)


@pytest.mark.parametrize("style", list(RENDERERS))
@pytest.mark.parametrize("use_color", [False, True])
def test_model_separator_is_content_not_a_layout_boundary(style, use_color):
    sep = " | " if style == "classic" else " │ "
    extra = dict(model="M", lang_body="", cost_text="", cache_age_text="")
    bars = _render(style, 500, **extra).rsplit(sep, 1)[0]
    width = visible_width(bars + sep + "X")
    model = "X" + sep + "Model"
    out = _render(style, width, use_color=use_color, **{**extra, "model": model})
    assert model in _strip(out)
    assert model in _strip(out).splitlines()[-1]


@pytest.mark.parametrize("style", list(RENDERERS))
def test_oversized_model_does_not_remove_fitting_quota_projections(style):
    out = _render(style, 40, model="Model" * 15 + "(583.0k/1.0M)",
                  projection_5h="→60%", projection_7d="→60%")
    assert out.count("→60%") == 2


@pytest.mark.parametrize("style", list(RENDERERS))
@pytest.mark.parametrize("use_color", [False, True])
def test_long_scoped_label_cannot_hide_other_quota_bars(style, use_color):
    limits = [dict(label="LongModel" * 12, percent=20,
                   resets_at=time.time() + 3 * 86400)]
    out = _render(style, 70, use_color=use_color, per_model_limits=limits)
    plain = _strip(out)
    assert "5h" in plain and "7d" in plain
    assert "41%" in plain and "35%" in plain


@pytest.mark.parametrize("style", list(RENDERERS))
def test_only_oversized_quota_drops_its_projection(style):
    out = _render(style, 40, projection_5h="→60%", projection_7d="→100%·100d12h")
    assert "→60%" in out
    assert "…" not in out


@pytest.mark.parametrize("style", list(RENDERERS))
@pytest.mark.parametrize("use_color", [False, True])
def test_scoped_projection_fits_without_changing_a_fitting_first_line(style, use_color):
    from claude_statusbar.scoped_usage import render_limits
    limits = [dict(label="LongModel" * 6, percent=10, resets_at=1_561_600)]
    with patch("claude_statusbar.scoped_usage.time.time", return_value=1_000_000):
        base = render_limits(limits, get_theme("graphite"), use_color, 30, 70, False)
        width = visible_width(base)
        extra = dict(model="M", lang_body="", cost_text="", cache_age_text="",
                     projection_5h="", projection_7d="")
        first = _render(style, width, use_color=use_color, **extra).splitlines()[0]
        out = _render(style, width, use_color=use_color, per_model_limits=limits, **extra)
    assert out.splitlines()[0] == first
    row = _strip(out).splitlines()[1]
    if style == "aurora":  # aurora draws the limit in its own, narrower look
        assert row.startswith("LongModel") and "10%" in row
        assert visible_width(row) <= width
    else:
        assert row == _strip(base)
    assert "…" not in out


@pytest.mark.parametrize("style", list(RENDERERS))
@pytest.mark.parametrize("use_color", [False, True])
@pytest.mark.parametrize("width", [1, 18, 32, 70])
@pytest.mark.parametrize("density", ["compact", "regular", "cozy"])
@pytest.mark.parametrize("mode", ["normal", "no_quota", "stale"])
def test_stack_boundaries_for_quota_and_api_modes(style, use_color, width, density, mode):
    extra = {"density": density, "ctx_pct": 58.3}
    if mode == "no_quota":
        extra.update(no_quota=True, balance_text="bal $12.34")
    elif mode == "stale":
        extra.update(quota_stale=True, msgs_pct=None, weekly_pct=None)
    out = _render(style, width, use_color=use_color, **extra)
    assert out
    assert all(visible_width(row) <= width for row in out.splitlines())
    if width >= 32:
        expected = "ctx" if mode == "no_quota" else "stale" if mode == "stale" else "5h"
        assert expected in _strip(out)


def _fable(percent=59, days=2.75):
    return [dict(label="Fable", percent=percent,
                 resets_at=time.time() + days * 86400 + 30)]


def test_aurora_puts_per_model_limit_on_line_one_after_the_quotas():
    out = _render("aurora", 500, layout="drop", per_model_limits=_fable(),
                  reset_7d="2d18h", ctx_pct=63, projection_5h="",
                  projection_7d="", per_model_projection=False)
    assert "\n" not in out
    segs = out.split(" │ ")
    assert segs[1].startswith("7d")
    # Same reset as the 7d window right before it: not repeated.
    assert segs[2] == "Fable ■■■■■■■■ 59%"
    assert segs[3] == "Opus 5.5"
    assert segs[4] == "ctx 63%·1M"


def test_aurora_per_model_limit_shows_its_own_reset_when_it_differs():
    out = _render("aurora", 500, layout="drop", per_model_limits=_fable(days=1.5),
                  reset_7d="2d18h", per_model_projection=False)
    assert "Fable ■■■■■■■■ 59% ↻ 1d12h" in out


def test_classic_per_model_row_is_unchanged():
    out = _render("classic", 500, layout="drop", per_model_limits=_fable())
    assert out.split("\n")[1].startswith("Fable[")


def test_aurora_per_model_limit_keeps_its_reset_when_7d_is_hidden():
    out = _render("aurora", 500, layout="drop", per_model_limits=_fable(),
                  reset_7d="2d18h", show_weekly=False, per_model_projection=False)
    assert "7d" not in out
    assert "Fable ■■■■■■■■ 59% ↻ 2d18h" in out


def test_aurora_merges_the_session_models_own_limit_into_the_model_segment():
    out = _render("aurora", 500, layout="drop", per_model_limits=_fable(),
                  model="Fable 5.2(70.0k/1.0M)", reset_7d="2d18h", ctx_pct=13,
                  projection_5h="", projection_7d="", per_model_projection=False)
    segs = out.split(" │ ")
    assert segs[2:4] == ["Fable 5.2 ■■■■■■■■ 59%", "ctx 13%·1M"]
    assert out.count("Fable") == 1


def test_aurora_keeps_another_models_limit_separate():
    limits = _fable() + [dict(label="Fab", percent=10,
                              resets_at=time.time() + 2.75 * 86400 + 30)]
    out = _render("aurora", 500, layout="drop", per_model_limits=limits,
                  model="Opus 5.5", reset_7d="2d18h", ctx_pct=13,
                  projection_5h="", projection_7d="", per_model_projection=False)
    assert " │ Fable ■■■■■■■■ 59% │ Fab ■■■■■■■■ 10% │ Opus 5.5 │ ctx " in out


def test_phone_width_keeps_model_and_ctx():
    # Phone terminals (~38 cols): the default must not clip model/ctx off.
    out = render("aurora", theme=get_theme("graphite"), use_color=False,
                 max_width=38, msgs_pct=None, weekly_pct=6, hide_5h=True,
                 reset_5h="--", reset_7d="3d17h", model="Opus 5.5(118.0k/1.0M)",
                 ctx_pct=12, warning_threshold=30.0, critical_threshold=70.0)
    assert all(visible_width(line) <= 38 for line in out.split("\n"))
    assert "Opus 5.5" in out and "ctx 12%·1M" in out and "…" not in out
    assert len(out.split("\n")) == 2  # 7d + Fable share a row; model + ctx the next
