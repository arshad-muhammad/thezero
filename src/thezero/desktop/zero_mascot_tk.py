"""Procedural 3D-shaded pearl-white ZERO mascot renderer for the Tk floating overlay.

Completely replaces the legacy blue rounded AI orb with ZERO's definitive silhouette:
- Wide, horizontally elongated soft ceramic/marshmallow pebble (no blue core, no bezel, no ring)
- Warm ivory-white satin studio shading with gentle lower-body falloff & subtle warm bounce
- Two large glossy deep-black eyes with recessed shading halos & crisp white reflections
- Delicate understated dark charcoal curved smile
- Smooth interpolated animations: idle, listening, thinking, speaking, completed, error, paused
- Also mirrors state & audio levels over `MascotBridge` (`ws://127.0.0.1:8771/ws/mascot`)
  for the standalone Three.js WebView2 renderer in `zero-mascot/`.
"""

from __future__ import annotations

import math
import random
import time
import tkinter as tk
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageTk

from .mascot_bridge import map_mascot_state

# Supersampling factor for silky-smooth anti-aliased edges on desktop DPI.
_SS = 3


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


def _build_pebble_base(w: int, h: int) -> Image.Image:
    """Synthesize a physically shaded warm pearl-white marshmallow pebble (RGBA)."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = img.load()
    cx, cy = w * 0.50, h * 0.52
    rx, ry = w * 0.43, h * 0.305

    # Studio directional light vectors (upper-front-left key + soft rim + warm bottom bounce)
    lx, ly, lz = -0.44, -0.58, 0.68
    ln = math.sqrt(lx * lx + ly * ly + lz * lz)
    lx, ly, lz = lx / ln, ly / ln, lz / ln

    for y in range(h):
        ny_raw = (y - cy) / ry
        if abs(ny_raw) > 1.25:
            continue
        # Soft fullness in lower-middle & gentle flattening at bottom edge
        lower_boost = math.exp(-((ny_raw + 0.24) / 0.58) ** 2)
        crown_taper = max(0.0, ny_raw * -1.0) ** 1.55
        row_rx = rx * (1.0 + 0.085 * lower_boost - 0.055 * crown_taper)
        for x in range(w):
            # Subtle organic asymmetry so it never reads like a pure mathematical oval
            asym = 0.012 * math.sin(ny_raw * 2.4 + 0.6)
            nx = (x - cx) / row_rx - asym
            ny = ny_raw + 0.010 * math.sin(nx * 2.2 - 0.3) * (1.0 - min(1.0, ny_raw * ny_raw))
            # Soft superellipse-like contour (exponent ~2.25) with gently flattened bottom
            ay = abs(ny)
            if ny > 0.52:
                ay = 0.52 + (ny - 0.52) * 1.48
            dist = (abs(nx) ** 2.22 + ay ** 2.22) ** (1.0 / 2.22)
            if dist > 1.02:
                continue
            alpha = 1.0 if dist < 0.965 else max(0.0, (1.02 - dist) / 0.055)
            # Smooth inflated dome normal
            r2 = min(1.0, nx * nx + ny * ny * 0.95)
            nz = math.sqrt(max(0.04, 1.0 - r2))
            nn = math.sqrt(nx * nx + ny * ny + nz * nz)
            ux, uy, uz = nx / nn, ny / nn, nz / nn

            # Subtle diffuse wrap (soft subsurface porcelain feel)
            ndotl = ux * lx + uy * ly + uz * lz
            wrap = max(0.0, (ndotl + 0.38) / 1.38)

            # Controlled satin specular highlight (upper-front-left softbox)
            hx, hy, hz = lx, ly, lz + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = max(0.0, (ux * hx + uy * hy + uz * hz) / hn)
            spec = (ndoth ** 24.0) * 0.22

            # Soft grazing rim sheen for pearl-white separation against light or dark desktops
            rim = ((1.0 - uz) ** 2.6) * 0.14

            # Gentle lower-body shadow falloff
            bottom_shadow = max(0.0, ny) * 0.105

            # Subtle warm pearl-white palette (#F6F2EA base -> soft warm-grey shadow)
            lit = 0.78 + 0.22 * wrap + spec + rim * 0.65 - bottom_shadow
            r = int(max(0, min(255, round(246 * lit + 6 * (1.0 - wrap)))))
            g = int(max(0, min(255, round(241 * lit + 2 * (1.0 - wrap)))))
            b = int(max(0, min(255, round(232 * lit - 3 * (1.0 - wrap)))))
            px[x, y] = (r, g, b, int(round(alpha * 255)))
    return img


def render_zero_frame(
    size: int = 84,
    *,
    state: str = "idle",
    float_y: float = 0.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    eye_open: float = 1.0,
    eye_look_x: float = 0.0,
    eye_look_y: float = 0.0,
    smile_curve: float = 1.0,
    smile_width: float = 1.0,
    base_pebble: Image.Image | None = None,
) -> Image.Image:
    """Render a crisp supersampled RGBA image of ZERO at `(size, size)`."""
    sw, sh = size * _SS, size * _SS
    frame = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))

    # Grounded soft floating shadow underneath body
    shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sh_factor = max(0.75, min(1.15, 1.0 - float_y * 0.12))
    srx = sw * 0.29 * sh_factor
    sry = sh * 0.065 * sh_factor
    scy = sh * 0.855
    sd.ellipse((sw / 2 - srx, scy - sry, sw / 2 + srx, scy + sry), fill=(36, 33, 30, int(46 * sh_factor)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=3.5 * _SS))
    frame.alpha_composite(shadow)

    # Organic pearl-white pebble body
    pebble = base_pebble if base_pebble is not None else _build_pebble_base(sw, sh)
    bw = max(16, int(round(sw * scale_x)))
    bh = max(16, int(round(sh * scale_y)))
    body_scaled = pebble.resize((bw, bh), Image.Resampling.LANCZOS)
    bx = (sw - bw) // 2
    by = (sh - bh) // 2 + int(round(float_y * _SS))
    frame.alpha_composite(body_scaled, (bx, by))

    # Subtle recessed shading halos behind the eyes
    halo = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    face_cx = sw * 0.50 + eye_look_x * 1.4 * _SS
    face_cy = sh * 0.468 + float_y * _SS + eye_look_y * 1.2 * _SS
    eye_dx = sw * 0.155 * scale_x
    eye_r = sw * 0.072 * max(0.9, min(1.12, (scale_x + scale_y) * 0.5))

    for side in (-1, 1):
        ex = face_cx + side * eye_dx
        ey = face_cy
        hr = eye_r * 1.48
        hd.ellipse((ex - hr, ey - hr, ex + hr, ey + hr), fill=(35, 32, 30, 34))
    halo = halo.filter(ImageFilter.GaussianBlur(radius=2.2 * _SS))
    frame.alpha_composite(halo)

    # Glossy deep-black circular eyes with controlled white reflections
    d = ImageDraw.Draw(frame)
    eo = max(0.10, min(1.15, eye_open))
    for side in (-1, 1):
        ex = face_cx + side * eye_dx
        ey = face_cy
        ry = eye_r * 1.04 * eo
        d.ellipse((ex - eye_r, ey - ry, ex + eye_r, ey + ry), fill=(9, 9, 12, 255))
        if eo > 0.34:
            # Primary upper-left glossy catchlight
            hl_rx = eye_r * 0.27
            hl_ry = eye_r * 0.31 * min(1.0, eo)
            hx = ex - eye_r * 0.30
            hy = ey - ry * 0.34
            d.ellipse((hx - hl_rx, hy - hl_ry, hx + hl_rx, hy + hl_ry), fill=(255, 255, 255, 245))
            # Secondary lower-right pinpoint catchlight
            sr = eye_r * 0.11
            sx = ex + eye_r * 0.28
            sy = ey + ry * 0.32
            d.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(255, 255, 255, 145))

    # Small, delicate dark charcoal curved smile (no teeth, no tongue)
    mx = sw * 0.50 + eye_look_x * 0.8 * _SS
    my = face_cy + eye_r * 1.38
    mw = sw * 0.056 * smile_width
    mc = sw * 0.019 * smile_curve
    pts = []
    steps = 14
    for i in range(steps + 1):
        t = (i / steps) * 2.0 - 1.0
        px_i = mx + t * mw
        py_i = my + mc * (1.0 - t * t)
        pts.append((px_i, py_i))
    lw = max(2, int(round(1.45 * _SS * (size / 76.0))))
    d.line(pts, fill=(38, 35, 40, 245), width=lw, joint="curve")
    # Rounded end caps on smile
    cr = lw * 0.45
    for end_pt in (pts[0], pts[-1]):
        d.ellipse((end_pt[0] - cr, end_pt[1] - cr, end_pt[0] + cr, end_pt[1] + cr), fill=(38, 35, 40, 245))

    return frame.resize((size, size), Image.Resampling.LANCZOS)


class ZeroMascotAnimator:
    """Drop-in replacement for `_OrbAnimator` rendering the 3D-shaded ZERO character."""

    def __init__(
        self,
        canvas: tk.Canvas,
        *,
        size: int = 84,
        logo: Any = None,  # accepted for API compat, intentionally unused (no orb/logo!)
        reduced_motion: bool = False,
        bridge: Any = None,
    ) -> None:
        self.canvas = canvas
        self.size = int(size)
        self.cx = self.size / 2.0
        self.cy = self.size / 2.0
        self.reduced_motion = reduced_motion
        self.bridge = bridge

        self.state = "ambient"
        self.mascot_state = "idle"
        self.level = 0.0
        self.smooth_level = 0.0
        self.hovered = False
        self.state_since = time.monotonic()
        self._last_tick = time.monotonic()
        self._phase = 0.0

        self._next_blink = 2.5 + random.uniform(0.0, 2.5)
        self._blink_timer = -1.0
        self._gaze_target = (0.0, 0.0)
        self._gaze = [0.0, 0.0]
        self._next_gaze = 2.0 + random.uniform(0.0, 2.5)

        self._params = {
            "float_y": 0.0,
            "scale_x": 1.0,
            "scale_y": 1.0,
            "eye_open": 1.0,
            "eye_look_x": 0.0,
            "eye_look_y": 0.0,
            "smile_curve": 1.0,
            "smile_width": 1.0,
        }
        self._base_pebble = _build_pebble_base(self.size * _SS, self.size * _SS)
        self._photo: ImageTk.PhotoImage | None = None

    def set_state(self, state: str) -> None:
        self.state = state
        self.mascot_state = map_mascot_state(state)
        self.state_since = time.monotonic()
        if self.bridge is not None:
            self.bridge.publish(state=state, level=self.level)

    def set_level(self, level: float) -> None:
        self.level = _clamp01(level)
        if self.bridge is not None:
            if self.mascot_state == "speaking":
                self.bridge.publish(speaker_level=self.level)
            else:
                self.bridge.publish(level=self.level)

    def needs_continuous_tick(self) -> bool:
        if self.reduced_motion:
            return False
        if self.mascot_state == "paused" and not self.hovered and self.smooth_level < 0.02:
            return False
        return True

    def tick(self) -> int:
        now = time.monotonic()
        dt = min(0.1, max(0.008, now - self._last_tick))
        self._last_tick = now
        age = now - self.state_since
        self._phase += dt
        self.smooth_level += (self.level - self.smooth_level) * min(1.0, dt * 16.0)

        if self.reduced_motion:
            self._render(0.0, 1.0, 1.0, 1.0, 0.0, 0.0, 1.0, 1.0)
            return 0

        # Occasional gentle gaze saccades in idle
        self._next_gaze -= dt
        if self._next_gaze <= 0:
            if self.mascot_state == "idle":
                self._gaze_target = (random.uniform(-2.0, 2.0), random.uniform(-1.1, 1.0))
            else:
                self._gaze_target = (0.0, 0.0)
            self._next_gaze = 2.0 + random.uniform(0.0, 3.0)
        self._gaze[0] += (self._gaze_target[0] - self._gaze[0]) * min(1.0, dt * 4.5)
        self._gaze[1] += (self._gaze_target[1] - self._gaze[1]) * min(1.0, dt * 4.5)

        # Natural blinking
        self._next_blink -= dt
        if self._next_blink <= 0 and self._blink_timer < 0 and self.mascot_state != "paused":
            self._blink_timer = 0.0
            self._next_blink = 2.6 + random.uniform(0.0, 3.4)
        blink = 1.0
        if self._blink_timer >= 0:
            self._blink_timer += dt
            dur = 0.16
            if self._blink_timer >= dur:
                self._blink_timer = -1.0
            else:
                blink = max(0.08, abs(math.cos((self._blink_timer / dur) * math.pi)))

        ms = self.mascot_state
        m = self.smooth_level
        tgt = {
            "float_y": math.sin(self._phase * 1.55) * 2.1,
            "scale_x": 1.0 + math.sin(self._phase * 1.45) * 0.015,
            "scale_y": 1.0 - math.sin(self._phase * 1.45) * 0.015,
            "eye_open": 1.0,
            "eye_look_x": self._gaze[0],
            "eye_look_y": self._gaze[1],
            "smile_curve": 1.0,
            "smile_width": 1.0,
        }
        if ms == "listening":
            tgt["float_y"] = -2.2 - m * 2.0 + math.sin(self._phase * 2.2) * 1.2
            tgt["scale_x"] = 1.0 + m * 0.03
            tgt["scale_y"] = 1.02 + m * 0.04
            tgt["eye_open"] = 1.09
            tgt["eye_look_x"] = 0.0
            tgt["eye_look_y"] = -0.4
            tgt["smile_width"] = 0.94
        elif ms == "thinking":
            tgt["float_y"] = math.sin(self._phase * 1.1) * 1.0
            tgt["scale_x"] = 1.015
            tgt["scale_y"] = 0.98
            tgt["eye_open"] = 0.92
            tgt["eye_look_x"] = 1.6 * math.sin(self._phase * 0.9)
            tgt["eye_look_y"] = -2.0
            tgt["smile_curve"] = 0.45
            tgt["smile_width"] = 0.72
        elif ms == "speaking":
            pulse = max(m, 0.25 * abs(math.sin(self._phase * 6.4)))
            tgt["float_y"] = -pulse * 1.6 + math.sin(self._phase * 2.0) * 1.0
            tgt["scale_x"] = 1.0 + pulse * 0.03
            tgt["scale_y"] = 1.0 - pulse * 0.02
            tgt["smile_curve"] = 0.9 + pulse * 0.5
            tgt["smile_width"] = 0.98 + pulse * 0.16
        elif ms == "completed":
            bounce = math.sin((age / 0.7) * math.pi) * 5.2 * max(0.0, 1.0 - age * 0.6) if age < 0.7 else 0.0
            tgt["float_y"] = -bounce
            tgt["scale_y"] = 1.0 + bounce * 0.015
            tgt["scale_x"] = 1.0 - bounce * 0.008
            tgt["eye_open"] = 0.78 if age < 1.1 else 1.0
            tgt["smile_curve"] = 1.45
            tgt["smile_width"] = 1.18
        elif ms == "error":
            tgt["float_y"] = 2.0
            tgt["eye_open"] = 0.85
            tgt["eye_look_y"] = 1.0
            tgt["smile_curve"] = -0.38
            tgt["smile_width"] = 0.78
        elif ms == "paused":
            tgt["float_y"] = 0.6
            tgt["eye_open"] = 0.40
            tgt["eye_look_y"] = 0.5
            tgt["smile_curve"] = 0.50
            tgt["smile_width"] = 0.86

        k = min(1.0, dt * 10.0)
        for key in self._params:
            self._params[key] += (tgt[key] - self._params[key]) * k

        p = self._params
        self._render(
            p["float_y"],
            p["scale_x"] * (1.03 if self.hovered else 1.0),
            p["scale_y"] * (1.03 if self.hovered else 1.0),
            p["eye_open"] * blink,
            p["eye_look_x"],
            p["eye_look_y"],
            p["smile_curve"],
            p["smile_width"],
        )

        if ms == "idle" and not self.hovered and self.smooth_level < 0.02:
            return 50  # ~20 fps calm idle floating
        if ms == "paused":
            return 140  # ~7 fps relaxed standby
        return 33  # ~30 fps responsive active state

    def _render(
        self,
        float_y: float,
        scale_x: float,
        scale_y: float,
        eye_open: float,
        eye_look_x: float,
        eye_look_y: float,
        smile_curve: float,
        smile_width: float,
    ) -> None:
        im = render_zero_frame(
            size=self.size,
            state=self.mascot_state,
            float_y=float_y,
            scale_x=scale_x,
            scale_y=scale_y,
            eye_open=eye_open,
            eye_look_x=eye_look_x,
            eye_look_y=eye_look_y,
            smile_curve=smile_curve,
            smile_width=smile_width,
            base_pebble=self._base_pebble,
        )
        self._photo = ImageTk.PhotoImage(im)
        c = self.canvas
        c.delete("all")
        c.create_image(self.cx, self.cy, image=self._photo)
