"""Status-line layout renderers (style = layout, theme = palette).

Each renderer takes the same set of fields as ``progress.format_status_line``
plus a Theme, and returns the final ANSI string.

Adding a new style:
    1. Define ``render_<name>(...) -> str``
    2. Register it in ``RENDERERS``.
"""

from typing import Optional

from ._display import clip_line, clip_lines, visible_width
from .themes import Theme, get_theme

RESET = "\033[0m"
BOLD  = "\033[1m"
ITAL  = "\033[3m"
FAINT = "\033[2m"   # dim/faint attribute — makes a grey recede even further

# Installed version, resolved once and cached. importlib.metadata is ~20ms and
# banned on the per-render import graph, but a lazy call here (only when the
# version segment is on) is fine: it's not an import-time edge, and the daemon
# pays it once per process. Empty string if it can't be determined.
_VERSION_CACHE = None
def _statusbar_version() -> str:
    global _VERSION_CACHE
    if _VERSION_CACHE is None:
        try:
            import importlib.metadata as _m
            _VERSION_CACHE = _m.version("claude-statusbar")
        except Exception:
            _VERSION_CACHE = ""
    return _VERSION_CACHE


def _version_gt(a: str, b: str) -> bool:
    """True if dotted version `a` is newer than `b`. Fail-safe (bad parts → 0)."""
    def parts(v):
        out = []
        for x in str(v).split("."):
            try:
                out.append(int(x))
            except ValueError:
                out.append(0)
        return out
    pa, pb = parts(a), parts(b)
    n = max(len(pa), len(pb))
    pa += [0] * (n - len(pa))
    pb += [0] * (n - len(pb))
    return pa > pb


def _update_hint(path=None) -> str:
    """The newer version string if the cached PyPI check says one is available
    (and the check is recent), else ''. Cheap file read — no network, no
    importlib on the hot path. Written by updater.get_latest_version."""
    try:
        import json as _json
        import time as _t
        from pathlib import Path as _Path
        p = _Path(path) if path is not None else (
            _Path.home() / ".cache" / "claude-statusbar" / "latest_version.json")
        data = _json.loads(p.read_text(encoding="utf-8"))
        latest = str(data.get("version", ""))
        checked_at = float(data.get("checked_at", 0))
        if not latest or _t.time() - checked_at > 7 * 86400:  # stale → no arrow
            return ""
        return latest if _version_gt(latest, _statusbar_version()) else ""
    except Exception:
        return ""

def _fg(rgb): return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"

# strip ANSI when use_color is False
import re as _re
_ANSI_RE = _re.compile(r"\033\[[0-9;]*m")
def _strip(s: str) -> str: return _ANSI_RE.sub("", s)


def _attr(obj, name: str, default=""):
    return getattr(obj, name, default)

# Density → padding string, shared by all renderers that support it.
DENSITY_PAD = {"compact": "", "regular": " ", "cozy": "  "}


def _severity_color(theme: Theme, pct: Optional[float],
                     warning: float, critical: float) -> tuple:
    if pct is None:
        return theme.mute
    if pct >= critical: return theme.s_hot
    if pct >= warning:  return theme.s_warn
    return theme.s_ok


def _cache_severity(theme: Theme, cache_text: str) -> tuple:
    """Map a countdown cache string to a severity color.

    "COLD"            → s_hot   (red, expired)
    "<1m" remaining   → s_warn  (yellow, ~1min left)
    otherwise         → s_ok    (green, comfortable)

    The "<1m" detection works because the countdown formatter only emits
    sub-minute remainders as bare "Ys" (no 'm', no 'h'). Anything with a
    minute or hour glyph is in the comfortable zone.
    """
    if cache_text == "COLD":
        return theme.s_hot
    # Comfortable: contains 'm' (minutes) or 'h' (hours).
    if "m" in cache_text or "h" in cache_text:
        return theme.s_ok
    return theme.s_warn


def _line_separator(fn, theme: Theme, density: str = "regular",
                    use_color: bool = True) -> str:
    """The separator `fn` puts between line-1 segments (classic's comes from
    progress.format_status_line)."""
    if fn is render_classic:
        return f"{_fg(theme.mute)} | {RESET}" if use_color else " | "
    pad = DENSITY_PAD.get(density, " ")
    sep = f"{pad}{_fg(theme.edge)}│{RESET}{pad}"
    return sep if use_color else _strip(sep)


def _quota_labels(fn, kw) -> list:
    """Labels of the quota segments that lead line 1, in render order."""
    if kw.get("no_quota"):
        return ["ctx"]
    if (kw.get("quota_stale") and kw.get("msgs_pct") is None
            and kw.get("weekly_pct") is None):
        return [""]  # the one `⟳ 5h/7d stale` notice
    labels = ["5h", "7d"]
    if fn is render_aurora and not kw.get("show_weekly", True):
        labels.remove("7d")
    if kw.get("hide_5h"):
        labels.remove("5h")
    return labels


def _shorter_models(model: str) -> tuple:
    """Drop the context denominator, then the entire context suffix."""
    match = _re.search(r"\s*\(([^()\n]*)/[^()\n]*\)$", model)
    if match is None:
        return ()
    head = model[:match.start()]
    return f"{head}({match.group(1)})", head


def _align_quotas(quota: list, max_width: int) -> list:
    """Align labels only within the spare space of each quota row."""
    width = max(visible_width(label) for label, _ in quota)
    return [" " * min(width - visible_width(label),
                      max(0, max_width - visible_width(segment))) + segment
            for label, segment in quota]


def _stack(segs: list, sep: str, labels: list, scoped: list,
           max_width: int) -> str:
    """Re-flow a too-wide line 1 instead of dropping segments (#73).

    The leading `labels` segments are quota bars; `scoped` adds
    the per-model ``(label, segment)`` bars. If all the bars fit on one row they
    stay there; otherwise each gets its own row, labels right-aligned so the
    bars line up. The other line-1 segments (model, cost, cache, ...) pack
    onto the rows after.

    Segments come from the renderer; separators inside their content are data.
    """
    quota = list(zip(labels, segs)) + list(scoped)
    rest = segs[len(labels):]
    row = sep.join(seg for _, seg in quota)
    if visible_width(row) <= max_width:
        lines, cur = [], row
    else:
        # Pack bars greedily (phones: every row counts); one bar per row
        # gets right-aligned labels so the bars line up.
        rows = []
        for item in quota:
            if rows and visible_width(sep.join(s for _, s in rows[-1] + [item])) <= max_width:
                rows[-1].append(item)
            else:
                rows.append([item])
        if all(len(r) == 1 for r in rows):
            lines = _align_quotas(quota, max_width)
        else:
            lines = [sep.join(s for _, s in r) for r in rows]
        # The rest may continue on the last bar row when it fits.
        cur = lines.pop()
    for seg in rest:
        if cur is None:
            cur = seg
        elif visible_width(cur + sep + seg) <= max_width:
            cur += sep + seg
        else:
            lines.append(cur)
            cur = seg
    if cur is not None:
        lines.append(cur)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Style: aurora — ■ (or thin ━) bars whose cells blend ok→warn→hot by position
# ---------------------------------------------------------------------------
_AURORA_TOKENS_RE = _re.compile(r"\s*\([^()\n]*\)$")
_AURORA_SECS_RE = _re.compile(r"(\d+)m\d+s$")


_AURORA_CTX_SIZE_RE = _re.compile(r"/\s*(\d+(?:\.\d+)?)([kMB])\)$")


