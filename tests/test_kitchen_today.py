"""Tests for the Kitchen Today home-page state and the generated-note renderer.

The point of this page is *recall* — it exists so a feature can't be forgotten —
so the tests that matter most are the ones proving a card still says something
useful when its data is missing, empty, or broken. A home page that 500s is worse
than the canvas it replaced.
"""

from datetime import date

import pytest

from lib import kitchen_today as kt
from lib import note_view


TODAY = date(2026, 7, 30)


def _recipe(name, added, **kw):
    base = {"name": name, "added": added, "ingredient_items": [], "cuisine": None,
            "protein": None, "dish_type": None, "nutrition_calories": None}
    base.update(kw)
    return base


class TestPlural:
    def test_singular_and_plural(self):
        assert kt._plural(1, "recipe") == "1 recipe"
        assert kt._plural(6, "recipe") == "6 recipes"

    def test_zero_is_plural(self):
        assert kt._plural(0, "item") == "0 items"

    def test_explicit_plural_form(self):
        assert kt._plural(2, "is", "are") == "2 are"


class TestArrivalWord:
    @pytest.mark.parametrize("iso,expected", [
        ("2026-07-30", "Today"),
        ("2026-07-29", "Yesterday"),
        ("2026-07-27", "Monday"),      # 3 days back, inside the weekday window
        ("2026-07-24", "Friday"),      # 6 days back, still a weekday name
    ])
    def test_recent_days_read_as_words(self, iso, expected):
        assert kt.arrival_word(iso, TODAY) == expected

    def test_a_week_out_falls_back_to_a_date(self):
        # Past 6 days a weekday name is ambiguous — "Thursday" could be either one.
        assert kt.arrival_word("2026-07-23", TODAY) == "Jul 23, 2026"

    def test_garbage_does_not_raise(self):
        assert kt.arrival_word("not-a-date", TODAY) == "Undated"


class TestDayWord:
    def test_today_tomorrow_and_weekday(self):
        assert kt._day_word("2026-07-30", TODAY) == "today"
        assert kt._day_word("2026-07-31", TODAY) == "tomorrow"
        assert kt._day_word("2026-08-02", TODAY) == "Sunday"

    def test_already_expired_reads_as_today_not_a_negative(self):
        assert kt._day_word("2026-07-20", TODAY) == "today"

    def test_missing_date_degrades(self):
        assert kt._day_word(None, TODAY) == "soon"


class TestCookCard:
    def test_leads_with_the_zero_shopping_count(self, monkeypatch):
        monkeypatch.setattr("lib.cook_now.generate", lambda **k: {"recipes": [
            {"recipe": "A", "coverage": 1.0, "missing": []},
            {"recipe": "B", "coverage": 1.0, "missing": []},
            {"recipe": "C", "coverage": 0.5, "missing": ["x"]},
        ]})
        card = kt._cook_card([], [], TODAY)
        assert card.line == "2 recipes need nothing you don't have"
        assert card.href == "/cook-now"

    def test_nothing_fully_covered_names_the_closest(self, monkeypatch):
        # A bare "0 recipes" reads as a broken feature; the closest thing is the
        # honest and more useful answer.
        monkeypatch.setattr("lib.cook_now.generate", lambda **k: {"recipes": [
            {"recipe": "Chili", "coverage": 0.8, "missing": ["beans", "cumin"]},
        ]})
        assert kt._cook_card([], [], TODAY).line == "closest is Chili — 2 items short"

    def test_empty_library_still_gives_a_line(self, monkeypatch):
        monkeypatch.setattr("lib.cook_now.generate", lambda **k: {"recipes": []})
        assert kt._cook_card([], [], TODAY).line == "see what's closest to cookable"


class TestRecentCard:
    def test_counts_only_the_recent_window(self):
        idx = [
            _recipe("Fresh", "2026-07-29"),
            _recipe("Also fresh", "2026-07-30"),
            _recipe("Stale", "2026-06-01"),
        ]
        card = kt._recent_card(idx, TODAY)
        assert card.line == "2 recipes added — newest today"
        assert card.href == "/recent"

    def test_falls_back_to_library_size_when_nothing_is_new(self):
        idx = [_recipe("Old", "2026-01-01"), _recipe("Older", "2025-01-01")]
        assert kt._recent_card(idx, TODAY).line == "2 recipes in the library"

    def test_undated_recipes_are_not_counted_as_new(self):
        assert kt._recent_card([_recipe("Mystery", None)], TODAY).line == \
            "1 recipe in the library"


class TestUseItUpCard:
    def test_expired_is_urgent_and_names_the_next_to_go(self, monkeypatch):
        monkeypatch.setattr("lib.use_it_up.generate", lambda **k: {"at_risk": [
            {"name": "ham", "status": "expired", "expires": "2026-07-29"},
            {"name": "lime", "status": "soon", "expires": "2026-07-31"},
        ]})
        card = kt._use_it_up_card([], [], TODAY)
        assert card.tone == "urgent"
        assert card.line == "1 item expired · lime goes tomorrow"

    def test_only_soon_is_not_urgent(self, monkeypatch):
        monkeypatch.setattr("lib.use_it_up.generate", lambda **k: {"at_risk": [
            {"name": "lime", "status": "soon", "expires": "2026-07-31"},
        ]})
        card = kt._use_it_up_card([], [], TODAY)
        assert card.tone == "normal"
        assert card.line == "lime goes tomorrow"

    def test_nothing_at_risk(self, monkeypatch):
        monkeypatch.setattr("lib.use_it_up.generate", lambda **k: {"at_risk": []})
        assert kt._use_it_up_card([], [], TODAY).line == "nothing expiring soon"


