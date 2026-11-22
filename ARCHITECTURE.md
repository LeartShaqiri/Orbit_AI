# ORBIT architecture (Beta v0.1)

```
 Qt UI thread                         engine thread (asyncio)
┌───────────────────────┐   signals  ┌──────────────────────────────────────────┐
│ app/ MainWindow        │◄──────────│ AgentEngine (agent/engine.py)             │
│  Sidebar · ChatView    │  events    │   loop: provider turn → ToolExecutor →    │
│  ActivityPanel · Dialogs│──────────►│         observe → repeat (bounded)        │
│ app/bridge.py          │ submit /   │ ToolExecutor: validate → authorize →     │
└───────────────────────┘ cancel /   │   approve (UI) → run w/ timeout → audit   │
                          approve    │ Providers: Anthropic / OpenAI (streaming) │
                                     │ Tools · MemoryManager (SQLite)            │
                                     └──────────────────────────────────────────┘
```

## Components
| Layer | Location | Responsibility |
|---|---|---|
| UI | `app/` | PySide6 window. Never blocks: all agent work runs on the engine thread via `EngineBridge`. Renders only real `AgentEvent`s. |
| Agent engine | `agent/engine.py` | Task lifecycle, step/time limits, cancellation, provider retries, persistence of every turn, final report. |
| Executor | `agent/executor.py` | Pydantic validation of tool args, permission decision, approval round-trip, per-tool timeout, concurrent read-only calls, audit log + DB record. |
| Planner | `agent/planner.py` | `update_plan` tool: model-authored structured plan shown in the activity panel. |
| Context | `agent/context.py` | Static system prompt; per-message `<orbit_context>` (time, workspace, active project, memories); history trimming. |
| Providers | `providers/` | Provider-neutral `ChatMessage`/`ToolCall`. Anthropic replays native content blocks unchanged (thinking blocks) and keeps history append-only; OpenAI uses Chat Completions function calling. |
| Tools | `tools/` | Filesystem, terminal, Python, system, projects, memory. Each declares `Args`, `risk`, `authorize()` and `run()`. |
| Permissions | `services/permissions.py` | Workspace boundaries, protected/sensitive paths, command policy (safe / ask / deny). Enforced in code; the model cannot change it. |
| Storage | `memory/` | SQLite (WAL) with versioned migrations, repositories per table, startup backups. |
| Secrets | `services/secrets.py` | Windows Credential Manager via `keyring`; env fallback; redaction in logs and tool output. |

## Agent loop
1. Persist the user message with app context. 2. Model turn (streamed). 3. No tool calls → final answer.
4. Tool calls → executor: deny / ask / allow per policy; results (marked untrusted) are appended.
5. Repeat until done, `max_steps`, `max_task_seconds` (approval wait excluded), repeated failures, or user cancel.
On cancel/crash any dangling tool call gets an error result so the stored conversation stays valid.

## Permission model
| Action | Default |
|---|---|
| Read/list/search inside workspace | auto |
| Read sensitive files (`.env`, keys) | ask |
| Create new file / folder in workspace | auto |
| Edit or overwrite existing file | ask, with diff preview (optional auto in Settings) |
| Move | ask (grantable per task) |
| Delete | always ask; moved to recovery folder; never workspace/drive root/home |
| Run Python / commands | read-only allowlist auto; everything else ask; dangerous patterns denied |
| Anything outside workspace | ask (grantable per folder per task) |
| Protected locations (Windows, Program Files, credential stores, ORBIT data dir) | deny |

## Storage
Tables: `conversations`, `messages`, `tasks`, `tool_executions`, `projects`, `preferences`, `memories`.
Schema version in `PRAGMA user_version`; migrations in `memory/database.py`.
