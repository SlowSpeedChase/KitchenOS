# tests/e2e/_golden_ui.py
"""Selectors the golden-flow tests share, so a renamed control is fixed once."""
IPAD_PORTRAIT = {"width": 820, "height": 1180}

PLANNER = "/meal-planner"
SHOPPING = "/current/shopping-list"

GRID = "#grid"
LIBRARY_SEARCH = "#search-input"
LIBRARY_CARD = "#recipe-list .recipe-card:not(.hidden)"
LIBRARY_CARD_MACROS = ".recipe-macros"
ASSIGN_BAR_OPEN = "#assign-bar:not([hidden])"
CARD = ".grid-card"
COOK_CARD = ".cook-card"
CARD_MENU = ".card-menu-btn"  # mouse only; under ?touch=1 it is hidden and tapping the card opens the sheet
TOTALS_KCAL = '.day-macros-line[data-macro="calories"]'
FREEZER_TAB = "#tab-freezer"
FREEZER_CHIP = "#freezer-tray .freezer-chip"

SHEET_MAKE_AGAIN = "Make again 👍"
SHEET_MOVE = "Move to another slot"
SHEET_COOKED = "Mark cooked 🍳"
SHEET_FREEZE_REST = "Freeze the rest"      # label continues " ❄️ (N)"

CONFIRM_COOKED = "This subtracts its ingredients from your inventory"
CONFIRM_FREEZE_REST = "Freeze the other"

SHOPPING_GENERATE = "button.gen"  # shown only for a week with no list yet; planning a meal builds the list on its own
SHOPPING_ROW = ".note li[data-row-id]"
SHOPPING_TICK = "input.tick-box"


def cell(day: str, meal: str) -> str:
    return f'.grid-cell[data-day="{day}"][data-meal="{meal}"]'


def totals(day: str) -> str:
    return f'.totals-cell[data-day="{day}"]'
