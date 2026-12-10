"""Bluetooth cache changes must reach detection without inventing fresh location observations."""

from functools import partial
import json
import sys
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from quartermaster.alerts.drive_watch import DriveWatch, START_SILENCE
from quartermaster.modes.engine import Wardrive
from quartermaster.radio.ble import BleScanner, ScanUnavailable, observation
from tests.fakes import Clock, QuietFleet
from tests.test_core import FIX, NOW
from tests.test_drive_watch import Player
from tests.test_engine import ADAPTERS, FakeGPS
from tests.test_recon import make


BASE = {"address": "C0:11:22:33:44:55", "address_type": 1, "rssi": -60, "name": ""}
AXON_SERVICE = "0000fe6b-0000-1000-8000-00805f9b34fb"
EVIDENCE = [{"manufacturer": {0x034D: b"\x01"}}, {"uuids": [AXON_SERVICE]},
            {"service_data": {AXON_SERVICE: b"\x01"}}, {"name": "BodyWorn"}]


@pytest.mark.parametrize("evidence", EVIDENCE, ids=["manufacturer", "uuid", "service-data", "name"])
def test_wardrive_detects_new_evidence_at_the_same_rssi_without_relocating_the_cached_signal(tmp_path, evidence):
    clock, gps, player = Clock(NOW), FakeGPS(dict(FIX)), Player()
    cfg = {"ble": False, "log_rows": "track", "drive_alert_sounds": {"axon": "chirp"}}
    drive = Wardrive(cfg, gps, root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet, clock=clock,
                     alerts=partial(DriveWatch, threads=False), player=player)
    drive.start()
    try:
        drive.watch.started -= START_SILENCE
        last = {}
        drive._ble_sink([dict(BASE)], last)
        drive.watch.drain()
        assert not drive.watch.alerts and drive.rows == 1
        device = next(iter(drive.tracker.devices.values()))
        place = device.best

        # The position advances while BlueZ learns more about the same cached signal.
        clock.advance(60)
        gps.fix["latitude"] += 0.01
        changed = dict(BASE, **evidence)
        drive._ble_sink([changed], last)
        drive.watch.drain()
        assert [alert["category"] for alert in drive.watch.alerts] == ["axon"]
        assert player.calls == [("chirp", "axon")]
        assert drive.rows == 1 and device.sightings == 1 and device.best == place

        for _ in range(3):
            drive._ble_sink([dict(changed)], last)
            drive.watch.drain()
        assert drive.watch.alerts[0]["count"] == 1
        assert player.calls == [("chirp", "axon")]
        assert drive.rows == 1 and device.sightings == 1

        # An actual changed signal still reaches the normal tracker and log path.
        drive._ble_sink([dict(changed, rssi=-55)], last)
        assert drive.rows == 2 and device.sightings == 2
        assert device.best[1] == gps.fix["latitude"]
    finally:
        drive.stop()


class Steps:
    """A finite worker loop, without starting a thread or sleeping."""

    def __init__(self, count):
        self.left = count

    def is_set(self):
        return self.left <= 0

    def wait(self, timeout):
        self.left -= 1
        return self.is_set()

    def set(self):
        self.left = 0


@pytest.mark.parametrize("evidence", EVIDENCE, ids=["manufacturer", "uuid", "service-data", "name"])
def test_recon_detects_new_evidence_at_the_same_rssi_but_not_identical_cached_snapshots(tmp_path, evidence):
    recon = make(tmp_path)
    recon.log_path = tmp_path / "recon.jsonl"
    changed = dict(BASE, **evidence)
    snapshots = iter([[dict(BASE)], [changed], [dict(changed)], [dict(changed)]])
    recon._stop = Steps(4)
    recon.ble = SimpleNamespace(scan=lambda: next(snapshots), close=lambda: None)
    recon._ble_loop()
    assert recon.counters["observations"] == 2
    assert recon.totals["ble"] == 1
    assert recon.device("ble", BASE["address"])["category"] == "axon"
    assert len(recon.alerts) == 1 and recon.alerts[0]["category"] == "axon"


