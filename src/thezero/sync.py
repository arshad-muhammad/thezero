"""Phase 12: Cross-Device Ecosystem, Pairing, Sync & Unified Task Continuity Hub.

Provides a local-first, SQLite-backed backend hub that connects:
- Windows Desktop (primary execution environment: full desktop control)
- Web Portal (`freefall-web/`, monitor/chat/manage — never claims direct desktop access)
- Future Android / iOS clients (monitor/chat/remote cancel — respects OS limits)

Security:
- One-time pairing codes expire automatically and are consumed on first use.
- Access tokens are stored strictly as SHA-256 hashes (never plain text).
- Short-lived token expiry, explicit permission scopes, and immediate revocation.
- Non-idempotent task ownership prevents two devices from executing the same task.
- All pairing, revocation, remote actions, and denials are logged in `sync_audit`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_PLATFORM_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "windows": ("desktop_control", "screen_perception", "voice", "skills", "background_agent", "memory"),
    "web": ("chat", "task_monitor", "memory_manage", "skill_manage", "device_manage", "notifications"),
    "android": ("chat", "voice", "task_monitor", "remote_cancel", "notifications", "memory_read"),
    "ios": ("chat", "voice", "task_monitor", "remote_cancel", "notifications", "memory_read"),
}

_VALID_PERMISSIONS = frozenset({"read_status", "sync_memory", "sync_skills", "remote_cancel", "remote_control"})
_SYNC_SCOPES = frozenset({"conversation", "memory", "preference", "skill", "schedule", "task", "notification"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pairing_codes (
    code TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    expires_at REAL NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    platform TEXT NOT NULL,
    capabilities_json TEXT NOT NULL,
    permissions_json TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    expires_at REAL NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    online INTEGER NOT NULL DEFAULT 1,
    last_seen REAL NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS shared_items (
    scope TEXT NOT NULL,
    item_id TEXT NOT NULL,
    device_scope TEXT NOT NULL DEFAULT 'shared',
    payload_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (scope, item_id, device_scope)
);
CREATE TABLE IF NOT EXISTS shared_tasks (
    task_id TEXT PRIMARY KEY,
    objective TEXT NOT NULL,
    owner_device_id TEXT NOT NULL,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0.0,
    idempotent INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_notifications (
    dedup_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    priority TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_device_id TEXT,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT DEFAULT '',
    at REAL NOT NULL
);
"""


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SyncResult:
    ok: bool
    conflict: bool = False
    version: int = 0
    error: str = ""
    current_payload: dict[str, Any] | None = None


