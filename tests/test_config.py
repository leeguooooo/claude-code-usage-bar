"""Tests for ~/.claude/claude-statusbar.json read/write/resolve."""

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from claude_statusbar import config as cfg_mod


def test_load_returns_defaults_when_missing(tmp_path: Path):
    cfg = cfg_mod.load_config(tmp_path / "missing.json")
    assert cfg.style == cfg_mod.DEFAULT_STYLE
    assert cfg.theme == cfg_mod.DEFAULT_THEME
    assert cfg.density == cfg_mod.DEFAULT_DENSITY
    assert cfg.show_weekly is True
    assert cfg.show_language is True


def test_load_returns_defaults_for_garbage(tmp_path: Path):
    p = tmp_path / "broken.json"
    p.write_text("not json", encoding="utf-8")
    cfg = cfg_mod.load_config(p)
    assert cfg.style == cfg_mod.DEFAULT_STYLE


def test_save_then_load_roundtrip(tmp_path: Path):
    p = tmp_path / "cfg.json"
    cfg = cfg_mod.StatusbarConfig(style="classic", bar_glyph="thin",
                                   density="cozy", show_weekly=False)
    cfg_mod.save_config(cfg, p)

    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["style"] == "classic"
    assert raw["bar_glyph"] == "thin"
    assert raw["density"] == "cozy"
    assert raw["show_weekly"] is False

    loaded = cfg_mod.load_config(p)
    assert loaded == cfg


def test_set_value_persists(tmp_path: Path):
    p = tmp_path / "cfg.json"
    cfg_mod.set_value("style", "classic", p)
    cfg_mod.set_value("density", "compact", p)
    cfg_mod.set_value("show_weekly", "false", p)
    cfg_mod.set_value("warning_threshold", "25.5", p)
    cfg_mod.set_value("auto_compact_width", "100", p)

    cfg = cfg_mod.load_config(p)
    assert cfg.style == "classic"
    assert cfg.density == "compact"
    assert cfg.show_weekly is False
    assert cfg.warning_threshold == 25.5
    assert cfg.auto_compact_width == 100


def test_set_value_rejects_unknown_key(tmp_path: Path):
    with pytest.raises(KeyError):
        cfg_mod.set_value("not_a_key", "foo", tmp_path / "cfg.json")


def test_set_value_rejects_non_numeric_threshold(tmp_path: Path):
    with pytest.raises(ValueError):
        cfg_mod.set_value("warning_threshold", "high", tmp_path / "cfg.json")


def test_set_value_rejects_invalid_density(tmp_path: Path):
    with pytest.raises(ValueError):
        cfg_mod.set_value("density", "snug", tmp_path / "cfg.json")


@pytest.mark.parametrize("ok", ["compact", "regular", "cozy"])
def test_set_value_accepts_valid_density(tmp_path: Path, ok: str):
    cfg_mod.set_value("density", ok, tmp_path / "cfg.json")
    assert cfg_mod.load_config(tmp_path / "cfg.json").density == ok


def test_bar_glyph_defaults_to_block_and_accepts_thin(tmp_path: Path):
    path = tmp_path / "cfg.json"
    assert cfg_mod.load_config(path).bar_glyph == "block"
    cfg_mod.set_value("bar_glyph", "thin", path)
    assert cfg_mod.load_config(path).bar_glyph == "thin"
    with pytest.raises(ValueError):
        cfg_mod.set_value("bar_glyph", "fat", path)


def test_set_value_rejects_invalid_style(tmp_path: Path):
    with pytest.raises(ValueError):
        cfg_mod.set_value("style", "capsulee", tmp_path / "cfg.json")


def test_set_value_rejects_invalid_theme(tmp_path: Path):
    with pytest.raises(ValueError):
        cfg_mod.set_value("theme", "midnight", tmp_path / "cfg.json")


@pytest.mark.parametrize("style", ["aurora", "classic"])
def test_set_value_accepts_valid_style(tmp_path: Path, style: str):
    cfg_mod.set_value("style", style, tmp_path / "cfg.json")
    assert cfg_mod.load_config(tmp_path / "cfg.json").style == style


@pytest.mark.parametrize("theme", ["graphite"])
def test_set_value_accepts_valid_theme(tmp_path: Path, theme: str):
    cfg_mod.set_value("theme", theme, tmp_path / "cfg.json")
    assert cfg_mod.load_config(tmp_path / "cfg.json").theme == theme


def test_resolve_style_priority(tmp_path: Path):
    cfg = cfg_mod.StatusbarConfig(style="aurora")
    # CLI wins
    assert cfg_mod.resolve_style("classic", cfg) == "classic"
    # Else env var
    import os
    os.environ["CLAUDE_STATUSBAR_STYLE"] = "classic"
    try:
        assert cfg_mod.resolve_style(None, cfg) == "classic"
    finally:
        del os.environ["CLAUDE_STATUSBAR_STYLE"]
    # Else config
    assert cfg_mod.resolve_style(None, cfg) == "aurora"


