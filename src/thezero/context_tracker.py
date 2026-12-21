"""Rolling action history for natural follow-up commands.

Tracks the last few actions so phrases like:
- "put that on the left" / "move it to the top right"
- "search that on youtube instead"
- "open it again"
- "close what you just opened"
resolve unambiguously without an LLM call.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class ActionEvent:
    kind: str  # browser | new_tab | web | search | app | file | move | tab | calc | remind | memory
    target: str = ""  # site/app/file name or window title hint
    query: str = ""  # search query if any
    url: str = ""
    hwnd: int = 0
    region: str = ""
    command: str = ""  # original command string for "open it again"
    at: float = field(default_factory=time.monotonic)


@dataclass
class UndoEntry:
    kind: str  # move_window | close_tab | clipboard_set
    label: str = ""
    hwnd: int = 0
    rect: tuple[int, int, int, int] | None = None
    previous_text: str = ""
    at: float = field(default_factory=time.monotonic)


class ActionHistory:
    def __init__(self, maxlen: int = 12, undo_maxlen: int = 10) -> None:
        self._events: deque[ActionEvent] = deque(maxlen=maxlen)
        self._undo: deque[UndoEntry] = deque(maxlen=undo_maxlen)

    def push_undo(
        self,
        kind: str,
        *,
        label: str = "",
        hwnd: int = 0,
        rect: tuple[int, int, int, int] | None = None,
        previous_text: str = "",
    ) -> UndoEntry:
        entry = UndoEntry(
            kind=kind,
            label=label.strip(),
            hwnd=int(hwnd or 0),
            rect=tuple(int(v) for v in rect) if rect is not None else None,
            previous_text=previous_text,
        )
        self._undo.append(entry)
        return entry

    def pop_undo(self) -> UndoEntry | None:
        if not self._undo:
            return None
        return self._undo.pop()

    def peek_undo(self) -> UndoEntry | None:
        if not self._undo:
            return None
        return self._undo[-1]

    def record(
        self,
        kind: str,
        *,
        target: str = "",
        query: str = "",
        url: str = "",
        hwnd: int = 0,
        region: str = "",
        command: str = "",
    ) -> ActionEvent:
        ev = ActionEvent(
            kind=kind,
            target=target.strip(),
            query=query.strip(),
            url=url.strip(),
            hwnd=int(hwnd or 0),
            region=region.strip(),
            command=command.strip(),
        )
        self._events.append(ev)
        return ev

    @property
    def events(self) -> list[ActionEvent]:
        return list(self._events)

    def latest(self, *kinds: str, max_age_s: float = 300.0) -> ActionEvent | None:
        now = time.monotonic()
        wanted = set(kinds)
        for ev in reversed(self._events):
            if now - ev.at > max_age_s:
                continue
            if not wanted or ev.kind in wanted:
                return ev
        return None

    def last_window_target(self, *, max_age_s: float = 300.0) -> ActionEvent | None:
        return self.latest("web", "search", "browser", "app", "file", "tab", max_age_s=max_age_s)

    def last_search_query(self, *, max_age_s: float = 300.0) -> str:
        ev = self.latest("search", max_age_s=max_age_s)
        return ev.query if ev else ""

    def last_open_command(self, *, max_age_s: float = 300.0) -> str:
        ev = self.latest("browser", "web", "app", "file", "search", max_age_s=max_age_s)
        return ev.command if ev else ""
