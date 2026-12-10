"""Bluetooth cache changes must reach detection without inventing fresh location observations."""

from functools import partial
import json
import sys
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
    recon.ble = SimpleNamespace(scan=lambda: next(snapshots))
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
    recon.ble = SimpleNamespace(scan=lambda: next(snapshots))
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
    assert [args for name, args in bluez.calls if name == "bus"] == [{}]
    assert not any(name == "close" for name, _ in bluez.calls)
    assert all(args.get("timeout") == (3 if name == "stop" else 4)
               for name, args in bluez.calls if name != "bus")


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
