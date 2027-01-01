# Router

Answers questions from your notes with a local model. It reuses an earlier answer when it can, and only goes to a paid model if you've switched that on and approve the text.

## Set up

With Ollama running and both models pulled:

```powershell
Set-Location C:\dev\local-ai\router
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m assistant check
.\.venv\Scripts\python.exe -m assistant ingest
```

`check` tests the connection to Ollama. `ingest` indexes the notes folder set in `config.toml`. Textbooks take a while, but you can stop and carry on later.

If a package won't install, your Python may be too new for it. Try 3.13.

## Chat page

Double-click `Start-Assistant.cmd`, or run `python -m assistant serve` and open http://127.0.0.1:8088. Close the window to stop it.

- Click a number like `[1]` to read the passage an answer came from.
- **Check again** works out a saved answer a second time and shows both.
- While it's running, new and changed notes are picked up by themselves.

To change how the page looks, copy a file from `page` into a new `my-page` folder and edit the copy. The page can't load anything from the internet, so an answer can't leak your notes that way.

`Edit-Instructions.cmd` opens the assistant's instructions, where you set its tone and length.

## Commands

Each one starts with `.\.venv\Scripts\python.exe -m assistant`.

| Command | What it does |
|---|---|
| `ask "..."` | Ask one question. Add `--fresh` to ignore saved answers, or `--cloud` to ask for the paid model |
| `chat` | Ask several questions |
| `serve` | Run the chat page. Add `--open` to open it in the browser |
| `ingest` | Update the index |
| `search "..."` | Show which passages a question finds, with scores. Add `--file name.md` to see why a file was missed |
| `files` | List what's indexed |
| `saved`, `forget 3` | List saved answers, or delete one |
| `report` | Tokens used and saved |
| `test --repeat 3` | Ask the questions in `rag-test` and mark the replies |

## Saved answers

Only answers the router trusts are saved. A question worded differently gets the saved answer only if the local model says both mean the same thing, and never if the numbers in them differ.

An answer is worked out again when the notes behind it change, when you change the instructions or the model, or after 90 days. Questions about time, such as "what's the latest", are never saved.

## The paid model

It's off unless you turn it on under `[escalation]` in `config.toml`. Even then, a question is only sent if:

- you asked for it, the task is too big, or the local answer is doubtful
- it doesn't contain "my" or "our", unless you asked for the paid model yourself
- it doesn't repeat 8 or more words in a row from your notes
- you approve the exact text

Only the question is sent. The router can't spot something private that you typed in your own words, so read it before you say yes. The key goes in the `ROUTER_API_KEY` environment variable, not in the config file. The chat page never uses the paid model.

## Use it from Open WebUI

1. Start the router with `serve`.
2. In Open WebUI, go to Admin Settings, Connections, and add an OpenAI-compatible connection.
3. Use `http://host.docker.internal:8088/v1` as the address and anything as the key.
4. Under Advanced, add the header `{"X-Task": "{{TASK}}"}`. It marks Open WebUI's background requests, so they aren't saved as answers.

Then pick **Router** as the model. Don't attach a Knowledge collection to it, because it searches your notes itself.

## Where your data is

Everything is in `router\data`: the search index, `answers.db`, `chats.db` and a usage log. None of it is encrypted. The index can be rebuilt with `ingest`, but the saved answers and chats can't, so back those up.

The router only listens on 127.0.0.1, so other computers can't reach it. Other programs on this one can.

## If something goes wrong

| Problem | Try |
|---|---|
| `Can't reach Ollama` | Start Ollama |
| It doesn't know something that's in your notes | Run `search` with the same question and `--file`. If the score is just under the limit, lower `min_similarity` under `[search]` |
| It used a saved answer for a different question | `forget` that answer, and raise `min_similarity` under `[saved_answers]` |
| `no readable text (a scan?)` | The PDF is made of pictures and needs text recognition first |
| `Port 8088 can't be used` | The router may already be running. If not, change `port` in `config.toml` |
| Slow answers | Run `ollama ps`. It should say `100% GPU` |

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

They don't need Ollama, a graphics card or a network connection.

## Limits

A small model can sound sure and still be wrong. The checks catch some of that, not all of it, so look at the sources for anything important.
