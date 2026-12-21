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
    last_run_at REAL,
    description TEXT DEFAULT '',
    trigger_phrase TEXT DEFAULT '',
    required_apps_json TEXT DEFAULT '[]',
    params_json TEXT DEFAULT '[]',
    paused INTEGER DEFAULT 0,
    permissions_json TEXT DEFAULT '[]',
    verify_hint TEXT DEFAULT ''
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
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(routines)").fetchall()}
            for col, decl in (
                ("description", "TEXT DEFAULT ''"),
                ("trigger_phrase", "TEXT DEFAULT ''"),
                ("required_apps_json", "TEXT DEFAULT '[]'"),
                ("params_json", "TEXT DEFAULT '[]'"),
                ("paused", "INTEGER DEFAULT 0"),
                ("permissions_json", "TEXT DEFAULT '[]'"),
                ("verify_hint", "TEXT DEFAULT ''"),
            ):
                if col not in cols:
                    conn.execute(f"ALTER TABLE routines ADD COLUMN {col} {decl}")

    def save(
        self,
        name: str,
        steps: list[str],
        *,
        description: str = "",
        trigger_phrase: str = "",
        required_apps: list[str] | None = None,
        params: list[str] | None = None,
        permissions: list[str] | None = None,
        verify_hint: str = "",
    ) -> dict[str, Any]:
        clean_name = " ".join((name or "").strip().lower().split())
        clean_steps = [str(s).strip() for s in steps if str(s).strip()][:12]
        if not clean_name or not clean_steps:
            return {"status": "empty"}
        now = time.time()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT id FROM routines WHERE name = ?", (clean_name,)).fetchone()
            rid = str(existing["id"]) if existing else f"rt_{uuid.uuid4().hex[:10]}"
            conn.execute(
                "INSERT INTO routines (id, name, steps_json, hits, created_at, description, trigger_phrase, required_apps_json, params_json, permissions_json, verify_hint) "
                "VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET steps_json = excluded.steps_json, description = excluded.description, "
                "trigger_phrase = excluded.trigger_phrase, required_apps_json = excluded.required_apps_json, "
                "params_json = excluded.params_json, permissions_json = excluded.permissions_json, verify_hint = excluded.verify_hint",
                (
                    rid,
                    clean_name,
                    json.dumps(clean_steps),
                    now,
                    description.strip(),
                    trigger_phrase.strip(),
                    json.dumps(list(required_apps or [])),
                    json.dumps(list(params or [])),
                    json.dumps(list(permissions or [])),
                    verify_hint.strip(),
                ),
            )
        return {"status": "saved", "id": rid, "name": clean_name, "steps": clean_steps, "params": list(params or [])}

    def get(self, name_or_id: str) -> dict[str, Any] | None:
        key = " ".join((name_or_id or "").strip().lower().split())
        if not key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, name, steps_json, hits, created_at, last_run_at, description, trigger_phrase, "
                "required_apps_json, params_json, paused, permissions_json, verify_hint "
                "FROM routines WHERE name = ? OR id = ?",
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
            "description": str(row["description"] or ""),
            "trigger_phrase": str(row["trigger_phrase"] or ""),
            "required_apps": json.loads(row["required_apps_json"] or "[]"),
            "params": json.loads(row["params_json"] or "[]"),
            "paused": bool(row["paused"]),
            "permissions": json.loads(row["permissions_json"] or "[]"),
            "verify_hint": str(row["verify_hint"] or ""),
        }

    def rename(self, old_name_or_id: str, new_name: str) -> bool:
        old_key = " ".join((old_name_or_id or "").strip().lower().split())
        clean_new = " ".join((new_name or "").strip().lower().split())
        if not old_key or not clean_new:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE routines SET name = ? WHERE name = ? OR id = ?", (clean_new, old_key, old_key))
            return cur.rowcount > 0

    def set_paused(self, name_or_id: str, paused: bool) -> bool:
        key = " ".join((name_or_id or "").strip().lower().split())
        if not key:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE routines SET paused = ? WHERE name = ? OR id = ?", (1 if paused else 0, key, key))
            return cur.rowcount > 0

    def edit(
        self,
        name_or_id: str,
        *,
        steps: list[str] | None = None,
        description: str | None = None,
        trigger_phrase: str | None = None,
    ) -> dict[str, Any] | None:
        cur = self.get(name_or_id)
        if cur is None:
            return None
        new_steps = [str(s).strip() for s in steps if str(s).strip()][:12] if steps is not None else cur["steps"]
        new_desc = description.strip() if description is not None else cur["description"]
        new_trig = trigger_phrase.strip() if trigger_phrase is not None else cur["trigger_phrase"]
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE routines SET steps_json = ?, description = ?, trigger_phrase = ? WHERE id = ?",
                (json.dumps(new_steps), new_desc, new_trig, cur["id"]),
            )
        return self.get(cur["id"])

    def resolve_steps(self, name_or_id: str, param_values: dict[str, str] | None = None) -> list[str]:
        """Render parameterized routine steps safely (returns [] if paused or missing)."""
        rt = self.get(name_or_id)
        if rt is None or rt.get("paused"):
            return []
        vals = {str(k): str(v) for k, v in (param_values or {}).items()}
        out: list[str] = []
        for step in rt["steps"]:
            rendered = step
            for k, v in vals.items():
                rendered = rendered.replace("{" + k + "}", v)
            out.append(rendered)
        return out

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
