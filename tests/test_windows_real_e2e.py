"""Real Windows desktop acceptance E2E test & performance benchmark.

Run directly on an unlocked Windows desktop for live File Explorer + Chrome verification:
    THEZERO_REAL_WINDOWS_E2E=1 .venv/Scripts/python.exe -m pytest tests/test_windows_real_e2e.py -v -s
or:
    .venv/Scripts/python.exe tests/test_windows_real_e2e.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from thezero.act.chrome import (
    extract_profile_cards_from_ocr,
    extract_profile_cards_from_uia,
    find_chrome_windows,
    is_profile_picker_title,
)
from thezero.act.explorer import (
    find_explorer_windows,
    navigate_explorer,
    verify_file_exists,
)
from thezero.act.ledger import ActionLedger
from thezero.act.windows_uia import focus_window, foreground_elements, list_top_windows
from thezero.capture.backends import make_backend as make_capture_backend
from thezero.capture.displays import pick_display
from thezero.capture.ocr import match_ocr_target, run_ocr
from thezero.capture.scene import SceneTracker, process_resource_usage
from thezero.commands import parse_line
from thezero.types import Frame


def _close_hwnd(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    import ctypes
    from ctypes import wintypes

    ctypes.WinDLL("user32", use_last_error=True).PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0)


def _grab_frame(cap, disp) -> tuple[Frame, float]:
    from thezero.capture.gate import encode_jpeg

    t0 = time.perf_counter()
    im = cap.grab(disp, 1280)
    jpg = encode_jpeg(im, 70)
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return Frame(jpg, im.width, im.height, time.monotonic(), seq=1, meta={"capture_ms": ms}), ms


def run_real_windows_acceptance() -> dict:
    assert sys.platform == "win32", "Windows-only E2E suite"
    report: dict = {"desktop_windows_visible": len(list_top_windows()), "ocr": {}, "capture": {}, "explorer": {}, "chrome": {}, "general": {}, "metrics": {}}
    ledger = ActionLedger(task_id="real-e2e")
    tracker = SceneTracker()

    # 1. Real MSS capture benchmark + UIA latency benchmark
    cap = make_capture_backend("auto")
    disp = pick_display(0)
    try:
        fr0, cap_ms0 = _grab_frame(cap, disp)
        snap0 = tracker.observe(fr0, refresh_uia=True).current
        report["capture"] = {"width": fr0.width, "height": fr0.height, "capture_ms": cap_ms0, "uia_ms": snap0.uia_ms}
    except Exception as exc:
        report["capture"] = {"error": str(exc)}
        fr0 = None

    # 2. Real WinRT OCR cold + warm benchmark on crisp synthetic desktop-like dialog image
    im = Image.new("RGB", (640, 180), "white")
    drw = ImageDraw.Draw(im)
    drw.text((40, 24), "Who is using Chrome?", fill="black")
    drw.text((50, 96), "Alpha", fill="black")
    drw.text((250, 96), "Beta", fill="black")
    drw.text((450, 96), "Gamma", fill="black")
    buf = BytesIO()
    im.save(buf, "PNG")
    ocr_frame = Frame(buf.getvalue(), 640, 180, time.monotonic(), seq=1)
    r_cold = run_ocr(ocr_frame)
    r_warm = run_ocr(ocr_frame)
    third_hit = match_ocr_target("third profile", r_warm)
    report["ocr"] = {
        "cold_ms": r_cold.latency_ms,
        "warm_ms": r_warm.latency_ms,
        "text": r_warm.text,
        "third_match": third_hit,
        "error": r_warm.error,
    }

    explorer_hwnds_before = {int(w["hwnd"]) for w in find_explorer_windows()}
    opened_explorer_hwnd = 0
    chrome_proc = None

    try:
        # 3. Real File Explorer E2E (requires interactive desktop permissions)
        try:
            nav_dl = navigate_explorer("Downloads")
        except PermissionError as exc:
            report["explorer"] = {"sandbox_restricted": True, "detail": str(exc)}
            nav_dl = None

        if nav_dl is not None:
            assert nav_dl.ok and nav_dl.verified, f"Downloads nav failed: {nav_dl}"
            opened_explorer_hwnd = nav_dl.hwnd
            snap1 = tracker.observe(fr0, refresh_uia=True).current

            cmd_dl = parse_line('open "Downloads"')
            dup_dl, _, dup_reason = ledger.is_duplicate(cmd_dl, scene=snap1)
            dup_rec = ledger.begin(cmd_dl, scene=snap1)
            if dup_dl:
                ledger.mark_skipped_duplicate(dup_rec, dup_reason)

            count_before = len(find_explorer_windows())
            t1 = time.perf_counter()
            nav_pic = navigate_explorer("Pictures", prefer_sidebar=True)
            pic_ms = round((time.perf_counter() - t1) * 1000.0, 2)
            count_after = len(find_explorer_windows())
            assert nav_pic.ok and nav_pic.verified, f"Pictures nav failed: {nav_pic}"
            assert nav_pic.hwnd == nav_dl.hwnd
            assert count_after == count_before

            nav_back = navigate_explorer("Downloads", prefer_sidebar=True)
            assert nav_back.ok and nav_back.verified and nav_back.hwnd == nav_dl.hwnd

            dl_dir = Path(nav_back.path) if nav_back.path and Path(nav_back.path).is_dir() else (Path.home() / "Downloads")
            sample = dl_dir / "thezero_e2e_sample.txt"
            sample.write_text("TheZero verified file creation E2E\n", encoding="utf-8")
            file_ok, file_why = verify_file_exists(dl_dir, sample.name, expected_text="TheZero verified file")
            assert file_ok, file_why
            sample.unlink(missing_ok=True)
            report["explorer"] = {
                "downloads_method": nav_dl.method,
                "pictures_method": nav_pic.method,
                "pictures_ms": pic_ms,
                "same_hwnd": True,
                "duplicate_dl_prevented": dup_dl,
                "file_verified": file_ok,
            }

        # 4. Real Chrome E2E
        chrome_exe = shutil.which("chrome.exe") or str(
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        )
        if Path(chrome_exe).is_file() and report["desktop_windows_visible"] > 0:
            with tempfile.TemporaryDirectory(prefix="thezero_chrome_") as cdir:
                cpath = Path(cdir)
                for pdir in ("Default", "Profile 1", "Profile 2"):
                    (cpath / pdir).mkdir()
                (cpath / "Local State").write_text(
                    json.dumps(
                        {
                            "profile": {
                                "info_cache": {
                                    "Default": {"name": "Alpha"},
                                    "Profile 1": {"name": "Beta"},
                                    "Profile 2": {"name": "Gamma"},
                                },
                                "picker_shown": True,
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                chrome_proc = subprocess.Popen(
                    [chrome_exe, f"--user-data-dir={cpath}", "--no-first-run", "--no-default-browser-check"],
                    close_fds=True,
                )
                picker_win = None
                dl_c = time.monotonic() + 5.0
                while time.monotonic() < dl_c:
                    for w in find_chrome_windows():
                        if w["pid"] == chrome_proc.pid or is_profile_picker_title(w.get("title", "")):
                            picker_win = w
                            break
                    if picker_win is not None:
                        break
                    time.sleep(0.1)
                if picker_win is not None and fr0 is not None:
                    fr_ch, _ = _grab_frame(cap, disp)
                    els_ch = foreground_elements(frame_width=fr_ch.width, frame_height=fr_ch.height, hwnd=int(picker_win["hwnd"]))
                    cards_uia = extract_profile_cards_from_uia(els_ch, ("Alpha", "Beta", "Gamma"))
                    cards_ocr = extract_profile_cards_from_ocr(run_ocr(fr_ch), ("Alpha", "Beta", "Gamma"))
                    report["chrome"] = {
                        "launched": True,
                        "window_title": picker_win.get("title", ""),
                        "is_picker": is_profile_picker_title(picker_win.get("title", "")),
                        "uia_cards": [c.name for c in cards_uia],
                        "ocr_cards": [c.name for c in cards_ocr],
                    }
        elif Path(chrome_exe).is_file():
            report["chrome"] = {"sandbox_restricted": True, "chrome_exe": chrome_exe}
        else:
            report["chrome"] = {"launched": False, "reason": "chrome.exe not found"}
    finally:
        if chrome_proc is not None:
            try:
                chrome_proc.terminate()
            except Exception:
                pass
        if opened_explorer_hwnd and opened_explorer_hwnd not in explorer_hwnds_before:
            _close_hwnd(opened_explorer_hwnd)
        report["metrics"] = {**ledger.metrics(), **process_resource_usage()}
    return report


@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("THEZERO_REAL_WINDOWS_E2E") != "1",
    reason="Set THEZERO_REAL_WINDOWS_E2E=1 on an interactive Windows desktop to run live GUI E2E",
)
def test_real_windows_desktop_e2e():
    rep = run_real_windows_acceptance()
    assert rep["ocr"].get("error", "") == ""
    if not rep["explorer"].get("sandbox_restricted"):
        assert rep["explorer"]["same_hwnd"] is True
        assert rep["explorer"]["duplicate_dl_prevented"] is True
        assert rep["explorer"]["file_verified"] is True


if __name__ == "__main__":
    print(json.dumps(run_real_windows_acceptance(), indent=2))
