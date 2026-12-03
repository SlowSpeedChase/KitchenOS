"""Generated rows whose display text does not re-parse to their own ingredient."""

import pytest

from lib import paths
from lib.apple_integration import shopping
from lib.apple_integration.models import SourceUnavailable
from lib.shopping_note import _encode, _METADATA, read_shopping_note, save_shopping_note

WEEK = "2026-W49"


@pytest.fixture
def note(tmp_db, tmp_vault):
    paths.shopping_lists_dir().mkdir(parents=True, exist_ok=True)
    amount = {"amount": 5, "unit": "stalks"}
    save_shopping_note(WEEK, [{"item": "green onion", "needed": amount, "to_buy": amount}], [])
    row = read_shopping_note(WEEK).rows[0]
    snapshot = read_shopping_note(WEEK).metadata["rows"][row.id]
    # Precondition for these tests: this is the mismatching shape.
    assert snapshot["identity"] != snapshot["text_identity"]
    return row


def rewrite(row, **changes):
    path = paths.shopping_lists_dir() / (WEEK + ".md")
    content = path.read_text()
    metadata = read_shopping_note(WEEK).metadata
    metadata["rows"][row.id].update(changes)
    match = _METADATA.search(content)
    path.write_text(content.replace(match[1], _encode(metadata)))


def test_generated_row_with_unparseable_unit_is_collected(note):
    assert [s.logical_id for s in shopping.collect(WEEK)] == [note.id]


@pytest.mark.parametrize(
    "changes", [{"identity": '["beef","count"]'}, {"text": "1 beef"}]
)
def test_tampered_snapshot_is_still_rejected(note, changes):
    rewrite(note, **changes)
    with pytest.raises(SourceUnavailable):
        shopping.collect(WEEK)
