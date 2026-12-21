"""Deterministic AST Command Parser, Validator, Optimizer & Executor for TheZero.

Compiles complex multi-part natural-language desktop commands into a strictly typed,
validated Abstract Syntax Tree (`CommandAST`) with zero LLM hallucinations:

Examples:
- "open 4 windows top left YouTube top right GitHub bottom left ChatGPT bottom right Notepad"
- "open 3 tabs YouTube, GitHub and ChatGPT"
- "minimize all windows then open Chrome and navigate to github.com"
- "open calculator and calculate 45 times 12 plus 8, then open Notepad and type done"
- "place YouTube on the left and Calculator on the right"
- "go to https://news.ycombinator.com"
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote_plus, urlsplit

from . import tile_intent
from .act import app_launch, windows_layout

MAX_AST_NODES = 12

_WAKE_RE = re.compile(
    r"^\s*(?:(?:hey|hi|hello|ok|okay|yo)[\s,.!]*(?:the\s*zero|zero|thezero)\b|thezero\s*,)[,.!:\s]*",
    re.I,
)
_QUESTION_GUARD = re.compile(
    r"\b(?:why|how\s+does|how\s+do|explain|summar\w*|debug|keyerror|traceback|weather|schedule|write\s+(?:an?\s+)?email|draft\s+(?:an?\s+)?email)\b",
    re.I,
)
_REGION_WORDS = (
    r"(?:top|upper|bottom|lower)[\s-]+(?:left|right)"
    r"|(?:left|right)[\s-]+(?:top|upper|bottom|lower)"
    r"|left|right|top|bottom|full(?:\s*screen)?"
)
_REGION_INLINE = re.compile(
    rf"\b(?P<reg>{_REGION_WORDS})(?:\s+(?:corner|side|half|quarter|window|one|browser))?\s+[:\-]?\s*(?P<target>[^,;]+?)(?=(?:\s+\b(?:{_REGION_WORDS})\b)|[,;]|\band\s+(?:then\s+)?|\bthen\b|$)",
    re.I,
)
_CLAUSE_SPLIT = re.compile(
    r"\s*(?:[;]\s*|,\s*(?:and\s+then\s+|then\s+|and\s+|next\s+|also\s+)?|\b(?:and\s+then|and\s+also|and\s+next|after\s+that|then|next|also)\b[\s,]*)",
    re.I,
)
_OPEN_TABS_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch)\s+(?:(?:\d+|one|two|three|four|five|six|seven|eight)\s+)?(?:new\s+)?tabs?\s+(?:for|with|showing|of|:)?\s*(.+)$",
    re.I,
)
_IN_TAB_RE = re.compile(
    r"^(?:in|on|at)\s+(?:the\s+)?(?:first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|next|another|new)\s+tab\s+(?:open|go\s+to|load|show|navigate\s+to)\s+(.+)$",
    re.I,
)
_NAV_RE = re.compile(
    r"^(?:please\s+)?(?:navigate\s+to|go\s+to|browse\s+to|visit|load|open\s+url)\s+(?:the\s+)?(\S+)$",
    re.I,
)
_CALC_RE = re.compile(
    r"^(?:please\s+)?(?:(?:open|launch|start)\s+(?:the\s+|my\s+)?calc(?:ulator)?(?:\s+app)?[\s,]+(?:and\s+)?(?:do|calculate|compute|solve|type|find|work\s+out)?\s*|calc(?:ulate|ulator)?\s+|compute\s+|solve\s+|do\s+)(.+)$",
    re.I,
)
_SEARCH_RE = re.compile(
    r"^(?:please\s+)?(?:search|look\s+up|google|find)\s+(?:for\s+)?(.+?)(?:\s+(?:on|in)\s+(youtube|google|maps|google\s+maps|github|amazon|flipkart|spotify|reddit|wikipedia))?$",
    re.I,
)
_TYPE_RE = re.compile(
    r"^(?:please\s+)?(?:(?:open|launch)\s+(?:the\s+)?(?P<open_app>notepad|wordpad|word|sticky\s+notes)\s+(?:and\s+)?(?:type|write|enter)\s+(?P<open_text>.+)|(?:type|write|enter)\s+[\"']?(?P<text>.+?)[\"']?\s+(?:in|into|on)\s+(?:the\s+)?(?P<app>notepad|wordpad|word|sticky\s+notes))$",
    re.I,
)
_PLACE_AT_RE = re.compile(
    rf"^(?:please\s+)?(?:open|launch|start|place|put|move|snap|show)\s+(?:the\s+|my\s+)?(?P<target>.+?)\s+(?:on|at|in|into|to)\s+(?:the\s+)?(?P<reg>{_REGION_WORDS})(?:\s+(?:corner|side|half|quarter|window))?$",
    re.I,
)
_OPEN_SIMPLE_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch|start|bring\s+up)\s+(?:the\s+|my\s+|a\s+|an\s+)?(.+?)(?:\s+(?:app|application|program))?$",
    re.I,
)
_MIN_ALL_RE = re.compile(
    r"^(?:please\s+)?(?:minimi[sz]e|minize|hide)\s+(?:all(?:\s+(?:the\s+|my\s+)?windows)?|everything)$|^show\s+(?:the\s+)?desktop$",
    re.I,
)
_REST_ALL_RE = re.compile(
    r"^(?:please\s+)?(?:restore|unminimi[sz]e|show)\s+(?:all(?:\s+(?:the\s+|my\s+)?windows)?|everything)$",
    re.I,
)
_DOMAIN_RE = re.compile(r"^(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?$", re.I)

SEARCH_URLS = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "maps": "https://www.google.com/maps/search/{q}",
    "google maps": "https://www.google.com/maps/search/{q}",
    "github": "https://github.com/search?q={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "flipkart": "https://www.flipkart.com/search?q={q}",
    "spotify": "https://open.spotify.com/search/{q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "wikipedia": "https://en.wikipedia.org/wiki/Special:Search?search={q}",
}

# ---------------------------------------------------------------------------
# Typed AST Nodes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TileSlot:
    region: str
    kind: str  # "url" | "app"
    target: str
    label: str = ""


@dataclass(frozen=True)
class WindowOpNode:
    op: str  # "minimize_all" | "restore_all"
    stage: int = 0


@dataclass(frozen=True)
class TileLayoutNode:
    slots: tuple[TileSlot, ...]
    stage: int = 1


@dataclass(frozen=True)
class OpenTabsNode:
    urls: tuple[str, ...]
    labels: tuple[str, ...] = ()
    stage: int = 1


@dataclass(frozen=True)
class OpenUrlNode:
    url: str
    label: str = ""
    region: str = ""
    stage: int = 1


@dataclass(frozen=True)
class OpenAppNode:
    name: str
    region: str = ""
    stage: int = 1


@dataclass(frozen=True)
class CalcNode:
    expr: str
    expected: str = ""
    stage: int = 2


@dataclass(frozen=True)
class TypeIntoNode:
    app: str
    text: str
    stage: int = 2


@dataclass(frozen=True)
class MoveWindowNode:
    target: str
    region: str
    stage: int = 3


ASTNode = WindowOpNode | TileLayoutNode | OpenTabsNode | OpenUrlNode | OpenAppNode | CalcNode | TypeIntoNode | MoveWindowNode


@dataclass(frozen=True)
class CommandAST:
    raw: str
    nodes: tuple[ASTNode, ...]
    errors: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return bool(self.nodes) and not self.errors and len(self.nodes) <= MAX_AST_NODES


# ---------------------------------------------------------------------------
# Safe target resolution helpers
# ---------------------------------------------------------------------------


def _safe_url(raw: str) -> str | None:
    s = (raw or "").strip().strip("\"'.,;")
    if not s:
        return None
    low = s.lower()
    if low in tile_intent.KNOWN:
        return tile_intent.KNOWN[low]
    if _DOMAIN_RE.match(s):
        url = s if low.startswith(("http://", "https://")) else f"https://{s}"
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return url
    return None


def _resolve_target(raw: str) -> tuple[str, str, str] | None:
    """Resolve `raw` -> `(kind, value, label)` where `kind` is `'url'` or `'app'`."""
    clean = re.sub(r"^(?:the|my|a|an|open|show|load|go\s+to)\s+", "", (raw or "").strip(" .,;"), flags=re.I).strip()
    clean = re.sub(r"\s+(?:app|application|window|tab|site|website|corner|browser)$", "", clean, flags=re.I).strip()
    if not clean:
        return None
    # Refuse non-http(s) URI schemes (ftp://, file://, javascript:, etc.)
    if "://" in clean and not clean.lower().startswith(("http://", "https://")):
        return None
    url = _safe_url(clean)
    if url is not None:
        return "url", url, clean.title() if clean.lower() in tile_intent.KNOWN else clean
    return "app", clean, clean.title()


def _parse_region(raw: str) -> str:
    return windows_layout.region_of((raw or "").strip())


def _safe_calc(text: str) -> tuple[str, str] | None:
    expr = app_launch.calc_expr(text) or app_launch.math_expr(text)
    if not expr:
        return None
    val = app_launch.eval_expr(expr)
    if not val:
        return None
    return expr, val


def _split_clauses(text: str) -> list[str]:
    clean = _WAKE_RE.sub("", (text or "").strip()).strip(" .!")
    if not clean:
        return []
    # Also split on ", and " when followed by an action or region
    parts = [p.strip(" ,;.") for p in _CLAUSE_SPLIT.split(clean) if p.strip(" ,;.")]
    out: list[str] = []
    for part in parts:
        # Don't break "open 3 tabs YouTube and GitHub" or "open calculator and do 30 + 44"
        if re.match(r"^(?:open|launch)\s+(?:\d+|one|two|three|four|five|six)?\s*(?:new\s+)?tabs?\b", part, re.I):
            out.append(part)
            continue
        if re.match(r"^(?:open|launch)\s+(?:the\s+)?calc(?:ulator)?\b.*\band\b", part, re.I):
            out.append(part)
            continue
        if re.match(r"^(?:open|launch)\s+(?:notepad|wordpad)\b.*\band\s+(?:type|write)\b", part, re.I):
            out.append(part)
            continue
        # Split implicit-verb placed pairs: "place YouTube on the left and Notepad on the right"
        if re.search(rf"\b(?:on|at|in|to)\s+(?:the\s+)?(?:{_REGION_WORDS})\b", part, re.I) and re.search(r"\band\b", part, re.I):
            lead_m = re.match(r"^(place|put|open|launch|move|snap)\s+", part, re.I)
            inherited_verb = lead_m.group(1) if lead_m else "place"
            split_part = re.sub(
                r"\b(left|right|top|bottom|full|corner|side|half|quarter)\s+\band\b\s+",
                r"\1\n",
                part,
                flags=re.I,
            )
            segs = [s.strip() for s in split_part.split("\n") if s.strip()]
            if len(segs) >= 2:
                for seg in segs:
                    if not re.match(r"^(?:open|launch|start|place|put|move|snap|go\s+to|navigate|calc|type|write|minimize|maximize|restore|close|search|play)\b", seg, re.I):
                        out.append(f"{inherited_verb} {seg}")
                    else:
                        out.append(seg)
                continue
        sub = [s.strip() for s in re.split(r"\s+\band\b\s+(?=(?:open|launch|start|place|put|move|snap|go\s+to|navigate|visit|calc|calculate|compute|type|write|minimize|maximize|restore|close|search|play|in\s+the\s+))", part, flags=re.I) if s.strip()]
        out.extend(sub)
    return out


def _parse_inline_slots(text: str) -> list[TileSlot]:
    """Parse inline corner layouts: 'open 4 windows top left YouTube top right GitHub ...'."""
    hits = list(_REGION_INLINE.finditer(text))
    if len(hits) < 2:
        return []
    slots: list[TileSlot] = []
    seen_regs: set[str] = set()
    for m in hits:
        reg = _parse_region(m.group("reg"))
        if not reg or reg in seen_regs:
            continue
        resolved = _resolve_target(m.group("target"))
        if resolved is None:
            continue
        kind, val, label = resolved
        seen_regs.add(reg)
        slots.append(TileSlot(region=reg, kind=kind, target=val, label=label))
    return slots if len(slots) >= 2 else []


def _parse_clause(clause: str) -> ASTNode | None:
    c = clause.strip(" ,;.")
    if not c:
        return None

    if _MIN_ALL_RE.match(c):
        return WindowOpNode("minimize_all")
    if _REST_ALL_RE.match(c):
        return WindowOpNode("restore_all")

    # Open multiple tabs in one browser
    mt = _OPEN_TABS_RE.match(c)
    if mt:
        raw_items = re.split(r"\s*(?:,|&|\band\b)\s*", mt.group(1).strip())
        urls, labels = [], []
        for item in raw_items:
            u = _safe_url(re.sub(r"^(?:the|my|a|an)\s+", "", item.strip(), flags=re.I))
            if u:
                urls.append(u)
                labels.append(item.strip().title())
        if urls:
            return OpenTabsNode(tuple(urls), tuple(labels))

    # "in the first tab open YouTube"
    mit = _IN_TAB_RE.match(c)
    if mit:
        u = _safe_url(mit.group(1).strip())
        if u:
            return OpenTabsNode((u,), (mit.group(1).strip().title(),))

    # Safe Notepad/Wordpad typing (including "open notepad and type hello")
    mty = _TYPE_RE.match(c)
    if mty:
        app = (mty.group("open_app") or mty.group("app") or "").strip()
        txt = (mty.group("open_text") or mty.group("text") or "").strip().strip("\"'")
        if app and txt:
            return TypeIntoNode(app=app, text=txt)

    # Calculator expression ("open calculator and do 45 times 12 plus 8" or "calculate 30+44")
    mc = _CALC_RE.match(c)
    if mc:
        calc = _safe_calc(mc.group(1))
        if calc is not None:
            expr, expected = calc
            return CalcNode(expr=expr, expected=expected)

    # Search URL ("search python on github")
    ms = _SEARCH_RE.match(c)
    if ms:
        q = ms.group(1).strip()
        site = re.sub(r"\s+", " ", (ms.group(2) or "google").strip().lower())
        tpl = SEARCH_URLS.get(site, SEARCH_URLS["google"])
        return OpenUrlNode(url=tpl.format(q=quote_plus(q)), label=f"{q} on {site.title()}")

    # Explicit navigate/go to URL or domain
    mn = _NAV_RE.match(c)
    if mn:
        u = _safe_url(mn.group(1))
        if u:
            return OpenUrlNode(url=u, label=mn.group(1))

    # Placed open/move ("place YouTube on the top left", "open Notepad on the right")
    mp = _PLACE_AT_RE.match(c)
    if mp:
        reg = _parse_region(mp.group("reg"))
        verb_low = c.split()[0].lower()
        target_raw = mp.group("target").strip()
        if reg and target_raw:
            if verb_low in {"move", "snap"}:
                return MoveWindowNode(target=target_raw, region=reg)
            resolved = _resolve_target(target_raw)
            if resolved:
                kind, val, label = resolved
                if kind == "url":
                    return OpenUrlNode(url=val, label=label, region=reg)
                return OpenAppNode(name=val, region=reg)

    # Simple open ("open Chrome", "open github.com", "open Notepad")
    mo = _OPEN_SIMPLE_RE.match(c)
    if mo:
        resolved = _resolve_target(mo.group(1))
        if resolved:
            kind, val, label = resolved
            if kind == "url":
                return OpenUrlNode(url=val, label=label)
            if val.lower() in {"calc", "calculator"}:
                return OpenAppNode(name="Calculator")
            return OpenAppNode(name=val)

    return None


def optimize_ast(nodes: list[ASTNode]) -> tuple[ASTNode, ...]:
    """Merge corner-placed opens into an atomic `TileLayoutNode` and order safely."""
    placed: list[TileSlot] = []
    others: list[ASTNode] = []
    for node in nodes:
        if isinstance(node, OpenUrlNode) and node.region:
            placed.append(TileSlot(region=node.region, kind="url", target=node.url, label=node.label))
        elif isinstance(node, OpenAppNode) and node.region:
            placed.append(TileSlot(region=node.region, kind="app", target=node.name, label=node.name.title()))
        elif isinstance(node, TileLayoutNode):
            placed.extend(node.slots)
        else:
            others.append(node)

    # Merge multiple bare OpenUrlNode entries into one OpenTabsNode? Keep separate if <=1,
    # merge if user explicitly asked for tabs (already OpenTabsNode).
    out: list[ASTNode] = []
    if len(placed) >= 2:
        # Deduplicate keeping last target per region
        by_reg: dict[str, TileSlot] = {}
        for s in placed:
            by_reg[s.region] = s
        out.append(TileLayoutNode(tuple(by_reg.values())))
    elif len(placed) == 1:
        s = placed[0]
        if s.kind == "url":
            out.append(OpenUrlNode(url=s.target, label=s.label, region=s.region))
        else:
            out.append(OpenAppNode(name=s.target, region=s.region))

    out.extend(others)
    out.sort(key=lambda n: n.stage)
    return tuple(out)


def parse_ast(text: str) -> CommandAST | None:
    """Parse a natural-language command into a validated `CommandAST`, or `None`."""
    raw = _WAKE_RE.sub("", (text or "").strip()).strip()
    if not raw or _QUESTION_GUARD.search(raw) or raw.endswith("?"):
        return None

    # Fast check for multi-tab command before comma-splitting ("open 3 tabs YouTube, GitHub and ChatGPT")
    mt_whole = _OPEN_TABS_RE.match(raw)
    if mt_whole and not re.search(r"\b(?:then|minimize|maximize|calc|type|notepad)\b", raw, re.I):
        node = _parse_clause(raw)
        if node is not None:
            return CommandAST(raw=text, nodes=(node,))

    # Fast check for inline multi-corner layout ("open 4 windows top left YouTube top right ...")
    inline_slots = _parse_inline_slots(raw)
    if inline_slots:
        # Also parse any trailing non-slot clauses (e.g., ", open calculator and do 30+44")
        extra: list[ASTNode] = []
        for cl in _split_clauses(raw):
            if _REGION_INLINE.search(cl):
                continue
            parsed = _parse_clause(cl)
            if parsed is not None:
                extra.append(parsed)
        nodes = optimize_ast([TileLayoutNode(tuple(inline_slots)), *extra])
        return CommandAST(raw=text, nodes=nodes)

    clauses = _split_clauses(raw)
    if not clauses:
        return None

    parsed_nodes: list[ASTNode] = []
    for cl in clauses:
        node = _parse_clause(cl)
        if node is None:
            # Strict zero-hallucination guard: if ANY clause isn't understood, abort AST
            # rather than silently executing a partial wrong plan.
            return None
        parsed_nodes.append(node)

    if len(parsed_nodes) > MAX_AST_NODES:
        return CommandAST(raw=text, nodes=(), errors=(f"Too many steps ({len(parsed_nodes)} > {MAX_AST_NODES}).",))

    return CommandAST(raw=text, nodes=optimize_ast(parsed_nodes))


def should_use_ast(ast: CommandAST | None) -> bool:
    """Return True when the AST adds value (complex multi-step, layout, tabs, or inline calc)."""
    if ast is None or not ast.valid:
        return False
    if len(ast.nodes) >= 2:
        return True
    node = ast.nodes[0]
    return isinstance(node, (TileLayoutNode, OpenTabsNode, CalcNode, TypeIntoNode))


# ---------------------------------------------------------------------------
# Executor with per-node error isolation
# ---------------------------------------------------------------------------


async def execute_ast(
    plan: CommandAST,
    *,
    live: bool = True,
    history: Any | None = None,
    on_glide: Callable[[int], None] | None = None,
) -> str:
    """Execute a validated `CommandAST` in safe topological stage order."""
    if not plan.valid:
        return "; ".join(plan.errors) or "Invalid command plan."
    if not live:
        return "Dry-run plan: " + "; ".join(_describe_node(n) for n in plan.nodes) + "."

    done: list[str] = []
    failed: list[str] = []
    last_hwnd = 0

    for node in plan.nodes:
        try:
            if isinstance(node, WindowOpNode):
                if node.op == "minimize_all":
                    n = await asyncio.to_thread(windows_layout.minimize_all_windows)
                    done.append(f"Minimized {n} window(s)" if n else "Showing desktop")
                elif node.op == "restore_all":
                    n = await asyncio.to_thread(windows_layout.restore_all_windows)
                    done.append(f"Restored {n} window(s)")

            elif isinstance(node, TileLayoutNode):
                urls = [s.target for s in node.slots if s.kind == "url"]
                apps = [s for s in node.slots if s.kind == "app"]
                order: list[int] = []
                if urls:
                    out = await asyncio.to_thread(windows_layout.open_tiled, len(urls), urls, "", 12.0, True)
                    url_hwnds = list(out.get("hwnds") or [])
                    url_idx = 0
                    for s in node.slots:
                        if s.kind == "url" and url_idx < len(url_hwnds):
                            h = int(url_hwnds[url_idx])
                            url_idx += 1
                            await asyncio.to_thread(windows_layout.move_to, h, s.region)
                            order.append(h)
                            last_hwnd = h
                for s in apps:
                    res = await asyncio.to_thread(app_launch.open_app, s.target)
                    if res.get("status") == "opened":
                        h = int(res.get("hwnd") or 0)
                        if not h:
                            h = await asyncio.to_thread(windows_layout.find_by_title, s.target, 2.0)
                        if h:
                            await asyncio.to_thread(windows_layout.move_to, h, s.region)
                            order.append(h)
                            last_hwnd = h
                if order:
                    windows_layout.LAST_TILED[:] = order[:6]
                summary = ", ".join(f"{s.label} ({s.region})" for s in node.slots)
                done.append(f"Placed {summary}")

            elif isinstance(node, OpenTabsNode):
                hwnd = await asyncio.to_thread(windows_layout.preferred_browser_window, node.urls[0], prefer_active=True)
                if not hwnd:
                    out = await asyncio.to_thread(windows_layout.open_tiled, 1, [node.urls[0]], "", 10.0, False)
                    hwnds = list(out.get("hwnds") or [])
                    hwnd = int(hwnds[0]) if hwnds else 0
                    rest = node.urls[1:]
                else:
                    await asyncio.to_thread(windows_layout.navigate, hwnd, node.urls[0])
                    rest = node.urls[1:]
                for u in rest:
                    if hwnd:
                        await asyncio.to_thread(windows_layout.focus_window, hwnd)
                        await asyncio.to_thread(windows_layout.send_key, "ctrl", "t")
                        await asyncio.sleep(0.18)
                        await asyncio.to_thread(windows_layout.navigate, hwnd, u)
                if hwnd:
                    last_hwnd = hwnd
                done.append(f"Opened {len(node.urls)} tab(s)")

            elif isinstance(node, OpenUrlNode):
                hwnd = await asyncio.to_thread(windows_layout.preferred_browser_window, node.url, prefer_active=True)
                if hwnd and not node.region:
                    await asyncio.to_thread(windows_layout.navigate, hwnd, node.url)
                else:
                    out = await asyncio.to_thread(windows_layout.open_tiled, 1, [node.url], "", 10.0, False)
                    hwnds = list(out.get("hwnds") or [])
                    hwnd = int(hwnds[0]) if hwnds else hwnd
                if hwnd and node.region:
                    await asyncio.to_thread(windows_layout.move_to, hwnd, node.region)
                if hwnd:
                    last_hwnd = hwnd
                    if history is not None:
                        history.record("web", target=node.label or node.url, url=node.url, hwnd=hwnd, command=plan.raw)
                done.append(f"Opened {node.label or node.url}")

            elif isinstance(node, OpenAppNode):
                res = await asyncio.to_thread(app_launch.open_app, node.name)
                if res.get("status") != "opened":
                    failed.append(f"Couldn't open {node.name}")
                    continue
                h = int(res.get("hwnd") or 0)
                if not h:
                    h = await asyncio.to_thread(windows_layout.find_by_title, node.name, 1.5)
                if h and node.region:
                    await asyncio.to_thread(windows_layout.move_to, h, node.region)
                if h:
                    last_hwnd = h
                    if history is not None:
                        history.record("app", target=str(res.get("app") or node.name), hwnd=h, command=plan.raw)
                done.append(f"Opened {res.get('app') or node.name}")

            elif isinstance(node, CalcNode):
                ok = await asyncio.to_thread(app_launch.calculator_type, node.expr)
                if ok:
                    done.append(f"Calculator: {node.expr} = {node.expected}" if node.expected else f"Calculated {node.expr}")
                else:
                    failed.append(f"Couldn't type {node.expr} into Calculator")

            elif isinstance(node, TypeIntoNode):
                ok, msg = await asyncio.to_thread(app_launch.type_into_app, node.app, node.text, full_utterance=plan.raw)
                if ok:
                    done.append(f"Typed into {node.app}")
                else:
                    failed.append(msg or f"Couldn't type into {node.app}")

            elif isinstance(node, MoveWindowNode):
                h, _t = await asyncio.to_thread(windows_layout.find_any_window, node.target)
                if h and await asyncio.to_thread(windows_layout.move_to, h, node.region):
                    last_hwnd = h
                    done.append(f"Moved {node.target} to {node.region}")
                else:
                    failed.append(f"Couldn't find {node.target}")
        except Exception as exc:
            failed.append(f"{_describe_node(node)}: {type(exc).__name__}")

    if last_hwnd and on_glide is not None:
        on_glide(last_hwnd)

    parts = done + failed
    return ("; ".join(parts) + ".") if parts else "Nothing executed."


def _describe_node(node: ASTNode) -> str:
    if isinstance(node, WindowOpNode):
        return node.op
    if isinstance(node, TileLayoutNode):
        return "tile " + ", ".join(f"{s.label}@{s.region}" for s in node.slots)
    if isinstance(node, OpenTabsNode):
        return f"open {len(node.urls)} tab(s)"
    if isinstance(node, OpenUrlNode):
        return f"open {node.label or node.url}"
    if isinstance(node, OpenAppNode):
        return f"open {node.name}"
    if isinstance(node, CalcNode):
        return f"calc {node.expr}={node.expected}"
    if isinstance(node, TypeIntoNode):
        return f"type in {node.app}"
    if isinstance(node, MoveWindowNode):
        return f"move {node.target} to {node.region}"
    return str(node)
