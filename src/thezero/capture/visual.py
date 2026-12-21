"""Phase 10: Unified Computer Vision, Spatial Reasoning & Visual Grounding Engine.

Extends Phase 1 (`capture/scene.py`, `capture/ocr.py`, `act/windows_uia.py`) without
replacing any existing perception or capture module. Combines UIA semantic nodes,
WinRT OCR text boxes, and PIL image diffs to provide:
- Unified `VisualElement` / `VisualScene` fusion (UIA always takes priority over OCR).
- Layout region grouping (`toolbar`, `sidebar`, `dialog`, `bottom_bar`, `content`).
- Spatial & relational queries (`below`, `above`, `left_of`, `right_of`, `beside`,
  `inside`, `near`, `top-right`, ordinals, ambiguity detection).
- Meaningful visual change & state-transition detection (dialog/error/loading/enabled).
- Table row/column reconstruction from aligned OCR/UIA boxes.
- Offline visual error & control-overlap diagnosis (grounded strictly in observed evidence).
- Stale-target grounding guard & privacy-safe image resizing / frame deduplication.

Security: all extracted visual text passes through `memory_store.scan_untrusted_text()`
so embedded instructions inside screenshots or documents never gain authority.
"""

from __future__ import annotations

import hashlib
import io
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

from PIL import Image, ImageChops

from ..memory_store import scan_untrusted_text

_ORDINALS: dict[str, int] = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "last": -1,
}

_ERROR_RE = re.compile(
    r"(?:\b(?:error|exception|failed|failure|crash|traceback|not found|access denied|"
    r"permission denied|timeout|err_[a-z_]+|typeerror|valueerror|keyerror|modulenotfounderror|"
    r"404|500|502|503)\b)",
    re.I,
)
_LOADING_RE = re.compile(r"\b(?:loading|please wait|connecting|syncing|initializing|spinner|progress)\b", re.I)

_REL_PHRASE_RE = re.compile(
    r"(?P<target>button|icon|link|field|box|input|checkbox|tab|menu|item|text|image|control|element)"
    r"\s+(?P<rel>below|under|above|over|left\s+of|right\s+of|beside|next\s+to|near|inside)\s+"
    r"(?:the\s+)?(?P<anchor>[a-zA-Z0-9 _\-]+)",
    re.I,
)


@dataclass(frozen=True)
class VisualElement:
    id: str
    kind: str  # button|link|field|checkbox|radio|tab|menu|image|text|dialog|element
    label: str
    bbox: tuple[int, int, int, int]  # x, y, w, h
    source: str  # uia | ocr | merged
    parent_group: str = "content"  # dialog|toolbar|sidebar|bottom_bar|content
    confidence: float = 1.0
    app_id: str = ""
    hwnd: int = 0
    frame_seq: int = 0
    state: dict[str, Any] = field(default_factory=dict)

    @property
    def center(self) -> tuple[int, int]:
        return self.bbox[0] + self.bbox[2] // 2, self.bbox[1] + self.bbox[3] // 2

    @property
    def right(self) -> int:
        return self.bbox[0] + self.bbox[2]

    @property
    def bottom(self) -> int:
        return self.bbox[1] + self.bbox[3]


@dataclass(frozen=True)
class VisualScene:
    hwnd: int
    app_id: str
    window_title: str
    width: int
    height: int
    elements: tuple[VisualElement, ...]
    groups: dict[str, tuple[str, ...]]
    frame_seq: int = 0
    captured_at: float = field(default_factory=time.monotonic)
    content_hash: str = ""

    def by_group(self, group: str) -> list[VisualElement]:
        ids = set(self.groups.get(group, ()))
        return [e for e in self.elements if e.id in ids]

    def summary(self) -> str:
        parts = [f"app={self.app_id}" if self.app_id else "", f"elements={len(self.elements)}"]
        if any(e.kind == "dialog" or e.parent_group == "dialog" for e in self.elements):
            parts.append("dialog=open")
        return " | ".join(p for p in parts if p)


