import json
import threading
import urllib.error
import urllib.request

import pytest

from assistant.chats import Chats
from assistant.server import Service, make_server
from assistant.webpage import ROOT, ChatPage
from tests.test_server import ANSWER, QUESTION, Client, rewriter


class PageClient(Client):
    def api(self, method, path, body=None, headers=None):
        """Send what the page sends: its own address as Origin."""
        data = None if body is None else json.dumps(body).encode()
        headers = {
            "Content-Type": "application/json", "Origin": self.url,
            "Sec-Fetch-Site": "same-origin", **(headers or {}),
        }
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(self.url + path, data, headers, method=method)
        try:
            with opener.open(request, timeout=20) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def ask(self, text, chat=None):
        status, reply = self.api("POST", "/api/ask", {"text": text, "chat": chat})
        assert status == 200, reply
        return reply


@pytest.fixture
def client(world):
    (world.notes / "test-note.md").write_text(
        "The backup drive is kept in the hallway cabinet. The router restarted on 14 March 2026."
    )
    world.fake_ollama.reply = ANSWER
    service = Service(world.router(), world.ollama)
    world.chats = Chats(world.folder / "data")
    folders = (world.folder / "my-page", ROOT / "page")
    page = ChatPage(service, world.chats, world.saved, lambda: {"passages": 1}, folders)
    server = make_server(service, 0, page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield PageClient(server.server_address[1])
    server.shutdown()
    server.server_close()


def test_page_files_are_served_and_cannot_reach_the_internet(client):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(client.url) as reply:
        policy = reply.headers["Content-Security-Policy"]
        assert "<!DOCTYPE html>" in reply.read().decode()
    assert "default-src 'none'" in policy and "connect-src 'self'" in policy
    for name in ("app.js", "style.css", "icon.svg"):
        assert client.send(f"/{name}")[0] == 200


def test_your_own_file_is_used_instead(client, world):
    (world.folder / "my-page").mkdir()
    (world.folder / "my-page" / "style.css").write_text("/* mine */")
    assert client.send("/style.css") == (200, "/* mine */")
    assert client.send("/app.js")[0] == 200


@pytest.mark.parametrize(
    "path", ["/../config.toml", "/..%2fconfig.toml", "/..\\config.toml", "/config.toml", "/x/app.js"]
)
def test_nothing_outside_the_page_folder_is_served(client, path):
    assert client.send(path)[0] == 404


def test_question_is_answered_and_kept_in_the_history(client):
    reply = client.ask(QUESTION)
    question, answer = reply["messages"]
    assert question["content"] == QUESTION
    assert answer["content"] == "The backup drive is kept in the hallway cabinet [1]."
    assert answer["details"]["saved"] and answer["details"]["doubt"] == ""
    source = answer["details"]["sources"][0]
    assert source["label"] == "[1] test-note.md" and "hallway cabinet" in source["text"]
    listed = client.api("GET", "/api/chats")[1]["chats"]
    assert [(c["id"], c["title"]) for c in listed] == [(reply["chat"], QUESTION)]
    assert client.api("GET", f"/api/chats/{reply['chat']}")[1] == reply


def test_check_again_shows_the_new_and_the_earlier_answer(client, world):
    client.ask(QUESTION)
    reply = client.ask(QUESTION)
    reused = reply["messages"][-1]
    assert reused["details"]["reused"]["question"] == QUESTION
    world.fake_ollama.reply = "It is in the cabinet in the hallway [1].\nSTATUS: NOTES"
    status, reply = client.api("POST", "/api/check", {"message": reused["id"]})
    checked = reply["messages"][-1]
    assert status == 200 and len(reply["messages"]) == 3
    assert checked["content"].startswith("It is in the cabinet") and checked["details"]["checked"]
    previous = checked["details"]["previous"]
    assert previous["replaced"] and "hallway cabinet" in previous["text"]


def test_doubtful_check_keeps_the_saved_answer(client, world):
    reused = [client.ask(QUESTION) for _ in range(2)][1]["messages"][-1]
    world.fake_ollama.reply = "Maybe the attic.\nSTATUS: UNSURE"
    _, reply = client.api("POST", "/api/check", {"message": reused["id"]})
    details = reply["messages"][-1]["details"]
    assert details["doubt"] and not details["previous"]["replaced"]
    saved_id = details["previous"]["id"]
    assert client.api("DELETE", f"/api/saved/{saved_id}")[1] == {"deleted": True}
    assert world.saved.all() == []


def test_follow_up_uses_the_same_chat(client, world, monkeypatch):
    first = client.ask(QUESTION)
    rewritten = "When was the router restarted?"
    answer = "It restarted on 14 March 2026 [1].\nSTATUS: NOTES"
    monkeypatch.setattr(type(world.fake_ollama), "__call__", rewriter(world, rewritten, answer))
    reply = client.ask("and when was the other one?", first["chat"])
    assert reply["chat"] == first["chat"] and len(reply["messages"]) == 4
    assert reply["messages"][-1]["details"]["understood"] == rewritten
    assert "hallway cabinet" in world.fake_ollama.chats[-1]["messages"][1]["content"]


def test_deleted_chat_is_gone(client, world):
    chat = client.ask(QUESTION)["chat"]
    assert client.api("DELETE", f"/api/chats/{chat}")[1] == {"deleted": True}
    assert client.api("GET", f"/api/chats/{chat}")[0] == 404
    assert client.api("POST", "/api/ask", {"text": "Hi", "chat": chat})[0] == 404
    assert world.chats.add(chat, [("user", "late", {})]) is None
    assert QUESTION.encode() not in world.chats.path.read_bytes()
    assert len(world.saved.all()) == 1


def test_failed_question_is_not_added_to_the_history(client, world, monkeypatch):
    monkeypatch.setattr(world.ollama, "converse", lambda *a, **k: 1 / 0)
    status, reply = client.api("POST", "/api/ask", {"text": QUESTION})
    assert status == 500 and "ZeroDivisionError" in reply["error"]["message"]
    assert world.chats.all() == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:3000"},  # another program's page on this computer
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Host": "evil.example", "Origin": "http://evil.example"},
        {"Host": "host.docker.internal"},
    ],
)
def test_other_websites_cannot_use_it(client, world, headers):
    chat = client.ask(QUESTION)["chat"]
    for method, path, body in [
        ("GET", "/api/chats", None),
        ("GET", f"/api/chats/{chat}", None),
        ("DELETE", f"/api/chats/{chat}", None),
        ("POST", "/api/ask", {"text": "Hi"}),
    ]:
        assert client.api(method, path, body, headers)[0] == 403
    if "docker" not in headers.get("Host", ""):
        assert client.api("GET", "/v1/models", None, headers)[0] == 403
    assert len(world.chats.all()) == 1


@pytest.mark.parametrize(
    "path, body",
    [
        ("/api/ask", {}), ("/api/ask", {"text": " "}), ("/api/ask", {"text": "Hi", "chat": "1"}),
        ("/api/check", {"message": 99}), ("/api/check", {}),
    ],
)
def test_bad_page_requests_get_an_error(client, path, body):
    assert client.api("POST", path, body)[0] == 400
