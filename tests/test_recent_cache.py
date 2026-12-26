"""Repeated display frames must not rescan an unchanged large tracker."""
import gc
import threading
import weakref

from quartermaster.logbook.tracker import BLE, WIFI, RECENT_CACHE_QUERIES, Tracker
from tests.test_core import Walked


def test_repeated_rare_kind_and_timestamp_tie_queries_reuse_the_current_result():
    tracker = Tracker()
    tracker.observe(BLE, "rare", -60, 1)
    for index in range(3000):
        tracker.observe(WIFI, str(index), -60, 2)
    tracker.devices = Walked(tracker.devices)
    rare = tracker.recent(8, (BLE,))
    assert tracker.devices.looked == 3001 and [d.mac for d in rare] == ["rare"]
    tracker.devices.looked = 0
    assert tracker.recent(8, [BLE, BLE]) == rare and tracker.devices.looked == 0
    first = tracker.recent(8)
    assert [d.mac for d in first] == [str(i) for i in range(8)]
    assert tracker.devices.looked == 3001
    tracker.devices.looked = 0
    first.clear()
    assert len(tracker.recent(8)) == 8 and tracker.devices.looked == 0
    tracker.observe(WIFI, "2999", -40, 3)
    assert tracker.recent(1)[0].mac == "2999" and tracker.devices.looked > 0


def test_forgetting_clears_cached_references_and_reappearance_uses_new_visit():
    tracker = Tracker()
    device, _, _ = tracker.observe(WIFI, "old", -60, 1)
    old = weakref.ref(device)
    assert tracker.recent(1) == [device]
    del device
    tracker.forget(0, 2)
    gc.collect()
    assert old() is None and tracker.recent(1) == []
    device, _, _ = tracker.observe(WIFI, "old", -70, 3)
    assert device.order == 1 and tracker.recent(1) == [device]


def test_large_queries_remain_complete_and_cache_storage_is_bounded():
    tracker = Tracker()
    for index in range(200):
        tracker.observe(WIFI, str(index), -60, index)
    for limit in range(1, 100):
        assert len(tracker.recent(limit)) == limit
        assert len(tracker._recent_cache) <= RECENT_CACHE_QUERIES
        assert all(len(rows) <= 64 for rows in tracker._recent_cache.values())
    assert len(tracker.recent(1000)) == 200


def test_late_observations_and_query_eviction_match_full_order():
    tracker = Tracker()
    for index in range(100):
        tracker.observe(BLE if index % 3 == 0 else WIFI, str(index), -60, index, time_span=True)

    def check():
        for kinds in (None, (BLE,), (WIFI,), (WIFI, BLE), ()):
            for limit in (1, 8, 20):
                expected = sorted((d for d in tracker.devices.values() if kinds is None or d.kind in kinds),
                                  key=lambda d: (-d.last_seen, d.order))[:limit]
                assert tracker.recent(limit, kinds) == expected
                assert tracker.recent(limit, kinds) == expected

    check()
    tracker.observe(BLE, "99", -50, 2, time_span=True)
    check()
    tracker.observe(BLE, "99", -50, 101, time_span=True)
    check()


def test_cold_query_sort_allows_observations_and_does_not_cache_stale_membership():
    tracker = Tracker()
    old, _, _ = tracker.observe(WIFI, "old", -60, 1)
    observed = threading.Event()

    def observe():
        tracker.observe(WIFI, "new", -60, 2)
        observed.set()

    worker = threading.Thread(target=observe)

    class DuringSort:
        def __getattr__(self, name):
            return getattr(old, name)

        @property
        def order(self):
            worker.start()
            assert observed.wait(2), "Sorting held the observation lock"
            return old.order

    tracker.devices[(WIFI, "old")] = DuringSort()
    try:
        assert [d.mac for d in tracker.recent(1)] == ["old"]
        assert not tracker._recent_cache
        assert [d.mac for d in tracker.recent(1)] == ["new"]
    finally:
        if worker.ident is not None:
            worker.join(3)
    assert not worker.is_alive()