def test_recon_metadata_changes_do_not_move_the_signal_or_manufacture_a_following_track(tmp_path):
    clock, gps = Clock(NOW), FakeGPS(dict(FIX))
    recon = make(tmp_path, gps=gps, clock=clock)
    recon.log_path = tmp_path / "recon.jsonl"
    first = dict(BASE, manufacturer={0x034D: b"\x01"})
    changed = dict(BASE, manufacturer={0x034D: b"\x02"})
    snapshots = iter([[dict(BASE)], [first], [changed], [dict(changed)]])

    class Moving(Steps):
        def wait(self, timeout):
            clock.advance(300)
            gps.fix["latitude"] += 0.01
            return super().wait(timeout)

    recon._stop = Moving(4)
    recon.ble = SimpleNamespace(scan=lambda: next(snapshots), close=lambda: None)
    recon._ble_loop()
    device = recon.device("ble", BASE["address"])
    assert device["category"] == "axon" and recon.counters["observations"] == 3
    assert device["best_fix"] == (FIX["latitude"], FIX["longitude"])
    assert len(device["rssi_history"]) == len(device["places"]) == 1 and not device["follow"]
    recon._log.flush()
    assert all("receiver" not in json.loads(line) for line in recon.log_path.read_text().splitlines())

    recon._observe("ble", dict(changed, rssi=-55))
    device = recon.device("ble", BASE["address"])
    assert device["best_fix"] == (gps.fix["latitude"], gps.fix["longitude"])
    assert len(device["rssi_history"]) == len(device["places"]) == 2


def test_bluetooth_observation_freezes_payloads_and_ignores_property_order():
    payload = bytearray(b"\x01")
    item = dict(BASE, manufacturer={0x034D: payload, 1: b"\x02"},
                uuids=[AXON_SERVICE, "0000180f-0000-1000-8000-00805f9b34fb"],
                service_data={AXON_SERVICE: b"\x03"})
    original = observation(item)
    reordered = dict(item, manufacturer={1: b"\x02", 0x034D: b"\x01"},
                     uuids=list(reversed(item["uuids"])), service_data={AXON_SERVICE.upper(): b"\x03"})
    assert observation(reordered) == original
    payload[0] = 4
    assert observation(item) != original
    assert observation(dict(BASE, raw_ad=b"\x02\xff\x01")) != observation(BASE)
    assert observation(dict(BASE, address_type=0)) != observation(BASE)


@pytest.fixture
def bluez(monkeypatch):
    """A normal shared D-Bus connection with controllable discovery and service failures."""
    state = SimpleNamespace(present=True, powered=False, discovering=False, calls=[], fail=False, extra={})
    adapter_path = "/org/bluez/hci1"

    class DBusException(Exception):
        def get_dbus_name(self):
            return "org.freedesktop.DBus.Error.NoReply"

    class Bus:
        def get_object(self, *args):
            return self

        def GetManagedObjects(self, **kwargs):
            state.calls.append(("objects", kwargs))
            if state.fail:
                raise DBusException("timed out")
            objects = dict(state.extra)
            if state.present:
                objects[adapter_path] = {"org.bluez.Adapter1": {"Powered": state.powered,
                                                                  "Discovering": state.discovering}}
                objects[adapter_path + "/dev_C0_11_22_33_44_55"] = {
                    "org.bluez.Device1": {"Address": BASE["address"], "AddressType": "random", "RSSI": -60}}
            return objects

        def Get(self, *args, **kwargs):
            state.calls.append(("powered", kwargs))
            return state.powered

        def Set(self, interface, prop, value, **kwargs):
            state.calls.append(("power-on", kwargs))
            state.powered = value

        def SetDiscoveryFilter(self, value, **kwargs):
            state.calls.append(("filter", kwargs))
            assert value == {"Transport": "le", "DuplicateData": True}

        def StartDiscovery(self, **kwargs):
            state.calls.append(("start", kwargs))
            state.discovering = True

        def StopDiscovery(self, **kwargs):
            state.calls.append(("stop", kwargs))
            state.discovering = False

        def close(self):
            state.calls.append(("close", {}))

    def connect(**kwargs):
        state.calls.append(("bus", kwargs))
        return Bus()

    fake = SimpleNamespace(SystemBus=connect, Interface=lambda obj, name: obj, Boolean=bool, String=str,
                           exceptions=SimpleNamespace(DBusException=DBusException))
    monkeypatch.setitem(sys.modules, "dbus", fake)
    return state


