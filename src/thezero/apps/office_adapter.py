"""Microsoft Office Adapters (Excel, Word, PowerPoint, Outlook).

Uses `win32com.client` when the Office COM ProgID is registered on Windows.
Falls back honestly to stdlib `csv` (`method="filesystem"`) for spreadsheet
creation/reading when Excel COM is unavailable or requested as `.csv`.
Never claims support when neither COM nor a suitable interface exists.
"""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path
from typing import Any

from .base import (
    AppActionResult,
    AppAdapter,
    AppCapability,
    AppIdentity,
    ensure_safe_home_path,
    progid_registered,
)

_HAS_WIN32COM = importlib.util.find_spec("win32com") is not None


def _dispatch_com(progid: str):
    import win32com.client  # type: ignore[import-untyped]

    return win32com.client.Dispatch(progid)


class ExcelAdapter(AppAdapter):
    app_id = "excel"
    display_name = "Microsoft Excel"

    def __init__(self) -> None:
        self._com_ok = _HAS_WIN32COM and progid_registered("Excel.Application")

    def capability(self) -> AppCapability:
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=True,  # CSV fallback works even without Excel COM
            supported_operations=("create_workbook", "read_workbook", "list_sheets"),
            preferred_method="api" if self._com_ok else "filesystem",
            connection_state="available" if self._com_ok else "degraded",
            verification_support=True,
            known_limitations=(
                "Full .xlsx automation uses Excel COM (`win32com`); otherwise falls back to .csv.",
                "Excel COM may fail in headless/non-interactive window stations.",
            ),
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        p = params or {}
        op = (operation or "").strip().lower()
        base = Path(p["base_dir"]) if p.get("base_dir") else None
        try:
            path = ensure_safe_home_path(p.get("path") or "", base_dir=base)
            use_csv = path.suffix.lower() == ".csv" or not self._com_ok
            if op == "create_workbook":
                rows: list[list[Any]] = list(p.get("rows") or [])
                if path.exists() and not p.get("confirm"):
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"file exists: {path.name}; pass confirm=True to overwrite")
                path.parent.mkdir(parents=True, exist_ok=True)
                if use_csv:
                    if path.suffix.lower() not in {".csv", ".tsv"}:
                        path = path.with_suffix(".csv")
                    delim = "\t" if path.suffix.lower() == ".tsv" else ","
                    with path.open("w", newline="", encoding="utf-8") as fh:
                        csv.writer(fh, delimiter=delim).writerows(rows)
                    # Verify readback
                    with path.open("r", newline="", encoding="utf-8") as fh:
                        check = list(csv.reader(fh, delimiter=delim))
                    ok = path.is_file() and len(check) == len(rows)
                    return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(path), "rows": len(check), "format": path.suffix})
                excel = _dispatch_com("Excel.Application")
                excel.Visible = False
                excel.DisplayAlerts = False
                wb = None
                try:
                    wb = excel.Workbooks.Add()
                    ws = wb.Worksheets(1)
                    if p.get("sheet_name"):
                        ws.Name = str(p["sheet_name"])[:31]
                    for r_idx, row in enumerate(rows, 1):
                        for c_idx, val in enumerate(row, 1):
                            ws.Cells(r_idx, c_idx).Value = val
                    wb.SaveAs(str(path))
                    return AppActionResult(ok=path.is_file(), verified=path.is_file(), app_id=self.app_id, operation=op, method="api", data={"path": str(path), "rows": len(rows), "format": path.suffix})
                finally:
                    if wb is not None:
                        wb.Close(SaveChanges=False)
                    excel.Quit()
            if op == "read_workbook":
                if not path.is_file():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"workbook not found: {path.name}")
                if path.suffix.lower() in {".csv", ".tsv"}:
                    delim = "\t" if path.suffix.lower() == ".tsv" else ","
                    with path.open("r", newline="", encoding="utf-8") as fh:
                        rows = list(csv.reader(fh, delimiter=delim))[:200]
                    return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(path), "rows": rows, "row_count": len(rows)})
                if not self._com_ok:
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error="Excel COM unavailable to read .xlsx")
                excel = _dispatch_com("Excel.Application")
                excel.Visible = False
                excel.DisplayAlerts = False
                wb = None
                try:
                    wb = excel.Workbooks.Open(str(path), ReadOnly=True)
                    ws = wb.Worksheets(1)
                    used = ws.UsedRange.Value
                    rows = [list(r) for r in used] if isinstance(used, tuple) else ([[used]] if used is not None else [])
                    return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="api", data={"path": str(path), "sheet": ws.Name, "rows": rows[:200], "row_count": len(rows)})
                finally:
                    if wb is not None:
                        wb.Close(SaveChanges=False)
                    excel.Quit()
            if op == "list_sheets":
                if not self._com_ok or not path.is_file():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error="Excel COM unavailable or file missing")
                excel = _dispatch_com("Excel.Application")
                excel.Visible = False
                excel.DisplayAlerts = False
                wb = None
                try:
                    wb = excel.Workbooks.Open(str(path), ReadOnly=True)
                    sheets = [ws.Name for ws in wb.Worksheets]
                    return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="api", data={"sheets": sheets, "count": len(sheets)})
                finally:
                    if wb is not None:
                        wb.Close(SaveChanges=False)
                    excel.Quit()
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"unsupported excel operation {op!r}")
        except Exception as exc:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=str(exc), recovery_hint="Close conflicting Excel locks or export as .csv.")


