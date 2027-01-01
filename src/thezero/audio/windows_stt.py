"""Zero-setup, 0 MB built-in Windows offline speech recognition (`System.Speech`).

Uses the OS-bundled .NET `System.Speech.Recognition.SpeechRecognitionEngine` via
a persistent background PowerShell worker so voice commands work immediately on
a fresh Windows 10/11 install with zero downloads, zero pip extras, and zero API
keys. When a higher-accuracy ONNX model (`tinyasr:en-es-it-pt`, `tinyasr:en-ru-uk`,
`tinyasr:fr-de`) is installed, `discover_local_stt()` prefers that automatically.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .sources import resample
from .stt import LOCAL_RATE, pcm_to_wav

_PS_WORKER = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine
$dict = New-Object System.Speech.Recognition.DictationGrammar
$engine.LoadGrammar($dict)
$out = [Console]::Out
while ($null -ne ($line = [Console]::In.ReadLine())) {
    $path = $line.Trim()
    if ($path -eq '__QUIT__') { break }
    if (-not (Test-Path -LiteralPath $path)) {
        $out.WriteLine('{"text":"","error":"missing_file"}')
        $out.Flush()
        continue
    }
    try {
        $engine.SetInputToWaveFile($path)
        $parts = New-Object System.Collections.Generic.List[string]
        while ($true) {
            $res = $engine.Recognize()
            if ($null -eq $res) { break }
            if ($res.Text) { $parts.Add($res.Text) }
        }
        $engine.SetInputToNull()
        $txt = ($parts -join ' ').Trim()
        $json = @{ text = $txt; error = '' } | ConvertTo-Json -Compress
        $out.WriteLine($json)
    } catch {
        try { $engine.SetInputToNull() } catch {}
        $json = @{ text = ''; error = $_.Exception.Message } | ConvertTo-Json -Compress
        $out.WriteLine($json)
    }
    $out.Flush()
}
"""


def available() -> bool:
    """True on Windows when System.Speech can be invoked (no extra packages needed)."""
    return sys.platform == "win32"


class _WindowsSpeechWorker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _start(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_WORKER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            creationflags=flags,
        )
        return self._proc

    def recognize_wav(self, path: str) -> dict[str, str]:
        with self._lock:
            try:
                proc = self._start()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(path + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline().strip()
                if not line:
                    self.close()
                    return {"text": "", "error": "empty_worker_reply"}
                data = json.loads(line)
                return {"text": str(data.get("text") or ""), "error": str(data.get("error") or "")}
            except Exception as exc:
                self.close()
                return {"text": "", "error": type(exc).__name__}

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.write("__QUIT__\n")
                proc.stdin.flush()
            proc.terminate()
        except Exception:
            pass


_WORKER = _WindowsSpeechWorker()
atexit.register(_WORKER.close)


class WindowsOfflineSTT:
    """STT adapter backed by Windows built-in `System.Speech` (0 MB, 100% offline)."""

    name = "sapi:local"
    key_missing = False
    vendor = "sapi"

    def __init__(self, recognize_file_fn=None) -> None:
        self._recognize_file = recognize_file_fn or _WORKER.recognize_wav

    def _transcribe_sync(self, pcm: bytes, rate: int) -> str:
        if not pcm:
            return ""
        wav = pcm_to_wav(resample(pcm, rate, LOCAL_RATE), LOCAL_RATE)
        fd, tmp_path = tempfile.mkstemp(prefix="thezero_stt_", suffix=".wav")
        os.close(fd)
        try:
            Path(tmp_path).write_bytes(wav)
            res = self._recognize_file(tmp_path)
            return str(res.get("text") or "").strip()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not pcm:
            return ""
        if self._recognize_file is _WORKER.recognize_wav and not available():
            return ""
        return await asyncio.to_thread(self._transcribe_sync, pcm, rate)
