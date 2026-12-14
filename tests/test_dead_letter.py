"""lib/dead_letter: the one reader/writer of the batch importer's give-up file."""
import json

from lib import dead_letter as dl


def test_missing_file_reads_empty(tmp_path):
    assert dl.read(tmp_path / "dead_letter.json") == []


def test_invalid_utf8_reads_empty_without_raising(tmp_path):
    p = tmp_path / "dead_letter.json"
    p.write_bytes(b"\xff\xfe\x00bad")
    assert dl.read(p) == []
    assert p.exists()  # a plain read never moves anything


def test_write_path_keeps_a_bad_file_aside_instead_of_overwriting(tmp_path):
    p = tmp_path / "dead_letter.json"
    p.write_bytes(b"{not json \xff")
    dl.add(p, {"url": "https://a.example/1", "error": "x"})

    assert json.loads(p.read_text())[0]["url"] == "https://a.example/1"
    kept = list(tmp_path.glob("dead_letter.json.corrupt-*"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"{not json \xff"


def test_non_list_json_counts_as_bad(tmp_path):
    p = tmp_path / "dead_letter.json"
    p.write_text("{}")
    dl.add(p, {"url": "https://a.example/1"})
    assert list(tmp_path.glob("dead_letter.json.corrupt-*"))


def test_clear_url_matches_ignoring_trailing_slash_and_space(tmp_path):
    p = tmp_path / "dead_letter.json"
    dl.add(p, {"url": "https://a.example/1/"})
    dl.add(p, {"url": "https://b.example/2"})
    assert dl.clear_url(p, " https://a.example/1 ") is True
    assert [i["url"] for i in dl.read(p)] == ["https://b.example/2"]


def test_clear_url_never_raises(tmp_path):
    p = tmp_path / "dead_letter.json"
    p.write_bytes(b"\xff")
    assert dl.clear_url(p, "https://x") is False
    assert dl.clear_url(tmp_path / "nope" / "x.json", "https://x") is False


def test_mark_flagged_updates_the_record(tmp_path):
    p = tmp_path / "dead_letter.json"
    dl.add(p, {"url": "https://a.example/1", "flagged": False})
    dl.set_flagged(p, "https://a.example/1", True)
    assert dl.read(p)[0]["flagged"] is True
