"""Serve your own chat page, and let Open WebUI use the router as a model.

It listens on 127.0.0.1 only. The paid model is always off here, because nobody can
approve the text that would be sent.
"""

import json
import os
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .conversation import FOOTER, resolve
from .errors import AssistantError
from .ollama import Ollama
from .router import Outcome, Router, split_commands
from .webpage import HEADERS, ChatPage

HOST = "127.0.0.1"
PAGE_HOSTS = {"127.0.0.1", "localhost"}
ALLOWED_HOSTS = PAGE_HOSTS | {"host.docker.internal"}
MODEL_ID = "local-router"
MODEL_NAME = "Router (saved answers, then notes)"
MAX_BODY = 20_000_000

# Open WebUI's own background requests, such as naming a chat. The connection's X-Task header
# marks them; the wording of its built-in prompts is the fallback if that header isn't set.
TASK_HEADER = "X-Task"
TASK_TEXT = re.compile(
    r"\s*(### Task:|Your task is to reflect the speaker|Available Tools:"
    r"|You have been provided with a set of responses from various models)"
)
# Open WebUI has put text from an attached file into the message.
FILE_TEXT = re.compile(r"<context>|<source id=", re.I)
# Open WebUI only named the file, expecting the model to fetch it with a tool.
FILE_NAMES = re.compile(r"<attached_files>.*?</attached_files>\s*", re.I | re.S)
CANT_READ_FILES = (
    "The router can't open files attached to a chat. Copy the file into your notes folder and run "
    "`ingest`, or pick your usual model for this chat."
)


def plain_messages(body: dict) -> list[dict]:
    """Messages as plain text. Pictures and tool calls are left out."""
    messages = []
    for message in body.get("messages") or []:
        content = message.get("content")
        if isinstance(content, list):
            content = "\n".join(p.get("text", "") for p in content if p.get("type") == "text")
        if message.get("role") in {"system", "user", "assistant"} and content:
            messages.append({"role": message["role"], "content": content})
    return messages


def render(outcome: Outcome, asked: str, understood: str) -> str:
    """The answer, then the router's remarks below a line."""
    answer = outcome.reused or outcome.local
    remarks = []
    sources = outcome.reused.sources if outcome.reused else outcome.local.source_lines
    if sources:
        remarks.append("**Sources:** " + "; ".join(sources))
    if understood != asked:
        remarks.append(f"*Understood as: {understood}*")
    if outcome.reused:
        saved = outcome.reused
        remarks.append(
            f"*Saved answer {saved.id}, from {saved.saved[:10]}, to: {saved.question}*  \n"
            "*To check it, ask again with `fresh:` in front.*"
        )
    elif outcome.local.doubt:
        remarks.append(f"*Treat this answer with care: {outcome.local.doubt}.*")
    elif outcome.saved:
        remarks.append("*Saved for next time.*")
    if outcome.previous:
        old = outcome.previous
        remarks.append(f"**Earlier answer, from {old.saved[:10]}:** {old.text}")
    text = answer.text or "(no answer)"
    return text + (FOOTER + "\n\n".join(remarks) if remarks else "")


class Service:
    """Decides what to do with each question from Open WebUI or the chat page."""

    def __init__(self, router: Router, ollama: Ollama):
        self._router = router
        self._ollama = ollama
        self._one_at_a_time = threading.Lock()  # there is one graphics card

    def ask(self, text: str, earlier: list[dict]) -> tuple[Outcome, str, str]:
        """For the chat page: the outcome, the question, and how it was understood."""
        asked, commands = split_commands(text.strip())
        if not asked:
            raise AssistantError("Type a question after the command.")
        with self._one_at_a_time:
            outcome, understood = self._ask(asked, commands, earlier)
        return outcome, asked, understood

    def check(self, question: str) -> Outcome:
        """Work out a question again, ignoring the saved answer."""
        with self._one_at_a_time:
            return self._router.ask(question, fresh=True)

    def _ask(self, asked: str, commands: set[str], earlier: list[dict]) -> tuple[Outcome, str]:
        turn = resolve(asked, earlier, self._ollama)
        outcome = self._router.ask(turn.question, fresh="fresh" in commands, history=turn.history)
        return outcome, turn.question

    def answer(self, body: dict, task: str) -> str:
        messages = plain_messages(body)
        if not messages or messages[-1]["role"] != "user":
            raise AssistantError("The last message must be a question.")
        with self._one_at_a_time:
            if self._goes_straight_to_the_model(messages, task):
                return self._ollama.converse(messages).text
            return self._route(messages)

    def _goes_straight_to_the_model(self, messages: list[dict], task: str) -> bool:
        """True for background requests and attached files, which must not be saved."""
        last = messages[-1]["content"]
        attached = any(
            FILE_TEXT.search(m["content"]) for m in messages if m["role"] in {"system", "user"}
        )
        return bool(task) or bool(TASK_TEXT.match(last)) or attached

    def _route(self, messages: list[dict]) -> str:
        if FILE_NAMES.search(messages[-1]["content"]):
            return CANT_READ_FILES
        asked, commands = split_commands(messages[-1]["content"].strip())
        if not asked:
            return "Type a question after the command."
        earlier = [m for m in messages[:-1] if m["role"] != "system"]
        outcome, understood = self._ask(asked, commands, earlier)
        return render(outcome, asked, understood)


