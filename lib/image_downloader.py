"""Download and save recipe images."""

import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

import requests


_YT_LARGE = "/maxresdefault.jpg"


def _crop(path: Path, height_for) -> None:
    """Centre-crop to the picture's width by ``height_for(width)``. ``sips`` ships with
    macOS; if it fails the picture is simply left uncropped."""
    def sips(*args):
        return subprocess.run(["sips", *args, str(path)], capture_output=True, text=True,
                              check=False).stdout
    try:
        width = re.search(r"pixelWidth: (\d+)", sips("-g", "pixelWidth"))
        if width:
            sips("-c", str(height_for(int(width[1]))), width[1])
    except OSError:
        pass


#: Sizes to try, best first, with the crop each needs. Only Shorts have the first: the
#: whole upright frame, where every other size pads it with dark blurred sides. Many videos
#: lack the large one, and the two small ones are 4:3 with black bars around a 16:9 frame.
_YT_SIZES = [("oardefault", lambda w: w), ("maxresdefault", None),
             ("sddefault", lambda w: w * 9 // 16), ("hqdefault", lambda w: w * 9 // 16)]


def download_image(url: str, target_path: Path) -> Optional[Path]:
    """Download an image and save it locally, or return None on failure.

    A YouTube thumbnail address stands for the best size that video really has.
    """
    if "ytimg.com/" not in url or not url.endswith(_YT_LARGE):
        return _download(url, target_path)
    for size, height_for in _YT_SIZES:
        if saved := _download(url.replace(_YT_LARGE, f"/{size}.jpg"), target_path):
            if height_for:
                _crop(saved, height_for)
            return saved
    return None


def _download(url: str, target_path: Path) -> Optional[Path]:
    """Download one URL.

    Args:
        url: Image URL to download
        target_path: Local path to save the image

    Returns:
        Path to saved image, or None on failure
    """
    try:
        response = requests.get(url, timeout=15, stream=True, headers={
            "User-Agent": "Mozilla/5.0 (compatible; KitchenOS/1.0)"
        })
        response.raise_for_status()

        # Verify it's actually an image
        content_type = response.headers.get("content-type", "")
        if not content_type.startswith("image/"):
            print(f"  -> Not an image: {content_type}", file=sys.stderr)
            return None

        # Create parent directory
        target_path.parent.mkdir(parents=True, exist_ok=True)

        # Write image data
        with open(target_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

        return target_path

    except Exception as e:
        print(f"  -> Image download failed: {e}", file=sys.stderr)
        # Clean up partial download
        if target_path.exists():
            target_path.unlink()
        return None
