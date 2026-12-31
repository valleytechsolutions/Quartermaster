"""Streaming cached BlueZ observations preserves evidence and releases each snapshot."""

from contextlib import contextmanager
import gc
from types import SimpleNamespace
import weakref

import pytest

from quartermaster.modes.recon_engine import Recon
from quartermaster.radio.ble import BleScanner, ScanUnavailable, fresh_observation


ADAPTER = "/org/bluez/hci0"


class Snapshot(dict):
    pass


def objects():
    return Snapshot({
        ADAPTER: {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}},
        ADAPTER + "/dev_one": {"org.bluez.Device1": {
            "Address": "02:00:00:00:00:01", "RSSI": -60, "Name": "Synthetic one",
            "ManufacturerData": {65534: b"first"}, "UUIDs": ["180f"],
            "ServiceData": {"180f": b"data"}, "Appearance": 1, "TxPower": -1}},
        ADAPTER + "/dev_no_signal": {"org.bluez.Device1": {"Address": "02:00:00:00:00:02"}},
        "/org/bluez/hci1/dev_other": {"org.bluez.Device1": {"RSSI": -40}},
        ADAPTER + "/dev_two": {"org.bluez.Device1": {
            "Address": "02:00:00:00:00:03", "RSSI": -70, "Name": "Synthetic two"}},
    })


def scanner_for(factory=objects):
    snapshots, requests = [], []

    def get(**kwargs):
        requests.append(kwargs)
        snapshot = factory()
        snapshots.append(weakref.ref(snapshot))
        return snapshot

    scanner = BleScanner()
    scanner.started = True
    scanner.adapter_path = ADAPTER
    scanner.manager = SimpleNamespace(GetManagedObjects=get)
    scanner.dbus = SimpleNamespace(exceptions=SimpleNamespace(DBusException=RuntimeError))
    return scanner, snapshots, requests


def test_stream_keeps_record_order_fields_and_evidence_at_equal_signal():
    scanner, _, _ = scanner_for()
    expected = scanner.scan()
    assert isinstance(expected, list)
    assert list(scanner.iter_scan()) == expected
    previous = {}
    assert [fresh_observation(item, previous) for item in expected] == [True, True]
    assert [fresh_observation(item, previous) for item in scanner.iter_scan()] == [False, False]

    def changed():
        snapshot = objects()
        snapshot[ADAPTER + "/dev_one"]["org.bluez.Device1"]["ManufacturerData"] = {65534: b"later"}
        return snapshot

    scanner.manager.GetManagedObjects = lambda **kwargs: changed()
    assert [fresh_observation(item, previous) for item in scanner.iter_scan()] == [True, False]


@pytest.mark.parametrize("consume", ["all", "first", "none"])
def test_snapshot_is_released_when_exhausted_or_cancelled(consume):
    scanner, snapshots, requests = scanner_for()
    seen = scanner.iter_scan()
    assert requests == [{"byte_arrays": True, "timeout": 4}]
    assert snapshots[-1]() is not None
    if consume == "all":
        assert len(list(seen)) == 2
    else:
        if consume == "first":
            assert next(seen)["address"] == "02:00:00:00:00:01"
        seen.close()
    gc.collect()
    # Keep the exhausted/closed iterator alive as a worker local would be.
    assert snapshots[-1]() is None
    assert list(seen) == []


def test_snapshot_is_eager_but_conversion_is_incremental(monkeypatch):
    scanner, _, requests = scanner_for()
    converted = []
    original = scanner._record

    def record(device):
        converted.append(device["Address"])
        return original(device)

    monkeypatch.setattr(scanner, "_record", record)
    seen = scanner.iter_scan()
    assert len(requests) == 1 and converted == []
    scanner.adapter_path = "/org/bluez/hci1"
    assert next(seen)["address"] == "02:00:00:00:00:01"
    assert converted == ["02:00:00:00:00:01"]
    assert [item["address"] for item in seen] == ["02:00:00:00:00:03"]


