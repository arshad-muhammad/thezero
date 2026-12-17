"""Tests for the redesigned FloatingOverlay companion UI, motion engine, and interactions."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def shared_overlay(tmp_path_factory):
    from thezero.desktop import overlay as ov_mod
    from thezero.desktop import secrets

    d = tmp_path_factory.mktemp("overlay")
    mp = pytest.MonkeyPatch()
    mp.setattr(secrets, "_state_dir", lambda: d)
    secrets.save_settings({"provider": "fake:demo", "decider": "local", "mode": "dry-run"})
    ov = ov_mod.FloatingOverlay(
        on_open_dashboard=lambda: None,
        on_quit=lambda: None,
        auto_start_voice=False,
    )
    ov._build()
    try:
        yield ov, ov_mod, d
    finally:
        if ov.root is not None:
            ov.root.destroy()
        mp.undo()


def test_overlay_starts_collapsed_and_shows_hover_pill(shared_overlay):
    ov, _, _ = shared_overlay
    ov._collapse()
    assert ov._expanded is False
    assert ov.root.winfo_width() == 276
    assert ov.root.winfo_height() == 84

    ov._on_hover_enter()
    ov.root.update()
    assert ov.hover_pill.winfo_ismapped()

    ov._finish_hover_leave()
    ov.root.update()
    assert not ov.hover_pill.winfo_ismapped()


def test_overlay_state_transitions_expand_task_bar_and_auto_collapse(shared_overlay):
    ov, _, _ = shared_overlay
    ov._collapse()
    # Active listening expands automatically.
    ov._apply_state("listening", "Listening · speak naturally")
    assert ov._expanded is True
    assert ov.state_chip.cget("text") == "Listening"

    # Active task shows inline task progress bar & pause button.
    ov._apply_state("acting", "click button 'Save'")
    ov.root.update()
    assert ov.task_row.winfo_ismapped()
    assert ov.task_pause_btn.cget("text") == "Pause"

    # Done hides task bar and schedules auto-collapse when unpinned.
    ov._apply_state("done", "Saved file")
    ov.root.update()
    assert not ov.task_row.winfo_ismapped()
    assert ov._auto_collapse_job is not None

    # Pinned open prevents auto-collapse.
    ov._pinned_open = True
    ov._maybe_auto_collapse()
    assert ov._expanded is True

    # Unpinned + ambient allows collapse.
    ov._pinned_open = False
    ov._state = "ambient"
    ov._maybe_auto_collapse()
    assert ov._expanded is False


def test_overlay_animator_motions_audio_reactivity_and_reduced_motion(shared_overlay):
    ov, ov_mod, _ = shared_overlay
    anim = ov._animator
    assert anim is not None

    # Every defined state renders cleanly without raising.
    for state in ov_mod.STATE_VISUALS:
        anim.set_state(state)
        anim.set_level(0.65)
        delay = anim.tick()
        assert delay >= 0

    # Paused stops continuous animation loop once color settles.
    anim.set_state("paused")
    anim.current_ring = anim.target_ring
    anim.current_tint = anim.target_tint
    anim.set_level(0.0)
    anim.smooth_level = 0.0
    anim.hovered = False
    assert anim.needs_continuous_tick() is False
    assert anim.tick() == 0

    # Reduced-motion mode never runs continuous ticks.
    anim.reduced_motion = True
    anim.set_state("thinking")
    assert anim.needs_continuous_tick() is False
    assert anim.tick() == 0
    anim.reduced_motion = False


def test_overlay_drag_does_not_toggle_voice_and_clamps_to_work_area(shared_overlay):
    ov, _, _ = shared_overlay
    orig_toggle = ov._toggle_voice
    toggled: list[bool] = []
    ov._toggle_voice = lambda: toggled.append(True)
    try:
        start_right, start_bottom = ov._anchor_right, ov._anchor_bottom
        ov._on_press(SimpleNamespace(x_root=500, y_root=500))
        ov._on_drag(SimpleNamespace(x_root=460, y_root=470))
        assert ov._dragged is True
        ov._on_release(SimpleNamespace())
        assert toggled == []
        assert ov._anchor_right <= start_right
        assert ov._anchor_bottom <= start_bottom

        # Click without dragging toggles voice and expands.
        ov._collapse()
        ov._on_press(SimpleNamespace(x_root=500, y_root=500))
        ov._on_release(SimpleNamespace())
        assert toggled == [True]
        assert ov._expanded is True
    finally:
        ov._toggle_voice = orig_toggle


def test_overlay_high_impact_confirm_and_allow_and_auto(shared_overlay):
    ov, ov_mod, _ = shared_overlay
    ov._collapse()
    results: list[bool] = []
    t = threading.Thread(target=lambda: results.append(ov._ask_confirm_blocking("delete file.txt (risk 1.0)")))
    t.start()
    deadline = time.monotonic() + 2.0
    while not ov._expanded and time.monotonic() < deadline:
        ov._drain_ui_queue()
        ov.root.update()
        time.sleep(0.01)
    ov.root.update()
    assert ov.confirm_row.winfo_ismapped()
    assert "High-impact" in ov.confirm_heading.cget("text")
    assert ov.confirm_heading.cget("fg") == ov_mod.PALETTE["danger"]

    ov._allow_and_auto()
    t.join(timeout=2.0)
    assert results == [True]
    assert ov.ask_var.get() == "ASK:OFF"


def test_overlay_settings_drawer_and_entry_steering_placeholder(shared_overlay):
    ov, _, _ = shared_overlay
    ov._collapse()
    ov._expand(pin=True)
    assert not ov.settings_row.winfo_ismapped()
    ov._toggle_settings_drawer()
    ov.root.update()
    assert ov.settings_row.winfo_ismapped()

    ov._toggle_mode()
    assert ov.mode_var.get() == "LIVE"
    ov._toggle_companion_mode()
    assert ov.comp_var.get() == "COMP:LIVE"
    ov._toggle_speak()
    assert ov.spk_var.get() == "VOICE:ON"

    # Escape on entry restores focus/noactivate and collapses when idle.
    ov._apply_state("idle", "Ready")
    ov._pinned_open = False
    ov._on_entry_escape()
    assert ov._expanded is False