def _aurora_ctx_size(model) -> str:
    """Window size from the `(118.0k/1.0M)` model suffix: `1M`, `200k`, or ""."""
    m = _AURORA_CTX_SIZE_RE.search(str(model))
    if not m:
        return ""
    num = m.group(1)
    if "." in num:
        num = num.rstrip("0").rstrip(".")
    return num + m.group(2)


def _aurora_cache_text(text: str) -> str:
    """Drop the seconds once they stop mattering: `1h00m00s` → `1h00m`,
    `59m12s` → `59m`. Under 10 minutes the seconds stay (`4m23s`)."""
    m = _AURORA_SECS_RE.search(text)
    if m and ("h" in text or int(m.group(1)) >= 10):
        return text[:m.end(1)] + "m"
    return text


def _aurora_bar(p, width: int, theme: Theme, cell: str) -> str:
    """Each cell's color is fixed by its position along the bar, so a fuller
    bar literally reaches further into the red end of the spectrum."""
    from .progress import _blend
    edge = _fg(theme.edge)
    if p is None:
        return f"{edge}{cell * width}{RESET}"
    clamped = max(0.0, min(float(p), 100.0))
    filled = int(clamped / 100 * width + 0.5)
    if p > 0 and filled == 0:
        filled = 1
    out = ""
    for i in range(width):
        if i < filled:
            t = i / (width - 1) if width > 1 else 0.0
            rgb = (_blend(theme.s_ok, theme.s_warn, t * 2) if t < 0.5
                   else _blend(theme.s_warn, theme.s_hot, (t - 0.5) * 2))
            out += f"{_fg(rgb)}{cell}"
        else:
            out += f"{edge}{cell}"
    return out + RESET


def _aurora_countdown(seconds: float) -> str:
    """Same `2d18h` / `3h54m` / `12m` shape as the 5h/7d reset text."""
    s = max(0, int(seconds))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    if d > 0:
        return f"{d}d{h:02d}h"
    if h > 0:
        return f"{h}h{s // 60:02d}m"
    return f"{s // 60}m"


def _aurora_model_matches(model, label: str) -> bool:
    """True when a per-model limit's label names the session's model family
    (`Fable` ↔ `Fable 5.2`)."""
    name = _AURORA_TOKENS_RE.sub("", str(model)).strip().lower()
    label = label.strip().lower()
    return bool(label) and (name == label or name.startswith(label + " "))


def _limits_in_use(limits, model):
    """Per-model limits worth a bar: used this week, or the session's own model.
    An untouched limit of some other model reads `0%` for days."""
    def shown(row):
        try:
            return (round(float(row["percent"])) > 0
                    or _aurora_model_matches(model, str(row["label"])))
        except (TypeError, KeyError, ValueError, OverflowError):
            return False
    return [row for row in limits if shown(row)] if isinstance(limits, list) else []


def _aurora_scoped_segment(theme: Theme, bar_glyph: str, reset_7d: str,
                           use_color: bool, model: str = "",
                           compact: bool = False):
    """Per-model weekly limit in aurora's own look: `Fable ■■■■■■■■ 59%`.

    The bar is shorter than the 12-cell 5h/7d bars so it reads as a sub-limit
    of the week. Its reset is printed only when it differs from the 7d reset
    already on the line — they normally share one.

    With `model` given, the limit that belongs to the session's own model is
    headed by the full model name in the model accent (`Fable 5.2 ■■■■ 59%`),
    so it doubles as the model segment instead of repeating the name."""
    from .progress import _blend
    cell = "━" if bar_glyph == "thin" else "■"
    mute, edge, ink = _fg(theme.mute), _fg(theme.edge), _fg(theme.ink)
    accent = _fg(_blend(theme.s_hot, theme.wt, 0.5))
    name = _AURORA_TOKENS_RE.sub("", str(model)).strip()

    def segment(label, pct, rgb, remaining):
        col = _fg(rgb) if rgb is not None else ink
        head = (f"{accent}{name}" if model and _aurora_model_matches(model, label)
                else f"{mute}{label}")
        out = (f"{head}{RESET} {_aurora_bar(pct, 4 if compact else 8, theme, cell)} "
               f"{col}{BOLD}{int(round(pct)):>2}%{RESET}")
        reset = _aurora_countdown(remaining)
        # Compact (phone) rows drop it when the 7d reset is on the line anyway.
        if reset != reset_7d and not (compact and reset_7d):
            out += f" {edge}⏰{mute}{reset}{RESET}"
        return out if use_color else _strip(out)
    return segment


def render_aurora(
    *, msgs_pct, weekly_pct, reset_5h, reset_7d, model,
    lang_body="", cost_text="", cache_age_text="", bypass=False,
    use_color=True, theme: Optional[Theme]=None,
    warning_threshold=30.0, critical_threshold=70.0,
    density: str = "regular",
    bar_glyph: str = "block",
    show_weekly: bool = True,
    ctx_pct: Optional[float] = None,
    projection_5h: str = "",
    hide_5h: bool = False,
    projection_7d: str = "",
    forecast_5h: str = "",
    forecast_7d: str = "",
    countdown_emoji: str = "",
    no_quota: bool = False,
    balance_text: str = "",
    quota_stale: bool = False,
    scoped_segments=(),
    model_in_scoped: bool = False,
    compact: bool = False,
    _segments=None,
    **_ignored,
) -> str:
    from .progress import (window_severity_rgb, _blend, projection_pct,
                           _render_projection, _render_forecast,
                           CONTEXT_WARNING_THRESHOLD as _CW,
                           CONTEXT_CRITICAL_THRESHOLD as _CC)
    theme = theme or get_theme("graphite")
    INK  = _fg(theme.ink)
    MUTE = _fg(theme.mute)
    EDGE = _fg(theme.edge)
    cell = "━" if bar_glyph == "thin" else "■"

    def bar(p, width):
        return _aurora_bar(p, width, theme, cell)

    def pct_text(p, rgb):
        if p is None:
            return f"{MUTE}--%{RESET}"
        col = _fg(rgb) if rgb is not None else INK
        return f"{col}{BOLD}{int(round(p)):>2}%{RESET}"

    def window(label, p, chip, forecast, reset, emoji=""):
        rgb = window_severity_rgb(p, chip, theme,
                                  warning_threshold, critical_threshold)
        out = (f"{MUTE}{label}{RESET} {bar(p, wide)} {pct_text(p, rgb)} "
               f"{EDGE}⏰{MUTE}{reset or '--'}{emoji}{RESET}")
        if chip:
            out += " " + _render_projection(chip, theme, True)
        # Same rule as classic: a usable projection wins over the ⚠ forecast.
        if forecast and projection_pct(chip) is None:
            out += " " + _render_forecast(forecast, theme, True)
        return out

    sep = _line_separator(render_aurora, theme, density)
    parts = []
    # Compact: half-length bars so a phone-width pane needs fewer rows.
    wide, short = (6, 4) if compact else (12, 6)

    if no_quota:
        rgb = _severity_color(theme, ctx_pct, _CW, _CC)
        size = _aurora_ctx_size(model)
        size = f"{INK}{size}{RESET} " if size else ""
        parts.append(f"{MUTE}ctx{RESET} {size}{bar(ctx_pct, wide)} {pct_text(ctx_pct, rgb)}")
    elif quota_stale and msgs_pct is None and weekly_pct is None:
        parts.append(f"{_fg(theme.s_warn)}⟳ 5h/7d stale·restart{RESET}")
    else:
        if not hide_5h:
            parts.append(window("5h", msgs_pct, projection_5h, forecast_5h,
                                reset_5h, countdown_emoji))
        if show_weekly:
            parts.append(window("7d", weekly_pct, projection_7d, forecast_7d,
                                reset_7d))
    # Per-model weekly limits sit with the quota windows they are part of.
    parts.extend(scoped_segments)

    # The mini bar carries context fill, so the `(70.0k/1.0M)` suffix is
    # redundant here; no_quota already shows ctx as the lead segment.
    # A rose between the hot and worktree hues — reads as "the model", never
    # as a severity, and follows each theme's palette.
    accent = _fg(_blend(theme.s_hot, theme.wt, 0.5))
    if ctx_pct is not None and not no_quota:
        name = _AURORA_TOKENS_RE.sub("", str(model))
        rgb = _severity_color(theme, ctx_pct, _CW, _CC)
        # The model and its context fill are separate segments: glued together
        # (`Opus 5.5 ■■■■ 63%`) the bar reads as that model's quota, right next
        # to the real quota bars.
        # ...unless a per-model limit segment already carries the name.
        if not model_in_scoped:
            parts.append(f"{accent}{name}{RESET}")
        # The window size (`1M` vs `200k`) is the one thing the bar and %
        # can't say — the model name alone doesn't tell 1M from 200k.
        # Text only: a ctx bar reads as one more quota bar. The window size
        # (`1M` vs `200k`) is what the model name alone can't tell.
        size = _aurora_ctx_size(model)
        size = f"{MUTE}·{INK}{size}{RESET}" if size else ""
        parts.append(f"{MUTE}ctx {_fg(rgb)}{int(round(ctx_pct))}%{RESET}{size}")
    else:
        parts.append(f"{accent}{model}{RESET}")

    if balance_text:
        parts.append(f"{_fg(theme.s_ok)}{balance_text}{RESET}")
    if cost_text:
        parts.append(f"{MUTE}$ {INK}{cost_text}{RESET}")

    if lang_body:
        parts.append(f"{MUTE}{lang_body}{RESET}")

    if cache_age_text:
        # COLD is the normal state of a session left alone: grey, not an alarm.
        col = (MUTE if cache_age_text == "COLD"
               else _fg(_cache_severity(theme, cache_age_text)))
        parts.append(f"{col}❄ {_aurora_cache_text(cache_age_text)}{RESET}")

    if bypass:
        parts.append(f"{_fg(theme.s_hot)}{BOLD}⚠ BYPASS{RESET}")

    line = sep.join(parts)
    if _segments is not None:
        _segments.extend(parts if use_color else [_strip(part) for part in parts])
    if not use_color:
        return _strip(line)
    return line


