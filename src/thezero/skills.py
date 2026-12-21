"""Phase 11: Personal Workflow Automation & Custom Skills Framework.

Integrates directly with TheZero's existing layers (no duplicate automation engine):
- Phase 5 `apps.ApplicationRegistry` executes every application step.
- Phase 8 `memory_store.MemoryStore` resolves user preferences/project paths & suggests skills.
- Phase 6 `safety.killswitch.KillSwitch` & `diagnostics.DiagnosticsHub` enforce cancellation & observability.
- SQLite stores version history (with rollback) and skill execution history.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from .apps import ApplicationRegistry, build_default_registry
from .diagnostics import DiagnosticsHub, global_diagnostics
from .safety.killswitch import KillSwitch

_VALID_PERMISSIONS = frozenset(
    {"read_only", "non_destructive", "file_modify", "external_comm", "admin", "destructive"}
)
_CONFIRM_PERMISSIONS = frozenset({"external_comm", "admin", "destructive"})
_FORBIDDEN_PATTERNS = re.compile(
    r"(?:\bkillswitch\b|\bdisable[_ ]?safety\b|\brm\s+-rf\s+/|\bformat\s+c:|\breg\s+delete\s+hklm)",
    re.I,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS skills (
    skill_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    category TEXT DEFAULT 'custom',
    spec_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    builtin INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    spec_json TEXT NOT NULL,
    saved_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sv_skill ON skill_versions(skill_id, version);
CREATE TABLE IF NOT EXISTS skill_runs (
    run_id TEXT PRIMARY KEY,
    skill_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    completed_steps INTEGER NOT NULL,
    total_steps INTEGER NOT NULL,
    error TEXT DEFAULT '',
    ran_at REAL NOT NULL
);
"""


@dataclass(frozen=True)
class SkillParam:
    name: str
    kind: str = "text"  # text | path | app | date
    required: bool = True
    default: str = ""
    description: str = ""


@dataclass(frozen=True)
class SkillStep:
    step_id: str
    app_id: str  # ApplicationRegistry app_id, or "skill" for sub-skill composition
    operation: str
    params: dict[str, Any] = field(default_factory=dict)
    condition: str = ""  # "" | "if_missing:<path>" | "if_exists:<path>"
    on_fail: str = "stop"  # stop | skip
    permission: str = "read_only"


@dataclass(frozen=True)
class SkillSpec:
    skill_id: str
    name: str
    description: str
    version: int = 1
    category: str = "custom"
    trigger_phrases: tuple[str, ...] = ()
    params: tuple[SkillParam, ...] = ()
    steps: tuple[SkillStep, ...] = ()
    required_apps: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ("read_only",)
    enabled: bool = True
    builtin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "category": self.category,
            "trigger_phrases": list(self.trigger_phrases),
            "params": [asdict(p) for p in self.params],
            "steps": [asdict(s) for s in self.steps],
            "required_apps": list(self.required_apps),
            "permissions": list(self.permissions),
            "enabled": self.enabled,
            "builtin": self.builtin,
        }


@dataclass(frozen=True)
class SkillRunResult:
    ok: bool
    verified: bool
    skill_id: str
    version: int
    completed_steps: int
    total_steps: int
    skipped_steps: int = 0
    step_results: tuple[dict[str, Any], ...] = ()
    missing_params: tuple[str, ...] = ()
    needs_confirmation: bool = False
    cancelled: bool = False
    duplicate_skipped: bool = False
    error: str = ""


