# ORBIT — Personal AI Desktop Agent (Beta v0.1)

*Think. Understand. Execute.*

ORBIT is a local-first Windows desktop agent. You describe a task; ORBIT plans it, uses controlled tools on your
computer (files, terminal, Python, system info, projects, memory), checks the results, and reports exactly what it did.
Every potentially risky action goes through a permission system enforced by application code.

## Requirements
- Windows 10/11
- Python 3.12+
- An Anthropic API key (default provider, model `claude-opus-5-5`) or an OpenAI API key

## Install
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run
```powershell
.\.venv\Scripts\python.exe main.py
```

## First-time setup
1. **Settings → AI provider**: choose Anthropic or OpenAI, paste your API key, press **Save** (stored in Windows
   Credential Manager, never in files or the database), then **Test connection**.
   Alternatively set `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` in the environment or a `.env` file (see `.env.example`).
2. **Settings → Workspace**: add the folder(s) ORBIT may work in. ORBIT reads freely inside them; everything else
   needs your approval.
3. Optional: **Projects → Add project folder…** and set it active, or just tell ORBIT
   "Remember that `<folder>` is my current project."

## What it can do (implemented)
| Area | Tools |
|---|---|
| Files | `list_directory`, `search_files` (glob + content), `read_file`, `file_info`, `create_directory`, `write_file`, `edit_file` (exact replace, diff preview), `move_path`, `delete_path` (always confirmed, recoverable) |
| Execution | `run_command` (PowerShell/cmd, policy-checked), `run_python` (script or module, e.g. pytest; uses project venv), `create_virtualenv` |
| Projects | `find_projects`, `analyze_project` (languages, frameworks, tests, structure), `set_active_project`, `get_project_context` |
| System | `system_info` (OS, CPU, RAM, disks), `list_processes`, `launch_application` (approval) |
| Browser | `browser_open`, `browser_read_page`, `browser_click`, `browser_type`, `browser_scroll`, `browser_press_key`, `browser_back` — controls ORBIT's own visible Chrome/Edge window (separate persistent profile in the data folder). Like/subscribe/comment/buy-style clicks and typing outside search boxes need approval; password fields are refused. |
| Memory | `remember`, `search_memory`, `forget_memory` (approval) |
| Planning | `update_plan` (structured plan shown in the activity panel) |

UI: streaming Markdown responses with syntax highlighting, copy button, inline tool cards with real output, inline
approval cards (action, resources, command, reason, diff preview; Approve / Allow for this task / Reject), task report
card (files changed, commands with exit codes, issues), live activity panel and plan, CPU/RAM meters, conversation
history, task history with every tool execution, memory and project managers. Keyboard: Enter send, Shift+Enter new
line, Esc stop, Ctrl+N new conversation, Ctrl+, settings.

## Safety model (summary)
- Read-only actions inside the workspace run automatically; edits, execution, installs, network, moves and anything
  outside the workspace require approval; deletion always requires confirmation and moves items to a recovery folder.
- Blocked outright: formatting disks, shutdown, elevation (runas/sudo), registry writes, encoded/obfuscated commands,
  download-and-execute, deleting drive roots or your home folder, protected system and credential locations.
- Tool output is marked as untrusted data for the model. The model cannot grant itself permissions.
- Audit log of every tool execution and approval: `%LOCALAPPDATA%\ORBIT\logs\audit.log`.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the component and permission design.

## Data
Stored in `%LOCALAPPDATA%\ORBIT` (override with `ORBIT_DATA_DIR`), kept out of OneDrive-synced folders:
`orbit.db` (SQLite), `backups/` (DB backups on each start, last 5), `backups/files/` (copies made before edits),
`trash/` (deleted items), `logs/`. **Settings → Data** opens the folder and deletes history or memories.

## Tests
```powershell
.\.venv\Scripts\python.exe -m pytest
```
Covers permissions and command policy, every tool family (in temp directories), the agent loop with a scripted mock
provider (planning, approvals, rejection, denial, step limits, cancellation, parallel reads), persistence across
reopen, and both provider SDK integrations against mocked HTTP streams.

## Known limitations
- Not live-tested against the real Anthropic/OpenAI APIs in development (no key available); request/stream handling is
  verified with the official SDKs against mocked HTTP.
- No internet search, browser automation, voice, or background tasks yet (the voice button is disabled and labeled).
- One task runs at a time. Programs executed by ORBIT cannot receive interactive input.
- Command policy is pattern-based; anything not on the read-only allowlist asks for approval rather than relying on
  the patterns to catch it.
- Long conversations are trimmed by character budget (oldest exchanges first), not by summarization.
- OpenAI support uses Chat Completions without reasoning-item replay.

## Roadmap
Playwright browser tool, web search, summarizing memory compaction, richer diff review (per-hunk accept), mascot
animation sprites, multiple concurrent tasks, plugin tool packages, packaged installer.
