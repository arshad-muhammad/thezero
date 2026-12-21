"""Tests for Phase 3: ContextManager, Reference Resolver, TaskState & conversational workflows."""

from __future__ import annotations

import asyncio

from thezero.capture.scene import SceneSnapshot
from thezero.operator import DesktopOperator
from thezero.task_context import ContextManager, TaskStepState


class _ManualClock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_search_result_continuity_go_back_and_invalidation():
    ctx = ContextManager()
    ctx.update_scene(SceneSnapshot(hwnd=10, app_name="chrome.exe", window_title="React tutorials - Google Search"))
    ctx.record_search(
        "React tutorials",
        [
            {"title": "React Official Docs", "url": "https://react.dev"},
            {"title": "FreeCodeCamp React", "url": "https://freecodecamp.org/react"},
            {"title": "W3Schools React", "url": "https://w3schools.com/react"},
        ],
        browser="chrome",
    )

    # 1. "open the first result"
    rw1, r1 = ctx.rewrite_with_context("open the first result")
    assert rw1 == "open the first result" and r1 and r1.entity and r1.entity.label == "React Official Docs"

    # Simulate navigation to result 1
    ctx.record_navigation(url="https://react.dev", tab_title="React Official Docs", from_search_result=1)

    # 2. "go back" and "open the third one"
    rw_back, _ = ctx.rewrite_with_context("go back and open the third one")
    assert rw_back == "go back and open the third result"

    # "summarise this page" / "copy the link"
    ctx.record_navigation(url="https://w3schools.com/react", tab_title="W3Schools React", from_search_result=3)
    rw_sum, _ = ctx.rewrite_with_context("summarise this page")
    assert rw_sum == "summarise W3Schools React"
    rw_copy, _ = ctx.rewrite_with_context("copy the link")
    assert rw_copy == "copy the current URL"

    # New search invalidates previous results
    ctx.record_search("Three.js", [{"title": "Three.js Docs"}], browser="chrome")
    stale_ref = ctx.resolve_reference("the third result")
    assert not stale_ref.ok


def test_tabs_explorer_directory_invalidation_and_repeat_next():
    ctx = ContextManager()
    # 3. Tabs & previous tab
    ctx.update_scene(SceneSnapshot(hwnd=10, app_name="chrome.exe", window_title="GitHub"))
    ctx.update_scene(SceneSnapshot(hwnd=10, app_name="chrome.exe", window_title="YouTube"))
    rw_tab, ref_tab = ctx.rewrite_with_context("switch to that tab")
    assert rw_tab == "switch to tab GitHub" and ref_tab and ref_tab.entity and ref_tab.entity.label == "GitHub"

    # 4. Explorer folder & file selection + move pronoun
    ctx.update_scene(SceneSnapshot(hwnd=20, app_name="explorer.exe", window_title="Downloads - File Explorer", current_path=r"C:\Users\me\Downloads"))
    ctx.record_directory(r"C:\Users\me\Downloads", files=["report1.pdf", "report2.pdf", "notes.txt"], selected=["report1.pdf"])
    rw_mv, ref_mv = ctx.rewrite_with_context("move it to Documents")
    assert rw_mv == "move report1.pdf from Downloads to Documents" and ref_mv and ref_mv.ok

    # 5. Rename multiple files using "do the same for the next one"
    ctx.record_file_operation("rename", pattern="doc", file_name="report1.pdf")
    rw_rep, ref_rep = ctx.rewrite_with_context("do the same for the next file")
    assert "rename report2.pdf to doc_2.pdf" in rw_rep and ref_rep and ref_rep.ok

    # Changing Explorer directory invalidates previous selection
    ctx.record_directory(r"C:\Users\me\Pictures")
    assert ctx.selected_files == []
    inv = ctx.resolve_reference("the selected file")
    assert not inv.ok