# Cook now · New recipes · Use it up · Today's prep · Plan the week.
# Asserted exactly, because the failure this guards against is a card
# silently vanishing from the page rather than degrading to a link.
HOME_CARDS = 5


class TestGatherIsFailSafe:
    """Every card degrades alone; none can take the page down."""

    def test_a_raising_builder_falls_back_to_a_tappable_link(self, monkeypatch):
        def boom(**k):
            raise RuntimeError("db is on fire")
        monkeypatch.setattr("lib.cook_now.generate", boom)
        monkeypatch.setattr("lib.use_it_up.generate", lambda **k: {"at_risk": []})

        cards = kt.gather(items=[], recipe_index=[], today=TODAY)
        cook = next(c for c in cards if c.href == "/cook-now")
        assert cook.line == "ranked by what's on hand"      # the fallback
        assert len(cards) == HOME_CARDS                     # page is intact

    def test_every_card_always_renders(self, monkeypatch):
        def boom(**k):
            raise RuntimeError("everything is broken")
        monkeypatch.setattr("lib.cook_now.generate", boom)
        monkeypatch.setattr("lib.use_it_up.generate", boom)
        monkeypatch.setattr("lib.serving_ledger.cooks_for_week", boom)

        cards = kt.gather(items=[], recipe_index=[], today=TODAY)
        assert len(cards) == HOME_CARDS
        assert all(c.href and c.title and c.line for c in cards)


class TestRenderHtml:
    def test_escapes_card_text(self):
        html = kt.render_html([kt.Card("🍳", "T", '<script>alert(1)</script>', "/x")])
        assert "<script>" not in html
        assert "&lt;script&gt;" in html

    def test_urgent_tone_reaches_the_markup(self):
        assert "today-card urgent" in kt.render_html(
            [kt.Card("⏳", "T", "gone off", "/review", tone="urgent")])
        assert "urgent" not in kt.render_html([kt.Card("🍳", "T", "fine", "/x")])


class TestRecentRecipes:
    def test_sorted_newest_first_and_undated_dropped(self):
        idx = [
            _recipe("Old", "2026-07-01"),
            _recipe("New", "2026-07-29"),
            _recipe("Undated", None),
        ]
        got = kt.recent_recipes(recipe_index=idx)
        assert [r["name"] for r in got] == ["New", "Old"]

    def test_limit_is_honoured(self):
        idx = [_recipe(f"R{i}", f"2026-07-{i:02d}") for i in range(1, 20)]
        assert len(kt.recent_recipes(recipe_index=idx, limit=5)) == 5

    def test_render_groups_by_day_and_escapes(self):
        html = kt.render_recent_html(
            [_recipe("Fish & <b>Chips</b>", "2026-07-29")], today=TODAY)
        assert "<h2>Yesterday</h2>" in html
        assert "&lt;b&gt;" in html
        assert "/recipe/Fish%20%26%20%3Cb%3EChips%3C/b%3E" in html

    def test_empty_says_so(self):
        assert "No recipes yet" in kt.render_recent_html([], today=TODAY)


class TestNoteView:
    def test_dead_kitchenos_button_becomes_an_http_button(self):
        """The single reason no shopping list existed between W27 and W31."""
        md = ("# Meal Plan\n\n```button\nname Generate Shopping List\ntype link\n"
              "action kitchenos://generate-shopping-list?week=2026-W31\n```\n")
        html = note_view.render(md, week="2026-W31")
        assert "kitchenos://" not in html
        assert '<button class="gen" data-week="2026-W31">' in html

    def test_dead_send_to_reminders_button_becomes_an_http_button(self):
        md = ("```button\nname Send to Reminders\ntype link\n"
              "action kitchenos://send-to-reminders?week=2026-W31\n```\n")
        html = note_view.render(md, week="2026-W31")
        assert "kitchenos://" not in html
        assert '<button class="remind" data-week="2026-W31">' in html

    def test_obsidian_only_button_renders_as_nothing(self):
        # A QuickAdd command has no web equivalent; a dead control is worse than
        # an absent one.
        md = ("```button\nname Add Ingredients\ntype command\n"
              "action QuickAdd: Add Ingredients to Shopping List\n```\n")
        assert note_view.render(md, week="2026-W31").strip() == ""

    def test_each_button_keeps_its_own_action(self):
        """Regression: all three buttons once rendered as 'Generate shopping list'.

        Dispatch used to fall back to the *page's* week whenever it couldn't parse
        an action, so every button in a note collapsed into the same one.
        """
        md = ("```button\nname Add Ingredients\ntype command\n"
              "action QuickAdd: Add Ingredients to Shopping List\n```\n\n"
              "```button\nname Send to Reminders\ntype link\n"
              "action kitchenos://send-to-reminders?week=2026-W31\n```\n")
        html = note_view.render(md, week="2026-W31")
        assert html.count("<button") == 1
        assert 'class="remind"' in html
        assert "Generate shopping list" not in html

    def test_unknown_kitchenos_action_is_dropped(self):
        md = "```button\naction kitchenos://self-destruct?week=2026-W31\n```\n"
        assert note_view.render(md, week="2026-W31").strip() == ""

    def test_button_week_comes_from_the_action_not_the_page(self):
        md = ("```button\naction kitchenos://send-to-reminders?week=2026-W25\n```\n")
        html = note_view.render(md, week="2026-W31")
        assert 'data-week="2026-W25"' in html

    def test_wikilinks_become_recipe_links(self):
        html = note_view.render("[[Chili Garlic Noodles]] x1")
        assert 'href="/recipe/Chili%20Garlic%20Noodles"' in html
        assert ">Chili Garlic Noodles<" in html

    def test_wikilink_alias_uses_the_label(self):
        html = note_view.render("[[2026-W27|Meal Plan]]")
        assert 'href="/recipe/2026-W27"' in html
        assert ">Meal Plan<" in html

    def test_task_state_is_rendered_faithfully(self):
        html = note_view.render("- [ ] milk\n- [x] eggs\n")
        assert '<li><span class="box">☐</span><span class="what">milk</span></li>' in html
        assert '<li class="done"><span class="box">☑</span><span class="what">eggs</span></li>' in html

    def test_h1_is_dropped_but_deeper_headings_survive(self):
        # The page supplies its own title; two competing H1s waste the first screen.
        html = note_view.render("# Shopping List\n## Items\n### Produce\n")
        assert "Shopping List" not in html
        assert "<h2>Items</h2>" in html
        assert "<h3>Produce</h3>" in html

    def test_note_content_cannot_inject_markup(self):
        html = note_view.render("- [ ] <img src=x onerror=alert(1)>")
        assert "<img" not in html
        assert "&lt;img" in html

    def test_unterminated_fence_still_renders(self):
        html = note_view.render("```button\naction kitchenos://"
                                "generate-shopping-list?week=2026-W31\n")
        assert 'data-week="2026-W31"' in html

    def test_unknown_syntax_survives_as_visible_text(self):
        # Falling through as a paragraph beats silently swallowing content.
        assert "<p>| a | b |</p>" in note_view.render("| a | b |")

    def test_blockquote_and_bullets(self):
        html = note_view.render("> Unassigned: 7\n- plain bullet\n")
        assert "<blockquote>Unassigned: 7</blockquote>" in html
        assert "<span>plain bullet</span>" in html


