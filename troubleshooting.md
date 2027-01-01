# Troubleshooting

Problems that came up while setting this up in December 2026, and what fixed them. Each entry says whether the cause was confirmed or is a guess. The codes, such as W3, are used by the scripts too.

Start with the health check, then look up what you're seeing in the table below it.

## How the parts connect

```text
Your browser  ->  Open WebUI (Docker)  ->  Ollama (Windows)  ->  RTX 4070
localhost:3000    container open-webui     127.0.0.1:11434       runs the model
                        |
                        +-- volume open-webui: account, chats, notes, search index
```

If the page doesn't open, look at Docker. If the page opens but nothing answers, look at Ollama. If answers come but ignore your files, look at Knowledge.

## The setup

| Part | Value |
|---|---|
| Chat page | Open WebUI v0.14.3 at http://localhost:3000 |
| Model settings page | http://localhost:3000/admin/settings/models |
| Chat model | `qwen3.5:9b-q4_K_M` |
| Notes search model | `nomic-embed-text` |
| Ollama | 0.40.26 at `127.0.0.1:11434` |
| Knowledge collection | any name you like |
| Compose file and `.env` | `C:\dev\local-ai` |
| Open WebUI data | Docker volume `open-webui` |
| Ollama models | `C:\Users\<you>\.ollama\models` (default location) |
| Ollama logs | `%LOCALAPPDATA%\Ollama` |

## Start here: quick health check

Run this in PowerShell. It only reads information.

```powershell
ollama --version
ollama list
ollama ps
Invoke-RestMethod http://127.0.0.1:3000/health
docker ps --filter "name=open-webui"
nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv
Get-PSDrive C | Select-Object @{n='FreeGB';e={[math]::Round($_.Free/1GB,1)}}
```

Healthy means:
- both models are listed
- `status` is `True`
- the `open-webui` container is up
- while a model is loaded, `ollama ps` shows `100% GPU` and a context of `8192`

`ollama ps` is empty when no model has been used for about five minutes. That is normal.

## Symptom map

| What you see | Most likely reason | Go to |
|---|---|---|
| Page at localhost:3000 won't open | Container or Docker Desktop isn't running | D4 |
| Page opens, no models in the list | Ollama isn't running | W1 |
| "Prompt is longer than the context length" | Function Calling isn't set to Legacy | W3 |
| Long "thinking" text before a short answer | `think` isn't set to `false` | O3 |
| Reply never arrives or is very slow | Not confirmed, possibly a full graphics card | O4 |
| Chat model shows `nomic-embed-text` | Wrong model selected | W2 |
| "I don't know" about something in your files | Knowledge isn't attached | K1 |
| Answer comes from the wrong file | Large files crowding out small notes | K2 |
| Files take a long time to finish | Normal for textbooks | K3 |
| Answer uses an old version of a file | Open WebUI keeps its own copy | K4 |
| `Env:OLLAMA*` prints nothing | Window opened before settings were saved | O1 |
| LocalAddress is `0.0.0.0` or `::` | Ollama is open to your network | O2 |
| A model name ends in `:cloud` | It runs on Ollama's servers | O5 |
| C: is almost full | Large old models | O6 |
| `401 Unauthorized` from `nvcr.io` | NVIDIA's site refused the download | D1 |
| "Container name is already in use" | An older container has that name | D2 |
| "Port is already allocated" | Another program uses that port | D5 |
| Can't find the admin or `think` settings | They are inside other menus | W4, W5 |

## Ollama

### O1. The OLLAMA settings don't show up in PowerShell

**Symptom:** `Get-ChildItem Env:OLLAMA*` prints nothing.

**Cause (likely):** the window was opened before the settings were saved. Windows only gives new settings to programs started afterwards.

**Fix:** save them again, then read back the saved values.

```powershell
[Environment]::SetEnvironmentVariable('OLLAMA_HOST','127.0.0.1:11434','User')
[Environment]::SetEnvironmentVariable('OLLAMA_NO_CLOUD','1','User')
[Environment]::SetEnvironmentVariable('OLLAMA_CONTEXT_LENGTH','8192','User')
'OLLAMA_HOST','OLLAMA_NO_CLOUD','OLLAMA_CONTEXT_LENGTH' | ForEach-Object { "$_ = " + [Environment]::GetEnvironmentVariable($_,'User') }
```

