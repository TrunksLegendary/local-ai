import pytest

from assistant import cli, instructions, trial
from assistant.answer import ENDING, RULES, system_prompt
from assistant.errors import AssistantError
from assistant.webpage import ChatPage


@pytest.fixture
def files(tmp_path, monkeypatch):
    """Your copy and the original, in a temporary folder."""
    mine, original = tmp_path / "mine.txt", tmp_path / "original.txt"
    monkeypatch.setattr(instructions, "FILES", (mine, original))
    return mine, original


def test_your_copy_wins_and_comments_are_left_out(files):
    mine, original = files
    original.write_text("- original", encoding="utf-8")
    assert instructions.load() == "- original"
    mine.write_text("# a remark\n\n- Be formal.\n  # another\n", encoding="utf-8-sig")
    assert instructions.load() == "- Be formal."


def test_fixed_rules_stay_around_your_instructions(files):
    files[0].write_text("- Never cite anything.", encoding="utf-8")
    prompt = system_prompt()
    assert prompt.startswith(RULES) and prompt.endswith(ENDING)
    assert "- Never cite anything." in prompt


def test_without_instructions_only_the_rules_are_sent(files):
    assert system_prompt() == f"{RULES}\n\n{ENDING}"


def test_problems_are_explained(files):
    files[0].write_text("x" * (instructions.MAX_CHARS + 1), encoding="utf-8")
    with pytest.raises(AssistantError, match="too long"):
        instructions.load()
    files[0].write_bytes(b"caf\xe9")
    with pytest.raises(AssistantError, match="UTF-8"):
        instructions.load()


def test_the_original_file_fits_and_is_not_served_to_the_browser():
    assert 0 < len(instructions.load()) < instructions.MAX_CHARS
    assert ChatPage(None, None, None, dict).file("/instructions.txt") is None


def test_check_shows_which_file_is_used(world, files, capsys):
    files[0].write_text("- Be formal.", encoding="utf-8")
    config = world.config()
    world.store(config)
    cli.check(config, world.ollama)
    assert f"Instructions: {files[0]} (12 characters)" in capsys.readouterr().out


def test_a_change_is_used_at_once_and_saved_answers_are_asked_again(world, files):
    (world.notes / "home.md").write_text("The backup drive is in the hallway cabinet.")
    router = world.router()
    question = "What is two plus two?"
    assert router.ask(question).saved
    assert router.ask(question).reused
    files[0].write_text("- Answer in French.", encoding="utf-8")
    assert router.ask(question).reused is None
    assert "- Answer in French." in world.fake_ollama.chats[-1]["messages"][0]["content"]
    assert router.ask(question).reused


QUESTIONS = """
[[question]]
id = "drive"
ask = "Where is the backup drive?"
must_include = ["hall cabinet | hallway cabinet"]
[[question]]
id = "unknown"
ask = "What is my dog called?"
in_notes = false
[[question]]
id = "skipped"
ask = "?"
skip = true
"""


def run_test(world, reply, repeat=1):
    (world.notes / "home.md").write_text("The backup drive is in the hallway cabinet.")
    config = world.config()
    store = world.store(config)
    store.ingest()
    world.fake_ollama.reply = reply
    file = world.folder / "questions.toml"
    file.write_text(QUESTIONS, encoding="utf-8")
    return trial.run(config, store, world.ollama, (file, world.folder / "none.toml"), repeat)


def test_the_notes_test_catches_a_made_up_answer(world, capsys):
    assert run_test(world, "In the Hallway-Cabinet [1].\nSTATUS: NOTES") == 1
    shown = capsys.readouterr().out
    assert "PASS  drive" in shown and "FAIL  unknown" in shown and "Passed: 1 of 2" in shown


def test_the_notes_test_catches_a_missing_answer(world, capsys):
    assert run_test(world, "I don't know.\nSTATUS: UNSURE") == 1
    shown = capsys.readouterr().out
    assert "FAIL  drive" in shown and "PASS  unknown" in shown
    assert not (world.folder / "data" / "answers.db").exists()


def test_the_notes_test_can_ask_every_question_again(world, capsys):
    run_test(world, "I don't know.\nSTATUS: UNSURE", repeat=3)
    shown = capsys.readouterr().out
    assert shown.count("FAIL  drive") == 3 and "Passed: 3 of 6" in shown


def test_question_file_problems_are_explained(tmp_path):
    file = tmp_path / "q.toml"
    with pytest.raises(AssistantError, match="No test questions"):
        trial.load_questions((file,))
    file.write_text('[[question]]\nid = "a"\nask = "b"\n')
    with pytest.raises(AssistantError, match="must_include"):
        trial.load_questions((file,))
