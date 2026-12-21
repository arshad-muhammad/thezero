"""Tests for the deterministic AST Command Parser, Validator, Optimizer & Executor."""

from __future__ import annotations

import asyncio

from thezero import ast_planner
from thezero.act import app_launch, windows_layout


def test_parse_4_window_mixed_urls_and_apps_ast():
    text = "open 4 windows top left YouTube top right GitHub bottom left ChatGPT bottom right Notepad"
    plan = ast_planner.parse_ast(text)
    assert plan is not None and plan.valid
    assert len(plan.nodes) == 1
    tile = plan.nodes[0]
    assert isinstance(tile, ast_planner.TileLayoutNode)
    by_reg = {s.region: (s.kind, s.target) for s in tile.slots}
    assert by_reg["top left"][0] == "url" and "youtube.com" in by_reg["top left"][1]
    assert by_reg["top right"][0] == "url" and "github.com" in by_reg["top right"][1]
    assert by_reg["bottom left"][0] == "url" and "chatgpt.com" in by_reg["bottom left"][1]
    assert by_reg["bottom right"][0] == "app" and by_reg["bottom right"][1].lower() == "notepad"


def test_parse_multi_tab_and_navigate_and_calc_and_type():
    # Multi-tab
    tabs = ast_planner.parse_ast("open 3 tabs YouTube, GitHub and ChatGPT")
    assert tabs is not None and tabs.valid and isinstance(tabs.nodes[0], ast_planner.OpenTabsNode)
    assert len(tabs.nodes[0].urls) == 3

    # Complex multi-stage: minimize -> open Chrome -> navigate -> calc -> notepad type
    complex_cmd = "minimize all windows then open Chrome and navigate to github.com, open calculator and do 45 times 12 plus 8, then open Notepad and type done"
    plan = ast_planner.parse_ast(complex_cmd)
    assert plan is not None and plan.valid
    stages = [n.stage for n in plan.nodes]
    assert stages == sorted(stages), stages  # strictly topologically ordered
    assert isinstance(plan.nodes[0], ast_planner.WindowOpNode)
    assert any(isinstance(n, ast_planner.CalcNode) and n.expected == "548" for n in plan.nodes)
    assert any(isinstance(n, ast_planner.TypeIntoNode) and n.app.lower() == "notepad" and n.text == "done" for n in plan.nodes)

    # Placed opens auto-merge into one atomic TileLayoutNode
    placed = ast_planner.parse_ast("place YouTube on the left and Notepad on the right")
    assert placed is not None and placed.valid
    assert len(placed.nodes) == 1 and isinstance(placed.nodes[0], ast_planner.TileLayoutNode)


def test_ast_rejects_questions_and_partial_unknown_no_hallucinations():
    for bad in (
        "why is my Python script throwing a KeyError",
        "summarize my last three emails from Sam",
        "open Chrome and explain quantum physics",
        "what is the weather in Tokyo right now",
        "open ftp://evil.example/file",
    ):
        assert ast_planner.parse_ast(bad) is None, bad


def test_execute_ast_isolates_errors_and_runs_in_order(monkeypatch):
    log: list[tuple] = []

    monkeypatch.setattr(windows_layout, "minimize_all_windows", lambda: (log.append(("min_all",)), 2)[1])
    monkeypatch.setattr(
        windows_layout,
        "open_tiled",
        lambda n, urls, *a, **kw: (log.append(("open_tiled", urls)), {"status": "opened", "hwnds": [11, 22][:n]})[1],
    )
    monkeypatch.setattr(windows_layout, "move_to", lambda h, r: (log.append(("move_to", h, r)), True)[1])
    monkeypatch.setattr(windows_layout, "preferred_browser_window", lambda *a, **kw: 0)
    monkeypatch.setattr(windows_layout, "focus_window", lambda h: True)
    monkeypatch.setattr(windows_layout, "send_key", lambda *k: log.append(("key", k)))
    monkeypatch.setattr(windows_layout, "navigate", lambda h, u: (log.append(("nav", h, u)), True)[1])
    monkeypatch.setattr(app_launch, "open_app", lambda name: (log.append(("open_app", name)), {"status": "opened", "hwnd": 33, "app": name})[1])
    monkeypatch.setattr(app_launch, "calculator_type", lambda expr: (log.append(("calc", expr)), True)[1])
    monkeypatch.setattr(app_launch, "type_into_app", lambda app, text, **kw: (False, "Notepad busy"))

    plan = ast_planner.parse_ast(
        "minimize all windows then open Chrome, place YouTube on the top left and GitHub on the top right, "
        "open calculator and do 10 plus 5, then open Notepad and type hi"
    )
    assert plan is not None and plan.valid
    reply = asyncio.run(ast_planner.execute_ast(plan, live=True))
    # Stage order: minimize_all before launches before calc/type
    assert log[0] == ("min_all",)
    assert "Minimized 2 window(s)" in reply
    assert "Calculator:" in reply and "15" in reply
    # Failed step reported honestly without crashing the rest
    assert "Notepad busy" in reply
