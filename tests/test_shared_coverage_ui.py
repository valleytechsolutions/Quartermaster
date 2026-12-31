"""Independent activity explains residuals without claiming exact coverage."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import performance
from quartermaster.ui import screens
from quartermaster.ui.channel_priority import (
    coverage_rows, hardware_detail, phase_words, shared_operational, shared_ready,
)
from quartermaster.ui.gfx import AMBER, GOLD
from quartermaster.ui.screens.performance import priority_rows
from tests.fakes import Hardware
from tests.test_radio_assignments import USB
from tests.test_shared_channels_ui import shared
from tests.test_ui import make_app


def independent(**changes):
    values = dict(participant_count=1, uncovered_channels=11, uncovered_independent_channels=11,
                  uncovered_unserved_channels=0, uncovered_independent_bands=("2.4",),
                  uncovered_unserved_bands=(), internal_scan_fresh_count=1,
                  internal_scan_independent_count=1, independent_participant_count=1)
    values.update(changes)
    return shared(**values)


def test_fresh_activity_does_not_claim_controlled_assignments():
    status = independent()
    before = json.dumps(status)
    assert not shared_ready(status)
    assert shared_operational(status)
    assert phase_words(status) == "Some radios scan independently"
    assert hardware_detail(status) == "Independent scanning: 2.4 GHz"
    assert coverage_rows(status) == [("Independent scanning", "2.4 GHz"), ("Unassigned channels", "0")]
    assert "Channels shared" not in str(priority_rows(status))
    assert ("Independent scanning", "2.4 GHz") in priority_rows(status)
    assert ("Unassigned channels", "0") in priority_rows(status)
    assert "11" not in str(coverage_rows(status))
    assert json.dumps(status) == before


def test_missing_six_ghz_remains_visible_with_fresh_internal():
    status = independent(uncovered_channels=70, uncovered_unserved_channels=59,
                         uncovered_unserved_bands=("6",))
    assert not shared_ready(status) and not shared_operational(status)
    assert phase_words(status) == "Some channels unavailable"
    assert hardware_detail(status) == "Unassigned channels: 59 (6 GHz)"
    assert coverage_rows(status) == [("Independent scanning", "2.4 GHz"),
                                     ("Unassigned channels", "59 (6 GHz)")]
    assert ("Unassigned channels", "59 (6 GHz)") in priority_rows(status)


def test_independent_band_can_still_have_unserved_channels():
    status = independent(uncovered_independent_channels=2, uncovered_unserved_channels=9,
                         uncovered_unserved_bands=("2.4",))
    assert performance.shared_coverage_snapshot(status)
    assert not shared_operational(status)
    assert hardware_detail(status) == "Unassigned channels: 9 (2.4 GHz)"
    assert coverage_rows(status) == [("Independent scanning", "2.4 GHz"),
                                     ("Unassigned channels", "9 (2.4 GHz)")]


def test_stale_internal_receipt_restores_warning():
    status = independent()
    assert shared_operational(status)
    status.update(internal_scan_fresh_count=0, uncovered_independent_channels=0,
                  uncovered_independent_bands=(), uncovered_unserved_channels=11,
                  uncovered_unserved_bands=("2.4",))
    assert not shared_operational(status)
    assert phase_words(status) == "Some channels unavailable"
    assert hardware_detail(status) == "Unassigned channels: 11 (2.4 GHz)"
    assert coverage_rows(status) == [("Unassigned channels", "11 (2.4 GHz)")]


@pytest.mark.parametrize("mode", ["auto", "popular", "coordinated"])
def test_visit_modes_use_same_read_only_status(mode):
    status = independent(visit_mode=mode)
    assert hardware_detail(status) == "Independent scanning: 2.4 GHz"
    assert shared_operational(status) and not shared_ready(status)


@pytest.mark.parametrize("changes", [
    {"uncovered_independent_channels": -1}, {"uncovered_independent_channels": True},
    {"uncovered_independent_channels": "11"}, {"uncovered_independent_channels": 512},
    {"uncovered_unserved_channels": True}, {"uncovered_unserved_channels": 513},
    {"uncovered_unserved_channels": 1}, {"uncovered_channels": True},
    {"internal_scan_fresh_count": True}, {"internal_scan_fresh_count": -1},
    {"internal_scan_fresh_count": 0}, {"internal_scan_fresh_count": 33},
    {"internal_scan_fresh_count": 2}, {"internal_scan_fresh_count": "1"},
    {"internal_scan_independent_count": 0}, {"internal_scan_independent_count": True},
    {"independent_participant_count": 0}, {"independent_count_known": False},
    {"uncovered_independent_bands": ()}, {"uncovered_independent_bands": "2.4"},
    {"uncovered_independent_bands": ("2.4", "2.4")},
    {"uncovered_independent_bands": ("5", "2.4")},
    {"uncovered_independent_bands": ("private-radio",)},
    {"uncovered_independent_bands": (2.4,)},
    {"uncovered_independent_bands": (["2.4"],)},
    {"uncovered_unserved_bands": ("6",)},
    {"uncovered_unserved_bands": None},
])
def test_malformed_classification_cannot_hide_warning(changes):
    status = independent(**changes)
    assert not performance.shared_coverage_snapshot(status)
    assert not shared_operational(status)
    assert "Independent scanning:" not in hardware_detail(status)
    clean = performance.channel_priority_snapshot(status)
    assert "uncovered_independent_channels" not in clean
    assert "uncovered_unserved_channels" not in clean
    assert "internal_scan_fresh_count" not in clean
    assert "private-radio" not in json.dumps(clean)
    if status["uncovered_channels"] == 11 and changes.get("independent_count_known") is not False:
        assert phase_words(status) == "Some channels unavailable"
        assert hardware_detail(status) == "Unassigned channels: 11"


@pytest.mark.parametrize("field", ["uncovered_independent_channels", "uncovered_unserved_channels",
                                 "uncovered_independent_bands", "uncovered_unserved_bands",
                                 "internal_scan_fresh_count"])
def test_partial_classification_falls_back_to_original(field):
    status = independent()
    del status[field]
    assert not performance.shared_coverage_snapshot(status)
    assert hardware_detail(status) == "Unassigned channels: 11"
    assert ("Unassigned channels", "11") in priority_rows(status)


def test_diagnostics_retain_raw_count_and_json_roundtrip():
    status = independent(frequencies=[2412], interface="private-radio")
    clean = performance.channel_priority_snapshot(status)
    assert clean["uncovered_channels"] == 11
    assert clean["uncovered_independent_channels"] == 11
    assert clean["uncovered_unserved_channels"] == 0
    assert "2412" not in json.dumps(clean) and "private-radio" not in json.dumps(clean)
    roundtrip = json.loads(json.dumps(clean))
    assert performance.shared_coverage_snapshot(roundtrip) == performance.shared_coverage_snapshot(clean)
    assert priority_rows(roundtrip) == priority_rows(status)


@pytest.mark.parametrize("phase", ["preparing", "expanding", "settling", "recovering", "restoring"])
def test_old_independent_evidence_never_hides_handoff(phase):
    status = independent(state="pending", phase=phase)
    assert not shared_operational(status)
    assert phase_words(status) != "Some radios scan independently"
    assert "Independent scanning" not in str(coverage_rows(status))


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_hardware_updates_without_reset_or_radio_command(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="auto")
    status = independent()
    if kind == "wardrive":
        app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": []},
                                    _channel_priority_status=lambda: status)
    else:
        app.recon.state = "running"
        monkeypatch.setattr(app.recon, "_channel_priority_status", lambda: status)
    before = dict(app.cfg)
    try:
        card = next(c for c in screens.Hardware().cards(app) if c["title"] == "Channel priority")
        assert card["right"] == ""
        assert card["detail"] == "Independent scanning: 2.4 GHz"
        assert card["detail_color"] == GOLD
        status.update(uncovered_channels=70, uncovered_unserved_channels=59, uncovered_unserved_bands=("6",))
        card = next(c for c in screens.Hardware().cards(app) if c["title"] == "Channel priority")
        assert card["detail"] == "Unassigned channels: 59 (6 GHz)"
        assert card["detail_color"] == AMBER
        assert app.cfg == before
    finally:
        app.drive = None
        app.recon.state = "idle"
        app.shutdown()
