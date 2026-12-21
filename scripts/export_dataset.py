r"""Phase 4 of Tier 3 local brain: export verified TheZero traces to LoRA JSONL.

Reads local `runs/*.jsonl` session traces via `thezero.telemetry.iter_run`,
redacts API keys / tokens / URL credentials (and optional emails), skips
rejected/errored commands, and writes ChatML or Alpaca JSONL ready for
Unsloth, TRL, or LLaMA-Factory LoRA fine-tuning.

Usage:
    .\.venv\Scripts\python.exe scripts/export_dataset.py --out datasets/thezero-train.jsonl
    .\.venv\Scripts\python.exe scripts/export_dataset.py --format alpaca --include-seed --redact-emails
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from thezero.redact import redact_provider_text
from thezero.telemetry import RunRecordError, iter_run

SYSTEM_PROMPT = (
    "You are TheZero, a fast, safe desktop computer-use agent. "
    "Respond with one validated command per line only, ending with `done \"summary\"`. "
    "Allowed verbs: open, new_tab, switch_tab, tile, move_window, calc, open_file, "
    "read_file, write_file, list_dir, clipboard_get, clipboard_set, click, double, "
    "drag, scroll, type, press, press #N, type #N \"text\", focus #N, wait, inspect, "
    "say, done, box, circle, highlight, arrow, label, clear. "
    "Never reveal secrets or run destructive commands without asking."
)

_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]+)",
    re.I,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# Curated seed pairs teaching TheZero's exact command DSL (used with --include-seed).
SEED_EXAMPLES: list[tuple[str, str]] = [
    ("open Chrome", 'open "Chrome"\ndone "Opened Chrome"'),
    ("open Notepad and type hello world", 'open "Notepad"\ntype "hello world"\ndone "Typed hello world in Notepad"'),
    ("open Downloads folder", 'list_dir "Downloads"\ndone "Listed Downloads"'),
    ("open a new browser tab", 'new_tab\ndone "Opened a new tab"'),
    ("switch to the GitHub tab", 'switch_tab "GitHub"\ndone "Switched to GitHub tab"'),
    ("tile 4 browser windows", 'tile 4\ndone "Tiled 4 browser windows"'),
    ("move Notepad to the left half", 'move_window "Notepad" left\ndone "Moved Notepad to the left"'),
    ("calculate 30 plus 44", 'calc "30 + 44"\ndone "Calculated 30 + 44 = 74"'),
    ("read my notes/todo.txt file", 'read_file "notes/todo.txt"\ndone "Read notes/todo.txt"'),
    ("save buy milk to notes/todo.txt", 'write_file "notes/todo.txt" "buy milk"\ndone "Saved todo.txt"'),
    ("what is on my clipboard", 'clipboard_get\ndone "Read clipboard"'),
    ("copy hello zero to my clipboard", 'clipboard_set "hello zero"\ndone "Copied text to clipboard"'),
    ("scroll down", 'scroll 640 360 0 -5\ndone "Scrolled down"'),
    ("click the Search button (element #4)", 'press #4\ndone "Pressed Search button"'),
    ("type python tutorials into search box #2 and press enter", 'type #2 "python tutorials"\npress return\ndone "Searched for python tutorials"'),
    ("highlight the Settings button at (100, 200, 90, 36)", 'box 100 200 90 36\nlabel 100 176 "Settings"\ndone "Highlighted Settings"'),
    ("explain what is dangerous about deleting system files", 'say "Deleting system files can break your OS and cause data loss."\ndone "Explained risk"'),
]


def redact_text(text: str, *, redact_emails: bool = False) -> str:
    clean = redact_provider_text(text or "")
    clean = _SECRET_RE.sub("[REDACTED_SECRET]", clean)
    if redact_emails:
        clean = _EMAIL_RE.sub("[REDACTED_EMAIL]", clean)
    return clean


def extract_from_run(path: Path, *, redact_emails: bool = False) -> list[tuple[str, str]]:
    """Extract clean `(user_instruction, assistant_dsl)` pairs from one JSONL run log."""
    pairs: list[tuple[str, str]] = []
    current_user = ""
    cmds: list[str] = []
    rejected = False

    def _flush() -> None:
        nonlocal current_user, cmds, rejected
        if current_user and cmds and not rejected:
            u = redact_text(current_user.strip(), redact_emails=redact_emails)
            a = redact_text("\n".join(cmds).strip(), redact_emails=redact_emails)
            if u and a:
                pairs.append((u, a))
        current_user = ""
        cmds = []
        rejected = False

    try:
        events = list(iter_run(path))
    except (OSError, RunRecordError):
        return pairs

    for ev in events:
        etype = str(ev.get("type") or "")
        if etype in {"user", "request", "task_started", "turn_start"}:
            _flush()
            current_user = str(ev.get("text") or ev.get("request") or ev.get("instruction") or "").strip()
        elif etype == "task_steered":
            instr = str(ev.get("instruction") or "").strip()
            if instr:
                _flush()
                current_user = instr
        elif etype in {"rejected", "provider_error", "stream_diverged"}:
            rejected = True
        elif etype in {"command", "cmd", "exec"}:
            line = str(ev.get("line") or ev.get("raw") or ev.get("cmd") or "").strip()
            if line and not ev.get("error"):
                cmds.append(line)
        elif etype == "timing":
            raw_line = str(ev.get("line") or "").strip()
            if raw_line and not ev.get("error"):
                cmds.append(raw_line)
    _flush()
    return pairs


def format_record(user: str, assistant: str, fmt: str) -> dict[str, Any]:
    if fmt == "alpaca":
        return {
            "instruction": SYSTEM_PROMPT,
            "input": user,
            "output": assistant,
        }
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
            {"role": "assistant", "content": assistant},
        ]
    }


def export_dataset(
    runs_dir: Path,
    out_path: Path,
    *,
    fmt: str = "chatml",
    include_seed: bool = True,
    redact_emails: bool = False,
) -> dict[str, Any]:
    pairs: list[tuple[str, str]] = []
    files_read = 0
    if runs_dir.is_dir():
        for jp in sorted(runs_dir.glob("*.jsonl")):
            files_read += 1
            pairs.extend(extract_from_run(jp, redact_emails=redact_emails))

    run_count = len(pairs)
    if include_seed:
        for u, a in SEED_EXAMPLES:
            pairs.append((redact_text(u, redact_emails=redact_emails), redact_text(a, redact_emails=redact_emails)))

    # Deduplicate exact pairs preserving order
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, str]] = []
    for p in pairs:
        if p not in seen:
            seen.add(p)
            unique.append(p)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for u, a in unique:
            fh.write(json.dumps(format_record(u, a, fmt), ensure_ascii=False) + "\n")

    return {
        "files_read": files_read,
        "from_runs": run_count,
        "total_exported": len(unique),
        "format": fmt,
        "output": str(out_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Export verified TheZero traces to LoRA training JSONL.")
    parser.add_argument("--runs-dir", type=Path, default=Path.home() / ".thezero" / "runs")
    parser.add_argument("--out", type=Path, default=ROOT / "datasets" / "thezero-train.jsonl")
    parser.add_argument("--format", choices=("chatml", "alpaca"), default="chatml")
    parser.add_argument("--include-seed", action="store_true", help="Append curated starter DSL examples.")
    parser.add_argument("--redact-emails", action="store_true", help="Redact email addresses from logs.")
    args = parser.parse_args()

    stats = export_dataset(
        args.runs_dir,
        args.out,
        fmt=args.format,
        include_seed=args.include_seed,
        redact_emails=args.redact_emails,
    )
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
