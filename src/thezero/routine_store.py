"""Phase 3 of Tier 3 local brain: SQLite-backed named multi-step offline routines.

Stores semantic command steps (e.g. `["open YouTube", "open GitHub", "open Notepad"]`)
rather than brittle screen coordinates, and replays them safely through `chainer` /
`local_brain` with zero API keys.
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
CREATE TABLE IF NOT EXISTS routines (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    steps_json TEXT NOT NULL,
    hits INTEGER DEFAULT 0,
    created_at REAL NOT NULL,
    last_run_at REAL
);
"""

_SAVE_RE = re.compile(
    r"^(?:please\s+)?(?:save|create|add)\s+(?:a\s+)?routine\s+(?:called\s+|named\s+)?(.+?)\s+(?:as|to|:)\s+(.+?)[.!]*$",
    re.I,
)
_RUN_RE = re.compile(
    r"^(?:please\s+)?run\s+(?:my\s+|the\s+)?routine\s+(.+?)[.!]*$",
    re.I,
)
_LIST_RE = re.compile(
    r"^(?:please\s+)?(?:list|show|what\s+are)\s+(?:my\s+|the\s+)?routines[?.!]*$|^my\s+routines[?.!]*$",
    re.I,
)
_DEL_RE = re.compile(
    r"^(?:please\s+)?(?:delete|remove|forget)\s+(?:my\s+|the\s+)?routine\s+(.+?)[.!]*$",
    re.I,
)


def parse_save_routine(text: str) -> tuple[str, list[str]] | None:
    m = _SAVE_RE.match((text or "").strip())
    if not m:
        return None
    name = " ".join(m.group(1).strip().split()).lower()
    raw_steps = m.group(2).strip()
    steps = [s.strip() for s in re.split(r"\s*(?:,|;|\bthen\b)\s*", raw_steps) if s.strip()]
    if not name or not steps:
        return None
    return name, steps[:12]


def parse_run_routine(text: str) -> str | None:
    m = _RUN_RE.match((text or "").strip())
    if not m:
        return None
    return " ".join(m.group(1).strip().split()).lower() or None


def is_list_routines(text: str) -> bool:
    return bool(_LIST_RE.match((text or "").strip()))


def parse_delete_routine(text: str) -> str | None:
    m = _DEL_RE.match((text or "").strip())
    if not m:
        return None
    return " ".join(m.group(1).strip().split()).lower() or None


class RoutineStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(_SCHEMA)

    def save(self, name: str, steps: list[str]) -> dict[str, Any]:
        clean_name = " ".join((name or "").strip().lower().split())
        clean_steps = [str(s).strip() for s in steps if str(s).strip()][:12]
        if not clean_name or not clean_steps:
            return {"status": "empty"}
        now = time.time()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT id FROM routines WHERE name = ?", (clean_name,)).fetchone()
            rid = str(existing["id"]) if existing else f"rt_{uuid.uuid4().hex[:10]}"
            conn.execute(
                "INSERT INTO routines (id, name, steps_json, hits, created_at) VALUES (?, ?, ?, 0, ?) "
                "ON CONFLICT(name) DO UPDATE SET steps_json = excluded.steps_json",
                (rid, clean_name, json.dumps(clean_steps), now),
            )
        return {"status": "saved", "id": rid, "name": clean_name, "steps": clean_steps}

    def get(self, name_or_id: str) -> dict[str, Any] | None:
        key = " ".join((name_or_id or "").strip().lower().split())
        if not key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, name, steps_json, hits, created_at, last_run_at FROM routines WHERE name = ? OR id = ?",
                (key, key),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "steps": json.loads(row["steps_json"] or "[]"),
            "hits": int(row["hits"] or 0),
            "created_at": float(row["created_at"] or 0.0),
            "last_run_at": row["last_run_at"],
        }

    def record_run(self, name_or_id: str) -> None:
        key = " ".join((name_or_id or "").strip().lower().split())
        if not key:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE routines SET hits = hits + 1, last_run_at = ? WHERE name = ? OR id = ?",
                (time.time(), key, key),
            )

    def list_all(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, name, steps_json, hits, created_at, last_run_at FROM routines ORDER BY hits DESC, created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "id": str(r["id"]),
                "name": str(r["name"]),
                "steps": json.loads(r["steps_json"] or "[]"),
                "hits": int(r["hits"] or 0),
                "created_at": float(r["created_at"] or 0.0),
                "last_run_at": r["last_run_at"],
            }
            for r in rows
        ]

    def delete(self, name_or_id: str) -> int:
        key = " ".join((name_or_id or "").strip().lower().split())
        if not key:
            return 0
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM routines WHERE name = ? OR id = ?", (key, key))
            return int(cur.rowcount or 0)
