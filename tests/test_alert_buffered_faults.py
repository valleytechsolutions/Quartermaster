"""Actual Python buffered I/O under short writes, without a physical disk fault."""

import errno
import io
import json
import time

import pytest

from quartermaster.logbook import wigle
from tests.test_core import NOW
from tests.test_detection_latency import watcher


class ShortThenFailure(io.RawIOBase):
    def __init__(self, terminal):
        super().__init__()
        self.saved = bytearray()
        self.calls = 0
        self.terminal = terminal

    def writable(self):
        return True

    def fileno(self):
        return 999  # fsync is inert in these tests; no OS descriptor is used.

    def write(self, data):
        self.calls += 1
        if self.calls == 2 or (self.terminal and self.calls > 2):
            raise OSError(errno.EIO, "synthetic failure after a short raw write")
        part = data[:8] if self.calls == 1 else data
        self.saved.extend(part)
        return len(part)


@pytest.mark.parametrize("terminal", [False, True])
def test_buffered_short_write_recovery_or_terminal_failure_is_accounted_for(tmp_path, monkeypatch, terminal):
    raw = ShortThenFailure(terminal)
    handle = io.TextIOWrapper(io.BufferedWriter(raw), encoding="utf-8", newline="\n")
    watch, _ = watcher(tmp_path, threads=True)
    watch._log = handle
    watch._synced = time.monotonic()
    monkeypatch.setattr(wigle, "fsync", lambda fd: None)
    monkeypatch.setattr(wigle, "sync_folder", lambda path: None)
    watch.start(NOW)
    try:
        watch._store_record({"first": True})
        watch._store_record({"second": True})
        assert watch.idle(3)
    finally:
        watch.stop()
    status = watch.status()
    assert status["storage_accepted"] == 2
    assert status["storage_pending"] == status["storage_bytes"] == 0
    assert watch._log is None and watch._thread is None and not status["storage_finishing"]
    assert status["storage_dropped"] == status["storage_discarded"] == 0
    if terminal:
        assert status["storage_failed"] == 2 and status["storage_written"] == 0
        assert status["storage_errors"] == status["errors"] == 4
        assert status["storage_error"] == "Closing the alert log failed"
        assert bytes(raw.saved) == b'{"first"'
        with pytest.raises(json.JSONDecodeError):
            json.loads(raw.saved)
    else:
        # BufferedWriter retains the unwritten suffix across the first error.
        # Its later successful flush saves both whole lines. The initial failed
        # attempt remains visible; counters do not claim exact physical loss.
        assert [json.loads(line) for line in raw.saved.splitlines()] == [{"first": True}, {"second": True}]
        assert status["storage_failed"] == status["storage_written"] == 1
        assert status["storage_errors"] == status["errors"] == 1
        assert status["storage_error"] == "Writing or synchronizing the alert log failed"
