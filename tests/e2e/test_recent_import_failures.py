"""/recent tells you which links gave up, instead of losing them silently."""
from __future__ import annotations

import json

import pytest
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e


@covers("/recent")
def test_recent_lists_links_that_could_not_be_imported(
        live_server, page, page_errors):
    dead = live_server.batch_logs / "dead_letter.json"
    try:
        dead.write_text(json.dumps([{
            "url": "https://www.instagram.com/reel/E2Etest123/",
            "title": "reel",
            "error": "Instagram refused the Reel even with cookies from "
                     "'safari' <b>expired</b>",
            "error_category": "instagram",
            "attempts": 5,
            "dead_lettered_at": "2026-07-29T06:00:00",
        }]), encoding="utf-8")

        page.goto(live_server.url("/recent"), wait_until="domcontentloaded")

        section = page.locator("section.failed")
        assert section.is_visible()
        text = section.text_content()
        assert "Couldn't import" in text
        assert "instagram.com/reel/E2Etest123" in text
        # this record has no "flagged" field, i.e. an older version wrote it
        assert "already checked off" in text
        assert "Instagram refused the Reel" in text
        # escaped, not rendered as markup
        assert "<b>expired</b>" in text
        assert section.locator("b").count() == 0
        assert page_errors == []
    finally:
        dead.unlink(missing_ok=True)


@covers("/recent")
def test_recent_has_no_failed_section_without_a_dead_letter_file(
        live_server, page, page_errors):
    (live_server.batch_logs / "dead_letter.json").unlink(missing_ok=True)

    page.goto(live_server.url("/recent"), wait_until="domcontentloaded")

    assert page.locator("section.failed").count() == 0
    assert page_errors == []