def test_normal_ble_discovery_stays_open_between_reads_and_every_call_has_a_timeout(bluez):
    scanner = BleScanner()
    try:
        assert scanner.scan()[0]["address"] == BASE["address"]
        assert scanner.scan()[0]["address"] == BASE["address"]
        assert [name for name, _ in bluez.calls].count("start") == 1
    finally:
        scanner.close()
    assert [args for name, args in bluez.calls if name == "bus"] == [{"private": True}]
    assert [name for name, _ in bluez.calls].count("close") == 1
    assert all(args.get("timeout") == (3 if name == "stop" else 4)
               for name, args in bluez.calls if name not in ("bus", "close"))


def test_a_bluetooth_service_error_can_be_retried_on_the_next_scan(bluez):
    scanner = BleScanner()
    scanner.scan()
    bluez.fail = True
    with pytest.raises(ScanUnavailable, match="Bluetooth service stopped"):
        scanner.scan()
    assert not scanner.started and scanner.manager is None
    bluez.fail = False
    assert scanner.scan()[0]["address"] == BASE["address"]
    assert [name for name, _ in bluez.calls].count("start") == 2
    scanner.close()


def test_a_removed_bluetooth_adapter_can_return_without_restarting_wardrive(bluez):
    scanner = BleScanner()
    scanner.scan()
    bluez.present = False
    with pytest.raises(ScanUnavailable, match="No Bluetooth adapter"):
        scanner.scan()
    assert not scanner.started
    bluez.present = True
    assert scanner.scan()[0]["address"] == BASE["address"]
    scanner.close()


def test_a_controller_name_prefix_does_not_include_a_different_controllers_cache(bluez):
    bluez.extra["/org/bluez/hci10/dev_AA_BB_CC_DD_EE_FF"] = {
        "org.bluez.Device1": {"Address": "AA:BB:CC:DD:EE:FF", "RSSI": -50}}
    scanner = BleScanner()
    assert [item["address"] for item in scanner.scan()] == [BASE["address"]]
    scanner.close()


def test_restarted_discovery_reads_the_new_sessions_snapshot(bluez, monkeypatch):
    scanner = BleScanner()
    scanner.open()
    path = "/org/bluez/hci1/dev_02_00_00_00_00_01"
    advert = {"Address": "02:00:00:00:00:01", "RSSI": -85}
    bluez.extra[path] = {"org.bluez.Device1": advert}
    bus = type(scanner.bus)
    original = bus.StartDiscovery

    def start(current, **kwargs):
        original(current, **kwargs)
        bluez.extra[path] = {"org.bluez.Device1": dict(advert, RSSI=-51)}

    monkeypatch.setattr(bus, "StartDiscovery", start)
    bluez.discovering = False
    try:
        results = {row["address"]: row["rssi"] for row in scanner.scan()}
        assert results[advert["Address"]] == -51
    finally:
        scanner.close()


def test_inactive_controller_cache_does_not_create_observations_during_backoff(bluez):
    scanner = BleScanner()
    try:
        scanner.open()
        bluez.discovering = False
        scanner.scan()
        bluez.discovering = False
        assert scanner.scan() == []
        assert [name for name, _ in bluez.calls].count("start") == 2
    finally:
        scanner.close()


def crowded(number):
    return [dict(BASE, address="C0:11:00:00:%02X:%02X" % (i >> 8, i & 255)) for i in range(number)]


