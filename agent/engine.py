"""The ORBIT agent loop: understand -> plan -> approve -> execute -> observe -> evaluate -> report.

UI-independent: it communicates only through emitted AgentEvents and the approval API.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Callable

from agent.context import (
    attachment_paths, build_context_block, build_system_prompt, sanitize_user_text, trim_history,
)
from agent.executor import ApprovalDecision, ToolExecutor
from agent.policies import ExecutionLimits
from agent.state import AgentEvent, EventType, TaskState, TaskStatus
from memory.manager import MemoryManager
from providers.base import ChatMessage, LLMProvider, ProviderError, ToolResultItem
from providers.provider_manager import ProviderManager
from services.permissions import WorkspaceGuard, default_protected_paths
from services.settings import SettingsStore
from tools.base import PermissionRequest, ToolContext
from tools.browser import BrowserSession
from tools.registry import ToolRegistry, default_registry

log = logging.getLogger(__name__)

EventSink = Callable[[AgentEvent], None]


class AgentEngine:
    def __init__(
        self,
        settings_store: SettingsStore,
        memory: MemoryManager,
        data_dir: Path,
        emit: EventSink,
        registry: ToolRegistry | None = None,
        provider_factory: Callable[[], LLMProvider] | None = None,
    ) -> None:
        self.settings_store = settings_store
        self.memory = memory
        self.data_dir = data_dir
        self._emit_sink = emit
        self.registry = registry or default_registry()
        self.providers = ProviderManager()
        self._provider_factory = provider_factory
        self.system_prompt = build_system_prompt(self.registry)
        self._approvals: dict[str, asyncio.Future[ApprovalDecision]] = {}
        self.current: TaskState | None = None
        self.browser = BrowserSession(data_dir / "browser-profile")

    async def aclose(self) -> None:
        if self.browser.active:
            await self.browser.close()

    # ------------------------------------------------------------------ API
    def provider(self) -> LLMProvider:
        if self._provider_factory:
            return self._provider_factory()
        return self.providers.get(self.settings_store.get())

    def resolve_approval(self, request_id: str, decision: ApprovalDecision) -> bool:
        fut = self._approvals.get(request_id)
        if fut is None or fut.done():
            return False
        fut.set_result(decision)
        return True

    async def run_task(self, conversation_id: str | None, text: str,
                       attachments: list[str] | None = None) -> TaskState:
        settings = self.settings_store.get()
        limits = ExecutionLimits.from_settings(settings)
        text = text.strip()
        if conversation_id is None or self.memory.conversations.get(conversation_id) is None:
            title = text.splitlines()[0][:60] if text else "New conversation"
            conversation_id = self.memory.conversations.create(title).id
        state = TaskState(conversation_id=conversation_id, request=text)
        attachments = attachment_paths(attachments)
        state.grants.update(f"path:{p}" for p in attachments)
        self.current = state

        try:
            provider = self.provider()
        except ProviderError as exc:
            provider = None
            provider_error = exc
        project = self.memory.active_project()
        self.memory.tasks.create(state.id, conversation_id, project.id if project else None, text,
                                 provider.name if provider else settings.provider,
                                 provider.model if provider else settings.active_model)
        self._emit(EventType.TASK_STARTED, state, {"conversation_id": conversation_id, "request": text})

        history = self.memory.messages.list(conversation_id)
        user_msg = ChatMessage(role="user", content=sanitize_user_text(text), task_id=state.id,
                               context=build_context_block(settings, self.memory, attachments))
        self.memory.messages.add(conversation_id, user_msg)
        self.memory.conversations.touch(conversation_id)
        history.append(user_msg)
        task_start_index = len(history) - 1

        guard = WorkspaceGuard(settings.workspace_roots, default_protected_paths(self.data_dir))
        ctx = ToolContext(settings=settings, guard=guard, memory=self.memory, state=state, data_dir=self.data_dir,
                          emit=lambda t, d: self._emit(EventType(t), state, d), extra={"browser": self.browser})
        executor = ToolExecutor(self.registry, self._make_approver(state), lambda t, d: self._emit(t, state, d), limits)

        final_text, error = "", None
        try:
            if provider is None:
                raise provider_error
            final_text = await self._loop(provider, history, task_start_index, state, ctx, executor, limits, settings)
        except asyncio.CancelledError:
            state.status = TaskStatus.CANCELLED
            self._close_dangling_tool_calls(conversation_id, history, state, "Cancelled by the user.")
            final_text = "Task cancelled."
            self._emit(EventType.STATUS, state, {"state": "idle", "label": "Cancelled"})
        except ProviderError as exc:
            state.status = TaskStatus.FAILED
            error = exc.user_message
            self._emit(EventType.ERROR, state, {"message": exc.user_message, "kind": exc.kind})
        except Exception as exc:  # noqa: BLE001 - surface everything, never hide failures
            log.exception("Agent task failed")
            state.status = TaskStatus.FAILED
            error = f"Unexpected error: {type(exc).__name__}: {exc}"
            self._close_dangling_tool_calls(conversation_id, history, state, "Task aborted by an internal error.")
            self._emit(EventType.ERROR, state, {"message": error, "kind": "internal"})
        finally:
            for fut in self._approvals.values():
                if not fut.done():
                    fut.cancel()
            self._approvals.clear()
            self.current = None

        if state.status is TaskStatus.RUNNING:
            state.status = TaskStatus.COMPLETED
        report = state.report()
        summary = (final_text or error or "").strip()[:600]
        self.memory.tasks.finish(state.id, status=state.status.value, summary=summary, report=report, steps=state.steps,
                                 input_tokens=state.input_tokens, output_tokens=state.output_tokens, error=error)
        self._emit(EventType.TASK_FINISHED, state, {"report": report, "error": error, "conversation_id": conversation_id})
        return state

    # ------------------------------------------------------------------ loop
    async def _loop(self, provider: LLMProvider, history: list[ChatMessage], task_start: int, state: TaskState,
                    ctx: ToolContext, executor: ToolExecutor, limits: ExecutionLimits, settings) -> str:
        specs = self.registry.specs()
        consecutive_failures = 0
        last_text = ""
        while True:
            if state.steps >= limits.max_steps:
                state.status = TaskStatus.LIMIT_REACHED
                return self._limit_message(history, state, f"the step limit ({limits.max_steps} model turns)")
            used = state.input_tokens + state.output_tokens
            if used >= limits.max_task_tokens:
                state.status = TaskStatus.LIMIT_REACHED
                return self._limit_message(history, state, f"the token budget ({used:,} of "
                                                           f"{limits.max_task_tokens:,} tokens used)")
            if state.active_seconds() > limits.max_task_seconds:
                state.status = TaskStatus.LIMIT_REACHED
                return self._limit_message(history, state, f"the time limit ({int(limits.max_task_seconds)}s)")
            state.steps += 1
            self._emit(EventType.STATUS, state, {
                "state": "thinking",
                "label": "Analyzing your request" if state.steps == 1 else "Evaluating results",
            })

            budget = settings.history_char_budget
            if settings.is_local_endpoint:
                budget = min(budget, 36_000)  # local models run with a ~16k-token window
            view, strip_before = trim_history(history, budget, task_start)
            response = await self._call_provider(provider, view, specs, strip_before, state, limits)
            state.input_tokens += response.usage.input_tokens
            state.output_tokens += response.usage.output_tokens

            runnable = response.stop_reason not in ("max_tokens", "refusal")
            assistant = ChatMessage(role="assistant", content=response.text, task_id=state.id,
                                    tool_calls=response.tool_calls if runnable else [], raw=response.raw)
            if not runnable and response.tool_calls and assistant.raw:
                assistant.raw = None  # don't replay a truncated/refused tool_use without results
            history.append(assistant)
            self.memory.messages.add(state.conversation_id, assistant)
            if response.text:
                last_text = response.text
                self._emit(EventType.ASSISTANT_TEXT, state, {"text": response.text})

            if response.stop_reason == "refusal":
                msg = response.text or "The model declined this request."
                return msg
            if response.stop_reason == "max_tokens" and response.tool_calls:
                state.failures.append("Model output was cut off (max tokens) while preparing a tool call.")
                return (last_text + "\n\n" if last_text else "") + \
                    "_My response was cut off before I could finish the action. Try asking for a smaller step._"
            if not response.tool_calls:
                return last_text

            self._emit(EventType.STATUS, state, {"state": "working", "label": "Executing tools"})
            results = await executor.execute(response.tool_calls, ctx)
            tool_msg = ChatMessage(role="tool", tool_results=results, task_id=state.id)
            history.append(tool_msg)
            self.memory.messages.add(state.conversation_id, tool_msg)

            if all(r.is_error for r in results):
                consecutive_failures += 1
            else:
                consecutive_failures = 0
            if consecutive_failures >= limits.max_consecutive_failures:
                state.status = TaskStatus.FAILED
                return self._limit_message(history, state, f"{consecutive_failures} consecutive failed tool rounds")

    async def _call_provider(self, provider, view, specs, strip_before, state, limits):
        attempt = 0
        while True:
            try:
                return await provider.complete(
                    self.system_prompt, view, specs,
                    on_text=lambda d: self._emit(EventType.TEXT_DELTA, state, {"text": d}),
                    strip_reasoning_before=strip_before,
                )
            except ProviderError as exc:
                if exc.retryable and attempt < limits.max_provider_retries:
                    attempt += 1
                    self._emit(EventType.STATUS, state, {"state": "thinking",
                                                         "label": f"Retrying AI request ({attempt})"})
                    await asyncio.sleep(2 * attempt)
                    continue
                raise

    def _limit_message(self, history: list[ChatMessage], state: TaskState, why: str) -> str:
        done = state.report()
        text = (f"I stopped because I reached {why}. "
                f"So far I used {done['tools_used']} tool call(s)"
                + (f" and changed {len(done['files_changed'])} file(s)" if done["files_changed"] else "")
                + ". Tell me if you want me to continue.")
        msg = ChatMessage(role="assistant", content=text, task_id=state.id)
        history.append(msg)
        self.memory.messages.add(state.conversation_id, msg)
        self._emit(EventType.ASSISTANT_TEXT, state, {"text": text})
        return text

    def _close_dangling_tool_calls(self, conversation_id: str, history: list[ChatMessage], state: TaskState,
                                   reason: str) -> None:
        """Keep the persisted conversation valid: every tool call needs a result."""
        if history and history[-1].role == "assistant" and history[-1].tool_calls:
            msg = ChatMessage(role="tool", task_id=state.id, tool_results=[
                ToolResultItem(call_id=c.id, name=c.name, content=reason, is_error=True)
                for c in history[-1].tool_calls])
            history.append(msg)
            try:
                self.memory.messages.add(conversation_id, msg)
            except Exception:
                log.exception("Could not persist cancellation results")

    # ------------------------------------------------------------- approvals
    def _make_approver(self, state: TaskState):
        async def approver(request: PermissionRequest, call_id: str) -> ApprovalDecision:
            request_id = uuid.uuid4().hex[:10]
            fut: asyncio.Future[ApprovalDecision] = asyncio.get_running_loop().create_future()
            self._approvals[request_id] = fut
            self._emit(EventType.STATUS, state, {"state": "waiting_approval", "label": "Waiting for your approval"})
            self._emit(EventType.APPROVAL_REQUIRED, state, {"request_id": request_id, "call_id": call_id,
                                                            "request": request.model_dump(mode="json")})
            try:
                decision = await fut
            finally:
                self._approvals.pop(request_id, None)
            self._emit(EventType.APPROVAL_RESOLVED, state, {"request_id": request_id, "approved": decision.approved})
            self._emit(EventType.STATUS, state, {"state": "working", "label": "Executing tools"})
            return decision
        return approver

    def _emit(self, etype: EventType, state: TaskState | None, data: dict) -> None:
        try:
            self._emit_sink(AgentEvent(etype, state.id if state else None, data))
        except Exception:
            log.exception("Event sink failed")
