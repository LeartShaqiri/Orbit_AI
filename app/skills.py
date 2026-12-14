"""Everyday skills handled instantly, without the model: timers, sound, windows, PC, notes, files, weather."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import random
import re
import subprocess
import time
import urllib.request
from ctypes import wintypes
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import psutil

from app import persona
from app.apps import ALIASES, quick_command

log = logging.getLogger(__name__)

HELP = ("I can handle timers and reminders, volume and media, windows, your PC's status and power, notes and "
        "to-dos, screenshots, files, weather, briefings and dictation. Just ask.")

LEAD = re.compile(r"^(?:(?:(?:hey|hay|okay|ok|so|um|uh|well|now|just|please|also|and|orbit|kindly) |"
                  r"(?:can|could|would|will) you (?:please |just )?|i (?:want|need|would like) you to |"
                  r"go ahead and |i asked you (?:to )?|let'?s ))+")
TRAIL = re.compile(r"(?: (?:please|for me|right now|now|thanks|thank you|sir|orbit|real quick|quickly))+$")

NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
        "ninety": 90}


def normalize(text: str) -> str:
    """Lower-case, punctuation-free request with politeness and filler removed."""
    t = text.lower().replace("’", "'")
    t = re.sub(r"\b([ap])\.m\.?", r"\1m", t)
    t = re.sub(r"[^a-z0-9'%:.+#-]+", " ", t)
    t = re.sub(r"(?<![a-z0-9])[.:-]+|[.:-]+(?![a-z0-9])", " ", t)
    t = " ".join(t.split())
    if re.fullmatch(r"(thank you|thanks)( (so|very) much)?( orbit)?|(hey|hi|hello|yo)( there)?( orbit)?", t):
        return t.removesuffix(" orbit")
    return TRAIL.sub("", LEAD.sub("", t)) or t


def digits(t: str) -> str:
    """'twenty five minutes' -> '25 minutes'."""
    t = re.sub(r"\b(%s)[ -](one|two|three|four|five|six|seven|eight|nine)\b" % "|".join(TENS),
               lambda m: str(TENS[m[1]] + NUMBER_WORDS[m[2]]), t)
    t = re.sub(r"\b(%s)\b" % "|".join(TENS), lambda m: str(TENS[m[1]]), t)
    t = re.sub(r"\bone(?= (second|sec|minute|min|hour|hr)\b)", "1", t)
    return re.sub(r"\b(%s)\b" % "|".join(w for w in NUMBER_WORDS if w != "one"),
                  lambda m: str(NUMBER_WORDS[m[1]]), t)


UNIT = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600}
DURATION = re.compile(r"\b(half an?|an?|\d+(?:\.\d+)?)[ -]?(second|sec|minute|min|hour|hr)s?\b( and a half)?")


def parse_duration(t: str) -> int:
    total = 0.0
    for amount, unit, half in DURATION.findall(digits(t)):
        n = 0.5 if amount.startswith("half") else 1.0 if amount in ("a", "an") else float(amount)
        total += (n + (0.5 if half else 0)) * UNIT[unit]
    return int(total)


def parse_clock(t: str, now: datetime | None = None) -> datetime | None:
    now = now or datetime.now()
    m = re.search(r"\b(?:at|for) (\d{1,2})(?:[:. ](\d{2}))? ?(am|pm)?\b(?! ?(?:second|sec|minute|min|hour|hr))",
                  digits(t))
    if not m:
        return None
    hour, minute, half = int(m[1]), int(m[2] or 0), m[3]
    if hour > 23 or minute > 59:
        return None
    if half:
        hour = hour % 12 + (12 if half == "pm" else 0)
    when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if "tomorrow" in t:
        return when + timedelta(days=1)
    step = timedelta(hours=12 if not half and hour <= 12 else 24)
    while when <= now:
        when += step
    return when


def spoken_span(seconds: int) -> str:
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    parts = [f"{n} {word}{'s' if n != 1 else ''}" for n, word in ((h, "hour"), (m, "minute"), (s, "second")) if n]
    return " and ".join(parts) or "0 seconds"


class Store:
    """Small JSON file holding reminders, notes and to-dos."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = {"reminders": [], "notes": [], "todos": []}
        try:
            self.data.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        tmp.replace(self.path)


