"""Tests for Tier 3 zero-API-key local brain (Phases 1, 2, and 3)."""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from thezero import chainer, local_brain, local_router, routine_store
from thezero.act import windows_layout
from thezero.desktop import app as desktop_app
from thezero.desktop import engine, secrets
from thezero.types import Frame


def test_parse_click_and_type_requests():
    assert local_brain.parse_click_request("click Settings") == "Settings"
    assert local_brain.parse_click_request("press the OK button") == "OK button"
    assert local_brain.parse_click_request("tap Sign in") == "Sign in"
    # Negative guards
    assert local_brain.parse_click_request("click ctrl+c") is None
    assert local_brain.parse_click_request("click this link") is None
    assert local_brain.parse_click_request("why should I click Settings?") is None
    assert local_brain.parse_click_request("click Settings and open Notepad") is None

    assert local_brain.parse_type_request("type hello world in Search") == ("hello world", "Search")
    assert local_brain.parse_type_request('enter "python docs" into the address bar') == ("python docs", "address")
    assert local_brain.parse_type_request("explain how to type in Word") is None


def test_local_click_uia_ordinal_and_risk_guard(monkeypatch):
    clicks = []
    marks = []
    monkeypatch.setattr(windows_layout, "visible_cursor_enabled", lambda: True)
    monkeypatch.setattr(windows_layout, "glide_click", lambda x, y, **kw: (clicks.append((x, y)), True)[1])

    els = [
        {"title": "Cancel", "role": "AXButton", "x": 100, "y": 100, "w": 80, "h": 30},
        {"title": "Cancel", "role": "AXButton", "x": 240, "y": 100, "w": 80, "h": 30},
        {"title": "Delete Account", "role": "AXButton", "x": 100, "y": 200, "w": 120, "h": 36},
    ]

    # Ordinal match picks the second Cancel button (240+40, 100+15)
    res = local_brain.local_click(
        "second Cancel",
        live=True,
        elements_override=els,
        on_highlight=lambda v, a: marks.append((v, a)),
    )
    assert res["ok"] is True and res["via"] == "uia"
    assert clicks == [(280, 115)]
    assert any(v == "box" for v, _ in marks)

    # Fuzzy ASR-slip match ("setings" -> "Settings")
    fuzzy_hit = local_brain.find_uia_target(
        "setings",
        elements_override=[{"title": "Settings", "role": "AXButton", "x": 50, "y": 50, "w": 90, "h": 30}],
    )
    assert fuzzy_hit is not None and fuzzy_hit["label"] == "Settings"

    # Risky button is blocked when no confirm callback or denied
    clicks.clear()
    blocked = local_brain.local_click("Delete Account", live=True, elements_override=els, on_confirm=lambda _p: False)
    assert blocked["ok"] is False and blocked["blocked"] is True
    assert clicks == []

    # Risky button executes when user explicitly confirms
    ok = local_brain.local_click("Delete Account", live=True, elements_override=els, on_confirm=lambda _p: True)
    assert ok["ok"] is True
    assert clicks == [(160, 218)]


