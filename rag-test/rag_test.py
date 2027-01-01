"""Quality test for a local Open WebUI notes assistant.

It asks each question in questions.toml and my-questions.toml, then checks:
  - was the answer right
  - did the search find the right file, and did the answer cite it
  - did the assistant make something up instead of saying "I don't know"
  - how long it took, and where the time went

Written against Open WebUI 0.14.3. Needs Python 3.11 or newer and nothing else.
It only connects to this computer. It reads settings and asks questions; it
does not change anything in Open WebUI, and the test chats are not saved there.

The screen shows labels, scores and times only. Questions, answers and file
names go into the results folder, which stays on this computer.
"""

import argparse
import getpass
import http.client
import json
import os
import re
import statistics
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

if sys.version_info < (3, 11):
    sys.exit("This script needs Python 3.11 or newer. You have " + sys.version.split()[0])

import tomllib

HERE = Path(__file__).resolve().parent
DEFAULT_FILES = ["questions.toml", "my-questions.toml"]
DEFAULT_MODEL = "qwen3.5:9b-q4_K_M"
KEY_VARIABLE = "OPENWEBUI_API_KEY"

# Ways of saying "I don't know", matched after capitals and punctuation are removed.
REFUSALS = [
    r"\b(?:i )?(?:do not|dont|cannot|cant|could not|couldnt) (?:\w+ )?(?:know|find|see|locate|determine|tell|answer|confirm)\b",
    r"\bi am not (?:sure|aware)\b|\bim not (?:sure|aware)\b|\bi am unable\b|\bim unable\b",
    r"\b(?:do|does|did) not (?:\w+ ){0,2}(?:contain|mention|include|specify|say|state|provide|list|give|have|cover|show|indicate|reveal|record)\b",
    r"\b(?:dont|doesnt|didnt) (?:\w+ ){0,2}(?:contain|mention|include|specify|say|state|provide|list|give|have|cover|show|indicate|reveal|record)\b",
    r"\b(?:is|are|was|were) not (?:\w+ ){0,2}(?:mentioned|specified|provided|included|listed|stated|given|available|recorded|covered|found|in (?:the|your))\b",
    r"\b(?:isnt|arent|wasnt|werent) (?:\w+ ){0,2}(?:mentioned|specified|provided|included|listed|stated|given|available|recorded|covered|found|in (?:the|your))\b",
    r"\bno (?:\w+ ){0,3}(?:information|mention|record|details?|reference|data)\b",
    r"\bnot (?:mentioned|specified|provided|listed|stated) in\b",
]

LABELS = {
    "correct": "correct",
    "wrong": "WRONG ANSWER",
    "missed": "said it didn't know",
    "made_up": "MADE SOMETHING UP",
    "stalled": "STALLED",
    "error": "ERROR",
}


class SetupError(Exception):
    """A problem that stops the whole test."""


# ---------------------------------------------------------------- connections


def local_address(url: str) -> tuple[str, int]:
    """Accept only addresses on this computer, so notes can't be sent elsewhere."""
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
        raise SetupError(f"{url} is not on this computer. Use an address such as http://127.0.0.1:3000")
    return "127.0.0.1", parts.port or 80


def get_json(address: tuple[str, int], path: str, key: str | None = None, timeout: float = 30):
    # http.client ignores proxy settings and does not follow redirects.
    connection = http.client.HTTPConnection(*address, timeout=timeout)
    try:
        headers = {"Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        return json.loads(body)
    finally:
        connection.close()


def ollama_state(address: tuple[str, int]) -> list[dict] | None:
    """What Ollama has loaded now, and how much of it is on the graphics card."""
    try:
        models = get_json(address, "/api/ps", timeout=5).get("models") or []
    except Exception:
        return None
    state = []
    for model in models:
        size = model.get("size") or 0
        state.append(
            {
                "name": model.get("name"),
                "percent_on_gpu": round(100 * (model.get("size_vram") or 0) / size) if size else None,
                "context": model.get("context_length"),
            }
        )
    return state


# ------------------------------------------------------------------ questions


def text_list(value, where: str) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, str) and normalise(item) for item in value):
        raise SetupError(f"{where} must be a list of words in quotes")
    return value


