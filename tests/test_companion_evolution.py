"""Tests for TheZero real-time companion evolution (Phases 0-3)."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest


def test_session_live_start_forwards_speak_flag(monkeypatch, tmp_path):
    from thezero.config import load_config
    from thezero.live.openai import OpenAIRealtimeBackend
    from thezero.server import session as sess_mod

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-key")
    cfg = load_config(None, {"live_provider": "openai-realtime:gpt-realtime-2.1", "data_dir": str(tmp_path)})

    captured: dict = {}

    async def fake_start(self) -> None:
        captured["backend"] = self.backend
        captured["speak"] = self.speak

    async def fake_close(self) -> None:
        return None

    from thezero.live import agent as agent_mod

    monkeypatch.setattr(agent_mod.LiveAgent, "start", fake_start)
    monkeypatch.setattr(agent_mod.LiveAgent, "close", fake_close)

    class _FakeWS:
        async def send(self, _data) -> None:
            return None

    s = sess_mod.Session(cfg, ws=_FakeWS())
    s.owner = True
    asyncio.run(s.live_start(provider="openai-realtime:gpt-realtime-2.1", speak=True))
    assert captured["speak"] is True
    assert isinstance(captured["backend"], OpenAIRealtimeBackend)
    assert captured["backend"].speak is True
    assert captured["backend"].session_update("sys", [])["session"]["output_modalities"] == ["audio"]


def test_windows_backend_resolves_punctuation_via_layout():
    from thezero.act.events import OSEvent
    from thezero.act.windows import WindowsBackend

    b = WindowsBackend.__new__(WindowsBackend)
    b._user32 = SimpleNamespace(
        MapVirtualKeyW=lambda vk, _m: 30,
        GetKeyboardLayout=lambda _tid: 0x0407,
        VkKeyScanExW=lambda ch, _hkl: 0xDC if ch == ord("/") else -1,
    )
    sent: list = []
    b._dispatch = sent.append

    b.post(OSEvent("key_down", key="/"))
    assert sent[-1][0].ki.wVk == 0xDC

    # Unmapped key falls back to VK_NAMES default.
    b.post(OSEvent("key_down", key=";"))
    assert sent[-1][0].ki.wVk == 0xBA


def test_local_decider_recognizes_desktop_questions():
    from thezero.decide.base import Question
    from thezero.decide.local import LocalDecider

    d = LocalDecider()
    q = Question("addressed_to_agent", "predicate", "Is this for the agent?")

    async def ask(txt: str) -> float:
        return (await d.decide([q], text=txt))[0].probability or 0.0

    assert asyncio.run(ask("what is on my screen")) == 0.85
    assert asyncio.run(ask("summarize this page")) == 0.85
    assert asyncio.run(ask("nice weather today")) == 0.3


def test_desktop_runner_shared_loop_dedup_memory_and_events(tmp_path, monkeypatch):
    from thezero.audio.intent import classify_utterance
    from thezero.desktop import engine, secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    secrets.save_settings({"provider": "fake:demo", "decider": "local", "mode": "dry-run"})

    events: list[dict] = []
    runner = engine.DesktopRunner(
        on_state=lambda _s, _d: None,
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    runner.subscribe_events(events.append)

    try:
        loop1 = runner._ensure_loop()
        loop2 = runner._ensure_loop()
        assert loop1 is loop2 and not loop1.is_closed()

        runner._remember_user("open Chrome")
        runner._remember_user("open Chrome")
        assert len([t for t in runner.memory.turns if t.role == "user"]) == 1

        # Instant intent executes on persistent loop and publishes done state.
        inst = classify_utterance("open YouTube", runner.memory, platform="windows")
        runner._handle_voice_intent(inst)
        deadline = time.monotonic() + 5.0
        while runner.busy and time.monotonic() < deadline:
            time.sleep(0.03)
        assert not runner.busy
        assert any(ev.get("type") == "state" and ev.get("state") == "done" for ev in events), events
        assert runner.snapshot()["state"] == "done"
    finally:
        runner.shutdown()


def test_desktop_live_bridge_runs_fake_live_agent(tmp_path, monkeypatch):
    from thezero.config import load_config
    from thezero.desktop import engine, secrets
    from thezero.live import LiveAgent, Resolver
    from thezero.live.fake import FakeLiveBackend
    from thezero.types import Frame

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    cfg = load_config(None, {"provider": "fake:demo", "decider": "local", "data_dir": str(tmp_path)})

    states: list[tuple[str, str]] = []
    answers: list[str] = []
    runner = engine.DesktopRunner(
        on_state=lambda s, d: states.append((s, d)),
        on_answer=lambda a: answers.append(a),
        on_confirm=lambda _p: True,
    )
    bridge = engine._DesktopLiveBridge(runner, cfg, live=False)
    bridge.ring.push(Frame(b"\xff\xd8\xff\xd9", 1280, 800, 0.0, seq=1))

    async def run_live() -> None:
        import struct

        backend = FakeLiveBackend(script=[[("say", {"text": "Watching your screen"})]], silence_ms=60)
        resolver = Resolver(None, None, bridge.ring.newest)
        agent = LiveAgent(bridge, backend, resolver, bridge._decider, speak=False)
        await agent.start()
        try:
            voiced_pcm = struct.pack("<h", 6000) * (24000 // 10)  # 100 ms voiced at 24 kHz
            silent_pcm = b"\x00\x00" * (24000 // 10)  # 100 ms silence >= silence_ms
            agent.feed_audio(voiced_pcm)
            agent.feed_audio(silent_pcm)
            for _ in range(50):
                if any("Watching your screen" in a for a in answers):
                    break
                await asyncio.sleep(0.02)
        finally:
            await agent.close()
            bridge.close()

    try:
        asyncio.run(run_live())
        assert any("Watching your screen" in a for a in answers)
    finally:
        runner.shutdown()


def test_windows_uia_and_front_app_fail_soft():
    from thezero.act.focus import WindowsFrontApp, make_windows_front_app
    from thezero.act.windows_uia import element_chain, foreground_elements

    if sys.platform == "win32":
        assert isinstance(make_windows_front_app(), WindowsFrontApp)
    else:
        assert make_windows_front_app() is None
    assert isinstance(element_chain(0, 0), list)
    assert isinstance(foreground_elements(frame_width=1280, frame_height=800), list)


def test_desktop_api_status_and_companion_settings(tmp_path, monkeypatch):
    from thezero.desktop import app as app_mod
    from thezero.desktop import engine, secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    runner = engine.DesktopRunner(
        on_state=lambda _s, _d: None,
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    dummy = type("O", (), {"root": None, "runner": runner})()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), app_mod._make_handler(dummy))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/settings",
            data=json.dumps(
                {
                    "provider": "fake:demo",
                    "companion_mode": "live",
                    "live_provider": "gemini-live:gemini-4-live",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        assert out["ok"] is True
        assert out["settings"]["companion_mode"] == "live"

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status") as st:
            status = json.loads(st.read().decode("utf-8"))
        assert status["ok"] is True
        assert status["snapshot"]["state"] == "idle"
    finally:
        srv.shutdown()
        srv.server_close()
        runner.shutdown()


def test_executor_windows_sendinput_paces_one_char_per_event(monkeypatch):
    from thezero.act import executor as ex_mod
    from thezero.act.executor import Executor
    from thezero.clock import SessionClock
    from thezero.commands import parse_line

    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    monkeypatch.setattr(ex_mod.asyncio, "sleep", fake_sleep)

    class FakeWinBackend:
        name = "sendinput"

        def __init__(self) -> None:
            self.posted: list = []

        def post(self, ev) -> None:
            self.posted.append(ev)

    wb = FakeWinBackend()
    ex = Executor(wb, SessionClock(), live=True)
    cmd = parse_line('type "ab😀"')
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error is None
    assert [e.text for e in wb.posted] == ["a", "b", "😀"]
    assert sleeps == [ex_mod.WINDOWS_TYPE_GAP_S, ex_mod.WINDOWS_TYPE_GAP_S, 0]


def test_vad_playback_ducking_and_acoustic_filter():
    import math
    import struct
    from thezero.audio.vad import EnergyVAD, is_speech_like

    def tone_pcm(amp: int, ms: int = 120, rate: int = 16000) -> bytes:
        n = rate * ms // 1000
        samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / rate)) for i in range(n)]
        return struct.pack(f"<{len(samples)}h", *samples)

    # Sharp single-sample-alternating high-ZCR impulse click is rejected by acoustic filter.
    click = [0] * 320
    for i in range(10, 26):
        click[i] = 18000 if i % 2 == 0 else -18000
    assert is_speech_like(struct.pack(f"<{len(click)}h", *click)) is False
    assert is_speech_like(tone_pcm(4000, ms=30)) is True

    playing = True
    vad = EnergyVAD(rate=16000, start_ms=60, playback_active=lambda: playing, playback_duck_db=12.0)
    # Soft echo (~ -32 dBFS) does not open while playback is active.
    soft = tone_pcm(1000, ms=120)
    assert vad.feed(soft) == []
    # Loud user barge-in (~ -9 dBFS) opens immediately even while playback is active.
    loud = tone_pcm(16000, ms=120)
    evs = vad.feed(loud)
    assert any(e.kind == "start" for e in evs)


def test_continuous_controller_streaming_wake_word_spotting():
    import math
    import struct
    from thezero.audio.continuous import ContinuousVoiceController
    from thezero.audio.hybrid_stt import HybridSTT

    def _tone(ms: int, amp: int = 5000, rate: int = 16000) -> bytes:
        n = rate * ms // 1000
        samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / rate)) for i in range(n)]
        return struct.pack(f"<{len(samples)}h", *samples)

    cloud_calls: list[bytes] = []
    local_texts = iter(["hey thezero", "hey thezero scroll down"])

    class LocalStub:
        name = "tinyasr:en-es-it-pt"

        async def transcribe(self, pcm: bytes, rate: int) -> str:
            return next(local_texts, "hey thezero scroll down")

    class CloudStub:
        name = "gemini:gemini-3.1-flash-lite"

        async def transcribe(self, pcm: bytes, rate: int) -> str:
            cloud_calls.append(pcm)
            return "scroll down"

    states: list[tuple[str, str]] = []
    intents: list = []
    ctrl = ContinuousVoiceController(
        hybrid_stt=HybridSTT(primary=CloudStub(), fallback=LocalStub(), allow_cloud_in_active=True),
        partial_every_s=5.0,
        wake_spot_every_s=0.05,
        on_state=lambda s, d: states.append((s, d)),
        on_intent=lambda it: intents.append(it),
    )

    async def run() -> None:
        step = 16000 * 30 // 1000 * 2
        raw = _tone(360) + (b"\x00\x00" * (16000 * 600 // 1000))

        async def gen():
            for i in range(0, len(raw), step):
                chunk = raw[i : i + step]
                if len(chunk) == step:
                    yield chunk, 16000
                    await asyncio.sleep(0.015)

        await ctrl.run(gen())

    asyncio.run(run())
    assert any(s == "wake_detected" for s, _ in states), states
    assert ctrl.mode == "active"
    assert cloud_calls == []  # mid-utterance wake stayed strictly local
    assert any(it.kind == "instant" and "scroll down" in it.text for it in intents), intents


def test_scene_tracker_and_fast_action_verification():
    from io import BytesIO
    from PIL import Image, ImageDraw
    from thezero.capture.scene import SceneSnapshot, SceneTracker, verify_action_effect
    from thezero.commands import parse_line
    from thezero.types import Frame

    def make_frame(seq: int, box_fill: str | None = None) -> Frame:
        im = Image.new("RGB", (200, 200), "white")
        if box_fill:
            ImageDraw.Draw(im).rectangle([80, 80, 120, 120], fill=box_fill)
        buf = BytesIO()
        im.save(buf, "JPEG")
        return Frame(buf.getvalue(), 200, 200, float(seq), seq=seq, changed=True)

    f1 = make_frame(1, None)
    f2 = make_frame(2, "blue")

    tracker = SceneTracker()
    d1 = tracker.observe(f1, elements=[{"role": "AXButton", "title": "Go", "x": 85, "y": 85, "w": 30, "h": 30}])
    assert d1.meaningful is True
    assert tracker.last_table is not None and len(tracker.last_table) == 1

    before = SceneSnapshot(hwnd=1, app_name="a.exe", window_title="Home")
    after_same = SceneSnapshot(hwnd=1, app_name="a.exe", window_title="Home")
    ok_patch, reason = verify_action_effect(
        before, after_same, parse_line("click 100 100"), before_frame=f1, after_frame=f2
    )
    assert ok_patch is True and "pixels changed" in reason

    ok_none, _ = verify_action_effect(
        before, after_same, parse_line("click 10 10"), before_frame=f1, after_frame=f1
    )
    assert ok_none is False


def test_brain_pause_resume_and_mid_flight_steer(tmp_path):
    from thezero.act.executor import Executor
    from thezero.act.quartz import DryRunBackend
    from thezero.brain import Brain, BrainConfig
    from thezero.capture.ring import FrameRing
    from thezero.clock import SessionClock
    from thezero.decide.local import LocalDecider
    from thezero.safety.gate import SafetyGate
    from thezero.tasks import TaskStore
    from thezero.types import Frame

    ring = FrameRing(4)
    ring.push(Frame(b"\xff\xd8\xff\xd9", 1280, 800, 0.0, seq=1))
    seen_contexts: list[str] = []

    class SteeringProvider:
        name = "fake:steer"
        coordinate_space = "pixels"

        def __init__(self) -> None:
            self.turn = 0
            self.brain: Brain | None = None

        async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
            self.turn += 1
            seen_contexts.append(messages[1].content)
            if self.turn == 1:
                yield "move 100 100\n"
                assert self.brain is not None
                self.brain.steer("actually click the second result")
                await asyncio.sleep(0.05)
                yield "move 200 200\n"
                return
            yield 'done "steered cleanly"\n'

    prov = SteeringProvider()
    clock = SessionClock()
    tasks = TaskStore(tmp_path / "tasks.sqlite")
    ex = Executor(DryRunBackend(), clock, live=False)
    gate = SafetyGate(LocalDecider(), live=False, confirmations=False)
    brain = Brain(
        provider=prov,
        decider=LocalDecider(),
        ring=ring,
        executor=ex,
        gate=gate,
        clock=clock,
        tasks=tasks,
        config=BrainConfig(dry_run=True, verify_done=False),
    )
    prov.brain = brain

    brain.pause()
    brain.resume()
    res = asyncio.run(brain.run("open first result"))
    tasks.close()

    assert res.status == "done"
    assert res.turns == 2
    assert any("actually click the second result" in c for c in seen_contexts[1:])
    assert any("move 100 100" in c for c in seen_contexts[1:])


def test_live_agent_instant_fast_path(tmp_path, monkeypatch):
    from thezero.config import load_config
    from thezero.desktop import engine, secrets
    from thezero.live import LiveAgent, Resolver
    from thezero.live.fake import FakeLiveBackend
    from thezero.types import Frame

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    cfg = load_config(None, {"provider": "fake:demo", "decider": "local", "data_dir": str(tmp_path)})
    runner = engine.DesktopRunner(
        on_state=lambda _s, _d: None,
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    bridge = engine._DesktopLiveBridge(runner, cfg, live=False)
    bridge.ring.push(Frame(b"\xff\xd8\xff\xd9", 1280, 800, 0.0, seq=1))

    async def run() -> bool:
        backend = FakeLiveBackend(script=[])
        agent = LiveAgent(bridge, backend, Resolver(None, None, bridge.ring.newest), bridge._decider)
        await agent.start()
        try:
            return await agent.try_instant("scroll down", platform="windows")
        finally:
            await agent.close()
            bridge.close()

    try:
        assert asyncio.run(run()) is True
    finally:
        runner.shutdown()


def test_desktop_api_pause_resume_steer_endpoints(tmp_path, monkeypatch):
    from thezero.desktop import app as app_mod
    from thezero.desktop import engine, secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    runner = engine.DesktopRunner(
        on_state=lambda _s, _d: None,
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    dummy = type("O", (), {"root": None, "runner": runner})()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), app_mod._make_handler(dummy))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        for ep in ("pause", "resume"):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/overlay/{ep}", data=b"{}", method="POST")
            with urllib.request.urlopen(req) as resp:
                assert json.loads(resp.read().decode("utf-8"))["ok"] is False  # idle
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/overlay/steer",
            data=json.dumps({"text": "actually stop"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        assert out["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()
        runner.shutdown()


def test_live_audio_player_dbfs_and_adaptive_vad():
    import math
    import struct
    from thezero.audio.tts import LiveAudioPlayer
    from thezero.audio.vad import EnergyVAD

    def tone_pcm(amp: int, ms: int = 120, rate: int = 16000) -> bytes:
        n = rate * ms // 1000
        samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / rate)) for i in range(n)]
        return struct.pack(f"<{len(samples)}h", *samples)

    player = LiveAudioPlayer(rate=24000)
    assert player.recent_dbfs() == -120.0
    # Feed loud output level tracking directly into buffer state without opening hardware stream.
    player._buf.extend(tone_pcm(12000, ms=60, rate=24000))
    player._last_dbfs = -12.0
    player._last_play_t = time.monotonic()

    vad = EnergyVAD(
        rate=16000,
        start_ms=60,
        playback_active=lambda: player.is_playing,
        playback_dbfs=player.recent_dbfs,
    )
    # Quieter than output + 4 dB (-12 + 4 = -8 dBFS) is gated out.
    assert vad.feed(tone_pcm(4000, ms=120)) == []
    # Stronger than speaker level (-3 dBFS) triggers barge-in immediately.
    evs = vad.feed(tone_pcm(28000, ms=120))
    assert any(e.kind == "start" for e in evs)


def test_desktop_live_bridge_verbal_stop_and_sleep(tmp_path, monkeypatch):
    from thezero.config import load_config
    from thezero.desktop import engine, secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    cfg = load_config(None, {"provider": "fake:demo", "decider": "local", "data_dir": str(tmp_path)})
    states: list[tuple[str, str]] = []
    runner = engine.DesktopRunner(
        on_state=lambda s, d: states.append((s, d)),
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    runner._companion_desired_active = True
    bridge = engine._DesktopLiveBridge(runner, cfg, live=False)
    try:
        asyncio.run(bridge.emit("live.transcript", role="user", text="stop", final=True))
        assert bridge._killswitch.stopped is True
        assert any(s == "stopped" for s, _ in states)

        asyncio.run(bridge.emit("live.transcript", role="user", text="go to sleep", final=True))
        assert runner._companion_desired_active is False
        assert any(s == "ambient" for s, _ in states)
    finally:
        bridge.close()
        runner.shutdown()


def test_find_rust_windows_client_returns_none_or_path():
    from thezero.desktop.engine import find_rust_windows_client

    found = find_rust_windows_client()
    assert found is None or found.is_file()
