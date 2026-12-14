"""Instant commands (open apps, sites, folders, searches, time) that need no model, plus the Start menu app index."""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

log = logging.getLogger(__name__)

ALIASES = {
    "vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
    "visual studio": "visual studio 2022", "chrome": "google chrome", "calc": "calculator",
}
SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com", "github": "https://github.com",
    "gmail": "https://mail.google.com", "browser": "https://www.google.com",
}
FOLDERS = {"desktop": "Desktop", "downloads": "Downloads", "documents": "Documents", "pictures": "Pictures",
           "music": "Music", "videos": "Videos"}

_apps: dict[str, tuple[str, str]] = {}
_lock = threading.Lock()


def _norm(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+#]+", " ", name.lower()).split())


def load_apps() -> dict[str, tuple[str, str]]:
    with _lock:
        if _apps or sys.platform != "win32":
            return _apps
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                capture_output=True, encoding="utf-8", timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
            ).stdout
            for item in json.loads(out):
                if "uninstall" not in item["Name"].lower():
                    _apps[_norm(item["Name"])] = (item["Name"], item["AppID"])
        except Exception as exc:
            log.warning("Could not list installed apps: %s", exc)
        return _apps


def warm_apps() -> None:
    threading.Thread(target=load_apps, daemon=True).start()


def find_app(query: str, fuzzy: bool = True) -> tuple[str, str] | None:
    apps = load_apps()
    q = _norm(query)
    if not q:
        return None
    alias = ALIASES.get(q)
    if alias in apps:
        return apps[alias]
    q = alias if alias and not apps.get(q) else q
    if q in apps:
        return apps[q]
    starts = [n for n in apps if n.startswith(q + " ")]
    if starts:
        return apps[min(starts, key=len)]
    if not fuzzy:
        return None
    words = set(q.split())
    contains = [n for n in apps if words <= set(n.split())]
    if contains:
        return apps[min(contains, key=len)]
    close = difflib.get_close_matches(q, apps, n=1, cutoff=0.8)
    return apps[close[0]] if close else None


def launch_app(app_id: str) -> None:
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])


LEAD = r"^(?:(?:hey|hay)\s+orbit\s+)?(?:(?:please|can you|could you|would you|will you|i need you to|go ahead and)\s+)*"


MUTE = re.compile(
    r"(go (on )?mute|go on you|mute|go silent|go quiet|be quiet|shut up|stop listening|"
    r"(turn|switch) (yourself )?(off|of)|((turn|switch) off )?(the |your )?(mic|microphone|listening)( off)?|"
    r"mute (the |your )?(mic|microphone))")


SLEEP = re.compile(
    r"((get|move|stay) out of (the|my) way|get out of here|go (to|in) (the|a|your) corner|go to sleep|sleep|"
    r"take a (nap|break|rest)|stop moving( around)?|(stay|sit) still)")
WAKE_UP = re.compile(r"(wake up|come back|you can come back( now)?|i need you( back)?|start moving( again)?)")


def _bare(text: str) -> str:
    """The request without the wake word and politeness."""
    t = " ".join(re.sub(r"[^a-z' ]+", " ", text.lower()).split())
    t = re.sub(r"^(hey orbit )?((please|can you|could you|just|okay|ok|now) )*", "", t)
    return re.sub(r"( (please|for now|now|yourself|for me|for (a|one) (second|sec|minute|moment|bit|while)))+$", "", t)


def is_sleep(text: str) -> bool:
    return bool(SLEEP.fullmatch(_bare(text)))


def is_wake_up(text: str) -> bool:
    return bool(WAKE_UP.fullmatch(_bare(text)))


def is_mute(text: str) -> bool:
    """True when the whole request is a way of saying "stop listening"."""
    t = _bare(text)
    return t not in ("mic", "microphone", "listening") and bool(MUTE.fullmatch(t))


def quick_command(text: str) -> str | None:
    """Carry out a simple, unambiguous command. Returns the spoken reply, or None to hand off to the model."""
    t = re.sub(r"[?!,]+", " ", text.strip().lower()).rstrip(". ")
    t = re.sub(LEAD, "", " ".join(t.split()))
    t = re.sub(r"(\s+(?:for me|please|now))+$", "", t)

    if re.fullmatch(r"(what(?:'s| is)? the time|what time is it|tell me the time)", t):
        return f"It's {datetime.now():%I:%M %p}.".replace(" 0", " ")
    if re.fullmatch(r"(what(?:'s| is)? the date|what(?:'s| is)? today(?:'s date)?|what day is it)", t):
        return f"Today is {datetime.now():%A, %B %d}."

    m = re.fullmatch(r"(?:search (?:on )?youtube for|play) (.+?)(?: on youtube)?", t)
    if m and ("youtube" in t):
        webbrowser.open(f"https://www.youtube.com/results?search_query={quote_plus(m[1])}")
        return f"Searching YouTube for {m[1]}."
    m = re.fullmatch(r"(?:search google for|google|search the web for|search online for) (.+)", t)
    if m:
        webbrowser.open(f"https://www.google.com/search?q={quote_plus(m[1])}")
        return f"Searching for {m[1]}."

    m = re.fullmatch(r"(?:open|launch|start|run|pull up|bring up)(?: up)? (?:(?:the|my|a|a new) )?"
                     r"(.+?)(?: app| application| folder| website)?", t)
    if not m or re.search(r"\b(and|then)\b", m[1]):
        return None
    target = m[1]
    if target in FOLDERS:
        for base in (Path.home() / "OneDrive", Path.home()):
            folder = base / FOLDERS[target]
            if folder.is_dir():
                os.startfile(str(folder))  # type: ignore[attr-defined]
                return f"Opening your {target} folder."
    if target in SITES:
        webbrowser.open(SITES[target])
        return f"Opening {target}."
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.(com|org|net|io|dev|ai)", target):
        webbrowser.open(f"https://{target}")
        return f"Opening {target}."
    app = find_app(target)
    if app:
        launch_app(app[1])
        return f"Opening {app[0]}."
    return None
