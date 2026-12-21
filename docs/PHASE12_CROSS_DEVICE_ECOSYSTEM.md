# TheZero — Phase 12: Cross-Device Ecosystem & Unified Intelligence

`src/thezero/sync.py` adds the local-first, SQLite-backed device pairing, authentication, versioned sync, and task-continuity hub connecting TheZero's Windows desktop client, existing Next.js web portal (`freefall-web/`), and future mobile clients.

## 1. Platform Support Matrix (Honest Status)

| Platform | Status | Capabilities |
| :--- | :--- | :--- |
| **Windows Desktop** (`src/thezero/`) | **Implemented** | `desktop_control`, `screen_perception`, `voice`, `skills`, `background_agent`, `memory` |
| **Web Portal** (`freefall-web/`) | **Existing Next.js app** (auth + dashboard; backend sync routes exposed on local Control Center) | `chat`, `task_monitor`, `memory_manage`, `skill_manage`, `device_manage`, `notifications` (no direct desktop access) |
| **Android / iOS Mobile** | **Protocol-ready only** (no native mobile codebase in this repo) | `chat`, `voice`, `task_monitor`, `remote_cancel`, `notifications`, `memory_read` |

## 2. Protocol & Security Architecture (`src/thezero/sync.py`)
- **One-time pairing codes**: `create_pairing_code()` generates a 6-char hex code with TTL; `pair_device()` consumes it atomically once and returns a 256-bit bearer token **once**.
- **Hashed tokens & revocation**: tokens are stored only as SHA-256 hashes (`hmac.compare_digest` check). `verify_token()` checks expiry, revocation, and explicit permission scopes (`read_status`, `sync_memory`, `sync_skills`, `remote_cancel`, `remote_control`). `revoke_device()` takes effect immediately.
- **Versioned sync & device scoping**: `push_item()` enforces optimistic concurrency (`base_version < current_version` → `conflict=True`, never silently clobbers). `device_scope` keeps Windows-only preferences isolated from web/mobile. `pull_since()` enables delta sync after offline reconnect.
- **Task continuity**: `claim_task()` blocks two devices from simultaneously executing the same non-idempotent task; `cancel_shared_task()` propagates remote cancellation with audit logging.
- **Notification deduplication**: `record_notification(dedup_key)` delivers once across devices.
- **Control Center routes** (`src/thezero/desktop/app.py`): `GET /api/devices`, `POST /api/devices/revoke`, `GET /api/sync/status`.

## 3. Security Audit Findings & Known Limitations
- **Existing `freefall-web/src/lib/auth.ts` finding**: `SECRET` falls back to a hardcoded development string when `THEZERO_WEB_SECRET` is unset — set `THEZERO_WEB_SECRET` before any non-local deployment.
- **No public internet exposure**: desktop Control Center stays bound to `127.0.0.1`; real cross-network remote desktop access requires a hosted TLS relay/backend mediator (not bundled in this offline repo).
- **Native mobile apps & push**: Android/iOS client apps and FCM/APNs push delivery are not yet created in this repo.
- **Real multi-device testing**: automated tests verify pairing, expiry, revocation, version conflicts, device scoping, task locking, remote cancel, and notification dedup deterministically on local SQLite.
