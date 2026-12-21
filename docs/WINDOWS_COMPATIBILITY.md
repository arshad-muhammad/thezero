# Windows Hardware & Chrome Tab Compatibility Matrix

This document records the exact Windows APIs used, permission requirements,
confirmation rules, and **verified live status** for hardware-dependent and
Chrome-specific commands in **TheZero**.

## Verification Status (Windows 11 Build 26300, Python 3.12.6, 2026-12-21)

| Command Group | Underlying API | Admin Required? | Confirmation? | Live Probe Result on This Host |
| :--- | :--- | :---: | :---: | :--- |
| **Brightness — get** | WMI `root\WMI` (`WmiMonitorBrightness`) | No (may be blocked inside restricted sandboxes) | No | **Live verified (`50%`)** on host; reports `permission_denied` cleanly inside sandbox |
| **Brightness — set / inc / dec** | WMI `WmiMonitorBrightnessMethods.WmiSetBrightness` + readback verify | No on standard laptops | No | Readback verification & error paths unit-tested; not mutated on host without user request |
| **Bluetooth — status** | WinRT `Windows.Devices.Radios.Radio` (`RadioKind::Bluetooth`) | No | No | **Live verified (`On`)** |
| **Bluetooth — enable / disable** | WinRT `Radio.SetStateAsync` + readback verify | No (unless blocked by Group Policy) | **Yes** before turning **off** | Confirmation, policy denial, mismatch, and dedup unit-tested; not toggled off on host |
| **Wi-Fi — status** | WinRT `Windows.Devices.Radios.Radio` (`RadioKind::WiFi`) + `netsh wlan` fallback | No | No | **Live verified (`On`)** |
| **Wi-Fi — enable / disable** | WinRT `Radio.SetStateAsync` + readback verify | No (unless blocked by Group Policy) | **Yes** before turning **off** | Confirmation, mismatch, permission denied, and dedup unit-tested; not disconnected on host |
| **Chrome Tabs — identify / list / URL / switch** | Windows UI Automation (`windows_uia._UIA`) + optional local CDP (`127.0.0.1:9222/json/list`) | No | No | **Live probe ran cleanly** (`No browser window is open.` in headless shell); fixed `_UIA` COM calls |
| **Chrome Tabs — pin / unpin / mute / unmute** | UIA right-click context menu (`Pin` / `Unpin` / `Mute site` / `Unmute site`) + readback verify | No | No | Unit-tested for verified transitions, already-state, missing menu item (`Esc` cleanup), and dedup; requires an open desktop Chrome window for final visual toggle test |

## Configuration Differences

- **Laptop internal displays (Windows 10/11):** WMI brightness works directly without admin rights.
- **Desktop / external monitors (HDMI/DisplayPort):** WMI `WmiMonitorBrightness` returns `unsupported` cleanly. External monitors require DDC/CI vendor utilities, which are not bundled.
- **Desktop PCs without Wi-Fi or Bluetooth adapters:** WinRT `GetRadiosAsync()` reports `unsupported` (`No Bluetooth/WiFi radio adapter found on this PC.`).
- **Enterprise / Managed PCs:** If Group Policy or Privacy Settings block radio access (`DisabledByPolicy` / `DeniedBySystem`), TheZero reports `permission_denied` clearly instead of pretending it succeeded.
- **Restricted sandboxes / non-elevated services:** If `root\WMI` CIM access is blocked, brightness reports `permission_denied` cleanly.
- **Chrome DevTools Protocol (optional):** Launching Chrome with `--remote-debugging-port=9222` enables fast loopback tab identification with full URLs via `127.0.0.1:9222/json/list`. Without CDP, UI Automation handles tab discovery, switching, pinning, and muting directly.
- **Localized Chrome UI:** Pin/mute context-menu matching currently targets English labels (`Pin`, `Unpin`, `Mute site`, `Mute tab`, `Unmute site`, `Unmute tab`). Non-English Chrome installations cleanly press `Esc` and report `menu_item_not_found`.

## Safety & Verification Guarantees

- **No silent fake successes:** Every mutating command re-reads the actual WMI, WinRT Radio, or UIA tab state before returning `ok=True, verified=True`.
- **Confirmation before disruption:** Disabling Wi-Fi or Bluetooth always requires explicit `on_confirm` approval.
- **Duplicate prevention:** Rapid repeated calls within `0.8 s` (hardware) / `0.6 s` (tab context menu) are deduplicated.
- **Zero paid AI API calls:** All commands execute 100% locally.
