# Backup, restore and update scripts

PowerShell scripts that look after Open WebUI, Ollama and the router's data.

| Script | What it does |
|---|---|
| `Backup-LocalAI.ps1` | Copies chats, settings, notes and saved answers to a dated folder |
| `Test-LocalAIRestore.ps1` | Opens a backup as a separate copy on port 3010, so you know it works |
| `Restore-OpenWebUI.ps1` | Runs Open WebUI from a backup, in a new volume |
| `Restore-RouterData.ps1` | Brings back the router's chats and saved answers |
| `Update-OpenWebUI.ps1` | Backs up, then moves to the version you name |
| `Update-Ollama.ps1` | Backs up, then installs the version you name |
| `LocalAI-Common.ps1` | Functions the others share |

None of them deletes your live data or old backups.

They expect the project in `C:\dev\local-ai` and save backups to `Z:\Backups\local-ai`. Use `-ProjectDir` and `-Destination` to change that.

**Backups aren't encrypted,** and they include your secret key, chats and notes. Keep them somewhere only you can open.

## Back up, and test it

```powershell
Set-Location C:\dev\local-ai\scripts
Set-ExecutionPolicy -Scope Process RemoteSigned
.\Backup-LocalAI.ps1
.\Test-LocalAIRestore.ps1
```

Open WebUI goes offline while it's copied, then comes back. The router can stay open. If you close the window halfway, run `docker start open-webui`.

The restore test waits while you sign in and look around. Press Enter and the copy is removed. If the window closes early, run it again with `-CleanupOnly`.

The router's search index and Ollama's models aren't backed up. You can rebuild one and download the other.

## Update

```powershell
.\Update-OpenWebUI.ps1 -Version v0.14.4
.\Update-Ollama.ps1 -Version 0.40.27
```

Those versions are examples. Do one at a time, so you know which one caused a problem.

## Re-check list

After an update or restore, check that:

- you can sign in, and your old chats are there
- a question your notes answer gets the right answer and source
- a question they don't answer gets "I don't know"
- Function Calling is still **Legacy** and `think` is still `false` (W3 and W5 in the [troubleshooting guide](../troubleshooting.md))
- Ollama still listens only on `127.0.0.1` (O2)

## Go back

```powershell
.\Restore-OpenWebUI.ps1 -BackupPath 'Z:\Backups\local-ai\<date-time>'
.\Restore-RouterData.ps1 -BackupPath 'Z:\Backups\local-ai\<date-time>'
.\Update-Ollama.ps1 -Version 0.40.26 -AllowOlder
```

Close the router before you restore its data. The files it replaces are moved aside, not deleted.

Don't go back to an older Open WebUI by just changing the version in the compose file. Updates change its database, and the older version may not be able to read it.

## What has been tested

- On Windows: the first version's backup and restore test.
- On Linux, with made-up data: updating and restoring Open WebUI, and backing up and restoring the router's data.
- Not tested: `Update-Ollama.ps1` with a real installer, and the router parts on Windows. Take a backup before you trust those.
