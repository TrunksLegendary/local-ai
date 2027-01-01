import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from assistant.conversation import FOOTER, REWRITE, format_history
from assistant.router import split_commands
from assistant.server import MODEL_ID, Service, make_server

QUESTION = "Where is the backup drive kept?"
ANSWER = "The backup drive is kept in the hallway cabinet [1].\nSTATUS: NOTES"


class Client:
    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}"

    def send(self, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json", **(headers or {})}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            request = urllib.request.Request(self.url + path, data, headers)
            with opener.open(request, timeout=20) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def chat(self, *texts, headers=None):
        roles = ("user", "assistant")
        messages = [{"role": roles[n % 2], "content": t} for n, t in enumerate(texts)]
        status, reply = self.send("/v1/chat/completions", {"messages": messages}, headers)
        assert status == 200, reply
        return json.loads(reply)["choices"][0]["message"]["content"]


@pytest.fixture
def client(world):
    (world.notes / "test-note.md").write_text(
        "The backup drive is kept in the hallway cabinet. The router restarted on 14 March 2026."
    )
    world.fake_ollama.reply = ANSWER
    router = world.router()
    server = make_server(Service(router, world.ollama), 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Client(server.server_address[1])
    server.shutdown()
    server.server_close()


def test_listens_on_this_computer_only(client, world):
    server = make_server(None, 0)
    assert server.server_address[0] == "127.0.0.1"
    server.server_close()


def test_lists_one_model(client):
    status, reply = client.send("/v1/models")
    assert status == 200 and [m["id"] for m in json.loads(reply)["data"]] == [MODEL_ID]


def test_answers_then_reuses_the_saved_answer(client, world):
    first = client.chat(QUESTION)
    assert first.startswith("The backup drive is kept in the hallway cabinet [1].")
    assert "test-note.md" in first and "Saved for next time" in first
    assert "Saved answer 1" in client.chat(QUESTION)
    assert len(world.fake_ollama.chats) == 1
    assert "Earlier answer" in client.chat(f"fresh: {QUESTION}")


def test_streams_in_the_format_open_webui_reads(client):
    body = {"stream": True, "messages": [{"role": "user", "content": QUESTION}]}
    _, reply = client.send("/v1/chat/completions", body)
    events = [line.removeprefix("data: ") for line in reply.split("\n\n") if line]
    assert events[-1] == "[DONE]"
    assert "hallway" in json.loads(events[0])["choices"][0]["delta"]["content"]
    assert json.loads(events[-2])["choices"][0]["finish_reason"] == "stop"


@pytest.mark.parametrize(
    "text, headers",
    [
        ("Name this chat", {"X-Task": "title_generation"}),
        ("### Task:\nGenerate a concise title summarizing the chat history.", None),
        ("Answer using the sources.\n<context>\n<source id=\"1\">x</source>\n</context>\nHi", None),
    ],
)
def test_background_requests_and_file_text_are_not_saved_or_logged(client, world, text, headers):
    world.fake_ollama.reply = "direct"
    assert client.chat(text, headers=headers) == "direct"
    assert world.saved.all() == [] and world.log.entries() == []
    assert world.fake_ollama.chats[0]["messages"] == [{"role": "user", "content": text}]


def test_says_so_when_it_cannot_read_an_attached_file(client, world):
    text = '<attached_files>\n<file name="a.txt"/>\n</attached_files>\n\nWhat is the total?'
    assert "can't open files" in client.chat(text)
    assert world.fake_ollama.chats == []


def rewriter(world, rewritten, answer):
    """Reply to the rewriting request with one text and to the question with another."""
    real = type(world.fake_ollama).__call__

    def call(self, request):
        if request.url.path == "/api/chat":
            system = json.loads(request.content)["messages"][0]["content"]
            self.reply = rewritten if system == REWRITE else answer
        return real(self, request)

    return call


def test_follow_up_uses_the_conversation_and_is_not_saved(client, world, monkeypatch):
    rewritten = "When was the router restarted?"
    answer = "It restarted on 14 March 2026 [1].\nSTATUS: NOTES"
    monkeypatch.setattr(type(world.fake_ollama), "__call__", rewriter(world, rewritten, answer))
    reply = client.chat("Tell me about the router", f"It is grey.{FOOTER}**Sources:** x", "and when?")
    assert "14 March 2026" in reply and f"Understood as: {rewritten}" in reply
    prompt = world.fake_ollama.chats[-1]["messages"][1]["content"]
    assert "Assistant: It is grey." in prompt and "Sources" not in prompt
    assert world.saved.all() == []


def test_new_topic_in_a_chat_is_saved_as_usual(client, world, monkeypatch):
    monkeypatch.setattr(type(world.fake_ollama), "__call__", rewriter(world, QUESTION, ANSWER))
    assert "Saved for next time" in client.chat("Hello", "Hi there", QUESTION)
    assert world.saved.all()[0].question == QUESTION


def test_long_history_is_shortened():
    messages = [{"role": "user", "content": "x" * 5000}] * 20
    assert len(format_history(messages)) < 6000


@pytest.mark.parametrize(
    "headers",
    [{"Host": "evil.example"}, {"Origin": "http://evil.example"}, {"Content-Type": "text/plain"}],
)
def test_web_pages_cannot_use_it(client, world, headers):
    body = {"messages": [{"role": "user", "content": QUESTION}]}
    status, _ = client.send("/v1/chat/completions", body, headers)
    assert status in {403, 415} and world.fake_ollama.chats == []


def test_bad_requests_get_an_error_not_a_crash(client):
    assert client.send("/v1/chat/completions", {"messages": []})[0] == 503
    assert client.send("/v1/chat/completions", [1])[0] == 400
    assert client.send("/v1/other", {})[0] == 404
    assert client.send("/v1/models")[0] == 200


def test_notes_indexed_in_another_window_are_found(client, world):
    client.chat(QUESTION)
    (world.notes / "new.md").write_text("The backup drive moved to the garage shelf.")
    script = (
        "import sys; from pathlib import Path; from tests.conftest import *\n"
        "class W(World):\n"
        "    def __init__(self, f): self.folder, self.fake_ollama = f, FakeOllama()\n"
        "print(W(Path(sys.argv[1])).store().ingest().added)"
    )
    root = Path(__file__).parent.parent
    done = subprocess.run(
        [sys.executable, "-c", script, str(world.folder)], cwd=root, capture_output=True, text=True
    )
    assert "new.md" in done.stdout, done.stderr
    assert "Saved answer" not in client.chat(QUESTION)
    assert "garage shelf" in world.fake_ollama.chats[-1]["messages"][1]["content"]


def test_commands_are_taken_off_the_question():
    assert split_commands("/fresh /cloud Hi") == ("Hi", {"fresh", "cloud"})
    assert split_commands("Fresh: Hi") == ("Hi", {"fresh"})
    assert split_commands("/freshwater fish") == ("/freshwater fish", set())
    assert split_commands("fresh bread recipe") == ("fresh bread recipe", set())
