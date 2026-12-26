import os
from pathlib import Path
import sqlite3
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


@pytest.mark.parametrize("damage", ["missing", "truncated", "oversized", "wrong_offset", "wrong_owner"])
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
        start = 8 if damage == "wrong_owner" else 0
        data[start:start + 8] = (1).to_bytes(8, "little")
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


@pytest.mark.parametrize("operation", ["flush", "commit"])
def test_sqlite_failure_keeps_recording_but_refuses_exact_summary(tmp_path, monkeypatch, operation):
    drive, _ = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(3), ADAPTERS[0])
    history, journal = drive._summary_rows, drive.writer.path
    real = history._connect

    class FailedDatabase:
        def __init__(self, db):
            self.db = db

        def __getattr__(self, name):
            return getattr(self.db, name)

        def executemany(self, *args):
            if operation == "flush":
                raise sqlite3.OperationalError("disk I/O error")
            return self.db.executemany(*args)

        def commit(self):
            if operation == "commit":
                raise sqlite3.OperationalError("disk I/O error")
            return self.db.commit()

    monkeypatch.setattr(history, "_connect", lambda: FailedDatabase(real()))
    drive.stop()
    assert len(rows_of(drive.log_path)) == drive.rows == 3
    assert "summary" in drive.failed and "incomplete" in drive.failed
    assert journal.exists() and not engine._summary_path(drive.log_path).exists()
    assert history._db is None and history.path.exists()


def test_directory_sync_failure_after_csv_replacement_refuses_exact_summary(tmp_path, monkeypatch):
    drive, _ = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(3), ADAPTERS[0])
    log, journal = drive.log_path, drive.writer.path

    def refused(_):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(engine, "_settle", refused)
    drive.stop()
    assert len(rows_of(log)) == 3 and journal.exists()
    assert drive._summary_rows.error is not None
    assert not engine._summary_path(log).exists() and drive.failed


def test_private_visit_field_never_uses_legacy_aside_or_public_columns(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MAX_TRACKED", 10)
    drive, clock = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(30), ADAPTERS[0])
    clock[0] += 600
    drive._tidy()
    log = drive.log_path
    assert drive._aside.name.endswith(".summary.csv.part.visits-v1")
    assert not engine._summary_path(log).with_name("." + engine._summary_path(log).name + ".part").exists()
    assert drive.checkpoint()
    assert all(len(row) == len(engine.SUMMARY_COLUMNS) for row in summary_of(log))
    drive.stop()
    assert all(set(row) == set(engine.SUMMARY_COLUMNS) for row in summary_of(log))


def test_legacy_aside_without_visit_identity_is_preserved_and_not_guessed(tmp_path):
    drive, _ = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(3), ADAPTERS[0])
    log = drive.log_path
    legacy = engine._summary_path(log).with_name("." + engine._summary_path(log).name + ".part")
    legacy.write_text(",".join(str(value) for value in engine._summary_row(drive.tracker.found()[0], drive.tracker)) + "\n")
    drive._aside = legacy
    drive.stop()
    assert len(rows_of(log)) == 3 and legacy.exists()
    assert not engine._summary_path(log).exists() and "identity" in drive.failed


def test_cleanup_does_not_remove_a_database_it_did_not_create(tmp_path):
    history = summary_rows.RowOwners()
    history.path = tmp_path / "existing.sqlite"
    history.path.write_bytes(b"unrelated existing file")
    with pytest.raises(FileExistsError):
        history._connect()
    history.cleanup()
    assert history.path.read_bytes() == b"unrelated existing file"


def test_current_stream_accepts_path_aliases_and_resets_ownership_state_at_rotation(tmp_path):
    history = summary_rows.RowOwners()
    first, second = tmp_path / "first.part", tmp_path / "second.part"
    for path, offset, visit in ((first, 100, 1), (Path(str(first)), 200, 2), (str(first), 300, 3),
                                (second, 100, 4), (second, 200, 5)):
        history.append(path, offset, visit)
    history.close()
    for path, expected_offsets, expected_visits in ((first, [100, 200, 300], [1, 2, 3]),
                                                    (second, [100, 200], [4, 5])):
        offsets, visits = history._read(path, history._records[path], history._checksums[path])
        assert list(offsets) == expected_offsets and list(visits) == expected_visits
    assert history.error is None
    history.cleanup()


def test_batched_counts_include_missing_ids_and_do_not_change_duplicate_semantics(tmp_path):
    history = summary_rows.RowOwners()
    history.path = tmp_path / "counts.sqlite"
    db = history._connect()
    db.executemany("INSERT INTO counts VALUES (?, ?)", [(1, 2), (3, 7)])
    db.commit()
    assert history.counts([3, 1, 3, 2]) == {3: 7, 1: 2, 2: 0}
    assert history.counts([]) == {}
    with pytest.raises(ValueError):
        history.counts(range(summary_rows.BATCH_ROWS + 1))
    history.cleanup()


def test_final_summary_batches_preserve_parked_live_and_reappeared_visit_order(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MAX_TRACKED", 10)
    drive, clock = closest_and_furthest(tmp_path)
    heard = [dict(row, rssi=-60) for row in networks(700)]
    drive._wifi_sink(heard, ADAPTERS[0])
    clock[0] += 600
    drive._tidy()
    drive._wifi_sink([dict(heard[0], rssi=-40)], ADAPTERS[0])
    calls, real = [], drive._summary_rows.counts

    def counted(visits):
        visits = list(visits)
        calls.append(visits)
        return real(visits)

    monkeypatch.setattr(drive._summary_rows, "counts", counted)
    drive.stop()
    summary = summary_of(drive.log_path)
    assert [row["MAC"] for row in summary] == [row["bssid"].lower() for row in heard + heard[:1]]
    assert [row["LogRows"] for row in summary] == ["1"] * 701
    assert [len(call) for call in calls] == [512, 189]
    assert len(rows_of(drive.log_path)) == 701


def test_final_batch_read_failure_preserves_previous_summary_and_error_artifacts(tmp_path, monkeypatch):
    drive, _ = closest_and_furthest(tmp_path)
    drive._wifi_sink(networks(3), ADAPTERS[0])
    assert drive.checkpoint()
    path = engine._summary_path(drive.log_path)
    before = path.read_bytes()
    history, real = drive._summary_rows, drive._summary_rows._connect

    class FailedReads:
        def __init__(self, db):
            self.db = db
        def __getattr__(self, name):
            return getattr(self.db, name)
        def execute(self, query, *args):
            if query.startswith("SELECT visit, rows"):
                raise sqlite3.OperationalError("disk I/O error")
            return self.db.execute(query, *args)

    monkeypatch.setattr(history, "_connect", lambda: FailedReads(real()))
    drive.stop()
    assert len(rows_of(drive.log_path)) == 3
    assert path.read_bytes() == before and "incomplete" in drive.failed
    assert history._db is None and history.path.exists()