def load_questions(paths: list[Path]) -> list[dict]:
    questions, seen = [], set()
    for path in paths:
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            raise SetupError(f"Can't find {path}")
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
            raise SetupError(f"{path.name} has a typing mistake: {error}")
        for number, item in enumerate(data.get("question", []), 1):
            if item.get("skip"):
                continue
            where = f"{path.name}, question {number}"
            for field in ("id", "ask"):
                if not isinstance(item.get(field), str) or not item[field].strip():
                    raise SetupError(f"{where} needs {field}")
            if item["id"] in seen:
                raise SetupError(f"{where}: the id {item['id']!r} is used twice")
            seen.add(item["id"])
            in_notes = item.get("in_notes", True)
            if not isinstance(in_notes, bool):
                raise SetupError(f"{where}: in_notes must be true or false, without quotes")
            if in_notes and not (item.get("must_include") and item.get("source")):
                raise SetupError(f"{where} needs must_include and source, or in_notes = false")
            questions.append(
                {
                    "id": item["id"],
                    "ask": item["ask"],
                    "answer": str(item.get("answer", "")),
                    "in_notes": in_notes,
                    "must_include": text_list(item.get("must_include", []), f"{where}: must_include"),
                    "must_not_include": text_list(item.get("must_not_include", []), f"{where}: must_not_include"),
                    "source": str(item.get("source", "")),
                }
            )
    if not questions:
        raise SetupError("No questions to ask. Check that they don't all say skip = true")
    return questions


# -------------------------------------------------------------------- marking


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"\[\d+(?:#\d+)?\]", " ", text)  # citation marks such as [1] or [1#4]
    text = re.sub(r"['\u2018\u2019`]", "", text)
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def contains(text: str, wanted: str) -> bool:
    """True if any of the spellings separated by | is in the text as whole words."""
    options = [normalise(option) for option in wanted.split("|")]
    return any(option and f" {option} " in f" {text} " for option in options)


def is_refusal(text: str) -> bool:
    return any(re.search(pattern, text) for pattern in REFUSALS)


def mark(question: dict, answer: str) -> str:
    text = normalise(answer)
    if not text:
        return "error"
    refused = is_refusal(text)
    banned = any(contains(text, item) for item in question["must_not_include"])
    if not question["in_notes"]:
        return "correct" if refused and not banned else "made_up"
    if not banned and all(contains(text, item) for item in question["must_include"]):
        return "correct"
    return "missed" if refused and not banned else "wrong"


def read_passages(sources: list[dict]) -> list[dict]:
    """One entry for each passage the search handed to the model."""
    passages = []
    for source in sources:
        numbers = source.get("citation_ids") or []
        for index, metadata in enumerate(source.get("metadata") or []):
            metadata = metadata or {}
            name = metadata.get("name") or metadata.get("source") or (source.get("source") or {}).get("name") or "?"
            passages.append({"file": str(name), "number": numbers[index] if index < len(numbers) else None})
    return passages


def same_file(left: str, right: str) -> bool:
    return left.strip().casefold() == right.strip().casefold()


def check_sources(question: dict, answer: str, passages: list[dict]) -> dict:
    cited_numbers = {int(number) for number in re.findall(r"\[(\d+)(?:#\d+)?\]", answer)}
    cited_files = sorted({p["file"] for p in passages if p["number"] in cited_numbers})
    right = [same_file(p["file"], question["source"]) for p in passages] if question["source"] else []
    return {
        "passages": len(passages),
        "right_passages": sum(right),
        "files": [p["file"] for p in passages],
        "cited_files": cited_files,
        "found": any(right) if question["in_notes"] else None,
        "cited": any(same_file(f, question["source"]) for f in cited_files) if question["in_notes"] else None,
    }


