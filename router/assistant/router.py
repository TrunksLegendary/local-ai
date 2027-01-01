"""Decide who answers: a saved answer, then the local model, then the paid model if allowed.

A question goes to the paid model only when all of these hold:
  1. there is a reason: you asked for it, the task is too big, or the local answer is doubtful
  2. escalation is switched on in config.toml
  3. it isn't about you, unless you asked for the paid model yourself
  4. it contains no text copied from your notes
  5. you approve the exact text (while confirm = true)
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .answer import LocalAnswer, ask_local
from .cloud import Cloud, CloudReply
from .config import Config
from .errors import AssistantError
from .ollama import Ollama
from .saved import SavedAnswer, SavedAnswers
from .store import Hit, Store
from .usage import UsageLog

COPIED_WORDS = 8  # this many words in a row from a note counts as copied text
LONG_QUESTION_WORDS = 400

PERSONAL = re.compile(r"\b(my|mine|our|ours|myself)\b", re.I)
BIG_TASKS = [
    re.compile(p, re.I)
    for p in (
        r"\b(write|build|create|generate|implement)\b.{0,40}\b(complete|full|entire|whole)\b"
        r".{0,60}\b(app|application|program|service|website|api|library|system|game)\b",
        r"\b(refactor|rewrite|migrate|port)\b.{0,40}\b(codebase|repository|project|application)\b",
        r"\b(formal|rigorous|mathematical)\s+proof\b|\bprove (that|the)\b",
        r"\b\d{4,}[\s-]words?\b|\b\d{3,}[\s-]lines?\b",
    )
]


@dataclass(frozen=True)
class Outcome:
    local: LocalAnswer | None = None  # None when a saved answer was reused without asking
    reason: str = ""  # why the paid model was considered; empty if it wasn't
    blocked: str = ""  # why the question was not sent, if there was a reason to
    cloud: CloudReply | None = None
    reused: SavedAnswer | None = None  # the saved answer to show
    previous: SavedAnswer | None = None  # with fresh=True, the saved answer to compare with
    saved: bool = False  # the new answer was saved for next time


def split_commands(text: str) -> tuple[str, set[str]]:
    """Take /fresh, /cloud, fresh: or cloud: off the front of a question."""
    commands = set()
    while found := re.match(r"(?:/(fresh|cloud)(?=\s|$)|(fresh|cloud):)\s*", text, re.I):
        commands.add((found[1] or found[2]).lower())
        text = text[found.end() :]
    return text, commands


def is_big_task(question: str) -> bool:
    return len(question.split()) > LONG_QUESTION_WORDS or any(
        p.search(question) for p in BIG_TASKS
    )


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def contains_note_text(question: str, notes: Iterable[str]) -> bool:
    """True if the question repeats COPIED_WORDS words in a row from any stored passage."""
    words = _words(question)
    runs = {
        f" {' '.join(words[i : i + COPIED_WORDS])} "
        for i in range(len(words) - COPIED_WORDS + 1)
    }
    if not runs:
        return False
    for note in notes:
        joined = f" {' '.join(_words(note))} "
        if any(run in joined for run in runs):
            return True
    return False


class Router:
    def __init__(
        self,
        config: Config,
        store: Store,
        saved: SavedAnswers,
        ollama: Ollama,
        cloud: Cloud,
        log: UsageLog,
        approve: Callable[[str, str], bool],
    ):
        """approve(question, reason) shows the exact text to be sent and returns the answer."""
        self._config = config
        self._store = store
        self._saved = saved
        self._ollama = ollama
        self._cloud = cloud
        self._log = log
        self._approve = approve

    def ask(
        self, question: str, want_cloud: bool = False, fresh: bool = False, history: str = ""
    ) -> Outcome:
        """Answer a question. fresh=True ignores saved answers, to verify one.

        history holds earlier messages that the question depends on. Such an answer isn't
        saved, because it may only make sense in that conversation.
        """
        match = self._saved.find(question, paid_only=want_cloud)
        # The paid model never sees your notes, so changed notes don't affect its answer.
        if match and not fresh and (match.current or want_cloud):
            return self._reuse(match.answer)

        hits = self._store.search(question)
        local = ask_local(question, hits, self._config, self._ollama, history)
        reason = self._reason(question, local, want_cloud)
        if reason and match and not fresh:
            # The notes changed but the local model still can't answer. Don't pay twice.
            return self._reuse(match.answer)

        blocked, cloud = "", None
        if reason:
            blocked = self._block(question, reason, want_cloud)
            if not blocked:
                try:
                    cloud = self._cloud.ask(question)
                except AssistantError as exc:
                    blocked = str(exc)  # the local answer is still worth showing
        self._log.record(question, local, reason, blocked, cloud)
        saved = not history and self._save(question, hits, local, reason, cloud)
        previous = match.answer if match else None
        return Outcome(local, reason, blocked, cloud, previous=previous, saved=saved)

    def _reuse(self, answer: SavedAnswer) -> Outcome:
        self._log.record_reuse(answer)
        return Outcome(reused=answer)

    def _save(
        self,
        question: str,
        hits: list[Hit],
        local: LocalAnswer,
        reason: str,
        cloud: CloudReply | None,
    ) -> bool:
        """Save complete paid answers and trusted local ones. Doubtful answers are not kept."""
        if cloud:
            if not cloud.text or cloud.truncated:
                return False
            model = self._config.escalation.model
            return self._saved.save(
                question, cloud.text, [], True, model, hits, cloud.input_tokens, cloud.output_tokens
            )
        if reason:
            return False
        model = self._config.local.chat_model
        return self._saved.save(
            question,
            local.text,
            local.source_lines,
            False,
            model,
            hits,
            local.input_tokens,
            local.output_tokens,
        )

    def _reason(self, question: str, local: LocalAnswer, want_cloud: bool) -> str:
        if want_cloud:
            return "you asked for the paid model"
        if local.too_hard:
            return local.doubt
        if is_big_task(question):
            return "the task looks too big for a small model"
        return local.doubt

    def _block(self, question: str, reason: str, want_cloud: bool) -> str:
        """Return why the question must not be sent, or an empty string if it may be."""
        settings = self._config.escalation
        if not settings.enabled:
            return "escalation is off"
        if PERSONAL.search(question) and not want_cloud:
            return "the question looks personal, so it stayed on this computer"
        if contains_note_text(question, self._store.texts()):
            return "the question contains text copied from your notes"
        if settings.confirm and not self._approve(question, reason):
            return "you did not approve sending it"
        return ""
