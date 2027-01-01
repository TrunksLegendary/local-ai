"""Talk to Ollama on this computer. This is the only code that sends note text anywhere."""

import re
from dataclasses import dataclass

import httpx

from .config import Local
from .errors import AssistantError


@dataclass(frozen=True)
class ChatReply:
    text: str
    truncated: bool
    input_tokens: int
    output_tokens: int


class Ollama:
    def __init__(self, settings: Local, transport: httpx.BaseTransport | None = None):
        self._settings = settings
        # trust_env=False: never route notes through a proxy set in the environment.
        self._http = httpx.Client(
            base_url=settings.ollama_url,
            timeout=httpx.Timeout(settings.timeout_seconds, connect=5),
            trust_env=False,
            transport=transport,
        )

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            response = self._http.request(method, path, json=body)
        except httpx.TimeoutException:
            raise AssistantError(
                "Ollama took too long to answer. Run 'ollama ps' to see whether the model "
                "is on the GPU, and close games or LM Studio if memory is full."
            ) from None
        except httpx.HTTPError:
            raise AssistantError(
                f"Can't reach Ollama at {self._settings.ollama_url}. "
                "Open Ollama from the Start menu, then try again."
            ) from None
        if response.status_code != 200:
            raise AssistantError(f"Ollama error {response.status_code}: {response.text[:300]}")
        return response.json()

    def models(self) -> list[str]:
        return [m["name"] for m in self._call("GET", "/api/tags").get("models", [])]

    def embed(self, texts: list[str]) -> list[list[float]]:
        body = {"model": self._settings.embed_model, "input": texts}
        vectors = self._call("POST", "/api/embed", body).get("embeddings", [])
        if len(vectors) != len(texts):
            raise AssistantError("Ollama returned the wrong number of embeddings")
        return vectors

    def yes(self, system: str, user: str) -> bool:
        """Ask a yes/no question. Anything but a clear yes counts as no."""
        return re.match(r"\W*yes\b", self.chat(system, user, max_tokens=5).text, re.I) is not None

    def chat(self, system: str, user: str, max_tokens: int | None = None) -> ChatReply:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        return self.converse(messages, max_tokens)

    def converse(self, messages: list[dict], max_tokens: int | None = None) -> ChatReply:
        data = self._call(
            "POST",
            "/api/chat",
            {
                "model": self._settings.chat_model,
                "messages": messages,
                "stream": False,
                "think": False,
                "options": {
                    "num_ctx": self._settings.context_tokens,
                    "num_predict": max_tokens or self._settings.max_answer_tokens,
                    "temperature": 0.2,
                },
            },
        )
        return ChatReply(
            text=data["message"]["content"].strip(),
            truncated=data.get("done_reason") == "length",
            input_tokens=data.get("prompt_eval_count") or 0,
            output_tokens=data.get("eval_count") or 0,
        )
