"""Continuous real-time voice engine: ambient local VAD, wake-word, global shortcut,
progressive partial STT, adaptive sentence pauses, barge-in, and mic recovery."""

from __future__ import annotations

import asyncio
import ctypes
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import AsyncIterator, Awaitable, Callable

from .hybrid_stt import HybridSTT, TranscriptStabilizer, looks_incomplete
from .intent import ConversationMemory, VoiceIntent, classify_utterance, strip_wake_word
from .sources import CHUNK_MS
from .tts import InterruptibleSpeaker
from .vad import EnergyVAD, VADEvent, rms_dbfs


def mic_amplitude(pcm: bytes) -> float:
    """Normalized 0..1 amplitude for UI waveform visualization."""
    db = rms_dbfs(pcm)
    if db <= -60.0:
        return 0.0
    if db >= -12.0:
        return 1.0
    return round((db + 60.0) / 48.0, 3)


@dataclass
class ConversationVAD:
    """EnergyVAD wrapper with adaptive pause extension for incomplete phrases."""

    rate: int = 16000
    base_hangover_ms: int = 420
    extended_hangover_ms: int = 1100
    vad: EnergyVAD = field(init=False)

    def __post_init__(self) -> None:
        self.vad = EnergyVAD(rate=self.rate, hangover_ms=self.base_hangover_ms)

    def set_incomplete_hint(self, incomplete: bool) -> None:
        self.vad.hangover_ms = self.extended_hangover_ms if incomplete else self.base_hangover_ms

    def feed(self, pcm: bytes, *, emit_speech: bool = True) -> list[VADEvent]:
        events = self.vad.feed(pcm, emit_speech=emit_speech)
        for ev in events:
            if ev.kind == "end":
                self.vad.hangover_ms = self.base_hangover_ms
        return events

    def flush(self) -> list[VADEvent]:
        return self.vad.flush()

    def utterance(self) -> bytes:
        return self.vad.utterance()


def _enqueue_drop_oldest(q: asyncio.Queue[bytes | None], item: bytes | None) -> None:
    """Enqueue an audio chunk inside the event loop without raising QueueFull."""
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        pass


async def resilient_mic_chunks(
    stop_event: threading.Event,
    *,
    rate: int = 16000,
    chunk_ms: int = CHUNK_MS,
    on_status: Callable[[str, str], None] | None = None,
) -> AsyncIterator[tuple[bytes, int]]:
    """Yield live microphone PCM16 chunks, recovering automatically on device changes/disconnects."""
    try:
        import sounddevice as sd
    except ImportError as exc:
        if on_status:
            on_status("error", "Live mic needs voice extra: pip install 'thezero[voice]'")
        raise RuntimeError("live mic needs the voice extra: pip install 'thezero[voice]'") from exc

    blocksize = rate * chunk_ms // 1000
    loop = asyncio.get_running_loop()
    was_recovering = False

    while not stop_event.is_set():
        q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=512)
        stream_error: list[str] = []

        def cb(indata, _frames, _t, status):
            if status and getattr(status, "input_overflow", False):
                pass
            if status and getattr(status, "input_underflow", False):
                pass
            if stop_event.is_set() or loop.is_closed():
                return
            try:
                loop.call_soon_threadsafe(_enqueue_drop_oldest, q, bytes(indata))
            except Exception:
                pass

        try:
            with sd.RawInputStream(
                samplerate=rate,
                channels=1,
                dtype="int16",
                blocksize=blocksize,
                callback=cb,
            ):
                if was_recovering and on_status:
                    on_status("recovered", "Microphone reconnected")
                was_recovering = False
                idle_wait = 0.0
                while not stop_event.is_set():
                    try:
                        chunk = await asyncio.wait_for(q.get(), timeout=0.35)
                        idle_wait = 0.0
                    except asyncio.TimeoutError:
                        idle_wait += 0.35
                        if idle_wait < 2.0:
                            continue
                        # No audio frames arrived in 2.0s -> device may have been unplugged/switched.
                        stream_error.append("Microphone stalled or disconnected")
                        break
                    if chunk is None:
                        break
                    yield chunk, rate
        except Exception as exc:
            msg = str(exc)
            low = msg.lower()
            if "permission" in low or "access" in low or "denied" in low:
                if on_status:
                    on_status("error", "Microphone permission denied. Enable mic access in Windows Privacy settings.")
                await asyncio.sleep(2.5)
                continue
            was_recovering = True
            if on_status:
                on_status("recovering", f"Microphone disconnected ({type(exc).__name__}); reconnecting...")
            await asyncio.sleep(1.5)
            continue

        if stream_error and not stop_event.is_set():
            was_recovering = True
            if on_status:
                on_status("recovering", "Audio device changed or paused; reconnecting mic...")
            await asyncio.sleep(1.0)


