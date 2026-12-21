"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""

from __future__ import annotations

import asyncio
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Callable

from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .mapping import Mapping

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}
WINDOWS_TYPE_GAP_S = 0.004


@dataclass
class ExecResult:
    command: Command
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None  # session time the last OS event was posted
    # A remote client's own clock when it posted the input (its ack's `at`),
    # comparable with frames' `captured`; None for local input.
    posted_client_t: float | None = None
    injected: bool = False
    error: str | None = None
    opened_app: str | None = None


class Executor:
    def __init__(self, backend, clock: SessionClock, killswitch: KillSwitch | None = None, live: bool = False):
        self.backend = backend
        self.clock = clock
        self.killswitch = killswitch or KillSwitch()
        self.live = live
        self.user_event_count: Callable[[], int] | None = None
        self.held = HeldState()
        # Where the last posted pointer event went, and where the held mouse
        # button went down: release_all lets go there.
        self.pointer: tuple[float, float] | None = None
        self.pressed_at: tuple[float, float] | None = None
        self.on_highlight: Callable[[str, dict], None] | None = None
        self.glide_cursor: bool = False

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb in ELEMENT_VERBS:
            el = cmd.args.get("element")
            if isinstance(el, dict) and all(k in el for k in ("x", "y", "w", "h")) and frame is not None:
                is_win_live = self.live and getattr(self.backend, "name", "") == "sendinput"
                # Prefer semantic UIA Invoke/Selection/Focus on Windows before falling back to raw pixels.
                if is_win_live and sys.platform == "win32" and cmd.verb in {"el_press", "el_focus"}:
                    el_title = str(el.get("title") or el.get("label") or "").strip()
                    el_auto_id = str(el.get("auto_id") or el.get("identifier") or "").strip()
                    if el_title or el_auto_id:
                        try:
                            import ctypes

                            from .windows_uia import invoke_uia_element

                            fg_hwnd = int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow() or 0)
                            if fg_hwnd:
                                el_role = str(el.get("role") or "").strip()
                                uia_res = await asyncio.to_thread(
                                    invoke_uia_element,
                                    fg_hwnd,
                                    title=el_title,
                                    auto_id=el_auto_id,
                                    roles={el_role} if el_role else None,
                                    focus_only=(cmd.verb == "el_focus"),
                                    time_budget_s=0.22,
                                )
                                if uia_res is not None:
                                    if self.glide_cursor and not self.killswitch.stopped:
                                        rx = float(uia_res.get("x") or el.get("x") or 0.0)
                                        ry = float(uia_res.get("y") or el.get("y") or 0.0)
                                        rw = float(uia_res.get("w") or el.get("w") or 0.0)
                                        rh = float(uia_res.get("h") or el.get("h") or 0.0)
                                        if rw > 0 and rh > 0:
                                            gx, gy = int(rx + rw / 2), int(ry + rh / 2)
                                            if self.on_highlight is not None:
                                                try:
                                                    self.on_highlight("circle", {"x": gx, "y": gy, "r": 20})
                                                    if el_title:
                                                        self.on_highlight(
                                                            "label",
                                                            {"x": gx + 22, "y": max(8, gy - 12), "text": el_title[:24]},
                                                        )
                                                except Exception:
                                                    pass
                                            from . import windows_layout

                                            await asyncio.to_thread(
                                                windows_layout.glide_cursor,
                                                gx,
                                                gy,
                                                None,
                                                None,
                                                lambda: self.killswitch.stopped,
                                            )
                                    res.posted_t = self.clock.now()
                                    res.injected = True
                                    return res
                        except Exception:
                            pass
                cx = int(el["x"] + el["w"] // 2)
                cy = int(el["y"] + el["h"] // 2)
                mapping = Mapping.for_frame(frame)
                chunk = 1 if is_win_live else 20
                click_cmd = Command("click", {"x": cx, "y": cy, "button": "left", "count": 1}, f"click {cx} {cy}", cmd.index)
                res.events = plan_events(click_cmd, mapping, deepcopy(self.held), type_chunk=chunk)
                if cmd.verb == "el_type":
                    type_cmd = Command("type", {"text": cmd.args.get("text", "")}, f'type "{cmd.args.get("text", "")}"', cmd.index)
                    res.events.extend(plan_events(type_cmd, mapping, deepcopy(self.held), type_chunk=chunk))
                try:
                    await self._post_events(res)
                except BaseException:
                    self.release_all()
                    raise
                if res.error:
                    self.release_all()
                res.posted_t = self.clock.now()
                res.injected = self.live and res.error is None
                return res
            # Only a client that sent the element table can act on its ids without bounds.
            res.error = "element commands need a client with an element table"
            return res
        if cmd.verb == "open" and self.live:
            if sys.platform == "win32":
                from .windows import open_target_windows

                try:
                    target = cmd.args.get("text") or cmd.args.get("target", "")
                    before_hwnd = 0
                    if self.glide_cursor:
                        try:
                            import ctypes

                            before_hwnd = int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow() or 0)
                        except Exception:
                            before_hwnd = 0
                    res.opened_app = await asyncio.to_thread(open_target_windows, target)
                    if self.glide_cursor and not self.killswitch.stopped:
                        from . import windows_layout

                        await asyncio.to_thread(
                            windows_layout.glide_to_new_window,
                            before_hwnd,
                            1.0,
                            lambda: self.killswitch.stopped,
                        )
                    res.posted_t = self.clock.now()
                    res.injected = True
                except Exception as exc:
                    res.error = str(exc)
                return res
            # Opening apps and folders on other platforms is done by the TheZero app client.
            res.error = "open needs the TheZero app client"
            return res
        if cmd.verb == "copy" and self.live:
            res.error = "copy needs the TheZero app client"
            return res
        if cmd.verb in {
            "new_tab",
            "switch_tab",
            "tile",
            "move_window",
            "calc",
            "open_file",
            "read_file",
            "write_file",
            "list_dir",
            "clipboard_get",
            "clipboard_set",
        }:
            if not self.live:
                res.posted_t = self.clock.now()
                return res
            if sys.platform != "win32" and cmd.verb not in {"read_file", "write_file", "list_dir"}:
                res.error = f"{cmd.verb} is only supported on Windows"
                return res
            try:
                await self._run_native_win_cmd(cmd, res)
            except Exception as exc:
                res.error = str(exc)
            res.posted_t = self.clock.now()
            res.injected = res.error is None
            return res
        if cmd.verb not in INPUT_VERBS:
            res.posted_t = self.clock.now()
            return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            is_win_live = self.live and getattr(self.backend, "name", "") == "sendinput"
            chunk = 1 if is_win_live else 20
            res.events = plan_events(cmd, mapping, deepcopy(self.held), type_chunk=chunk)
        except Exception as exc:
            res.error = str(exc)
            return res
        try:
            await self._post_events(res)
        except BaseException:
            self.release_all()
            raise
        if res.error:
            self.release_all()
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        return res

    async def _run_native_win_cmd(self, cmd: Command, res: ExecResult) -> None:
        from . import app_launch, browser_tabs, windows_layout

        v = cmd.verb
        if v == "new_tab":
            ok = await asyncio.to_thread(windows_layout.open_new_tab)
            if not ok:
                res.error = "no browser window available for new_tab"
            return
        if v == "switch_tab":
            query = str(cmd.args.get("text") or "").strip()
            out = await asyncio.to_thread(browser_tabs.switch_to_tab, query)
            if not out.get("ok"):
                res.error = str(out.get("error") or f"could not switch to tab {query!r}")
            else:
                res.opened_app = str(out.get("title") or query)
            return
        if v == "tile":
            count = cmd.args.get("count")
            if isinstance(count, int):
                out = await asyncio.to_thread(windows_layout.open_tiled, count)
            else:
                from .. import tile_intent

                text = str(cmd.args.get("text") or "")
                urls = tile_intent.parse_sites(text)
                if urls:
                    out = await asyncio.to_thread(windows_layout.open_tiled, len(urls), urls)
                else:
                    out = await asyncio.to_thread(windows_layout.tile_existing, text)
            if out.get("status") == "failed":
                res.error = str(out.get("error") or "tiling failed")
            return
        if v == "move_window":
            app = str(cmd.args.get("app") or "").strip()
            region = windows_layout.region_of(str(cmd.args.get("region") or ""))
            if not region:
                res.error = f"unknown region {cmd.args.get('region')!r}"
                return
            hwnd = await asyncio.to_thread(windows_layout.find_by_title, app, 1.5)
            if not hwnd or not await asyncio.to_thread(windows_layout.move_to, hwnd, region):
                res.error = f"could not move {app!r} to {region}"
            return
        if v == "calc":
            raw = str(cmd.args.get("text") or "").strip()
            expr = app_launch.calc_expr(raw) or app_launch.math_expr(raw) or raw
            ok = await asyncio.to_thread(app_launch.calculator_type, expr)
            if not ok:
                res.error = "could not type into Calculator"
            else:
                res.opened_app = app_launch.eval_expr(expr) or expr
            return
        if v == "open_file":
            name = str(cmd.args.get("text") or "").strip()
            out = await asyncio.to_thread(app_launch.open_local_file, name)
            if out.get("status") != "opened":
                res.error = str(out.get("error") or f"could not open file {name!r}")
            else:
                res.opened_app = str(out.get("name") or name)
            return
        if v == "clipboard_get":
            val = await asyncio.to_thread(windows_layout.get_clipboard)
            res.opened_app = (val or "")[:2000]
            return
        if v == "clipboard_set":
            val = str(cmd.args.get("text") or "")
            ok = await asyncio.to_thread(windows_layout.set_clipboard, val)
            if not ok:
                res.error = "could not write to clipboard"
            else:
                res.opened_app = f"copied {len(val)} chars"
            return
        if v in {"read_file", "write_file", "list_dir"}:
            from pathlib import Path

            def _resolve_safe_path(raw_path: str) -> Path:
                home = Path.home().resolve()
                p = Path(raw_path).expanduser()
                if not p.is_absolute():
                    p = home / p
                resolved = p.resolve()
                if home not in resolved.parents and resolved != home:
                    raise PermissionError("file access is restricted to your home folder")
                low_parts = {part.lower() for part in resolved.parts}
                if low_parts & {".ssh", ".aws", ".gnupg"} or resolved.name.lower() in {".env", "secrets.json", "keys.json"}:
                    raise PermissionError(f"refused sensitive path {resolved.name!r}")
                return resolved

            if v == "read_file":
                target = str(cmd.args.get("text") or "").strip()
                path = await asyncio.to_thread(_resolve_safe_path, target)
                if not path.is_file():
                    res.error = f"file not found: {target}"
                    return
                res.opened_app = await asyncio.to_thread(lambda: path.read_text(encoding="utf-8", errors="replace")[:16000])
                return
            if v == "write_file":
                target = str(cmd.args.get("path") or "").strip()
                content = str(cmd.args.get("content") or "")
                path = await asyncio.to_thread(_resolve_safe_path, target)
                await asyncio.to_thread(lambda: (path.parent.mkdir(parents=True, exist_ok=True), path.write_text(content, encoding="utf-8")))
                res.opened_app = str(path)
                return
            if v == "list_dir":
                target = str(cmd.args.get("text") or "Downloads").strip()
                known = {"downloads": "Downloads", "documents": "Documents", "desktop": "Desktop", "pictures": "Pictures", "videos": "Videos", "music": "Music"}
                mapped = known.get(target.lower(), target)
                path = await asyncio.to_thread(_resolve_safe_path, mapped)
                if not path.is_dir():
                    res.error = f"folder not found: {target}"
                    return
                items = await asyncio.to_thread(lambda: sorted(p.name for p in path.iterdir())[:60])
                res.opened_app = ", ".join(items)
                return

    async def _post_events(self, res: ExecResult) -> None:
        prev: OSEvent | None = None
        count = self.user_event_count if self.live and res.command.verb == "type" else None
        before = count() if count is not None else 0
        posted = 0
        for index, ev in enumerate(res.events, 1):
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                await asyncio.sleep(ev.ms / 1000.0)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                if self.on_highlight is not None and ev.x is not None and ev.y is not None:
                    try:
                        self.on_highlight("circle", {"x": int(ev.x), "y": int(ev.y), "r": 22})
                    except Exception:
                        pass
                await asyncio.sleep(0.015)  # let the target see hover before the press
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if (
                self.live
                and self.glide_cursor
                and sys.platform == "win32"
                and getattr(self.backend, "name", "") == "sendinput"
                and ev.kind == "mouse_move"
                and ev.x is not None
                and ev.y is not None
            ):
                from . import windows_layout

                ok = await asyncio.to_thread(
                    windows_layout.glide_cursor,
                    int(ev.x),
                    int(ev.y),
                    None,
                    None,
                    lambda: self.killswitch.stopped,
                )
                if not ok and self.killswitch.stopped:
                    res.error = "stopped by kill switch"
                    break
            self.backend.post(ev)
            posted = index
            if self.live and ev.kind == "unicode":
                # Windows SendInput drops/repeats bursts in apps like Notepad: pace 1 char at a time
                # and yield to queued stops/user-takeover checks between characters.
                if getattr(self.backend, "name", "") == "sendinput" and index < len(res.events):
                    await asyncio.sleep(WINDOWS_TYPE_GAP_S)
                else:
                    await asyncio.sleep(0)
                if self.killswitch.stopped:
                    res.error = "stopped by kill switch"
                    break
                if count is not None and count() != before:
                    res.error = "typing interrupted by user input"
                    break
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
                # `hold mouse` goes down where the last move left the pointer.
                self.pressed_at = (ev.x, ev.y) if ev.x is not None and ev.y is not None else self.pointer
            elif ev.kind == "mouse_up":
                self.held.button = None
                self.pressed_at = None
            if ev.x is not None and ev.y is not None:
                self.pointer = (ev.x, ev.y)
            prev = ev
        if self.live and res.error:
            # The CLI reports these events as posted. Omit the unsent tail.
            del res.events[posted:]

    def release_all(self) -> list[OSEvent]:
        """Let go of every held key and button: Esc twice, a stop, a failed
        line, a lost screen or the end of a run. A held mouse button is
        dragged back to where it went down and let go there, since a button
        fires where it is released. Posts even after the kill switch: it only
        lets go. A `release all` line from the planner is planned like any
        line and lets go where the pointer is."""
        back = self.pressed_at if self.held.button else None
        self.pressed_at = None
        evs = release_all(self.held)
        if back is not None:
            x, y = back
            evs = [OSEvent("mouse_drag", x, y, button=evs[0].button)] + [
                OSEvent("mouse_up", x, y, button=e.button) if e.kind == "mouse_up" else e for e in evs
            ]
            self.pointer = back
        for ev in evs:
            try:
                self.backend.post(ev)
            except Exception:
                pass
        return evs
