"""Bound nested compound checks, including copies and an active detector call."""

from collections import deque
import threading
import weakref

import pytest

from quartermaster.alerts import drive_watch
from tests.test_drive_watch import watch, wifi


def ordinary(n=1):
    return [wifi("10:00:00:%02X:%02X:%02X" % (i >> 16, i >> 8 & 255, i & 255), "office-%d" % i)
            for i in range(n)]


def test_nested_budget_refuses_before_copying_and_direct_alert_keeps_priority(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 4)
    w = watch(tmp_path)
    w.offer_wifi(ordinary(4))

    class Oversized:
        def __len__(self):
            return 5

        def __iter__(self):
            raise AssertionError("rejected sweep must not be copied")

    w._put_sweep(Oversized())
    target = wifi("00:25:DF:00:FA:01", "AXON")
    w.offer_wifi([target])
    assert w.urgent[0] == ("wifi", target)
    assert len(w.rest) == 1
    s = w.status()
    assert s["sweep_pending_observations"] == 4
    assert s["sweep_dropped"] == 2 and s["sweep_observations_dropped"] == 6
    w.drain()
    assert w.status()["alerts"] == 1
    assert w.status()["sweep_pending_observations"] == 0
    assert w.status()["storage_dropped"] == 0
    w.stop()


@pytest.mark.parametrize("raises", [False, True])
def test_active_sweep_keeps_reservation_until_processing_finishes(tmp_path, monkeypatch, raises):
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 4)
    w = watch(tmp_path)
    w._put_sweep(ordinary(4))
    entered, release = threading.Event(), threading.Event()

    def process(item):
        entered.set()
        assert release.wait(3)
        if raises:
            raise RuntimeError("synthetic detector failure")

    monkeypatch.setattr(w, "_process", process)
    worker = threading.Thread(target=w.drain)
    worker.start()
    try:
        assert entered.wait(2)
        assert not w.rest
        w._put_sweep(ordinary())
        assert w.status()["sweep_pending_observations"] == 4
        assert w.status()["sweep_dropped"] == 1
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive()
    assert w.status()["sweep_pending_observations"] == 0 and not w._sweep_weights
    w._put_sweep(ordinary(4))
    w.stop()
    assert w.status()["sweep_pending_observations"] == 0


def test_copy_reservation_does_not_hold_queue_lock_and_survives_reentrant_stop_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 4)
    w = watch(tmp_path)

    class Restarting:
        def __len__(self):
            return 4

        def __iter__(self):
            assert w.status()["sweep_pending_observations"] == 4
            w.stop()
            w.start(1000)
            yield from ordinary(4)

    w._put_sweep(Restarting())
    assert not w.rest and not w._sweep_weights
    assert w.status()["sweep_pending_observations"] == 0
    assert w.status()["sweep_dropped"] == 0  # Cancellation is not overload.
    w._put_sweep(ordinary(4))
    assert len(w.rest) == 1
    w.stop()


def test_concurrent_copy_counts_toward_budget_before_it_is_enqueued(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 4)
    w = watch(tmp_path)
    entered, release = threading.Event(), threading.Event()

    class Slow:
        def __len__(self):
            return 4

        def __iter__(self):
            entered.set()
            assert release.wait(3)
            yield from ordinary(4)

    worker = threading.Thread(target=w._put_sweep, args=(Slow(),))
    worker.start()
    try:
        assert entered.wait(2)
        w._put_sweep(ordinary())
        assert w.status()["sweep_dropped"] == 1 and not w.rest
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive()
    w.stop()
    assert not w._sweep_weights and w.status()["sweep_pending_observations"] == 0


@pytest.mark.parametrize("case", ["unsized", "growing", "shrinking", "empty"])
def test_unusual_inputs_have_bounded_copy_and_honest_accounting(tmp_path, monkeypatch, case):
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 4)
    w = watch(tmp_path)
    produced = []

    class Sequence:
        def __len__(self):
            return {"growing": 2, "shrinking": 4, "empty": 0}[case]

        def __iter__(self):
            for i in range(2 if case == "shrinking" else 50):
                produced.append(i)
                yield ordinary()[0]

    values = iter(Sequence()) if case == "unsized" else Sequence()
    w._put_sweep(values)
    s = w.status()
    if case in ("unsized", "growing"):
        assert not w.rest and s["sweep_pending_observations"] == 0
        assert s["sweep_dropped"] == s["sweep_unknown_dropped"] == 1
        assert s["sweep_observations_dropped"] == len(produced) == (5 if case == "unsized" else 3)
    else:
        assert s["sweep_dropped"] == 0
        assert s["sweep_pending_observations"] == (2 if case == "shrinking" else 0)
    w.stop()


