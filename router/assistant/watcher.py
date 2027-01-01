"""Keep the index up to date while the router is running.

The notes folder is checked every few seconds by file name, size and date, which is
quick. Files are only read when something changed and has then stayed the same for one
more check, so a file that is still being copied or saved isn't picked up half finished.
"""

import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .documents import find_files
from .errors import AssistantError
from .store import IngestResult, Store

RETRY_SECONDS = 300  # for files that couldn't be read, such as one open in Word


def snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Name, date and size of every note."""
    state = {}
    for path in find_files(folder):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue  # deleted a moment ago
        state[str(path)] = (info.st_mtime_ns, info.st_size)
    return state


def describe(result: IngestResult) -> list[str]:
    lines = [f"  indexed: {name}" for name in result.added]
    lines += [f"  removed: {name}" for name in result.removed]
    lines += [f"  no readable text (a scan?): {name}" for name in result.empty]
    lines += [f"  could not read, will try again: {name} ({why})" for name, why in result.failed]
    return lines


class Watcher:
    def __init__(self, store: Store, folder: Path, say: Callable[[str], None] = print):
        self._store = store
        self._folder = folder
        self._say = say
        self._seen: dict | None = None  # the folder at the previous check
        self._indexed: dict | None = None  # the folder when it was last indexed
        self._retry_at: float | None = None
        self._last_message = ""

    def check(self) -> bool:
        """Look at the folder once. Returns True if the index was brought up to date."""
        now = snapshot(self._folder)
        steady = now == self._seen
        self._seen = now
        retry = self._retry_at is not None and time.monotonic() >= self._retry_at
        if not steady or (now == self._indexed and not retry):
            return False
        result = self._store.ingest(self._progress)
        self._indexed = now
        self._retry_at = time.monotonic() + RETRY_SECONDS if result.failed else None
        lines = describe(result)
        if lines:
            self._report("Notes updated:\n" + "\n".join(lines))
        self._last_message = "" if not result.failed else self._last_message
        return True

    def run(self, every: float, stop: threading.Event) -> None:
        """Check until stopped. A problem is shown once and tried again at the next check."""
        while not stop.is_set():
            try:
                self.check()
            except AssistantError as exc:
                self._report(f"Notes not updated yet: {exc}")
            except Exception as exc:  # the router must keep answering
                self._report(f"Notes not updated yet: {type(exc).__name__}: {exc}")
            stop.wait(every)

    def _progress(self, message: str) -> None:
        # Large files take minutes, so show that something is happening.
        self._say(f"  {message}")

    def _report(self, message: str) -> None:
        if message != self._last_message:
            self._say(f"{datetime.now():%H:%M}  {message}")
            self._last_message = message
