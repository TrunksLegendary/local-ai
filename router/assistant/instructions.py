"""Your own instructions for the assistant: tone, length and layout.

They are read again for every question, so a change works without a restart. Your copy in
"my-page" is used instead of the one in "page", so it survives updates and is backed up.
"""

from pathlib import Path

from .errors import AssistantError

ROOT = Path(__file__).resolve().parent.parent
NAME = "instructions.txt"
FILES = (ROOT / "my-page" / NAME, ROOT / "page" / NAME)  # the first one that exists wins
MAX_CHARS = 3000  # about 1000 tokens; more would push your notes out of the model's context


def path() -> Path | None:
    return next((file for file in FILES if file.is_file()), None)


def load() -> str:
    """The instructions without comment lines, or an empty string if there are none."""
    file = path()
    if not file:
        return ""
    try:
        lines = file.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise AssistantError(
            f"{file} can't be read. In Notepad, choose Save as and set Encoding to UTF-8."
        ) from None
    except OSError as exc:
        raise AssistantError(f"{file} can't be opened ({exc.strerror}).") from None
    kept = [line.rstrip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    text = "\n".join(kept)
    if len(text) > MAX_CHARS:
        raise AssistantError(
            f"Your instructions are too long: {len(text)} characters, and the limit is "
            f"{MAX_CHARS}. Shorten {file}"
        )
    return text
