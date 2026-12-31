"""Hands a Scout link's sightings to the recording on a thread of their own.

The link's reader must come back to its port within two seconds, or the records waiting there are too old to place and
the connection ends. A recording can take longer than that on a busy board, so the reader never waits for it."""

from collections import deque
import threading

from quartermaster.system import faults


MAX_RECORDS = 1024


class Delivery:
    def __init__(self, hand_on, limit=MAX_RECORDS):
        self.hand_on, self.limit = hand_on, limit
        self.waiting = 0
        self._batches = deque()
        self._changed = threading.Condition()
        self._busy = self._ended = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="node-delivery")
        self._thread.start()

    def put(self, source, wifi, ble, generation):
        """Queue one batch, in order. False when the recording is too far behind to take it."""
        count = len(wifi) + len(ble)
        with self._changed:
            if self._ended or self.waiting + count > self.limit:
                return False
            self._batches.append((source, wifi, ble, generation))
            self.waiting += count
            self._changed.notify_all()
            return True

    def settle(self):
        """Wait until every batch taken has been handed on."""
        if threading.current_thread() is self._thread:
            return
        with self._changed:
            while (self._batches or self._busy) and not self._ended:
                self._changed.wait()

    def end(self):
        """Drop what is waiting and let the thread go, without waiting for a batch being handed on."""
        with self._changed:
            self._ended = True
            self._batches.clear()
            self.waiting = 0
            self._changed.notify_all()

    def _run(self):
        while True:
            with self._changed:
                while not self._batches and not self._ended:
                    self._changed.wait()
                if self._ended:
                    return
                batch = self._batches.popleft()
                self._busy = True
            try:
                self.hand_on(*batch)
            except Exception:
                faults.note("Scout sightings")
            finally:
                with self._changed:
                    self._busy = False
                    if not self._ended:
                        self.waiting -= len(batch[1]) + len(batch[2])
                    batch = None
                    self._changed.notify_all()