def test_local_click_ocr_fallback_maps_window_origin(monkeypatch):
    from PIL import Image
    import io

    clicks = []
    monkeypatch.setattr(windows_layout, "visible_cursor_enabled", lambda: True)
    monkeypatch.setattr(windows_layout, "glide_click", lambda x, y, **kw: (clicks.append((x, y)), True)[1])

    img = Image.new("RGB", (400, 200), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    fake_frame = Frame(jpeg=buf.getvalue(), width=400, height=200, t=0.0)

    def fake_recognize(_path: str):
        return {"lines": [{"text": "Settings", "x": 100, "y": 50, "w": 80, "h": 24}]}

    res = local_brain.local_click(
        "Settings",
        live=True,
        elements_override=[],  # force OCR fallback
        frame_override=(fake_frame, 500, 300),  # window top-left at (500, 300)
        recognize_file_fn=fake_recognize,
    )
    assert res["ok"] is True and res["via"] == "ocr"
    # OCR center (140, 62) + window origin (500, 300) = (640, 362)
    assert clicks == [(640, 362)]


def test_local_type_into_skips_credentials_and_pastes(monkeypatch):
    clicks = []
    pasted = []
    monkeypatch.setattr(windows_layout, "visible_cursor_enabled", lambda: True)
    monkeypatch.setattr(windows_layout, "glide_click", lambda x, y, **kw: (clicks.append((x, y)), True)[1])
    monkeypatch.setattr(windows_layout, "paste_text", lambda t: pasted.append(t))

    els = [
        {"title": "Search", "role": "AXTextField", "x": 200, "y": 40, "w": 300, "h": 34},
        {"title": "Master Password", "role": "AXTextField", "x": 200, "y": 100, "w": 300, "h": 34},
    ]

    refused = local_brain.local_type_into("secret123", "Master Password", live=True, elements_override=els)
    assert refused["ok"] is False and refused["blocked"] is True
    assert clicks == [] and pasted == []

    ok = local_brain.local_type_into("robotics", "Search", live=True, elements_override=els)
    assert ok["ok"] is True and ok["via"] == "uia"
    assert clicks == [(350, 57)] and pasted == ["robotics"]


def test_offline_semantic_router_paraphrases_and_negatives():
    expected = {
        "bring up my browser": "open chrome",
        "pop up a new tab": "open a new tab",
        "show me my open tabs": "which tabs are open",
        "split screen in half": "open 2 browsers",
        "four way split": "open 4 browsers",
        "check my downloads": "open downloads",
        "open the text editor": "open notepad",
        "pull up the calculator": "open calculator",
        "take me back a step": "undo that",
        "skip this song": "next song",
        "mute the sound": "mute",
        "refresh this page": "reload",
        "increase volume": "turn up the volume",
        "lower the volume": "turn down the volume",
        "shut this tab": "close that tab",
        "navigate back": "go back",
    }
    for phrase, target in expected.items():
        hit = local_router.route_semantic(phrase)
        assert hit is not None, phrase
        assert hit[0] == target, (phrase, hit, target)

    # Open-ended queries MUST return None
    for neg in (
        "why is my Python script throwing a KeyError",
        "summarize my last three emails from Sam",
        "what is the weather in Tokyo right now",
        "explain quantum computing",
        "florp zanzibar quux",
    ):
        assert local_router.route_semantic(neg) is None, neg


def test_routine_store_and_chainer_replay(tmp_path: Path):
    store = routine_store.RoutineStore(tmp_path / "routines.sqlite")

    reply = asyncio.run(
        chainer._handle_routines(
            "save routine morning setup as remember that my editor is VS Code, list my reminders",
            store,
            live=True,
        )
    )
    assert reply is not None and "Saved routine 'morning setup'" in reply
    listed = asyncio.run(chainer._handle_routines("list routines", store))
    assert listed is not None and "morning setup" in listed

    replayed = asyncio.run(chainer._handle_routines("run routine morning setup", store, live=True))
    assert replayed is not None and "Ran routine 'morning setup'" in replayed
    assert store.get("morning setup")["hits"] == 1

    deleted = asyncio.run(chainer._handle_routines("delete routine morning setup", store))
    assert deleted is not None and "Deleted" in deleted
    assert store.get("morning setup") is None


def test_control_center_routines_api(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    runner = engine.DesktopRunner(
        on_state=lambda _s, _d: None,
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    dummy = type("O", (), {"root": None, "runner": runner})()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), desktop_app._make_handler(dummy))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        req = urllib.request.Request(
            f"{base}/api/routines",
            data=json.dumps({"name": "focus", "steps": ["open notepad", "mute"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            created = json.loads(resp.read().decode("utf-8"))
        assert created["ok"] is True and created["routine"]["name"] == "focus"

        with urllib.request.urlopen(f"{base}/api/routines") as resp:
            listed = json.loads(resp.read().decode("utf-8"))
        assert len(listed["routines"]) == 1

        del_req = urllib.request.Request(
            f"{base}/api/routines/delete",
            data=json.dumps({"name": "focus"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(del_req) as resp:
            deleted = json.loads(resp.read().decode("utf-8"))
        assert deleted["deleted"] == 1
    finally:
        srv.shutdown()
        srv.server_close()
        runner.shutdown()


def test_export_dataset_redacts_secrets_and_formats_jsonl(tmp_path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("export_dataset", Path(__file__).resolve().parents[1] / "scripts" / "export_dataset.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    sample = runs_dir / "session1.jsonl"
    rows = [
        {"t": 0.1, "type": "user", "text": "email bob@example.com with key sk-1234567890abcdef12345678"},
        {"t": 0.2, "type": "command", "line": 'open "Chrome"'},
        {"t": 0.3, "type": "command", "line": 'done "Opened Chrome"'},
        # Rejected turn must be dropped!
        {"t": 1.0, "type": "user", "text": "delete system32"},
        {"t": 1.1, "type": "command", "line": "press delete"},
        {"t": 1.2, "type": "rejected", "reason": "hard deny"},
    ]
    sample.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    out_chatml = tmp_path / "train.jsonl"
    stats = mod.export_dataset(runs_dir, out_chatml, fmt="chatml", include_seed=True, redact_emails=True)
    assert stats["from_runs"] == 1
    assert stats["total_exported"] >= len(mod.SEED_EXAMPLES) + 1

    lines = [json.loads(ln) for ln in out_chatml.read_text(encoding="utf-8").splitlines() if ln.strip()]
    first_user = lines[0]["messages"][1]["content"]
    assert "sk-1234567890" not in first_user and ("redacted" in first_user.lower())
    assert "bob@example.com" not in first_user and "[REDACTED_EMAIL]" in first_user
    assert all("delete system32" not in json.dumps(ln) for ln in lines)

    out_alpaca = tmp_path / "alpaca.jsonl"
    mod.export_dataset(runs_dir, out_alpaca, fmt="alpaca", include_seed=False)
    alp = json.loads(out_alpaca.read_text(encoding="utf-8").splitlines()[0])
    assert {"instruction", "input", "output"} == set(alp.keys())

