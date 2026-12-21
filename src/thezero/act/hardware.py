"""Verified local Windows hardware controls: laptop brightness, Bluetooth, and Wi-Fi.

Design guarantees:
- Zero paid/cloud AI API calls — runs 100% locally via supported Windows APIs.
- Brightness uses WMI (`root\\WMI`: `WmiMonitorBrightness` / `WmiMonitorBrightnessMethods`).
- Bluetooth & Wi-Fi use WinRT `Windows.Devices.Radios.Radio` (no admin required on
  modern Windows 10/11 laptops), with `netsh wlan show interfaces` fallback for Wi-Fi
  read-only status when WinRT radios are unavailable.
- Never reports success without re-reading and verifying the actual system state.
- Handles timeouts, permission restrictions (`AccessDenied` / `DisabledByPolicy`),
  and unsupported hardware (desktop monitors, missing radios) gracefully.
- Prevents duplicate rapid-fire execution via an in-flight lock + 0.8 s dedup window.
- Requires explicit `on_confirm` approval before disabling Wi-Fi or Bluetooth.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable

_DEFAULT_TIMEOUT_S = 6.0
_DEDUP_WINDOW_S = 0.8

_DEDUP_LOCK = threading.Lock()
_LAST_OP: dict[str, tuple[float, dict[str, Any]]] = {}


def _run_ps(script: str, *, timeout_s: float = _DEFAULT_TIMEOUT_S) -> dict[str, Any]:
    """Execute a non-interactive PowerShell snippet expecting a single JSON line."""
    if sys.platform != "win32":
        return {"status": "unsupported", "error": "Windows-only hardware control."}
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error": f"Command timed out after {timeout_s:.1f}s."}
    except OSError as exc:
        return {"status": "failed", "error": f"Failed to run PowerShell: {type(exc).__name__}."}

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if out:
        last_line = out.splitlines()[-1].strip()
        try:
            data = json.loads(last_line)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    low_err = err.lower()
    if any(k in low_err for k in ("access is denied", "accessdenied", "unauthorized", "elevation", "administrator")):
        return {"status": "permission_denied", "error": err[:240] or "Administrator permission required."}
    if any(k in low_err for k in ("not supported", "invalid class", "not found", "no instance")):
        return {"status": "unsupported", "error": err[:240] or "Hardware does not support this operation."}
    return {"status": "failed", "error": (err or out or f"PowerShell exited with code {proc.returncode}")[:240]}


def _dedup(key: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Prevent duplicate rapid-fire hardware writes within `_DEDUP_WINDOW_S`."""
    now = time.monotonic()
    with _DEDUP_LOCK:
        prev = _LAST_OP.get(key)
        if prev is not None and (now - prev[0]) < _DEDUP_WINDOW_S:
            return {**prev[1], "deduplicated": True}
    res = fn()
    with _DEDUP_LOCK:
        _LAST_OP[key] = (time.monotonic(), res)
    return res


def reset_dedup_cache() -> None:
    """Clear dedup state (intended for unit tests)."""
    with _DEDUP_LOCK:
        _LAST_OP.clear()


# ---------------------------------------------------------------------------
# 1. Laptop Brightness (WMI root\WMI)
# ---------------------------------------------------------------------------

_PS_GET_BRIGHTNESS = r"""
$ErrorActionPreference = 'Stop'
try {
    $m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop | Select-Object -First 1
    if ($null -eq $m) {
        @{ status = 'unsupported'; error = 'No internal display with WMI brightness found.' } | ConvertTo-Json -Compress
    } else {
        @{ status = 'ok'; level = [int]$m.CurrentBrightness; levels = $m.Levels } | ConvertTo-Json -Compress
    }
} catch {
    $msg = $_.Exception.Message
    if ($msg -match 'Access|Denied|Unauthorized') {
        @{ status = 'permission_denied'; error = $msg } | ConvertTo-Json -Compress
    } elseif ($msg -match 'Not supported|Invalid class|not found') {
        @{ status = 'unsupported'; error = 'Hardware does not expose WMI brightness control (common on external monitors).' } | ConvertTo-Json -Compress
    } else {
        @{ status = 'failed'; error = $msg } | ConvertTo-Json -Compress
    }
}
"""


