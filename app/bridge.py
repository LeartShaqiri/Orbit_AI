"""Runs the agent engine on a dedicated asyncio thread and relays events to the Qt UI thread."""
from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import Future
from typing import Any

from PySide6.QtCore import QObject, Signal

from agent.engine import AgentEngine
from agent.executor import ApprovalDecision
from agent.state import AgentEvent, EventType

log = logging.getLogger(__name__)


class EngineBridge(QObject):
    event = Signal(object)                # AgentEvent
    connection_result = Signal(bool, str)
    busy_changed = Signal(bool)

    def __init__(self, engine_factory) -> None:
        super().__init__()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="orbit-engine", daemon=True)
        self._thread.start()
        self.engine: AgentEngine = engine_factory(self._relay)
        self._task: asyncio.Task | None = None
        self._busy = False

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _relay(self, ev: AgentEvent) -> None:
        self.event.emit(ev)  # queued across threads by Qt

    @property
    def busy(self) -> bool:
        return self._busy

    def _set_busy(self, value: bool) -> None:
        self._busy = value
        self.busy_changed.emit(value)

    def submit(self, conversation_id: str | None, text: str, attachments: list[str]) -> bool:
        if self._busy:
            return False
        self._set_busy(True)

        async def runner() -> None:
            self._task = asyncio.current_task()
            try:
                await self.engine.run_task(conversation_id, text, attachments)
            except Exception as exc:  # engine already reports; this is a last resort
                log.exception("Engine crashed")
                self.event.emit(AgentEvent(EventType.ERROR, None, {"message": f"Engine error: {exc}"}))
            finally:
                self._task = None
                self._set_busy(False)

        asyncio.run_coroutine_threadsafe(runner(), self._loop)
        return True

    def cancel(self) -> None:
        def _cancel() -> None:
            if self._task is not None and not self._task.done():
                self._task.cancel()
        self._loop.call_soon_threadsafe(_cancel)

    def resolve_approval(self, request_id: str, approved: bool, remember: bool = False) -> None:
        decision = ApprovalDecision(approved=approved, remember_for_task=remember)
        self._loop.call_soon_threadsafe(self.engine.resolve_approval, request_id, decision)

    def test_connection(self) -> None:
        async def probe() -> str:
            return await self.engine.provider().test_connection()

        fut: Future[Any] = asyncio.run_coroutine_threadsafe(probe(), self._loop)

        def done(f: Future) -> None:
            try:
                self.connection_result.emit(True, f.result())
            except Exception as exc:
                self.connection_result.emit(False, getattr(exc, "user_message", None) or str(exc))
        fut.add_done_callback(done)

    def shutdown(self) -> None:
        self.cancel()

        async def close_provider() -> None:
            try:
                await self.engine.aclose()
            except Exception:
                pass
            try:
                provider = self.engine.providers._provider
                if provider is not None:
                    await provider.aclose()
            except Exception:
                pass

        try:
            asyncio.run_coroutine_threadsafe(close_provider(), self._loop).result(timeout=3)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
