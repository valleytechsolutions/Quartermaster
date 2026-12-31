"""Bluetooth scanning through BlueZ over D-Bus. It never connects to or pairs with a device."""

from array import array
from bisect import bisect_left
from contextlib import contextmanager, suppress
import hashlib
import struct
from threading import RLock
import time

from quartermaster.system.bluetooth_health import DiscoveryHealth
from quartermaster.radio.wifi import ScanUnavailable
from quartermaster.system import faults, hardware, radio_choices

RESTART_SECONDS = 5.0
RECONNECTING = "Bluetooth controller timed out. Reconnecting…"
OBSERVATION_LIMIT = 20000
MIN_POLL_IDLE = 0.05


def fresh_observation(item, previous):
    """A changed BlueZ observation, including evidence arriving later at an unchanged signal strength.

    Identical cached snapshots are not new receptions. Only a small fingerprint is retained for each address.
    """
    address = item.get("address")
    if not address:
        return False
    fields = (item.get("address_type", 1), bool(item.get("classic")), item.get("name") or "",
              tuple(sorted(str(value) for value in item.get("uuids") or ())),
              tuple(sorted((int(key), bytes(value)) for key, value in (item.get("manufacturer") or {}).items())),
              tuple(sorted((str(key), bytes(value)) for key, value in (item.get("service_data") or {}).items())),
              bytes(item.get("raw_ad") or b""), item.get("tx_power"), item.get("appearance"))
    stamp = (item["rssi"], hashlib.blake2s(repr(fields).encode("utf-8", "replace"), digest_size=16).digest())
    if isinstance(previous, SnapshotObservations):
        return previous.observe(address, stamp)
    if previous.get(address) == stamp:
        return False
    previous.pop(address, None)
    if len(previous) >= OBSERVATION_LIMIT:
        previous.pop(next(iter(previous)))
    previous[address] = stamp
    return True


_STAMP = struct.Struct("!q16s")


