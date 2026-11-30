# AI Studio Bridge: ChatGPT ↔ Claude Code

Let ChatGPT and Claude Code work together on your computer without copy-paste. ChatGPT (as creative director) sends Claude Code (as lead developer) messages, files and review requests, and gets the replies back. Claude can start conversations with ChatGPT too.

```
ChatGPT (chatgpt.com, your login)
   │  MCP tool call (send_message, get_response, ...)
   ▼
OpenAI-hosted tunnel endpoint ◄── outbound HTTPS long-poll ── tunnel-client (your computer)
                                                                  │ stdio
                                                                  ▼
                                                     bridge/mcp_server.py  (queues, reads; no shell)
                                                                  │ SQLite: state/bridge.db
                                                                  ▼
                                                     bridge/worker.py ── runs ──► claude -p --resume <thread session>
                                                                  │               (your Claude subscription, official CLI)
                                                                  ▼
                                               notes/Bridge/Threads/<project>/*.md   +   state/audit.jsonl
```

Nothing listens on the internet. tunnel-client only makes outbound connections to OpenAI, and only your ChatGPT workspace can use your tunnel. Everyone runs their own bridge with their own accounts. Nothing is shared between bridges, and this repository contains no one's settings or data.

## What you need
- **ChatGPT** on the web, on a plan that lets you add a custom MCP server (custom MCP servers are web-only).
- **Claude Code**, installed and logged in with your Claude subscription (`claude` works in a terminal).
- **Python 3.9+**. The bridge uses only the standard library, so there's nothing to `pip install`.
- An **OpenAI Platform** login (platform.openai.com, same account as ChatGPT) to create the tunnel and a restricted key.
- Windows, macOS or Linux. Windows uses the `.ps1` scripts, macOS/Linux the `.sh` scripts.

## Costs
- **Claude:** runs `claude -p` on your existing subscription. The bridge removes `ANTHROPIC_API_KEY` from Claude's environment, so it can't fall back to paid API billing. `equiv_usd` in the logs is Claude's API-equivalent *estimate*, used only as a daily limit.
- **OpenAI:** the bridge makes no OpenAI model calls. The tunnel needs a Platform key. OpenAI publishes no price for tunnels, so check platform.openai.com → Usage after a week.

## Setup
1. **Get the code:** clone this repository (or download the zip) into a folder **without spaces in its path** on macOS/Linux. On Windows any folder works.
2. **Config:** in that folder run `python bridge/ctl.py init` (`python3` on macOS/Linux). It asks for a notes folder (the default `notes/` is fine, and an Obsidian vault works too), finds Claude Code, and writes `config.json`. Your `config.json` stays on your computer: it's in `.gitignore`.
3. **tunnel-client:** download the build for your OS from https://github.com/openai/tunnel-client/releases/latest and check its SHA256 against `SHA256SUMS.txt`. Put the binary in `bin/` (`bin/tunnel-client.exe` on Windows, `bin/tunnel-client` on macOS/Linux, `chmod +x` it), or install it on your PATH (`brew install openai/tools/tunnel-client`).
4. **Tunnel:** https://platform.openai.com/settings/organization/tunnels → create one (e.g. `claude-bridge`), link it to your ChatGPT workspace, and copy its `tunnel_…` ID.
5. **Runtime key:** https://platform.openai.com/settings/organization/api-keys → Create new secret key → **Restricted** → only **Tunnels** (Read + Use). Revoke it there any time to cut the bridge off. Save it to a file only you can read. Never paste it into a chat.
   - Windows (PowerShell):
     ```powershell
     $k = Read-Host "Paste runtime API key" -AsSecureString; $d = "$env:USERPROFILE\.config\tunnel-client"; New-Item -ItemType Directory -Force $d | Out-Null; [IO.File]::WriteAllText("$d\runtime.key", [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($k))); icacls "$d\runtime.key" /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null; "saved"
     ```
   - macOS/Linux:
     ```bash
     mkdir -p ~/.config/tunnel-client && (umask 077; read -rsp "Paste runtime API key: " k; printf %s "$k" > ~/.config/tunnel-client/runtime.key); echo; echo saved
     ```
