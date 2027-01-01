"""Saved answers: reuse an earlier answer instead of asking the same question again.

A saved answer is reused when the question is the same, or when the local model
confirms that a similar question asks for the same thing. An answer from the local
model is reused only while a search of your notes still finds the same passages, so
editing, adding or deleting a relevant note makes the question get asked again. So does
changing your instructions.
"""

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from . import instructions
from .config import Config
from .ollama import Ollama
from .store import Hit, Store

# Answers to these go out of date by themselves.
TIME_SENSITIVE = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|now|current|currently|latest|newest|recent|recently"
    r"|weather|news|what time|this (week|weekend|month|year|morning|afternoon|evening)"
    r"|how old|ago|since|until|so far"
    r"|(next|last) (week|weekend|month|year))\b",
    re.I,
)
SIMILAR_MAX_CHARS = 1000  # longer questions are reused only when they are identical
SIMILAR_TRIES = 3

SAME_QUESTION = """You compare two questions. Reply with one word.
YES if both ask for exactly the same information, so one full answer fits both.
NO if they differ in any name, number, place, date, direction, condition or detail, \
or if you are not sure."""

SCHEMA = """CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    sources TEXT NOT NULL,
    paid INTEGER NOT NULL,
    model TEXT NOT NULL,
    evidence TEXT NOT NULL,
    saved TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    embed_model TEXT NOT NULL,
    vector BLOB NOT NULL
)"""
COLUMNS = "id, question, answer, sources, paid, model, evidence, saved, input_tokens, output_tokens"


@dataclass(frozen=True)
class SavedAnswer:
    id: int
    question: str
    text: str
    sources: list[str]  # lines such as "[1] notes.md"
    paid: bool
    model: str
    evidence: str
    saved: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Match:
    answer: SavedAnswer
    current: bool  # False when notes, instructions or the model changed, or it is too old


def normalize(question: str) -> str:
    """Ignore capitals, spacing and the final punctuation, and nothing else.

    Removing more would mix up questions such as "What is C?" and "What is C++?".
    """
    return " ".join(question.casefold().split()).rstrip("?!. ")


def evidence(hits: list[Hit]) -> str:
    """A fingerprint of what an answer rests on: the passages found, and your instructions."""
    lines = sorted(f"{h.label}\n{h.text}" for h in hits)
    lines.append(instructions.load())
    return hashlib.sha256("\0".join(lines).encode()).hexdigest()


def _numbers(text: str) -> list[str]:
    return sorted(re.findall(r"\d+(?:[.,:/-]\d+)*", text))


class SavedAnswers:
    def __init__(self, config: Config, store: Store, ollama: Ollama):
        self._settings = config.saved_answers
        self._local = config.local
        self._store = store
        self._ollama = ollama
        self.path: Path = config.paths.data / "answers.db"

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.execute(SCHEMA)
        return db

    def _rows(self, where: str = "", values: tuple = ()) -> list[SavedAnswer]:
        with closing(self._open()) as db:
            rows = db.execute(f"SELECT {COLUMNS} FROM answers {where}", values).fetchall()
        return [
            SavedAnswer(r[0], r[1], r[2], json.loads(r[3]), bool(r[4]), *r[5:]) for r in rows
        ]

    def usable_for(self, question: str) -> bool:
        return self._settings.enabled and not TIME_SENSITIVE.search(question)

    def find(self, question: str, paid_only: bool = False) -> Match | None:
        """The best saved answer, preferring one that is still current.

        An outdated answer from the local model is never returned, because asking again is
        free. An outdated paid answer is returned so the caller can avoid paying twice.
        """
        if not self.usable_for(question):
            return None
        outdated = None
        for answer, same in self._candidates(question):
            if paid_only and not answer.paid:
                continue
            current = self._is_current(answer)
            if not current and (outdated or not answer.paid):
                continue
            if not same():
                continue
            if current:
                return Match(answer, True)
            outdated = Match(answer, False)
        return outdated

    def _candidates(self, question: str) -> Iterator[tuple[SavedAnswer, Callable[[], bool]]]:
        """The identical question first, then similar ones with a check to run on each."""
        key = normalize(question)
        for answer in self._rows("WHERE key = ?", (key,)):
            yield answer, lambda: True
        if len(question) > SIMILAR_MAX_CHARS:
            return
        with closing(self._open()) as db:
            rows = db.execute(
                "SELECT id, question, vector FROM answers"
                " WHERE key != ? AND embed_model = ? AND length(question) <= ?",
                (key, self._local.embed_model, SIMILAR_MAX_CHARS),
            ).fetchall()
        # A different number always means a different question.
        rows = [r for r in rows if _numbers(r[1]) == _numbers(question)]
        if not rows:
            return
        scores = np.stack([np.frombuffer(r[2], np.float32) for r in rows]) @ self._vector(question)
        for index in np.argsort(-scores)[:SIMILAR_TRIES]:
            if scores[index] < self._settings.min_similarity:
                return
            for answer in self._rows("WHERE id = ?", (rows[index][0],)):
                yield answer, lambda other=answer.question: self._same_question(question, other)

    def _vector(self, question: str) -> np.ndarray:
        vector = np.asarray(self._store.embed_question(question), np.float32)
        return vector / np.linalg.norm(vector)

    def _same_question(self, new: str, old: str) -> bool:
        return self._ollama.yes(SAME_QUESTION, f"QUESTION 1:\n{old}\n\nQUESTION 2:\n{new}")

    def _is_current(self, answer: SavedAnswer) -> bool:
        days = self._settings.max_age_days
        if days and datetime.now() - datetime.fromisoformat(answer.saved) > timedelta(days=days):
            return False
        if not answer.paid and answer.model != self._local.chat_model:
            return False
        return evidence(self._store.search(answer.question)) == answer.evidence

    def save(
        self,
        question: str,
        text: str,
        sources: list[str],
        paid: bool,
        model: str,
        hits: list[Hit],
        input_tokens: int,
        output_tokens: int,
    ) -> bool:
        """Save an answer, replacing any earlier one for the same question."""
        if not self.usable_for(question):
            return False
        values = (
            normalize(question),
            question,
            text,
            json.dumps(sources, ensure_ascii=False),
            int(paid),
            model,
            evidence(hits),
            datetime.now().isoformat(timespec="seconds"),
            input_tokens,
            output_tokens,
            self._local.embed_model,
            self._vector(question).tobytes(),
        )
        with closing(self._open()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO answers (key, question, answer, sources, paid, model,"
                " evidence, saved, input_tokens, output_tokens, embed_model, vector)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
        return True

    def all(self) -> list[SavedAnswer]:
        return self._rows("ORDER BY id")

    def forget(self, answer_id: int) -> bool:
        with closing(self._open()) as db, db:
            return db.execute("DELETE FROM answers WHERE id = ?", (answer_id,)).rowcount > 0