# ---------------------------------------------------------------------------
# Style: classic — wraps the existing format_status_line for backward compat
# ---------------------------------------------------------------------------
def render_classic(
    *, msgs_pct, weekly_pct, reset_5h, reset_7d, model,
    lang_body="", cost_text="", cache_age_text="", bypass=False,
    use_color=True, theme: Optional[Theme]=None,
    warning_threshold=30.0, critical_threshold=70.0,
    countdown_emoji: str = "",
    ctx_pct: Optional[float] = None,
    shimmer_phase=None,
    projection_5h: str = "",
    hide_5h: bool = False,
    projection_7d: str = "",
    forecast_5h: str = "",
    forecast_7d: str = "",
    no_quota: bool = False,
    balance_text: str = "",
    balance_pct=None,
    balance_amount: str = "",
    quota_stale: bool = False,
    _segments=None,
    **_ignored,
) -> str:
    from .progress import format_status_line, _fg, colorize, RESET
    theme = theme or get_theme("graphite")
    lang_text = (
        colorize(f"📚 {lang_body}", _fg(theme.s_ok), use_color)
        if lang_body else ""
    )
    result = format_status_line(
        msgs_pct=msgs_pct, tkns_pct=None,
        reset_time=reset_5h, model=model,
        weekly_pct=weekly_pct, reset_time_7d=reset_7d or "",
        ctx_pct=ctx_pct,
        bypass=bypass, use_color=use_color,
        countdown_emoji=countdown_emoji,
        warning_threshold=warning_threshold,
        critical_threshold=critical_threshold,
        lang_text=lang_text,
        cost_text=cost_text,
        theme=theme,
        shimmer_phase=shimmer_phase,
        projection_5h=projection_5h,
        hide_5h=hide_5h,
        projection_7d=projection_7d,
        forecast_5h=forecast_5h,
        forecast_7d=forecast_7d,
        no_quota=no_quota,
        balance_text=balance_text,
        balance_pct=balance_pct,
        balance_amount=balance_amount,
        quota_stale=quota_stale,
        _segments=_segments,
    )
    if cache_age_text:
        # Three-level severity: COLD red, <1m yellow, otherwise green.
        if cache_age_text == "COLD":
            col = _fg(theme.s_hot)
        elif "m" in cache_age_text or "h" in cache_age_text:
            col = _fg(theme.s_ok)
        else:
            col = _fg(theme.s_warn)
        mute = _fg(theme.mute)
        reset = RESET if use_color else ""  # don't leak a bare RESET in no-color mode
        result += f"{reset}{colorize(' | ', mute, use_color)}{colorize(f'cache {cache_age_text}', col, use_color)}"
        if _segments is not None:
            _segments.append(colorize(f'cache {cache_age_text}', col, use_color))
    return result


def _ahead_behind_glyphs(ahead, behind) -> str:
    """`↑2↓1` / `↑3` / `↓1` / "" — only the nonzero directions."""
    out = ""
    if ahead:
        out += f"↑{ahead}"
    if behind:
        out += f"↓{behind}"
    return out


def _stats_segment(duration_text: str, lines_text: str, *, theme: Theme,
                   use_color: bool) -> str:
    """The ` · ⏱ <dur> · +added -removed` tail appended to the identity line.

    Returns "" when neither is present. Diff colors: +added green, -removed red.
    """
    if not (duration_text or lines_text):
        return ""
    # Lines (productivity) first, then the weaker duration signal.
    if not use_color:
        parts = []
        if lines_text:
            parts.append(lines_text)
        if duration_text:
            parts.append(f"⏱ {duration_text}")
        return " · " + " · ".join(parts)
    MUTE = _fg(theme.mute)
    INK  = _fg(theme.ink)
    OK   = _fg(theme.s_ok)
    HOT  = _fg(theme.s_hot)
    segs = []
    if lines_text:
        toks = []
        for tok in lines_text.split():
            c = OK if tok.startswith("+") else HOT if tok.startswith("-") else MUTE
            toks.append(f"{c}{tok}{RESET}")
        segs.append(" ".join(toks))
    if duration_text:
        segs.append(f"{MUTE}⏱{RESET} {INK}{duration_text}{RESET}")
    sep = f" {MUTE}·{RESET} "
    return f" {MUTE}·{RESET} " + sep.join(segs)


def _worktree_label(info, glyph: str = "🌳") -> str:
    """Display name for a linked worktree checkout.

    The worktree's own name, with a redundant repo prefix trimmed
    (``repo-wt-x`` → ``wt-x``) since the repo already anchors the line.
    Falls back to a bare ``worktree`` when the name is unknown, or when it
    would only repeat the branch / repo already printed next to it.
    """
    name = (getattr(info, "worktree_name", None) or "").strip()
    if not name:
        return "worktree"
    from .identity import strip_repo_prefix  # lazy: keeps the hot path lean
    project = (getattr(info, "project_name", "") or "").strip()
    name = strip_repo_prefix(name, project)
    if name in (project, (getattr(info, "branch", "") or "")):
        name = "worktree"
    # Total linked worktrees on this repo, this one included — the thing you
    # actually forget once you keep parallel checkouts around. A plain total,
    # not an ordinal: "which one of N am I" is already answered by the name.
    total = getattr(info, "worktree_count", 0) or 0
    return f"{name} ({glyph}{total})" if total else name