def test_service_failure_is_raised_before_returning_an_iterator():
    scanner, _, _ = scanner_for()

    def fail(**kwargs):
        raise RuntimeError("service disappeared")

    scanner.manager.GetManagedObjects = fail
    with pytest.raises(ScanUnavailable, match="Bluetooth service stopped"):
        scanner.iter_scan()
    assert not scanner.started


def test_bad_record_does_not_hide_later_records_or_mutate_the_snapshot(monkeypatch):
    snapshot = objects()
    snapshot[ADAPTER + "/dev_one"]["org.bluez.Device1"]["RSSI"] = "bad"
    scanner, _, _ = scanner_for(lambda: snapshot)
    noted = []
    monkeypatch.setattr("quartermaster.radio.ble.faults.note", noted.append)
    assert [item["address"] for item in scanner.iter_scan()] == ["02:00:00:00:00:03"]
    assert noted == ["Reading a Bluetooth device"]
    assert len(snapshot) == 5
    assert snapshot[ADAPTER + "/dev_one"]["org.bluez.Device1"]["RSSI"] == "bad"


@pytest.mark.parametrize("outcome", ["complete", "cancel", "failure"])
def test_recon_closes_snapshot_before_wait_or_cancel(outcome):
    scanner, snapshots, _ = scanner_for()
    scanner.scan = lambda: pytest.fail("Use the streaming API when available")
    stopped = False
    evidence = []

    class Evidence:
        pass

    def wait(delay):
        nonlocal stopped
        gc.collect()
        assert snapshots[-1]() is None
        assert not evidence or evidence[-1]() is None
        stopped = True

    session = SimpleNamespace(is_set=lambda: stopped, wait=wait)

    @contextmanager
    def observing(unused_session=None):
        yield outcome != "cancel"

    def batch(seen, previous):
        if outcome == "failure":
            next(seen)
            batch_evidence = Evidence()
            evidence.append(weakref.ref(batch_evidence))
            raise ValueError("synthetic consumer failure")
        assert len(list(seen)) == 2

    recon = SimpleNamespace(cfg={}, _observing=observing, _ble_batch=batch, errors={})
    Recon._ble_loop(recon, session, scanner)
    gc.collect()
    assert snapshots[-1]() is None


def test_recon_keeps_list_only_scanners_compatible():
    stopped, calls = False, []

    def wait(delay):
        nonlocal stopped
        stopped = True

    @contextmanager
    def observing(unused_session=None):
        yield True

    def scan():
        calls.append("scan")
        return [{"address": "02:00:00:00:00:01", "rssi": -60}]

    def batch(seen, previous):
        assert isinstance(seen, list) and len(seen) == 1

    session = SimpleNamespace(is_set=lambda: stopped, wait=wait)
    recon = SimpleNamespace(cfg={}, _observing=observing, _ble_batch=batch, errors={})
    Recon._ble_loop(recon, session, SimpleNamespace(scan=scan))
    assert calls == ["scan"]


@pytest.mark.parametrize("consumer_fails", [False, True])
def test_recon_releases_legacy_iterator_when_its_close_raises(consumer_fails):
    references = []
    stopped = False

    class Record(dict):
        pass

    class LegacyStream:
        def __init__(self):
            self.record = Record(address="02:00:00:00:00:01", rssi=-60)
            references.append(weakref.ref(self.record))

        def __iter__(self):
            yield self.record

        def close(self):
            raise ValueError("synthetic close failure")

    def wait(delay):
        nonlocal stopped
        gc.collect()
        assert delay == 5
        assert references[-1]() is None
        stopped = True

    @contextmanager
    def observing(unused_session=None):
        yield True

    def batch(seen, previous):
        if consumer_fails:
            raise ValueError("synthetic consumer failure")
        assert len(list(seen)) == 1

    session = SimpleNamespace(is_set=lambda: stopped, wait=wait)
    recon = SimpleNamespace(cfg={}, _observing=observing, _ble_batch=batch, errors={})
    Recon._ble_loop(recon, session, SimpleNamespace(scan=LegacyStream))
    assert recon.errors == {"ble": "Bluetooth scan failed. Trying again."}