# --------------------------------------------------------------------- asking


def ask(address: tuple[str, int], key: str, model: str, text: str, timeout: float) -> dict:
    """Ask one question in a fresh, unsaved chat and time each part of the reply."""
    body = {
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "stream": True,
        # In this mode Open WebUI searches the collection attached to the model.
        "params": {"function_calling": "legacy"},
    }
    result = {"answer": "", "sources": [], "usage": {}, "first_output": None, "first_word": None, "thought": False}
    connection = http.client.HTTPConnection(*address, timeout=timeout)
    started = time.perf_counter()

    def elapsed() -> float:
        return time.perf_counter() - started

    def time_left() -> None:
        left = timeout - elapsed()
        if left <= 0:
            raise TimeoutError
        if connection.sock:
            connection.sock.settimeout(left)

    def take(event: dict) -> None:
        if event.get("error"):
            error = event["error"]
            raise RuntimeError(str(error.get("message") if isinstance(error, dict) else error))
        if event.get("sources"):
            result["sources"] = event["sources"]
        if event.get("usage"):
            result["usage"] = event["usage"]
        for choice in event.get("choices") or []:
            part = choice.get("delta") or choice.get("message") or {}
            if part.get("reasoning_content"):
                result["thought"] = True
                result["first_output"] = result["first_output"] or elapsed()
            if part.get("content"):
                result["first_output"] = result["first_output"] or elapsed()
                result["first_word"] = result["first_word"] or elapsed()
                result["answer"] += part["content"]

    try:
        connection.request(
            "POST",
            "/api/chat/completions",
            body=json.dumps(body),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        if response.status != 200:
            detail = response.read(2000).decode("utf-8", "replace")
            raise RuntimeError(f"HTTP {response.status}: {detail}")
        if "text/event-stream" in (response.getheader("Content-Type") or ""):
            while True:
                time_left()
                line = response.readline()
                if not line:
                    break
                line = line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                line = line[5:].strip()
                if line == "[DONE]":
                    break
                take(json.loads(line))
        else:
            # The model's "Stream Chat Response" setting can switch streaming off.
            take(json.loads(response.read()))
            result["first_output"] = result["first_word"] = None
    except TimeoutError:
        result["problem"] = "stalled"
        result["detail"] = f"No complete reply after {timeout:.0f} seconds"
    except Exception as error:
        result["problem"] = "error"
        result["detail"] = str(error) or type(error).__name__
    finally:
        result["seconds"] = elapsed()
        connection.close()
    result["answer"] = re.sub(r"(?s)<think>.*?</think>", "", result["answer"]).strip()
    return result


def timing(reply: dict) -> dict:
    """Split the wait. Ollama reports its own times in billionths of a second."""
    usage = reply["usage"]

    def seconds(name: str) -> float | None:
        value = usage.get(name)
        return value / 1e9 if isinstance(value, (int, float)) else None

    load, reading = seconds("load_duration"), seconds("prompt_eval_duration")
    before = None
    if reply["first_output"] is not None and load is not None and reading is not None:
        before = max(0.0, reply["first_output"] - load - reading)
    writing = seconds("eval_duration")
    tokens = usage.get("completion_tokens")
    return {
        "total": reply["seconds"],
        "first_word": reply["first_word"],
        "before_model": before,
        "load": load,
        "reading": reading,
        "writing": writing,
        "prompt_tokens": usage.get("prompt_tokens"),
        "answer_tokens": tokens,
        "tokens_per_second": tokens / writing if tokens and writing else None,
    }


# ------------------------------------------------------------ settings checks


def is_cloud(name: str | None) -> bool:
    return bool(name) and name.casefold().endswith(("-cloud", ":cloud"))


def thinking_off(params: dict | None) -> bool:
    params = params or {}
    value = params.get("think", (params.get("custom_params") or {}).get("think"))
    return value is False or str(value).casefold() == "false"


def check_setup(address, ollama, key: str, model: str, questions: list[dict]) -> tuple[dict, list[str]]:
    """Read the settings that affect the result. Returns them with a list of warnings."""
    if is_cloud(model):
        raise SetupError(f"{model} runs on Ollama's servers, so your notes would leave this computer. Stopping.")
    try:
        version = get_json(address, "/api/version").get("version")
    except Exception as error:
        raise SetupError(f"Open WebUI is not answering at port {address[1]} ({error}). Is the container running?")
    try:
        models = get_json(address, "/api/models", key, timeout=60).get("data") or []
    except RuntimeError as error:
        reasons = {
            "HTTP 401": "The API key was not accepted. Copy it again from Settings.",
            "HTTP 403": "API keys are switched off, or not allowed to use this address. See step 2 in the README.",
        }
        raise SetupError(reasons.get(str(error), f"Open WebUI refused the request ({error})"))
    found = next((item for item in models if item.get("id") == model), None)
    if not found:
        raise SetupError(f"Open WebUI has no model called {model}. Use --model with the exact name")

    warnings = []
    info = found.get("info") or {}
    knowledge = (info.get("meta") or {}).get("knowledge") or []
    settings = {"open_webui": version, "model": model, "collections": [item.get("name") for item in knowledge]}
    if is_cloud(info.get("base_model_id")):
        raise SetupError(f"{model} is built on a cloud model, so your notes would leave this computer. Stopping.")
    if version != "0.14.3":
        warnings.append(f"This was written for Open WebUI 0.14.3 and you have {version}. Check the results with care.")
    if not knowledge:
        warnings.append("No knowledge collection is attached to this model, so your notes will not be searched.")

    try:
        system = get_json(address, "/api/v1/system_model/config", key)
        rewrite = bool(system.get("ENABLE_RETRIEVAL_QUERY_GENERATION"))
        helper = system.get("QUERY_GENERATION_MODEL") or system.get("SYSTEM_MODEL") or ""
        quiet = thinking_off(system.get("SYSTEM_MODEL_PARAMS")) or thinking_off(info.get("params"))
    except Exception:
        warnings.append("Could not read the System Model settings, so the search step was not checked.")
    else:
        if rewrite and is_cloud(helper):
            raise SetupError("The query generation model is a cloud model, so questions would leave this computer.")
        settings.update(search_rewrite=rewrite, search_rewrite_thinking_off=quiet)
        if rewrite and not quiet:
            warnings.append(
                "Before each search, Open WebUI asks the model to rewrite your question, and thinking is not\n"
                "    switched off for that step. This may be slow. See 'If replies are slow' in the README."
            )

    try:
        search = get_json(address, "/api/v1/retrieval/config", key)
        # This reply also holds service keys, so keep only the named settings.
        for name in ("TOP_K", "TOP_K_RERANKER", "RELEVANCE_THRESHOLD", "ENABLE_RAG_HYBRID_SEARCH",
                     "RAG_FULL_CONTEXT", "CHUNK_SIZE", "CHUNK_OVERLAP"):
            settings[name.lower()] = search.get(name)
    except Exception:
        pass  # Only administrators can read these.

    names = collection_files(address, key, knowledge)
    if names is not None:
        settings["files_in_collections"] = len(names)
        known = {name.strip().casefold() for name in names}
        missing = [q["id"] for q in questions if q["in_notes"] and q["source"].strip().casefold() not in known]
        if missing:
            warnings.append("The source file is not in the attached collection for: " + ", ".join(missing))

    settings["loaded_before"] = ollama_state(ollama)
    return settings, warnings


def collection_files(address, key: str, knowledge: list[dict]) -> list[str] | None:
    """File names in the attached collections, or None if they can't be listed."""
    names = []
    try:
        for item in knowledge:
            if item.get("type") != "collection" or not item.get("id"):
                return None
            page, count = 1, 0
            while True:
                path = f"/api/v1/knowledge/{quote(item['id'], safe='')}/files?page={page}"
                reply = get_json(address, path, key)
                if reply.get("directories"):
                    return None  # Files inside folders are not in this list.
                files = reply.get("items") or []
                names += [(f.get("meta") or {}).get("name") or f.get("filename") or "" for f in files]
                count += len(files)
                if not files or count >= reply.get("total", 0):
                    break
                page += 1
    except Exception:
        return None
    return names or None


# --------------------------------------------------------------------- report


def middle(values: list) -> float | None:
    values = [value for value in values if value is not None]
    return statistics.median(values) if values else None


def share(runs: list[dict], test) -> str:
    return f"{sum(1 for run in runs if test(run))} of {len(runs)}" if runs else "-"


def show_seconds(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}s"


def summarise(runs: list[dict]) -> list[tuple[str, str]]:
    known = [run for run in runs if run["in_notes"]]
    unknown = [run for run in runs if not run["in_notes"]]
    finished = [run for run in runs if run["verdict"] not in ("stalled", "error")]
    searched = [run for run in known if run["verdict"] not in ("stalled", "error")]
    times = [run["timing"] for run in finished]
    return [
        ("Correct answers, facts in your notes", share(known, lambda r: r["verdict"] == "correct")),
        ("  Said it didn't know", share(known, lambda r: r["verdict"] == "missed")),
        ("  Wrong answer", share(known, lambda r: r["verdict"] == "wrong")),
        ("Right file found by the search", share(searched, lambda r: r["sources"]["found"])),
        ("Right file cited in the answer", share(searched, lambda r: r["sources"]["cited"])),
        ("Said \"I don't know\" when it should", share(unknown, lambda r: r["verdict"] == "correct")),
        ("  Made something up", share(unknown, lambda r: r["verdict"] == "made_up")),
        ("Stalled or failed", share(runs, lambda r: r["verdict"] in ("stalled", "error"))),
        ("Typical time for a full reply", show_seconds(middle([t["total"] for t in times]))),
        ("Slowest full reply", show_seconds(max((t["total"] for t in times), default=None))),
        ("Typical wait for the first word", show_seconds(middle([t["first_word"] for t in times]))),
        ("  Hidden steps, search and loading", show_seconds(middle([t["before_model"] for t in times]))),
        ("  Loading again for the answer", show_seconds(middle([t["load"] for t in times]))),
        ("  Reading the passages", show_seconds(middle([t["reading"] for t in times]))),
    ]


def advice(runs: list[dict], slow: float) -> list[str]:
    notes = []
    finished = [run for run in runs if run["verdict"] not in ("stalled", "error")]
    known = [run for run in finished if run["in_notes"]]
    if finished and not any(run["sources"]["passages"] for run in finished):
        notes.append("No question returned any passages. The collection is probably not attached to the model.")
    crowded = [run for run in known if run["sources"]["passages"] and not run["sources"]["found"]]
    if crowded:
        notes.append(
            f"In {len(crowded)} of {len(known)} replies, other files took every place in the search results.\n"
            "    If those are textbooks (the report has the names), move them to their own collection."
        )
    ignored = [run for run in known if run["sources"]["found"] and run["verdict"] != "correct"]
    if ignored:
        notes.append(
            f"In {len(ignored)} replies the right file was found but the answer was still not right.\n"
            "    That points to the model or its instructions, not to the search."
        )
    late = [run for run in finished if run["timing"]["total"] >= slow]
    hidden = [r for r in late if (r["timing"]["before_model"] or 0) > r["timing"]["total"] / 2]
    if hidden:
        notes.append(
            f"{len(hidden)} of {len(late)} slow replies spent most of their time before the model began reading\n"
            "    the passages. See 'If replies are slow' in the README."
        )
    split = [
        run
        for run in runs
        if any(m["percent_on_gpu"] is not None and m["percent_on_gpu"] < 100 for m in run.get("ollama") or [])
    ]
    if split:
        notes.append(f"In {len(split)} replies a model was partly in normal memory, which is much slower. Close games and LM Studio.")
    return notes


def previous_results(folder: Path) -> dict | None:
    for path in sorted(folder.glob("run-*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["runs"]:
                return data
        except Exception:
            continue
    return None


def table(now: list[tuple[str, str]], before: list[tuple[str, str]] | None) -> list[str]:
    lines = [f"{'':38}{'This run':>12}" + (f"{'Last run':>12}" if before else "")]
    for index, (name, value) in enumerate(now):
        lines.append(f"{name:38}{value:>12}" + (f"{before[index][1]:>12}" if before else ""))
    return lines


def write_report(path: Path, data: dict, lines: list[str], notes: list[str]) -> None:
    out = [f"# Notes test, {data['started']}", ""]
    out += ["**Private.** This file has your questions, answers and file names.", ""]
    if data["label"]:
        out += [f"Label: {data['label']}", ""]
    out += ["```text", *lines, "```", ""]
    if notes:
        out += ["## What stands out", "", *[f"- {' '.join(note.split())}" for note in notes], ""]
    out += ["## Every reply", ""]
    for run in data["runs"]:
        part, times = run["sources"], run["timing"]
        out += [f"### {run['id']} (round {run['round']}): {LABELS[run['verdict']]}", ""]
        out += [f"- Question: {run['ask']}"]
        if run["in_notes"]:
            out += [f"- Expected: {run['expected'] or ', '.join(run['must_include'])}, from {run['expected_source']}"]
        else:
            out += ["- Expected: says it doesn't know"]
        out += [f"- Files found, best match first: {', '.join(part['files']) or 'none'}"]
        out += [f"- Files cited: {', '.join(part['cited_files']) or 'none'}"]
        out += [
            f"- Time: {show_seconds(times['total'])} in total; first word {show_seconds(times['first_word'])}; "
            f"search and hidden steps {show_seconds(times['before_model'])}; loading {show_seconds(times['load'])}; "
            f"reading {show_seconds(times['reading'])}; writing {show_seconds(times['writing'])}"
        ]
        out += [f"- Size: {times['prompt_tokens']} tokens read, {times['answer_tokens']} written"]
        if run["thought"]:
            out += ["- The model showed thinking text before this answer"]
        if run["detail"]:
            out += [f"- Problem: {run['detail']}"]
        if run["ollama"]:
            out += [f"- Loaded in Ollama afterwards: {json.dumps(run['ollama'])}"]
        out += ["", "Reply:", "", *["> " + line for line in (run["answer"] or "(empty)").splitlines()], ""]
    out += ["## Settings", "", "```json", json.dumps(data["settings"], indent=2, ensure_ascii=False), "```", ""]
    path.write_text("\n".join(out), encoding="utf-8")


# ----------------------------------------------------------------------- main


def read_options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Test how well the local notes assistant answers.")
    parser.add_argument("--check", action="store_true", help="check the settings and question files, ask nothing")
    parser.add_argument("--repeat", type=int, default=1, help="ask every question this many times (default 1)")
    parser.add_argument("--only", default="", help="ask only these ids, separated by commas")
    parser.add_argument("--label", default="", help="a note saved with the results, such as 'books moved'")
    parser.add_argument("--timeout", type=float, default=180, help="seconds before a reply counts as stalled")
    parser.add_argument("--slow", type=float, default=30, help="seconds before a reply counts as slow")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--url", default="http://127.0.0.1:3000", help="Open WebUI address on this computer")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434", help="Ollama address on this computer")
    parser.add_argument("--questions", nargs="+", type=Path, help="use these question files instead")
    options = parser.parse_args()
    if options.repeat < 1 or options.timeout <= 0:
        parser.error("--repeat and --timeout must be above zero")
    return options


def main() -> int:
    options = read_options()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    address, ollama = local_address(options.url), local_address(options.ollama_url)
    paths = options.questions or [HERE / name for name in DEFAULT_FILES if (HERE / name).exists()]
    questions = load_questions(paths)
    if options.only:
        wanted = {name.strip() for name in options.only.split(",") if name.strip()}
        unknown = wanted - {question["id"] for question in questions}
        if unknown:
            raise SetupError("No active question with the id: " + ", ".join(sorted(unknown)))
        questions = [question for question in questions if question["id"] in wanted]

    key = os.environ.get(KEY_VARIABLE, "").strip()
    if not key:
        try:
            key = getpass.getpass("Paste your Open WebUI API key (nothing will show), then press Enter: ").strip()
        except EOFError:
            key = ""
    if not key or not key.isascii() or not key.isprintable():
        raise SetupError("That doesn't look like an API key. It should start with sk-")

    settings, warnings = check_setup(address, ollama, key, options.model, questions)
    print(f"\nOpen WebUI {settings['open_webui']}, model {options.model}")
    print(f"Collections attached: {len(settings['collections'])}. Questions: {len(questions)}")
    for warning in warnings:
        print(f"  ! {warning}")
    if options.check:
        print("\nCheck finished. No questions were asked.")
        return 0

    folder = HERE / "results"
    folder.mkdir(exist_ok=True)
    before = previous_results(folder)
    started = datetime.now()
    data = {
        "started": started.strftime("%Y-%m-%d %H:%M:%S"),
        "label": options.label,
        "settings": settings,
        "runs": [],
    }
    total = len(questions) * options.repeat
    print(f"\nAsking {total} questions. Press Ctrl+C to stop early and keep the results so far.\n")
    try:
        for round_number in range(1, options.repeat + 1):
            for question in questions:
                print(f"[{len(data['runs']) + 1}/{total}] {question['id']:28} ", end="", flush=True)
                reply = ask(address, key, options.model, question["ask"], options.timeout)
                verdict = reply.get("problem") or mark(question, reply["answer"])
                run = {
                    "id": question["id"],
                    "round": round_number,
                    "verdict": verdict,
                    "ask": question["ask"],
                    "in_notes": question["in_notes"],
                    "expected": question["answer"],
                    "must_include": question["must_include"],
                    "expected_source": question["source"],
                    "answer": reply["answer"],
                    "detail": reply.get("detail") or ("The reply was empty" if verdict == "error" else ""),
                    "thought": reply["thought"],
                    "sources": check_sources(question, reply["answer"], read_passages(reply["sources"])),
                    "timing": timing(reply),
                    "ollama": ollama_state(ollama),
                }
                data["runs"].append(run)
                extra = ""
                if question["in_notes"] and verdict not in ("stalled", "error"):
                    extra = "right file found" if run["sources"]["found"] else "RIGHT FILE NOT FOUND"
                print(f"{LABELS[verdict]:22}{show_seconds(reply['seconds']):>8}  {extra}")
    except KeyboardInterrupt:
        print("\nStopped early.")
    if not data["runs"]:
        return 1

    # Compare only the questions that both runs asked.
    old = None
    if before:
        shared = {run["id"] for run in before["runs"]} & {run["id"] for run in data["runs"]}
        if shared == {run["id"] for run in data["runs"]}:
            old = summarise([run for run in before["runs"] if run["id"] in shared])
    lines = table(summarise(data["runs"]), old)
    notes = advice(data["runs"], options.slow)
    print("\n" + "\n".join(lines))
    if notes:
        print("\nWhat stands out:")
        for note in notes:
            print(f"  - {note}")

    name = started.strftime("run-%Y%m%d-%H%M%S")
    (folder / f"{name}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    write_report(folder / f"{name}.md", data, lines, notes)
    print(f"\nFull report (private): {folder / (name + '.md')}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SetupError as problem:
        sys.exit(f"\nCan't run the test: {problem}")
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
