"""Storage outages retain accepted records, bound rich state, and expose every skipped observation."""

import errno
import threading
import time
from types import SimpleNamespace

import pytest

from quartermaster.modes import engine
from tests.test_dense_recording_memory import drive_at, saved_rows
from tests.test_engine import ADAPTERS, summary_of
from tests.test_large_recording_preservation import batch


def fail_summary_open(monkeypatch, number):
    original, attempts = engine.os.open, []

    def opened(path, flags, *args, **kwargs):
        if str(path).endswith((".summary.csv.part", ".summary.csv.part.visits-v1")) and flags & engine.os.O_APPEND:
            attempts.append(str(path))
            raise OSError(number, "synthetic storage outage")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(engine.os, "open", opened)
    return attempts


@pytest.mark.parametrize("mode", ("extremes", "track"))
@pytest.mark.parametrize("number,reason", ((errno.ENOSPC, "full"), (errno.EROFS, "readonly")))
def test_sustained_storage_failure_pauses_intake_and_retries_with_counted_omissions(
        tmp_path, monkeypatch, mode, number, reason):
    drive = drive_at(tmp_path, monkeypatch, mode, cap=16)
    drive._wifi_sink(batch(0, 64), ADAPTERS[0])
    config, scanned = dict(drive.cfg), []
    drive.watch = SimpleNamespace(offer_wifi=lambda rows: scanned.append(len(rows)), status=lambda: {})
    try:
        with monkeypatch.context() as outage:
            attempts = fail_summary_open(outage, number)
            drive._wifi_sink(batch(64, 400), ADAPTERS[0])
            pressure = drive.storage_pressure_status()
            assert pressure["paused"] and pressure["reason"] == reason and pressure["pauses"] == 1
            assert 16 < len(drive.tracker.devices) <= 16 + engine.MEMORY_BATCH
            assert pressure["skipped_wifi"] > 0
            assert drive.tracker.counts["WIFI"] + pressure["skipped_wifi"] == 464
            # Every scan still reaches alert evaluation, and no retry storm occurs inside this large batch.
            assert scanned == [400] and len(attempts) == 1
            drive._trim_tracked()
            drive._wifi_sink(batch(464, 32), ADAPTERS[0])
            assert len(attempts) == 1 and scanned == [400, 32]
            assert drive.storage_pressure_status()["skipped_wifi"] == pressure["skipped_wifi"] + 32
        # Releasing the fault alone cannot bypass the retry cooldown.
        drive._trim_tracked()
        assert drive.storage_pressure_status()["paused"]
        with monkeypatch.context() as elapsed:
            elapsed.setattr(engine.time, "monotonic", lambda: drive._storage_retry_at + .1)
            drive._trim_tracked()
        pressure = drive.storage_pressure_status()
        assert not pressure["paused"] and pressure["reason"] == "" and pressure["resumes"] == 1
        assert len(drive.tracker.devices) <= 16
        # A later observation resumes normally; earlier omissions stay visible even after saving.
        drive._wifi_sink(batch(496, 4), ADAPTERS[0])
        assert drive.cfg == config and drive.gps.snapshot()["valid"]
        assert drive.write_fault == reason
    finally:
        drive.watch = None
        drive.stop()
    expected = 500 - drive.storage_pressure_status()["skipped_wifi"]
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == expected
    assert drive.status()["storage_pressure"] == drive.performance_status()["storage_pressure"]
    assert drive.storage_pressure_status()["skipped"] > 0


@pytest.mark.parametrize("mode", ("extremes", "track"))
@pytest.mark.parametrize("local", ("summary", "rows"))
def test_no_gps_recording_is_bounded_and_keeps_unlocated_rows_separate(tmp_path, monkeypatch, mode, local):
    drive = drive_at(tmp_path, monkeypatch, mode, cap=16, local=local)
    try:
        with monkeypatch.context() as outage:
            fail_summary_open(outage, errno.ENOSPC)
            drive._wifi_sink(batch(0, 400), ADAPTERS[0])
        pressure = drive.storage_pressure_status()
        accepted = drive.tracker.counts["WIFI"]
        assert pressure["paused"] and pressure["skipped_wifi"] + accepted == 400
        assert not drive.log_paths and len(drive.tracker.devices) <= 16 + engine.MEMORY_BATCH
        drive._storage_retry_at = 0
        drive._trim_tracked()
        assert not drive.storage_pressure_status()["paused"]
    finally:
        drive.stop()
    assert len(summary_of(drive._local_log)) == accepted
    assert drive.local_rows == (accepted if local == "rows" else 0)
    assert not saved_rows(drive)