def validate_skill_dict(data: dict[str, Any]) -> tuple[SkillSpec | None, str]:
    """Validate an external/imported skill definition for schema & security."""
    if not isinstance(data, dict):
        return None, "skill definition must be an object"
    raw_text = json.dumps(data)
    if _FORBIDDEN_PATTERNS.search(raw_text):
        return None, "rejected skill containing forbidden safety-bypass or unrestricted destructive pattern"
    sid = str(data.get("skill_id") or "").strip().lower()
    name = str(data.get("name") or "").strip()
    if not sid or not name or not re.match(r"^[a-z0-9_\-]+$", sid):
        return None, "invalid skill_id or name"
    perms = tuple(str(p).lower() for p in (data.get("permissions") or ["read_only"]))
    if any(p not in _VALID_PERMISSIONS for p in perms):
        return None, f"invalid permission in {perms}"
    steps_raw = data.get("steps") or []
    if not isinstance(steps_raw, list) or not steps_raw:
        return None, "skill must declare at least one step"
    steps: list[SkillStep] = []
    for i, s in enumerate(steps_raw, 1):
        if not isinstance(s, dict) or not s.get("app_id") or not s.get("operation"):
            return None, f"step #{i} missing app_id or operation"
        sp = str(s.get("permission") or "read_only").lower()
        if sp not in _VALID_PERMISSIONS:
            return None, f"step #{i} has invalid permission {sp!r}"
        steps.append(
            SkillStep(
                step_id=str(s.get("step_id") or f"s{i}"),
                app_id=str(s["app_id"]).strip().lower(),
                operation=str(s["operation"]).strip().lower(),
                params=dict(s.get("params") or {}),
                condition=str(s.get("condition") or ""),
                on_fail=str(s.get("on_fail") or "stop").lower(),
                permission=sp,
            )
        )
    params = tuple(
        SkillParam(
            name=str(p["name"]),
            kind=str(p.get("kind") or "text"),
            required=bool(p.get("required", True)),
            default=str(p.get("default") or ""),
            description=str(p.get("description") or ""),
        )
        for p in (data.get("params") or [])
        if isinstance(p, dict) and p.get("name")
    )
    spec = SkillSpec(
        skill_id=sid,
        name=name,
        description=str(data.get("description") or ""),
        version=max(1, int(data.get("version") or 1)),
        category=str(data.get("category") or "custom"),
        trigger_phrases=tuple(str(t) for t in (data.get("trigger_phrases") or [])),
        params=params,
        steps=tuple(steps),
        required_apps=tuple(str(a).lower() for a in (data.get("required_apps") or [])),
        permissions=perms,
        enabled=bool(data.get("enabled", True)),
        builtin=bool(data.get("builtin", False)),
    )
    return spec, ""


