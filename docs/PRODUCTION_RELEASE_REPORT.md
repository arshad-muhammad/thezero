# TheZero — Phase 13: Production Release Report & Architecture Map

**Version:** `0.2.0` (`pyproject.toml`) · **Branch:** `zero-setup-offline` · **Target:** Windows 11 (local-first, zero-setup offline default)

## 1. Unified Ecosystem Architecture

```mermaid
flowchart TD
  User["User (Voice / Text / Hotkey)"] --> Conv["ConversationEngine\n(audio/conversation.py)"]
  Conv --> TTS["InterruptibleSpeaker / LiveAudioPlayer\n(audio/tts.py)"]
  Conv --> Op["DesktopOperator\n(operator.py)"]
  Op --> Ctx["ContextManager + ActionHistory\n(task_context.py / context_tracker.py)"]
  Op --> NL["NL Normalizer & AST Planner\n(nl_normalize.py / ast_planner.py)"]
  Op --> Engine["UniversalActionEngine\n(act/action_engine.py)"]
  Op --> Apps["ApplicationRegistry (11 Adapters)\n(apps/)"]
  Op --> Scene["SceneTracker & VisualScene\n(capture/scene.py / capture/visual.py)"]
  Scene --> UIA["Windows COM UIA + WinRT OCR\n(act/windows_uia.py / capture/ocr.py)"]
  Engine --> Ledger["ActionLedger & KillSwitch\n(act/ledger.py / safety/killswitch.py)"]
  Op --> Diag["DiagnosticsHub\n(diagnostics.py)"]
  Op --> Mem["MemoryStore & RoutineStore\n(memory_store.py / routine_store.py)"]
  Skills["SkillStore & SkillEngine\n(skills.py)"] --> Apps
  Skills --> Mem
  Pro["ProactiveAgent\n(proactive.py)"] --> Diag
  Sync["DeviceSyncHub\n(sync.py)"] --> Web["Control Center / Next.js Web\n(desktop/app.py / freefall-web/)"]
  Mascot["3D ZERO Mascot\n(zero-mascot/ + mascot_bridge.py)"] --> Conv
```

## 2. Completed Phases & Consolidated Modules

| Phase | Core Module(s) | Status |
| :--- | :--- | :---: |
| **1. Perception** | `capture/scene.py`, `capture/ocr.py`, `act/windows_uia.py` | Complete |
| **2. Action Engine** | `act/action_engine.py`, `act/windows_layout.py` | Complete |
| **3. Context & Task Intelligence** | `task_context.py` (wraps `context_tracker.py`), `operator.py` | Complete |
| **4. NL & Deterministic AST** | `nl_normalize.py`, `ast_planner.py`, `desktop_ops.py` | Complete |
| **5. Application Intelligence** | `apps/` (`base`, `registry`, `browser`, `explorer`, `dev`, `office`) | Complete |
| **6. Reliability & Security** | `diagnostics.py`, `WindowLockManager`, `is_non_idempotent`, WS origin check | Complete |
| **7. Real-Time Voice** | `audio/conversation.py`, `audio/tts.py` (extends existing `live/`) | Complete |
| **8. Memory & Routines** | `memory_store.py`, `routine_store.py` (SQLite WAL + FTS5 + migrations) | Complete |
| **9. Proactive Agent** | `proactive.py` (permission-gated events, non-interactive jobs, schedules) | Complete |
| **10. Visual Intelligence** | `capture/visual.py` (UIA+OCR fusion, spatial queries, diff, error/table analysis) | Complete |
| **11. Custom Skills** | `skills.py` (versioned SQLite skills, composition, rollback, validation) | Complete |
| **12. Cross-Device Hub** | `sync.py` (one-time pairing, hashed tokens, optimistic sync, task locking) | Complete |
| **13. Release & Security Polish** | `freefall-web/src/lib/auth.ts` secret hardening, compile/syntax checks, benchmarks | Complete |

