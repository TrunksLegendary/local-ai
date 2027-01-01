# Local AI assistant

A private assistant that runs on a Windows PC and answers questions from your own notes. The models run locally through [Ollama](https://ollama.com), so your notes stay on the computer.

| Folder | What's in it |
|---|---|
| [router](router) | The main part. It finds the right notes, asks the local model, checks the answer and remembers good ones. It has its own chat page. |
| [rag-test](rag-test) | A fixed set of questions for checking whether a change made the answers better or worse |
| [scripts](scripts) | PowerShell scripts to back up, restore and update everything |
| `docker-compose.yml` | Runs [Open WebUI](https://github.com/open-webui/open-webui), if you want that as the chat window |
| [troubleshooting.md](troubleshooting.md) | Problems that came up during setup, and the fixes |

## How a question gets answered

1. If you've asked it before and your notes haven't changed, you get the saved answer.
2. Otherwise the router searches your notes by meaning and by exact words, and gives the best passages to the local model.
3. It checks the reply: does it answer the question, and do the notes support it?
4. If the answer is doubtful, it says so. It can also offer to send the question to a paid model, but that's off by default and you approve the exact text first. Your notes are never sent.

## Get started

You need Windows, Python 3.11 or newer, and Ollama. It was set up on an RTX 4070 with 12 GB. Docker is only needed for Open WebUI.

```powershell
git clone https://github.com/TrunksLegendary/local-ai.git C:\dev\local-ai
ollama pull qwen3.5:9b-q4_K_M
ollama pull nomic-embed-text
```

The scripts expect `C:\dev\local-ai`. If you put it somewhere else, pass `-ProjectDir`.

Make a `notes` folder inside it, add a few text, Markdown, Word or PDF files, and follow the [router README](router/README.md).

Your notes, chats, saved answers and `.env` file are all ignored by git.