class SnapshotObservations:
    """Compact fingerprints for a complete BlueZ cache, without FIFO churn.

    The last complete cache is sorted integer addresses and packed stamps, not
    retained advertisements. Integer-array search avoids Python per-key loops.
    A poll marks existing entries in a bitmap and retains only changed stamps.
    Missing addresses retire only after a fully consumed, valid snapshot. A
    failed or cancelled poll keeps prior entries and the changes already seen.
    The small dictionary API used by node reports remains separate.
    """

    def __init__(self):
        self.clear()

    def clear(self):
        self._keys = array("Q")
        self._block = b""
        self._fallback = {}
        self._seen = self._updates = self._fallback_seen = None

    def __len__(self):
        return len(self._keys) + len(self._fallback)

    @contextmanager
    def snapshot(self, records):
        if self._seen is not None:
            raise RuntimeError("Bluetooth snapshot already in progress")
        self._seen = bytearray((len(self._keys) + 7) // 8)
        self._updates, self._fallback_seen = {}, set()
        complete = False
        try:
            yield
            complete = bool(getattr(records, "complete", False))
        finally:
            self._finish(complete)

    def _find(self, address):
        index = bisect_left(self._keys, address)
        return index if index < len(self._keys) and self._keys[index] == address else None

    def observe(self, address, stamp):
        if self._seen is None:
            raise RuntimeError("Bluetooth observation outside its snapshot")
        key = None
        try:
            # BlueZ supplies canonical MAC addresses and integer RSSI. Keep an
            # unusual caller's values exactly rather than round or discard them.
            raw = bytes.fromhex(address.replace(":", ""))
            if len(raw) != 6:
                raise ValueError("noncanonical observation")
            key = int.from_bytes(raw, "big")
            if type(stamp[0]) is not int:
                raise ValueError("noncanonical observation")
            value = _STAMP.pack(*stamp)
        except (AttributeError, TypeError, ValueError, OverflowError, struct.error):
            self._fallback_seen.add(address)
            old = self._fallback.get(address)
            if old is None and key is not None:
                index = self._find(key)
                value = self._updates.get(key)
                if value is None and index is not None:
                    offset = index * _STAMP.size
                    value = self._block[offset:offset + _STAMP.size]
                if value is not None:
                    old = _STAMP.unpack(value)
            changed = old != stamp
            self._fallback[address] = stamp
            return changed
        index = self._find(key)
        if index is not None:
            self._seen[index // 8] |= 1 << (index % 8)
        old = self._updates.get(key)
        if old is None and index is not None:
            offset = index * _STAMP.size
            old = self._block[offset:offset + _STAMP.size]
        if address in self._fallback:
            changed = self._fallback.pop(address) != stamp
            self._updates[key] = value
            return changed
        if old == value:
            return False
        self._updates[key] = value
        return True

    def _finish(self, complete):
        try:
            block, updates, seen = self._block, self._updates, self._seen
            count = len(self._keys)
            all_seen = not complete or all(
                seen[index // 8] & (1 << (index % 8)) for index in range(count))
            if updates or not all_seen:
                # Merge in order; unchanged polls allocate no new byte block.
                # Sorting only changed addresses avoids a full tuple list on
                # every poll, even when BlueZ retains a large drive history.
                changed = iter(sorted(updates))
                key = next(changed, None)
                result = bytearray()
                keys = array("Q")
                for index, address in enumerate(self._keys):
                    offset = index * _STAMP.size
                    while key is not None and key < address:
                        keys.append(key)
                        result.extend(updates[key])
                        key = next(changed, None)
                    if key == address:
                        keys.append(key)
                        result.extend(updates[key])
                        key = next(changed, None)
                    elif not complete or seen[index // 8] & (1 << (index % 8)):
                        keys.append(address)
                        result.extend(block[offset:offset + _STAMP.size])
                while key is not None:
                    keys.append(key)
                    result.extend(updates[key])
                    key = next(changed, None)
                self._keys, self._block = keys, bytes(result)
            if complete and self._fallback:
                self._fallback = {key: value for key, value in self._fallback.items()
                                  if key in self._fallback_seen}
        finally:
            self._seen = self._updates = self._fallback_seen = None


def poll_delay(interval, began, now):
    """Honor the configured start-to-start cadence while leaving a small idle period under heavy load."""
    interval = max(0.0, float(interval))
    return max(min(interval, MIN_POLL_IDLE), interval - max(0.0, now - began))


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


class _DeviceRecords:
    """A single-owner snapshot iterator that can also be released before its first read."""

    def __init__(self, objects, adapter_path, record):
        self._items = iter(objects.items())
        self._prefix = str(adapter_path).rstrip("/") + "/"
        self._record = record
        self.complete = False
        self._valid = True

    def __iter__(self):
        return self

    def __next__(self):
        if self._items is not None:
            for path, interfaces in self._items:
                device = interfaces.get("org.bluez.Device1")
                if not device or not str(path).startswith(self._prefix) or "RSSI" not in device:
                    continue
                try:
                    return self._record(device)
                except Exception:
                    self._valid = False
                    faults.note("Reading a Bluetooth device")
            self.complete = self._valid
            self.close()
        raise StopIteration

    def close(self):
        self._items = self._record = None


class BleScanner:
    """BlueZ discovery over D-Bus; one long-lived connection keeps discovery on."""

    name = "BLE"

    def __init__(self, recovery=None, source="auto", adapters=None, assignments=None, prefer_internal=False,
                 active=lambda: True, clock=time.monotonic):
        self.bus = self.adapter = self.manager = None
        self.adapter_path = None
        self.started = False
        self._restarted = None
        self.recovery = recovery
        self.source = source
        self.prefer_internal = prefer_internal
        self.assignments = dict(assignments or {})
        self.adapters = hardware.bluetooth_adapters if adapters is None else adapters
        self._active = active
        self._lock = RLock()
        self._generation = 0
        self._ever_started = False
        self._identity = None
        self._expected = None
        self.health = DiscoveryHealth(active=active, clock=clock)

    def _guard(self, generation):
        if generation != self._generation or not self._active():
            raise ScanUnavailable("Bluetooth discovery stopped")

    @staticmethod
    def _controller_identity(path, objects):
        adapter = objects.get(path, {}).get("org.bluez.Adapter1", {})
        address = str(adapter.get("Address", ""))
        return (str(path), address) if address else None

    def open(self, *, expected=None, generation=None):
        """Connect to BlueZ and start LE discovery. Safe to call again after a refusal."""
        with self._lock:
            generation = self._generation if generation is None else generation
            self._guard(generation)
            if self.started:
                return self
            expected = self._expected if expected is None else expected
        calls = {"timeout": 4}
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
                bus = dbus.SystemBus(private=True)
                manager = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
                objects = manager.GetManagedObjects(**calls)
            except dbus.exceptions.DBusException as exc:
                if "AccessDenied" in str(exc.get_dbus_name()):
                    raise ScanUnavailable(ble_refusal(exc.get_dbus_name())) from exc
                raise ScanUnavailable("Bluetooth service (bluetoothd) is not running") from exc
            self._start_discovery(bus, manager, objects, calls, generation=generation, expected=expected)
            return self
        finally:
            if bus is not None and bus is not self.bus:
                with suppress(Exception):
                    bus.close()

    def _start_discovery(self, bus, manager, objects, calls, *, generation=None, expected=None):
        generation = self._generation if generation is None else generation
        self._guard(generation)
        dbus = self.dbus
        available = [p for p, ifaces in objects.items() if "org.bluez.Adapter1" in ifaces]
        if self.source == "auto" and self.prefer_internal and not any(
                mode == "selected" for mode in self.assignments.values()):
            radios = self.adapters()
            eligible = radio_choices.bluetooth_names(radios, self.source, self.assignments)
            internal = {r["name"] for r in radios if r.get("external") is False and r["name"] in eligible}
            path = next((p for p in available if str(p).rsplit("/", 1)[-1] in internal), None)
            if path is None:
                path = next((p for p in available if str(p).rsplit("/", 1)[-1] in eligible), None)
        elif self.source == "auto" and not self.assignments:
            path = next(iter(available), None)
        else:
            eligible = radio_choices.bluetooth_names(self.adapters(), self.source, self.assignments)
            path = next((p for p in available if str(p).rsplit("/", 1)[-1] in eligible), None)
        if path is None:
            if self.assignments:
                self.adapter_path = None
            else:
                self._recover_if_stalled(self.adapter_path, objects)
            missing = {"external": "No USB Bluetooth adapter found",
                       "internal": "No built-in Bluetooth adapter found"}
            if self.assignments:
                raise ScanUnavailable("No selected Bluetooth radio found. Check Radio assignments.")
            raise ScanUnavailable(missing.get(self.source, "No Bluetooth adapter found"))
        if expected is not None:
            target = expected[0]
            allowed = self.source == "auto" and not self.assignments and not self.prefer_internal
            if allowed or str(target).rsplit("/", 1)[-1] in eligible:
                path = target if target in available else None
        identity = self._controller_identity(path, objects)
        if expected is not None and identity != expected:
            raise ScanUnavailable("Selected Bluetooth radio changed. Waiting for its assignment.")
        adapter = dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.Adapter1")
        props = dbus.Interface(bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties")
        try:
            if not props.Get("org.bluez.Adapter1", "Powered", **calls):
                if self._ever_started and self.recovery is None:
                    raise ScanUnavailable("Bluetooth is switched off. Enable it in system settings.")
                self._guard(generation)
                props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True), **calls)
            self._guard(generation)
            adapter.SetDiscoveryFilter({"Transport": dbus.String("le"), "DuplicateData": dbus.Boolean(True)}, **calls)
            self._guard(generation)
            adapter.StartDiscovery(**calls)
        except dbus.exceptions.DBusException as exc:
            if self.recovery is not None:
                try:
                    self._recover_if_stalled(path, manager.GetManagedObjects(timeout=3))
                except dbus.exceptions.DBusException:
                    pass
            raise ScanUnavailable(ble_refusal(exc.get_dbus_name(), str(exc))) from exc
        if self.recovery is not None and not self.recovery.begin():
            raise ScanUnavailable("Bluetooth discovery stopped")
        # Only a fully started scanner is kept, so a refusal (Bluetooth blocked, adapter
        # still powering up) is retried on the next scan instead of silently finding nothing.
        with self._lock:
            self._guard(generation)
            self.bus, self.manager, self.adapter_path, self.adapter = bus, manager, path, adapter
            self.started = self._ever_started = True
            self._identity = identity
            self._expected = None
            self.health.begin(identity)

    def observed(self):
        """Called only for a fresh local observation, before recording filters."""
        self.health.observed()

    def recovery_status(self):
        return dict(self.health.status(), discovery_active=bool(self.started))

    def scan(self):
        """Return one complete snapshot for callers that require a reusable list."""
        return list(self.iter_scan())

    def iter_scan(self):
        """Read a snapshot now and convert its records as they are consumed.

        Discovery and service errors remain synchronous. Exhausting or closing
        the iterator releases the raw snapshot, without retaining a second full
        list of unchanged cached devices between polls.
        """
        self._guard(self._generation)
        if not self.started:
            self.open()
        generation, path = self._generation, self.adapter_path
        if self.assignments:
            eligible = radio_choices.bluetooth_names(self.adapters(), self.source, self.assignments)
            if str(self.adapter_path).rsplit("/", 1)[-1] not in eligible:
                # hci numbers can be reused after unplugging. Do not read or reset a replacement controller.
                self._close_discovery(stop=False)
                self.adapter_path = None
                raise ScanUnavailable("Selected Bluetooth radio changed. Waiting for its assignment.")
        try:
            objects = self.manager.GetManagedObjects(byte_arrays=True, timeout=4)
        except self.dbus.exceptions.DBusException as exc:
            self._close_discovery()
            raise ScanUnavailable("Bluetooth service stopped") from exc
        self._guard(generation)
        identity = self._controller_identity(path, objects)
        if self._identity is not None and identity is not None and identity != self._identity:
            self._close_discovery(stop=False)
            raise ScanUnavailable("Selected Bluetooth radio changed. Waiting for its assignment.")
        controller = objects.get(path, {}).get("org.bluez.Adapter1", {})
        if controller.get("Powered") is False:
            self._close_discovery()
            raise ScanUnavailable("Bluetooth is switched off. Enable it in system settings.")
        self._recover_if_stalled(self.adapter_path, objects)
        if self.recovery is not None and self.recovery.take_quiet_restart():
            self._restarted = time.monotonic()
            token = self._close_discovery(expected_generation=generation)
            self.open(generation=token)
            return iter(())
        if not self._discovering(objects):
            now = time.monotonic()
            if self._restarted is None or now - self._restarted >= RESTART_SECONDS:
                self._restarted = now
                token = self._close_discovery(expected_generation=generation)
                self.open(generation=token)
        elif self.recovery is None and self._identity is not None and self.health.quiet_due():
            # Silence is not proof of a controller fault. Renew only our own
            # discovery lease, never the service, controller power or USB bus.
            try:
                self._renew_discovery(generation)
            except Exception:
                self.health.restarted(False)
                raise
            else:
                self.health.restarted(True)
        return _DeviceRecords(objects, path, self._record)

    def _renew_discovery(self, generation):
        target = self._identity
        self._guard(generation)
        self._expected = target
        try:
            properties = self.dbus.Interface(self.bus.get_object("org.bluez", self.adapter_path),
                                             "org.freedesktop.DBus.Properties")
            props = properties.GetAll("org.bluez.Adapter1", timeout=4)
        except self.dbus.exceptions.DBusException as exc:
            self._close_discovery()
            raise ScanUnavailable("Bluetooth service stopped") from exc
        self._guard(generation)
        identity = (str(self.adapter_path), str(props.get("Address", "")))
        if target is None or identity != target:
            self._close_discovery(stop=False)
            raise ScanUnavailable("Selected Bluetooth radio changed. Waiting for its assignment.")
        blocked = hardware.bluetooth_blocks().get(str(self.adapter_path).rsplit("/", 1)[-1])
        if not props.get("Powered") or blocked:
            self._close_discovery()
            raise ScanUnavailable("Bluetooth is switched off. Enable it in system settings.")
        token = self._close_discovery(expected_generation=generation)
        self.open(expected=target, generation=token)

    def _recover_if_stalled(self, path, objects):
        if self.recovery is not None and path and self.recovery.check(path, objects):
            # The USB reset removes the old discovery session. Don't wait on
            # the timed-out controller again before reopening the scan.
            self._close_discovery(stop=False)
            raise ScanUnavailable(RECONNECTING)

    def _discovering(self, objects):
        """False once BlueZ dropped the scan: the adapter was removed, powered off or stopped discovery."""
        adapter = objects.get(self.adapter_path, {}).get("org.bluez.Adapter1")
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
        self._expected = None
        self.health.close()
        if self.recovery is not None:
            self.recovery.close()

    def _close_discovery(self, *, stop=True, expected_generation=None):
        with self._lock:
            if expected_generation is not None:
                self._guard(expected_generation)
            self._generation += 1
            token = self._generation
            bus, adapter, started = self.bus, self.adapter, self.started
            self.started = False
            self.bus = self.adapter = self.manager = None
        if stop and started and adapter is not None:
            with suppress(Exception):
                adapter.StopDiscovery(timeout=3)
        if bus is not None:
            with suppress(Exception):
                bus.close()
        return token
