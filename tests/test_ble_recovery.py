"""Own-session Bluetooth renewal preserves other clients and bounds silent recovery."""

from copy import deepcopy
import sys
import weakref
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from quartermaster.radio import ble
from quartermaster.system.bluetooth_health import DiscoveryHealth, RESTART_LIMIT


ADAPTER = "/org/bluez/hci0"
ADDRESS = "02:00:00:00:00:01"


class DBusException(Exception):
    def get_dbus_name(self):
        return self.args[0]


class BlueZ:
    """Discovery belongs to each private bus; its close releases its own sessions."""

    def __init__(self):
        self.adapters = {ADAPTER: {"Address": ADDRESS, "Powered": True}}
        self.devices = {}
        self.buses = []
        self.external = {ADAPTER}
        self.calls = []
        self.blocks = {}
        self.snapshot_count = 0
        self.on_snapshot = self.on_start = self.on_stop = None
        self.start_error = None

    def bus(self, *, private):
        assert private is True
        bus = Bus(self, len(self.buses))
        self.buses.append(bus)
        return bus

    def snapshot(self):
        self.snapshot_count += 1
        if self.on_snapshot is not None:
            self.on_snapshot(self.snapshot_count)
        objects = {}
        for path, properties in self.adapters.items():
            discovering = path in self.external or any(path in bus.sessions for bus in self.buses)
            objects[path] = {"org.bluez.Adapter1": dict(properties, Discovering=discovering)}
        objects.update({path: {"org.bluez.Device1": device} for path, device in self.devices.items()})
        return deepcopy(objects)

    def device(self, *, adapter=ADAPTER, address="02:11:22:33:44:55", rssi=-60, data=b"first"):
        path = adapter + "/dev_" + address.replace(":", "_")
        self.devices[path] = {"Address": address, "AddressType": "random", "RSSI": rssi,
                              "ManufacturerData": {65534: data}, "ServiceData": {"180f": b"payload"}}
        return path

    def events(self, operation):
        return [call for call in self.calls if call[1] == operation]


class Bus:
    def __init__(self, service, index):
        self.service, self.index = service, index
        self.sessions = set()
        self.closed = False

    def get_object(self, service, path):
        assert service == "org.bluez" and not self.closed
        return Interface(self, path)

    def close(self):
        self.service.calls.append((self.index, "close", None))
        self.sessions.clear()
        self.closed = True


class Interface:
    def __init__(self, bus, path):
        self.bus, self.path = bus, path
        self.service = bus.service

    def GetManagedObjects(self, **kwargs):
        assert kwargs.get("timeout") == 4
        assert not self.bus.closed
        return self.service.snapshot()

    def Get(self, interface, key, **kwargs):
        assert (interface, key) == ("org.bluez.Adapter1", "Powered")
        assert kwargs == {"timeout": 4}
        return self.service.adapters[self.path][key]

    def GetAll(self, interface, **kwargs):
        assert interface == "org.bluez.Adapter1" and kwargs == {"timeout": 4}
        self.service.calls.append((self.bus.index, "properties", self.path))
        return self.service.snapshot()[self.path]["org.bluez.Adapter1"]

    def Set(self, interface, key, value, **kwargs):
        self.service.calls.append((self.bus.index, "power", self.path, value))
        self.service.adapters[self.path][key] = value

    def SetDiscoveryFilter(self, value, **kwargs):
        assert kwargs == {"timeout": 4}
        assert value == {"Transport": "le", "DuplicateData": True}
        self.service.calls.append((self.bus.index, "filter", self.path))

    def StartDiscovery(self, **kwargs):
        assert kwargs == {"timeout": 4}
        self.service.calls.append((self.bus.index, "start", self.path))
        if self.service.start_error is not None:
            raise DBusException(self.service.start_error)
        if self.service.blocks.get(self.path.rsplit("/", 1)[-1]):
            raise DBusException("org.bluez.Error.Blocked")
        if not self.service.adapters[self.path]["Powered"]:
            raise DBusException("org.bluez.Error.NotReady")
        if self.path in self.bus.sessions:
            raise DBusException("org.bluez.Error.InProgress")
        self.bus.sessions.add(self.path)
        if self.service.on_start is not None:
            self.service.on_start(self)

    def StopDiscovery(self, **kwargs):
        assert kwargs == {"timeout": 3}
        self.service.calls.append((self.bus.index, "stop", self.path))
        if self.path not in self.bus.sessions:
            raise DBusException("org.bluez.Error.NotAuthorized")
        self.bus.sessions.remove(self.path)
        if self.service.on_stop is not None:
            self.service.on_stop(self)


