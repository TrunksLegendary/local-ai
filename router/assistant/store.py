"""The search index: a Chroma database in a folder on this computer."""

import hashlib
import re
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from itertools import zip_longest
from pathlib import Path

import chromadb
import numpy as np
from chromadb.api.shared_system_client import SharedSystemClient
from chromadb.config import Settings

from .config import Config
from .documents import find_files, read_passages
from .errors import AssistantError
from .ollama import Ollama
from .words import WordIndex

EMBED_BATCH = 32
PAGE = 5000
SHORT_FILE_PASSAGES = 20  # files up to this size count as notes rather than books


@dataclass(frozen=True)
class Hit:
    text: str
    source: str
    page: int
    similarity: float

    @property
    def label(self) -> str:
        return f"{self.source}, page {self.page}" if self.page else self.source


@dataclass(frozen=True)
class Vectors:
    version: tuple  # changes when the index changes on disk
    ids: list[str]
    metadatas: list[dict]
    matrix: np.ndarray  # one row per passage, each of length 1


@dataclass
class IngestResult:
    added: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    empty: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


class Store:
    def __init__(self, config: Config, ollama: Ollama):
        self._config = config
        self._ollama = ollama
        # The nomic models need these prefixes to tell questions from documents.
        nomic = "nomic" in config.local.embed_model
        self._document_prefix = "search_document: " if nomic else ""
        self._query_prefix = "search_query: " if nomic else ""

        folder = config.paths.data / "chroma"
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = folder
        self._words = WordIndex(config.paths.data / "words.db")
        self._cache: Vectors | None = None
        # Questions are answered while notes are being indexed, so take turns.
        self._lock = threading.RLock()
        self._collection = self._open()

    def _open(self):
        client = chromadb.PersistentClient(
            path=str(self._folder), settings=Settings(anonymized_telemetry=False)
        )
        # One collection per embedding model, because their vectors can't be mixed.
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", self._config.local.embed_model).strip("-")
        return client.get_or_create_collection(
            f"notes-{slug}",
            configuration={"hnsw": {"space": "cosine"}},
            embedding_function=None,
        )

    def count(self) -> int:
        with self._lock:
            return self._collection.count()

    def _pages(self, include: list[str]) -> Iterator[dict]:
        offset = 0
        while True:
            page = self._collection.get(limit=PAGE, offset=offset, include=include)
            if not page["ids"]:
                return
            yield page
            offset += len(page["ids"])

    def texts(self) -> Iterator[str]:
        """Every stored passage. Used to check that a question contains no note text."""
        with self._lock:
            pages = list(self._pages(["documents"]))
        for page in pages:
            yield from page["documents"]

    def _indexed(self) -> dict[str, str | None]:
        """Map each file to its fingerprint, or None if it was only partly indexed."""
        counts: Counter = Counter()
        expected: dict[tuple[str, str], int] = {}
        with self._lock:
            pages = list(self._pages(["metadatas"]))
        for page in pages:
            for meta in page["metadatas"]:
                key = (meta["source"], meta["fingerprint"])
                counts[key] += 1
                expected[key] = meta["total"]
        result: dict[str, str | None] = {}
        for (source, fingerprint), total in expected.items():
            complete = counts[(source, fingerprint)] == total and source not in result
            result[source] = fingerprint if complete else None
        return result

    def _fingerprint(self, path: Path) -> str:
        search = self._config.search
        digest = hashlib.sha256(f"{search.chunk_chars}/{search.chunk_overlap}/".encode())
        with path.open("rb") as handle:
            while block := handle.read(1 << 20):
                digest.update(block)
        return digest.hexdigest()

    def ingest(self, progress: Callable[[str], None] = lambda message: None) -> IngestResult:
        """Bring the index in line with the notes folder. Only changed files are redone."""
        with self._only_one_ingest():
            return self._ingest(progress)

    def _ingest(self, progress: Callable[[str], None]) -> IngestResult:
        notes = self._config.paths.notes
        if not notes.is_dir():
            raise AssistantError(f"Notes folder not found: {notes}")
        files = {p.relative_to(notes).as_posix(): p for p in find_files(notes)}
        indexed = self._indexed()
        if not files:
            raise AssistantError(
                f"No .md, .txt, .pdf or .docx files in {notes}. The index was left as it was."
            )

        result = IngestResult()
        for source in sorted(set(indexed) - set(files)):
            self._remove(source)
            result.removed.append(source)

        for number, (source, path) in enumerate(files.items(), 1):
            try:
                fingerprint = self._fingerprint(path)
                if indexed.get(source) == fingerprint:
                    result.unchanged.append(source)
                    continue
                progress(f"[{number}/{len(files)}] {source}: reading")
                search = self._config.search
                passages = read_passages(path, search.chunk_chars, search.chunk_overlap)
            except Exception as exc:  # one damaged file must not stop the rest
                result.failed.append((source, f"{type(exc).__name__}: {exc}"))
                continue
            if not passages:
                if source in indexed:
                    self._remove(source)
                result.empty.append(source)
                continue
            for start in range(0, len(passages), EMBED_BATCH):
                batch = passages[start : start + EMBED_BATCH]
                vectors = self._ollama.embed(
                    [f"{self._document_prefix}{source}\n{p.text}" for p in batch]
                )
                with self._lock:
                    # The old text goes only when the new text is ready, so a short note
                    # is never missing from the answer to a question.
                    if start == 0 and source in indexed:
                        self._remove(source)
                    self._words.clear()  # rebuilt by the next search
                    self._collection.add(
                        ids=[f"{source}#{start + i}" for i in range(len(batch))],
                        documents=[p.text for p in batch],
                        embeddings=vectors,
                        metadatas=[
                            {
                                "source": source,
                                "page": p.page,
                                "fingerprint": fingerprint,
                                "total": len(passages),
                            }
                            for p in batch
                        ],
                    )
                done = start + len(batch)
                progress(f"[{number}/{len(files)}] {source}: {done} of {len(passages)} passages")
            result.added.append(source)
        return result

    def _remove(self, source: str) -> None:
        with self._lock:
            self._words.clear()
            self._collection.delete(where={"source": source})

    @contextmanager
    def _only_one_ingest(self) -> Iterator[None]:
        """Stop two windows from indexing at once. Windows and Linux both release this lock
        by themselves if the program is closed."""
        with closing(sqlite3.connect(self._folder.parent / "ingest.lock", timeout=0)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                raise AssistantError("the notes are being indexed in another window") from None
            yield

    def embed_question(self, question: str) -> list[float]:
        return self._ollama.embed([self._query_prefix + question])[0]

    def _version(self) -> tuple:
        files = [self._folder / name for name in ("chroma.sqlite3", "chroma.sqlite3-wal")]
        return tuple((f.stat().st_mtime_ns, f.stat().st_size) for f in files if f.exists())

    def _vectors(self) -> "Vectors":
        """Every passage's vector, read once and kept until the index changes on disk.

        Chroma's own lookup is approximate and can miss the best passage. Comparing with
        every vector is exact, and still fast for tens of thousands of passages.
        """
        if self._cache is None or self._cache.version != self._version():
            if self._cache:
                # An 'ingest' in another window isn't visible to a client that is already open.
                SharedSystemClient.clear_system_cache()
                self._collection = self._open()
            version = self._version()
            ids: list[str] = []
            metadatas: list[dict] = []
            blocks = []
            for page in self._pages(["embeddings", "metadatas"]):
                ids += page["ids"]
                metadatas += page["metadatas"]
                block = np.asarray(page["embeddings"], np.float32)
                blocks.append(block / np.linalg.norm(block, axis=1, keepdims=True))
            self._cache = Vectors(version, ids, metadatas, np.concatenate(blocks or [[]]))
        return self._cache

    def _word_matches(self, question: str) -> list[str]:
        if self._words.count() != self.count():
            self._words.rebuild(
                (key, text)
                for page in self._pages(["documents"])
                for key, text in zip(page["ids"], page["documents"])
            )
        return self._words.search(question)

    def _similarities(self, vector: list[float], vectors: "Vectors") -> np.ndarray:
        query = np.asarray(vector, np.float32)
        return vectors.matrix @ (query / np.linalg.norm(query))

    def _hits(self, rows: list[int], vectors: "Vectors", scores: np.ndarray) -> list[Hit]:
        if not rows:
            return []
        keys = [vectors.ids[row] for row in rows]
        got = self._collection.get(ids=keys, include=["documents"])
        texts = dict(zip(got["ids"], got["documents"]))
        return [
            Hit(
                re.sub(r"[ \t]+", " ", texts[key]),  # some PDFs put a tab between all words
                vectors.metadatas[row]["source"],
                vectors.metadatas[row]["page"],
                float(scores[row]),
            )
            for key, row in zip(keys, rows)
        ]

    def search(self, question: str) -> list[Hit]:
        """Best passages first, with at most max_per_file from any one file.

        Four rankings take turns: passages with a similar meaning, passages with the
        question's words, and each of those among short files only. Every ranking's best
        passage is always included, so textbooks can't crowd out a small note.
        """
        if self.count() == 0:
            return []
        vector = self.embed_question(question)
        with self._lock:
            return self._search(question, vector)

    def _search(self, question: str, vector: list[float]) -> list[Hit]:
        settings = self._config.search
        vectors = self._vectors()
        if not vectors.ids:
            return []
        scores = self._similarities(vector, vectors)
        similar = [int(r) for r in np.argsort(-scores) if scores[r] >= settings.min_similarity]
        row_of = {key: row for row, key in enumerate(vectors.ids)}
        words = [row_of[key] for key in self._word_matches(question) if key in row_of]

        def short(rows: list[int]) -> list[int]:
            return [r for r in rows if vectors.metadatas[r]["total"] <= SHORT_FILE_PASSAGES]

        rankings = [
            self._limit_per_file(ranking, vectors)
            for ranking in (short(words), similar, words, short(similar))
        ]
        # The best of each ranking, then the second best of each, and so on.
        turns = (row for turn in zip_longest(*rankings) for row in turn if row is not None)
        combined = list(dict.fromkeys(turns))
        return self._hits(self._limit_per_file(combined, vectors), vectors, scores)

    def _limit_per_file(self, rows: list[int], vectors: "Vectors") -> list[int]:
        settings = self._config.search
        kept: list[int] = []
        per_file: Counter = Counter()
        for row in rows:
            source = vectors.metadatas[row]["source"]
            if per_file[source] < settings.max_per_file:
                per_file[source] += 1
                kept.append(row)
                if len(kept) == settings.results:
                    break
        return kept

    def files(self) -> dict[str, int]:
        """Each indexed file and its number of passages."""
        counts: Counter = Counter()
        with self._lock:
            pages = list(self._pages(["metadatas"]))
        for page in pages:
            counts.update(meta["source"] for meta in page["metadatas"])
        return dict(sorted(counts.items()))

    def passages_in(self, source: str, question: str) -> list[Hit]:
        """Every passage of one file with its score, best first. Used to see why it was missed."""
        if source not in self.files():
            raise AssistantError(f"{source} is not in the index. Run 'files' to see what is.")
        vector = self.embed_question(question)
        with self._lock:
            vectors = self._vectors()
            scores = self._similarities(vector, vectors)
            rows = [
                int(r) for r in np.argsort(-scores) if vectors.metadatas[r]["source"] == source
            ]
            return self._hits(rows, vectors, scores)