def render_identity_line(info, *, theme: Theme, dirty,
                         ahead=None, behind=None,
                         duration_text: str = "", lines_text: str = "",
                         version_text: str = "", update_text: str = "",
                         cwd_text: str = "",
                         worktree_glyph: str = "🌳",
                         lang: str = "en",
                         use_color: bool = True) -> str:
    """Render the 2nd line: `⤷ <project> ⎇ <branch>●↑2↓1 · ⏱ <dur> · +/-lines`.

    `dirty` is True / False / None — None means "unknown" (cache miss);
    in that case we omit the dot rather than asserting clean. `ahead`/`behind`
    are commits relative to upstream (None = unknown/no upstream, 0 = in sync);
    arrows render only for nonzero directions and only inside a git repo.
    `duration_text`/`lines_text` are the session stats, shown here (next to the
    project) rather than on the live-activity line. When the checkout is a
    linked git worktree (`info.is_worktree`), a ``<name> (🌳N)`` marker in the
    theme's dedicated worktree hue (`theme.wt`) *leads* the line — before the
    repo — so "I am not in the main checkout" is the first thing read, never
    something you scan past. The name collapses to a bare ``⧉ worktree`` when
    it would only repeat the branch or the repo.

    `cwd_text` (show_cwd, #30) is the session's working directory; it's
    appended after the branch only when it adds information — skipped when it
    equals the project name (cwd at the repo root would just repeat the anchor).
    """
    main_label = "worktree"  # same word in zh and en (leo, 2026-10-22)
    ab = _ahead_behind_glyphs(ahead, behind) if info.in_git else ""
    stats = _stats_segment(duration_text, lines_text, theme=theme,
                           use_color=use_color)

    if not use_color:
        head = f"⤷ {info.project_name}"
        if info.is_worktree:
            head = f"{_worktree_label(info, worktree_glyph)} {head}"
        elif info.in_git:
            head = f"{main_label} ({worktree_glyph}{info.worktree_count}) {head}"
        if not info.in_git:
            tail = " (no git)"
        else:
            branch = info.branch or "?"
            dot = "●" if dirty else ""
            tail = f" ⎇ {branch}{dot}"
            if ab:
                tail += f" {ab}"
        if cwd_text and cwd_text != info.project_name:
            tail += f" · {cwd_text}"
        ver = f" · v{version_text}" if version_text else ""
        if version_text and update_text:
            ver += f" ↑{update_text}"
        return head + tail + stats + ver

    MUTE = _fg(theme.mute)
    EDGE = _fg(theme.edge)
    INK = _fg(theme.pill_ink)
    HOT = _fg(theme.s_warn)

    # Project name in full ink — it's the line's identity anchor (user
    # feedback 2026-07-02: mute made it near-invisible). The ⤷ stays mute.
    head = f"{MUTE}⤷ {RESET}{INK}{info.project_name}{RESET}"
    if info.is_worktree:
        # Leads the line, in its own hue — not mute: "this is not the main
        # checkout" is the one fact here you must never scan past (it's what
        # stops a commit landing on the wrong tree).
        head = (f"{_fg(theme.wt)}{_worktree_label(info, worktree_glyph)}"
                f"{RESET} " + head)
    elif info.in_git:
        # Main checkout: always report, `(0)` included. An omitted marker and
        # a zero count look identical, and "is it broken or is it zero?" got
        # asked four times before this line existed. Same tree glyph as a
        # worktree — the *name* is what differs — but dimmed, because being in
        # the trunk is the ordinary case and only a worktree is a warning.
        head = (f"{FAINT}{_fg(theme.wt)}{main_label} "
                f"({worktree_glyph}{info.worktree_count}){RESET} " + head)
    if not info.in_git:
        body = f" {MUTE}{ITAL}(no git){RESET}"
    else:
        branch = info.branch or "?"
        if info.detached:
            branch_styled = f"{MUTE}{ITAL}{branch}{RESET}"
        else:
            branch_styled = f"{INK}{branch}{RESET}"
        dot = f"{HOT}●{RESET}" if dirty else ""
        body = f" {EDGE}⎇{RESET} {branch_styled}{dot}"
        if ab:
            # Soft accent (not bare mute) — a gentle "unpushed/behind work" nudge.
            body += f" {_fg(theme.s_ok)}{ab}{RESET}"
    if cwd_text and cwd_text != info.project_name:
        body += f" {MUTE}·{RESET} {INK}{cwd_text}{RESET}"
    # Version: the faintest thing on the line — edge (darkest grey) + dim
    # attribute, so it's there if you look for it but never competes for attention.
    ver = ""
    if version_text:
        ver = f" {FAINT}{EDGE}· v{version_text}{RESET}"
        # Update available → a soft amber `↑<newver>` nudge (a bit more visible
        # than the version, so you notice there's something to update to).
        if update_text:
            ver += f"{_fg(theme.s_warn)} ↑{update_text}{RESET}"
    return head + body + stats + ver


def _aurora_quiet(theme: Theme):
    """Palette for aurora's lines below the first: line 1 carries the color,
    these recede — grey text, with severity hues sunk halfway into mute."""
    from .progress import _blend
    return dict(
        BASE=_fg(_blend(theme.pill_ink, theme.mute, 0.5)),
        DIM=_fg(theme.mute),
        EDGE=_fg(theme.edge),
        soft=lambda rgb: _fg(_blend(rgb, theme.mute, 0.45)),
    )


# Lines below aurora's first use a faint dot, not `│`: stacked `│`s at
# unrelated offsets read as a misaligned table.
_QUIET_SEP = "  ·  "


def render_identity_line_aurora(info, *, theme: Theme, dirty,
                                ahead=None, behind=None,
                                duration_text: str = "", lines_text: str = "",
                                version_text: str = "", update_text: str = "",
                                cwd_text: str = "",
                                worktree_glyph: str = "🌳",
                                lang: str = "en",
                                use_color: bool = True,
                                max_width: Optional[int] = None) -> str:
    """Aurora's 2nd line: `⎇ main ●↓1  ·  project  ·  +244 −3  ·  ⏱ 4m`, muted.

    Same facts as `render_identity_line`, regrouped behind `│` separators with
    the branch leading. A linked worktree still leads the whole line; the main
    checkout says nothing about the others. The version appears only when an
    update is waiting. A narrow pane sheds whole segments from the right, so a
    number is never cut in half; branch and project always stay.
    """
    q = _aurora_quiet(theme)
    BASE, DIM, EDGE, soft = q["BASE"], q["DIM"], q["EDGE"], q["soft"]
    from ._display import hyperlink
    from .identity import branch_web_url
    repo_url = getattr(info, "web_url", None)

    def c(color, text):
        return f"{color}{text}{RESET}" if use_color else text

    def link(text, url):
        # Cmd/Ctrl+click opens it; plain-text output stays link-free.
        return hyperlink(text, url) if use_color else text

    segs = []
    if info.is_worktree:
        segs.append(c(soft(theme.wt), _worktree_label(info, worktree_glyph)))
    if info.in_git:
        branch = info.branch or "?"
        head = c(DIM, "⎇ ") + link(c(f"{DIM}{ITAL}" if info.detached else BASE, branch),
                                   None if info.detached else branch_web_url(repo_url, branch))
        flags = ("●" if dirty else "") + _ahead_behind_glyphs(ahead, behind)
        if flags:
            head += " " + c(soft(theme.s_warn), flags)
        segs.append(head)
    segs.append(link(c(BASE, info.project_name), repo_url))
    keep = len(segs)
    if not info.in_git:
        segs.append(c(f"{DIM}{ITAL}", "no git"))
    if cwd_text and cwd_text != info.project_name:
        segs.append(c(BASE, cwd_text))
    if lines_text:
        toks = []
        for tok in lines_text.split():
            if tok.startswith("+"):
                toks.append(c(soft(theme.s_ok), tok))
            elif tok.startswith("-"):
                toks.append(c(soft(theme.s_hot), "−" + tok[1:]))
            else:
                toks.append(c(DIM, tok))
        segs.append(" ".join(toks))
    if duration_text:
        segs.append(c(DIM, f"⏱ {duration_text}"))
    if version_text and update_text:
        notes = ("https://github.com/leeguooooo/claude-code-usage-bar/releases/tag/"
                 f"v{update_text}")
        segs.append(c(DIM, f"v{version_text}")
                    + link(c(soft(theme.s_warn), f" ↑{update_text}"), notes))
    sep = c(EDGE, _QUIET_SEP)
    while (max_width and len(segs) > keep
           and visible_width(sep.join(segs)) > max_width):
        segs.pop()
    return sep.join(segs)


