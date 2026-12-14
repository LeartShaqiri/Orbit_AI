"""Offline voice for the ORBIT pet: text-to-speech (Qt/SAPI), wake word + speech-to-text (Vosk), push-to-talk key."""
from __future__ import annotations

import ctypes
import json
import logging
import queue
import re
import sys
import threading
import time
from array import array
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Signal

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
VK_RCONTROL = 0xA3          # hold Right Ctrl to talk
MODEL_NAME = "vosk-model-small-en-us-0.15"


WAKE_PREFIX = re.compile(r"^(?:(?:hey|hay|hi|a|the) )?(?:(?:orbit\w*|or bit\w*|obit|all bit)\b)? *")


def after_wake(heard: str) -> str:
    """What was said after "Hey Orbit" in the same breath ('' if only the wake word)."""
    text = heard.strip()
    found = re.search(r"\b(?:orbit\w*|or bit\w*|obit)\b", text)
    return text[found.end():].strip() if found else WAKE_PREFIX.sub("", text, count=1).strip()


INTERRUPTS = {"stop", "wait", "no", "nope", "wrong", "cancel", "orbit", "quiet", "enough", "mute"}
FILLER = {"the", "a", "an", "uh", "um", "huh", "hm", "and", "i", "it", "to", "of", "in", "is", "oh"}


def words(text: str) -> list[str]:
    return re.findall(r"[a-z']+", text.lower())


def is_interruption(heard: str, spoken: set[str]) -> bool:
    """True when the microphone picked up someone talking, as opposed to noise or Orbit's own voice."""
    novel = [w for w in words(heard) if w not in spoken and w not in FILLER]
    return len(novel) >= 2 or any(w in INTERRUPTS for w in novel)


