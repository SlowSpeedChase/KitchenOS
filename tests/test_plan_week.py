"""Tests for the /plan-week command center."""

import pytest

from datetime import date

from lib import plan_week

T = {"calories": 2300, "protein": 190, "carbs": 228, "fat": 70}


def _slots(**kw):
    return {m: kw.get(m, []) for m in ("breakfast", "lunch", "snack", "dinner")}


def _r(name):
    return {"name": name, "kind": "recipe", "servings": 1}


class TestWeekMath:
    def test_shift_week_roundtrips(self):
        assert plan_week.shift_week(plan_week.shift_week("2026-W31", 1), -1) == "2026-W31"

    def test_shift_week_crosses_year(self):
        # W01 minus one lands in the prior year's last week.
        prev = plan_week.shift_week("2026-W01", -1)
        assert prev.startswith("2025-W5")  # W52 or W53

    def test_default_week_is_next_week(self):
        # 2026-07-30 is a Thursday in W31; +7 days → W32.
        assert plan_week.default_week(date(2026, 7, 30)) == "2026-W32"


class TestRenderPlanCenter:
    def _packet(self):
        return {
            "week": "2026-W32", "targets": T,
            "days": [
                {"day": "Monday", "date": "2026-08-03",
                 "slots": _slots(breakfast=[_r("Oats")], dinner=[_r("Beef Bowl")]),
                 "macros": {"calories": 2180, "protein": 184, "carbs": 210, "fat": 66},
                 "incomplete": False},
                {"day": "Tuesday", "date": "2026-08-04",
                 "slots": _slots(), "macros": None, "incomplete": False},
            ],
        }

    @pytest.mark.parametrize("base", ["https://ko.example", "https://chases-mac-mini.taila69703.ts.net"])
    def test_planned_week_shows_status_and_actions(self, base):
        html = plan_week.render_plan_center_html(
            "2026-W32", self._packet(), T, base, "2026-W31", "2026-W33")
        assert "Plan your week" in html
        # three actions, each linking to the right surface for the week
        assert f"{base}/meal-planner?week=2026-W32" in html
        assert f"{base}/nutrition-review" in html
        assert f"{base}/print/week?week=2026-W32" in html
        # per-day status: protein vs target + prev/next nav
        assert "184/190g protein" in html
        assert "plan-week?week=2026-W31" in html and "plan-week?week=2026-W33" in html

    def test_empty_week_shows_start_hint(self):
        html = plan_week.render_plan_center_html(
            "2026-W40", None, T, "", "2026-W39", "2026-W41")
        assert "empty" in html.lower()
        assert "meal-planner?week=2026-W40" in html  # still offers the fill action


_WEEK_GOLDEN = "<h1>Plan your week</h1><div class='weeknav'><a href='https://ko.example/plan-week?week=2026-W31'>← Jul 27 - Aug 2</a><span class='cur'>Aug 3 - Aug 9, 2026</span><a href='https://ko.example/plan-week?week=2026-W33'>Aug 10 - Aug 16 →</a></div><p class='targets'>Daily target: <strong>190g</strong> protein · <strong>2300</strong> kcal</p><p class='lead'>1/7 days have meals. Fill the gaps, then print.</p><section class='status-wrap'><table class='status'><tbody><tr><td class='day'>Monday</td><td class='dots some' title='2/4 slots filled'>●○○●</td><td class='macro'><span class='p ok'>184/190g protein</span></td></tr><tr><td class='day'>Tuesday</td><td class='dots empty' title='0/4 slots filled'>○○○○</td><td class='macro'><span class='p empty'>—</span></td></tr></tbody></table></section><div class='actions'><a class='action fill' href='https://ko.example/meal-planner?week=2026-W32'><span class='n'>1</span><span class='t'>🍳 Fill the week</span><span class='d'>drag recipes on, or tap a blank slot → suggest (hits your macros)</span></a><a class='action macros' href='https://ko.example/nutrition-review'><span class='n'>2</span><span class='t'>🥗 Review nutrition</span><span class='d'>fix any weak recipe macros so the numbers are trustworthy</span></a><a class='action print' href='https://ko.example/print/week?week=2026-W32'><span class='n'>3</span><span class='t'>🖨️ Print the week</span><span class='d'>one page for the fridge: plan, macros, shopping, prep</span></a></div>"


