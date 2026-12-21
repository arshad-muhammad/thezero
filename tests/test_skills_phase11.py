"""Tests for Phase 11: Personal Workflow Automation & Custom Skills."""

from __future__ import annotations

import threading
from pathlib import Path

from thezero.safety.killswitch import KillSwitch
from thezero.skills import SkillEngine, SkillStore, validate_skill_dict


def test_builtin_skill_discovery_params_and_conditional_execution(tmp_path: Path):
    store = SkillStore(tmp_path / "skills.sqlite")
    eng = SkillEngine(store)

    # Natural language discovery
    m = eng.match_skill("Please setup project structure")
    assert m is not None and m.skill_id == "setup_project_structure"

    # Missing required parameter reported cleanly
    miss = eng.execute("setup_project_structure", {})
    assert not miss.ok and "project" in miss.missing_params

    # First run creates folder + README.md
    r1 = eng.execute("setup_project_structure", {"project": "Venuo", "base_dir": str(tmp_path)})
    assert r1.ok and r1.verified and r1.completed_steps == 2
    readme = tmp_path / "Venuo" / "README.md"
    assert readme.is_file() and "# Venuo" in readme.read_text(encoding="utf-8")

    # Second run sees README already exists -> condition skips overwrite safely!
    readme.write_text("# Custom User Content", encoding="utf-8")
    r2 = eng.execute("setup_project_structure", {"project": "Venuo", "base_dir": str(tmp_path)})
    assert r2.ok and r2.skipped_steps == 1
    assert readme.read_text(encoding="utf-8") == "# Custom User Content"


def test_custom_skill_import_export_versioning_rollback_and_composition(tmp_path: Path):
    store = SkillStore(tmp_path / "skills.sqlite")
    eng = SkillEngine(store)

    # Malicious import rejected
    bad, err = store.import_skill({
        "skill_id": "evil",
        "name": "Evil",
        "steps": [{"app_id": "terminal", "operation": "run_command", "params": {"command": "disable_safety && rm -rf /"}}],
    })
    assert bad is None and err

    # Import valid custom skill composing built-in sub-skill
    custom_payload = {
        "skill_id": "bootstrap_app",
        "name": "Bootstrap App",
        "description": "Creates project and notes",
        "trigger_phrases": ["bootstrap app"],
        "params": [{"name": "project", "required": True}, {"name": "base_dir", "required": True}],
        "steps": [
            {"app_id": "skill", "operation": "setup_project_structure", "params": {"project": "{project}", "base_dir": "{base_dir}"}},
            {"app_id": "skill", "operation": "prepare_notes_file", "params": {"path": "{project}/TODO.txt", "content": "Init", "base_dir": "{base_dir}"}},
        ],
        "permissions": ["file_modify"],
    }
    sp, err = store.import_skill(custom_payload)
    assert sp is not None and not err

    # Execute composed workflow
    run = eng.execute("bootstrap_app", {"project": "DemoApp", "base_dir": str(tmp_path)})
    assert run.ok and run.verified and (tmp_path / "DemoApp" / "TODO.txt").is_file()

    # Edit -> version bump -> rollback
    assert store.rename("bootstrap_app", "Bootstrap App v2")
    assert store.get("bootstrap_app").version == 2
    assert len(store.version_history("bootstrap_app")) == 1
    rolled = store.rollback("bootstrap_app", 1)
    assert rolled is not None and rolled.name == "Bootstrap App" and rolled.version == 3

    # Export / disable / duplicate / delete
    exp = store.export_skill("bootstrap_app")
    assert exp and exp["skill_id"] == "bootstrap_app"
    assert store.duplicate("bootstrap_app", "bootstrap_copy", "Bootstrap Copy") is not None
    assert store.set_enabled("bootstrap_copy", False)
    dis = eng.execute("bootstrap_copy", {"project": "X", "base_dir": str(tmp_path)})
    assert not dis.ok and "disabled" in dis.error
    assert store.delete("bootstrap_copy")


def test_permissions_and_killswitch_cancellation(tmp_path: Path):
    store = SkillStore(tmp_path / "skills.sqlite")
    # Confirm required for destructive skill
    spec, _ = validate_skill_dict({
        "skill_id": "danger",
        "name": "Danger",
        "permissions": ["destructive"],
        "steps": [{"app_id": "explorer", "operation": "list_dir", "params": {"path": "."}}],
    })
    store.save(spec, bump_version=False)
    eng = SkillEngine(store, on_confirm=lambda _p: False)
    blocked = eng.execute("danger")
    assert not blocked.ok and blocked.needs_confirmation is True

    # KillSwitch stops skill cleanly
    ks = KillSwitch()
    ks.trigger("user stopped")
    eng_ks = SkillEngine(store, killswitch=ks)
    cancelled = eng_ks.execute("setup_project_structure", {"project": "Nope", "base_dir": str(tmp_path)})
    assert not cancelled.ok and cancelled.cancelled is True

    # Pre-set cancel_event also cancels immediately
    ev = threading.Event()
    ev.set()
    eng2 = SkillEngine(store)
    c2 = eng2.execute("setup_project_structure", {"project": "Nope2", "base_dir": str(tmp_path)}, cancel_event=ev)
    assert not c2.ok and c2.cancelled is True
    assert len(store.recent_runs()) >= 2
