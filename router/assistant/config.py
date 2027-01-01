"""Load and check config.toml."""

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit

from .errors import AssistantError

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
PROVIDERS = {"anthropic", "openai"}


@dataclass(frozen=True)
class Paths:
    notes: Path
    data: Path


@dataclass(frozen=True)
class Local:
    ollama_url: str = "http://127.0.0.1:11434"
    chat_model: str = "qwen3.5:9b-q4_K_M"
    embed_model: str = "nomic-embed-text"
    context_tokens: int = 8192
    max_answer_tokens: int = 1500
    timeout_seconds: float = 300


@dataclass(frozen=True)
class Search:
    chunk_chars: int = 1200
    chunk_overlap: int = 150
    results: int = 6
    max_per_file: int = 3
    min_similarity: float = 0.55


@dataclass(frozen=True)
class Escalation:
    enabled: bool = False
    confirm: bool = True
    provider: str = ""
    model: str = ""
    base_url: str = ""
    api_key_env: str = "ROUTER_API_KEY"
    max_answer_tokens: int = 4000
    timeout_seconds: float = 180


@dataclass(frozen=True)
class Prices:
    input_per_million: float = 0.0
    output_per_million: float = 0.0


@dataclass(frozen=True)
class SavedAnswerSettings:
    enabled: bool = True
    min_similarity: float = 0.85
    max_age_days: int = 90


@dataclass(frozen=True)
class ServerSettings:
    port: int = 8088
    check_notes_seconds: int = 10


@dataclass(frozen=True)
class Config:
    paths: Paths
    local: Local
    search: Search
    escalation: Escalation
    prices: Prices
    saved_answers: SavedAnswerSettings
    server: ServerSettings


def _section(cls, name: str, raw: dict):
    """Build one section, rejecting misspelled names and wrong types.

    A silently ignored typo in a privacy setting would be dangerous.
    """
    values = raw.get(name, {})
    known = {f.name: f for f in fields(cls)}
    unknown = sorted(set(values) - set(known))
    if unknown:
        raise AssistantError(f"config.toml [{name}]: unknown setting {', '.join(unknown)}")
    for key, value in values.items():
        expected = known[key].type
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        ok = {
            bool: isinstance(value, bool),
            str: isinstance(value, str),
            int: is_number and isinstance(value, int),
            float: is_number,
        }[expected]
        if not ok:
            raise AssistantError(f"config.toml [{name}] {key}: expected {expected.__name__}")
    return cls(**values)


def load(path: Path) -> Config:
    path = Path(path).resolve()
    try:
        # utf-8-sig: Windows PowerShell and Notepad may add a byte order mark.
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise AssistantError(f"Settings file not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise AssistantError(f"config.toml has a typing mistake: {exc}") from None

    unknown = sorted(set(raw) - {"paths", "local", "search", "escalation", "prices", "saved_answers", "server"})
    if unknown:
        raise AssistantError(f"config.toml: unknown section {', '.join(unknown)}")
    paths = raw.get("paths", {})
    if set(paths) != {"notes", "data"} or not all(
        isinstance(v, str) and v for v in paths.values()
    ):
        raise AssistantError("config.toml [paths] needs exactly 'notes' and 'data'")

    config = Config(
        paths=Paths(notes=path.parent / paths["notes"], data=path.parent / paths["data"]),
        local=_section(Local, "local", raw),
        search=_section(Search, "search", raw),
        escalation=_section(Escalation, "escalation", raw),
        prices=_section(Prices, "prices", raw),
        saved_answers=_section(SavedAnswerSettings, "saved_answers", raw),
        server=_section(ServerSettings, "server", raw),
    )
    _check(config)
    return config


def _check(config: Config) -> None:
    local, search, esc = config.local, config.search, config.escalation

    if urlsplit(local.ollama_url).hostname not in LOOPBACK_HOSTS:
        raise AssistantError(
            "ollama_url must be on this computer (127.0.0.1), because your notes are sent to it."
        )
    for model in (local.chat_model, local.embed_model):
        if model.endswith(("cloud",)):
            raise AssistantError(
                f"{model} runs on Ollama's servers, so it would receive your notes. "
                "Choose a model that runs on this computer."
            )
    if not 0 <= search.chunk_overlap < search.chunk_chars // 2:
        raise AssistantError("chunk_overlap must be less than half of chunk_chars")
    if search.results < 4 or search.max_per_file < 1:
        raise AssistantError("results must be at least 4 and max_per_file at least 1")
    if config.saved_answers.max_age_days < 0:
        raise AssistantError("[saved_answers] max_age_days can't be negative")
    if not 1024 <= config.server.port <= 65535:
        raise AssistantError("[server] port must be between 1024 and 65535")
    if config.server.check_notes_seconds < 0:
        raise AssistantError("[server] check_notes_seconds can't be negative")
    if not 0 < local.max_answer_tokens < local.context_tokens // 2:
        raise AssistantError("[local] max_answer_tokens must be less than half of context_tokens")

    if esc.enabled:
        if esc.provider not in PROVIDERS:
            raise AssistantError('[escalation] provider must be "anthropic" or "openai"')
        if not esc.model:
            raise AssistantError("[escalation] model is empty; add the provider's model name")
        if esc.base_url and urlsplit(esc.base_url).scheme != "https":
            raise AssistantError("[escalation] base_url must start with https://")