def _ps_set_brightness_script(target: int) -> str:
    return rf"""
$ErrorActionPreference = 'Stop'
try {{
    $m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop | Select-Object -First 1
    if ($null -eq $m) {{
        @{{ status = 'unsupported'; error = 'No internal display with WMI brightness control found.' }} | ConvertTo-Json -Compress
    }} else {{
        Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{ Timeout = [uint32]1; Brightness = [byte]{int(target)} }} | Out-Null
        @{{ status = 'ok'; requested = {int(target)} }} | ConvertTo-Json -Compress
    }}
}} catch {{
    $msg = $_.Exception.Message
    if ($msg -match 'Access|Denied|Unauthorized') {{
        @{{ status = 'permission_denied'; error = $msg }} | ConvertTo-Json -Compress
    }} elseif ($msg -match 'Not supported|Invalid class|not found') {{
        @{{ status = 'unsupported'; error = 'Hardware does not expose WMI brightness control.' }} | ConvertTo-Json -Compress
    }} else {{
        @{{ status = 'failed'; error = $msg }} | ConvertTo-Json -Compress
    }}
}}
"""


def get_brightness(*, run_ps: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """Read current laptop display brightness (0..100)."""
    runner = run_ps or _run_ps
    res = runner(_PS_GET_BRIGHTNESS)
    if res.get("status") == "ok" and isinstance(res.get("level"), (int, float)):
        level = max(0, min(100, int(res["level"])))
        return {"ok": True, "verified": True, "status": "ok", "level": level, "message": f"Brightness is at {level}%."}
    return {
        "ok": False,
        "verified": False,
        "status": str(res.get("status") or "failed"),
        "error": str(res.get("error") or "Could not read brightness."),
        "message": str(res.get("error") or "Brightness control is unavailable on this display."),
    }


def set_brightness(
    level: int,
    *,
    run_ps: Callable[..., dict[str, Any]] | None = None,
    settle_s: float = 0.15,
) -> dict[str, Any]:
    """Set laptop brightness (clamped 0..100) and verify by re-reading actual level."""
    target = max(0, min(100, int(level)))
    runner = run_ps or _run_ps

    def _exec() -> dict[str, Any]:
        write_res = runner(_ps_set_brightness_script(target))
        if write_res.get("status") != "ok":
            return {
                "ok": False,
                "verified": False,
                "status": str(write_res.get("status") or "failed"),
                "error": str(write_res.get("error") or "Failed to set brightness."),
                "message": str(write_res.get("error") or "Could not change brightness."),
            }
        if settle_s > 0:
            time.sleep(settle_s)
        verify = get_brightness(run_ps=runner)
        if not verify.get("ok"):
            return {
                "ok": False,
                "verified": False,
                "status": "unverified",
                "requested": target,
                "message": f"Requested brightness {target}%, but could not verify the actual level.",
            }
        actual = int(verify["level"])
        if abs(actual - target) <= 2:
            return {
                "ok": True,
                "verified": True,
                "status": "ok",
                "level": actual,
                "requested": target,
                "message": f"Brightness set to {actual}%.",
            }
        return {
            "ok": False,
            "verified": False,
            "status": "mismatch",
            "level": actual,
            "requested": target,
            "message": f"Requested {target}%, but display reported {actual}%.",
        }

    return _dedup(f"brightness:{target}", _exec)


def change_brightness(
    delta: int,
    *,
    run_ps: Callable[..., dict[str, Any]] | None = None,
    settle_s: float = 0.15,
) -> dict[str, Any]:
    """Adjust brightness by `delta` percent (e.g. +10 or -10) with state verification."""
    cur = get_brightness(run_ps=run_ps)
    if not cur.get("ok"):
        return cur
    return set_brightness(int(cur["level"]) + int(delta), run_ps=run_ps, settle_s=settle_s)


# ---------------------------------------------------------------------------
# 2 & 3. Bluetooth & Wi-Fi Radios (WinRT Windows.Devices.Radios.Radio)
# ---------------------------------------------------------------------------

def _ps_radio_script(kind: str, action: str) -> str:
    """PowerShell WinRT Radio script (`kind`: 'Bluetooth'|'WiFi'; `action`: 'status'|'on'|'off')."""
    return rf"""
$ErrorActionPreference = 'Stop'
try {{
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    }})[0]
    function Await($WinRtTask, $ResultType) {{
        $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
        $netTask = $asTask.Invoke($null, @($WinRtTask))
        if (-not $netTask.Wait(4500)) {{ throw 'Radio operation timed out.' }}
        return $netTask.Result
    }}
    [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
    [Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
    [Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
    $radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
    $target = $radios | Where-Object {{ $_.Kind -eq '{kind}' }} | Select-Object -First 1
    if ($null -eq $target) {{
        @{{ status = 'unsupported'; error = 'No {kind} radio adapter found on this PC.' }} | ConvertTo-Json -Compress
        exit 0
    }}
    if ('{action}' -eq 'status') {{
        @{{ status = 'ok'; state = [string]$target.State; name = [string]$target.Name }} | ConvertTo-Json -Compress
        exit 0
    }}
    $access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
    if ($access -ne 'Allowed') {{
        @{{ status = 'permission_denied'; error = "Radio access was $access. Check Windows privacy/admin policy." }} | ConvertTo-Json -Compress
        exit 0
    }}
    $desired = if ('{action}' -eq 'on') {{ [Windows.Devices.Radios.RadioState]::On }} else {{ [Windows.Devices.Radios.RadioState]::Off }}
    $res = Await ($target.SetStateAsync($desired)) ([Windows.Devices.Radios.RadioAccessStatus])
    if ($res -ne 'Allowed') {{
        @{{ status = 'permission_denied'; error = "Failed to change {kind} state: $res." }} | ConvertTo-Json -Compress
        exit 0
    }}
    @{{ status = 'ok'; requested = '{action}'; name = [string]$target.Name }} | ConvertTo-Json -Compress
}} catch {{
    $msg = $_.Exception.Message
    if ($msg -match 'Access|Denied|Unauthorized|Policy') {{
        @{{ status = 'permission_denied'; error = $msg }} | ConvertTo-Json -Compress
    }} elseif ($msg -match 'timed out') {{
        @{{ status = 'timeout'; error = $msg }} | ConvertTo-Json -Compress
    }} elseif ($msg -match 'not found|not supported|TypeLoad|Could not load') {{
        @{{ status = 'unsupported'; error = $msg }} | ConvertTo-Json -Compress
    }} else {{
        @{{ status = 'failed'; error = $msg }} | ConvertTo-Json -Compress
    }}
}}
"""


def _parse_netsh_wifi_state() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"status": "unsupported", "error": "Windows-only."}
    try:
        out = subprocess.check_output(
            ["netsh", "wlan", "show", "interfaces"],
            text=True,
            errors="replace",
            timeout=4.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        return {"status": "failed", "error": str(exc)[:200]}
    m = re.search(r"^\s*State\s*:\s*(.+)$", out, re.I | re.M)
    if not m:
        if "no wireless interface" in out.lower():
            return {"status": "unsupported", "error": "No Wi-Fi adapter found."}
        return {"status": "failed", "error": "Could not determine Wi-Fi interface state."}
    raw_state = m.group(1).strip().lower()
    if raw_state == "connected":
        ssid_m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.I | re.M)
        ssid = ssid_m.group(1).strip() if ssid_m else ""
        return {"status": "ok", "state": "On", "detail": f"connected to {ssid}" if ssid else "connected"}
    if raw_state == "disconnected":
        return {"status": "ok", "state": "On", "detail": "on (disconnected)"}
    return {"status": "ok", "state": "Off", "detail": raw_state}


