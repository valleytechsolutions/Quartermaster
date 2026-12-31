"""Recovery status stays bounded, private, and distinct from verified sharing."""
import pytest

from quartermaster.system.performance import channel_priority_snapshot, usb_stall_snapshot
from quartermaster.ui import channel_priority as ui


def state(phase="verifying"):
    return {"policy": "shared", "state": "active", "phase": "shared", "generation": 4,
            "participant_count": 2, "fixed_participant_count": 0, "independent_participant_count": 1,
            "uncovered_channels": 0,
            "usb_stall_recovery": [{"state": phase, "interface": "wlan2", "identity": "private",
                "attempts": 1, "max_attempts": 2, "failure_streak": 4, "remaining_seconds": 0,
                "last_failure": "aborted", "message": "private raw exception"}]}


def test_saved_recovery_drops_identity_and_raw_text_and_roundtrips():
    clean = channel_priority_snapshot(state())
    row = clean["usb_stall_recovery"][0]
    assert row == {"state": "verifying", "attempts": 1, "max_attempts": 2,
                   "failure_streak": 4, "remaining_seconds": 0, "last_failure": "aborted"}
    assert channel_priority_snapshot(clean) == clean
    assert "private" not in str(clean) and "wlan2" not in str(clean)


@pytest.mark.parametrize("phase", ["scan", "scan-trigger", "scan-completion", "scan-results", "private", []])
def test_saved_scan_stage_is_whitelisted(phase):
    source = state()
    source["usb_stall_recovery"][0]["last_failure_phase"] = phase
    clean = channel_priority_snapshot(source)
    row = clean["usb_stall_recovery"][0]
    if isinstance(phase, str) and phase.startswith("scan"):
        assert row["last_failure_phase"] == phase
    else:
        assert "last_failure_phase" not in row
    assert channel_priority_snapshot(clean) == clean


@pytest.mark.parametrize("rows", [None, "raw text", {}, [{"state": []}], [{"state": "private"}], [{}] * 129])
def test_malformed_recovery_rows_are_omitted(rows):
    assert usb_stall_snapshot({"usb_stall_recovery": rows}) == []


def test_malformed_numbers_and_failure_text_are_omitted():
    source = state()
    source["usb_stall_recovery"][0].update(attempts=True, max_attempts=999, failure_streak=-1,
                                         remaining_seconds=float("nan"), last_failure="private")
    assert usb_stall_snapshot(source) == [{"state": "verifying"}]


@pytest.mark.parametrize("phase,label", [("queued", "USB scan recovery queued"),
    ("recovering", "Recovering USB scan"), ("verifying", "Checking USB scan recovery")])
def test_in_progress_reset_never_displays_settled_sharing(phase, label):
    assert ui.phase_words(state(phase)) == label
    assert ui.hardware_detail(state(phase)) == label


def test_verified_recovery_returns_normal_sharing_and_stopped_is_not_recovering():
    assert ui.phase_words(state("verified")) == "Some radios scan independently"
    source = state()
    source.update(state="stopped", phase="restoring")
    assert ui.phase_words(source) == "Stopped" and ui.usb_recovery_words(source) == ""


@pytest.mark.parametrize("phase", ["exhausted", "failed", "unsupported"])
def test_recovery_limits_remain_visible_in_details(phase):
    assert "USB scan recovery" in ui.hardware_detail(state(phase))
