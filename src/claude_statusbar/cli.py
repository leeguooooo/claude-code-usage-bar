#!/usr/bin/env python3
"""CLI entry point for claude-statusbar.

Heavy imports (.core, .styles, .themes) are deferred into the branches
that actually need them, so `cs config show` and the other lightweight
subcommands don't pay the ~13ms render-path import tax.
"""
from __future__ import annotations

import sys
import os
import argparse


VERSION_FLAGS = ("--version", "-V", "-v", "-version")
SUBCOMMANDS = (
    "config",
    "theme",
    "themes",
    "look",
    "looks",
    "styles",
    "preview",
    "install-commands",
    "install-skill",
    "doctor",
    "daemon",
    "upgrade",
    "hud",
)


def _run_config_subcommand(rest):
    """Handle `cs config <action> [args...]`. Returns exit code."""
    from . import config as cfg_mod

    if not rest:
        rest = ["show"]
    action, args = rest[0], rest[1:]

    if action == "show":
        cfg = cfg_mod.load_config()
        # Which keys the file actually carries. A value you chose and a value
        # that merely follows the default look identical otherwise — and that
        # ambiguity is exactly what hid a stale `show_project_branch = False`
        # for months after the default flipped.
        chosen = cfg_mod.explicit_keys()

        def line(key, rendered=None):
            value = rendered if rendered is not None else getattr(cfg, key)
            # Placeholders like "(theme default)" already say it; a second
            # "(default)" next to them just reads as noise.
            placeholder = str(value).startswith("(")
            mark = "" if key in chosen or placeholder else "   (default)"
            print(f"{key:<20}= {value}{mark}")

        line("style"); line("theme"); line("density"); line("bar_glyph")
        line("narrow_layout")
        for key in ("show_weekly", "show_language", "show_cost", "show_balance",
                    "balance_bar", "show_cache_age", "show_project_branch",
                    "show_ocs", "show_shikigami", "show_ahead_behind", "show_todos",
                    "show_tools", "show_tool_rollup", "show_agents",
                    "show_duration", "show_lines", "show_version", "show_mode",
                    "mode_gradient", "bar_shimmer", "show_forecast",
                    "show_projection", "cache_ttl_seconds",
                    "warning_threshold", "critical_threshold"):
            line(key)
        for key in ("color_ok", "color_warn", "color_hot", "color_worktree"):
            line(key, getattr(cfg, key) or "(theme default)")
        line("worktree_glyph")
        line("auto_upgrade")
        print(f"\nfile: {cfg_mod.CONFIG_PATH}")
        print("      only keys you changed are stored; the rest follow the "
              "code default and move with it.")
        print("      `cs config unset <key>` returns a key to the default.")
        return 0

    if action == "set":
        if len(args) != 2:
            print("usage: cs config set <key> <value>", file=sys.stderr)
            return 2
        key, value = args
        try:
            new_cfg = cfg_mod.set_value(key, value)
        except (KeyError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(f"{key} = {getattr(new_cfg, key)}")
        return 0

    if action == "get":
        if len(args) != 1:
            print("usage: cs config get <key>", file=sys.stderr)
            return 2
        try:
            print(cfg_mod.get_value(args[0]))
        except KeyError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        return 0

    if action == "unset":
        if len(args) != 1:
            print("usage: cs config unset <key>", file=sys.stderr)
            return 2
        try:
            new_cfg = cfg_mod.unset_value(args[0])
        except (KeyError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(f"{args[0]} = {getattr(new_cfg, args[0])}  (now following the default)")
        return 0

    if action == "reset":
        # Delete the config file → load_config() falls back to defaults.
        # Idempotent: missing file is success.
        try:
            cfg_mod.CONFIG_PATH.unlink()
            print(f"removed {cfg_mod.CONFIG_PATH}")
        except FileNotFoundError:
            print(f"already at defaults (no {cfg_mod.CONFIG_PATH})")
        except OSError as e:
            print(f"error: could not remove {cfg_mod.CONFIG_PATH}: {e}",
                  file=sys.stderr)
            return 2
        return 0

    print(f"unknown config action: {action} (try: show / set / get / unset / reset)",
          file=sys.stderr)
    return 2


def _run_styles_subcommand():
    from .styles import list_styles
    descriptions = {
        "aurora":   "默认 — 绿→黄→红渐变条；bar_glyph block(■) / thin(━)",
        "classic":  "原始样式（带 [bar] 与 | 分隔）",
    }
    print("Available styles:")
    for name in list_styles():
        print(f"  {name:<10}  {descriptions.get(name, '')}")
    return 0


def _run_daemon_subcommand(rest):
    """Handle `cs daemon <action> [args]`. Returns exit code."""
    if not rest:
        rest = ["status"]
    action = rest[0]
    extra = rest[1:]
    from . import daemon as _d

    if action == "status":
        return _d.cmd_status()
    if action == "stop":
        return _d.cmd_stop()
    if action == "start":
        # `cs daemon start --foreground` for debugging; default detaches.
        foreground = "--foreground" in extra
        interval = _d.DEFAULT_RENDER_INTERVAL
        for i, a in enumerate(extra):
            if a == "--render-interval" and i + 1 < len(extra):
                try:
                    interval = float(extra[i + 1])
                except ValueError:
                    print(f"invalid --render-interval: {extra[i + 1]!r}", file=sys.stderr)
                    return 2
        return _d.cmd_start(detach=not foreground, render_interval=interval)
    if action == "_run":
        # Internal: child process invocation from cmd_start(detach=True).
        # Not part of the public CLI; the leading underscore signals that.
        interval = _d.DEFAULT_RENDER_INTERVAL
        for i, a in enumerate(extra):
            if a == "--render-interval" and i + 1 < len(extra):
                try:
                    interval = float(extra[i + 1])
                except ValueError:
                    pass
        return _d.run_forever(render_interval=interval)
    if action in ("install", "uninstall", "service"):
        from . import service as _svc
        if action == "install":
            ok, msg = _svc.install()
        elif action == "uninstall":
            ok, msg = _svc.uninstall()
        else:  # service → status
            ok, msg = _svc.status()
        marker = "✓" if ok else "!"
        print(f"{marker} {msg}")
        return 0 if ok else 1
    print(
        f"unknown daemon action: {action!r} "
        "(usage: cs daemon [start|stop|status|install|uninstall|service])",
        file=sys.stderr,
    )
    return 2


def _run_upgrade_subcommand():
    """Handle `cs upgrade`. Returns exit code."""
    from .updater import upgrade_current_install
    ok, message = upgrade_current_install()
    print(message)
    if ok and sys.stdin.isatty() and sys.stdout.isatty():
        _offer_new_looks()
    return 0 if ok else 1


def _offer_new_looks():
    """After an interactive upgrade, open the look picker in the *new* build if
    it ships looks this user hasn't chosen from yet (`cs theme --if-new`).
    This process is still the old code, so it can't know — the new one can."""
    import shutil
    import subprocess
    exe = shutil.which("claude-statusbar") or shutil.which("cs")
    if not exe:
        return
    try:
        subprocess.run([exe, "theme", "--if-new"], check=False)
    except (OSError, KeyboardInterrupt):
        pass


HUD_LABEL = "com.leeguoo.claude-statusbar-hud"


def _hud_plist_path():
    from pathlib import Path
    return Path.home() / "Library/LaunchAgents" / f"{HUD_LABEL}.plist"


def _hud_program_args():
    # launchd's plist must point at an executable that can actually import the
    # HUD (pyobjc). Two cases:
    #  - standalone binary: it *is* the cs executable and on macOS bundles the
    #    HUD, so sys.executable is exactly what we want.
    #  - pip/venv install: prefer *this* interpreter (whoever ran `hud install`
    #    has pyobjc), not which("cs") — a pyobjc-less binary could sit ahead of
    #    it on PATH and get picked wrongly.
    if getattr(sys, "frozen", False):
        return [sys.executable, "hud", "start"]
    return [sys.executable, "-m", "claude_statusbar.cli", "hud", "start"]


def _hud_install():
    from pathlib import Path
    import subprocess
    plist = _hud_plist_path()
    plist.parent.mkdir(parents=True, exist_ok=True)
    log = str(Path.home() / ".claude" / "claude-statusbar-hud.log")
    args = "".join(f"    <string>{a}</string>\n" for a in _hud_program_args())
    plist.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n<dict>\n'
        f'  <key>Label</key><string>{HUD_LABEL}</string>\n'
        f'  <key>ProgramArguments</key>\n  <array>\n{args}  </array>\n'
        '  <key>RunAtLoad</key><true/>\n  <key>KeepAlive</key><true/>\n'
        f'  <key>StandardErrorPath</key><string>{log}</string>\n'
        f'  <key>StandardOutPath</key><string>{log}</string>\n'
        '</dict>\n</plist>\n',
        encoding="utf-8",
    )
    subprocess.run(["launchctl", "unload", str(plist)], capture_output=True)
    r = subprocess.run(["launchctl", "load", str(plist)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"launchctl load failed: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"HUD service installed — starts on login, restarts on crash\n  plist: {plist}")
    return 0


def _hud_uninstall():
    import subprocess
    plist = _hud_plist_path()
    subprocess.run(["launchctl", "unload", str(plist)], capture_output=True)
    if plist.exists():
        plist.unlink()
    subprocess.run(["pkill", "-f", "claude_statusbar.cli hud"], capture_output=True)
    print("HUD service uninstalled")
    return 0


def _hud_stop():
    import subprocess
    subprocess.run(["launchctl", "stop", HUD_LABEL], capture_output=True)
    subprocess.run(["pkill", "-f", "claude_statusbar.cli hud"], capture_output=True)
    print("HUD stopped (launchd will restart it if installed — use `cs hud uninstall` to remove for good)")
    return 0


def _run_hud_subcommand(rest):
    """`cs hud [start|install|uninstall|stop]` — floating desktop HUD (macOS)."""
    if sys.platform != "darwin":
        print("cs hud is macOS-only", file=sys.stderr)
        return 2
    action = rest[0] if rest else "start"
    if action == "install":
        return _hud_install()
    if action == "uninstall":
        return _hud_uninstall()
    if action == "stop":
        return _hud_stop()
    if action == "check":
        # Non-GUI import check: verifies pyobjc + the HUD modules are present
        # (used by CI to smoke-test that the binary bundled the HUD).
        try:
            import objc, AppKit, Quartz, Foundation  # noqa: F401
            from . import hud  # noqa: F401
        except Exception as e:
            print(f"HUD import failed: {e}", file=sys.stderr)
            return 1
        print("HUD OK (pyobjc bundled)")
        return 0
    if action in ("start", "run"):
        try:
            from . import hud
        except ImportError as e:
            print(
                f"missing GUI dependency (pyobjc): {e}\n"
                "install: pip install 'claude-statusbar[hud]'\n"
                "or:      pip install pyobjc-framework-Cocoa pyobjc-framework-Quartz",
                file=sys.stderr,
            )
            return 1
        hud.run(rest[1:])
        return 0
    print(f"unknown hud action: {action} (expected start/install/uninstall/stop)", file=sys.stderr)
    return 2


def main():
    """Main CLI entry point"""
    # On Windows a piped stdio stream uses the ANSI code page (cp1252), which
    # can't encode the bar's glyphs. Claude Code sends and reads UTF-8.
    if sys.platform == "win32":
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass
    # Render fast-path: `cs render` is what Claude Code calls 60×/min when
    # the user has switched to daemon mode (`cs setup --fast`). It must
    # avoid heavy imports — argparse + the rest of the CLI only loads on
    # the inline-fallback path, deep inside render_thin.
    if len(sys.argv) >= 2 and sys.argv[1] == "render":
        from .render_thin import render
        return render()

    # Subcommands hijack argv before argparse so they coexist with flags.
    if len(sys.argv) >= 2 and sys.argv[1] in SUBCOMMANDS:
        sub = sys.argv[1]
        rest = sys.argv[2:]
        if sub == "hud":
            return _run_hud_subcommand(rest)
        if sub == "daemon":
            return _run_daemon_subcommand(rest)
        if sub == "upgrade":
            return _run_upgrade_subcommand()
        if sub == "config":
            return _run_config_subcommand(rest)
        if sub in ("theme", "themes", "look", "looks"):
            # Interactive picker over the three looks, with live previews.
            from .picker import run as run_picker
            return run_picker(no_color="--no-color" in rest,
                              only_if_new="--if-new" in rest)
        if sub == "styles":
            return _run_styles_subcommand()
        if sub == "preview":
            from .preview import run as run_preview
            # Disable color when stdout is redirected to a file/pipe so
            # `cs preview > out.txt` produces clean text instead of an ANSI
            # blob. NO_COLOR (any value) and --no-color also disable.
            no_color = (
                "--no-color" in rest
                or "NO_COLOR" in os.environ
                or not sys.stdout.isatty()
            )
            # Optional --theme NAME / --style NAME filter: render only the
            # requested combo instead of all 21. Accepts both `--theme nord`
            # and `--theme=nord`; rejects `--theme` with no value (silent
            # fall-through would render all 21, surprising the user).
            theme_filter = None
            style_filter = None
            i = 0
            while i < len(rest):
                tok = rest[i]
                for flag, setter in (("--theme", "theme"), ("--style", "style")):
                    if tok == flag:
                        if i + 1 >= len(rest) or rest[i + 1].startswith("--"):
                            print(f"{flag} requires a value", file=sys.stderr)
                            return 2
                        if setter == "theme":
                            theme_filter = rest[i + 1]
                        else:
                            style_filter = rest[i + 1]
                        i += 2
                        break
                    if tok.startswith(flag + "="):
                        val = tok[len(flag) + 1:]
                        if not val:
                            print(f"{flag}= requires a value", file=sys.stderr)
                            return 2
                        if setter == "theme":
                            theme_filter = val
                        else:
                            style_filter = val
                        i += 1
                        break
                else:
                    i += 1
            return run_preview(
                use_color=not no_color,
                theme_filter=theme_filter,
                style_filter=style_filter,
            )
        if sub == "doctor":
            from .doctor import run as run_doctor
            return run_doctor()
        if sub == "install-commands":
            from .setup import install_commands, install_skills, COMMANDS_DIR, SKILLS_DIR
            force = "--force" in rest
            n, skipped, failed = install_commands(force=force)
            print(f"Installed {n} slash command(s) to {COMMANDS_DIR}")
            if skipped:
                print("Kept (differs from the shipped version, provenance unknown):")
                for s in skipped:
                    print(f"  {s}")
                print("Use `cs install-commands --force` to overwrite.")
            if failed:
                print("Could not install:")
                for s in failed:
                    print(f"  {s}")
            s_n, s_skipped, s_failed = install_skills(force=force)
            if s_n:
                print(f"Installed {s_n} skill(s) to {SKILLS_DIR}")
            if s_skipped:
                print("Kept (differs from the shipped version, provenance unknown):")
                for s in s_skipped:
                    print(f"  {s}")
            if s_failed:
                print("Could not install skill:")
                for s in s_failed:
                    print(f"  {s}")
            print("Try /statusbar in Claude Code, or just say `switch to the thin bars`.")
            return 0
        if sub == "install-skill":
            from .setup import install_skills, SKILLS_DIR
            force = "--force" in rest
            n, skipped, failed = install_skills(force=force)
            print(f"Installed {n} skill(s) to {SKILLS_DIR}")
            if skipped:
                print("Kept (differs from the shipped version, provenance unknown):")
                for s in skipped:
                    print(f"  {s}")
                print("Use `cs install-skill --force` to overwrite.")
            if failed:
                print("Could not install:")
                for s in failed:
                    print(f"  {s}")
            print("Try saying `switch to the thin bars` in Claude Code.")
            return 0

    parser = argparse.ArgumentParser(
        description="Claude Status Bar Monitor - Lightweight token usage monitor",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  cs                            # Show current status (uses configured style+theme)
  cs --style classic            # Override style for one render
  cs config show                # Show current config
  cs config set style classic   # Persist style (aurora | classic)
  cs config set bar_glyph thin  # Aurora bars: block (■) | thin (━)
  cs theme                      # Pick a look interactively (live preview)
  cs styles                     # List available styles
  cs preview                    # Render the three looks together
  cs install-commands           # Install /statusbar slash commands
  cs upgrade                    # Upgrade this cs installation
  cs --json-output              # Machine-readable JSON

Integration:
  tmux:     set -g status-right '#(claude-statusbar)'
  zsh:      RPROMPT='$(claude-statusbar)'
        """,
    )

    # `from . import __version__` triggers importlib.metadata, which pulls
    # email.message + zipfile + ~20ms of cumulative imports on every render.
    # Only register the action when the user actually asked for a version.
    if any(flag in sys.argv[1:] for flag in VERSION_FLAGS):
        from . import __version__ as _ver
        # Derive the program name from argv[0] ourselves rather than argparse's
        # %(prog)s: Python 3.14's argparse rewrites prog to "python3.x -m module"
        # (via sys.orig_argv) when launched with -m, which ignores argv[0]. Using
        # basename(argv[0]) keeps the real exe name (cs / cstatus / claude-statusbar)
        # on every Python version.
        prog = os.path.basename(sys.argv[0]) or "cs"
        parser.add_argument(
            *VERSION_FLAGS, action="version", version=f"{prog} {_ver}"
        )

    parser.add_argument(
        "--setup",
        action="store_true",
        help="Configure ~/.claude/settings.json to show the status bar in Claude Code",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help=argparse.SUPPRESS,  # daemon mode is the default since 3.6.0
    )
    parser.add_argument(
        "--inline",
        action="store_true",
        help=(
            "When used with --setup, opt out of daemon mode and use the "
            "legacy inline path (no background daemon). Higher per-tick CPU."
        ),
    )
    parser.add_argument(
        "--project",
        type=str,
        nargs="?",
        const=".",
        default=None,
        metavar="PATH",
        help=(
            "When used with --setup, write a project-level "
            ".claude/settings.json (in PATH, or the current directory if "
            "no path is given) that overrides the global statusLine. Use "
            "this when another tool keeps reclaiming the user-level slot."
        ),
    )
    parser.add_argument(
        "--install-deps",
        action="store_true",
        help="Install claude-monitor dependency for full functionality",
    )
    parser.add_argument(
        "--json-output",
        action="store_true",
        help="Emit machine-readable JSON instead of colored status line",
    )
    parser.add_argument(
        "--reset-hour",
        type=int,
        help="Reset hour (0-23) if your quota resets at a fixed local time",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color codes in output",
    )
    parser.add_argument(
        "--detail",
        action="store_true",
        help="Show detailed breakdown of usage data and limits",
    )
    parser.add_argument(
        "--plan",
        type=str,
        help=(
            "(Deprecated) Kept for compatibility with older scripts. "
            "Plan tier is now derived from official rate-limit headers."
        ),
    )
    parser.add_argument(
        "--no-auto-update",
        action="store_true",
        help="Disable automatic update checks (or set CLAUDE_STATUSBAR_NO_UPDATE=1)",
    )
    parser.add_argument(
        "--warning-threshold",
        type=float,
        help="Usage percentage that switches from green to yellow (default: 30)",
    )
    parser.add_argument(
        "--critical-threshold",
        type=float,
        help="Usage percentage that switches from yellow to red (default: 70)",
    )
    # Defer the imports for choices generation so subcommands that don't
    # touch argparse (config / themes / styles / preview) skip them entirely.
    from .styles import list_styles as _list_styles
    from .themes import list_themes as _list_themes
    parser.add_argument(
        "--style",
        type=str,
        choices=_list_styles(),
        help="Override status-line style for this run (persist with `cs config set style`)",
    )
    parser.add_argument(
        "--theme",
        type=str,
        choices=[t.name for t in _list_themes()],
        help="Override color theme for this run (persist with `cs config set theme`)",
    )

    args = parser.parse_args()

    # --project only makes sense with --setup; rejecting up-front prevents
    # the silent no-op of `cs --project foo` (which would otherwise render
    # the bar and discard the flag).
    if args.project is not None and not args.setup:
        parser.error("--project requires --setup")

    if sys.version_info < (3, 9):
        print(
            "claude-statusbar requires Python 3.9+; please upgrade your interpreter.",
            file=sys.stderr,
        )
        return 1

    def env_bool(name: str) -> bool:
        val = os.environ.get(name)
        return val is not None and val.lower() in ("1", "true", "yes", "y", "on")

    def env_float(name: str) -> float | None:
        val = os.environ.get(name)
        if val is None or val == "":
            return None
        try:
            return float(val)
        except ValueError:
            print(
                f"Ignoring invalid {name} (must be a number between 0 and 100).",
                file=sys.stderr,
            )
            return None

    # NO_COLOR follows the no-color.org convention: ANY value (including
    # empty string) disables color. So we check presence, not truthiness.
    no_color_env = "NO_COLOR" in os.environ

    json_output = args.json_output or env_bool("CLAUDE_STATUSBAR_JSON")
    reset_hour = args.reset_hour
    if reset_hour is None:
        env_reset = os.environ.get("CLAUDE_RESET_HOUR")
        if env_reset:
            try:
                reset_hour = int(env_reset)
            except ValueError:
                print(
                    "Ignoring invalid CLAUDE_RESET_HOUR (must be integer 0-23).",
                    file=sys.stderr,
                )
                reset_hour = None
    if reset_hour is not None and not (0 <= reset_hour <= 23):
        print("Reset hour must be between 0 and 23.", file=sys.stderr)
        return 1

    if args.setup:
        from .setup import run_setup
        # Daemon (fast) mode is the default since 3.6.0; --inline opts out.
        # Keep the legacy --fast flag accepted (no-op) so existing scripts work.
        fast = not args.inline
        if args.project is not None:
            from pathlib import Path
            from .setup import ensure_project_statusline_configured
            ok, msg = ensure_project_statusline_configured(
                Path(args.project), fast=fast
            )
            done = ok or "already configured" in msg
            print(f"{'✓' if done else '!'} {msg}")
            if ok:
                print("  Restart Claude Code in this directory for the override to take effect.")
            return 0 if done else 1
        return run_setup(verbose=True, fast=fast)

    if args.install_deps:
        print("Installing claude-monitor for full functionality...")
        print("Run one of these commands:")
        print("  uv tool install claude-monitor    # Recommended")
        print("  pip install claude-monitor")
        print("  pipx install claude-monitor")
        return 0

    # `--plan` was removed in 1.4.0 but kept as a no-op so old scripts don't
    # explode with "unrecognized argument". Nothing reads its value.
    _ = args.plan

    if args.no_auto_update:
        os.environ['CLAUDE_STATUSBAR_NO_UPDATE'] = '1'

    # Run the status bar
    use_color = not (args.no_color or no_color_env)
    # Resolve CLI flag > env, leaving None when neither is set so core.main()
    # falls through to the persisted config value (CLI > env > config > default).
    # Passing a normalized 30/70 here would shadow `cs config set`.
    warning_threshold = (
        args.warning_threshold
        if args.warning_threshold is not None
        else env_float("CLAUDE_STATUSBAR_WARNING_THRESHOLD")
    )
    critical_threshold = (
        args.critical_threshold
        if args.critical_threshold is not None
        else env_float("CLAUDE_STATUSBAR_CRITICAL_THRESHOLD")
    )
    if warning_threshold is not None or critical_threshold is not None:
        # Validate only when the user actually supplied a flag/env, so a bad
        # explicit value still errors loudly instead of silently resetting.
        from .progress import normalize_thresholds
        try:
            normalize_thresholds(warning_threshold, critical_threshold)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    try:
        # Pull in the heavy render path only now (after we've definitely
        # decided to render — subcommands have already returned by here).
        from .core import main as statusbar_main
        statusbar_main(
            json_output=json_output,
            reset_hour=reset_hour,
            use_color=use_color,
            detail=args.detail,
            warning_threshold=warning_threshold,
            critical_threshold=critical_threshold,
            style_override=args.style,
            theme_override=args.theme,
        )
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
