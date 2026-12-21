"""File Explorer adapter combining `act/explorer.py` UIA navigation with safe filesystem APIs."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path
from typing import Any

from ..act import explorer
from .base import (
    AppActionResult,
    AppAdapter,
    AppCapability,
    AppIdentity,
    AppState,
    ensure_safe_home_path,
)


class ExplorerAdapter(AppAdapter):
    """Deep File Explorer integration: filesystem APIs for data integrity + UIA for visible navigation."""

    app_id = "explorer"
    display_name = "File Explorer"

    def capability(self) -> AppCapability:
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=True,
            supported_operations=(
                "navigate",
                "list_dir",
                "create_folder",
                "create_file",
                "rename",
                "copy",
                "move",
                "search",
                "metadata",
                "compress_zip",
                "extract_zip",
            ),
            preferred_method="filesystem",
            connection_state="available",
            verification_support=True,
            known_limitations=(
                "Filesystem mutations are restricted to the user's home directory (excluding .ssh/.aws/.gnupg/.env).",
                "Overwrite/destructive operations require explicit confirm=True.",
            ),
        )

    def inspect_state(self, identity: AppIdentity | None = None) -> AppState:
        hwnd = identity.hwnd if identity else 0
        cur_path = ""
        if hwnd:
            try:
                cur_path = explorer.read_explorer_path(hwnd) or ""
            except Exception:
                pass
        return AppState(
            app_id=self.app_id,
            hwnd=hwnd,
            window_title=identity.window_title if identity else "",
            active_document=cur_path,
            connection_state="connected" if hwnd else "available",
            extra={"current_path": cur_path},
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
            if op == "navigate":
                folder = str(p.get("folder") or p.get("path") or "Downloads")
                res = explorer.navigate_explorer(folder)
                return AppActionResult(
                    ok=res.ok,
                    verified=res.verified,
                    app_id=self.app_id,
                    operation=op,
                    method="uia",
                    data={"path": res.path, "method": res.method, "reused_window": res.reused_window},
                    error="" if res.ok else res.reason,
                )
            if op == "list_dir":
                target = ensure_safe_home_path(p.get("path") or "Downloads", base_dir=base)
                if not target.is_dir():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"folder not found: {target.name}")
                sort_by = str(p.get("sort_by") or "name").lower()
                entries = list(target.iterdir())
                if sort_by == "date":
                    entries.sort(key=lambda e: e.stat().st_mtime, reverse=True)
                elif sort_by == "size":
                    entries.sort(key=lambda e: (e.stat().st_size if e.is_file() else 0), reverse=True)
                else:
                    entries.sort(key=lambda e: (not e.is_dir(), e.name.lower()))
                items = [{"name": e.name, "is_dir": e.is_dir(), "size": e.stat().st_size if e.is_file() else 0} for e in entries[:100]]
                return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "items": items, "count": len(items)})
            if op == "create_folder":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                target.mkdir(parents=True, exist_ok=True)
                return AppActionResult(ok=target.is_dir(), verified=target.is_dir(), app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target)})
            if op == "create_file":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if target.exists() and not p.get("confirm"):
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"file already exists: {target.name}; pass confirm=True to overwrite")
                target.parent.mkdir(parents=True, exist_ok=True)
                content = str(p.get("content") or "")
                target.write_text(content, encoding="utf-8")
                exists = target.is_file()
                return AppActionResult(ok=exists, verified=exists, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "bytes": target.stat().st_size if exists else 0})
            if op in {"rename", "move", "copy"}:
                src = ensure_safe_home_path(p.get("src") or p.get("path") or "", base_dir=base)
                dst = ensure_safe_home_path(p.get("dst") or p.get("dest") or "", base_dir=base)
                if not src.exists():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"source not found: {src.name}")
                if dst.exists() and dst.is_file() and not p.get("confirm"):
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"destination exists: {dst.name}; pass confirm=True to overwrite")
                dst.parent.mkdir(parents=True, exist_ok=True)
                if op == "rename":
                    src.rename(dst)
                    ok = dst.exists() and not src.exists()
                elif op == "move":
                    final = dst / src.name if dst.is_dir() else dst
                    shutil.move(str(src), str(final))
                    ok = final.exists() and not src.exists()
                    dst = final
                else:
                    final = dst / src.name if dst.is_dir() else dst
                    if src.is_dir():
                        shutil.copytree(src, final, dirs_exist_ok=bool(p.get("confirm")))
                    else:
                        shutil.copy2(src, final)
                    ok = final.exists()
                    dst = final
                return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="filesystem", data={"src": str(src), "dst": str(dst)})
            if op == "search":
                root = ensure_safe_home_path(p.get("path") or "Downloads", base_dir=base)
                pattern = str(p.get("pattern") or "*")
                hits = [str(f) for f in sorted(root.rglob(pattern))[:50]]
                return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"matches": hits, "count": len(hits)})
            if op == "metadata":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if not target.exists():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"not found: {target.name}")
                st = target.stat()
                return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "is_dir": target.is_dir(), "size": st.st_size, "mtime": st.st_mtime})
            if op == "compress_zip":
                src = ensure_safe_home_path(p.get("src") or "", base_dir=base)
                dst = ensure_safe_home_path(p.get("dst") or "", base_dir=base)
                if not src.exists():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"source not found: {src.name}")
                with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
                    if src.is_dir():
                        for f in src.rglob("*"):
                            if f.is_file():
                                zf.write(f, f.relative_to(src))
                    else:
                        zf.write(src, src.name)
                ok = dst.is_file()
                return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="filesystem", data={"zip": str(dst), "size": dst.stat().st_size if ok else 0})
            if op == "extract_zip":
                src = ensure_safe_home_path(p.get("src") or "", base_dir=base)
                dst = ensure_safe_home_path(p.get("dst") or "", base_dir=base)
                dst.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(src, "r") as zf:
                    # Reject zip-slip paths escaping `dst`
                    dst_res = dst.resolve()
                    for member in zf.namelist():
                        out_p = (dst_res / member).resolve()
                        if dst_res not in out_p.parents and out_p != dst_res:
                            raise PermissionError(f"Blocked unsafe zip member: {member}")
                    zf.extractall(dst_res)
                return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"extracted_to": str(dst)})
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"unsupported explorer operation {op!r}")
        except Exception as exc:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=str(exc))
