"""Retired journal rankings preserve exact row selection without retaining GPS tuples."""

from decimal import Decimal
import gc
import random
import weakref

import pytest

from quartermaster.logbook.tracker import Ends, Tracker, WIFI, _PackedPart, _metadata_value, _shared_metadata


FIX = {"valid": True, "latitude": 35.0, "longitude": -110.0, "altMSL": 100.0, "accuracy": 5.0}


def ranks(ends):
    return [(point[0], point[3], point[5]) for point in ends.chosen()]


@pytest.mark.parametrize("seed", range(8))
def test_retired_rankings_match_full_endpoints_through_accuracy_ties_and_revisits(seed):
    rng = random.Random(seed)
    full, packed = Ends(), _PackedPart(Ends())
    for index in range(1000):
        # Include equal times, improving accuracies, unusable edges and unknown
        # accuracy. Coordinates deliberately vary despite identical rankings.
        point = (rng.choice((-110, -93, -92, -80, -60, -40)), rng.uniform(-80, 80),
                 rng.uniform(-170, 170), 1800000000 + rng.randrange(20),
                 rng.uniform(-10, 1000), rng.choice((None, 0.0, 3.0, 25.0, 26.0, 100.0)))
        assert packed.add(point) == full.add(point)
        assert ranks(packed) == ranks(full)
        assert packed.count() == full.count() == len(full.chosen())
        if index % 7 == 0:
            packed.freeze()
            assert isinstance(packed._value, bytes)
            assert ranks(packed) == ranks(full)
            assert len(packed.chosen()) == len(full.chosen())
            assert packed.count() == full.count()


@pytest.mark.parametrize("signal,stamp", [(-60, 2**54 + 1), (Decimal("-60.1"), 1800000000),
                                         (-60, Decimal("1800000000.1"))])
def test_unusual_numeric_rankings_are_not_rounded(signal, stamp):
    full = Ends()
    full.add((signal, 35.0, -110.0, stamp, None, 5.0))
    packed = _PackedPart(full)
    assert packed._value is full
    assert packed.chosen() == full.chosen()


def test_nan_accuracy_keeps_its_original_comparison_identity():
    full = Ends()
    full.add((-60, 35.0, -110.0, 1800000000, None, float("nan")))
    packed = _PackedPart(full)
    assert packed._value is full
    assert packed.chosen() == full.chosen()


def test_retired_and_returning_visits_share_count_state_until_rotation():
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    old = tracker.observe(WIFI, "02:00:00:00:00:01", -60, 1800000000, FIX)[0]
    tracker.forget_selected([old])
    assert isinstance(old.part, _PackedPart)
    assert isinstance(old.part._value, bytes)
    assert tracker.log_rows(old) == tracker.kept == 1
    new = tracker.observe(WIFI, old.mac, -80, 1800000001, FIX)[0]
    assert new is not old and new.part is old.part
    assert tracker.log_rows(old) == tracker.log_rows(new) == tracker.kept == 2
    tracker.forget_selected([new])
    assert isinstance(old.part._value, bytes)
    assert tracker.reset_part() == 2
    assert old.part is None and new.part is None


def test_retired_counts_release_endpoint_coordinates_and_rich_record():
    class Coordinate(float):
        pass

    latitude, longitude = Coordinate(35.0), Coordinate(-110.0)
    lat_ref, lon_ref = weakref.ref(latitude), weakref.ref(longitude)
    fix = dict(FIX, latitude=latitude, longitude=longitude)
    tracker = Tracker(extremes=True, accuracy=lambda item: item["accuracy"])
    device = tracker.observe(WIFI, "02:00:00:00:00:01", -60, 1800000000, fix)[0]
    reference = weakref.ref(device)
    tracker.forget_selected([device])
    del device, fix, latitude, longitude
    gc.collect()
    assert reference() is None and lat_ref() is None and lon_ref() is None
    assert tracker.kept == 1 and len(tracker._gone) == 1
    assert tracker.reset_part() == 1


def test_distinct_equal_ranked_points_do_not_invent_a_second_selected_row():
    first = (-60, 35.0, -110.0, 1800000000, None, 5.0)
    second = (-60, 36.0, -111.0, 1800000000, None, 5.0)
    ends = Ends()
    ends.add(first)
    packed = _PackedPart(ends)
    assert len(packed.chosen()) == 1
    packed.add(second)
    packed.freeze()
    assert len(packed.chosen()) == 1


def test_retired_count_queries_do_not_expand_rankings():
    class NotExpanded(_PackedPart):
        def _expanded(self):
            raise AssertionError("Counting retired rows must not reconstruct their endpoints")

    full = Ends()
    full.add((-60, 35.0, -110.0, 1800000000, None, 5.0))
    full.add((-80, 35.1, -110.1, 1800000001, None, 5.0))
    packed = NotExpanded(full)
    assert isinstance(packed._value, bytes) and packed.count() == 2


def test_repeated_radio_metadata_shares_values_without_changing_record_contents():
    tracker = Tracker(extremes=True)
    _metadata_value.cache_clear()
    first = tracker.observe(WIFI, "02:00:00:00:00:01", -60, 1800000000, FIX,
                            capabilities="".join(("[WPA2-PSK-CCMP]", "[ESS]")), frequency=int("5180"))[0]
    second = tracker.observe(WIFI, "02:00:00:00:00:02", -61, 1800000001, FIX,
                             capabilities="".join(("[WPA2-PSK-CCMP]", "[ESS]")), frequency=int("5180"))[0]
    assert first.capabilities == second.capabilities == "[WPA2-PSK-CCMP][ESS]"
    assert first.capabilities is second.capabilities
    assert first.frequency == second.frequency == 5180
    assert first.frequency is second.frequency


def test_radio_metadata_cache_is_bounded_and_never_truncates_unknown_values():
    _metadata_value.cache_clear()
    for index in range(2000):
        text = "[SYNTHETIC-%d]" % index
        assert _shared_metadata("capabilities", text) == text
    assert _metadata_value.cache_info().currsize == 256
    long_text = "x" * 1000
    assert _shared_metadata("capabilities", long_text) is long_text
    for name, value in (("name", "network-name"), ("frequency", 5180.0), ("frequency", True),
                        ("frequency", 8000), ("capabilities", ["unknown"])):
        assert _shared_metadata(name, value) is value
    assert _metadata_value.cache_info().currsize == 256
