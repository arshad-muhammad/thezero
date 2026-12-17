"""Unit & integration tests for TheZero interaction intelligence (Priorities 1-5)."""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from thezero.act.chrome import (
    ChromeProfileCard,
    extract_profile_cards_from_ocr,
    extract_profile_cards_from_uia,
    match_profile_card,
    open_chrome_smart,
    select_chrome_profile,
)
from thezero.act.explorer import (
    explorer_matches_folder,
    navigate_explorer,
    verify_file_exists,
)
from thezero.act.ledger import ActionLedger
from thezero.audio.intent import ConversationMemory, TaskContext, classify_utterance
from thezero.capture.ocr import OcrLine, OcrResult, OcrWord, match_ocr_target
from thezero.capture.scene import SceneSnapshot, SceneTracker, verify_action_effect
from thezero.commands import parse_line
from thezero.live.resolve import Resolver
from thezero.types import Frame


def _png_frame(w: int = 400, h: int = 200, seq: int = 1, t: float = 0.0) -> Frame:
    im = Image.new("RGB", (w, h), "white")
    buf = BytesIO()
    im.save(buf, "PNG")
    return Frame(buf.getvalue(), w, h, t, seq=seq)


# ------------------------------------------------------------------ Priority 1: Ledger & Verification
def test_action_ledger_prevents_duplicate_folder_app_and_click():
    ledger = ActionLedger(task_id="t1")
    scene_dl = SceneSnapshot(
        hwnd=101,
        app_name="explorer.exe",
        window_title="Downloads - File Explorer",
        current_path=r"C:\Users\demo\Downloads",
        elements_hash="abc123",
    )
    cmd_dl = parse_line('open "Downloads"')
    dup, _prev, reason = ledger.is_duplicate(cmd_dl, scene=scene_dl)
    assert dup is True
    assert "Downloads" in reason or "already" in reason.lower()

    # Clicking already-verified button on the exact unchanged window state is skipped cleanly.
    btn_cmd = parse_line("click 120 80")
    rec = ledger.begin(btn_cmd, scene=scene_dl)
    ledger.mark_executed(rec, exec_ms=4.2)
    ledger.mark_verified(rec, passed=True, detail="dialog opened", verify_ms=11.0, after_scene=scene_dl)
    dup_click, prev_rec, _ = ledger.is_duplicate(btn_cmd, scene=scene_dl)
    assert dup_click is True
    assert prev_rec is rec

    skip_rec = ledger.begin(btn_cmd, scene=scene_dl)
    ledger.mark_skipped_duplicate(skip_rec, "already clicked")
    m = ledger.metrics()
    assert m["duplicates_prevented"] == 1
    assert m["verified_passed"] == 1

    # Once UI/screen state changes (new dialog/hash), the click is no longer treated as duplicate.
    scene_next = SceneSnapshot(
        hwnd=101,
        app_name="explorer.exe",
        window_title="Pictures - File Explorer",
        current_path=r"C:\Users\demo\Pictures",
        elements_hash="def456",
    )
    assert ledger.is_duplicate(btn_cmd, scene=scene_next)[0] is False


def test_verify_action_effect_semantic_checks(tmp_path):
    before = SceneSnapshot(hwnd=1, app_name="explorer.exe", window_title="Downloads - File Explorer", current_path=r"C:\Users\u\Downloads")
    same = SceneSnapshot(hwnd=1, app_name="explorer.exe", window_title="Downloads - File Explorer", current_path=r"C:\Users\u\Downloads")
    ok, reason = verify_action_effect(before, same, parse_line('open "Pictures"'), expected_folder=r"C:\Users\u\Pictures")
    assert ok is False
    assert "did not navigate" in reason

    chrome_picker = SceneSnapshot(hwnd=2, app_name="chrome.exe", window_title="Who's using Chrome?")
    ok_c, reason_c = verify_action_effect(before, chrome_picker, parse_line('open "Chrome"'), expected_app="chrome")
    assert ok_c is False
    assert "profile chooser" in reason_c.lower()

    sample = tmp_path / "sample.txt"
    sample.write_text("hello thezero", encoding="utf-8")
    assert verify_action_effect(before, same, parse_line("wait 100"), expected_path_exists=sample)[0] is True
    assert verify_action_effect(before, same, parse_line("wait 100"), expected_path_exists=tmp_path / "missing.txt")[0] is False


