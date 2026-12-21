"""Tests for Phase 8: Long-Term Memory, Personalisation, Workflow Learning & Routines."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from thezero.memory_store import MemoryStore
from thezero.routine_store import RoutineStore


def test_preferences_restart_persistence_dedup_and_version_supersession(tmp_path: Path):
    db = tmp_path / "mem.sqlite"
    ms = MemoryStore(db)
    # 1. Save explicit preference
    r1 = ms.remember("Preferred browser is Chrome", fact_key="preferred_browser", category="preference")
    assert r1["status"] == "active" and r1["version"] == 1
    # Duplicate detection
    dup = ms.remember("Preferred browser is Chrome", fact_key="preferred_browser", category="preference")
    assert dup["status"] == "duplicate" and dup["id"] == r1["id"]

    # 2. Restart persistence (new MemoryStore instance on same DB)
    ms.close()
    ms2 = MemoryStore(db)
    try:
        hits = ms2.search("browser", category="preference")
        assert len(hits) == 1 and "Chrome" in hits[0]["content"]

        # 3. Correct preference -> supersedes v1 and bumps to v2
        r2 = ms2.remember("Preferred browser is Edge", fact_key="preferred_browser", category="preference")
        assert r2["status"] == "active" and r2["version"] == 2
        active = ms2.search("browser", category="preference")
        assert len(active) == 1 and "Edge" in active[0]["content"]
        hist = ms2.history_for("preferred_browser")
        assert len(hist) == 2 and hist[0]["status"] == "superseded" and hist[1]["status"] == "active"
    finally:
        ms2.close()


def test_project_context_confidence_ttl_edit_delete_clear_and_export(tmp_path: Path):
    ms = MemoryStore(tmp_path / "mem.sqlite")
    try:
        # 4. Change project directory
        ms.remember("TheZero project lives at C:\\old\\thezero", fact_key="project_dir", category="project")
        ms.remember("TheZero project lives at D:\\dev\\thezero", fact_key="project_dir", category="project")
        proj = ms.search("thezero", category="project", min_confidence=0.8)
        assert len(proj) == 1 and "D:\\dev\\thezero" in proj[0]["content"]

        # Low-confidence memory filtered out by threshold
        ms.remember("Maybe user likes purple theme", category="preference", confidence=0.3)
        assert not ms.search("purple", min_confidence=0.7)

        # Secrets refused completely
        sec = ms.remember("my password is SuperSecretPassword99", category="fact")
        assert sec["status"] == "refused_sensitive"
        sec2 = ms.remember("sk-1234567890abcdefghijklmnop", category="fact")
        assert sec2["status"] == "refused_sensitive"

        # Edit & verify
        mid = proj[0]["id"]
        ed = ms.edit(mid, "TheZero project lives at D:\\gsoc\\thezero")
        assert ed["status"] == "updated" and ed["version"] == 3
        assert "D:\\gsoc\\thezero" in ms.search("thezero")[0]["content"]

        # TTL expiration
        ms.remember("temporary note alpha", category="conversation", ttl_s=1.0)
        time.sleep(1.05)
        assert not ms.search("temporary note alpha")

        # Export
        exp = ms.export_all()
        assert any("D:\\gsoc\\thezero" in e["content"] for e in exp)

        # Delete single & verify purged from active retrieval
        assert ms.forget(mid) == 1
        assert not ms.search("gsoc")

        # Clear category (includes expired conversation row) & clear all
        ms.remember("pref one", category="preference")
        ms.remember("conv one", category="conversation")
        assert ms.clear_category("conversation") >= 1
        assert ms.list_active(category="conversation") == []
        assert ms.clear_all() >= 1
        assert ms.list_active() == []
    finally:
        ms.close()


def test_workflow_learning_suggestions_toggle_and_concurrent_access(tmp_path: Path):
    db = tmp_path / "mem.sqlite"
    ms = MemoryStore(db)
    try:
        assert ms.suggestions_enabled() is True
        for _ in range(3):
            ms.record_episode(["open vscode", "open terminal", "start dev server"], app="vscode")
        sugs = ms.suggest_routines(min_count=3)
        assert len(sugs) == 1 and sugs[0]["count"] == 3

        # Disable suggestions & verify persisted across restart
        ms.set_suggestions_enabled(False)
        assert ms.suggest_routines(min_count=3) == []
    finally:
        ms.close()

    ms2 = MemoryStore(db)
    try:
        assert ms2.suggestions_enabled() is False

        # Concurrent reads & writes
        errors: list[Exception] = []

        def writer(wid: int) -> None:
            try:
                for i in range(20):
                    ms2.remember(f"fact {wid}-{i}", fact_key=f"k_{wid}_{i}", category="episodic")
            except Exception as exc:
                errors.append(exc)

        def reader() -> None:
            try:
                for _ in range(25):
                    ms2.search("fact")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(3)] + [threading.Thread(target=reader) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        assert not errors
    finally:
        ms2.close()


def test_routine_create_edit_rename_pause_and_parameter_resolution(tmp_path: Path):
    rs = RoutineStore(tmp_path / "rt.sqlite")
    saved = rs.save(
        "Start Dev",
        ["open vscode", "open {dir}", "run npm run dev"],
        description="Launch project dev environment",
        trigger_phrase="start dev",
        required_apps=["vscode", "terminal"],
        params=["dir"],
        verify_hint="server responds on localhost",
    )
    assert saved["status"] == "saved" and saved["params"] == ["dir"]
    steps = rs.resolve_steps("start dev", {"dir": "D:\\dev\\thezero"})
    assert steps == ["open vscode", "open D:\\dev\\thezero", "run npm run dev"]

    # Pause blocks execution resolution
    assert rs.set_paused("start dev", True)
    assert rs.resolve_steps("start dev", {"dir": "x"}) == []
    assert rs.set_paused("start dev", False)

    # Rename & edit
    assert rs.rename("start dev", "dev setup")
    ed = rs.edit("dev setup", description="Updated dev setup", steps=["open vscode", "open {dir}"])
    assert ed and ed["description"] == "Updated dev setup" and len(ed["steps"]) == 2
    assert rs.delete("dev setup") == 1
