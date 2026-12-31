"""Independent aircraft-wire and lifetime checks; no hardware or GPS access."""

import itertools

import pytest

from quartermaster.nodes.aircraft import MAX_AIRCRAFT, MAX_SOURCES, Store, eligible, parse_record
from quartermaster.nodes.observation_timing import SourceClock

SOURCE = "aabbccddeeff"
BOOT = "12345678"


def clock():
    counter = itertools.count(1)
    result = SourceClock(lambda: "%016x" % next(counter))
    result.reset((1, 1), 999.0, SOURCE)
    return result


def probe(sourceclock, now, uptime, boot=BOOT):
    request = sourceclock.request(now)
    assert request is not None
    session, token = request
    sourceclock.sent(session, token, now)
    return sourceclock.receive(["T", "1", session, token, boot, "%08x" % uptime], now + .02)


def ready():
    result = clock()
    assert probe(result, 1000, 1000000)
    assert probe(result, 1002, 1002000)
    return result


def fields(sourceclock=None, *, seq=1, observed=1002100, position=1002050, code="abcdef"):
    return ["D", str(seq), "1", sourceclock.session if sourceclock else "0123456789abcdef",
            BOOT, "%08x" % observed, "%08x" % position, code, "3",
            "510000000", "-1000000", "12000", "1234", "2345", "-640",
            "54455354313233", "42"]


def offer(store, sourceclock, *, source=SOURCE, now=1002.3, **kwargs):
    record = parse_record(fields(sourceclock, **kwargs))
    assert record is not None
    return store.offer(source, record, sourceclock, now)


@pytest.mark.parametrize("index,value", [
    (0, "A"), (0, "W"), (1, "-1"), (1, "4294967296"), (1, "01"), (1, "1.0"),
    (2, "2"), (3, "0" * 16), (3, "ABCDEF0123456789"), (3, "f" * 17),
    (4, "0" * 8), (4, "ABCDEFGH"), (5, "0" * 9), (6, ""),
    (7, "abcde"), (7, "~abcde"), (8, "10"), (8, "6"), (8, "a"), (8, "c"),
    (9, "900000001"), (9, "-900000001"), (9, "nan"), (9, "1e5"),
    (10, "1800000001"), (10, "-1800000001"), (11, "-2001"), (11, "100001"),
    (12, "20001"), (12, "-1"), (13, "3600"), (14, "-20001"), (14, "20001"),
    (15, "41" * 9), (15, "0a"), (15, "7f"), (15, "80"), (15, "GG"),
    (16, "-1"), (16, "4294967296"), (16, "9" * 1000),
])
def test_malformed_aircraft_fields_are_rejected(index, value):
    row = fields()
    row[index] = value
    assert parse_record(row) is None


@pytest.mark.parametrize("value", [None, {}, "", b"D", [], fields()[:-1], fields() + ["0"]])
def test_atomic_record_shape_is_required(value):
    assert parse_record(value) is None


def test_every_field_requires_wire_text_and_never_coerces_objects():
    for index in range(17):
        for value in (None, 1, True, b"1"):
            row = fields()
            row[index] = value
            assert parse_record(row) is None


def test_only_confirmed_optional_values_are_reported_and_no_rf_metadata_is_invented():
    row = fields()
    row[6], row[8], row[9], row[10], row[11] = "", "0", "", "", ""
    row[12:16] = [""] * 4
    parsed = parse_record(row)
    assert parsed["position"] is None
    assert parsed["report"] == {"hex": "abcdef", "type": "adsb_icao", "messages": 42}
    row[8] = "8"
    assert parse_record(row)["report"]["alt_baro"] == "ground"
    for index in (6, 9, 10, 11):
        bad = list(row)
        bad[index] = "0"
        assert parse_record(bad) is None


def test_printable_callsign_delimiters_are_data_and_edge_positions_are_retained():
    row = fields()
    row[7], row[9], row[10], row[15] = "000000", "-900000000", "1800000000", "2c2a4020237e217e"
    report = parse_record(row)["report"]
    assert report["flight"] == ",*@ #~!~"
    assert report["lat"] == -90 and report["lon"] == 180 and report["hex"] == "000000"
    row[7] = "FFFFFF"
    assert parse_record(row)["report"]["hex"] == "ffffff"


def test_wrapped_position_time_is_valid_but_future_or_ambiguous_time_is_not():
    assert parse_record(fields(observed=3, position=0xfffffffa)) is not None
    assert parse_record(fields(observed=3, position=3)) is not None
    assert parse_record(fields(observed=3, position=4)) is None
    assert parse_record(fields(observed=0, position=0x80000000)) is None


@pytest.mark.parametrize("capability", ["wifi24", "wifi5", "wifi6", "ble"])
def test_aircraft_leaf_must_not_advertise_scanning_work(capability):
    hello = {"protocol": "1", "board": "adsbee-s3", "capabilities": ["adsb1", "obsclock1", "espnow"]}
    assert eligible(hello)
    hello["capabilities"].append(capability)
    assert not eligible(hello)


def test_unconfirmed_source_does_not_create_cache_or_source_state():
    sourceclock, store = clock(), Store()
    assert not offer(store, sourceclock)
    assert probe(sourceclock, 1000, 1000000)
    assert not offer(store, sourceclock)
    assert not store.rows and not store.sources
    assert probe(sourceclock, 1002, 1002000)
    assert offer(store, sourceclock)
    report = store.snapshot(1002.3)["aircraft"][0]
    assert report["seen_pos"] > report["seen"] > 0
    assert not {"rssi", "signal", "receiver_lat", "receiver_lon", "freq", "channel"}.intersection(report)


