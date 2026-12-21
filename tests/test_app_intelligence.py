"""Tests for Phase 5: Universal Application Intelligence & Deep Integration."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

from thezero.apps import (
    AppAdapter,
    AppCapability,
    ApplicationRegistry,
    build_default_registry,
    identify_window,
)
from thezero.operator import DesktopOperator


def test_app_identification_and_capability_registry():
    reg = build_default_registry()
    chrome_id = reg.identify(hwnd=10, exe_name="chrome.exe", title="React - Google Chrome")
    assert chrome_id.app_id == "chrome" and chrome_id.browser_kind == "chrome"
    assert "cdp" in chrome_id.automation_interfaces

    edge_id = reg.identify(hwnd=11, exe_name="msedge.exe", title="Bing - Microsoft Edge")
    assert edge_id.app_id == "edge" and edge_id.browser_kind == "edge"

    code_id = reg.identify(hwnd=12, exe_name="Code.exe", title="app.py - thezero - Visual Studio Code")
    assert code_id.app_id == "vscode"

    exp_id = reg.identify(hwnd=13, exe_name="explorer.exe", title="Downloads - File Explorer")
    assert exp_id.app_id == "explorer" and "filesystem" in exp_id.automation_interfaces

    report = {c["app_id"]: c for c in reg.capabilities_report()}
    assert {"chrome", "edge", "firefox", "explorer", "vscode", "terminal", "notepad", "excel", "word", "powerpoint", "outlook"} <= set(report)
    assert "select_profile" in report["chrome"]["supported_operations"]
    assert "select_profile" not in report["firefox"]["supported_operations"]

    # Live version probe on notepad.exe on Windows
    if sys.platform == "win32":
        np_id = reg.identify(exe_path=r"C:\WINDOWS\system32\notepad.EXE", title="Untitled - Notepad")
        assert np_id.app_id == "notepad" and np_id.version != ""


def test_browser_adapter_results_bookmarks_downloads_and_url_guard(tmp_path: Path):
    reg = build_default_registry()
    raw_els = [
        {"role": "AXLink", "title": "React Official Docs — Learn React", "x": 150, "y": 200, "w": 320, "h": 28},
        {"role": "AXLink", "title": "FreeCodeCamp React Handbook", "x": 150, "y": 280, "w": 320, "h": 28},
        {"role": "AXLink", "title": "W3Schools React Tutorial", "x": 150, "y": 360, "w": 320, "h": 28},
    ]
    res = reg.execute("chrome", "identify_results", {"elements_override": raw_els})
    assert res.ok and res.verified and res.data["count"] == 3

    # URL scheme guard
    bad_url = reg.execute("chrome", "open_url", {"url": "file:///C:/Windows/System32/cmd.exe"})
    assert not bad_url.ok

    # Read-only Chromium bookmarks parsing
    bm_file = tmp_path / "Bookmarks"
    bm_file.write_text(
        json.dumps(
            {
                "roots": {
                    "bookmark_bar": {
                        "children": [
                            {"type": "url", "name": "React Docs", "url": "https://react.dev"},
                            {"type": "url", "name": "Python Docs", "url": "https://docs.python.org"},
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    bm_res = reg.execute("chrome", "read_bookmarks", {"bookmarks_path": str(bm_file), "query": "react"})
    assert bm_res.ok and bm_res.data["count"] == 1 and bm_res.data["bookmarks"][0]["url"] == "https://react.dev"

    # Downloads listing
    dl = tmp_path / "Downloads"
    dl.mkdir()
    (dl / "sample.pdf").write_text("pdf", encoding="utf-8")
    dl_res = reg.execute("chrome", "read_downloads", {"downloads_dir": str(dl)})
    assert dl_res.ok and dl_res.data["count"] == 1 and dl_res.data["files"][0]["name"] == "sample.pdf"


def test_explorer_adapter_file_ops_zip_and_security(tmp_path: Path):
    reg = build_default_registry()
    base = str(tmp_path)
    assert reg.execute("explorer", "create_folder", {"path": "Downloads/College", "base_dir": base}).ok
    cf = reg.execute("explorer", "create_file", {"path": "Downloads/College/notes.txt", "content": "hi", "base_dir": base})
    assert cf.ok and cf.verified
    # Overwrite blocked without confirm
    ow = reg.execute("explorer", "create_file", {"path": "Downloads/College/notes.txt", "content": "bye", "base_dir": base})
    assert not ow.ok
    # Rename, copy, move, search, metadata
    assert reg.execute("explorer", "rename", {"src": "Downloads/College/notes.txt", "dst": "Downloads/College/study.txt", "base_dir": base}).ok
    assert reg.execute("explorer", "copy", {"src": "Downloads/College/study.txt", "dst": "Documents/study_copy.txt", "base_dir": base}).ok
    assert reg.execute("explorer", "move", {"src": "Documents/study_copy.txt", "dst": "Downloads/study_moved.txt", "base_dir": base}).ok
    srch = reg.execute("explorer", "search", {"path": "Downloads", "pattern": "*.txt", "base_dir": base})
    assert srch.ok and srch.data["count"] == 2
    meta = reg.execute("explorer", "metadata", {"path": "Downloads/College/study.txt", "base_dir": base})
    assert meta.ok and meta.data["size"] == 2

    # Zip + extract
    zp = reg.execute("explorer", "compress_zip", {"src": "Downloads/College", "dst": "Downloads/college.zip", "base_dir": base})
    assert zp.ok and zp.verified
    ex = reg.execute("explorer", "extract_zip", {"src": "Downloads/college.zip", "dst": "Downloads/Unpacked", "base_dir": base})
    assert ex.ok and (tmp_path / "Downloads" / "Unpacked" / "study.txt").is_file()

    # Zip-slip member rejected
    evil_zip = tmp_path / "Downloads" / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../outside.txt", "pwned")
    bad_ex = reg.execute("explorer", "extract_zip", {"src": "Downloads/evil.zip", "dst": "Downloads/Safe", "base_dir": base})
    assert not bad_ex.ok

    # Sensitive path refused
    sens = reg.execute("explorer", "create_file", {"path": ".ssh/config", "content": "x", "base_dir": base})
    assert not sens.ok


def test_vscode_terminal_notepad_and_cross_app_excel_workflow(tmp_path: Path):
    reg = build_default_registry()
    base = str(tmp_path)

    # VS Code workspace parsing & file lifecycle
    vs_id = identify_window(hwnd=5, exe_name="Code.exe", title="main.py - myproj - Visual Studio Code")
    ws_st = reg.inspect_state(vs_id)
    assert ws_st and ws_st.active_document == "main.py" and ws_st.extra["workspace"] == "myproj"
    assert reg.execute("vscode", "create_file", {"path": "myproj/README.md", "content": "# MyProj", "base_dir": base}).verified
    ed = reg.execute("vscode", "edit_file", {"path": "myproj/README.md", "find": "MyProj", "replace": "TheZero", "base_dir": base})
    assert ed.ok and ed.verified
    rd = reg.execute("vscode", "read_file", {"path": "myproj/README.md", "base_dir": base})
    assert rd.ok and "# TheZero" in rd.data["content"]

    # Notepad create/read/replace
    assert reg.execute("notepad", "create_document", {"path": "memo.txt", "content": "hello world", "base_dir": base}).verified
    rp = reg.execute("notepad", "replace_text", {"path": "memo.txt", "find": "world", "replace": "TheZero", "base_dir": base})
    assert rp.ok and rp.verified and rp.data["replacements"] == 1

    # Terminal safeguards + live PowerShell command execution
    blk = reg.execute("terminal", "run_command", {"command": "rm -rf C:\\important"})
    assert not blk.ok and "destructive" in blk.error.lower()
    if sys.platform == "win32":
        live = reg.execute("terminal", "run_command", {"command": "Write-Output 'THEZERO_OK'"})
        assert live.ok and live.verified and "THEZERO_OK" in live.data["stdout"]

    # Cross-app workflow: Chrome search results -> Excel CSV comparison -> verified readback
    raw_els = [
        {"role": "AXLink", "title": "React Official Docs", "x": 150, "y": 200, "w": 320, "h": 28},
        {"role": "AXLink", "title": "FreeCodeCamp React", "x": 150, "y": 280, "w": 320, "h": 28},
        {"role": "AXLink", "title": "W3Schools React", "x": 150, "y": 360, "w": 320, "h": 28},
    ]
    found = reg.execute("chrome", "identify_results", {"elements_override": raw_els})
    rows = [["Rank", "Tutorial"]] + [[r["index"], r["title"]] for r in found.data["results"]]
    wb = reg.execute("excel", "create_workbook", {"path": "react_tutorials.csv", "rows": rows, "base_dir": base})
    assert wb.ok and wb.verified and wb.data["rows"] == 4
    check = reg.execute("excel", "read_workbook", {"path": "react_tutorials.csv", "base_dir": base})
    assert check.ok and check.data["rows"][1][1] == "React Official Docs"


def test_adapter_error_isolation_and_operator_wiring():
    class _BrokenAdapter(AppAdapter):
        app_id = "broken"
        display_name = "Broken App"

        def capability(self):
            return AppCapability("broken", "Broken App", True, ("boom",), "none")

        def execute(self, operation, params=None, identity=None):
            raise RuntimeError("simulated adapter crash")

    reg = ApplicationRegistry()
    reg.register(_BrokenAdapter())
    res = reg.execute("broken", "boom")
    assert not res.ok and "simulated adapter crash" in res.error

    op = DesktopOperator()
    assert op.apps.resolve_adapter("chrome") is not None
    assert op.apps.resolve_adapter("explorer") is not None
    assert op.apps.resolve_adapter("vscode") is not None
