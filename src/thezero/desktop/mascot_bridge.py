"""Local loopback WebSocket bridge streaming TheZero state & audio amplitude to the 3D ZERO mascot.

Uses the already-pinned `websockets` package on `ws://127.0.0.1:8771/ws/mascot` (loopback only).
Maps internal desktop companion states onto the 7 mascot states:
    idle | listening | thinking | speaking | completed | error | paused
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

DEFAULT_MASCOT_HOST = "127.0.0.1"
DEFAULT_MASCOT_PORT = 8771
_ALLOWED_WS_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_allowed_origin(origin: str | None) -> bool:
    """Allow only loopback origins (or empty/null for local desktop WebView/file preview)."""
    if not origin or origin.lower() == "null":
        return True
    low = origin.strip().lower()
    if low.startswith(("http://127.0.0.1", "https://127.0.0.1", "http://localhost", "https://localhost", "file://")):
        return True
    return False

_STATE_MAP: dict[str, str] = {
    "ambient": "idle",
    "idle": "idle",
    "ready": "idle",
    "stopped": "idle",
    "listening": "listening",
    "wake_detected": "listening",
    "speech_detected": "listening",
    "understanding": "thinking",
    "transcribing": "thinking",
    "thinking": "thinking",
    "planning": "thinking",
    "acting": "thinking",
    "executing": "thinking",
    "confirming": "thinking",
    "recovering": "thinking",
    "speaking": "speaking",
    "done": "completed",
    "completed": "completed",
    "error": "error",
    "paused": "paused",
}


def map_mascot_state(raw_state: str) -> str:
    """Map an internal TheZero overlay state to one of the 7 canonical ZERO mascot states."""
    return _STATE_MAP.get((raw_state or "idle").strip().lower(), "idle")


class MascotBridge:
    """Background loopback WebSocket server broadcasting ZERO mascot state and audio levels."""

    def __init__(self, host: str = DEFAULT_MASCOT_HOST, port: int = DEFAULT_MASCOT_PORT) -> None:
        self.host = host
        self.port = int(port)
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._clients: set[Any] = set()
        self._payload: dict[str, Any] = {
            "state": "idle",
            "raw_state": "ambient",
            "level": 0.0,
            "speaker_level": 0.0,
            "hidden": False,
        }
        self._stop_event: asyncio.Event | None = None

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}/ws/mascot"

    def current_payload(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._payload)

    def start(self) -> "MascotBridge":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._thread = threading.Thread(target=self._run, name="thezero-mascot-ws", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        loop = self._loop
        ev = self._stop_event
        if loop is not None and ev is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(ev.set)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def publish(
        self,
        *,
        state: str | None = None,
        level: float | None = None,
        speaker_level: float | None = None,
        hidden: bool | None = None,
    ) -> dict[str, Any]:
        """Update mascot payload thread-safely and schedule broadcast to connected clients."""
        with self._lock:
            if state is not None:
                self._payload["raw_state"] = str(state)
                self._payload["state"] = map_mascot_state(state)
            if level is not None:
                self._payload["level"] = round(max(0.0, min(1.0, float(level))), 3)
            if speaker_level is not None:
                self._payload["speaker_level"] = round(max(0.0, min(1.0, float(speaker_level))), 3)
            if hidden is not None:
                self._payload["hidden"] = bool(hidden)
            snapshot = dict(self._payload)
        loop = self._loop
        if loop is not None and not loop.is_closed() and self._clients:
            try:
                asyncio.run_coroutine_threadsafe(self._broadcast(json.dumps(snapshot)), loop)
            except Exception:
                pass
        return snapshot

    async def _broadcast(self, msg: str) -> None:
        dead: list[Any] = []
        for ws in list(self._clients):
            try:
                await ws.send(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def _serve(self) -> None:
        import websockets

        self._stop_event = asyncio.Event()

        bind_host = self.host if self.host in _ALLOWED_WS_HOSTS else DEFAULT_MASCOT_HOST

        async def handler(ws: Any) -> None:
            try:
                req = getattr(ws, "request", None)
                headers = getattr(req, "headers", None) if req is not None else getattr(ws, "request_headers", None)
                origin = headers.get("Origin") if headers is not None else None
                if not is_allowed_origin(origin):
                    await ws.close(code=1008, reason="non-loopback origin rejected")
                    return
            except Exception:
                pass
            self._clients.add(ws)
            try:
                await ws.send(json.dumps(self.current_payload()))
                async for _ in ws:
                    pass
            except Exception:
                pass
            finally:
                self._clients.discard(ws)

        try:
            async with websockets.serve(handler, bind_host, self.port):
                await self._stop_event.wait()
        except OSError:
            # Port already in use by another instance — fail soft cleanly.
            return

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        except Exception:
            pass
        finally:
            try:
                loop.close()
            except Exception:
                pass
            self._loop = None
