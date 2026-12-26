"""Saved coverage evidence identifies internal scans as independent radio work."""

import pytest

from quartermaster.system import performance


@pytest.mark.parametrize("phase", ["shared", "independent"])
def test_internal_independent_count_survives_saved_report_validation(tmp_path, phase):
    status = {"policy": "shared", "state": "active", "phase": phase,
              "internal_scan_independent_count": 1,
              "internal_background_uncontrolled": True, "interface": "private-interface",
              "ssid": "private-network"}
    log = tmp_path / "test.wigle.csv"
    snapshot = performance.channel_priority_snapshot(status)
    performance.write(performance.path_for(log), {"schema": 1, "channel_priority": snapshot})
    clean = performance.read(log)["channel_priority"]
    assert clean["internal_scan_independent_count"] == 1
    assert clean["phase"] == phase
    assert "internal_scan_paused_count" not in clean and "internal_scan_fallback_count" not in clean
    assert clean["internal_background_uncontrolled"] is True
    assert "interface" not in clean and "ssid" not in clean


@pytest.mark.parametrize("value", [-1, 33, True, 1.5, "private text", None])
def test_internal_independent_diagnostics_omit_invalid_counts(value):
    clean = performance.channel_priority_snapshot({"policy": "shared", "state": "active",
        "internal_scan_independent_count": value,
        "internal_background_uncontrolled": "private text"})
    assert "internal_scan_independent_count" not in clean
    assert "internal_background_uncontrolled" not in clean


def test_internal_shared_diagnostics_do_not_apply_to_legacy_coordinated_policy():
    clean = performance.channel_priority_snapshot({"policy": "coordinated", "state": "active",
        "internal_scan_independent_count": 1,
        "internal_background_uncontrolled": True})
    assert "internal_scan_independent_count" not in clean
    assert "internal_background_uncontrolled" not in clean


def test_internal_radio_display_preserves_older_saved_counts_and_prefers_new_evidence():
    from quartermaster.ui.screens.performance import priority_rows

    report = {"policy": "shared", "state": "active", "fixed_participant_count": 2}
    assert ("Internal radios", "2") in priority_rows(report)
    report["internal_scan_independent_count"] = 0
    assert ("Internal radios", "0") in priority_rows(report)
