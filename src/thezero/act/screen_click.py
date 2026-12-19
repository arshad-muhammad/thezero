"""Two-stage coarse-to-fine vision screen clicking (Windows).

Adapted from Line's `screen_click.py` to use TheZero's own `Provider` contract:
1. Captures the target window in real physical pixels (`PER_MONITOR_V2` DPI awareness),
   downscaled to width <= 1100 px JPEG, including the pointer position for deictic words
   ("this", "that", "it").
2. Stage 1 asks the configured vision provider for an approximate `(x, y, what)` (or
   `{"already": true}` / `{"x": null}`).
3. Stage 2 crops a 560x400 real-pixel region around the Stage 1 guess and re-asks for the
   exact center, correcting downscale drift (~40 px).
4. Moves the real cursor with a smoothstep glide and clicks.
"""

from __future__ import annotations

import asyncio
import ctypes
import io
import json
import logging
import re
import sys
import time
from typing import Any

from ..types import Frame, Message
from . import windows_layout

log = logging.getLogger("thezero.screen_click")

ALREADY = (-1, -1, "already")
ALREADY_TEXT = "__already__"
NOT_THERE = (-2, -2, "not there")


def _grab_window(hwnd: int):
    """Capture `hwnd` in physical pixels, returning `(PIL.Image, (ox, oy), (cx, cy))`."""
    from PIL import ImageGrab

    with windows_layout.PhysicalPixels():
        user32 = windows_layout._user32
        rect = (ctypes.c_long * 4)()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        img = ImageGrab.grab(bbox=(rect[0], rect[1], rect[2], rect[3]), all_screens=True)
        cur = (ctypes.c_long * 2)()
        user32.GetCursorPos(ctypes.byref(cur))
    return img, (int(rect[0]), int(rect[1])), (int(cur[0]), int(cur[1]))


def _encode_jpeg(img, quality: int = 84) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


async def _ask_provider(provider: Any, prompt: str, frame: Frame, max_tokens: int = 400) -> str:
    chunks: list[str] = []
    async with asyncio.timeout(12.0):
        async for delta in provider.stream(
            [Message("user", prompt)],
            images=[frame],
            max_tokens=max_tokens,
        ):
            chunks.append(str(delta))
    return "".join(chunks).strip()


def _parse_json_obj(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return {}
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


async def _refine(
    provider: Any,
    img,
    origin: tuple[int, int],
    point: tuple[int, int],
    what: str,
    words: str,
) -> tuple[int, int] | None:
    """Crop 560x400 real pixels around `point` and ask for the exact center of `what`."""
    ox, oy = origin
    crop_w, crop_h = min(560, img.width), min(400, img.height)
    cx, cy = point[0] - ox, point[1] - oy
    left = max(0, min(img.width - crop_w, cx - crop_w // 2))
    top = max(0, min(img.height - crop_h, cy - crop_h // 2))
    crop = img.crop((left, top, left + crop_w, top + crop_h))
    frame = Frame(jpeg=_encode_jpeg(crop, quality=90), width=crop.width, height=crop.height, t=time.monotonic())
    prompt = (
        f'Close-up ({crop.width}x{crop.height} px) of part of the screen. '
        f'The user said "{words}" and the target is: {what}. '
        'Reply with JSON only, on one line: {"x": <int>, "y": <int>} at the centre of the clickable target '
        'in THIS image (for a video, its thumbnail or its title), or {"x": null} if it is not in this image.'
    )
    try:
        raw = await _ask_provider(provider, prompt, frame, max_tokens=200)
        d = _parse_json_obj(raw)
    except Exception as exc:
        log.debug("screen_click refine failed: %s", exc)
        return None
    if not isinstance(d.get("x"), (int, float)) or not isinstance(d.get("y"), (int, float)):
        return None
    if not (0 <= d["x"] <= crop.width and 0 <= d["y"] <= crop.height):
        return None
    return ox + left + round(d["x"]), oy + top + round(d["y"])


async def _find_in_window(provider: Any, hwnd: int, words: str) -> tuple[int, int, str] | None:
    t0 = time.perf_counter()
    img, (ox, oy), (cx, cy) = await asyncio.to_thread(_grab_window, hwnd)
    scale = img.width / 1100.0 if img.width > 1100 else 1.0
    small = img.resize((round(img.width / scale), round(img.height / scale))) if scale > 1.0 else img
    px, py = round((cx - ox) / scale), round((cy - oy) / scale)
    pointer = (
        f"The mouse pointer is at ({px}, {py}) in this image."
        if 0 <= px < small.width and 0 <= py < small.height
        else "The mouse pointer is not over this window."
    )
    frame = Frame(jpeg=_encode_jpeg(small, quality=82), width=small.width, height=small.height, t=time.monotonic())
    prompt = (
        f'The user is looking at this window ({small.width}x{small.height} pixels) and said: "{words}". '
        "Work out the ONE thing on screen they want clicked: a video, a channel name, a link, a button, or a tab. "
        f"{pointer} 'This', 'that' or 'it' means the item under or nearest the pointer, or the most prominent one "
        "if the pointer is not on an item. 'First', 'second' and so on count the normal items of the main list, "
        "top to bottom then left to right (skip ads; skip Shorts only when normal videos are also shown). "
        'If the screen already IS what they asked for, reply {"x": null, "already": true}. '
        'Reply with JSON only, on one line: {"x": <int>, "y": <int>, "what": "<short name, <=6 words>"} '
        'at the centre of that item, or {"x": null, "why": "<short reason>"} if not visible.'
    )
    raw = await _ask_provider(provider, prompt, frame, max_tokens=400)
    d = _parse_json_obj(raw)
    if d.get("already"):
        log.info("screen_click %r: already open (%.2fs)", words[:60], time.perf_counter() - t0)
        return ALREADY
    if not isinstance(d.get("x"), (int, float)) or not isinstance(d.get("y"), (int, float)):
        log.info("screen_click %r: not found in %.2fs (%s)", words[:60], time.perf_counter() - t0, raw[:120])
        return NOT_THERE if ("x" in d and d.get("x") is None) else None

    x = ox + round(float(d["x"]) * scale)
    y = oy + round(float(d["y"]) * scale)
    what = str(d.get("what") or "it").strip()
    if img.width > 560 or img.height > 400:
        fine = await _refine(provider, img, (ox, oy), (x, y), what, words)
        if fine is not None:
            x, y = fine
    log.info("screen_click %r -> (%d, %d) %r in %.2fs", words[:60], x, y, what[:60], time.perf_counter() - t0)
    return x, y, what


async def locate(provider: Any, hwnd: int, words: str) -> tuple[int, int, str] | None:
    if sys.platform != "win32" or provider is None or not getattr(provider, "supports_images", True):
        return None
    return await _find_in_window(provider, hwnd, words)


async def act(provider: Any, hwnd: int, words: str, *, live: bool = True) -> str | None:
    """Focus `hwnd`, locate `words` via two-stage vision, glide the pointer there, and click."""
    if sys.platform != "win32" or provider is None or not getattr(provider, "supports_images", True):
        return None
    await asyncio.to_thread(windows_layout.focus_window, hwnd)
    await asyncio.sleep(0.12)
    for attempt in (1, 2):
        spot = await _find_in_window(provider, hwnd, words)
        if spot is ALREADY:
            return ALREADY_TEXT
        if spot is NOT_THERE:
            return None
        if spot is not None:
            x, y, what = spot
            if live:
                await asyncio.to_thread(windows_layout.glide_click, x, y, 0.30)
            return what
        if attempt == 1:
            await asyncio.sleep(1.0)
    return None