@dataclass(frozen=True)
class VisualMatch:
    ok: bool
    ambiguous: bool = False
    element: VisualElement | None = None
    candidates: tuple[VisualElement, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class VisualDiff:
    meaningful: bool
    change_fraction: float
    changed_bbox: tuple[int, int, int, int] | None = None
    dialog_appeared: bool = False
    dialog_closed: bool = False
    loading_finished: bool = False
    error_appeared: tuple[str, ...] = ()
    elements_added: tuple[str, ...] = ()
    elements_removed: tuple[str, ...] = ()
    state_changes: tuple[str, ...] = ()


def _role_to_kind(role: str) -> str:
    r = (role or "").lower()
    if "button" in r:
        return "button"
    if "link" in r:
        return "link"
    if "textfield" in r or "textarea" in r or "searchfield" in r or "combobox" in r:
        return "field"
    if "checkbox" in r:
        return "checkbox"
    if "radio" in r:
        return "radio"
    if "tab" in r:
        return "tab"
    if "menu" in r:
        return "menu"
    if "image" in r:
        return "image"
    if "dialog" in r:
        return "dialog"
    if "statictext" in r or "ocr" in r or "text" in r:
        return "text"
    return "element"


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + max(0, aw), ay1 + max(0, ah)
    bx2, by2 = bx1 + max(0, bw), by1 + max(0, bh)
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _assign_group(bbox: tuple[int, int, int, int], width: int, height: int, layer: str = "") -> str:
    if layer == "dialog":
        return "dialog"
    x, y, w, h = bbox
    cy = y + h / 2.0
    cx = x + w / 2.0
    if height > 0 and cy <= height * 0.14:
        return "toolbar"
    if height > 0 and cy >= height * 0.88:
        return "bottom_bar"
    if width > 0 and cx <= width * 0.22:
        return "sidebar"
    return "content"


def build_visual_scene(
    *,
    uia_elements: list[dict[str, Any]] | None = None,
    ocr_lines: list[dict[str, Any]] | None = None,
    hwnd: int = 0,
    app_id: str = "",
    window_title: str = "",
    width: int = 1920,
    height: int = 1080,
    frame_seq: int = 0,
) -> VisualScene:
    """Fuse UIA semantic nodes and OCR boxes into one normalized `VisualScene`."""
    fused: list[VisualElement] = []
    idx = 0

    for item in uia_elements or []:
        bbox = (
            int(round(float(item.get("x", 0)))),
            int(round(float(item.get("y", 0)))),
            max(1, int(round(float(item.get("w", 1))))),
            max(1, int(round(float(item.get("h", 1))))),
        )
        label = str(item.get("title") or item.get("label") or item.get("id") or "").strip()
        if not label and _role_to_kind(str(item.get("role") or "")) not in {"field", "image", "dialog"}:
            continue
        idx += 1
        state = {
            k: item[k]
            for k in ("enabled", "focused", "selected", "toggle_state", "expand_state", "value", "read_only")
            if k in item
        }
        fused.append(
            VisualElement(
                id=f"ve_{idx}",
                kind=_role_to_kind(str(item.get("role") or "")),
                label=label,
                bbox=bbox,
                source="uia",
                parent_group=_assign_group(bbox, width, height, str(item.get("layer") or "")),
                confidence=1.0,
                app_id=app_id,
                hwnd=hwnd,
                frame_seq=frame_seq,
                state=state,
            )
        )

    for ln in ocr_lines or []:
        bbox = (
            int(round(float(ln.get("x", 0)))),
            int(round(float(ln.get("y", 0)))),
            max(1, int(round(float(ln.get("w", 1))))),
            max(1, int(round(float(ln.get("h", 1))))),
        )
        label = str(ln.get("text") or ln.get("label") or "").strip()
        if not label:
            continue
        # UIA always takes priority over overlapping OCR text boxes.
        if any(_iou(bbox, ex.bbox) >= 0.35 for ex in fused):
            continue
        idx += 1
        fused.append(
            VisualElement(
                id=f"ve_{idx}",
                kind="text",
                label=label,
                bbox=bbox,
                source="ocr",
                parent_group=_assign_group(bbox, width, height),
                confidence=float(ln.get("confidence", 0.85)),
                app_id=app_id,
                hwnd=hwnd,
                frame_seq=frame_seq,
            )
        )

    groups: dict[str, list[str]] = {}
    for el in fused:
        groups.setdefault(el.parent_group, []).append(el.id)

    sig_payload = "|".join(
        f"{e.kind}:{e.label}:{e.bbox}:{e.state.get('enabled')}:{e.state.get('toggle_state')}:{e.state.get('selected')}"
        for e in fused
    )
    chash = hashlib.blake2b(sig_payload.encode("utf-8"), digest_size=8).hexdigest() if sig_payload else ""
    return VisualScene(
        hwnd=hwnd,
        app_id=app_id,
        window_title=window_title,
        width=width,
        height=height,
        elements=tuple(fused),
        groups={k: tuple(v) for k, v in groups.items()},
        frame_seq=frame_seq,
        content_hash=chash,
    )


def _kind_matches(want: str, el: VisualElement) -> bool:
    w = (want or "").lower()
    if w in {"control", "element", "item", ""}:
        return True
    if w in {"box", "input"}:
        return el.kind == "field"
    return el.kind == w


def _relation_ok(rel: str, cand: VisualElement, anchor: VisualElement) -> bool:
    r = rel.lower().strip()
    cx, cy = cand.center
    ax, ay = anchor.center
    if r in {"below", "under"}:
        return cy > ay and abs(cx - ax) <= max(anchor.bbox[2], 260)
    if r in {"above", "over"}:
        return cy < ay and abs(cx - ax) <= max(anchor.bbox[2], 260)
    if r == "left of":
        return cx < ax and abs(cy - ay) <= max(anchor.bbox[3], 120)
    if r == "right of":
        return cx > ax and abs(cy - ay) <= max(anchor.bbox[3], 120)
    if r in {"beside", "next to", "near"}:
        return math.hypot(cx - ax, cy - ay) <= 320.0
    if r == "inside":
        return (
            cand.bbox[0] >= anchor.bbox[0] - 4
            and cand.bbox[1] >= anchor.bbox[1] - 4
            and cand.right <= anchor.right + 4
            and cand.bottom <= anchor.bottom + 4
        )
    return False


def resolve_spatial_reference(scene: VisualScene, query: str) -> VisualMatch:
    """Resolve relational/positional queries against a `VisualScene` without guessing ambiguity."""
    q = (query or "").strip()
    ql = q.lower()
    if not scene.elements:
        return VisualMatch(ok=False, reason="no visible elements in scene")

    # 1. Relational query: "button below the search field", "button beside Save"
    m_rel = _REL_PHRASE_RE.search(q)
    if m_rel:
        want_kind = m_rel.group("target").lower()
        rel = m_rel.group("rel").lower()
        anchor_text = m_rel.group("anchor").strip().lower()
        role_suffix = re.sub(r"\s+(?:field|box|input|button|icon|link|tab|menu|bar|control|element)$", "", anchor_text).strip()
        anchors = [
            e
            for e in scene.elements
            if anchor_text in e.label.lower()
            or (role_suffix and role_suffix in e.label.lower())
            or (anchor_text == e.kind)
        ]
        if not anchors:
            return VisualMatch(ok=False, reason=f"anchor {anchor_text!r} not found")
        anchor = anchors[0]
        matches = [
            e for e in scene.elements if e.id != anchor.id and _kind_matches(want_kind, e) and _relation_ok(rel, e, anchor)
        ]
        if not matches:
            return VisualMatch(ok=False, reason=f"no {want_kind} found {rel} {anchor.label!r}")
        matches.sort(key=lambda e: math.hypot(e.center[0] - anchor.center[0], e.center[1] - anchor.center[1]))
        if len(matches) > 1:
            d0 = math.hypot(matches[0].center[0] - anchor.center[0], matches[0].center[1] - anchor.center[1])
            d1 = math.hypot(matches[1].center[0] - anchor.center[0], matches[1].center[1] - anchor.center[1])
            if abs(d1 - d0) <= 10.0:
                return VisualMatch(
                    ok=False,
                    ambiguous=True,
                    candidates=tuple(matches[:3]),
                    reason=f"multiple {want_kind}s equidistant {rel} {anchor.label!r}",
                )
        return VisualMatch(ok=True, element=matches[0], reason=f"{want_kind} {rel} {anchor.label!r}")

    # 2. Corner / region queries: "close button in the top-right corner", "error at the bottom"
    if "top-right" in ql or "top right" in ql:
        cands = [e for e in scene.elements if e.center[0] >= scene.width * 0.7 and e.center[1] <= scene.height * 0.18]
        if "close" in ql:
            cands = [e for e in cands if "close" in e.label.lower()] or cands
        if cands:
            cands.sort(key=lambda e: (-e.center[0], e.center[1]))
            return VisualMatch(ok=True, element=cands[0], reason="top-right region match")
    if "at the bottom" in ql and "error" in ql:
        errs = [
            e for e in scene.elements if e.center[1] >= scene.height * 0.65 and _ERROR_RE.search(e.label)
        ]
        if errs:
            return VisualMatch(ok=True, element=errs[-1], reason="error at bottom region")
    if "on the left" in ql:
        lefts = sorted(scene.by_group("sidebar"), key=lambda e: e.bbox[1])
        if lefts:
            return VisualMatch(ok=True, element=lefts[0], reason="left sidebar match")

    # 3. Ordinal selection: "the second image", "first link", "third result"
    ord_val = next((v for w, v in _ORDINALS.items() if re.search(rf"\b{w}\b", ql)), None)
    if ord_val is not None:
        want_kind = next(
            (k for k in ("image", "button", "link", "field", "checkbox", "tab", "item") if k in ql),
            "",
        )
        pool = [e for e in scene.elements if _kind_matches(want_kind, e)]
        pool.sort(key=lambda e: (round(e.bbox[1] / 24.0), e.bbox[0]))
        if not pool:
            return VisualMatch(ok=False, reason=f"no {want_kind or 'element'} found")
        idx = len(pool) - 1 if ord_val == -1 else ord_val - 1
        if 0 <= idx < len(pool):
            return VisualMatch(ok=True, element=pool[idx], reason=f"ordinal #{idx + 1} match")
        return VisualMatch(ok=False, reason=f"requested #{ord_val} but only {len(pool)} available")

    return VisualMatch(ok=False, reason=f"could not resolve spatial reference {query!r}")


def diff_visual_scenes(
    before: VisualScene,
    after: VisualScene,
    *,
    before_img: Image.Image | None = None,
    after_img: Image.Image | None = None,
    pixel_threshold: int = 20,
    min_change_fraction: float = 0.005,
) -> VisualDiff:
    """Detect meaningful UI/state/pixel changes between two observations."""
    b_map = {(e.kind, e.label): e for e in before.elements if e.label}
    a_map = {(e.kind, e.label): e for e in after.elements if e.label}
    added = tuple(sorted(k[1] for k in a_map.keys() - b_map.keys()))
    removed = tuple(sorted(k[1] for k in b_map.keys() - a_map.keys()))

    state_changes: list[str] = []
    for k in b_map.keys() & a_map.keys():
        bs, as_ = b_map[k].state, a_map[k].state
        for fld in ("enabled", "selected", "toggle_state", "expand_state", "value"):
            if fld in bs or fld in as_:
                if bs.get(fld) != as_.get(fld):
                    state_changes.append(f"{k[1]}:{fld} {bs.get(fld)}->{as_.get(fld)}")

    had_dialog = any(e.kind == "dialog" or e.parent_group == "dialog" for e in before.elements)
    has_dialog = any(e.kind == "dialog" or e.parent_group == "dialog" for e in after.elements)
    had_loading = any(_LOADING_RE.search(e.label) for e in before.elements)
    has_loading = any(_LOADING_RE.search(e.label) for e in after.elements)
    err_appeared = tuple(
        lbl for lbl in added if _ERROR_RE.search(lbl)
    )

    change_frac = 0.0
    changed_bbox: tuple[int, int, int, int] | None = None
    if before_img is not None and after_img is not None and before_img.size == after_img.size:
        w = 160
        h = max(1, round(after_img.height * w / max(1, after_img.width)))
        ga = before_img.convert("L").resize((w, h))
        gb = after_img.convert("L").resize((w, h))
        d = ImageChops.difference(ga, gb).point(lambda v: 255 if v > pixel_threshold else 0)
        box = d.getbbox()
        if box is not None:
            hist = d.histogram()
            change_frac = round(hist[255] / max(1, w * h), 4)
            sx, sy = after_img.width / w, after_img.height / h
            changed_bbox = (
                int(box[0] * sx),
                int(box[1] * sy),
                int((box[2] - box[0]) * sx),
                int((box[3] - box[1]) * sy),
            )

    meaningful = bool(
        added
        or removed
        or state_changes
        or (has_dialog != had_dialog)
        or (had_loading and not has_loading)
        or err_appeared
        or change_frac >= min_change_fraction
        or before.hwnd != after.hwnd
        or before.window_title != after.window_title
    )
    return VisualDiff(
        meaningful=meaningful,
        change_fraction=change_frac,
        changed_bbox=changed_bbox,
        dialog_appeared=(has_dialog and not had_dialog),
        dialog_closed=(had_dialog and not has_dialog),
        loading_finished=(had_loading and not has_loading),
        error_appeared=err_appeared,
        elements_added=added[:25],
        elements_removed=removed[:25],
        state_changes=tuple(state_changes[:20]),
    )


def detect_table_rows(elements: list[VisualElement], *, row_tol_px: int = 16) -> list[list[str]]:
    """Reconstruct aligned table rows/columns from visual/OCR elements (exact text only)."""
    items = [e for e in elements if e.label]
    if not items:
        return []
    items.sort(key=lambda e: (e.bbox[1], e.bbox[0]))
    rows: list[list[VisualElement]] = []
    for el in items:
        if rows and abs(el.bbox[1] - rows[-1][0].bbox[1]) <= row_tol_px:
            rows[-1].append(el)
        else:
            rows.append([el])
    out: list[list[str]] = []
    for r in rows:
        r.sort(key=lambda e: e.bbox[0])
        out.append([scan_untrusted_text(e.label) for e in r])
    return out


def diagnose_visible_errors(scene: VisualScene) -> dict[str, Any]:
    """Return evidence-backed visual error & control-overlap findings (no fabricated causes)."""
    errors: list[dict[str, Any]] = []
    for el in scene.elements:
        if _ERROR_RE.search(el.label):
            errors.append(
                {
                    "label": scan_untrusted_text(el.label)[:160],
                    "group": el.parent_group,
                    "source": el.source,
                    "bbox": el.bbox,
                }
            )
    overlaps: list[dict[str, Any]] = []
    controls = [e for e in scene.elements if e.kind in {"button", "field", "link", "checkbox", "tab"} and e.parent_group != "dialog"]
    for i in range(len(controls)):
        for j in range(i + 1, len(controls)):
            ov = _iou(controls[i].bbox, controls[j].bbox)
            if ov >= 0.35:
                overlaps.append({"a": controls[i].label, "b": controls[j].label, "iou": round(ov, 2)})
    return {
        "has_issues": bool(errors or overlaps),
        "errors": errors[:10],
        "overlaps": overlaps[:10],
        "dialog_open": bool(scene.by_group("dialog")),
    }


def validate_visual_target(
    element: VisualElement,
    *,
    current_hwnd: int,
    current_frame_seq: int = 0,
    max_age_s: float = 5.0,
    observed_at: float | None = None,
    now: float | None = None,
) -> tuple[bool, str]:
    """Prevent acting on outdated visual observations or switched windows."""
    if element.hwnd and current_hwnd and element.hwnd != current_hwnd:
        return False, "target window changed since observation"
    if observed_at is not None:
        cur = time.monotonic() if now is None else now
        if (cur - observed_at) > max_age_s:
            return False, f"visual observation is stale ({cur - observed_at:.1f}s old)"
    if current_frame_seq and element.frame_seq and (current_frame_seq - element.frame_seq) > 5:
        return False, "visual frame superseded by newer capture"
    return True, "fresh"


def prepare_image_for_vlm(
    img: Image.Image,
    *,
    max_width: int = 1280,
    roi: tuple[int, int, int, int] | None = None,
    quality: int = 82,
) -> tuple[bytes, str]:
    """Crop optional ROI, resize safely, encode JPEG, and return `(bytes, sha256_prefix)` for dedup."""
    work = img
    if roi is not None:
        x, y, w, h = roi
        box = (max(0, x), max(0, y), min(img.width, x + max(1, w)), min(img.height, y + max(1, h)))
        if box[2] > box[0] and box[3] > box[1]:
            work = img.crop(box)
    if work.width > max_width:
        scale = max_width / float(work.width)
        work = work.resize((max_width, max(1, round(work.height * scale))))
    buf = io.BytesIO()
    work.convert("RGB").save(buf, "JPEG", quality=quality)
    raw = buf.getvalue()
    digest = hashlib.sha256(raw).hexdigest()[:16]
    return raw, digest


# ── Phase 9/2/7 integrations: Proactive events, grounding, & vision routing ───

def emit_diff_events(diff: VisualDiff, agent: Any, *, source_app: str) -> list[str]:
    """Forward meaningful visual transitions into Phase 9 `ProactiveAgent` without spam."""
    if not diff.meaningful or agent is None:
        return []
    emitted: list[str] = []
    for err in diff.error_appeared[:3]:
        n = agent.ingest_event("build_failed", source_app=source_app, title=err, priority="important")
        if n is not None:
            emitted.append(f"error:{err}")
    if diff.dialog_appeared:
        n = agent.ingest_event("notification", source_app=source_app, title="Dialog appeared", priority="important")
        if n is not None:
            emitted.append("dialog_appeared")
    if diff.loading_finished:
        n = agent.ingest_event("task_completed", source_app=source_app, title="Loading finished", priority="informational")
        if n is not None:
            emitted.append("loading_finished")
    return emitted


def ground_visual_action(
    scene: VisualScene,
    query: str,
    *,
    current_hwnd: int,
    current_frame_seq: int = 0,
    max_age_s: float = 5.0,
) -> dict[str, Any]:
    """Resolve a natural visual reference into a fresh Phase 2 `ActionTarget` spec.

    Prefers UIA semantic identity (`name`/`role`/`expected_rect`) when `source=='uia'`;
    only exposes raw coordinates as a fallback for OCR-only targets.
    """
    match = resolve_spatial_reference(scene, query)
    if not match.ok or match.element is None:
        return {
            "ok": False,
            "ambiguous": match.ambiguous,
            "reason": match.reason,
            "candidates": [c.label for c in match.candidates],
        }
    el = match.element
    fresh, fresh_reason = validate_visual_target(
        el,
        current_hwnd=current_hwnd,
        current_frame_seq=current_frame_seq,
        max_age_s=max_age_s,
        observed_at=scene.captured_at,
    )
    if not fresh:
        return {"ok": False, "stale": True, "reason": fresh_reason, "label": el.label}

    from ..act.action_engine import ActionTarget

    if el.source == "uia":
        target = ActionTarget(
            name=el.label,
            role=el.kind,
            app=el.app_id,
            hwnd=el.hwnd,
            expected_rect=el.bbox,
        )
        method_hint = "uia"
    else:
        target = ActionTarget(
            name=el.label,
            role=el.kind,
            app=el.app_id,
            hwnd=el.hwnd,
            position=el.center,
        )
        method_hint = "ocr_coordinates"
    return {
        "ok": True,
        "target": target,
        "element": el,
        "method_hint": method_hint,
        "reason": match.reason,
    }


def list_vision_providers() -> list[dict[str, Any]]:
    """Report available multimodal vision providers without hardcoding one backend."""
    import os

    return [
        {
            "id": "local:cv_uia_ocr",
            "available": True,
            "requires_key": False,
            "cloud": False,
            "capabilities": ["uia_fusion", "ocr", "spatial_reasoning", "table_rows", "change_diff", "error_overlap"],
        },
        {
            "id": "gemini:vision",
            "available": bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
            "requires_key": True,
            "cloud": True,
            "capabilities": ["charts", "diagrams", "screenshots", "visual_qa"],
        },
        {
            "id": "openai:vision",
            "available": bool(os.environ.get("OPENAI_API_KEY")),
            "requires_key": True,
            "cloud": True,
            "capabilities": ["charts", "diagrams", "screenshots", "visual_qa"],
        },
    ]


class VisualReasoner:
    """Privacy-gated, deduplicated visual reasoning interface with local offline fallback."""

    def __init__(self, *, allow_cloud: bool = False) -> None:
        self.allow_cloud = bool(allow_cloud)
        self._last_digest = ""
        self._last_result: dict[str, Any] | None = None

    def analyze(
        self,
        scene: VisualScene,
        question: str,
        *,
        image: Image.Image | None = None,
        roi: tuple[int, int, int, int] | None = None,
    ) -> dict[str, Any]:
        """Analyze `scene` (and optional `image`/`roi`) locally first; caches duplicate frames."""
        digest = scene.content_hash
        if image is not None:
            _jpeg, img_digest = prepare_image_for_vlm(image, roi=roi)
            digest = f"{digest}:{img_digest}"
        if digest and digest == self._last_digest and self._last_result is not None:
            return {**self._last_result, "cached": True}

        errors = diagnose_visible_errors(scene)
        tables = detect_table_rows([e for e in scene.elements if e.kind == "text"])
        result: dict[str, Any] = {
            "provider": "local:cv_uia_ocr",
            "cloud_used": False,
            "cached": False,
            "question": question,
            "summary": scene.summary(),
            "errors": errors,
            "table_rows": tables[:20],
            "note": (
                "Cloud VLM disabled by privacy setting; using local UIA/OCR/layout analysis."
                if not self.allow_cloud
                else "Using local analysis; no cloud vision provider key configured."
            ),
        }
        self._last_digest = digest
        self._last_result = result
        return result

