# TheZero — Universal Desktop Action Execution Engine (Phase 2)

`src/thezero/act/action_engine.py` implements TheZero's reusable semantic action execution layer, connecting the existing Screen Perception Engine (`SceneTracker`, `ElementTable`, `windows_uia`, `capture.ocr`) with verified Windows execution, safety checks, duplicate suppression, and multi-step orchestration.

## 1. Execution Lifecycle

```text
IDENTIFY  ->  VALIDATE  ->  EXECUTE  ->  OBSERVE  ->  VERIFY
```

Every call to `UniversalActionEngine.execute(ActionRequest)` returns a structured `ActionOutcome` carrying:
- `action_id`, `task_id`, `kind`, `status`, `ok`, `verified`
- `method`: `uia_pattern | uia_element | keyboard | ocr | coordinates | os_api | none`
- `reason`, `elapsed_ms`, `attempts`, `target_info`
- `before` / `after` `SceneSnapshot`, and `dialog_detected` (when a modal dialog opens)

Possible `status` values: `verified`, `executed_unverified`, `skipped_duplicate`, `blocked_safety`, `cancelled`, `stale_target`, `not_found`, `failed`, `timeout`.

## 2. Semantic Targeting Priority

Targets (`ActionTarget`) accept `element_id`, `name`, `role`, `auto_id`, `app`, `window_title`, `hwnd`, `position`, `expected_rect`, `prefer_left_pane`, `ordinal`, `rect_tolerance`, and `observation`.

Resolution strictly follows:
1. **UI Automation control patterns** (`ValuePattern.SetValue`, `TogglePattern.Toggle`, `SelectionItemPattern.Select`, `InvokePattern.Invoke`, `ExpandCollapsePattern.Expand/Collapse`, `ScrollItemPattern.ScrollIntoView`, `SetFocus`) — no pointer stolen.
2. **UI Automation element interaction** — re-located live bounds + tagged `SendInput` pointer glide.
3. **Keyboard navigation** — focused control keys and shortcuts (`Tab`, `Shift+Tab`, `Ctrl+A/C/V/X/Z/Y`, custom key combos).
4. **Local WinRT OCR** — reuses `local_brain.find_ocr_target` when semantic UIA nodes are unavailable.
5. **Coordinate-based interaction** — last resort only, disabled if `allow_coordinates=False`.

## 3. Stale-Element Validation & Reliability

- `element_id` references from `SceneTracker.last_table` are hydrated with their expected bounding rect and re-queried live before acting.
- If the element vanished or moved beyond `rect_tolerance`, the engine refuses to click old coordinates and returns `status="stale_target"` (or retries up to `max_retries` with fresh perception).
- **Duplicate suppression**: reuses `ActionLedger.is_duplicate()` (mapping button/link/item presses to `el_press`, pointer clicks to `click`/`double`).
- **Condition-based multi-step waiting**: `run_sequence()` accepts `ActionStep(request, wait_until=predicate, wait_timeout_s=..., poll_interval_s=...)` so dependent steps wait on real UI state instead of fixed blind delays.
- **Safety & takeover**: reuses `decide.local.risky()`, password/credential field blocking (`_CREDENTIAL_RE` + UIA `CurrentIsPassword`), `on_confirm`, and `KillSwitch` (`Esc x2`, checked before execute, during glides, and during wait polling).

## 4. Reusable Interface Summary

- **Mouse**: `click`, `double_click`, `right_click`, `hover`, `scroll`, `drag_and_drop`, `click_element`
- **Keyboard**: `type_text`, `press_keys`, `select_all`, `copy`, `paste`, `cut`, `undo`, `redo`, `next_field`, `prev_field`, `shortcut`
- **UI Elements**: `click_button`, `open_link`, `select_tab`, `choose_dropdown`, `toggle_checkbox`, `select_radio`, `enter_text`, `open_menu`, `select_item`, `activate_control`
- **Multi-step**: `run_sequence(steps, stop_on_failure=True)`, `wait_for_condition(predicate, ...)`
- **Operator wiring**: `DesktopOperator.engine` shares `scene`, `ledger`, `killswitch`, `on_confirm`, and `on_highlight`.

