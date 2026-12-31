"""Bounded, single-owner persistence for already classified drive alerts."""

from collections import deque
import os
import threading


class RecordWriter:
    """Persist immutable ASCII JSONL strings without blocking the detector.

    Limits include the record being written. The caller owns serialization,
    errors, and final file synchronization/close after ``finish`` returns.
    """

    def __init__(self, write, failed, *, records, bytes_limit):
        self.write, self.failed = write, failed
        self.record_limit, self.byte_limit = records, bytes_limit
        self._queue = deque()
        self._condition = threading.Condition()
        self._pending = self._bytes = 0
        self._accepted = self._written = self._failed = self._discarded = 0
        self._closing = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="drive-alert-storage")

    def start(self):
        self._thread.start()

    def offer(self, line):
        """Return a rejection reason, or None after accepting the entire record."""
        with self._condition:
            if self._closing:
                return "Alert storage is finishing"
            if self._pending >= self.record_limit or self._bytes + len(line) > self.byte_limit:
                return "Alert storage backlog is full"
            self._queue.append(line)
            self._pending += 1
            self._accepted += 1
            self._bytes += len(line)
            self._condition.notify()
        return None

    def status(self):
        with self._condition:
            return {"storage_pending": self._pending, "storage_bytes": self._bytes,
                    "storage_accepted": self._accepted, "storage_written": self._written,
                    "storage_failed": self._failed, "storage_discarded": self._discarded}

    def discard(self):
        """Drop queued records after the owner's file-discard fence is set."""
        with self._condition:
            self._closing = True
            self._pending -= len(self._queue)
            self._discarded += len(self._queue)
            self._bytes -= sum(map(len, self._queue))
            self._queue.clear()
            self._condition.notify_all()

    def finish(self):
        """Drain accepted records; only the detector's finishing worker waits here."""
        with self._condition:
            self._closing = True
            self._condition.notify_all()
        self._thread.join()

    def _run(self):
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        while True:
            with self._condition:
                while not self._queue and not self._closing:
                    self._condition.wait()
                if not self._queue:
                    return
                line = self._queue.popleft()
            outcome = False
            try:
                outcome = self.write(line)
            except Exception:
                self.failed("Writing drive alerts")
            finally:
                with self._condition:
                    self._pending -= 1
                    self._bytes -= len(line)
                    if outcome is True:
                        self._written += 1
                    elif outcome is False:
                        self._failed += 1
                    else:
                        self._discarded += 1
                    self._condition.notify_all()
                # Do not retain an extra record while waiting for the next one.
                del line
