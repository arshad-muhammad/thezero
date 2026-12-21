"""Comprehensive tests for TheZero Phase 2 Universal Desktop Action Execution Engine."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from thezero.act import windows_layout, windows_uia
from thezero.act.action_engine import (
    ActionRequest,
    ActionStep,
    ActionTarget,
    UniversalActionEngine,
)
from thezero.capture.scene import SceneSnapshot, SceneTracker
from thezero.operator import DesktopOperator
from thezero.safety.killswitch import KillSwitch


class _FakeScene:
    def __init__(self, snapshots: list[SceneSnapshot] | None = None) -> None:
        self._snaps = list(snapshots or [SceneSnapshot(hwnd=100, app_name="notepad.exe", window_title="Untitled - Notepad")])
        self._idx = 0
        self.last: SceneSnapshot | None = self._snaps[0]
        self.last_table = None

    def observe(self, _frame=None, *, elements=None, refresh_uia=False, uia_budget_s=0.22):
        class _Delta:
            def __init__(self, prev, cur):
                self.previous = prev
                self.current = cur

        prev = self.last
        cur = self._snaps[min(self._idx, len(self._snaps) - 1)]
        if self._idx < len(self._snaps) - 1:
            self._idx += 1
        self.last = cur
        return _Delta(prev, cur)


def test_targeting_priority_uia_pattern_first_then_element_ocr_coords(monkeypatch):
    calls: list[str] = []
    scene = _FakeScene()

    # 1. UIA pattern succeeds -> never touches pointer, OCR, or coords
    engine = UniversalActionEngine(
        scene=scene,
        uia_invoker=lambda hwnd, **kw: (calls.append(f"pat:{kw['action']}"), {"invoked": True, "method": "uia_invoke", "title": kw["title"], "role": "AXButton", "x": 10, "y": 20, "w": 80, "h": 30})[1],
        elements_provider=lambda h: (calls.append("uia_el"), [])[1],
        ocr_finder=lambda q, **kw: (calls.append("ocr"), None)[1],
        focus_fn=lambda h: True,
    )
    out = engine.click_button("Save", hwnd=100)
    assert out.ok and out.verified and out.method == "uia_pattern"
    assert calls == ["pat:auto"]

    # 2. UIA pattern unavailable -> falls back to UIA element interaction (refreshed bounds)
    calls.clear()
    clicked: list[tuple[int, int]] = []
    monkeypatch.setattr(windows_layout, "glide_click_button", lambda x, y, **kw: (clicked.append((x, y)), True)[1])
    engine2 = UniversalActionEngine(
        scene=_FakeScene(),
        uia_invoker=lambda hwnd, **kw: {"invoked": False, "method": "uia_rect", "title": "Save", "role": "AXButton", "x": 100, "y": 200, "w": 80, "h": 40},
        elements_provider=lambda h: [{"role": "AXButton", "title": "Save", "x": 100, "y": 200, "w": 80, "h": 40, "enabled": True}],
        ocr_finder=lambda q, **kw: (calls.append("ocr"), None)[1],
        focus_fn=lambda h: True,
    )
    out2 = engine2.click_button("Save", hwnd=100)
    assert out2.ok and out2.method == "uia_element"
    assert clicked == [(140, 220)]
    assert calls == []

    # 3. UIA misses -> OCR fallback succeeds
    clicked.clear()
    engine3 = UniversalActionEngine(
        scene=_FakeScene(),
        uia_invoker=lambda hwnd, **kw: None,
        elements_provider=lambda h: [],
        ocr_finder=lambda q, **kw: {"x": 300, "y": 400, "left": 270, "top": 388, "w": 60, "h": 24, "label": q, "via": "ocr"},
        focus_fn=lambda h: True,
    )
    out3 = engine3.click_button("Continue", hwnd=100)
    assert out3.ok and out3.method == "ocr"
    assert clicked == [(300, 400)]

    # 4. UIA + OCR miss -> coordinates used only when allow_coordinates=True
    clicked.clear()
    engine4 = UniversalActionEngine(
        scene=_FakeScene(),
        uia_invoker=lambda hwnd, **kw: None,
        elements_provider=lambda h: [],
        ocr_finder=lambda q, **kw: None,
        focus_fn=lambda h: True,
    )
    out4_no = engine4.execute(ActionRequest(kind="click", target=ActionTarget(name="Ghost", hwnd=100, position=(50, 60)), allow_coordinates=False))
    assert not out4_no.ok and out4_no.status == "not_found"
    out4_yes = engine4.execute(ActionRequest(kind="click", target=ActionTarget(name="Ghost", hwnd=100, position=(50, 60)), allow_coordinates=True))
    assert out4_yes.ok and out4_yes.method == "coordinates" and clicked == [(50, 60)]


def test_stale_element_refused_and_bounded_retry_recovers():
    calls = {"n": 0}

    def flaky_invoker(hwnd, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"invoked": False, "stale": True, "method": "stale_rect", "title": "Refresh", "x": 900, "y": 700, "w": 80, "h": 30}
        return {"invoked": True, "stale": False, "method": "uia_invoke", "title": "Refresh", "x": 100, "y": 200, "w": 80, "h": 30}

    # With max_retries=0: refuses stale target instead of clicking old coords
    eng_no_retry = UniversalActionEngine(
        scene=_FakeScene(),
        uia_invoker=flaky_invoker,
        elements_provider=lambda h: [],
        ocr_finder=lambda q, **kw: None,
        focus_fn=lambda h: True,
    )
    stale_out = eng_no_retry.execute(
        ActionRequest(
            kind="click_button",
            target=ActionTarget(name="Refresh", hwnd=100, expected_rect=(100, 200, 80, 30)),
            max_retries=0,
        )
    )
    assert not stale_out.ok and stale_out.status == "stale_target"

    # With max_retries=1: re-perceives on attempt 2 and succeeds cleanly
    calls["n"] = 0
    eng_retry = UniversalActionEngine(
        scene=_FakeScene(),
        uia_invoker=flaky_invoker,
        elements_provider=lambda h: [],
        ocr_finder=lambda q, **kw: None,
        focus_fn=lambda h: True,
    )
    ok_out = eng_retry.execute(
        ActionRequest(
            kind="click_button",
            target=ActionTarget(name="Refresh", hwnd=100, expected_rect=(100, 200, 80, 30)),
            max_retries=1,
        )
    )
    assert ok_out.ok and ok_out.attempts == 2 and ok_out.method == "uia_pattern"


def test_duplicate_prevention_safety_and_killswitch():
    scene = _FakeScene([
        SceneSnapshot(hwnd=100, app_name="app.exe", window_title="Editor", elements_hash="abc"),
        SceneSnapshot(hwnd=100, app_name="app.exe", window_title="Editor", elements_hash="abc"),
        SceneSnapshot(hwnd=100, app_name="app.exe", window_title="Editor", elements_hash="abc"),
        SceneSnapshot(hwnd=100, app_name="app.exe", window_title="Editor - Modified", elements_hash="xyz"),
    ])
    eng = UniversalActionEngine(
        scene=scene,
        uia_invoker=lambda hwnd, **kw: {"invoked": True, "method": "uia_invoke", "title": kw["title"], "x": 10, "y": 10, "w": 60, "h": 24},
        focus_fn=lambda h: True,
    )
    first = eng.click_button("Save", hwnd=100)
    assert first.ok and first.status == "verified"
    second = eng.click_button("Save", hwnd=100)
    assert second.ok and second.status == "skipped_duplicate"

    # Risky control refused without confirmation
    risky_out = eng.click_button("Delete Permanently", hwnd=100)
    assert not risky_out.ok and risky_out.status == "blocked_safety"

    # Credential field always refused
    pw_out = eng.enter_text(ActionTarget(name="Password", role="field", hwnd=100), "secret123")
    assert not pw_out.ok and pw_out.status == "blocked_safety"

    # KillSwitch immediately cancels before executing
    ks = KillSwitch()
    ks.trigger("Esc pressed twice")
    eng_ks = UniversalActionEngine(scene=_FakeScene(), killswitch=ks)
    cancel_out = eng_ks.click_button("Anything", hwnd=100)
    assert not cancel_out.ok and cancel_out.status == "cancelled"


def test_mouse_keyboard_and_ui_element_helpers(monkeypatch):
    events: list[Any] = []
    monkeypatch.setattr(windows_layout, "glide_hover", lambda x, y, **kw: (events.append(("hover", x, y)), True)[1])
    monkeypatch.setattr(windows_layout, "glide_double_click", lambda x, y, **kw: (events.append(("dbl", x, y)), True)[1])
    monkeypatch.setattr(windows_layout, "glide_right_click", lambda x, y, **kw: (events.append(("rclick", x, y)), True)[1])
    monkeypatch.setattr(windows_layout, "glide_drag", lambda x1, y1, x2, y2, **kw: (events.append(("drag", x1, y1, x2, y2)), True)[1])
    monkeypatch.setattr(windows_layout, "scroll_at", lambda x, y, n, **kw: (events.append(("scroll", x, y, n)), True)[1])
    monkeypatch.setattr(windows_layout, "send_key", lambda *k: events.append(("key", k)))
    monkeypatch.setattr(windows_layout, "paste_text", lambda t: (events.append(("paste", t)), True)[1])

    eng = UniversalActionEngine(
        scene=_FakeScene(),
        uia_invoker=lambda hwnd, **kw: {
            "invoked": True,
            "method": f"uia_{kw['action']}",
            "title": kw["title"],
            "toggle_state": "on" if kw["action"] == "toggle" else None,
            "value": kw["value"] if kw["action"] == "set_value" else "",
            "x": 10,
            "y": 10,
            "w": 60,
            "h": 24,
        },
        elements_provider=lambda h: [
            {"role": "AXListItem", "title": "report.pdf", "x": 40, "y": 50, "w": 80, "h": 24, "enabled": True},
            {"role": "AXListItem", "title": "Documents", "x": 200, "y": 50, "w": 80, "h": 24, "enabled": True},
        ],
        focus_fn=lambda h: True,
    )
    assert eng.hover(ActionTarget(position=(12, 34), hwnd=100)).ok
    assert eng.double_click(ActionTarget(position=(15, 25), hwnd=100)).ok
    assert eng.right_click(ActionTarget(position=(16, 26), hwnd=100)).ok
    assert eng.scroll(-4, ActionTarget(position=(30, 40), hwnd=100)).ok
    assert eng.drag_and_drop(ActionTarget(name="report.pdf", hwnd=100), ActionTarget(name="Documents", hwnd=100)).ok

    assert eng.select_all().ok
    assert eng.copy().ok
    assert eng.paste().ok
    assert eng.cut().ok
    assert eng.undo().ok
    assert eng.redo().ok
    assert eng.next_field().ok
    assert eng.prev_field().ok
    assert eng.type_text("hello world").ok

    # UI elements
    cb = eng.toggle_checkbox("Auto save", desired_state=True, hwnd=100)
    assert cb.ok and cb.verified and cb.target_info["toggle_state"] == "on"
    dd = eng.choose_dropdown("Sort by", "Date modified", hwnd=100)
    assert dd.ok and dd.target_info["title"] == "Date modified"
    et = eng.enter_text(ActionTarget(name="Search", role="field", hwnd=100), "Three.js")
    assert et.ok and et.verified and et.target_info["value"] == "Three.js"
    assert eng.select_tab("Downloads", hwnd=100).ok
    assert eng.open_menu("File", hwnd=100).ok
    assert eng.select_radio("Dark", hwnd=100).ok
    assert eng.open_link("Three.js Journey", hwnd=100).ok

    assert ("hover", 12, 34) in events
    assert ("dbl", 15, 25) in events
    assert ("rclick", 16, 26) in events
    assert ("scroll", 30, 40, -4) in events
    assert ("drag", 80, 62, 240, 62) in events
    assert ("key", ("ctrl", "a")) in events
    assert ("paste", "hello world") in events


def test_multistep_sequence_with_condition_wait_and_dialog_detection():
    snaps = [
        SceneSnapshot(hwnd=1, app_name="chrome.exe", window_title="New Tab"),
        SceneSnapshot(hwnd=1, app_name="chrome.exe", window_title="New Tab"),
        SceneSnapshot(hwnd=1, app_name="chrome.exe", window_title="Three.js - Google Search"),
        SceneSnapshot(hwnd=1, app_name="chrome.exe", window_title="Three.js - Google Search"),
        SceneSnapshot(hwnd=1, app_name="chrome.exe", window_title="Three.js - Google Search", dialog_title="Confirm navigation"),
    ]
    eng = UniversalActionEngine(
        scene=_FakeScene(snaps),
        uia_invoker=lambda hwnd, **kw: {"invoked": True, "method": "uia_invoke", "title": kw["title"], "value": kw.get("value") or "", "x": 10, "y": 10, "w": 60, "h": 24},
        focus_fn=lambda h: True,
    )
    seq = eng.run_sequence(
        [
            ActionStep(
                request=ActionRequest(kind="enter_text", target=ActionTarget(name="Search", role="field", hwnd=1), text="Three.js"),
                wait_until=lambda s: "Google Search" in s.window_title,
                wait_timeout_s=1.0,
                poll_interval_s=0.01,
                description="wait for search results",
            ),
            ActionStep(
                request=ActionRequest(kind="open_link", target=ActionTarget(name="Three.js", role="link", hwnd=1)),
                description="open first result",
            ),
        ]
    )
    assert seq.ok and seq.completed_steps == 2 and seq.total_steps == 2
    assert seq.outcomes[1].dialog_detected == "Confirm navigation"


def test_desktop_operator_shares_engine_and_live_windows_smoke():
    op = DesktopOperator()
    assert op.engine.scene is op.scene
    assert op.engine.ledger is op.ledger
    assert op.engine.killswitch is op.killswitch

    # Live non-destructive Windows smoke test
    if sys.platform == "win32":
        wins = windows_uia.list_top_windows()
        assert isinstance(wins, list)
        snap = SceneTracker().observe(None, refresh_uia=False).current
        assert isinstance(snap, SceneSnapshot)

    # Voice/text path through DesktopOperator
    out = asyncio.run(op.execute_natural("what day is it", live=True))
    assert out.handled and out.verified and "Today is " in out.reply
