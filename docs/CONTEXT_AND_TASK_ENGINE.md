# TheZero — Context & Task Intelligence Engine (Phase 3)

`src/thezero/task_context.py` adds persistent short-term operational context, deterministic reference resolution, turn classification, and dependency-aware task state — integrated directly into `DesktopOperator` (`src/thezero/operator.py`) while reusing `context_tracker.ActionHistory`, `capture.scene.SceneTracker`, `act.ledger.ActionLedger`, and `act.action_engine.UniversalActionEngine`.

## 1. Operational Context (`ContextManager`)

Tracks short-term state with bounded deques and automatic TTL expiration (`entity_ttl_s=180`, `instruction_ttl_s=300`):
- **Window & app**: `active_app`, `active_window_title`, `active_hwnd`, `previous_app`, `previous_window_title`, `previous_hwnd`
- **Browser**: `browser_name`, `current_tab_title`, `previous_tab_title`, `current_url`, `previous_url`, `last_search_query`, `search_results`, `_saved_search_results` (for `"go back and open the third one"`), `tabs`
- **File Explorer**: `explorer_dir`, `listed_files`, `selected_files`, `last_file_index`, `last_file_operation`
- **UI & conversation**: `ui_elements`, `last_element`, `recent_instructions`, `recent_actions`, `recent_results`, `conversation`
- **Rolling history reuse**: wraps `context_tracker.ActionHistory` directly (no duplicate undo/event store)

### Automatic Invalidation & Privacy Rules
- **New search** bumps `_search_epoch` and replaces `search_results` + `_saved_search_results` so stale results never leak.
- **Directory change** clears `selected_files`, `listed_files`, and `last_file_index`.
- **Page navigation** rotates `current_url → previous_url` and clears page UI elements.
- **Window switch / close (`invalidate_window`)** drops cached UI elements tied to other/closed HWNDs.
- **Privacy**: never stores raw screenshots or credential/password text (redacted as `"[redacted credential input]"`).

## 2. Turn Classification & Reference Resolution

`classify_turn(text)` distinguishes deterministically (0 API calls for basic follow-ups):
`new_task`, `continuation`, `correction`, `interruption`, `clarification`, `cancellation`, `resumption`.

`resolve_reference(text)` handles:
- Pronouns & deictics: `this`, `that`, `it`, `here`, `there`, `one`
- Ordinals & relative refs: `first`..`sixth`, `last`, `next`, `previous`
- Named context refs: `the selected item/file`, `the same button`, `that tab` / `the previous tab`, `the other window`, `the blue button`
- **Ambiguity guard**: when multiple live candidates match (e.g., two blue buttons or multiple selected files), returns `ambiguous=True` with a clear `ask_user` question instead of guessing.

`rewrite_with_context(text)` deterministically turns natural follow-ups into unambiguous commands:
- `"go back and open the third one"` → `"go back and open the third result"` (restoring saved SERP context)
- `"copy the link"` → `"copy the current URL"`
- `"summarise this page"` → `"summarise <active page>"`
- `"move it to Documents"` → `"move <selected file> from <dir> to Documents"`
- `"do the same for the next file"` → repeats `last_file_operation` on the next listed file
- `"use Firefox instead"` → substitutes browser in active search/task
- `"go to the other window"` / `"switch to that tab"` → explicit window/tab switch

## 3. Task State Model (`TaskState` / `TaskStepState`)

Supports:
- `task_id`, `objective`, `app`, `status` (`idle|active|paused|completed|failed|cancelled`)
- Step DAG dependencies (`depends_on`), `next_ready_step()`, `completed_steps`, `pending_steps`, `failed_steps`
- `verification`, `recovery_note`, `attempts`, `result_summary`, `corrections`
- `start_task()`, `complete_current_step()`, `fail_current_step()`, `apply_correction()`, `pause_task()`, `resume_task()`, `cancel_task()`

## 4. `DesktopOperator` Integration

`DesktopOperator.execute_natural()` now:
1. Syncs `ContextManager.update_scene(before_snap)`.
2. Classifies the turn and handles `cancellation`, `interruption`, and `resumption` immediately with zero external calls.
3. Records `correction` updates on the active task.
4. Rewrites `continuation`/`correction` turns deterministically, or returns `needs_clarification=True` with `reply=ref.ask_user` when ambiguous.
5. Executes via `chainer.try_handle_fast()`, verifies, syncs `after_snap`, and records the sanitized turn.

## 5. Verification Results

- **Automated suite (`tests/test_task_context.py` + 5 regression files):** `27 passed in 2.61s` (exit code `0`)
  - Covers all 12 conversational scenarios: search/first/go-back/third, tabs & previous tab, Explorer directory invalidation & file move pronoun, `"do the same for the next file"`, cross-app window switching, closed-window element invalidation, target/app corrections, pause/resume/cancel, ambiguous multi-candidate clarification, TTL expiration, credential redaction, and `DesktopOperator` end-to-end integration.
- **Live Windows 11 integration check (ephemeral WinForms window):**
  - Read real UIA elements via `windows_uia.foreground_elements()`, synced into `ContextManager`, resolved `"the first button"` to live titlebar button (`first_btn_ok: true`), and verified `invalidate_window(hwnd)` immediately cleared stale references (`after_close_ok: false`).

## 6. Known Limitations

- **Voice input end-to-end**: tested via text/transcript paths through `DesktopOperator.execute_natural()`; live microphone capture wasn't driven inside this headless session.
- **Color-hint button matching** (`"the blue button"`) matches metadata `color_hint` or label text; live visual color extraction from window screenshots isn't wired into UIA elements yet.
- **Cross-session persistence**: operational context is intentionally short-term in-memory with TTL expiry for privacy; long-term routines/memories continue to use existing SQLite stores (`routine_store.py`, `memory_store.py`).
- **Interactive desktop windows**: live multi-app Chrome/Explorer conversations require an interactive user desktop session (this command session runs in an isolated window station).
