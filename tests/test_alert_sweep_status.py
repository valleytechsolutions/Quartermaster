"""Compound-check overload is distinct from network and alert-log loss."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import diagnostics, performance
from quartermaster.modes.engine import Wardrive as Drive
from quartermaster.ui import gfx
from quartermaster.ui.screens.performance import Diagnostics, drive_rows
from quartermaster.ui.screens.wardrive import Summary, Wardrive
from tests.test_ui import make_app, press


COUNTS = dict(sweep_pending_observations=30, sweep_dropped=2, sweep_observations_dropped=1000,
              sweep_unknown_dropped=0)


@pytest.mark.parametrize("invalid", [True, -1, 1.5, "12", None, [], 2 ** 63])
def test_export_keeps_only_bounded_numeric_facts(invalid):
    raw = dict(COUNTS, ssid="private-name", log="private-path", sweep_pending_observations=invalid)
    drive = SimpleNamespace(state="running", performance=performance.DrivePerformance(),
                            watch=SimpleNamespace(status=lambda: raw))
    report = diagnostics.collect({}, [], drive)
    expected = {key: value for key, value in COUNTS.items() if key != "sweep_pending_observations"}
    assert report["alert_detection"] == report["drive"]["alert_detection"] == expected
    assert "private" not in json.dumps(report)


def test_watch_history_is_counted_once_even_when_current_alerts_are_disabled():
    first = SimpleNamespace(status=lambda: dict(COUNTS, name="private"))
    second = SimpleNamespace(status=lambda: {"sweep_dropped": 1})
    drive = SimpleNamespace(_watches=[first, first, second], watch=second)
    expected = dict(COUNTS, sweep_dropped=3)
    assert Drive.alert_detection_status(drive) == expected
    drive.watch = None
    assert Drive.alert_detection_status(drive) == expected


def test_saved_performance_keeps_counts_and_removes_extra_fields(tmp_path):
    path = tmp_path / "performance.json"
    raw = dict(performance.DrivePerformance().snapshot(), alert_detection=dict(COUNTS, ssid="private"))
    performance.write(path, raw)
    # This is the saved report reader's actual sanitizer, not an alternate schema.
    result = performance._report(json.loads(path.read_text()))
    assert result["alert_detection"] == COUNTS
    assert "private" not in json.dumps(result)


def test_overflow_warning_is_visible_live_and_saved_without_claiming_recording_loss(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    try:
        status = app.drive.status()
        status["alert_detection"] = COUNTS
        expected = ("Some grouped Wi-Fi alert checks skipped", gfx.AMBER)
        assert Wardrive.warning(app, status) == Summary(status).sentence(app) == expected
        status["adapters"] = [{"interface": "wlan2", "error": "Scan failed"}]
        assert Wardrive.warning(app, status) == ("wlan2: Scan failed", gfx.AMBER)
        status["alert_storage"] = {"storage_dropped": 1}
        assert Summary(status).sentence(app) == ("Alert log incomplete. See Diagnostics.", gfx.AMBER)
    finally:
        app.stop_wardrive()


def test_no_new_warning_for_ordinary_pending_work(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    try:
        status = app.drive.status()
        before = Wardrive.warning(app, status), Summary(status).sentence(app)
        status["alert_detection"] = dict(COUNTS, sweep_dropped=0, sweep_observations_dropped=0)
        assert (Wardrive.warning(app, status), Summary(status).sentence(app)) == before
    finally:
        app.stop_wardrive()


def test_diagnostics_and_performance_show_counts_without_duplicate_sections(tmp_path):
    app = make_app(tmp_path)
    state = dict(COUNTS, sweep_unknown_dropped=1)
    app.drive = SimpleNamespace(state="saved", performance=performance.DrivePerformance(),
                                watch=SimpleNamespace(status=lambda: state))
    for rows in (Diagnostics().rows(app), drive_rows({"alert_detection": state})):
        assert sum(row[1] == "Grouped Wi-Fi alert checks" for row in rows) == 1
        assert ("", "Checks skipped: 2") in rows
        assert ("", "Known observations skipped: 1000") in rows
        assert ("", "Checks with uncounted input: 1") in rows


def test_recording_continues_when_only_compound_queue_is_full(tmp_path, monkeypatch):
    from quartermaster.alerts import drive_watch
    from tests.test_alert_sweep_budget import ordinary
    from tests.test_dense_recording_memory import ADAPTERS, drive_at, saved_rows
    from tests.test_drive_watch import watch
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 4)
    drive = drive_at(tmp_path / "recording", monkeypatch, cap=256)
    if drive.watch is not None:
        drive.watch.stop()
    drive.watch = watch(tmp_path / "detector")
    drive._watches.append(drive.watch)
    heard = ordinary(100)
    try:
        drive._wifi_sink(heard, ADAPTERS[0])
        assert drive.tracker.counts["WIFI"] == 100
        assert drive.alert_detection_status()["sweep_dropped"] == 1
        assert drive.alert_storage_status()["storage_dropped"] == 0
        assert drive.storage_pressure_status()["skipped"] == 0
    finally:
        drive.stop()
    assert len(saved_rows(drive)) == 100
    assert not drive.failed and not drive.write_fault
    assert performance.read(drive.log_path)["alert_detection"]["sweep_observations_dropped"] == 100
