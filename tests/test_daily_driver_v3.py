"""Tests for reminders, close-tab, global media, auto-learning helpers, and Control Center APIs."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from thezero import chainer
from thezero.act import browser_tabs, windows_layout
from thezero.desktop import app as app_mod
from thezero.desktop import engine, secrets
from thezero.memory_store import MemoryStore
from thezero.reminders import ReminderStore, parse_reminder
from thezero.shortcuts import ShortcutStore


def test_parse_reminder_relative_and_clock():
    now = 1_700_000_000.0
    r1 = parse_reminder("remind me in 5 minutes to check email", now=now)
    assert r1 is not None and r1[0] == "check email" and abs(r1[1] - (now + 300.0)) < 1e-6

    r2 = parse_reminder("remind me in thirty seconds to stretch", now=now)
    assert r2 is not None and r2[0] == "stretch" and abs(r2[1] - (now + 30.0)) < 1e-6

    r3 = parse_reminder("remind me at 6:30 pm to call Sam", now=now)
    assert r3 is not None and r3[0] == "call Sam" and r3[1] > now

    assert parse_reminder("remind me soon") is None


def test_reminder_store_atomic_fire_and_cancel(tmp_path: Path):
    fired: list[tuple[str, str]] = []
    store = ReminderStore(tmp_path / "reminders.sqlite", on_fire=lambda rid, txt: fired.append((rid, txt)))

    r = store.add("Stretch", time.time() - 1.0)
    r2 = store.add("Call Sam", time.time() + 3600.0)
    assert len(store.list_pending()) == 2

    due = store.fire_due()
    assert len(due) == 1 and due[0]["id"] == r["id"]
    # Calling fire_due again must never double-fire
    assert store.fire_due() == []
    assert len(fired) == 1 and fired[0][1] == "Stretch"

    assert store.cancel(r2["id"]) == 1
    assert store.list_pending() == []


def test_chainer_close_tab_reminders_and_global_media(tmp_path: Path, monkeypatch):
    rem = ReminderStore(tmp_path / "rem.sqlite")
    set_reply = asyncio.run(chainer.try_handle_fast("remind me in 5 minutes to drink water", reminder_store=rem))
    assert set_reply is not None and "drink water" in set_reply
    listed = asyncio.run(chainer.try_handle_fast("list reminders", reminder_store=rem))
    assert listed is not None and "drink water" in listed
    cancelled = asyncio.run(chainer.try_handle_fast("cancel reminder drink water", reminder_store=rem))
    assert cancelled is not None and "Cancelled 1" in cancelled

    monkeypatch.setattr(browser_tabs, "close_tab", lambda q: {"ok": True, "title": "YouTube"})
    closed = asyncio.run(chainer._handle_browser_tabs("close the YouTube tab"))
    assert closed == "Closed tab: YouTube."

    sent: list[tuple[str, ...]] = []
    monkeypatch.setattr(windows_layout, "send_key", lambda *keys: sent.append(keys))
    assert asyncio.run(chainer._handle_global_media("next song")) == "Next track."
    assert asyncio.run(chainer._handle_global_media("pause music")) == "Play / pause music."
    assert sent == [("media_next",), ("media_play_pause",)]


def test_shortcut_and_memory_management_helpers(tmp_path: Path):
    sc = ShortcutStore(tmp_path / "sc.sqlite")
    sc.learn("open my docs", intent="fast_cmd", slots={"cmd": 'open "Documents"'}, confidence=0.95)
    rows = sc.list_all()
    assert len(rows) == 1
    assert sc.delete(rows[0]["id"]) == 1
    assert sc.list_all() == []

    mem = MemoryStore(tmp_path / "mem.sqlite")
    mem.remember("Favorite editor is VS Code", fact_key="editor")
    assert len(mem.list_active()) == 1


def _http_json(url: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_control_center_brain_panels_api(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    runner = engine.DesktopRunner(
        on_state=lambda _s, _d: None,
        on_answer=lambda _a: None,
        on_confirm=lambda _p: True,
    )
    dummy = type("O", (), {"root": None, "runner": runner})()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), app_mod._make_handler(dummy))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        # HTML includes new cards
        with urllib.request.urlopen(f"{base}/") as r:
            html = r.read().decode("utf-8")
        assert "Brain Latency" in html and "Memories (FTS5)" in html and "Learned Shortcuts" in html and "Reminders" in html

        # Metrics
        m = _http_json(f"{base}/api/metrics")
        assert m["ok"] is True and "fast_avg_ms" in m["metrics"]

        # Memories CRUD
        created = _http_json(f"{base}/api/memories", {"content": "I prefer Brave"})
        mid = created["memory"]["id"]
        assert len(_http_json(f"{base}/api/memories")["memories"]) == 1
        assert _http_json(f"{base}/api/memories/delete", {"id": mid})["deleted"] == 1

        # Shortcuts list & delete
        runner.shortcuts.learn("show my inbox", intent="fast_cmd", slots={"cmd": 'open "https://mail.google.com"'})
        scs = _http_json(f"{base}/api/shortcuts")["shortcuts"]
        assert len(scs) == 1
        assert _http_json(f"{base}/api/shortcuts/delete", {"id": scs[0]["id"]})["deleted"] == 1

        # Reminders CRUD
        rem = _http_json(f"{base}/api/reminders", {"text": "remind me in 10 minutes to take a break"})
        rid = rem["reminder"]["id"]
        assert len(_http_json(f"{base}/api/reminders")["reminders"]) == 1
        assert _http_json(f"{base}/api/reminders/delete", {"id": rid})["deleted"] == 1
    finally:
        srv.shutdown()
        srv.server_close()
        runner.shutdown()