class TestPrepCard:
    """Today's prep, moved off the meal planner onto the home page.

    The load-bearing property is *speed*: `task_extractor.extract_tasks`
    regenerates a stale sidecar with an LLM classification pass, and this card
    runs on every home-page load. It reads the sidecar only when already fresh.
    """

    def _card(self, monkeypatch, cached, fresh=True):
        from lib import kitchen_today, task_extractor
        monkeypatch.setattr(task_extractor, "load_cached_tasks", lambda w: cached)
        monkeypatch.setattr(task_extractor, "_is_cache_fresh", lambda w, c: fresh)
        # Fails the test loudly rather than silently costing seconds.
        monkeypatch.setattr(task_extractor, "extract_tasks",
                            lambda *a, **k: pytest.fail(
                                "the home page must never regenerate the task sidecar"))
        return kitchen_today._prep_card(date(2026, 7, 31))   # a Friday

    def test_never_regenerates_the_sidecar(self, monkeypatch):
        """The whole reason this reads the cache directly."""
        card = self._card(monkeypatch, {"tasks": [
            {"day": "Friday", "text": "chop", "done": False},
        ]})
        assert "1 step today" in card.line

    def test_counts_today_and_get_ahead_separately(self, monkeypatch):
        card = self._card(monkeypatch, {"tasks": [
            {"day": "Friday", "text": "a", "done": False},
            {"day": "Friday", "text": "b", "done": False},
            {"day": "Sunday", "text": "c", "can_do_ahead": True, "done": False},
        ]})
        assert "2 steps today" in card.line
        assert "1 can be done ahead" in card.line

    def test_done_steps_do_not_count(self, monkeypatch):
        card = self._card(monkeypatch, {"tasks": [
            {"day": "Friday", "text": "a", "done": True},
            {"day": "Friday", "text": "b", "done": False},
        ]})
        assert "1 step today" in card.line

    def test_a_future_step_that_cannot_be_done_ahead_is_not_offered(self, monkeypatch):
        card = self._card(monkeypatch, {"tasks": [
            {"day": "Sunday", "text": "sear the steak", "can_do_ahead": False, "done": False},
        ]})
        assert card.line == "nothing to prep today"

    def test_a_stale_sidecar_says_so_rather_than_lying(self, monkeypatch):
        card = self._card(monkeypatch, {"tasks": [
            {"day": "Friday", "text": "a", "done": False},
        ]}, fresh=False)
        assert "refresh" in card.line
        assert card.href == "/prep"

    def test_no_sidecar_at_all(self, monkeypatch):
        card = self._card(monkeypatch, None)
        assert card.line == "nothing planned yet"

    def test_today_with_work_is_urgent_but_get_ahead_alone_is_not(self, monkeypatch):
        todays = self._card(monkeypatch, {"tasks": [
            {"day": "Friday", "text": "a", "done": False}]})
        ahead = self._card(monkeypatch, {"tasks": [
            {"day": "Sunday", "text": "b", "can_do_ahead": True, "done": False}]})
        assert todays.tone == "urgent"
        assert ahead.tone == "normal", "'you could' is not 'you must'"

    def test_the_card_is_on_the_home_page(self):
        from lib import kitchen_today
        cards = kitchen_today.gather(items=[], recipe_index=[], today=date(2026, 7, 31))
        prep = [c for c in cards if c.href == "/prep"]
        assert len(prep) == 1, "exactly one prep card"