def replay_snapshots(tmp_path, mode, snapshots):
    counts, total = [], [0]

    def observed(*args, **kwargs):
        total[0] += 1

    class Reading(Steps):
        def wait(self, timeout):
            counts.append(total[0] - sum(counts))
            return super().wait(timeout)

    steps = iter(snapshots)

    def scan():
        value = next(steps)
        if isinstance(value, Exception):
            raise value
        return value

    if mode == "wardrive":
        owner = Wardrive({}, FakeGPS({"valid": False}), root=tmp_path, clock=lambda: NOW)
        owner.waiting = True
        owner.watch = SimpleNamespace(offer_ble=observed, listening=lambda *args: None)
    else:
        owner = make(tmp_path)
        owner._observe = observed
    owner._stop = Reading(len(snapshots))
    owner.ble = SimpleNamespace(scan=scan, close=lambda: None)
    owner._ble_loop()
    return counts


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
def test_large_bluetooth_snapshots_do_not_become_new_sightings_when_cache_pressure_prunes(tmp_path, mode):
    first = crowded(20001)
    # One vanished device, one changed signal, and one genuinely new device.
    changed = [dict(first[1], rssi=-55), *first[2:], dict(BASE, address="C0:11:00:01:00:00")]
    returned = [*changed, first[0]]
    assert replay_snapshots(tmp_path, mode, [first, first, changed, changed, returned]) == [20001, 0, 2, 0, 1]


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
def test_scan_errors_do_not_forget_a_large_bluetooth_snapshot(tmp_path, mode):
    first = crowded(20001)
    assert replay_snapshots(tmp_path, mode, [first, ScanUnavailable("service restart"), first]) == [20001, 0, 0]


@pytest.fixture
def owned_bluez(monkeypatch):
    """Independent BlueZ sessions with replies that can arrive after their connection closes."""
    state = SimpleNamespace(buses=[], on_start=None, on_read=None)
    path = "/org/bluez/hci0"

    class DBusException(Exception):
        def __init__(self, text, name="org.freedesktop.DBus.Error.NoReply"):
            super().__init__(text)
            self.name = name

        def get_dbus_name(self):
            return self.name

    class Bus:
        def __init__(self, *, private):
            assert private
            self.closed = self.discovering = False
            self.stops = 0
            self.index = len(state.buses)
            state.buses.append(self)

        def get_object(self, *args):
            return self

        def GetManagedObjects(self, **kwargs):
            objects = {path: {"org.bluez.Adapter1": {"Powered": True, "Discovering": self.discovering}},
                       path + "/dev_C0_11_22_33_44_55": {
                           "org.bluez.Device1": {"Address": BASE["address"], "RSSI": -60}}}
            if state.on_read:
                state.on_read(self)
            return objects

        def Get(self, *args, **kwargs):
            return True

        def SetDiscoveryFilter(self, *args, **kwargs):
            pass

        def StartDiscovery(self, **kwargs):
            self.discovering = True
            if state.on_start:
                state.on_start(self)

        def StopDiscovery(self, **kwargs):
            self.stops += 1
            self.discovering = False

        def close(self):
            self.closed = True
            self.discovering = False

    fake = SimpleNamespace(SystemBus=Bus, Interface=lambda obj, name: obj, Boolean=bool, String=str,
                           exceptions=SimpleNamespace(DBusException=DBusException))
    monkeypatch.setitem(sys.modules, "dbus", fake)
    state.error = DBusException
    return state


@pytest.mark.parametrize("successor", ["later", "same", "different", "concurrent-open"])
def test_a_cancelled_late_start_cannot_publish_or_stop_a_successors_discovery(owned_bluez, successor):
    entered, finish = Event(), Event()
    errors = []
    scanner = BleScanner()
    following = BleScanner() if successor == "different" else scanner

    def delayed(bus):
        if bus.index == 0:
            entered.set()
            assert finish.wait(5)

    def start():
        try:
            scanner.open()
        except Exception as exc:
            errors.append(exc)

    owned_bluez.on_start = delayed
    worker = Thread(target=start, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        if successor != "concurrent-open":
            scanner.close()
            assert not scanner.started and owned_bluez.buses[0].closed
        if successor != "later":
            following.open()
            assert following.started and following.bus is owned_bluez.buses[1]
        finish.set()
        worker.join(2)
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ScanUnavailable)
        assert owned_bluez.buses[0].closed and owned_bluez.buses[0].stops == 0
        if successor == "later":
            assert not scanner.started
            following.open()
        assert following.started and following.bus is owned_bluez.buses[1]
        assert following.bus.discovering and not following.bus.closed and following.bus.stops == 0
        assert following.scan()[0]["address"] == BASE["address"]
    finally:
        finish.set()
        worker.join(2)
        following.close()
        if following is not scanner:
            scanner.close()


