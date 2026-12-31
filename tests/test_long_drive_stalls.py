"""A long drive must not save up work that later holds one scan, or every thread, for a long time."""

import gc

import pytest

from quartermaster.modes import engine
from tests.test_dense_recording_memory import drive_at, saved_rows
from tests.test_engine import ADAPTERS, summary_of
from tests.test_large_recording_preservation import batch


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_no_single_sweep_pays_for_a_large_retirement(tmp_path, monkeypatch, mode):
    drive = drive_at(tmp_path, monkeypatch, mode, cap=200)
    retired, real = [], engine.Wardrive._set_aside

    def set_aside(self, devices):
        retired[-1] += len(devices)
        return real(self, devices)

    monkeypatch.setattr(engine.Wardrive, "_set_aside", set_aside)
    try:
        for start in range(0, 1000, 10):
            retired.append(0)
            drive._wifi_sink(batch(start, 10), ADAPTERS[0])
            assert len(drive.tracker.devices) <= 200
        # One memory batch and the sweep's own arrivals, never a fifth of the limit.
        assert max(retired) <= engine.MEMORY_BATCH + 10
        assert sum(retired) >= 800
    finally:
        drive.stop()
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == 1000
    assert not drive.failed and not drive.write_fault


def test_upkeep_sets_settled_records_aside_from_full_collections(tmp_path, monkeypatch):
    drive = drive_at(tmp_path, monkeypatch, cap=400)
    try:
        drive._wifi_sink(batch(0, 300), ADAPTERS[0])
        assert any(item is drive.tracker for item in gc.get_objects())
        drive._tidy()
        assert gc.get_freeze_count() > 0
        assert not any(item is drive.tracker for item in gc.get_objects())
        # A record set aside is still freed as soon as it retires.
        import weakref
        oldest = weakref.ref(drive.tracker.oldest(1)[0])
        drive._wifi_sink(batch(300, 300), ADAPTERS[0])
        assert oldest() is None
    finally:
        drive.stop()
        gc.unfreeze()
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == 600


def test_a_new_drive_releases_what_the_last_one_set_aside(tmp_path, monkeypatch):
    released = []
    monkeypatch.setattr(engine.gc, "unfreeze", lambda: released.append(1))
    drive = drive_at(tmp_path, monkeypatch)
    drive.stop()
    assert released == [1]
