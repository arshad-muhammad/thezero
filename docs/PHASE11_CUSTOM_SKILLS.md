# TheZero — Phase 11: Personal Workflow Automation & Custom Skills

`src/thezero/skills.py` provides an extensible, SQLite-versioned custom skills framework built directly over Phase 5 `ApplicationRegistry`, Phase 6 `KillSwitch`/`DiagnosticsHub`, and the Control Center (`src/thezero/desktop/app.py`).

## 1. Architecture
- **`SkillSpec` / `SkillParam` / `SkillStep`**: structured skill definition supporting triggers, typed required/optional parameters, app steps, sub-skill composition (`app_id="skill"`), safe conditions (`if_missing:<path>`, `if_exists:<path>`), `on_fail` (`stop|skip`), and permission classes (`read_only`, `non_destructive`, `file_modify`, `external_comm`, `admin`, `destructive`).
- **`SkillStore` (SQLite)**: persists skills, full version history (`skill_versions` with `rollback()`), and run history (`skill_runs`). Supports `save`, `get`, `list_all`, `rename`, `duplicate`, `set_enabled`, `delete`, `export_skill`, and security-validated `import_skill`.
- **`SkillEngine`**: natural-language `match_skill()`, parameter validation (`missing_params`), in-flight duplicate suppression, permission confirmation gate, `KillSwitch`/event cancellation, step verification, and built-in verified skills (`setup_project_structure`, `prepare_notes_file`).
- **Control Center endpoints**: `GET /api/skills`, `POST /api/skills`, `POST /api/skills/toggle`, `POST /api/skills/delete`.

## 2. Security
- `validate_skill_dict()` rejects skills containing safety-bypass or unrestricted destructive patterns (`killswitch`, `disable_safety`, `rm -rf /`, `format c:`, `reg delete hklm`).
- `external_comm`, `admin`, and `destructive` permissions require explicit `on_confirm`.
- Skills cannot bypass `KillSwitch` or `ensure_safe_home_path()`.

## 3. Known Limitations
- **Visual drag-and-drop builder UI**: backend CRUD, versioning, rollback, import/export, and Control Center HTTP routes are implemented; a rich visual drag-and-drop HTML editor inside the Control Center page is future UI polish.
- **Action recorder**: explicit opt-in desktop interaction recording into `SkillSpec` steps is deferred to keep keyboard/privacy boundaries strict.
