"""Tests for verified hardware controls (brightness, Bluetooth, Wi-Fi) and Chrome tab actions."""

from __future__ import annotations

import asyncio

from thezero import desktop_ops
from thezero.act import browser_tabs, hardware, windows_layout


# ---------------------------------------------------------------------------
# 1. Laptop Brightness
# ---------------------------------------------------------------------------


def test_brightness_get_set_change_and_verify():
    hardware.reset_dedup_cache()
    state = {"level": 50}

    def fake_ps(script: str):
        if "WmiSetBrightness" in script:
            for lvl in (0, 60, 70, 100):
                if f"requested = {lvl}" in script:
                    state["level"] = lvl
                    return {"status": "ok", "requested": lvl}
            return {"status": "failed", "error": "unexpected"}
        return {"status": "ok", "level": state["level"]}

    assert hardware.get_brightness(run_ps=fake_ps)["level"] == 50
    res = hardware.set_brightness(70, run_ps=fake_ps, settle_s=0.0)
    assert res["ok"] is True and res["verified"] is True and res["level"] == 70

    # Clamping over 100
    res_hi = hardware.set_brightness(150, run_ps=fake_ps, settle_s=0.0)
    assert res_hi["ok"] is True and res_hi["level"] == 100

    # Decrease from 100 -> 90 (fake_ps doesn't list 90, so test explicit 60 -> 70)
    state["level"] = 60
    res_inc = hardware.change_brightness(10, run_ps=fake_ps, settle_s=0.0)
    assert res_inc["ok"] is True and res_inc["level"] == 70

    # Duplicate rapid call returns deduplicated=True without running again
    calls = []

    def counting_ps(script: str):
        calls.append(script)
        return fake_ps(script)

    dup = hardware.set_brightness(70, run_ps=counting_ps, settle_s=0.0)
    assert dup.get("deduplicated") is True and calls == []


def test_brightness_errors_mismatch_permission_unsupported_timeout():
    hardware.reset_dedup_cache()

    # Mismatch: display refuses to move from 40%
    def stuck_ps(script: str):
        if "WmiSetBrightness" in script:
            return {"status": "ok", "requested": 80}
        return {"status": "ok", "level": 40}

    m = hardware.set_brightness(80, run_ps=stuck_ps, settle_s=0.0)
    assert m["ok"] is False and m["verified"] is False and m["status"] == "mismatch"

    # Unsupported (e.g. external desktop monitor)
    u = hardware.get_brightness(run_ps=lambda _s: {"status": "unsupported", "error": "No WMI display"})
    assert u["ok"] is False and u["status"] == "unsupported"

    # Permission denied
    p = hardware.set_brightness(55, run_ps=lambda _s: {"status": "permission_denied", "error": "Access denied"}, settle_s=0.0)
    assert p["ok"] is False and p["status"] == "permission_denied"

    # Timeout
    t = hardware.get_brightness(run_ps=lambda _s: {"status": "timeout", "error": "Timed out"})
    assert t["ok"] is False and t["status"] == "timeout"


# ---------------------------------------------------------------------------
# 2 & 3. Bluetooth & Wi-Fi Radios
# ---------------------------------------------------------------------------