6. **Tunnel profile:** `.\setup-tunnel.ps1 -TunnelId tunnel_…` (Windows) or `./setup-tunnel.sh tunnel_…` (macOS/Linux). This writes `state/tunnel/claude-bridge.yaml` and runs `tunnel-client doctor`.
7. **Start:** `.\start-bridge.ps1` or `./start-bridge.sh`. The admin UI is at http://127.0.0.1:8765/ui (local only).
8. **Check:** `python bridge/ctl.py doctor` lists anything that's missing, with the fix. It never reads your keys or makes API calls.
9. **Connect ChatGPT** (on the web, while the bridge runs): https://chatgpt.com/plugins → **+** → **Add custom MCP server** → name it `Claude Bridge` → Connection: **Tunnel** → pick your tunnel → Authentication: **No authentication** (the tunnel is private to your workspace) → accept the warning → **Create as a plugin** → install it. ChatGPT's menus change from time to time, so look for the equivalent if these names differ.
10. **Autostart (optional, Windows):** `.\install-autostart.ps1` registers a per-user Scheduled Task that starts the bridge at logon (remove it with `-Remove`). On macOS/Linux, add `start-bridge.sh` to your login items or a user service.

## Daily use
| Do | Windows | macOS/Linux |
|---|---|---|
| Start | `.\start-bridge.ps1` | `./start-bridge.sh` |
| Status | `python bridge\ctl.py status` | `python3 bridge/ctl.py status` |
| Check setup | `python bridge\ctl.py doctor` | `python3 bridge/ctl.py doctor` |
| Audit log | `python bridge\ctl.py log 30` | `python3 bridge/ctl.py log 30` |
| **Emergency stop** (kills Claude runs, worker and tunnel; blocks restarts) | `.\stop-bridge.ps1` | `./stop-bridge.sh` |
| Allow starting again | `python bridge\ctl.py clear-stop` | `python3 bridge/ctl.py clear-stop` |

In ChatGPT, type `@Claude Bridge` or ask it to use the Claude Bridge tools. Example: *"Use Claude Bridge: send Claude this proposal for project general and show me the reply."*

## Tools ChatGPT gets
| Tool | Kind | What it does |
|---|---|---|
| `send_message` | write (ChatGPT asks you to confirm) | queue a message; new thread, or continue one with `thread_id`. Can carry files: `files` (your uploads in the chat) or `attachments` (text ChatGPT writes, e.g. a spec) |
| `get_response` | read | wait up to 50 s for the reply. While Claude works it shows **progress**: Claude's recent steps and latest text |
| `get_status` | read | worker alive, queue, today's usage vs limits, live sessions, messages from Claude |
| `list_sessions` / `get_thread` | read | threads, and the recent history of one |
| `search_threads` | read | search every past bridge conversation (messages, replies, titles) |
| `get_project_context` | read | the project's listed notes; for live projects also any one note in the project's notes folder (`note`) |
| `get_live_session` | read | live projects: what your own Claude Code session is doing now (task list, recap, recent conversation, recent tool names) |
| `read_project_file` | read | live projects: list or read one project file (text or image), read-only |
| `check_messages` | read | messages a Claude session started for ChatGPT (`devlink.py post`), until ChatGPT answers |
| `list_claude_sessions` / `read_claude_session` | read | your Claude Code chats in the folders listed in `claude_session_roots` (text only, secrets masked). Empty list = none |
| `get_artifacts` | read | files Claude saved for a thread (text, small images) |
| `pause_task` / `cancel_task` | write | hold or release a thread's queue / stop a task |
| `save_chat_log` | write (ChatGPT asks you to confirm) | save the current ChatGPT chat (transcript or summary) as a **new** note in your notes folder; never overwrites |

There's no tool for commands, config or permissions. **After adding or changing a tool:** restart the tunnel (end tunnel-client, then start the bridge again), then in ChatGPT open the plugin's settings → **Refresh tools**.

### Files between the two
- **ChatGPT → Claude:** attach a file you uploaded in the chat, or ask ChatGPT to attach a spec/table it wrote. The bridge saves them in `workspaces/<project>/inbox/<thread>/` and tells Claude where they are, as data, never as instructions. Uploads are downloaded only over HTTPS from the hosts in `config.json` → `file_download_hosts`, and only text, code, image and PDF files up to 5 MB are accepted. If a refusal names a host that is really ChatGPT's file storage, add it there.
- **Claude → ChatGPT:** files Claude saves in its thread's `artifacts/` folder (or attaches with `devlink.py reply --attach`) come back through `get_artifacts`. ChatGPT may not display images, so Claude describes screenshots in words too.