@pytest.mark.parametrize("change", ["future", "pre-session", "old-session", "wrong-boot", "expired-anchor"])
def test_ineligible_observation_timing_cannot_refresh_aircraft(change):
    sourceclock, store = ready(), Store()
    assert offer(store, sourceclock)
    before = store.snapshot(1002.3)
    row = fields(sourceclock, seq=2)
    now = 1002.3
    if change == "future":
        row[5] = "%08x" % 1005000
    elif change == "pre-session":
        row[5] = row[6] = "%08x" % 999999
    elif change == "old-session":
        row[3] = "ffffffffffffffff"
    elif change == "wrong-boot":
        row[4] = "ffffffff"
    else:
        now = 1008
    assert not store.offer(SOURCE, parse_record(row), sourceclock, now)
    assert store.snapshot(1002.3) == before


def test_old_position_is_omitted_without_borrowing_observation_or_host_gps_time():
    sourceclock, store = ready(), Store()
    assert offer(store, sourceclock, position=999990)
    report = store.snapshot(1002.3)["aircraft"][0]
    assert "lat" not in report and "lon" not in report and "seen_pos" not in report
    assert report["seen"] > 0 and report["messages"] == 42


def test_sequence_wrap_is_forward_but_duplicates_reorder_and_half_range_do_not_refresh():
    sourceclock, store = ready(), Store()
    assert offer(store, sourceclock, seq=0xfffffffe)
    assert offer(store, sourceclock, seq=0xffffffff)
    assert offer(store, sourceclock, seq=0)
    before = store.snapshot(1002.5)
    for sequence in (0, 0xffffffff, 0xfffffffd, 0x80000000):
        assert not offer(store, sourceclock, seq=sequence, now=1002.5)
        assert store.snapshot(1002.5) == before


def test_repeated_source_times_keep_their_age_after_clock_refinement():
    sourceclock, store = ready(), Store()
    assert offer(store, sourceclock)
    original = store.snapshot(1002.3)["aircraft"][0]
    assert probe(sourceclock, 1004, 1004000)
    assert offer(store, sourceclock, seq=2, now=1004.3)
    repeated = store.snapshot(1004.3)["aircraft"][0]
    assert repeated["seen"] == pytest.approx(original["seen"] + 2)
    assert repeated["seen_pos"] == pytest.approx(original["seen_pos"] + 2)
    assert store.snapshot(1063)["aircraft"] == []


def test_observation_reordering_does_not_replace_position_or_counters():
    sourceclock, store = ready(), Store()
    assert offer(store, sourceclock)
    before = store.snapshot(1002.3)
    assert not offer(store, sourceclock, seq=2, observed=1002099)
    assert store.snapshot(1002.3) == before


def test_new_session_retires_old_source_rows_and_old_packet_cannot_revive_them():
    sourceclock, store = ready(), Store()
    assert offer(store, sourceclock)
    old = parse_record(fields(sourceclock, seq=99))
    sourceclock.reset((2, 1), 1004, SOURCE)
    assert probe(sourceclock, 1004.1, 1004100)
    assert probe(sourceclock, 1006.1, 1006100)
    assert offer(store, sourceclock, observed=1006200, position=1006150, now=1006.4, code="123456")
    assert not store.offer(SOURCE, old, sourceclock, 1006.4)
    assert [row["hex"] for row in store.snapshot(1006.4)["aircraft"]] == ["123456"]


def test_cache_and_source_population_remain_bounded_under_unique_aircraft_flood():
    sourceclock, store = ready(), Store()
    for index in range(MAX_AIRCRAFT * 4):
        assert offer(store, sourceclock, seq=index, code="%06x" % index)
    assert len(store.rows) == MAX_AIRCRAFT
    assert len(store.snapshot(1002.3)["aircraft"]) == MAX_AIRCRAFT
    assert store.dropped == MAX_AIRCRAFT * 3
    store.clear()
    for index in range(MAX_SOURCES):
        assert offer(store, sourceclock, source="%012x" % index, code="%06x" % index)
    assert not offer(store, sourceclock, source="%012x" % MAX_SOURCES)
    assert len(store.sources) == MAX_SOURCES and len(store.rows) == MAX_SOURCES
    store.retain(["%012x" % 0])
    assert len(store.sources) == len(store.rows) == 1
    store.drop("%012x" % 0)
    assert not store.sources and not store.rows


def test_same_aircraft_merges_newest_source_and_snapshot_is_detached():
    sourceclock, store = ready(), Store()
    assert offer(store, sourceclock)
    assert offer(store, sourceclock, source="000000000001", observed=1002200, now=1002.4)
    snapshot = store.snapshot(1002.4)
    assert len(snapshot["aircraft"]) == 1
    assert snapshot["aircraft"][0]["source"] == "000000000001"
    snapshot["aircraft"][0]["lat"] = 0
    assert store.snapshot(1002.4)["aircraft"][0]["lat"] == 51
    store.drop("000000000001")
    assert store.snapshot(1002.4)["aircraft"][0]["source"] == SOURCE


@pytest.mark.parametrize("now", [float("nan"), float("inf"), float("-inf"), True, "1002.3"])
def test_nonfinite_or_non_numeric_arrival_cannot_change_store(now):
    sourceclock, store = ready(), Store()
    assert not store.offer(SOURCE, parse_record(fields(sourceclock)), sourceclock, now)
    assert not store.rows and not store.sources
