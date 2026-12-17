"""Interruptible spoken replies and streaming PCM audio output for Windows."""

from __future__ import annotations

import math
import queue
import struct
import subprocess
import sys
import threading
import time
from typing import Callable

_SVS_FLAGS_ASYNC = 1
_SVS_FPURGE_BEFORE_SPEAK = 2


class InterruptibleSpeaker:
    """Speaks replies asynchronously via in-process SAPI (fallback: PowerShell) and cancels immediately on barge-in."""

    def __init__(self, *, enabled: bool = False) -> None:
        self.enabled = enabled
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._speaking = False
        self._gen = 0
        self._cmd_q: queue.Queue[tuple[str, str, int, Callable[[], None] | None]] = queue.Queue()
        self._worker_started = False
        self._com_voice = None
        self._com_ready = threading.Event()
        self._com_available = False

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self.stop()

    def _ensure_worker(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if not self._worker_started:
                self._worker_started = True
                threading.Thread(target=self._sapi_worker, name="thezero-tts", daemon=True).start()
        self._com_ready.wait(timeout=1.5)
        return self._com_available

    def _sapi_worker(self) -> None:
        pythoncom = None
        voice = None
        try:
            import pythoncom as _pythoncom
            import win32com.client

            pythoncom = _pythoncom
            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voice.Rate = 1
            self._com_voice = voice
            self._com_available = True
        except Exception:
            self._com_available = False
        finally:
            self._com_ready.set()

        if not self._com_available or voice is None:
            return

        try:
            while True:
                kind, text, gen, on_done = self._cmd_q.get()
                if kind == "stop":
                    try:
                        voice.Speak("", _SVS_FLAGS_ASYNC | _SVS_FPURGE_BEFORE_SPEAK)
                    except Exception:
                        pass
                    continue
                if kind != "speak":
                    continue
                try:
                    voice.Speak(text, _SVS_FLAGS_ASYNC | _SVS_FPURGE_BEFORE_SPEAK)
                    while self._gen == gen:
                        if voice.WaitUntilDone(80):
                            break
                except Exception:
                    pass
                with self._lock:
                    still_mine = self._gen == gen
                    if still_mine:
                        self._speaking = False
                if still_mine and on_done is not None:
                    try:
                        on_done()
                    except Exception:
                        pass
        finally:
            self._com_voice = None
            if pythoncom is not None:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            proc = self._proc
            self._proc = None
            self._speaking = False
        if self._com_available:
            self._cmd_q.put(("stop", "", self._gen, None))
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

    def speak(self, text: str, on_done: Callable[[], None] | None = None) -> None:
        clean = " ".join((text or "").split())
        if not self.enabled or not clean or sys.platform != "win32":
            if on_done is not None:
                on_done()
            return
        self.stop()
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._speaking = True
        if self._ensure_worker():
            self._cmd_q.put(("speak", clean[:1500], gen, on_done))
            return
        self._speak_powershell(clean, gen, on_done)

    def _speak_powershell(self, clean: str, gen: int, on_done: Callable[[], None] | None) -> None:
        spoken = clean[:320].replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 1; "
            f"$s.Speak('{spoken}')"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception:
            with self._lock:
                if self._gen == gen:
                    self._speaking = False
            if on_done is not None:
                on_done()
            return
        with self._lock:
            if self._gen != gen:
                try:
                    proc.kill()
                except Exception:
                    pass
                return
            self._proc = proc

        def wait_done() -> None:
            try:
                proc.wait()
            finally:
                with self._lock:
                    still_mine = self._gen == gen
                    if self._proc is proc:
                        self._proc = None
                    if still_mine:
                        self._speaking = False
                if still_mine and on_done is not None:
                    on_done()

        threading.Thread(target=wait_done, daemon=True).start()


class LiveAudioPlayer:
    """Streaming 24 kHz mono PCM16 speaker output with instant flush on barge-in."""

    def __init__(self, rate: int = 24_000) -> None:
        self.rate = rate
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._stream = None
        self._enabled = True
        self._last_dbfs = -120.0
        self._last_play_t = 0.0

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return len(self._buf) > 0 or (time.monotonic() - self._last_play_t) < 0.15

    def recent_dbfs(self) -> float:
        """Instantaneous output level (dBFS) for adaptive echo gating."""
        with self._lock:
            if not self._buf and (time.monotonic() - self._last_play_t) >= 0.15:
                return -120.0
            return self._last_dbfs

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self._enabled = bool(enabled)
        if not self._enabled:
            self.flush()

    def start(self) -> None:
        if self._stream is not None:
            return
        import sounddevice as sd

        def callback(outdata, frames, _time_info, _status) -> None:
            need = frames * 2  # int16 mono
            played = b""
            with self._lock:
                have = min(need, len(self._buf))
                if have:
                    played = bytes(self._buf[:have])
                    outdata[:have] = played
                    del self._buf[:have]
                    self._last_play_t = time.monotonic()
                if have < need:
                    outdata[have:need] = b"\x00" * (need - have)
            if played:
                n = len(played) // 2
                if n > 0:
                    samples = struct.unpack(f"<{n}h", played[: n * 2])
                    acc = sum(x * x for x in samples) / n
                    db = 20.0 * math.log10(math.sqrt(acc) / 32768.0) if acc > 0 else -120.0
                    with self._lock:
                        self._last_dbfs = db

        stream = sd.RawOutputStream(
            samplerate=self.rate,
            channels=1,
            dtype="int16",
            blocksize=960,
            callback=callback,
        )
        stream.start()
        self._stream = stream

    def write(self, pcm: bytes) -> None:
        if not self._enabled or not pcm:
            return
        if self._stream is None:
            try:
                self.start()
            except Exception:
                return
        n = len(pcm) // 2
        db = -120.0
        if n > 0:
            samples = struct.unpack(f"<{n}h", pcm[: n * 2])
            acc = sum(x * x for x in samples) / n
            if acc > 0:
                db = 20.0 * math.log10(math.sqrt(acc) / 32768.0)
        with self._lock:
            # Cap buffered audio at ~4s to avoid stale playback on slow drains.
            max_bytes = self.rate * 2 * 4
            if len(self._buf) > max_bytes:
                del self._buf[: len(self._buf) - max_bytes]
            self._buf.extend(pcm)
            self._last_dbfs = db
            self._last_play_t = time.monotonic()

    def flush(self) -> None:
        with self._lock:
            self._buf.clear()
            self._last_dbfs = -120.0
            self._last_play_t = 0.0

    def close(self) -> None:
        self.flush()
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
