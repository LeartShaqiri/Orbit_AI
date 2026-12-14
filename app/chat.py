"""Fast path for plain conversation with a local Ollama model: short prompt, no tools, streamed."""
from __future__ import annotations

import json
import logging
import re
import threading
import urllib.request

from PySide6.QtCore import QObject, Signal

from app.persona import CHAT_STYLE as SYSTEM

log = logging.getLogger(__name__)

TASK_WORDS = re.compile(
    r"\b(open|close|launch|start|run|execute|create|make|write|edit|delete|remove|find|search|list|read|install|"
    r"move|rename|copy|save|file|files|folder|project|script|browser|website|click|download|remember|play)\b", re.I)


def is_task(text: str) -> bool:
    return bool(TASK_WORDS.search(text))


class QuickChat(QObject):
    delta = Signal(str)
    done = Signal(str, str)        # full reply, error
    _piece = Signal(int, str)
    _end = Signal(int, str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.busy = False
        self._history: list[dict] = []
        self._gen = 0
        self._question = self._partial = ""
        self._piece.connect(self._on_piece)
        self._end.connect(self._on_end)

    def cancel(self) -> None:
        """Drop the reply in progress, but remember it so "that's wrong" has something to refer to."""
        if not self.busy:
            return
        self._gen += 1
        self.busy = False
        self._remember(self._question, self._partial + " (interrupted by the user)")

    def _remember(self, question: str, reply: str) -> None:
        self._history += [{"role": "user", "content": question}, {"role": "assistant", "content": reply}]
        del self._history[:-6]

    def _on_piece(self, gen: int, piece: str) -> None:
        if gen == self._gen:
            self._partial += piece
            self.delta.emit(piece)

    def _on_end(self, gen: int, reply: str, error: str) -> None:
        if gen != self._gen:
            return
        self.busy = False
        if not error:
            self._remember(self._question, reply)
        self.done.emit(reply, error)

    @staticmethod
    def _request(base_url: str, path: str, body: dict):
        root = base_url.rstrip("/").removesuffix("/v1")
        req = urllib.request.Request(root + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=300)

    def warm(self, base_url: str, model: str) -> None:
        def run() -> None:
            try:
                self._request(base_url, "/api/generate", {"model": model, "keep_alive": "30m"}).read()
            except Exception as exc:
                log.info("Model warm-up skipped: %s", exc)
        threading.Thread(target=run, daemon=True).start()

    def ask(self, base_url: str, model: str, text: str) -> None:
        self.busy = True
        self._gen += 1
        gen, self._question, self._partial = self._gen, text, ""
        messages = [{"role": "system", "content": SYSTEM}, *self._history[-6:], {"role": "user", "content": text}]

        def run() -> None:
            reply, error = "", ""
            try:
                body = {"model": model, "messages": messages, "keep_alive": "30m",
                        "options": {"num_predict": 120, "temperature": 0.8}}
                with self._request(base_url, "/api/chat", body) as response:
                    for line in response:
                        if gen != self._gen:      # interrupted: closing the connection stops Ollama
                            return
                        piece = json.loads(line).get("message", {}).get("content", "")
                        if piece:
                            reply += piece
                            self._piece.emit(gen, piece)
            except Exception as exc:
                log.warning("Quick chat failed: %s", exc)
                error = "I couldn't reach the local model. Is Ollama running?"
            self._end.emit(gen, reply, error)

        threading.Thread(target=run, daemon=True).start()