# ----------------------------------------------------------------- Windows helpers
def press(*keys: int, times: int = 1) -> None:
    """Press a key combination."""
    user = ctypes.windll.user32
    for _ in range(times):
        for k in keys:
            user.keybd_event(k, 0, 0, 0)
        for k in reversed(keys):
            user.keybd_event(k, 0, 2, 0)


class _KeyInput(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("key", _KeyInput), ("pad", ctypes.c_byte * 32)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Union)]


def type_text(text: str) -> None:
    """Type into whatever window has the keyboard."""
    raw = text.encode("utf-16-le")
    for i in range(0, len(raw), 2):
        unit = int.from_bytes(raw[i:i + 2], "little")
        for flags in (4, 6):              # unicode down, unicode up
            item = _Input(type=1)
            item.u.key = _KeyInput(0, unit, flags, 0, 0)
            ctypes.windll.user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(item))


def open_windows() -> list[tuple[int, str]]:
    user, found = ctypes.windll.user32, []

    def visit(hwnd, _param) -> bool:
        length = user.GetWindowTextLengthW(hwnd)
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if length and user.IsWindowVisible(hwnd) and pid.value != os.getpid():
            buf = ctypes.create_unicode_buffer(length + 1)
            user.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value != "Program Manager" and not user.GetWindowLongW(hwnd, -20) & 0x80:
                found.append((hwnd, buf.value))
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(visit)
    user.EnumWindows(callback, 0)
    return found


def find_window(name: str) -> tuple[int, str] | None:
    if name in ("", "this", "that", "it", "window", "this window", "the window", "current window"):
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        return next(((h, t) for h, t in open_windows() if h == hwnd), None)
    name = re.sub(r"^(the|my) | (window|app)$", "", name)
    name = ALIASES.get(name, name)
    name = "visual studio" if name == "visual studio 2022" else name
    hits = [(h, t) for h, t in open_windows() if name in t.lower()]
    return hits[0] if hits else None


def focus(hwnd: int) -> None:
    user = ctypes.windll.user32
    if user.IsIconic(hwnd):
        user.ShowWindow(hwnd, 9)
    press(0x12)                            # Alt lets a background app take the foreground
    user.SetForegroundWindow(hwnd)


def _quiet(*command: str) -> str:
    return subprocess.run(list(command), capture_output=True, text=True, timeout=20,
                          creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()


def search_files(query: str, limit: int = 5, seconds: float = 6.0) -> list[Path]:
    words = query.lower().split()
    deadline, hits = time.monotonic() + seconds, []
    skip = {".git", ".venv", "venv", "node_modules", "__pycache__", "appdata", "site-packages"}
    for base in (Path.home() / "OneDrive", Path.home() / "Desktop", Path.home() / "Documents",
                 Path.home() / "Downloads"):
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d.lower() not in skip and not d.startswith(".")]
            hits += [Path(root) / f for f in files if all(w in f.lower() for w in words)]
            if len(hits) >= 40 or time.monotonic() > deadline:
                break
    unique = list(dict.fromkeys(hits))
    return sorted(unique, key=lambda p: (len(p.stem) - len(query), str(p)))[:limit]


SAFE_TO_OPEN = {".txt", ".md", ".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".png", ".jpg", ".jpeg", ".gif", ".mp3",
                ".mp4", ".json", ".log", ".zip"}


def weather(city: str = "") -> str:
    try:
        url = f"https://wttr.in/{quote(city)}?format=j1"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "orbit"}), timeout=12) as r:
            data = json.load(r)
        now, today = data["current_condition"][0], data["weather"][0]
        place = city.title() or data["nearest_area"][0]["areaName"][0]["value"]
        rain = max(int(h.get("chanceofrain", 0)) for h in today["hourly"])
        return (f"In {place} it's {now['temp_C']} degrees and {now['weatherDesc'][0]['value'].strip().lower()}. "
                f"High of {today['maxtempC']}, low of {today['mintempC']}, {rain} percent chance of rain.")
    except Exception as exc:
        log.info("Weather failed: %s", exc)
        return "I couldn't reach the weather service. The sky remains a mystery, sir."


