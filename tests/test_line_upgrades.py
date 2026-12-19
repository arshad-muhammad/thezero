"""Tests for the Line-inspired brain & action upgrades ported into TheZero."""

from __future__ import annotations

import asyncio
from pathlib import Path

from thezero import chainer, tile_intent, youtube
from thezero.act import app_launch, windows_layout
from thezero.act.ledger import ActionLedger
from thezero.brain.prompt import build_context
from thezero.commands import parse_line
from thezero.recent_names import RecentNames, fix_spoken_slips
from thezero.types import Frame


def test_windows_layout_grid_regions_and_url_hints():
    assert windows_layout.grid(1) == (1, 1)
    assert windows_layout.grid(2) == (2, 1)
    assert windows_layout.grid(3) == (2, 2)
    assert windows_layout.grid(4) == (2, 2)
    assert windows_layout.grid(5) == (3, 2)
    assert windows_layout.grid(6) == (3, 2)

    assert windows_layout.region_of("the top right corner") == "top right"
    assert windows_layout.region_of("lower left") == "bottom left"
    assert windows_layout.region_of("right top") == "top right"
    assert windows_layout.region_of("left side") == "left"
    assert windows_layout.region_of("full screen") == "full"
    assert windows_layout.region_of("somewhere nice") == ""

    assert windows_layout.title_hints_for_url("https://www.youtube.com/results?search_query=lofi") == [
        "lofi",
        "youtube",
    ]
    assert windows_layout.title_hints_for_url("https://www.google.com/maps/dir/Bangalore/Hyderabad") == [
        "bangalore",
        "google maps",
    ]
    assert windows_layout.title_hints_for_url("https://github.com/owner/repo") == [
        "owner/repo",
        "github",
    ]


def test_app_launch_calc_expr_and_asr_slips():
    assert app_launch.words_to_digits("thirty five into forty for") == "35 into 44"
    assert app_launch.words_to_digits("twenty to plus ten") == "22 plus 10"
    assert app_launch.calc_expr("30 plus 44") == "30+44"
    assert app_launch.calc_expr("multiply 23 by 7") == "23*7"
    assert app_launch.calc_expr("subtract 18 from 56") == "56-18"
    assert app_launch.calc_expr("divide 100 by 4") == "100/4"
    assert app_launch.eval_expr("30+44") == "74"
    assert app_launch.eval_expr("23*7") == "161"
    assert app_launch.eval_expr("56-18") == "38"
    assert app_launch.eval_expr("100/4") == "25"
    assert app_launch.eval_expr("import os") == ""


def test_tile_intent_parsing():
    r1 = tile_intent.parse("open 4 browsers")
    assert r1 == {"count": 4, "urls": [], "browser": ""}

    r2 = tile_intent.parse("split my screen in quarters")
    assert r2 == {"count": 4, "urls": [], "browser": ""}

    r3 = tile_intent.parse("open youtube, github and maps side by side")
    assert r3 is not None and r3["count"] == 3
    assert r3["urls"] == [
        "https://www.youtube.com/",
        "https://github.com/",
        "https://maps.google.com/",
    ]

    r4 = tile_intent.parse(
        "open 4 browsers, top left YouTube, top right GitHub, bottom left ChatGPT, bottom right Instagram"
    )
    assert r4 is not None and r4["count"] == 4
    assert r4["urls"] == [
        "https://www.youtube.com/",
        "https://github.com/",
        "https://chatgpt.com/",
        "https://www.instagram.com/",
    ]

    # Phone requests stay out of PC tiling
    assert tile_intent.parse("open 2 browsers on my phone") is None


def test_chainer_split_classify_and_tabs():
    clauses = chainer.split(
        "Hey TheZero, open YouTube, GitHub and Maps, open the calculator and search 30 plus 44"
    )
    assert len(clauses) >= 4
    assert chainer.classify("open YouTube")["kind"] == "web"
    assert chainer.classify("open GitHub")["kind"] == "web"
    assert chainer.classify("open calculator")["kind"] == "app"
    assert chainer.classify("search 30 plus 44")["kind"] == "calc"
    assert chainer.classify("move YouTube to the top right")["kind"] == "move"
    assert chainer.classify("route Bangalore to Hyderabad on Maps")["kind"] == "web"
    assert chainer.classify("road Bangalore to Hyderabad on Maps")["kind"] == "web"

    tab_clauses = chainer.split(
        "Open 3 tabs. In the first tab open YouTube, in the second tab open GitHub on the top right, in the third tab search pizza on Maps"
    )
    assert any("youtube" in c.lower() for c in tab_clauses)
    assert any("github" in c.lower() for c in tab_clauses)
    assert any("move github to the top right" in c.lower() for c in tab_clauses)


