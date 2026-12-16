"""Background agent & microphone runner for TheZero Desktop."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..act.executor import Executor
from ..act.interrupt import UserInputMonitor
from ..act.quartz import DryRunBackend
from ..act.windows import WindowsBackend
from ..audio.stt import make_stt
from ..brain import Brain, BrainConfig
from ..capture.backends import make_backend
from ..capture.capturer import Capturer
from ..capture.displays import cursor_position, pick_display
from ..capture.gate import ChangeGate
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..commands import Command, describe_command
from ..config import Config, load_config, split_spec
from ..decide import get_decider
from ..providers import get_provider
from ..providers._http import aclose_all
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..tasks import TaskStore
from ..telemetry import Telemetry
from .secrets import apply_keys_to_env, load_settings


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


from ..audio.continuous import (
    ContinuousVoiceController,
    GlobalHotkeyMonitor,
    resilient_mic_chunks,
)
from ..audio.hybrid_stt import HybridSTT, discover_local_stt
from ..audio.intent import ConversationMemory, VoiceIntent
from ..audio.tts import InterruptibleSpeaker
from .. import instant


def _active_window_app() -> str:
    """Return a best-effort app name for the current foreground window on Windows."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    if pid.value:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                buf = ctypes.create_unicode_buffer(512)
                size = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    exe = Path(buf.value).name.lower()
            finally:
                kernel32.CloseHandle(handle)

    exe_map = {
        "msedge.exe": "Microsoft Edge",
        "chrome.exe": "Google Chrome",
        "firefox.exe": "Firefox",
        "brave.exe": "Brave Browser",
        "arc.exe": "Arc",
        "notepad.exe": "Notepad",
        "explorer.exe": "File Explorer",
        "code.exe": "Visual Studio Code",
    }
    if exe in exe_map:
        return exe_map[exe]

    length = user32.GetWindowTextLengthW(hwnd)
    if length > 0:
        title_buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buf, length + 1)
        title = title_buf.value.strip()
        if title:
            return title
    return exe


def _cursor_xy() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def _screen_size() -> tuple[int, int]:
    if sys.platform == "win32":
        import ctypes

        user32 = ctypes.windll.user32
        w = int(user32.GetSystemMetrics(0) or 1920)
        h = int(user32.GetSystemMetrics(1) or 1080)
        if w > 0 and h > 0:
            return w, h
    return 1920, 1080