def test_bluetooth_and_wifi_confirm_verify_and_errors():
    hardware.reset_dedup_cache()
    bt = {"state": "On"}
    wifi = {"state": "On"}

    def fake_bt_ps(script: str):
        if "'status'" in script and "if ('status' -eq 'status')" in script:
            return {"status": "ok", "state": bt["state"]}
        if "'off' -eq 'on'" in script:
            bt["state"] = "Off"
            return {"status": "ok", "requested": "off"}
        if "'on' -eq 'on'" in script:
            bt["state"] = "On"
            return {"status": "ok", "requested": "on"}
        return {"status": "ok", "state": bt["state"]}

    def fake_wifi_ps(script: str):
        if "if ('status' -eq 'status')" in script:
            return {"status": "ok", "state": wifi["state"]}
        if "'off' -eq 'on'" in script:
            wifi["state"] = "Off"
            return {"status": "ok", "requested": "off"}
        if "'on' -eq 'on'" in script:
            wifi["state"] = "On"
            return {"status": "ok", "requested": "on"}
        return {"status": "ok", "state": wifi["state"]}

    assert hardware.get_bluetooth_status(run_ps=fake_bt_ps)["enabled"] is True
    assert hardware.get_wifi_status(run_ps=fake_wifi_ps)["enabled"] is True

    # Disabling WITHOUT confirmation MUST be refused
    refused_bt = hardware.set_bluetooth(False, on_confirm=None, run_ps=fake_bt_ps, settle_s=0.0)
    assert refused_bt["ok"] is False and refused_bt["blocked"] is True and bt["state"] == "On"

    refused_wifi = hardware.set_wifi(False, on_confirm=lambda _p: False, run_ps=fake_wifi_ps, settle_s=0.0)
    assert refused_wifi["ok"] is False and refused_wifi["blocked"] is True and wifi["state"] == "On"

    # Disabling WITH confirmation succeeds and verifies actual state
    off_bt = hardware.set_bluetooth(False, on_confirm=lambda _p: True, run_ps=fake_bt_ps, settle_s=0.0)
    assert off_bt["ok"] is True and off_bt["verified"] is True and bt["state"] == "Off"

    off_wifi = hardware.set_wifi(False, on_confirm=lambda _p: True, run_ps=fake_wifi_ps, settle_s=0.0)
    assert off_wifi["ok"] is True and off_wifi["verified"] is True and wifi["state"] == "Off"

    # Re-enabling works without confirmation prompt
    on_wifi = hardware.set_wifi(True, run_ps=fake_wifi_ps, settle_s=0.0)
    assert on_wifi["ok"] is True and on_wifi["verified"] is True and wifi["state"] == "On"

    # Verification mismatch never reports success
    hardware.reset_dedup_cache()

    def liar_ps(script: str):
        if "if ('status' -eq 'status')" in script:
            return {"status": "ok", "state": "On"}
        return {"status": "ok", "requested": "off"}  # lies that it turned off

    mismatch = hardware.set_wifi(False, on_confirm=lambda _p: True, run_ps=liar_ps, settle_s=0.0)
    assert mismatch["ok"] is False and mismatch["verified"] is False and mismatch["status"] == "mismatch"

    # Permission denied & unsupported
    denied = hardware.set_bluetooth(True, run_ps=lambda _s: {"status": "permission_denied", "error": "DisabledByPolicy"}, settle_s=0.0)
    assert denied["ok"] is False and denied["status"] == "permission_denied"
    unsup = hardware.get_bluetooth_status(run_ps=lambda _s: {"status": "unsupported", "error": "No Bluetooth radio"})
    assert unsup["ok"] is False and unsup["status"] == "unsupported"


# ---------------------------------------------------------------------------
# 4. Chrome Tabs: identify, pin, unpin, mute, unmute
# ---------------------------------------------------------------------------


def test_tab_flag_parsing_and_identify():
    pinned, audible, muted = browser_tabs._parse_tab_flags("YouTube - Audio playing", (10, 10, 180, 34))
    assert pinned is False and audible is True and muted is False

    pinned2, audible2, muted2 = browser_tabs._parse_tab_flags("Gmail - Pinned", (10, 10, 44, 34))
    assert pinned2 is True and audible2 is False and muted2 is False

    pinned3, _a, muted3 = browser_tabs._parse_tab_flags("Spotify - Audio muted", (10, 10, 180, 34))
    assert pinned3 is False and muted3 is True

    tabs = [
        browser_tabs.BrowserTab(0, "YouTube", 10, (10, 10, 180, 34), selected=True, audible=True),
        browser_tabs.BrowserTab(1, "Gmail", 10, (200, 10, 44, 34), pinned=True),
    ]
    assert browser_tabs.match_tab(tabs, "this") == tabs[0]
    assert browser_tabs.match_tab(tabs, "current") == tabs[0]
    assert browser_tabs.match_tab(tabs, "") == tabs[0]