Then quit Ollama from its icon near the clock and open it again from the Start menu.

**Check:** send the model a message, then run `ollama ps`. CONTEXT should be `8192`.

### O2. Ollama must only be reachable from this computer

**Check:**

```powershell
Get-NetTCPConnection -LocalPort 11434 -State Listen | Select-Object LocalAddress, LocalPort
```

LocalAddress should be `127.0.0.1`. If it is `0.0.0.0` or `::`, turn off any network option in the Ollama app, save the settings above again and restart Ollama. Open WebUI already works with `127.0.0.1`, so never change it to `0.0.0.0`.

### O3. A short question takes a long time because the model "thinks"

**Symptom:** pages of thinking text before a two-sentence answer. One test used 719 tokens this way.

**Measured:** 31 seconds in total. Loading took 8 seconds, and writing 719 tokens took 23 seconds at 31 tokens per second.

**Cause (confirmed):** qwen3.5 thinks before answering unless told not to.

**Fix in Open WebUI:** on the model settings page, open Model Defaults, then Model Parameters. Type `think` into Add parameter, set it to `false`, and click Save.

This setting doesn't apply when you use `ollama run` in PowerShell. To test the model directly with thinking off, use this. It gives up after three minutes:

```powershell
$body = @{
  model    = 'qwen3.5:9b-q4_K_M'
  messages = @(@{ role = 'user'; content = 'Say hello in one sentence.' })
  think    = $false
  stream   = $false
  options  = @{ num_predict = 200 }
} | ConvertTo-Json -Depth 5
$r = Invoke-RestMethod -Uri http://127.0.0.1:11434/api/chat -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 180
$r.message.content
"Total: {0:N1}s  Load: {1:N1}s  Speed: {2:N1} tokens/s" -f ($r.total_duration/1e9), ($r.load_duration/1e9), ($r.eval_count/($r.eval_duration/1e9))
```

If this is quick but Open WebUI is slow, the problem is in Open WebUI. If both are slow, look at Ollama and the graphics card (O4).

### O4. Replies stall or are very slow

**Status: not fully explained.** The very first run stalled, and one later chat reply was slow. Both cleared up without a confirmed cause.

**Possible cause:** little free graphics memory. The card was at about 11 of 12 GB with a game open and another model server running.

**Known good result:** `ollama ps` showed 5.9 GB, `100% GPU` and a context of `8192`, with 11,064 of 12,282 MiB of graphics memory in use overall.

**Try, in this order:**
1. Close games and quit LM Studio completely.
2. Run `ollama stop qwen3.5:9b-q4_K_M`, then send the message again.
3. Run `ollama ps`. A CPU/GPU split means the model didn't fit on the card.

**If it still stalls,** capture this while it is waiting:

```powershell
ollama ps
Get-Content "$env:LOCALAPPDATA\Ollama\server.log" -Tail 40
docker logs open-webui --tail 25
```

The first reply after a break is slower because the model has to load. That took 8 seconds in one test.

### O5. A model name ends in `:cloud`

**Problem:** a model like that runs on Ollama's servers, so anything typed to it would leave your computer.

**Fix:** switch it off on the model settings page, or remove it with `ollama rm <name>`. The `OLLAMA_NO_CLOUD=1` setting is a second safeguard.

### O6. The C: drive is nearly full

**Cause (likely):** large models downloaded earlier. Some are over 200 GB. `ollama list` shows the sizes.

**Fix:** run `ollama rm <name>` for each model you don't need. This deletes the files, and getting one back means downloading it again. Keep `qwen3.5:9b-q4_K_M` and `nomic-embed-text`.

Don't move models or Docker data to a network drive.

## Docker

### D1. 401 Unauthorized when downloading NVIDIA's test image

**Cause:** NVIDIA's download site refused the request. It was not a GPU problem, and signing in to Docker Hub wouldn't fix it.

**Fix:** test the GPU with a plain Ubuntu container instead.

```powershell
docker run --rm --gpus all ubuntu nvidia-smi
```

You don't need a Docker account for anything in this setup.

### D2. "The container name is already in use"

**Cause (confirmed):** older Open WebUI containers were still on the computer.