@pytest.fixture
def bluez(monkeypatch):
    service = BlueZ()
    module = SimpleNamespace(SystemBus=service.bus, Interface=lambda proxy, name: proxy,
                             Boolean=bool, String=str, exceptions=SimpleNamespace(DBusException=DBusException))
    monkeypatch.setitem(sys.modules, "dbus", module)
    monkeypatch.setattr(ble.hardware, "bluetooth_blocks", lambda: dict(service.blocks))
    now, active, scanners, previous = [0.0], [True], [], {}

    def scanner(**kwargs):
        found = ble.BleScanner(clock=lambda: now[0], active=lambda: active[0], **kwargs)
        assert isinstance(found.health, DiscoveryHealth)
        scanners.append(found)
        return found

    def consume(scanner):
        fresh = []
        for item in scanner.scan():
            if ble.fresh_observation(item, previous):
                scanner.observed()
                fresh.append(item)
        return fresh

    yield SimpleNamespace(service=service, scanner=scanner, consume=consume, now=now, active=active)
    for scanner in scanners:
        scanner.close()


def test_quiet_discovering_adapter_renews_only_its_own_session(bluez):
    service, scanner = bluez.service, bluez.scanner()
    assert scanner.scan() == []
    assert service.buses[0].sessions == {ADAPTER}
    bluez.now[0] = 59.9
    assert scanner.scan() == [] and len(service.buses) == 1
    bluez.now[0] = 60
    assert scanner.scan() == []
    assert service.calls == [(0, "filter", ADAPTER), (0, "start", ADAPTER), (0, "properties", ADAPTER),
                             (0, "stop", ADAPTER), (0, "close", None),
                             (1, "filter", ADAPTER), (1, "start", ADAPTER)]
    assert service.external == {ADAPTER}
    assert service.buses[0].closed and service.buses[1].sessions == {ADAPTER}
    assert scanner.recovery_status()["restarts"] == 1
    assert scanner.recovery_status()["state"] == "quiet"
    assert not service.events("power")