# ------------------------------------------------------------------ Priority 2: Explorer Navigation
def test_explorer_reuses_existing_window_via_sidebar_and_fallback(monkeypatch, tmp_path):
    dl = tmp_path / "Downloads"
    pic = tmp_path / "Pictures"
    dl.mkdir()
    pic.mkdir()

    import thezero.act.explorer as exp_mod

    monkeypatch.setattr(
        exp_mod,
        "resolve_known_folder",
        lambda name: (dl, "Downloads") if "download" in name.lower() else (pic, "Pictures") if "picture" in name.lower() else (None, name),
    )

    state = {"title": "Downloads - File Explorer", "path": str(dl), "hwnd": 555}
    wins = lambda: [{"hwnd": 555, "exe": "explorer.exe", "class": "CabinetWClass", "title": state["title"], "foreground": True, "minimized": False, "path": state["path"]}]

    # 1. Already at Downloads -> no duplicate open, reused window.
    r1 = navigate_explorer(
        "Downloads",
        list_windows_fn=wins,
        focus_fn=lambda _h: True,
        title_fn=lambda _h: state["title"],
        path_fn=lambda _h: state["path"],
        startfile_fn=lambda _p: (_ for _ in ()).throw(AssertionError("should not spawn duplicate explorer")),
    )
    assert r1.ok and r1.verified and r1.already_open and r1.reused_window and r1.hwnd == 555

    # 2. Switch to Pictures using existing window UIA sidebar invocation -> verified without opening new window.
    def fake_invoke(_hwnd, **kw):
        assert kw.get("title") == "Pictures"
        state["title"] = "Pictures - File Explorer"
        state["path"] = str(pic)
        return {"invoked": True, "method": "uia_select", "title": "Pictures", "x": 40, "y": 200, "w": 100, "h": 24}

    r2 = navigate_explorer(
        "Pictures",
        list_windows_fn=wins,
        focus_fn=lambda _h: True,
        invoke_fn=fake_invoke,
        title_fn=lambda _h: state["title"],
        path_fn=lambda _h: state["path"],
        startfile_fn=lambda _p: (_ for _ in ()).throw(AssertionError("should reuse existing explorer")),
    )
    assert r2.ok and r2.verified and not r2.already_open and r2.reused_window and r2.hwnd == 555
    assert "Pictures" in r2.title

    # 3. Create file and verify existence + content.
    f = pic / "sample.txt"
    f.write_text("TheZero sample text\n", encoding="utf-8")
    assert verify_file_exists(pic, "sample.txt", expected_text="TheZero sample")[0] is True


def test_explorer_ctrl_l_fallback_when_sidebar_unavailable(monkeypatch, tmp_path):
    target_dir = tmp_path / "CustomDocs"
    target_dir.mkdir()
    state = {"title": "Home - File Explorer", "path": "Home", "events": []}

    class _FakeBackend:
        def post(self, ev):
            state["events"].append(ev)
            if ev.kind == "key_up" and ev.key == "return":
                state["title"] = "CustomDocs - File Explorer"
                state["path"] = str(target_dir)

    wins = lambda: [{"hwnd": 777, "exe": "explorer.exe", "class": "CabinetWClass", "title": state["title"], "foreground": True, "minimized": False, "path": state["path"]}]
    r = navigate_explorer(
        str(target_dir),
        list_windows_fn=wins,
        focus_fn=lambda _h: True,
        invoke_fn=lambda _h, **_kw: None,
        title_fn=lambda _h: state["title"],
        path_fn=lambda _h: state["path"],
        backend_factory=_FakeBackend,
    )
    assert r.ok and r.verified and r.method == "address_bar"
    assert any(e.kind == "unicode" and str(target_dir) in (e.text or "") for e in state["events"])


