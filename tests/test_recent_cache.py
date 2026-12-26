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
    assert tracker.devices.looked == 0 and [d.mac for d in rare] == ["rare"]
    tracker.devices.looked = 0
    assert tracker.recent(8, [BLE, BLE]) == rare and tracker.devices.looked == 0
    first = tracker.recent(8)
    assert [d.mac for d in first] == [str(i) for i in range(8)]
    assert tracker.devices.looked == 0
    tracker.devices.looked = 0
    first.clear()
    assert len(tracker.recent(8)) == 8 and tracker.devices.looked == 0
    tracker.observe(WIFI, "2999", -40, 3)
    assert tracker.recent(1)[0].mac == "2999" and tracker.devices.looked == 0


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


def test_cold_query_sort_allows_observations_and_does_not_cache_stale_membership(monkeypatch):
    from quartermaster.logbook import tracker as module

    tracker = Tracker()
    tracker.observe(WIFI, "old", -60, 1)
    observed = threading.Event()

    def observe():
        tracker.observe(WIFI, "new", -60, 2)
        observed.set()

    worker = threading.Thread(target=observe)

    nsmallest = module.heapq.nsmallest

    def during_sort(*args, **kwargs):
        if worker.ident is None:
            worker.start()
            assert observed.wait(2), "Sorting held the observation lock"
        return nsmallest(*args, **kwargs)

    monkeypatch.setattr(module.heapq, "nsmallest", during_sort)
    try:
        assert [d.mac for d in tracker.recent(1)] == ["old"]
        assert not tracker._recent_cache
        assert [d.mac for d in tracker.recent(1)] == ["new"]
    finally:
        if worker.ident is not None:
            worker.join(3)
    assert not worker.is_alive()


class NoWholeWalk(dict):
    def values(self):
        raise AssertionError("Visible recent rows walked the complete tracker")


def test_rare_kind_stays_bounded_during_continuous_unrelated_observations():
    tracker = Tracker()
    rare, _, _ = tracker.observe(BLE, "rare", -60, 1)
    for index in range(30_000):
        tracker.observe(WIFI, str(index), -60, index + 2)
    tracker.devices = NoWholeWalk(tracker.devices)
    for index in range(100):
        tracker.observe(WIFI, str(index), -40, 40_000 + index)
        assert tracker.recent(8, (BLE,)) == [rare]
        assert len(tracker.recent(8)) == 8
        assert tracker.recent(8, ()) == []
    assert sum(map(len, tracker._recent_rows.values())) <= 3 * 64
    assert len(tracker._recent_members) == sum(map(len, tracker._recent_rows.values()))


def test_large_timestamp_tie_is_bounded_on_first_frame_and_after_updates():
    tracker = Tracker()
    for index in range(30_000):
        tracker.observe(WIFI, str(index), -60, 2)
    tracker.devices = NoWholeWalk(tracker.devices)
    assert [d.mac for d in tracker.recent(8)] == [str(i) for i in range(8)]
    tracker.observe(WIFI, "29999", -40, 3)
    assert [d.mac for d in tracker.recent(8)] == ["29999"] + [str(i) for i in range(7)]
    tracker.observe(WIFI, "20000", -40, 2, time_span=True)
    assert [d.mac for d in tracker.recent(8)] == ["29999"] + [str(i) for i in range(7)]


def test_backwards_timestamp_refills_excluded_candidates_and_preserves_stable_ties():
    tracker = Tracker()
    for index in range(100):
        tracker.observe(WIFI, str(index), -60, index)
    tracker.observe(WIFI, "99", -60, -1)
    assert WIFI in tracker._recent_dirty
    assert [d.mac for d in tracker.recent(64)] == [str(i) for i in range(98, 34, -1)]
    assert not tracker._recent_dirty
    tracker.observe(WIFI, "0", -60, 98)
    assert [d.mac for d in tracker.recent(2)] == ["0", "98"]
    tracker.observe(WIFI, "0", -50, 1, time_span=True)
    assert [d.mac for d in tracker.recent(2)] == ["0", "98"]


def test_forgetting_indexed_tie_members_refills_and_releases_old_candidates():
    tracker = Tracker()
    for index in range(100):
        tracker.observe(WIFI, str(index), -60, 1)
    first = weakref.ref(tracker.devices[(WIFI, "0")])
    gone = tracker.forget(80, 2)
    assert len(gone) == 36
    assert WIFI in tracker._recent_dirty
    del gone
    gc.collect()
    assert first() is None
    assert [d.mac for d in tracker.recent(64)] == [str(i) for i in range(36, 100)]
    assert not tracker._recent_dirty
    assert len(tracker._recent_members) == 64
    tracker.forget(0, 2)
    assert not tracker._recent_members
    assert not any(tracker._recent_rows.values())
    assert tracker.recent(8) == []


def test_unknown_kinds_and_large_queries_keep_their_complete_result():
    tracker = Tracker()
    for index in range(100):
        tracker.observe("CUSTOM" if index % 3 == 0 else WIFI, str(index), -60, index)
    for limit in (1, 8, 64, 65, 1000):
        for kinds in (None, ("CUSTOM",), (WIFI,), (WIFI, "CUSTOM")):
            expected = sorted((d for d in tracker.devices.values() if kinds is None or d.kind in kinds),
                              key=lambda d: (-d.last_seen, d.order))[:limit]
            assert tracker.recent(limit, kinds) == expected


def test_refill_does_not_publish_candidates_from_before_a_concurrent_observation(monkeypatch):
    from quartermaster.logbook import tracker as module

    tracker = Tracker()
    for index in range(100):
        tracker.observe(WIFI, str(index), -60, index)
    tracker.observe(WIFI, "99", -60, -1)
    assert WIFI in tracker._recent_dirty
    observed = threading.Event()

    def observe():
        tracker.observe(WIFI, "new", -60, 101)
        observed.set()

    worker = threading.Thread(target=observe)
    nsmallest = module.heapq.nsmallest

    def during_refill(*args, **kwargs):
        if worker.ident is None:
            worker.start()
            assert observed.wait(2), "Refill sorting held the observation lock"
        return nsmallest(*args, **kwargs)

    monkeypatch.setattr(module.heapq, "nsmallest", during_refill)
    try:
        assert [d.mac for d in tracker.recent(1)] == ["98"]
        assert WIFI in tracker._recent_dirty
        assert not tracker._recent_cache
        assert [d.mac for d in tracker.recent(1)] == ["new"]
        assert not tracker._recent_dirty
    finally:
        if worker.ident is not None:
            worker.join(3)
    assert not worker.is_alive()
