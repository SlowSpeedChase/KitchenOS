import json
from datetime import date

import batch_extract as be


def test_dry_run_dead_letter_has_no_side_effects(tmp_path, monkeypatch):
    dead_letter = tmp_path / "dead_letter.json"
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", dead_letter)
    monkeypatch.setattr(
        be, "mark_reminder_complete",
        lambda store, reminder: (_ for _ in ()).throw(
            AssertionError("dry-run must not touch Reminders")))

    moved = be._move_to_dead_letter(
        object(), object(), "https://example.com", "Example", "blocked",
        "blocked", 1, dry_run=True)

    assert moved is True
    assert not dead_letter.exists()


class FakeReminder:
    """Stands in for an EKReminder: title, notes, completed flag."""

    def __init__(self, title="Example", notes=None):
        self._title = title
        self._notes = notes
        self.completed = False

    def title(self):
        return self._title

    def setTitle_(self, value):
        self._title = value

    def notes(self):
        return self._notes

    def setNotes_(self, value):
        self._notes = value

    def setCompleted_(self, value):
        self.completed = value


class FakeStore:
    def __init__(self, ok=True):
        self.ok = ok
        self.saved = []

    def saveReminder_commit_error_(self, reminder, commit, error):
        self.saved.append((reminder.title(), reminder.notes(), commit))
        return (self.ok, None if self.ok else "boom")


def _no_completion(monkeypatch):
    monkeypatch.setattr(
        be, "mark_reminder_complete",
        lambda store, reminder: (_ for _ in ()).throw(
            AssertionError("a given-up reminder must never be completed")))


def test_given_up_reminder_is_flagged_not_completed(tmp_path, monkeypatch):
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH",
                        tmp_path / "missing-logs" / "dead_letter.json")
    _no_completion(monkeypatch)
    reminder, store = FakeReminder("https://example.com/reel"), FakeStore()

    moved = be._move_to_dead_letter(
        store, reminder, "https://example.com/reel", reminder.title(),
        "Instagram refused the Reel", "instagram", 5, dry_run=False)

    assert moved is True
    assert reminder.completed is False
    assert reminder.title() == "\u26a0 https://example.com/reel"
    assert "Instagram refused the Reel" in reminder.notes()
    assert date.today().isoformat() in reminder.notes()
    assert store.saved and store.saved[0][2] is True


def test_flag_prefix_is_added_only_once(tmp_path, monkeypatch):
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", tmp_path / "dl.json")
    reminder, store = FakeReminder("\u26a0 Already flagged"), FakeStore()

    be.flag_reminder_failed(store, reminder, "again")

    assert reminder.title() == "\u26a0 Already flagged"


def test_flag_keeps_the_original_notes_and_url(monkeypatch):
    reminder = FakeReminder("Cake", notes="https://example.com/cake")

    be.flag_reminder_failed(FakeStore(), reminder,
                            "failed fetching https://other.example/x")

    assert reminder.notes().startswith("https://example.com/cake")
    # the error's own URL must not be able to shadow the real one on re-import
    assert "https://other.example/x" not in reminder.notes()
    assert be.resolve_reminder_url("Cake", None, reminder.notes()) == \
        "https://example.com/cake"


def test_reflagging_replaces_the_old_failure_note():
    reminder = FakeReminder("Cake", notes="https://example.com/cake")
    be.flag_reminder_failed(FakeStore(), reminder, "first error")
    reminder.setTitle_("Cake")  # user removed the prefix
    be.flag_reminder_failed(FakeStore(), reminder, "second error")

    assert "first error" not in reminder.notes()
    assert "second error" in reminder.notes()


def test_failed_flag_leaves_reminder_unchecked_and_keeps_dead_letter(
        tmp_path, monkeypatch):
    dead_letter = tmp_path / "dead_letter.json"
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", dead_letter)
    _no_completion(monkeypatch)
    reminder = FakeReminder("Example")

    moved = be._move_to_dead_letter(
        FakeStore(ok=False), reminder, "https://example.com", "Example",
        "blocked", "blocked", 5, dry_run=False)

    assert moved is False
    assert reminder.completed is False
    assert reminder.title() == "Example"  # in-memory change undone
    assert json.loads(dead_letter.read_text())[0]["url"] == "https://example.com"


def test_dead_letter_for_same_url_is_replaced_not_duplicated(
        tmp_path, monkeypatch):
    dead_letter = tmp_path / "dead_letter.json"
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", dead_letter)

    be._dead_letter("https://a", "A", "one", "blocked", 5)
    be._dead_letter("https://a", "A", "two", "blocked", 5)

    items = json.loads(dead_letter.read_text())
    assert [i["error"] for i in items] == ["two"]


