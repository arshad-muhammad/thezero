"""Frameless always-on-top floating orb overlay for Windows."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Callable

from PIL import Image, ImageTk

from .engine import DesktopRunner, record_mic_until
from .secrets import load_settings, save_settings

WDA_EXCLUDEFROMCAPTURE = 0x11
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

STATE_STYLE = {
    "ambient": ("#38BDF8", "#0284C7", "Ambient · say 'TheZero'"),
    "idle": ("#38BDF8", "#007BFF", "Ready · click icon or hotkey"),
    "wake_detected": ("#22D3EE", "#0891B2", "Heard 'TheZero'..."),
    "listening": ("#FF6B81", "#E3365A", "Listening · speak naturally"),
    "speech_detected": ("#FB7185", "#E11D48", "Hearing speech..."),
    "transcribing": ("#60A5FA", "#2563EB", "Transcribing..."),
    "understanding": ("#818CF8", "#4F46E5", "Understanding..."),
    "reading": ("#60A5FA", "#2563EB", "Reading screen..."),
    "thinking": ("#38BDF8", "#0062FF", "Thinking..."),
    "acting": ("#0EA5E9", "#0369A1", "Acting..."),
    "executing": ("#0EA5E9", "#0369A1", "Executing..."),
    "speaking": ("#34D399", "#059669", "Speaking · talk to interrupt"),
    "paused": ("#94A3B8", "#475569", "Paused · click orb to resume"),
    "recovering": ("#F59E0B", "#D97706", "Recovering connection..."),
    "confirming": ("#FFBB2E", "#D48A00", "Needs confirmation"),
    "done": ("#38C98B", "#1FA971", "Done"),
    "stopped": ("#F59E0B", "#B45309", "Stopped"),
    "error": ("#FF5577", "#C72742", "Error"),
}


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
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


class FloatingOverlay:
    """Always-on-top floating TheZero droplet orb with expandable task & confirm pill."""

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
        self._detail = STATE_STYLE[init_state][2]
        self._confirm_event = threading.Event()
        self._confirm_result = False
        self._drag_origin: tuple[int, int] | None = None
        self._dragged = False
        self._expanded = False
        self._levels: list[float] = [0.0] * 10
        self._last_level_draw = 0.0
        self._partial_text = ""
        self._orb_logo: ImageTk.PhotoImage | None = None
        self._mini_logo: ImageTk.PhotoImage | None = None
        self._app_icon: ImageTk.PhotoImage | None = None

    def _queue_state(self, state: str, detail: str) -> None:
        if self.root is None:
            return
        try:
            self.root.after(0, lambda: self._apply_state(state, detail))
        except Exception:
            pass

    def _queue_answer(self, text: str) -> None:
        if self.root is None:
            return
        try:
            self.root.after(0, lambda: self._show_answer(text))
        except Exception:
            pass

    def _queue_level(self, level: float) -> None:
        if self.root is None:
            return
        now = time.monotonic()
        if now - self._last_level_draw < 0.055 and level > 0.02:
            return
        self._last_level_draw = now
        try:
            self.root.after(0, lambda v=level: self._update_waveform(v))
        except Exception:
            pass

    def _queue_partial(self, text: str) -> None:
        if self.root is None:
            return
        try:
            self.root.after(0, lambda t=text: self._show_partial(t))
        except Exception:
            pass

    def _ask_confirm_blocking(self, prompt: str) -> bool:
        self._confirm_result = False
        self._confirm_event.clear()
        if self.root is not None:
            self.root.after(0, lambda: self._show_confirm(prompt))
        self._confirm_event.wait(timeout=45.0)
        return self._confirm_result

    def start(self) -> None:
        self._build()
        assert self.root is not None
        self.root.mainloop()

    def reload_voice_settings(self) -> None:
        if self.root is not None and hasattr(self, "spk_var"):
            spk_on = bool(load_settings().get("speak_replies", False))
            self.root.after(0, lambda: self._sync_speak_button(spk_on))
        self.runner.reload_voice_settings()

    def _on_root_destroy(self, event) -> None:
        if event.widget is self.root:
            self.runner.stop_voice_session()
            self.runner.stop()
            if self._listening_stop is not None:
                self._listening_stop.set()

    def close(self) -> None:
        self.runner.stop_voice_session()
        self.runner.stop()
        if self._listening_stop is not None:
            self._listening_stop.set()
        if self.root is not None:
            self.root.after(0, self.root.destroy)

    def _build(self) -> None:
        root = tk.Tk()
        self.root = root
        root.title("TheZero Overlay")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        bg_key = "#010101"
        root.configure(bg=bg_key)
        if sys.platform == "win32":
            root.attributes("-transparentcolor", bg_key)

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w, h = 400, 390
        x = max(16, sw - w - 24)
        y = max(16, sh - h - 64)
        root.geometry(f"{w}x{h}+{x}+{y}")
        root.bind("<Destroy>", self._on_root_destroy)

        root.update_idletasks()
        _exclude_from_capture(root.winfo_id())
        self._app_icon = _load_asset_image("logo-bg.png", (64, 64))
        self._mini_logo = _load_asset_image("logo-transparent.png", (18, 18))
        self._orb_logo = _load_asset_image("logo-transparent.png", (44, 44))
        if self._app_icon is not None:
            root.iconphoto(True, self._app_icon)

        self.frame = tk.Frame(root, bg=bg_key)
        self.frame.pack(fill="both", expand=True)

        # Bubble / confirm / input card (sits above/left of the orb)
        self.card = tk.Frame(
            self.frame,
            bg="#FFFFFF",
            highlightbackground="#DCEBFF",
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        self.card.place(x=0, y=0, width=308)

        header = tk.Frame(self.card, bg="#FFFFFF")
        header.pack(fill="x")
        if self._mini_logo is not None:
            tk.Label(header, image=self._mini_logo, bg="#FFFFFF").pack(side="left", padx=(0, 5))
        self.brand_lbl = tk.Label(
            header, text="thezero", bg="#FFFFFF", fg="#0B1221", font=("Segoe UI", 10, "bold")
        )
        self.brand_lbl.pack(side="left")

        settings = load_settings()
        self.mode_var = tk.StringVar(value=str(settings.get("mode", "live")).upper())
        self.mode_btn = tk.Button(
            header,
            textvariable=self.mode_var,
            command=self._toggle_mode,
            bg="#EFF6FF",
            fg="#0062FF",
            relief="flat",
            bd=0,
            padx=7,
            pady=1,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        )
        self.mode_btn.pack(side="left", padx=(8, 0))

        ask_on = bool(settings.get("confirmations", False))
        self.ask_var = tk.StringVar(value="ASK:ON" if ask_on else "ASK:OFF")
        self.ask_btn = tk.Button(
            header,
            textvariable=self.ask_var,
            command=self._toggle_confirmations,
            bg="#FEF3C7" if ask_on else "#DCFCE7",
            fg="#92400E" if ask_on else "#166534",
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        )
        self.ask_btn.pack(side="left", padx=(4, 0))

        tk.Button(
            header,
            text="Setup",
            command=self.on_open_dashboard,
            bg="#F1F5F9",
            fg="#334155",
            relief="flat",
            bd=0,
            padx=7,
            pady=1,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="right")

        tk.Button(
            header,
            text="Stop",
            command=self._on_stop_click,
            bg="#FEE2E2",
            fg="#B91C1C",
            relief="flat",
            bd=0,
            padx=7,
            pady=1,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="right", padx=(0, 4))

        # Live voice bar: subtle waveform + Speak & Mute controls
        voice_row = tk.Frame(self.card, bg="#FFFFFF")
        voice_row.pack(fill="x", pady=(6, 2))
        self.wave_canvas = tk.Canvas(
            voice_row, width=90, height=18, bg="#FFFFFF", highlightthickness=0
        )
        self.wave_canvas.pack(side="left")

        spk_on = bool(settings.get("speak_replies", False))
        self.spk_var = tk.StringVar(value="VOICE:ON" if spk_on else "VOICE:OFF")
        self.spk_btn = tk.Button(
            voice_row,
            textvariable=self.spk_var,
            command=self._toggle_speak,
            bg="#DCFCE7" if spk_on else "#F1F5F9",
            fg="#166534" if spk_on else "#475569",
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=("Segoe UI", 7, "bold"),
            cursor="hand2",
        )
        self.spk_btn.pack(side="right", padx=(4, 0))

        self.pause_btn = tk.Button(
            voice_row,
            text="Pause Mic",
            command=self._toggle_pause,
            bg="#F1F5F9",
            fg="#334155",
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=("Segoe UI", 7, "bold"),
            cursor="hand2",
        )
        self.pause_btn.pack(side="right")

        self.status_lbl = tk.Label(
            self.card,
            text=self._detail,
            bg="#FFFFFF",
            fg="#475569",
            font=("Segoe UI", 9),
            wraplength=280,
            justify="left",
            anchor="w",
        )
        self.status_lbl.pack(fill="x", pady=(2, 4))

        self.transcript_lbl = tk.Label(
            self.card,
            text="",
            bg="#EFF6FF",
            fg="#1E3A8A",
            font=("Segoe UI", 9, "italic"),
            wraplength=272,
            justify="left",
            anchor="w",
            padx=8,
            pady=4,
        )

        self.answer_lbl = tk.Label(
            self.card,
            text="",
            bg="#F8FAFC",
            fg="#0F172A",
            font=("Segoe UI", 9),
            wraplength=272,
            justify="left",
            anchor="w",
            padx=8,
            pady=6,
        )

        # Confirmation row (hidden unless confirming)
        self.confirm_row = tk.Frame(self.card, bg="#FFFBEB", padx=8, pady=6)
        self.confirm_text = tk.Label(
            self.confirm_row,
            text="",
            bg="#FFFBEB",
            fg="#92400E",
            font=("Segoe UI", 9, "bold"),
            wraplength=260,
            justify="left",
        )
        self.confirm_text.pack(fill="x")
        c_btns = tk.Frame(self.confirm_row, bg="#FFFBEB")
        c_btns.pack(fill="x", pady=(5, 0))
        tk.Button(
            c_btns,
            text="Allow",
            command=lambda: self._resolve_confirm(True),
            bg="#0B1221",
            fg="#FFFFFF",
            relief="flat",
            padx=10,
            pady=2,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            c_btns,
            text="Allow & Auto",
            command=self._allow_and_auto,
            bg="#007BFF",
            fg="#FFFFFF",
            relief="flat",
            padx=8,
            pady=2,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))
        tk.Button(
            c_btns,
            text="Cancel",
            command=lambda: self._resolve_confirm(False),
            bg="#E2E8F0",
            fg="#0F172A",
            relief="flat",
            padx=10,
            pady=2,
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))

        # Quick text task row
        self.input_row = tk.Frame(self.card, bg="#FFFFFF")
        self.input_row.pack(fill="x", pady=(4, 0))
        self.entry = tk.Entry(
            self.input_row,
            bg="#F8FAFC",
            fg="#0F172A",
            relief="flat",
            highlightbackground="#CBD5E1",
            highlightthickness=1,
            font=("Segoe UI", 9),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 6))
        self.entry.insert(0, "Ask thezero...")
        self.entry.bind("<FocusIn>", self._clear_placeholder)
        self.entry.bind("<Return>", lambda _e: self._submit_entry())

        tk.Button(
            self.input_row,
            text="Run",
            command=self._submit_entry,
            bg="#007BFF",
            fg="#FFFFFF",
            relief="flat",
            padx=10,
            pady=3,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="right")

        # Floating Orb button (bottom-right of overlay canvas)
        self.canvas = tk.Canvas(self.frame, width=72, height=72, bg=bg_key, highlightthickness=0, cursor="hand2")
        self.canvas.place(x=322, y=304)
        c1, c2, _ = STATE_STYLE.get(self._state, STATE_STYLE["idle"])
        self._draw_orb(c1, c2)
        self._draw_waveform("#38BDF8")

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<ButtonRelease-3>", lambda _e: self._toggle_pause())
        if self._auto_start_voice:
            root.after(150, self.runner.start_voice_session)

    def _draw_orb(self, c1: str, c2: str) -> None:
        self.canvas.delete("all")
        self.canvas.create_oval(3, 3, 69, 69, fill="#FFFFFF", outline=c2, width=4)
        self.canvas.create_oval(7, 7, 65, 65, fill="#F4F8FF", outline=c1, width=1.5)
        if self._orb_logo is not None:
            self.canvas.create_image(36, 36, image=self._orb_logo)
        else:
            self.canvas.create_oval(29, 24, 43, 42, fill=c2, outline="")
            self.canvas.create_line(36, 42, 36, 50, fill=c2, width=2.5)
            self.canvas.create_line(29, 50, 43, 50, fill=c2, width=2.5)

    def _clear_placeholder(self, _e=None) -> None:
        if self.entry.get() in {"Ask thezero...", "Ask TheZero..."}:
            self.entry.delete(0, tk.END)

    def _submit_entry(self) -> None:
        text = self.entry.get().strip()
        if not text or text in {"Ask thezero...", "Ask TheZero..."}:
            return
        self.entry.delete(0, tk.END)
        # Release focus from the overlay entry so subsequent typing does not land in it.
        if self.root is not None:
            self.frame.focus_set()
        self.runner.run_text(text)

    def _toggle_mode(self) -> None:
        cur = str(load_settings().get("mode", "live")).lower()
        nxt = "dry-run" if cur == "live" else "live"
        save_settings({"mode": nxt})
        self.mode_var.set(nxt.upper())

    def _toggle_confirmations(self) -> None:
        cur = bool(load_settings().get("confirmations", True))
        nxt = not cur
        save_settings({"confirmations": nxt})
        self.runner.set_confirmations(nxt)
        self.ask_var.set("ASK:ON" if nxt else "ASK:OFF")
        self.ask_btn.config(
            bg="#FEF3C7" if nxt else "#DCFCE7",
            fg="#92400E" if nxt else "#166534",
        )

    def _allow_and_auto(self) -> None:
        save_settings({"confirmations": False})
        self.runner.set_confirmations(False)
        self.ask_var.set("ASK:OFF")
        self.ask_btn.config(bg="#DCFCE7", fg="#166534")
        self._resolve_confirm(True)

    def _on_stop_click(self) -> None:
        if self._listening_stop is not None:
            self._listening_stop.set()
        self.runner.stop()
        if self._state == "confirming":
            self._resolve_confirm(False)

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
        nx = self.root.winfo_x() + dx
        ny = self.root.winfo_y() + dy
        self.root.geometry(f"+{nx}+{ny}")

    def _on_release(self, _event) -> None:
        if self._dragged:
            return
        self._toggle_voice()

    def _draw_waveform(self, color: str) -> None:
        if not hasattr(self, "wave_canvas"):
            return
        self.wave_canvas.delete("all")
        n = len(self._levels)
        gap = 8
        for i in range(n):
            lvl = self._levels[i]
            bh = max(3, int(3 + lvl * 13))
            y0 = (18 - bh) // 2
            x0 = 2 + i * gap
            self.wave_canvas.create_rectangle(
                x0, y0, x0 + 4, y0 + bh, fill=color, outline=""
            )

    def _update_waveform(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        self._levels = self._levels[1:] + [clamped]
        _, c2, _ = STATE_STYLE.get(self._state, STATE_STYLE["ambient"])
        bar_color = "#94A3B8" if self._state == "paused" else c2
        self._draw_waveform(bar_color)

    def _show_partial(self, text: str) -> None:
        clean = text.strip()
        self._partial_text = clean
        if not hasattr(self, "transcript_lbl"):
            return
        if not clean:
            self.transcript_lbl.pack_forget()
            return
        self.transcript_lbl.config(text=f"“{clean[:140]}”")
        self.transcript_lbl.pack(fill="x", pady=(2, 3), before=self.input_row)

    def _sync_speak_button(self, spk_on: bool) -> None:
        self.spk_var.set("VOICE:ON" if spk_on else "VOICE:OFF")
        self.spk_btn.config(
            bg="#DCFCE7" if spk_on else "#F1F5F9",
            fg="#166534" if spk_on else "#475569",
        )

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
        self._detail = detail
        c1, c2, fallback = STATE_STYLE.get(state, STATE_STYLE["idle"])
        self._draw_orb(c1, c2)
        self._draw_waveform("#94A3B8" if state == "paused" else c2)
        self.status_lbl.config(text=detail or fallback)
        if hasattr(self, "pause_btn"):
            self.pause_btn.config(text="Resume" if state == "paused" else "Pause Mic")
        if state != "confirming":
            self.confirm_row.pack_forget()

    def _show_answer(self, text: str) -> None:
        self.answer_lbl.config(text=text[:280])
        self.answer_lbl.pack(fill="x", pady=(2, 4), before=self.input_row)

    def _show_confirm(self, prompt: str) -> None:
        self.confirm_text.config(text=f"Confirm: {prompt}")
        self.confirm_row.pack(fill="x", pady=(4, 4), before=self.input_row)

    def _resolve_confirm(self, allowed: bool) -> None:
        self._confirm_result = allowed
        self.confirm_row.pack_forget()
        self._confirm_event.set()
