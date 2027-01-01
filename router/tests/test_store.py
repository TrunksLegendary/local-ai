import docx
import httpx
import pytest

from assistant.documents import read_passages, split
from assistant.errors import AssistantError


def make_pdf(path, pages):
    """Write a minimal PDF with one line of text on each page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objects)} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    data, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(data)
    data += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    data += "".join(f"{o:010} 00000 n \n" for o in offsets).encode()
    data += f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    path.write_bytes(data + f"startxref\n{xref}\n%%EOF".encode())


def test_split_keeps_every_word_and_overlaps():
    words = [f"w{n}" for n in range(1000)]
    pieces = split(" ".join(words), 300, 50)
    assert all(len(p) <= 300 for p in pieces)
    assert set(" ".join(pieces).split()) == set(words)
    assert all(set(a.split()) & set(b.split()) for a, b in zip(pieces, pieces[1:]))
    assert len(split("x" * 1000, 300, 50)) == 4  # text without spaces still ends


def test_reads_every_file_type(tmp_path):
    make_pdf(tmp_path / "book.pdf", ["first page", "second page"])
    document = docx.Document()
    document.add_paragraph("intro line")
    document.add_table(1, 2).rows[0].cells[1].text = "table cell"
    document.save(str(tmp_path / "letter.docx"))
    (tmp_path / "utf16.txt").write_bytes("caf\u00e9".encode("utf-16"))
    (tmp_path / "old.txt").write_bytes("caf\u00e9".encode("cp1252"))

    pdf = read_passages(tmp_path / "book.pdf", 1200, 150)
    assert [(p.page, p.text) for p in pdf] == [(1, "first page"), (2, "second page")]
    letter = read_passages(tmp_path / "letter.docx", 1200, 150)[0].text
    assert "intro line" in letter and "table cell" in letter
    assert read_passages(tmp_path / "utf16.txt", 1200, 150)[0].text == "caf\u00e9"
    assert read_passages(tmp_path / "old.txt", 1200, 150)[0].text == "caf\u00e9"


def test_ingest_only_redoes_changed_files(world):
    (world.notes / "sub").mkdir()
    (world.notes / "a.md").write_text("apples are red")
    (world.notes / "sub" / "b.txt").write_text("bananas are yellow")
    (world.notes / "ignored.doc").write_text("old format")
    assert world.store().ingest().added == ["a.md", "sub/b.txt"]

    world.fake_ollama.embedded.clear()
    assert world.store().ingest().unchanged == ["a.md", "sub/b.txt"]
    assert world.fake_ollama.embedded == []

    (world.notes / "a.md").write_text("apples are green")
    (world.notes / "sub" / "b.txt").unlink()
    result = world.store().ingest()
    assert (result.added, result.removed) == (["a.md"], ["sub/b.txt"])
    assert list(world.store().texts()) == ["apples are green"]
    assert world.fake_ollama.embedded == ["search_document: a.md\napples are green"]


def test_interrupted_ingest_is_repaired(world, monkeypatch):
    (world.notes / "long.txt").write_text("many words here " * 5000)
    store = world.store()
    real, calls = store._ollama.embed, []

    def fail_on_second_batch(texts):
        calls.append(1)
        if len(calls) == 2:
            raise AssistantError("stopped")
        return real(texts)

    monkeypatch.setattr(store._ollama, "embed", fail_on_second_batch)
    with pytest.raises(AssistantError):
        store.ingest()
    assert 0 < store.count()
    fresh = world.store()
    assert fresh.ingest().added == ["long.txt"]
    assert fresh.ingest().unchanged == ["long.txt"]


def test_one_bad_file_does_not_stop_the_rest(world):
    (world.notes / "bad.pdf").write_bytes(b"not a pdf")
    (world.notes / "blank.txt").write_text("  \n ")
    (world.notes / "good.txt").write_text("useful")
    result = world.store().ingest()
    assert result.added == ["good.txt"] and result.empty == ["blank.txt"]
    assert [name for name, _ in result.failed] == ["bad.pdf"]


def test_empty_notes_folder_keeps_the_index(world):
    note = world.notes / "a.md"
    note.write_text("apples")
    world.store().ingest()
    note.unlink()
    with pytest.raises(AssistantError, match="left as it was"):
        world.store().ingest()
    assert world.store().count() == 1


def test_one_large_file_cannot_crowd_out_a_small_note(world):
    (world.notes / "textbook.txt").write_text("network router guide " * 2000)
    (world.notes / "home.md").write_text("network router password hint and other unrelated words")
    store = world.store()
    store.ingest()
    sources = [h.source for h in store.search("network router guide")]
    assert sources.count("textbook.txt") == 3 and "home.md" in sources


def test_unrelated_notes_are_left_out(world):
    (world.notes / "a.md").write_text("apples are red")
    store = world.store()
    store.ingest()
    assert store.search("quantum chromodynamics") == []
    assert world.fake_ollama.embedded[-1] == "search_query: quantum chromodynamics"


def test_clear_message_when_ollama_is_closed(world):
    from assistant.ollama import Ollama

    def refuse(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(AssistantError, match="Can't reach Ollama"):
        Ollama(world.config().local, httpx.MockTransport(refuse)).models()


NOTE = (
    "# Home network test note\n\nThe guest Wi-Fi is called Blue Heron.\n"
    "The router was last restarted on 14 March 2026.\n"
    "The backup drive is kept in the hallway cabinet.\n"
)


def add_textbooks(world):
    """Textbooks whose passages all score higher than a short note for this question."""
    for book in range(12):
        text = f"Where is the storage kept? Book {book} is the place. " * 600
        (world.notes / f"book{book}.txt").write_text(text)


def test_short_note_is_found_among_many_textbooks(world):
    add_textbooks(world)
    (world.notes / "test-note.md").write_text(NOTE)
    store = world.store()
    store.ingest()
    hits = store.search("Where is the backup drive kept?")
    note = next(h for h in hits if h.source == "test-note.md")
    assert max(h.similarity for h in hits) > note.similarity  # the books do score higher
    assert hits.index(note) == 0


def test_exact_words_find_a_note_below_the_similarity_limit(world, monkeypatch):
    add_textbooks(world)
    (world.notes / "test-note.md").write_text(NOTE)
    store = world.store()
    store.ingest()
    monkeypatch.setattr(store, "_similarities", lambda vector, vectors: vectors.matrix[:, 0] * 0)
    assert store.search("guest Wi-Fi Blue Heron")[0].source == "test-note.md"


def test_short_note_with_no_shared_words_still_gets_a_place(world, monkeypatch):
    add_textbooks(world)
    (world.notes / "test-note.md").write_text(NOTE)
    store = world.store()
    store.ingest()
    monkeypatch.setattr(store, "_word_matches", lambda question: [])
    assert "test-note.md" in [h.source for h in store.search("Where is the backup drive kept?")[:3]]


def test_search_compares_every_passage(world):
    """Chroma's approximate lookup can miss passages, so results must match a full scan."""
    for n in range(80):
        (world.notes / f"n{n}.txt").write_text(f"alpha beta item{n} group{n % 7}")
    store = world.store()
    store.ingest()
    for n in (0, 40, 79):
        assert store.search(f"item{n} group{n % 7} alpha beta")[0].source == f"n{n}.txt"


