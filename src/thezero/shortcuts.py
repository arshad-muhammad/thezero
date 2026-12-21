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
        self._conn: sqlite3.Connection | None = None
        self._cache_loaded = False
        self._cache_rows: list[dict[str, Any]] = []
        self._dirty_hits: dict[str, int] = {}
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=5.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.OperationalError:
                pass
            self._conn = conn
        return self._conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._get_conn()
            conn.execute(_SCHEMA)
            conn.commit()

    def _flush_hits_locked(self) -> None:
        if not self._dirty_hits:
            return
        conn = self._get_conn()
        for sid, inc in self._dirty_hits.items():
            conn.execute("UPDATE intent_shortcuts SET hits = hits + ? WHERE id = ?", (inc, sid))
        conn.commit()
        self._dirty_hits.clear()

    def _rows(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self._cache_loaded:
                conn = self._get_conn()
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
                self._cache_loaded = True
            return self._cache_rows

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._flush_hits_locked()
                finally:
                    self._conn.close()
                    self._conn = None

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
        with self._lock:
            conn = self._get_conn()
            existing = conn.execute("SELECT id FROM intent_shortcuts WHERE template = ?", (tpl,)).fetchone()
            if existing:
                return tpl
            conn.execute(
                "INSERT INTO intent_shortcuts (id, template, intent, slots, hits, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (f"sc_{uuid.uuid4().hex[:10]}", tpl, intent, json.dumps(payload), time.time()),
            )
            conn.commit()
            self._cache_loaded = False
        return tpl

    def match(self, text: str) -> dict[str, Any] | None:
        """Return `{"intent", "slots", "template"}` on an exact template match (<0.05 ms), else None."""
        t = (text or "").lower().strip()
        if not t:
            return None
        rows = self._rows()
        for row in rows:
            m = row["rx"].match(t)
            if not m:
                continue
            slots = dict(row["slots"])
            if "q" in m.groupdict():
                slots["query"] = (m.group("q") or "").strip()
            with self._lock:
                row["hits"] += 1
                conn = self._get_conn()
                conn.execute("UPDATE intent_shortcuts SET hits = hits + 1 WHERE id = ?", (row["id"],))
                conn.commit()
            return {"intent": row["intent"], "slots": slots, "template": row["template"]}
        return None

    def list_all(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            self._flush_hits_locked()
            conn = self._get_conn()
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
        with self._lock:
            self._dirty_hits.pop(sid, None)
            conn = self._get_conn()
            cur = conn.execute("DELETE FROM intent_shortcuts WHERE id = ?", (sid,))
            conn.commit()
            self._cache_loaded = False
            return int(cur.rowcount or 0)

    def stats(self) -> dict[str, int]:
        with self._lock:
            self._flush_hits_locked()
            conn = self._get_conn()
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(hits), 0) AS h FROM intent_shortcuts"
            ).fetchone()
            return {"templates": int(row["n"]), "hits": int(row["h"])}