class EchoCanceller:
    """WebRTC echo cancellation: removes what Orbit is playing from what the microphone hears."""

    FRAME = 320                            # 10 ms of 16 kHz int16

    def __init__(self) -> None:
        self._ref = bytearray()
        self._mic = bytearray()
        try:
            from livekit import rtc
            self._rtc = rtc
            self._apm = rtc.apm.AudioProcessingModule(echo_cancellation=True, noise_suppression=True,
                                                      high_pass_filter=True, auto_gain_control=False)
        except Exception as exc:
            log.warning("Echo cancellation unavailable: %s", exc)
            self._apm = None

    def playing(self, pcm: bytes) -> None:
        self._ref += pcm

    def silence(self) -> None:
        self._ref.clear()

    def clean(self, data: bytes) -> bytes:
        if self._apm is None:
            return data
        self._mic += data
        out = bytearray()
        n = self.FRAME
        while len(self._mic) >= n:
            mic, ref = self._mic[:n], self._ref[:n]
            del self._mic[:n]
            del self._ref[:n]
            reverse = self._rtc.AudioFrame(bytearray(ref.ljust(n, b"\0")), SAMPLE_RATE, 1, n // 2)
            self._apm.process_reverse_stream(reverse)
            frame = self._rtc.AudioFrame(mic, SAMPLE_RATE, 1, n // 2)
            self._apm.process_stream(frame)
            out += frame.data.tobytes()
        return bytes(out)


def to_mic_rate(pcm: bytes, rate: int) -> bytes:
    import numpy as np
    audio = np.frombuffer(pcm, np.int16)
    if rate == SAMPLE_RATE or not len(audio):
        return pcm
    at = np.arange(int(len(audio) * SAMPLE_RATE / rate)) * rate / SAMPLE_RATE
    return np.interp(at, np.arange(len(audio)), audio).astype(np.int16).tobytes()


def ptt_down() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(VK_RCONTROL) & 0x8000)
    except Exception:
        return False


KOKORO_VOICE = "am_michael"


def sentences(text: str) -> list[str]:
    return [p for p in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if p]


class Speaker(QObject):
    """Natural offline voice (Kokoro). Falls back to the Windows voice if the model is not installed."""

    started = Signal()
    finished = Signal()
    saying = Signal(str)
    playing = Signal(bytes, int)          # PCM being sent to the speakers, sample rate
    _audio = Signal(int, bytes, int)      # generation, int16 PCM, sample rate

    def __init__(self, models_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self.speaking = False
        self.available = False
        self._gen = 0
        self._pending = 0
        self._ready: list[tuple[bytes, int]] = []
        self._sink = None
        self._buffer = None
        self._tts = None
        self._q: queue.Queue = queue.Queue()
        self._cache: dict[str, tuple[bytes, int]] = {}
        folder = Path(models_dir) / "kokoro"
        self._model, self._voices = folder / "kokoro-v1.0.onnx", folder / "voices-v1.0.bin"
        try:
            import kokoro_onnx  # noqa: F401
            natural = self._model.exists() and self._voices.exists()
        except ImportError:
            natural = False
        if natural:
            self.available = True
            self._audio.connect(self._on_audio)
            threading.Thread(target=self._synth, name="orbit-tts", daemon=True).start()
        else:
            self._init_fallback()

    def _init_fallback(self) -> None:
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
            self._tts = QTextToSpeech(self)
            self._tts.stateChanged.connect(self._on_tts_state)
            self.available = bool(self._tts.availableVoices())
        except Exception as exc:
            log.warning("Text-to-speech unavailable: %s", exc)

    def _on_tts_state(self, state) -> None:
        from PySide6.QtTextToSpeech import QTextToSpeech
        if state == QTextToSpeech.State.Speaking and not self.speaking:
            self.speaking = True
            self.started.emit()
        elif state in (QTextToSpeech.State.Ready, QTextToSpeech.State.Error) and self.speaking:
            self.speaking = False
            self.finished.emit()

    def preload(self, phrases: list[str]) -> None:
        if self._tts is None and self.available:
            for phrase in phrases:
                self._q.put((None, phrase))

    def speak(self, text: str) -> None:
        if not text or not self.available:
            self.finished.emit()
            return
        self.saying.emit(text)
        if self._tts is not None:
            self._tts.say(text)
            return
        if not self.speaking:
            self.speaking = True
            self.started.emit()
        for part in sentences(text):
            self._pending += 1
            self._q.put((self._gen, part))

    def stop(self) -> None:
        self._gen += 1
        self._pending = 0
        self._ready.clear()
        if self._tts is not None:
            self._tts.stop()
        self.speaking = False
        if self._sink is not None:
            sink, self._sink = self._sink, None
            sink.stop()

    def _synth(self) -> None:
        try:
            import numpy as np
            from kokoro_onnx import Kokoro
            kokoro = Kokoro(str(self._model), str(self._voices))
        except Exception:
            log.exception("Voice model failed to load")
            kokoro = None
        while True:
            gen, text = self._q.get()
            if gen is not None and gen != self._gen:
                continue
            pcm, rate = self._cache.get(text, (b"", 24000))
            if not pcm and kokoro is not None:
                try:
                    audio, rate = kokoro.create(text, voice=KOKORO_VOICE, speed=1.05, lang="en-us")
                    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
                except Exception:
                    log.exception("Speech synthesis failed")
            if gen is None:
                self._cache[text] = (pcm, rate)
            else:
                self._audio.emit(gen, pcm, rate)

    def _on_audio(self, gen: int, pcm: bytes, rate: int) -> None:
        if gen != self._gen:
            return
        self._pending -= 1
        if pcm:
            self._ready.append((pcm, rate))
        self._play_next()

    def _play_next(self) -> None:
        if self._sink is not None:
            return
        if not self._ready:
            if self._pending <= 0 and self.speaking:
                self.speaking = False
                self.finished.emit()
            return
        from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices
        pcm, rate = self._ready.pop(0)
        fmt = QAudioFormat()
        fmt.setSampleRate(rate)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self._buffer = QBuffer(self)
        self._buffer.setData(QByteArray(pcm))
        self._buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self._sink = QAudioSink(QMediaDevices.defaultAudioOutput(), fmt, self)

        def changed(state, sink=self._sink) -> None:
            if sink is self._sink and state in (QAudio.State.IdleState, QAudio.State.StoppedState):
                self._sink = None
                sink.stop()
                sink.deleteLater()
                self._play_next()

        self._sink.stateChanged.connect(changed)
        self.playing.emit(pcm, rate)
        self._sink.start(self._buffer)


class Listener(QObject):
    """Always-on wake-word listener plus a one-shot command recogniser, both on the local Vosk model."""

    wake = Signal()
    utterance = Signal(str)
    interrupted = Signal()
    failed = Signal(str)

    def __init__(self, models_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self.model_dir = Path(models_dir) / MODEL_NAME
        self.whisper_dir = Path(models_dir) / "whisper"
        self.hints = "Orbit, open Visual Studio, set a timer, remind me, volume, screenshot."
        self._whisper = None
        self.available, self.problem = self._probe()
        self._source = None
        self._io = None
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._silent = 0

    def _probe(self) -> tuple[bool, str]:
        try:
            import vosk  # noqa: F401
        except ImportError:
            return False, "Voice needs the 'vosk' package. Run: pip install vosk"
        if not self.model_dir.exists():
            return False, f"Voice model missing. Put {MODEL_NAME} in {self.model_dir.parent}"
        return True, ""

    # ----- control
    def start(self) -> None:
        self.ensure_running()
        self._q.put(("resume",))

    def ensure_running(self) -> None:
        if not self.available:
            return
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="orbit-voice", daemon=True)
            self._thread.start()
        if self._source is None:
            self._open_mic()

    def stop(self) -> None:
        self._q.put(("stop",))
        self._close_mic()

    def watch(self) -> None:
        """Listen for the user talking over Orbit while it speaks or works."""
        if self._source is not None:
            self._q.put(("watch",))

    def add_spoken(self, text: str) -> None:
        self._q.put(("spoken", text))

    def playing(self, pcm: bytes, rate: int) -> None:
        if self._source is not None:
            self._q.put(("ref", to_mic_rate(pcm, rate)))

    def silenced(self) -> None:
        self._q.put(("silence",))

    def resume_wake(self) -> None:
        if self._source is not None:
            self._q.put(("resume",))

    def begin_command(self, timeout: float = 8.0) -> None:
        self.ensure_running()
        self._q.put(("begin", timeout))

    def end_command(self) -> None:
        self._q.put(("end",))

    # ----- microphone
    def _open_mic(self) -> None:
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
            device = QMediaDevices.defaultAudioInput()
            if device.isNull():
                self.failed.emit("No microphone found.")
                return
            fmt = QAudioFormat()
            fmt.setSampleRate(SAMPLE_RATE)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            if not device.isFormatSupported(fmt):
                self.failed.emit("Microphone does not support 16 kHz mono audio.")
                return
            self._source = QAudioSource(device, fmt, self)
            self._io = self._source.start()
            self._io.readyRead.connect(self._on_audio)
        except Exception as exc:
            log.exception("Could not open microphone")
            self.failed.emit(f"Microphone error: {exc}")
            self._source = None

    def _close_mic(self) -> None:
        if self._source is not None:
            try:
                self._source.stop()
            except Exception:
                pass
            self._source = None
            self._io = None

    def _on_audio(self) -> None:
        if self._io is None:
            return
        data = bytes(self._io.readAll())
        if data:
            self._q.put(("audio", data))

    # ----- accurate transcription
    def _load_whisper(self) -> None:
        if not self.whisper_dir.exists():
            return
        try:
            from faster_whisper import WhisperModel
            self._whisper = WhisperModel("base.en", device="cpu", compute_type="int8",
                                         download_root=str(self.whisper_dir), local_files_only=True)
        except Exception:
            log.exception("Whisper unavailable; using the small recogniser")

    def _transcribe(self, audio: bytes, fallback: str) -> str:
        if self._whisper is None or not fallback or len(audio) < SAMPLE_RATE:
            return fallback
        try:
            import numpy as np
            samples = np.frombuffer(audio, np.int16).astype(np.float32) / 32768
            segments, _ = self._whisper.transcribe(samples, language="en", beam_size=1, vad_filter=True,
                                                   initial_prompt=self.hints, condition_on_previous_text=False)
            return " ".join(s.text.strip() for s in segments).strip() or fallback
        except Exception:
            log.exception("Transcription failed")
            return fallback

    # ----- recogniser thread
    @staticmethod
    def _rms(data: bytes) -> float:
        samples = array("h")
        samples.frombytes(data[: len(data) // 2 * 2])
        if not samples:
            return 0.0
        step = max(1, len(samples) // 400)
        view = samples[::step]
        return (sum(s * s for s in view) / len(view)) ** 0.5

    def _run(self) -> None:
        try:
            import vosk
            vosk.SetLogLevel(-1)
            model = vosk.Model(str(self.model_dir))
            wake_rec = vosk.KaldiRecognizer(model, SAMPLE_RATE, '["hey orbit", "orbit", "[unk]"]')
        except Exception as exc:
            log.exception("Voice model failed to load")
            self.failed.emit(f"Voice model failed to load: {exc}")
            return

        mode = "paused"                    # paused | wake | tail | command | watch
        echo = EchoCanceller()
        spoken: set[str] = set()           # words Orbit is saying, never treated as the user
        cmd_rec = None
        cmd_deadline = 0.0
        cmd_started = 0.0
        heard_speech = False
        silent = 0
        recent = bytearray()               # last few seconds, so "Hey Orbit, mute" in one breath is not lost
        heard: list[str] = []
        clip = bytearray()                 # audio of the command being heard, for Whisper
        self._load_whisper()

        def finish(text: str, checked: bool = False) -> None:
            nonlocal mode, cmd_rec
            mode, cmd_rec = "paused", None
            text = text if checked else self._transcribe(bytes(clip), text)
            clip.clear()
            self.utterance.emit(text)

        while True:
            item = self._q.get()
            kind = item[0]
            if kind == "stop":
                return
            if kind == "ref":
                echo.playing(item[1])
            elif kind == "silence":
                echo.silence()
            elif kind == "spoken":
                spoken.update(words(item[1]))
            elif kind == "watch":
                if mode not in ("command", "tail", "watch"):
                    cmd_rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)
                    clip.clear()
                    mode = "watch"
            elif kind == "resume":
                if mode != "command":
                    spoken.clear()
                    wake_rec.Reset()
                    mode, silent = "wake", 0
            elif kind == "begin":
                spoken.clear()
                clip.clear()
                cmd_rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)
                mode, heard_speech = "command", False
                cmd_started = time.monotonic()
                cmd_deadline = cmd_started + float(item[1])
            elif kind == "end":
                if mode == "command" and cmd_rec is not None:
                    finish(json.loads(cmd_rec.FinalResult()).get("text", ""))
            elif kind == "audio":
                data = echo.clean(item[1])
                if not data:
                    continue
                if mode in ("tail", "command", "watch"):
                    clip += data
                    del clip[:-SAMPLE_RATE * 2 * (3 if mode == "watch" else 28)]
                if mode == "watch" and cmd_rec is not None:
                    done = cmd_rec.AcceptWaveform(data)
                    result = json.loads(cmd_rec.Result() if done else cmd_rec.PartialResult())
                    if is_interruption(result.get("text" if done else "partial", ""), spoken):
                        echo.silence()
                        self.interrupted.emit()
                        if done:
                            finish(result["text"])
                        else:
                            mode, heard_speech = "command", True
                            cmd_started = time.monotonic()
                            cmd_deadline = cmd_started + 8
                elif mode == "tail" and cmd_rec is not None:
                    done = cmd_rec.AcceptWaveform(data)
                    if done or time.monotonic() > cmd_deadline:
                        final = cmd_rec.Result() if done else cmd_rec.FinalResult()
                        heard.append(json.loads(final).get("text", ""))
                        command = after_wake(" ".join(filter(None, heard)))
                        if command:
                            full = self._transcribe(bytes(clip), command)
                            rest = after_wake(full.lower()).lstrip(" ,.!?-")
                            finish(full[-len(rest):] if rest else command, checked=True)
                        else:
                            mode, cmd_rec = "paused", None
                            self.wake.emit()
                elif mode == "wake":
                    recent += data
                    del recent[:-SAMPLE_RATE * 2 * 5 // 2]
                    if self._rms(data) < 250:
                        silent += 1
                        if silent > 8:
                            continue
                    else:
                        silent = 0
                    if wake_rec.AcceptWaveform(data):
                        text = json.loads(wake_rec.Result()).get("text", "")
                    else:
                        text = json.loads(wake_rec.PartialResult()).get("partial", "")
                    if "orbit" in text.split():
                        wake_rec.Reset()
                        cmd_rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)
                        heard = []
                        if cmd_rec.AcceptWaveform(bytes(recent)):
                            heard.append(json.loads(cmd_rec.Result()).get("text", ""))
                        clip[:] = recent
                        recent.clear()
                        mode, cmd_deadline = "tail", time.monotonic() + 6
                elif mode == "command" and cmd_rec is not None:
                    done = cmd_rec.AcceptWaveform(data)
                    now = time.monotonic()
                    if done:
                        text = json.loads(cmd_rec.Result()).get("text", "")
                        if text:
                            finish(text)
                            continue
                    elif not heard_speech and json.loads(cmd_rec.PartialResult()).get("partial"):
                        heard_speech = True
                    if now > cmd_deadline and not heard_speech:
                        finish("")
                    elif now - cmd_started > 25:
                        finish(json.loads(cmd_rec.FinalResult()).get("text", ""))
