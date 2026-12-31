import gc
import sys
import weakref

import pytest

from quartermaster.logbook.tracker import BLE, WIFI, Tracker


NOW = 1800000000
FIX = {"valid": True, "latitude": 35.0, "longitude": -110.0, "accuracy": 5.0}


class DecodedAddress(str):
    """A decoded scan address whose lifetime can be checked without a heap profiler."""


class Coordinate(float):
    pass


@pytest.mark.parametrize("extremes", [False, True])
def test_repeated_sightings_release_duplicate_addresses_without_changing_recency(extremes):
    tracker = Tracker(extremes=extremes)
    first, _, _ = tracker.observe(WIFI, "02:00:00:00:00:01", -60, NOW, FIX, name="First")
    tracker.observe(BLE, "02:00:00:00:00:02", -65, NOW + 1, FIX)
    latest_address = DecodedAddress(first.mac)
    decoded = weakref.ref(latest_address)
    same, new, reason = tracker.observe(WIFI, latest_address, -60, NOW + 2, FIX)
    del latest_address
    gc.collect()

    assert decoded() is None, "The original address already owns this device's identity"
    assert same is first and not new and reason is None
    assert first.sightings == 2 and first.name == "First"
    assert list(tracker.devices)[-1] == (WIFI, first.mac)
    assert tracker.summary()["wifi"] == 1 and tracker.summary()["ble"] == 1


def test_extrema_release_coordinates_once_no_retained_endpoint_uses_them():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    latitude = Coordinate(35.0)
    old_coordinate = weakref.ref(latitude)
    first_fix = dict(FIX, latitude=latitude)
    device, _, reason = tracker.observe(WIFI, "02:00:00:00:00:01", -70, NOW, first_fix)
    assert reason == "new"
    # Both replacements are below the immediate four-dB logging threshold.
    # Draining pending endpoints must release the superseded location too.
    assert tracker.observe(WIFI, device.mac, -67, NOW + 1, FIX)[2] is None
    assert tracker.observe(WIFI, device.mac, -73, NOW + 2, FIX)[2] is None
    assert [point[0] for _, point in tracker.take_extremes()] == [-67, -73]
    del first_fix, latitude
    gc.collect()

    assert old_coordinate() is None, "Extrema do not use a separate movement-log location"
    assert tracker.kept == 2 and tracker.log_rows(device) == 2
    assert [point[0] for point in device.part.chosen()] == [-67, -73]
    assert tracker.take_extremes() == []


def test_empty_pending_extrema_do_not_retain_the_peak_batch_allocation():
    tracker = Tracker(extremes=True)
    for index in range(3000):
        address = "02:00:00:%02X:%02X:%02X" % (index >> 16, index >> 8 & 255, index & 255)
        tracker.observe(WIFI, address, -60, NOW, FIX)
        tracker.observe(WIFI, address, -59, NOW + 1, FIX)

    assert tracker.take_extremes(idle_before=NOW) == []
    assert len(tracker.take_extremes(idle_before=NOW + 1)) == 3000
    assert tracker.kept == 6000
    assert not tracker._fresh
    assert sys.getsizeof(tracker._fresh) < 4096, "An empty pending batch must release its peak hash table"

    # Draining a large batch must still allow a later observation to be handed
    # out once, with the original device and accumulated per-part count.
    device, new, reason = tracker.observe(WIFI, "02:00:00:00:00:00", -58, NOW + 2, FIX)
    assert not new and reason is None
    assert tracker.take_extremes() == [(device, device.ends.best)]
    assert tracker.take_extremes() == [] and tracker.kept == 6000


def test_track_rows_still_relog_after_movement_and_elapsed_time():
    tracker = Tracker(relog_seconds=30, relog_meters=25, extremes=False)
    device, _, reason = tracker.observe(WIFI, "02:00:00:00:00:01", -60, NOW, FIX)
    assert reason == "new"
    farther = dict(FIX, latitude=35.001)
    assert tracker.observe(WIFI, device.mac, -60, NOW + 29, farther)[2] is None
    assert tracker.observe(WIFI, device.mac, -60, NOW + 30, farther)[2] == "moved"
    assert tracker.observe(WIFI, device.mac, -60, NOW + 60, farther)[2] is None
    assert tracker.log_rows(device) == 2
