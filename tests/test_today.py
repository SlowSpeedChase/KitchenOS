"""The one clock window code reads, and the test-only way to pin it."""
from datetime import date

import pytest

from lib import today as clock


def test_unpinned_is_the_real_day(monkeypatch):
    monkeypatch.delenv("KITCHENOS_TODAY", raising=False)
    assert clock.today() == date.today()
    assert clock.pinned() is None


def test_pinned_day_is_returned(monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
    assert clock.today() == date(2026, 12, 11)
    assert clock.pinned() == "2026-12-11"


def test_blank_means_unpinned(monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "  ")
    assert clock.pinned() is None
    assert clock.today() == date.today()


def test_a_bad_pin_fails_loudly(monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "next friday")
    with pytest.raises(ValueError, match="KITCHENOS_TODAY"):
        clock.today()
