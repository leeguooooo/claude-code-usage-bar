"""Public usage offers. Only the detached updater contacts GitHub."""
import json
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

_BUNDLED = Path(__file__).with_name("promotions.json")
_URL = ("https://raw.githubusercontent.com/leeguooooo/claude-code-usage-bar/"
        "main/src/claude_statusbar/promotions.json")
_LIMIT = 32768


def _cache_path() -> Path:
    return Path.home() / ".cache" / "claude-statusbar" / "promotions.json"


def _parse(raw: bytes) -> tuple:
    if len(raw) > _LIMIT:
        raise ValueError("schedule too large")
    entries = json.loads(raw.decode("utf-8"))
    if not isinstance(entries, list):
        raise ValueError("expected a list")
    windows = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid offer")
        factor = entry.get("multiplier")
        if type(factor) is not int or not 2 <= factor <= 99:
            raise ValueError("invalid multiplier")
        bounds = []
        for field in ("start", "end"):
            value = entry.get(field)
            if not isinstance(value, str) or not value.endswith("Z"):
                raise ValueError("expected UTC timestamp")
            bounds.append(datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
        start, end = bounds
        if end <= start or (windows and start < windows[-1][1]):
            raise ValueError("invalid or overlapping offer")
        windows.append((start, end, factor))
    return tuple(windows)


@lru_cache(maxsize=2)
def _read(path: Path, mtime_ns: int) -> tuple:
    with path.open("rb") as stream:
        return _parse(stream.read(_LIMIT + 1))


def labels(now: datetime) -> tuple:
    """Use a validated snapshot, including an explicitly empty schedule."""
    for path in (_cache_path(), _BUNDLED):
        try:
            windows = _read(path, path.stat().st_mtime_ns)
        except (OSError, ValueError, RecursionError):
            continue
        for start, end, factor in windows:
            if start <= now < end:
                left = start.astimezone().strftime("%m/%d %H:%M")
                right = end.astimezone().strftime("%m/%d %H:%M")
                return (f"{factor}× promo {left}–{right}", f"{factor}× promo →{right}",
                        f"{factor}× →{right}")
        break
    return ()


def refresh() -> None:
    """Gate concurrent checks and preserve the last good snapshot on failure."""
    from urllib.request import urlopen
    from .cache import atomic_write_text, file_transaction

    try:
        path = _cache_path()
        with file_transaction(path, timeout=0):
            if path.exists() and 0 <= time.time() - path.stat().st_mtime < 86400:
                return
            with urlopen(_URL, timeout=4) as response:
                raw = response.read(_LIMIT + 1)
            _parse(raw)
            atomic_write_text(path, raw.decode("utf-8"), durable=False)
    except Exception:
        # A failed check can retry at the next six-hour update tick.
        pass
