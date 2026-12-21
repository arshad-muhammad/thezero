# TheZero System Audit & Windows Workflow Verification Matrix

## 1. Existing Architecture Audit Findings

| Subsystem | Status Before Audit | Root Issue Found | Action Taken |
| :--- | :--- | :--- | :--- |
| **`act/browser_tabs.py`** | Registered, broken on live Windows | `_uia_walk_browser` called 7 nonexistent `_UIA` methods (`element_from_hwnd`, `control_role`, etc.) and silently returned `[]` | Rewrote to use real `_UIA` COM methods; added `pinned`/`audible`/`muted`, CDP loopback fallback, `pin_tab`/`unpin_tab`/`mute_tab`/`unmute_tab` with readback verification |
| **`act/chrome.py`** | Implemented, unused by local fast path | `open_chrome_smart` & ordinal profile selection weren't wired into `chainer` / `desktop_ops` | Wired `"select the third Chrome profile"` / `"switch to Chrome profile <name>"` directly to `chrome.open_chrome_smart` |
| **`act/explorer.py`** | Implemented, unused by local fast path | `navigate_explorer` (existing-window reuse + sidebar awareness) wasn't wired into `desktop_ops` | Wired `"navigate to <folder> using the Explorer sidebar"` directly to `explorer.navigate_explorer` |
| **`act/ledger.py` & `capture/scene.py`** | Used in VLM Brain only | Local fast-path lacked unified PERCEIVE→EXECUTE→VERIFY ledger tracking | Added thin unifying `DesktopOperator` (`src/thezero/operator.py`) reusing existing `SceneTracker` and `ActionLedger` |
| **`nl_normalize.py`** | Dictation partial | `"type the words open Chrome in Notepad"` left `"in Notepad"` inside typed text | Added `extract_dictation_target()` -> `(literal_text, target_app)` |
| **`act/browser_results.py`** | Missing | No local search-result link extraction, ordinal clicking, or `"go back and open the third one"` | Implemented UIA search-result extractor, nav-chrome filter, Ctrl+Click new-tab support, go-back + re-perceive, and title/URL verification |
| **`act/hardware.py`** | Missing | No local brightness / Bluetooth / Wi-Fi APIs | Implemented WMI brightness + WinRT Radio Bluetooth/Wi-Fi with readback verification, dedup, timeouts, and mandatory off-confirmation |
| **`act/windows_layout.py`** | Partial | Missing minimize/maximize/restore/close/topmost/center/resize/cascade/orientation helpers & `VK_MAP` keys; earlier `_call_send_input` clobbered keyboard `SendInput.argtypes` | Added full Win32 window helpers + isolated `_mouse_u32` handle |

## 2. Mandatory 15 Windows Workflow Scenarios — Honest Verification Status

| # | Scenario | Automated Test Status | Live Windows 11 Status |
| :--- | :--- | :---: | :--- |
| 1 | Open Chrome and search for a query | **Pass** (`test_ast_planner.py`, `test_routing_eval.py`) | Ready; requires Chrome open on desktop |
| 2 | Open the first search result | **Pass** (`test_universal_operator.py`) | Unit-tested with UIA element mocks; needs open browser page for visual click |
| 3 | Return and open the third result | **Pass** (`test_universal_operator.py`) | Unit-tested (`Alt+Left` + re-perceive + 3rd result verify) |
| 4 | Switch between browser tabs | **Pass** (`test_visible_cursor.py`, `test_smooth_brain_v2.py`) | Real `_UIA` walk fixed; live probe cleanly reported no open browser in headless shell |
| 5 | Pin and mute a Chrome tab | **Pass** (`test_hardware_and_chrome_tabs.py`) | Context-menu UIA + readback verify tested; needs open Chrome window for final visual check |
| 6 | Select the third Chrome profile | **Pass** (`test_universal_operator.py`) | Delegates directly to existing `act/chrome.py` |
| 7 | Open Downloads and create a text file | **Pass** (`test_nl_and_desktop_ops.py`) | Verified on real filesystem inside isolated `tmp_path` home |
| 8 | Navigate to Pictures using Explorer sidebar | **Pass** (`test_universal_operator.py`) | Delegates directly to existing `act/explorer.py` |
| 9 | Find and rename a file | **Pass** (`test_universal_operator.py`) | Verified on real filesystem (including overwrite confirmation block) |
| 10 | Open VS Code and create a file | **Pass** (`test_ast_planner.py`, `test_routing_eval.py`) | App launch alias + `new document` shortcut supported; interactive VS Code creation depends on focus |
| 11 | Type dictated text without executing it | **Pass** (`test_universal_operator.py`, `test_nl_and_desktop_ops.py`) | Dictation shield (`"type the words open Chrome in Notepad"`) verified |
| 12 | Change brightness and verify actual value | **Pass** (`test_hardware_and_chrome_tabs.py`) | **`get_brightness()` live-verified at `50%` on Windows 11 host**; set/verify tested with mocks (not mutated unprompted) |
| 13 | Toggle Wi-Fi and Bluetooth where supported | **Pass** (`test_hardware_and_chrome_tabs.py`) | **Both `On` live-verified via WinRT Radio on Windows 11 host**; off-confirmation & mismatch tested with mocks |
| 14 | Execute multiple sequential commands | **Pass** (`test_ast_planner.py`) | Deterministic AST topological stage order + per-node error isolation verified |
| 15 | Recover when an app changes interface | **Pass** (`test_tier3_local_brain.py`, `test_hardware_and_chrome_tabs.py`) | UIA -> OCR fallback, `Esc` menu cleanup, `ActionLedger` verification, and mismatch refusals verified |