class TestRenderPrepHtml:
    def _html(self, today=(), ahead=()):
        from lib import kitchen_today
        return kitchen_today.render_prep_html(
            {"day": "Friday", "week": "2026-W31", "today": list(today), "ahead": list(ahead)})

    def test_empty_says_so(self):
        assert "Nothing to prep" in self._html()

    def test_a_step_carries_its_recipe_so_it_is_attributable(self):
        """"Chill until ready to serve" is meaningless on its own."""
        html = self._html(today=[{"id": "x1", "text": "Chill until ready",
                                  "recipe": "Beef Kabobs", "day": "Friday"}])
        assert "Chill until ready" in html
        assert "Beef Kabobs" in html
        assert 'data-task-id="x1"' in html

    def test_step_text_is_escaped(self):
        html = self._html(today=[{"id": "x", "text": "<script>alert(1)</script>",
                                  "recipe": "R", "day": "Friday"}])
        assert "<script>alert" not in html
        assert "&lt;script&gt;" in html

    def test_done_steps_render_ticked(self):
        html = self._html(today=[{"id": "x", "text": "t", "recipe": "R",
                                  "day": "Friday", "done": True}])
        assert "task done" in html and "checked" in html

    def test_get_ahead_alone_still_offers_reminders(self):
        """Gating the button on today's steps left a dead end on exactly the day
        the get-ahead work is what you'd want queued."""
        html = self._html(ahead=[{"id": "a", "text": "t", "recipe": "R", "day": "Sunday"}])
        assert 'id="send-reminders"' in html
        assert 'data-scope="ahead"' in html
        assert "Send get-ahead" in html

    def test_today_takes_precedence_over_get_ahead(self):
        html = self._html(today=[{"id": "t", "text": "t", "recipe": "R", "day": "Friday"}],
                          ahead=[{"id": "a", "text": "a", "recipe": "R", "day": "Sunday"}])
        assert 'data-scope="today"' in html
        assert "Send today" in html


class TestPrepTasksForWindow:
    """Prep for a rolling window: two ISO weeks merged by date, owner week kept."""

    START = date(2026, 12, 11)  # Friday; the window is Dec 11-17, W50 and W51

    @staticmethod
    def _t(tid, day, ahead=True, done=False):
        return {"id": tid, "text": f"do {tid}", "recipe": "R", "day": day,
                "can_do_ahead": ahead, "done": done}

    def _run(self, monkeypatch, sidecars, planned=None, cached=None):
        from lib import task_extractor
        calls = []

        def fake_extract(week, force=False, cached_only=False):
            calls.append((week, force, cached_only))
            return {"week": week, "tasks": [dict(t) for t in sidecars.get(week, [])]}

        planned = planned if planned is not None else {"2026-W50", "2026-W51"}
        monkeypatch.setattr(task_extractor, "extract_tasks", fake_extract)
        monkeypatch.setattr(
            task_extractor, "load_cached_tasks",
            lambda week: ({"tasks": []} if week in (cached if cached is not None
                                                    else sidecars) else None))
        monkeypatch.setattr(kt, "_week_has_meals_on", lambda week, wanted: week in planned)
        return kt.prep_tasks_for_window(self.START), calls

    def test_two_weeks_merge_by_date_and_carry_week_and_date(self, monkeypatch):
        out, _ = self._run(monkeypatch, {
            "2026-W50": [self._t("a", "Friday", ahead=False), self._t("b", "Saturday")],
            "2026-W51": [self._t("c", "Monday"), self._t("d", "Wednesday")],
        })
        assert [(t["id"], t["week"], t["date"]) for t in out["today"]] == [
            ("a", "2026-W50", "2026-12-11")]
        assert [(t["id"], t["week"], t["date"]) for t in out["ahead"]] == [
            ("b", "2026-W50", "2026-12-12"), ("c", "2026-W51", "2026-12-14"),
            ("d", "2026-W51", "2026-12-16")]
        assert out["start"] == "2026-12-11"
        assert out["label"] == "Dec 11 - Dec 17, 2026"
        assert out["dates"][0] == "2026-12-11" and len(out["dates"]) == 7
        assert out["missing_weeks"] == []

    def test_the_same_task_id_in_both_weeks_stays_two_rows(self, monkeypatch):
        out, _ = self._run(monkeypatch, {
            "2026-W50": [self._t("same", "Saturday")],
            "2026-W51": [self._t("same", "Tuesday")],
        })
        assert [(t["id"], t["week"]) for t in out["ahead"]] == [
            ("same", "2026-W50"), ("same", "2026-W51")]

    def test_a_past_weekday_of_the_first_week_is_excluded(self, monkeypatch):
        out, _ = self._run(monkeypatch, {
            "2026-W50": [self._t("old", "Wednesday"), self._t("keep", "Sunday")],
            "2026-W51": [],
        })
        assert [t["id"] for t in out["ahead"]] == ["keep"]

    def test_a_task_after_the_window_in_the_second_week_is_excluded(self, monkeypatch):
        out, _ = self._run(monkeypatch, {
            "2026-W50": [],
            "2026-W51": [self._t("in", "Thursday"), self._t("late", "Friday")],
        })
        assert [t["id"] for t in out["ahead"]] == ["in"]

    def test_get_ahead_needs_can_do_ahead_but_today_does_not(self, monkeypatch):
        out, _ = self._run(monkeypatch, {
            "2026-W50": [self._t("now", "Friday", ahead=False),
                         self._t("later", "Saturday", ahead=False)],
            "2026-W51": [],
        })
        assert [t["id"] for t in out["today"]] == ["now"]
        assert out["ahead"] == []

    def test_a_planned_week_without_a_sidecar_is_missing(self, monkeypatch):
        out, _ = self._run(monkeypatch, {"2026-W50": [self._t("a", "Saturday")]})
        assert out["missing_weeks"] == ["2026-W51"]

    def test_an_unplanned_week_without_a_sidecar_is_not_missing(self, monkeypatch):
        out, _ = self._run(monkeypatch, {"2026-W50": []}, planned={"2026-W50"})
        assert out["missing_weeks"] == []

    def test_extract_tasks_is_never_forced(self, monkeypatch):
        _, calls = self._run(monkeypatch, {"2026-W50": [], "2026-W51": []})
        assert {w for w, _, _ in calls} == {"2026-W50", "2026-W51"}
        assert all(force is False for _, force, _ in calls)

    def test_extract_tasks_is_always_asked_for_the_cache_only_answer(self, monkeypatch):
        _, calls = self._run(monkeypatch, {"2026-W50": [], "2026-W51": []})
        assert calls and all(cached_only is True for _, _, cached_only in calls)