def _render_obj(obj: Any, values: dict[str, Any]) -> Any:
    if isinstance(obj, str):
        out = obj
        for k, v in values.items():
            if not isinstance(v, (list, dict)):
                out = out.replace("{" + k + "}", str(v))
        return out
    if isinstance(obj, dict):
        return {k: _render_obj(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_render_obj(x, values) for x in obj]
    return obj


def _builtin_skills() -> list[SkillSpec]:
    """Only register operations actually implemented & tested in Phase 5 adapters."""
    return [
        SkillSpec(
            skill_id="setup_project_structure",
            name="Setup Project Structure",
            description="Create a project folder and README.md inside your projects directory (skips overwrite if present).",
            category="development",
            trigger_phrases=("create project structure", "prepare project", "setup project"),
            params=(
                SkillParam("project", kind="text", required=True, description="Project folder name"),
                SkillParam("base_dir", kind="path", required=False, default="", description="Optional root directory"),
            ),
            steps=(
                SkillStep("mkdir", "explorer", "create_folder", {"path": "{project}", "base_dir": "{base_dir}"}, permission="file_modify"),
                SkillStep(
                    "readme",
                    "vscode",
                    "create_file",
                    {"path": "{project}/README.md", "content": "# {project}\n", "base_dir": "{base_dir}"},
                    condition="if_missing:{base_dir}/{project}/README.md",
                    permission="file_modify",
                ),
            ),
            required_apps=("explorer", "vscode"),
            permissions=("file_modify",),
            builtin=True,
        ),
        SkillSpec(
            skill_id="prepare_notes_file",
            name="Prepare Notes File",
            description="Create a plain text notes file safely inside the user's home directory.",
            category="productivity",
            trigger_phrases=("prepare notes", "create notes file"),
            params=(
                SkillParam("path", kind="path", required=True, description="Relative path inside home folder"),
                SkillParam("content", kind="text", required=False, default="", description="Initial content"),
                SkillParam("base_dir", kind="path", required=False, default="", description="Optional root directory"),
            ),
            steps=(
                SkillStep("write", "notepad", "create_document", {"path": "{path}", "content": "{content}", "base_dir": "{base_dir}"}, permission="file_modify"),
            ),
            required_apps=("notepad",),
            permissions=("file_modify",),
            builtin=True,
        ),
    ]


class SkillStore:
    """SQLite-persisted custom skills store with full version history & rollback."""

    def __init__(self, path: Path) -> None:
        self.path = path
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

    def save(self, spec: SkillSpec, *, bump_version: bool = True) -> SkillSpec:
        now = time.time()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT version, spec_json FROM skills WHERE skill_id = ?", (spec.skill_id,)).fetchone()
            ver = spec.version
            if existing is not None:
                if bump_version:
                    ver = int(existing["version"]) + 1
                conn.execute(
                    "INSERT INTO skill_versions (skill_id, version, spec_json, saved_at) VALUES (?, ?, ?, ?)",
                    (spec.skill_id, int(existing["version"]), str(existing["spec_json"]), now),
                )
            updated = replace(spec, version=ver)
            conn.execute(
                "INSERT INTO skills (skill_id, name, description, version, category, spec_json, enabled, builtin, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(skill_id) DO UPDATE SET name=excluded.name, description=excluded.description, "
                "version=excluded.version, category=excluded.category, spec_json=excluded.spec_json, "
                "enabled=excluded.enabled, updated_at=excluded.updated_at",
                (
                    updated.skill_id,
                    updated.name,
                    updated.description,
                    updated.version,
                    updated.category,
                    json.dumps(updated.to_dict()),
                    1 if updated.enabled else 0,
                    1 if updated.builtin else 0,
                    now,
                ),
            )
            return updated

    def get(self, skill_id: str) -> SkillSpec | None:
        key = (skill_id or "").strip().lower()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT spec_json FROM skills WHERE skill_id = ?", (key,)).fetchone()
        if row is None:
            return None
        spec, _err = validate_skill_dict(json.loads(str(row["spec_json"])))
        return spec

    def list_all(self) -> list[SkillSpec]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT spec_json FROM skills ORDER BY name ASC").fetchall()
        out: list[SkillSpec] = []
        for r in rows:
            sp, _err = validate_skill_dict(json.loads(str(r["spec_json"])))
            if sp is not None:
                out.append(sp)
        return out

    def set_enabled(self, skill_id: str, enabled: bool) -> bool:
        sp = self.get(skill_id)
        if sp is None:
            return False
        self.save(replace(sp, enabled=bool(enabled)), bump_version=False)
        return True

    def rename(self, skill_id: str, new_name: str) -> bool:
        sp = self.get(skill_id)
        if sp is None or not new_name.strip():
            return False
        self.save(replace(sp, name=new_name.strip()), bump_version=True)
        return True

    def duplicate(self, skill_id: str, new_id: str, new_name: str) -> SkillSpec | None:
        sp = self.get(skill_id)
        if sp is None:
            return None
        copy = replace(sp, skill_id=new_id.strip().lower(), name=new_name.strip(), version=1, builtin=False)
        return self.save(copy, bump_version=False)

    def delete(self, skill_id: str) -> bool:
        key = (skill_id or "").strip().lower()
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM skills WHERE skill_id = ?", (key,))
            return cur.rowcount > 0

    def version_history(self, skill_id: str) -> list[dict[str, Any]]:
        key = (skill_id or "").strip().lower()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT version, saved_at, spec_json FROM skill_versions WHERE skill_id = ? ORDER BY version DESC",
                (key,),
            ).fetchall()
        return [{"version": int(r["version"]), "saved_at": float(r["saved_at"])} for r in rows]

    def rollback(self, skill_id: str, target_version: int) -> SkillSpec | None:
        key = (skill_id or "").strip().lower()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT spec_json FROM skill_versions WHERE skill_id = ? AND version = ? ORDER BY id DESC LIMIT 1",
                (key, int(target_version)),
            ).fetchone()
        if row is None:
            return None
        old_spec, _err = validate_skill_dict(json.loads(str(row["spec_json"])))
        if old_spec is None:
            return None
        return self.save(old_spec, bump_version=True)

    def export_skill(self, skill_id: str) -> dict[str, Any] | None:
        sp = self.get(skill_id)
        return sp.to_dict() if sp is not None else None

    def import_skill(self, payload: dict[str, Any]) -> tuple[SkillSpec | None, str]:
        spec, err = validate_skill_dict(payload)
        if spec is None:
            return None, err
        return self.save(replace(spec, builtin=False), bump_version=False), ""

    def record_run(self, res: SkillRunResult) -> None:
        status = "cancelled" if res.cancelled else ("ok" if res.ok else "failed")
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO skill_runs (run_id, skill_id, version, status, completed_steps, total_steps, error, ran_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (f"sr_{uuid.uuid4().hex[:8]}", res.skill_id, res.version, status, res.completed_steps, res.total_steps, res.error[:200], time.time()),
            )

    def recent_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, skill_id, version, status, completed_steps, total_steps, error, ran_at "
                "FROM skill_runs ORDER BY ran_at DESC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
        return [dict(r) for r in rows]