def battery_line() -> str:
    b = psutil.sensors_battery()
    if b is None:
        return "No battery here; we're running on wall power."
    return f"Battery at {round(b.percent)} percent, {'and charging' if b.power_plugged else 'on battery'}."


# ----------------------------------------------------------------- router
class Skills:
    """`handle` returns a reply, a callable producing one (slow work, run off the UI thread), or None."""

    def __init__(self, data_dir: Path, move=None, screenshot=None) -> None:
        self.store = Store(Path(data_dir) / "assistant.json")
        self.move, self.screenshot = move, screenshot
        self.dictating = False
        self._confirm: tuple[str, float] | None = None

    @property
    def confirming(self) -> bool:
        return self._confirm is not None

    def due(self, now: float | None = None) -> list[str]:
        now = now or time.time()
        ready = [r for r in self.store.data["reminders"] if r["due"] <= now]
        if ready:
            self.store.data["reminders"] = [r for r in self.store.data["reminders"] if r["due"] > now]
            self.store.save()
        out = []
        for r in ready:
            if r["kind"] == "timer":
                out.append(f"Sir, your timer for {r['text']} is up.")
            elif r["kind"] == "alarm":
                out.append("Sir, your alarm. Rise and shine, or at least rise.")
            else:
                out.append(f"A reminder, sir: {r['text']}.")
        return out

    def handle(self, raw: str):
        t = normalize(raw)
        if not t:
            return None
        for skill in (self._confirmation, self._small_talk, self._time, self._reminders, self._lists,
                      self._sound, self._movement, self._windows, self._pc, self._files, self._info, self._typing):
            result = skill(t, raw)
            if result is not None:
                return result
        reply = quick_command(t)
        if reply and reply.startswith(("Opening", "Searching")):
            reply = persona.opener() + reply
        return reply

    # ----- conversation
    def _confirmation(self, t: str, raw: str):
        if not self._confirm:
            return None
        action, until = self._confirm
        self._confirm = None
        if time.monotonic() > until:
            return None
        if re.fullmatch(r"(yes|yeah|yep|confirm|confirmed|do it|go ahead|sure|affirmative)( do it)?", t):
            return self._carry_out(action)
        if re.fullmatch(r"(no|nope|cancel|don't|never mind|stop)( thanks)?", t):
            return "Standing down, sir."
        return None

    def _ask_first(self, action: str, question: str) -> str:
        self._confirm = (action, time.monotonic() + 30)
        return question

    def _carry_out(self, action: str) -> str:
        if action == "clear todos":
            self.store.data["todos"] = []
            self.store.save()
            return "List cleared. A fresh start."
        _quiet("shutdown", "/r" if action == "restart" else "/s", "/t", "20")
        verb = "Restarting" if action == "restart" else "Shutting down"
        return f"{verb} in 20 seconds. Say cancel shutdown to stop me."

    def _small_talk(self, t: str, raw: str):
        for pattern, lines in persona.SMALL_TALK.items():
            if re.fullmatch(pattern, t):
                return random.choice(lines)
        if re.fullmatch(r"(what can you do|help|what are your (skills|abilities)|what do you do)", t):
            return HELP
        return None

    def _time(self, t: str, raw: str):
        if re.fullmatch(r"(what(?:'s| is)? (the )?(current )?time( is it)?|what time is it|tell me (what )?(the )?time"
                        r"( is( it)?)?|(the )?time|do you (know|have|got) the time)", t):
            return f"It's {datetime.now():%I:%M %p}, sir.".replace(" 0", " ")
        if re.fullmatch(r"((what(?:'s| is)?|tell me) (the |today'?s )?date( today| is it)?|"
                        r"what (day|date) is (it|today)( today)?|what(?:'s| is) today)", t):
            return f"Today is {datetime.now():%A, %B %d}."
        return None

    # ----- timers, alarms, reminders
    def _add(self, kind: str, due: float, text: str) -> None:
        self.store.data["reminders"].append({"kind": kind, "due": due, "text": text})
        self.store.save()

    def _reminders(self, t: str, raw: str):
        items = self.store.data["reminders"]
        d = digits(t)
        if re.match(r"(cancel|stop|delete|clear|remove)\b.*\b(timers?|alarms?|reminders?)\b", d):
            kinds = [k for k in ("timer", "alarm", "reminder") if k in d]
            left = [r for r in items if r["kind"] not in kinds]
            self.store.data["reminders"] = left
            self.store.save()
            return "Cancelled." if len(left) < len(items) else "There was nothing to cancel."
        if re.search(r"how (much time|long) (is )?(left|remaining)|"
                     r"^(what|list|show|read|do i have)\b.*\b(timers?|alarms?|reminders)\b", d):
            if not items:
                return "Nothing is ticking at the moment, sir."
            lines = [f"{r['kind']}{'' if r['kind'] != 'reminder' else ' to ' + r['text']} in "
                     f"{spoken_span(max(0, r['due'] - time.time()))}" for r in sorted(items, key=lambda r: r["due"])]
            return "You have: " + "; ".join(lines[:4]) + "."
        if re.search(r"\btimer\b", d) and re.search(r"^(set|start|put|make|give|create)\b|\btimer for\b|timer$", d):
            seconds = parse_duration(d)
            if not seconds:
                return "For how long, sir? Say, set a timer for five minutes."
            self._add("timer", time.time() + seconds, spoken_span(seconds))
            return f"Timer set for {spoken_span(seconds)}."
        if re.match(r"(set|wake me|create|make)\b", d) and re.search(r"\b(alarm|wake me)\b", d):
            when = parse_clock(d)
            if not when:
                return "What time, sir? Say, set an alarm for 7 30 am."
            self._add("alarm", when.timestamp(), "alarm")
            return f"Alarm set for {when:%I:%M %p}.".replace(" 0", " ")
        if d.startswith("remind me"):
            when, seconds = parse_clock(d), parse_duration(d)
            what = d.removeprefix("remind me")
            what = re.sub(r"\b(in|after) (half an?|an?|\d+(\.\d+)?)[ -]?(seconds?|secs?|minutes?|mins?|hours?|hrs?)"
                          r"( and a half)?( and \d+ (seconds?|minutes?))?", "", what)
            what = re.sub(r"\bat \d{1,2}([:. ]\d{2})? ?(am|pm)?|\btomorrow\b|\btoday\b", "", what)
            what = re.sub(r"^\s*(to|about|that)\b", "", " ".join(what.split())).strip() or "the thing you mentioned"
            if seconds:
                self._add("reminder", time.time() + seconds, what)
                return f"I'll remind you in {spoken_span(seconds)}: {what}."
            if when:
                self._add("reminder", when.timestamp(), what)
                return f"Noted. I'll remind you at {when:%I:%M %p}: {what}.".replace(" 0", " ")
            return "When, sir? For example, in twenty minutes, or at 5 pm."
        return None

    # ----- notes and to-dos
    def _lists(self, t: str, raw: str):
        data, listname = self.store.data, r"(?:my |the )?(?:to[ -]?do|todo|task)(?: list)?"
        m = re.fullmatch(rf"(?:add|put) (.+?) (?:to|on|in) {listname}", t)
        if m:
            data["todos"].append(m[1])
            self.store.save()
            return f"Added. That's {len(data['todos'])} on the list."
        m = (re.fullmatch(rf"(?:remove|delete|complete|finish|check off|cross off) (.+?) (?:from|on|off) {listname}", t)
             or re.fullmatch(r"mark (.+?) (?:as )?(?:done|complete|finished)", t))
        if m:
            match = next((x for x in data["todos"] if m[1] in x), None)
            if not match:
                return f"I don't see {m[1]} on your list."
            data["todos"].remove(match)
            self.store.save()
            return f"Done. {match} is off the list."
        if re.fullmatch(rf"(?:clear|empty|wipe) {listname}", t):
            return self._ask_first("clear todos", "Clear the whole to-do list? Say yes to confirm.")
        if re.fullmatch(rf"(?:(?:what(?:'s| is)? (?:on )?|read |show |list |tell me )(?:me )?){listname}|"
                        r"what do i (?:have|need) to do(?: today)?", t):
            return ("Your list: " + "; ".join(data["todos"]) + ".") if data["todos"] else "Your list is empty. Enviable."
        m = re.fullmatch(r"(?:(?:take|make|write|add|save) (?:a )?note(?: that| saying)?|note(?: down)?(?: that)?) (.+)", t)
        if m:
            data["notes"].append({"text": m[1], "at": f"{datetime.now():%Y-%m-%d %H:%M}"})
            self.store.save()
            return "Noted, sir."
        if re.fullmatch(r"(?:read|show|list|what(?:'s| are| is)?) (?:me )?(?:my |the )?(?:last )?notes?", t):
            if not data["notes"]:
                return "No notes yet."
            return "Your latest notes: " + "; ".join(n["text"] for n in data["notes"][-3:]) + "."
        return None

    # ----- sound, media, brightness
    def _sound(self, t: str, raw: str):
        d = digits(t)
        m = (re.search(r"\b(?P<what>volume|brightness)\b\D*?(?P<level>\d{1,3}) ?(%|percent)?$", d)
             or re.search(r"\b(?P<level>\d{1,3}) ?(%|percent) (?P<what>volume|brightness)\b", d))
        if m:
            level = min(100, int(m["level"]))
            if m["what"] == "brightness":
                return lambda: self._brightness(level)
            press(0xAE, times=50)
            press(0xAF, times=level // 2)
            return f"Volume at {level} percent."
        if re.fullmatch(r"(turn |crank )?(it |the )?(volume |sound )?(up|louder)( the volume| the sound| a bit| a little)*|"
                        r"(increase|raise) (the )?(volume|sound)|louder|volume up", d):
            press(0xAF, times=5)
            return "A touch louder."
        if re.fullmatch(r"(turn )?(it |the )?(volume |sound )?(down|quieter)( the volume| the sound| a bit| a little)*|"
                        r"(decrease|lower|reduce) (the )?(volume|sound)|quieter|volume down", d):
            press(0xAE, times=5)
            return "Turning it down."
        if re.fullmatch(r"(un)?mute (the |my )?(volume|sound|speakers?|computer|pc|audio)", d):
            press(0xAD)
            return "Toggled the sound."
        if re.search(r"brightness|screen", d) and re.search(r"\b(brighter|dimmer|dim|brightness (up|down))\b", d):
            step = 20 if re.search(r"brighter|\bup\b", d) else -20
            return lambda: self._brightness(None, step)
        if re.fullmatch(r"(pause|resume|play|unpause|stop)( the| my)?( music| song| video| track| media| it)?", d):
            press(0xB3)
            return "Done."
        if re.fullmatch(r"(next|skip)( the| this)?( song| track| video)?|play the next( song| track)?", d):
            press(0xB0)
            return "Skipping. I didn't care for it either."
        if re.fullmatch(r"(previous|last)( song| track)|go back a (song|track)|play the previous( song| track)?", d):
            press(0xB1)
            return "Going back one."
        return None

    def _brightness(self, level: int | None, change: int = 0) -> str:
        ps = ("powershell", "-NoProfile", "-Command")
        try:
            if level is None:
                current = _quiet(*ps, "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness)"
                                      ".CurrentBrightness")
                level = max(0, min(100, int(current.split()[0]) + change))
            _quiet(*ps, "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
                        f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1;Brightness={level}}}")
            return f"Brightness at {level} percent."
        except Exception:
            return "This display won't let me change its brightness, sir."

    # ----- moving the pet
    def _movement(self, t: str, raw: str):
        if not self.move:
            return None
        if re.fullmatch(r"(come (here|over here|to me)|get over here)", t):
            return self.move("cursor")
        if re.fullmatch(r"follow (me|my (cursor|mouse))", t):
            return self.move("follow")
        if re.fullmatch(r"stop following( me| my (cursor|mouse))?", t):
            return self.move("unfollow")
        if re.fullmatch(r"(move|go) (away|somewhere else|aside|over)", t):
            return self.move("away")
        m = re.fullmatch(r"(?:move|go|fly|float|get)(?: over| up| down| back)? (?:(?:to|in|into) )?(?:the )?"
                         r"(top|bottom|middle|center|centre|left|right|up|down)(?: (left|right))?"
                         r"(?: (?:side|corner|part))?(?: of (?:the |my )?(?:screen|desktop))?(?: thing)?", t)
        return self.move(" ".join(filter(None, (m[1], m[2])))) if m else None

    # ----- windows
    def _windows(self, t: str, raw: str):
        if re.fullmatch(r"(show (me )?(the |my )?desktop|minimi[sz]e (everything|all( (the )?windows)?))", t):
            press(0x5B, 0x44)
            return "Clearing the decks."
        m = (re.fullmatch(r"(?:snap|put|move|dock) (.*?) ?(?:to|on) the (left|right)(?: side| half)?"
                          r"(?: of the screen)?", t) or re.fullmatch(r"snap (.*?) ?(left|right)", t))
        if m and m[1] not in ("yourself", "orbit", "you"):
            window = find_window(m[1])
            if not window:
                return "I couldn't find that window."
            focus(window[0])
            press(0x5B, 0x25 if m[2] == "left" else 0x27)
            return f"Snapped to the {m[2]}."
        m = re.fullmatch(r"(minimi[sz]e|maximi[sz]e|restore|close|switch to|focus(?: on)?|bring up|show me) ?(.*)", t)
        if not m or m[2] in ("yourself", "orbit"):
            return None
        verb, name = m[1], m[2]
        window = find_window(name)
        if not window:
            if verb.startswith(("switch", "focus", "bring", "show")):
                return None
            return "I couldn't find that window."
        hwnd, user = window[0], ctypes.windll.user32
        if verb.startswith("minimi"):
            user.ShowWindow(hwnd, 6)
            return "Out of sight."
        if verb.startswith("maximi"):
            user.ShowWindow(hwnd, 3)
            focus(hwnd)
            return "Full screen it is."
        if verb == "close":
            user.PostMessageW(hwnd, 0x0010, 0, 0)
            return "Closing it."
        focus(hwnd)
        return "There you go."

    # ----- PC status and power
    def _pc(self, t: str, raw: str):
        if re.search(r"\bcancel (the )?(shut ?down|restart)\b", t):
            _quiet("shutdown", "/a")
            return "Cancelled. We live to compute another day."
        if re.fullmatch(r"(shut ?down|turn off|power off) (my |the )?(pc|computer|laptop)|shut ?down", t):
            return self._ask_first("shutdown", "Shut down the computer? Say yes to confirm.")
        if re.fullmatch(r"(restart|reboot)( (my |the )?(pc|computer|laptop))?", t):
            return self._ask_first("restart", "Restart the computer? Say yes to confirm.")
        if re.fullmatch(r"lock (my |the )?(pc|computer|screen|laptop)|lock it", t):
            ctypes.windll.user32.LockWorkStation()
            return "Locked. Nobody gets in, not even the cat."
        if re.fullmatch(r"put (my |the )?(pc|computer|laptop) to sleep|sleep (my |the )?(pc|computer|laptop)", t):
            subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
            return "Sweet dreams to the pair of you."
        if re.search(r"\b(my |the )?battery\b", t) and re.search(r"how|what|check|level|status|^battery", t):
            return battery_line()
        if re.search(r"how much (ram|memory)|\b(ram|memory) (usage|use|status)\b", t):
            m = psutil.virtual_memory()
            return f"Memory is {round(m.percent)} percent used, {m.available / 2**30:.1f} gigabytes free."
        if re.search(r"how much (disk |free )?(space|storage)|\b(disk|storage|drive) (space|usage)\b", t):
            u = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
            return f"{u.free / 2**30:.0f} gigabytes free out of {u.total / 2**30:.0f}."
        if re.search(r"\b(cpu|processor) (usage|load|status)\b|how busy is (the |my )?(cpu|processor)", t):
            return lambda: f"The processor is at {round(psutil.cpu_percent(interval=1))} percent."
        if re.fullmatch(r"(give me )?(a )?(system|pc|computer) (status|report)|"
                        r"how(?:'s| is) (my|the) (pc|computer|laptop|system)( doing)?", t):
            return lambda: (f"{battery_line()} Processor at {round(psutil.cpu_percent(interval=1))} percent, "
                            f"memory at {round(psutil.virtual_memory().percent)}. She's holding together.")
        return None

    # ----- screenshots and files
    def _files(self, t: str, raw: str):
        if self.screenshot and re.fullmatch(r"(take|grab|capture|make|get)( a| the| my)? "
                                            r"(screenshot|screen shot|screen)|screenshot", t):
            return self.screenshot()
        m = re.fullmatch(r"(?:find|search for|look for|locate|where(?:'s| is))(?: me)? (?:(?:the|my|a) )?"
                         r"(?:file (?:called |named )?(.+)|(.+?) file)", t)
        if m:
            query = m[1] or m[2]

            def find() -> str:
                hits = search_files(query)
                if not hits:
                    return f"No sign of {query}, sir."
                return "I found: " + "; ".join(f"{p.name} in {p.parent.name}" for p in hits[:3]) + "."
            return find
        m = re.fullmatch(r"open (?:(?:the|my|a) )?(?:file (?:called |named )?(.+)|(.+?) file)", t)
        if m:
            query = m[1] or m[2]

            def open_it() -> str:
                for p in search_files(query, limit=20):
                    if p.suffix.lower() in SAFE_TO_OPEN:
                        os.startfile(str(p))  # type: ignore[attr-defined]
                        return f"Opening {p.name}."
                return f"I couldn't find a document called {query}."
            return open_it
        return None

    # ----- weather and briefing
    def _info(self, t: str, raw: str):
        if re.search(r"\b(weather|forecast)\b|\b(is it|will it|going to) (be )?(rain|raining)\b", t):
            m = re.search(r"\b(?:in|for) ([a-z '-]+?)(?: today| tomorrow)?$", t)
            city = "" if not m or m[1] in ("today", "tomorrow", "the morning") else m[1]
            return lambda: weather(city)
        if re.fullmatch(r"good morning|(give me )?(my |the )?(morning |daily )?briefing|brief me|"
                        r"what(?:'s| is) (my day|on today)( like)?", t):
            todos = list(self.store.data["todos"])
            pending = len(self.store.data["reminders"])

            def brief() -> str:
                now = datetime.now()
                lines = [f"Good {persona.part_of_day()}, sir.",
                         f"It's {now:%A, %B %d}, {now:%I:%M %p}.".replace(" 0", " "), weather(), battery_line(),
                         f"On your list: {'; '.join(todos[:4])}." if todos else "Your to-do list is clear."]
                if pending:
                    lines.append(f"{pending} reminder{'s' if pending != 1 else ''} pending.")
                return " ".join(lines)
            return brief
        return None

    # ----- typing
    def _typing(self, t: str, raw: str):
        if re.fullmatch(r"(start|begin|take) (dictation|dictating|typing)|type what i say|dictation mode", t):
            self.dictating = True
            return "Dictation on. Say stop dictation when you're done."
        m = re.match(r"(?i)^\W*(?:(?:hey|okay|ok)\W+)?(?:orbit\W+)?(?:please\W+)?(?:type|dictate|write down)\W+(.+)$",
                     raw.strip())
        if m:
            type_text(m[1])
            return "Typed."
        return None
