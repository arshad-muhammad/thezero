"""Tests for Windows `open` resolution and Desktop DPAPI secret storage."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from thezero.act.executor import Executor
from thezero.act.quartz import DryRunBackend
from thezero.clock import SessionClock
from thezero.commands import parse_line
from thezero.desktop import secrets


def test_desktop_settings_and_dpapi_keys_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    assert secrets.load_settings()["confirmations"] is False
    saved = secrets.save_settings({"provider": "gemini:gemini-3.1-flash-lite", "mode": "live"})
    assert saved["provider"] == "gemini:gemini-3.1-flash-lite"
    assert secrets.load_settings()["mode"] == "live"

    secrets.save_key("gemini", "test-secret-key-123")
    raw_file = secrets.secrets_path().read_text(encoding="utf-8")
    if sys.platform == "win32":
        assert "test-secret-key-123" not in raw_file
    assert secrets.load_keys()["gemini"] == "test-secret-key-123"

    env: dict[str, str] = {}
    applied = secrets.apply_keys_to_env(env)
    assert "gemini" in applied
    assert env["GEMINI_API_KEY"] == "test-secret-key-123"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only open_target_windows test")
def test_windows_open_refuses_unsafe_schemes_and_resolves_urls(monkeypatch):
    from thezero.act import windows

    opened: list[str] = []
    monkeypatch.setattr(windows.os, "startfile", lambda target: opened.append(target))

    assert windows.open_target_windows("youtube.com") == "https://youtube.com"
    assert opened[-1] == "https://youtube.com"
    assert windows.open_target_windows("YouTube") == "https://www.youtube.com"
    assert opened[-1] == "https://www.youtube.com"
    assert windows.open_target_windows("ChatGPT") == "https://chatgpt.com"
    assert opened[-1] == "https://chatgpt.com"

    with pytest.raises(ValueError, match="open_scheme_refused"):
        windows.open_target_windows("javascript:alert(1)")
    with pytest.raises(ValueError, match="open_scheme_refused"):
        windows.open_target_windows("file:///C:/Windows/System32/cmd.exe")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Executor open test")
def test_executor_runs_open_on_windows_live(monkeypatch):
    from thezero.act import windows

    launched: list[str] = []
    monkeypatch.setattr(windows, "open_target_windows", lambda target: launched.append(target) or f"opened:{target}")
    ex = Executor(DryRunBackend(), SessionClock(), live=True)
    cmd = parse_line('open "https://youtube.com"')
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error is None
    assert res.injected is True
    assert res.opened_app == "opened:https://youtube.com"
    assert launched == ["https://youtube.com"]


def test_floating_overlay_builds_cleanly(tmp_path, monkeypatch):
    from thezero.desktop import overlay as ov_mod
    from thezero.desktop import secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    ov = ov_mod.FloatingOverlay(
        on_open_dashboard=lambda: None,
        on_quit=lambda: None,
        auto_start_voice=False,
    )
    ov._build()
    assert ov.root is not None
    ov._update_waveform(0.75)
    ov._show_partial("Open YouTube and search robotics")
    ov._show_answer("Opening Edge and searching cat")
    ov._show_confirm("press return (the focused element is unknown)")
    ov.root.update_idletasks()
    assert ov.transcript_lbl.winfo_ismapped()
    assert ov.confirm_row.winfo_ismapped()
    assert ov.confirm_row.winfo_y() + ov.confirm_row.winfo_height() <= ov.root.winfo_height()
    assert ov.input_row.winfo_y() + ov.input_row.winfo_height() <= ov.root.winfo_height()
    ov.root.destroy()
    import gc

    del ov
    gc.collect()


def test_desktop_api_ping_endpoint(tmp_path, monkeypatch):
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from thezero.desktop import app as app_mod
    from thezero.desktop import secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    dummy = type("O", (), {"root": None, "runner": None})()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), app_mod._make_handler(dummy))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/ping",
            data=json.dumps({"spec": "fake:demo"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        assert out["ok"] is True
        assert out["status"] == "ok"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/assets/logo-transparent.png") as asset_resp:
            assert asset_resp.status == 200
            assert asset_resp.read(4) == b"\x89PNG"
    finally:
        srv.shutdown()
        srv.server_close()


def test_desktop_runner_executes_fake_demo_task(tmp_path, monkeypatch):
    from thezero.config import load_config
    from thezero.desktop import engine, secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    secrets.save_settings({"provider": "fake:demo", "decider": "local", "mode": "dry-run"})
    states: list[tuple[str, str]] = []
    answers: list[str] = []

    runner = engine.DesktopRunner(
        on_state=lambda s, d: states.append((s, d)),
        on_answer=lambda a: answers.append(a),
        on_confirm=lambda _p: True,
    )
    cfg = load_config(
        None,
        {
            "provider": "fake:demo",
            "decider": "local",
            "data_dir": str(tmp_path),
            "runs_dir": str(tmp_path / "runs"),
        },
    )
    asyncio.run(runner._execute_task(cfg, "show me a dry run"))
    assert any(s == "done" for s, _ in states), states
    assert any("dry run" in a.lower() for a in answers), answers


def test_desktop_runner_live_confirmation_allows_when_approved(tmp_path, monkeypatch):
    from thezero.config import load_config
    from thezero.decide.local import LocalDecider
    from thezero.desktop import engine, secrets
    from thezero.safety.gate import SafetyGate

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    prompts: list[str] = []

    def approve(prompt: str) -> bool:
        prompts.append(prompt)
        return True

    async def check() -> str:
        from thezero.commands import Command, describe_command
        from thezero.safety.gate import Verdict

        async def prompt_confirm(cmd: Command, verdict: Verdict) -> bool:
            return await asyncio.to_thread(approve, f"{describe_command(cmd)} ({verdict.reason})")

        gate = SafetyGate(LocalDecider(), confirm=prompt_confirm, live=True, confirmations=True)
        cmd = parse_line("press return")
        v = await gate.assess(cmd, None, "search cat")
        fin = await gate.finalize(cmd, v)
        return fin.action

    assert asyncio.run(check()) == "allow"
    assert len(prompts) == 1 and "press return" in prompts[0]