def test_to_bool_handles_strings_and_bools():
    for truthy in (True, "1", "true", "yes", "on", "Y"):
        assert cfg_mod._to_bool(truthy) is True
    for falsy in (False, "0", "false", "no", "off", ""):
        assert cfg_mod._to_bool(falsy) is False


def test_save_config_is_atomic(tmp_path: Path):
    """Two writes must not leave a .tmp file behind, and second write must
    succeed (regression: config.save_config used to call write_text directly,
    so Ctrl+C mid-write could corrupt the JSON file)."""
    p = tmp_path / "cfg.json"
    cfg_mod.save_config(cfg_mod.StatusbarConfig(style="classic"), p)
    cfg_mod.save_config(cfg_mod.StatusbarConfig(density="cozy"), p)

    leftover = list(tmp_path.glob(".cfg.json.*.tmp"))
    assert leftover == [], f"temp files leaked: {leftover}"

    loaded = cfg_mod.load_config(p)
    assert loaded.density == "cozy"


def test_set_warning_above_default_critical_rejected(tmp_path: Path):
    """Defaults: warning=None→30, critical=None→70. Setting warning=80
    would create an invalid pair (80 >= 70) and crash every render."""
    p = tmp_path / "cfg.json"
    with pytest.raises(ValueError, match="invalid"):
        cfg_mod.set_value("warning_threshold", "80", p)


def test_set_critical_below_warning_rejected(tmp_path: Path):
    """If warning is already 50, setting critical=40 is invalid."""
    p = tmp_path / "cfg.json"
    cfg_mod.set_value("critical_threshold", "60", p)  # 30 < 60 OK
    cfg_mod.set_value("warning_threshold", "50", p)   # 50 < 60 OK
    with pytest.raises(ValueError, match="invalid"):
        cfg_mod.set_value("critical_threshold", "40", p)


def test_thresholds_can_be_widened_in_correct_order(tmp_path: Path):
    """Two-step move: raise ceiling first, then floor."""
    p = tmp_path / "cfg.json"
    cfg_mod.set_value("critical_threshold", "90", p)  # 30 < 90 OK
    cfg_mod.set_value("warning_threshold", "80", p)   # 80 < 90 OK
    cfg = cfg_mod.load_config(p)
    assert cfg.warning_threshold == 80.0
    assert cfg.critical_threshold == 90.0


# v3.1.0
def test_show_cost_default_false(tmp_path: Path):
    cfg = cfg_mod.load_config(tmp_path / "missing.json")
    assert cfg.show_cost is False


def test_show_cost_persists(tmp_path: Path):
    p = tmp_path / "cfg.json"
    cfg_mod.set_value("show_cost", "true", p)
    assert cfg_mod.load_config(p).show_cost is True
    cfg_mod.set_value("show_cost", "false", p)
    assert cfg_mod.load_config(p).show_cost is False


def test_show_cache_age_default_true(tmp_path: Path):
    cfg = cfg_mod.load_config(tmp_path / "missing.json")
    assert cfg.show_cache_age is True


def test_show_cache_age_defaults_true_when_key_missing(tmp_path: Path):
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({"style": "classic"}), encoding="utf-8")
    assert cfg_mod.load_config(p).show_cache_age is True


def test_show_cache_age_persists(tmp_path: Path):
    p = tmp_path / "cfg.json"
    cfg_mod.set_value("show_cache_age", "true", p)
    assert cfg_mod.load_config(p).show_cache_age is True
    cfg_mod.set_value("show_cache_age", "false", p)
    assert cfg_mod.load_config(p).show_cache_age is False


def test_cache_ttl_seconds_default(tmp_path: Path):
    cfg = cfg_mod.load_config(tmp_path / "missing.json")
    assert cfg.cache_ttl_seconds == 300


def test_cache_ttl_seconds_persists(tmp_path: Path):
    """5min default for normal users; 3600 for users on the 1h Anthropic cache."""
    p = tmp_path / "cfg.json"
    cfg_mod.set_value("cache_ttl_seconds", "3600", p)
    assert cfg_mod.load_config(p).cache_ttl_seconds == 3600
    cfg_mod.set_value("cache_ttl_seconds", "300", p)
    assert cfg_mod.load_config(p).cache_ttl_seconds == 300


def test_save_stores_only_what_differs_from_defaults(tmp_path: Path):
    # The whole point: an untouched key must NOT be frozen into the file, or a
    # later change to its default can never reach this user.
    cfg = cfg_mod.StatusbarConfig(style="classic")
    cfg_mod.save_config(cfg, tmp_path / "c.json")
    raw = json.loads((tmp_path / "c.json").read_text())
    assert raw == {"style": "classic", "ui_version": cfg_mod.UI_VERSION}


