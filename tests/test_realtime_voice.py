"""Comprehensive offline tests for TheZero's real-time continuous voice system."""

from __future__ import annotations

import asyncio
import math
import struct
import time

import httpx
import pytest

from thezero.audio.continuous import (
    ContinuousVoiceController,
    ConversationVAD,
    mic_amplitude,
    parse_hotkey,
)
from thezero.audio.hybrid_stt import (
    HybridSTT,
    TranscriptStabilizer,
    looks_incomplete,
    normalize_transcript,
)
from thezero.audio.intent import ConversationMemory, VoiceIntent, classify_utterance, strip_wake_word


def _pcm_tone(duration_ms: int, amp: int = 4000, rate: int = 16000) -> bytes:
    n = rate * duration_ms // 1000
    samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / rate)) for i in range(n)]
    return struct.pack(f"<{len(samples)}h", *samples)


def _pcm_silence(duration_ms: int, rate: int = 16000) -> bytes:
    return b"\x00\x00" * (rate * duration_ms // 1000)


class _StubSTT:
    def __init__(self, name: str, handler):
        self.name = name
        self._handler = handler
        self.calls = 0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.calls += 1
        return await self._handler(pcm, rate, self.calls)


class _FakeSpeaker:
    def __init__(self) -> None:
        self.is_speaking = False
        self.stopped_count = 0

    def stop(self) -> None:
        if self.is_speaking:
            self.stopped_count += 1
        self.is_speaking = False


def test_transcript_stabilizer_and_vad_adaptive_pause():
    assert normalize_transcript("  [BLANK_AUDIO]  Open Chrome  (music) ") == "Open Chrome"
    assert looks_incomplete("open chrome and") is True
    assert looks_incomplete("open chrome") is False

    stab = TranscriptStabilizer(dedup_window_s=3.0)
    assert stab.accept_partial("  open chrome ") == "open chrome"
    assert stab.accept_partial("open chrome") is None
    assert stab.accept_final("Open Chrome", now=10.0) == "Open Chrome"
    assert stab.accept_final("open chrome", now=11.0) is None  # duplicate within window
    assert stab.accept_final("open chrome", now=15.0) == "open chrome"

    vad = ConversationVAD(rate=16000, base_hangover_ms=750, extended_hangover_ms=1350)
    assert vad.vad.hangover_ms == 750
    vad.set_incomplete_hint(True)
    assert vad.vad.hangover_ms == 1350
    assert mic_amplitude(_pcm_silence(30)) == 0.0
    assert mic_amplitude(_pcm_tone(30, amp=12000)) > 0.5


def test_hybrid_stt_local_privacy_failover_and_recovery():
    cloud = _StubSTT("gemini:gemini-3.1-flash-lite", lambda _p, _r, _c: _ok("open youtube"))
    local = _StubSTT("tinyasr:en-es-it-pt", lambda _p, _r, _c: _ok("hey thezero"))

    async def _ok(txt: str) -> str:
        return txt

    # Ambient mode (`allow_cloud=False`) MUST NEVER call cloud STT.
    hybrid_no_local = HybridSTT(primary=cloud, fallback=None, allow_cloud_in_active=True)
    res_ambient = asyncio.run(hybrid_no_local.transcribe(b"\x01\x00" * 160, 16000, allow_cloud=False))
    assert res_ambient.text == ""
    assert cloud.calls == 0

    # Ambient mode with local fallback calls ONLY local fallback.
    hybrid_with_local = HybridSTT(primary=cloud, fallback=local, allow_cloud_in_active=True)
    res_local = asyncio.run(hybrid_with_local.transcribe(b"\x01\x00" * 160, 16000, allow_cloud=False))
    assert res_local.text == "hey thezero"
    assert local.calls == 1
    assert cloud.calls == 0

    # Failover on cloud outage & recovery once primary succeeds again.
    fail_mode = True

    async def flakey(_pcm: bytes, _rate: int, _calls: int) -> str:
        if fail_mode:
            raise httpx.ConnectError("offline")
        return "open github"

    flakey_cloud = _StubSTT("gemini:gemini-3.1-flash-lite", flakey)
    resilient = HybridSTT(
        primary=flakey_cloud,
        fallback=local,
        allow_cloud_in_active=True,
        recovery_interval_s=0.0,
    )
    out1 = asyncio.run(resilient.transcribe(b"\x01\x00" * 160, 16000, allow_cloud=True))
    assert out1.used_fallback is True
    assert out1.text == "hey thezero"
    assert resilient.degraded is True
    assert "switched" in out1.warning.lower() or "switching" in out1.warning.lower()

    fail_mode = False
    out2 = asyncio.run(resilient.transcribe(b"\x01\x00" * 160, 16000, allow_cloud=True))
    assert out2.recovered is True
    assert out2.text == "open github"
    assert resilient.degraded is False


def test_intent_classification_and_conversation_memory():
    assert strip_wake_word("Hey TheZero, open Chrome") == ("open Chrome", True)
    assert strip_wake_word("TheZero") == ("", True)
    assert strip_wake_word("open Notepad") == ("open Notepad", False)

    mem = ConversationMemory()
    # Ambiguous request without context asks for clarification.
    clar = classify_utterance("open", mem, platform="windows")
    assert clar.kind == "clarify"
    assert "open" in clar.clarification.lower()

    # Instant shortcuts with natural phrasing & browser awareness.
    back = classify_utterance("actually, go back", mem, platform="windows", active_app="Google Chrome")
    assert back.kind == "instant"
    assert back.instant_intent is not None and back.instant_intent.kind == "press"

    close_tab = classify_utterance("close that tab", mem, platform="windows", active_app="Microsoft Edge")
    assert close_tab.kind == "instant"
    assert close_tab.instant_intent is not None and close_tab.instant_intent.keys == ("control", "w")

    vol = classify_utterance("turn down the volume", mem, platform="windows")
    assert vol.kind == "instant"
    assert vol.instant_intent is not None and vol.instant_intent.keys == ("volumedown",)

    click_link = classify_utterance("click this link", mem, platform="windows", active_app="Google Chrome")
    assert click_link.kind == "instant"
    assert click_link.instant_intent is not None and click_link.instant_intent.kind == "click"

    # Contextual follow-up references carry forward history.
    mem.last_app = "Google Chrome"
    mem.last_target = "https://news.ycombinator.com"
    mem.add_user("open Chrome and search AI news")
    mem.add_assistant("Opened AI news search results.")

    q = classify_utterance("summarize this page", mem, platform="windows", active_app="Google Chrome")
    assert q.kind == "question"
    assert "Conversation context:" in q.resolved_text
    assert "Active/last app: Google Chrome" in q.resolved_text

    follow = classify_utterance("open the first result", mem, platform="windows", active_app="Google Chrome")
    assert follow.kind == "followup"
    assert "Opened AI news search results." in follow.resolved_text

    assert classify_utterance("stop", mem).kind == "interrupt"
    assert classify_utterance("go to sleep", mem).kind == "sleep"
    assert classify_utterance("pause listening", mem).kind == "pause"


def test_continuous_controller_end_to_end_wake_active_barge_in_and_sleep():
    local_responses = iter(["not for assistant", "Hey TheZero"])
    cloud_responses = iter(
        [
            "open youtube",
            "actually go back",
            "stop",
            "go to sleep",
        ]
    )

    async def local_fn(_pcm, _rate, _calls):
        return next(local_responses, "")

    async def cloud_fn(_pcm, _rate, _calls):
        return next(cloud_responses, "")

    local_stt = _StubSTT("tinyasr:en-es-it-pt", local_fn)
    cloud_stt = _StubSTT("gemini:gemini-3.1-flash-lite", cloud_fn)
    hybrid = HybridSTT(primary=cloud_stt, fallback=local_stt, allow_cloud_in_active=True)

    speaker = _FakeSpeaker()
    states: list[tuple[str, str]] = []
    intents: list[VoiceIntent] = []
    partials: list[str] = []
    interrupts: list[bool] = []
    levels: list[float] = []

    ctrl = ContinuousVoiceController(
        hybrid_stt=hybrid,
        speaker=speaker,  # type: ignore[arg-type]
        partial_every_s=5.0,
        active_app=lambda: "Google Chrome",
        on_state=lambda s, d: states.append((s, d)),
        on_level=lambda lvl: levels.append(lvl),
        on_partial=lambda p: partials.append(p),
        on_intent=lambda it: intents.append(it),
        on_interrupt=lambda: interrupts.append(True),
    )

    def _utterance_chunks(ms_speech: int = 360, ms_silence: int = 900) -> list[bytes]:
        raw = _pcm_tone(ms_speech, amp=6000) + _pcm_silence(ms_silence)
        step = 16000 * 30 // 1000 * 2  # 30 ms PCM16
        return [raw[i : i + step] for i in range(0, len(raw), step) if len(raw[i : i + step]) == step]

    async def feed_all():
        # Utterance 1 (ambient, non-wake): stays ambient, ZERO cloud calls.
        seq1 = _utterance_chunks()
        # Utterance 2 (ambient, wake word "Hey TheZero"): activates session.
        seq2 = _utterance_chunks()
        # Utterance 3 (active command): executes without clicking Start/Stop.
        seq3 = _utterance_chunks()
        # Utterance 4 (active contextual instant command while assistant speaks -> barge-in!).
        seq4 = _utterance_chunks()
        # Utterance 5 ("stop") + Utterance 6 ("go to sleep").
        seq5 = _utterance_chunks()
        seq6 = _utterance_chunks()

        async def gen():
            for chunk in seq1:
                yield chunk, 16000
            for chunk in seq2:
                yield chunk, 16000
            for chunk in seq3:
                yield chunk, 16000
            # Assistant starts speaking right before utterance 4 begins!
            speaker.is_speaking = True
            for chunk in seq4:
                yield chunk, 16000
            for chunk in seq5:
                yield chunk, 16000
            for chunk in seq6:
                yield chunk, 16000

        await ctrl.run(gen())

    asyncio.run(feed_all())

    assert len(levels) > 10
    assert local_stt.calls == 2
    assert any(s == "wake_detected" for s, _ in states)
    assert any(it.kind == "instant" and it.text == "open youtube" for it in intents), intents
    assert any(it.kind == "instant" and "go back" in it.text for it in intents), intents
    assert speaker.stopped_count >= 1
    assert interrupts == [True]
    assert ctrl.mode == "ambient"


def test_parse_hotkey_variants():
    assert parse_hotkey("ctrl+space") == ({"ctrl"}, "space")
    assert parse_hotkey("ctrl+shift+alt+k") == ({"ctrl", "shift", "alt"}, "k")
    assert parse_hotkey("f9") == (set(), "f9")
    assert parse_hotkey("alt+space") == ({"alt"}, "space")
    assert parse_hotkey("") == ({"ctrl"}, "space")


def test_desktop_runner_voice_intents_and_barge_in(tmp_path, monkeypatch):
    from thezero.desktop import engine, secrets

    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    secrets.save_settings({"provider": "fake:demo", "decider": "local", "mode": "dry-run"})

    states: list[tuple[str, str]] = []
    answers: list[str] = []
    partials: list[str] = []

    runner = engine.DesktopRunner(
        on_state=lambda s, d: states.append((s, d)),
        on_answer=lambda a: answers.append(a),
        on_confirm=lambda _p: True,
        on_partial=lambda p: partials.append(p),
    )

    # Clarify intent replies directly without running Brain.
    clar = classify_utterance("open", runner.memory, platform="windows")
    runner._handle_voice_intent(clar)
    assert any("open" in a.lower() for a in answers)

    # Instant command executes cleanly & records target in conversation memory.
    inst = classify_utterance("open YouTube", runner.memory, platform="windows")
    runner._handle_voice_intent(inst)
    deadline = time.monotonic() + 5.0
    while runner.busy and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not runner.busy
    assert any(s == "done" for s, _ in states), states

    # Interrupt stops any active state cleanly.
    runner._handle_voice_intent(VoiceIntent("interrupt", "stop", "stop"))
    assert states[-1][0] == "stopped"


def test_enqueue_drop_oldest_never_raises_queue_full():
    from thezero.audio.continuous import _enqueue_drop_oldest

    async def check():
        q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=3)
        for i in range(6):
            _enqueue_drop_oldest(q, bytes([i]))
        items = [q.get_nowait() for _ in range(3)]
        assert items == [b"\x03", b"\x04", b"\x05"]

    asyncio.run(check())


