"""Open-journal reset bookkeeping must follow retained visits, not lifetime traffic."""

import gc
import weakref

from quartermaster.logbook.tracker import BLE, WIFI, Tracker


FIX = {"valid": True, "latitude": 35.0, "longitude": -110.0, "accuracy": 5.0}


def observe(tracker, index, stamp, rssi=-60):
    return tracker.observe(BLE if index % 5 == 0 else WIFI, "%012X" % index, rssi, stamp,
                           FIX, name="Synthetic receiver %d" % index)[0]


def test_120k_retired_visits_reuse_reset_slots_and_preserve_open_part_endpoints():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    for visit in range(120_000):
        device = observe(tracker, visit % 100, visit)
        assert tracker.forget_selected([device]) == [device]
        del device
    gc.collect()
    assert not tracker.devices
    assert tracker.made == 120_000
    assert tracker.summary()["wifi"] == 96_000 and tracker.summary()["ble"] == 24_000
    assert tracker.kept == 100 and len(tracker._gone) == 100
    assert len(tracker._parted) <= 2, "dead reset handles must not grow with retired visit count"
    assert all(entry is None for entry in tracker._parted)

    returned = [observe(tracker, index, 120_000 + index, -50) for index in range(100)]
    assert all([point[0] for point in device.part.chosen()] == [-50, -60] for device in returned)
    assert sum(tracker.log_rows(device) for device in returned) == tracker.kept == 200
    assert tracker.reset_part() == 200
    assert all(device.part is None and device.part_index is None for device in returned)
    assert not tracker._gone and not tracker._parted


def test_externally_retained_records_are_reset_and_their_slots_are_not_reused_early():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    held = []
    for index in range(100):
        device = observe(tracker, index, index)
        assert tracker.forget_selected([device]) == [device]
        held.append(device)
    assert len(tracker._parted) == 100
    assert len({device.part_index for device in held}) == 100
    assert all(isinstance(entry, weakref.ReferenceType) for entry in tracker._parted)
    for visit in range(2000):
        current = observe(tracker, 101, visit)
        assert current.part_index == 100
        tracker.forget_selected([current])
        del current
    assert len(tracker._parted) == 101
    assert tracker.reset_part() == 101
    assert all(device.part is None and device.part_index is None for device in held)


def test_releasing_old_part_records_cannot_clear_a_new_parts_same_numbered_slot():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    old = observe(tracker, 1, 1)
    tracker.forget_selected([old])
    old_slots = weakref.ref(tracker._parted)
    assert old.part_index == 0
    assert tracker.reset_part() == 1
    new = observe(tracker, 2, 2)
    assert new.part_index == 0
    del old
    gc.collect()
    assert old_slots() is None
    assert tracker._parted[0] is new and new.part is not None
    assert tracker.reset_part() == 1 and new.part is None


def test_reused_slot_belongs_to_the_new_visit_even_when_an_earlier_record_is_held():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    retained = observe(tracker, 1, 1)
    released = observe(tracker, 2, 2)
    tracker.forget_selected([retained, released])
    released_index = released.part_index
    reference = weakref.ref(released)
    del released
    gc.collect()
    assert reference() is None
    new_visit = observe(tracker, 2, 3, -40)
    assert new_visit.part_index == released_index
    assert retained.part_index != new_visit.part_index and retained.part is not None
    assert tracker.kept == 3
    assert tracker.reset_part() == 3
    assert retained.part is None and new_visit.part is None


def test_full_tracks_do_not_allocate_part_reset_slots():
    tracker = Tracker(extremes=False)
    for index in range(1000):
        device = observe(tracker, index, index)
        tracker.forget_selected([device])
    assert not tracker._parted and not tracker._gone
    assert tracker.summary()["wifi"] == 800 and tracker.summary()["ble"] == 200
