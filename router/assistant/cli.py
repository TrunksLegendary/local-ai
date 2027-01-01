"""Commands: check, ingest, ask, chat, search, files, serve, saved, forget, report, test."""

import argparse
import os
import sys
import threading
import webbrowser
from dataclasses import replace
from pathlib import Path

import httpx

from . import __version__, instructions, trial
from .chats import Chats
from .cloud import Cloud
from .config import Config, load
from .errors import AssistantError
from .ollama import Ollama
from .router import Outcome, Router, split_commands
from .saved import SavedAnswer, SavedAnswers, normalize
from .server import HOST, Service, make_server
from .store import Store
from .usage import UsageLog, report
from .watcher import Watcher
from .webpage import ChatPage

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


def approve(question: str, reason: str) -> bool:
    if not sys.stdin.isatty():
        return False
    print(f"\nThe paid model could help, because {reason}.")
    print("Only this text would be sent:\n")
    print("\n".join(f"  | {line}" for line in question.splitlines()))
    return input("\nSend it? [y/N] ").strip().lower() in {"y", "yes"}


def show_saved(answer: SavedAnswer) -> None:
    print(f"\n{answer.text}")
    if answer.sources:
        print("\nSources:")
        for line in answer.sources:
            print(f"  {line}")


def show(outcome: Outcome, question: str, config: Config) -> None:
    if outcome.reused:
        answer = outcome.reused
        show_saved(answer)
        origin = "paid model" if answer.paid else "local model"
        print(f"\n[saved answer {answer.id}, from the {origin} on {answer.saved[:10]}]")
        if normalize(answer.question) != normalize(question):
            print(f"[You asked then: {answer.question}]")
        print("[To check it, ask again with --fresh, or /fresh in chat.]")
        return

    local = outcome.local
    if outcome.cloud:
        print(f"\n{outcome.cloud.text or '(the paid model returned no text)'}")
        if outcome.cloud.truncated:
            print("\n(cut off at the length limit)")
        print(f"\n[paid model: {config.escalation.model}. Your notes were not sent.]")
    else:
        print(f"\n{local.text or '(no answer)'}")
        if local.sources:
            print("\nSources:")
            for line in local.source_lines:
                print(f"  {line}")
        print("\n[local model]")
        if local.doubt:
            print(f"[Treat this answer with care: {local.doubt}.]")
        if outcome.reason:
            print(f"[Paid model considered because {outcome.reason}. Not used: {outcome.blocked}.]")
    if outcome.saved:
        print("[Saved for next time.]")

    if outcome.previous:
        old = outcome.previous
        print(f"\n--- Earlier answer, from {old.saved[:10]}, to compare ---")
        show_saved(old)
        replaced = outcome.saved and normalize(old.question) == normalize(question)
        if replaced:
            print("\n[The new answer replaced this one.]")
        else:
            print(f"\n[Still saved. To delete it: python -m assistant forget {old.id}]")


def check(config: Config, ollama: Ollama) -> int:
    installed = ollama.models()
    print(f"Router:       version {__version__}")
    print(f"Ollama:       {config.local.ollama_url}")
    missing = 0
    for model in (config.local.chat_model, config.local.embed_model):
        present = model in installed or f"{model}:latest" in installed
        missing += not present
        print(f"  {model}: " + ("ready" if present else f"MISSING, run: ollama pull {model}"))
    own = instructions.load()
    print(f"Instructions: {instructions.path() or 'none'} ({len(own)} characters)")
    folder_ok = config.paths.notes.is_dir()
    print(f"Notes:        {config.paths.notes}" + ("" if folder_ok else "  (NOT FOUND)"))
    print(f"Index:        {config.paths.data / 'chroma'}")
    print(f"Passages:     {Store(config, ollama).count()}")
    esc = config.escalation
    if esc.enabled:
        key = "key found" if os.environ.get(esc.api_key_env) else f"NO KEY in {esc.api_key_env}"
        print(f"Paid model:   ON, {esc.provider} {esc.model}, {key}")
    else:
        print("Paid model:   off, nothing leaves this computer")
    return 1 if missing or not folder_ok else 0


def ingest(store: Store) -> int:
    result = store.ingest(progress=print)
    print(
        f"\nAdded or updated: {len(result.added)}   Unchanged: {len(result.unchanged)}   "
        f"Removed: {len(result.removed)}   Passages in index: {store.count()}"
    )
    for source in result.empty:
        print(f"  no readable text (a scan?): {source}")
    for source, error in result.failed:
        print(f"  could not read: {source} ({error})")
    return 1 if result.failed else 0


def search(store: Store, question: str, source: str | None) -> int:
    used = store.search(question)
    hits = store.passages_in(source, question) if source else used
    for hit in hits:
        mark = "used" if hit in used else "not used"
        print(f"{hit.similarity:.3f}  {mark:8}  {hit.label}")
        # Show all of a file's text when asked about that file, to check what was indexed.
        text = hit.text if source else hit.text[:100]
        print("\n".join(f"       {line}" for line in text.splitlines()))
    if not hits:
        print("No matching passages.")
    return 0


def chat(router: Router, config: Config) -> None:
    print("Ask a question, or type exit to stop.")
    print("Start with /fresh to ignore saved answers, or /cloud to ask for the paid model.")
    print("Each question stands alone: earlier ones are not remembered.")
    while True:
        try:
            question = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if question.lower() in {"exit", "quit"}:
            return
        question, commands = split_commands(question)
        if not question:
            continue
        try:
            outcome = router.ask(question, "cloud" in commands, "fresh" in commands)
            show(outcome, question, config)
        except AssistantError as exc:
            print(f"Problem: {exc}")


