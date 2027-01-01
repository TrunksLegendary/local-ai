import threading
import time

import pytest

import assistant.watcher as watcher_module
from assistant.errors import AssistantError
from assistant.watcher import Watcher


@pytest.fixture
def watched(world):
    (world.notes / "a.md").write_text("The spare key is under the mat.")
    world.said = []
    world.index = world.store()
    world.watcher = Watcher(world.index, world.notes, world.said.append)
    return world


def settle(world):
    """Two checks: one to notice a change, one to see that it has stopped changing."""
    world.watcher.check()
    return world.watcher.check()


def test_notes_are_indexed_at_the_start(watched):
    assert settle(watched)
    assert watched.index.files() == {"a.md": 1}
    assert "indexed: a.md" in watched.said[-1]


def test_new_changed_and_deleted_notes_are_picked_up(watched):
    settle(watched)
    (watched.notes / "b.md").write_text("The bins go out on Tuesday.")
    assert settle(watched) and "b.md" in watched.index.files()
    (watched.notes / "a.md").write_text("The spare key is in the garden shed.")
    assert settle(watched)
    assert "shed" in watched.index.search("spare key")[0].text
    (watched.notes / "b.md").unlink()
    assert settle(watched) and "b.md" not in watched.index.files()


def test_nothing_is_read_while_nothing_changes(watched, monkeypatch):
    settle(watched)
    monkeypatch.setattr(watched.index, "ingest", lambda progress: pytest.fail("not needed"))
    for _ in range(5):
        assert not watched.watcher.check()


def test_waits_until_a_file_has_finished_copying(watched):
    settle(watched)
    copying = watched.notes / "big.txt"
    for size in (100, 200, 300):
        copying.write_text("word " * size)
        assert not watched.watcher.check()
        assert "big.txt" not in watched.index.files()
    assert watched.watcher.check() and "big.txt" in watched.index.files()


def test_unreadable_file_is_tried_again_later(watched, monkeypatch):
    settle(watched)
    real, locked = watcher_module.Store._fingerprint, [True]

    def fingerprint(self, path):
        if path.name == "open.docx" and locked[0]:
            raise PermissionError("in use")
        return real(self, path)

    monkeypatch.setattr(watcher_module.Store, "_fingerprint", fingerprint)
    (watched.notes / "open.docx").write_bytes(b"not a real document")
    settle(watched)
    assert "could not read, will try again: open.docx" in watched.said[-1]
    assert not watched.watcher.check()  # not at every check
    watched.watcher._retry_at = time.monotonic()
    assert watched.watcher.check()


def test_problem_is_shown_once_and_then_recovers(watched, monkeypatch):
    real = watched.index._ollama.embed

    def closed(texts):
        raise AssistantError("Can't reach Ollama")

    monkeypatch.setattr(watched.index._ollama, "embed", closed)
    stop = threading.Event()
    thread = threading.Thread(target=watched.watcher.run, args=(0.01, stop))
    thread.start()
    time.sleep(0.5)
    problems = [s for s in watched.said if "not updated yet" in s]
    monkeypatch.setattr(watched.index._ollama, "embed", real)
    deadline = time.monotonic() + 10
    while not watched.index.files() and time.monotonic() < deadline:
        time.sleep(0.05)
    stop.set()
    thread.join()
    assert len(problems) == 1 and watched.index.files() == {"a.md": 1}


def test_old_text_stays_until_the_new_text_is_ready(watched, monkeypatch):
    settle(watched)
    (watched.notes / "a.md").write_text("The spare key is in the shed.")
    seen = []
    real = watched.index._ollama.embed

    def embed(texts):
        seen.append(list(watched.index.texts()))
        return real(texts)

    monkeypatch.setattr(watched.index._ollama, "embed", embed)
    settle(watched)
    assert seen == [["The spare key is under the mat."]]


def test_questions_work_while_a_large_file_is_indexed(watched):
    settle(watched)
    (watched.notes / "book.txt").write_text("Chapter about rivers and lakes. " * 12000)
    errors = []

    def index():
        try:
            watched.index.ingest()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=index)
    thread.start()
    asked = 0
    while thread.is_alive():
        assert watched.index.search("Where is the spare key?")[0].source == "a.md"
        asked += 1
    thread.join()
    assert asked > 1 and errors == []
    assert watched.index.ingest().unchanged == ["a.md", "book.txt"]


def test_two_windows_do_not_index_at_once(watched):
    with watched.index._only_one_ingest():
        with pytest.raises(AssistantError, match="another window"):
            watched.store().ingest()
    assert watched.store().ingest().added == ["a.md"]


def test_empty_folder_keeps_the_index(watched):
    settle(watched)
    (watched.notes / "a.md").unlink()
    watched.watcher.check()
    with pytest.raises(AssistantError, match="left as it was"):
        watched.watcher.check()
    assert watched.index.files() == {"a.md": 1}