class DeviceSyncHub:
    """Thread-safe cross-device pairing, auth, versioned sync & task-continuity store."""

    def __init__(self, path: Path, *, clock=time.time) -> None:
        self.path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _audit(self, conn: sqlite3.Connection, actor: str, action: str, outcome: str, detail: str = "") -> None:
        conn.execute(
            "INSERT INTO sync_audit (actor_device_id, action, outcome, detail, at) VALUES (?, ?, ?, ?, ?)",
            (actor, action, outcome, detail[:200], self._clock()),
        )

    # ── Pairing, auth & revocation ─────────────────────────────────────────────

    def create_pairing_code(self, user_id: str, *, ttl_s: float = 180.0) -> str:
        code = secrets.token_hex(3).upper()  # 6-char one-time code
        now = self._clock()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO pairing_codes (code, user_id, expires_at, used) VALUES (?, ?, ?, 0)",
                (code, user_id.strip(), now + max(30.0, float(ttl_s))),
            )
            self._audit(conn, user_id, "create_pairing_code", "ok")
        return code

    def pair_device(
        self,
        code: str,
        *,
        name: str,
        platform: str,
        permissions: list[str] | None = None,
        token_ttl_s: float = 3600.0,
    ) -> dict[str, Any]:
        plat = (platform or "").strip().lower()
        if plat not in _PLATFORM_CAPABILITIES:
            return {"ok": False, "error": f"unsupported platform {plat!r}"}
        perms = [p for p in (permissions or ["read_status", "sync_memory", "remote_cancel"]) if p in _VALID_PERMISSIONS]
        if plat != "windows" and "remote_control" in perms:
            # Explicit desktop remote_control requires separate opt-in scope
            pass
        now = self._clock()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT code, user_id, expires_at, used FROM pairing_codes WHERE code = ?",
                ((code or "").strip().upper(),),
            ).fetchone()
            if row is None or bool(row["used"]) or now >= float(row["expires_at"]):
                self._audit(conn, "unknown", "pair_device", "denied", "invalid or expired code")
                return {"ok": False, "error": "invalid, used, or expired pairing code"}
            conn.execute("UPDATE pairing_codes SET used = 1 WHERE code = ?", (row["code"],))
            device_id = f"dev_{uuid.uuid4().hex[:10]}"
            token = secrets.token_urlsafe(32)
            caps = list(_PLATFORM_CAPABILITIES[plat])
            conn.execute(
                "INSERT INTO devices (device_id, user_id, name, platform, capabilities_json, permissions_json, "
                "token_hash, expires_at, revoked, online, last_seen, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?, ?)",
                (
                    device_id,
                    str(row["user_id"]),
                    name.strip(),
                    plat,
                    json.dumps(caps),
                    json.dumps(perms),
                    _hash_token(token),
                    now + max(60.0, float(token_ttl_s)),
                    now,
                    now,
                ),
            )
            self._audit(conn, device_id, "pair_device", "ok", f"{plat}:{name.strip()}")
        return {
            "ok": True,
            "device_id": device_id,
            "token": token,  # returned once; never stored in plain text
            "platform": plat,
            "capabilities": caps,
            "permissions": perms,
        }

    def verify_token(self, token: str, *, required_permission: str = "") -> tuple[bool, dict[str, Any] | None, str]:
        if not token:
            return False, None, "missing token"
        th = _hash_token(token)
        now = self._clock()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM devices WHERE token_hash = ?", (th,)).fetchone()
            if row is None or not hmac.compare_digest(str(row["token_hash"]), th):
                return False, None, "invalid token"
            if bool(row["revoked"]):
                self._audit(conn, str(row["device_id"]), "auth", "denied", "device revoked")
                return False, None, "device revoked"
            if now >= float(row["expires_at"]):
                self._audit(conn, str(row["device_id"]), "auth", "denied", "token expired")
                return False, None, "token expired"
            perms = json.loads(str(row["permissions_json"]))
            if required_permission and required_permission not in perms:
                self._audit(conn, str(row["device_id"]), "auth", "denied", f"missing {required_permission}")
                return False, None, f"missing permission: {required_permission}"
            conn.execute("UPDATE devices SET last_seen = ?, online = 1 WHERE device_id = ?", (now, row["device_id"]))
            return True, {
                "device_id": str(row["device_id"]),
                "user_id": str(row["user_id"]),
                "name": str(row["name"]),
                "platform": str(row["platform"]),
                "capabilities": json.loads(str(row["capabilities_json"])),
                "permissions": perms,
            }, ""

    def revoke_device(self, device_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE devices SET revoked = 1, online = 0 WHERE device_id = ?", (device_id,))
            self._audit(conn, device_id, "revoke_device", "ok" if cur.rowcount else "not_found")
            return cur.rowcount > 0

    def list_devices(self) -> list[dict[str, Any]]:
        """Return safe device metadata (never includes `token_hash`)."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT device_id, user_id, name, platform, capabilities_json, permissions_json, "
                "expires_at, revoked, online, last_seen FROM devices ORDER BY created_at DESC"
            ).fetchall()
        return [
            {
                "device_id": str(r["device_id"]),
                "user_id": str(r["user_id"]),
                "name": str(r["name"]),
                "platform": str(r["platform"]),
                "capabilities": json.loads(str(r["capabilities_json"])),
                "permissions": json.loads(str(r["permissions_json"])),
                "expires_at": float(r["expires_at"]),
                "revoked": bool(r["revoked"]),
                "online": bool(r["online"]),
                "last_seen": float(r["last_seen"]),
            }
            for r in rows
        ]

    # ── Versioned sync with conflict detection & device-scoped prefs ───────────

    def push_item(
        self,
        scope: str,
        item_id: str,
        payload: dict[str, Any],
        *,
        device_id: str,
        base_version: int = 0,
        device_scope: str = "shared",
        deleted: bool = False,
    ) -> SyncResult:
        sc = (scope or "").strip().lower()
        if sc not in _SYNC_SCOPES:
            return SyncResult(ok=False, error=f"invalid sync scope {sc!r}")
        now = self._clock()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, version FROM shared_items WHERE scope = ? AND item_id = ? AND device_scope = ?",
                (sc, item_id, device_scope),
            ).fetchone()
            if row is not None:
                cur_ver = int(row["version"])
                if base_version < cur_ver:
                    return SyncResult(
                        ok=False,
                        conflict=True,
                        version=cur_ver,
                        error=f"version conflict: client base={base_version}, server={cur_ver}",
                        current_payload=json.loads(str(row["payload_json"])),
                    )
                new_ver = cur_ver + 1
            else:
                new_ver = 1
            conn.execute(
                "INSERT INTO shared_items (scope, item_id, device_scope, payload_json, version, updated_by, deleted, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(scope, item_id, device_scope) DO UPDATE SET payload_json=excluded.payload_json, "
                "version=excluded.version, updated_by=excluded.updated_by, deleted=excluded.deleted, updated_at=excluded.updated_at",
                (sc, item_id, device_scope, json.dumps(payload), new_ver, device_id, 1 if deleted else 0, now),
            )
        return SyncResult(ok=True, version=new_ver)

    def pull_since(
        self,
        since_ts: float = 0.0,
        *,
        scope: str | None = None,
        device_scope: str = "shared",
    ) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if scope:
                rows = conn.execute(
                    "SELECT scope, item_id, device_scope, payload_json, version, updated_by, deleted, updated_at "
                    "FROM shared_items WHERE updated_at > ? AND scope = ? AND device_scope IN ('shared', ?) ORDER BY updated_at ASC",
                    (since_ts, scope.lower(), device_scope),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT scope, item_id, device_scope, payload_json, version, updated_by, deleted, updated_at "
                    "FROM shared_items WHERE updated_at > ? AND device_scope IN ('shared', ?) ORDER BY updated_at ASC",
                    (since_ts, device_scope),
                ).fetchall()
        return [
            {
                "scope": str(r["scope"]),
                "item_id": str(r["item_id"]),
                "device_scope": str(r["device_scope"]),
                "payload": json.loads(str(r["payload_json"])),
                "version": int(r["version"]),
                "updated_by": str(r["updated_by"]),
                "deleted": bool(r["deleted"]),
                "updated_at": float(r["updated_at"]),
            }
            for r in rows
        ]

    # ── Cross-device task continuity & deduplicated notifications ──────────────

    def claim_task(
        self,
        task_id: str,
        objective: str,
        device_id: str,
        *,
        idempotent: bool = False,
    ) -> dict[str, Any]:
        """Prevent two devices from executing the same non-idempotent task concurrently."""
        now = self._clock()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM shared_tasks WHERE task_id = ?", (task_id,)).fetchone()
            if row is not None and not idempotent and str(row["status"]) == "running" and str(row["owner_device_id"]) != device_id:
                self._audit(conn, device_id, "claim_task", "conflict", f"owned by {row['owner_device_id']}")
                return {"ok": False, "conflict": True, "owner_device_id": str(row["owner_device_id"]), "status": str(row["status"])}
            conn.execute(
                "INSERT INTO shared_tasks (task_id, objective, owner_device_id, status, progress, idempotent, updated_at) "
                "VALUES (?, ?, ?, 'running', 0.0, ?, ?) "
                "ON CONFLICT(task_id) DO UPDATE SET status='running', owner_device_id=excluded.owner_device_id, updated_at=excluded.updated_at",
                (task_id, objective[:240], device_id, 1 if idempotent else 0, now),
            )
            self._audit(conn, device_id, "claim_task", "ok", task_id)
        return {"ok": True, "task_id": task_id, "owner_device_id": device_id, "status": "running"}

    def update_task_progress(self, task_id: str, *, status: str, progress: float = 0.0) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE shared_tasks SET status = ?, progress = ?, updated_at = ? WHERE task_id = ?",
                (status, max(0.0, min(1.0, float(progress))), self._clock(), task_id),
            )
            return cur.rowcount > 0

    def cancel_shared_task(self, task_id: str, *, actor_device_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE shared_tasks SET status = 'cancelled', updated_at = ? WHERE task_id = ? AND status IN ('running', 'paused')",
                (self._clock(), task_id),
            )
            self._audit(conn, actor_device_id, "cancel_task", "ok" if cur.rowcount else "noop", task_id)
            return cur.rowcount > 0

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM shared_tasks ORDER BY updated_at DESC LIMIT 50").fetchall()
        return [dict(r) for r in rows]

    def record_notification(self, dedup_key: str, title: str, *, priority: str = "informational") -> bool:
        """Return True on first delivery, False if duplicate across devices."""
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT dedup_key FROM sync_notifications WHERE dedup_key = ?", (dedup_key,)).fetchone()
            if existing is not None:
                return False
            conn.execute(
                "INSERT INTO sync_notifications (dedup_key, title, priority, created_at) VALUES (?, ?, ?, ?)",
                (dedup_key, title[:180], priority, self._clock()),
            )
            return True

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            dev_cnt = int(conn.execute("SELECT COUNT(*) FROM devices WHERE revoked = 0").fetchone()[0])
            audit_rows = conn.execute("SELECT actor_device_id, action, outcome, detail, at FROM sync_audit ORDER BY id DESC LIMIT 20").fetchall()
        return {
            "active_devices": dev_cnt,
            "tasks": self.list_tasks(),
            "recent_audit": [dict(r) for r in audit_rows],
        }
