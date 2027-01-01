import json

import pytest

NOTE = "The backup drive is kept in the hallway cabinet behind the blue winter coats."
ON = '[escalation]\nenabled = true\nprovider = "anthropic"\nmodel = "test-model"\n'
UNSURE = "I don't know.\nSTATUS: UNSURE"


@pytest.fixture(autouse=True)
def setup(world, monkeypatch):
    (world.notes / "home.md").write_text(NOTE, encoding="utf-8")
    monkeypatch.setenv("ROUTER_API_KEY", "secret-key")


def test_answers_from_notes_with_a_source_and_sends_nothing(world):
    router = world.router(ON)
    world.fake_ollama.reply = "In the hallway cabinet [1].\nSTATUS: NOTES"
    outcome = router.ask("Where is the backup drive kept?")
    assert outcome.local.text == "In the hallway cabinet [1]."
    assert [h.source for _, h in outcome.local.sources] == ["home.md"]
    assert NOTE in world.fake_ollama.chats[0]["messages"][1]["content"]
    assert outcome.reason == "" and world.fake_cloud.requests == []


def test_escalation_is_off_by_default(world):
    router = world.router()
    world.fake_ollama.reply = UNSURE
    for want_cloud in (False, True):
        outcome = router.ask("What is the capital of Peru?", want_cloud)
        assert outcome.blocked == "escalation is off"
    assert world.fake_cloud.requests == [] and world.approvals == []


def test_low_confidence_escalates_with_the_question_only(world):
    router = world.router(ON)
    world.fake_ollama.reply = "It may be the hallway cabinet.\nSTATUS: UNSURE"
    question = "Where should a backup drive be kept?"
    outcome = router.ask(question)
    assert outcome.cloud.text == "cloud answer"
    # The note was found and used locally...
    assert NOTE in world.fake_ollama.chats[0]["messages"][1]["content"]
    # ...but the whole request to the paid model is the question and settings.
    body = json.loads(world.fake_cloud.requests[0].content)
    assert body == {
        "model": "test-model",
        "max_tokens": 4000,
        "messages": [{"role": "user", "content": question}],
    }


def test_explicit_request_escalates_even_when_local_is_confident(world):
    outcome = world.router(ON).ask("What is 2 + 2?", want_cloud=True)
    assert outcome.cloud and "you asked" in outcome.reason
    assert len(world.fake_ollama.chats) == 1  # local still went first


@pytest.mark.parametrize(
    "question",
    [
        "Write a complete web application for tracking recipes",
        "Prove that the square root of 2 is irrational",
        "Write a 2000-word essay on tides",
        "word " * 401,
    ],
)
def test_big_tasks_escalate(world, question):
    assert world.router(ON).ask(question).cloud


@pytest.mark.parametrize(
    "question", ["How do I reverse a list in Python?", "Write a script to rename files"]
)
def test_everyday_questions_stay_local(world, question):
    outcome = world.router(ON).ask(question)
    assert outcome.reason == "" and not world.fake_cloud.requests


def test_personal_questions_stay_local_unless_asked(world):
    router = world.router(ON)
    world.fake_ollama.reply = UNSURE
    outcome = router.ask("What is my licence plate number?")
    assert "personal" in outcome.blocked and not world.fake_cloud.requests
    assert router.ask("What is my licence plate number?", want_cloud=True).cloud


def test_pasted_note_text_is_never_sent(world):
    router = world.router(ON)
    question = f"Summarize this: {NOTE.upper()}"
    outcome = router.ask(question, want_cloud=True)
    assert "copied from your notes" in outcome.blocked
    assert world.fake_cloud.requests == [] and world.approvals == []


def test_nothing_is_sent_without_approval(world):
    world.approve_answer = False
    outcome = world.router(ON).ask("What is 2 + 2?", want_cloud=True)
    assert "did not approve" in outcome.blocked and not world.fake_cloud.requests
    assert world.approvals == ["What is 2 + 2?"]


def test_confirm_can_be_switched_off(world):
    assert world.router(ON + "confirm = false\n").ask("What is 2 + 2?", want_cloud=True).cloud
    assert world.approvals == []


def test_missing_key_or_provider_error_keeps_the_local_answer(world, monkeypatch):
    router = world.router(ON)
    world.fake_cloud.status = 529
    outcome = router.ask("What is 2 + 2?", want_cloud=True)
    assert outcome.local.text == "The answer is 4." and "529" in outcome.blocked
    monkeypatch.delenv("ROUTER_API_KEY")
    assert "no API key" in router.ask("What is 2 + 2?", want_cloud=True).blocked
    assert len(world.fake_cloud.requests) == 1


def test_openai_request_shape(world):
    extra = ON.replace("anthropic", "openai")
    outcome = world.router(extra).ask("What is 2 + 2?", want_cloud=True)
    request = world.fake_cloud.requests[0]
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer secret-key"
    assert "max_completion_tokens" in json.loads(request.content)
    assert (outcome.cloud.input_tokens, outcome.cloud.output_tokens) == (30, 40)


def test_question_too_long_for_context_skips_the_local_model(world):
    outcome = world.router().ask("word " * 6000)
    assert "too long" in outcome.reason and world.fake_ollama.chats == []


def test_prompt_always_fits_the_context(world):
    for n in range(6):
        (world.notes / f"n{n}.txt").write_text("tides moon " * 400, encoding="utf-8")
    world.router().ask("tides moon " + "x" * 12000)
    request = world.fake_ollama.chats[0]
    size = sum(len(m["content"]) for m in request["messages"]) / 3
    assert size + 1500 < request["options"]["num_ctx"]
    assert request["think"] is False
