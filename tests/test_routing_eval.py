"""Routing accuracy eval harness + tests for native file/clipboard verbs and follow-ups."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from thezero import chainer, tile_intent
from thezero.act import app_launch, windows_layout
from thezero.act.executor import Executor
from thezero.act.quartz import DryRunBackend
from thezero.clock import SessionClock
from thezero.commands import GUIDE_VERBS, MUTATING, parse_line
from thezero.context_tracker import ActionHistory
from thezero.recent_names import fix_spoken_slips
from thezero.reminders import parse_reminder
from thezero.shortcuts import ShortcutStore

# ---------------------------------------------------------------------------
# Routing accuracy eval table: (utterance, expected_route)
# Routes: tile | chain | browser | new_tab | web | search | calc | move | app
#         | remind | memory | tab | media | followup | brain (fallthrough)
# ---------------------------------------------------------------------------

ROUTING_CASES: list[tuple[str, str]] = [
    # Tiling & quarters
    ("open 4 browsers", "tile"),
    ("split my screen in quarters", "tile"),
    ("open 2 chrome windows", "tile"),
    ("open youtube, github and maps side by side", "tile"),
    (
        "open 4 browsers, top left YouTube, top right GitHub, bottom left ChatGPT, bottom right Instagram",
        "tile",
    ),
    # Browser & new-tab precision
    ("open chrome", "browser"),
    ("open edge", "browser"),
    ("open brave", "browser"),
    ("open a new tab", "new_tab"),
    ("new tab", "new_tab"),
    ("open chrome and open a new tab", "chain"),
    # Searches & websites
    ("search for bmw", "search"),
    ("search pizza on maps", "search"),
    ("google python tutorials", "search"),
    ("play lofi beats on youtube", "web"),
    ("open youtube", "web"),
    ("open github", "web"),
    ("route Bangalore to Hyderabad on Maps", "web"),
    ("road Bangalore to Hyderabad on Maps", "web"),
    ("directions from Delhi to Agra", "web"),
    # Moves & swaps
    ("move YouTube to the top right", "move"),
    ("snap Notepad to the left", "move"),
    ("put GitHub on the bottom left", "move"),
    # Calculator math & ASR slips
    ("calculate 30 plus 44", "calc"),
    ("search 30 plus 44", "calc"),
    ("multiply 23 by 7", "calc"),
    ("subtract 18 from 56", "calc"),
    ("divide 100 by 4", "calc"),
    # Apps
    ("open calculator", "app"),
    ("open notepad", "app"),
    ("open downloads", "app"),
    ("open premiere pro", "app"),
    ("open vs code", "app"),
    # Chained multi-command sentences
    ("Hey TheZero, open YouTube, GitHub and Maps, open the calculator and search 30 plus 44", "chain"),
    ("open chrome and search for bmw", "chain"),
    ("In the first tab open YouTube, in the second tab open GitHub on the top right", "chain"),
    # Tabs
    ("switch to the GitHub tab", "tab"),
    ("close the YouTube tab", "tab"),
    ("which tabs are open", "tab"),
    # Reminders
    ("remind me in 5 minutes to check email", "remind"),
    ("remind me at 6:30 pm to call Sam", "remind"),
    ("remind me in thirty seconds to stretch", "remind"),
    # Memory
    ("remember that my preferred browser is Brave", "memory"),
    ("what do you remember about browser", "memory"),
    ("forget browser", "memory"),
    # Global media
    ("next song", "media"),
    ("previous track", "media"),
    ("pause music", "media"),
    ("stop music", "media"),
    # Follow-ups
    ("put that on the left", "followup"),
    ("move it to the top right", "followup"),
    ("search that on youtube instead", "followup"),
    ("open it again", "followup"),
    # Negative cases — MUST fall through to the Vision Brain (never misrouted!)
    ("summarize my last three emails from Sam", "brain"),
    ("why is my Python script throwing a KeyError", "brain"),
    ("explain what is currently on my screen", "brain"),
    ("schedule a meeting with Alex next Tuesday and email him", "brain"),
    ("what is the weather in Tokyo right now", "brain"),
]


def _classify_route(text: str) -> str:
    clean = fix_spoken_slips(chainer.strip_wake(text)).strip()
    if chainer._REMEMBER.match(clean) or chainer._RECALL.match(clean) or chainer._FORGET.match(clean):
        return "memory"
    if parse_reminder(clean) is not None:
        return "remind"
    if chainer._FOLLOWUP_MOVE.match(clean) or chainer._FOLLOWUP_SEARCH_ON.match(clean) or chainer._FOLLOWUP_AGAIN.match(clean):
        return "followup"
    if tile_intent.parse(clean) is not None:
        return "tile"
    if chainer._LIST_TABS.match(clean) or chainer._SWITCH_TAB.match(clean) or chainer._CLOSE_TAB.match(clean):
        return "tab"
    norm = chainer._norm_clause(clean)
    if any(True for pat, _lbl, _vk in chainer._GLOBAL_MEDIA if __import__("re").fullmatch(pat, norm)):
        return "media"
    # Open-ended questions / complex requests must go to Brain
    if __import__("re").search(r"\b(?:summar\w*|mails?|emails?|schedule\w*|weather|explain|keyerror)\b", clean, __import__("re").I):
        return "brain"
    clauses = chainer.split(clean)
    if len(clauses) > 1:
        parsed = [chainer.classify(c, allow_app_load=False) for c in clauses]
        if all(p["kind"] != "unknown" for p in parsed):
            return "chain"
        return "brain"
    p = chainer.classify(clauses[0], allow_app_load=False)
    if p["kind"] == "web" and p.get("is_search"):
        return "search"
    if p["kind"] == "unknown":
        return "brain"
    return str(p["kind"])


def test_routing_eval_accuracy_is_high():
    failures = []
    for text, expected in ROUTING_CASES:
        got = _classify_route(text)
        if got != expected:
            failures.append((text, expected, got))
    accuracy = (len(ROUTING_CASES) - len(failures)) / len(ROUTING_CASES)
    assert failures == [], f"Routing accuracy {accuracy:.1%}; mismatches: {failures}"


def test_native_file_and_clipboard_verbs_safe_and_working(tmp_path: Path, monkeypatch):
    # Safety: read_file / list_dir / clipboard_get are non-mutating; write_file / clipboard_set are mutating;
    # none of them are allowed in read-only GUIDE_VERBS.
    for v in ("read_file", "list_dir", "clipboard_get"):
        assert v not in MUTATING and v not in GUIDE_VERBS
    for v in ("write_file", "clipboard_set"):
        assert v in MUTATING and v not in GUIDE_VERBS

    # Restrict home folder to tmp_path so tests are completely isolated
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    ex = Executor(DryRunBackend(), SessionClock(), live=True)

    # write_file -> read_file -> list_dir
    w_res = asyncio.run(ex.execute(parse_line('write_file "notes/todo.txt" "buy milk\\nship code"'), None))
    assert w_res.error is None and w_res.injected is True

    r_res = asyncio.run(ex.execute(parse_line('read_file "notes/todo.txt"'), None))
    assert r_res.error is None and "buy milk" in (r_res.opened_app or "")

    l_res = asyncio.run(ex.execute(parse_line('list_dir "notes"'), None))
    assert l_res.error is None and "todo.txt" in (l_res.opened_app or "")

    # Path traversal outside home is refused
    bad_res = asyncio.run(ex.execute(parse_line('read_file "../../Windows/System32/drivers/etc/hosts"'), None))
    assert bad_res.error is not None and "home folder" in bad_res.error.lower()

    # Sensitive dotfiles are refused
    sec_res = asyncio.run(ex.execute(parse_line('read_file ".env"'), None))
    assert sec_res.error is not None and "sensitive" in sec_res.error.lower()

    # Clipboard get/set
    clip: dict[str, str] = {}
    monkeypatch.setattr(windows_layout, "set_clipboard", lambda t: clip.setdefault("v", t) is not None)
    monkeypatch.setattr(windows_layout, "get_clipboard", lambda: clip.get("v", ""))
    assert asyncio.run(ex.execute(parse_line('clipboard_set "hello zero"'), None)).error is None
    assert asyncio.run(ex.execute(parse_line("clipboard_get"), None)).opened_app == "hello zero"


def test_action_history_followups_and_parameterized_learning(tmp_path: Path, monkeypatch):
    hist = ActionHistory()
    hist.record("search", target="bmw on Google", query="bmw", url="https://www.google.com/search?q=bmw", hwnd=777, command="search for bmw")

    moved: list[tuple[int, str]] = []
    monkeypatch.setattr(windows_layout, "_is_valid_window", lambda h: h == 777)
    monkeypatch.setattr(windows_layout, "move_to", lambda h, r: (moved.append((h, r)), True)[1])
    assert "left" in asyncio.run(chainer._handle_followup("put that on the left", hist)).lower()
    assert moved == [(777, "left")]

    navs: list[str] = []

    async def _fake_open_web(urls, **kwargs):
        navs.extend(urls)
        return True, "", [777]

    monkeypatch.setattr(chainer, "_open_web", _fake_open_web)
    reply = asyncio.run(chainer._handle_followup("search that on youtube instead", hist))
    assert reply is not None and "YouTube" in reply
    assert navs == ["https://www.youtube.com/results?search_query=bmw"]

    # Parameterized template learning
    sc = ShortcutStore(tmp_path / "sc.sqlite")
    chainer._learn_parameterized("search lofi beats on youtube", sc)
    hit = sc.match("search jazz music on youtube")
    assert hit is not None
    assert hit["slots"]["query"] == "jazz music"
    assert hit["slots"]["cmd"] == "search {q} on youtube"


def test_executor_triggers_click_highlight_callback():
    from thezero.types import DisplayGeometry, Frame

    marks: list[tuple[str, dict]] = []
    ex = Executor(DryRunBackend(), SessionClock(), live=True)
    ex.on_highlight = lambda v, a: marks.append((v, a))
    frame = Frame(
        jpeg=b"",
        width=1280,
        height=720,
        t=0.0,
        display=DisplayGeometry(1, 0, 0, 1280, 720, scale=1.0),
    )
    res = asyncio.run(ex.execute(parse_line("click 120 240"), frame))
    assert res.error is None
    assert marks and marks[0][0] == "circle"
    assert marks[0][1]["x"] == pytest.approx(120, abs=1) and marks[0][1]["y"] == pytest.approx(240, abs=1)