def test_index_changes_are_seen_by_an_open_store(world):
    (world.notes / "a.md").write_text("The spare key is under the mat.")
    first = world.store()
    first.ingest()
    assert "mat" in first.search("spare key")[0].text
    (world.notes / "a.md").write_text("The spare key is in the shed.")
    world.store().ingest()
    assert "shed" in first.search("spare key")[0].text


def test_word_index_is_built_for_an_index_made_by_an_older_version(world):
    (world.notes / "a.md").write_text(NOTE)
    world.store().ingest()
    (world.folder / "data" / "words.db").unlink()
    store = world.store()
    assert store._word_matches("Where is the backup drive kept?") == ["a.md#0"]


def test_short_note_is_found_when_books_contain_all_the_words_too(world):
    for book in range(12):
        text = "The backup drive is kept safe. Is the backup drive kept? " * 400
        (world.notes / f"book{book}.txt").write_text(text)
    (world.notes / "test-note.md").write_text(NOTE)
    store = world.store()
    store.ingest()
    assert store.search("Where is the backup drive kept?")[0].source == "test-note.md"


def test_tabs_between_words_are_removed(tmp_path):
    assert split("You\tcan\tstore \t these", 100, 10) == ["You can store these"]


def test_files_and_passages_of_one_file(world):
    (world.notes / "a.md").write_text(NOTE)
    (world.notes / "b.md").write_text("apples")
    store = world.store()
    store.ingest()
    assert store.files() == {"a.md": 1, "b.md": 1}
    assert "Blue Heron" in store.passages_in("a.md", "apples")[0].text
    with pytest.raises(AssistantError, match="not in the index"):
        store.passages_in("missing.md", "apples")
