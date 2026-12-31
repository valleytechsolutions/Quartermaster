"""Storage omissions stay visible without exposing alert payloads in support reports."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import diagnostics, performance
from quartermaster.modes.engine import Wardrive as Drive
from quartermaster.ui import gfx
from quartermaster.ui.screens.wardrive import Summary, Wardrive
from quartermaster.ui.screens.performance import Diagnostics
from tests.test_ui import make_app, press


def test_alert_storage_report_exports_only_bounded_numeric_counters():
    raw = {key: index for index, key in enumerate(diagnostics.ALERT_STORAGE_COUNTS)}
    raw.update(storage_error="private-error", log="private-path", name="private-name")
    drive = SimpleNamespace(state="running", performance=performance.DrivePerformance(),
                            watch=SimpleNamespace(status=lambda: raw))
    result = diagnostics.collect({}, [], drive)
    assert result["alert_storage"] == {key.removeprefix("storage_"): raw[key]
                                       for key in diagnostics.ALERT_STORAGE_COUNTS}
    assert "private" not in json.dumps(result)
    for value in (-1, True, 1.5, "12", None, [], 2 ** 63):
        raw["storage_pending"] = value
        assert "pending" not in diagnostics.collect({}, [], drive)["alert_storage"]


@pytest.mark.parametrize("raw", [None, [], {}, {"alerts": 3}])
def test_older_or_missing_alert_status_does_not_invent_storage_counts(raw):
    drive = SimpleNamespace(state="saved", performance=performance.DrivePerformance(),
                            watch=SimpleNamespace(status=lambda: raw))
    assert "alert_storage" not in diagnostics.collect({}, [], drive)
    drive.watch = None
    assert "alert_storage" not in diagnostics.collect({}, [], drive)


@pytest.mark.parametrize("counter", ["storage_errors", "storage_dropped"])
def test_alert_storage_fault_is_visible_live_and_after_save(tmp_path, counter):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    status = app.drive.status()
    status["alert_storage"] = {counter: 1}
    expected = ("Alert log incomplete. See Diagnostics.", gfx.AMBER)
    assert Wardrive.warning(app, status) == expected
    assert Summary(status).sentence(app) == expected
    status["adapters"] = [{"interface": "wlan2", "error": "Scan failed"}]
    assert Wardrive.warning(app, status) == ("wlan2: Scan failed", gfx.AMBER)
    status["error"] = "Recording storage failed"
    assert Wardrive.warning(app, status) == ("Recording storage failed", gfx.RED)
    app.stop_wardrive()


def test_diagnostics_shows_storage_backlog_and_omissions(tmp_path):
    app = make_app(tmp_path)
    app.drive = SimpleNamespace(state="saved", performance=performance.DrivePerformance(),
                                watch=SimpleNamespace(status=lambda: dict(storage_pending=4, storage_errors=2,
                                                                          storage_dropped=1)))
    rows = Diagnostics().rows(app)
    assert ("Waiting", "4") in rows
    assert ("Write errors", "2") in rows
    assert ("Records refused", "1") in rows


def test_summary_refreshes_pending_storage_through_final_sync(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    state = app.drive.status()
    app.stop_wardrive()
    current = dict(storage_pending=0, storage_finishing=True, storage_errors=0)
    state["alert_storage"] = dict(current)
    app.drive._watches = []
    app.drive.watch = SimpleNamespace(status=lambda: dict(current))
    summary = Summary(state)
    assert summary.sentence(app) == ("Alert log is still saving.", gfx.AMBER)
    current.update(storage_finishing=False, storage_errors=1)
    assert summary.sentence(app) == ("Alert log incomplete. See Diagnostics.", gfx.AMBER)
    assert summary.s["alert_storage"] == current


def test_drive_storage_aggregates_sessions_once_and_keeps_only_storage_facts():
    first_state = dict(storage_pending=3, storage_bytes=120, storage_accepted=8, storage_written=4,
                       storage_failed=1, storage_errors=1, storage_dropped=0, storage_discarded=0,
                       storage_finishing=True, storage_error="private reason", name="private name")
    second_state = dict(storage_pending=1, storage_bytes=30, storage_accepted=3, storage_written=2,
                        storage_failed=0, storage_errors=0, storage_dropped=0, storage_discarded=0,
                        storage_finishing=False, alerts=9)
    calls = []

    def status(label, values):
        calls.append(label)
        return values

    first = SimpleNamespace(status=lambda: status("first", first_state))
    second = SimpleNamespace(status=lambda: status("second", second_state))
    drive = SimpleNamespace(_watches=[first, first, second], watch=second)
    result = Drive.alert_storage_status(drive)
    expected = {key: first_state[key] + second_state[key] for key in diagnostics.ALERT_STORAGE_COUNTS}
    expected["storage_finishing"] = True
    assert result == expected and calls == ["first", "second"]
    assert result["storage_accepted"] == sum(result[key] for key in
                                             ("storage_pending", "storage_written", "storage_failed",
                                              "storage_discarded"))
    assert "private" not in json.dumps(result) and "alerts" not in result
    drive.watch = None
    assert Drive.alert_storage_status(drive) == expected
    first_state.update(storage_pending=0, storage_bytes=0, storage_written=7, storage_finishing=False)
    result = Drive.alert_storage_status(drive)
    assert result["storage_pending"] == 1 and not result["storage_finishing"]


def test_current_storage_session_is_included_when_not_yet_in_history():
    current = SimpleNamespace(status=lambda: {"storage_errors": 2, "storage_finishing": True})
    drive = SimpleNamespace(_watches=[], watch=current)
    assert Drive.alert_storage_status(drive) == {"storage_errors": 2, "storage_finishing": True}


@pytest.mark.parametrize("invalid", [None, [], {}, {"alerts": 1}, {"storage_pending": True},
                                     {"storage_pending": -1}, {"storage_pending": 2 ** 63}])
def test_unknown_or_invalid_session_storage_is_not_invented(invalid):
    watch = SimpleNamespace(status=lambda: invalid)
    assert Drive.alert_storage_status(SimpleNamespace(_watches=[watch], watch=watch)) == {}


def test_turning_alerts_off_and_on_keeps_prior_storage_errors_visible(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    drive, first = app.drive, app.drive.watch
    try:
        first._storage_failed("Synthetic prior write failure")
        drive.set_alerts({"drive_alerts": False})
        assert drive.watch is None
        status = drive.status()
        assert status["watch"] is None
        assert status["alert_storage"]["storage_errors"] == 1
        expected = ("Alert log incomplete. See Diagnostics.", gfx.AMBER)
        assert Wardrive.warning(app, status) == Summary(status).sentence(app) == expected
        assert diagnostics.collect(app.cfg, [], drive)["alert_storage"]["errors"] == 1
        drive.set_alerts({"drive_alerts": True})
        second = drive.watch
        assert second is not first
        second._storage_failed("Synthetic current refusal", dropped=True)
        status = drive.status()
        assert status["watch"]["storage_errors"] == 1
        assert status["alert_storage"]["storage_errors"] == 2
        assert status["alert_storage"]["storage_dropped"] == 1
        assert Wardrive.warning(app, status) == Summary(status).sentence(app) == expected
        report = diagnostics.collect(app.cfg, [], drive)["alert_storage"]
        assert report["errors"] == 2 and report["dropped"] == 1
    finally:
        app.stop_wardrive()


def test_disabled_alert_session_pending_storage_stays_visible_until_it_finishes(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC")
    app.stop_wardrive()
    current = dict(storage_pending=3, storage_errors=0, storage_finishing=False)
    app.drive._watches = [SimpleNamespace(status=lambda: dict(current))]
    app.drive.watch = None
    state = app.drive.status()
    assert state["watch"] is None
    summary = Summary(state)
    assert summary.sentence(app) == ("Alert log is still saving.", gfx.AMBER)
    assert diagnostics.collect(app.cfg, [], app.drive)["alert_storage"]["pending"] == 3
    current.update(storage_pending=0, storage_finishing=True)
    assert summary.sentence(app) == ("Alert log is still saving.", gfx.AMBER)
    current.update(storage_finishing=False, storage_errors=1)
    assert summary.sentence(app) == ("Alert log incomplete. See Diagnostics.", gfx.AMBER)
    assert summary.s["alert_storage"] == current and app.drive.watch is None
