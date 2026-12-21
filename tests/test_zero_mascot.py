"""Tests for the ZERO 3D mascot, WebSocket bridge, static server route, and overlay replacement."""

from __future__ import annotations

import gc
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from thezero.desktop import app as desktop_app
from thezero.desktop import overlay as ov_mod
from thezero.desktop import secrets
from thezero.desktop.mascot_bridge import MascotBridge, map_mascot_state
from thezero.desktop.zero_mascot_tk import ZeroMascotAnimator, _build_pebble_base, render_zero_frame


def test_mascot_state_mapping_covers_all_canonical_states():
    assert map_mascot_state("ambient") == "idle"
    assert map_mascot_state("ready") == "idle"
    assert map_mascot_state("listening") == "listening"
    assert map_mascot_state("speech_detected") == "listening"
    assert map_mascot_state("thinking") == "thinking"
    assert map_mascot_state("acting") == "thinking"
    assert map_mascot_state("executing") == "thinking"
    assert map_mascot_state("confirming") == "thinking"
    assert map_mascot_state("speaking") == "speaking"
    assert map_mascot_state("done") == "completed"
    assert map_mascot_state("completed") == "completed"
    assert map_mascot_state("error") == "error"
    assert map_mascot_state("paused") == "paused"


def test_mascot_bridge_publish_clamps_levels():
    bridge = MascotBridge(port=0)
    snap = bridge.publish(state="listening", level=1.7, speaker_level=-0.4, hidden=False)
    assert snap["state"] == "listening"
    assert snap["level"] == 1.0
    assert snap["speaker_level"] == 0.0
    assert snap["hidden"] is False


def test_render_zero_frame_is_wide_organic_pebble_transparent():
    base = _build_pebble_base(252, 252)
    im = render_zero_frame(84, state="idle", base_pebble=base)
    assert im.mode == "RGBA" and im.size == (84, 84)
    # Corners must be transparent (not an opaque square box!)
    assert im.getpixel((0, 0))[3] == 0
    assert im.getpixel((83, 0))[3] == 0
    # Body bounding box must be wider horizontally than vertically (not a circle!)
    body_alpha = base.split()[3]
    bbox = body_alpha.getbbox()
    assert bbox is not None
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    assert w > h * 1.25, f"Expected wide pebble silhouette, got {w}x{h}"

    # All 7 states render cleanly
    for st in ("idle", "listening", "thinking", "speaking", "completed", "error", "paused"):
        out = render_zero_frame(84, state=st, base_pebble=base)
        assert out.size == (84, 84)


def test_overlay_uses_zero_mascot_instead_of_legacy_orb(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    ov = ov_mod.FloatingOverlay(
        on_open_dashboard=lambda: None,
        on_quit=lambda: None,
        auto_start_voice=False,
    )
    ov._build()
    try:
        assert isinstance(ov._animator, ZeroMascotAnimator)
        ov._animator.set_state("thinking")
        assert ov._animator.mascot_state == "thinking"
        ov._animator.set_level(0.6)
        assert ov._animator.tick() > 0
    finally:
        if ov.root is not None:
            ov.root.destroy()
        del ov
        gc.collect()


def test_control_center_serves_threejs_mascot_safely(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(secrets, "_state_dir", lambda: tmp_path)
    dummy = type("O", (), {"root": None, "runner": None})()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), desktop_app._make_handler(dummy))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/mascot/") as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
        assert "zero-canvas" in html

        with urllib.request.urlopen(f"{base}/mascot/zero.js") as resp:
            assert "javascript" in resp.headers.get("Content-Type", "")
            js = resp.read().decode("utf-8")
        assert "ZeroMascot" in js and "MeshPhysicalMaterial" in js

        # Path traversal must be blocked!
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/mascot/../../pyproject.toml")
        assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_standalone_threejs_assets_present_offline():
    root = Path(__file__).resolve().parents[1] / "zero-mascot"
    assert (root / "index.html").is_file()
    assert (root / "zero.js").is_file()
    assert (root / "vendor" / "three.module.min.js").is_file()