class TestRenderPrepWindowHtml:
    PREP = {
        "start": "2026-12-11", "label": "Dec 11 - Dec 17, 2026",
        "dates": [f"2026-12-{d}" for d in range(11, 18)],
        "today": [], "missing_weeks": [],
        "ahead": [{"id": "x", "text": "t", "recipe": "R", "day": "Tuesday",
                   "week": "2026-W51", "date": "2026-12-15"}],
    }

    def test_rows_carry_week_and_date(self):
        html = kt.render_prep_html(self.PREP, window=True)
        assert 'data-task-id="x"' in html
        assert 'data-week="2026-W51"' in html and 'data-date="2026-12-15"' in html

    def test_window_mode_has_no_reminders_button_and_lists_its_dates(self):
        html = kt.render_prep_html(self.PREP, window=True)
        assert "send-reminders" not in html
        assert 'data-dates="2026-12-11,2026-12-12' in html

    def test_week_mode_rows_have_no_week_attribute_and_keep_the_button(self):
        html = kt.render_prep_html(
            {"day": "Friday", "week": "2026-W31", "today": [],
             "ahead": [{"id": "a", "text": "t", "recipe": "R", "day": "Sunday"}]})
        assert "data-week" not in html and "send-reminders" in html

    def test_missing_weeks_show_a_hint_that_never_shows_the_week_id(self):
        html = kt.render_prep_html({**self.PREP, "missing_weeks": ["2026-W51"]}, window=True)
        assert "built yet" in html and "/prep" in html
        assert "2026-W51" not in html.replace('data-week="2026-W51"', "")

    def test_empty_window_says_so_without_claiming_steps_are_done(self):
        html = kt.render_prep_html({**self.PREP, "ahead": []}, window=True)
        assert "Nothing to prep" in html
        assert "done" not in html  # done rows still render, so it can never apply

    def test_the_mode_is_explicit_not_guessed_from_the_dict(self):
        """A week-view dict that happens to carry ``dates`` stays a week view."""
        html = kt.render_prep_html({**self.PREP, "day": "Friday"})
        assert 'id="window"' not in html and "send-reminders" in html
        assert 'id="window"' in kt.render_prep_html(self.PREP, window=True)

    def test_the_hint_is_true_for_ledger_and_markdown_weeks(self):
        html = kt.render_prep_html({**self.PREP, "missing_weeks": ["2026-W51"]}, window=True)
        assert "plan change" not in html  # a markdown week is not built by that
        assert 'href="/prep"' in html

    def test_unreadable_weeks_say_which_days_could_not_be_read(self):
        html = kt.render_prep_html(
            {**self.PREP, "unreadable": ["Dec 14 - Dec 17"]}, window=True)
        assert "couldn" in html and "Dec 14 - Dec 17" in html
        assert "2026-W51" not in html.replace('data-week="2026-W51"', "")

    def test_first_heading_says_today_only_when_start_is_today(self, monkeypatch):
        monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
        row = {"id": "t", "text": "t", "recipe": "R", "day": "Friday",
               "week": "2026-W50", "date": "2026-12-11"}
        prep = {**self.PREP, "today": [row]}
        assert "<h2>Today · Friday</h2>" in kt.render_prep_html(prep, window=True)
        monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-10")
        html = kt.render_prep_html(prep, window=True)
        assert "<h2>Fri Dec 11</h2>" in html and "Today" not in html

    def test_dates_are_formatted_without_platform_specific_strftime(self):
        row = {"id": "t", "text": "t", "recipe": "R", "day": "Tuesday",
               "week": "2026-W51", "date": "2026-12-05"}
        html = kt.render_prep_html({**self.PREP, "ahead": [row]}, window=True)
        assert "Sat Dec 5" in html and "Dec 05" not in html

    def test_data_is_escaped(self):
        bad = {**self.PREP, "ahead": [{**self.PREP["ahead"][0],
                                       "id": '"><b>', "week": '"><i>', "date": '"><u>'}]}
        html = kt.render_prep_html(bad, window=True)
        assert "<b>" not in html and "<i>" not in html and "<u>" not in html