def test_window_switch_corrections_interrupt_resume_and_cancel():
    ctx = ContextManager()
    # 6. Switch applications and remember previous window
    ctx.update_scene(SceneSnapshot(hwnd=1, app_name="chrome.exe", window_title="Chrome"))
    ctx.update_scene(SceneSnapshot(hwnd=2, app_name="code.exe", window_title="VS Code"))
    rw_other, ref_other = ctx.rewrite_with_context("go to the other window")
    assert rw_other == "switch to chrome.exe" and ref_other and ref_other.entity and ref_other.entity.hwnd == 1

    # Closing a window invalidates its cached UI elements
    ctx.record_ui_elements([{"role": "AXButton", "title": "Save", "x": 10, "y": 10, "w": 60, "h": 24}], hwnd=2)
    ctx.invalidate_window(2)
    assert ctx.ui_elements == []

    # 7. Task lifecycle: start -> step -> correction -> interrupt -> resume -> cancel
    task = ctx.start_task(
        "Research React",
        [
            TaskStepState("s1", "Open Chrome", "open", "chrome"),
            TaskStepState("s2", "Search React", "search", "React", depends_on=("s1",)),
            TaskStepState("s3", "Open result", "open_link", "first result", depends_on=("s2",)),
        ],
    )
    s1 = ctx.next_ready_step()
    assert s1 and s1.step_id == "s1"
    ctx.complete_current_step(verification="Chrome opened")
    s2 = ctx.next_ready_step()
    assert s2 and s2.step_id == "s2"

    cor = ctx.classify_turn("Actually, open the second one")
    assert cor.intent == "correction" and "second one" in cor.target_override
    ctx.apply_correction("Actually, open the second one", target_override="second result")
    assert task.corrections and s2.target_label == "second result"

    app_cor = ctx.classify_turn("use Firefox instead")
    assert app_cor.intent == "correction" and app_cor.app_override == "firefox"

    # Interrupt / pause -> resume -> cancel
    assert ctx.classify_turn("pause").intent == "interruption"
    ctx.pause_task()
    assert task.status == "paused"
    assert ctx.classify_turn("resume").intent == "resumption"
    resumed = ctx.resume_task()
    assert resumed and resumed.status == "active"
    assert ctx.classify_turn("Stop. Don't continue.").intent == "cancellation"
    ctx.cancel_task()
    assert task.status == "cancelled" and all(s.status in {"completed", "cancelled"} for s in task.steps)


def test_ambiguous_references_ttl_expiry_and_privacy_redaction():
    clk = _ManualClock(50.0)
    ctx = ContextManager(clock=clk, entity_ttl_s=10.0)

    # 10. Ambiguous multiple blue buttons -> asks user instead of guessing
    ctx.update_scene(SceneSnapshot(hwnd=9, app_name="app.exe", window_title="Dashboard"))
    ctx.record_ui_elements(
        [
            {"role": "AXButton", "title": "Save", "color": "blue", "x": 10, "y": 10, "w": 60, "h": 24},
            {"role": "AXButton", "title": "Export", "color": "blue", "x": 90, "y": 10, "w": 60, "h": 24},
        ],
        hwnd=9,
    )
    amb = ctx.resolve_reference("click the blue button")
    assert not amb.ok and amb.ambiguous and "Save" in amb.ask_user and "Export" in amb.ask_user

    # Multiple selected files -> ambiguous
    ctx.record_directory(r"C:\Users\me\Downloads", selected=["a.pdf", "b.pdf"])
    amb_f = ctx.resolve_reference("move it to Documents")
    assert not amb_f.ok and amb_f.ambiguous and "a.pdf" in amb_f.ask_user

    # Privacy: credential text is redacted before recording
    ctx.record_turn("type my password Hunter2", "refused")
    assert "[redacted credential input]" in ctx.recent_instructions[-1][1]
    assert "Hunter2" not in str(list(ctx.conversation))

    # TTL expiration drops stale entities
    clk.advance(15.0)
    expired = ctx.resolve_reference("the selected file")
    assert not expired.ok and ctx.ui_elements == []


def test_desktop_operator_handles_clarification_pause_resume_and_cancel():
    op = DesktopOperator()
    op.context.start_task(
        "Multi-step job",
        [
            TaskStepState("a", "Open Explorer"),
            TaskStepState("b", "Select file", depends_on=("a",)),
        ],
    )
    # Ambiguous reference asks user instead of guessing
    op.context.record_directory(r"C:\Users\me\Downloads", selected=["x.pdf", "y.pdf"])
    clar = asyncio.run(op.execute_natural("move it to Documents", live=True))
    assert clar.handled and clar.needs_clarification and not clar.verified
    assert "x.pdf" in clar.reply and "y.pdf" in clar.reply

    # Interruption -> resumption -> cancellation through DesktopOperator
    p = asyncio.run(op.execute_natural("pause", live=True))
    assert p.turn_intent == "interruption" and op.context.current_task.status == "paused"
    r = asyncio.run(op.execute_natural("resume", live=True))
    assert r.turn_intent == "resumption" and "Open Explorer" in r.reply
    c = asyncio.run(op.execute_natural("Stop. Don't continue.", live=True))
    assert c.turn_intent == "cancellation" and op.context.current_task.status == "cancelled"
