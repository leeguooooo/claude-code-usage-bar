<div align="center">

# Claude Status Bar

**Track your 5-hour and 7-day limits, reset times and context window inside Claude Code.**

[![PyPI](https://img.shields.io/pypi/v/claude-statusbar.svg?color=2b7)](https://pypi.org/project/claude-statusbar/)
[![Downloads](https://static.pepy.tech/badge/claude-statusbar/month)](https://pepy.tech/project/claude-statusbar)
[![Python](https://img.shields.io/pypi/pyversions/claude-statusbar.svg)](https://pypi.org/project/claude-statusbar/)
[![CI](https://github.com/leeguooooo/claude-code-usage-bar/actions/workflows/ci.yml/badge.svg)](https://github.com/leeguooooo/claude-code-usage-bar/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/leeguooooo/claude-code-usage-bar?style=social)](https://github.com/leeguooooo/claude-code-usage-bar/stargazers)

**English** · [简体中文](README.zh-CN.md) · [Install](#install) · [Customize](#customize) · [Docs](#documentation) · [Troubleshooting](docs/troubleshooting.md)

![Aurora — the default look](https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/main/docs/images/look-aurora.png)

</div>

> Using **Codex CLI**? Try the sibling project **[Codex Statebar](https://github.com/leeguooooo/codex-statebar)** — the same status bar, built for Codex.

### Reading the two lines

| Line | Segments |
|---|---|
| **Usage** | 5h / 7d rate-limit bars, reset countdowns, end-of-window projections (`→NN%`), model & context window, prompt-cache countdown, optional session cost or relay balance |
| **Project** | git worktree marker (`name (🌳3)`), project name, branch, session `+/−` lines, duration, version |

- **Official numbers** — the same 5h / 7d limits Claude Code enforces, not a local guess.
- **Prompt-cache countdown** — `❄ 4m23s` tells you when the next turn pays full price.
- **Fast** — native cache reader plus a background daemon; well under 1% CPU at one refresh per second.
- **Opt-in extras** — cost, relay balance, git ahead/behind, activity, IP checks, [IELTS writing-coach](https://github.com/leeguooooo/prompt-language-coach) progress.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/main/install.sh | bash
```

A prebuilt binary for macOS Apple Silicon and Linux x86_64 — no Python needed. Other platforms fall back to pip.

**Windows** (PowerShell, no admin):

```powershell
irm https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/main/install.ps1 | iex
```

**pip / uv:**

```bash
pip install claude-statusbar     # or: uv tool install / pipx install
cs --setup                       # wires the statusLine hook + installs the skill
```

Restart Claude Code and the bar appears. `cs` upgrades itself every 6 hours; if you're stuck on
an old version, run `cs upgrade` or re-run the one-liner
([why](docs/troubleshooting.md#stuck-on-an-old-version)). More paths in the **[install guide](docs/install.md)**.

During the [2026 holiday offer](https://support.claude.com/en/articles/19096155-holiday-2026-usage-promotion), the official quota display shows a countdown such as `🎁 2× usage · 6d 22h left`. It follows the UI language and switches to hours and minutes in the final 24 hours. This is a schedule, not an eligibility check. Usage percentages come directly from Claude. Automatic update checks refresh the [schedule](src/claude_statusbar/promotions.json) from GitHub daily. Offline, the bar uses the last valid download or the bundled schedule.

## Customize

Three looks — aurora with block bars (default), aurora with a thin line, and classic:

![aurora, block bars (default)](https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/main/docs/images/look-aurora.png)
![aurora, thin line](https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/main/docs/images/look-thin.png)
![classic](https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/main/docs/images/look-classic.png)

`cs theme` picks one with a live preview:

![cs theme — pick a look with a live preview](https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/main/docs/images/picker.gif)

```bash
cs theme                         # pick one with a live preview (↑/↓, Enter)
cs config set bar_glyph thin     # thin ━ line instead of ■ blocks (default)
cs config set style classic      # the original battery-bar look
cs config set narrow_layout drop  # keep one line in narrow panes (default: stack)
cs preview                       # all three looks, with your real numbers
cs config show                   # every key, and which ones you changed
```

## Documentation

| Guide | What's inside |
|-------|---------------|
| [Install](docs/install.md) | Binary, PyPI, skill-only, plugin, Codex bridge |
| [What it shows](docs/segments.md) | Every segment, icon and color threshold |
| [Looks](docs/styles-and-themes.md) | The three looks, slash commands |
| [Configuration](docs/configuration.md) | All keys, env vars, JSON output |
| [Fast mode (daemon)](docs/daemon.md) | Daemon, auto-start, refresh and caching |
| [No-quota mode](docs/no-quota-mode.md) | Relay / Bedrock / Vertex layout and balance |
| [Cache countdown](docs/cache-countdown.md) | How `❄ 4m23s` is computed |
| [Troubleshooting](docs/troubleshooting.md) | `cs doctor`, IP checks, upgrading |

Want charts and weekly cost breakdowns instead of one line? Run
[ccusage](https://github.com/ryoppippi/ccusage) or
[Claude Code Usage Monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor) in a
side pane — they coexist with `cs`.

**[ccx](https://github.com/aaronwong1999/ccx)** — keeps a Claude Code session and a Codex thread
linked on macOS. With the bar installed, ccx's menu bar app warns you when Claude's 5-hour
window passes 90% or its weekly quota is exhausted, and offers to continue the newest session in Codex in one click (no
config; ccx reads `rate_limits` from `~/.cache/claude-statusbar/last_stdin.json` while it's fresh).

## Contributing

PRs welcome — see **[CONTRIBUTING.md](CONTRIBUTING.md)** (setup, tests, architecture, release flow)
and **[SECURITY.md](SECURITY.md)**. Changes per version: **[CHANGELOG.md](CHANGELOG.md)**.

## Acknowledgments

- [@marcwimmer](https://github.com/marcwimmer) — original `show_cache_age` widget ([#9](https://github.com/leeguooooo/claude-code-usage-bar/pull/9))
- [claude-monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor) — token-usage analysis library used as the optional fast-path data source

<a href="https://github.com/leeguooooo/claude-code-usage-bar/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=leeguooooo/claude-code-usage-bar" alt="Contributors" />
</a>

---

<div align="center">
<sub>MIT © <a href="https://github.com/leeguooooo">leeguooooo</a> · Built for people who live in Claude Code.</sub>
</div>

## Author

Built by **郭立 (Guo Li / leeguoo)** — [leeguoo.com](https://leeguoo.com/about) · [GitHub](https://github.com/leeguooooo) · [X](https://x.com/leeguooooo) · more tools in the [*-use family](https://github.com/leeguooooo/plugins).
