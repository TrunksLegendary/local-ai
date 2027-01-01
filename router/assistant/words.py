"""Exact-word search, to go with the search by meaning.

Search by meaning is weak when a short note competes with thousands of textbook
passages. This finds passages that contain the words of the question. The index is a
copy of the passages in data/words.db and is rebuilt from the main index when needed.
"""

import math
import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

# A passage must contain this share of the question's words, counting rare words more.
MIN_COVERAGE = 0.6
COMMON_WORDS = set(
    "a about am an and any are as at be been but by can could did do does for from get give had"
    " has have he her his how i if in into is it its me my no not of on or our please she should"
    " show so tell than that the their them then there these they this those to us was we were"
    " what when where which who whom whose why will with would you your".split()
)


def key_words(question: str) -> list[str]:
    words = dict.fromkeys(re.findall(r"\w+", question.lower()))
    return [w for w in words if w not in COMMON_WORDS and (len(w) > 1 or w.isdigit())]


class WordIndex:
    def __init__(self, path: Path):
        self._path = path

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path)
        # porter: "drive" also finds "drives", and "keep" finds "keeping".
        db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS passages"
            " USING fts5(id UNINDEXED, text, tokenize='porter unicode61')"
        )
        return db

    def count(self) -> int:
        with closing(self._open()) as db:
            return db.execute("SELECT count(*) FROM passages").fetchone()[0]

    def clear(self) -> None:
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM passages")

    def rebuild(self, rows: Iterable[tuple[str, str]]) -> None:
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM passages")
            db.executemany("INSERT INTO passages (id, text) VALUES (?, ?)", rows)

    def search(self, question: str) -> list[str]:
        """Ids of passages that contain most of the question's words, best first."""
        words = key_words(question)
        if not words:
            return []
        with closing(self._open()) as db:
            total = db.execute("SELECT count(*) FROM passages").fetchone()[0]
            found = {
                w: {r[0] for r in db.execute(
                    "SELECT rowid FROM passages WHERE passages MATCH ?", (f'"{w}"',)
                )}
                for w in words
            }
            weight = {w: math.log((total + 1) / (len(rows) + 0.5)) for w, rows in found.items()}
            needed = MIN_COVERAGE * sum(weight.values())
            ranked = db.execute(
                "SELECT rowid, id FROM passages WHERE passages MATCH ? ORDER BY rank",
                (" OR ".join(f'"{w}"' for w in words),),
            ).fetchall()
        return [
            key for row, key in ranked if sum(weight[w] for w in words if row in found[w]) >= needed
        ]
