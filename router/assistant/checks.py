"""Check a local answer before it is trusted: does it answer, and do the notes support it?

Plain word checks decide the clear cases. The local model is asked a yes/no question only
for the unclear ones, and anything but a clear yes counts as no.
"""

import re

from .ollama import Ollama
from .store import Hit
from .words import key_words

# A reply that says the information is missing, however politely.
MISSING = re.compile(
    r"\bI (do not|don['\u2019]t) (know|have)\b"
    r"|\b(notes?|documents?|files?|text|passages?)\b[^.\n]{0,60}"
    r"\b(do|does|did)(n['\u2019]t| not)\s+(\w+\s+)?"
    r"(say|specify|mention|contain|include|state|provide|cover|describe|give|define|list|answer)\b"
    r"|\b(is|are|was) (no|not)\b[^.\n]{0,80}"
    r"\b(defined|specified|mentioned|stated|provided|listed|recorded|covered) (for|in|by|anywhere)\b"
    r"|\bno (information|mention|details?|record) (about|of|on|in|for|regarding)\b",
    re.I,
)
# Wider signs that a reply might not answer. The model is asked about these.
HEDGE = re.compile(
    r"\b(no|not|cannot|unable|unclear|unknown|unspecified|however|instead|depends)\b|n['\u2019]t\b",
    re.I,
)
NEGATION = re.compile(r"\b(no|not|never|none|neither|without|cannot)\b|n['\u2019]t\b", re.I)
FILLER = {"according", "based", "note", "notes", "provided", "specifically", "mentioned", "stated"}
UNCLEAR_COVERAGE = 0.5

GIVES_ANSWER = """You check a reply to a question. Reply with one word.
YES if the reply gives the information that was asked for. "It is not allowed" or "No" can be \
a real answer.
NO if the reply says or implies that the information is missing, unknown or not specified, \
or answers something else."""

IS_SUPPORTED = """You check an answer against notes. Reply with one word.
YES if the notes clearly state everything in the answer.
NO if any name, number, place or detail in the answer is missing from the notes or differs, \
or if you are not sure."""


def is_missing_answer(question: str, reply: str, uses_notes: bool, ollama: Ollama) -> bool:
    """True if the reply only says that the information isn't there.

    General answers often say "not" or "however", so the model is only asked about replies
    that use the notes.
    """
    if MISSING.search(reply):
        return True
    if not uses_notes or not HEDGE.search(reply):
        return False
    return not ollama.yes(GIVES_ANSWER, f"QUESTION:\n{question}\n\nREPLY:\n{reply}")


def _stem(word: str) -> str:
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) >= len(ending) + 3:
            return word[: -len(ending)]
    return word


def _stems(text: str) -> set[str]:
    return {_stem(w) for w in key_words(text)}


def find_support(question: str, reply: str, hits: list[Hit], ollama: Ollama) -> list[int]:
    """Numbers of the notes that support an uncited reply, or nothing if any part is unsupported.

    Each sentence that adds something to the question must match one note: all of its
    numbers, and all of its words. If only most words match, the model must confirm.
    """
    if not hits:
        return []
    filler = {_stem(w) for w in FILLER}
    asked = _stems(question)
    notes = [_stems(f"{h.source} {h.text}") for h in hits]
    support: set[int] = set()
    unclear = False
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", re.sub(r"\[[\d,\s]+\]", "", reply)):
        words = _stems(sentence) - filler
        if not words - asked:
            continue
        shares = [len(words & note) / len(words) for note in notes]
        best = max(range(len(hits)), key=lambda n: shares[n])
        numbers = {w for w in words if any(c.isdigit() for c in w)}
        if shares[best] < UNCLEAR_COVERAGE or not numbers <= notes[best]:
            return []
        flipped = NEGATION.search(sentence) and not NEGATION.search(hits[best].text)
        unclear = unclear or shares[best] < 1 or bool(flipped)
        support.add(best + 1)
    if unclear and support:
        passages = "\n\n".join(hits[n - 1].text for n in sorted(support))
        prompt = f"NOTES:\n{passages}\n\nQUESTION:\n{question}\n\nANSWER:\n{reply}"
        if not ollama.yes(IS_SUPPORTED, prompt):
            return []
    return sorted(support)