def parse_hotkey(spec: str) -> tuple[set[str], str]:
    """Parse hotkey like 'ctrl+space' or 'ctrl+shift+space' into (modifiers, main_key)."""
    parts = [p.strip().lower() for p in (spec or "ctrl+space").split("+") if p.strip()]
    if not parts:
        return {"ctrl"}, "space"
    mods = set()
    main = parts[-1]
    for p in parts[:-1]:
        if p in {"ctrl", "control"}:
            mods.add("ctrl")
        elif p in {"alt", "option"}:
            mods.add("alt")
        elif p == "shift":
            mods.add("shift")
    return mods, main


class GlobalHotkeyMonitor:
    """Listen-only Windows hotkey monitor (no-op off Windows)."""

    def __init__(self, spec: str, on_trigger: Callable[[], None]) -> None:
        self.mods, self.main_key = parse_hotkey(spec)
        self.on_trigger = on_trigger
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tid: int = 0
        self.error: str | None = None

    def update_hotkey(self, spec: str) -> None:
        self.mods, self.main_key = parse_hotkey(spec)

    def start(self) -> "GlobalHotkeyMonitor":
        if sys.platform != "win32" or self._thread is not None:
            return self
        self._thread = threading.Thread(target=self._run, name="thezero-hotkey", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if sys.platform == "win32" and self._tid:
            try:
                ctypes.WinDLL("user32", use_last_error=True).PostThreadMessageW(self._tid, 0x0012, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _run(self) -> None:
        from ..act.interrupt_win import HOOKPROC, KBDLLHOOKSTRUCT, WH_KEYBOARD_LL, WM_KEYDOWN, WM_SYSKEYDOWN, _api

        VK_MAP = {
            "space": 0x20,
            "v": 0x56,
            "k": 0x4B,
            "t": 0x54,
            "f9": 0x78,
            "f10": 0x79,
        }
        user32, kernel32 = _api()
        self._tid = int(kernel32.GetCurrentThreadId())
        held_ctrl = False
        held_alt = False
        held_shift = False
        last_fire = 0.0

        def mod_state(vk: int, down: bool) -> None:
            nonlocal held_ctrl, held_alt, held_shift
            if vk in (0xA2, 0xA3, 0x11):
                held_ctrl = down
            elif vk in (0xA4, 0xA5, 0x12):
                held_alt = down
            elif vk in (0xA0, 0xA1, 0x10):
                held_shift = down

        def hook_fn(code: int, wparam: int, lparam: int) -> int:
            nonlocal last_fire
            if code >= 0 and lparam:
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(info.vkCode)
                is_down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                is_up = wparam in (0x0101, 0x0105)
                if is_down or is_up:
                    mod_state(vk, is_down)
                if is_down and vk == VK_MAP.get(self.main_key, 0x20):
                    # Also consult GetAsyncKeyState as ground truth for modifiers.
                    ctrl_now = held_ctrl or bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                    alt_now = held_alt or bool(user32.GetAsyncKeyState(0x12) & 0x8000)
                    shift_now = held_shift or bool(user32.GetAsyncKeyState(0x10) & 0x8000)
                    ok_ctrl = ("ctrl" in self.mods) == ctrl_now
                    ok_alt = ("alt" in self.mods) == alt_now
                    ok_shift = ("shift" in self.mods) == shift_now
                    if ok_ctrl and ok_alt and ok_shift:
                        now = time.monotonic()
                        if now - last_fire > 0.35:
                            last_fire = now
                            try:
                                self.on_trigger()
                            except Exception:
                                pass
            return user32.CallNextHookEx(None, code, wparam, lparam)

        proc = HOOKPROC(hook_fn)
        hhook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, proc, None, 0)
        if not hhook:
            self.error = f"hotkey hook failed ({ctypes.get_last_error()})"
            return
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(hhook)


@dataclass
class ContinuousVoiceController:
    """Real-time ambient/active voice loop with wake-word, partials, barge-in, and recovery."""

    hybrid_stt: HybridSTT
    speaker: InterruptibleSpeaker | None = None
    memory: ConversationMemory = field(default_factory=ConversationMemory)
    stabilizer: TranscriptStabilizer = field(default_factory=TranscriptStabilizer)
    partial_every_s: float = 1.0
    active_idle_timeout_s: float = 60.0
    wake_word_enabled: bool = True
    start_active: bool = False
    platform: str | None = None
    active_app: Callable[[], str | None] | None = None
    on_state: Callable[[str, str], None] | None = None
    on_level: Callable[[float], None] | None = None
    on_partial: Callable[[str], None] | None = None
    on_intent: Callable[[VoiceIntent], Awaitable[None] | None] | None = None
    on_interrupt: Callable[[], Awaitable[None] | None] | None = None

    mode: str = field(init=False, default="ambient")  # ambient | active | paused
    _last_active_t: float = field(init=False, default=0.0)
    _pending_partial: asyncio.Task | None = field(init=False, default=None)
    _stop: bool = field(init=False, default=False)
    _barge_in_triggered: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        self.mode = "active" if self.start_active else "ambient"
        self._last_active_t = time.monotonic()

    def _emit_state(self, state: str, detail: str) -> None:
        if self.on_state is not None:
            self.on_state(state, detail)

    async def _call(self, cb, *args) -> None:
        if cb is None:
            return
        res = cb(*args)
        if asyncio.iscoroutine(res):
            await res

    def activate(self, reason: str = "Activated") -> None:
        self.mode = "active"
        self._last_active_t = time.monotonic()
        self._emit_state("listening", reason)

    def sleep(self, reason: str = "Ambient listening · say 'TheZero' or press hotkey") -> None:
        self.mode = "ambient"
        self.stabilizer.reset_partial()
        if self.on_partial is not None:
            self.on_partial("")
        self._emit_state("ambient", reason)

    def pause(self, reason: str = "Paused") -> None:
        self.mode = "paused"
        if self.speaker is not None:
            self.speaker.stop()
        self._emit_state("paused", reason)

    def toggle_active(self) -> None:
        if self.speaker is not None and self.speaker.is_speaking:
            self.speaker.stop()
        if self.mode == "active":
            self.sleep("Standing by · ambient listening")
        else:
            self.activate("Active listening · speak naturally")

    def stop(self) -> None:
        self._stop = True
        if self.speaker is not None:
            self.speaker.stop()

    async def run(self, chunks: AsyncIterator[tuple[bytes, int]]) -> None:
        vad: ConversationVAD | None = None
        last_partial_t = 0.0
        accept_partials = False
        in_speech = False

        if self.mode == "active":
            self._emit_state("listening", "Active listening · speak naturally")
        else:
            self._emit_state("ambient", "Ambient listening · say 'TheZero' or press hotkey")

        async def run_partial(pcm: bytes, rate: int) -> None:
            if not accept_partials or self.mode != "active":
                return
            try:
                res = await self.hybrid_stt.transcribe(pcm, rate, allow_cloud=True)
            except Exception:
                return
            if not accept_partials:
                return
            if res.warning:
                self._emit_state("recovering", res.warning)
            if res.text:
                stable = self.stabilizer.accept_partial(res.text)
                if stable and self.on_partial is not None:
                    self.on_partial(stable)
                if vad is not None:
                    vad.set_incomplete_hint(looks_incomplete(res.text))

        async def handle_utterance(pcm: bytes, rate: int) -> None:
            nonlocal accept_partials
            accept_partials = False
            if self._pending_partial is not None:
                if not self._pending_partial.done():
                    self._pending_partial.cancel()
                    await asyncio.gather(self._pending_partial, return_exceptions=True)
                self._pending_partial = None

            if self.mode == "paused":
                return

            # Privacy gate: in ambient mode, NEVER transmit audio to cloud.
            if self.mode == "ambient":
                if not self.wake_word_enabled:
                    return
                res = await self.hybrid_stt.transcribe(pcm, rate, allow_cloud=False)
                if not res.text:
                    return
                remaining, woke = strip_wake_word(res.text)
                if not woke:
                    return
                self._emit_state("wake_detected", "Wake word detected!")
                self.activate("Active listening · speak naturally")
                if not remaining:
                    return
                text = self.stabilizer.accept_final(remaining)
                if not text:
                    return
            else:
                self._emit_state("transcribing", "Transcribing...")
                try:
                    res = await self.hybrid_stt.transcribe(pcm, rate, allow_cloud=True)
                except Exception as exc:
                    self._emit_state("error", f"STT unavailable ({type(exc).__name__}); still listening")
                    await asyncio.sleep(0.1)
                    if self.mode == "active":
                        self._emit_state("listening", "Active listening · try again")
                    return
                if res.warning:
                    self._emit_state("recovering", res.warning)
                elif res.recovered:
                    self._emit_state("listening", "Primary speech engine restored")
                text = self.stabilizer.accept_final(res.text)
                if not text:
                    if self.mode == "active":
                        self._emit_state("listening", "Active listening · speak naturally")
                    return

            if self.on_partial is not None:
                self.on_partial(text)
            self._emit_state("understanding", f"Understanding: {text[:52]}")
            app = self.active_app() if self.active_app is not None else None
            intent = classify_utterance(text, self.memory, platform=self.platform, active_app=app)

            if intent.kind == "interrupt":
                if self.speaker is not None:
                    self.speaker.stop()
                await self._call(self.on_interrupt)
                self._emit_state("paused", "Interrupted")
                if self.mode == "active":
                    self._emit_state("listening", "Stopped · listening for next command")
                return
            if intent.kind == "sleep":
                self.sleep("Standing by · say 'TheZero' or press hotkey")
                return
            if intent.kind == "pause":
                self.pause("Paused · click orb or press hotkey to resume")
                return
            if intent.kind == "resume":
                self.activate("Resumed · listening")
                return
            if intent.kind == "wake":
                self._emit_state("wake_detected", "Yes? Listening...")
                self.activate("Listening...")
                return

            self._last_active_t = time.monotonic()
            self.memory.add_user(intent.text)
            await self._call(self.on_intent, intent)
            if self.mode == "active":
                self._emit_state("listening", "Ready for next command...")

        async for pcm, rate in chunks:
            if self._stop:
                break
            if vad is None:
                vad = ConversationVAD(rate=rate)
            if self.on_level is not None:
                self.on_level(mic_amplitude(pcm))

            if self.mode == "paused":
                continue

            if (
                self.mode == "active"
                and not in_speech
                and self.active_idle_timeout_s > 0
                and (time.monotonic() - self._last_active_t) > self.active_idle_timeout_s
            ):
                self.sleep("Idle timeout · ambient listening")

            now = time.monotonic()
            partial_due = (
                self.mode == "active"
                and accept_partials
                and (self._pending_partial is None or self._pending_partial.done())
                and (now - last_partial_t) >= self.partial_every_s
            )
            for ev in vad.feed(pcm, emit_speech=partial_due):
                if ev.kind == "start":
                    in_speech = True
                    self._last_active_t = now
                    accept_partials = self.mode == "active"
                    last_partial_t = now
                    self.stabilizer.reset_partial()
                    # Immediate barge-in when user starts speaking while TTS is speaking!
                    if self.speaker is not None and self.speaker.is_speaking:
                        self.speaker.stop()
                    if self.mode == "active":
                        self._emit_state("speech_detected", "Hearing speech...")
                elif ev.kind == "speech" and self.mode == "active":
                    last_partial_t = now
                    self._pending_partial = asyncio.create_task(run_partial(ev.pcm, rate))
                elif ev.kind == "end":
                    in_speech = False
                    self._last_active_t = now
                    await handle_utterance(ev.pcm, rate)

        if vad is not None and not self._stop:
            for ev in vad.flush():
                await handle_utterance(ev.pcm, rate)
