"""Chat history for the chat page, in one file on this computer."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

TITLE_CHARS = 80

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    details TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_chat ON messages (chat);
"""


def _title(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE_CHARS else line[: TITLE_CHARS - 3].rstrip() + "..."


class Chats:
    def __init__(self, data: Path):
        self.path = data / "chats.db"
        data.mkdir(parents=True, exist_ok=True)
        with self._open() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")  # overwrite the text of deleted chats
            with db:
                yield db

    def all(self) -> list[dict]:
        with self._open() as db:
            rows = db.execute("SELECT id, title, updated FROM chats ORDER BY updated DESC, id DESC")
            return [{"id": r[0], "title": r[1], "updated": r[2]} for r in rows]

    def messages(self, chat: int) -> list[dict] | None:
        """The messages of one chat, oldest first, or None if there is no such chat."""
        with self._open() as db:
            if not db.execute("SELECT 1 FROM chats WHERE id = ?", (chat,)).fetchone():
                return None
            rows = db.execute(
                "SELECT id, role, content, details, created FROM messages WHERE chat = ? ORDER BY id",
                (chat,),
            )
            return [
                {"id": r[0], "role": r[1], "content": r[2], "details": json.loads(r[3]),
                 "created": r[4]}
                for r in rows
            ]

    def find_message(self, message: int) -> tuple[int, dict] | None:
        """The chat a message is in, and its details."""
        with self._open() as db:
            row = db.execute(
                "SELECT chat, details FROM messages WHERE id = ?", (message,)
            ).fetchone()
        return (row[0], json.loads(row[1])) if row else None

    def add(self, chat: int | None, messages: list[tuple[str, str, dict]]) -> int | None:
        """Add (role, content, details) to a chat, or to a new one if chat is None.

        Returns the chat's id, or None if the chat was deleted in the meantime.
        """
        now = datetime.now().astimezone().isoformat()
        with self._open() as db:
            if chat is None:
                title = _title(messages[0][1])
                values = (title, now)
                chat = db.execute(
                    "INSERT INTO chats (title, updated) VALUES (?, ?)", values
                ).lastrowid
            elif not db.execute(
                "UPDATE chats SET updated = ? WHERE id = ?", (now, chat)
            ).rowcount:
                return None
            db.executemany(
                "INSERT INTO messages (chat, role, content, details, created)"
                " VALUES (?, ?, ?, ?, ?)",
                [(chat, r, c, json.dumps(d, ensure_ascii=False), now) for r, c, d in messages],
            )
        return chat

    def delete(self, chat: int) -> bool:
        with self._open() as db:
            return db.execute("DELETE FROM chats WHERE id = ?", (chat,)).rowcount > 0
