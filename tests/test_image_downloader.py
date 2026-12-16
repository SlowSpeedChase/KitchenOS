import tempfile
from pathlib import Path
from unittest.mock import patch, Mock

from lib.image_downloader import download_image


class TestDownloadImage:
    def test_downloads_image_to_path(self):
        """Should download image and save to specified path"""
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "test.jpg"
            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.headers = {"content-type": "image/jpeg"}
            mock_response.iter_content = Mock(return_value=[b"fake image data"])
            mock_response.raise_for_status = Mock()
            mock_response.__enter__ = Mock(return_value=mock_response)
            mock_response.__exit__ = Mock(return_value=False)

            with patch("lib.image_downloader.requests.get", return_value=mock_response):
                result = download_image("https://example.com/photo.jpg", target)

            assert result == target
            assert target.exists()
            assert target.read_bytes() == b"fake image data"

    def test_creates_parent_directory(self):
        """Should create parent directories if they don't exist"""
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "Images" / "test.jpg"
            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.headers = {"content-type": "image/jpeg"}
            mock_response.iter_content = Mock(return_value=[b"data"])
            mock_response.raise_for_status = Mock()
            mock_response.__enter__ = Mock(return_value=mock_response)
            mock_response.__exit__ = Mock(return_value=False)

            with patch("lib.image_downloader.requests.get", return_value=mock_response):
                result = download_image("https://example.com/photo.jpg", target)

            assert target.parent.exists()
            assert target.exists()

    def test_returns_none_on_failure(self):
        """Should return None on download failure"""
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "test.jpg"
            with patch("lib.image_downloader.requests.get", side_effect=Exception("Network error")):
                result = download_image("https://example.com/photo.jpg", target)

            assert result is None
            assert not target.exists()

    def test_returns_none_for_non_image_content(self):
        """Should return None if response is not an image"""
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "test.jpg"
            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.headers = {"content-type": "text/html"}
            mock_response.raise_for_status = Mock()
            mock_response.__enter__ = Mock(return_value=mock_response)
            mock_response.__exit__ = Mock(return_value=False)

            with patch("lib.image_downloader.requests.get", return_value=mock_response):
                result = download_image("https://example.com/photo.jpg", target)

            assert result is None


def _serve(monkeypatch, available):
    """Fake the single-URL download; returns what was asked for and how it was cropped."""
    from lib import image_downloader as mod
    asked = []

    def one(url, target):
        asked.append(url.rsplit("/", 1)[1])
        return target if asked[-1] in available else None
    monkeypatch.setattr(mod, "_download", one)
    monkeypatch.setattr(mod, "_crop", lambda p, height_for: asked.append(height_for(1600)))
    return asked


YOUTUBE = "https://i.ytimg.com/vi/abc/maxresdefault.jpg"


def test_a_short_uses_its_upright_cover_cropped_square(monkeypatch, tmp_path):
    asked = _serve(monkeypatch, {"oardefault.jpg", "maxresdefault.jpg"})
    assert download_image(YOUTUBE, tmp_path / "a.jpg")
    assert asked == ["oardefault.jpg", 1600]


def test_an_ordinary_video_uses_the_large_thumbnail_uncropped(monkeypatch, tmp_path):
    asked = _serve(monkeypatch, {"maxresdefault.jpg", "hqdefault.jpg"})
    assert download_image(YOUTUBE, tmp_path / "a.jpg")
    assert asked == ["oardefault.jpg", "maxresdefault.jpg"]


def test_small_thumbnails_lose_their_black_bars(monkeypatch, tmp_path):
    asked = _serve(monkeypatch, {"hqdefault.jpg"})
    assert download_image(YOUTUBE, tmp_path / "a.jpg")
    assert asked[-2:] == ["hqdefault.jpg", 900]


def test_other_sites_are_asked_once(monkeypatch, tmp_path):
    asked = _serve(monkeypatch, set())
    assert download_image("https://site.test/maxresdefault.jpg", tmp_path / "a.jpg") is None
    assert asked == ["maxresdefault.jpg"]