class SkillEngine:
    """Discovers, validates, composes, and executes reusable skills over `ApplicationRegistry`."""

    def __init__(
        self,
        store: SkillStore,
        *,
        registry: ApplicationRegistry | None = None,
        killswitch: KillSwitch | None = None,
        diagnostics: DiagnosticsHub | None = None,
        on_confirm: Callable[[str], bool] | None = None,
        seed_builtins: bool = True,
    ) -> None:
        self.store = store
        self.registry = registry or build_default_registry()
        self.killswitch = killswitch or KillSwitch()
        self.diagnostics = diagnostics or global_diagnostics()
        self.on_confirm = on_confirm
        self._inflight_lock = threading.Lock()
        self._inflight: set[str] = set()
        if seed_builtins:
            for sp in _builtin_skills():
                if self.store.get(sp.skill_id) is None:
                    self.store.save(sp, bump_version=False)

    def match_skill(self, text: str) -> SkillSpec | None:
        low = (text or "").strip().lower()
        if not low:
            return None
        q_tokens = set(re.findall(r"[a-z0-9]+", low))
        best: tuple[float, SkillSpec] | None = None
        for sp in self.store.list_all():
            if not sp.enabled:
                continue
            score = 0.0
            for trig in sp.trigger_phrases:
                tl = trig.lower()
                if tl in low:
                    score = max(score, 1.0)
                else:
                    t_toks = set(re.findall(r"[a-z0-9]+", tl))
                    if t_toks:
                        score = max(score, len(q_tokens & t_toks) / len(t_toks) * 0.85)
            if sp.name.lower() in low:
                score = max(score, 0.95)
            if score >= 0.6 and (best is None or score > best[0]):
                best = (score, sp)
        return best[1] if best is not None else None

    def _eval_condition(self, cond: str) -> bool:
        if not cond:
            return True
        if cond.startswith("if_missing:"):
            return not Path(cond.split(":", 1)[1]).exists()
        if cond.startswith("if_exists:"):
            return Path(cond.split(":", 1)[1]).exists()
        return True

    def execute(
        self,
        skill_id: str,
        params: dict[str, Any] | None = None,
        *,
        cancel_event: threading.Event | None = None,
        _depth: int = 0,
    ) -> SkillRunResult:
        if _depth > 4:
            return SkillRunResult(False, False, skill_id, 0, 0, 0, error="sub-skill recursion depth exceeded")
        spec = self.store.get(skill_id)
        if spec is None:
            return SkillRunResult(False, False, skill_id, 0, 0, 0, error=f"skill {skill_id!r} not found")
        if not spec.enabled:
            return SkillRunResult(False, False, spec.skill_id, spec.version, 0, len(spec.steps), error=f"skill {spec.name!r} is disabled")

        # Duplicate in-flight protection
        run_key = f"{spec.skill_id}:{json.dumps(params or {}, sort_keys=True, default=str)[:80]}"
        with self._inflight_lock:
            if run_key in self._inflight:
                return SkillRunResult(True, True, spec.skill_id, spec.version, 0, len(spec.steps), duplicate_skipped=True)
            self._inflight.add(run_key)

        try:
            # Parameter resolution & missing-required check
            resolved: dict[str, Any] = dict(params or {})
            missing: list[str] = []
            for p in spec.params:
                if p.name not in resolved or resolved[p.name] in (None, ""):
                    if p.default:
                        resolved[p.name] = p.default
                    elif p.required:
                        missing.append(p.name)
            if missing:
                return SkillRunResult(False, False, spec.skill_id, spec.version, 0, len(spec.steps), missing_params=tuple(missing), error=f"missing required parameters: {', '.join(missing)}")

            # Permission check
            needs_confirm = any(pm in _CONFIRM_PERMISSIONS for pm in spec.permissions) or any(
                st.permission in _CONFIRM_PERMISSIONS for st in spec.steps
            )
            if needs_confirm and (self.on_confirm is None or not self.on_confirm(f"Allow skill {spec.name!r} ({', '.join(spec.permissions)})?")):
                res = SkillRunResult(False, False, spec.skill_id, spec.version, 0, len(spec.steps), needs_confirmation=True, error="permission confirmation required")
                self.store.record_run(res)
                return res

            # Execute steps via Phase 5 ApplicationRegistry (or compose sub-skills)
            results: list[dict[str, Any]] = []
            completed = 0
            skipped = 0
            all_verified = True
            for step in spec.steps:
                if self.killswitch.stopped or (cancel_event is not None and cancel_event.is_set()):
                    res = SkillRunResult(False, False, spec.skill_id, spec.version, completed, len(spec.steps), skipped, tuple(results), cancelled=True, error="cancelled")
                    self.store.record_run(res)
                    return res

                rendered_cond = _render_obj(step.condition, resolved)
                if not self._eval_condition(rendered_cond):
                    skipped += 1
                    results.append({"step_id": step.step_id, "status": "skipped", "condition": rendered_cond})
                    continue

                rendered_params = _render_obj(step.params, resolved)
                # Drop empty optional base_dir so adapter defaults to Path.home()
                if rendered_params.get("base_dir") == "":
                    rendered_params.pop("base_dir", None)

                if step.app_id == "skill":
                    sub = self.execute(step.operation, rendered_params, cancel_event=cancel_event, _depth=_depth + 1)
                    ok, ver, err = sub.ok, sub.verified, sub.error
                    results.append({"step_id": step.step_id, "sub_skill": step.operation, "ok": ok, "verified": ver, "error": err})
                else:
                    out = self.registry.execute(step.app_id, step.operation, rendered_params)
                    ok, ver, err = out.ok, out.verified, out.error
                    results.append({"step_id": step.step_id, "app_id": step.app_id, "operation": step.operation, "ok": ok, "verified": ver, "error": err})

                if not ok:
                    if step.on_fail == "skip":
                        skipped += 1
                        all_verified = False
                        continue
                    res = SkillRunResult(False, False, spec.skill_id, spec.version, completed, len(spec.steps), skipped, tuple(results), error=err or f"step {step.step_id} failed")
                    self.store.record_run(res)
                    return res
                if not ver:
                    all_verified = False
                completed += 1

            res = SkillRunResult(True, all_verified, spec.skill_id, spec.version, completed, len(spec.steps), skipped, tuple(results))
            self.store.record_run(res)
            self.diagnostics.record(kind="task", name=f"skill:{spec.skill_id}", status="verified" if all_verified else "ok", verified=all_verified)
            return res
        finally:
            with self._inflight_lock:
                self._inflight.discard(run_key)