class WordAdapter(AppAdapter):
    app_id = "word"
    display_name = "Microsoft Word"

    def __init__(self) -> None:
        self._com_ok = _HAS_WIN32COM and progid_registered("Word.Application")

    def capability(self) -> AppCapability:
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=self._com_ok,
            supported_operations=("create_document", "read_document", "find_text") if self._com_ok else (),
            preferred_method="api" if self._com_ok else "none",
            connection_state="available" if self._com_ok else "unavailable",
            verification_support=self._com_ok,
            known_limitations=("Requires Microsoft Word COM (`Word.Application`) and `pywin32`.",),
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        if not self._com_ok:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=operation, method="none", error="Microsoft Word COM is unavailable on this machine.")
        p = params or {}
        op = (operation or "").strip().lower()
        base = Path(p["base_dir"]) if p.get("base_dir") else None
        try:
            path = ensure_safe_home_path(p.get("path") or "", base_dir=base)
            word = _dispatch_com("Word.Application")
            word.Visible = False
            doc = None
            try:
                if op == "create_document":
                    path.parent.mkdir(parents=True, exist_ok=True)
                    doc = word.Documents.Add()
                    doc.Content.Text = str(p.get("content") or "")
                    doc.SaveAs(str(path))
                    ok = path.is_file()
                    return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="api", data={"path": str(path)})
                if op in {"read_document", "find_text"}:
                    if not path.is_file():
                        return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"document not found: {path.name}")
                    doc = word.Documents.Open(str(path), ReadOnly=True)
                    text = str(doc.Content.Text or "")[:32000]
                    if op == "find_text":
                        q = str(p.get("query") or "")
                        found = q.lower() in text.lower()
                        return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="api", data={"found": found, "query": q})
                    return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="api", data={"path": str(path), "content": text})
                return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"unsupported word operation {op!r}")
            finally:
                if doc is not None:
                    doc.Close(SaveChanges=False)
                word.Quit()
        except Exception as exc:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=str(exc))


class PowerPointAdapter(AppAdapter):
    app_id = "powerpoint"
    display_name = "Microsoft PowerPoint"

    def __init__(self) -> None:
        self._com_ok = _HAS_WIN32COM and progid_registered("PowerPoint.Application")

    def capability(self) -> AppCapability:
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=self._com_ok,
            supported_operations=("create_presentation",) if self._com_ok else (),
            preferred_method="api" if self._com_ok else "none",
            connection_state="available" if self._com_ok else "unavailable",
            verification_support=self._com_ok,
            known_limitations=("Requires Microsoft PowerPoint COM (`PowerPoint.Application`) and `pywin32`.",),
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        if not self._com_ok:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=operation, method="none", error="Microsoft PowerPoint COM is unavailable on this machine.")
        p = params or {}
        if (operation or "").strip().lower() != "create_presentation":
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=operation, method="none", error=f"unsupported powerpoint operation {operation!r}")
        base = Path(p["base_dir"]) if p.get("base_dir") else None
        try:
            path = ensure_safe_home_path(p.get("path") or "", base_dir=base)
            path.parent.mkdir(parents=True, exist_ok=True)
            ppt = _dispatch_com("PowerPoint.Application")
            pres = ppt.Presentations.Add(WithWindow=False)
            try:
                slides = list(p.get("slides") or [{"title": str(p.get("title") or "Presentation"), "body": ""}])
                for idx, sl in enumerate(slides, 1):
                    slide = pres.Slides.Add(idx, 2)  # ppLayoutText
                    if slide.Shapes.Count >= 1:
                        slide.Shapes(1).TextFrame.TextRange.Text = str(sl.get("title") or "")
                    if slide.Shapes.Count >= 2:
                        slide.Shapes(2).TextFrame.TextRange.Text = str(sl.get("body") or "")
                pres.SaveAs(str(path))
                return AppActionResult(ok=path.is_file(), verified=path.is_file(), app_id=self.app_id, operation="create_presentation", method="api", data={"path": str(path), "slides": len(slides)})
            finally:
                pres.Close()
                ppt.Quit()
        except Exception as exc:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation="create_presentation", method="none", error=str(exc))


class OutlookAdapter(AppAdapter):
    app_id = "outlook"
    display_name = "Microsoft Outlook"

    def __init__(self) -> None:
        self._com_ok = _HAS_WIN32COM and progid_registered("Outlook.Application")

    def capability(self) -> AppCapability:
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=self._com_ok,
            supported_operations=() if not self._com_ok else ("inspect_account",),
            preferred_method="api" if self._com_ok else "none",
            connection_state="available" if self._com_ok else "unavailable",
            verification_support=self._com_ok,
            known_limitations=(
                "Outlook desktop COM (`Outlook.Application`) is not installed/registered on this system."
                if not self._com_ok
                else "Read-only inspection only; sending mail always requires confirmation.",
            ),
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        return AppActionResult(
            ok=False,
            verified=False,
            app_id=self.app_id,
            operation=operation,
            method="none",
            error="Outlook adapter is not enabled for mutating actions or COM is unavailable.",
        )
