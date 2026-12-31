"""A card that is slow to confirm writes must not hold up scans, and must not weaken what is known to be saved."""

import csv
import io
import threading
import time

import pytest

from quartermaster.logbook import wigle
from quartermaster.modes import engine
from tests.test_dense_recording_memory import drive_at, saved_rows
from tests.test_engine import ADAPTERS, rows_of, summary_of, wait_for
from tests.test_large_recording_preservation import batch

ROW = ["02:00:00:00:00:01", "n", "[ESS]", "2026-12-26 10:00:00", 1, 2412, -60, "25.1", "-77.1", 5, 3, "", "", "WIFI"]


class Disk:
    """fsync that can be held, or made to fail, and that remembers who called it."""

    def __init__(self, monkeypatch):
        self.real, self.held, self.free, self.error, self.callers = wigle.fsync, threading.Event(), threading.Event(), \
            None, []
        self.free.set()
        monkeypatch.setattr(wigle, "fsync", self)

    def __call__(self, fd):
        self.callers.append(threading.current_thread().name)
        if not self.free.is_set():
            self.held.set()
            assert self.free.wait(10), "the test did not let the disk go on"
        error, self.error = self.error, None
        if error is not None:
            raise error
        self.real(fd)


def in_thread(call):
    raised = []

    def run():
        try:
            call()
        except OSError as exc:
            raised.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    return thread, raised


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_a_sweep_does_not_wait_for_the_disk_and_every_row_is_saved(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(engine, "SETTLE_SECONDS", 0.01)
    monkeypatch.setattr(wigle, "SYNC_SECONDS", 0.0)
    disk, drive = Disk(monkeypatch), drive_at(tmp_path, monkeypatch, mode)
    try:
        wait_for(lambda: drive._settling)
        drive._wifi_sink(batch(0, 20), ADAPTERS[0])
        drive.writer.sync_every = 0.0
        disk.free.clear()
        wait_for(disk.held.is_set)
        sweeps = [threading.Thread(target=drive._wifi_sink, args=(batch(at, 20), ADAPTERS[0])) for at in (20, 40, 60)]
        for sweep in sweeps:
            sweep.start()
            sweep.join(5)
            assert not sweep.is_alive(), "a sweep waited for the disk"
    finally:
        disk.free.set()
        drive.stop()
    assert len(saved_rows(drive)) == len(summary_of(drive.log_path)) == 80 and not drive.failed


def test_an_error_during_a_sync_gives_up_the_file_and_counts_only_confirmed_rows(tmp_path, monkeypatch):
    disk, drive = Disk(monkeypatch), drive_at(tmp_path, monkeypatch, "track")
    try:
        drive._wifi_sink(batch(0, 10), ADAPTERS[0])
        drive._sync(force=True)
        drive._wifi_sink(batch(10, 10), ADAPTERS[0])
        disk.error = OSError(5, "Input/output error")
        disk.free.clear()
        syncing, raised = in_thread(lambda: drive._sync(force=True))
        wait_for(disk.held.is_set)
        drive._wifi_sink(batch(20, 10), ADAPTERS[0])    # taken, and lost with what the disk refused
        disk.free.set()
        syncing.join(5)
        assert not raised and drive.writer is None and drive.failed == "Cannot write the log: Input/output error"
        assert drive.rows == len(rows_of(drive.log_path)) == 10
        drive._wifi_sink(batch(30, 10), ADAPTERS[0])
    finally:
        disk.free.set()
        drive.stop()
    assert [len(rows_of(path)) for path in drive.log_paths] == [10, 10] and drive.rows == 20


@pytest.mark.parametrize("then", ("write", "close", "sync"))
def test_whoever_uses_the_file_next_meets_the_error_that_a_sync_met(tmp_path, monkeypatch, then):
    disk, lock = Disk(monkeypatch), threading.Lock()
    writer = wigle.WigleWriter(tmp_path / "log.csv")
    writer.write_row(ROW)
    disk.error = OSError(5, "Input/output error")
    disk.free.clear()
    syncing, raised = in_thread(lambda: writer.settle(lock, force=True))
    wait_for(disk.held.is_set)
    if then == "write":
        writer.write_row(ROW)       # no error is known yet
        disk.free.set()
        syncing.join(5)
        use = lambda: writer.write_row(ROW)
    else:
        use = writer.close if then == "close" else lambda: writer.sync(force=True)
        waiting, met = in_thread(use)
        time.sleep(0.05)
        assert waiting.is_alive(), "it may not finish while the disk still decides"
        disk.free.set()
        waiting.join(5)
        syncing.join(5)
        assert [exc.errno for exc in met] == [5]
        writer._let_go()
        return
    with pytest.raises(OSError) as refused:
        use()
    assert refused.value.errno == 5 and [exc.errno for exc in raised] == [5]
    assert writer.abandon(refused.value) == 2 and rows_of(writer.path) == []


def test_a_checkpoint_waits_for_a_sync_under_way_and_then_saves_what_came_later(tmp_path, monkeypatch):
    disk, lock = Disk(monkeypatch), threading.Lock()
    writer = wigle.WigleWriter(tmp_path / "log.csv")
    writer.write_row(ROW)
    disk.free.clear()
    first, _ = in_thread(lambda: writer.settle(lock, force=True))
    wait_for(disk.held.is_set)
    writer.write_row(ROW)
    second, _ = in_thread(lambda: writer.settle(lock, force=True))
    second.join(0.05)
    assert second.is_alive() and lock.acquire(timeout=1), "the lock is free while it waits"
    lock.release()
    disk.free.set()
    first.join(5)
    second.join(5)
    assert writer._safe == (writer.size, 2) and not writer._waiting
    writer.close()


def test_rows_are_put_on_disk_by_their_writer_when_the_other_thread_falls_behind(tmp_path, monkeypatch, later):
    disk = Disk(monkeypatch)
    writer = wigle.WigleWriter(tmp_path / "log.csv")
    writer.settler = True
    before = len(disk.callers)
    later(wigle.SYNC_SECONDS)
    writer.write_row(ROW)
    assert len(disk.callers) == before
    later(wigle.SYNC_SECONDS)
    writer.write_row(ROW)
    assert len(disk.callers) == before + 1 and writer._safe == (writer.size, 2)
    writer.close()


@pytest.mark.parametrize("error", (None, OSError(5, "Input/output error")))
def test_a_full_part_is_closed_by_the_thread_that_finishes_it(tmp_path, monkeypatch, error):
    disk, drive = Disk(monkeypatch), drive_at(tmp_path, monkeypatch)
    try:
        wait_for(lambda: drive._settling)
        drive._wifi_sink(batch(0, 20), ADAPTERS[0])
        drive._sync(force=True)
        drive._wifi_sink(batch(20, 20), ADAPTERS[0])
        del disk.callers[:]
        disk.error = error
        with monkeypatch.context() as patch:
            patch.setattr(engine, "ROTATE_BYTES", 1)
            drive._wifi_sink(batch(40, 1), ADAPTERS[0])
        drive._wifi_sink(batch(41, 19), ADAPTERS[0])
        assert threading.current_thread().name not in disk.callers
        drive._parts.join()
        assert disk.callers[0] == "wardrive-parts"
    finally:
        drive.stop()
    # A part that the disk refused keeps the rows confirmed before, as when a scan met the error itself.
    lost = 21 if error else 0
    assert len(saved_rows(drive)) == drive.rows == 60 - lost and len(summary_of(drive.log_path)) == 60
    assert bool(drive.failed) == bool(error)
    assert not list((tmp_path / "logs").glob(".*"))


def test_a_later_part_given_up_before_its_first_sync_leaves_no_journal_behind(tmp_path, monkeypatch):
    disk, drive = Disk(monkeypatch), drive_at(tmp_path, monkeypatch)
    try:
        wait_for(lambda: drive._settling)
        with monkeypatch.context() as patch:
            patch.setattr(engine, "ROTATE_BYTES", 1)
            drive._wifi_sink(batch(0, 1), ADAPTERS[0])
        drive._parts.join()
        drive._wifi_sink(batch(1, 5), ADAPTERS[0])
        disk.error = OSError(5, "Input/output error")
        drive._sync(force=True)
        assert drive.writer is None and drive.failed == "Cannot write the log: Input/output error"
    finally:
        drive.stop()
    assert len(saved_rows(drive)) == drive.rows == 1 and not list((tmp_path / "logs").glob(".*"))


def test_a_summary_saved_during_a_drive_repeats_set_aside_lines_exactly():
    rows = [["aa", "WIFI", name] + [""] * 15 + ["2026-12-31 10:00:00"] for name in ("plain", 'a,"b"', "é🙂", '"', "")]
    assert len(rows[0]) == len(engine.SUMMARY_COLUMNS)
    kept, public = io.StringIO(newline=""), io.StringIO(newline="")
    csv.writer(kept, lineterminator="\n").writerows(row + [at] for at, row in enumerate(rows))
    csv.writer(public, lineterminator="\n").writerows(rows)
    assert "".join(engine._without_visits(io.StringIO(kept.getvalue(), newline=""))) == public.getvalue()
    for damaged in ("a,b,1\n", ",".join(rows[0]) + "\n", ",".join(rows[0]) + ",x\n", '"' + ",".join(rows[0]) + ",1\n"):
        with pytest.raises(ValueError):
            list(engine._without_visits([damaged]))


def test_work_behind_a_drive_pauses_for_other_threads_until_a_stop_waits_for_it(monkeypatch):
    pauses, stopping = [], []
    monkeypatch.setattr(wigle.time, "sleep", pauses.append)
    turns = wigle.Turns(lambda: bool(stopping))
    for _ in range(turns.ROWS * 3):
        turns()
    assert pauses == [turns.PAUSE] * 3
    stopping.append(True)
    for _ in range(turns.ROWS * 3):
        turns()
    assert len(pauses) == 3