def test_quiet_area_does_not_produce_a_reset_storm(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    for at in (60, 120, 300, 360, 600, 3600, 86400):
        bluez.now[0] = at
        assert scanner.scan() == []
    assert len(bluez.service.events("start")) == 2
    assert scanner.recovery_status()["restarts"] == 1


def test_quiet_renewal_does_not_retain_an_extra_device_history(bluez, monkeypatch):
    class Snapshot(dict):
        pass

    snapshots, alive_at_start = [], []
    get = Interface.GetManagedObjects

    def snapshot(interface, **kwargs):
        found = Snapshot(get(interface, **kwargs))
        snapshots.append(weakref.ref(found))
        return found

    monkeypatch.setattr(Interface, "GetManagedObjects", snapshot)
    bluez.service.on_start = lambda _: alive_at_start.append(sum(ref() is not None for ref in snapshots))
    scanner = bluez.scanner()
    bluez.service.device()
    scanner.scan()
    bluez.now[0] = 60
    scanner.scan()
    # Preserve current observations while reopening, without the safety
    # preflight retaining another complete historical object tree.
    assert alive_at_start == [1, 2]
    assert all(ref() is None for ref in snapshots)


def test_own_session_renewal_preserves_connected_devices_and_other_radio_blocks(bluez):
    scanner = bluez.scanner()
    device = bluez.service.device()
    bluez.service.devices[device]["Connected"] = True
    bluez.service.blocks["hci1"] = "hard"
    scanner.scan()
    bluez.now[0] = 60
    scanner.scan()
    assert bluez.service.devices[device]["Connected"] is True
    assert bluez.service.external == {ADAPTER}
    assert scanner.recovery_status()["restarts"] == 1
    assert not bluez.service.events("power")


def test_failed_renewal_closes_unowned_bus_and_retry_preserves_failure_count(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.start_error = "org.bluez.Error.InProgress"
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="InProgress"):
        scanner.scan()
    assert not scanner.started
    assert all(bus.closed and not bus.sessions for bus in bluez.service.buses)
    assert bluez.service.events("stop") == [(0, "stop", ADAPTER)]
    assert scanner.recovery_status() == {"state": "restart_failed", "quiet_seconds": 60,
                                         "restarts": 1, "failed_restarts": 1, "discovery_active": False}
    bluez.service.start_error = None
    bluez.now[0] = 65
    scanner.scan()
    bluez.now[0] = 1000
    scanner.scan()
    assert scanner.recovery_status()["restarts"] == 1
    assert scanner.recovery_status()["failed_restarts"] == 1
    assert len(bluez.service.events("start")) == 3


def test_fresh_data_resumes_after_renewal_and_respects_cooldown(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.now[0] = 60
    scanner.scan()
    bluez.now[0] = 61
    bluez.service.device()
    assert len(bluez.consume(scanner)) == 1
    assert scanner.recovery_status()["state"] == "listening"
    bluez.now[0] = 121
    assert bluez.consume(scanner) == []
    assert scanner.recovery_status()["restarts"] == 1
    bluez.now[0] = 360
    assert bluez.consume(scanner) == []
    assert scanner.recovery_status()["restarts"] == 2


def test_cached_records_reappearing_after_renewal_do_not_rearm_budget(bluez):
    scanner = bluez.scanner()
    bluez.service.device()
    assert len(bluez.consume(scanner)) == 1
    bluez.now[0] = 60
    assert bluez.consume(scanner) == []
    saved, bluez.service.devices = bluez.service.devices, {}
    bluez.now[0] = 61
    assert bluez.consume(scanner) == []
    bluez.service.devices = saved
    for at in (100, 360, 1000):
        bluez.now[0] = at
        assert bluez.consume(scanner) == []
    assert scanner.recovery_status()["restarts"] == 1


def test_changed_payload_at_equal_rssi_counts_as_reception(bluez):
    scanner = bluez.scanner()
    path = bluez.service.device()
    assert len(bluez.consume(scanner)) == 1
    for at in (50, 100, 150):
        bluez.now[0] = at
        bluez.service.devices[path]["ServiceData"] = {"180f": str(at).encode()}
        assert len(bluez.consume(scanner)) == 1
    assert len(bluez.service.events("start")) == 1
    assert scanner.recovery_status()["quiet_seconds"] == 0


def test_fresh_reception_never_replenishes_total_session_budget(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    for attempt in range(RESTART_LIMIT):
        bluez.now[0] = 60 + 300 * attempt
        bluez.consume(scanner)
        assert scanner.recovery_status()["restarts"] == attempt + 1
        bluez.now[0] += 1
        bluez.service.device(data=str(attempt).encode())
        assert len(bluez.consume(scanner)) == 1
    bluez.now[0] = 10000
    bluez.consume(scanner)
    assert len(bluez.service.events("start")) == 1 + RESTART_LIMIT
    assert scanner.recovery_status()["state"] == "limited"


def test_powered_off_controller_is_not_switched_back_on(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.adapters[ADAPTER]["Powered"] = False
    bluez.now[0] = 60
    for _ in range(2):
        with pytest.raises(ble.ScanUnavailable, match="switched off"):
            scanner.scan()
    assert not scanner.started
    assert not bluez.service.events("power")
    assert len(bluez.service.events("start")) == 1


@pytest.mark.parametrize("block", ["soft", "hard"])
def test_rfkill_blocks_quiet_renewal_without_power_changes(bluez, block):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.blocks["hci0"] = block
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="switched off"):
        scanner.scan()
    assert not scanner.started
    assert len(bluez.service.events("start")) == 1
    assert not bluez.service.events("power")
    assert scanner.recovery_status()["failed_restarts"] == 1


def test_power_off_during_release_cancels_reopen(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.on_stop = lambda _: bluez.service.adapters[ADAPTER].update(Powered=False)
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="switched off"):
        scanner.scan()
    assert not scanner.started
    assert len(bluez.service.events("start")) == 1
    assert not bluez.service.events("power")


@pytest.mark.parametrize("snapshot_step", [2, 3])
def test_identity_is_rechecked_before_release_and_before_reopen(bluez, snapshot_step):
    scanner = bluez.scanner()
    scanner.scan()
    target_read = bluez.service.snapshot_count + snapshot_step

    def replace(count):
        if count == target_read:
            bluez.service.adapters[ADAPTER]["Address"] = "02:00:00:00:00:02"

    bluez.service.on_snapshot = replace
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="radio changed"):
        scanner.scan()
    assert not scanner.started
    assert len(bluez.service.events("start")) == 1
    assert not bluez.service.events("power")
    assert all(bus.closed for bus in bluez.service.buses)


def test_reused_hci_number_is_not_read_or_stopped_as_original_controller(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.adapters[ADAPTER]["Address"] = "02:00:00:00:00:02"
    bluez.service.device()
    with pytest.raises(ble.ScanUnavailable, match="radio changed"):
        scanner.scan()
    assert not scanner.started
    assert not bluez.service.events("stop")
    assert bluez.service.buses[0].closed


def test_unknown_controller_identity_never_triggers_quiet_renewal(bluez):
    del bluez.service.adapters[ADAPTER]["Address"]
    scanner = bluez.scanner()
    scanner.scan()
    for at in (60, 360, 1000):
        bluez.now[0] = at
        scanner.scan()
    assert len(bluez.service.events("start")) == 1
    assert scanner.recovery_status()["restarts"] == 0


def test_in_progress_refusal_is_not_claimed_as_an_owned_session(bluez):
    bluez.service.start_error = "org.bluez.Error.InProgress"
    scanner = bluez.scanner()
    with pytest.raises(ble.ScanUnavailable, match="InProgress"):
        scanner.open()
    assert not scanner.started and scanner.bus is None
    assert bluez.service.buses[0].closed
    assert not bluez.service.buses[0].sessions
    assert not bluez.service.events("stop")
    assert bluez.service.external == {ADAPTER}


def test_close_during_pending_start_fences_late_success_and_releases_lease(bluez):
    scanner = bluez.scanner()
    entered, finish, errors = Event(), Event(), []

    def pending(_):
        entered.set()
        assert finish.wait(2)

    def run():
        try:
            scanner.open()
        except Exception as exc:
            errors.append(exc)

    bluez.service.on_start = pending
    worker = Thread(target=run)
    worker.start()
    try:
        assert entered.wait(2)
        scanner.close()
    finally:
        finish.set()
        worker.join(2)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ble.ScanUnavailable)
    assert "stopped" in str(errors[0])
    assert not scanner.started and scanner.bus is None
    assert bluez.service.buses[0].closed and not bluez.service.buses[0].sessions


def test_close_during_snapshot_rejects_late_data(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.device()
    bluez.service.on_snapshot = lambda _: scanner.close()
    with pytest.raises(ble.ScanUnavailable, match="stopped"):
        scanner.scan()
    assert not scanner.started
    assert scanner.recovery_status()["state"] == "stopped"
    assert len(bluez.service.events("start")) == 1


def test_close_during_renewal_release_cannot_reopen_the_closed_session(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.on_stop = lambda _: scanner.close()
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="stopped"):
        scanner.scan()
    assert not scanner.started
    assert len(bluez.service.events("start")) == 1
    assert all(bus.closed for bus in bluez.service.buses)


def test_close_during_rfkill_read_cannot_reopen_discovery(bluez, monkeypatch):
    scanner = bluez.scanner()
    scanner.scan()

    def blocks():
        scanner.close()
        return {}

    monkeypatch.setattr(ble.hardware, "bluetooth_blocks", blocks)
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="stopped"):
        scanner.scan()
    assert not scanner.started and scanner.bus is None
    assert len(bluez.service.events("start")) == 1
    assert all(bus.closed and not bus.sessions for bus in bluez.service.buses)
    assert scanner.recovery_status()["state"] == "stopped"


def test_successful_quiet_renewal_preserves_later_auto_fallback(bluez):
    alternate = "/org/bluez/hci1"
    bluez.service.adapters[alternate] = {"Address": "02:00:00:00:00:02", "Powered": True}
    bluez.service.device(adapter=alternate, address="02:11:22:33:44:02")
    scanner = bluez.scanner()
    scanner.scan()
    bluez.now[0] = 60
    scanner.scan()
    assert scanner.adapter_path == ADAPTER and scanner.recovery_status()["restarts"] == 1
    del bluez.service.adapters[ADAPTER]
    bluez.now[0] = 70
    scanner.scan()
    assert scanner.started and scanner.adapter_path == alternate
    assert [item["address"] for item in scanner.scan()] == ["02:11:22:33:44:02"]
    assert [call[2] for call in bluez.service.events("start")] == [ADAPTER, ADAPTER, alternate]
    assert scanner.recovery_status()["restarts"] == 1
    assert not bluez.service.events("power")


def test_failed_renewal_stays_pinned_until_original_identity_is_accepted(bluez):
    alternate = "/org/bluez/hci1"
    bluez.service.adapters[alternate] = {"Address": "02:00:00:00:00:02", "Powered": True}
    scanner = bluez.scanner()
    scanner.scan()
    original = bluez.service.adapters[ADAPTER]
    bluez.service.on_stop = lambda _: bluez.service.adapters.pop(ADAPTER, None)
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="radio changed"):
        scanner.scan()
    assert scanner.recovery_status()["failed_restarts"] == 1
    bluez.service.on_stop = None
    bluez.now[0] = 65
    with pytest.raises(ble.ScanUnavailable, match="radio changed"):
        scanner.scan()
    assert not scanner.started
    assert [call[2] for call in bluez.service.events("start")] == [ADAPTER]
    assert all(bus.closed for bus in bluez.service.buses)

    # The original returns after the alternate in BlueZ's enumeration. The
    # pending renewal must still accept only its original controller.
    bluez.service.adapters[ADAPTER] = original
    bluez.now[0] = 70
    scanner.scan()
    assert scanner.started and scanner.adapter_path == ADAPTER
    assert [call[2] for call in bluez.service.events("start")] == [ADAPTER, ADAPTER]
    assert scanner.recovery_status()["restarts"] == 1
    assert scanner.recovery_status()["failed_restarts"] == 1

    # Successful acceptance ends the temporary pin, preserving normal Auto
    # behavior if the original is removed again later.
    del bluez.service.adapters[ADAPTER]
    bluez.now[0] = 75
    scanner.scan()
    assert scanner.started and scanner.adapter_path == alternate
    assert [call[2] for call in bluez.service.events("start")] == [ADAPTER, ADAPTER, alternate]
    assert not bluez.service.events("power")


def test_stop_signal_during_release_cancels_reopen(bluez):
    scanner = bluez.scanner()
    scanner.scan()
    bluez.service.on_stop = lambda _: bluez.active.__setitem__(0, False)
    bluez.now[0] = 60
    with pytest.raises(ble.ScanUnavailable, match="stopped"):
        scanner.scan()
    assert not scanner.started
    assert len(bluez.service.events("start")) == 1


def test_hci1_does_not_include_hci10_records_or_release_its_session(bluez):
    first, tenth = "/org/bluez/hci1", "/org/bluez/hci10"
    bluez.service.adapters = {first: {"Address": ADDRESS, "Powered": True},
                              tenth: {"Address": "02:00:00:00:00:10", "Powered": True}}
    bluez.service.external = {first, tenth}
    bluez.service.device(adapter=first, address="02:11:22:33:44:01")
    bluez.service.device(adapter=tenth, address="02:11:22:33:44:10")
    scanner = bluez.scanner()
    assert [item["address"] for item in scanner.scan()] == ["02:11:22:33:44:01"]
    bluez.now[0] = 60
    assert [item["address"] for item in scanner.scan()] == ["02:11:22:33:44:01"]
    scanner.close()
    assert all(call[2] == first for call in bluez.service.events("start") + bluez.service.events("stop"))
    assert bluez.service.external == {first, tenth}
