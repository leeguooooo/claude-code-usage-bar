import io
import os
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from claude_statusbar import promotions as promo
from claude_statusbar.cache import file_transaction

START = datetime(2026, 12, 21, 19, tzinfo=timezone.utc)
END = datetime(2027, 1, 4, tzinfo=timezone.utc)
OFFER = b'[{"multiplier":2,"start":"2026-12-21T19:00:00Z","end":"2027-01-04T00:00:00Z"}]'


@pytest.fixture
def schedule(tmp_path, monkeypatch):
    bundled = tmp_path / "builtin.json"
    bundled.write_bytes(OFFER)
    cache = tmp_path / "cache.json"
    monkeypatch.setattr(promo, "_BUNDLED", bundled)
    monkeypatch.setattr(promo, "_cache_path", lambda: cache)
    return cache


def test_bundled_schedule():
    promo._parse(promo._BUNDLED.read_bytes())


def test_local_boundaries(schedule):
    tick = timedelta(seconds=1)
    assert not promo.labels(START - tick)
    labels = promo.labels(START)
    assert labels[0] == "🎁 2× usage · 13d 5h left"
    assert promo.labels(END - tick)[0] == "🎁 2× usage · <1m left"
    assert not promo.labels(END)
    schedule.write_bytes(b"bad cache")
    assert promo.labels(START) == labels


def test_background_refresh_and_withdrawal(schedule, monkeypatch):
    replies = [OFFER.replace(b'":2,', b'":3,'), b'[]']

    def fetch(url, timeout):
        assert url == promo._URL and timeout > 0
        return io.BytesIO(replies.pop(0))

    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    with file_transaction(schedule):
        promo.refresh()
        assert not schedule.exists()
    promo.refresh()
    assert promo.labels(START)[0].startswith("🎁 3×")
    promo.refresh()
    assert len(replies) == 1
    os.utime(schedule, (1, 1))
    promo.refresh()
    assert not promo.labels(START)


@pytest.mark.parametrize("reply", [
    None, b"{}", b"oops", b" " * 32768 + b"[]", b"[null]",
    OFFER.replace(b'":2,', b'":"bad",'), OFFER.replace(b'2027', b'2025'),
    OFFER.replace(b'Z', b''), OFFER[:-1] + b',' + OFFER[1:],
])
def test_keep_last_good(schedule, monkeypatch, reply):
    def fetch(*args, **kwargs):
        if reply is None:
            raise TimeoutError
        return io.BytesIO(reply)

    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    schedule.write_bytes(OFFER)
    os.utime(schedule, (1, 1))
    promo.refresh()
    assert schedule.read_bytes() == OFFER
    assert schedule.stat().st_mtime == 1


@pytest.mark.parametrize("lang,wide,short", [
    ("zh", "🎁 双倍额度 · 剩余 6天22小时", "🎁 2× 剩6天"),
    ("en", "🎁 2× usage · 6d 22h left", "🎁 2× 6d left"),
    ("vi", "🎁 Hạn mức ×2 · Còn 6 ngày 22 giờ", "🎁 ×2 còn 6 ngày"),
])
def test_localized_countdown(schedule, lang, wide, short):
    assert promo.labels(END - timedelta(days=6, hours=22), lang) == (wide, short)


@pytest.mark.parametrize("seconds,expected", [
    (86400, "1天"), (86399, "23小时59分钟"), (3600, "1小时"),
    (1800, "30分钟"), (60, "1分钟"), (59, "<1分钟"),
])
def test_final_day(schedule, seconds, expected):
    assert promo.labels(END - timedelta(seconds=seconds), "zh")[0] == f"🎁 双倍额度 · 剩余 {expected}"
