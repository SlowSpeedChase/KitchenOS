"""One-time photo download for recipes that kept a link but never got a picture."""
import pytest

from lib import recipe_photos as rp
from lib.recipe_parser import parse_recipe_file

JPEG = b"\xff\xd8\xff" + b"0" * 5000


def _recipe(vault, name, url="", banner="null"):
    (vault / "Recipes/Images").mkdir(parents=True, exist_ok=True)
    f = vault / "Recipes" / f"{name}.md"
    f.write_text(f'---\ntitle: "{name}"\nsource_url: "{url}"\nbanner: {banner}\n'
                 f'cssclasses:\n  - recipe\n---\n\n> tools\n\n# {name}\n\n> Nice.\n\n'
                 f'## My Notes\n\nmine\n', encoding="utf-8")
    return f


@pytest.fixture
def web(monkeypatch):
    """url -> bytes for images; anything else is a 404."""
    images = {}

    def download(url, target):
        if url not in images:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(images[url])
        return target
    monkeypatch.setattr(rp, "download_image", download)
    monkeypatch.setattr(rp, "_shrink", lambda path: None)
    return images


def test_youtube_links_of_every_kind():
    want = ["https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg"]
    for url in ("https://youtu.be/abcdefghijk", "https://m.youtube.com/shorts/abcdefghijk",
                "https://www.youtube.com/watch?v=abcdefghijk&t=3"):
        assert rp.image_candidates(url) == want


def test_web_page_uses_the_recipe_picture_then_the_share_picture(monkeypatch):
    page = ('<meta property="og:image" content="/share.jpg">'
            '<script type="application/ld+json">{"@type":"Recipe","name":"X",'
            '"image":["https://site.test/recipe.jpg"]}</script>')
    monkeypatch.setattr(rp, "_page", lambda url: page)
    assert rp.image_candidates("https://site.test/x") == [
        "https://site.test/recipe.jpg", "https://site.test/share.jpg"]


def test_no_link_means_nothing_to_try():
    assert rp.image_candidates("") == []
    assert rp.image_candidates("file:///etc/passwd") == []


def test_photo_is_linked_in_both_places(tmp_vault, web):
    f = _recipe(tmp_vault, "Stew", "https://youtu.be/abcdefghijk")
    web["https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg"] = JPEG
    assert rp.add_photo(f) == "added"
    text = f.read_text(encoding="utf-8")
    assert parse_recipe_file(text)["frontmatter"]["banner"] == "[[Stew.jpg]]"
    assert text.index("# Stew") < text.index("![[Stew.jpg]]") < text.index("> Nice.")
    assert "mine" in text
    assert (tmp_vault / "Recipes/Images/Stew.jpg").read_bytes() == JPEG
    assert list((tmp_vault / "Recipes/.history").glob("Stew_*.md"))


def test_a_recipe_with_a_photo_is_left_alone(tmp_vault, web):
    f = _recipe(tmp_vault, "Stew", "https://youtu.be/abcdefghijk", '"[[Stew.jpg]]"')
    (tmp_vault / "Recipes/Images/Stew.jpg").write_bytes(b"mine")
    before = f.read_text()
    assert rp.add_photo(f) == "has a photo"
    assert f.read_text() == before


def test_an_existing_image_file_is_used_not_overwritten(tmp_vault, web):
    f = _recipe(tmp_vault, "Stew", "https://youtu.be/abcdefghijk")
    (tmp_vault / "Recipes/Images/Stew.jpg").write_bytes(b"already here")
    assert rp.add_photo(f) == "added"
    assert (tmp_vault / "Recipes/Images/Stew.jpg").read_bytes() == b"already here"


def test_failure_changes_nothing(tmp_vault, web):
    f = _recipe(tmp_vault, "Stew", "https://youtu.be/abcdefghijk")
    before = f.read_text()
    assert rp.add_photo(f) == "no picture found"
    assert f.read_text() == before
    assert not (tmp_vault / "Recipes/Images/Stew.jpg").exists()


def test_tiny_placeholder_is_refused(tmp_vault, web):
    f = _recipe(tmp_vault, "Stew", "https://youtu.be/abcdefghijk")
    web["https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg"] = b"GIF89a"
    assert rp.add_photo(f) == "no picture found"
    assert not (tmp_vault / "Recipes/Images/Stew.jpg").exists()


def test_name_that_would_break_a_link_is_skipped(tmp_vault, web):
    f = _recipe(tmp_vault, "[Pan] Bread", "https://youtu.be/abcdefghijk")
    web["https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg"] = JPEG
    assert rp.add_photo(f) == "name cannot be linked"