**Fix:** look before deleting, because old containers and volumes can hold chats and documents.

```powershell
docker ps -a --filter "name=webui"
docker volume ls --filter "name=webui"
docker inspect <container-name> --format "{{json .Mounts}}"
```

The last command shows which volume a container uses. Only delete it once you're sure you don't need what's inside.

### D3. Commands that delete your data

- `docker compose down -v` in `C:\dev\local-ai` deletes the Open WebUI volume with your account, chats and notes. Plain `docker compose down` keeps it.
- `docker volume rm open-webui` does the same.
- `docker system prune` and `docker volume prune` can delete things from other projects.

### D4. The chat page doesn't open

```powershell
Set-Location C:\dev\local-ai
docker compose up -d
docker compose ps
docker compose logs --tail 50
```

The first start can take a few minutes. If you see an old page, press Ctrl+F5.

### D5. "Port is already allocated"

This didn't happen during the setup, but it can if another program starts using port 3000. See which one:

```powershell
Get-NetTCPConnection -LocalPort 3000 -State Listen | Select-Object LocalAddress, OwningProcess
docker ps --format "table {{.Names}}\t{{.Ports}}"
```

Stop that program. Or change `3000` to another number, such as `3010`, in `C:\dev\local-ai\docker-compose.yml`. Change it in the `ports` line and in both `CORS_ALLOW_ORIGIN` addresses, then run `docker compose up -d`.

## Open WebUI

### W1. No models are listed

Make sure Ollama is running, then refresh the page. This checks that Docker can reach it:

```powershell
docker run --rm curlimages/curl -s http://host.docker.internal:11434/api/version
```

If you ever have to enter Ollama's address in Open WebUI, use `http://host.docker.internal:11434`. Inside Docker, `localhost` means the container itself.

### W2. The chat has `nomic-embed-text` selected

That model only searches notes and can't chat. Choose `qwen3.5:9b-q4_K_M` in the message box. To make it the default, open the model settings page, click the three dots on its row and choose **Set as Selected Model**.

### W3. "The prompt is longer than the context length"

**Symptom:** the error appears even for a one-line message.

**Cause (likely):** Open WebUI adds instructions for its built-in tools to every chat. Another user measured about 6,100 tokens of them, and the limit here is 8,192.

**Fix (worked):** on the model settings page, open Model Defaults, then Model Parameters. Click the word beside Function Calling until it says **Legacy**, then click Save. Start a new chat, because the old one still shows the error.

### W4. I can't find the admin settings

There is no separate Admin entry in the menu. Go straight to http://localhost:3000/admin/settings/models, or click your profile picture, then Settings, then Models under the small "AI" heading. The "Legacy" group in that menu is unrelated to the Function Calling setting.

### W5. I can't find `think` in Model Parameters

It isn't listed until you add it. **Add parameter** is a text box, not a button:

1. Click the words **Add parameter**, type `think`, and pick it or press Enter.
2. A new row appears with the value `true`. Change it to `false`.
3. Click an empty part of the page, check that it still says `false`, and click **Save**.

## Notes and knowledge

### K1. The model doesn't know something that is in my files

**Symptom:** it says it doesn't know something, even though the file is in Knowledge.

**Cause (confirmed):** the collection wasn't attached to the chat, so it was never searched.

**Fix for one chat:** type `#` and pick the collection before you send.

**Fix for every chat:**
1. Open http://localhost:3000/admin/settings/models
2. Click the **pencil** on the `qwen3.5:9b-q4_K_M` row. The three-dot menu has no Knowledge option.
3. Under **Knowledge**, choose your collection.
4. Click Save and start a new chat.

Avoid **Reset** in the three-dot menu. It would probably clear these settings, though that hasn't been tested.

### K2. It is attached, but the answer is still wrong

Look at the sources under the answer:
- **No source, or the wrong book:** large files may be crowding out small notes. Put textbooks in their own collection.
- **The right file but a wrong answer:** write the fact as a full sentence, such as "The spare key is under the blue pot."
- **A PDF is never found:** it may be a scan. If you can't select its text, it needs text recognition (OCR) first.

### K3. Adding files takes a long time