class TestWindowRender:
    def _packet(self):
        days = [{"day": "Friday", "date": "2026-07-31",
                 "slots": _slots(dinner=[_r("Beef Bowl")]),
                 "macros": {"calories": 650, "protein": 48, "carbs": 30, "fat": 12},
                 "incomplete": False}]
        for i in range(1, 7):
            days.append({"day": "X", "date": f"2026-08-0{i}", "slots": _slots(),
                         "macros": None, "incomplete": False})
        return {"week": None, "targets": T, "days": days}

    def _html(self):
        start = date(2026, 7, 31)
        return plan_week.render_plan_center_html(
            "2026-W31", self._packet(), T, "https://ko.example", "", "",
            nav=plan_week.window_nav_html(start, "https://ko.example", "Jul 31 - Aug 6, 2026"),
            print_href="/print/week?start=2026-07-31", dated_rows=True)

    def test_seven_dated_rows_in_order(self):
        import re
        assert re.findall(r"data-date='([\d-]+)'", self._html()) == [
            f"2026-0{m}-{d:02d}" for m, d in
            [(7, 31), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 6)]]

    def test_label_arrows_and_cross_links(self):
        html = self._html()
        assert "Jul 31 - Aug 6, 2026" in html
        assert "https://ko.example/plan-week?start=2026-07-24" in html
        assert "https://ko.example/plan-week?start=2026-08-07" in html
        assert "plan-week?start=today" in html and "Today" in html
        assert "https://ko.example/plan-week?week=2026-W31" in html and "Whole week" in html
        assert "https://ko.example/print/week?start=2026-07-31" in html
        assert "print/week?week=" not in html

    def test_week_render_is_unchanged_without_new_arguments(self):
        packet = TestRenderPlanCenter._packet(None)
        html = plan_week.render_plan_center_html(
            "2026-W32", packet, T, "https://ko.example", "2026-W31", "2026-W33")
        assert "data-date" not in html and "Next 7 days" not in html
        assert "/print/week?week=2026-W32" in html
        assert html == _WEEK_GOLDEN


class TestWeekNavIsHumanReadable:
    """REGRESSION: the nav rendered three raw week ids and no dates.

    This page defaults to *next* week, so "2026-W32" in the middle told you
    neither when it is nor that you'd been moved forward.
    """

    def test_nav_shows_date_ranges_not_ids(self):
        html = plan_week.render_plan_center_html(
            "2026-W32", None, T, "https://ko.example", "2026-W31", "2026-W33")
        assert "Jul 27 - Aug 2" in html      # prev
        assert "Aug 3 - Aug 9" in html       # current
        assert "Aug 10 - Aug 16" in html     # next

    def test_ids_stay_in_the_hrefs(self):
        """The id is the key — it must still address the page."""
        html = plan_week.render_plan_center_html(
            "2026-W32", None, T, "https://ko.example", "2026-W31", "2026-W33")
        assert "plan-week?week=2026-W31" in html
        assert "plan-week?week=2026-W33" in html

    def test_no_bare_week_id_is_rendered_as_text(self):
        html = plan_week.render_plan_center_html(
            "2026-W32", None, T, "https://ko.example", "2026-W31", "2026-W33")
        assert ">2026-W32<" not in html
        assert "← 2026-W31" not in html


class TestWindowNavBounds:
    def test_latest_start_omits_the_next_arrow(self):
        html = plan_week.window_nav_html(date(9999, 12, 25), "", "label")
        assert "Next 7 days" not in html
        assert "Previous 7 days" in html and "start=9999-12-18" in html

    def test_earliest_start_omits_the_previous_arrow(self):
        html = plan_week.window_nav_html(date(1, 1, 3), "", "label")
        assert "Previous 7 days" not in html
        assert "Next 7 days" in html
