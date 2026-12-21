"""Tests for the Universal Operator pipeline, browser search results, dictation-in-app, rename & Chrome profiles."""

from __future__ import annotations

import asyncio
from pathlib import Path

from thezero import desktop_ops, nl_normalize
from thezero.act import browser_results, chrome, explorer, windows_layout
from thezero.operator import DesktopOperator
from thezero.reminders import ReminderStore


def test_browser_search_result_parsing_filtering_and_verification(monkeypatch):
    assert browser_results.parse_result_request("open the first link") == {
        "action": "open", "ordinal": 1, "go_back": False, "new_tab": False,
    }
    assert browser_results.parse_result_request("go back and open the third one") == {
        "action": "open", "ordinal": 3, "go_back": True, "new_tab": False,
    }
    assert browser_results.parse_result_request("open the second result in a new tab") == {
        "action": "open", "ordinal": 2, "go_back": False, "new_tab": True,
    }
    assert browser_results.parse_result_request("read the search results") == {"action": "read"}

    raw_els = [
        {"role": "AXLink", "title": "Sign in", "x": 1100, "y": 90, "w": 60, "h": 24},
        {"role": "AXLink", "title": "Images", "x": 200, "y": 90, "w": 60, "h": 24},
        {"role": "AXLink", "title": "Python for Everybody — Official Course", "x": 150, "y": 200, "w": 360, "h": 28},
        {"role": "AXLink", "title": "Learn Python — FreeCodeCamp", "x": 150, "y": 290, "w": 320, "h": 28},
        {"role": "AXHeading", "title": "Three.js Journey — Interactive 3D", "x": 150, "y": 380, "w": 340, "h": 28},
    ]
    results = browser_results.filter_search_results(raw_els, hwnd=42)
    assert len(results) == 3
    assert "Python for Everybody" in results[0].title
    assert "Three.js Journey" in results[2].title

    # Open 3rd result with go_back=True verifying page title change
    titles = iter(["Google Search", "Three.js Journey"])
    keys = []
    clicks = []
    monkeypatch.setattr(browser_results.browser_tabs, "_browser_hwnds", lambda h=0: [42])
    monkeypatch.setattr(windows_layout, "focus_window", lambda h: True)
    monkeypatch.setattr(windows_layout, "send_key", lambda *k: keys.append(k))
    monkeypatch.setattr(windows_layout, "glide_click", lambda x, y, **kw: (clicks.append((x, y)), True)[1])
    monkeypatch.setattr(windows_layout, "window_title", lambda h: next(titles, "Three.js Journey"))
    monkeypatch.setattr(browser_results.browser_tabs, "active_tab_url", lambda h: "https://example.com")

    out = browser_results.open_result(3, go_back=True, live=True, elements_override=raw_els, settle_s=0.0)
    assert out["ok"] is True and out["verified"] is True
    assert ("alt", "left") in keys
    assert clicks == [results[2].center]


def test_dictation_in_app_never_launches_command():
    assert nl_normalize.extract_dictation_target("type the words open Chrome in Notepad") == ("open Chrome", "notepad")
    assert nl_normalize.extract_dictation_target("type the words open Chrome") == ("open Chrome", "")
    assert nl_normalize.extract_dictation_target("open Chrome") is None


def test_rename_chrome_profile_and_explorer_sidebar(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    dl = tmp_path / "Downloads"
    dl.mkdir()
    (dl / "old.txt").write_text("hello", encoding="utf-8")

    # Rename happy path
    r = asyncio.run(desktop_ops.try_handle_ops("rename old.txt to new.txt in Downloads", live=True))
    assert "Renamed old.txt to new.txt" in r
    assert (dl / "new.txt").is_file() and not (dl / "old.txt").exists()

    # Overwrite requires confirmation
    (dl / "other.txt").write_text("keep", encoding="utf-8")
    c = asyncio.run(desktop_ops.try_handle_ops("rename new.txt to other.txt in Downloads", live=True, on_confirm=lambda _p: False))
    assert "Cancelled" in c and (dl / "new.txt").is_file()

    # Chrome profile selection delegates to existing `act/chrome.py`
    seen_profiles = []
    monkeypatch.setattr(
        chrome,
        "open_chrome_smart",
        lambda q: (seen_profiles.append(q), chrome.ChromeActionResult(ok=True, verified=True, status="profile_selected", selected_profile=q, reason=f"Opened Chrome profile {q}"))[1],
    )
    rp = asyncio.run(desktop_ops.try_handle_ops("select the third Chrome profile", live=True))
    assert seen_profiles == ["third"] and "third" in rp

    # Explorer navigation delegates to existing `act/explorer.py`
    seen_folders = []
    monkeypatch.setattr(
        explorer,
        "navigate_explorer",
        lambda f: (seen_folders.append(f), explorer.ExplorerNavResult(ok=True, verified=True, method="sidebar", reused_window=True, already_open=False, path=str(tmp_path / "Pictures"), reason=f"Navigated to {f}"))[1],
    )
    rexp = asyncio.run(desktop_ops.try_handle_ops("navigate to Pictures using the Explorer sidebar", live=True))
    assert seen_folders == ["pictures"] and "pictures" in rexp.lower()


def test_desktop_operator_pipeline_records_ledger_and_verifies(tmp_path: Path):
    rem = ReminderStore(tmp_path / "rem.sqlite")
    op = DesktopOperator(reminder_store=rem)
    try:
        out = asyncio.run(op.execute_natural("what day is it", live=True))
        assert out.handled is True and out.verified is True
        assert out.action_id and out.task_id
        assert "Today is " in out.reply
        assert len(op.ledger.records) == 1

        # Unhandled complex question returns handled=False cleanly without faking success
        miss = asyncio.run(op.execute_natural("explain general relativity in five bullet points", live=True))
        assert miss.handled is False and miss.verified is False
    finally:
        rem.stop()
