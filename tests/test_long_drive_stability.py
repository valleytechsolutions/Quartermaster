import builtins
import gc
import weakref

import pytest

from quartermaster.logbook.tracker import Tracker, WIFI
from quartermaster.modes import engine


NOW = 1800000000
FIX = {"valid": True, "latitude": 35.0, "longitude": -110.0, "accuracy": 5.0}


def test_forgotten_devices_release_full_records_before_journal_rotation():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    references = []
    for index in range(30000):
        device, _, _ = tracker.observe(WIFI, "%012X" % index, -60, NOW + index, FIX)
        references.append(weakref.ref(device))
    del device
    tracker.take_extremes()
    gone = tracker.forget(engine.MAX_TRACKED_EXTREMES, NOW + 30000)
    assert len(gone) == 10000
    # The caller still needs these complete records to write their summary.
    assert all(reference() is not None for reference in references)
    assert sum(tracker.log_rows(device) for device in gone) == 10000
    del gone
    gc.collect()
    assert sum(reference() is not None for reference in references) == 20000
    assert tracker.summary()["wifi"] == 30000 and tracker.kept == 30000
    assert tracker.reset_part() == 30000
    assert tracker.kept == 0 and all(device.part is None for device in tracker.found())


def test_forgotten_device_reappears_with_original_part_extremes_and_counts():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    tracker.observe(WIFI, "02:00:00:00:00:01", -60, NOW, FIX)
    tracker.observe(WIFI, "02:00:00:00:00:01", -80, NOW + 1, FIX)
    tracker.take_extremes()
    gone = tracker.forget(0, NOW + 2)
    earlier = weakref.ref(gone[0])
    del gone
    gc.collect()
    assert earlier() is None and tracker.kept == 2
    device, new, reason = tracker.observe(WIFI, "02:00:00:00:00:01", -70, NOW + 3, FIX)
    assert new and reason == "new" and tracker.kept == 2
    assert [point[0] for point in device.part.chosen()] == [-60, -80]
    assert tracker.log_rows(device) == 2
    # Externally held records still have their open-part count cleared on rotation.
    assert tracker.forget(0, NOW + 4) == [device]
    assert tracker.reset_part() == 2 and device.part is None
    assert tracker.kept == 0


def test_eviction_indexes_survive_reappearance_and_rotation_without_scanning_the_part():
    from quartermaster.logbook.tracker import _PartSlots

    class Unwalked(_PartSlots):
        walking = False

        def __iter__(self):
            if not self.walking:
                raise AssertionError("evicting records must not walk the whole journal's device list")
            return super().__iter__()

    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    tracker._parted = Unwalked()
    held = []
    for cycle in range(10):
        for index in range(3):
            device, _, _ = tracker.observe(WIFI, "02:00:00:00:00:%02X" % index, -60, NOW + cycle, FIX)
            held.append(device)
        tracker.take_extremes()
        assert len(tracker.forget(0, NOW + cycle + 1)) == 3
        assert tracker.kept == 3
    tracker._parted.walking = True
    assert tracker.reset_part() == 3
    assert all(device.part is None and device.part_index is None for device in held)
    # The first index is reused by a new journal, never by an older live record.
    device, _, _ = tracker.observe(WIFI, "02:00:00:00:00:00", -55, NOW + 20, FIX)
    assert device.part_index == 0
    assert tracker.forget(0, NOW + 21) == [device]
    assert tracker.reset_part() == 1 and device.part is None and device.part_index is None


class ReadBound:
    def __init__(self, stream, reads):
        self.stream, self.reads = stream, reads

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return self.stream.__exit__(*args)

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def read(self, size=-1):
        assert 0 <= size <= 64 * 1024, "repair must not allocate the full summary"
        self.reads.append(size)
        return self.stream.read(size)


@pytest.mark.parametrize("tail", [b"", b"torn", b"x" * (2 * 64 * 1024 + 3)])
def test_summary_repair_reads_only_the_tail_and_preserves_every_complete_row(tmp_path, monkeypatch, tail):
    path = tmp_path / "summary.part"
    complete = b"synthetic,complete,row\n" * 30000
    path.write_bytes(complete + tail)
    reads = []
    monkeypatch.setattr(engine, "open", lambda *args, **kwargs: ReadBound(builtins.open(*args, **kwargs), reads),
                        raising=False)
    engine._mend(path)
    assert path.read_bytes() == complete
    if not tail:
        assert reads == [1]
    else:
        assert sum(reads) <= len(tail) + 64 * 1024 + 1


@pytest.mark.parametrize("content", [b"", b"torn", b"x" * (2 * 64 * 1024 + 3)])
def test_summary_repair_handles_empty_or_no_complete_rows(tmp_path, monkeypatch, content):
    path = tmp_path / "summary.part"
    path.write_bytes(content)
    reads = []
    monkeypatch.setattr(engine, "open", lambda *args, **kwargs: ReadBound(builtins.open(*args, **kwargs), reads),
                        raising=False)
    engine._mend(path)
    assert path.read_bytes() == b""
    engine._mend(tmp_path / "missing.part")


def test_idle_part_finisher_releases_consumed_address_counts(tmp_path, monkeypatch):
    from tests.fakes import networks
    from tests.test_engine import ADAPTERS, closest_and_furthest, rows_of, summary_of, wait_for

    class Counts(dict):
        pass

    monkeypatch.setattr(engine.Wardrive, "_housekeeping", lambda self: None)
    drive, clock = closest_and_furthest(tmp_path)
    original, references = drive._compacted, []

    def compacted(journal):
        kept, error = original(journal)
        kept = Counts(kept)
        references.append(weakref.ref(kept))
        return kept, error

    monkeypatch.setattr(drive, "_compacted", compacted)
    try:
        for cycle in range(2):
            drive._wifi_sink(networks((cycle + 1) * 40)[cycle * 40:], ADAPTERS[0])
            with drive._lock:
                writer, drive.writer = drive.writer, None
                writer.close()
                drive._rotate(writer)
            wait_for(lambda: not drive._parts.unfinished_tasks)
            gc.collect()
            assert len(references) == cycle + 1 and all(ref() is None for ref in references)
            assert drive._finisher.is_alive(), "The counts must be released while the worker waits"
            clock[0] += 60
    finally:
        drive.stop()
    rows = sum(len(rows_of(path)) for path in drive.log_paths)
    assert rows == drive.rows == 80
    assert sum(int(row["LogRows"]) for row in summary_of(drive.log_path)) == rows
