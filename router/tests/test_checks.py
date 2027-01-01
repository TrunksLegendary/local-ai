"""Uses replies that qwen3.5:9b really gave."""

import pytest

from assistant.checks import MISSING

QUESTION = "Where is the backup drive kept?"
UNCITED = "The backup drive is kept in the hallway cabinet.\nSTATUS: NOTES"
UNHELPFUL = """Based on the provided notes, specifically note [1], there is no single fixed \
location defined for the "backup drive" itself (e.g., a specific network path or external device \
name). Instead, the instructions describe **how** to create the backup and where the data is \
stored before being copied:

*   This archive is then saved **to an encrypted drive**.

Therefore, the backup data resides on whatever encrypted drive you specify.
STATUS: NOTES"""


@pytest.fixture(autouse=True)
def notes(world):
    (world.notes / "guide.txt").write_text("Copy rag_db and your notes to an encrypted drive.")
    (world.notes / "test-note.md").write_text(
        "# Home network test note\n\nThe guest Wi-Fi is called Blue Heron.\n"
        "The router was last restarted on 14 March 2026.\n"
        "The backup drive is kept in the hallway cabinet.\n"
    )


def ask(world, reply, question=QUESTION):
    router = world.router()
    world.fake_ollama.reply = reply
    return router.ask(question)


def test_correct_answer_without_a_citation_is_matched_and_saved(world):
    outcome = ask(world, UNCITED)
    assert outcome.saved and outcome.reason == ""
    assert [h.source for _, h in outcome.local.sources] == ["test-note.md"]
    again = world.router().ask(QUESTION)
    assert "test-note.md (matched by the router)" in again.reused.sources[0]


def test_reply_that_only_says_it_is_missing_is_not_saved(world):
    outcome = ask(world, UNHELPFUL)
    assert outcome.local.sources and not outcome.saved
    assert "doesn't give the information" in outcome.reason


@pytest.mark.parametrize(
    "reply",
    [
        "The provided notes do not specify a physical location for the backup drive [1].",
        "The text does not specify a physical location [1].",
        "However, the notes do not actually mention where it is [1].",
        "I don\u2019t know.",
        "There is no information about the backup drive in your notes.",
        "The location is not mentioned in the notes.",
    ],
)
def test_ways_of_saying_it_is_missing(reply):
    assert MISSING.search(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "The backup drive is kept in the hallway cabinet.",
        "No, pets are not allowed in the building.",
        "Python does not include a switch statement before version 3.10.",
        "There is no charge for the first year.",
    ],
)
def test_real_answers_with_no_or_not_are_left_to_the_model(reply):
    assert not MISSING.search(reply)


@pytest.mark.parametrize("model_says, saved", [("YES", True), ("NO", False), ("Hmm", False)])
def test_model_decides_when_a_reply_hedges(world, model_says, saved):
    world.fake_ollama.gives_answer = model_says
    assert ask(world, "It is not in the office, but in the cabinet [1].\nSTATUS: NOTES").saved is saved


@pytest.mark.parametrize(
    "reply, question",
    [
        ("The backup drive is kept in the garage.", QUESTION),  # a detail no note has
        ("The Wi-Fi password is Blue Heron.", "What is the Wi-Fi password?"),
        ("The router was restarted on 15 March 2026.", "When was the router last restarted?"),
        ("The backup drive is never kept in the hallway cabinet.", QUESTION),
        ("The backup drive is kept in the hallway cabinet. It is a red Samsung.", QUESTION),
        ("Yes.", "Is the backup drive in the cabinet?"),
    ],
)
def test_unsupported_uncited_answers_are_not_saved(world, reply, question):
    outcome = ask(world, reply + "\nSTATUS: NOTES", question)
    assert not outcome.saved and outcome.local.doubt


def test_paraphrase_needs_the_model_to_confirm(world):
    reply = "You store the backup drive in the hallway cabinet.\nSTATUS: NOTES"
    assert not ask(world, reply).saved
    world.fake_ollama.is_supported = "Yes."
    assert ask(world, reply).saved


def test_model_cannot_confirm_a_number_the_note_does_not_have(world):
    world.fake_ollama.is_supported = "YES"
    reply = "The router was last restarted on 15 March 2026.\nSTATUS: NOTES"
    assert not ask(world, reply, "When was the router last restarted?").saved


def test_answer_from_two_notes_lists_both(world):
    (world.notes / "car.md").write_text("The car is parked in bay nine.")
    reply = "The backup drive is kept in the hallway cabinet. The car is parked in bay nine."
    outcome = ask(world, reply, "Where is the backup drive kept and where is the car parked?")
    assert {h.source for _, h in outcome.local.sources} == {"test-note.md", "car.md"}


def test_general_answers_with_however_are_saved_without_a_check(world):
    world.fake_ollama.gives_answer = "NO"
    assert ask(world, "Whales are mammals. However, sharks are not.\nSTATUS: GENERAL").saved
