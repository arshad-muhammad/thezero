# TheZero — Phase 8: Long-Term Memory, Personalisation & Learning

Phase 8 upgrades TheZero's **existing** SQLite WAL + FTS5 stores (`src/thezero/memory_store.py` and `src/thezero/routine_store.py`) and existing Control Center endpoints (`src/thezero/desktop/app.py`) — with zero duplicate memory or routine systems and additive schema migrations safe for existing databases.

## 1. Storage Architecture

### `MemoryStore` (`src/thezero/memory_store.py`)
- **Engine**: Local stdlib `sqlite3` in WAL mode (`synchronous=NORMAL`) with FTS5 BM25 full-text search and safe `LIKE` fallback.
- **Categories**: `preference`, `project`, `workflow`, `conversation`, `episodic`, plus legacy `fact`.
- **Schema columns** (additive migration): `id`, `fact_key`, `content`, `category`, `source`, `status` (`active|superseded|deleted|quarantined`), `valid_from`, `invalid_at`, `superseded_by`, `updated_at`, `confidence`, `expires_at`, `version`.
- **Privacy & safety**:
  - `looks_like_secret()` refuses passwords, API keys (`sk-`, `pk-`, `AIza`, `ghp_`), OTPs, and PINs (`status="refused_sensitive"`).
  - Prompt-injection quarantine preserved for untrusted sources (`web`, `email`, `sms`, `notification`, `share`, `call`).
  - No screenshots, audio recordings, or credentials stored.
- **Contradictions, deduplication & lifecycle**:
  - Identical active `(fact_key, content, category)` returns `status="duplicate"`.
  - Updated `fact_key` supersedes the previous row, removes its FTS entry, and increments `version`.
  - `history_for(fact_key)` preserves version audit trail.
  - `ttl_s` sets `expires_at`; expired rows are excluded from `list_active()` and `search()`.
- **Workflow learning**:
  - `record_episode(steps, app="")` logs repeated sequences; `suggest_routines(min_count=3)` surfaces suggestions only (never auto-executed).
  - Persisted opt-out flag (`suggestions_enabled` in `memory_meta`).

### `RoutineStore` (`src/thezero/routine_store.py`)
- **Metadata columns** (additive migration): `description`, `trigger_phrase`, `required_apps_json`, `params_json`, `paused`, `permissions_json`, `verify_hint`.
- **Management**: `save`, `get`, `rename`, `set_paused`, `edit`, `delete`, `list_all`, `resolve_steps(name_or_id, param_values)` (returns `[]` when paused or missing).

## 2. Control Center Endpoints (`src/thezero/desktop/app.py`)
- Existing: `GET /api/memories`, `POST /api/memories`, `POST /api/memories/delete`, `GET /api/routines`, `POST /api/routines`, `POST /api/routines/delete`
- Added: `GET /api/memories/export`, `POST /api/memories/edit`, `POST /api/memories/clear` (category or all), `POST /api/routines/update` (rename / pause / edit)

## 3. Known Limitations
- **Semantic embeddings**: retrieval uses SQLite FTS5 BM25 + token/LIKE matching (zero external dependencies, fast & offline), not dense vector embeddings.
- **Natural-language memory edits**: full CRUD is exposed via Python API and Control Center endpoints; free-form phrasing beyond existing `"remember ..."`/`"forget ..."` hooks can call these APIs directly in future UX work.
- **Local storage encryption**: database stays local under `~/.thezero/` (owner-only), while API keys remain DPAPI-encrypted in `secrets.dpapi`; full SQLCipher DB encryption is not enabled.
