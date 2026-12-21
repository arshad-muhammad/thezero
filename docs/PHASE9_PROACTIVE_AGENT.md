# TheZero — Phase 9: Proactive Intelligence & Background Agent

`src/thezero/proactive.py` implements an event-driven, permission-gated background agent that operates independently of the foreground conversation without taking control of the keyboard or mouse.

## 1. Core Architecture

| Component | Responsibility |
| :--- | :--- |
| **`ProactiveAgent`** | Manages lifecycle (`start`/`shutdown`/`pause_all`/`resume_all`/`stop_all`), explicit monitoring permissions (`allow_app`/`revoke_app`), event bus, notifications, non-interactive worker pool (`ThreadPoolExecutor`), and authorized recurring schedules |
| **`AppEvent`** | Structured event (`app_opened`, `app_closed`, `file_created`, `download_completed`, `build_failed`, `server_stopped`, `task_completed`, `task_failed`, `schedule_triggered`, `notification`) scrubbed via `redact()` + `scan_untrusted_text()` |
| **`Notification`** | Priority-ranked (`critical`, `important`, `informational`, `silent`) with `suggestion`, deduplication, snoozing, and permanent dismissed-key suppression |
| **`BackgroundTask`** | Non-interactive job (`interactive=False`) with progress (`0.0–1.0`), `cancel_event`, `pause_event`, crash isolation, and completion/failure notifications |
| **`RecurringSchedule`** | Requires explicit `authorized=True`; records missed intervals instead of burst-firing on wake/resume |
| **Control Center API** | `GET /api/background` and `POST /api/background/control` (`pause_all`, `resume_all`, `stop_all`, `cancel`, `allow_app`, `revoke_app`, `dismiss`, `quiet`) in [app.py](../src/thezero/desktop/app.py) |

### Existing Modules Reused
- `src/thezero/diagnostics.py` (`DiagnosticsHub` + `process_resource_usage()`)
- `src/thezero/redact.py` & `src/thezero/memory_store.py` (`scan_untrusted_text()`)
- `src/thezero/reminders.py` (`ReminderStore` remains the persistent one-time reminder store)

## 2. Privacy, Activity Awareness & Grounded Suggestions
- **Opt-in monitoring**: unapproved applications are dropped silently (defaults: `system`, `thezero`).
- **Activity awareness**: `speaking`, `typing`, `working`, `idle`, `away`, `meeting` — no webcam/mic presence tracking. Spoken alerts (`speak_allowed=True`) fire only for `critical` events and are suppressed during `meeting`, `speaking`, `typing`, or `quiet_mode`.
- **Grounded suggestions**: never executes actions automatically and never fabricates events (`build_failed` → inspect error, `download_completed` → organise download, `server_stopped` → check server, `task_failed` → inspect failure). Dismissed keys are never repeated.

## 3. Known Limitations
- **Recurring schedule persistence**: `RecurringSchedule` runs in-memory for the active session (one-time reminders continue to persist in SQLite via `reminders.py`).
- **OS-level Focus Assist & toast integration**: quiet mode is controlled inside TheZero / Control Center; reading Windows 11 Focus Assist registry state and emitting native WinRT toast notifications are deferred follow-ups.
- **Live external app watchers**: adapters feed events into `ProactiveAgent.ingest_event()`; continuous OS file-system/build watchers are intentionally not enabled by default to preserve idle CPU/RAM.
