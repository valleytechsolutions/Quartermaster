"""Fox hunt: every radio that can hear one chosen device listens for it alone, and its signal becomes a heat level.

Recon stops first, so nothing else uses the radios. A Wi-Fi device is heard best by a USB adapter in monitor mode
held on the device's own channel, which hears every beacon it sends. The hunt asks the radio helper for it whatever
Deep scan is set to, and gives it back when the hunt ends. Every other adapter that covers the device's band scans
for it too, through the helper on that one channel. A Bluetooth device is heard by every Bluetooth adapter at once,
with BlueZ reporting each advertisement. Many Bluetooth devices change their address every few minutes; the hunt
follows the device to its new address by what it advertises.

Up close the top level keeps its own scale up to a reading taken almost touching the device, so the meter and the
beeps still tell a step closer from a step away once the hunt says HOLY MOLY!.

The readings are smoothed as POOM's Fox Hunt (MIT, THE POOM) does: the median of the last few readings, then a
moving average, and a level only changes back down after the signal falls 3 dB below the step it climbed. Readings of
one radio at a time steer the meter, the one that hears the device most often, because two radios of different
gains would make it jump.
"""

from collections import deque
import threading
import time

from quartermaster.alerts.fox_sound import FoxSound
from quartermaster.radio import helper_client
from quartermaster.radio.monitor import radiotap
from quartermaster.radio.wifi import AdapterScanner, WifiFleet, band_of, channel_of
from quartermaster.logbook.tracker import distance_m
from quartermaster.system import faults, hardware, ownership

LEVELS = ("VERY COLD", "COLD", "WARM", "WARMER", "HOT", "VERY HOT", "HOLY MOLY!")
HOLY = len(LEVELS) - 1
# The signal in dBm at which each level after the first begins. Wi-Fi devices send far louder than Bluetooth ones,
# so the same reading means a longer way off.
STEPS = {"ble": (-85.0, -78.0, -71.0, -64.0, -57.0, -48.0), "wifi": (-82.0, -74.0, -66.0, -58.0, -50.0, -40.0)}
# The quietest reading the meter shows, and the reading almost touching the device, where HOLY MOLY! is full.
SPAN = {"ble": (-95.0, -22.0), "wifi": (-92.0, -14.0)}
REFERENCE_1M = -59.0
MOST_OFFSET = 12.0
HYSTERESIS = 3.0
RING = 6
ALPHA, ALPHA_SLOW = 0.3, 0.55
TREND_SECONDS, TREND_DB = 1.5, 2.0
FRESH, HOLD, LONGEST_HOLD = 2.5, 5.0, 30.0
OLDEST = 10.0
PULSE = 0.05
RATE_SECONDS = 5.0
HISTORY_SECONDS = 60.0
BLE_POLL = 0.1
BLE_CHECK = 5.0
UPKEEP = 4.0
MONITOR_DWELL = 1000
MONITOR_AGAIN = 20.0
ROTATE_AFTER = 6.0
SEARCH_EVERY = 1.0
LOOKALIKE_DB = 8.0
CLEAR_DB = 6.0
APPLE = 0x004C
TRAIL_STEP_M = 3.0
TRAIL_POINTS = 900
HOT_SPOT_DB = 3.0

STARTING, LISTENING, LIVE, COASTING, LOST = "starting", "listening", "live", "coasting", "lost"


def level_for(rssi, steps, current=None):
    """The heat level of a smoothed reading. It climbs at each step, and drops back only once the reading is
    HYSTERESIS dB under the step it climbed."""
    level = 0 if current is None else current
    while level < HOLY and rssi >= steps[level]:
        level += 1
    while level > 0 and rssi < steps[level - 1] - HYSTERESIS:
        level -= 1
    return level


def within(rssi, level, steps, span):
    """How far through its level the reading is, from 0 at the level's step to 1 at the next one."""
    low = steps[level - 1] if level > 0 else span[0]
    high = steps[level] if level < HOLY else span[1]
    return max(0.0, min(1.0, (rssi - low) / (high - low))) if high > low else 1.0


