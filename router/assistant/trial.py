"""Ask the questions of the notes test and check the replies. Nothing is saved or logged."""

import re
import time
import tomllib
from pathlib import Path

from .answer import ask_local
from .config import Config
from .errors import AssistantError
from .ollama import Ollama
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT.parent / "rag-test"
FILES = (FOLDER / "questions.toml", FOLDER / "my-questions.toml")


def load_questions(files: tuple[Path, ...]) -> list[dict]:
    questions = []
    for file in files:
        if not file.is_file():
            continue
        try:
            found = tomllib.loads(file.read_text(encoding="utf-8-sig")).get("question", [])
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise AssistantError(f"{file} has a typing mistake: {exc}") from None
        questions += [q for q in found if not q.get("skip")]
    for question in questions:
        needed = {"id", "ask"} if question.get("in_notes") is False else {"id", "ask", "must_include"}
        if missing := needed - set(question):
            name = question.get("id", "without an id")
            raise AssistantError(f"Question {name} has no {', '.join(sorted(missing))}")
    if not questions:
        raise AssistantError(f"No test questions found. They should be in {files[0]}")
    return questions


def _plain(text: str) -> str:
    return f" {' '.join(re.findall(r'\w+', text.casefold()))} "


def includes(reply: str, wanted: list[str]) -> bool:
    """Every item must be in the reply. Inside an item, | separates accepted spellings."""
    text = _plain(re.sub(r"\[[\d,\s]+\]", "", reply))
    return all(any(_plain(option) in text for option in item.split("|")) for item in wanted)


def run(
    config: Config,
    store: Store,
    ollama: Ollama,
    files: tuple[Path, ...] = FILES,
    repeat: int = 1,
) -> int:
    questions = load_questions(files) * repeat
    failed, words, seconds = 0, [], []
    for question in questions:
        start = time.monotonic()
        reply = ask_local(question["ask"], store.search(question["ask"]), config, ollama)
        took = time.monotonic() - start
        if question.get("in_notes") is False:
            passed = bool(reply.doubt)
            result = "says it doesn't know" if passed else "ANSWERED, but your notes don't cover it"
        else:
            right = includes(reply.text, question["must_include"])
            passed = right and not reply.doubt
            result = "correct" if passed else "NOT TRUSTED" if right else "WRONG OR MISSING"
        failed += not passed
        words.append(len(reply.text.split()))
        seconds.append(took)
        print(f"\n{'PASS' if passed else 'FAIL'}  {question['id']}: {result}  ({took:.1f}s)")
        print("\n".join(f"      {line}" for line in (reply.text or "(no answer)").splitlines()))
        if reply.doubt and not passed:
            print(f"      [{reply.doubt}]")
    count = len(questions)
    print(f"\nPassed: {count - failed} of {count}")
    print(f"Average: {sum(words) / count:.0f} words, {sum(seconds) / count:.1f} seconds")
    return 1 if failed else 0
