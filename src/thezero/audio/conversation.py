"""Phase 7: Real-Time Multimodal Conversation Coordinator.

Unifies TheZero's EXISTING voice, perception, context, and execution components —
does NOT create a second voice stack or duplicate LiveAgent/Gemini Live/OpenAI Realtime:
- `audio.tts.InterruptibleSpeaker` & `LiveAudioPlayer` (sentence streaming + instant barge-in)
- `audio.intent` (`strip_wake_word`, sleep/pause/resume listening mode parsing)
- `operator.DesktopOperator` (Phase 1–6 perception, context, action engine, diagnostics)
- `capture.scene.SceneTracker` (on-demand screen awareness, never blind cloud uploads)
- `diagnostics.DiagnosticsHub` (per-stage latency & interruption metrics)
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..diagnostics import DiagnosticsHub, global_diagnostics
from ..operator import DesktopOperator, OperatorOutcome
from .intent import strip_wake_word
from .tts import InterruptibleSpeaker, LiveAudioPlayer, split_sentences

_SCREEN_REF_RE = re.compile(
    r"\b(?:what\s+is\s+this|read\s+that|read\s+(?:the\s+)?screen|what\s+changed|"
    r"look\s+at\s+(?:the\s+|this\s+)?(?:error|screen|dialog|window)|"
    r"explain\s+what\s+i'?m\s+seeing|on\s+(?:the|my)\s+screen|visible|"
    r"first\s+(?:one|result|link)|second\s+(?:one|result|link)|third\s+(?:one|result|link)|"
    r"compare\s+these|selected\s+file|this\s+page|that\s+button|what'?s\s+open)\b",
    re.I,
)
_SLEEP_RE = re.compile(r"^(?:go\s+to\s+sleep|stop\s+listening|stand\s+by|bye\s+zero)[.!?]*$", re.I)
_PAUSE_MIC_RE = re.compile(r"^(?:pause\s+listening|mute\s+mic(?:rophone)?|stop\s+mic)[.!?]*$", re.I)
_RESUME_MIC_RE = re.compile(r"^(?:resume\s+listening|unmute\s+mic(?:rophone)?|wake\s+up)[.!?]*$", re.I)
_INTERNAL_NOISE_RE = re.compile(
    r"(?:(?<=\s)|^)(?:hwnd=\d+|@\d+,\d+|Traceback \(most recent call last\)|task_[0-9a-f]{8})(?=\s|[.,!?]|$)",
    re.I,
)


def needs_screen_context(text: str) -> bool:
    """Return True only when a user utterance genuinely refers to what is on screen."""
    return bool(_SCREEN_REF_RE.search(text or ""))


def humanize_reply(reply: str, *, max_chars: int = 240) -> str:
    """Strip internal coordinates/IDs/tracebacks so spoken responses stay crisp and natural."""
    clean = " ".join((reply or "").split())
    if not clean:
        return ""
    clean = _INTERNAL_NOISE_RE.sub("", clean)
    clean = re.sub(r"\s+([.,!?])", r"\1", clean)
    clean = " ".join(clean.split()).strip()
    if len(clean) > max_chars:
        sents = split_sentences(clean)
        clean = " ".join(sents[:2]) if sents else clean[:max_chars].rstrip() + "."
    return clean


def list_voice_providers() -> list[dict[str, Any]]:
    """Inspect existing voice/realtime provider availability without hardcoding one backend."""
    return [
        {
            "id": "local:offline",
            "kind": "local",
            "stt": "sapi:local",
            "tts": "sapi:local",
            "streaming_tts": True,
            "barge_in": True,
            "available": True,
            "requires_key": False,
            "notes": "Zero-setup offline path using Windows System.Speech + SAPI.",
        },
        {
            "id": "gemini-live:gemini-4-live",
            "kind": "realtime",
            "streaming_audio": True,
            "barge_in": True,
            "available": bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
            "requires_key": True,
            "module": "thezero.live.gemini",
        },
        {
            "id": "openai-realtime:gpt-realtime-2.1",
            "kind": "realtime",
            "streaming_audio": True,
            "barge_in": True,
            "available": bool(os.environ.get("OPENAI_API_KEY")),
            "requires_key": True,
            "module": "thezero.live.openai",
        },
        {
            "id": "qwen-realtime:qwen3.8-omni-flash-realtime",
            "kind": "realtime",
            "streaming_audio": True,
            "barge_in": True,
            "available": bool(os.environ.get("DASHSCOPE_API_KEY")),
            "requires_key": True,
            "module": "thezero.live.qwen",
        },
    ]


@dataclass(frozen=True)
class TurnLatencies:
    speech_detect_ms: float = 0.0
    stt_ms: float = 0.0
    screen_ms: float = 0.0
    response_ms: float = 0.0
    first_audio_ms: float = 0.0
    interruption_ms: float = 0.0
    total_ms: float = 0.0


@dataclass(frozen=True)
class ConversationOutcome:
    mode: str  # idle | listening | processing | speaking | paused
    spoken_reply: str
    raw_reply: str
    handled: bool
    verified: bool
    interrupted: bool = False
    screen_attached: bool = False
    screen_summary: str = ""
    turn_intent: str = "new_task"
    latencies: TurnLatencies = field(default_factory=TurnLatencies)
    operator_outcome: OperatorOutcome | None = None


class ConversationEngine:
    """Event-driven real-time voice coordinator synced with DesktopOperator & Perception."""

    def __init__(
        self,
        *,
        operator: DesktopOperator | None = None,
        speaker: InterruptibleSpeaker | None = None,
        audio_player: LiveAudioPlayer | None = None,
        diagnostics: DiagnosticsHub | None = None,
        provider_id: str = "local:offline",
        idle_timeout_s: float = 45.0,
        allow_cloud_screen: bool = False,
        on_mode_change: Callable[[str], None] | None = None,
    ) -> None:
        self.operator = operator or DesktopOperator()
        self.speaker = speaker or InterruptibleSpeaker(enabled=False)
        self.audio_player = audio_player
        self.diagnostics = diagnostics or self.operator.diagnostics or global_diagnostics()
        self.provider_id = provider_id
        self.idle_timeout_s = max(5.0, float(idle_timeout_s))
        self.allow_cloud_screen = bool(allow_cloud_screen)
        self.on_mode_change = on_mode_change

        self._mode = "idle"
        self._mic_paused = False
        self._generation = 0
        self._last_activity_t = time.monotonic()
        self._last_interruption_ms = 0.0

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def mic_paused(self) -> bool:
        return self._mic_paused

    @property
    def privacy_indicator(self) -> dict[str, Any]:
        return {
            "mode": self._mode,
            "mic_paused": self._mic_paused,
            "cloud_screen_allowed": self.allow_cloud_screen and not self._mic_paused,
            "provider_id": self.provider_id,
            "speaking": self.speaker.is_speaking or (self.audio_player.is_playing if self.audio_player else False),
        }

    def _set_mode(self, new_mode: str) -> None:
        if new_mode != self._mode:
            self._mode = new_mode
            if self.on_mode_change is not None:
                try:
                    self.on_mode_change(new_mode)
                except Exception:
                    pass

    def activate_hotkey(self) -> str:
        """Activate active conversation mode (respecting explicit mic pause until resumed)."""
        self._mic_paused = False
        self._last_activity_t = time.monotonic()
        self._set_mode("listening")
        return self._mode

    def pause_listening(self) -> str:
        """Pause mic & stop audio immediately; prevents silent cloud audio/screen egress."""
        self.interrupt(reason="mic_paused")
        self._mic_paused = True
        self._set_mode("paused")
        return self._mode

    def resume_listening(self) -> str:
        self._mic_paused = False
        self._last_activity_t = time.monotonic()
        self._set_mode("listening")
        return self._mode

    def check_idle_timeout(self) -> str:
        """Automatically return from active listening to idle after inactivity."""
        if self._mode == "listening" and (time.monotonic() - self._last_activity_t) >= self.idle_timeout_s:
            self._set_mode("idle")
        return self._mode

    def interrupt(self, *, reason: str = "barge_in") -> float:
        """Immediately halt TTS/PCM output, invalidate obsolete generation, and return latency ms."""
        t0 = time.perf_counter()
        self._generation += 1
        self.speaker.stop()
        if self.audio_player is not None:
            self.audio_player.flush()
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        self._last_interruption_ms = latency_ms
        if self._mode == "speaking":
            self._set_mode("listening")
        self.diagnostics.record(
            kind="system",
            name="barge_in",
            status="cancelled",
            duration_ms=latency_ms,
            reason=reason,
        )
        return latency_ms

    def select_provider(self, provider_id: str) -> dict[str, Any]:
        """Switch active voice provider safely; falls back to local:offline when unavailable."""
        providers = {p["id"]: p for p in list_voice_providers()}
        chosen = providers.get(provider_id)
        if chosen and chosen["available"]:
            self.provider_id = provider_id
            return {"ok": True, "provider_id": self.provider_id, "fallback": False}
        self.provider_id = "local:offline"
        return {
            "ok": False,
            "provider_id": self.provider_id,
            "fallback": True,
            "reason": f"provider {provider_id!r} unavailable or missing API key; fell back to local:offline",
        }

    def _capture_screen_if_needed(self, text: str) -> tuple[bool, str, float]:
        if not needs_screen_context(text):
            return False, "", 0.0
        t0 = time.perf_counter()
        snap = self.operator.scene.observe(None, refresh_uia=False).current
        summary = snap.summary()
        screen_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return True, summary, screen_ms

    async def handle_utterance(
        self,
        text: str,
        *,
        require_wake_in_idle: bool = True,
        live: bool = True,
        provider: Any | None = None,
        speech_detect_ms: float = 0.0,
        stt_ms: float = 0.0,
        speak: bool = True,
    ) -> ConversationOutcome:
        """Process one finalized or barge-in utterance with synchronized screen, context & TTS."""
        t_start = time.perf_counter()
        raw = " ".join((text or "").strip().split())
        if not raw:
            return ConversationOutcome(self._mode, "", "", handled=False, verified=False)

        # Privacy: paused mic ignores ambient audio unless explicitly resumed
        if self._mic_paused:
            if _RESUME_MIC_RE.match(raw):
                self.resume_listening()
                return ConversationOutcome(self._mode, "Listening again.", "Listening again.", handled=True, verified=True)
            return ConversationOutcome(
                "paused",
                "",
                "",
                handled=False,
                verified=False,
                turn_intent="ignored_paused",
            )

        # Sleep / pause commands
        if _PAUSE_MIC_RE.match(raw):
            self.pause_listening()
            return ConversationOutcome(self._mode, "Paused listening.", "Paused listening.", handled=True, verified=True)
        if _SLEEP_RE.match(raw):
            self.interrupt(reason="sleep")
            self._set_mode("idle")
            return ConversationOutcome(self._mode, "Going idle.", "Going idle.", handled=True, verified=True)

        # Wake-word gating in idle mode
        cleaned, woke = strip_wake_word(raw)
        if self._mode == "idle" and require_wake_in_idle and not woke:
            return ConversationOutcome("idle", "", "", handled=False, verified=False, turn_intent="awaiting_wake")
        utter = cleaned if woke else raw
        if woke and not utter:
            self._last_activity_t = time.monotonic()
            self._set_mode("listening")
            return ConversationOutcome(self._mode, "Yes?", "Yes?", handled=True, verified=True, turn_intent="wake")

        # Barge-in if speaking or busy
        interrupted = False
        intr_ms = 0.0
        if self.speaker.is_speaking or (self.audio_player is not None and self.audio_player.is_playing) or self._mode == "speaking":
            intr_ms = self.interrupt(reason="user_barge_in")
            interrupted = True

        self._generation += 1
        my_gen = self._generation
        self._last_activity_t = time.monotonic()
        self._set_mode("processing")

        # On-demand screen awareness (never sends unsolicited screenshots)
        screen_attached, screen_summary, screen_ms = self._capture_screen_if_needed(utter)

        # Execute through unified Phase 1–6 DesktopOperator
        t_resp = time.perf_counter()
        op_out = await self.operator.execute_natural(utter, live=live, provider=provider)
        response_ms = round((time.perf_counter() - t_resp) * 1000.0, 2)

        # Discard obsolete reply if user interrupted while processing
        if my_gen != self._generation:
            return ConversationOutcome(
                self._mode,
                "",
                "",
                handled=False,
                verified=False,
                interrupted=True,
                screen_attached=screen_attached,
                screen_summary=screen_summary,
                turn_intent=op_out.turn_intent,
                latencies=TurnLatencies(
                    speech_detect_ms=speech_detect_ms,
                    stt_ms=stt_ms,
                    screen_ms=screen_ms,
                    response_ms=response_ms,
                    interruption_ms=intr_ms,
                    total_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
                ),
            )

        raw_reply = op_out.reply if op_out.handled else ""
        if not raw_reply and screen_attached and screen_summary:
            raw_reply = f"I see {screen_summary}."
        elif not raw_reply:
            raw_reply = "I'm not sure how to do that yet."
        spoken = humanize_reply(raw_reply)

        first_audio_ms = 0.0
        if speak and spoken and self.speaker.enabled:
            self._set_mode("speaking")
            t_audio = time.perf_counter()

            def _mark_first() -> None:
                nonlocal first_audio_ms
                first_audio_ms = round((time.perf_counter() - t_audio) * 1000.0, 2)

            self.speaker.speak_sentences(
                spoken,
                on_first_audio=_mark_first,
                on_done=lambda: self._set_mode("listening") if my_gen == self._generation and not self._mic_paused else None,
            )
        else:
            self._set_mode("listening")

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        lat = TurnLatencies(
            speech_detect_ms=speech_detect_ms,
            stt_ms=stt_ms,
            screen_ms=screen_ms,
            response_ms=response_ms,
            first_audio_ms=first_audio_ms,
            interruption_ms=intr_ms,
            total_ms=total_ms,
        )
        self.diagnostics.record(
            kind="action",
            name="voice_turn",
            correlation_id=op_out.task_id,
            task_id=op_out.task_id,
            action_id=op_out.action_id,
            method=self.provider_id,
            status="verified" if op_out.verified else "executed_unverified",
            verified=op_out.verified,
            duration_ms=total_ms,
            reason=spoken[:120],
        )
        return ConversationOutcome(
            mode=self._mode,
            spoken_reply=spoken,
            raw_reply=raw_reply,
            handled=op_out.handled or (screen_attached and bool(screen_summary)),
            verified=op_out.verified,
            interrupted=interrupted,
            screen_attached=screen_attached,
            screen_summary=screen_summary,
            turn_intent=op_out.turn_intent,
            latencies=lat,
            operator_outcome=op_out,
        )