def test_chainer_compound_filter_and_split():
    assert chainer.looks_compound("open YouTube, open Notepad and write hello, and calculate 12 times 8")
    assert not chainer.looks_compound("open Chrome")
    assert chainer._asked_for("open Notepad", "open Notepad and write hello")
    assert not chainer._asked_for("open YouTube", "click the first video")
    assert not chainer._asked_for("search cats", "open YouTube")
    assert not chainer._asked_for("move YouTube to the left", "open YouTube and GitHub side by side")

    class _FakeSplitProvider:
        name = "fake:split"
        supports_images = False
        supports_audio_in = False

        async def stream(self, messages, *, images=(), tools=(), max_tokens=320):
            yield '{"commands": ["open YouTube", "open Notepad", "type hello in Notepad", "search unrequested"]}'

    cmds = asyncio.run(
        chainer.split_compound("open YouTube, open Notepad and type hello", _FakeSplitProvider())
    )
    assert cmds == ["open YouTube", "open Notepad", "type hello in Notepad"]


def test_recent_names_and_spoken_slips(tmp_path: Path):
    assert fix_spoken_slips("ozit") == "pause it"
    assert fix_spoken_slips("pose it") == "pause it"
    assert fix_spoken_slips("open Chrome") == "open Chrome"

    rn = RecentNames(tmp_path / "recent_names.json")
    rn.remember("Varun Mayya")
    assert rn.mend("open Arun Maya's channel") == "open Varun Mayya's channel"
    assert rn.mend("open Chrome") == "open Chrome"


def test_youtube_same_name():
    assert youtube.same_name("Varun Mayya", "Varun Mayya")
    assert youtube.same_name("varun mayya", "Varun Mayya Official")
    assert not youtube.same_name("Varun Mayya", "Cooking Channel")


def test_action_ledger_caps_records():
    ledger = ActionLedger()
    cmd = parse_line("scroll 500 500 0 -120")
    for _ in range(ActionLedger.MAX_RECORDS + 35):
        ledger.begin(cmd)
    assert len(ledger.records) == ActionLedger.MAX_RECORDS


def test_prompt_build_context_preserves_older_steps_summary():
    frame = Frame(jpeg=b"", width=1280, height=720, t=1.0)
    confirmed = [f"press key{i}" for i in range(15)]
    ctx = build_context(
        task="do many steps",
        frame=frame,
        turn=5,
        max_turns=16,
        held="none",
        confirmed=confirmed,
        feedback=[],
    )
    assert "3 earlier" in ctx
    assert "press key0" in ctx
    assert "press key14" in ctx


def test_browser_new_tab_and_search_reuse_chrome_instead_of_default(monkeypatch):
    # 1. Classification
    clauses = chainer.split("open chrome and open a new tab")
    assert clauses == ["open chrome", "open a new tab"]
    parsed = [chainer.classify(c, allow_app_load=False) for c in clauses]
    assert parsed[0]["kind"] == "browser" and parsed[0]["name"] == "chrome"
    assert parsed[1]["kind"] == "new_tab"

    search_parsed = chainer.classify("search for bmw", allow_app_load=False)
    assert search_parsed["kind"] == "web"
    assert search_parsed["prefer_active"] is True
    assert search_parsed["urls"] == ["https://www.google.com/search?q=bmw"]

    # 2. Title helpers
    assert windows_layout.is_new_tab_title("New Tab - Google Chrome")
    assert windows_layout.is_new_tab_title("New tab - Microsoft Edge")
    assert windows_layout.is_new_tab_title("about:blank - Brave")
    assert not windows_layout.is_new_tab_title("YouTube - Google Chrome")

    # 3. Active/new-tab browser tracking & navigation (never spawns default browser)
    chrome_hwnd = 123456
    events: list[tuple] = []

    monkeypatch.setattr(windows_layout, "available", lambda: True)
    monkeypatch.setattr(windows_layout, "_is_valid_window", lambda h: h == chrome_hwnd)
    monkeypatch.setattr(windows_layout, "window_title", lambda h: "New Tab - Google Chrome" if h == chrome_hwnd else "")
    monkeypatch.setattr(windows_layout, "open_browser_window", lambda name: (events.append(("open_browser", name)), chrome_hwnd)[1])

    def _fake_new_tab(hwnd=0):
        events.append(("new_tab", hwnd))
        windows_layout.remember_browser(hwnd or chrome_hwnd, new_tab=True)
        return True

    def _fake_nav(hwnd, url):
        events.append(("navigate", hwnd, url))
        return True

    def _fail_open_tiled(*args, **kwargs):
        raise AssertionError("open_tiled should NOT be called when reusing Chrome's new tab")

    monkeypatch.setattr(windows_layout, "open_new_tab", _fake_new_tab)
    monkeypatch.setattr(windows_layout, "navigate", _fake_nav)
    monkeypatch.setattr(windows_layout, "open_tiled", _fail_open_tiled)

    reply1 = asyncio.run(chainer._handle_chain("open chrome and open a new tab"))
    assert reply1 is not None and "Chrome" in reply1 and "new tab" in reply1.lower()
    assert events == [("open_browser", "chrome"), ("new_tab", chrome_hwnd)]

    assert windows_layout.preferred_browser_window("https://www.google.com/search?q=bmw", prefer_active=True) == chrome_hwnd

    reply2 = asyncio.run(chainer._handle_chain("search for bmw"))
    assert reply2 is not None and "bmw" in reply2.lower()
    assert events[-1] == ("navigate", chrome_hwnd, "https://www.google.com/search?q=bmw")