def test_success_clears_the_dead_letter_for_that_url(tmp_path, monkeypatch):
    dead_letter = tmp_path / "dead_letter.json"
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", dead_letter)
    be._dead_letter("https://a", "A", "x", "blocked", 5)
    be._dead_letter("https://b", "B", "x", "blocked", 5)
    monkeypatch.setattr(be, "mark_reminder_complete",
                        lambda store, reminder: True)

    be._mark_complete_and_clear_retry(
        object(), object(), {}, "https://a", dry_run=False)

    assert [i["url"] for i in json.loads(dead_letter.read_text())] == \
        ["https://b"]


def test_is_flagged():
    assert be.is_flagged("\u26a0 https://example.com")
    assert be.is_flagged("\u26a0https://example.com")
    assert not be.is_flagged("https://example.com")
    assert not be.is_flagged(None)


def test_blocked_errors_still_get_the_retry_cap():
    url = "https://example.com"
    tracker = {url: {"attempts": 1, "last_category": "blocked"}}

    assert be._should_dead_letter(tracker, url, "blocked") is False

    tracker[url]["attempts"] = be.MAX_RETRIES
    assert be._should_dead_letter(tracker, url, "blocked") is True


def test_failed_success_completion_keeps_retry_history(monkeypatch):
    url = "https://example.com"
    tracker = {url: {"attempts": 3}}
    monkeypatch.setattr(be, "mark_reminder_complete",
                        lambda store, reminder: False)

    completed = be._mark_complete_and_clear_retry(
        object(), object(), tracker, url, dry_run=False)

    assert completed is False
    assert tracker[url]["attempts"] == 3


def test_dead_letter_write_failure_does_not_complete_reminder(monkeypatch):
    completed = []
    monkeypatch.setattr(
        be, "_dead_letter",
        lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(
        be, "mark_reminder_complete",
        lambda store, reminder: completed.append(reminder) or True)

    try:
        be._move_to_dead_letter(
            object(), object(), "https://example.com", "Example", "blocked",
            "blocked", 5, dry_run=False)
    except OSError:
        pass

    assert completed == []


def test_dry_run_does_not_prune_failure_logs(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        be, "cleanup_old_failure_logs",
        lambda path: calls.append(path) or 1)

    removed = be._cleanup_failure_logs_for_run(tmp_path, dry_run=True)

    assert removed == 0
    assert calls == []


# --- main() loop, with EventKit and the extractors faked -------------------

class _LoopReminder(FakeReminder):
    def __init__(self, title, url=None):
        super().__init__(title)
        self._url = url

    def URL(self):
        return self._url

    def calendarItemIdentifier(self):
        return "id-" + self._title


def _run_main(monkeypatch, tmp_path, reminders, extractor, tracker=None,
              dead_letter=None):
    store = FakeStore()

    class _EK:
        @staticmethod
        def alloc():
            return type("A", (), {"init": staticmethod(lambda: store)})()

    monkeypatch.setattr(be, "EKEventStore", _EK)
    monkeypatch.setattr(be, "request_reminders_access", lambda s: True)
    monkeypatch.setattr(be, "get_reminders_list", lambda s, n: object())
    monkeypatch.setattr(be, "get_uncompleted_reminders",
                        lambda s, c: reminders)
    monkeypatch.setattr(be, "urls_by_identifier", lambda n: {})
    monkeypatch.setattr(be, "route_url", lambda u: "web")
    monkeypatch.setattr(be, "extract_single_web_recipe", extractor)
    monkeypatch.setattr(be, "DELAY_BETWEEN_VIDEOS", 0)
    monkeypatch.setattr(be, "_RETRY_TRACKER_PATH", tmp_path / "retry.json")
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH",
                        dead_letter or tmp_path / "dead_letter.json")
    monkeypatch.setattr(be, "RUNS_LOG_DIR", tmp_path / "runs")
    monkeypatch.setattr(be, "log_failures", lambda *a, **k: tmp_path / "f.json")
    monkeypatch.setattr(be, "trigger_analysis_agent", lambda p: None)
    monkeypatch.setattr(be, "_cleanup_failure_logs_for_run", lambda d, r: 0)
    monkeypatch.setattr(be.sys, "argv", ["batch_extract.py"])
    if tracker:
        (tmp_path / "retry.json").write_text(json.dumps(tracker))
    be.main()
    return store


def _fail(url, **kw):
    return {"success": False, "error": "Instagram refused the Reel",
            "skipped": False, "_error_category": "instagram"}


def test_fifth_failure_flags_instead_of_completing(
        tmp_path, monkeypatch, capsys):
    url = "https://www.instagram.com/reel/abc/"
    reminder = _LoopReminder(url)
    _no_completion(monkeypatch)
    _run_main(monkeypatch, tmp_path, [reminder], _fail,
              tracker={url: {"attempts": be.MAX_RETRIES - 1,
                             "last_category": "instagram"}})

    out = capsys.readouterr().out
    assert reminder.completed is False
    assert reminder.title().startswith("⚠ ")
    assert "Marked complete" not in out
    assert json.loads((tmp_path / "dead_letter.json").read_text())[0]["url"] == url
    assert json.loads((tmp_path / "retry.json").read_text()) == {}