def calibration(device):
    """How much louder than a usual tag the device says it sends, from an iBeacon's power at 1 m or the TX power a
    Bluetooth advertisement carries. Zero when it says nothing. Bounded, as a few devices say odd things."""
    if device.get("transport") != "ble":
        return 0.0
    beacon = device.get("beacon") or {}
    at_1m = beacon.get("measured_power")
    if not isinstance(at_1m, (int, float)) and isinstance(device.get("tx_power"), (int, float)):
        at_1m = device["tx_power"] - 41
    if not isinstance(at_1m, (int, float)) or not -100 <= at_1m <= 10:
        return 0.0
    return max(-MOST_OFFSET, min(MOST_OFFSET, at_1m - REFERENCE_1M))


def hot_spot(trail):
    """Where a trail of (latitude, longitude, signal) was hottest: the middle of every point within HOT_SPOT_DB of
    the strongest, so one lucky reading does not pull it off. (latitude, longitude, signal, points) or None."""
    if not trail:
        return None
    best = max(point[2] for point in trail)
    near = [point for point in trail if point[2] >= best - HOT_SPOT_DB]
    return sum(p[0] for p in near) / len(near), sum(p[1] for p in near) / len(near), best, len(near)


def fingerprint(props):
    """What a Bluetooth device advertises that stays the same when it changes its address: who made it and the kind
    and size of what it sends, its services and its name. None when it advertises nothing to know it by."""
    makers = []
    for company, payload in dict(props.get("ManufacturerData") or {}).items():
        payload = bytes(bytearray(payload))
        makers.append((int(company), payload[0] if int(company) == APPLE and payload else None, len(payload)))
    uuids = tuple(sorted(str(u).lower() for u in props.get("UUIDs") or ()))
    service = tuple(sorted(str(k).lower() for k in dict(props.get("ServiceData") or {})))
    name = str(props.get("Name") or "")
    if not makers and not uuids and not service and not name:
        return None
    appearance = props.get("Appearance")
    return (tuple(sorted(makers)), uuids, service, name, int(appearance) if appearance is not None else None)


def pick_lookalike(candidates, last):
    """The new address to follow from those that advertise just as the hunted device did: the only one, or the one
    whose signal is nearest the last reading when no other comes close to it. None while it is not clear."""
    if not candidates:
        return None
    if len(candidates) == 1:
        return next(iter(candidates))
    if last is None:
        return None
    ranked = sorted(candidates.items(), key=lambda item: abs(item[1] - last))
    nearest, gap = ranked[0], abs(ranked[0][1] - last)
    if gap <= LOOKALIKE_DB and abs(ranked[1][1] - last) - gap >= CLEAR_DB:
        return nearest[0]
    return None


def _median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