def test_chrome_tab_pin_mute_verified_and_failure_paths(monkeypatch):
    state = {"pinned": False, "muted": False, "menu_found": True}
    keys = []
    browser_tabs._LAST_TAB_OP.clear()

    def fake_find(_q, _hwnd=0):
        return browser_tabs.BrowserTab(
            0,
            "YouTube",
            555,
            (100, 10, 180, 34),
            selected=True,
            pinned=state["pinned"],
            muted=state["muted"],
        )

    def fake_invoke(_hwnd, *, title="", **_kw):
        if not state["menu_found"]:
            return None
        if title == "Pin":
            state["pinned"] = True
        elif title == "Unpin":
            state["pinned"] = False
        elif title in ("Mute site", "Mute tab"):
            state["muted"] = True
        elif title in ("Unmute site", "Unmute tab"):
            state["muted"] = False
        return {"invoked": True}

    monkeypatch.setattr(windows_layout, "available", lambda: True)
    monkeypatch.setattr(windows_layout, "focus_window", lambda h: True)
    monkeypatch.setattr(windows_layout, "remember_browser", lambda h: None)
    monkeypatch.setattr(windows_layout, "send_key", lambda *k: keys.append(k))
    monkeypatch.setattr(browser_tabs, "find_tab", fake_find)
    monkeypatch.setattr(browser_tabs, "_right_click_screen", lambda x, y: True)
    monkeypatch.setattr("thezero.act.windows_uia.invoke_uia_element", fake_invoke)

    r_pin = browser_tabs.pin_tab("youtube")
    assert r_pin["ok"] is True and r_pin["verified"] is True

    browser_tabs._LAST_TAB_OP.clear()
    r_already = browser_tabs.pin_tab("youtube")
    assert r_already["ok"] is True and r_already["status"] == "already"

    browser_tabs._LAST_TAB_OP.clear()
    r_unpin = browser_tabs.unpin_tab("youtube")
    assert r_unpin["ok"] is True and r_unpin["verified"] is True

    browser_tabs._LAST_TAB_OP.clear()
    r_mute = browser_tabs.mute_tab("youtube")
    assert r_mute["ok"] is True and r_mute["verified"] is True

    browser_tabs._LAST_TAB_OP.clear()
    r_unmute = browser_tabs.unmute_tab("youtube")
    assert r_unmute["ok"] is True and r_unmute["verified"] is True

    # Missing context menu item presses Esc cleanly and never claims success
    browser_tabs._LAST_TAB_OP.clear()
    state["menu_found"] = False
    r_fail = browser_tabs.mute_tab("youtube")
    assert r_fail["ok"] is False and r_fail["verified"] is False
    assert ("esc",) in keys


def test_desktop_ops_routes_hardware_and_tabs(monkeypatch):
    monkeypatch.setattr("thezero.act.hardware.get_brightness", lambda: {"ok": True, "message": "Brightness is at 50%."})
    monkeypatch.setattr("thezero.act.hardware.set_brightness", lambda lvl: {"ok": True, "message": f"Brightness set to {lvl}%."})
    monkeypatch.setattr("thezero.act.hardware.change_brightness", lambda d: {"ok": True, "message": f"Changed {d}."})
    monkeypatch.setattr("thezero.act.hardware.get_bluetooth_status", lambda: {"ok": True, "message": "Bluetooth is on."})
    monkeypatch.setattr("thezero.act.hardware.set_bluetooth", lambda en, on_confirm=None: {"ok": True, "message": f"Bluetooth {en}."})
    monkeypatch.setattr("thezero.act.hardware.get_wifi_status", lambda: {"ok": True, "message": "Wi-Fi is on."})
    monkeypatch.setattr("thezero.act.hardware.set_wifi", lambda en, on_confirm=None: {"ok": True, "message": f"Wi-Fi {en}."})
    monkeypatch.setattr(browser_tabs, "describe_tabs", lambda: "1 open tab(s): YouTube.")
    monkeypatch.setattr(browser_tabs, "pin_tab", lambda q: {"ok": True, "message": f"Pinned {q}."})
    monkeypatch.setattr(browser_tabs, "mute_tab", lambda q: {"ok": True, "message": f"Muted {q}."})

    assert "50%" in asyncio.run(desktop_ops.try_handle_ops("what is my brightness", live=True))
    assert "80%" in asyncio.run(desktop_ops.try_handle_ops("set brightness to 80%", live=True))
    assert "10" in asyncio.run(desktop_ops.try_handle_ops("increase brightness", live=True))
    assert "-10" in asyncio.run(desktop_ops.try_handle_ops("decrease brightness", live=True))
    assert "Bluetooth is on" in asyncio.run(desktop_ops.try_handle_ops("bluetooth status", live=True))
    assert "Bluetooth False" in asyncio.run(desktop_ops.try_handle_ops("turn off bluetooth", live=True, on_confirm=lambda _p: True))
    assert "Wi-Fi is on" in asyncio.run(desktop_ops.try_handle_ops("wifi status", live=True))
    assert "Wi-Fi False" in asyncio.run(desktop_ops.try_handle_ops("disable wifi", live=True, on_confirm=lambda _p: True))
    assert "YouTube" in asyncio.run(desktop_ops.try_handle_ops("identify tabs", live=True))
    assert "Pinned youtube" in asyncio.run(desktop_ops.try_handle_ops("pin the YouTube tab", live=True))
    assert "Muted" in asyncio.run(desktop_ops.try_handle_ops("mute this tab", live=True))