def test_ble_and_classic_omissions_are_counted_after_alert_admission(tmp_path, monkeypatch):
    drive = drive_at(tmp_path, monkeypatch, cap=8)
    with monkeypatch.context() as outage:
        fail_summary_open(outage, errno.ENOSPC)
        drive._wifi_sink(batch(0, 16), ADAPTERS[0])
    assert drive.storage_pressure_status()["paused"]
    alerts = []
    drive.watch = SimpleNamespace(offer_ble_batch=lambda rows: alerts.extend(rows), status=lambda: {})
    retained = len(drive.tracker.devices)
    try:
        samples = [{"address": row["bssid"], "rssi": -60, "name": "test", "address_type": 0,
                    "classic": bool(i % 2)} for i, row in enumerate(batch(50, 40))]
        drive._ble_sink(samples, {})
        pressure = drive.storage_pressure_status()
        assert pressure["skipped_ble"] == pressure["skipped_bt"] == 20
        assert len(alerts) == 40 and len(drive.tracker.devices) == retained
        # The returned status cannot be used to change admission or counters.
        pressure["paused"] = False
        assert drive.storage_pressure_status()["paused"]
    finally:
        drive.watch = None
        drive.stop()
    assert len(saved_rows(drive)) == retained


def test_retry_finishes_retirement_after_failure_below_trigger_but_above_target(tmp_path, monkeypatch):
    drive = drive_at(tmp_path, monkeypatch, cap=64)
    with drive._saving:
        drive._wifi_sink(batch(0, 96), ADAPTERS[0])
    original, attempts = drive._set_aside, []

    def fail_third(rows):
        attempts.append(1)
        if len(attempts) == 3:
            drive._write_failed(OSError(errno.ENOSPC, "synthetic late-group failure"), "summary")
            return False
        return original(rows)

    try:
        monkeypatch.setattr(drive, "_set_aside", fail_third)
        drive._trim_tracked()
        assert len(drive.tracker.devices) == 64 and drive.storage_pressure_status()["paused"]
        monkeypatch.setattr(drive, "_set_aside", original)
        drive._storage_retry_at = 0
        drive._trim_tracked()
        assert len(drive.tracker.devices) == 52 and not drive.storage_pressure_status()["paused"]
    finally:
        drive.stop()
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == 96


@pytest.mark.parametrize("failure", ("rollback", "ownership"))
def test_permanent_summary_fault_stays_paused_and_preserves_existing_rows(tmp_path, monkeypatch, failure):
    drive = drive_at(tmp_path, monkeypatch, cap=8)
    try:
        with drive._saving:
            drive._wifi_sink(batch(0, 16), ADAPTERS[0])
        problem = OSError(errno.EROFS, "synthetic retained evidence")
        if failure == "rollback":
            drive._aside_error = problem
        else:
            drive._summary_rows.error = problem
        drive._trim_tracked()
        assert drive.storage_pressure_status()["reason"] == "restart"
        drive._wifi_sink(batch(16, 400), ADAPTERS[0])
        drive._storage_retry_at = 0
        drive._trim_tracked()
        assert drive.storage_pressure_status()["paused"]
        assert drive.storage_pressure_status()["skipped_wifi"] == 400
        assert len(drive.tracker.devices) == 16
    finally:
        drive.stop()
    assert len(saved_rows(drive)) == 16
    assert not engine._summary_path(drive.log_path).exists()


def test_discard_clears_pressure_and_cannot_remove_an_earlier_saved_drive(tmp_path, monkeypatch):
    earlier = drive_at(tmp_path, monkeypatch, cap=8)
    earlier._wifi_sink(batch(0, 4), ADAPTERS[0])
    earlier.stop()
    original = earlier.log_path.read_bytes()
    drive = drive_at(tmp_path, monkeypatch, cap=8)
    with monkeypatch.context() as outage:
        fail_summary_open(outage, errno.ENOSPC)
        drive._wifi_sink(batch(10, 80), ADAPTERS[0])
    assert drive.storage_pressure_status()["paused"]
    drive.stop(save=False)
    assert not drive.storage_pressure_status()["paused"] and drive.storage_pressure_status()["skipped"] == 0
    assert earlier.log_path.read_bytes() == original


def test_finite_slow_summary_keeps_status_readable_and_stop_waits_for_accepted_records(tmp_path, monkeypatch):
    drive = drive_at(tmp_path, monkeypatch, cap=8)
    with drive._saving:
        drive._wifi_sink(batch(0, 16), ADAPTERS[0])
    original = engine.os.open
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()

    def slow(path, flags, *args, **kwargs):
        if str(path).endswith(".part.visits-v1") and flags & engine.os.O_APPEND:
            entered.set()
            assert release.wait(5), "test failed to release the synthetic writer"
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(engine.os, "open", slow)
    worker = threading.Thread(target=drive._trim_tracked)
    stopper = threading.Thread(target=lambda: (drive.stop(), stopped.set()))
    try:
        worker.start()
        assert entered.wait(3)
        before = time.monotonic()
        assert drive.status()["storage_pressure"]["paused"] is False
        assert time.monotonic() - before < .5
        stopper.start()
        assert not stopped.wait(.05)
    finally:
        release.set()
        worker.join(5)
        if stopper.ident is not None:
            stopper.join(5)
        drive.stop()
    assert not worker.is_alive() and not stopper.is_alive() and stopped.is_set()
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == 16
