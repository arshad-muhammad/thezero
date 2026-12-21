"""Phase 7: Real-Time Multimodal Voice Intelligence tests."""

from __future__ import annotations

import asyncio
import sys
import time

from thezero.audio.conversation import (
    ConversationEngine,
    humanize_reply,
    list_voice_providers,
    needs_screen_context,
)
from thezero.audio.tts import InterruptibleSpeaker, split_sentences
from thezero.task_context import TaskStepState


def test_sentence_splitting_and_humanize_reply():
    chunks = split_sentences("Opening Chrome. Searching for React docs! Found three results.")
    assert chunks == ["Opening Chrome.", "Searching for React docs!", "Found three results."]

    noisy = "Clicked button @420,310 hwnd=12345 task_deadbeef. Done."
    clean = humanize_reply(noisy)
    assert "hwnd=" not in clean and "@420,310" not in clean and "task_deadbeef" not in clean
    assert "Done." in clean


def test_on_demand_screen_awareness_and_provider_fallback():
    assert needs_screen_context("What is this?")
    assert needs_screen_context("Read that.")
    assert needs_screen_context("Look at the error on screen")
    assert needs_screen_context("Click the first result")
    assert needs_screen_context("What changed?")
    assert not needs_screen_context("What day is it")
    assert not needs_screen_context("Open Notepad")

    providers = {p["id"]: p for p in list_voice_providers()}
    assert providers["local:offline"]["available"] is True
    assert providers["local:offline"]["requires_key"] is False
    assert "gemini-live:gemini-4-live" in providers
    assert "openai-realtime:gpt-realtime-2.1" in providers

    eng = ConversationEngine()
    fb = eng.select_provider("nonexistent-provider:v9")
    assert fb["fallback"] is True and fb["provider_id"] == "local:offline"


def test_wake_word_pause_resume_idle_timeout_and_consecutive_turns():
    modes: list[str] = []
    eng = ConversationEngine(idle_timeout_s=5.0, allow_cloud_screen=True, on_mode_change=modes.append)

    # Idle without wake word -> ignored cleanly
    miss = asyncio.run(eng.handle_utterance("what day is it", require_wake_in_idle=True, speak=False))
    assert not miss.handled and miss.turn_intent == "awaiting_wake"

    # Wake word activates conversation and runs turn 1
    t1 = asyncio.run(eng.handle_utterance("Hey Zero, what day is it", require_wake_in_idle=True, speak=False))
    assert t1.handled and t1.verified and "Today is" in t1.spoken_reply
    assert t1.screen_attached is False  # no unnecessary screen capture!
    assert eng.mode == "listening"

    # Consecutive follow-up without repeating wake word
    t2 = asyncio.run(eng.handle_utterance("what's today's date", require_wake_in_idle=True, speak=False))
    assert t2.handled and t2.verified and t2.spoken_reply

    # Pause enforces privacy indicator (cloud_screen_allowed=False) and ignores ambient speech
    p = asyncio.run(eng.handle_utterance("pause listening", speak=False))
    assert p.handled and eng.mode == "paused"
    assert eng.privacy_indicator["cloud_screen_allowed"] is False

    ignored = asyncio.run(eng.handle_utterance("open Chrome", speak=False))
    assert not ignored.handled and ignored.turn_intent == "ignored_paused"

    # Explicit resume restores listening
    res = asyncio.run(eng.handle_utterance("resume listening", speak=False))
    assert res.handled and eng.mode == "listening"

    # Idle timeout returns to idle automatically
    eng._last_activity_t = time.monotonic() - 10.0
    assert eng.check_idle_timeout() == "idle"


def test_barge_in_interruption_and_task_sync():
    eng = ConversationEngine()
    eng.operator.context.start_task(
        "Research React",
        [TaskStepState("s1", "Open Chrome"), TaskStepState("s2", "Search React", depends_on=("s1",))],
    )
    eng.activate_hotkey()
    eng._set_mode("speaking")

    # Rapid barge-in interrupts speaking immediately and measures latency
    t_out = asyncio.run(eng.handle_utterance("Stop. Don't continue.", speak=False))
    assert t_out.interrupted is True
    assert t_out.turn_intent == "cancellation"
    assert t_out.latencies.interruption_ms >= 0.0
    assert eng.operator.context.current_task.status == "cancelled"

    # 30 rapid barge-in cycles stay clean & fast
    for _ in range(30):
        eng._set_mode("speaking")
        lat = eng.interrupt(reason="stress_barge_in")
        assert lat >= 0.0 and eng.mode == "listening"


def test_live_windows_sapi_voice_discovery():
    if sys.platform != "win32":
        return
    sp = InterruptibleSpeaker(enabled=False)
    voices = sp.list_voices()
    assert isinstance(voices, list)
    sp.set_rate(2)
    if voices:
        # Select first installed voice cleanly without throwing
        assert sp.set_voice(voices[0].split(" - ")[0]) is True