class DesktopRunner:
    """Runs continuous voice control, instant commands, and multi-step Brain execution."""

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
        self._active_killswitch: KillSwitch | None = None
        self._active_gate: SafetyGate | None = None
        self._busy = False
        self._task_gen = 0
        self._task_thread: threading.Thread | None = None
        self.memory = ConversationMemory(max_turns=8)

        settings = load_settings()
        self.speaker = InterruptibleSpeaker(enabled=bool(settings.get("speak_replies", False)))
        self._voice_stop: threading.Event | None = None
        self._voice_thread: threading.Thread | None = None
        self._voice_controller: ContinuousVoiceController | None = None
        self._hotkey_monitor: GlobalHotkeyMonitor | None = None
        self._voice_state = "idle"
        self._warm_ring: FrameRing | None = None
        self._warm_capturer: Capturer | None = None
        self._warm_clock: SessionClock | None = None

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

    def set_speak_replies(self, enabled: bool) -> None:
        save_settings({"speak_replies": bool(enabled)})
        self.speaker.set_enabled(bool(enabled))
        if not enabled:
            self.speaker.stop()

    def _speak_text(self, text: str) -> None:
        if not text or not self.speaker.enabled:
            return
        self._emit_voice_state("speaking", text[:60])
        self.speaker.speak(text, on_done=self._restore_listening_state)

    def _restore_listening_state(self) -> None:
        ctrl = self._voice_controller
        if ctrl is None:
            return
        if ctrl.mode == "active":
            self.on_state("listening", "Active listening · speak naturally")
        elif ctrl.mode == "paused":
            self.on_state("paused", "Mic paused")
        else:
            self.on_state("ambient", "Ambient listening · say 'TheZero' or press hotkey")

    def _emit_voice_state(self, state: str, detail: str) -> None:
        self._voice_state = state
        # Don't let passive ambient/listening ticks overwrite an active Brain status.
        if self._busy and state in {"ambient", "listening"}:
            return
        self.on_state(state, detail)

    def start_voice_session(self) -> None:
        """Start continuous ambient/active listening + global shortcut monitor."""
        self.stop_voice_session()
        settings = load_settings()
        self.speaker.set_enabled(bool(settings.get("speak_replies", False)))
        hotkey = str(settings.get("hotkey") or "ctrl+space").strip()
        if hotkey:
            try:
                self._hotkey_monitor = GlobalHotkeyMonitor(hotkey, self.toggle_voice_active).start()
            except Exception:
                self._hotkey_monitor = None

        cfg = self._build_config()
        self._ensure_warm_capture(cfg)

        if str(settings.get("voice_mode", "continuous")).lower() == "manual":
            self.on_state("idle", "Manual mode · click orb to speak")
            return
        allow_cloud = bool(settings.get("allow_cloud_stt", True))
        local_fallback = discover_local_stt(cfg)
        primary = None
        if allow_cloud:
            try:
                primary = make_stt(cfg.stt, cfg)
            except Exception:
                primary = local_fallback
        else:
            primary = local_fallback
            if primary is None:
                try:
                    candidate = make_stt(cfg.stt, cfg)
                    from ..audio.hybrid_stt import is_local_spec

                    if is_local_spec(cfg.stt):
                        primary = candidate
                except Exception:
                    primary = None

        if primary is None and local_fallback is not None:
            primary = local_fallback

        if primary is None:
            self.on_state(
                "recovering",
                "No STT backend ready · configure an API key or install [local-stt]",
            )
            return

        fallback = local_fallback if local_fallback is not primary else None
        hybrid = HybridSTT(
            primary=primary,
            fallback=fallback,
            allow_cloud_in_active=allow_cloud,
        )
        ctrl = ContinuousVoiceController(
            hybrid_stt=hybrid,
            speaker=self.speaker,
            memory=self.memory,
            active_idle_timeout_s=float(settings.get("active_timeout_s", 60.0)),
            wake_word_enabled=bool(settings.get("wake_word", True)),
            start_active=False,
            active_app=_active_window_app,
            on_state=self._emit_voice_state,
            on_level=self.on_level,
            on_partial=self.on_partial,
            on_intent=self._handle_voice_intent,
            on_interrupt=self._handle_barge_in,
        )
        self._voice_controller = ctrl
        stop_ev = threading.Event()
        self._voice_stop = stop_ev
        self._voice_thread = threading.Thread(
            target=self._voice_loop_thread, args=(ctrl, stop_ev), daemon=True
        )
        self._voice_thread.start()

    def _ensure_warm_capture(self, cfg: Config) -> None:
        if self._warm_capturer is not None:
            return
        try:
            clock = SessionClock()
            ring = FrameRing(cfg.ring_size)
            display = pick_display(cfg.display)
            cap_backend = make_backend("auto")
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
        if self._warm_capturer is not None:
            try:
                self._warm_capturer.stop()
            except Exception:
                pass
            self._warm_capturer = None
            self._warm_ring = None
            self._warm_clock = None
        self.speaker.stop()
        t = self._voice_thread
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=0.5)
        self._voice_thread = None
        try:
            asyncio.run(aclose_all())
        except Exception:
            pass

    def reload_voice_settings(self) -> None:
        self.start_voice_session()

    def toggle_voice_active(self) -> None:
        self.speaker.stop()
        ctrl = self._voice_controller
        if ctrl is None:
            self.start_voice_session()
            ctrl = self._voice_controller
        if ctrl is not None:
            ctrl.toggle_active()

    def toggle_voice_pause(self) -> None:
        ctrl = self._voice_controller
        if ctrl is None:
            return
        if ctrl.mode == "paused":
            ctrl.sleep("Resumed · ambient listening")
        else:
            ctrl.pause("Mic paused · click orb to resume")

    def _voice_loop_thread(self, ctrl: ContinuousVoiceController, stop_ev: threading.Event) -> None:
        async def _runner() -> None:
            try:
                chunks = resilient_mic_chunks(stop_ev, on_status=self._emit_voice_state)
                await ctrl.run(chunks)
            except Exception as exc:
                if not stop_ev.is_set():
                    self._emit_voice_state("error", f"Mic stopped: {str(exc)[:110]}")

        asyncio.run(_runner())

    def _handle_barge_in(self) -> None:
        self.speaker.stop()
        if self._busy:
            self._cancel_current_task("user voice stop", wait_s=0.4)
            self.on_answer("Stopped.")
            self.on_state("stopped", "Stopped")

    def _cancel_current_task(self, reason: str = "superseded", wait_s: float = 0.8) -> None:
        with self._lock:
            self._task_gen += 1
            ks = self._active_killswitch
            gate = self._active_gate
            t = self._task_thread
        if gate is not None:
            try:
                gate.confirmations = False
            except Exception:
                pass
        if ks is not None:
            ks.trigger(reason)
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=wait_s)

    def _handle_voice_intent(self, intent: VoiceIntent) -> None:
        self.speaker.stop()
        if intent.kind == "interrupt":
            self._cancel_current_task("user voice stop", wait_s=0.4)
            self.on_partial("")
            self.on_answer("Stopped.")
            self.on_state("stopped", "Stopped")
            return

        if intent.kind == "sleep":
            self.on_partial("")
            self.on_state("ambient", "Going ambient")
            return

        if intent.kind == "clarify":
            msg = intent.clarification or "Could you clarify what you mean?"
            self.memory.last_app = _active_window_app() or self.memory.last_app
            self.memory.add_user(intent.text)
            self.memory.add_assistant(msg, action="clarify")
            self.on_answer(msg)
            self._speak_text(msg)
            return

        # New actionable command supersedes any older in-flight task.
        if self._busy:
            self._cancel_current_task("superseded by new voice instruction", wait_s=0.9)

        if intent.kind == "instant" and intent.instant_intent is not None:
            threading.Thread(
                target=self._run_instant_thread, args=(intent,), daemon=True
            ).start()
            return

        enriched = self._build_contextual_prompt(intent.resolved_text or intent.text, intent.kind)
        self.memory.last_app = _active_window_app() or self.memory.last_app
        self.memory.add_user(intent.text)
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

    def _run_instant_thread(self, intent: VoiceIntent) -> None:
        inst = intent.instant_intent
        assert inst is not None
        with self._lock:
            if self._busy:
                return
            self._busy = True
            self._task_gen += 1
            gen = self._task_gen
        try:
            self.on_state("executing", f"Fast command: {intent.text[:48]}")
            cfg = self._build_config()
            settings = load_settings()
            live = str(settings.get("mode", "live")).lower() == "live"
            w, h = _screen_size()
            try:
                lines = instant.plan(inst, w, h, pointer=_cursor_xy())
            except instant.InstantError:
                # Fall back to full Brain when screen pointer or extra context is required.
                self._busy = False
                enriched = self._build_contextual_prompt(intent.text, "task")
                self.memory.last_app = _active_window_app() or self.memory.last_app
                self.memory.add_user(intent.text)
                self.run_text(enriched, display_text=intent.text)
                return

            ok, reply = asyncio.run(self._execute_instant_lines(cfg, live, intent.text, lines))
            if gen != self._task_gen:
                return
            if ok:
                app = _active_window_app()
                if app:
                    self.memory.last_app = app
                self.memory.add_user(intent.text)
                if inst.kind == "open" and inst.text:
                    self.memory.last_target = inst.text
                if inst.kind in {"scroll", "repeat"}:
                    self.memory.last_scroll = (
                        time.monotonic(),
                        inst.dx,
                        inst.dy or int(inst.pages * 120),
                    )
                self.memory.add_assistant(reply, action=f"instant:{inst.kind}")
                self.on_answer(reply)
                self.on_state("done", reply[:72])
                self._speak_text(reply)
            else:
                self.on_state("error", reply[:120])
        except Exception as exc:
            self.on_state("error", str(exc)[:140])
        finally:
            self._busy = False

    async def _execute_instant_lines(
        self, cfg: Config, live: bool, utterance: str, lines: list[str]
    ) -> tuple[bool, str]:
        from ..commands import parse_line

        clock = SessionClock()
        killswitch = KillSwitch()
        self._active_killswitch = killswitch
        decider = get_decider(cfg.decider, cfg)
        backend = (WindowsBackend() if sys.platform == "win32" else DryRunBackend()) if live else DryRunBackend()
        executor = Executor(backend, clock, killswitch, live=live)

        async def _confirm(cmd: Command, verdict: Verdict) -> bool:
            prompt = f"{describe_command(cmd)} ({verdict.reason})"
            self.on_state("confirming", prompt)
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
                verdict = await gate.assess(cmd, None, utterance)
                fin = await gate.finalize(cmd, verdict)
                if fin.action != "allow":
                    return False, f"Blocked: {fin.reason or 'denied'}"
                res = await executor.execute(cmd, None)
                if res.error:
                    return False, res.error
                if res.opened_app:
                    self.memory.last_target = res.opened_app
            return True, f"Done: {utterance}"
        finally:
            self._active_killswitch = None
            self._active_gate = None
            executor.release_all()

    def stop(self) -> None:
        self.speaker.stop()
        self._cancel_current_task("overlay stop", wait_s=0.3)

    def run_audio(self, pcm: bytes, rate: int) -> None:
        if not pcm:
            self.on_state("idle", "No audio captured")
            return
        threading.Thread(target=self._run_audio_thread, args=(pcm, rate), daemon=True).start()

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
            self.memory.add_user(shown)
        t = threading.Thread(
            target=self._run_text_thread, args=(clean, shown), daemon=True
        )
        self._task_thread = t
        t.start()

    def _build_config(self) -> Config:
        apply_keys_to_env()
        settings = load_settings()
        overrides = {
            "provider": settings.get("provider") or "gemini:gemini-3.1-flash-lite",
            "decider": settings.get("decider") or "local",
            "stt": settings.get("stt") or "gemini:gemini-3.1-flash-lite",
            "confirmations": bool(settings.get("confirmations", False)),
            "max_turns": 12,
        }
        return load_config(None, overrides)

    def _run_audio_thread(self, pcm: bytes, rate: int) -> None:
        with self._lock:
            if self._busy:
                return
            self._busy = True
            self._task_gen += 1
            gen = self._task_gen
        try:
            self.on_state("transcribing", "Transcribing voice...")
            cfg = self._build_config()
            stt = make_stt(cfg.stt, cfg)
            transcript = asyncio.run(stt.transcribe(pcm, rate)).strip()
            if not transcript:
                self.on_state("idle", "Didn't catch anything")
                return
            self.on_partial(transcript)
            self.on_answer(f"You: {transcript}")
            self.memory.last_app = _active_window_app() or self.memory.last_app
            self.memory.add_user(transcript)
            enriched = self._build_contextual_prompt(transcript, "task")
            asyncio.run(self._execute_task(cfg, enriched, display_text=transcript, gen=gen))
        except Exception as exc:
            self.on_state("error", str(exc)[:140])
        finally:
            self._busy = False

    def _run_text_thread(self, text: str, display_text: str | None = None) -> None:
        with self._lock:
            if self._busy:
                return
            self._busy = True
            self._task_gen += 1
            gen = self._task_gen
        try:
            cfg = self._build_config()
            asyncio.run(self._execute_task(cfg, text, display_text=display_text, gen=gen))
        except Exception as exc:
            self.on_state("error", str(exc)[:140])
        finally:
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
        if vendor not in {"fake", "ollama", "lmstudio", "vllm", "openai-compatible", "chatgpt", "codex"}:
            if not cfg.api_key(vendor):
                self.on_state("error", f"Missing API key for {vendor}")
                return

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
            self.on_state("reading", "Reading screen...")
            ring = FrameRing(cfg.ring_size)
            display = pick_display(cfg.display)
            cap_backend = make_backend("auto")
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

        provider = get_provider(cfg.provider, cfg)
        decider = get_decider(cfg.decider, cfg)
        backend = (WindowsBackend() if sys.platform == "win32" else DryRunBackend()) if live else DryRunBackend()
        executor = Executor(backend, clock, killswitch, live=live)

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
                    user32.SetForegroundWindow(prev_hwnd)
                    time.sleep(0.06)
                except Exception:
                    pass
            return approved

        async def prompt_confirm(cmd: Command, verdict: Verdict) -> bool:
            nonlocal confirm_grace_until
            prompt = f"{describe_command(cmd)} ({verdict.reason})"
            self.on_state("confirming", prompt)
            confirming_lock.set()
            try:
                return await asyncio.to_thread(prompt_confirm_sync, prompt)
            finally:
                confirm_grace_until = time.monotonic() + 0.35
                confirming_lock.clear()
                self.on_state("acting", "Continuing...")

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
                self.on_state("acting", cmd_text[:72])
                if cmd_text.startswith("answer "):
                    self.on_answer(cmd_text[7:].strip().strip('"'))
            elif line.startswith("say: "):
                self.on_answer(line[5:].strip().strip('"'))
            elif line.startswith("answer: ") and not line.endswith(" chars"):
                self.on_answer(line[8:].strip())

        brain = Brain(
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
            cursor=cursor_position,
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
            on_kill=lambda: loop.call_soon_threadsafe(self.on_state, "stopped", "Stopped (Esc x2)"),
        ).start()
        brain.user_idle = monitor.idle_for

        try:
            shown = (display_text or task_text).strip()
            self.on_state("thinking", f"Planning: {shown[:48]}")
            req = tasks.add(shown, activate=True)
            brain.note_task_id = req.id
            result = await brain.run(task_text)
            if gen is not None and gen != self._task_gen:
                return
            if result.status == "done" and (rec := tasks.get(req.id)) and rec.status != "done":
                tasks.done(req.id)
            if result.summary:
                self.memory.add_assistant(result.summary)
                self.on_answer(result.summary)
            elif result.error:
                self.on_answer(result.error)
            if killswitch.stopped or result.status == "stopped":
                self.on_state("stopped", "Stopped")
            elif result.status == "error":
                self.on_state("error", (result.error or "Error")[:120])
            else:
                self.on_state("done", (result.summary or "Completed")[:80])
                if result.summary:
                    self._speak_text(result.summary)
        finally:
            self._active_killswitch = None
            self._active_gate = None
            if monitor is not None:
                monitor.stop()
            if capturer is not None:
                capturer.stop()
            executor.release_all()
            tasks.close()
            tele.close()
