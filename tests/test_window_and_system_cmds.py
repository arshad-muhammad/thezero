"""Tests for window state controls (minimize/maximize/restore/close/switch) and everyday system actions."""

from __future__ import annotations

import asyncio

from thezero import chainer
from thezero.act import windows_layout
from thezero.context_tracker import ActionHistory


def test_vk_map_has_required_system_keys():
    for key in (
        "win",
        "up",
        "down",
        "pgup",
        "pgdn",
        "d",
        "r",
        "s",
        "x",
        "period",
        "volume_mute",
        "volume_up",
        "volume_down",
        "esc",
    ):
        assert key in windows_layout.VK_MAP, key


def test_window_controls_minimize_all_app_maximize_restore_close_switch(monkeypatch):
    calls: list[tuple] = []
    hist = ActionHistory()

    monkeypatch.setattr(windows_layout, "minimize_all_windows", lambda: (calls.append(("min_all",)), 3)[1])
    monkeypatch.setattr(windows_layout, "restore_all_windows", lambda: (calls.append(("rest_all",)), 2)[1])
    monkeypatch.setattr(windows_layout, "target_window", lambda: (101, "Google Chrome"))
    monkeypatch.setattr(windows_layout, "find_any_window", lambda q: (202, "Notepad") if "note" in q.lower() else (0, ""))
    monkeypatch.setattr(windows_layout, "get_window_rect", lambda h: (10, 20, 810, 620))
    monkeypatch.setattr(windows_layout, "minimize_window", lambda h: (calls.append(("min", h)), True)[1])
    monkeypatch.setattr(windows_layout, "maximize_window", lambda h: (calls.append(("max", h)), True)[1])
    monkeypatch.setattr(windows_layout, "restore_window", lambda h: (calls.append(("rest", h)), True)[1])
    monkeypatch.setattr(windows_layout, "close_window", lambda h: (calls.append(("close", h)), True)[1])
    monkeypatch.setattr(chainer, "_spawn_window_glide", lambda *a, **kw: None)

    assert "3" in asyncio.run(chainer._handle_window_control("minimize all windows", hist))
    assert "3" in asyncio.run(chainer._handle_window_control("minize all windows", hist))
    assert "3" in asyncio.run(chainer._handle_window_control("show desktop", hist))
    assert "2" in asyncio.run(chainer._handle_window_control("restore all windows", hist))
    assert "Notepad" in asyncio.run(chainer._handle_window_control("minimize Notepad", hist))
    assert hist.peek_undo() is not None and hist.peek_undo().kind == "move_window"
    assert "Google Chrome" in asyncio.run(chainer._handle_window_control("maximize", hist))
    assert "Notepad" in asyncio.run(chainer._handle_window_control("restore Notepad", hist))
    assert "Notepad" in asyncio.run(chainer._handle_window_control("close Notepad", hist))
    assert "Notepad" in asyncio.run(chainer._handle_window_control("switch to Notepad", hist))

    # Must NEVER hijack browser tab commands
    assert asyncio.run(chainer._handle_window_control("close the GitHub tab", hist)) is None
    assert asyncio.run(chainer._handle_window_control("switch to the YouTube tab", hist)) is None

    assert ("min_all",) in calls
    assert ("rest_all",) in calls
    assert ("min", 202) in calls
    assert ("max", 101) in calls
    assert ("rest", 202) in calls
    assert ("close", 202) in calls


def test_system_actions_volume_scroll_screenshot_lock_reload_time(monkeypatch):
    keys: list[tuple[str, ...]] = []
    scrolls: list[int] = []
    locked: list[bool] = []
    started: list[str] = []
    hist = ActionHistory()

    monkeypatch.setattr(windows_layout, "send_key", lambda *k: keys.append(k))
    monkeypatch.setattr(windows_layout, "scroll_wheel", lambda n: (scrolls.append(n), True)[1])
    monkeypatch.setattr(windows_layout, "lock_screen", lambda: (locked.append(True), True)[1])
    monkeypatch.setattr("os.startfile", lambda target: started.append(target), raising=False)

    assert asyncio.run(chainer._handle_system_actions("mute", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("volume up", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("turn down the volume", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("scroll down", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("scroll up a lot", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("take a screenshot", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("lock screen", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("open task manager", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("open settings", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("reload this page", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("go back", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("close this tab", hist)) is not None
    assert asyncio.run(chainer._handle_system_actions("reopen tab", hist)) is not None
    assert "It's " in asyncio.run(chainer._handle_system_actions("what is the time", hist))
    assert "Today is " in asyncio.run(chainer._handle_system_actions("today's date", hist))

    assert ("volume_mute",) in keys
    assert ("volume_up",) in keys
    assert ("volume_down",) in keys
    assert ("win", "shift", "s") in keys
    assert ("ctrl", "shift", "esc") in keys
    assert ("ctrl", "r") in keys
    assert ("alt", "left") in keys
    assert ("ctrl", "w") in keys
    assert ("ctrl", "shift", "t") in keys
    assert scrolls == [-6, 10]
    assert locked == [True]
    assert started == ["ms-settings:"]
    assert hist.peek_undo() is not None and hist.peek_undo().kind == "close_tab"