class Tracker:
    """The readings of the hunted device turned into a smoothed signal, a heat level, a trend and a peak.

    Thread-safe: radios add readings from their own threads and the screen reads a snapshot."""

    def __init__(self, transport, offset=0.0, clock=time.monotonic, gps=None):
        self.transport = transport if transport in STEPS else "wifi"
        self.steps = tuple(step + offset for step in STEPS[self.transport])
        self.span = tuple(edge + offset for edge in SPAN[self.transport])
        self.offset = offset
        self.clock, self.gps = clock, gps
        self.lock = threading.Lock()
        self.sources = {}
        self.lead = None
        self.ring = deque(maxlen=RING)
        self.smoothed = self.level = self.peak = self.peak_fix = None
        self.raw = None
        self.trend, self._trend_ref = 0, None
        self.history = deque()
        self.heard = 0
        self.last_heard = None
        self.trail = deque(maxlen=TRAIL_POINTS)

    def add(self, rssi, source, when=None):
        """One reading from one radio. Returns whether it steered the meter."""
        if not isinstance(rssi, (int, float)) or not -127 < rssi < 20:
            return False
        now = self.clock()
        when = now if when is None else min(when, now)
        if now - when > OLDEST:
            return False
        with self.lock:
            entry = self.sources.setdefault(source, {"times": deque(maxlen=64), "count": 0, "last": None,
                                                     "rssi": None})
            entry["times"].append(when)
            entry["count"] += 1
            entry["rssi"] = rssi
            entry["last"] = when if entry["last"] is None else max(entry["last"], when)
            self.heard += 1
            self.last_heard = when if self.last_heard is None else max(self.last_heard, when)
            lead = self._choose_lead(now)
            if source != lead:
                return False
            if lead != self.lead:
                self.lead = lead
                self.ring.clear()
                self.smoothed = None
            self.raw = rssi
            self.ring.append(rssi)
            middle = _median(self.ring)
            alpha = ALPHA if self._rate(entry, now) >= 3.0 else ALPHA_SLOW
            self.smoothed = middle if self.smoothed is None else self.smoothed + alpha * (middle - self.smoothed)
            self.level = level_for(self.smoothed, self.steps, self.level)
            self.history.append((now, self.smoothed))
            while self.history and now - self.history[0][0] > HISTORY_SECONDS:
                self.history.popleft()
            fix = self.gps.snapshot() if self.gps is not None else {}
            place = (fix["latitude"], fix["longitude"]) if fix.get("valid") else None
            if self.peak is None or self.smoothed > self.peak:
                self.peak = self.smoothed
                self.peak_fix = place or self.peak_fix
            if place is not None:
                self._walked(place, self.smoothed)
            if self._trend_ref is None:
                self._trend_ref = (now, self.smoothed)
            elif now - self._trend_ref[0] >= TREND_SECONDS:
                change = self.smoothed - self._trend_ref[1]
                self.trend = 1 if change > TREND_DB else -1 if change < -TREND_DB else 0
                self._trend_ref = (now, self.smoothed)
            return True

    def _walked(self, place, value):
        """The trail: one point every few meters walked, holding the strongest smoothed signal heard there."""
        last = self.trail[-1] if self.trail else None
        if last is not None and distance_m(place, last[:2]) < TRAIL_STEP_M:
            if value > last[2]:
                self.trail[-1] = (last[0], last[1], value)
            return
        self.trail.append((place[0], place[1], value))

    def hot_spot(self):
        with self.lock:
            return hot_spot(list(self.trail))

    @staticmethod
    def _rate(entry, now):
        recent = [t for t in entry["times"] if now - t <= RATE_SECONDS]
        if len(recent) < 2:
            return float(len(recent)) / RATE_SECONDS
        return (len(recent) - 1) / max(0.5, now - recent[0])

    def _gap(self, entry):
        times = list(entry["times"])[-8:]
        if len(times) < 3:
            return 0.0
        return _median([b - a for a, b in zip(times, times[1:])])

    def _windows(self, entry):
        """How long a reading of this radio stays fresh, and how long the meter coasts on it after that. A radio
        that scans every few seconds gets longer windows than one that hears every beacon."""
        gap = self._gap(entry) if entry else 0.0
        return max(FRESH, 2.5 * gap), min(LONGEST_HOLD, max(HOLD, 4.0 * gap))

    def _choose_lead(self, now):
        current = self.sources.get(self.lead)
        if current is not None and now - current["last"] <= self._windows(current)[0]:
            return self.lead
        fresh = [(self._rate(e, now), e["rssi"], name) for name, e in self.sources.items()
                 if now - e["last"] <= self._windows(e)[0]]
        if not fresh:
            return self.lead if current is not None else next(iter(self.sources), None)
        return max(fresh)[2]

    def heat(self):
        """(live, level, how far through it) for the sound, without copying the history."""
        now = self.clock()
        with self.lock:
            entry = self.sources.get(self.lead)
            if self.level is None or entry is None or now - entry["last"] > self._windows(entry)[0]:
                return False, 0, 0.0
            return True, self.level, within(self.smoothed, self.level, self.steps, self.span)

    def reset_peak(self):
        """Start the peak and the trail again from here, as after walking into another building."""
        with self.lock:
            self.peak, self.peak_fix = self.smoothed, None
            self.trail.clear()

    def snapshot(self):
        now = self.clock()
        with self.lock:
            entry = self.sources.get(self.lead)
            fresh, hold = self._windows(entry)
            age = None if self.last_heard is None else max(0.0, now - (entry["last"] if entry else self.last_heard))
            if self.last_heard is None:
                state = LISTENING
            elif age <= fresh:
                state = LIVE
            elif age <= hold:
                state = COASTING
            else:
                state = LOST
                self.ring.clear()
                self.smoothed = self.level = None
                self.trend, self._trend_ref = 0, None
            level = self.level
            place = within(self.smoothed, level, self.steps, self.span) if level is not None else 0.0
            sources = [{"name": name, "rate": round(self._rate(e, now), 1), "rssi": e["rssi"], "count": e["count"],
                        "age": max(0.0, now - e["last"]), "lead": name == self.lead}
                       for name, e in self.sources.items()]
            return {"state": state, "level": level, "within": place, "smoothed": self.smoothed, "raw": self.raw,
                    "peak": self.peak, "peak_fix": self.peak_fix, "trend": self.trend if state == LIVE else 0,
                    "age": age, "heard": self.heard, "history": list(self.history), "now": now,
                    "trail": list(self.trail),
                    "sources": sorted(sources, key=lambda s: (not s["lead"], -s["rate"])), "steps": self.steps,
                    "span": self.span, "rate": round(self._rate(entry, now), 1) if entry else 0.0}


