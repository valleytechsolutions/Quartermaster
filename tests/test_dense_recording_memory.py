"""Dense recent arrivals retain bounded rich state without sacrificing saved observations."""

import builtins
import csv
import errno

import pytest

from quartermaster.modes import engine
from tests.fakes import QuietFleet
from tests.test_core import FIX, NOW
from tests.test_engine import ADAPTERS, FakeGPS, summary_of
from tests.test_large_recording_preservation import batch


def drive_at(tmp_path, monkeypatch, mode="extremes", *, local="off", cap=64):
    monkeypatch.setattr(engine.Wardrive, "_housekeeping", lambda self: None)
    monkeypatch.setattr(engine, "MAX_TRACKED", cap)
    monkeypatch.setattr(engine, "MAX_TRACKED_EXTREMES", cap)
    monkeypatch.setattr(engine, "MEMORY_BATCH", 16)
    # Most tests keep one open part to inspect retained ownership across visits.
    monkeypatch.setattr(engine, "ROTATE_BYTES", 100_000_000)
    fix = dict(FIX, accuracy=3.0) if local == "off" else {"valid": False}
    drive = engine.Wardrive({"ble": False, "adsb": False, "power_guard": False,
                            "log_rows": mode, "log_without_fix": local}, FakeGPS(fix),
                           root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet, clock=lambda: NOW)
    drive.start()
    return drive


def saved_rows(drive):
    found = []
    for path in drive.log_paths:
        with path.open(encoding="utf-8", newline="") as out:
            next(out)
            found.extend(csv.DictReader(out))
    return found


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_dense_recent_sightings_preserve_exact_pending_endpoints_and_reappearances(tmp_path, monkeypatch, mode):
    drive = drive_at(tmp_path, monkeypatch, mode)
    heard = batch(0, 320)
    # Under-four-dB changes deliberately leave pending endpoints. An immediate
    # duplicate from a second radio must not create another live visit.
    observations = [dict(row, rssi=rssi) for row in heard for rssi in (-70, -67, -73, -70)]
    try:
        drive._wifi_sink(observations, ADAPTERS[0])
        assert len(drive.tracker.devices) <= 64
        assert drive.tracker.counts["WIFI"] == 320
        assert drive.tracker.sightings == 1280
        assert drive._aside is not None
        # These identities were evicted in the same part. Their intermediate
        # signal must not replace that part's stronger/weaker endpoints.
        drive._wifi_sink([dict(row, rssi=-70) for row in heard[:20]], ADAPTERS[1])
        assert drive.tracker.counts["WIFI"] == 340  # Existing live revisit semantics.
        assert len(drive.tracker.devices) <= 64
    finally:
        drive.stop()
    rows = saved_rows(drive)
    assert len(rows) == (640 if mode == "extremes" else 980)
    for address in {row["MAC"] for row in rows}:
        signals = {int(row["RSSI"]) for row in rows if row["MAC"] == address}
        assert {-67, -73} <= signals
        if mode == "extremes":
            assert signals == {-67, -73}
    summary = summary_of(drive.log_path)
    assert len(summary) == 340
    assert sum(int(row["Sightings"]) for row in summary) == 1300
    assert sum(int(row["LogRows"]) for row in summary) == len(rows)
    assert not drive.failed and not drive.write_fault


@pytest.mark.parametrize("mode", ("extremes", "track"))
@pytest.mark.parametrize("local", ("summary", "rows"))
def test_pressure_preserves_no_gps_local_recording_and_later_fix(tmp_path, monkeypatch, mode, local):
    drive = drive_at(tmp_path, monkeypatch, mode, local=local)
    heard = batch(0, 320)
    try:
        drive._wifi_sink(heard, ADAPTERS[0])
        assert len(drive.tracker.devices) <= 64
        assert not drive.log_paths  # Never invent coordinates for local rows.
        assert drive.local_rows == (320 if local == "rows" else 0)
        drive.gps.fix = dict(FIX, accuracy=3.0)
        drive._wifi_sink(heard[:20], ADAPTERS[0])
    finally:
        drive.stop()
    summary = summary_of(drive._local_log)
    assert len(summary) == 340
    assert sum(int(row["Sightings"]) for row in summary) == 340
    assert sum(int(row["LogRows"]) for row in summary) == len(saved_rows(drive)) == 20
    assert not drive.failed and not drive.write_fault
    if local == "rows":
        local_rows = []
        for path in drive.local_paths:
            with path.open(encoding="utf-8", newline="") as out:
                local_rows.extend(csv.DictReader(out))
        assert len(local_rows) == 320
        assert all(not row.get("Latitude") and not row.get("Longitude") for row in local_rows)


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_pressure_retains_failed_endpoint_until_its_actual_writer_accepts_it(tmp_path, monkeypatch, mode):
    drive = drive_at(tmp_path, monkeypatch, mode, cap=8)
    with drive._saving:
        drive._wifi_sink([dict(row, rssi=rssi) for row in batch(0, 12)
                          for rssi in (-70, -67, -73)], ADAPTERS[0])
    real_log, attempts = drive._log, []

    def fail_second(*args):
        attempts.append(args)
        return False if len(attempts) == 2 else real_log(*args)

    try:
        monkeypatch.setattr(drive, "_log", fail_second)
        drive._trim_tracked()
        assert len(drive.tracker.devices) == 12 and drive._aside is None
        pending = drive.tracker.pending_extremes(drive.tracker.oldest(12))
        assert len(pending) == 23  # Only the first endpoint really reached disk.
        monkeypatch.setattr(drive, "_log", real_log)
        drive._trim_tracked()
        assert len(drive.tracker.devices) <= 8
    finally:
        monkeypatch.setattr(drive, "_log", real_log)
        drive.stop()
    assert len(saved_rows(drive)) == (24 if mode == "extremes" else 36)
    summary = summary_of(drive.log_path)
    assert len(summary) == 12 and sum(int(row["LogRows"]) for row in summary) == drive.rows


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_partial_summary_append_rolls_back_and_keeps_records_without_duplicates(tmp_path, monkeypatch, mode):
    drive = drive_at(tmp_path, monkeypatch, mode, cap=8)
    monkeypatch.setattr(engine, "STORAGE_RETRY_SECONDS", 0)
    drive._wifi_sink(batch(0, 10), ADAPTERS[0])
    prefix = drive._aside.read_bytes()
    with drive._saving:
        drive._wifi_sink(batch(10, 8), ADAPTERS[0])
    retained = len(drive.tracker.devices)
    real_row, calls = engine._summary_row, []

    def fail_after_complete_line(*args):
        calls.append(1)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "synthetic full summary device")
        return real_row(*args)

    try:
        monkeypatch.setattr(engine, "_summary_row", fail_after_complete_line)
        drive._trim_tracked()
        assert len(drive.tracker.devices) == retained
        assert drive._aside.read_bytes() == prefix
        assert drive.write_fault == "full" and drive._aside_error is None
        # Storage can recover without clearing the warning about earlier risk.
        # The successfully retried batch must retire once, with no duplicates.
        monkeypatch.setattr(engine, "_summary_row", real_row)
        drive._trim_tracked()
        assert len(drive.tracker.devices) <= 8 and drive.write_fault == "full"
        assert drive.storage_pressure_status()["resumes"] == 1
    finally:
        monkeypatch.setattr(engine, "_summary_row", real_row)
        drive.stop()
    summary = summary_of(drive.log_path)
    assert len(summary) == 18 and len({row["MAC"] for row in summary}) == 18
    assert sum(int(row["Sightings"]) for row in summary) == 18
    assert len(saved_rows(drive)) == 18