def test_flagged_reminder_is_skipped_and_not_counted(
        tmp_path, monkeypatch, capsys):
    reminder = _LoopReminder("⚠ https://example.com/x")
    calls = []

    def extractor(url, **kw):
        calls.append(url)
        return _fail(url)

    _no_completion(monkeypatch)
    _run_main(monkeypatch, tmp_path, [reminder], extractor)

    assert calls == []
    log = next((tmp_path / "runs").glob("*.json"))
    data = json.loads(log.read_text())
    assert data["total"] == 0
    assert data["flagged_held"] == 1
    assert not (tmp_path / "retry.json").read_text().strip("{}\n ")


def test_unflagged_reminder_gets_a_fresh_retry_count(tmp_path, monkeypatch):
    url = "https://example.com/again"
    reminder = _LoopReminder(url)
    _no_completion(monkeypatch)

    _run_main(monkeypatch, tmp_path, [reminder], _fail)

    tracker = json.loads((tmp_path / "retry.json").read_text())
    assert tracker[url]["attempts"] == 1
    assert reminder.title() == url


# --- fix round 1 -----------------------------------------------------------

def test_dead_letter_records_that_the_reminder_was_flagged(tmp_path, monkeypatch):
    p = tmp_path / "dead_letter.json"
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", p)
    be._move_to_dead_letter(FakeStore(), FakeReminder("X"), "https://x.example",
                            "X", "e", "blocked", 5, dry_run=False)
    assert json.loads(p.read_text())[0]["flagged"] is True


def test_dead_letter_records_when_flagging_failed(tmp_path, monkeypatch):
    p = tmp_path / "dead_letter.json"
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", p)
    be._move_to_dead_letter(FakeStore(ok=False), FakeReminder("X"),
                            "https://x.example", "X", "e", "blocked", 5,
                            dry_run=False)
    assert json.loads(p.read_text())[0]["flagged"] is False


def test_unwritable_dead_letter_leaves_reminder_unflagged_and_unchecked(
        tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "afile"
    blocker.write_text("x")
    monkeypatch.setattr(be, "_DEAD_LETTER_PATH", blocker / "dead_letter.json")
    _no_completion(monkeypatch)
    reminder, store = FakeReminder("X"), FakeStore()

    moved = be._move_to_dead_letter(store, reminder, "https://x.example", "X",
                                    "e", "blocked", 5, dry_run=False)

    assert moved is False
    assert reminder.title() == "X" and store.saved == []
    assert "dead letter" in capsys.readouterr().err.lower()


def test_main_survives_unwritable_dead_letter_and_saves_state(
        tmp_path, monkeypatch):
    url = "https://example.com/a"
    blocker = tmp_path / "afile"
    blocker.write_text("x")
    reminder = _LoopReminder(url)
    _no_completion(monkeypatch)

    _run_main(monkeypatch, tmp_path, [reminder], _fail,
              tracker={url: {"attempts": be.MAX_RETRIES - 1}},
              dead_letter=blocker / "dead_letter.json")

    assert reminder.completed is False and reminder.title() == url
    assert json.loads((tmp_path / "retry.json").read_text())[url]["attempts"] \
        == be.MAX_RETRIES
    assert list((tmp_path / "runs").glob("*.json"))


def test_bad_dead_letter_file_cannot_abort_a_successful_run(
        tmp_path, monkeypatch):
    bad = tmp_path / "dead_letter.json"
    bad.write_bytes(b"\xff\xfe not utf8")
    url = "https://example.com/ok"
    reminder = _LoopReminder(url)
    monkeypatch.setattr(be, "mark_reminder_complete",
                        lambda s, r: setattr(r, "completed", True) or True)

    _run_main(monkeypatch, tmp_path, [reminder],
              lambda u, **k: {"success": True, "skipped": False, "title": "T",
                              "source": "web", "filepath": None},
              dead_letter=bad)

    assert reminder.completed is True
    assert list((tmp_path / "runs").glob("*.json"))
    assert bad.read_bytes() == b"\xff\xfe not utf8"  # kept, not overwritten


def test_corrupt_retry_tracker_reads_as_empty(tmp_path, monkeypatch):
    p = tmp_path / "retry.json"
    p.write_bytes(b"\xff\xfe")
    monkeypatch.setattr(be, "_RETRY_TRACKER_PATH", p)
    assert be._load_retry_tracker() == {}


def test_reflag_keeps_text_the_user_typed_after_the_note():
    reminder = FakeReminder("Cake", notes="https://example.com/cake")
    be.flag_reminder_failed(FakeStore(), reminder, "first error")
    reminder.setNotes_(reminder.notes() + "\nMy own note: ask Sam")
    reminder.setTitle_("Cake")

    be.flag_reminder_failed(FakeStore(), reminder, "second error")

    n = reminder.notes()
    assert "My own note: ask Sam" in n
    assert "https://example.com/cake" in n
    assert "first error" not in n and "second error" in n
    assert n.count("KitchenOS: import gave up") == 1
