import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from app import pet


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_speakable_strips_markdown_and_code():
    out = pet.speakable("Here is **bold** and `x`.\n```py\nprint(1)\n```\nSee [docs](http://a.b).")
    assert "```" not in out and "**" not in out and "http" not in out
    assert "bold" in out and "docs" in out


def test_speakable_truncates_on_sentence():
    text = ("Sentence number one is here. " * 30).strip()
    out = pet.speakable(text, 100)
    assert len(out) <= 100 and out.endswith(".")


def test_sprite_renders_all_states(qapp):
    for state in ("idle", "thinking", "error"):
        for icon in (None, "chat", "think", "listen"):
            pm = pet.render_sprite(state, 5, (1, 0), False, 2, icon, 3, 1)
            assert pm.width() == pet.LW * pet.SCALE and pm.height() == pet.LH * pet.SCALE


def test_pet_window_stays_on_screen(qapp):
    w = pet.PetWindow()
    x, y = w._clamp(-5000, 99999)
    r = w._screen_rect_for(x, y)
    assert r.left() <= x and y + w.height() <= r.bottom() + 1


def test_quick_commands(monkeypatch):
    from app import apps
    launched = []
    monkeypatch.setattr(apps, "_apps", {"visual studio 2022": ("Visual Studio 2022", "VS"),
                                        "visual studio code": ("Visual Studio Code", "CODE")})
    monkeypatch.setattr(apps, "launch_app", launched.append)
    assert apps.quick_command("Can you open Visual Studio for me?") == "Opening Visual Studio 2022."
    assert apps.quick_command("open vs code") == "Opening Visual Studio Code."
    assert launched == ["VS", "CODE"]
    assert apps.quick_command("open visual studio and write a script") is None
    assert apps.quick_command("why is the sky blue") is None
    assert apps.quick_command("what time is it").startswith("It's ")


def test_task_routing():
    from app.chat import is_task
    assert is_task("create a python file") and not is_task("why is the sky blue")


def test_mute_phrases():
    from app.apps import is_mute
    for text in ("mute", "go on mute for now", "turn off for a second", "stop listening", "Hey Orbit, mute",
                 "can you mute yourself", "turn off the microphone"):
        assert is_mute(text), text
    for text in ("turn off the lights", "open the sleep settings", "what does mute mean", "microphone"):
        assert not is_mute(text), text


def test_after_wake():
    from app.voice import after_wake
    assert after_wake("hey orbit mute") == "mute"
    assert after_wake("hey orbit") == ""
    assert after_wake("a or bit open chrome") == "open chrome"


def test_sleep_phrases():
    from app.apps import is_mute, is_sleep, is_wake_up
    for text in ("get out of the way", "Hey Orbit, go to sleep", "move out of my way please", "stop moving"):
        assert is_sleep(text) and not is_mute(text), text
    assert is_wake_up("wake up") and not is_sleep("open the sleep settings")


def test_sleep_goes_to_corner(qapp):
    w = pet.PetWindow()
    w.sleep()
    r = w._screen_rect_for(*w._center())
    assert w.sleeping and w._target[1] == r.bottom() - w.height() - 2
    w.wake_up()
    assert not w.sleeping and w._target is None


def test_interruption_ignores_orbit_and_noise():
    from app.voice import is_interruption
    spoken = {"a", "black", "hole", "is", "space"}
    assert not is_interruption("black hole is", spoken)
    assert not is_interruption("the uh", spoken)
    assert is_interruption("stop", spoken)
    assert is_interruption("that's wrong", spoken)


def test_skill_parsing():
    from datetime import datetime
    from app import skills
    assert skills.normalize("Just tell me the time, please.") == "tell me the time"
    assert skills.parse_duration("set a timer for twenty five minutes") == 1500
    assert skills.parse_duration("in an hour and a half") == 5400
    now = datetime(2026, 1, 1, 10, 0)
    assert skills.parse_clock("alarm for 7:30 am", now).day == 2
    assert skills.parse_clock("at 5 pm", now).hour == 17


def test_skills_router(tmp_path, monkeypatch):
    from app import apps, skills
    keys, moves = [], []
    monkeypatch.setattr(skills, "press", lambda *k, times=1: keys.append((k, times)))
    monkeypatch.setattr(apps, "_apps", {"notepad": ("Notepad", "n")})
    s = skills.Skills(tmp_path, move=lambda w: moves.append(w) or "ok")
    for phrase in ("Just tell me the time.", "What time is it right now?", "I asked you what time is it right now"):
        assert s.handle(phrase).startswith("It's "), phrase
    assert "5 minutes" in s.handle("Set a timer for 5 minutes.")
    assert "call mom" in s.handle("Remind me in 20 minutes to call mom")
    assert len(s.due(2**40)) == 2
    s.handle("Add buy milk to my to-do list")
    assert "buy milk" in s.handle("What's on my to do list?")
    s.handle("Turn it up.")
    s.handle("set the volume to 40 percent")
    assert keys[0] == ((0xAF,), 5) and keys[-1] == ((0xAF,), 20)
    assert s.handle("can you move to the top of the screen thing") == "ok" and moves == ["top"]
    assert "confirm" in s.handle("shut down the computer")
    assert s.handle("no") == "Standing down, sir."
    assert callable(s.handle("what's the weather like"))
    assert s.handle("why is the sky blue") is None
