"""Find and attach a photo for a recipe that has a source link but no picture.

Used by ``scripts/fetch_recipe_photos.py``. New recipes already get theirs when they are
extracted (``extract_recipe.py``); this covers the ones saved without one.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from lib import frontmatter
from lib.backup import write_note
from lib.image_downloader import download_image
from lib.recipe_cards import has_photo
from lib.recipe_parser import extract_video_id, parse_recipe_file

#: A 404 placeholder or tracking pixel, not a picture of food.
MIN_BYTES = 3000
MAX_SIDE = 1280
_YOUTUBE = ("youtube.com", "youtu.be")


def _page(url: str) -> str:
    try:
        r = requests.get(url, timeout=15, headers={
            "User-Agent": "Mozilla/5.0 (compatible; KitchenOS/1.0)"})
        r.raise_for_status()
        return r.text
    except requests.RequestException:
        return ""


def image_candidates(url: str) -> list[str]:
    """Picture addresses to try, best first."""
    from recipe_sources import _extract_image_url, _find_recipe_in_json_ld

    parts = urlparse(str(url or ""))
    if parts.scheme not in ("http", "https"):
        return []
    host = (parts.hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in _YOUTUBE):
        video = extract_video_id(url)
        # download_image falls back to YouTube's smaller sizes by itself.
        return [f"https://i.ytimg.com/vi/{video}/maxresdefault.jpg"] if video else []
    soup = BeautifulSoup(_page(url), "html.parser")
    found = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            recipe = _find_recipe_in_json_ld(json.loads(script.string))
        except (TypeError, ValueError):
            continue
        if recipe:
            found.append(_extract_image_url(recipe.get("image")))
    for prop in ("og:image", "twitter:image"):
        tag = soup.find("meta", attrs={"property": prop}) or soup.find(
            "meta", attrs={"name": prop})
        found.append(tag.get("content") if tag else None)
    full = [urljoin(url, f) for f in found if isinstance(f, str) and f]
    return list(dict.fromkeys(u for u in full if u.startswith(("http://", "https://"))))


def _shrink(path: Path) -> None:
    """Keep pictures small enough to sync. ``sips`` ships with macOS; failing is harmless."""
    size = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                          capture_output=True, text=True, check=False).stdout
    sides = [int(n) for n in re.findall(r"pixel\w+: (\d+)", size)]
    if sides and (max(sides) > MAX_SIDE or path.stat().st_size > 600_000):
        subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "80", "-Z",
                        str(min(MAX_SIDE, max(sides))), str(path)],
                       capture_output=True, check=False)


def _with_photo(text: str, image: str) -> str:
    """The note with its banner set and the picture under its title, as the template does."""
    out = frontmatter.apply(text, {"banner": frontmatter.scalar(f"[[{image}]]")}, ["banner"])
    if f"![[{image}]]" not in out:
        out = re.sub(r"(?m)^(# .*)$", lambda m: f"{m[1]}\n\n![[{image}]]", out, count=1)
    return out


def add_photo(path: Path) -> str:
    """Attach a photo to one recipe. Returns what happened, in words."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    fm = parse_recipe_file(text)["frontmatter"]
    if has_photo(fm):
        return "has a photo"
    if re.search(r"[\[\]#^|]", path.stem):
        return "name cannot be linked"
    target = path.parent / "Images" / f"{path.stem}.jpg"
    if not target.exists():
        for url in image_candidates(fm.get("source_url")):
            got = download_image(url, target)
            if got and target.stat().st_size >= MIN_BYTES:
                _shrink(target)
                break
            target.unlink(missing_ok=True)
        else:
            return "no picture found"
    write_note(path, _with_photo(text, target.name))
    return "added"