def target_of(device):
    """What a fox hunt needs to know of a device from Recon's live list."""
    transport = device.get("transport", "wifi")
    freq = device.get("frequency")
    freq = int(freq) if isinstance(freq, (int, float)) and freq > 0 else None
    return {"transport": transport, "address": str(device.get("address") or "").upper(),
            "name": device.get("name") or "", "category": device.get("category"), "label": device.get("label"),
            "vendor": device.get("vendor"), "frequency": freq,
            "channel": device.get("channel") or channel_of(freq), "address_type": device.get("address_type"),
            "offset": calibration(device), "first_rssi": device.get("rssi")}


class FoxScanner(AdapterScanner):
    """An adapter's scans, through the radio helper on the hunted device's channel alone when it can."""

    freqs = None

    def _helper_sweep(self, helper):
        from quartermaster.radio.helper_client import HelperError
        try:
            if self.freqs:
                text = helper.request("scan", iface=self.interface, freqs=list(self.freqs))["text"]
            else:
                text = helper.request("scan", iface=self.interface)["text"]
        except HelperError as exc:
            self.last_error = str(exc)[:80]
            if "busy" not in str(exc).lower():
                self.adapter = dict(self.adapter, helper=None)
            return None
        self.method = "helper"
        return text


class BleWatch:
    """The hunted Bluetooth device's signal from every Bluetooth adapter, read from BlueZ ten times a second.

    BlueZ keeps the signal of the last advertisement it heard. A reading counts as new when it differs from the one
    before, which a live device's signal does from one advertisement to the next.

    follow: the device uses a random address, which phones, earbuds and trackers change every few minutes. Once it
    has been quiet for ROTATE_AFTER seconds the watch looks at every device BlueZ hears. A new address, unknown when
    the hunt began, that advertises just as the device did and whose signal is live becomes the one hunted."""

    def __init__(self, address, add, clock=time.monotonic, follow=False, moved=None):
        self.address = address.upper()
        self.add = add
        self.clock = clock
        self.follow, self.moved = follow, moved
        self.error = ""
        self.adapters = []
        self.known = set()
        self.print = None
        self.searching = False
        self.lookalikes = 0
        self.last_rssi = None
        self._heard_at = clock()
        self._searched = 0.0
        self._seen, self._live = {}, set()
        self._stop = threading.Event()
        self._thread = None
        self._last = {}

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name="fox-ble")
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)
        self._close()

    def status(self):
        return [{"label": self.label(path), "kind": "bluetooth", "error": self.error} for path in self.adapters] or \
            ([{"label": "Bluetooth", "kind": "bluetooth", "error": self.error}] if self.error else [])

    @staticmethod
    def label(path):
        name = str(path).rsplit("/", 1)[-1]
        return "Built-in Bluetooth" if name == "hci0" else "Bluetooth %s" % name

    def _open(self):
        from quartermaster.radio.ble import ble_refusal
        try:
            import dbus
        except ImportError:
            self.error = "Bluetooth needs python3-dbus"
            return False
        self.dbus = dbus
        try:
            self.bus = dbus.SystemBus()
            manager = dbus.Interface(self.bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
            objects = manager.GetManagedObjects()
        except dbus.exceptions.DBusException:
            self.error = "Bluetooth service (bluetoothd) is not running"
            return False
        paths = sorted(str(p) for p, ifaces in objects.items() if "org.bluez.Adapter1" in ifaces)
        self._learn(objects)
        started = []
        for path in paths:
            adapter = dbus.Interface(self.bus.get_object("org.bluez", path), "org.bluez.Adapter1")
            props = dbus.Interface(self.bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties")
            try:
                if not props.Get("org.bluez.Adapter1", "Powered"):
                    props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True))
                self._filter(adapter)
                adapter.StartDiscovery()
            except dbus.exceptions.DBusException as exc:
                if "InProgress" not in str(exc.get_dbus_name()):
                    self.error = ble_refusal(exc.get_dbus_name(), str(exc))
                    continue
            started.append(path)
        self.adapters = started
        if not paths:
            self.error = "No Bluetooth adapter found"
        elif started:
            self.error = ""
        return bool(started)

    def _learn(self, objects):
        """Every address BlueZ knows as the hunt begins, none of which can be the device's next one, and what the
        device itself advertises."""
        for ifaces in objects.values():
            device = ifaces.get("org.bluez.Device1")
            if device is None:
                continue
            address = str(device.get("Address", "")).upper()
            self.known.add(address)
            if address == self.address and self.print is None:
                self.print = fingerprint(device)

    def _filter(self, adapter):
        """LE only, every advertisement and, where BlueZ knows the Pattern filter, only this device. While looking
        for its new address, every device."""
        dbus = self.dbus
        base = {"Transport": dbus.String("le"), "DuplicateData": dbus.Boolean(True)}
        if self.searching:
            adapter.SetDiscoveryFilter(base)
            return
        try:
            adapter.SetDiscoveryFilter(dict(base, Pattern=dbus.String(self.address)))
        except dbus.exceptions.DBusException:
            adapter.SetDiscoveryFilter(base)

    def _refilter(self):
        for path in list(self.adapters):
            try:
                self._filter(self.dbus.Interface(self.bus.get_object("org.bluez", path), "org.bluez.Adapter1"))
            except self.dbus.exceptions.DBusException:
                pass

    def search(self, objects=None):
        """One look for the device under a new address. Returns the address it moved to, or None."""
        now = self.clock()
        if not self.searching:
            self.searching = True
            self._seen, self._live = {}, set()
            self._refilter()
        self._searched = now
        if objects is None:
            try:
                manager = self.dbus.Interface(self.bus.get_object("org.bluez", "/"),
                                              "org.freedesktop.DBus.ObjectManager")
                objects = manager.GetManagedObjects()
            except self.dbus.exceptions.DBusException:
                return None
        live = {}
        for ifaces in objects.values():
            device = ifaces.get("org.bluez.Device1")
            if device is None or device.get("RSSI") is None:
                continue
            address = str(device.get("Address", "")).upper()
            if address in self.known or str(device.get("AddressType", "random")) != "random" or \
                    fingerprint(device) != self.print:
                continue
            rssi = int(device["RSSI"])
            if self._seen.setdefault(address, rssi) != rssi:
                self._live.add(address)
            if address in self._live:
                live[address] = rssi
        self.lookalikes = len(live)
        chosen = pick_lookalike(live, self.last_rssi)
        if chosen is not None:
            self.adopt(chosen)
        return chosen

    def adopt(self, address):
        old = self.address
        self.known.add(old)
        self.address = address
        self._last.clear()
        self.searching = False
        self.lookalikes = 0
        self._heard_at = self.clock()
        self._refilter()
        if self.moved is not None:
            self.moved(old, address)

    def _close(self):
        for path in self.adapters:
            try:
                self.dbus.Interface(self.bus.get_object("org.bluez", path), "org.bluez.Adapter1").StopDiscovery()
            except Exception:
                pass
        self.adapters = []

    def _device(self, path):
        return path + "/dev_" + self.address.replace(":", "_")

    def _run(self):
        checked = self.clock()
        while not self._stop.is_set():
            if not self.adapters:
                if not self._open():
                    self._stop.wait(BLE_CHECK)
                    continue
            for path in list(self.adapters):
                self.read(path)
            if self._wants_search():
                try:
                    self.search()
                except Exception:
                    faults.note("Fox hunt looking for a new address")
            if self.clock() - checked >= BLE_CHECK:
                checked = self.clock()
                self._keep_discovering()
            self._stop.wait(BLE_POLL)

    def read(self, path):
        dbus = self.dbus
        try:
            props = dbus.Interface(self.bus.get_object("org.bluez", self._device(path), introspect=False),
                                   "org.freedesktop.DBus.Properties")
            rssi = int(props.Get("org.bluez.Device1", "RSSI"))
        except dbus.exceptions.DBusException:
            return
        except Exception:
            faults.note("Fox hunt Bluetooth reading")
            return
        if self._last.get(path) != rssi:
            self._last[path] = rssi
            self.last_rssi = rssi
            self._heard_at = self.clock()
            if self.searching:
                self.searching = False
                self.lookalikes = 0
                self._refilter()
            self.add(rssi, self.label(path))

    def _wants_search(self):
        now = self.clock()
        return self.follow and self.print is not None and now - self._heard_at >= ROTATE_AFTER and \
            now - self._searched >= SEARCH_EVERY

    def _keep_discovering(self):
        """Start the scan again on an adapter that stopped it, as BlueZ does when an adapter resets."""
        dbus = self.dbus
        for path in list(self.adapters):
            try:
                props = dbus.Interface(self.bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties")
                if not props.Get("org.bluez.Adapter1", "Discovering"):
                    adapter = dbus.Interface(self.bus.get_object("org.bluez", path), "org.bluez.Adapter1")
                    self._filter(adapter)
                    adapter.StartDiscovery()
            except dbus.exceptions.DBusException:
                self.adapters.remove(path)
                self._last.pop(path, None)


class FoxHunt:
    """One fox hunt: the radios set up for one device, its tracker, and everything put back at stop."""

    def __init__(self, cfg, device, gps, adapters=hardware.wifi_adapters, connect=helper_client.connect,
                 fleet=WifiFleet, ble=BleWatch, sound=None, clock=time.monotonic):
        self.cfg = dict(cfg)
        self.target = target_of(device)
        self.gps = gps
        self.adapters_of, self._connect = adapters, connect
        self.fleet_class, self.ble_class = fleet, ble
        self.clock = clock
        self.tracker = Tracker(self.target["transport"], self.target["offset"], clock, gps)
        self.sound = sound if sound is not None else FoxSound(self.cfg.get("fox_volume", "medium"))
        self.state = "idle"
        self.started = 0.0
        self.client = None
        self.helper_state = "off"
        self.monitor = None
        self.fleet = None
        self.ble = None
        self.notes = []
        self.moves = 0
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._monitor_tried = 0.0
        self._scanning = {}

    @property
    def running(self):
        return self.state in (STARTING, "running")

    @property
    def wifi(self):
        return self.target["transport"] == "wifi"

    def start(self):
        if self.running:
            return
        ownership.claim("foxhunt")
        self._stop.clear()
        self.state = STARTING
        self.started = self.clock()
        first = [threading.Thread(target=self._setup, daemon=True, name="fox-setup"),
                 threading.Thread(target=self._pulse, daemon=True, name="fox-pulse")]
        self._threads = list(first)
        self.sound.start()
        for thread in first:
            thread.start()

    def _pulse(self):
        """The sound follows the heat twenty times a second, whatever the screen is doing."""
        while not self._stop.wait(PULSE):
            try:
                self.sound.set(*self._heard())
            except Exception:
                faults.note("Fox hunt sound")

    def _heard(self):
        live, level, place = self.tracker.heat()
        return level, place, live

    def _moved(self, old, new):
        """The hunted device now sends from a new address; the hunt follows it there."""
        self.target["address"] = new
        self.moves += 1

    def set_volume(self, volume):
        self.cfg["fox_volume"] = volume
        self.sound.set_volume(volume)

    def _setup(self):
        try:
            if self.wifi:
                self._setup_wifi()
            else:
                self.ble = self.ble_class(self.target["address"], self.tracker.add, clock=self.clock,
                                          follow=self.target.get("address_type") in (1, 3), moved=self._moved)
                self.ble.start()
            if self._stop.is_set():
                return
            self.state = "running"
            if self.wifi:
                upkeep = threading.Thread(target=self._upkeep, daemon=True, name="fox-upkeep")
                self._threads.append(upkeep)
                upkeep.start()
        except Exception:
            faults.note("Starting a fox hunt")
            self.notes = ["The radios could not be set up. Go back and try again."]
            self.state = "running"

    def _band_adapters(self, adapters):
        band = band_of(self.target["frequency"])
        return [a for a in adapters if a.get("type") != "803" and (not band or not a.get("bands") or
                                                                  band in a.get("bands"))]

    def _setup_wifi(self):
        try:
            adapters = self._band_adapters(self.adapters_of())
        except OSError:
            adapters = []
        self.client, self.helper_state, detail = self._connect()
        if self._stop.is_set():
            return
        if self.client is not None and self.target["frequency"]:
            self._start_monitor(adapters)
        self._refresh(adapters)
        notes = []
        if not adapters:
            band = band_of(self.target["frequency"])
            notes.append("No Wi-Fi adapter here covers %s GHz." % band if band else "No Wi-Fi adapter found.")
        elif self.monitor is None:
            if self.client is None:
                notes.append(helper_client.words(self.helper_state, detail))
            elif not self.target["frequency"]:
                notes.append("Its channel is unknown, so no adapter can wait on it.")
            else:
                notes.append("No spare USB adapter can listen on its channel. Scanning instead.")
        self.notes = notes

    def _start_monitor(self, adapters):
        """One USB adapter in monitor mode on the device's channel. One is enough to hear every beacon, and the
        frames the helper relays do not say which monitor heard them."""
        self._monitor_tried = self.clock()
        freq = self.target["frequency"]
        try:
            helper = self.client.request("adapters")["adapters"]
        except helper_client.HelperError:
            return
        usable = {a["interface"]: a for a in adapters if a.get("external")}
        ranked = sorted((h for h in helper if h.get("interface") in usable and h.get("monitor") and
                         freq in (h.get("freqs") or ()) and not h.get("connected") and not h.get("default_route")),
                        key=lambda h: (-len(usable[h["interface"]].get("bands") or ()), h["interface"]))
        for found in ranked:
            vif = None
            try:
                vif = self.client.request("monitor_start", iface=found["interface"])["vif"]
                self.client.request("hop_plan", vif=vif, plan=[[freq, 20, MONITOR_DWELL]])
                self.client.frames = self._frames
                self.client.request("capture", vif=vif)
            except helper_client.HelperError:
                if vif is not None:
                    try:
                        self.client.request("monitor_stop", vif=vif)
                    except helper_client.HelperError:
                        pass
                continue
            adapter = usable[found["interface"]]
            self.monitor = {"vif": vif, "interface": found["interface"], "label": adapter.get("label") or "USB Wi-Fi",
                            "frames": 0, "since": self.clock()}
            return

    def _frames(self, body):
        """A batch of frames the helper relays. Only frames the hunted device sent count, by the address that sent
        them; the rest are passed over without being read."""
        monitor = self.monitor
        target = self._target_bytes()
        if monitor is None or target not in body:
            return
        batch = helper_client.split_batch(bytes(body))
        if batch is None:
            return
        for raw in batch[4]:
            head = radiotap(raw)
            if head is None:
                continue
            length, end, rssi, _ = head
            if end - length >= 16 and bytes(raw[length + 10:length + 16]) == target and rssi is not None:
                monitor["frames"] += 1
                self.tracker.add(rssi, monitor["label"] + " monitor")

    def _target_bytes(self):
        cached = getattr(self, "_target_cache", None)
        if cached is None:
            try:
                cached = bytes.fromhex(self.target["address"].replace(":", ""))
            except ValueError:
                cached = b"\x00" * 7
            self._target_cache = cached
        return cached

    def _refresh(self, adapters):
        """Every adapter that covers the device's band and is not the monitor scans for it."""
        busy = {self.monitor["interface"]} if self.monitor else set()
        direct = self.client is not None
        scanning = []
        for adapter in adapters:
            if adapter["interface"] in busy:
                continue
            entry = dict(adapter, helper=self.client if direct and adapter.get("external") else None)
            scanning.append(entry)
            self._scanning[adapter["interface"]] = adapter.get("label") or adapter["interface"]
        with self.lock:
            if self._stop.is_set():
                return
            if self.fleet is None:
                freq = self.target["frequency"]

                def scanner(adapter):
                    made = FoxScanner(adapter)
                    made.freqs = [freq] if freq else None
                    return made
                self.fleet = self.fleet_class(scanning, self._networks, 0.0, scanner=scanner)
                self.fleet.start()
            else:
                self.fleet.refresh(scanning)

    def _networks(self, networks, adapter):
        address = self.target["address"]
        now = self.clock()
        for net in networks:
            if str(net.get("bssid", "")).upper() != address:
                continue
            lag = net.get("lag")
            when = now - lag if isinstance(lag, (int, float)) and 0 <= lag < 30 else now
            self.tracker.add(net.get("rssi"), adapter.get("label") or adapter.get("interface", "Wi-Fi"), when)

    def _upkeep(self):
        """Adapters plugged in or pulled out during the hunt join or leave it, and a monitor that went away is
        tried again on another adapter."""
        while not self._stop.wait(UPKEEP):
            try:
                adapters = self._band_adapters(self.adapters_of())
                present = {a["interface"] for a in adapters}
                if self.monitor is not None and self.monitor["interface"] not in present and \
                        self.monitor["vif"] not in {a["interface"] for a in self.adapters_of()}:
                    gone, self.monitor = self.monitor, None
                    try:
                        self.client.request("monitor_stop", vif=gone["vif"], timeout=5)
                    except helper_client.HelperError:
                        pass
                if self.monitor is None and self.client is not None and self.target["frequency"] and \
                        self.clock() - self._monitor_tried >= MONITOR_AGAIN:
                    self._start_monitor(adapters)
                    if self.monitor is not None:
                        self.notes = []
                self._refresh(adapters)
            except Exception:
                faults.note("Fox hunt upkeep")

    def stop(self):
        if self.state == "idle":
            return
        self.state = "stopping"
        self._stop.set()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(timeout=5)
        self.sound.stop()
        with self.lock:
            fleet, self.fleet = self.fleet, None
        if fleet is not None:
            fleet.stop()
        if self.ble is not None:
            self.ble.stop()
        if self.client is not None:
            if self.monitor is not None:
                try:
                    self.client.request("monitor_stop", vif=self.monitor["vif"], timeout=5)
                except helper_client.HelperError:
                    pass
            self.client.close()
            self.client = None
        self.monitor = None
        self.state = "idle"
        ownership.release("foxhunt")

    def radios(self):
        """The radios listening, for the screen: (name, what it does, readings per second or None, error)."""
        rates = {s["name"]: s["rate"] for s in self.tracker.snapshot()["sources"]}
        found = []
        if self.monitor is not None:
            name = self.monitor["label"] + " monitor"
            found.append((name, "Monitor, channel %s" % (self.target["channel"] or "?"), rates.get(name), ""))
        if self.fleet is not None:
            for status in self.fleet.status():
                name = status.get("label") or status["interface"]
                way = "Scans channel %s" % self.target["channel"] if status.get("method") == "helper" and \
                    self.target["channel"] else "Scans"
                found.append((name, way, rates.get(name), status.get("error") or ""))
        if self.ble is not None:
            for status in self.ble.status():
                found.append((status["label"], "Listens", rates.get(status["label"]), status.get("error") or ""))
        return found

    def snapshot(self):
        reading = self.tracker.snapshot()
        if self.state == STARTING:
            reading["state"] = STARTING
        reading["elapsed"] = max(0.0, self.clock() - self.started) if self.running else 0.0
        reading["notes"] = list(self.notes)
        reading["monitor"] = self.monitor is not None
        reading["hot_spot"] = hot_spot(reading["trail"])
        reading["address"] = self.target["address"]
        reading["moves"] = self.moves
        reading["searching"] = bool(self.ble is not None and self.ble.searching)
        reading["lookalikes"] = self.ble.lookalikes if self.ble is not None else 0
        return reading