def test_failed_summary_rollback_keeps_evidence_and_refuses_a_complete_summary(tmp_path, monkeypatch):
    drive = drive_at(tmp_path, monkeypatch, cap=8)
    with drive._saving:
        drive._wifi_sink(batch(0, 12), ADAPTERS[0])
    real_row, calls = engine._summary_row, []

    def fail_after_complete_line(*args):
        calls.append(1)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "synthetic full summary device")
        return real_row(*args)

    def refuse_rollback(path, mode="r", *args, **kwargs):
        if mode == "r+b" and path == drive._aside:
            raise OSError(errno.EROFS, "synthetic rollback refused")
        return builtins.open(path, mode, *args, **kwargs)

    try:
        monkeypatch.setattr(engine, "_summary_row", fail_after_complete_line)
        monkeypatch.setattr(engine, "open", refuse_rollback, raising=False)
        drive._trim_tracked()
        assert len(drive.tracker.devices) == 12 and drive._aside_error is not None
        assert drive._aside.read_bytes()  # Preserve the partial batch as evidence.
    finally:
        monkeypatch.setattr(engine, "_summary_row", real_row)
        drive.stop()
    assert len(saved_rows(drive)) == 12
    assert not engine._summary_path(drive.log_path).exists()
    assert drive._aside.exists() and drive.write_fault and drive.failed


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_checkpoint_contention_defers_pressure_then_drains_after_release(tmp_path, monkeypatch, mode):
    drive = drive_at(tmp_path, monkeypatch, mode)
    try:
        with drive._saving:
            drive._wifi_sink(batch(0, 200), ADAPTERS[0])
            assert len(drive.tracker.devices) == 200 and drive._aside is None
        drive._trim_tracked()
        assert len(drive.tracker.devices) <= 64
    finally:
        drive.stop()
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == 200


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_wifi_and_bluetooth_enforce_pressure_inside_a_large_batch(tmp_path, monkeypatch, mode):
    drive = drive_at(tmp_path, monkeypatch, mode)
    observe, peaks = drive.tracker.observe, []

    def measured(*args, **kwargs):
        found = observe(*args, **kwargs)
        peaks.append(len(drive.tracker.devices))
        return found

    monkeypatch.setattr(drive.tracker, "observe", measured)
    try:
        drive._wifi_sink(batch(0, 320), ADAPTERS[0])
        drive._ble_sink([{"address": row["bssid"], "name": "Synthetic Bluetooth", "rssi": -60,
                          "address_type": 0} for row in batch(0, 320)], {})
        assert max(peaks) <= 64 + engine.MEMORY_BATCH
        assert len(drive.tracker.devices) <= 64
        assert drive.tracker.counts["WIFI"] == drive.tracker.counts["BLE"] == 320
    finally:
        drive.stop()
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == 640


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_pressure_rotation_keeps_per_visit_summary_ownership(tmp_path, monkeypatch, mode):
    drive = drive_at(tmp_path, monkeypatch, mode, cap=32)
    monkeypatch.setattr(engine, "ROTATE_BYTES", 4000)
    try:
        for start in range(0, 240, 8):
            heard = batch(start, 8)
            drive._wifi_sink([dict(row, rssi=rssi) for row in heard for rssi in (-70, -67, -73)], ADAPTERS[0])
        drive._wifi_sink([dict(row, rssi=-50) for row in batch(0, 20)], ADAPTERS[1])
        assert len(drive.tracker.devices) <= 32
    finally:
        drive.stop()
    rows, summary = saved_rows(drive), summary_of(drive.log_path)
    assert len(drive.log_paths) > 1 and len(summary) == 260
    assert len({row["MAC"] for row in rows}) == 240
    assert sum(int(row["Sightings"]) for row in summary) == 740
    assert sum(int(row["LogRows"]) for row in summary) == len(rows) == drive.rows
    assert not drive.failed and not drive.write_fault