This is normal for textbooks, because each one is split into many short passages and indexed. Keep Docker and Ollama running and don't let the computer sleep. It is still working if `ollama ps` lists `nomic-embed-text`, or if new lines keep appearing here:

```powershell
docker logs open-webui --since 2m --tail 20
```

### K4. I edited a file, but the answers are still old

Open WebUI keeps its own copy. Delete the old file from the collection and upload the new one. Older `.doc` and `.ppt` files need converting to `.docx` or `.pptx` first.

## If nothing here fixes it

Run this while the problem is happening. It copies the details to your clipboard. Remove anything private, such as file paths, before sharing it.

```powershell
& {
  "--- LOADED MODELS"; ollama ps
  "--- INSTALLED MODELS"; ollama list
  "--- GPU"; nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv
  "--- CONTAINER"; docker ps -a --filter "name=open-webui"
  "--- OLLAMA LOG"; Get-Content "$env:LOCALAPPDATA\Ollama\server.log" -Tail 40
  "--- OPEN WEBUI LOG"; docker logs open-webui --tail 40
} 2>&1 | Out-String -Width 220 | Set-Clipboard
"Copied"
```

## Rebuild from scratch

Use this on a new computer or after losing the setup. It doesn't bring back old chats or notes.

**1. Check the computer.** You need an NVIDIA driver, WSL2 and Docker Desktop.

```powershell
nvidia-smi
wsl -l -v
docker version
```

This setup used driver 610.88, Docker Desktop 4.81.0, an RTX 4070 with 12 GB and 64 GB of RAM.

**2. Save the Ollama settings** with the commands in O1, then install Ollama from https://ollama.com/download/windows and restart it.

**3. Download the models.**

```powershell
ollama pull qwen3.5:9b-q4_K_M
ollama pull nomic-embed-text
```

**4. Create the folder and secret key.** Only do this if `C:\dev\local-ai\.env` doesn't exist. A new key signs you out and can make stored tokens unreadable.

```powershell
New-Item -ItemType Directory -Force C:\dev\local-ai\notes | Out-Null
Set-Location C:\dev\local-ai
if (-not (Test-Path .env)) {
  $b = New-Object byte[] 32
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
  "WEBUI_SECRET_KEY=" + (($b | ForEach-Object { $_.ToString('x2') }) -join '') | Set-Content .env -Encoding ascii
}
```

Never share the contents of `.env`.

**5. Save this as `C:\dev\local-ai\docker-compose.yml`.**

```yaml
name: local-ai

services:
  open-webui:
    image: ghcr.io/open-webui/open-webui:v0.14.3
    container_name: open-webui
    restart: unless-stopped
    ports:
      - "127.0.0.1:3000:8080"
    environment:
      WEBUI_SECRET_KEY: "${WEBUI_SECRET_KEY:?missing from .env}"
      CORS_ALLOW_ORIGIN: "http://localhost:3000;http://127.0.0.1:3000"
      OLLAMA_BASE_URL: "http://host.docker.internal:11434"
      ENABLE_OPENAI_API: "false"
      ENABLE_COMMUNITY_SHARING: "false"
      OFFLINE_MODE: "true"
      EMBEDDING_ENGINE: "ollama"
      EMBEDDING_MODEL: "nomic-embed-text"
      EMBEDDING_OLLAMA_BASE_URL: "http://host.docker.internal:11434"
      ENABLE_HYBRID_SEARCH: "true"
      RETRIEVAL_TOP_K: "5"
      CHUNK_SIZE: "1000"
      CHUNK_OVERLAP: "100"
    volumes:
      - open-webui:/app/backend/data

volumes:
  open-webui:
    name: open-webui
```

**6. Start it.**

```powershell
docker compose up -d
Invoke-RestMethod http://127.0.0.1:3000/health
```

**7. Set up Open WebUI in this order:**
1. Open http://localhost:3000 and create the first account, which becomes the administrator.
2. Set Function Calling to Legacy (W3) and `think` to `false` (W5), then Save.
3. Create a collection under Workspace, Knowledge, and add your files.
4. Attach the collection to `qwen3.5:9b-q4_K_M` (K1).

**8. Test it** in a new chat, without typing `#`: ask one question your notes answer and one they don't. The first should show the right source, and the second should say it doesn't know.
