"""Read note files and split them into passages."""

import logging
import re
from dataclasses import dataclass
from pathlib import Path

import docx
from docx.table import Table
from pypdf import PdfReader

SUPPORTED = {".md", ".txt", ".pdf", ".docx"}

# pypdf logs a warning for every small flaw in a PDF, which floods the screen.
logging.getLogger("pypdf").setLevel(logging.ERROR)


@dataclass(frozen=True)
class Passage:
    text: str
    page: int  # 0 when the file type has no pages


def find_files(folder: Path) -> list[Path]:
    """Supported files under folder, skipping links, hidden files and Word lock files."""
    found = []
    for path in folder.rglob("*"):
        parts = path.relative_to(folder).parts
        if any(p.startswith((".", "~$")) for p in parts):
            continue
        if path.suffix.lower() in SUPPORTED and path.is_file() and not path.is_symlink():
            found.append(path)
    return sorted(found)


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):  # older PowerShell writes UTF-16
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _read_docx(path: Path) -> str:
    lines = []
    for block in docx.Document(str(path)).iter_inner_content():
        if isinstance(block, Table):
            lines += [" | ".join(cell.text for cell in row.cells) for row in block.rows]
        else:
            lines.append(block.text)
    return "\n".join(lines)


def read_pages(path: Path) -> list[tuple[int, str]]:
    """Return (page number, text) pairs."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return [(n, p.extract_text() or "") for n, p in enumerate(PdfReader(path).pages, 1)]
    if suffix == ".docx":
        return [(0, _read_docx(path))]
    return [(0, _decode(path.read_bytes()))]


def split(text: str, size: int, overlap: int) -> list[str]:
    """Split text into overlapping pieces, ending at a paragraph, line or word if possible."""
    # Some PDFs contain null or broken characters that can't be stored.
    text = text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")
    text = re.sub(r"[ \t]+", " ", text).strip()  # some PDFs put a tab between all words
    pieces = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            for separator in ("\n\n", "\n", ". ", " "):
                cut = text.rfind(separator, start + size // 2, end)
                if cut != -1:
                    end = cut + len(separator)
                    break
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        if end == len(text):
            break
        start = end - overlap
        space = text.find(" ", start, end)  # don't begin in the middle of a word
        if space != -1:
            start = space + 1
    return pieces


def read_passages(path: Path, size: int, overlap: int) -> list[Passage]:
    return [
        Passage(piece, page)
        for page, text in read_pages(path)
        for piece in split(text, size, overlap)
    ]
