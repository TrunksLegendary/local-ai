"""A pretend Ollama, so the tests need no GPU, no models and no network."""

import json
import re
import zlib

import httpx
import pytest

from assistant import config as config_module
from assistant.cloud import Cloud
from assistant.ollama import Ollama
from assistant.router import Router
from assistant.checks import GIVES_ANSWER, IS_SUPPORTED
from assistant.saved import SAME_QUESTION, SavedAnswers
from assistant.store import Store
from assistant.usage import UsageLog

DIMENSIONS = 2048


def fake_vector(text: str) -> list[float]:
    """Texts that share words get similar vectors."""
    vector = [0.0] * DIMENSIONS
    vector[0] = 0.01  # never all zero
    for word in set(re.findall(r"\w+", text.lower())):
        vector[1 + zlib.crc32(word.encode()) % (DIMENSIONS - 1)] = 1.0
    return vector


class FakeOllama:
    def __init__(self):
        self.reply = "The answer is 4.\nSTATUS: GENERAL"
        self.done_reason = "stop"
        self.same_question = "NO"
        self.gives_answer = "YES"
        self.is_supported = "NO"
        self.comparisons: list[str] = []
        self.chats: list[dict] = []
        self.embedded: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            names = ["qwen3.5:9b-q4_K_M", "nomic-embed-text:latest"]
            return httpx.Response(200, json={"models": [{"name": n} for n in names]})
        body = json.loads(request.content)
        if request.url.path == "/api/embed":
            self.embedded += body["input"]
            vectors = [fake_vector(t) for t in body["input"]]
            return httpx.Response(200, json={"embeddings": vectors})
        system = body["messages"][0]["content"]
        if system == SAME_QUESTION:
            self.comparisons.append(body["messages"][1]["content"])
        yes_no = {
            SAME_QUESTION: self.same_question,
            GIVES_ANSWER: self.gives_answer,
            IS_SUPPORTED: self.is_supported,
        }
        if system in yes_no:
            return httpx.Response(200, json={"message": {"content": yes_no[system]}})
        self.chats.append(body)
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": self.reply},
                "done_reason": self.done_reason,
                "prompt_eval_count": 100,
                "eval_count": 20,
            },
        )


class FakeCloud:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="overloaded")
        if request.url.path.endswith("/messages"):
            data = {
                "content": [{"type": "text", "text": "cloud answer"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 30, "output_tokens": 40},
            }
        else:
            data = {
                "choices": [{"message": {"content": "cloud answer"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 40},
            }
        return httpx.Response(200, json=data)


class World:
    """Everything a test needs, wired together in a temporary folder."""

    def __init__(self, folder):
        self.folder = folder
        self.notes = folder / "notes"
        self.notes.mkdir()
        self.fake_ollama = FakeOllama()
        self.fake_cloud = FakeCloud()
        self.approvals: list[str] = []
        self.approve_answer = True

    def config(self, extra: str = ""):
        path = self.folder / "config.toml"
        path.write_text(
            "[paths]\nnotes = 'notes'\ndata = 'data'\n"
            "[search]\nmin_similarity = 0.1\n" + extra,
            encoding="utf-8",
        )
        return config_module.load(path)

    def store(self, config=None):
        config = config or self.config()
        self.ollama = Ollama(config.local, httpx.MockTransport(self.fake_ollama))
        return Store(config, self.ollama)

    def router(self, extra: str = ""):
        config = self.config(extra)
        store = self.store(config)
        store.ingest()
        self.log = UsageLog(config.paths.data)

        def approve(question, reason):
            self.approvals.append(question)
            return self.approve_answer

        cloud = Cloud(config.escalation, httpx.MockTransport(self.fake_cloud))
        self.saved = SavedAnswers(config, store, self.ollama)
        self.index = store
        return Router(config, store, self.saved, self.ollama, cloud, self.log, approve)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)
