"""Tests for zero-setup offline defaults, built-in Windows STT, and API-key-free mode."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from thezero.audio.hybrid_stt import discover_local_stt, is_local_spec
from thezero.audio.stt import make_stt
from thezero.audio.windows_stt import WindowsOfflineSTT
from thezero.config import Config
from thezero.desktop import app as desktop_app
from thezero.desktop import engine, secrets


def test_zero_setup_offline_defaults():
    assert secrets.DEFAULT_SETTINGS["provider"] == "local:offline"
    assert secrets.DEFAULT_SETTINGS["stt"] == "sapi:local"
    assert secrets.DEFAULT_SETTINGS["allow_cloud_stt"] is False
    assert is_local_spec("sapi:local") is True
    assert is_local_spec("windows-local") is True


def test_windows_offline_stt_adapter(monkeypatch):
    seen_paths = []

    def fake_recognize(path: str):
        seen_paths.append(path)
        assert Path(path).is_file()
        assert Path(path).read_bytes().startswith(b"RIFF")
        return {"text": "open notepad", "error": ""}

    stt = WindowsOfflineSTT(recognize_file_fn=fake_recognize)
    assert stt.name == "sapi:local"
    assert stt.key_missing is False
    text = asyncio.run(stt.transcribe(b"\x01\x00" * 320, 16000))
    assert text == "open notepad"
    assert len(seen_paths) == 1
    assert not Path(seen_paths[0]).exists()  # temp wav cleaned up

    cfg = Config()
    built = make_stt("sapi:local", cfg)
    assert isinstance(built, WindowsOfflineSTT)
    if sys.platform == "win32":
        discovered = discover_local_stt(cfg)
        assert discovered is not None


def test_local_offline_runner_handles_commands_and_open_ended_gracefully(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    secrets.save_settings({"provider": "local:offline", "stt": "sapi:local", "mode": "dry-run"})

    states: list[tuple[str, str]] = []
    answers: list[str] = []
    runner = engine.DesktopRunner(
        on_state=lambda s, d: states.append((s, d)),
        on_answer=lambda a: answers.append(a),
        on_confirm=lambda _p: True,
    )
    try:
        # 1. Local memory command runs cleanly with NO API key
        asyncio.run(runner._run_text_coro("remember that my favorite browser is Brave", gen=runner._task_gen))
        assert any("brave" in a.lower() for a in answers)
        assert not any(s == "error" for s, _ in states)

        # 2. Open-ended question returns friendly offline guidance (never "Missing API key" error!)
        states.clear()
        answers.clear()
        asyncio.run(runner._run_text_coro("summarize this PDF document", gen=runner._task_gen))
        assert any("local offline mode" in a.lower() for a in answers)
        assert any(s == "done" for s, _ in states)
        assert not any(s == "error" for s, _ in states)
    finally:
        runner.shutdown()


def test_control_center_status_exposes_local_capabilities(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    runner = engine.DesktopRunner(
        on_state=lambda _s, _d: None,
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    dummy = type("O", (), {"root": None, "runner": runner})()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), desktop_app._make_handler(dummy))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/") as resp:
            html = resp.read().decode("utf-8")
        assert "Local Offline (Zero Setup, No API Key)" in html
        assert "sapi:local" in html

        with urllib.request.urlopen(f"{base}/api/status") as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert "local_capabilities" in data
        assert {"windows_stt", "winrt_ocr", "ollama_installed"} <= set(data["local_capabilities"].keys())
    finally:
        srv.shutdown()
        srv.server_close()
        runner.shutdown()
