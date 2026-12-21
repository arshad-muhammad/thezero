"""Redesigned native-feeling floating desktop companion & motion engine for Windows."""

from __future__ import annotations

import ctypes
import math
import queue
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image, ImageTk

from .._win32 import ensure_dpi_aware
from .engine import DesktopRunner, record_mic_until
from .mascot_bridge import MascotBridge
from .secrets import load_settings, save_settings
from .zero_mascot_tk import ZeroMascotAnimator

WDA_EXCLUDEFROMCAPTURE = 0x11
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
SPI_GETCLIENTAREAANIMATION = 0x1042

# Neutral native Windows palette with restrained blue accent.
PALETTE = {
    "key": "#010101",
    "surface": "#FFFFFF",
    "surface_alt": "#F8FAFC",
    "pill": "#F1F5F9",
    "pill_hover": "#E2E8F0",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "ink": "#0F172A",
    "ink_2": "#334155",
    "muted": "#64748B",
    "accent": "#2563EB",
    "accent_soft": "#EFF6FF",
    "accent_ink": "#1D4ED8",
    "success": "#059669",
    "success_soft": "#ECFDF5",
    "warn": "#D97706",
    "warn_soft": "#FFFBEB",
    "warn_ink": "#92400E",
    "danger": "#DC2626",
    "danger_soft": "#FEF2F2",
}


@dataclass(frozen=True)
class StateVisual:
    ring: str
    tint: str
    label: str
    default_detail: str
    motion: str  # breath | wake | listen | speech | orbit | scan | act | speak | pause | confirm | done | recover | error


STATE_VISUALS: dict[str, StateVisual] = {
    "ambient": StateVisual("#64748B", "#F8FAFC", "Ambient", "Ambient · say 'TheZero'", "breath"),
    "idle": StateVisual("#2563EB", "#EFF6FF", "Ready", "Ready · click orb or hotkey", "breath"),
    "wake_detected": StateVisual("#0284C7", "#E0F2FE", "Awake", "Heard 'TheZero'...", "wake"),
    "listening": StateVisual("#2563EB", "#EFF6FF", "Listening", "Listening · speak naturally", "listen"),
    "speech_detected": StateVisual("#1D4ED8", "#DBEAFE", "Hearing", "Hearing speech...", "speech"),
    "transcribing": StateVisual("#2563EB", "#EFF6FF", "Transcribing", "Transcribing...", "orbit"),
    "understanding": StateVisual("#2563EB", "#EFF6FF", "Understanding", "Understanding...", "orbit"),
    "reading": StateVisual("#0284C7", "#E0F2FE", "Reading", "Reading screen...", "scan"),
    "thinking": StateVisual("#2563EB", "#EFF6FF", "Thinking", "Thinking...", "orbit"),
    "acting": StateVisual("#0F766E", "#F0FDFA", "Acting", "Acting...", "act"),
    "executing": StateVisual("#0F766E", "#F0FDFA", "Running", "Executing...", "act"),
    "speaking": StateVisual("#059669", "#ECFDF5", "Speaking", "Speaking · talk to interrupt", "speak"),
    "paused": StateVisual("#9CA3AF", "#F3F4F6", "Paused", "Paused · click orb to resume", "pause"),
    "recovering": StateVisual("#D97706", "#FFFBEB", "Recovering", "Recovering connection...", "recover"),
    "confirming": StateVisual("#D97706", "#FFFBEB", "Permission", "Needs confirmation", "confirm"),
    "done": StateVisual("#059669", "#ECFDF5", "Done", "Done", "done"),
    "stopped": StateVisual("#B45309", "#FEF3C7", "Stopped", "Stopped", "pause"),
    "error": StateVisual("#DC2626", "#FEF2F2", "Error", "Error", "error"),
}

# Preserve STATE_STYLE lookup compatibility for external/test inspection.
STATE_STYLE: dict[str, tuple[str, str, str]] = {
    k: (v.tint, v.ring, v.default_detail) for k, v in STATE_VISUALS.items()
}

_HIGH_IMPACT_WORDS = ("delete", "remove", "erase", "send", "submit", "pay", "purchase", "uninstall", "close", "quit")
_TASK_STATES = frozenset({"thinking", "reading", "acting", "executing"})
_AUTO_COLLAPSE_STATES = frozenset({"ambient", "idle", "done", "stopped"})


