"""Lightweight click-through Windows ink/highlight overlay for live companion `draw` verbs.

Uses a borderless, always-on-top, transparent-keyed `tkinter` canvas with `WS_EX_LAYERED` +
`WS_EX_TRANSPARENT` so mouse clicks pass right through to the underlying app. Fails soft when
headless or off Windows.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Any

_CHROMA = "#010203"
_ACCENT = "#ff7a18"


class HighlightOverlay:
    """Thread-safe ephemeral draw/highlight overlay supporting box, circle, highlight, arrow, label, clear."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: list[tuple[str, dict[str, Any]]] = []
        self._thread: threading.Thread | None = None
        self._running = False
        self._clear_at = 0.0

    def _ensure_started(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return True
            self._running = True
            self._thread = threading.Thread(target=self._run, name="thezero-ink", daemon=True)
            self._thread.start()
            return True

    def draw(self, verb: str, args: dict[str, Any], *, ttl_s: float = 4.0) -> bool:
        if not self._ensure_started():
            return False
        with self._lock:
            self._queue.append((verb, dict(args)))
            self._clear_at = time.monotonic() + ttl_s
        return True

    def clear(self) -> None:
        with self._lock:
            self._queue.append(("clear", {}))
            self._clear_at = 0.0

    def close(self) -> None:
        with self._lock:
            self._running = False

    def _run(self) -> None:
        try:
            import tkinter as tk
        except Exception:
            self._running = False
            return
        try:
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.attributes("-transparentcolor", _CHROMA)
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            root.geometry(f"{sw}x{sh}+0+0")
            root.configure(bg=_CHROMA)

            canvas = tk.Canvas(root, width=sw, height=sh, bg=_CHROMA, highlightthickness=0)
            canvas.pack(fill="both", expand=True)
            root.update_idletasks()

            # Make the window click-through (WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW).
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                hwnd = int(user32.GetParent(root.winfo_id()) or root.winfo_id())
                ex = int(user32.GetWindowLongW(hwnd, -20))
                user32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x80)
            except Exception:
                pass

            def tick() -> None:
                if not self._running:
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return
                with self._lock:
                    items = list(self._queue)
                    self._queue.clear()
                    clear_at = self._clear_at
                for verb, a in items:
                    if verb == "clear":
                        canvas.delete("all")
                        continue
                    color = str(a.get("color") or _ACCENT)
                    if verb in {"box", "highlight"}:
                        x, y, w, h = int(a.get("x", 0)), int(a.get("y", 0)), int(a.get("w", 80)), int(a.get("h", 40))
                        canvas.create_rectangle(x, y, x + w, y + h, outline=color, width=3)
                    elif verb == "circle":
                        x, y, r = int(a.get("x", 0)), int(a.get("y", 0)), int(a.get("r", 28))
                        canvas.create_oval(x - r, y - r, x + r, y + r, outline=color, width=3)
                    elif verb == "arrow":
                        x1, y1 = int(a.get("x1", 0)), int(a.get("y1", 0))
                        x2, y2 = int(a.get("x2", 0)), int(a.get("y2", 0))
                        canvas.create_line(x1, y1, x2, y2, fill=color, width=3, arrow=tk.LAST)
                    elif verb in {"label", "answer", "text"}:
                        x, y = int(a.get("x", 40)), int(a.get("y", 40))
                        txt = str(a.get("text") or a.get("label") or "")[:80]
                        if txt:
                            tid = canvas.create_text(
                                x + 6, y + 3, text=txt, fill="#FFFFFF", font=("Segoe UI Semibold", 11), anchor="nw"
                            )
                            bb = canvas.bbox(tid)
                            if bb:
                                bg = canvas.create_rectangle(
                                    bb[0] - 6, bb[1] - 3, bb[2] + 6, bb[3] + 3, fill=color, outline=""
                                )
                                canvas.tag_lower(bg, tid)
                if clear_at and time.monotonic() >= clear_at:
                    canvas.delete("all")
                    with self._lock:
                        self._clear_at = 0.0
                root.after(40, tick)

            root.after(40, tick)
            root.mainloop()
        except Exception:
            pass
        finally:
            self._running = False