class TestPrepWindowWithoutAModel:
    """The function's own promise: cached sidecar, else heuristic, never a model."""

    def test_outside_any_request_no_model_is_called_and_nothing_is_written(
            self, tmp_vault, monkeypatch):
        from lib import task_extractor
        from tests.test_task_extractor import SAMPLE_PLAN, SAMPLE_RECIPE

        monkeypatch.delenv("KITCHENOS_NO_LLM", raising=False)
        (tmp_vault / "Meal Plans").mkdir()
        (tmp_vault / "Recipes").mkdir()
        (tmp_vault / "Meal Plans" / "2026-W18.md").write_text(SAMPLE_PLAN)
        (tmp_vault / "Recipes" / "Test Pasta.md").write_text(SAMPLE_RECIPE)
        from lib import shopping_list_generator
        monkeypatch.setattr(shopping_list_generator, "RECIPES_PATH", tmp_vault / "Recipes")
        monkeypatch.setattr(shopping_list_generator, "MEAL_PLANS_PATH", tmp_vault / "Meal Plans")

        def boom(*a, **k):
            raise AssertionError("a model or a write was reached")

        monkeypatch.setattr(task_extractor, "_classify_with_claude", boom)
        monkeypatch.setattr(task_extractor, "_classify_with_ollama", boom)
        monkeypatch.setattr(task_extractor, "_save_sidecar", boom)

        from flask import has_request_context
        assert not has_request_context()

        out = kt.prep_tasks_for_window(date(2026, 4, 27))

        assert [t["recipe"] for t in out["today"]] == ["Test Pasta"] * len(out["today"]) > []
        assert out["missing_weeks"] == ["2026-W18"]
        assert not (tmp_vault / "Meal Plans" / "2026-W18.tasks.json").exists()


class TestPrepWindowAcrossTheYear:
    """2026-12-30 + 6 days spans ISO 2026-W53 (Wed-Sun) and 2027-W01 (Mon-Tue)."""

    START = date(2026, 12, 30)

    @staticmethod
    def _t(tid, day):
        return {"id": tid, "text": tid, "recipe": "R", "day": day,
                "can_do_ahead": True, "done": False}

    def _run(self, monkeypatch, sidecars):
        from lib import task_extractor
        asked = []

        def fake_extract(week, force=False, cached_only=False):
            asked.append(week)
            return {"week": week, "tasks": [dict(t) for t in sidecars.get(week, [])]}

        monkeypatch.setattr(task_extractor, "extract_tasks", fake_extract)
        monkeypatch.setattr(task_extractor, "load_cached_tasks", lambda w: {"tasks": []})
        monkeypatch.setattr(kt, "_week_has_meals_on", lambda week, wanted: True)
        return kt.prep_tasks_for_window(self.START), asked

    def test_tasks_map_to_the_right_dates_and_weeks(self, monkeypatch):
        days53 = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        days01 = days53
        out, asked = self._run(monkeypatch, {
            "2026-W53": [self._t(f"a-{d}", d) for d in days53],
            "2027-W01": [self._t(f"b-{d}", d) for d in days01],
        })
        assert asked == ["2026-W53", "2027-W01"]
        rows = [(t["id"], t["week"], t["date"]) for t in out["today"] + out["ahead"]]
        assert rows == [
            ("a-Wednesday", "2026-W53", "2026-12-30"),
            ("a-Thursday", "2026-W53", "2026-12-31"),
            ("a-Friday", "2026-W53", "2027-01-01"),
            ("a-Saturday", "2026-W53", "2027-01-02"),
            ("a-Sunday", "2026-W53", "2027-01-03"),
            ("b-Monday", "2027-W01", "2027-01-04"),
            ("b-Tuesday", "2027-W01", "2027-01-05"),
        ]
        assert out["dates"][0] == "2026-12-30" and out["dates"][-1] == "2027-01-05"

    def test_monday_and_tuesday_of_w53_and_wednesday_on_of_w01_are_excluded(self, monkeypatch):
        out, _ = self._run(monkeypatch, {
            "2026-W53": [self._t("mon", "Monday"), self._t("tue", "Tuesday")],
            "2027-W01": [self._t(f"w-{d}", d) for d in
                         ("Wednesday", "Thursday", "Friday", "Saturday", "Sunday")],
        })
        assert out["today"] == [] and out["ahead"] == []


