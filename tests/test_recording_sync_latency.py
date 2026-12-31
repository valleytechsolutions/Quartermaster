"""Journal hot-path allocation stays bounded without changing durable row ownership."""

import csv
import io
import threading
import tracemalloc
import weakref
from types import SimpleNamespace

import pytest

from quartermaster.logbook import wigle
from quartermaster.modes import engine
from tests.fakes import networks
from tests.test_engine import ADAPTERS, quiet_drive, rows_of, summary_of


def test_repeated_journal_rows_do_not_allocate_a_large_serialization_workspace(tmp_path):
    writer = wigle.WigleWriter(tmp_path / "recording.csv", sync_every=3600)
    row = ["02:00:00:00:00:01", 'quoted, "network"', "[WPA2][ESS]", "2026-12-26 10:00:00",
           36, 5180, -60, "25.1000000", "-77.1000000", 5, 3, "", "", "WIFI"]
    writer.write_row(row)
    writer.sync(force=True)
    # Measure work after the writer is ready, not its one-time initialization.
    # Small rows must not repeatedly allocate an entire 32K-character CSV workspace.
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for _ in range(250):
            writer.write_row(row)
        _, peak = tracemalloc.get_traced_memory()
        assert peak - before < 64 * 1024
    finally:
        tracemalloc.stop()
        writer.close()
    assert len(rows_of(writer.path)) == 251


def test_reused_journal_serialization_keeps_exact_bytes_and_offsets(tmp_path):
    path = tmp_path / "recording.csv"
    writer = wigle.WigleWriter(path, sync_every=3600)
    rows = [
        ["02:00:00:00:00:01", 'wide, "name" ' + "測試" * 100, "[WPA2][ESS]", 1, 36, 5180, -50,
         "25.1234567", "-77.7654321", 5.5, 3.1, "", "", "WIFI"],
        ["02:00:00:00:00:02", "", "[ESS]", 2, 1, 2412, -80, 25, -77, "", 7, "", "", "WIFI"],
        ["02:00:00:00:00:03", "é🙂\n\"another\"", "Misc [LE]", 3, 0, "", -70, 25, -77,
         0, 5, "", 76, "BLE"],
    ]
    expected = io.StringIO(newline="")
    csv.writer(expected, lineterminator="\n", quoting=csv.QUOTE_MINIMAL).writerows(rows)
    first = writer.size
    offsets = []
    for row in rows:
        offsets.append(writer.size)
        writer.write_row(row)
    writer.sync(force=True)
    assert path.read_bytes()[first:] == expected.getvalue().encode("utf-8")
    assert writer.size == path.stat().st_size
    assert writer._safe == (writer.size, len(rows))
    writer.close()
    with path.open("rb") as source:
        for offset, row in zip(offsets, rows):
            source.seek(offset)
            assert source.read(17).decode() == row[0]


def test_oversized_and_malformed_rows_leave_no_data_or_workspace_for_next_row(tmp_path):
    writer = wigle.WigleWriter(tmp_path / "recording.csv", sync_every=3600)
    header = writer.size
    large = ["02:00:00:00:00:01", 'x,"é"' * 30000, "WIFI"]
    normal = ["02:00:00:00:00:02", "normal", "WIFI"]

    class Invalid:
        def __str__(self):
            raise ValueError("invalid field")

    tracemalloc.start()
    try:
        writer.write_row(large)
        large_size = writer.size
        with pytest.raises(ValueError, match="invalid field"):
            writer.write_row([large[1], Invalid()])
        assert writer.size == large_size and writer.rows == 1
        writer.write_row(normal)
        writer.sync(force=True)
        # The valid large row may be saved, but its multi-megabyte workspace
        # must not stay attached to a writer for the remainder of the drive.
        assert tracemalloc.get_traced_memory()[0] < 256 * 1024
    finally:
        tracemalloc.stop()
        writer.close()
    expected = io.StringIO(newline="")
    csv.writer(expected, lineterminator="\n").writerows([large, normal])
    assert writer.path.read_bytes()[header:] == expected.getvalue().encode("utf-8")
    assert writer._safe == (writer.size, 2)


def test_rows_that_arrive_during_a_sync_are_taken_but_are_not_counted_as_on_disk(tmp_path, monkeypatch):
    drive = quiet_drive(tmp_path)
    first, second = networks(2)
    drive._wifi_sink([first], ADAPTERS[0])
    entered, release, appended = threading.Event(), threading.Event(), threading.Event()
    real_sync = wigle.fsync
    errors = []

    def delayed_sync(fd):
        if fd == drive.writer.file.fileno():
            entered.set()
            assert release.wait(5), "test did not release durable sync"
        real_sync(fd)

    def run(call):
        try:
            call()
        except BaseException as exc:
            errors.append(exc)

    def append():
        drive._wifi_sink([second], ADAPTERS[0])
        appended.set()

    with monkeypatch.context() as patch:
        patch.setattr(wigle, "fsync", delayed_sync)
        syncing = threading.Thread(target=run, args=(lambda: drive._sync(force=True),))
        ingesting = threading.Thread(target=run, args=(append,))
        syncing.start()
        try:
            assert entered.wait(5)
            before = drive.writer._safe
            ingesting.start()
            assert appended.wait(5), "a scan waited for the disk"
            assert drive.writer.rows == 2 and drive.writer._safe == before
        finally:
            release.set()
            syncing.join(5)
            if ingesting.ident is not None:
                ingesting.join(5)
        assert not syncing.is_alive() and not ingesting.is_alive() and not errors
        # Only what was handed over before the sync began is known to be on disk.
        assert drive.writer._safe[1] == 1 and drive.writer._safe[0] < drive.writer.size
        drive._sync(force=True)
        assert drive.writer._safe == (drive.writer.size, 2)
    drive.stop()
    assert len(rows_of(drive.log_path)) == 2
    assert len(summary_of(drive.log_path)) == 2
    assert drive.writer is None


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("failure", ["", "before", "after"])
def test_ble_recording_releases_scan_snapshot_before_normal_or_error_wait(streaming, failure):
    references, closed, received = [], [], []

    class Record(dict):
        pass

    class Stream:
        def __init__(self):
            self.record = Record(address="02:00:00:00:00:01", rssi=-60)
            references.append(weakref.ref(self.record))

        def __iter__(self):
            yield self.record

        def close(self):
            self.record = None
            closed.append(True)

    class Scanner:
        def scan(self):
            assert not streaming, "worker ignored streaming scanner support"
            record = Record(address="02:00:00:00:00:01", rssi=-60)
            references.append(weakref.ref(record))
            return [record]

    class Stop:
        done = False

        def is_set(self):
            return self.done

        def wait(self, seconds):
            assert references and all(ref() is None for ref in references)
            assert closed == ([True] if streaming else [])
            self.done = True

    def sink(records, previous):
        if failure == "before":
            raise engine.ScanUnavailable("temporary scanner failure")
        received.extend(item["address"] for item in records)
        if failure == "after":
            raise engine.ScanUnavailable("temporary scanner failure")

    scanner = Scanner()
    if streaming:
        scanner.iter_scan = Stream
    drive = SimpleNamespace(cfg={"ble_interval": 1}, _stop=Stop(), ble=scanner, waiting=False,
                            _ble_sink=sink, _listening=lambda _: None)
    engine.Wardrive._ble_loop(drive)
    assert received == ([] if failure == "before" else ["02:00:00:00:00:01"])
    assert drive.ble_error == ("temporary scanner failure" if failure else "")