def render_ocs_line_aurora(ocs_text: str, unread, lan, *, theme: Theme,
                           use_color: bool = True, lang: str = "en") -> str:
    """`ocs boss  ·  3 unread  ·  lan ● win`, muted like line 2; any part may be
    missing. Unread is a word, not ✉ — the envelope renders as a mismatched emoji."""
    q = _aurora_quiet(theme)
    BASE, DIM, EDGE, soft = q["BASE"], q["DIM"], q["EDGE"], q["soft"]

    def c(color, text):
        return f"{color}{text}{RESET}" if use_color else text

    segs = [c(BASE, ocs_text)] if ocs_text else []
    if unread:
        segs.append(c(soft(theme.s_warn),
                      {"zh": f"{unread} 条未读", "vi": f"{unread} tin chưa đọc"}.get(
                          lang, f"{unread} unread")))
    if lan and not lan.get("running"):
        segs.append(c(DIM, "lan ") + c(soft(theme.s_warn), "off"))
    elif lan and lan.get("peers"):
        body = "  ".join(c(soft(theme.s_ok), "●") + " " + c(BASE, label)
                         for label in lan["peers"])
        if lan.get("more"):
            body += c(DIM, f" +{lan['more']}")
        segs.append(c(DIM, "lan ") + body)
    return c(DIM, "ocs ") + c(EDGE, _QUIET_SEP).join(segs) if segs else ""


def _ocs_line_classic(ocs_text: str, unread, lan, theme: Theme,
                      use_color: bool) -> str:
    """`ocs boss · ✉3 · lan win`; a stopped bridge with paired peers is `lan off`."""
    def c(rgb, text):
        return f"{_fg(rgb)}{text}{RESET}" if use_color else text

    parts = [c(theme.pill_ink, ocs_text)] if ocs_text else []
    if unread:
        parts.append(c(theme.s_warn, f"✉{unread}"))
    if lan and not lan.get("running"):
        parts.append(c(theme.edge, "lan") + " " + c(theme.s_warn, "off"))
    elif lan and lan.get("peers"):
        names = " ".join(c(theme.pill_ink, label) for label in lan["peers"])
        if lan.get("more"):
            names += " " + c(theme.mute, f"+{lan['more']}")
        parts.append(c(theme.edge, "lan") + " " + names)
    return (c(theme.edge, "ocs") + " " + c(theme.mute, " · ").join(parts)
            if parts else "")


_SHIKIGAMI_TEXT = {
    "en": dict(name="shikigami", all="all chats", paused="paused",
               down="not running", pause="pause", resume="resume"),
    "zh": dict(name="式神", all="全部", paused="已暂停",
               down="未运行", pause="暂停", resume="恢复"),
    "vi": dict(name="shikigami", all="tất cả", paused="đã tạm dừng",
               down="không chạy", pause="tạm dừng", resume="tiếp tục"),
}


def _shikigami_counts(people, groups, lang: str) -> str:
    """`1 人 2 群`; unknown and zero counts are left out."""
    parts = []
    if people:
        parts.append({"zh": f"{people} 人", "vi": f"{people} người"}.get(
            lang, f"{people} " + ("person" if people == 1 else "people")))
    if groups:
        parts.append({"zh": f"{groups} 群", "vi": f"{groups} nhóm"}.get(
            lang, f"{groups} " + ("group" if groups == 1 else "groups")))
    return (" " if lang == "zh" else ", ").join(parts)


_SHIKIGAMI_MORE = {"zh": "还有 {} 个", "vi": "còn {} nữa"}


def render_shikigami_line(oncall: dict, *, theme: Theme, aurora: bool = True,
                          use_color: bool = True, lang: str = "en",
                          max_width: Optional[int] = None) -> str:
    """`式神 ● 小林、联调群 · 暂停`: the first word opens the on-call page, each
    chat of this session itself, and the last word pauses or resumes. An older
    shikigami only counts. In a narrow pane the detail goes before the button."""
    from ._display import hyperlink
    text = _SHIKIGAMI_TEXT.get(lang, _SHIKIGAMI_TEXT["en"])
    if aurora:
        q = _aurora_quiet(theme)
        INK, DIM, EDGE, soft = q["BASE"], q["DIM"], q["EDGE"], q["soft"]
    else:
        INK, DIM, EDGE, soft = (_fg(theme.pill_ink), _fg(theme.mute),
                                _fg(theme.edge), _fg)

    def c(color, s):
        return f"{color}{s}{RESET}" if use_color else s

    state = oncall["state"]
    dot = {"on": soft(theme.s_ok), "paused": soft(theme.s_warn),
           "down": soft(theme.s_hot)}.get(state, DIM)
    name = c(INK, text["name"])
    if use_color:
        name = hyperlink(name, oncall.get("open"))
    head = f"{name} {c(dot, '●')}"
    held = oncall.get("chats") if state in ("on", "idle") else None

    def chats(shown):
        parts = [hyperlink(c(INK, x["name"]), x["open"]) if use_color else x["name"]
                 for x in held["list"][:shown]]
        more = held["more"] + len(held["list"]) - shown
        if more:
            parts.append(c(DIM, _SHIKIGAMI_MORE.get(lang, "{} more").format(more)))
        return c(DIM, "、" if lang == "zh" else ", ").join(parts)

    if state in ("paused", "down"):
        detail = text[state]
    elif oncall.get("all"):
        detail = text["all"]
    else:
        detail = _shikigami_counts(oncall.get("people"), oncall.get("groups"), lang)
    button = ""
    # Plain text carries no links, so a button there would do nothing.
    if use_color and oncall.get("toggle"):
        action = text["resume" if state == "paused" else "pause"]
        button = (c(EDGE if aurora else DIM, _QUIET_SEP if aurora else " · ")
                  + hyperlink(c(INK, action), oncall["toggle"]))
    if held:
        # Fewer names rather than none where there is little room.
        for shown in range(len(held["list"]), 0, -1):
            line = head + " " + chats(shown) + button
            if not max_width or visible_width(line) <= max_width:
                return line
        return head + button
    line = head + (" " + c(DIM, detail) if detail else "") + button
    if button and max_width and visible_width(line) > max_width:
        line = head + button
    return line


