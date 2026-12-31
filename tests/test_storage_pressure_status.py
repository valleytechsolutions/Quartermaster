"""Recording gaps survive save and support export without hiding live faults."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import diagnostics, performance
from quartermaster.ui import gfx
from quartermaster.ui.screens.performance import Diagnostics, drive_rows
from quartermaster.ui.screens.wardrive import Summary, Wardrive
from tests.test_ui import make_app, press, screen_text


def pressure(**changes):
    return dict(dict(paused=True, reason="full", skipped_wifi=7, skipped_ble=2, skipped_bt=1,
                     skipped=10, pauses=1, resumes=0), **changes)


def test_pressure_is_allowlisted_in_saved_report_and_diagnostics(tmp_path):
    raw = pressure(path="private path", error="private error", name="private network")
    report = dict(performance.DrivePerformance().snapshot(), storage_pressure=raw)
    path = tmp_path / "drive.wigle.csv"
    performance.write(performance.path_for(path), report)
    assert performance.read(path)["storage_pressure"] == pressure()
    drive = SimpleNamespace(state="saved", performance=performance.DrivePerformance(),
                            performance_status=lambda: report)
    exported = diagnostics.collect({}, [], drive)
    assert exported["drive"]["storage_pressure"] == pressure()
    assert "private" not in json.dumps(exported)
    assert report["storage_pressure"] is raw  # Export never mutates engine state.


@pytest.mark.parametrize("field,value", [("paused", 1), ("reason", []), ("reason", "secret"),
    ("skipped", 9), ("skipped_wifi", True), ("skipped_ble", -1), ("skipped_bt", 2 ** 63),
    ("pauses", None), ("resumes", 2)])
def test_malformed_pressure_is_not_displayed_or_exported(field, value):
    raw = pressure(**{field: value})
    assert performance.storage_pressure_snapshot(raw) is None
    report = dict(performance.DrivePerformance().snapshot(), storage_pressure=raw)
    assert "storage_pressure" not in performance._report(report)
    assert not any(row[0] == "Not recorded" for row in drive_rows(report))


@pytest.mark.parametrize("reason,message", [
    ("full", "Recording paused: storage full."),
    ("readonly", "Recording paused: storage is read-only."),
    ("failed", "Recording paused: storage error."),
    ("restart", "Recording paused. Stop + save, then restart.")])
def test_recording_pause_is_visible_despite_latched_write_error(tmp_path, reason, message):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    try:
        state = dict(app.drive.status(), storage_pressure=pressure(reason=reason), error="Write failed")
        assert Wardrive.warning(app, state) == (message, gfx.RED)
    finally:
        app.stop_wardrive()


def test_resumed_gap_remains_visible_in_summary_and_diagnostics(tmp_path, drawn):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    state = dict(app.drive.status(), storage_pressure=pressure(paused=False, reason="", resumes=1))
    app.stop_wardrive()
    expected = ("Recording gap: 10 observations not saved.", gfx.AMBER)
    assert Wardrive.warning(app, state) == expected
    summary = Summary(state)
    assert summary.title == "WARDRIVE ENDED"
    assert ("Not recorded", "10") in summary.rows()
    assert summary.sentence(app) == expected
    app.push(summary)
    assert "Not recorded" in screen_text(app, drawn)
    state["failed"] = "Storage was unavailable"
    state.update(aircraft=2, mesh=3)
    app.push(Summary(state))
    text = screen_text(app, drawn)
    assert "Not recorded" in text and "Storage was unavailable" in text
    app.drive = SimpleNamespace(state="saved", performance=performance.DrivePerformance(),
        performance_status=lambda: {"storage_pressure": state["storage_pressure"]})
    rows = Diagnostics().rows(app)
    assert ("Not recorded", "10") in rows and ("Status", "Resumed") in rows
    assert ("Wi-Fi observations", "7") in rows and ("Bluetooth observations", "3") in rows


def test_healthy_recording_has_no_storage_warning_or_extra_summary_row(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    state = app.drive.status()
    app.stop_wardrive()
    assert Wardrive.warning(app, state) is None
    assert not any(row[0] == "Not recorded" for row in Summary(state).rows())
