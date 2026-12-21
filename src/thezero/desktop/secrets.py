"""Local config and DPAPI-encrypted API key storage for TheZero Desktop."""

from __future__ import annotations

import base64
import ctypes
import json
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

from ..config import DEFAULT_KEY_ENVS


import os


def _state_dir() -> Path:
    custom = os.environ.get("THEZERO_DATA_DIR", "").strip()
    d = Path(custom).expanduser() if custom else (Path.home() / ".thezero")
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return _state_dir() / "desktop.json"


def secrets_path() -> Path:
    return _state_dir() / "secrets.dpapi"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_protect(raw: bytes) -> bytes:
    if sys.platform != "win32":
        return raw
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = (ctypes.c_ubyte * len(raw))(*raw)
    in_blob = _DATA_BLOB(len(raw), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), "TheZeroKey", None, None, None, 0, ctypes.byref(out_blob)):
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(enc: bytes) -> bytes:
    if sys.platform != "win32":
        return enc
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = (ctypes.c_ubyte * len(enc))(*enc)
    in_blob = _DATA_BLOB(len(enc), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        kernel32.LocalFree(out_blob.pbData)


DEFAULT_SETTINGS: dict[str, Any] = {
    "provider": "gemini:gemini-3.1-flash-lite",
    "decider": "local",
    "stt": "gemini:gemini-3.1-flash-lite",
    "live_provider": "gemini-live:gemini-4-live",
    "companion_mode": "standard",  # "standard" (turn-based Brain) | "live" (Skydive-style LiveAgent)
    "windows_client": "auto",  # "auto" | "python" | "rust"
    "mode": "live",
    "confirmations": False,
    "visible_cursor": True,
    "cursor_speed": "natural",
    "account_email": "",
    "voice_mode": "continuous",
    "wake_word": True,
    "hotkey": "ctrl+space",
    "speak_replies": False,
    "allow_cloud_stt": True,
    "active_timeout_s": 60,
}


def load_settings() -> dict[str, Any]:
    data = dict(DEFAULT_SETTINGS)
    p = config_path()
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for k in DEFAULT_SETTINGS:
                    if k in loaded:
                        data[k] = loaded[k]
        except Exception:
            pass
    return data


def save_settings(updates: dict[str, Any]) -> dict[str, Any]:
    current = load_settings()
    for k in DEFAULT_SETTINGS:
        if k in updates:
            current[k] = updates[k]
    config_path().write_text(json.dumps(current, indent=2), encoding="utf-8")
    return current


def load_keys() -> dict[str, str]:
    p = secrets_path()
    if not p.is_file():
        return {}
    try:
        raw_b64 = p.read_text(encoding="utf-8").strip()
        if not raw_b64:
            return {}
        dec = _dpapi_unprotect(base64.b64decode(raw_b64))
        parsed = json.loads(dec.decode("utf-8"))
        return {str(k): str(v) for k, v in parsed.items() if v} if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def save_key(vendor: str, api_key: str) -> None:
    keys = load_keys()
    clean_vendor = vendor.strip().lower()
    if api_key.strip():
        keys[clean_vendor] = api_key.strip()
    else:
        keys.pop(clean_vendor, None)
    payload = json.dumps(keys).encode("utf-8")
    enc = _dpapi_protect(payload)
    secrets_path().write_text(base64.b64encode(enc).decode("ascii"), encoding="utf-8")


def apply_keys_to_env(environ: dict[str, str] | None = None, *, overwrite: bool = False) -> list[str]:
    """Populate DEFAULT_KEY_ENVS in `environ` from DPAPI-stored keys."""
    target = os.environ if environ is None else environ
    stored = load_keys()
    applied: list[str] = []
    for vendor, val in stored.items():
        envs = DEFAULT_KEY_ENVS.get(vendor)
        if not envs or not val:
            continue
        env_name = envs[0]
        if overwrite or not target.get(env_name):
            target[env_name] = val
            applied.append(vendor)
    return applied
