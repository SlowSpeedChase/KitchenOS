# Obsidian parity, slice 2: photos and Home

Spec: `docs/superpowers/specs/2026-12-15-obsidian-parity-design.md`. Done means: Home shows a
picture on every recipe card, on the iPad, with Wi-Fi off.

## Facts checked (2026-12-16)

- 489 recipes: 135 with a photo, 155 with a link to try, 199 with no link.
- Obsidian 1.15.1: a cards view takes any property as `image`, formulas included. Lists have
  `contains` but no `indexOf`, so an explicit order needs a formula.
- Headless sync carries `.svg` and `.base`.
- The vault's `hide-recipe-images` snippet hides every photo inside recipe notes.

## Parts

1. `lib/recipe_cards.py`: one drawn SVG per recipe without a photo, at
   `Recipes/Images/Cards/<recipe>.svg`. Found by name, so `banner` stays null and the recipe
   file is not edited. Removes the card when the recipe gains a photo or goes away.
2. `lib/home_note.py`: writes `Dashboards/Recipe Cards.base` (all views) and `Home.md`
   (embeds them). Planned meals, Cook Now, Quick and In Season are picked by the server, as a
   list of names per view. Quick and In Season change every day.
3. Refresh: `scripts/vault_sync.py check` (every 15 minutes). Unchanged files are not written.
4. `scripts/fetch_recipe_photos.py`: one-time photo download. Preview by default.
5. Buttons: `kitchenos://` in plan and shopping notes becomes the web page that does the job;
   `note_view` keeps turning it into a working button on the website.
   `scripts/fix_dead_buttons.py` updates existing notes.
6. Old dashboards move to `_Archive/dashboards/`. `KitchenOS Dashboard.canvas` stays as a
   one-card pointer to Home, because the Homepage plugin opens that path at startup on devices
   whose settings the server cannot change.

## Checks

Unit tests, then a copy of the real vault opened in the real Obsidian app, then the ship check.
