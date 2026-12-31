"""Full cached BLE snapshots must not become new receptions after FIFO eviction."""

from copy import deepcopy
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from quartermaster.radio.ble import BleScanner, SnapshotObservations, _DeviceRecords, fresh_observation


ADAPTER = "/org/bluez/hci0"


def item(number, **fields):
    raw = (0x020000000000 + number).to_bytes(6, "big")
    return dict(address=":".join("%02X" % byte for byte in raw), rssi=-60, **fields)


class Records:
    complete = False

    def __init__(self, values):
        self.values = values

    def __iter__(self):
        yield from self.values
        self.complete = True


def consume(cache, values):
    records = Records(values)
    with cache.snapshot(records):
        return [record for record in records if fresh_observation(record, cache)]


@pytest.mark.parametrize("size", [20000, 20001, 24000])
def test_large_ordered_cache_stays_quiet_and_changed_evidence_is_not_lost(size):
    cache = SnapshotObservations()
    assert len(consume(cache, (item(i) for i in range(size)))) == size
    assert consume(cache, (item(i) for i in range(size))) == []
    assert consume(cache, (item(i) for i in reversed(range(size)))) == []
    # A changed payload at an unchanged signal is still a new observation.
    changed = item(size // 2, manufacturer={65534: b"later evidence"})
    assert consume(cache, (changed if i == size // 2 else item(i) for i in range(size))) == [changed]
    assert len(cache) == size
    assert len(cache._block) == size * 24
    assert cache._keys.itemsize * len(cache._keys) == size * 8
    assert cache._updates is None and cache._seen is None


@pytest.mark.parametrize("field,value", [
    ("name", "new name"), ("manufacturer", {1: b"new"}), ("service_data", {"180f": b"new"}),
    ("uuids", ["180f"]), ("raw_ad", b"new"), ("tx_power", -2), ("appearance", 2),
    ("address_type", 0), ("classic", True), ("rssi", -59),
])
def test_fingerprint_preserves_each_existing_evidence_field(field, value):
    cache, first = SnapshotObservations(), item(1)
    consume(cache, [first])
    changed = dict(first, **{field: value})
    assert consume(cache, [changed]) == [changed]
    assert consume(cache, [deepcopy(changed)]) == []


def test_disappeared_address_retires_only_after_complete_snapshot():
    cache = SnapshotObservations()
    consume(cache, [item(1), item(2)])
    records = Records([item(1), item(2)])
    with cache.snapshot(records):
        assert not fresh_observation(next(iter(records)), cache)
    assert len(cache) == 2
    assert consume(cache, [item(1), item(2)]) == []
    assert consume(cache, [item(1)]) == []
    assert len(cache) == 1
    assert consume(cache, [item(1), item(2)]) == [item(2)]
    assert consume(cache, []) == [] and len(cache) == 0


def test_failed_consumer_keeps_prior_and_already_observed_changed_entries():
    cache = SnapshotObservations()
    consume(cache, [item(1), item(2)])
    changed = dict(item(1), rssi=-50)
    records = Records([changed])
    with pytest.raises(RuntimeError, match="consumer"):
        with cache.snapshot(records):
            assert [fresh_observation(record, cache) for record in records] == [True]
            raise RuntimeError("consumer")
    assert consume(cache, [changed, item(2)]) == []


def test_bad_bluez_record_does_not_erase_unread_prior_fingerprint(monkeypatch):
    cache = SnapshotObservations()
    consume(cache, [item(1), item(2)])
    objects = {
        ADAPTER + "/one": {"org.bluez.Device1": {"Address": item(1)["address"], "RSSI": "bad"}},
        ADAPTER + "/two": {"org.bluez.Device1": {"Address": item(2)["address"], "RSSI": -60}},
    }
    monkeypatch.setattr("quartermaster.radio.ble.faults.note", lambda _: None)
    records = _DeviceRecords(objects, ADAPTER, BleScanner._record)
    with cache.snapshot(records):
        assert [fresh_observation(record, cache) for record in records] == [False]
    assert not records.complete
    assert consume(cache, [item(1), item(2)]) == []


def test_duplicate_address_in_one_snapshot_uses_last_observation():
    cache, first = SnapshotObservations(), item(1)
    second = dict(first, manufacturer={1: b"later"})
    assert consume(cache, [first, first, second, second]) == [first, second]
    assert consume(cache, [second]) == []
    assert consume(cache, [first]) == [first]


def test_clear_rearms_observations_after_waiting_for_gps():
    cache = SnapshotObservations()
    consume(cache, [item(1), item(2)])
    cache.clear()
    assert len(consume(cache, [item(1), item(2)])) == 2


def test_unusual_numeric_values_are_not_rounded_or_lost():
    cache, normal = SnapshotObservations(), item(1)
    consume(cache, [normal])
    equivalent = dict(normal, rssi=-60.0)
    assert consume(cache, [equivalent]) == []
    large = dict(normal, rssi=2 ** 80)
    assert consume(cache, [large]) == [large]
    assert consume(cache, [large]) == []
    assert consume(cache, [normal]) == [normal]
    assert consume(cache, [normal]) == []


def test_actual_scanner_full_cache_has_no_repeat_cliff():
    size, cache = 20001, SnapshotObservations()
    scanner = BleScanner()
    scanner.started, scanner.adapter_path = True, ADAPTER
    scanner.dbus = SimpleNamespace(exceptions=SimpleNamespace(DBusException=RuntimeError))

    def objects(**kwargs):
        assert kwargs == {"byte_arrays": True, "timeout": 4}
        snapshot = {ADAPTER: {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}}}
        for number in range(size):
            snapshot[ADAPTER + "/dev_" + str(number)] = {
                "org.bluez.Device1": {"Address": item(number)["address"], "RSSI": -60}}
        return snapshot

    scanner.manager = SimpleNamespace(GetManagedObjects=objects)
    totals = []
    for _ in range(3):
        records = scanner.iter_scan()
        with cache.snapshot(records):
            totals.append(sum(fresh_observation(record, cache) for record in records))
    assert totals == [size, 0, 0]


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
def test_live_loops_preserve_cache_across_scan_failure(mode):
    from quartermaster.modes.engine import Wardrive
    from quartermaster.modes.recon_engine import Recon
    from quartermaster.radio.ble import ScanUnavailable

    totals, calls = [], []

    class Session:
        polls = 0

        def is_set(self):
            return self.polls == 3

        def wait(self, delay):
            self.polls += 1

    def scan():
        calls.append(True)
        if len(calls) == 2:
            raise ScanUnavailable("temporary failure")
        return Records(item(i) for i in range(20001))

    def batch(records, previous):
        assert isinstance(previous, SnapshotObservations)
        totals.append(sum(fresh_observation(record, previous) for record in records))
        return bool(totals[-1])

    @contextmanager
    def observing(session=None):
        yield True

    session, scanner = Session(), SimpleNamespace(iter_scan=scan, observed=lambda: None)
    target = SimpleNamespace(cfg={}, waiting=False, _ble_sink=batch, _listening=lambda _: None,
                             _observing=observing, _ble_batch=batch, errors={})
    (Wardrive if mode == "wardrive" else Recon)._ble_loop(target, session, scanner)
    assert totals == [20001, 0]
