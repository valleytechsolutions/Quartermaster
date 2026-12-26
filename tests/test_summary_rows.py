import os
import stat
import threading

import pytest

from quartermaster.logbook import summary_rows, wigle
from quartermaster.modes import engine
from tests.fakes import networks
from tests.test_engine import ADAPTERS, closest_and_furthest, rows_of, summary_of


@pytest.mark.parametrize("reappear", [False, True])
def test_pending_part_rows_keep_their_original_summary_visit(tmp_path, monkeypatch, reappear):
    monkeypatch.setattr(engine.Wardrive, "_housekeeping", lambda self: None)
    monkeypatch.setattr(engine, "MAX_TRACKED", 10)
    monkeypatch.setattr(engine, "ROTATE_BYTES", 3000)
    drive, clock = closest_and_furthest(tmp_path)
    real, entered, release = wigle.compact, threading.Event(), threading.Event()

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return real(*args, **kwargs)

    monkeypatch.setattr(wigle, "compact", paused)
    heard = networks(40)
    try:
        drive._wifi_sink(heard, ADAPTERS[0])
        assert entered.wait(2) and len(drive.log_paths) >= 2
        clock[0] += 600
        drive._tidy()
        assert drive.tracker.find("WIFI", heard[0]["bssid"]) is None
        if reappear:
            drive._wifi_sink([dict(heard[0], rssi=-40)], ADAPTERS[0])
    finally:
        release.set()
        drive.stop()
    saved = [row for path in drive.log_paths for row in rows_of(path)]
    assert len(saved) == 40 + int(reappear)
    summary = summary_of(drive.log_paths[0])
    visits = [row for row in summary if row["MAC"] == heard[0]["bssid"].lower()]
    assert [int(row["LogRows"]) for row in visits] == [1] * (1 + int(reappear))
    assert sum(int(row["LogRows"]) for row in summary) == len(saved)
    assert not drive.failed and not [p for p in drive.logs.iterdir() if p.name.startswith(".")]


def test_same_address_reappearing_within_one_part_keeps_selected_row_owners(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MAX_TRACKED", 10)
    drive, clock = closest_and_furthest(tmp_path)
    heard = [dict(row, rssi=-60) for row in networks(40)]
    drive._wifi_sink(heard, ADAPTERS[0])
    clock[0] += 600
    drive._tidy()
    assert drive.tracker.find("WIFI", heard[0]["bssid"]) is None
    drive._wifi_sink([dict(heard[0], rssi=-40)], ADAPTERS[0])
    drive.stop()
    summary = summary_of(drive.log_path)
    visits = [row for row in summary if row["MAC"] == heard[0]["bssid"].lower()]
    assert [int(row["LogRows"]) for row in visits] == [1, 1]
    assert sum(int(row["LogRows"]) for row in summary) == len(rows_of(drive.log_path)) == 41


@pytest.mark.parametrize("damage", ["missing", "truncated", "oversized", "wrong_offset"])
def test_bad_ownership_never_invents_final_counts_or_prevents_csv_saving(tmp_path, damage):
    drive, _ = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(3), ADAPTERS[0])
    journal = drive.writer.path
    drive._summary_rows.close(journal)
    path = summary_rows.owners_path(journal)
    if damage == "missing":
        path.unlink()
    elif damage == "truncated":
        path.write_bytes(path.read_bytes()[:-1])
    elif damage == "oversized":
        with path.open("ab") as out:
            out.write(summary_rows.PAIR.pack(99999, 123))
    else:
        data = bytearray(path.read_bytes())
        data[:8] = (1).to_bytes(8, "little")
        path.write_bytes(data)
    drive.stop()
    assert len(rows_of(drive.log_path)) == drive.rows == 3
    assert "summary" in drive.failed and "incomplete" in drive.failed
    assert not engine._summary_path(drive.log_path).exists()
    assert journal.exists()


def test_private_ownership_files_are_removed_by_discard(tmp_path):
    drive, _ = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(3), ADAPTERS[0])
    path = summary_rows.owners_path(drive.writer.path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    drive.stop(save=False)
    assert list(drive.logs.iterdir()) == []


def test_failed_compaction_rolls_back_counts_and_retry_is_idempotent(tmp_path, monkeypatch):
    drive, _ = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(3), ADAPTERS[0])
    writer, history = drive.writer, drive._summary_rows
    writer.close()
    history.close(writer.path)
    real = os.replace

    def refused(source, destination):
        if destination == wigle.log_of(writer.path):
            raise OSError(28, "No space left on device")
        return real(source, destination)

    # Use compact directly without deleting the journal so a retry can prove
    # that the committed part identity never credits its counts twice.
    def compact(selected, finished):
        counts = wigle.compact(writer.path, wigle.log_of(writer.path), selected=selected)
        assert finished()
        return counts

    monkeypatch.setattr(os, "replace", refused)
    with pytest.raises(OSError):
        history.compact(writer.path, compact)
    assert [history.count(i) for i in range(3)] == [0, 0, 0]
    monkeypatch.setattr(os, "replace", real)
    assert sum(history.compact(writer.path, compact).values()) == 3
    assert sum(history.compact(writer.path, compact).values()) == 3
    assert [history.count(i) for i in range(3)] == [1, 1, 1]
    assert stat.S_IMODE(history.path.stat().st_mode) == 0o600
    drive.writer = None
    drive.stop(save=False)


def test_filtered_rows_do_not_credit_parked_visit(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MAX_TRACKED", 10)
    drive, clock = closest_and_furthest(tmp_path)
    heard = networks(40)
    drive._wifi_sink(heard, ADAPTERS[0])
    clock[0] += 600
    drive._tidy()
    drive.set_ignore([heard[0]["bssid"]])
    drive.stop()
    summary = summary_of(drive.log_path)
    assert summary[0]["LogRows"] == "0"
    assert sum(int(row["LogRows"]) for row in summary) == len(rows_of(drive.log_path)) == 39