# ------------------------------------------------------------------ Priority 3: TaskContext & Follow-ups
def test_task_context_and_followup_continuity(tmp_path):
    mem_path = tmp_path / "mem.json"
    mem = ConversationMemory(persist_path=mem_path)
    mem.last_app = "File Explorer"
    mem.task_context.begin_task("task-1", "Open Downloads and check files")
    mem.task_context.update_scene(
        SceneSnapshot(hwnd=10, app_name="explorer.exe", window_title="Downloads - File Explorer", current_path=r"C:\Users\u\Downloads")
    )
    mem.task_context.record_step('open "Downloads"', result="Downloads active", location=r"C:\Users\u\Downloads")
    mem.add_user("Open Downloads")

    # Follow-up preserves Explorer context and matches instant/followup cleanly.
    intent = classify_utterance("Now open Pictures", mem, platform="windows", active_app="File Explorer")
    assert intent.kind == "instant"
    assert intent.instant_intent is not None and intent.instant_intent.kind == "open"
    assert intent.instant_intent.text.lower() == "pictures"

    # Steering preserves completed steps without resetting them.
    mem.task_context.steer("Actually save it as notes.txt instead")
    assert mem.task_context.completed_steps == ['open "Downloads"']
    assert "notes.txt" in mem.task_context.pending_steps[-1]
    mem.save()

    # Reload from disk persists task context.
    mem2 = ConversationMemory(persist_path=mem_path)
    assert mem2.task_context.current_location == r"C:\Users\u\Downloads"
    assert mem2.task_context.completed_steps == ['open "Downloads"']


# ------------------------------------------------------------------ Priority 4: Chrome Profiles
def test_chrome_profile_chooser_uia_and_ocr_third_card():
    # Ordered left-to-right across chooser grid
    uia_els = [
        {"role": "AXButton", "title": "Add", "x": 700, "y": 540, "w": 80, "h": 32},
        {"role": "AXButton", "title": "Dev", "x": 520, "y": 240, "w": 120, "h": 140},
        {"role": "AXButton", "title": "Work", "x": 160, "y": 240, "w": 120, "h": 140},
        {"role": "AXButton", "title": "Personal", "x": 340, "y": 240, "w": 120, "h": 140},
    ]
    cards = extract_profile_cards_from_uia(uia_els)
    assert [c.name for c in cards] == ["Work", "Personal", "Dev"]
    assert match_profile_card("third profile", cards).name == "Dev"

    # OCR fallback splits single horizontal row via gap clustering and skips header/footer.
    ocr = OcrResult(
        text="Who's using Chrome?\nAlpha Beta Gamma",
        lines=[
            OcrLine("Who's using Chrome?", 200, 80, 260, 28, (OcrWord("Who's using Chrome?", 200, 80, 260, 28),)),
            OcrLine(
                "Alpha Beta Gamma",
                120,
                250,
                460,
                24,
                (
                    OcrWord("Alpha", 120, 250, 60, 24),
                    OcrWord("Beta", 300, 250, 50, 24),
                    OcrWord("Gamma", 500, 250, 70, 24),
                ),
            ),
            OcrLine("Add", 600, 480, 45, 22, (OcrWord("Add", 600, 480, 45, 22),)),
        ],
    )
    ocr_cards = extract_profile_cards_from_ocr(ocr)
    assert [c.name for c in ocr_cards] == ["Alpha", "Beta", "Gamma"]
    assert match_profile_card("select the third", ocr_cards).name == "Gamma"


def test_select_chrome_profile_never_assumes_click_and_verifies_transition():
    state = {"picker_open": True, "clicks": []}

    def wins():
        if state["picker_open"]:
            return [{"hwnd": 901, "exe": "chrome.exe", "class": "Chrome_WidgetWin_1", "title": "Who's using Chrome?", "foreground": True, "rect": (100, 100, 800, 600)}]
        return [{"hwnd": 902, "exe": "chrome.exe", "class": "Chrome_WidgetWin_1", "title": "New Tab - Google Chrome", "foreground": True, "rect": (100, 100, 1000, 700)}]

    class _FakeBackend:
        def post(self, ev):
            if ev.kind == "mouse_up":
                state["clicks"].append((ev.x, ev.y))
                state["picker_open"] = False

    uia_cards = [
        {"role": "AXButton", "title": "Profile One", "x": 140, "y": 240, "w": 110, "h": 130},
        {"role": "AXButton", "title": "Profile Two", "x": 300, "y": 240, "w": 110, "h": 130},
        {"role": "AXButton", "title": "Profile Three", "x": 460, "y": 240, "w": 110, "h": 130},
    ]

    res = select_chrome_profile(
        "third",
        wait_s=0.6,
        list_windows_fn=wins,
        focus_fn=lambda _h: True,
        uia_fn=lambda **_kw: uia_cards,
        invoke_fn=lambda _h, **_kw: None,
        backend_factory=_FakeBackend,
    )
    assert res.ok and res.verified and res.selected_profile == "Profile Three"
    assert res.status == "profile_selected"
    assert len(state["clicks"]) == 1 and 460 <= state["clicks"][0][0] <= 570


