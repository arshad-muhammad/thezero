"""Learned intent shortcuts: skip the model for repeated sentence shapes (<1 ms).

Adapted from Line's `shortcuts.py` using stdlib `sqlite3`:
- Stores templates like `"play {q} on youtube"` -> `{"action": "fast", "target": "youtube", ...}`.
- Only fires when the WHOLE sentence matches the template, so unusual requests are never hijacked.
- Starts empty and grows automatically with use inside `<data_dir>/shortcuts.sqlite`.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intent_shortcuts (
    id TEXT PRIMARY KEY,
    template TEXT UNIQUE,
    intent TEXT,
    slots TEXT,
    hits INTEGER DEFAULT 0,
    created_at REAL
)
"""


def _compile(template: str) -> re.Pattern[str]:
    return re.compile("^" + re.escape(template).replace(re.escape("{q}"), r"(?P<q>.+?)") + "$")


def template_of(text: str, query: str | None) -> str | None:
    t = (text or "").lower().strip()
    if not t:
        return None
    if not query:
        return t
    q = query.lower().strip()
    i = t.find(q)
    if i < 0:
        return None
    return t[:i] + "{q}" + t[i + len(q) :]


class ShortcutStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._cache_count = -1
        self._cache_rows: list[dict[str, Any]] = []
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(_SCHEMA)

    def _rows(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            count = int(conn.execute("SELECT COUNT(*) FROM intent_shortcuts").fetchone()[0])
            if count != self._cache_count:
                raw = conn.execute("SELECT id, template, intent, slots, hits FROM intent_shortcuts").fetchall()
                self._cache_rows = [
                    {
                        "id": str(r["id"]),
                        "template": str(r["template"]),
                        "intent": str(r["intent"]),
                        "slots": json.loads(r["slots"] or "{}"),
                        "hits": int(r["hits"] or 0),
                        "rx": _compile(str(r["template"])),
                    }
                    for r in raw
                ]
                self._cache_count = count
            return list(self._cache_rows)

    def learn(
        self,
        text: str,
        *,
        intent: str,
        slots: dict[str, Any] | None = None,
        query: str | None = None,
        confidence: float = 1.0,
    ) -> str | None:
        """Save a reusable template when confident. Returns template string or None."""
        if confidence < 0.85:
            return None
        tpl = template_of(text, query)
        if not tpl:
            return None
        if "{q}" in tpl and len(tpl.replace("{q}", "").strip()) < 3:
            return None
        payload = {k: v for k, v in (slots or {}).items() if k != "query"}
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT id FROM intent_shortcuts WHERE template = ?", (tpl,)).fetchone()
            if existing:
                return tpl
            conn.execute(
                "INSERT INTO intent_shortcuts (id, template, intent, slots, hits, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (f"sc_{uuid.uuid4().hex[:10]}", tpl, intent, json.dumps(payload), time.time()),
            )
            self._cache_count = -1
        return tpl

    def match(self, text: str) -> dict[str, Any] | None:
        """Return `{"intent", "slots", "template"}` on an exact template match, else None."""
        t = (text or "").lower().strip()
        if not t:
            return None
        for row in self._rows():
            m = row["rx"].match(t)
            if not m:
                continue
            slots = dict(row["slots"])
            if "q" in m.groupdict():
                slots["query"] = (m.group("q") or "").strip()
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE intent_shortcuts SET hits = hits + 1 WHERE id = ?", (row["id"],))
            return {"intent": row["intent"], "slots": slots, "template": row["template"]}
        return None

    def list_all(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, template, intent, slots, hits, created_at FROM intent_shortcuts "
                "ORDER BY hits DESC, created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {
                    "id": str(r["id"]),
                    "template": str(r["template"]),
                    "intent": str(r["intent"]),
                    "slots": json.loads(r["slots"] or "{}"),
                    "hits": int(r["hits"] or 0),
                    "created_at": float(r["created_at"] or 0.0),
                }
                for r in rows
            ]

    def delete(self, shortcut_id: str) -> int:
        sid = (shortcut_id or "").strip()
        if not sid:
            return 0
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM intent_shortcuts WHERE id = ?", (sid,))
            self._cache_count = -1
            return int(cur.rowcount or 0)

    def stats(self) -> dict[str, int]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(hits), 0) AS h FROM intent_shortcuts"
            ).fetchone()
            return {"templates": int(row["n"]), "hits": int(row["h"])}