def render_activity_line(activity, *, theme: Theme, use_color: bool = True,
                         show_todos: bool = False, show_tools: bool = False,
                         show_tool_rollup: bool = False) -> str:
    """Render the optional 'activity' line — the in-turn signals only: the
    in-progress todo and the active tool + completed-tool rollup. Returns ""
    when nothing is enabled or present.

    Session stats (duration, lines) live on the identity line; subagents get
    their own bottom line(s) via ``render_agent_lines``.

    Style-agnostic (like ``render_identity_line``): the same line renders
    under classic / capsule / hairline so the curated main line is never
    disturbed.
    """
    MUTE = _fg(theme.mute)
    INK  = _fg(theme.ink)
    OK   = _fg(theme.s_ok)
    WARN = _fg(theme.s_warn)

    segs = []

    if show_todos and activity is not None and activity.todos:
        done, total = activity.todos_done, activity.todos_total
        ip = activity.in_progress_todo
        if ip:
            task = ip if len(ip) <= 28 else ip[:27] + "…"
            segs.append(f"{OK}▸{RESET} {INK}{task}{RESET} {MUTE}({done}/{total}){RESET}")
        else:
            segs.append(f"{OK}▸{RESET} {MUTE}todos {done}/{total}{RESET}")

    if show_tools and activity is not None and activity.active_tool:
        name, target = activity.active_tool
        tail = f" {MUTE}{target}{RESET}" if target else ""
        segs.append(f"{WARN}◐{RESET} {INK}{name}{RESET}{tail}")

    if show_tool_rollup and activity is not None and activity.completed_counts:
        # Tool name brightened (ink), ×count muted — scannable hierarchy.
        roll = " ".join(f"{INK}{n}{RESET}{MUTE}×{c}{RESET}"
                        for n, c in activity.completed_counts[:3])
        segs.append(f"{OK}✓{RESET} {roll}")

    if not segs:
        return ""
    line = f" {MUTE}·{RESET} ".join(segs)
    if not use_color:
        return _strip(line)
    return line


def _clip_width(s: str, limit: int) -> str:
    """Back-compatible wrapper around shared ANSI-aware clipping."""
    return clip_line(s, limit)


def render_agent_lines(agents, *, theme: Theme, use_color: bool = True) -> list:
    """One line per running subagent: `◐ <name>[<model>] <description> <elapsed>`.

    Each agent gets its own bottom line (multiple agents → multiple lines), so a
    long task description doesn't crowd the activity line. Returns [] when empty.
    """
    from .activity import format_elapsed_short

    if not agents:
        return []
    MUTE = _fg(theme.mute)
    INK  = _fg(theme.ink)
    WARN = _fg(theme.s_warn)

    lines = []
    for ag in agents:
        model = ag.get("model") or ""
        badge = f"{MUTE}[{model}]{RESET}" if model else ""
        desc = str(ag.get("description") or "").strip()
        if len(desc) > 40:  # roomier than the activity line — it's a line of its own
            desc = desc[:39] + "…"
        desc_part = f" {MUTE}{desc}{RESET}" if desc else ""
        el = format_elapsed_short(ag.get("elapsed_seconds", 0))
        line = (f"{WARN}◐{RESET} {INK}{ag.get('name', 'agent')}{RESET}{badge}"
                f"{desc_part} {MUTE}{el}{RESET}")
        lines.append(_strip(line) if not use_color else line)
    return lines


# Per-effort gradient palettes — a MONOTONIC grey→blue→purple ladder matching
# Claude Code's own "Faster → Smarter" effort slider (low … max, then ultracode
# = xhigh+workflows as the distinct vivid-purple top). Each tier is visibly more
# saturated/purple than the one below, so the level reads as an ordered ladder
# (not the old rainbow, where coral `max` looked hotter than `ultracode`).
_EFFORT_GRADIENTS = {
    # DESATURATED cool→purple ladder — each tier sweeps toward the next hue so it
    # reads as a gradient, but the colours are dusty/low-saturation so the line
    # doesn't shout next to the rest of the (restrained) bar. ultracode is a touch
    # brighter as the top tier.
    "low":       [(120, 172, 168), (124, 158, 196)],             # dusty teal → blue
    "auto":      [(120, 172, 168), (124, 158, 196)],             # neutral, like low
    "medium":    [(122, 156, 198), (132, 146, 202)],             # dusty azure
    "high":      [(130, 144, 204), (156, 140, 202)],             # dusty blue → indigo
    "xhigh":     [(152, 138, 204), (176, 134, 200)],             # dusty indigo → violet
    "max":       [(176, 134, 200), (196, 138, 196)],             # dusty violet → mauve
    "ultracode": [(200, 138, 202), (220, 160, 208)],             # dusty magenta → pink (top)
}
# Fallback for unknown/future levels — the showcase vivid purple.
_MODE_GRADIENT_STOPS = _EFFORT_GRADIENTS["ultracode"]


def _effort_gradient_stops(level):
    return _EFFORT_GRADIENTS.get(str(level).strip().lower(), _MODE_GRADIENT_STOPS)


def _lerp_rgb(a, b, f):
    return tuple(int(round(a[i] + (b[i] - a[i]) * f)) for i in range(3))


def _grad_sample(stops, f):
    """Sample a NON-cyclic gradient at f∈[0,1] across `stops` (clamped ends)."""
    if f <= 0:
        return stops[0]
    if f >= 1:
        return stops[-1]
    x = f * (len(stops) - 1)
    i = int(x)
    return _lerp_rgb(stops[i], stops[i + 1], x - i)


def _gradient_text(text: str, stops=None) -> str:
    """A single STATIC gradient (palette `stops`) swept once across `text`, left
    to right. Not animated: the statusLine refreshes at ≤1 Hz (and event-driven
    in some builds), so any motion can only step ~1/s and reads as a flicker —
    a clean stable sweep is the right call. The per-effort palette tells the tier."""
    stops = stops or _MODE_GRADIENT_STOPS
    n = len(text)
    out = [
        _fg(_grad_sample(stops, i / max(1, n - 1))) + ch
        for i, ch in enumerate(text)
    ]
    return "".join(out) + RESET


def _effort_display(level) -> str:
    """Display string for the effort value. `ultracode` spells out what it means
    (Claude Code: `ultracode = xhigh + workflows`); everything else verbatim."""
    if str(level).strip().lower() == "ultracode":
        return f"{level}(+workflows)"
    return str(level)


def _effort_color(level, theme):
    """Colour the effort value by intensity tier (not severity): top tiers get a
    soft amber 'cranked up' nudge, low/auto recede, the rest stay neutral. Values
    are Claude Code's: low / medium / high / xhigh / max / ultracode / auto."""
    lv = str(level).strip().lower()
    if lv in ("xhigh", "max", "ultracode"):
        return _fg(theme.s_warn)
    if lv in ("low", "auto", ""):
        return _fg(theme.mute)
    return _fg(theme.ink)   # medium / high / unknown future values


