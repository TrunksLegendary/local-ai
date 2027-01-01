import sqlite3

import pytest

from assistant.cli import show
from assistant.config import Prices
from assistant.saved import normalize
from assistant.usage import report

ON = '[escalation]\nenabled = true\nprovider = "anthropic"\nmodel = "test-model"\n'
UNSURE = "I don't know.\nSTATUS: UNSURE"
QUESTION = "Where is the backup drive kept?"


@pytest.fixture(autouse=True)
def setup(world, monkeypatch):
    (world.notes / "home.md").write_text("The backup drive is kept in the hallway cabinet.")
    monkeypatch.setenv("ROUTER_API_KEY", "secret-key")
    world.fake_ollama.reply = "In the hallway cabinet [1].\nSTATUS: NOTES"


def test_same_question_is_answered_once(world):
    router = world.router()
    assert router.ask(QUESTION).saved
    again = router.ask("  where is the BACKUP drive  kept")
    assert again.reused.text == "In the hallway cabinet [1]."
    assert again.reused.sources == ["[1] home.md"]
    assert len(world.fake_ollama.chats) == 1 and world.fake_ollama.comparisons == []


def test_saved_answers_survive_a_restart(world):
    world.router().ask(QUESTION)
    assert world.router().ask(QUESTION).reused


def test_similar_question_is_reused_only_if_the_model_confirms(world):
    router = world.router("[saved_answers]\nmin_similarity = 0.6\n")
    router.ask(QUESTION)
    similar = "Where is the backup drive stored?"
    assert not router.ask(similar).reused  # the model said NO
    assert QUESTION in world.fake_ollama.comparisons[0] and similar in world.fake_ollama.comparisons[0]
    world.fake_ollama.same_question = "**Yes**."
    assert router.ask("Where is the backup drive located?").reused


def test_different_numbers_are_never_the_same_question(world):
    router = world.router("[saved_answers]\nmin_similarity = 0.0\n")
    world.fake_ollama.same_question = "YES"
    world.fake_ollama.reply = "Four.\nSTATUS: GENERAL"
    router.ask("What is 2 plus 2?")
    assert not router.ask("What is 2 plus 3?").reused
    assert world.fake_ollama.comparisons == []


def test_normalize_keeps_meaningful_symbols():
    assert normalize("What is C++?") != normalize("What is C?")
    assert normalize("What is C# ?") != normalize("What is C?")


@pytest.mark.parametrize("change", ["edit", "add", "delete"])
def test_changed_notes_make_it_ask_again(world, change):
    (world.notes / "other.md").write_text("The spare backup drive is at work.")
    router = world.router()
    router.ask(QUESTION)
    if change == "edit":
        (world.notes / "home.md").write_text("The backup drive is kept in the garage.")
    elif change == "add":
        (world.notes / "new.md").write_text("The backup drive moved to the garage.")
    else:
        (world.notes / "home.md").unlink()
    world.index.ingest()
    assert not router.ask(QUESTION).reused
    assert router.ask(QUESTION).reused  # the new answer is saved in its place


def test_unrelated_note_changes_keep_saved_answers(world):
    router = world.router()
    router.ask(QUESTION)
    (world.notes / "recipe.md").write_text("Whisk three eggs with sugar.")
    world.index.ingest()
    assert router.ask(QUESTION).reused


def test_fresh_verifies_and_replaces_the_saved_answer(world):
    router = world.router()
    router.ask(QUESTION)
    world.fake_ollama.reply = "In the cabinet by the door [1].\nSTATUS: NOTES"
    outcome = router.ask(QUESTION, fresh=True)
    assert outcome.previous.text == "In the hallway cabinet [1]." and outcome.saved
    assert router.ask(QUESTION).reused.text == "In the cabinet by the door [1]."
    assert len(world.saved.all()) == 1


def test_doubtful_fresh_answer_does_not_replace_the_saved_one(world, capsys):
    router = world.router()
    router.ask(QUESTION)
    world.fake_ollama.reply = UNSURE
    outcome = router.ask(QUESTION, fresh=True)
    assert outcome.previous and not outcome.saved
    show(outcome, QUESTION, world.config())
    assert "Still saved" in capsys.readouterr().out
    assert router.ask(QUESTION).reused


def test_doubtful_and_time_sensitive_answers_are_not_saved(world):
    router = world.router()
    world.fake_ollama.reply = "An answer.\nSTATUS: GENERAL"
    for question in ("What is the latest version of Python?", "How old is the house?"):
        assert router.ask(question).local.doubt == ""
    world.fake_ollama.reply = UNSURE
    router.ask(QUESTION)
    assert world.saved.all() == []


def test_paid_answers_are_not_bought_twice(world):
    router = world.router(ON)
    world.fake_ollama.reply = UNSURE
    question = "Where should a backup drive be kept?"
    assert router.ask(question).cloud
    assert router.ask(question).reused.paid
    assert router.ask(question, want_cloud=True).reused.paid
    # The notes changed, so the local model tries again, but still can't answer.
    (world.notes / "home.md").write_text("The backup drive is black.")
    world.index.ingest()
    assert router.ask(question).reused.paid
    assert len(world.fake_cloud.requests) == 1
    # If it now can, its answer wins.
    world.fake_ollama.reply = "Somewhere safe [1].\nSTATUS: NOTES"
    assert router.ask(question).local.text == "Somewhere safe [1]."


def test_asking_for_the_paid_model_skips_a_saved_local_answer(world):
    router = world.router(ON)
    world.fake_ollama.reply = "The moon pulls the sea.\nSTATUS: GENERAL"
    assert router.ask("How do tides work?").saved
    assert router.ask("How do tides work?", want_cloud=True).cloud


def test_old_answers_and_other_models_are_asked_again(world):
    router = world.router()
    router.ask(QUESTION)
    with sqlite3.connect(world.saved.path) as db:
        db.execute("UPDATE answers SET saved = '2020-01-01T00:00:00'")
    db.close()
    assert not router.ask(QUESTION).reused
    assert not world.router('[local]\nchat_model = "other:7b"\n').ask(QUESTION).reused


def test_saving_can_be_switched_off(world):
    router = world.router("[saved_answers]\nenabled = false\n")
    router.ask(QUESTION)
    assert not router.ask(QUESTION).reused and not world.saved.path.exists()


def test_forget(world):
    router = world.router()
    router.ask(QUESTION)
    answer = world.saved.all()[0]
    assert world.saved.forget(answer.id) and not world.saved.forget(answer.id)
    assert not router.ask(QUESTION).reused


def test_report_counts_reused_answers(world):
    router = world.router()
    router.ask(QUESTION)
    router.ask(QUESTION)
    text = report(world.log.entries(), Prices())
    assert "Answered by the local model:  1" in text and "Reused a saved answer:        1" in text
    assert "200 in, 40 out" in text


def test_reused_answer_is_labelled(world, capsys):
    router = world.router("[saved_answers]\nmin_similarity = 0.6\n")
    router.ask(QUESTION)
    world.fake_ollama.same_question = "YES"
    new = "Where is the backup drive stored?"
    show(router.ask(new), new, world.config())
    out = capsys.readouterr().out
    assert "[1] home.md" in out and "saved answer 1" in out and f"You asked then: {QUESTION}" in out