def running_version(address: str) -> str | None:
    """The version of a router that is already running at this address, if there is one."""
    try:
        reply = httpx.get(f"{address}/health", timeout=3, trust_env=False).json()
        return reply["version"] if reply["status"] is True else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


def open_running(config: Config) -> bool:
    """Open the chat page if a router is already running. Returns False if none is."""
    address = f"http://{HOST}:{config.server.port}"
    version = running_version(address)
    if not version:
        return False
    if version != __version__:
        raise AssistantError(
            f"Version {version} of the router is still running in another window. "
            f"Close that window, then start version {__version__} again."
        )
    print("The router is already running in another window. Opening your chat page.")
    webbrowser.open(address)
    return True


def serve(
    config: Config,
    store: Store,
    saved: SavedAnswers,
    ollama: Ollama,
    log: UsageLog,
    open_page: bool = False,
) -> int:
    # Nobody can approve a paid request here, so the paid model is off whatever config.toml says.
    config = replace(config, escalation=replace(config.escalation, enabled=False))
    router = Router(config, store, saved, ollama, Cloud(config.escalation), log, approve)
    service = Service(router, ollama)

    def status() -> dict:
        model = config.local.chat_model
        return {"version": __version__, "model": model, "passages": store.count()}

    page = ChatPage(service, Chats(config.paths.data), saved, status)
    server = make_server(service, config.server.port, page)
    print("The router is running.")
    print(f"Your chat page:         http://{HOST}:{config.server.port}")
    print(f"Address for Open WebUI: http://host.docker.internal:{config.server.port}/v1")
    print("Keep this window open. To stop the router, close it or press Ctrl+C.")
    try:
        ollama.models()
    except AssistantError as exc:
        print(f"\nQuestions can't be answered yet. {exc}\n")
    every = config.server.check_notes_seconds
    stop = threading.Event()
    if every:
        print(f"New and changed files in {config.paths.notes} are indexed automatically.")
        watcher = Watcher(store, config.paths.notes, lambda text: print(text, flush=True))
        threading.Thread(target=watcher.run, args=(every, stop), daemon=True).start()
    try:
        with server:
            if open_page:  # the server already accepts the browser's requests
                address = f"http://{HOST}:{config.server.port}"
                threading.Thread(target=webbrowser.open, args=(address,), daemon=True).start()
            server.serve_forever()
    finally:
        stop.set()
    return 0


def run(args: argparse.Namespace) -> int:
    config = load(args.config)
    log = UsageLog(config.paths.data)
    if args.command == "report":
        print(report(log.entries(), config.prices))
        return 0

    if args.command == "serve" and args.open and open_running(config):
        return 0

    ollama = Ollama(config.local)
    if args.command == "check":
        return check(config, ollama)

    store = Store(config, ollama)
    if args.command == "ingest":
        return ingest(store)
    saved = SavedAnswers(config, store, ollama)
    if args.command == "saved":
        for answer in saved.all():
            print(f"{answer.id:>4}  {answer.saved[:10]}  {answer.question[:90]}")
        print(f"\nStored in {saved.path}")
        return 0
    if args.command == "forget":
        found = saved.forget(args.id)
        print(f"Forgot answer {args.id}." if found else f"There is no saved answer {args.id}.")
        return 0 if found else 1
    if store.count() == 0 and args.command != "serve":
        print("Your notes aren't indexed yet. Run: python -m assistant ingest", file=sys.stderr)
    if args.command == "test":
        return trial.run(config, store, ollama, repeat=args.repeat)
    if args.command == "search":
        return search(store, args.question, args.file)
    if args.command == "files":
        files = store.files()
        for source, passages in files.items():
            print(f"{passages:>6}  {source}")
        print(f"\n{len(files)} files. The number is how many passages each was split into.")
        return 0

    if args.command == "serve":
        return serve(config, store, saved, ollama, log, args.open)

    router = Router(
        config, store, saved, ollama, Cloud(config.escalation), log, approve
    )
    if args.command == "chat":
        chat(router, config)
    else:
        show(router.ask(args.question, args.cloud, args.fresh), args.question, config)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows may default to an older encoding
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="assistant", description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="test the setup")
    commands.add_parser("ingest", help="index new and changed notes")
    commands.add_parser("chat", help="ask several questions")
    server = commands.add_parser("serve", help="run your chat page, and let Open WebUI use the router")
    server.add_argument("--open", action="store_true", help="also open the chat page")
    commands.add_parser("report", help="show token savings and escalations")
    ask = commands.add_parser("ask", help="ask one question")
    ask.add_argument("question")
    ask.add_argument("--cloud", action="store_true", help="ask for the paid model")
    ask.add_argument("--fresh", action="store_true", help="ignore saved answers, to verify one")
    commands.add_parser("saved", help="list saved answers")
    forget = commands.add_parser("forget", help="delete one saved answer")
    forget.add_argument("id", type=int, help="the number shown by 'saved'")
    find = commands.add_parser("search", help="show the passages a question finds")
    find.add_argument("question")
    find.add_argument("--file", help="show how every passage of this one file scored")
    test = commands.add_parser("test", help="ask the notes test questions and check the replies")
    test.add_argument("--repeat", type=int, choices=range(1, 11), default=1, metavar="1-10",
                      help="ask every question this many times")
    commands.add_parser("files", help="list indexed files and their passage counts")

    try:
        return run(parser.parse_args(argv))
    except AssistantError as exc:
        print(f"Problem: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
