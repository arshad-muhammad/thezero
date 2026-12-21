"""Phase 6: Reliability, Concurrency, Security, Diagnostics & Stress Tests."""

from __future__ import annotations

import threading
import time

from thezero.act.action_engine import (
    ActionRequest,
    ActionTarget,
    UniversalActionEngine,
    WindowLockManager,
    is_non_idempotent,
)
from thezero.capture.scene import SceneSnapshot
from thezero.desktop import mascot_bridge
from thezero.diagnostics import DiagnosticsHub
from thezero.operator import DesktopOperator
from thezero.safety.killswitch import KillSwitch


class _StaticScene:
    def __init__(self, hwnd: int = 100) -> None:
        self.snap = SceneSnapshot(hwnd=hwnd, app_name="app.exe", window_title="Bench")
        self.last = self.snap
        self.last_table = None

    def observe(self, _frame=None, *, elements=None, refresh_uia=False, uia_budget_s=0.22):
        class _D:
            previous = self.snap
            current = self.snap

        return _D()


def test_non_idempotent_actions_never_auto_retry():
    assert is_non_idempotent("click_button", "Submit order")
    assert is_non_idempotent("click_button", "Pay now")
    assert is_non_idempotent("click_button", "Send email")
    assert not is_non_idempotent("click_button", "Refresh")

    calls = {"n": 0}

    def failing_invoker(hwnd, **kw):
        calls["n"] += 1
        return {"invoked": False, "stale": True, "method": "stale_rect", "title": kw["title"]}

    diag = DiagnosticsHub()
    eng = UniversalActionEngine(
        scene=_StaticScene(),
        diagnostics=diag,
        uia_invoker=failing_invoker,
        elements_provider=lambda h: [],
        ocr_finder=lambda q, **kw: None,
        focus_fn=lambda h: True,
        on_confirm=lambda _p: True,
    )
    out = eng.execute(
        ActionRequest(
            kind="click_button",
            target=ActionTarget(name="Send", hwnd=100),
            max_retries=3,
        )
    )
    assert not out.ok and calls["n"] == 1 and out.attempts == 1


def test_inflight_duplicate_suppression_and_parallel_different_windows():
    entered = threading.Event()
    release = threading.Event()
    diag = DiagnosticsHub()
    locks = WindowLockManager()

    def slow_invoker(hwnd, **kw):
        if hwnd == 1:
            entered.set()
            release.wait(timeout=2.0)
        return {"invoked": True, "method": "uia_invoke", "title": kw["title"], "x": 10, "y": 10, "w": 50, "h": 24}

    eng = UniversalActionEngine(
        scene=_StaticScene(1),
        diagnostics=diag,
        lock_manager=locks,
        uia_invoker=slow_invoker,
        focus_fn=lambda h: True,
    )

    results: dict[str, object] = {}

    def run_win1():
        results["w1"] = eng.click_button("Refresh", hwnd=1)

    t1 = threading.Thread(target=run_win1)
    t1.start()
    assert entered.wait(timeout=1.0)

    # Identical action on SAME window while in-flight -> skipped immediately!
    dup = eng.click_button("Refresh", hwnd=1)
    assert dup.ok and dup.status == "skipped_duplicate"

    # Unrelated window executes cleanly in parallel without blocking!
    other = eng.click_button("Refresh", hwnd=2)
    assert other.ok and other.status == "verified"

    release.set()
    t1.join(timeout=2.0)
    assert results["w1"].ok and locks.active_count() == 0


def test_engine_crash_isolation_and_diagnostics_redaction():
    diag = DiagnosticsHub()

    def explode_focus(hwnd):
        raise RuntimeError("focus crash with sk-1234567890abcdef1234567890")

    eng = UniversalActionEngine(
        scene=_StaticScene(),
        diagnostics=diag,
        focus_fn=explode_focus,
    )
    out = eng.execute(ActionRequest(kind="click_button", target=ActionTarget(name="Refresh", hwnd=100), max_retries=0))
    assert not out.ok and eng.locks.active_count() == 0

    diag.record(kind="action", name="test_err", status="failed", reason="Bearer secret_token_xyz_12345")
    recent_str = str(diag.recent(10))
    assert "secret_token_xyz_12345" not in recent_str
    assert "sk-1234567890abcdef1234567890" not in recent_str
    summary = diag.summary()
    assert "latency_p50_ms" in summary and "latency_p95_ms" in summary and "resources" in summary


def test_websocket_origin_security():
    assert mascot_bridge.is_allowed_origin(None)
    assert mascot_bridge.is_allowed_origin("")
    assert mascot_bridge.is_allowed_origin("null")
    assert mascot_bridge.is_allowed_origin("http://127.0.0.1:8765")
    assert mascot_bridge.is_allowed_origin("http://localhost:3000")
    assert mascot_bridge.is_allowed_origin("file://")
    assert not mascot_bridge.is_allowed_origin("https://evil.example.com")
    assert not mascot_bridge.is_allowed_origin("http://attacker.local:9999")


def test_stress_250_consecutive_actions_bounded_memory_and_latency():
    diag = DiagnosticsHub(maxlen=500)
    eng = UniversalActionEngine(
        scene=_StaticScene(),
        diagnostics=diag,
        uia_invoker=lambda hwnd, **kw: {"invoked": True, "method": "uia_invoke", "title": kw["title"], "x": 10, "y": 10, "w": 50, "h": 24},
        focus_fn=lambda h: True,
    )
    t0 = time.perf_counter()
    for i in range(250):
        out = eng.execute(
            ActionRequest(
                kind="click_button",
                target=ActionTarget(name=f"Item {i}", hwnd=100),
                allow_duplicate=True,
            )
        )
        assert out.ok and out.verified
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    summary = diag.summary()
    assert len(eng.ledger.records) <= eng.ledger.MAX_RECORDS  # bounded <= 200
    assert eng.locks.active_count() == 0
    assert summary["verified_actions"] == 250
    assert summary["latency_p95_ms"] < 50.0
    assert elapsed_ms < 5000.0


def test_rapid_interruption_and_killswitch_cycles():
    op = DesktopOperator()
    for i in range(50):
        ks = KillSwitch()
        ks.trigger(f"interrupt_{i}")
        eng = UniversalActionEngine(scene=_StaticScene(), killswitch=ks, diagnostics=op.diagnostics)
        out = eng.click_button("Refresh", hwnd=100)
        assert not out.ok and out.status == "cancelled" and eng.locks.active_count() == 0
    assert op.diagnostics.summary()["status_counts"].get("cancelled", 0) >= 50
