"""Persistent SQLite reminders scheduler with natural-language time parsing.

Adapted from Line's `schedules.py` using stdlib `sqlite3` (zero extra dependencies):
- Parses relative durations ("in 5 minutes", "in 30 seconds", "in 2 hours") and clock times
  ("at 6:30 pm", "at 18:00").
- Claims each firing atomically (`UPDATE ... WHERE status = 'pending'`) before invoking the
  callback so restarts or concurrent ticks never fire the same reminder twice.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    fire_at REAL NOT NULL,
    status TEXT DEFAULT 'pending',
    created_at REAL NOT NULL,
    fired_at REAL
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, fire_at);
"""

_REL_RE = re.compile(
    r"\bin\s+(\d+|a|an|one|two|three|four|five|ten|fifteen|twenty|thirty|forty|fifty|sixty)\s+"
    r"(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b",
    re.I,
)
_AT_RE = re.compile(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)

_WORD_NUMS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
}


def parse_reminder(text: str, *, now: float | None = None) -> tuple[str, float] | None:
    """Parse `'remind me in 5 minutes to check email'` -> `(task_text, fire_at_epoch)`."""
    raw = (text or "").strip()
    if not raw:
        return None
    cur = time.time() if now is None else now
    body = re.sub(r"^(?:please\s+)?remind\s+me\s+", "", raw, flags=re.I).strip()
    body = body.rstrip(".!").strip()

    m = _REL_RE.search(body)
    if m:
        num_s = m.group(1).lower()
        n = int(num_s) if num_s.isdigit() else _WORD_NUMS.get(num_s, 0)
        unit = m.group(2).lower()
        mult = 1.0 if unit.startswith("sec") else 60.0 if unit.startswith("min") else 3600.0
        if n <= 0:
            return None
        fire_at = cur + n * mult
        msg = (body[: m.start()] + " " + body[m.end() :]).strip()
        msg = re.sub(r"^(?:to|about|that)\s+", "", msg, flags=re.I).strip(" ,:-")
        return (msg or "Reminder", fire_at)

    m = _AT_RE.search(body)
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        mer = (m.group(3) or "").lower()
        if mer == "pm" and hour < 12:
            hour += 12
        elif mer == "am" and hour == 12:
            hour = 0
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        now_dt = dt.datetime.fromtimestamp(cur)
        target_dt = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target_dt.timestamp() <= cur:
            target_dt += dt.timedelta(days=1)
        msg = (body[: m.start()] + " " + body[m.end() :]).strip()
        msg = re.sub(r"^(?:to|about|that)\s+", "", msg, flags=re.I).strip(" ,:-")
        return (msg or "Reminder", target_dt.timestamp())

    return None


def format_fire_time(ts: float, *, now: float | None = None) -> str:
    cur = time.time() if now is None else now
    delta = ts - cur
    if 0 < delta < 90:
        return f"in {max(1, round(delta))}s"
    if 0 < delta < 3600:
        return f"in {round(delta / 60)} min"
    return dt.datetime.fromtimestamp(ts).strftime("%I:%M %p").lstrip("0")


class ReminderStore:
    def __init__(
        self,
        path: Path,
        *,
        on_fire: Callable[[str, str], None] | None = None,
        poll_s: float = 2.0,
    ) -> None:
        self.path = path
        self.on_fire = on_fire
        self.poll_s = poll_s
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(_SCHEMA)

    def start(self) -> ReminderStore:
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="thezero-reminders", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=1.5)

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_s):
            try:
                self.fire_due()
            except Exception:
                pass

    def add(self, text: str, fire_at: float) -> dict[str, Any]:
        rid = f"rem_{uuid.uuid4().hex[:8]}"
        now = time.time()
        clean = (text or "").strip() or "Reminder"
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO reminders (id, text, fire_at, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
                (rid, clean, float(fire_at), now),
            )
        return {"id": rid, "text": clean, "fire_at": float(fire_at), "status": "pending"}

    def list_pending(self, *, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, text, fire_at, status, created_at FROM reminders "
                "WHERE status = 'pending' ORDER BY fire_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def cancel(self, id_or_text: str) -> int:
        q = (id_or_text or "").strip()
        if not q:
            return 0
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE reminders SET status = 'cancelled' WHERE status = 'pending' "
                "AND (id = ? OR lower(text) LIKE ?)",
                (q, f"%{q.lower()}%"),
            )
            return int(cur.rowcount or 0)

    def fire_due(self, *, now: float | None = None) -> list[dict[str, Any]]:
        ts = time.time() if now is None else now
        fired: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, text, fire_at FROM reminders WHERE status = 'pending' AND fire_at <= ? ORDER BY fire_at ASC",
                (ts,),
            ).fetchall()
            for r in rows:
                rid = str(r["id"])
                cur = conn.execute(
                    "UPDATE reminders SET status = 'fired', fired_at = ? WHERE id = ? AND status = 'pending'",
                    (ts, rid),
                )
                if cur.rowcount == 1:
                    fired.append({"id": rid, "text": str(r["text"]), "fire_at": float(r["fire_at"])})
        if self.on_fire is not None:
            for item in fired:
                try:
                    self.on_fire(item["id"], item["text"])
                except Exception:
                    pass
        return fired