## 5. Module Reuse (No Duplicate Systems)

| Existing Module | Reused For |
| :--- | :--- |
| `src/thezero/act/windows_uia.py` | Extended with `TogglePattern` (10015), `ScrollItemPattern` (10017), `ValuePattern.SetValue`, `ExpandCollapsePattern.Collapse`, state readback, and `expected_rect` staleness checks |
| `src/thezero/act/windows_layout.py` | Extended with tagged `glide_click_button`, `glide_double_click`, `glide_right_click`, `glide_hover`, `glide_drag` (guaranteed `mouse_up`), and `scroll_at` |
| `src/thezero/capture/scene.py` | `SceneTracker` / `SceneSnapshot` / `ElementTable` before/after perception & dialog detection |
| `src/thezero/act/ledger.py` | `ActionLedger` task/action IDs, duplicate prevention, execution & verification tracking |
| `src/thezero/local_brain.py` | `find_uia_target` and `find_ocr_target` |
| `src/thezero/decide/local.py` & `safety/killswitch.py` | `risky()` confirmation gate & `KillSwitch` interruption |
| `clients/windows/src/uia.rs` | Referenced as the Rust parity spec for UIA pattern precedence and password-field exclusion |

## 6. Test & Live Windows 11 Verification Results

- **Automated tests (`tests/test_action_engine.py` + regression suite):** `45 passed, 1 skipped in 6.12s`
  - Covers targeting priority (1→5), stale-element refusal & retry recovery, duplicate suppression, risky/credential safety blocking, KillSwitch cancellation, all mouse/keyboard/UI-element helpers, multi-step `run_sequence` condition waiting, dialog detection, and `DesktopOperator` wiring.
  - Note: `"Submit"` was automatically blocked by TheZero's existing `decide.local.risky()` gate during testing.
- **Live Windows 11 COM UIA verification (real ephemeral WinForms window):**
  - `foreground_elements()` discovered `AXWindow`, `AXButton "Run Probe"`, `AXCheckBox "Auto Save"`, `AXRadioButton "Dark Mode"`, and `AXTextField "Search Box"`.
  - `InvokePattern.Invoke` → `invoked: true`, host received `BTN_CLICKED`.
  - `TogglePattern.Toggle` → `before_state: {toggle_state: "off"}` → `toggle_state: "on"`, host received `CB_CHECKED=True`.
  - `SelectionItemPattern.Select` → `before_state: {selected: false}` → `selected: true`, host received `RB_CHECKED=True`.
  - `ValuePattern.SetValue` → `read_only: false`, `value: "Three.js"`, host received `VAL=Three.js`.
- **Live Windows 11 UIA smoke test (Tkinter window):**
  - Discovered real Win32 titlebar buttons (`Close`, `Maximize`, `Minimize`, `System`); confirmed classic Tk inner widgets lack UIA providers (requiring OCR/coordinate fallback).

## 7. Known Limitations

- **Classic custom-drawn frameworks** (e.g., Tkinter, canvas-only games/apps) expose only top-level Win32 titlebar UIA nodes; actions inside them fall back to WinRT OCR or coordinates.
- **Interactive desktop workflows** (live Chrome search-result clicking, Chrome tab switching, File Explorer sidebar clicks, renaming files via Explorer UI, and Notepad typing against an open user window) run inside the user's interactive desktop session; this automated command session executes in an isolated window station where external user desktop windows are not visible (`window_count: 0`).
- **Elevated (admin / UIPI) windows** reject `SendInput` and cross-process UIA actions when TheZero runs non-elevated.
- **Dropdown option selection** assumes the target expands into `AXListItem`/`AXMenuItem`/`AXStaticText` nodes inside the same window HWND; popup menus hosted in a separate top-level HWND may need a secondary top-level window search in a follow-up phase.