class TestPrepWindowWeeksWithMeals:
    """missing_weeks = meals in the window and no sidecar, ledger or markdown owned."""

    @pytest.fixture(autouse=True)
    def _no_extraction(self, monkeypatch):
        from lib import task_extractor
        monkeypatch.setattr(task_extractor, "extract_tasks",
                            lambda week, force=False, cached_only=False: {"tasks": []})

    @staticmethod
    def _markdown_plan(tmp_vault):
        from tests.test_task_extractor import SAMPLE_PLAN
        (tmp_vault / "Meal Plans").mkdir(exist_ok=True)
        (tmp_vault / "Meal Plans" / "2026-W18.md").write_text(SAMPLE_PLAN)  # Mon Apr 27 dinner

    def test_a_ledger_week_with_meals_and_no_sidecar_is_missing(self, tmp_db, tmp_vault):
        from lib import serving_ledger as sl
        cook = sl.create_cook(recipe="Beef Bowl", week="2026-W31", servings_produced=2.0)
        sl.add_placement(cook["id"], "slot", 1.0, date="2026-08-01", meal="dinner")
        out = kt.prep_tasks_for_window(date(2026, 7, 28))
        assert out["missing_weeks"] == ["2026-W31"]

    def test_a_ledger_week_with_meals_only_outside_the_window_is_not(self, tmp_db, tmp_vault):
        from lib import serving_ledger as sl
        cook = sl.create_cook(recipe="Beef Bowl", week="2026-W31", servings_produced=2.0)
        sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-28", meal="dinner")
        out = kt.prep_tasks_for_window(date(2026, 7, 30))  # Thu Jul 30 - Wed Aug 5
        assert out["missing_weeks"] == []

    def test_a_markdown_week_with_meals_and_no_sidecar_is_missing(self, tmp_db, tmp_vault):
        self._markdown_plan(tmp_vault)
        out = kt.prep_tasks_for_window(date(2026, 4, 27))
        assert out["missing_weeks"] == ["2026-W18"]

    def test_a_week_with_a_sidecar_is_not_missing(self, tmp_db, tmp_vault):
        self._markdown_plan(tmp_vault)
        (tmp_vault / "Meal Plans" / "2026-W18.tasks.json").write_text(
            '{"week": "2026-W18", "tasks": []}')
        out = kt.prep_tasks_for_window(date(2026, 4, 27))
        assert out["missing_weeks"] == []

    def test_a_week_with_no_meals_in_the_window_is_not_missing(self, tmp_db, tmp_vault):
        self._markdown_plan(tmp_vault)  # the only meal is Monday Apr 27
        out = kt.prep_tasks_for_window(date(2026, 4, 28))  # Tue Apr 28 - Mon May 4
        assert out["missing_weeks"] == []

    def test_the_check_never_builds_the_print_packet(self, tmp_db, tmp_vault, monkeypatch):
        from lib import print_week, window_view
        self._markdown_plan(tmp_vault)

        def boom(*a, **k):
            raise AssertionError("the whole print packet was built")

        monkeypatch.setattr(print_week, "build_window_packet", boom)
        monkeypatch.setattr(window_view, "window_payload", boom)
        assert kt.prep_tasks_for_window(date(2026, 4, 27))["missing_weeks"] == ["2026-W18"]


class TestPrepWindowMalformedWeek:
    def test_one_unreadable_week_leaves_the_other_and_says_so(self, monkeypatch):
        from lib import task_extractor

        def fake_extract(week, force=False, cached_only=False):
            if week == "2026-W51":
                raise ValueError("malformed plan")
            return {"week": week, "tasks": [{"id": "ok", "text": "t", "recipe": "R",
                                             "day": "Saturday", "can_do_ahead": True}]}

        monkeypatch.setattr(task_extractor, "extract_tasks", fake_extract)
        monkeypatch.setattr(task_extractor, "load_cached_tasks", lambda w: {"tasks": []})
        monkeypatch.setattr(kt, "_week_has_meals_on", lambda week, wanted: True)

        out = kt.prep_tasks_for_window(date(2026, 12, 11))

        assert [t["id"] for t in out["ahead"]] == ["ok"]
        assert out["unreadable"] == ["Dec 14 - Dec 17"]
        assert out["missing_weeks"] == []


class TestPrepWindowWrongShapeSidecar:
    """A sidecar that is valid JSON but the wrong shape marks the week unreadable."""

    @pytest.mark.parametrize("payload", [
        ["a", "list"],
        {"tasks": 5},
        {"tasks": ["not a dict"]},
    ])
    def test_wrong_shape_is_unreadable_not_a_500(self, monkeypatch, caplog, payload):
        from lib import task_extractor

        def fake_extract(week, force=False, cached_only=False):
            if week == "2026-W51":
                return payload
            return {"week": week, "tasks": [{"id": "ok", "text": "t", "recipe": "R",
                                             "day": "Saturday", "can_do_ahead": True}]}

        monkeypatch.setattr(task_extractor, "extract_tasks", fake_extract)
        monkeypatch.setattr(task_extractor, "load_cached_tasks", lambda w: {"tasks": []})
        monkeypatch.setattr(kt, "_week_has_meals_on", lambda week, wanted: True)

        with caplog.at_level("ERROR"):
            out = kt.prep_tasks_for_window(date(2026, 12, 11))

        assert [t["id"] for t in out["ahead"]] == ["ok"]
        assert out["unreadable"] == ["Dec 14 - Dec 17"]
        assert out["missing_weeks"] == []
        assert "2026-W51" in caplog.text

    def test_a_failed_read_is_logged_with_a_trace(self, monkeypatch, caplog):
        from lib import task_extractor

        def boom(week, force=False, cached_only=False):
            raise ValueError("malformed plan")

        monkeypatch.setattr(task_extractor, "extract_tasks", boom)
        monkeypatch.setattr(task_extractor, "load_cached_tasks", lambda w: {"tasks": []})
        monkeypatch.setattr(kt, "_week_has_meals_on", lambda week, wanted: True)
        with caplog.at_level("ERROR"):
            kt.prep_tasks_for_window(date(2026, 12, 11))
        assert any(r.exc_info for r in caplog.records)