def render_mode_line(*, effort: str = "", thinking=None, fast=None,
                     style: str = "", theme: Theme, use_color: bool = True,
                     gradient: bool = True) -> str:
    """Session-mode readout: `⚙ effort:high · think:on · fast:on · style:default`.

    Each field is dropped when absent, so an older Claude Code that omits one
    just shows fewer segments; returns '' when nothing is known. The effort value
    is shown verbatim (handles any of low/medium/high/xhigh/max/ultracode/auto and
    future values) and tinted by intensity. When `gradient` is on (default), the
    WHOLE line gets a static gradient whose palette depends on the effort tier
    (cool→hot: slate/blue/cyan/amber/coral/pink-purple), so the tier is obvious at
    a glance. Static, not animated — the statusLine can't repaint faster than ~1 Hz,
    so motion only flickers; a stable per-tier sweep is the clean result."""
    segs = []  # (label, value, value_color)
    if effort:
        segs.append(("effort:", _effort_display(effort), _effort_color(effort, theme)))
    if thinking is not None:
        segs.append(("think:", "on" if thinking else "off", _fg(theme.ink)))
    if fast is not None:
        segs.append(("fast:", "on" if fast else "off", _fg(theme.ink)))
    if style:
        segs.append(("style:", str(style), _fg(theme.ink)))
    if not segs:
        return ""
    plain = "⚙ " + " · ".join(f"{l}{v}" for l, v, _ in segs)
    if not use_color:
        return plain
    if gradient:
        return _gradient_text(plain, _effort_gradient_stops(effort))
    MUTE = _fg(theme.mute)
    body = f"{MUTE} · {RESET}".join(
        f"{MUTE}{l}{RESET}{c}{v}{RESET}" for l, v, c in segs)
    return f"{MUTE}⚙{RESET} " + body


RENDERERS = {
    "aurora":   render_aurora,
    "classic":  render_classic,
}


def is_known_style(style: str) -> bool:
    return style in RENDERERS


def _append_promo(out, labels, sep, width, stack, theme, use_color):
    """Prefer an existing row. Only wrap in stack mode, never clip the countdown."""
    rows = out.split("\n")
    for label in labels:
        chip = f"{_fg(theme.mute)}{label}{RESET}" if use_color else label
        for index, row in enumerate(rows):
            if not width or width <= 0 or visible_width(row + sep + label) <= width:
                rows[index] += sep + chip
                return "\n".join(rows)
    if stack and labels and visible_width(labels[-1]) <= width:
        short = labels[-1]
        return out + "\n" + (f"{_fg(theme.mute)}{short}{RESET}" if use_color else short)
    return out