def test_open_chrome_asks_user_when_profile_ambiguous():
    wins = lambda: [{"hwnd": 901, "exe": "chrome.exe", "class": "Chrome_WidgetWin_1", "title": "Who's using Chrome?", "foreground": True, "rect": (0, 0, 800, 600)}]
    uia_cards = [
        {"role": "AXButton", "title": "Work", "x": 140, "y": 240, "w": 110, "h": 130},
        {"role": "AXButton", "title": "Personal", "x": 300, "y": 240, "w": 110, "h": 130},
    ]
    res = open_chrome_smart(
        "",
        list_windows_fn=wins,
        focus_fn=lambda _h: True,
        uia_fn=lambda **_kw: uia_cards,
    )
    assert res.ok is False and res.status == "needs_user"
    assert res.visible_profiles == ("Work", "Personal")


# ------------------------------------------------------------------ Priority 5: OCR + Targeting Order
def test_resolver_prefers_ax_then_ocr_then_grounder_and_guards_stale_frames():
    fr1 = _png_frame(seq=10)
    fr2 = _png_frame(seq=11)
    ocr = OcrResult(
        text="Alpha Beta Gamma",
        lines=[
            OcrLine(
                "Alpha Beta Gamma",
                40,
                50,
                320,
                22,
                (OcrWord("Alpha", 40, 50, 50, 22), OcrWord("Beta", 170, 50, 50, 22), OcrWord("Gamma", 300, 50, 60, 22)),
            )
        ],
    )
    assert match_ocr_target("third item", ocr)["label"] == "Gamma"

    async def ax_empty():
        return []

    grounder_calls = 0

    class _FakeGrounder:
        name = "fake"

        async def locate(self, target, frame):
            nonlocal grounder_calls
            grounder_calls += 1
            return (10, 10)

    # Resolver hits OCR when AX is empty and avoids calling expensive vision grounder.
    r = Resolver(ax_empty, _FakeGrounder(), lambda: fr1, ocr_fn=lambda _f: ocr)
    found = asyncio.run(r.find("third profile", wait_s=0.05))
    assert found is not None and found.via == "ocr" and found.label == "Gamma"
    assert r.stats["ocr"] == 1 and grounder_calls == 0

    # If frame sequence rotates during OCR latency, stale OCR hit is rejected cleanly -> falls back to grounder.
    seq_iter = iter([fr1, fr2, fr2])
    r_stale = Resolver(ax_empty, _FakeGrounder(), lambda: next(seq_iter, fr2), ocr_fn=lambda _f: ocr)
    found_g = asyncio.run(r_stale.find("Gamma", wait_s=0.05))
    assert found_g is not None and found_g.via == "grounder:fake" and grounder_calls == 1