def test_a_flipped_default_reaches_users_who_never_set_it(tmp_path: Path):
    # Regression for show_project_branch: it shipped default-off, flipped to
    # default-on hours later, and every user who had written a config in
    # between kept the old value forever because save_config dumped all keys.
    p = tmp_path / "c.json"
    cfg_mod.save_config(cfg_mod.StatusbarConfig(density="cozy"), p)
    assert "show_project_branch" not in json.loads(p.read_text())

    # The key is absent, so whatever the current default is, that's what a
    # later release hands this user.
    loaded = cfg_mod.load_config(p)
    assert loaded.show_project_branch is cfg_mod.StatusbarConfig().show_project_branch
    assert loaded.density == "cozy"


def test_deliberate_non_default_choice_survives(tmp_path: Path):
    p = tmp_path / "c.json"
    cfg_mod.set_value("show_project_branch", "false", p)
    assert json.loads(p.read_text()) == {"show_project_branch": False,
                                         "ui_version": cfg_mod.UI_VERSION}
    assert cfg_mod.load_config(p).show_project_branch is False


def test_unset_returns_a_key_to_the_default(tmp_path: Path):
    p = tmp_path / "c.json"
    cfg_mod.set_value("show_project_branch", "false", p)
    cfg_mod.set_value("density", "cozy", p)

    cfg = cfg_mod.unset_value("show_project_branch", p)

    assert cfg.show_project_branch is cfg_mod.StatusbarConfig().show_project_branch
    raw = json.loads(p.read_text())
    assert "show_project_branch" not in raw   # gone, not stored as the default
    assert raw == {"density": "cozy", "ui_version": cfg_mod.UI_VERSION}  # other choices untouched


def test_unset_rejects_unknown_keys(tmp_path: Path):
    with pytest.raises(KeyError):
        cfg_mod.unset_value("nope", tmp_path / "c.json")


def test_explicit_keys_reports_only_stored_choices(tmp_path: Path):
    p = tmp_path / "c.json"
    cfg_mod.set_value("density", "cozy", p)
    assert cfg_mod.explicit_keys(p) == {"density"}
    assert cfg_mod.explicit_keys(tmp_path / "missing.json") == set()


def test_legacy_full_dump_still_loads(tmp_path: Path):
    # Files written by older versions carry every key; they must keep working,
    # and their values must still win (we can't tell a real choice from a
    # frozen old default, so we never guess).
    p = tmp_path / "c.json"
    p.write_text(json.dumps({**asdict(cfg_mod.StatusbarConfig()),
                             "show_project_branch": False}), encoding="utf-8")
    assert cfg_mod.load_config(p).show_project_branch is False


def test_auto_upgrade_defaults_on_and_is_togglable(tmp_path: Path):
    assert cfg_mod.StatusbarConfig().auto_upgrade is True
    p = tmp_path / "c.json"
    cfg = cfg_mod.set_value("auto_upgrade", "false", p)
    assert cfg.auto_upgrade is False
    assert json.loads(p.read_text()) == {"auto_upgrade": False,
                                         "ui_version": cfg_mod.UI_VERSION}


def test_worktree_glyph_rejects_something_too_wide(tmp_path: Path):
    with pytest.raises(ValueError, match="1-2 terminal cells"):
        cfg_mod.set_value("worktree_glyph", "🌲🌲", tmp_path / "c.json")


def test_worktree_glyph_accepts_a_one_cell_symbol(tmp_path: Path):
    cfg = cfg_mod.set_value("worktree_glyph", "⑂", tmp_path / "c.json")
    assert cfg.worktree_glyph == "⑂"


def test_saving_live_config_invalidates_session_renders(tmp_path, monkeypatch):
    from claude_statusbar import render_thin
    sessions = render_thin._SESSIONS_DIR
    meta = sessions / "abc" / "rendered.meta.json"
    meta.parent.mkdir(parents=True)
    meta.write_text("{}")
    (sessions / "abc" / "rendered.ansi").write_text("old")
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "cfg.json")
    cfg_mod.set_value("style", "classic")
    assert not meta.exists()
    assert (sessions / "abc" / "rendered.ansi").exists()


def test_saving_other_config_path_leaves_renders(tmp_path):
    from claude_statusbar import render_thin
    meta = render_thin._SESSIONS_DIR / "abc" / "rendered.meta.json"
    meta.parent.mkdir(parents=True)
    meta.write_text("{}")
    cfg_mod.set_value("style", "classic", tmp_path / "other.json")
    assert meta.exists()