class TestImportFailures:
    def _write(self, tmp_path, items):
        import json
        p = tmp_path / "dead_letter.json"
        p.write_text(json.dumps(items))
        return p

    def test_reads_url_date_and_short_reason_newest_first(self, tmp_path):
        p = self._write(tmp_path, [
            {"url": "https://a.example/1", "error": "old failure",
             "dead_lettered_at": "2026-07-01T06:00:00"},
            {"url": "https://b.example/2",
             "error": "Instagram refused the Reel\n" + "x" * 500,
             "dead_lettered_at": "2026-07-29T06:00:00"},
        ])
        got = kt.import_failures(p)
        assert [g["url"] for g in got] == ["https://b.example/2",
                                           "https://a.example/1"]
        assert got[0]["date"] == "2026-07-29"
        assert len(got[0]["reason"]) <= 160
        assert "\n" not in got[0]["reason"]

    @pytest.mark.parametrize("content", [None, "", "{not json", "{}", "[1, 2]",
                                         '[{"error": "no url"}]'])
    def test_missing_or_malformed_file_is_empty_not_an_error(
            self, tmp_path, content):
        p = tmp_path / "dead_letter.json"
        if content is not None:
            p.write_text(content)
        assert kt.import_failures(p) == []

    def test_unreadable_path_is_empty(self, tmp_path):
        assert kt.import_failures(tmp_path) == []  # a directory

    def test_section_is_absent_when_there_is_nothing(self):
        assert kt.render_import_failures_html([], today=TODAY) == ""

    def test_section_escapes_everything(self):
        html = kt.render_import_failures_html(
            [{"url": 'https://x.example/"><script>alert(1)</script>',
              "reason": "<img src=x onerror=1>", "date": "2026-07-29"}],
            today=TODAY)
        assert "Couldn" in html and "import" in html
        assert "<script>" not in html and "<img" not in html
        assert "&lt;script&gt;" in html
        assert "Yesterday" in html


class TestRecentRouteImportFailures:
    @pytest.fixture
    def client(self, monkeypatch):
        import api_server
        monkeypatch.setattr(kt, "recent_recipes", lambda *a, **k: [])
        with api_server.app.test_client() as c:
            yield c

    def test_recent_lists_failures_from_the_configured_batch_logs(
            self, client, monkeypatch, tmp_path):
        import json
        (tmp_path / "dead_letter.json").write_text(json.dumps([
            {"url": "https://www.instagram.com/reel/zzz/",
             "error": "Instagram refused the Reel <b>x</b>",
             "dead_lettered_at": "2026-07-29T06:00:00"}]))
        monkeypatch.setenv("KITCHENOS_BATCH_LOGS", str(tmp_path))
        body = client.get("/recent").get_data(as_text=True)
        assert "instagram.com/reel/zzz" in body
        assert "Instagram refused the Reel" in body
        assert "&lt;b&gt;x&lt;/b&gt;" in body
        assert "<!--FAILED-->" not in body

    def test_recent_has_no_section_without_failures(
            self, client, monkeypatch, tmp_path):
        monkeypatch.setenv("KITCHENOS_BATCH_LOGS", str(tmp_path))
        body = client.get("/recent").get_data(as_text=True)
        assert "failed-h" not in body

    def test_recent_survives_a_malformed_file(self, client, monkeypatch, tmp_path):
        (tmp_path / "dead_letter.json").write_text("{oops")
        monkeypatch.setenv("KITCHENOS_BATCH_LOGS", str(tmp_path))
        assert client.get("/recent").status_code == 200


class TestImportFailuresFixRound1:
    def test_urls_in_the_reason_are_masked(self, tmp_path):
        import json
        p = tmp_path / "dead_letter.json"
        p.write_text(json.dumps([{
            "url": "https://a.example/1",
            "error": "403 fetching https://cdn.example/x?token=SECRET123 failed",
            "dead_lettered_at": "2026-07-29T06:00:00"}]))
        got = kt.import_failures(p)
        assert "SECRET123" not in got[0]["reason"]
        assert "[link]" in got[0]["reason"]

    def test_urls_the_library_already_has_are_hidden(self, tmp_path):
        import json
        p = tmp_path / "dead_letter.json"
        p.write_text(json.dumps([
            {"url": "https://a.example/1/", "error": "x"},
            {"url": "https://b.example/2", "error": "x"}]))
        got = kt.import_failures(p, known_urls={"https://a.example/1"})
        assert [g["url"] for g in got] == ["https://b.example/2"]

    def test_copy_is_true_for_each_kind_of_entry(self):
        html = kt.render_import_failures_html([
            {"url": "https://new.example", "reason": "r", "date": "2026-07-29",
             "flagged": True},
            {"url": "https://old.example", "reason": "r", "date": "2026-07-29",
             "flagged": None},
            {"url": "https://unflagged.example", "reason": "r",
             "date": "2026-07-29", "flagged": False},
        ], today=TODAY)
        assert "Each is flagged" not in html
        assert html.count("Flagged in Reminders") == 1
        assert "already checked off" in html and "add the link again" in html.lower()
        assert "could not be flagged" in html

    def test_flag_value_is_read_from_the_record(self, tmp_path):
        import json
        p = tmp_path / "dead_letter.json"
        p.write_text(json.dumps([
            {"url": "https://a", "flagged": True},
            {"url": "https://b", "flagged": False},
            {"url": "https://c"}]))
        by = {g["url"]: g["flagged"] for g in kt.import_failures(p)}
        assert by == {"https://a": True, "https://b": False, "https://c": None}

    def test_recent_route_hides_a_url_already_in_the_library(
            self, monkeypatch, tmp_path):
        import json
        import api_server
        from lib import recipe_index
        (tmp_path / "dead_letter.json").write_text(json.dumps([
            {"url": "https://have.example/r", "error": "x",
             "dead_lettered_at": "2026-07-29T06:00:00"},
            {"url": "https://missing.example/r", "error": "x",
             "dead_lettered_at": "2026-07-29T06:00:00"}]))
        monkeypatch.setenv("KITCHENOS_BATCH_LOGS", str(tmp_path))
        monkeypatch.setattr(recipe_index, "get_recipe_index", lambda *a, **k: [
            {"name": "Have", "added": "2026-07-29",
             "source_url": "https://have.example/r"}])
        with api_server.app.test_client() as c:
            body = c.get("/recent").get_data(as_text=True)
        assert "missing.example" in body
        assert "have.example" not in body
