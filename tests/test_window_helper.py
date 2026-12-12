"""assert_same_window: one statement of the window rule for every slice."""
import pytest

from tests.e2e._window import assert_same_window, window_dates

W = window_dates("2026-12-11")


def test_the_window_is_the_start_and_six_more_days():
    assert W == ["2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14",
                 "2026-12-15", "2026-12-16", "2026-12-17"]


def test_a_matching_page_passes():
    assert_same_window("2026-12-11", on_screen=W,
                       in_data=["2026-12-12", "2026-12-15"], derived=["2026-12-12"])


@pytest.mark.parametrize("on_screen", [W[:6], W[1:] + ["2026-12-18"], list(reversed(W))])
def test_the_page_must_show_exactly_the_window_in_order(on_screen):
    with pytest.raises(AssertionError, match="on screen"):
        assert_same_window("2026-12-11", on_screen=on_screen,
                           in_data=["2026-12-12"], derived=["2026-12-12"])


@pytest.mark.parametrize("field", ["in_data", "derived"])
def test_a_date_outside_the_window_fails(field):
    args = {"in_data": ["2026-12-12"], "derived": ["2026-12-12"]}
    args[field] = ["2026-12-12", "2026-12-19"]
    with pytest.raises(AssertionError, match="2026-12-19"):
        assert_same_window("2026-12-11", on_screen=W, **args)


@pytest.mark.parametrize("field", ["in_data", "derived"])
def test_an_empty_side_fails_rather_than_passing_vacuously(field):
    args = {"in_data": ["2026-12-12"], "derived": ["2026-12-12"]}
    args[field] = []
    with pytest.raises(AssertionError, match="nothing"):
        assert_same_window("2026-12-11", on_screen=W, **args)