def test_lang_validation(tmp_path):
    p = tmp_path / "c.json"
    assert cfg_mod.set_value("lang", "zh", p).lang == "zh"
    assert cfg_mod.set_value("lang", "vi", p).lang == "vi"
    with pytest.raises(ValueError):
        cfg_mod.set_value("lang", "fr", p)


def test_ui_migration_moves_explicit_style_to_aurora_once(tmp_path, monkeypatch):
    p = tmp_path / "live.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", p)
    p.write_text(json.dumps({"style": "classic", "density": "cozy"}))
    cfg = cfg_mod.load_config()
    assert cfg.style == "aurora" and cfg.density == "cozy"
    assert json.loads(p.read_text()) == {"density": "cozy", "ui_version": cfg_mod.UI_VERSION}
    # A choice made after the migration sticks.
    cfg_mod.set_value("style", "classic")
    assert cfg_mod.load_config().style == "classic"


@pytest.mark.parametrize("style", ["capsule", "hairline"])
def test_removed_styles_and_themes_migrate_to_defaults(tmp_path, monkeypatch, style):
    p = tmp_path / "live.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", p)
    p.write_text(json.dumps({"ui_version": 2, "style": style, "theme": "nord",
                             "auto_compact_width": 80, "density": "cozy"}))
    cfg = cfg_mod.load_config()
    assert (cfg.style, cfg.theme, cfg.auto_compact_width) == ("aurora", "graphite", 0)
    assert json.loads(p.read_text()) == {
        "ui_version": cfg_mod.UI_VERSION, "density": "cozy"}


def test_classic_survives_the_style_cut(tmp_path, monkeypatch):
    p = tmp_path / "live.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", p)
    p.write_text(json.dumps({"ui_version": 2, "style": "classic"}))
    assert cfg_mod.load_config().style == "classic"


def test_set_value_rejects_removed_style_and_theme(tmp_path):
    with pytest.raises(ValueError):
        cfg_mod.set_value("style", "capsule", tmp_path / "c.json")
    with pytest.raises(ValueError):
        cfg_mod.set_value("theme", "nord", tmp_path / "c.json")


def test_ui_migration_skips_non_live_paths(tmp_path):
    p = tmp_path / "other.json"
    p.write_text(json.dumps({"style": "classic"}))
    assert cfg_mod.load_config(p).style == "classic"
    assert json.loads(p.read_text()) == {"style": "classic"}


@pytest.mark.parametrize("saved_mode", [None, True, False])
def test_mode_line_upgrade_hides_once_and_preserves_other_choices(
        tmp_path, monkeypatch, saved_mode):
    p = tmp_path / "live.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", p)
    raw = {"ui_version": 1, "style": "classic", "density": "cozy"}
    if saved_mode is not None:
        raw["show_mode"] = saved_mode
    p.write_text(json.dumps(raw))
    from claude_statusbar import render_thin
    meta = render_thin._SESSIONS_DIR / "abc" / "rendered.meta.json"
    meta.parent.mkdir(parents=True)
    meta.write_text("{}")

    cfg = cfg_mod.load_config()
    assert cfg.show_mode is False
    assert (cfg.style, cfg.density) == ("classic", "cozy")
    assert json.loads(p.read_text()) == {
        "ui_version": cfg_mod.UI_VERSION, "style": "classic", "density": "cozy"}
    assert not meta.exists()

    cfg_mod.set_value("show_mode", "true")
    assert cfg_mod.load_config().show_mode is True
    cfg_mod.set_value("density", "compact")
    assert cfg_mod.load_config().show_mode is True


def test_mode_line_missing_key_follows_new_default(tmp_path):
    p = tmp_path / "config.json"
    p.write_text('{}')
    assert cfg_mod.load_config(p).show_mode is False


def test_load_tolerates_non_numeric_int_fields(tmp_path: Path):
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({
        "style": "classic",
        "looks_seen": "abc",
        "auto_compact_width": float("inf"),
        "cache_ttl_seconds": "x",
    }), encoding="utf-8")
    cfg = cfg_mod.load_config(p)
    # bad fields fall back, good fields survive
    assert cfg.style == "classic"
    assert cfg.looks_seen == 0
    assert cfg.auto_compact_width == cfg_mod.DEFAULT_AUTO_COMPACT_WIDTH
    assert cfg.cache_ttl_seconds == cfg_mod.DEFAULT_CACHE_TTL_SECONDS


def test_set_value_repairs_non_numeric_int_field(tmp_path: Path):
    # `cs config set` must be able to repair the file, not crash on it.
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({"looks_seen": "abc"}), encoding="utf-8")
    cfg = cfg_mod.set_value("style", "classic", p)
    assert cfg.style == "classic"
    loaded = cfg_mod.load_config(p)
    assert loaded.style == "classic"
