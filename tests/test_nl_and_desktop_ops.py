"""Comprehensive tests for NL intent normalization, dictation shield, and Desktop Ops (A–J)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from thezero import desktop_ops, nl_normalize
from thezero.act import windows_layout
from thezero.reminders import ReminderStore


def test_nl_normalizer_aliases_fillers_spelling_and_safety():
    cases = {
        "Can you just, like, put the Chrome window away for a moment?": "minimize chrome",
        "Minimise the Google Chrome window": "minimize chrome",
        "Hide Notepad": "minimize notepad",
        "Send VS Code to the taskbar": "minimize code",
        "Make Chrome disappear": "minimize chrome",
        "I don't need Chrome right now": "minimize chrome",
        "Clear my screen": "minimize all windows",
        "Bring everything back": "restore all windows",
        "Undo maximize": "restore",
        "Bring the editor forward": "switch to code",
        "Can you open my browser please": "open chrome",
        "I need Calculator": "open calculator",
        "Highlight all": "select all",
        "Reverse my last change": "undo that",
        "Bring back the last closed tab": "reopen tab",
        "minize all windows": "minimize all windows",
    }
    for raw, expected in cases.items():
        assert nl_normalize.normalize_command(raw) == expected, (raw, expected)

    # Dictation shield: MUST extract literal text and NEVER treat as command!
    assert nl_normalize.extract_literal_dictation("type the words open Chrome") == "open Chrome"
    assert nl_normalize.extract_literal_dictation("dictate hello world") == "hello world"
    assert nl_normalize.extract_literal_dictation("open Chrome") is None

    # Dangerous words are never auto-rewritten
    assert "delete" in nl_normalize.normalize_command("delete my notes please").lower()


def test_window_ops_and_confirmation(monkeypatch):
    monkeypatch.setattr(windows_layout, "target_window", lambda: (10, "Chrome"))
    monkeypatch.setattr(windows_layout, "toggle_always_on_top", lambda h: True)
    monkeypatch.setattr(windows_layout, "center_window", lambda h: True)
    monkeypatch.setattr(windows_layout, "resize_window", lambda h, sw, sh: True)
    monkeypatch.setattr(windows_layout, "minimize_except_current", lambda: 3)
    monkeypatch.setattr(windows_layout, "maximize_all_windows", lambda: 4)
    monkeypatch.setattr(windows_layout, "cascade_windows", lambda: 5)
    monkeypatch.setattr(windows_layout, "tile_orientation", lambda o: 2)
    monkeypatch.setattr(windows_layout, "close_all_of_app", lambda a: 2)
    keys = []
    monkeypatch.setattr(windows_layout, "send_key", lambda *k: keys.append(k))

    assert "always-on-top" in asyncio.run(desktop_ops.try_handle_ops("keep this window on top", live=True)).lower()
    assert "Centered" in asyncio.run(desktop_ops.try_handle_ops("center the active window", live=True))
    assert "smaller" in asyncio.run(desktop_ops.try_handle_ops("make this window smaller", live=True)).lower()
    assert "Widened" in asyncio.run(desktop_ops.try_handle_ops("stretch it horizontally", live=True))
    assert "3" in asyncio.run(desktop_ops.try_handle_ops("minimize all except this window", live=True))
    assert "4" in asyncio.run(desktop_ops.try_handle_ops("maximize all windows", live=True))
    assert "5" in asyncio.run(desktop_ops.try_handle_ops("cascade windows", live=True))
    assert "horizontally" in asyncio.run(desktop_ops.try_handle_ops("tile windows horizontally", live=True))
    assert "Cancelled" in asyncio.run(desktop_ops.try_handle_ops("close all Chrome windows", live=True, on_confirm=lambda _p: False))
    assert "Closed 2" in asyncio.run(desktop_ops.try_handle_ops("close all Chrome windows", live=True, on_confirm=lambda _p: True))
    asyncio.run(desktop_ops.try_handle_ops("previous window", live=True))
    asyncio.run(desktop_ops.try_handle_ops("enter full screen", live=True))
    assert ("alt", "shift", "tab") in keys
    assert ("f11",) in keys


def test_safe_file_ops_inside_home(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    dl = tmp_path / "Downloads"
    docs = tmp_path / "Documents"
    dl.mkdir()
    docs.mkdir()
    (dl / "big.pdf").write_bytes(b"a" * 5000)
    (dl / "dup1.txt").write_text("same-content", encoding="utf-8")
    (dl / "dup2.txt").write_text("same-content", encoding="utf-8")

    # Create multiple folders
    res = asyncio.run(desktop_ops.try_handle_ops("create three folders called Projects, Notes and Images in Documents", live=True))
    assert "Created 3 folder(s)" in res
    for name in ("Projects", "Notes", "Images"):
        assert (docs / name).is_dir()

    # Create text file with content
    res = asyncio.run(desktop_ops.try_handle_ops("create a text file called sample in Documents and write Hello World inside it", live=True))
    assert "Created sample.txt" in res
    assert (docs / "sample.txt").read_text(encoding="utf-8") == "Hello World"

    # Find largest / PDFs / today / duplicates
    assert "big.pdf" in asyncio.run(desktop_ops.try_handle_ops("find the largest file in Downloads", live=True))
    assert "big.pdf" in asyncio.run(desktop_ops.try_handle_ops("find all pdfs in Downloads", live=True))
    assert "modified today" in asyncio.run(desktop_ops.try_handle_ops("find files modified today in Downloads", live=True))
    assert "dup1.txt" in asyncio.run(desktop_ops.try_handle_ops("find duplicate files in Downloads", live=True))

    # Move PDFs requires confirmation
    assert "Cancelled" in asyncio.run(desktop_ops.try_handle_ops("move all pdfs from Downloads to Documents", live=True, on_confirm=lambda _p: False))
    assert (dl / "big.pdf").exists()
    assert "Moved 1" in asyncio.run(desktop_ops.try_handle_ops("move all pdfs from Downloads to Documents", live=True, on_confirm=lambda _p: True))
    assert (docs / "big.pdf").exists()

    # Compress & extract ZIP safely
    assert "Compressed" in desktop_ops.compress_folder(docs / "Projects")
    assert "Extracted" in desktop_ops.extract_zip(docs / "Projects.zip")


def test_browser_edit_settings_media_time_and_timer(tmp_path: Path, monkeypatch):
    keys = []
    started = []
    pasted = []
    monkeypatch.setattr(windows_layout, "send_key", lambda *k: keys.append(k))
    monkeypatch.setattr(windows_layout, "paste_text", lambda t, **kw: pasted.append(t))
    monkeypatch.setattr("os.startfile", lambda u: started.append(u), raising=False)

    asyncio.run(desktop_ops.try_handle_ops("bookmark this page", live=True))
    asyncio.run(desktop_ops.try_handle_ops("show browser history", live=True))
    asyncio.run(desktop_ops.try_handle_ops("open an incognito window", live=True))
    asyncio.run(desktop_ops.try_handle_ops("redo that", live=True))
    asyncio.run(desktop_ops.try_handle_ops("save as", live=True))
    asyncio.run(desktop_ops.try_handle_ops("go to line 25", live=True))
    asyncio.run(desktop_ops.try_handle_ops("press enter twice", live=True))
    asyncio.run(desktop_ops.try_handle_ops("open notification center", live=True))
    asyncio.run(desktop_ops.try_handle_ops("open quick settings", live=True))
    asyncio.run(desktop_ops.try_handle_ops("seek forward", live=True))
    asyncio.run(desktop_ops.try_handle_ops("open display settings", live=True))
    asyncio.run(desktop_ops.try_handle_ops("open windows update", live=True))

    assert ("ctrl", "d") in keys
    assert ("ctrl", "h") in keys
    assert ("ctrl", "shift", "n") in keys
    assert ("ctrl", "y") in keys
    assert ("ctrl", "shift", "s") in keys
    assert ("ctrl", "g") in keys and "25" in pasted
    assert ("win", "n") in keys and ("win", "a") in keys
    assert ("right",) in keys
    assert "ms-settings:display" in started
    assert "ms-settings:windowsupdate" in started

    # Time math & local timer (zero API key!)
    assert "In 30 minutes" in asyncio.run(desktop_ops.try_handle_ops("what time will it be in 30 minutes", live=True))
    assert "Today is " in asyncio.run(desktop_ops.try_handle_ops("what day is it", live=True))
    rem_store = ReminderStore(tmp_path / "rem.sqlite")
    assert "Timer set" in asyncio.run(desktop_ops.try_handle_ops("set a timer for 5 minutes", live=True, reminder_store=rem_store))
    assert "Cancelled timer" in asyncio.run(desktop_ops.try_handle_ops("cancel the timer", live=True, reminder_store=rem_store))
    rem_store.stop()
