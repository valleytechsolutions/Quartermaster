"""Bluetooth scanning through BlueZ over D-Bus. It never connects to or pairs with a device."""

from contextlib import suppress
from threading import Lock
import time

from quartermaster.radio.wifi import ScanUnavailable
from quartermaster.system import faults

RESTART_SECONDS = 5.0
CALL_TIMEOUT, STOP_TIMEOUT = 4, 3
RECONNECTING = "Bluetooth controller timed out. Reconnecting…"


def observation(item):
    """The signal and detection evidence in one BlueZ snapshot, with RSSI first for log freshness.

    BlueZ may learn a name or receive new advertising data without the signal changing. Unchanged cached
    properties still are not another sighting. Freeze payloads so later mutation cannot hide new evidence.
    """
    return (item["rssi"], item.get("address_type", 1), item.get("name") or "",
            frozenset(str(u).lower() for u in item.get("uuids") or ()),
            tuple(sorted((int(k), bytes(v)) for k, v in (item.get("manufacturer") or {}).items())),
            tuple(sorted((str(k).lower(), bytes(v)) for k, v in (item.get("service_data") or {}).items())),
            bytes(item.get("raw_ad") or b""))


def ble_refusal(name, text=""):
    """A short, fixable reason BlueZ refused to power on or start discovery."""
    name, text = str(name or ""), str(text or "").lower()
    if name.endswith(".Blocked") or "rfkill" in text or "blocked" in text:
        return "Bluetooth is switched off: run  sudo rfkill unblock bluetooth"
    if name.endswith((".AccessDenied", ".NotPermitted", ".NotAuthorized")):
        return "No Bluetooth permission: reboot once after installing"
    if name.endswith(".NotReady"):
        return "Bluetooth adapter is not ready: run  sudo rfkill unblock bluetooth"
    return "Bluetooth refused the scan (%s)" % (name.rsplit(".", 1)[-1] or "unknown")