def test_brain_live_verification_prevents_duplicate_open_and_tracks_ledger(tmp_path):
    from thezero.brain import Brain, BrainConfig
    from thezero.capture.ring import FrameRing
    from thezero.clock import SessionClock
    from thezero.commands import Command
    from thezero.decide.local import LocalDecider
    from thezero.providers.fake import FakeProvider
    from thezero.safety.gate import SafetyGate
    from thezero.safety.killswitch import KillSwitch

    class _CountingSink:
        def __init__(self, tracker: SceneTracker, ring: FrameRing) -> None:
            self.held = SimpleNamespace(describe=lambda: "none", keys=[], button=None)
            self.killswitch = KillSwitch()
            self.executed: list[str] = []
            self._tracker = tracker
            self._ring = ring
            self._state = {"hwnd": 100, "app": "explorer.exe", "title": "Downloads - File Explorer", "path": r"C:\Users\u\Downloads"}

        async def execute(self, cmd: Command, frame: Frame | None):
            from thezero.act.executor import ExecResult

            self.executed.append(cmd.as_written)
            if cmd.verb == "click":
                # Simulate successful click moving Explorer to Pictures
                self._state["title"] = "Pictures - File Explorer"
                self._state["path"] = r"C:\Users\u\Pictures"
                self._ring.push(Frame(_png_frame().jpeg, 400, 200, 0.2, seq=self._ring.newest().seq + 1, changed=True))
            return ExecResult(cmd, posted_t=0.1, injected=True, opened_app=cmd.args.get("text"))

        def release_all(self):
            return []

    ring = FrameRing(4)
    ring.push(Frame(_png_frame().jpeg, 400, 200, 0.0, seq=1, changed=True))
    tracker = SceneTracker()
    sink = _CountingSink(tracker, ring)

    # Patch Win32 foreground reader on scene module for deterministic cross-platform verification.
    import thezero.capture.scene as scene_mod

    orig_fg = scene_mod._win32_foreground_details
    scene_mod._win32_foreground_details = lambda: (
        sink._state["hwnd"],
        42,
        sink._state["app"],
        sink._state["title"],
        "CabinetWClass",
    )
    try:
        ledger = ActionLedger(task_id="brain-dup-test")
        task_ctx = TaskContext()
        task_ctx.begin_task("brain-dup-test", "Open Downloads then click Pictures")
        prov = FakeProvider(
            script=[
                'open "Downloads"\nclick 50 180\ndone "Switched to Pictures"\n',
            ]
        )
        clock = SessionClock()
        ks = KillSwitch()
        gate = SafetyGate(LocalDecider(), live=True, confirmations=False)
        brain = Brain(
            provider=prov,
            decider=LocalDecider(),
            ring=ring,
            executor=sink,
            gate=gate,
            clock=clock,
            killswitch=ks,
            scene=tracker,
            ledger=ledger,
            task_context=task_ctx,
            config=BrainConfig(dry_run=False, verify_done=False, max_turns=3),
        )
        res = asyncio.run(brain.run("Open Downloads then click Pictures"))
        assert res.status == "done"
        # Explorer was ALREADY at Downloads -> open "Downloads" was skipped as duplicate, click ran!
        assert 'open "Downloads"' not in sink.executed
        assert "click 50 180" in sink.executed
        assert ledger.metrics()["duplicates_prevented"] == 1
        assert ledger.metrics()["verified_passed"] == 1
        assert "click 50 180" in task_ctx.completed_steps
    finally:
        scene_mod._win32_foreground_details = orig_fg


def test_desktop_scene_detects_dialogs_and_unexpected_windows(tmp_path):
    import thezero.capture.scene as scene_mod

    tracker = SceneTracker()
    fr = _png_frame(w=800, h=600, seq=1)
    orig_fg = scene_mod._win32_foreground_details
    try:
        scene_mod._win32_foreground_details = lambda: (10, 100, "explorer.exe", "Downloads - File Explorer", "CabinetWClass")
        d1 = tracker.observe(
            fr,
            elements=[
                {"role": "AXButton", "title": "New", "x": 20, "y": 40, "w": 60, "h": 24, "focused": False},
            ],
        )
        assert d1.current.current_path.endswith("Downloads")

        # Unexpected modal dialog steals window / opens over Explorer.
        scene_mod._win32_foreground_details = lambda: (11, 100, "explorer.exe", "Confirm File Replace", "#32770")
        d2 = tracker.observe(
            _png_frame(w=800, h=600, seq=2, t=0.5),
            elements=[
                {"role": "AXDialog", "title": "Confirm File Replace", "x": 200, "y": 150, "w": 400, "h": 200},
                {"role": "AXButton", "title": "Replace", "x": 240, "y": 300, "w": 80, "h": 28, "layer": "dialog"},
                {"role": "AXButton", "title": "Cancel", "x": 340, "y": 300, "w": 80, "h": 28, "layer": "dialog"},
            ],
        )
        assert d2.meaningful and d2.app_changed and d2.dialog_opened
        assert d2.current.dialog_title == "Confirm File Replace"
        assert d2.current.dialog_buttons == ("Replace", "Cancel")
    finally:
        scene_mod._win32_foreground_details = orig_fg

