"""Background agent, live companion bridge, and microphone runner for TheZero Desktop."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import instant
from .._win32 import ensure_dpi_aware
from ..act.executor import Executor
from ..act.focus import make_windows_front_app
from ..act.interrupt import UserInputMonitor
from ..act.ledger import ActionLedger
from ..act.quartz import DryRunBackend
from ..act.windows import WindowsBackend
from ..act.windows_uia import element_chain, foreground_elements
from ..app_notes import AppNotes
from ..audio.continuous import (
    ContinuousVoiceController,
    GlobalHotkeyMonitor,
    mic_amplitude,
    resilient_mic_chunks,
)
from ..audio.hybrid_stt import HybridSTT, discover_local_stt, is_local_spec
from ..audio.intent import ConversationMemory, VoiceIntent, classify_utterance, strip_wake_word
from ..audio.stt import make_stt
from ..audio.tts import InterruptibleSpeaker, LiveAudioPlayer
from ..audio.utterance import is_stop
from ..audio.vad import rms_dbfs
from ..brain import Brain, BrainConfig
from ..capture.backends import make_backend as make_capture_backend
from ..capture.capturer import Capturer
from ..capture.displays import cursor_position, pick_display
from ..capture.gate import ChangeGate
from ..capture.ring import FrameRing
from ..capture.scene import SceneTracker, process_resource_usage, verify_action_effect
from ..clock import SessionClock
from ..commands import Command, describe_command, parse_line
from ..config import Config, load_config, split_spec
from ..decide import get_decider
from ..elements import ElementStore
from ..live import LiveAgent, ProviderGrounder, Resolver, make_backend as make_live_backend
from ..live.agent import voiced
from ..live.base import resample_pcm16
from ..providers import get_provider
from ..providers._http import aclose_all
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..tasks import TaskStore
from ..telemetry import Telemetry
from . import secrets as _secrets
from .secrets import apply_keys_to_env, load_settings, save_settings


def record_mic_until(stop_event: threading.Event, rate: int = 16000, max_seconds: float = 20.0) -> tuple[bytes, int]:
    """Capture 16 kHz mono PCM from the default microphone until `stop_event` is set."""
    import sounddevice as sd

    chunks: list[bytes] = []
    started = time.monotonic()

    def callback(indata, _frames, _time_info, _status):
        chunks.append(bytes(indata))

    with sd.RawInputStream(samplerate=rate, channels=1, dtype="int16", blocksize=1024, callback=callback):
        while not stop_event.is_set() and (time.monotonic() - started) < max_seconds:
            stop_event.wait(0.05)
    return b"".join(chunks), rate


def _active_window_app() -> str:
    """Return a best-effort app name for the current foreground window on Windows."""
    if sys.platform != "win32":
        return ""
    from ..capture.scene import _win32_foreground_details

    _hwnd, _pid, app_name, title, _cls = _win32_foreground_details()
    return app_name or title


def _cursor_xy() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    ensure_dpi_aware()
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def find_rust_windows_client() -> Path | None:
    """Locate a compiled `freefall-windows` Rust client binary if available."""
    import shutil

    if sys.platform != "win32":
        return None
    which = shutil.which("freefall-windows.exe") or shutil.which("freefall-windows")
    if which:
        return Path(which)
    repo_root = Path(__file__).resolve().parents[3]
    for rel in (
        "clients/target/release/freefall-windows.exe",
        "clients/target/debug/freefall-windows.exe",
    ):
        cand = repo_root / rel
        if cand.is_file():
            return cand
    return None


def _screen_size() -> tuple[int, int]:
    if sys.platform == "win32":
        import ctypes

        ensure_dpi_aware()
        user32 = ctypes.windll.user32
        w = int(user32.GetSystemMetrics(0) or 1920)
        h = int(user32.GetSystemMetrics(1) or 1080)
        if w > 0 and h > 0:
            return w, h
    return 1920, 1080


class _WindowsElementStore(ElementStore):
    """On-demand Windows UIA ElementStore synced to each FrameRing frame."""

    def __init__(self, ring: FrameRing, tracker: SceneTracker) -> None:
        super().__init__()
        self._ring = ring
        self._tracker = tracker

    def _refresh_sync(self, seq: int, width: int, height: int) -> None:
        frame = self._ring.newest()
        if frame is None or frame.width != width or frame.height != height:
            return
        self._tracker.observe(frame, refresh_uia=True)
        if self._tracker.last_table is not None and self._tracker.last_table.fits(width, height):
            self.put(self._tracker.last_table)

    async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.3):
        t = self.for_frame(width, height)
        if sys.platform == "win32" and (t is None or t.frame_seq < seq):
            try:
                await asyncio.to_thread(self._refresh_sync, seq, width, height)
            except Exception:
                pass
        return self.for_frame(width, height)


_STEER_PREFIX = (
    "actually",
    "wait",
    "instead",
    "no,",
    "no ",
    "skip",
    "don't ",
    "do not ",
    "change ",
    "redirect",
    "use the ",
    "click the ",
    "pick ",
)


def _looks_like_steer(text: str, intent_kind: str = "task") -> bool:
    if intent_kind == "followup":
        return True
    low = (text or "").strip().lower()
    return any(low.startswith(p) for p in _STEER_PREFIX)


class _DesktopLiveBridge:
    """In-process Session adapter connecting `LiveAgent` to `DesktopRunner`."""

    def __init__(self, runner: "DesktopRunner", cfg: Config, *, live: bool) -> None:
        self.runner = runner
        self.cfg = cfg
        self.live_mode = live
        self.clock = runner._warm_clock or SessionClock()
        self.ring = runner._warm_ring or FrameRing(cfg.ring_size)
        self.tasks = TaskStore(Path(cfg.data_dir) / "tasks.sqlite", session="desktop-live")
        self.scene = SceneTracker()
        self.ledger = runner.ledger
        self.elements = _WindowsElementStore(self.ring, self.scene)
        self.live: LiveAgent | None = None
        self.job: asyncio.Task | None = None
        self.frames_held = None
        self._turn_lock = asyncio.Lock()
        self._acting_busy = False
        self._killswitch = KillSwitch()
        self._decider = get_decider(cfg.decider, cfg)
        backend = (WindowsBackend() if sys.platform == "win32" else DryRunBackend()) if live else DryRunBackend()
        from ..act import windows_layout

        cur_settings = load_settings()
        show_cursor = bool(cur_settings.get("visible_cursor", True))
        windows_layout.set_visible_cursor(show_cursor)
        windows_layout.set_cursor_speed(str(cur_settings.get("cursor_speed", "natural")))
        self._executor = Executor(backend, self.clock, self._killswitch, live=live)
        self._executor.glide_cursor = live and show_cursor

        async def _confirm(cmd: Command, verdict: Verdict) -> bool:
            prompt = f"{describe_command(cmd)} ({verdict.reason})"
            runner._emit_state("confirming", prompt)
            return await asyncio.to_thread(runner.on_confirm, prompt)

        self._gate = SafetyGate(
            self._decider,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            mode=cfg.risk_check,
            confirm=_confirm,
            live=live,
            confirmations=cfg.confirmations,
            fast_path=cfg.risk_fast_path,
        )

    def scene_summary(self, frame=None) -> str:
        delta = self.scene.observe(frame or self.ring.newest(), refresh_uia=False)
        return delta.current.summary()

    @contextlib.contextmanager
    def live_turn(self):
        if self._acting_busy or (self.job is not None and not self.job.done()):
            yield False
            return
        self._acting_busy = True
        try:
            yield True
        finally:
            self._acting_busy = False

    async def live_act(self, lines: list[str]) -> list[str]:
        out: list[str] = []
        frame = self.ring.newest()
        async with self._turn_lock:
            for line in lines:
                try:
                    cmd = parse_line(
                        line,
                        width=frame.width if frame else None,
                        height=frame.height if frame else None,
                    )
                except Exception as exc:
                    out.append(f"{line} (error: {exc})")
                    break
                if not hasattr(cmd, "verb"):
                    out.append(f"{line} (error: {getattr(cmd, 'reason', 'rejected')})")
                    break
                if cmd.verb in {"clear", "box", "highlight", "circle", "ellipse", "line", "arrow", "stroke", "step", "label", "card", "text", "pen", "marker", "erase", "answer"}:
                    if cmd.verb == "answer" and cmd.args.get("text"):
                        self.runner._emit_answer(str(cmd.args["text"]))
                    ink = getattr(self.runner, "_ink", None)
                    if ink is not None:
                        if cmd.verb == "clear":
                            ink.clear()
                        elif cmd.verb in {"box", "highlight", "circle", "arrow", "label", "text", "answer"}:
                            ink.draw(cmd.verb, cmd.args)
                    out.append(f"{line} (ok)")
                    continue
                ax = element_chain(cmd.args["x"], cmd.args["y"]) if sys.platform == "win32" and "x" in cmd.args and "y" in cmd.args else None
                before_snap = self.scene.observe(frame, refresh_uia=False).current
                if self.live_mode:
                    dup, _prev, dup_reason = self.ledger.is_duplicate(cmd, scene=before_snap)
                    if dup:
                        rec = self.ledger.begin(cmd, task_id="live", scene=before_snap)
                        self.ledger.mark_skipped_duplicate(rec, dup_reason)
                        out.append(f"{line} (skipped_duplicate · {dup_reason})")
                        continue
                verdict = await self._gate.assess(cmd, frame, "live voice command")
                fin = await self._gate.finalize(cmd, verdict)
                if fin.action != "allow":
                    out.append(f"{line} (denied: {fin.reason})")
                    break
                rec = self.ledger.begin(cmd, task_id="live", scene=before_snap)
                changes_before = getattr(self.ring, "changes", 0)
                t0 = time.perf_counter()
                res = await self._executor.execute(cmd, frame)
                exec_ms = (time.perf_counter() - t0) * 1000.0
                self.ledger.mark_executed(rec, result=res.opened_app or "ok", exec_ms=exec_ms, error=res.error)
                if res.error:
                    out.append(f"{line} (error: {res.error})")
                    break
                ver_t0 = time.perf_counter()
                after_frame = self.ring.newest()
                after_snap = self.scene.observe(after_frame, refresh_uia=self.live_mode).current
                changes_after = getattr(self.ring, "changes", 0)
                verified, v_reason = verify_action_effect(
                    before_snap,
                    after_snap,
                    cmd,
                    ring_changes_before=changes_before,
                    ring_changes_after=changes_after,
                    before_frame=frame,
                    after_frame=after_frame,
                )
                ver_ms = (time.perf_counter() - ver_t0) * 1000.0
                self.ledger.mark_verified(
                    rec,
                    passed=verified,
                    detail=v_reason,
                    verify_ms=ver_ms,
                    diagnosis="" if verified else v_reason,
                    after_scene=after_snap,
                )
                if self.live_mode and not verified:
                    out.append(f"{line} (unverified: {v_reason})")
                    break
                suffix = f"ok · {v_reason}" if verified and self.live_mode else "ok"
                out.append(f"{line} ({suffix})")
                if ax:
                    self.runner._emit_state("acting", f"{cmd.verb} {ax[0].label()[:40]}")
        return out

    async def emit(self, event: str, **fields: Any) -> None:
        if event == "live.transcript":
            role = fields.get("role", "")
            text = str(fields.get("text") or "").strip()
            final = bool(fields.get("final", False))
            if role == "user":
                self.runner._emit_partial(text)
                if final and text:
                    self.runner._remember_user(text)
                    if is_stop(text):
                        self.runner._live_player.flush()
                        await self.stop()
                        self.runner._emit_answer("Stopped.")
                        self.runner._emit_state("stopped", "Stopped")
                    else:
                        intent = classify_utterance(text, self.runner.memory, platform="windows")
                        if intent.kind in {"sleep", "pause"}:
                            self.runner._live_player.flush()
                            self.runner._companion_desired_active = False
                            self.runner._emit_state("ambient", "Standing by · ambient listening")
            elif role == "agent" and text:
                self.runner._emit_answer(text)
                if final:
                    self.runner.memory.add_assistant(text)
        elif event == "live.activity":
            who = fields.get("who")
            if who == "user" and fields.get("active"):
                self.runner._live_player.flush()
                self.runner._emit_state("speech_detected", "Hearing speech...")
            elif who == "agent" and fields.get("interrupted"):
                self.runner._live_player.flush()
        elif event == "say":
            text = str(fields.get("text") or "").strip()
            if text:
                self.runner._emit_answer(text)

    async def emit_media(self, kind: int, payload: bytes) -> None:
        if kind == 3 and payload and self.runner.speaker.enabled:
            self.runner._live_player.write(payload)

    async def ax_snapshot(self) -> dict[str, Any] | None:
        if sys.platform != "win32":
            return None
        frame = self.ring.newest()
        if frame is None:
            return None
        els = await asyncio.to_thread(
            foreground_elements,
            frame_width=frame.width,
            frame_height=frame.height,
        )
        return {"elements": els} if els else None

    def describe(self, t) -> dict[str, Any]:
        if t is None:
            return {"task_id": 0, "title": "", "state": "done", "notes": []}
        return {
            "task_id": t.id,
            "title": t.title,
            "state": t.status,
            "notes": self.tasks.notes(t.id),
        }

    async def publish_tasks(self) -> None:
        return None

    async def start(self, text: str, *, user: bool = False) -> dict[str, Any]:
        if self.job is not None and not self.job.done():
            raise ValueError("a delegated task is already running")
        req = self.tasks.add(text, activate=True)
        self.job = asyncio.create_task(self.runner._execute_task(self.cfg, text, display_text=text))
        return {"task_id": req.id, "state": "running"}

    async def stop(self) -> None:
        self._killswitch.trigger("live task stop")
        if self.job is not None and not self.job.done():
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)

    async def live_stop(self, disconnected: bool = False) -> None:
        agent, self.live = self.live, None
        if agent is not None:
            await agent.close()
        self.runner._live_player.flush()
        if disconnected:
            self.runner._emit_state("recovering", "Live companion disconnected; standing by")

    def close(self) -> None:
        self._executor.release_all()
        self.tasks.close()


class DesktopRunner:
    """Runs continuous voice control, instant commands, live companion, and Brain execution."""

    def __init__(
        self,
        *,
        on_state: Callable[[str, str], None],
        on_answer: Callable[[str], None],
        on_confirm: Callable[[str], bool],
        on_level: Callable[[float], None] | None = None,
        on_partial: Callable[[str], None] | None = None,
    ) -> None:
        self.on_state = on_state
        self.on_answer = on_answer
        self.on_confirm = on_confirm
        self.on_level = on_level or (lambda _lvl: None)
        self.on_partial = on_partial or (lambda _txt: None)
        self._lock = threading.Lock()
        self._exec_lock = threading.Lock()
        self._active_killswitch: KillSwitch | None = None
        self._active_gate: SafetyGate | None = None
        self._active_brain: Brain | None = None
        self._active_brain_loop: asyncio.AbstractEventLoop | None = None
        self._task_state: str = "idle"
        self._busy = False
        self._task_gen = 0
        self._task_future: concurrent.futures.Future[Any] | None = None
        self._task_thread: threading.Thread | None = None
        self.memory = ConversationMemory(max_turns=8, persist_path=_secrets._state_dir() / "companion_memory.json")
        self.ledger = ActionLedger()
        self.scene = SceneTracker()
        from ..recent_names import RecentNames

        self.recent_names = RecentNames(_secrets._state_dir() / "recent_names.json")
        from ..memory_store import MemoryStore
        from ..reminders import ReminderStore
        from ..shortcuts import ShortcutStore
        from .ink import HighlightOverlay

        self.shortcuts = ShortcutStore(_secrets._state_dir() / "shortcuts.sqlite")
        self.memory_store = MemoryStore(_secrets._state_dir() / "memories.sqlite")
        from ..routine_store import RoutineStore

        self.routine_store = RoutineStore(_secrets._state_dir() / "routines.sqlite")
        from ..context_tracker import ActionHistory

        self.history = ActionHistory()
        self.reminders = ReminderStore(
            _secrets._state_dir() / "reminders.sqlite",
            on_fire=self._on_reminder_fire,
        ).start()
        self._ink = HighlightOverlay()
        self._perf: dict[str, Any] = {
            "fast_count": 0,
            "fast_ms_total": 0.0,
            "shortcut_count": 0,
            "compound_count": 0,
            "brain_count": 0,
            "brain_ms_total": 0.0,
            "last_route": "idle",
            "last_ms": 0.0,
        }
        if sys.platform == "win32":
            try:
                from ..act import app_launch

                app_launch.warm()
            except Exception:
                pass

        # Unified persistent asyncio runtime loop shared across voice, live companion, and Brain tasks.
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None

        # Event subscribers (e.g., Control Center SSE / Web Portal).
        self._sub_lock = threading.Lock()
        self._subscribers: list[Callable[[dict[str, Any]], None]] = []
        self._last_state: tuple[str, str] = ("idle", "Ready")
        self._last_answer: str = ""
        self._last_partial: str = ""

        settings = load_settings()
        self.speaker = InterruptibleSpeaker(enabled=bool(settings.get("speak_replies", False)))
        self._live_player = LiveAudioPlayer(rate=24_000)
        self._live_player.set_enabled(bool(settings.get("speak_replies", False)))
        self._voice_stop: threading.Event | None = None
        self._voice_future: concurrent.futures.Future[Any] | None = None
        self._voice_controller: ContinuousVoiceController | None = None
        self._hotkey_monitor: GlobalHotkeyMonitor | None = None
        self._voice_state = "idle"
        self._warm_ring: FrameRing | None = None
        self._warm_capturer: Capturer | None = None
        self._warm_clock: SessionClock | None = None
        self._live_bridge: _DesktopLiveBridge | None = None
        self._live_active = False

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and not self._loop.is_closed() and self._loop_thread is not None and self._loop_thread.is_alive():
                return self._loop
            ready = threading.Event()
            holder: list[asyncio.AbstractEventLoop] = []

            def run_loop() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                holder.append(loop)
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    try:
                        loop.run_until_complete(aclose_all())
                    except Exception:
                        pass
                    loop.close()

            t = threading.Thread(target=run_loop, name="thezero-async", daemon=True)
            t.start()
            ready.wait(timeout=2.0)
            self._loop = holder[0]
            self._loop_thread = t
            return self._loop

    def _submit_coro(self, coro) -> concurrent.futures.Future[Any]:
        loop = self._ensure_loop()
        return asyncio.run_coroutine_threadsafe(coro, loop)

    def subscribe_events(self, cb: Callable[[dict[str, Any]], None]) -> None:
        with self._sub_lock:
            self._subscribers.append(cb)

    def unsubscribe_events(self, cb: Callable[[dict[str, Any]], None]) -> None:
        with self._sub_lock:
            self._subscribers = [s for s in self._subscribers if s is not cb]

    def _on_reminder_fire(self, _rid: str, text: str) -> None:
        msg = f"Reminder: {text}"
        self._emit_answer(msg)
        self._emit_state("done", msg[:80])
        self._speak_text(msg)

    def _record_perf(self, route: str, ms: float) -> None:
        self._perf["last_route"] = route
        self._perf["last_ms"] = round(max(0.0, ms), 1)
        if route == "fast":
            self._perf["fast_count"] += 1
            self._perf["fast_ms_total"] += ms
        elif route == "shortcut":
            self._perf["shortcut_count"] += 1
            self._perf["fast_count"] += 1
            self._perf["fast_ms_total"] += ms
        elif route == "compound":
            self._perf["compound_count"] += 1
        elif route == "brain":
            self._perf["brain_count"] += 1
            self._perf["brain_ms_total"] += ms

    def snapshot(self) -> dict[str, Any]:
        last_scene = self.scene.last
        fast_n = int(self._perf["fast_count"])
        brain_n = int(self._perf["brain_count"])
        sc_stats = self.shortcuts.stats()
        return {
            "state": self._last_state[0],
            "detail": self._last_state[1],
            "partial": self._last_partial,
            "answer": self._last_answer,
            "busy": self._busy,
            "task_state": self._task_state,
            "task_context": self.memory.task_context.to_dict(),
            "live_companion": self._live_active,
            "metrics": {
                **self.ledger.metrics(),
                "uia_ms": last_scene.uia_ms if last_scene else 0.0,
                "capture_ms": last_scene.capture_ms if last_scene else 0.0,
                "ocr_ms": last_scene.ocr_ms if last_scene else 0.0,
                "fast_count": fast_n,
                "fast_avg_ms": round(self._perf["fast_ms_total"] / max(1, fast_n), 1) if fast_n else 0.0,
                "brain_count": brain_n,
                "brain_avg_ms": round(self._perf["brain_ms_total"] / max(1, brain_n), 1) if brain_n else 0.0,
                "compound_count": int(self._perf["compound_count"]),
                "shortcut_templates": sc_stats["templates"],
                "shortcut_hits": sc_stats["hits"],
                "memories_count": len(self.memory_store.list_active(limit=200)),
                "reminders_pending": len(self.reminders.list_pending(limit=200)),
                "last_route": self._perf["last_route"],
                "last_ms": self._perf["last_ms"],
                **process_resource_usage(),
            },
        }

    def _publish(self, kind: str, **data: Any) -> None:
        ev = {"type": kind, "t": time.time(), **data}
        with self._sub_lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(ev)
            except Exception:
                pass

    def _emit_state(self, state: str, detail: str) -> None:
        self._last_state = (state, detail)
        self.on_state(state, detail)
        self._publish("state", state=state, detail=detail, busy=self._busy)

    def _emit_answer(self, text: str) -> None:
        self._last_answer = text
        self.on_answer(text)
        self._publish("answer", text=text)

    def _emit_partial(self, text: str) -> None:
        self._last_partial = text
        self.on_partial(text)
        self._publish("partial", text=text)

    def _remember_user(self, text: str) -> None:
        """Record a user utterance once even across controller + runner callbacks."""
        clean = (text or "").strip()
        if not clean:
            return
        last = self.memory.turns[-1] if self.memory.turns else None
        if last is not None and last.role == "user" and last.text == clean and (time.monotonic() - last.t) < 3.0:
            return
        self.memory.add_user(clean)

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def voice_mode(self) -> str:
        return str(load_settings().get("voice_mode", "continuous"))

    def set_confirmations(self, enabled: bool) -> None:
        gate = self._active_gate
        if gate is not None:
            gate.confirmations = enabled
        if self._live_bridge is not None:
            self._live_bridge._gate.confirmations = enabled

    def set_speak_replies(self, enabled: bool) -> None:
        save_settings({"speak_replies": bool(enabled)})
        self.speaker.set_enabled(bool(enabled))
        self._live_player.set_enabled(bool(enabled))
        if self._live_bridge is not None and self._live_bridge.live is not None:
            self._live_bridge.live.speak = bool(enabled)
        if not enabled:
            self.speaker.stop()
            self._live_player.flush()

    def _speak_text(self, text: str) -> None:
        if not text or not self.speaker.enabled or self._live_active:
            return
        self._emit_voice_state("speaking", text[:60])
        self.speaker.speak(text, on_done=self._restore_listening_state)

    def _restore_listening_state(self) -> None:
        ctrl = self._voice_controller
        if ctrl is None:
            return
        if ctrl.mode == "active":
            self._emit_state("listening", "Active listening · speak naturally")
        elif ctrl.mode == "paused":
            self._emit_state("paused", "Mic paused")
        else:
            self._emit_state("ambient", "Ambient listening · say 'TheZero' or press hotkey")

    def _emit_voice_state(self, state: str, detail: str) -> None:
        self._voice_state = state
        # Don't let passive ambient/listening ticks overwrite an active Brain status.
        if self._busy and state in {"ambient", "listening"}:
            return
        self._emit_state(state, detail)

    def start_voice_session(self, *, start_active: bool = False) -> None:
        """Start continuous ambient/active listening + global shortcut monitor."""
        self.stop_voice_session()
        settings = load_settings()
        speak_on = bool(settings.get("speak_replies", False))
        self.speaker.set_enabled(speak_on)
        self._live_player.set_enabled(speak_on)

        hotkey = str(settings.get("hotkey") or "ctrl+space").strip()
        if hotkey:
            try:
                self._hotkey_monitor = GlobalHotkeyMonitor(hotkey, self.toggle_voice_active).start()
            except Exception:
                self._hotkey_monitor = None

        cfg = self._build_config()
        self._ensure_warm_capture(cfg)

        if str(settings.get("voice_mode", "continuous")).lower() == "manual":
            self._emit_state("idle", "Manual mode · click orb to speak")
            return

        companion_mode = str(settings.get("companion_mode", "standard")).lower()
        allow_cloud = bool(settings.get("allow_cloud_stt", False))
        local_fallback = discover_local_stt(cfg)
        primary = None
        if allow_cloud and not is_local_spec(cfg.stt):
            try:
                primary = make_stt(cfg.stt, cfg)
            except Exception:
                primary = local_fallback
        elif is_local_spec(cfg.stt):
            try:
                primary = make_stt(cfg.stt, cfg)
            except Exception:
                primary = local_fallback
        else:
            primary = local_fallback

        if primary is None and local_fallback is not None:
            primary = local_fallback

        if primary is None and companion_mode != "live":
            self._emit_state(
                "recovering",
                "No STT backend ready · configure an API key or install [local-stt]",
            )
            return

        stop_ev = threading.Event()
        self._voice_stop = stop_ev

        if companion_mode == "live" and allow_cloud:
            self._voice_future = self._submit_coro(
                self._live_companion_loop(
                    stop_ev,
                    cfg,
                    local_stt=local_fallback,
                    wake_word=bool(settings.get("wake_word", True)),
                    start_active=start_active,
                    speak=speak_on,
                    live=str(settings.get("mode", "live")).lower() == "live",
                )
            )
            return

        fallback = local_fallback if local_fallback is not primary else None
        hybrid = HybridSTT(
            primary=primary,  # type: ignore[arg-type]
            fallback=fallback,
            allow_cloud_in_active=allow_cloud,
        )
        ctrl = ContinuousVoiceController(
            hybrid_stt=hybrid,
            speaker=self.speaker,
            memory=self.memory,
            active_idle_timeout_s=float(settings.get("active_timeout_s", 60.0)),
            wake_word_enabled=bool(settings.get("wake_word", True)),
            wake_spot_every_s=0.45 if local_fallback is not None else 0.0,
            start_active=start_active,
            early_enabled=(is_local_spec(cfg.stt) or not allow_cloud),
            playback_active=lambda: self.speaker.is_speaking or self._live_player.is_playing,
            playback_dbfs=self._live_player.recent_dbfs,
            platform="windows" if sys.platform == "win32" else None,
            active_app=_active_window_app,
            on_state=self._emit_voice_state,
            on_level=self.on_level,
            on_partial=self._emit_partial,
            on_intent=self._handle_voice_intent,
            on_interrupt=self._handle_barge_in,
        )
        self._voice_controller = ctrl
        self._voice_future = self._submit_coro(self._voice_loop_coro(ctrl, stop_ev))

    async def _live_companion_loop(
        self,
        stop_ev: threading.Event,
        cfg: Config,
        *,
        local_stt,
        wake_word: bool,
        start_active: bool,
        speak: bool,
        live: bool,
    ) -> None:
        """Skydive-style live voice + vision session gated by local ambient privacy."""
        from ..audio.continuous import ConversationVAD

        self._live_active = False
        mode = "active" if start_active else "ambient"
        bridge: _DesktopLiveBridge | None = None
        vad: ConversationVAD | None = None

        async def open_live() -> bool:
            nonlocal bridge
            if bridge is not None and bridge.live is not None:
                return True
            self._emit_state("reading", "Connecting live companion...")
            bridge = _DesktopLiveBridge(self, cfg, live=live)
            self._live_bridge = bridge
            try:
                spec = str(load_settings().get("live_provider") or cfg.live_provider)
                backend = make_live_backend(spec, cfg, silence_ms=cfg.live_silence_ms, speak=speak)
                grounder = None
                try:
                    grounder = ProviderGrounder(cfg.grounder or cfg.provider, cfg)
                except Exception:
                    grounder = None
                from ..capture.ocr import run_ocr

                async def _ocr_frame(fr):
                    res = await asyncio.to_thread(run_ocr, fr)
                    if res.latency_ms > 0 and bridge is not None and bridge.scene.last is not None:
                        from dataclasses import replace as _dc_replace

                        bridge.scene.last = _dc_replace(bridge.scene.last, ocr_ms=res.latency_ms)
                    return res

                resolver = Resolver(
                    bridge.ax_snapshot,
                    grounder,
                    bridge.ring.newest,
                    chooser=bridge._decider,
                    elements=bridge.elements,
                    ocr_fn=_ocr_frame,
                )
                agent = LiveAgent(bridge, backend, resolver, bridge._decider, speak=speak)
                await agent.start()
                bridge.live = agent
                self._live_active = True
                self._emit_state("listening", "Live companion active · speak naturally")
                return True
            except Exception as exc:
                self._emit_state("error", f"Live connect failed: {str(exc)[:100]}")
                if bridge is not None:
                    bridge.close()
                bridge = None
                self._live_bridge = None
                self._live_active = False
                return False

        async def close_live() -> None:
            nonlocal bridge
            self._live_active = False
            if bridge is not None:
                try:
                    await bridge.live_stop()
                    await bridge.stop()
                finally:
                    bridge.close()
                bridge = None
                self._live_bridge = None

        if mode == "active":
            if not await open_live():
                mode = "ambient"
        else:
            self._emit_state("ambient", "Ambient listening · say 'TheZero' or press hotkey")

        self._companion_toggle_ev = asyncio.Event()
        self._companion_desired_active = start_active

        try:
            async for pcm, rate in resilient_mic_chunks(stop_ev, on_status=self._emit_voice_state):
                if stop_ev.is_set():
                    break
                self.on_level(mic_amplitude(pcm))

                if self._companion_desired_active and not self._live_active:
                    if await open_live():
                        mode = "active"
                    else:
                        self._companion_desired_active = False
                elif not self._companion_desired_active and self._live_active:
                    await close_live()
                    mode = "ambient"
                    self._emit_state("ambient", "Standing by · ambient listening")

                if self._live_active and bridge is not None and bridge.live is not None:
                    # Adaptive playback echo gating: compare mic dBFS against speaker output level
                    # so loud TTS peaks don't self-trigger while natural user speech barges in.
                    if self._live_player.is_playing:
                        out_db = self._live_player.recent_dbfs()
                        gate_db = max(-38.0, out_db + 4.0) if out_db > -55.0 else -38.0
                        if rms_dbfs(pcm) <= gate_db:
                            continue
                    bridge.live.feed_audio(resample_pcm16(pcm, rate, 24_000))
                    continue

                if not wake_word or local_stt is None:
                    continue
                if vad is None:
                    vad = ConversationVAD(
                        rate=rate,
                        playback_active=lambda: self.speaker.is_speaking or self._live_player.is_playing,
                        playback_dbfs=self._live_player.recent_dbfs,
                    )
                for ev in vad.feed(pcm, emit_speech=False):
                    if ev.kind == "end":
                        try:
                            text = (await local_stt.transcribe(ev.pcm, rate)).strip()
                        except Exception:
                            text = ""
                        if text:
                            remaining, woke = strip_wake_word(text)
                            if woke:
                                self._emit_state("wake_detected", "Wake word detected!")
                                self._companion_desired_active = True
                                if await open_live():
                                    mode = "active"
                                    if remaining and bridge is not None and bridge.live is not None:
                                        app = _active_window_app()
                                        handled = await bridge.live.try_instant(
                                            remaining,
                                            platform="windows" if sys.platform == "win32" else None,
                                            app=app,
                                        )
                                        if not handled:
                                            await bridge.live.backend.send_text(remaining)
        finally:
            await close_live()

    def _ensure_warm_capture(self, cfg: Config) -> None:
        if self._warm_capturer is not None:
            return
        try:
            clock = SessionClock()
            ring = FrameRing(cfg.ring_size)
            display = pick_display(cfg.display)
            cap_backend = make_capture_backend("auto")
            capturer = Capturer(
                cap_backend,
                display,
                clock,
                ring,
                fps=min(cfg.fps, 2.0),
                max_edge=min(cfg.max_edge, 1024),
                jpeg_quality=min(cfg.jpeg_quality, 68),
                gate=ChangeGate(cfg.change_threshold, 2.0),
            )
            try:
                capturer.capture_once()
            except Exception:
                pass
            capturer.start()
            self._warm_clock = clock
            self._warm_ring = ring
            self._warm_capturer = capturer
        except Exception:
            self._warm_clock = None
            self._warm_ring = None
            self._warm_capturer = None

    def stop_voice_session(self) -> None:
        if self._voice_stop is not None:
            self._voice_stop.set()
            self._voice_stop = None
        if self._voice_controller is not None:
            self._voice_controller.stop()
            self._voice_controller = None
        if self._hotkey_monitor is not None:
            self._hotkey_monitor.stop()
            self._hotkey_monitor = None
        if self._voice_future is not None:
            self._voice_future.cancel()
            try:
                self._voice_future.result(timeout=0.8)
            except Exception:
                pass
            self._voice_future = None
        if self._warm_capturer is not None:
            try:
                self._warm_capturer.stop()
            except Exception:
                pass
            self._warm_capturer = None
            self._warm_ring = None
            self._warm_clock = None
        self.speaker.stop()
        self._live_player.close()
        self._live_active = False

    def reload_voice_settings(self, *, start_active: bool = False) -> None:
        self.start_voice_session(start_active=start_active)

    def toggle_voice_active(self) -> None:
        self.speaker.stop()
        self._live_player.flush()
        if hasattr(self, "_companion_desired_active") and self._voice_controller is None and self._voice_future is not None:
            self._companion_desired_active = not self._companion_desired_active
            return
        ctrl = self._voice_controller
        if ctrl is None:
            self.start_voice_session(start_active=True)
            return
        ctrl.toggle_active()

    def toggle_voice_pause(self) -> None:
        ctrl = self._voice_controller
        if ctrl is None:
            return
        if ctrl.mode == "paused":
            ctrl.sleep("Resumed · ambient listening")
        else:
            ctrl.pause("Mic paused · click orb to resume")

    async def _voice_loop_coro(self, ctrl: ContinuousVoiceController, stop_ev: threading.Event) -> None:
        try:
            chunks = resilient_mic_chunks(stop_ev, on_status=self._emit_voice_state)
            await ctrl.run(chunks)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not stop_ev.is_set():
                self._emit_voice_state("error", f"Mic stopped: {str(exc)[:110]}")

    def _handle_barge_in(self) -> None:
        self.speaker.stop()
        self._live_player.flush()
        if self._busy:
            self._cancel_current_task("user voice stop", wait_s=0.4)
            self._emit_answer("Stopped.")
            self._emit_state("stopped", "Stopped")

    def _cancel_current_task(self, reason: str = "superseded", wait_s: float = 0.8) -> None:
        with self._lock:
            self._task_gen += 1
            ks = self._active_killswitch
            gate = self._active_gate
            fut = self._task_future
            t = self._task_thread
        if gate is not None:
            try:
                gate.confirmations = False
            except Exception:
                pass
        if ks is not None:
            ks.trigger(reason)
        if fut is not None and not fut.done():
            fut.cancel()
            try:
                fut.result(timeout=wait_s)
            except Exception:
                pass
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=wait_s)

    def pause_task(self) -> bool:
        brain, loop = self._active_brain, self._active_brain_loop
        if brain is None or loop is None or loop.is_closed() or not self._busy:
            return False
        self._task_state = "paused"
        loop.call_soon_threadsafe(brain.pause)
        self._emit_state("paused", "Task paused · say 'resume' to continue")
        return True

    def resume_task(self) -> bool:
        brain, loop = self._active_brain, self._active_brain_loop
        if brain is None or loop is None or loop.is_closed() or not self._busy:
            return False
        self._task_state = "running"
        loop.call_soon_threadsafe(brain.resume)
        self._emit_state("thinking", "Resuming task...")
        return True

    def steer_task(self, instruction: str) -> bool:
        clean = (instruction or "").strip()
        brain, loop = self._active_brain, self._active_brain_loop
        if not clean or brain is None or loop is None or loop.is_closed() or not self._busy:
            return False
        self._remember_user(clean)
        self._task_state = "running"
        self.memory.task_context.steer(clean)
        self.memory.save()
        loop.call_soon_threadsafe(brain.steer, clean)
        self._emit_state("thinking", f"Redirecting: {clean[:48]}")
        return True

    def _handle_voice_intent(self, intent: VoiceIntent) -> None:
        if intent.kind == "ignore":
            return
        self.speaker.stop()
        if intent.kind == "interrupt":
            self._cancel_current_task("user voice stop", wait_s=0.4)
            self._emit_partial("")
            self._emit_answer("Stopped.")
            self._emit_state("stopped", "Stopped")
            return

        if intent.kind == "pause" and self._busy:
            self.pause_task()
            return

        if intent.kind == "resume" and self._busy:
            self.resume_task()
            return

        if intent.kind == "sleep":
            self._emit_partial("")
            self._emit_state("ambient", "Going ambient")
            return

        if intent.kind == "clarify":
            msg = intent.clarification or "Could you clarify what you mean?"
            self.memory.last_app = _active_window_app() or self.memory.last_app
            self._remember_user(intent.text)
            self.memory.add_assistant(msg, action="clarify")
            self._emit_answer(msg)
            self._speak_text(msg)
            return

        # Clean common ASR slips and mend near-misses of recently used names.
        from ..recent_names import fix_spoken_slips

        cleaned_text = self.recent_names.mend(fix_spoken_slips(intent.text))
        if cleaned_text != intent.text:
            intent = VoiceIntent(
                kind=intent.kind,
                text=cleaned_text,
                resolved_text=self.recent_names.mend(fix_spoken_slips(intent.resolved_text or cleaned_text)),
                instant_intent=intent.instant_intent,
                clarification=intent.clarification,
            )

        # Redirect an active task in-flight on steering/correction instructions instead of wiping progress.
        if self._busy and self._active_brain is not None and _looks_like_steer(intent.text, intent.kind):
            if self.steer_task(intent.text):
                return

        # Otherwise new actionable command supersedes any older in-flight task.
        if self._busy:
            self._cancel_current_task("superseded by new voice instruction", wait_s=0.9)

        if intent.kind == "instant" and intent.instant_intent is not None:
            self._remember_user(intent.text)
            with self._lock:
                self._task_gen += 1
                gen = self._task_gen
                self._busy = True
            self._task_future = self._submit_coro(self._run_instant_coro(intent, gen=gen))
            return

        enriched = self._build_contextual_prompt(intent.resolved_text or intent.text, intent.kind)
        self.memory.last_app = _active_window_app() or self.memory.last_app
        self._remember_user(intent.text)
        self.run_text(enriched, display_text=intent.text, intent_kind=intent.kind)

    def _build_contextual_prompt(self, text: str, intent_kind: str) -> str:
        app = _active_window_app()
        if app:
            self.memory.last_app = app
        base = text if text.startswith("Conversation context:") else self.memory.context_prompt(text)
        parts: list[str] = []
        if app and f"Active/last app: {app}" not in base:
            parts.append(f"[Current foreground app: {app}]")
        if intent_kind == "question":
            parts.append(
                "Answer the user's question concisely using the current screen if needed, "
                "using an answer/say command without unnecessary mouse/keyboard changes unless asked."
            )
        if parts:
            return "\n".join(parts) + f"\n{base}"
        return base

    async def _run_instant_coro(self, intent: VoiceIntent, *, gen: int | None = None) -> None:
        inst = intent.instant_intent
        assert inst is not None
        with self._lock:
            if gen is None:
                self._task_gen += 1
                gen = self._task_gen
            self._busy = True
        try:
            self._emit_state("executing", f"Fast command: {intent.text[:48]}")
            cfg = self._build_config()
            settings = load_settings()
            live = str(settings.get("mode", "live")).lower() == "live"
            w, h = _screen_size()
            try:
                lines = instant.plan(inst, w, h, pointer=_cursor_xy())
            except instant.InstantError:
                enriched = self._build_contextual_prompt(intent.text, "task")
                self.memory.last_app = _active_window_app() or self.memory.last_app
                self._remember_user(intent.text)
                with self._lock:
                    self._task_gen += 1
                    next_gen = self._task_gen
                    self._busy = True
                self._task_future = self._submit_coro(
                    self._run_text_coro(enriched, display_text=intent.text, gen=next_gen)
                )
                return

            ok, reply = await self._execute_instant_lines(cfg, live, intent.text, lines)
            if gen != self._task_gen:
                return
            if ok:
                app = _active_window_app()
                if app:
                    self.memory.last_app = app
                if inst.kind == "open" and inst.text:
                    self.memory.last_target = inst.text
                if inst.kind in {"scroll", "repeat"}:
                    self.memory.last_scroll = (
                        time.monotonic(),
                        inst.dx,
                        inst.dy or int(inst.pages * 120),
                    )
                self.memory.add_assistant(reply, action=f"instant:{inst.kind}")
                self._emit_answer(reply)
                self._emit_state("done", reply[:72])
                self._speak_text(reply)
            else:
                self._emit_state("error", reply[:120])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit_state("error", str(exc)[:140])
        finally:
            if gen == self._task_gen:
                self._busy = False

    async def _execute_instant_lines(
        self, cfg: Config, live: bool, utterance: str, lines: list[str]
    ) -> tuple[bool, str]:
        clock = SessionClock()
        killswitch = KillSwitch()
        self._active_killswitch = killswitch
        decider = get_decider(cfg.decider, cfg)
        backend = (WindowsBackend() if sys.platform == "win32" else DryRunBackend()) if live else DryRunBackend()
        from ..act import windows_layout

        cur_settings = load_settings()
        show_cursor = bool(cur_settings.get("visible_cursor", True))
        windows_layout.set_visible_cursor(show_cursor)
        windows_layout.set_cursor_speed(str(cur_settings.get("cursor_speed", "natural")))
        executor = Executor(backend, clock, killswitch, live=live)
        executor.glide_cursor = live and show_cursor
        if live and sys.platform == "win32" and getattr(self, "_ink", None) is not None:
            executor.on_highlight = lambda verb, args: self._ink.draw(verb, args, ttl_s=1.2)

        async def _confirm(cmd: Command, verdict: Verdict) -> bool:
            prompt = f"{describe_command(cmd)} ({verdict.reason})"
            self._emit_state("confirming", prompt)
            return await asyncio.to_thread(self.on_confirm, prompt)

        gate = SafetyGate(
            decider,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            mode=cfg.risk_check,
            confirm=_confirm,
            live=live,
            confirmations=cfg.confirmations,
            fast_path=cfg.risk_fast_path,
        )
        self._active_gate = gate
        try:
            for line in lines:
                cmd = parse_line(line)
                cur_frame = self._warm_ring.newest() if self._warm_ring is not None else None
                before_snap = (await asyncio.to_thread(self.scene.observe, cur_frame, refresh_uia=False)).current if live else None
                if live:
                    dup, _prev, dup_reason = self.ledger.is_duplicate(cmd, scene=before_snap)
                    if dup:
                        rec = self.ledger.begin(cmd, task_id="instant", scene=before_snap)
                        self.ledger.mark_skipped_duplicate(rec, dup_reason)
                        return True, f"Already open: {dup_reason}"
                verdict = await gate.assess(cmd, cur_frame, utterance)
                fin = await gate.finalize(cmd, verdict)
                if fin.action != "allow":
                    return False, f"Blocked: {fin.reason or 'denied'}"
                rec = self.ledger.begin(cmd, task_id="instant", scene=before_snap)
                t0 = time.perf_counter()
                res = await executor.execute(cmd, cur_frame)
                self.ledger.mark_executed(
                    rec,
                    result=res.opened_app or "ok",
                    exec_ms=(time.perf_counter() - t0) * 1000.0,
                    error=res.error,
                )
                if res.error:
                    return False, res.error
                # Remember which browser got a new tab so follow-up "search for X" uses that tab.
                if live and sys.platform == "win32" and cmd.verb == "press":
                    keys = tuple(str(k).lower() for k in (cmd.args.get("keys") or ()))
                    if set(keys) in ({"control", "t"}, {"ctrl", "t"}):
                        try:
                            import ctypes

                            from ..act.windows_layout import is_browser_title, remember_browser, window_title

                            fg = int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow() or 0)
                            if fg and is_browser_title(window_title(fg)):
                                remember_browser(fg, new_tab=True)
                        except Exception:
                            pass
                if live and before_snap is not None:
                    v0 = time.perf_counter()
                    after_snap = self.scene.observe(None, refresh_uia=False).current
                    verified, v_reason = verify_action_effect(before_snap, after_snap, cmd)
                    self.ledger.mark_verified(
                        rec,
                        passed=verified,
                        detail=v_reason,
                        verify_ms=(time.perf_counter() - v0) * 1000.0,
                        diagnosis="" if verified else v_reason,
                        after_scene=after_snap,
                    )
                if res.opened_app:
                    self.memory.last_target = res.opened_app
                self.memory.task_context.record_step(
                    line,
                    result=res.opened_app or "ok",
                    location=self.scene.last.current_path if self.scene.last else "",
                )
                self.memory.save()
            return True, f"Done: {utterance}"
        finally:
            self._active_killswitch = None
            self._active_gate = None
            executor.release_all()

    def stop(self) -> None:
        self.speaker.stop()
        self._live_player.flush()
        self._cancel_current_task("overlay stop", wait_s=0.3)

    def shutdown(self) -> None:
        self.stop_voice_session()
        self.stop()
        if getattr(self, "reminders", None) is not None:
            self.reminders.stop()
        if getattr(self, "_ink", None) is not None:
            self._ink.close()
        loop, self._loop = self._loop, None
        t, self._loop_thread = self._loop_thread, None
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=1.0)

    def run_audio(self, pcm: bytes, rate: int) -> None:
        if not pcm:
            self._emit_state("idle", "No audio captured")
            return
        if self._busy:
            self._cancel_current_task("superseded by new audio", wait_s=0.6)
        with self._lock:
            self._task_gen += 1
            gen = self._task_gen
            self._busy = True
        self._task_future = self._submit_coro(self._run_audio_coro(pcm, rate, gen=gen))

    def run_text(
        self, text: str, *, display_text: str | None = None, intent_kind: str = "task"
    ) -> None:
        clean = text.strip()
        if not clean:
            return
        shown = (display_text or clean).strip()
        if display_text is None:
            # Record typed instructions too so follow-up voice works across modalities.
            self.memory.last_app = _active_window_app() or self.memory.last_app
            self._remember_user(shown)
        if self._live_active and self._live_bridge is not None and self._live_bridge.live is not None:
            agent = self._live_bridge.live

            async def _live_send_or_instant() -> None:
                app = _active_window_app()
                handled = await agent.try_instant(
                    clean,
                    platform="windows" if sys.platform == "win32" else None,
                    app=app,
                )
                if not handled:
                    await agent.backend.send_text(clean)

            self._submit_coro(_live_send_or_instant())
            return
        if self._busy and self._active_brain is not None and _looks_like_steer(shown, intent_kind):
            if self.steer_task(shown):
                return
        if self._busy:
            self._cancel_current_task("superseded by new text", wait_s=0.6)
        with self._lock:
            self._task_gen += 1
            gen = self._task_gen
            self._busy = True
        self._task_future = self._submit_coro(self._run_text_coro(clean, display_text=shown, gen=gen))

    def _build_config(self) -> Config:
        apply_keys_to_env()
        settings = load_settings()
        overrides = {
            "provider": settings.get("provider") or "gemini:gemini-3.1-flash-lite",
            "decider": settings.get("decider") or "local",
            "stt": settings.get("stt") or "gemini:gemini-3.1-flash-lite",
            "live_provider": settings.get("live_provider") or "gemini-live:gemini-4-live",
            "confirmations": bool(settings.get("confirmations", False)),
            "max_turns": 12,
        }
        return load_config(None, overrides)

    async def _run_audio_coro(self, pcm: bytes, rate: int, *, gen: int | None = None) -> None:
        with self._lock:
            if gen is None:
                self._task_gen += 1
                gen = self._task_gen
            self._busy = True
        try:
            self._emit_state("transcribing", "Transcribing voice...")
            cfg = self._build_config()
            stt = make_stt(cfg.stt, cfg)
            transcript = (await stt.transcribe(pcm, rate)).strip()
            if gen != self._task_gen:
                return
            if not transcript:
                self._emit_state("idle", "Didn't catch anything")
                return
            self._emit_partial(transcript)
            self._emit_answer(f"You: {transcript}")
            if is_stop(transcript):
                self._emit_state("stopped", "Stopped")
                return
            app = _active_window_app()
            if app:
                self.memory.last_app = app
            intent = classify_utterance(
                transcript,
                self.memory,
                platform="windows" if sys.platform == "win32" else None,
                active_app=app,
            )
            self._remember_user(transcript)
            if intent.kind == "instant" and intent.instant_intent is not None:
                await self._run_instant_coro(intent, gen=gen)
                return
            enriched = self._build_contextual_prompt(intent.resolved_text or transcript, intent.kind)
            await self._execute_task(cfg, enriched, display_text=transcript, gen=gen)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit_state("error", str(exc)[:140])
        finally:
            if gen == self._task_gen:
                self._busy = False

    async def _run_text_coro(
        self, text: str, display_text: str | None = None, *, gen: int | None = None
    ) -> None:
        with self._lock:
            if gen is None:
                self._task_gen += 1
                gen = self._task_gen
            self._busy = True
        try:
            cfg = self._build_config()
            await self._execute_task(cfg, text, display_text=display_text, gen=gen)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._emit_state("error", str(exc)[:140])
        finally:
            if gen == self._task_gen:
                self._busy = False

    async def _execute_task(
        self,
        cfg: Config,
        task_text: str,
        *,
        display_text: str | None = None,
        gen: int | None = None,
    ) -> None:
        settings = load_settings()
        live = str(settings.get("mode", "live")).lower() == "live"
        vendor, _ = split_spec(cfg.provider)
        raw_request = (display_text or task_text).strip()
        if vendor == "local" or (
            vendor not in {"fake", "ollama", "lmstudio", "vllm", "openai-compatible", "chatgpt", "codex"}
            and not cfg.api_key(vendor)
        ):
            # Zero-setup offline mode: run the full Tier 3 local brain without ANY API key or external runtime.
            if sys.platform == "win32" or not live:
                from .. import chainer

                t_fast0 = time.perf_counter()
                ink = getattr(self, "_ink", None)
                highlight_cb = (lambda v, a: ink.draw(v, a, ttl_s=1.5)) if (ink is not None) else None
                try:
                    fast_reply = await chainer.try_handle_fast(
                        raw_request,
                        live=live,
                        provider=None,
                        recent_names=self.recent_names,
                        memory_store=self.memory_store,
                        reminder_store=self.reminders,
                        history=self.history,
                        shortcut_store=self.shortcuts,
                        routine_store=self.routine_store,
                        on_highlight=highlight_cb,
                        on_confirm=self.on_confirm,
                        allow_screen_click=False,
                    )
                except Exception:
                    fast_reply = None
                if fast_reply is not None:
                    self._record_perf("fast", (time.perf_counter() - t_fast0) * 1000.0)
                    self.memory.add_assistant(fast_reply, action="fast")
                    self._emit_answer(fast_reply)
                    self._task_state = "done"
                    self._emit_state("done", fast_reply[:80])
                    self._speak_text(fast_reply)
                    return
            offline_msg = (
                "Local Offline mode is active (no API key needed). "
                "I can open apps/sites, click and type on screen, tile windows, "
                "manage tabs/reminders/memory, undo actions, and run routines. "
                "Add Ollama or an optional API key in Control Center for open-ended screen Q&A."
            )
            self.memory.add_assistant(offline_msg, action="local_offline")
            self._emit_answer(offline_msg)
            self._task_state = "done"
            self._emit_state("done", "Local Offline mode · ready")
            self._speak_text("That needs an optional local model like Ollama or an API key.")
            return

        # Fast-path waterfall before spinning up the full Vision Brain loop:
        # persistent memory, learned shortcuts, tiling, browser tab switch/list,
        # window moves/swaps, UWP/Win32 app launch, Calculator math, local files,
        # YouTube channels/latest, safe Notepad typing, chained multi-commands,
        # two-stage coarse-to-fine screen click, and compound LLM splitting.
        fast_provider = None
        if live and sys.platform == "win32" and vendor != "fake":
            from .. import chainer

            # Learned shortcut replay (<1 ms) when the exact template shape was learned before
            t_sc0 = time.perf_counter()
            hit = self.shortcuts.match(raw_request)
            if hit is not None and hit.get("intent") == "fast_cmd":
                replay_cmd = str((hit.get("slots") or {}).get("cmd") or "").strip()
                if replay_cmd:
                    q = str((hit.get("slots") or {}).get("query") or "").strip()
                    expanded = replay_cmd.replace("{q}", q) if "{q}" in replay_cmd else replay_cmd
                    try:
                        replay_reply = await chainer.try_handle_fast(
                            expanded,
                            live=True,
                            provider=None,
                            recent_names=self.recent_names,
                            memory_store=self.memory_store,
                            reminder_store=self.reminders,
                            history=self.history,
                            shortcut_store=self.shortcuts,
                            allow_screen_click=False,
                        )
                    except Exception:
                        replay_reply = None
                    if replay_reply is not None:
                        self._record_perf("shortcut", (time.perf_counter() - t_sc0) * 1000.0)
                        self.memory.add_assistant(replay_reply, action="shortcut")
                        self._emit_answer(replay_reply)
                        self._task_state = "done"
                        self._emit_state("done", replay_reply[:80])
                        self._speak_text(replay_reply)
                        return

            fast_provider = get_provider(cfg.provider, cfg)
            t_fast0 = time.perf_counter()
            ink = getattr(self, "_ink", None)
            highlight_cb = (lambda v, a: ink.draw(v, a, ttl_s=1.5)) if (ink is not None) else None
            try:
                fast_reply = await chainer.try_handle_fast(
                    raw_request,
                    live=True,
                    provider=fast_provider,
                    recent_names=self.recent_names,
                    memory_store=self.memory_store,
                    reminder_store=self.reminders,
                    history=self.history,
                    shortcut_store=self.shortcuts,
                    routine_store=self.routine_store,
                    on_highlight=highlight_cb,
                    on_confirm=self.on_confirm,
                    allow_screen_click=True,
                )
            except Exception:
                fast_reply = None
            if fast_reply is not None:
                self._record_perf("fast", (time.perf_counter() - t_fast0) * 1000.0)
                self.memory.add_assistant(fast_reply, action="fast")
                self._emit_answer(fast_reply)
                self._task_state = "done"
                self._emit_state("done", fast_reply[:80])
                self._speak_text(fast_reply)
                return

            if chainer.looks_compound(raw_request):
                t_cmp0 = time.perf_counter()

                async def _handle_sub(sub_cmd: str) -> str | None:
                    return await chainer.try_handle_fast(
                        sub_cmd,
                        live=True,
                        provider=fast_provider,
                        recent_names=self.recent_names,
                        memory_store=self.memory_store,
                        reminder_store=self.reminders,
                        allow_screen_click=True,
                    )

                try:
                    compound_reply = await chainer.try_handle_compound(
                        raw_request,
                        provider=fast_provider,
                        handle_one=_handle_sub,
                    )
                except Exception:
                    compound_reply = None
                if compound_reply is not None:
                    self._record_perf("compound", (time.perf_counter() - t_cmp0) * 1000.0)
                    self.memory.add_assistant(compound_reply, action="compound")
                    self._emit_answer(compound_reply)
                    self._task_state = "done"
                    self._emit_state("done", compound_reply[:80])
                    self._speak_text(compound_reply)
                    return

        # Inject relevant durable FTS5 memories into the Brain prompt.
        mem_block = self.memory_store.context_block(raw_request)
        if mem_block and mem_block not in task_text:
            task_text = f"{mem_block}\n\n{task_text}"

        killswitch = KillSwitch()
        self._active_killswitch = killswitch
        capturer: Capturer | None = None
        if self._warm_ring is not None and self._warm_capturer is not None and self._warm_clock is not None:
            clock = self._warm_clock
            ring = self._warm_ring
            if ring.newest() is None:
                try:
                    self._warm_capturer.capture_once()
                except Exception:
                    pass
        else:
            clock = SessionClock()
            self._emit_state("reading", "Reading screen...")
            ring = FrameRing(cfg.ring_size)
            display = pick_display(cfg.display)
            cap_backend = make_capture_backend("auto")
            capturer = Capturer(
                cap_backend,
                display,
                clock,
                ring,
                fps=cfg.fps,
                max_edge=min(cfg.max_edge, 1024),
                jpeg_quality=min(cfg.jpeg_quality, 68),
                gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
            )
            try:
                capturer.capture_once()
            except Exception:
                pass
            capturer.start()

        provider = fast_provider if fast_provider is not None else get_provider(cfg.provider, cfg)
        decider = get_decider(cfg.decider, cfg)
        backend = (WindowsBackend() if sys.platform == "win32" else DryRunBackend()) if live else DryRunBackend()
        from ..act import windows_layout

        cur_settings = load_settings()
        show_cursor = bool(cur_settings.get("visible_cursor", True))
        windows_layout.set_visible_cursor(show_cursor)
        windows_layout.set_cursor_speed(str(cur_settings.get("cursor_speed", "natural")))
        executor = Executor(backend, clock, killswitch, live=live)
        executor.glide_cursor = live and show_cursor
        if live and sys.platform == "win32" and getattr(self, "_ink", None) is not None:
            executor.on_highlight = lambda verb, args: self._ink.draw(verb, args, ttl_s=1.2)

        runs_dir = Path(cfg.data_dir) / "runs"
        tele = Telemetry(runs_dir, clock)
        tele.event(
            "session",
            live=live,
            provider=provider.name,
            decider=getattr(decider, "name", cfg.decider),
            config={k: v for k, v in cfg.public_dict().items() if k not in {"key_envs", "base_urls"}},
        )
        tasks = TaskStore(Path(cfg.data_dir) / "tasks.sqlite", session=tele.session_id)

        monitor: UserInputMonitor | None = None
        confirming_lock = threading.Event()
        confirm_grace_until = 0.0

        def prompt_confirm_sync(prompt: str) -> bool:
            if sys.platform == "win32":
                import ctypes

                user32 = ctypes.WinDLL("user32", use_last_error=True)
                prev_hwnd = user32.GetForegroundWindow()
            else:
                prev_hwnd = 0
            approved = self.on_confirm(prompt)
            if approved and prev_hwnd and sys.platform == "win32":
                try:
                    from ..act.windows_layout import focus_window as _focus_window

                    _focus_window(int(prev_hwnd))
                    time.sleep(0.05)
                except Exception:
                    pass
            return approved

        async def prompt_confirm(cmd: Command, verdict: Verdict) -> bool:
            nonlocal confirm_grace_until
            prompt = f"{describe_command(cmd)} ({verdict.reason})"
            ink = getattr(self, "_ink", None)
            if live and sys.platform == "win32" and ink is not None:
                el = cmd.args.get("element")
                if isinstance(el, dict) and all(k in el for k in ("x", "y", "w", "h")):
                    ink.draw(
                        "box",
                        {
                            "x": int(el["x"]),
                            "y": int(el["y"]),
                            "w": max(24, int(el["w"])),
                            "h": max(24, int(el["h"])),
                            "color": "#DC2626",
                        },
                        ttl_s=8.0,
                    )
                    ink.draw(
                        "label",
                        {"x": int(el["x"]), "y": max(8, int(el["y"]) - 26), "text": "Confirm action?", "color": "#DC2626"},
                        ttl_s=8.0,
                    )
                elif "x" in cmd.args and "y" in cmd.args:
                    cx, cy = int(cmd.args["x"]), int(cmd.args["y"])
                    ink.draw("circle", {"x": cx, "y": cy, "r": 28, "color": "#DC2626"}, ttl_s=8.0)
                    ink.draw("label", {"x": cx + 30, "y": max(8, cy - 12), "text": "Confirm?", "color": "#DC2626"}, ttl_s=8.0)
            self._emit_state("confirming", prompt)
            confirming_lock.set()
            try:
                return await asyncio.to_thread(prompt_confirm_sync, prompt)
            finally:
                if ink is not None:
                    ink.clear()
                confirm_grace_until = time.monotonic() + 0.35
                confirming_lock.clear()
                self._emit_state("acting", "Continuing...")

        gate = SafetyGate(
            decider,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            mode=cfg.risk_check,
            confirm=prompt_confirm,
            live=live,
            confirmations=cfg.confirmations,
            fast_path=cfg.risk_fast_path,
        )
        self._active_gate = gate

        def printer(line: str) -> None:
            if line.startswith("cmd "):
                parts = line.split(None, 2)
                cmd_text = parts[2] if len(parts) > 2 else line
                self._emit_state("acting", cmd_text[:72])
                if cmd_text.startswith("answer "):
                    self._emit_answer(cmd_text[7:].strip().strip('"'))
            elif line.startswith("say: "):
                self._emit_answer(line[5:].strip().strip('"'))
            elif line.startswith("answer: ") and not line.endswith(" chars"):
                self._emit_answer(line[8:].strip())

        app_notes = AppNotes.in_data_dir(cfg.data_dir) if cfg.app_notes else None
        scene = self.scene
        elements = _WindowsElementStore(ring, scene) if sys.platform == "win32" else None
        class _SmoothDesktopBrain(Brain):
            # Recover gracefully from a single failed/blocked line instead of aborting the whole task.
            stops_on_refused_line = False

        brain = _SmoothDesktopBrain(
            provider=provider,
            decider=decider,
            ring=ring,
            executor=executor,
            gate=gate,
            clock=clock,
            telemetry=tele,
            tasks=tasks,
            killswitch=killswitch,
            printer=printer,
            ax_chain=element_chain if sys.platform == "win32" else None,
            front_app=make_windows_front_app() if (live and sys.platform == "win32") else None,
            cursor=cursor_position,
            elements=elements,
            app_notes=app_notes,
            scene=scene,
            ledger=self.ledger,
            task_context=self.memory.task_context,
            config=BrainConfig(
                max_turns=max(cfg.turns_for("drive" if live else "dry-run"), 16),
                max_seconds=cfg.max_seconds,
                max_tokens=cfg.max_tokens,
                frames_per_turn=cfg.frames_per_turn,
                app_response_timeout_s=cfg.app_response_timeout_s,
                coordinate_space=cfg.coordinate_space,
                language=cfg.stt_language,
                dry_run=not live,
                show_events=False,
            ),
        )

        loop = asyncio.get_running_loop()
        self._active_brain = brain
        self._active_brain_loop = loop
        self._task_state = "running"
        executor.user_event_count = lambda: brain.takeovers

        def on_user_input(kind: str, keycode: Any = None, at: float | None = None) -> None:
            if confirming_lock.is_set() or time.monotonic() < confirm_grace_until:
                return
            if not live:
                return
            loop.call_soon_threadsafe(
                brain.interrupt, f"user {kind}", keycode, time.monotonic() if at is None else at
            )

        monitor = UserInputMonitor(
            killswitch,
            on_user_input=on_user_input if live else None,
            on_kill=lambda: loop.call_soon_threadsafe(self._emit_state, "stopped", "Stopped (Esc x2)"),
        ).start()
        brain.user_idle = monitor.idle_for

        try:
            shown = (display_text or task_text).strip()
            self._emit_state("thinking", f"Planning: {shown[:48]}")
            req = tasks.add(shown, activate=True)
            brain.note_task_id = req.id
            self.ledger.set_task_id(f"task-{req.id}")
            self.memory.task_context.begin_task(f"task-{req.id}", shown)
            self.memory.task_context.update_scene(
                (await asyncio.to_thread(self.scene.observe, ring.newest(), refresh_uia=False)).current
            )
            self.memory.save()
            t_brain0 = time.perf_counter()
            result = await brain.run(task_text)
            self._record_perf("brain", (time.perf_counter() - t_brain0) * 1000.0)
            if gen is not None and gen != self._task_gen:
                return
            if result.status == "done" and (rec := tasks.get(req.id)) and rec.status != "done":
                tasks.done(req.id)
            # Auto-learn reusable single-command native verbs resolved by Brain.
            if result.status == "done" and getattr(brain, "confirmed", None):
                clean_cmds = [c.split(" (", 1)[0].strip() for c in brain.confirmed if "(ok)" in c and "done " not in c]
                if len(clean_cmds) == 1 and clean_cmds[0].startswith(("open ", "new_tab", "switch_tab ", "tile ", "move_window ", "calc ", "open_file ")):
                    try:
                        self.shortcuts.learn(
                            raw_request,
                            intent="fast_cmd",
                            slots={"cmd": clean_cmds[0]},
                            confidence=0.92,
                        )
                    except Exception:
                        pass
            self.memory.task_context.status = result.status
            if result.summary:
                self.memory.task_context.last_verified_result = result.summary
            if result.error:
                self.memory.task_context.record_error(result.error)
            self.memory.save()
            if result.summary:
                self.memory.add_assistant(result.summary)
                self._emit_answer(result.summary)
            elif result.error:
                self._emit_answer(result.error)
            if killswitch.stopped or result.status == "stopped":
                self._task_state = "stopped"
                self._emit_state("stopped", "Stopped")
            elif result.status == "error":
                self._task_state = "error"
                self._emit_state("error", (result.error or "Error")[:120])
            else:
                self._task_state = "done"
                self._emit_state("done", (result.summary or "Completed")[:80])
                if result.summary:
                    self._speak_text(result.summary)
        finally:
            self._active_brain = None
            self._active_brain_loop = None
            if self._task_state == "running":
                self._task_state = "idle"
            self._active_killswitch = None
            self._active_gate = None
            if monitor is not None:
                monitor.stop()
            if capturer is not None:
                capturer.stop()
            executor.release_all()
            tasks.close()
            tele.close()