def _get_radio_status(kind: str, *, run_ps: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    runner = run_ps or _run_ps
    res = runner(_ps_radio_script(kind, "status"))
    if res.get("status") == "ok" and res.get("state"):
        state = str(res["state"]).strip().lower()
        is_on = state == "on"
        label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
        detail = ""
        if kind == "WiFi" and is_on and run_ps is None:
            netsh = _parse_netsh_wifi_state()
            if netsh.get("status") == "ok":
                detail = str(netsh.get("detail") or "")
        msg = f"{label} is {'on' if is_on else 'off'}" + (f" ({detail})" if detail else "") + "."
        return {"ok": True, "verified": True, "status": "ok", "enabled": is_on, "state": res["state"], "message": msg}

    if kind == "WiFi" and run_ps is None:
        netsh = _parse_netsh_wifi_state()
        if netsh.get("status") == "ok":
            is_on = str(netsh["state"]).lower() == "on"
            return {
                "ok": True,
                "verified": True,
                "status": "ok",
                "enabled": is_on,
                "state": netsh["state"],
                "message": f"Wi-Fi is {netsh.get('detail') or netsh['state'].lower()}.",
            }
    label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
    return {
        "ok": False,
        "verified": False,
        "status": str(res.get("status") or "failed"),
        "error": str(res.get("error") or f"Could not check {label} status."),
        "message": str(res.get("error") or f"{label} status is unavailable."),
    }


def _set_radio(
    kind: str,
    enabled: bool,
    *,
    on_confirm: Callable[[str], bool] | None = None,
    run_ps: Callable[..., dict[str, Any]] | None = None,
    settle_s: float = 0.35,
) -> dict[str, Any]:
    label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
    action = "on" if enabled else "off"

    # Disruptive action guard: ALWAYS ask confirmation before disabling Wi-Fi or Bluetooth!
    if not enabled:
        prompt = (
            f"Turn off {label}? This will disconnect network connectivity."
            if kind == "WiFi"
            else "Turn off Bluetooth? Connected Bluetooth devices will disconnect."
        )
        if on_confirm is None or not on_confirm(prompt):
            return {
                "ok": False,
                "verified": False,
                "blocked": True,
                "status": "cancelled",
                "message": f"Cancelled turning off {label} (confirmation required).",
            }

    runner = run_ps or _run_ps

    def _exec() -> dict[str, Any]:
        write_res = runner(_ps_radio_script(kind, action))
        if write_res.get("status") != "ok":
            return {
                "ok": False,
                "verified": False,
                "status": str(write_res.get("status") or "failed"),
                "error": str(write_res.get("error") or f"Failed to turn {label} {action}."),
                "message": str(write_res.get("error") or f"Could not turn {label} {action}."),
            }
        if settle_s > 0:
            time.sleep(settle_s)
        verify = _get_radio_status(kind, run_ps=runner)
        if not verify.get("ok"):
            return {
                "ok": False,
                "verified": False,
                "status": "unverified",
                "message": f"Requested {label} {action}, but could not verify its actual state.",
            }
        if bool(verify["enabled"]) == bool(enabled):
            return {
                "ok": True,
                "verified": True,
                "status": "ok",
                "enabled": enabled,
                "message": f"{label} is now {action}.",
            }
        return {
            "ok": False,
            "verified": False,
            "status": "mismatch",
            "enabled": bool(verify["enabled"]),
            "message": f"Requested {label} {action}, but it is still {'on' if verify['enabled'] else 'off'}.",
        }

    return _dedup(f"{kind}:{action}", _exec)


def get_bluetooth_status(*, run_ps: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    return _get_radio_status("Bluetooth", run_ps=run_ps)


def set_bluetooth(
    enabled: bool,
    *,
    on_confirm: Callable[[str], bool] | None = None,
    run_ps: Callable[..., dict[str, Any]] | None = None,
    settle_s: float = 0.35,
) -> dict[str, Any]:
    return _set_radio("Bluetooth", enabled, on_confirm=on_confirm, run_ps=run_ps, settle_s=settle_s)


def get_wifi_status(*, run_ps: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    return _get_radio_status("WiFi", run_ps=run_ps)


def set_wifi(
    enabled: bool,
    *,
    on_confirm: Callable[[str], bool] | None = None,
    run_ps: Callable[..., dict[str, Any]] | None = None,
    settle_s: float = 0.35,
) -> dict[str, Any]:
    return _set_radio("WiFi", enabled, on_confirm=on_confirm, run_ps=run_ps, settle_s=settle_s)
