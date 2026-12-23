# Repository Guidelines

## Project Structure & Module Organization
- Core code lives in `src/claude_statusbar`: `core.py` handles usage calculation and model lookup, `cli.py` provides the entrypoint (`claude-statusbar`, `cstatus`, `cs`), and `updater.py` manages self-upgrades.
- Packaging metadata is in `pyproject.toml`; built artifacts land in `dist/` (keep generated wheels/sdists out of commits unless releasing).
- Installer helpers: `install.sh` and `web-install.sh` for one-line setup, `uninstall.sh` for cleanup, and `publish.sh` for PyPI uploads. Demo and promotional assets sit in `demo/`, `img.png`, and `promotion/`.

## Build, Test, and Development Commands
- Install for development (editable): `python -m pip install -e .`
- Run locally: `claude-statusbar` (or `python -m claude_statusbar.cli --version` to verify wiring).
- Build distribution: `python -m build` (requires `build`/`wheel`).
- Release: bump the version in `pyproject.toml` (plus both `.claude-plugin`
  manifests) and add the CHANGELOG section — merging that to `main` triggers
  `.github/workflows/release.yml`, which stages binary build artifacts and
  uploads to PyPI, then verifies binary checksums before publishing the release.
  A retry fills missing artifacts from the original tag; existing platform
  bundles stay intact. `./publish.sh` is the manual fallback (expects
  `PYPI_API_TOKEN` or `~/.pypirc`; offers TestPyPI first).
- Install optional dependency for richer data: `python -m claude_statusbar.cli --install-deps` then follow prompts for `claude-monitor`.

## Coding Style & Naming Conventions
- Python 3.9+; follow PEP 8 with 4-space indentation and short, imperative helper names (`get_current_model`, `try_original_analysis`).
- Keep dependencies minimal (stdlib only by default); guard optional imports and subprocess calls.
- Prefer pure functions with clear return types; add `typing` hints where missing and keep logging quiet (current default ERROR).

## Keeping the bar good-looking
Features pile up; the bar must not. Before adding or changing anything visible:
- **Three rows at most in normal use**: quota, project, collaboration (ocs + shikigami). A new part joins one of them, or replaces something; it doesn't add a row. Opt-in rows (`show_mode`, activity) and risk warnings are the exceptions. Wrapping in a narrow pane is fine.
- **Nothing to say, nothing shown**: no zeros, idle or offline states, or values that never change. If it needs no attention and nobody would act on it, leave it out.
- **Exception: the ocs id stays.** It never changes, but it is the address used to `ocs dm` the session. Hiding it in 3.56.0 was a mistake.
- **Color belongs to row 1.** Lower rows are grey text; only small dots carry color, and amber / red mean "you need to act".
- **Keep the ⏰ before reset countdowns**, in every look. A grey `↻` was tried in 3.56.0 and looked worse.
- **Look before merging**: compare before/after renders at a wide and a narrow width. If it doesn't look better or earn its space, don't ship it.

## Testing Guidelines
- Run `PYTHONPATH=src python -m pytest tests/ -q` for the automated suite. Add regression cases around parsing, account isolation and cross-process cache updates when changing logic.
- Run `ruff check .` and `actionlint .github/workflows/*.yml`; both are blocking CI checks.
- Use synthetic credentials and isolated homes in tests and benchmarks. Benchmark official-quota and no-quota sessions separately.
- For manual checks: place sample Claude JSONL data under `~/.claude/projects/`, run `claude-statusbar`, and confirm token/cost figures and reset timer behave as expected across empty/malformed files.
- If introducing flags, verify CLI help stays readable: `python -m claude_statusbar.cli --help`.

## Commit & Pull Request Guidelines
- Match existing history: concise lowercase prefixes (`fix: ...`, `feat: ...`, `chore: ...`) with imperative summaries.
- PRs should describe behavior changes, note data sources used (`claude-monitor` vs direct file scan), and include sample output before/after when altering the status line.
- Keep diffs small and focused; avoid committing generated `dist/` or `build/` outputs unless intentionally releasing.

## Security & Configuration Tips
- The tool reads from user-local Claude data under `~/.claude/`; avoid logging or committing any captured traces.
- Publishing requires secrets (`PYPI_API_TOKEN`); export them locally and never bake into scripts. Use TestPyPI when unsure about release artifacts.

## macOS signing
- Public macOS releases from 3.46.0 require a Developer ID signed, notarized and
  stapled DMG plus its checksum, alongside the compatibility tar archive.
- `scripts/sign_macos.py` signs nested binaries before framework seals, validates
  the signer, notarizes and staples the DMG, then generates both archive checksums.
- CI reuses the existing Apple signing configuration in encrypted repository
  Secrets. `scripts/macos_ci_keychain.sh` creates a disposable signing keychain;
  the workflow must run its cleanup step with `always()`.
- Never export credentials into source, logs or artifacts. Shared configuration
  transfers must be encrypted for the target repository public key.
- `CS_SKIP_SETUP=1` permits isolated installer acceptance without touching live
  daemon/HUD services. Public installation keeps setup enabled.
