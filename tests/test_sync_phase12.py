"""Tests for Phase 12: Cross-Device Pairing, Auth, Sync, Conflicts & Task Continuity."""

from __future__ import annotations

from pathlib import Path

from thezero.sync import DeviceSyncHub


class _Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_pairing_token_hashing_permissions_expiry_and_revocation(tmp_path: Path):
    clk = _Clock()
    hub = DeviceSyncHub(tmp_path / "sync.sqlite", clock=clk)

    code = hub.create_pairing_code("user_1", ttl_s=120.0)
    win = hub.pair_device(code, name="Arshad PC", platform="windows", permissions=["read_status", "sync_memory", "remote_cancel", "remote_control"], token_ttl_s=300.0)
    assert win["ok"] and "desktop_control" in win["capabilities"]

    # One-time code cannot be reused
    assert not hub.pair_device(code, name="Replay", platform="web")["ok"]

    # Verify token & permission scope
    ok, info, _ = hub.verify_token(win["token"], required_permission="remote_control")
    assert ok and info and info["device_id"] == win["device_id"]

    # Web device never receives desktop_control capability
    code2 = hub.create_pairing_code("user_1")
    web = hub.pair_device(code2, name="Browser", platform="web", permissions=["read_status", "remote_cancel"], token_ttl_s=300.0)
    assert web["ok"] and "desktop_control" not in web["capabilities"]
    ok_web, _, err_web = hub.verify_token(web["token"], required_permission="remote_control")
    assert not ok_web and "remote_control" in err_web

    # Device list never exposes token_hash or plain token
    devs_str = str(hub.list_devices())
    assert win["token"] not in devs_str and "token_hash" not in devs_str

    # Revocation immediately blocks access
    assert hub.revoke_device(win["device_id"])
    ok_rev, _, err_rev = hub.verify_token(win["token"])
    assert not ok_rev and "revoked" in err_rev

    # Expiry blocks access
    clk.advance(400.0)
    ok_exp, _, err_exp = hub.verify_token(web["token"])
    assert not ok_exp and "expired" in err_exp


def test_versioned_sync_conflict_detection_device_scope_and_offline_pull(tmp_path: Path):
    clk = _Clock()
    hub = DeviceSyncHub(tmp_path / "sync.sqlite", clock=clk)

    # Shared memory push -> v1
    r1 = hub.push_item("memory", "pref_browser", {"value": "Chrome"}, device_id="dev_pc", base_version=0)
    assert r1.ok and r1.version == 1

    # Stale device push with base_version=0 -> conflict detected (no silent clobber!)
    conflict = hub.push_item("memory", "pref_browser", {"value": "Safari"}, device_id="dev_mob", base_version=0)
    assert not conflict.ok and conflict.conflict and conflict.version == 1
    assert conflict.current_payload == {"value": "Chrome"}

    # Updated push with base_version=1 -> v2
    r2 = hub.push_item("memory", "pref_browser", {"value": "Edge"}, device_id="dev_pc", base_version=1)
    assert r2.ok and r2.version == 2

    # Device-specific preference stays isolated from other platforms
    hub.push_item("preference", "default_editor", {"value": "VS Code"}, device_id="dev_pc", device_scope="windows")
    mob_items = hub.pull_since(0.0, device_scope="ios")
    win_items = hub.pull_since(0.0, device_scope="windows")
    assert all(i["item_id"] != "default_editor" for i in mob_items)
    assert any(i["item_id"] == "default_editor" for i in win_items)

    # Offline reconnect delta pull fetches only updates after `since_ts`
    mark = clk.t
    clk.advance(5.0)
    hub.push_item("conversation", "turn_99", {"text": "done"}, device_id="dev_pc")
    delta = hub.pull_since(mark, scope="conversation")
    assert len(delta) == 1 and delta[0]["item_id"] == "turn_99"


def test_cross_device_task_continuity_and_notification_dedup(tmp_path: Path):
    hub = DeviceSyncHub(tmp_path / "sync.sqlite")

    # Desktop claims non-idempotent task
    c1 = hub.claim_task("task_report", "Prepare React report", "dev_pc", idempotent=False)
    assert c1["ok"]
    # Mobile attempting to run same non-idempotent task simultaneously -> blocked!
    c2 = hub.claim_task("task_report", "Prepare React report", "dev_mob", idempotent=False)
    assert not c2["ok"] and c2["conflict"] and c2["owner_device_id"] == "dev_pc"

    # Progress & remote cancel
    assert hub.update_task_progress("task_report", status="running", progress=0.6)
    assert hub.cancel_shared_task("task_report", actor_device_id="dev_mob")
    assert hub.list_tasks()[0]["status"] == "cancelled"

    # Notification deduplication across devices
    assert hub.record_notification("notif:task_report:done", "Report complete", priority="important") is True
    assert hub.record_notification("notif:task_report:done", "Report complete", priority="important") is False
    snap = hub.status_snapshot()
    assert len(snap["recent_audit"]) >= 3