def _hex_to_rgb(hx: str) -> tuple[int, int, int]:
    h = hx.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _lerp_color(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    r = int(round(r1 + (r2 - r1) * t))
    g = int(round(g1 + (g2 - g1) * t))
    b = int(round(b1 + (b2 - b1) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


def _pick_font(root: tk.Tk) -> tuple[str, str]:
    try:
        import tkinter.font as tkfont

        fams = set(tkfont.families(root))
    except Exception:
        return "Segoe UI", "Segoe UI"
    display = "Segoe UI Variable Display" if "Segoe UI Variable Display" in fams else "Segoe UI"
    body = "Segoe UI Variable Text" if "Segoe UI Variable Text" in fams else "Segoe UI"
    return display, body


def _animations_enabled() -> bool:
    if sys.platform != "win32":
        return True
    try:
        val = wintypes.BOOL(True)
        ctypes.WinDLL("user32", use_last_error=True).SystemParametersInfoW(
            SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(val), 0
        )
        return bool(val.value)
    except Exception:
        return True


def _work_area_for_point(x: int, y: int, fallback_w: int, fallback_h: int) -> tuple[int, int, int, int]:
    """Return `(left, top, right, bottom)` work area (excluding taskbar) for the monitor at `(x, y)`."""
    if sys.platform != "win32":
        return 0, 0, fallback_w, fallback_h
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        hmon = user32.MonitorFromPoint(wintypes.POINT(x, y), 2)  # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            if r.right > r.left and r.bottom > r.top:
                return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        pass
    return 0, 0, fallback_w, fallback_h


def _load_asset_image(name: str, size: tuple[int, int]) -> ImageTk.PhotoImage | None:
    asset = Path(__file__).resolve().parents[1] / "assets" / name
    if not asset.is_file():
        return None
    try:
        im = Image.open(asset).convert("RGBA").resize(size, Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(im)
    except Exception:
        return None


def _exclude_from_capture(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        ctypes.WinDLL("user32", use_last_error=True).SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def _set_noactivate(hwnd: int, enabled: bool) -> None:
    """Keep the floating companion from stealing foreground focus on clicks."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
        if enabled:
            new_style = style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        else:
            new_style = (style & ~WS_EX_NOACTIVATE) | WS_EX_TOOLWINDOW
        if new_style != style:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


class _OrbAnimator:
    """Drives smooth state-specific motion, audio reactivity, and color transitions on the Tk loop."""

    def __init__(
        self,
        canvas: tk.Canvas,
        *,
        size: int = 68,
        logo: ImageTk.PhotoImage | None = None,
        reduced_motion: bool = False,
    ) -> None:
        self.canvas = canvas
        self.size = size
        self.cx = size / 2.0
        self.cy = size / 2.0
        self.logo = logo
        self.reduced_motion = reduced_motion

        self.state = "ambient"
        self.target_ring = STATE_VISUALS["ambient"].ring
        self.current_ring = self.target_ring
        self.target_tint = STATE_VISUALS["ambient"].tint
        self.current_tint = self.target_tint

        self.level = 0.0
        self.smooth_level = 0.0
        self.hovered = False
        self.state_since = time.monotonic()
        self._last_tick = time.monotonic()
        self._phase = 0.0

    def set_state(self, state: str) -> None:
        vis = STATE_VISUALS.get(state, STATE_VISUALS["idle"])
        self.state = state
        self.target_ring = vis.ring.lower()
        self.target_tint = vis.tint.lower()
        self.state_since = time.monotonic()

    def set_level(self, level: float) -> None:
        self.level = max(0.0, min(1.0, float(level)))

    def needs_continuous_tick(self) -> bool:
        if self.reduced_motion:
            return False
        if (
            self.current_ring.lower() != self.target_ring.lower()
            or self.current_tint.lower() != self.target_tint.lower()
        ):
            return True
        vis = STATE_VISUALS.get(self.state, STATE_VISUALS["idle"])
        if vis.motion in {"pause"} and not self.hovered and self.smooth_level < 0.02:
            return False
        return True

    def tick(self) -> int:
        """Advance animation by elapsed time, redraw orb, and return next delay in ms."""
        now = time.monotonic()
        dt = min(0.1, max(0.008, now - self._last_tick))
        self._last_tick = now
        age = now - self.state_since

        if self.reduced_motion:
            self.current_ring = self.target_ring
            self.current_tint = self.target_tint
            self.smooth_level = self.level
            self._render(age, 0.0)
            return 0

        # Smoothly blend colors toward target state.
        blend = min(1.0, dt * 11.0)
        self.current_ring = (
            _lerp_color(self.current_ring, self.target_ring, blend)
            if blend < 0.99 and self.current_ring.lower() != self.target_ring.lower()
            else self.target_ring.lower()
        )
        self.current_tint = (
            _lerp_color(self.current_tint, self.target_tint, blend)
            if blend < 0.99 and self.current_tint.lower() != self.target_tint.lower()
            else self.target_tint.lower()
        )
        self.smooth_level += (self.level - self.smooth_level) * min(1.0, dt * 16.0)
        self._phase += dt

        self._render(age, self._phase)

        vis = STATE_VISUALS.get(self.state, STATE_VISUALS["idle"])
        if vis.motion == "breath" and not self.hovered and self.smooth_level < 0.02:
            return 65  # ~15 fps calm breathing
        if vis.motion == "pause" and self.current_ring.lower() == self.target_ring.lower():
            return 0  # idle static
        return 33  # ~30 fps for active motion & audio reactivity

    def _render(self, age: float, phase: float) -> None:
        c = self.canvas
        c.delete("all")
        vis = STATE_VISUALS.get(self.state, STATE_VISUALS["idle"])
        motion = vis.motion
        sc = self.size / 68.0

        # Base orb radius (~52px medallion inside 68x68 canvas)
        r = 25.0 * sc
        dx = 0.0
        ring_w = (2.4 if not self.hovered else 2.9) * sc

        if not self.reduced_motion:
            if motion == "breath":
                r += 1.0 * sc * math.sin(phase * 1.5)
            elif motion == "listen":
                r += (1.2 * math.sin(phase * 2.8) + self.smooth_level * 2.2) * sc
            elif motion == "speech":
                r += (0.8 + self.smooth_level * 3.8) * sc
                ring_w = 3.1 * sc
            elif motion == "speak":
                r += (1.4 * abs(math.sin(phase * 5.2)) + self.smooth_level * 2.2) * sc
            elif motion == "act":
                r += 1.2 * sc * math.sin(phase * 6.0)
                ring_w = 2.9 * sc
            elif motion == "confirm":
                r += 1.5 * sc * (0.5 + 0.5 * math.sin(phase * 3.4))
                ring_w = 3.0 * sc
            elif motion == "error" and age < 0.30:
                dx = 2.6 * sc * math.sin(age * 42.0) * (1.0 - age / 0.30)

        cx = self.cx + dx
        cy = self.cy

        # Wake / completion outward ripple (confined inside canvas bounds, crisp border)
        if not self.reduced_motion and motion in {"wake", "done"} and age < 0.55:
            p = age / 0.55
            rr = r + (2.5 + p * 4.5) * sc
            rc = _lerp_color(self.current_ring, PALETTE["border"], p)
            c.create_oval(cx - rr, cy - rr, cx + rr, cy + rr, outline=rc, width=max(1.0, 2.0 * sc * (1.0 - p)))

        # Crisp porcelain outer bezel matching expanded card & hover pill surface/border language
        bezel = 3.0 * sc
        c.create_oval(
            cx - r - bezel,
            cy - r - bezel,
            cx + r + bezel,
            cy + r + bezel,
            fill=PALETTE["surface"],
            outline=PALETTE["border_strong"],
            width=max(1.0, 1.2 * sc),
        )
        c.create_oval(
            cx - r,
            cy - r,
            cx + r,
            cy + r,
            fill=self.current_tint,
            outline=self.current_ring,
            width=ring_w,
        )

        # Orbit / scan / action arc (rounded stroke ends)
        if not self.reduced_motion and motion in {"orbit", "scan", "act", "recover"}:
            ar = r
            if motion == "orbit":
                start = (phase * 210.0) % 360.0
                extent = 95.0 + 25.0 * math.sin(phase * 2.5)
            elif motion == "scan":
                start = 180.0 + 60.0 * math.sin(phase * 3.5)
                extent = 70.0
            elif motion == "recover":
                start = (phase * 120.0) % 360.0
                extent = 75.0
            else:
                start = (phase * 300.0) % 360.0
                extent = 115.0
            c.create_arc(
                cx - ar,
                cy - ar,
                cx + ar,
                cy + ar,
                start=start,
                extent=extent,
                style="arc",
                outline=PALETTE["ink"] if motion == "act" else self.current_ring,
                width=ring_w + 0.8 * sc,
            )

        # Inner emblem / audio-reactive indicator
        if motion == "pause":
            bw = max(2.5, 3.2 * sc)
            c.create_line(
                cx - 4.0 * sc, cy - 6.0 * sc, cx - 4.0 * sc, cy + 6.0 * sc,
                fill=self.current_ring, width=bw, capstyle="round",
            )
            c.create_line(
                cx + 4.0 * sc, cy - 6.0 * sc, cx + 4.0 * sc, cy + 6.0 * sc,
                fill=self.current_ring, width=bw, capstyle="round",
            )
        elif motion in {"speech", "speak"}:
            # 5-bar symmetrical rounded real-time level visualizer
            weights = (0.45, 0.8, 1.0, 0.8, 0.45)
            lvl = max(0.18 if motion == "speak" else 0.12, self.smooth_level)
            bw = max(2.2, 2.8 * sc)
            for idx, w in enumerate(weights):
                bx = cx + (idx - 2) * 5.2 * sc
                mod = 1.0 if self.reduced_motion else (0.75 + 0.25 * math.sin(phase * 8.0 + idx * 1.1))
                bh = max(4.0, min(19.0, 4.0 + lvl * 17.0 * w * mod)) * sc
                c.create_line(
                    bx, cy - bh / 2, bx, cy + bh / 2,
                    fill=self.current_ring, width=bw, capstyle="round",
                )
        elif motion == "done" and age < 1.2:
            # Vector checkmark on completion
            c.create_line(
                cx - 7 * sc, cy + 0.5 * sc, cx - 2 * sc, cy + 5.5 * sc, cx + 8 * sc, cy - 5.5 * sc,
                fill=self.current_ring, width=max(2.0, 2.8 * sc), capstyle="round", joinstyle="round",
            )
        elif self.logo is not None:
            c.create_image(cx, cy, image=self.logo)
        else:
            # Vector mic glyph fallback
            c.create_oval(
                cx - 4.5 * sc, cy - 9 * sc, cx + 4.5 * sc, cy + 3 * sc,
                fill=self.current_ring, outline="",
            )
            c.create_line(cx, cy + 3 * sc, cx, cy + 9 * sc, fill=self.current_ring, width=max(1.5, 2.0 * sc))
            c.create_line(
                cx - 5 * sc, cy + 9 * sc, cx + 5 * sc, cy + 9 * sc,
                fill=self.current_ring, width=max(1.5, 2.0 * sc), capstyle="round",
            )


class FloatingOverlay:
    """Compact, expandable native-style floating companion with unified state motion."""

    def __init__(
        self,
        *,
        on_open_dashboard: Callable[[], None],
        on_quit: Callable[[], None],
        auto_start_voice: bool = True,
    ) -> None:
        self.on_open_dashboard = on_open_dashboard
        self.on_quit = on_quit
        self._auto_start_voice = auto_start_voice
        self.root: tk.Tk | None = None
        self.runner = DesktopRunner(
            on_state=self._queue_state,
            on_answer=self._queue_answer,
            on_confirm=self._ask_confirm_blocking,
            on_level=self._queue_level,
            on_partial=self._queue_partial,
        )
        self._listening_stop: threading.Event | None = None
        settings = load_settings()
        init_state = "ambient" if str(settings.get("voice_mode", "continuous")).lower() == "continuous" else "idle"
        self._state = init_state
        self._detail = STATE_VISUALS[init_state].default_detail
        self._confirm_event = threading.Event()
        self._confirm_result = False
        self._drag_origin: tuple[int, int] | None = None
        self._dragged = False
        self._expanded = False
        self._pinned_open = False
        self._settings_open = False
        self._syncing_geom = False
        self._hover_hide_job: str | None = None
        self._auto_collapse_job: str | None = None
        self._anim_job: str | None = None
        self._task_bar_phase = 0.0
        self._levels: list[float] = [0.0] * 10
        self._last_level_draw = 0.0
        self._partial_text = ""
        self._orb_logo: ImageTk.PhotoImage | None = None
        self._app_icon: ImageTk.PhotoImage | None = None
        self._animator: ZeroMascotAnimator | None = None
        self._mascot_bridge = MascotBridge()
        self._anchor_right = 0
        self._anchor_bottom = 0
        self._display_font = "Segoe UI"
        self._body_font = "Segoe UI"
        self._dpi_scale = 1.0
        self._card_w = 370
        self._ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()

    def _s(self, dp: float) -> int:
        return max(1, int(round(dp * self._dpi_scale)))

    # ------------------------------------------------------------------ thread-safe marshaling
    def _post_ui(self, fn: Callable[[], None]) -> None:
        if self.root is None:
            return
        self._ui_queue.put(fn)
        try:
            self.root.after(0, self._drain_ui_queue)
        except Exception:
            pass

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass

    def _queue_state(self, state: str, detail: str) -> None:
        self._post_ui(lambda s=state, d=detail: self._apply_state(s, d))

    def _queue_answer(self, text: str) -> None:
        self._post_ui(lambda t=text: self._show_answer(t))

    def _queue_level(self, level: float) -> None:
        if self.root is None:
            return
        now = time.monotonic()
        if now - self._last_level_draw < 0.045 and level > 0.02:
            return
        self._last_level_draw = now
        self._post_ui(lambda v=level: self._update_waveform(v))

    def _queue_partial(self, text: str) -> None:
        self._post_ui(lambda t=text: self._show_partial(t))

    def _ask_confirm_blocking(self, prompt: str) -> bool:
        self._confirm_result = False
        self._confirm_event.clear()
        self._post_ui(lambda p=prompt: self._show_confirm(p))
        self._confirm_event.wait(timeout=45.0)
        return self._confirm_result

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._build()
        assert self.root is not None
        self.root.mainloop()

    def reload_voice_settings(self, *, start_active: bool = False) -> None:
        if self.root is not None:
            s = load_settings()
            if hasattr(self, "spk_var"):
                spk_on = bool(s.get("speak_replies", False))
                self.root.after(0, lambda: self._sync_speak_button(spk_on))
            if hasattr(self, "comp_var"):
                comp_live = str(s.get("companion_mode", "standard")).lower() == "live"
                self.root.after(0, lambda: self._sync_companion_button(comp_live))
            if hasattr(self, "ask_var"):
                ask_on = bool(s.get("confirmations", False))
                self.root.after(0, lambda: self._sync_ask_button(ask_on))
        self.runner.reload_voice_settings(start_active=start_active)

    def _cancel_timers(self) -> None:
        if self.root is None:
            return
        for attr in ("_anim_job", "_hover_hide_job", "_auto_collapse_job"):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _on_root_destroy(self, event) -> None:
        if event.widget is self.root:
            self._cancel_timers()
            self.runner.shutdown()
            if self._listening_stop is not None:
                self._listening_stop.set()

    def close(self) -> None:
        self._cancel_timers()
        self.runner.shutdown()
        if self._listening_stop is not None:
            self._listening_stop.set()
        if self.root is not None:
            self.root.after(0, self.root.destroy)

    # ------------------------------------------------------------------ UI construction
    def _build(self) -> None:
        ensure_dpi_aware()
        root = tk.Tk()
        self.root = root
        self._display_font, self._body_font = _pick_font(root)
        try:
            self._dpi_scale = max(1.0, min(2.5, float(root.winfo_fpixels("1i")) / 96.0))
        except Exception:
            self._dpi_scale = 1.0
        self._card_w = self._s(360)
        inner_w = self._card_w - self._s(32)

        root.title("TheZero Companion")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        bg_key = PALETTE["key"]
        root.configure(bg=bg_key)
        if sys.platform == "win32":
            root.attributes("-transparentcolor", bg_key)

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        left, top, right, bottom = _work_area_for_point(sw - 40, sh - 40, sw, sh)
        self._anchor_right = right - self._s(16)
        self._anchor_bottom = bottom - self._s(16)
        root.bind("<Destroy>", self._on_root_destroy)

        self._app_icon = _load_asset_image("logo-bg.png", (64, 64))
        self._orb_logo = _load_asset_image("logo-transparent.png", (28, 28))
        if self._app_icon is not None:
            root.iconphoto(True, self._app_icon)

        self.frame = tk.Frame(root, bg=bg_key)
        self.frame.pack(fill="both", expand=True)

        # Compact hover affordance pill (shown when collapsed & hovered)
        self.hover_pill = tk.Frame(
            self.frame,
            bg=PALETTE["surface"],
            highlightbackground=PALETTE["border_strong"],
            highlightthickness=1,
            padx=self._s(10),
            pady=self._s(5),
            cursor="hand2",
        )
        dot_sz = max(8, self._s(6))
        self.hover_dot = tk.Canvas(
            self.hover_pill, width=dot_sz, height=dot_sz, bg=PALETTE["surface"], highlightthickness=0
        )
        self.hover_dot.pack(side="left", padx=(0, self._s(6)))
        self.hover_dot.create_oval(1, 1, dot_sz - 1, dot_sz - 1, fill=PALETTE["accent"], outline="")
        self.hover_lbl = tk.Label(
            self.hover_pill,
            text=self._detail,
            bg=PALETTE["surface"],
            fg=PALETTE["ink"],
            font=(self._body_font, 9),
            cursor="hand2",
        )
        self.hover_lbl.pack(side="left")
        self.hover_open_lbl = tk.Label(
            self.hover_pill,
            text="Open",
            bg=PALETTE["accent_soft"],
            fg=PALETTE["accent_ink"],
            font=(self._body_font, 8, "bold"),
            padx=self._s(7),
            pady=self._s(1),
            cursor="hand2",
        )
        self.hover_open_lbl.pack(side="left", padx=(self._s(8), 0))
        for w in (self.hover_pill, self.hover_lbl, self.hover_open_lbl, self.hover_dot):
            w.bind("<Enter>", self._on_hover_enter)
            w.bind("<Leave>", self._on_hover_leave)
            w.bind("<ButtonRelease-1>", lambda _e: self._expand(pin=True))

        # Expandable companion surface (anchored beside the orb when expanded)
        self.card = tk.Frame(
            self.frame,
            bg=PALETTE["surface"],
            highlightbackground=PALETTE["border_strong"],
            highlightthickness=1,
            padx=self._s(15),
            pady=self._s(12),
        )

        # 1. Minimal header bar
        header = tk.Frame(self.card, bg=PALETTE["surface"])
        header.pack(fill="x")

        hdot_sz = max(8, self._s(7))
        self.status_dot = tk.Canvas(header, width=hdot_sz, height=hdot_sz, bg=PALETTE["surface"], highlightthickness=0)
        self.status_dot.pack(side="left", padx=(0, self._s(6)))
        self._draw_status_dot(STATE_VISUALS[self._state].ring)

        self.brand_lbl = tk.Label(
            header, text="TheZero", bg=PALETTE["surface"], fg=PALETTE["ink"], font=(self._display_font, 10, "bold")
        )
        self.brand_lbl.pack(side="left")

        self.state_chip = tk.Label(
            header,
            text=STATE_VISUALS[self._state].label,
            bg=STATE_VISUALS[self._state].tint,
            fg=STATE_VISUALS[self._state].ring,
            font=(self._body_font, 8, "bold"),
            padx=self._s(8),
            pady=self._s(2),
        )
        self.state_chip.pack(side="left", padx=(self._s(8), 0))

        # Right-aligned minimal controls with balanced spacing
        self.collapse_btn = self._icon_btn(header, self._draw_chevron_down, self._collapse, tip="Collapse")
        self.collapse_btn.pack(side="right")

        self.settings_btn = self._icon_btn(header, self._draw_sliders, self._toggle_settings_drawer, tip="Controls")
        self.settings_btn.pack(side="right", padx=(0, self._s(4)))

        self.stop_btn = tk.Button(
            header,
            text="Stop",
            command=self._on_stop_click,
            bg=PALETTE["danger_soft"],
            fg=PALETTE["danger"],
            activebackground="#FEE2E2",
            activeforeground=PALETTE["danger"],
            relief="flat",
            bd=0,
            padx=self._s(9),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        )
        self.stop_btn.pack(side="right", padx=(self._s(8), self._s(5)))

        # Crisp hairline separating header bar from telemetry & conversation body
        tk.Frame(self.card, height=1, bg=PALETTE["border"]).pack(fill="x", pady=(self._s(8), self._s(6)))

        # 2. Quiet inline telemetry & contextual status caption
        sub_row = tk.Frame(self.card, bg=PALETTE["surface"])
        sub_row.pack(fill="x", pady=(0, self._s(2)))
        self.wave_canvas = tk.Canvas(
            sub_row, width=self._s(44), height=self._s(13), bg=PALETTE["surface"], highlightthickness=0
        )
        self.wave_canvas.pack(side="left")

        self.status_lbl = tk.Label(
            sub_row,
            text=self._detail,
            bg=PALETTE["surface"],
            fg=PALETTE["muted"],
            font=(self._body_font, 8),
            wraplength=max(200, inner_w - self._s(54)),
            justify="left",
            anchor="w",
        )
        self.status_lbl.pack(side="left", fill="x", expand=True, padx=(self._s(8), 0))

        # 3. Collapsible secondary settings drawer (two clean balanced rows; hidden by default)
        settings = load_settings()
        self.settings_row = tk.Frame(
            self.card,
            bg=PALETTE["surface_alt"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            padx=self._s(9),
            pady=self._s(7),
        )
        s_row1 = tk.Frame(self.settings_row, bg=PALETTE["surface_alt"])
        s_row1.pack(fill="x")
        s_row2 = tk.Frame(self.settings_row, bg=PALETTE["surface_alt"])
        s_row2.pack(fill="x", pady=(self._s(5), 0))

        self.mode_var = tk.StringVar(value=str(settings.get("mode", "live")).upper())
        self.mode_btn = tk.Button(
            s_row1,
            textvariable=self.mode_var,
            command=self._toggle_mode,
            bg=PALETTE["accent_soft"],
            fg=PALETTE["accent_ink"],
            relief="flat",
            bd=0,
            padx=self._s(8),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        )
        self.mode_btn.pack(side="left")

        comp_live = str(settings.get("companion_mode", "standard")).lower() == "live"
        self.comp_var = tk.StringVar(value="COMP:LIVE" if comp_live else "COMP:STD")
        self.comp_btn = tk.Button(
            s_row1,
            textvariable=self.comp_var,
            command=self._toggle_companion_mode,
            bg=PALETTE["accent_soft"] if comp_live else PALETTE["pill"],
            fg=PALETTE["accent_ink"] if comp_live else PALETTE["ink_2"],
            relief="flat",
            bd=0,
            padx=self._s(8),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        )
        self.comp_btn.pack(side="left", padx=(self._s(5), 0))

        ask_on = bool(settings.get("confirmations", False))
        self.ask_var = tk.StringVar(value="ASK:ON" if ask_on else "ASK:OFF")
        self.ask_btn = tk.Button(
            s_row1,
            textvariable=self.ask_var,
            command=self._toggle_confirmations,
            bg=PALETTE["warn_soft"] if ask_on else PALETTE["success_soft"],
            fg=PALETTE["warn_ink"] if ask_on else PALETTE["success"],
            relief="flat",
            bd=0,
            padx=self._s(8),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        )
        self.ask_btn.pack(side="left", padx=(self._s(5), 0))

        spk_on = bool(settings.get("speak_replies", False))
        self.spk_var = tk.StringVar(value="VOICE:ON" if spk_on else "VOICE:OFF")
        self.spk_btn = tk.Button(
            s_row2,
            textvariable=self.spk_var,
            command=self._toggle_speak,
            bg=PALETTE["success_soft"] if spk_on else PALETTE["pill"],
            fg=PALETTE["success"] if spk_on else PALETTE["ink_2"],
            relief="flat",
            bd=0,
            padx=self._s(8),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        )
        self.spk_btn.pack(side="left")

        self.pause_btn = tk.Button(
            s_row2,
            text="Pause Mic",
            command=self._toggle_pause,
            bg=PALETTE["pill"],
            fg=PALETTE["ink_2"],
            relief="flat",
            bd=0,
            padx=self._s(8),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        )
        self.pause_btn.pack(side="left", padx=(self._s(5), 0))

        tk.Button(
            s_row2,
            text="Setup",
            command=self.on_open_dashboard,
            bg=PALETTE["surface"],
            fg=PALETTE["ink_2"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            relief="flat",
            bd=0,
            padx=self._s(8),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        ).pack(side="right")

        # 4. Active task progress & inline pause/resume strip (hidden unless task is running/paused)
        self.task_row = tk.Frame(
            self.card,
            bg=PALETTE["surface_alt"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            padx=self._s(10),
            pady=self._s(7),
        )
        t_top = tk.Frame(self.task_row, bg=PALETTE["surface_alt"])
        t_top.pack(fill="x")
        self.task_lbl = tk.Label(
            t_top,
            text="",
            bg=PALETTE["surface_alt"],
            fg=PALETTE["ink"],
            font=(self._body_font, 8, "bold"),
            anchor="w",
            justify="left",
        )
        self.task_lbl.pack(side="left", fill="x", expand=True, padx=(0, self._s(8)))
        self.task_pause_btn = tk.Button(
            t_top,
            text="Pause",
            command=self._toggle_task_pause,
            bg=PALETTE["surface"],
            fg=PALETTE["ink_2"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            relief="flat",
            bd=0,
            padx=self._s(8),
            pady=self._s(2),
            font=(self._body_font, 8, "bold"),
            cursor="hand2",
        )
        self.task_pause_btn.pack(side="right")
        self.task_bar = tk.Canvas(
            self.task_row,
            width=max(200, inner_w - self._s(22)),
            height=max(3, self._s(2.5)),
            bg=PALETTE["border"],
            highlightthickness=0,
        )
        self.task_bar.pack(fill="x", pady=(self._s(5), 0))

        # 5. Live user transcript & assistant response bubbles
        self.transcript_lbl = tk.Label(
            self.card,
            text="",
            bg=PALETTE["accent_soft"],
            fg=PALETTE["accent_ink"],
            highlightbackground="#DBEAFE",
            highlightthickness=1,
            font=(self._body_font, 9),
            wraplength=max(240, inner_w - self._s(24)),
            justify="left",
            anchor="w",
            padx=self._s(10),
            pady=self._s(7),
        )

        self.answer_lbl = tk.Label(
            self.card,
            text="",
            bg=PALETTE["surface_alt"],
            fg=PALETTE["ink"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            font=(self._body_font, 9),
            wraplength=max(240, inner_w - self._s(24)),
            justify="left",
            anchor="w",
            padx=self._s(10),
            pady=self._s(8),
        )

        # 6. Safety confirmation card (hidden unless confirming)
        self.confirm_row = tk.Frame(
            self.card,
            bg=PALETTE["warn_soft"],
            highlightbackground=PALETTE["warn"],
            highlightthickness=1,
            padx=self._s(11),
            pady=self._s(9),
        )
        self.confirm_heading = tk.Label(
            self.confirm_row,
            text="Permission required",
            bg=PALETTE["warn_soft"],
            fg=PALETTE["warn_ink"],
            font=(self._body_font, 8, "bold"),
            anchor="w",
        )
        self.confirm_heading.pack(fill="x")
        self.confirm_text = tk.Label(
            self.confirm_row,
            text="",
            bg=PALETTE["warn_soft"],
            fg=PALETTE["ink"],
            font=(self._body_font, 9),
            wraplength=max(240, inner_w - self._s(26)),
            justify="left",
            anchor="w",
        )
        self.confirm_text.pack(fill="x", pady=(self._s(3), 0))
        c_btns = tk.Frame(self.confirm_row, bg=PALETTE["warn_soft"])
        c_btns.pack(fill="x", pady=(self._s(7), 0))
        tk.Button(
            c_btns,
            text="Allow",
            command=lambda: self._resolve_confirm(True),
            bg=PALETTE["ink"],
            fg="#FFFFFF",
            relief="flat",
            bd=0,
            padx=self._s(11),
            pady=self._s(3),
            font=(self._body_font, 9, "bold"),
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            c_btns,
            text="Allow & Auto",
            command=self._allow_and_auto,
            bg=PALETTE["accent"],
            fg="#FFFFFF",
            relief="flat",
            bd=0,
            padx=self._s(10),
            pady=self._s(3),
            font=(self._body_font, 9, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=(self._s(6), 0))
        tk.Button(
            c_btns,
            text="Cancel",
            command=lambda: self._resolve_confirm(False),
            bg=PALETTE["surface"],
            fg=PALETTE["ink_2"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            relief="flat",
            bd=0,
            padx=self._s(10),
            pady=self._s(3),
            font=(self._body_font, 9),
            cursor="hand2",
        ).pack(side="left", padx=(self._s(6), 0))

        # 7. Unified composer row (inset input wrapper + height-matched Send button)
        self.input_row = tk.Frame(self.card, bg=PALETTE["surface"])
        self.input_row.pack(fill="x", pady=(self._s(9), 0))
        entry_wrap = tk.Frame(
            self.input_row,
            bg=PALETTE["surface_alt"],
            highlightbackground=PALETTE["border_strong"],
            highlightthickness=1,
            padx=self._s(9),
            pady=self._s(4),
        )
        entry_wrap.pack(side="left", fill="both", expand=True, padx=(0, self._s(7)))
        self.entry = tk.Entry(
            entry_wrap,
            bg=PALETTE["surface_alt"],
            fg=PALETTE["ink"],
            insertbackground=PALETTE["ink"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=(self._body_font, 9),
        )
        self.entry.pack(fill="both", expand=True)
        self._placeholder = "Message TheZero..."
        self.entry.insert(0, self._placeholder)
        self.entry.bind("<Button-1>", self._on_entry_click)
        self.entry.bind("<FocusIn>", self._clear_placeholder)
        self.entry.bind("<FocusOut>", self._on_entry_blur)
        self.entry.bind("<Escape>", self._on_entry_escape)
        self.entry.bind("<Return>", lambda _e: self._submit_entry())

        tk.Button(
            self.input_row,
            text="Send",
            command=self._submit_entry,
            bg=PALETTE["accent"],
            fg="#FFFFFF",
            activebackground="#1D4ED8",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=self._s(13),
            pady=self._s(4),
            font=(self._body_font, 9, "bold"),
            cursor="hand2",
        ).pack(side="right", fill="y")

        # 8. Primary persistent ZERO 3D-shaded mascot canvas (replaces the legacy orb)
        self.canvas = tk.Canvas(
            self.frame, width=76, height=76, bg=bg_key, highlightthickness=0, cursor="hand2"
        )
        if self._auto_start_voice:
            self._mascot_bridge.start()
        self._animator = ZeroMascotAnimator(
            self.canvas,
            size=76,
            reduced_motion=not _animations_enabled(),
            bridge=self._mascot_bridge,
        )
        self._animator.set_state(self._state)
        self._animator.tick()
        self._draw_waveform(STATE_VISUALS[self._state].ring)

        self.canvas.bind("<Enter>", self._on_hover_enter)
        self.canvas.bind("<Leave>", self._on_hover_leave)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<ButtonRelease-3>", lambda _e: self._toggle_pause())

        # Start compact in collapsed mode unless auto_start starts in an active flow.
        self._expanded = False
        self._sync_geometry()

        root.update_idletasks()
        _exclude_from_capture(root.winfo_id())
        _set_noactivate(root.winfo_id(), True)
        self._schedule_anim()

        if self._auto_start_voice:
            root.after(150, self.runner.start_voice_session)

    # ------------------------------------------------------------------ vector button helpers
    def _icon_btn(self, parent: tk.Widget, draw_fn: Callable[[tk.Canvas, str], None], command, *, tip: str) -> tk.Canvas:
        sz = max(22, self._s(16))
        c = tk.Canvas(parent, width=sz, height=sz, bg=PALETTE["surface"], highlightthickness=0, cursor="hand2")
        draw_fn(c, PALETTE["ink_2"])
        c.bind("<Enter>", lambda _e: c.config(bg=PALETTE["pill"]))
        c.bind("<Leave>", lambda _e: c.config(bg=PALETTE["surface"]))
        c.bind("<ButtonRelease-1>", lambda _e: command())
        return c

    def _draw_chevron_down(self, c: tk.Canvas, color: str) -> None:
        c.delete("all")
        sz = max(22, self._s(16))
        sc = sz / 22.0
        c.create_line(
            6 * sc, 9 * sc, 11 * sc, 14 * sc, 16 * sc, 9 * sc,
            fill=color, width=max(1.5, 1.8 * sc), capstyle="round", joinstyle="round",
        )

    def _draw_sliders(self, c: tk.Canvas, color: str) -> None:
        c.delete("all")
        sz = max(22, self._s(16))
        sc = sz / 22.0
        lw = max(1.2, 1.4 * sc)
        kr = 2.0 * sc
        for y, kx in ((7, 9), (11, 14), (15, 8)):
            c.create_line(5 * sc, y * sc, 17 * sc, y * sc, fill=color, width=lw, capstyle="round")
            c.create_oval(
                kx * sc - kr, y * sc - kr, kx * sc + kr, y * sc + kr,
                fill=PALETTE["surface"], outline=color, width=lw,
            )

    def _draw_status_dot(self, color: str) -> None:
        if hasattr(self, "status_dot"):
            self.status_dot.delete("all")
            sz = max(8, self._s(7))
            self.status_dot.create_oval(1, 1, sz - 1, sz - 1, fill=color, outline="")

    # ------------------------------------------------------------------ geometry & expansion
    def _sync_geometry(self) -> None:
        if self.root is None:
            return
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        left, top, right, bottom = _work_area_for_point(self._anchor_right, self._anchor_bottom, sw, sh)
        work_w = max(320, right - left)

        if self._expanded:
            self.hover_pill.place_forget()
            gap_orb = self._s(8)
            max_card_w = max(280, work_w - 84 - gap_orb)
            card_w = min(max_card_w, max(self._card_w, self.card.winfo_reqwidth()))
            win_w = card_w + 84 + gap_orb
            req_h = max(130, self.card.winfo_reqheight())
            win_h = max(210, req_h + self._s(14))
            self.card.place(x=8, y=win_h - 8, anchor="sw", width=card_w)
            self.canvas.place(x=win_w - 82, y=win_h - 80)
        else:
            self.card.place_forget()
            win_h = 84
            if self._animator is not None and self._animator.hovered:
                pill_w = max(140, self.hover_pill.winfo_reqwidth())
                win_w = min(work_w - 16, max(284, pill_w + 106))
                self.canvas.place(x=win_w - 82, y=win_h - 80)
                self.hover_pill.place(x=win_w - 92, y=win_h - 42, anchor="e")
            else:
                win_w = 284
                self.canvas.place(x=win_w - 82, y=win_h - 80)
                self.hover_pill.place_forget()

        self._anchor_right = max(left + win_w, min(right, self._anchor_right))
        self._anchor_bottom = max(top + win_h, min(bottom, self._anchor_bottom))
        x = self._anchor_right - win_w
        y = self._anchor_bottom - win_h
        self.root.geometry(f"{win_w}x{win_h}+{x}+{y}")
        self.root.update_idletasks()

    def _expand(self, *, pin: bool = False) -> None:
        if pin:
            self._pinned_open = True
        self._cancel_auto_collapse()
        was_expanded = self._expanded
        if not self._expanded:
            self._expanded = True
        self._sync_geometry()
        if not was_expanded and self.root is not None and not self._syncing_geom:
            self._syncing_geom = True
            try:
                self.root.update()
            except Exception:
                pass
            finally:
                self._syncing_geom = False

    def _collapse(self) -> None:
        self._pinned_open = False
        self._settings_open = False
        if hasattr(self, "settings_row"):
            self.settings_row.pack_forget()
        self._expanded = False
        self._sync_geometry()

    def _schedule_auto_collapse(self, delay_ms: int = 4200) -> None:
        if self.root is None or self._pinned_open:
            return
        self._cancel_auto_collapse()
        self._auto_collapse_job = self.root.after(delay_ms, self._maybe_auto_collapse)

    def _cancel_auto_collapse(self) -> None:
        if self.root is not None and self._auto_collapse_job is not None:
            try:
                self.root.after_cancel(self._auto_collapse_job)
            except Exception:
                pass
            self._auto_collapse_job = None

    def _maybe_auto_collapse(self) -> None:
        self._auto_collapse_job = None
        if self._pinned_open or self._settings_open or not self._expanded:
            return
        if self._state not in _AUTO_COLLAPSE_STATES:
            return
        if self.root is not None and self.root.focus_get() is self.entry:
            return
        self._collapse()

    # ------------------------------------------------------------------ animation loop
    def _schedule_anim(self) -> None:
        if self.root is None or self._animator is None:
            return
        self._drain_ui_queue()
        if self._anim_job is not None:
            try:
                self.root.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None
        delay = self._animator.tick()
        if self._state in _TASK_STATES and hasattr(self, "task_bar") and self.task_bar.winfo_ismapped():
            self._draw_task_progress()
        if delay > 0:
            self._anim_job = self.root.after(delay, self._schedule_anim)

    def _draw_task_progress(self) -> None:
        w = max(200, self.task_bar.winfo_width() or 280)
        h = max(3, int(self.task_bar.cget("height")))
        self.task_bar.delete("all")
        self._task_bar_phase = (self._task_bar_phase + 0.05) % 1.0
        seg = w * 0.34
        x0 = self._task_bar_phase * (w + seg) - seg
        vis = STATE_VISUALS.get(self._state, STATE_VISUALS["acting"])
        self.task_bar.create_rectangle(max(0, x0), 0, min(w, x0 + seg), h, fill=vis.ring, outline="")

    # ------------------------------------------------------------------ hover & drag
    def _on_hover_enter(self, _e=None) -> None:
        if self.root is not None and self._hover_hide_job is not None:
            try:
                self.root.after_cancel(self._hover_hide_job)
            except Exception:
                pass
            self._hover_hide_job = None
        if self._animator is not None:
            self._animator.hovered = True
            self._schedule_anim()
        if not self._expanded:
            self._sync_geometry()

    def _on_hover_leave(self, _e=None) -> None:
        if self.root is None:
            return
        if self._hover_hide_job is not None:
            try:
                self.root.after_cancel(self._hover_hide_job)
            except Exception:
                pass
        self._hover_hide_job = self.root.after(180, self._finish_hover_leave)

    def _finish_hover_leave(self) -> None:
        self._hover_hide_job = None
        if self._animator is not None:
            self._animator.hovered = False
            self._schedule_anim()
        if not self._expanded:
            self._sync_geometry()

    def _on_press(self, event) -> None:
        self._drag_origin = (event.x_root, event.y_root)
        self._dragged = False

    def _on_drag(self, event) -> None:
        if self._drag_origin is None or self.root is None:
            return
        dx = event.x_root - self._drag_origin[0]
        dy = event.y_root - self._drag_origin[1]
        if abs(dx) > 3 or abs(dy) > 3:
            self._dragged = True
        self._drag_origin = (event.x_root, event.y_root)
        self._anchor_right += dx
        self._anchor_bottom += dy
        self._sync_geometry()

    def _on_release(self, _event) -> None:
        if self._dragged:
            return
        if not self._expanded:
            self._expand(pin=False)
        self._toggle_voice()

    # ------------------------------------------------------------------ entry & controls
    def _on_entry_click(self, _e=None) -> None:
        self._cancel_auto_collapse()
        if self.root is not None:
            _set_noactivate(self.root.winfo_id(), False)
            try:
                self.root.focus_force()
            except Exception:
                pass
            self.entry.focus_set()

    def _on_entry_blur(self, _e=None) -> None:
        if self.root is not None:
            _set_noactivate(self.root.winfo_id(), True)

    def _on_entry_escape(self, _e=None) -> None:
        if self.root is not None:
            self.frame.focus_set()
            _set_noactivate(self.root.winfo_id(), True)
        if self._state in _AUTO_COLLAPSE_STATES:
            self._collapse()

    def _clear_placeholder(self, _e=None) -> None:
        if self.entry.get() in {self._placeholder, "Redirect active task...", "Ask thezero...", "Ask TheZero..."}:
            self.entry.delete(0, tk.END)

    def _submit_entry(self) -> None:
        text = self.entry.get().strip()
        if not text or text in {self._placeholder, "Redirect active task...", "Ask thezero...", "Ask TheZero..."}:
            return
        self.entry.delete(0, tk.END)
        if self.root is not None:
            self.frame.focus_set()
            _set_noactivate(self.root.winfo_id(), True)
        self.runner.run_text(text)

    def _toggle_settings_drawer(self) -> None:
        self._settings_open = not self._settings_open
        if self._settings_open:
            self.settings_row.pack(fill="x", pady=(6, 2), before=self.input_row)
        else:
            self.settings_row.pack_forget()
        self._sync_geometry()

    def _toggle_mode(self) -> None:
        cur = str(load_settings().get("mode", "live")).lower()
        nxt = "dry-run" if cur == "live" else "live"
        save_settings({"mode": nxt})
        self.mode_var.set(nxt.upper())

    def _sync_ask_button(self, ask_on: bool) -> None:
        self.ask_var.set("ASK:ON" if ask_on else "ASK:OFF")
        self.ask_btn.config(
            bg=PALETTE["warn_soft"] if ask_on else PALETTE["success_soft"],
            fg=PALETTE["warn_ink"] if ask_on else PALETTE["success"],
        )

    def _toggle_confirmations(self) -> None:
        cur = bool(load_settings().get("confirmations", True))
        nxt = not cur
        save_settings({"confirmations": nxt})
        self.runner.set_confirmations(nxt)
        self._sync_ask_button(nxt)

    def _allow_and_auto(self) -> None:
        save_settings({"confirmations": False})
        self.runner.set_confirmations(False)
        self._sync_ask_button(False)
        self._resolve_confirm(True)

    def _on_stop_click(self) -> None:
        if self._listening_stop is not None:
            self._listening_stop.set()
        self.runner.stop()
        if self._state == "confirming":
            self._resolve_confirm(False)

    def _toggle_task_pause(self) -> None:
        snap = self.runner.snapshot()
        if snap.get("task_state") == "paused":
            self.runner.resume_task()
        else:
            self.runner.pause_task()

    def _draw_waveform(self, color: str) -> None:
        if not hasattr(self, "wave_canvas"):
            return
        self.wave_canvas.delete("all")
        n = len(self._levels)
        cw = max(32, int(self.wave_canvas.cget("width")))
        ch = max(10, int(self.wave_canvas.cget("height")))
        step = (cw - 4) / max(1, n - 1)
        bw = max(2.0, self._dpi_scale * 1.4)
        for i in range(n):
            lvl = self._levels[i]
            bh = max(2.0, (ch - 4) * (0.15 + 0.85 * lvl))
            y0 = (ch - bh) / 2.0
            xc = 2.0 + i * step
            self.wave_canvas.create_line(xc, y0, xc, y0 + bh, fill=color, width=bw, capstyle="round")

    def _update_waveform(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        self._levels = self._levels[1:] + [clamped]
        vis = STATE_VISUALS.get(self._state, STATE_VISUALS["ambient"])
        bar_color = PALETTE["muted"] if self._state == "paused" else vis.ring
        self._draw_waveform(bar_color)
        if self._animator is not None:
            self._animator.set_level(clamped)
            if self._anim_job is None and self._animator.needs_continuous_tick():
                self._schedule_anim()

    def _show_partial(self, text: str) -> None:
        clean = text.strip()
        self._partial_text = clean
        if not hasattr(self, "transcript_lbl"):
            return
        if not clean:
            self.transcript_lbl.pack_forget()
            self._sync_geometry()
            return
        self._expand(pin=False)
        self.transcript_lbl.config(text=f"“{clean[:140]}”")
        self.transcript_lbl.pack(fill="x", pady=(6, 0), before=self.input_row)
        self._sync_geometry()

    def _sync_speak_button(self, spk_on: bool) -> None:
        self.spk_var.set("VOICE:ON" if spk_on else "VOICE:OFF")
        self.spk_btn.config(
            bg=PALETTE["success_soft"] if spk_on else PALETTE["pill"],
            fg=PALETTE["success"] if spk_on else PALETTE["ink_2"],
        )

    def _sync_companion_button(self, comp_live: bool) -> None:
        if hasattr(self, "comp_var"):
            self.comp_var.set("COMP:LIVE" if comp_live else "COMP:STD")
            self.comp_btn.config(
                bg=PALETTE["accent_soft"] if comp_live else PALETTE["pill"],
                fg=PALETTE["accent_ink"] if comp_live else PALETTE["ink_2"],
            )

    def _toggle_companion_mode(self) -> None:
        cur = str(load_settings().get("companion_mode", "standard")).lower()
        nxt = "standard" if cur == "live" else "live"
        save_settings({"companion_mode": nxt})
        self._sync_companion_button(nxt == "live")
        self.runner.reload_voice_settings(start_active=False)

    def _toggle_speak(self) -> None:
        cur = bool(load_settings().get("speak_replies", False))
        nxt = not cur
        self.runner.set_speak_replies(nxt)
        self._sync_speak_button(nxt)

    def _toggle_pause(self) -> None:
        self.runner.toggle_voice_pause()

    def _toggle_voice(self) -> None:
        if self.runner.voice_mode == "continuous":
            if self.runner.speaker.is_speaking:
                self.runner.speaker.stop()
                return
            self.runner.toggle_voice_active()
            return

        if self._listening_stop is not None:
            self._listening_stop.set()
            return
        if self.runner.busy:
            self.runner.stop()
            return
        stop_ev = threading.Event()
        self._listening_stop = stop_ev
        self._apply_state("listening", "Listening... click orb again to send")

        def worker():
            try:
                pcm, rate = record_mic_until(stop_ev)
            except Exception as exc:
                self._listening_stop = None
                self._queue_state("error", f"Mic error: {exc}")
                return
            self._listening_stop = None
            self.runner.run_audio(pcm, rate)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_state(self, state: str, detail: str) -> None:
        self._state = state
        vis = STATE_VISUALS.get(state, STATE_VISUALS["idle"])
        text = detail or vis.default_detail
        self._detail = text

        if self._animator is not None:
            self._animator.set_state(state)
            self._schedule_anim()

        self._draw_status_dot(vis.ring)
        self._draw_waveform(PALETTE["muted"] if state == "paused" else vis.ring)
        if hasattr(self, "state_chip"):
            self.state_chip.config(text=vis.label, bg=vis.tint, fg=vis.ring)
        if hasattr(self, "status_lbl"):
            self.status_lbl.config(text=text)
        if hasattr(self, "hover_lbl"):
            hover_txt = text if len(text) <= 44 else text[:41].rstrip() + "..."
            self.hover_lbl.config(text=hover_txt)
            dot_sz = max(8, self._s(6))
            self.hover_dot.delete("all")
            self.hover_dot.create_oval(1, 1, dot_sz - 1, dot_sz - 1, fill=vis.ring, outline="")
        if hasattr(self, "pause_btn"):
            self.pause_btn.config(text="Resume" if state == "paused" else "Pause Mic")

        snap = self.runner.snapshot()
        task_active = state in _TASK_STATES or (snap.get("busy") and snap.get("task_state") == "paused")
        if hasattr(self, "task_row"):
            if task_active:
                paused = snap.get("task_state") == "paused"
                t_txt = text if len(text) <= 56 else text[:53].rstrip() + "..."
                self.task_lbl.config(text=f"{'Paused: ' if paused else ''}{t_txt}")
                self.task_pause_btn.config(text="Resume" if paused else "Pause")
                self.task_row.pack(fill="x", pady=(6, 0), before=self.input_row)
            else:
                self.task_row.pack_forget()

        if state != "confirming" and hasattr(self, "confirm_row"):
            self.confirm_row.pack_forget()

        # Contextual expand/collapse management
        if state in {"wake_detected", "listening", "speech_detected", "transcribing", "understanding", "reading", "thinking", "acting", "executing", "speaking", "confirming", "error"}:
            self._expand(pin=False)
        elif state in _AUTO_COLLAPSE_STATES and self._expanded:
            self._schedule_auto_collapse(4200 if state == "done" else 2200)

        self._sync_geometry()

    def _show_answer(self, text: str) -> None:
        self._expand(pin=False)
        self.answer_lbl.config(text=text[:280])
        self.answer_lbl.pack(fill="x", pady=(6, 0), before=self.input_row)
        self._sync_geometry()

    def _show_confirm(self, prompt: str) -> None:
        self._expand(pin=False)
        self._cancel_auto_collapse()
        low = prompt.lower()
        high_impact = any(w in low for w in _HIGH_IMPACT_WORDS)
        self.confirm_heading.config(
            text="High-impact action — confirm before continuing" if high_impact else "Permission required",
            fg=PALETTE["danger"] if high_impact else PALETTE["warn_ink"],
        )
        self.confirm_row.config(highlightbackground=PALETTE["danger"] if high_impact else PALETTE["warn"])
        self.confirm_text.config(text=prompt)
        self.confirm_row.pack(fill="x", pady=(6, 0), before=self.input_row)
        self._sync_geometry()

    def _resolve_confirm(self, allowed: bool) -> None:
        self._confirm_result = allowed
        self.confirm_row.pack_forget()
        self._sync_geometry()
        self._confirm_event.set()
