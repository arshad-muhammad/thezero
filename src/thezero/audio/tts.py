"""Interruptible spoken replies for Windows (offline System.Speech TTS)."""

from __future__ import annotations

import subprocess
import sys
import threading
from typing import Callable


class InterruptibleSpeaker:
    """Speaks short replies asynchronously and cancels immediately on user barge-in."""

    def __init__(self, *, enabled: bool = False) -> None:
        self.enabled = enabled
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._speaking = False

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self.stop()

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._speaking = False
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
        # Keep spoken answers concise and safe for PowerShell single-quoted string.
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
            if on_done is not None:
                on_done()
            return
        with self._lock:
            self._proc = proc
            self._speaking = True

        def wait_done() -> None:
            try:
                proc.wait()
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                        self._speaking = False
                if on_done is not None:
                    on_done()

        threading.Thread(target=wait_done, daemon=True).start()