def render(style: str, **kwargs) -> str:
    """Render with the named style. Unknown style names (including the
    capsule / hairline styles removed in 3.50.0) fall back to aurora.

    Unknown kwargs are absorbed by each renderer's **_ignored, so callers can
    freely pass style-specific args (density, countdown_emoji, ...) to whichever
    renderer is selected.

    The optional `show_project_branch`/`identity`/`identity_dirty` kwargs
    cause a second `⤷ <project> ⎇ <branch>` line to be appended after the
    style renderer returns. The optional `activity`/`activity_opts` kwargs
    append an 'activity' line (todos / active tool / session stats) plus one
    bottom line per running subagent. All extra lines are style-agnostic.
    """
    max_width = kwargs.pop("max_width", None)
    promo_labels = kwargs.pop("promo_labels", ())
    narrow_layout = kwargs.pop("narrow_layout", "stack")
    show_pb = kwargs.pop("show_project_branch", False)
    info = kwargs.pop("identity", None)
    dirty = kwargs.pop("identity_dirty", None)
    ahead = kwargs.pop("identity_ahead", None)
    behind = kwargs.pop("identity_behind", None)
    duration_text = kwargs.pop("identity_duration", "")
    lines_text = kwargs.pop("identity_lines", "")
    cwd_text = kwargs.pop("cwd_text", "")
    ocs_text = kwargs.pop("ocs_text", "")
    ocs_unread = kwargs.pop("ocs_unread", None)
    ocs_lan = kwargs.pop("ocs_lan", None)
    shikigami = kwargs.pop("shikigami", None)
    worktree_glyph = kwargs.pop("worktree_glyph", "🌳")
    looks_hint = kwargs.pop("looks_hint", False)
    ip_line_text = kwargs.pop("ip_line_text", "")
    ip_line_level = kwargs.pop("ip_line_level", "ok")
    fp_line_text = kwargs.pop("fp_line_text", "")
    fp_line_level = kwargs.pop("fp_line_level", "ok")
    ip_finding = kwargs.pop("ip_finding", None)
    fp_finding = kwargs.pop("fp_finding", None)
    ui_lang = (kwargs.pop("ui_lang", None) or kwargs.pop("risk_lang", None)
               or kwargs.pop("fp_lang", None) or "en")
    kwargs.pop("risk_lang", None)
    kwargs.pop("fp_lang", None)
    show_version = kwargs.pop("identity_show_version", False)
    show_mode = kwargs.pop("mode_show", False)
    mode_effort = kwargs.pop("mode_effort", "")
    mode_thinking = kwargs.pop("mode_thinking", None)
    mode_fast = kwargs.pop("mode_fast", None)
    mode_style = kwargs.pop("mode_style", "")
    mode_gradient = kwargs.pop("mode_gradient", True)
    kwargs.pop("mode_phase", None)   # accepted for back-compat; gradient is static
    activity = kwargs.pop("activity", None)
    activity_opts = kwargs.pop("activity_opts", None)
    per_model_limits = _limits_in_use(kwargs.pop('per_model_limits', []),
                                      kwargs.get('model', ''))
    per_model_projection = kwargs.pop('per_model_projection', True)
    theme = kwargs.get("theme") or get_theme("graphite")
    use_color = kwargs.get("use_color", True)

    fn = RENDERERS.get(style, render_aurora)
    render_kwargs = dict(kwargs)
    stack = narrow_layout == "stack" and max_width is not None and max_width > 0

    def rendered_parts(**extra):
        parts = []
        line = fn(**render_kwargs, **extra, _segments=parts)
        return line, parts

    def compose_usage():
        nonlocal stack
        line, parts = rendered_parts() if stack else (fn(**render_kwargs), [])
        if stack and not parts:
            # A renderer that doesn't report its segments can't be re-flowed.
            stack = False
        scoped_parts = []
        aurora = fn is render_aurora

        def scoped_for(model=""):
            from .scoped_usage import limit_parts
            return limit_parts(
                per_model_limits, theme, use_color,
                kwargs.get('warning_threshold'),
                kwargs.get('critical_threshold'),
                per_model_projection and not render_kwargs.get("compact"),
                max_width=max_width if stack else None,
                segment_fn=_aurora_scoped_segment(
                    theme, render_kwargs.get("bar_glyph", "block"),
                    # Only a 7d window drawn on the line makes the reset redundant.
                    render_kwargs.get("reset_7d", "")
                    if "7d" in _quota_labels(fn, render_kwargs) else "",
                    use_color, model,
                    bool(render_kwargs.get("compact"))) if aurora else None)

        if per_model_limits:
            scoped_parts = scoped_for()
        if aurora and scoped_parts and not render_kwargs.get("no_quota"):
            # Aurora keeps per-model limits on line 1, right after 5h/7d,
            # whenever the pane has room; otherwise they get their own row.
            # The session model's own limit absorbs the model segment:
            # `Fable 5.2 ■■■■ 60%` rather than `Fable ■■■■ 60% │ Fable 5.2`.
            model = str(render_kwargs.get("model", ""))
            merged = (render_kwargs.get("ctx_pct") is not None
                      and any(_aurora_model_matches(model, label)
                              for label, _ in scoped_parts))
            inline_parts = scoped_for(model) if merged else scoped_parts
            inline = fn(**render_kwargs, model_in_scoped=merged,
                        scoped_segments=[seg for _, seg in inline_parts])
            if not max_width or max_width <= 0 or visible_width(inline) <= max_width:
                return inline
            if stack and merged:
                # Keep the merge when re-flowing too: one fewer segment/row.
                line, parts = rendered_parts(model_in_scoped=True)
                scoped_parts = inline_parts
        scoped = (_line_separator(fn, theme, render_kwargs.get("density", "regular"),
                                  use_color) if aurora else ' | ').join(
            seg for _, seg in scoped_parts)
        if stack and visible_width(line) > max_width:
            labels = _quota_labels(fn, render_kwargs)
            # Shrink only the quota segment that overflows. A long model,
            # cost or per-model label must not erase a fitting quota's chips.
            for prefix in ("forecast", "projection"):
                for label in ("5h", "7d"):
                    key = prefix + "_" + label
                    if (label in labels and render_kwargs.get(key)
                            and visible_width(parts[labels.index(label)]) > max_width):
                        render_kwargs[key] = ""
                        line, parts = rendered_parts()
            if visible_width(parts[len(labels)]) > max_width:
                for candidate in _shorter_models(str(render_kwargs.get("model", ""))):
                    render_kwargs["model"] = candidate
                    line, parts = rendered_parts()
                    if visible_width(parts[len(labels)]) <= max_width:
                        break
            return _stack(parts,
                          _line_separator(fn, theme, render_kwargs.get("density", "regular"),
                                          use_color),
                          labels, scoped_parts, max_width)
        if stack and visible_width(scoped) > max_width:
            # A separate quota row must not rearrange a fitting first line.
            scoped = '\n'.join(_align_quotas(scoped_parts, max_width))
        return line + ('\n' + scoped if scoped else '')

    def compose():
        usage = compose_usage()
        if not promo_labels:
            return usage
        sep = _line_separator(fn, theme, render_kwargs.get("density", "regular"), use_color)
        return _append_promo(usage, promo_labels, sep, max_width, stack, theme, use_color)

    def fits(text):
        return visible_width(text.split("\n", 1)[0]) <= max_width

    out = compose()

    # Phone-height matters as much as width: when stacking spilled line 1
    # onto extra rows, try half-length bars and keep them if that saves rows.
    if stack and fn is render_aurora and "\n" in out:
        render_kwargs["compact"] = True
        tight = compose()
        if tight.count("\n") < out.count("\n"):
            out = tight
        else:
            render_kwargs["compact"] = False

    # Preserve core quota/model signal before hard clipping. Optional segments
    # disappear in stable least-important-first order; selected style stays put.
    # Stack mode fits individual segments in compose(); drop keeps the
    # historical first-line degradation order.
    if not stack and max_width is not None and max_width > 0 and not fits(out):
        degradation = (
            {"cache_age_text": ""},
            {"lang_body": ""},
            {"cost_text": ""},
            {"balance_text": "", "balance_pct": None, "balance_amount": ""},
            {"forecast_5h": "", "forecast_7d": ""},
            {"projection_5h": "", "projection_7d": ""},
        )
        for replacements in degradation:
            render_kwargs.update(replacements)
            out = compose()
            if fits(out):
                break
        else:
            # Context tokens go last, and in two steps: drop the window
            # denominator first — "Opus 5(139.3k/1.0M)" → "Opus 5(139.3k)" buys
            # ~6 columns and keeps the number people actually read. A ~70-col
            # pane on a 1M-context model lands exactly here, so dropping
            # straight to a bare model name loses the count for no reason.
            model = str(render_kwargs.get("model", ""))
            for candidate in _shorter_models(model):
                render_kwargs["model"] = candidate
                out = compose()
                if fits(out):
                    break

    if show_pb and info is not None:
        version_text = _statusbar_version() if show_version else ""
        update_text = _update_hint() if show_version else ""
        if fn is render_aurora:
            identity_fn, fit = render_identity_line_aurora, {"max_width": max_width}
        else:
            identity_fn, fit = render_identity_line, {}
        out = out + "\n" + identity_fn(
            info, theme=theme, dirty=dirty, ahead=ahead, behind=behind,
            duration_text=duration_text, lines_text=lines_text,
            version_text=version_text, update_text=update_text,
            cwd_text=cwd_text,
            worktree_glyph=worktree_glyph,
            lang=ui_lang,
            use_color=use_color,
            **fit,
        )
    elif cwd_text:
        # show_cwd is on but the identity line is off — give the directory its
        # own minimal line, styled like the identity anchor.
        if use_color:
            out = (out + "\n" + f"{_fg(theme.mute)}⤷ {RESET}"
                   f"{_fg(theme.pill_ink)}{cwd_text}{RESET}")
        else:
            out = out + "\n" + f"⤷ {cwd_text}"
    # ocs and shikigami share one row; shikigami wraps to its own when the pane
    # is too narrow, so its button is never the part that gets clipped.
    aurora = fn is render_aurora
    ocs_line = (
        render_ocs_line_aurora(ocs_text, ocs_unread, ocs_lan, theme=theme,
                               use_color=use_color, lang=ui_lang) if aurora
        else _ocs_line_classic(ocs_text, ocs_unread, ocs_lan, theme, use_color))
    oncall_line = render_shikigami_line(
        shikigami, theme=theme, aurora=aurora, use_color=use_color,
        lang=ui_lang, max_width=max_width) if shikigami else ""
    if ocs_line and oncall_line:
        sep = _QUIET_SEP if aurora else " · "
        if use_color:
            sep = f"{_fg(theme.edge if aurora else theme.mute)}{sep}{RESET}"
        joined = ocs_line + sep + oncall_line
        out += "\n" + (joined if not max_width or visible_width(joined) <= max_width
                       else ocs_line + "\n" + oncall_line)
    elif ocs_line or oncall_line:
        out += "\n" + (ocs_line or oncall_line)

    # Dedicated egress-IP risk warning — appears only above the risk threshold
    # (ip_risk.SHOW_THRESHOLD), amber for suspicious, red for bad. May be
    # multi-line (summary + action); each sub-line is colored separately, then
    # final width clipping applies per physical line. Not part of git identity.
    def _emit_risk(text, level, finding=None):
        nonlocal out
        if finding is not None:
            from .risk_line import format_finding
            out = out + "\n" + format_finding(finding, theme=theme, lang=ui_lang,
                                              use_color=use_color)
            return
        if not text:
            return
        color = theme.s_hot if level == "crit" else theme.s_warn
        for seg in text.split("\n"):
            out = out + "\n" + (f"{_fg(color)}{seg}{RESET}" if use_color else seg)

    if looks_hint:
        from .picker import hint_text
        text = hint_text(ui_lang)
        out = out + "\n" + (f"{_fg(theme.mute)}{text}{RESET}" if use_color else text)

    _emit_risk(ip_line_text, ip_line_level, ip_finding)
    # Custom-endpoint notice (local env inference; see fp_risk.py).
    _emit_risk(fp_line_text, fp_line_level, fp_finding)

    if show_mode:
        mode_line = render_mode_line(
            effort=mode_effort, thinking=mode_thinking, fast=mode_fast,
            style=mode_style, theme=theme, use_color=use_color,
            gradient=mode_gradient)
        if mode_line:
            out = out + "\n" + mode_line

    if activity_opts:
        opts = dict(activity_opts)
        show_agents = opts.pop("show_agents", False)
        act_line = render_activity_line(
            activity, theme=theme, use_color=use_color, **opts)
        if act_line:
            out = out + "\n" + act_line
        # Subagents get their own bottom line(s), one per running agent.
        if show_agents and activity is not None and activity.agents:
            for agline in render_agent_lines(
                    activity.agents, theme=theme, use_color=use_color):
                out = out + "\n" + agline
    return clip_lines(out, max_width)


def list_styles() -> list[str]:
    return list(RENDERERS.keys())
