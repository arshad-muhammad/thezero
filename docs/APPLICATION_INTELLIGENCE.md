# TheZero — Universal Application Intelligence & Deep Integration (Phase 5)

`src/thezero/apps/` adds a modular application adapter framework and capability registry that selects the best verified interaction method per application while reusing all Phase 1–4 modules (`act/chrome.py`, `act/browser_tabs.py`, `act/browser_results.py`, `act/explorer.py`, `act/app_launch.py`, `act/windows_uia.py`, `act/windows_layout.py`).

## 1. Architecture & Method Precedence

Each adapter implements `AppAdapter` (`src/thezero/apps/base.py`):
- `matches(identity)` — matches `AppIdentity` (`app_id`, `display_name`, `exe_name`, `exe_path`, `window_title`, `hwnd`, `pid`, `version`, `browser_kind`, `automation_interfaces`).
- `capability()` — returns `AppCapability` (`adapter_available`, `supported_operations`, `preferred_method`, `required_permissions`, `connection_state`, `verification_support`, `known_limitations`).
- `inspect_state(identity)` — cached point-in-time `AppState` (TTL `2.0s`, invalidated on mutation or window close).
- `execute(operation, params, identity)` — returns structured `AppActionResult`; `ApplicationRegistry.execute()` isolates all adapter exceptions so failures never corrupt task state.

Preferred method order: **API / COM / Filesystem → Protocol (CDP) → UIA → Shortcuts → OCR fallback**.

## 2. Live Windows 11 Capability Registry Snapshot

Generated directly from `build_default_registry().capabilities_report()` on this machine:

| App ID | Available | State | Preferred | Key Supported Operations |
| :--- | :---: | :---: | :---: | :--- |
| `chrome` | Yes | `available` | `protocol` | `list_tabs`, `switch_tab`, `new_tab`, `close_tab`, `pin_tab`, `unpin_tab`, `mute_tab`, `unmute_tab`, `identify_results`, `open_result`, `open_url`, `read_downloads`, `read_bookmarks`, `list_profiles`, `select_profile`, `inspect_page` |
| `edge` | Yes | `available` | `protocol` | Same as Chrome minus Chrome-only `list_profiles`/`select_profile` |
| `firefox` | **No** | `unavailable` | `uia` | Not installed on host; Chromium bookmark/profile ops excluded |
| `explorer` | Yes | `available` | `filesystem` | `navigate`, `list_dir`, `create_folder`, `create_file`, `rename`, `copy`, `move`, `search`, `metadata`, `compress_zip`, `extract_zip` |
| `vscode` | Yes | `available` | `filesystem` | `inspect_workspace`, `list_files`, `create_file`, `read_file`, `edit_file`, `open_file`, `open_terminal`, `switch_tab`, `save` |
| `terminal` | Yes | `available` | `api` | `run_command` (destructive guard + timeout), `new_tab`, `inspect_terminal` |
| `notepad` | Yes | `available` | `filesystem` | `type_text`, `create_document`, `read_document`, `replace_text` |
| `excel` | Yes | `available` | `api` | `create_workbook`, `read_workbook`, `list_sheets` (`win32com` Excel COM + stdlib `.csv` fallback) |
| `word` | Yes | `available` | `api` | `create_document`, `read_document`, `find_text` (`win32com` Word COM) |
| `powerpoint` | Yes | `available` | `api` | `create_presentation` (`win32com` PowerPoint COM) |
| `outlook` | **No** | `unavailable` | `none` | `Outlook.Application` COM not registered on host; honestly reports `[]` |

## 3. Safety & Privacy Boundaries
- **Home-directory containment (`ensure_safe_home_path`)**: blocks filesystem traversal outside `Path.home()` and refuses `.ssh`, `.aws`, `.gnupg`, `.env`, `secrets.json`, `keys.json`.
- **Overwrite & zip-slip guards**: refuses overwriting existing files without `confirm=True`; blocks zip members escaping destination folder.
- **Browser privacy**: `read_bookmarks` reads only the Chromium `Bookmarks` JSON; never touches cookies, saved passwords, or private browsing data. `open_url` allows only `http://` and `https://`.
- **Terminal safeguard**: blocks destructive commands (`rm -rf`, `rmdir /s`, `del /s`, `format`, `Remove-Item -Recurse`, `reg delete`, `shutdown`, `git push --force`, etc.) unless `confirmed=True`, with bounded timeouts (`<= 30s`).

## 4. Verification Results

- **Automated & integration suite (`test_app_intelligence.py` + Phases 2–3):** `20 passed in 3.62s` (exit code `0`)
  - Live Windows checks verified: `notepad.exe` Win32 file-version lookup, `TerminalAdapter.execute("run_command", {"command": "Write-Output 'THEZERO_OK'"})` returning `ok=True, verified=True`, real capability discovery across 11 adapters, and `DesktopOperator.apps` wiring.
  - Filesystem & cross-app workflows verified in isolated `tmp_path`: Explorer full CRUD + zip/extract + zip-slip rejection + sensitive-path block; VS Code workspace title parsing + README create/edit/read; Notepad create/replace; Chrome search results → Excel `.csv` comparison → verified readback; adapter exception isolation.

## 5. Known Limitations
- **Interactive GUI sessions**: live Chrome/Edge tab actions, File Explorer visible sidebar clicks, and Notepad UI typing require an open user desktop session; this automated command session runs in an isolated window station.
- **Office COM in headless sessions**: `Excel.Application`, `Word.Application`, and `PowerPoint.Application` ProgIDs are registered and `pywin32` is installed, but COM launching was not mutated unprompted in this headless station (`openpyxl`/`docx`/`pptx` are not installed; `.csv` fallback is always available for spreadsheets).
- **VS Code live diagnostics**: inline Problems/language-server diagnostics require a future VS Code extension bridge.
- **Browser history**: direct Chromium SQLite `History` reading is intentionally deferred because the database is locked while browsers run and contains sensitive browsing traces.
