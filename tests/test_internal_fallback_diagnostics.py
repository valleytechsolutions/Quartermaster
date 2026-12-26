"""Saved coverage evidence distinguishes application fallback from autonomous radio work."""

import pytest

from quartermaster.system import performance


def test_internal_fallback_counts_survive_saved_report_validation(tmp_path):
    status = {"policy": "shared", "state": "active", "phase": "shared",
              "internal_scan_paused_count": 1, "internal_scan_fallback_count": 0,
              "internal_background_uncontrolled": True, "interface": "private-interface",
              "ssid": "private-network"}
    log = tmp_path / "test.wigle.csv"
    snapshot = performance.channel_priority_snapshot(status)
    performance.write(performance.path_for(log), {"schema": 1, "channel_priority": snapshot})
    clean = performance.read(log)["channel_priority"]
    assert clean["internal_scan_paused_count"] == 1
    assert clean["internal_scan_fallback_count"] == 0
    assert clean["internal_background_uncontrolled"] is True
    assert "interface" not in clean and "ssid" not in clean


@pytest.mark.parametrize("value", [-1, 33, True, 1.5, "private text", None])
def test_internal_fallback_diagnostics_omit_invalid_counts(value):
    clean = performance.channel_priority_snapshot({"policy": "shared", "state": "active",
        "internal_scan_paused_count": value, "internal_scan_fallback_count": value,
        "internal_background_uncontrolled": "private text"})
    assert "internal_scan_paused_count" not in clean
    assert "internal_scan_fallback_count" not in clean
    assert "internal_background_uncontrolled" not in clean


def test_internal_fallback_diagnostics_do_not_apply_to_independent_policy():
    clean = performance.channel_priority_snapshot({"policy": "coordinated", "state": "active",
        "internal_scan_paused_count": 1, "internal_scan_fallback_count": 0,
        "internal_background_uncontrolled": True})
    assert "internal_scan_paused_count" not in clean
    assert "internal_scan_fallback_count" not in clean
    assert "internal_background_uncontrolled" not in clean
