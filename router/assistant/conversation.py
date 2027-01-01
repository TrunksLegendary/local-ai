"""Turn a follow-up such as "and the router?" into a question that stands on its own."""

import re
from dataclasses import dataclass

from .ollama import Ollama
from .words import key_words

HISTORY_MESSAGES = 6
MESSAGE_CHARS = 800
FOOTER = "\n\n---\n"  # separates an answer from the router's own remarks in Open WebUI

REWRITE = """You rewrite the user's last message so it can be understood without the conversation.
Replace words such as "it", "that" or "the second one" with what they refer to.
Keep every name, number and detail. Do not answer the message and do not add anything new.
If the message already makes sense alone, repeat it exactly.
Reply with the rewritten message only."""


@dataclass(frozen=True)
class Turn:
    question: str  # stands on its own
    history: str  # earlier messages; empty if the question doesn't depend on them


def format_history(messages: list[dict]) -> str:
    """The latest messages as text, without the router's own remarks."""
    lines = []
    for message in messages[-HISTORY_MESSAGES:]:
        text = message["content"].split(FOOTER)[0].strip()
        if len(text) > MESSAGE_CHARS:
            text = text[:MESSAGE_CHARS] + " ..."
        if text:
            lines.append(f"{'User' if message['role'] == 'user' else 'Assistant'}: {text}")
    return "\n".join(lines)


def resolve(question: str, messages: list[dict], ollama: Ollama) -> Turn:
    """Work out what a message in a conversation is asking."""
    history = format_history(messages)
    if not history:
        return Turn(question, "")
    prompt = f"CONVERSATION:\n{history}\n\nLAST MESSAGE:\n{question}"
    rewritten = ollama.chat(REWRITE, prompt, max_tokens=300)
    text = re.sub(r"^(rewritten message|last message)\s*:\s*", "", rewritten.text, flags=re.I)
    text = text.strip().strip('"').strip()
    if rewritten.truncated or not text:
        return Turn(question, history)
    if set(key_words(text)) <= set(key_words(question)):
        return Turn(question, "")  # nothing had to be filled in, so it stands alone
    return Turn(text, history)