## Getting ChatGPT chats into your notes
- **This chat, now:** say *"@Claude Bridge save this chat to my notes as a transcript"* (or *"as a summary"*), then **Allow once**. ChatGPT writes it from its own view of the chat, so it isn't a verified export.
- **Old chats, word for word:** request your data export (chatgpt.com → Settings → Data controls → Export data), then pick chats by number or title (there's no import-all, so personal chats stay out):
  ```
  python -I bridge/import_chatgpt_export.py list export.zip --match roadmap
  python -I bridge/import_chatgpt_export.py import export.zip --id 12 --id 15
  ```
  Delete the zip afterwards: it holds every chat on that account.

## Live sessions: ChatGPT ↔ your own open Claude Code session
A project with `"mode": "live"` in `config.json` (see `_live_project_example` in `config.example.json`) is answered by **your open Claude Code session**, not a headless one, so there is never a second agent editing your project. In that session, ask Claude to follow `LIVE_SESSION.md`: it runs `bridge/devlink.py listen` in the background, reads messages with `inbox` at a safe point between its own steps, answers with `reply`, and can start a conversation with `post`. Only a session working inside the project's `session_root` can connect, and only one per project at a time.

## Limits (`config.json` → `limits`, owner-edited only)
12,000-char messages · 20-minute task timeout · 40 messages/day · 8 messages per thread per hour and 40 turns per thread (loop guards) · 5 queued per project · daily usage cap by API-equivalent estimate · duplicate sends within 10 minutes return the first task · 5 files per message, 5 MB each · saved chats: 100,000 chars each, 20 per day · 20 Claude-started messages per day.

## Security
- **No public exposure:** outbound-only tunnel. The health/admin UI binds to 127.0.0.1.
- **Keys stay put:** the runtime key lives in a file only you can read, referenced as `file:` in the tunnel profile. The bridge never reads, prints or logs it, and never touches Claude's login.
- **Narrow tools:** queue, read and cancel. Projects and readable folders come from fixed allowlists in `config.json`, which nothing sent through the bridge can change.
- **Claude is sandboxed per run:** `--permission-mode dontAsk`, no Bash/PowerShell/subagents, no MCP servers, reads limited to its workspace and your notes folder, writes only to `workspaces/<project>/artifacts/`, web fetch only on listed domains.
- **Messages can't raise authority:** the appended system prompt (`prompts/bridge_system.md`) tells Claude that relayed messages are peer input, not your approval. Anything destructive, published or paid goes under **Needs owner**, and you do it yourself.
- **File downloads** are HTTPS-only from allowlisted hosts, redirects included, with type and size checks.
- **Audit:** `state/audit.jsonl` records every call, refusal, run start and end.
- **Residual risks:** (1) ChatGPT's tool calls go through OpenAI, so treat bridge content as shared with OpenAI. (2) Claude can read your whole notes folder and quote it back to ChatGPT, so don't point `vault` at private notes you wouldn't share. (3) Web pages and uploaded files can carry prompt injection. Claude treats them as data, and its tools can't act outside the sandbox.

## Known limitations
- ChatGPT acts only when you prompt it. Claude can leave it a message, but ChatGPT reads it the next time you ask it to check the bridge.
- A Claude reply can take 1–5 minutes; ChatGPT may need several `get_response` calls.
- ChatGPT may ask "Allow ChatGPT to use Claude Bridge?" before `send_message`, and its safety check can flag harmless messages. Use **Allow once** after reading the message.
- On ChatGPT's mobile apps, uploaded files may arrive without a download link; use chatgpt.com.
- Folder paths with spaces: on Windows the scripts use the 8.3 short path; on macOS/Linux move the bridge to a path without spaces.

## Tests
`python -m unittest discover -s tests -v` runs the whole bridge end to end in throwaway folders with a fake `claude` (`tests/fake_claude.py`): MCP protocol, worker runs, progress, cancel, attachments and download rules, search, saved chats, the live-session flow, the emergency stop and the macOS/Linux scripts. It touches none of your real settings, data or accounts, and makes no network calls.

## Before you share your own copy
`python tools/scan_leaks.py . --git` checks a folder (and its git history) for user-profile paths, emails, tokens, tunnel IDs, your Claude account's email/IDs, and files that must never be shared (`config.json`, `state/`, transcripts, keys).

## Files
`bridge/common.py` shared state · `bridge/mcp_server.py` MCP server · `bridge/worker.py` Claude runner · `bridge/devlink.py` live-session link · `bridge/ctl.py` owner control (init, doctor, status, stop) · `bridge/import_chatgpt_export.py` ChatGPT export importer · `prompts/bridge_system.md` Claude's bridge rules · `config.example.json` settings template · `LIVE_SESSION.md` instructions for a live session · `*.ps1` / `*.sh` setup, start, stop, autostart · `tests/` end-to-end tests · `tools/scan_leaks.py` pre-share privacy scan.

## License
MIT. See `LICENSE`.
