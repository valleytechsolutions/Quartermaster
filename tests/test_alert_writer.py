"""Alert admission stays responsive while bounded persistence owns slow storage."""

import errno
import json
import threading
import time
from types import SimpleNamespace

import pytest

from quartermaster.alerts import drive_watch, recon
from quartermaster.logbook import wigle
from tests.test_core import NOW
from tests.test_detection_latency import events, watcher


def wait_for(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.002)
    assert predicate()


def block_first_sync(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = wigle.fsync
    calls = []

    def sync(fd):
        calls.append(fd)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        return original(fd)

    monkeypatch.setattr(wigle, 'fsync', sync)
    return entered, release


def rows(watch):
    return [json.loads(line) for line in watch.log_path.read_text().splitlines()]


def test_new_alert_is_admitted_while_an_earlier_record_is_blocked_in_sync(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    entered, release = block_first_sync(monkeypatch)
    watch.start(NOW)
    try:
        events(watch, 32)
        assert entered.wait(2)
        assert len(sound.calls) == 32 and not watch.idle(0)
        watch.offer_external({'category': 'mine', 'name': 'Arrives while storage waits',
                              'confidence': recon.STRONG, 'rssi': -50})
        wait_for(lambda: len(sound.calls) == 33, timeout=0.5)
        assert not release.is_set()
        assert watch.status()['alerts'] == 33
        wait_for(lambda: watch.status()['storage_accepted'] == 33)
        assert watch.status()['storage_pending'] == 33
    finally:
        release.set()
        watch.stop()
    assert len(rows(watch)) == 33
    assert rows(watch)[-1]['name'] == 'Arrives while storage waits'
    assert watch.status()['storage_written'] == 33
    assert not watch.errors and watch._thread is None


def test_record_limit_includes_inflight_and_overflow_keeps_notifications_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, 'STORAGE_RECORD_LIMIT', 2)
    watch, sound = watcher(tmp_path, threads=True)
    entered, release = block_first_sync(monkeypatch)
    events(watch, 7)
    watch.start(NOW)
    try:
        assert entered.wait(2)
        wait_for(lambda: watch.status()['storage_dropped'] == 5)
        status = watch.status()
        assert len(sound.calls) == 7
        assert status['storage_pending'] == status['storage_accepted'] == 2
        assert status['errors'] == status['storage_errors'] == status['storage_dropped'] == 5
        assert status['storage_error'] == 'Alert storage backlog is full'
        assert not watch.idle(0)
    finally:
        release.set()
        watch.stop()
    assert len(rows(watch)) == watch.status()['storage_written'] == 2
    assert watch.status()['storage_pending'] == watch.status()['storage_bytes'] == 0


def test_byte_limit_includes_inflight_and_rejects_oversized_records(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, 'STORAGE_BYTE_LIMIT', 128)
    watch, _ = watcher(tmp_path, threads=True)
    entered, release = block_first_sync(monkeypatch)
    watch.start(NOW)
    try:
        watch._store_record({'value': 'x' * 70})
        assert entered.wait(2)
        watch._store_record({'value': 'y' * 70})
        watch._store_record({'value': 'z' * 129})
        status = watch.status()
        assert status['storage_pending'] == status['storage_accepted'] == 1
        assert 70 < status['storage_bytes'] <= 128
        assert status['storage_dropped'] == status['storage_errors'] == 2
    finally:
        release.set()
        watch.stop()
    assert rows(watch) == [{'value': 'x' * 70}]


def test_enqueued_record_is_a_snapshot_not_a_reference_to_mutable_data(tmp_path, monkeypatch):
    watch, _ = watcher(tmp_path, threads=True)
    entered, release = block_first_sync(monkeypatch)
    watch.start(NOW)
    try:
        watch._store_record({'first': True})
        assert entered.wait(2)
        record = {'samples': [1], 'name': '\u2603'}
        watch._store_record(record)
        record['samples'].append(2)
        record['name'] = 'changed'
    finally:
        release.set()
        watch.stop()
    assert rows(watch) == [{'first': True}, {'samples': [1], 'name': '\u2603'}]
    assert not watch.errors


def test_write_error_is_counted_and_writer_can_persist_the_next_record(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    original = drive_watch.os.open
    attempted = []

    def open_log(path, *args, **kwargs):
        if path == str(watch.log_path):
            attempted.append(path)
            if len(attempted) == 1:
                raise OSError(errno.EIO, 'Injected alert file open failure')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(drive_watch.os, 'open', open_log)
    events(watch, 2)
    watch.start(NOW)
    assert watch.idle(3)
    watch.stop()
    status = watch.status()
    assert len(sound.calls) == 2 and len(rows(watch)) == 1
    assert status['storage_accepted'] == 2
    assert status['storage_failed'] == status['storage_written'] == status['storage_errors'] == 1
    assert status['errors'] == 1 and not status['storage_pending']


def test_low_space_refusal_is_explicit_and_does_not_block_alerts(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    monkeypatch.setattr(drive_watch.shutil, 'disk_usage', lambda path: SimpleNamespace(free=0))
    events(watch, 2)
    watch.start(NOW)
    assert watch.idle(3)
    watch.stop()
    status = watch.status()
    assert len(sound.calls) == 2 and not watch.log_path.exists()
    assert status['storage_accepted'] == status['storage_failed'] == 2
    assert status['storage_dropped'] == status['storage_errors'] == status['errors'] == 2
    assert status['storage_error'] == 'Not enough free space for the alert log'


def test_bad_encoding_has_an_explicit_error_and_does_not_enter_queue(tmp_path):
    watch, _ = watcher(tmp_path, threads=True)
    watch.start(NOW)
    watch._store_record({'invalid': object()})
    watch._store_record({'valid': True})
    watch.stop()
    assert rows(watch) == [{'valid': True}]
    status = watch.status()
    assert status['storage_accepted'] == status['storage_written'] == 1
    assert status['storage_dropped'] == status['storage_errors'] == 1
    assert not status['storage_failed']


@pytest.mark.parametrize('keep_prefix', [False, True])
def test_discard_fences_inflight_and_queued_writes_and_preserves_prior_log(tmp_path, monkeypatch, keep_prefix):
    watch, _ = watcher(tmp_path, threads=True)
    entered, release = block_first_sync(monkeypatch)
    watch.start(NOW)
    prefix = '{"prior": true}\n' if keep_prefix else ''
    if keep_prefix:
        watch.log_path.parent.mkdir(parents=True)
        watch.log_path.write_text(prefix)
    done = threading.Event()
    result = []
    remover = None
    try:
        watch._store_record({'current': 0})
        assert entered.wait(2)
        for number in range(1, 4):
            watch._store_record({'current': number})
        assert watch.status()['storage_pending'] == 4

        def discard():
            result.append(watch.discard())
            done.set()

        remover = threading.Thread(target=discard)
        remover.start()
        assert watch._discarded.wait(1)
        assert not done.wait(0.05)
        watch._store_record({'late': True})
        release.set()
        assert done.wait(3)
    finally:
        release.set()
        if remover is not None:
            remover.join(3)
        watch.stop()
    assert result == [True]
    assert watch.status()['storage_discarded'] == 4
    assert not watch.status()['storage_pending'] and not watch.errors
    if keep_prefix:
        assert watch.log_path.read_text() == prefix
    else:
        assert not watch.log_path.exists()
    watch._write_record({'later_still': True})
    assert watch.log_path.exists() is keep_prefix


def test_completed_session_offset_cannot_cut_new_log_before_first_write(tmp_path):
    watch, _ = watcher(tmp_path, threads=True)
    watch.start(NOW)
    watch._store_record({'prior_session': True})
    watch.stop()
    first = watch.log_path
    watch.start(NOW + 1)
    second = watch.log_path
    second.write_text('{"unowned": true}\n')
    assert watch.log_start is None and watch.discard()
    watch.stop()
    assert first.read_text() == '{"prior_session": true}\n'
    assert second.read_text() == '{"unowned": true}\n'


def test_final_sync_remains_finishing_even_after_queue_drains(tmp_path, monkeypatch):
    watch, _ = watcher(tmp_path, threads=True)
    watch.start(NOW)
    watch._store_record({'first': True})
    assert watch.idle(3)
    watch._store_record({'last': True})
    assert watch.idle(3)
    entered, release = threading.Event(), threading.Event()
    original_sync = wigle.fsync
    original_join = watch._thread.join

    def sync(fd):
        entered.set()
        assert release.wait(5)
        original_sync(fd)

    monkeypatch.setattr(wigle, 'fsync', sync)
    monkeypatch.setattr(watch._thread, 'join', lambda timeout=None: None)
    try:
        watch.stop()
        assert entered.wait(2)
        assert watch.status()['storage_pending'] == 0
        assert watch.status()['storage_finishing']
        assert not watch.idle(0)
        with pytest.raises(RuntimeError, match='still finishing'):
            watch.start(NOW + 1)
        watch.offer_external({'category': 'mine', 'name': 'Offered after stop', 'confidence': recon.STRONG})
        assert watch.dropped == 1 and not watch.urgent
    finally:
        release.set()
        original_join(3)
    assert watch._thread is None and watch._log is None
    assert not watch.status()['storage_finishing']
    assert rows(watch) == [{'first': True}, {'last': True}]
    assert not watch.errors


def test_failed_final_sync_is_reported_even_when_all_records_were_written(tmp_path, monkeypatch):
    watch, _ = watcher(tmp_path, threads=True)
    watch.start(NOW)
    watch._store_record({'first': True})
    assert watch.idle(3)
    watch._store_record({'last': True})
    assert watch.idle(3)

    def failed_sync(fd):
        raise OSError(errno.EIO, 'Injected final sync failure')

    monkeypatch.setattr(wigle, 'fsync', failed_sync)
    watch.stop()
    status = watch.status()
    assert len(rows(watch)) == status['storage_written'] == 2
    assert status['storage_errors'] == status['errors'] == 1
    assert status['storage_error'] == 'Final alert log synchronization failed'
    assert not status['storage_finishing'] and watch._log is None


def test_thread_start_failure_cleans_up_the_storage_worker(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    watch._owns_player = True
    original = threading.Thread.start
    made = []

    def start(thread):
        if thread.name == 'drive-alerts':
            raise RuntimeError('Injected detector startup failure')
        made.append(thread)
        original(thread)

    monkeypatch.setattr(threading.Thread, 'start', start)
    with pytest.raises(RuntimeError, match='startup failure'):
        watch.start(NOW)
    assert sound.stops == 1 and watch._thread is None and watch._storage is None
    assert len(made) == 1 and not made[0].is_alive()


def test_threads_false_keeps_synchronous_storage_and_starts_no_writer(tmp_path):
    watch, _ = watcher(tmp_path)
    watch.start(NOW)
    watch._store_record({'synchronous': True})
    assert rows(watch) == [{'synchronous': True}]
    assert watch._storage is None and watch._thread is None
    watch.stop()


def test_repeated_stop_during_worker_exit_cannot_leave_saving_latched(tmp_path, monkeypatch):
    watch, _ = watcher(tmp_path, threads=True)
    closed, release = threading.Event(), threading.Event()
    finish = watch._finish_stop

    def finish_then_wait():
        finish()
        closed.set()
        assert release.wait(5)

    monkeypatch.setattr(watch, '_finish_stop', finish_then_wait)
    watch.start(NOW)
    worker = watch._thread
    original_join = worker.join
    monkeypatch.setattr(worker, 'join', lambda timeout=None: None)
    try:
        watch.stop()
        assert closed.wait(2)
        assert watch.status()['storage_finishing']
        watch.stop()
        assert watch.status()['storage_finishing']
    finally:
        release.set()
        original_join(3)
    assert watch._thread is None and not watch.status()['storage_finishing']
    assert watch.idle(0)
