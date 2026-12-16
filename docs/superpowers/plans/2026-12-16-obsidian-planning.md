# Planning from Obsidian on the iPad: implementation plan

> Slice 3 of `docs/superpowers/specs/2026-12-15-obsidian-parity-design.md`. Executed inline.

**Goal:** plan a recipe from Obsidian on the iPad and see it on `/meal-planner`.

**Architecture:** Obsidian only links to or embeds website pages; every change goes through the
existing ledger functions. No typed text is ever read as a plan. No plugin, unless the embed
proves clumsy on the real iPad.

## Measured before building (2026-12-16)

- `/meal-planner` sends no framing header, and no API token is configured, so an embedded
  planner loads and can write. It fits at 820 and 1180 px (Chromium).
- The planner asks for every recipe photo at once. With 285 photos the gateway answered 502 to
  many of them **and to `/api/cooking-availability`**. This is live, so it is fixed first.
- The existing "Add to Meal Plan" button works but sits in a folded box and opens three
  dropdowns. 468 recipes link to `http://…:5001` and 8 to `:8445`; all three origins answer.
- `.obsidian` settings and plugins do not reach the iPad from the mini. So the new button is a
  plain HTML link, which needs neither the Buttons plugin nor a snippet.

## Constraints

- Public address only through `lib/web_origin.web_origin()`.
- A week id is never shown to a person.
- Recipe notes are rewritten only through `lib/backup.write_note`, preview by default.
- An unchanged file is never rewritten: each write uploads to every device.

## Tasks

1. **Planner photos load when seen.** `templates/meal_planner.html` `renderRecipes`: an
   `IntersectionObserver` sets the background. Test: `tests/e2e/test_planner_library.py` counts
   image requests on load, and after scrolling.
2. **One-tap page.** `GET /add-to-meal-plan` opens with the next seven days by four slots,
   showing what is already planned; a tap posts `pick=<date> <slot>`. The old form stays folded
   below. The confirmation names the day, offers Undo and links back to the recipe.
   Tests: `tests/test_api_server.py`, `tests/e2e/test_plan_it.py`.
3. **Plan it button.** `note_buttons.plan_it(filename)` and `with_plan_button(text, filename)`;
   used by the template, so new and refreshed recipes have it. `/recipe/<name>` strips it.
   `scripts/add_plan_buttons.py` adds it to existing notes and repairs old addresses.
4. **Plan note.** `home_note` writes `Plan.md` (the embedded planner, with a browser link for
   when it is blank) and links it first on Home.
5. **Edited plan notes are put right.** `lib/generated_notes.restore_edited()`, called by the
   15-minute check: a ledger week's note whose meals no longer match is re-rendered, with a
   `.history` copy of anything typed. Text added without changing a meal is left alone. A note
   changed in the last 10 minutes is left alone (someone may be typing).
6. **Docs, vault-copy rehearsal, ship check.**

## Found on the real iPad (2026-12-16)

- The embed works in reading view; no plugin is needed.
- The first try answered 404: scripts wrote the portless address, which over Tailscale is
  Funnel. The default origin is now the `:8445` one.
- He asked for it to fill the screen, so the frame covers the note's pane.

## Needs the real iPad

Dragging, scrolling inside the frame, the keyboard, and links from the frame back to a recipe.
A test `Plan.md` is in the live vault for this. If it is clumsy: a small Obsidian plugin that
calls the same API.