@pytest.mark.parametrize("failure", ["iterate", "append", "ledger"])
def test_failed_snapshot_or_publication_releases_all_weight(tmp_path, monkeypatch, failure):
    w = watch(tmp_path)

    class Broken:
        def __len__(self):
            return 3

        def __iter__(self):
            yield ordinary()[0]
            raise ValueError("synthetic iteration error")

    class BrokenQueue(deque):
        def append(self, item):
            raise MemoryError("synthetic append failure")

    class BrokenLedger(dict):
        def __setitem__(self, key, value):
            raise MemoryError("synthetic ledger failure")

    if failure == "append":
        w.rest = BrokenQueue()
    elif failure == "ledger":
        w._sweep_weights = BrokenLedger()
    with pytest.raises((ValueError, MemoryError)):
        w._put_sweep(Broken() if failure == "iterate" else ordinary(3))
    assert not w.rest and not w._sweep_weights
    assert w.status()["sweep_pending_observations"] == 0
    assert w.status()["sweep_dropped"] == 1
    w.stop()


def test_full_item_queue_is_counted_separately_and_accepted_metadata_is_unchanged(tmp_path):
    w = watch(tmp_path)
    original = ordinary(2)
    original[0].update(observed_at=123.5, position_unknown=True, node="synthetic-node")
    w._put_sweep(original)
    copied = w.rest[0][1]
    assert copied == original and copied is not original and copied[0] is original[0]
    w.rest.extend(("ignored", None) for _ in range(drive_watch.QUEUE_LIMIT - 1))
    w._put_sweep(original)
    assert w.status()["sweep_dropped"] == 1
    assert w.status()["sweep_observations_dropped"] == 2
    # Consume without dispatching synthetic queue fillers.
    monkey = lambda item: None
    w._process = monkey
    w.stop()
    assert w.status()["sweep_pending_observations"] == 0


def test_accepted_whole_sweep_keeps_compound_input_order(tmp_path, monkeypatch):
    w = watch(tmp_path)
    source = ordinary(7)
    seen = []
    monkeypatch.setattr(w._conflicts, "observe", lambda payload, now: seen.append(payload) or [])
    w.offer_wifi(source)
    w.drain()
    assert seen == [source]
    assert w.status()["sweep_dropped"] == 0
    w.stop()


def test_completed_snapshot_is_released_before_storage_flush_and_new_admission(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 4)
    monkeypatch.setattr(drive_watch, "WRITE_BATCH", 1)
    w = watch(tmp_path)

    class Observation(dict):
        pass

    rows = [Observation(index=i) for i in range(4)]
    refs = [weakref.ref(row) for row in rows]
    w._put_sweep(rows)
    del rows
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(w, "_process", lambda item: None)

    def flush():
        entered.set()
        assert release.wait(3)

    monkeypatch.setattr(w, "_flush_records", flush)
    worker = threading.Thread(target=w.drain)
    worker.start()
    try:
        assert entered.wait(2)
        assert w.status()["sweep_pending_observations"] == 0
        assert not any(ref() is not None for ref in refs)
        w._put_sweep(ordinary(4))
        assert w.status()["sweep_pending_observations"] == 4
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive()
    w.stop()
    assert w.status()["sweep_pending_observations"] == 0


def test_snapshot_finalizer_sees_reservation_but_no_stale_ledger_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "SWEEP_OBSERVATION_LIMIT", 1)
    w = watch(tmp_path)
    seen = []

    class Observation(dict):
        def __del__(self):
            seen.append((w.status()["sweep_pending_observations"], len(w._sweep_weights)))
            # Reentrant admission must never replace the old tuple's ledger entry.
            w._put_sweep([{}])

    w._put_sweep([Observation()])
    monkeypatch.setattr(w, "_process", lambda item: None)
    w.drain()
    assert seen == [(1, 0)]
    assert w.status()["sweep_dropped"] == 1
    assert w.status()["sweep_pending_observations"] == 0 and not w._sweep_weights
    w._put_sweep([{}])
    assert len(w._sweep_weights) == 1
    w.stop()