class BleScanner:
    """BlueZ discovery over D-Bus; one long-lived connection keeps discovery on."""

    name = "BLE"

    def __init__(self, recovery=None):
        self.bus = self.adapter = self.manager = None
        self.adapter_path = None
        self.started = False
        self._restarted = None
        self.recovery = recovery
        self._lifecycle = Lock()
        self._generation = 0
        self._opening = None

    def open(self, *, _expected=None):
        """Connect to BlueZ and start LE discovery. Safe to call again after a refusal."""
        with self._lifecycle:
            if _expected is not None and _expected != self._generation:
                raise ScanUnavailable("Bluetooth discovery stopped")
            if self.started:
                return self
            self._generation += 1
            generation = self._generation
            previous, self._opening = self._opening, None
        if previous is not None:
            with suppress(Exception):
                previous.close()
        calls = {"timeout": CALL_TIMEOUT}
        if self.recovery is not None:
            if self.recovery.in_progress():
                raise ScanUnavailable(RECONNECTING)
            if not self.recovery.begin():
                raise ScanUnavailable("Bluetooth discovery stopped")
        try:
            import dbus
        except ImportError as exc:
            raise ScanUnavailable("BLE needs python3-dbus") from exc
        self.dbus = dbus
        bus = None
        try:
            try:
                # Each attempt owns its connection. Cancelling a late start must never stop a successor's
                # discovery session, as it could on dbus-python's shared default connection.
                bus = dbus.SystemBus(private=True)
                with self._lifecycle:
                    self._check_locked(generation)
                    self._opening = bus
                manager = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
                objects = manager.GetManagedObjects(**calls)
            except dbus.exceptions.DBusException as exc:
                self._check(generation)
                if "AccessDenied" in str(exc.get_dbus_name()):
                    raise ScanUnavailable(ble_refusal(exc.get_dbus_name())) from exc
                raise ScanUnavailable("Bluetooth service (bluetoothd) is not running") from exc
            self._start_discovery(bus, manager, objects, calls, generation)
            return self
        finally:
            with self._lifecycle:
                retained = bus is self.bus
                if bus is self._opening:
                    self._opening = None
            if bus is not None and not retained:
                with suppress(Exception):
                    bus.close()

    def _check_locked(self, generation):
        if generation != self._generation:
            raise ScanUnavailable("Bluetooth discovery stopped")

    def _check(self, generation):
        with self._lifecycle:
            self._check_locked(generation)

    def _start_discovery(self, bus, manager, objects, calls, generation):
        self._check(generation)
        dbus = self.dbus
        path = next((p for p, ifaces in objects.items() if "org.bluez.Adapter1" in ifaces), None)
        if path is None:
            self._recover_if_stalled(self.adapter_path, objects, generation)
            raise ScanUnavailable("No Bluetooth adapter found")
        with self._lifecycle:
            self._check_locked(generation)
            self.adapter_path = path
        adapter = dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.Adapter1")
        props = dbus.Interface(bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties")
        try:
            if not props.Get("org.bluez.Adapter1", "Powered", **calls):
                self._check(generation)
                props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True), **calls)
            self._check(generation)
            adapter.SetDiscoveryFilter({"Transport": dbus.String("le"), "DuplicateData": dbus.Boolean(True)}, **calls)
            self._check(generation)
            adapter.StartDiscovery(**calls)
        except dbus.exceptions.DBusException as exc:
            self._check(generation)
            if self.recovery is not None:
                try:
                    self._recover_if_stalled(path, manager.GetManagedObjects(timeout=3), generation)
                except dbus.exceptions.DBusException:
                    pass
            raise ScanUnavailable(ble_refusal(exc.get_dbus_name(), str(exc))) from exc
        if self.recovery is not None and not self.recovery.begin():
            raise ScanUnavailable("Bluetooth discovery stopped")
        # Only a fully started scanner is kept, so a refusal (Bluetooth blocked, adapter
        # still powering up) is retried on the next scan instead of silently finding nothing.
        with self._lifecycle:
            self._check_locked(generation)
            self.bus, self.manager, self.adapter_path, self.adapter = bus, manager, path, adapter
            self._opening = None
            self.started = True

    def scan(self):
        with self._lifecycle:
            generation, started = self._generation, self.started
        if not started:
            self.open(_expected=generation)
        with self._lifecycle:
            # open() either kept a concurrently completed attempt or created exactly one newer attempt.
            if self._generation not in (generation, generation + int(not started)):
                raise ScanUnavailable("Bluetooth discovery stopped")
            generation, manager, adapter_path = self._generation, self.manager, self.adapter_path
            if not self.started:
                raise ScanUnavailable("Bluetooth discovery stopped")
        objects = self._snapshot(manager, generation)
        self._recover_if_stalled(adapter_path, objects, generation)
        if self.recovery is not None and self.recovery.take_quiet_restart():
            self._restarted = time.monotonic()
            self._restart(generation)
            return []
        if not self._discovering(objects, adapter_path):
            now = time.monotonic()
            if self._restarted is not None and now - self._restarted < RESTART_SECONDS:
                return []
            self._restarted = now
            generation = self._restart(generation)
            with self._lifecycle:
                self._check_locked(generation)
                manager, adapter_path = self.manager, self.adapter_path
            # BlueZ may keep devices from the previous discovery session in its cache.
            objects = self._snapshot(manager, generation)
            if not self._discovering(objects, adapter_path):
                return []
        seen = []
        for path, interfaces in objects.items():
            device = interfaces.get("org.bluez.Device1")
            if not device or not str(path).startswith(str(adapter_path) + "/") or "RSSI" not in device:
                continue
            try:
                seen.append(self._record(device))
            except Exception:
                faults.note("Reading a Bluetooth device")
        self._check(generation)
        return seen

    def _snapshot(self, manager, generation):
        try:
            objects = manager.GetManagedObjects(byte_arrays=True, timeout=CALL_TIMEOUT)
        except self.dbus.exceptions.DBusException as exc:
            self._close_discovery(generation=generation)
            raise ScanUnavailable("Bluetooth service stopped") from exc
        self._check(generation)
        return objects

    def _restart(self, generation):
        next_generation = self._close_discovery(generation=generation)
        if next_generation is None:
            raise ScanUnavailable("Bluetooth discovery stopped")
        self.open(_expected=next_generation)
        return next_generation + 1

    def _recover_if_stalled(self, path, objects, generation):
        self._check(generation)
        if self.recovery is not None and path and self.recovery.check(path, objects):
            # The USB reset removes the old discovery session. Don't wait on
            # the timed-out controller again before reopening the scan.
            self._close_discovery(stop=False, generation=generation)
            raise ScanUnavailable(RECONNECTING)

    def _discovering(self, objects, path):
        """False once BlueZ dropped the scan: the adapter was removed, powered off or stopped discovery."""
        adapter = objects.get(path, {}).get("org.bluez.Adapter1")
        return adapter is not None and bool(adapter.get("Powered", True)) and bool(adapter.get("Discovering", True))

    @staticmethod
    def _record(device):
        manufacturer = {int(k): bytes(v) for k, v in device.get("ManufacturerData", {}).items()}
        service_data = {str(k): bytes(v) for k, v in device.get("ServiceData", {}).items()}
        uuids = [str(u) for u in device.get("UUIDs", [])]
        name = str(device.get("Name", "")) if "Name" in device else ""
        return {"address": str(device.get("Address", "")).upper(),
                "address_type": 0 if str(device.get("AddressType", "random")) == "public" else 1,
                "rssi": int(device["RSSI"]), "name": name, "uuids": uuids,
                "manufacturer": manufacturer, "service_data": service_data,
                "tx_power": int(device["TxPower"]) if "TxPower" in device else None,
                "appearance": int(device["Appearance"]) if "Appearance" in device else None,
                "classic": "Class" in device and str(device.get("AddressType", "")) == "public"
                and not device.get("ManufacturerData") and not device.get("ServiceData")}

    def close(self):
        self._close_discovery()
        if self.recovery is not None:
            self.recovery.close()

    def _close_discovery(self, *, stop=True, generation=None):
        with self._lifecycle:
            if generation is not None and generation != self._generation:
                return None
            self._generation += 1
            next_generation = self._generation
            bus, adapter, started, opening = self.bus, self.adapter, self.started, self._opening
            self.started = False
            self.bus = self.adapter = self.manager = self._opening = None
        if opening is not None:
            with suppress(Exception):
                opening.close()
        if stop and started and adapter is not None:
            with suppress(Exception):
                adapter.StopDiscovery(timeout=STOP_TIMEOUT)
        if bus is not None:
            with suppress(Exception):
                bus.close()
        return next_generation
