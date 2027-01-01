"""Your own chat page: its files, and the requests it makes.

The page's files are in the folder "page". A file with the same name in "my-page" is used
instead, so your own design survives an update of the router.

    GET    /api/status          the model and the number of indexed passages
    GET    /api/chats           the list of chats
    GET    /api/chats/3         the messages of chat 3
    DELETE /api/chats/3         delete chat 3
    POST   /api/ask             {"chat": 3, "text": "..."}; leave chat out to start a new one
    POST   /api/check           {"message": 12}: work out that answer again
    DELETE /api/saved/5         delete saved answer 5
"""

import re
from collections.abc import Callable
from pathlib import Path

from .chats import Chats
from .router import Outcome
from .saved import SavedAnswers, normalize

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = (ROOT / "my-page", ROOT / "page")  # the first one that has the file wins
KINDS = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}
# The browser refuses to load anything for this page from the internet, or to send anything there.
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
}

GONE = (404, {"error": {"message": "That chat no longer exists."}})
BAD = (400, {"error": {"message": "The request could not be read."}})


def describe(outcome: Outcome, asked: str, understood: str) -> tuple[str, dict]:
    """The answer's text, and everything the page shows around it."""
    details: dict = {"question": understood}
    if understood != asked:
        details["understood"] = understood
    if outcome.reused:
        saved = outcome.reused
        details["reused"] = {"id": saved.id, "saved": saved.saved, "question": saved.question}
        details["sources"] = [{"label": line} for line in saved.sources]
        return saved.text, details
    local = outcome.local
    details["sources"] = [
        {"label": line, "text": hit.text}
        for line, (_, hit) in zip(local.source_lines, local.sources, strict=True)
    ]
    details["doubt"] = local.doubt
    details["saved"] = outcome.saved
    if outcome.previous:
        old = outcome.previous
        details["previous"] = {
            "id": old.id,
            "saved": old.saved,
            "text": old.text,
            "replaced": outcome.saved and normalize(old.question) == normalize(understood),
        }
    return local.text or "(no answer)", details


class ChatPage:
    def __init__(
        self,
        service,
        chats: Chats,
        saved: SavedAnswers,
        status: Callable[[], dict],
        folders: tuple[Path, ...] = FOLDERS,
    ):
        self._service = service
        self._chats = chats
        self._saved = saved
        self._status = status
        self._folders = folders

    def file(self, path: str) -> tuple[str, bytes] | None:
        """The type and content of one of the page's own files."""
        name = path.removeprefix("/") or "index.html"
        kind = KINDS.get(Path(name).suffix)
        for folder in self._folders:
            # Compare with the real names, so nothing outside the folder can be asked for.
            if kind and folder.is_dir() and name in {p.name for p in folder.iterdir()}:
                return kind, (folder / name).read_bytes()
        return None

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        if (method, path) == ("GET", "/api/status"):
            return 200, self._status()
        if (method, path) == ("GET", "/api/chats"):
            return 200, {"chats": self._chats.all()}
        if (method, path) == ("POST", "/api/ask"):
            return self._ask(body)
        if (method, path) == ("POST", "/api/check"):
            return self._check(body)
        if found := re.fullmatch(r"/api/(chats|saved)/([0-9]{1,15})", path):
            what, number = found[1], int(found[2])
            if method == "GET" and what == "chats":
                return self._chat(number)
            if method == "DELETE":
                store = self._chats.delete if what == "chats" else self._saved.forget
                return 200, {"deleted": store(number)}
        return 404, {"error": {"message": "Not found"}}

    def _chat(self, chat: int | None) -> tuple[int, dict]:
        messages = None if chat is None else self._chats.messages(chat)
        return GONE if messages is None else (200, {"chat": chat, "messages": messages})

    def _ask(self, body: dict) -> tuple[int, dict]:
        chat, text = body.get("chat"), body.get("text")
        if not isinstance(text, str) or not text.strip():
            return BAD
        if chat is not None and type(chat) is not int:
            return BAD
        earlier = [] if chat is None else self._chats.messages(chat)
        if earlier is None:
            return GONE
        text = text.strip()
        outcome, asked, understood = self._service.ask(text, earlier)
        content, details = describe(outcome, asked, understood)
        return self._chat(
            self._chats.add(chat, [("user", text, {}), ("assistant", content, details)])
        )

    def _check(self, body: dict) -> tuple[int, dict]:
        """Work out an answer again. The new one is added below the old one."""
        message = body.get("message")
        found = self._chats.find_message(message) if type(message) is int else None
        if not found or "question" not in found[1]:
            return BAD
        chat, question = found[0], found[1]["question"]
        content, details = describe(self._service.check(question), question, question)
        details["checked"] = True
        return self._chat(self._chats.add(chat, [("assistant", content, details)]))