def make_server(
    service: Service, port: int, page: ChatPage | None = None
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if not self._allowed(path):
                return
            if path.rstrip("/") == "/v1/models":
                model = {"id": MODEL_ID, "name": MODEL_NAME, "object": "model", "owned_by": "local"}
                self._json(200, {"object": "list", "data": [model]})
            elif path == "/health":
                self._json(200, {"status": True, "version": __version__})
            elif path.startswith("/api/"):
                self._page_request("GET", path, {})
            elif page and (found := page.file(path)):
                self._send(200, *found, HEADERS)
            else:
                self._error(404, "Not found")

        def do_DELETE(self):
            if self._allowed(self.path):
                self._page_request("DELETE", self.path, {})

        def do_POST(self):
            if not self._allowed(self.path):
                return
            if self.path != "/v1/chat/completions" and not self.path.startswith("/api/"):
                return self._error(404, "Not found")
            if self.headers.get_content_type() != "application/json":
                return self._error(415, "Send JSON")
            try:
                length = int(self.headers.get("Content-Length", ""))
                if not 0 < length <= MAX_BODY:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._error(400, "The request could not be read")
            if self.path.startswith("/api/"):
                return self._page_request("POST", self.path, body)
            task = self.headers.get(TASK_HEADER, "").strip()
            text = self._try(lambda: service.answer(body, task))
            if text is not None:
                self._completion(text, bool(body.get("stream")))

        def _page_request(self, method: str, path: str, body: dict) -> None:
            if not page:
                return self._error(404, "Not found")
            reply = self._try(lambda: page.handle(method, path, body))
            if reply is not None:
                self._json(*reply)

        def _try(self, work):
            """The result of work(), or None after sending the problem to the chat."""
            try:
                return work()
            except AssistantError as exc:
                self._error(503, str(exc))
            except Exception as exc:  # keep running, and show the problem in the chat
                self._error(500, f"The router had a problem: {type(exc).__name__}: {exc}")
            return None

        def _allowed(self, path: str) -> bool:
            """Refuse every website except the router's own page.

            A browser sends Origin or Sec-Fetch-Site with what a web page asks for, and a web
            page can't change either. Open WebUI's server and scripts send neither.
            """
            address = self.headers.get("Host", "")
            host = address.rsplit(":", 1)[0]
            is_page = host in PAGE_HOSTS
            shared = path == "/health" or path.startswith("/v1/")  # what Open WebUI needs
            origin = self.headers.get("Origin")
            site = self.headers.get("Sec-Fetch-Site", "same-origin")
            if (
                (is_page or (shared and host in ALLOWED_HOSTS))
                and (origin is None or (is_page and origin == f"http://{address}"))
                # Opening the page from a link or bookmark is fine: other sites can't read it.
                and (site in {"same-origin", "none"} or path == "/")
            ):
                return True
            self._error(403, "Not allowed")
            return False

        def _completion(self, text: str, stream: bool) -> None:
            common = {
                "id": f"chatcmpl-{uuid.uuid4().hex}",
                "created": int(time.time()),
                "model": MODEL_ID,
            }
            if not stream:
                message = {"role": "assistant", "content": text}
                choice = {"index": 0, "message": message, "finish_reason": "stop"}
                return self._json(200, {**common, "object": "chat.completion", "choices": [choice]})
            parts = [({"role": "assistant", "content": text}, None), ({}, "stop")]
            lines = ""
            for delta, finish in parts:
                choice = {"index": 0, "delta": delta, "finish_reason": finish}
                chunk = {**common, "object": "chat.completion.chunk", "choices": [choice]}
                lines += f"data: {json.dumps(chunk)}\n\n"
            self._send(200, "text/event-stream", (lines + "data: [DONE]\n\n").encode())

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"error": {"message": message, "code": status}})

        def _json(self, status: int, data: dict) -> None:
            self._send(status, "application/json", json.dumps(data).encode())

        def _send(
            self, status: int, kind: str, data: bytes, headers: dict[str, str] | None = None
        ) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")  # no copies in the browser's cache
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)
            except ConnectionError:
                pass  # the user pressed Stop or closed the page

        def log_message(self, format, *args):
            pass  # don't print every request

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        # On Windows, address reuse would let two copies share the port.
        allow_reuse_address = os.name != "nt"

    try:
        return Server((HOST, port), Handler)
    except OSError as exc:
        raise AssistantError(
            f"Port {port} can't be used ({exc.strerror}). The router may already be running in "
            "another window. Otherwise, change port under [server] in config.toml."
        ) from None
