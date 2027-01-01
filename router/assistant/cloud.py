"""The paid model. This is the only code that contacts the internet.

ask() accepts the question and nothing else, so notes, sources and local answers
have no way in.
"""

import os
from dataclasses import dataclass

import httpx

from .config import Escalation
from .errors import AssistantError

DEFAULT_URLS = {
    "anthropic": "https://api.anthropic.com/v1",
    "openai": "https://api.openai.com/v1",
}


@dataclass(frozen=True)
class CloudReply:
    text: str
    truncated: bool
    input_tokens: int
    output_tokens: int


class Cloud:
    def __init__(self, settings: Escalation, transport: httpx.BaseTransport | None = None):
        self._settings = settings
        self._transport = transport

    def ask(self, question: str) -> CloudReply:
        s = self._settings
        if not s.enabled:
            raise AssistantError("escalation is off")
        key = os.environ.get(s.api_key_env, "").strip()
        if not key:
            raise AssistantError(f"no API key, because {s.api_key_env} is empty")

        body = {"model": s.model, "messages": [{"role": "user", "content": question}]}
        if s.provider == "anthropic":
            path = "/messages"
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            body["max_tokens"] = s.max_answer_tokens
        else:
            path = "/chat/completions"
            headers = {"Authorization": f"Bearer {key}"}
            body["max_completion_tokens"] = s.max_answer_tokens

        url = (s.base_url or DEFAULT_URLS[s.provider]).rstrip("/") + path
        try:
            with httpx.Client(timeout=s.timeout_seconds, transport=self._transport) as http:
                response = http.post(url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise AssistantError(f"the paid model can't be reached ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise AssistantError(
                f"the paid model returned error {response.status_code}: {response.text[:300]}"
            )
        data = response.json()
        return _read_anthropic(data) if s.provider == "anthropic" else _read_openai(data)


def _read_anthropic(data: dict) -> CloudReply:
    usage = data["usage"]
    return CloudReply(
        text="".join(b["text"] for b in data["content"] if b["type"] == "text").strip(),
        truncated=data.get("stop_reason") == "max_tokens",
        input_tokens=usage["input_tokens"],
        output_tokens=usage["output_tokens"],
    )


def _read_openai(data: dict) -> CloudReply:
    choice, usage = data["choices"][0], data.get("usage") or {}
    return CloudReply(
        text=(choice["message"].get("content") or "").strip(),
        truncated=choice.get("finish_reason") == "length",
        input_tokens=usage.get("prompt_tokens", 0),
        output_tokens=usage.get("completion_tokens", 0),
    )