def test_noise_rejection_adaptive_pause_and_hallucination_filter():
    from thezero.audio.utterance import is_hallucination_or_filler
    from thezero.audio.vad import is_speech_like

    # 1. Low-frequency desk thump (high crest + very low ZCR) is rejected.
    n = 1600
    thump_samples = [0] * n
    thump_samples[100] = 18000
    thump_samples[101] = 16000
    thump_samples[102] = 12000
    thump_samples[103] = 8000
    for i in range(104, 140):
        thump_samples[i] = 200
    thump = struct.pack(f"<{n}h", *thump_samples)
    assert is_speech_like(thump) is False

    # 2. Short noise burst (< min_speech_ms) does not emit an utterance `end`.
    cvad = ConversationVAD(rate=16000, start_ms=120, min_speech_ms=260, base_hangover_ms=300)
    raw = _pcm_tone(180, amp=6000) + _pcm_silence(500)
    step = 16000 * 30 // 1000 * 2
    ends = []
    for i in range(0, len(raw), step):
        ends.extend(e for e in cvad.feed(raw[i : i + step]) if e.kind == "end")
    assert ends == []

    # 3. ConversationVAD waits longer by default (850 ms base, 1800 ms incomplete).
    defaults = ConversationVAD()
    assert defaults.base_hangover_ms >= 850
    assert defaults.extended_hangover_ms >= 1800
    assert defaults.start_ms >= 180

    # 4. Incomplete filler & action verb partials extend pause timer.
    for phrase in ("open", "open chrome uh", "search for um", "move notepad...", "click"):
        assert looks_incomplete(phrase) is True, phrase

    # 5. Hallucinations & stray fillers are ignored, real commands never blocked.
    for garbage in (
        "Thanks for watching.",
        "Please subscribe!",
        "um",
        "uh hmm",
        "yeah",
        "okay",
        "you",
        "[BLANK_AUDIO]",
        "...",
        "a",
    ):
        assert is_hallucination_or_filler(garbage) is True, garbage
        it = classify_utterance(garbage, ConversationMemory(), platform="windows")
        assert it.kind == "ignore", (garbage, it)

    for real in ("open Chrome", "next tab", "stop", "undo that", "mute", "summarize this page"):
        assert is_hallucination_or_filler(real) is False, real
        it = classify_utterance(real, ConversationMemory(), platform="windows")
        assert it.kind != "ignore", (real, it)


def test_continuous_controller_ignores_hallucinations_without_executing():
    cloud = _StubSTT(
        "gemini:gemini-3.1-flash-lite",
        lambda _p, _r, c: asyncio.sleep(0, result="Thanks for watching." if c == 1 else "open notepad"),
    )
    hybrid = HybridSTT(primary=cloud, fallback=None, allow_cloud_in_active=True)
    intents: list[VoiceIntent] = []

    ctrl = ContinuousVoiceController(
        hybrid_stt=hybrid,
        start_active=True,
        partial_every_s=5.0,
        on_intent=lambda it: intents.append(it),
    )

    def _utt():
        raw = _pcm_tone(360, amp=6000) + _pcm_silence(950)
        step = 16000 * 30 // 1000 * 2
        return [raw[i : i + step] for i in range(0, len(raw), step) if len(raw[i : i + step]) == step]

    async def gen():
        for chunk in _utt() + _utt():
            yield chunk, 16000

    asyncio.run(ctrl.run(gen()))
    # First utterance ("Thanks for watching.") MUST be dropped silently.
    assert len(intents) == 1
    assert intents[0].text == "open notepad"
    assert all("thanks for watching" not in t.text.lower() for t in ctrl.memory.turns)