## 3. Measured Windows 11 Performance

| Metric | Measured Value |
| :--- | :---: |
| Full cold Python import (`DesktopOperator` + stack) | **`1276.4 ms`** |
| `DesktopOperator` + `ConversationEngine` + `ProactiveAgent` + 11 adapters init | **`34.7 ms`** |
| Idle process RSS | **`37.08 MB`** |
| `SceneTracker.observe()` avg | **`0.04 ms`** |
| 500-action stress benchmark (`UniversalActionEngine`) | **`1145.6 ms` total** (`+2.57 MB` RSS delta, `0` leaked locks) |
| Barge-in / interrupt latency | **`0.031 ms`** |
| Local conversational turn latency | **`7.55 ms`** |
| `build_visual_scene` (60 elements) / spatial query | **`0.85 ms`** / **`0.34 ms`** |
| 1080p pixel diff / VLM prep (`1280px` JPEG, `14.7 KB`) | **`71.07 ms`** / **`183.32 ms`** |
| `ProactiveAgent` 200 scrubbed events | **`762.95 ms`** (`+2.16 MB` RSS delta) |

## 4. Security Audit Summary
- **Fixed in Phase 13:** Removed hardcoded fallback signing secret in `freefall-web/src/lib/auth.ts` — production now throws if `THEZERO_WEB_SECRET` is unset, dev uses an ephemeral random 256-bit secret, and cookies set `secure: true` in production.
- **Verified controls:** DPAPI secret storage (`desktop/secrets.py`); credential/secret scrubbing in `DiagnosticsHub`, `MemoryStore`, and `ProactiveAgent`; prompt-injection quarantine (`scan_untrusted_text()`); loopback WebSocket `Origin` validation (`1008`); home-directory path containment & zip-slip blocking; destructive terminal command guard; non-idempotent auto-retry prohibition; `KillSwitch` enforcement across glides, waits, and skills; SHA-256 hashed device tokens with revocation & scopes.
- **Open security items (release-tracking):**
  - Control Center HTTP server (`127.0.0.1`) does not yet require a per-session bearer token against other local processes on the same machine.
  - SQLite databases (`~/.thezero/`) rely on OS user permissions rather than full SQLCipher encryption.

## 5. Supported Platform Matrix (Honest Status)

| Platform | Status | Verified Scope |
| :--- | :--- | :--- |
| **Windows 11 Desktop** | **Primary / Working** | Python 3.12, offline-first defaults, Win32 UIA COM (live-verified on WinForms), WMI brightness (`50%`), WinRT Bluetooth/Wi-Fi (`On`), 11-adapter registry, Control Center API, 3D ZERO mascot |
| **Next.js Web Portal (`freefall-web/`)** | **Existing / Hardened** | Scrypt auth + HMAC cookies (secret hardened); backend sync protocol ready in `src/thezero/sync.py` |
| **Android / iOS Mobile** | **Not yet built** | Protocol/capabilities defined in `src/thezero/sync.py`; no native mobile codebase or FCM/APNs push in this repo |

## 6. Automated Verification & Release-Follow-Up Items
- **Syntax & compile verification:** `python -m compileall -q src\thezero` and `node --check zero-mascot\zero.js` both exited `0`.
- **Full consolidated test suite (21 test files, Phases 1–12):** **`105 passed in 20.96s`** (exit code `0`).
- Clean-machine Windows MSI installer run (`scripts/`) and auto-update rollback test were not executed in this sandboxed session.
- Interactive desktop E2E tests against live user Chrome/Edge/Explorer/VS Code/Office GUI windows and physical microphone/speaker loopback require an interactive user desktop session (this automated runner operates in an isolated window station).
- Cross-network remote desktop relay (TLS backend mediator) and visual drag-and-drop workflow builder UI remain follow-up work.
- Full `freefall-web` production build (`next build`) was not executed here to avoid touching `node_modules` / network.