@pytest.mark.parametrize("failure", [False, True], ids=["late-stopped-snapshot", "late-error"])
def test_a_cancelled_read_cannot_restart_or_close_a_reopened_scanner(owned_bluez, failure):
    entered, finish = Event(), Event()
    scanner, errors = BleScanner(), []
    scanner.open()
    owned_bluez.buses[0].discovering = False

    def delayed(bus):
        if bus.index == 0:
            entered.set()
            assert finish.wait(5)
            if failure:
                raise owned_bluez.error("late response")

    def scan():
        try:
            scanner.scan()
        except Exception as exc:
            errors.append(exc)

    owned_bluez.on_read = delayed
    worker = Thread(target=scan, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        scanner.close()
        scanner.open()
        current = scanner.bus
        finish.set()
        worker.join(2)
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ScanUnavailable)
        assert scanner.started and scanner.bus is current
        assert current.discovering and not current.closed and current.stops == 0
        assert scanner.scan()[0]["address"] == BASE["address"]
    finally:
        finish.set()
        worker.join(2)
        scanner.close()


def test_close_between_scan_entry_and_open_does_not_adopt_a_successors_session(owned_bluez):
    entered, finish = Event(), Event()
    scanner, errors = BleScanner(), []
    original = scanner.open

    def delayed(**kwargs):
        entered.set()
        assert finish.wait(5)
        return original(**kwargs)

    def scan():
        try:
            scanner.scan()
        except Exception as exc:
            errors.append(exc)

    scanner.open = delayed
    worker = Thread(target=scan, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        scanner.close()
        original()
        current = scanner.bus
        finish.set()
        worker.join(2)
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ScanUnavailable)
        assert scanner.started and scanner.bus is current
        assert current.discovering and not current.closed and current.stops == 0
    finally:
        finish.set()
        worker.join(2)
        scanner.close()


def test_in_progress_does_not_claim_discovery_on_a_new_private_connection(owned_bluez):
    def refused(bus):
        raise owned_bluez.error("already scanning", "org.bluez.Error.InProgress")

    owned_bluez.on_start = refused
    scanner = BleScanner()
    with pytest.raises(ScanUnavailable, match="InProgress"):
        scanner.open()
    assert not scanner.started and scanner.bus is None
    assert owned_bluez.buses[0].closed and owned_bluez.buses[0].stops == 0


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
def test_a_worker_delayed_before_scan_closes_only_its_own_scanner_when_it_exits(tmp_path, owned_bluez, mode):
    entered, finish = Event(), Event()
    scanner, successor, errors, observations = BleScanner(), BleScanner(), [], []
    original = scanner.scan

    def delayed():
        entered.set()
        assert finish.wait(5)
        return original()

    scanner.scan = delayed
    if mode == "wardrive":
        owner = Wardrive({}, FakeGPS({"valid": False}), root=tmp_path, clock=lambda: NOW)
        owner.waiting = True
        owner._ble_sink = lambda *args: observations.append(args)
    else:
        owner = make(tmp_path)
        owner._observe = lambda *args, **kwargs: observations.append(args)
    owner.ble = scanner

    def run():
        try:
            owner._ble_loop()
        except Exception as exc:
            errors.append(exc)

    worker = Thread(target=run, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        # Model a stop whose join timed out before this worker entered the scanner API.
        owner._stop.set()
        scanner.close()
        successor.open()
        owner.ble = successor
        finish.set()
        worker.join(2)
        assert not worker.is_alive() and not errors
        assert not observations
        assert not scanner.started
        assert successor.started and successor.bus.discovering and not successor.bus.closed
        assert successor.bus.stops == 0
        assert all(bus.closed for bus in owned_bluez.buses if bus is not successor.bus)
    finally:
        finish.set()
        worker.join(2)
        successor.close()
        scanner.close()
